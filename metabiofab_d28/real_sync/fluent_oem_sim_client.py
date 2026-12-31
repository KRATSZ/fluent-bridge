"""Inspect read-only snapshots or explicitly invoke the separate OEM -sim CLI.

Only the command-line simulator runner can start an OEM simulation. It has
no configured endpoint by default and is never routed through the sandbox.
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import ipaddress
import json
import os
import re
import socket
import sys
import time
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any, Iterator

from . import sim_ui_guard as guard
from ..fluent_tools.sim_deck import check_deck, water_worklist
from ..fluent_tools.trajectory import export_verified_780
from ..fluent_tools.ulf_rollover import archive_name, join_ulf_rotation

from ..fluent_tools.infopad_parser import parse_infopad
from ..fluent_tools.log_diagnostics import (
    ERROR_SEVERITIES, WARNING_SEVERITIES, parse_audit_trail, parse_ulf_xml,
)

CONFIG_780 = "780_liqFCA_MCA_RGA.config"
CONFIG_1080 = "1080_liqFCA_MCA_RGA.config"
ALLOWED_MODE = "sim"
DEFAULT_SIM_HOST = "unconfigured.invalid"
SIM_CONFIG_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.config", re.I)
INSTRUMENT_SIZE_MAP = {f"Size{size}": (n, f"Fluent {n}") for size, n in ((100, 480), (150, 780), (200, 1080))}


DEFAULT_METHOD = "NL_Carrier_GUV"
DEFAULT_OUT_DIR = Path("out/oem_sim")
REMOTE_SYSTEM_CONFIG_PATH = (
    r"C:\ProgramData\Tecan\VisionX\InstrumentInformation\InstrumentConfiguration\system.config"
)
REMOTE_PRESET_CONFIG_DIR = r"C:\ProgramData\Tecan\VisionX\InstrumentConfigurations"
REMOTE_WORKSPACE_DIR = r"C:\ProgramData\Tecan\VisionX\DataBase\SystemSpecific\Worktable\Workspaces"
REMOTE_RUNS_ROOT = r"C:\ProgramData\Tecan\VisionX\Worklists\_oem_sim_runs"
REMOTE_BACKUPS_ROOT = r"C:\ProgramData\Tecan\VisionX\Worklists\_oem_sim_backups"
SHARED_PS = Path(__file__).resolve().parents[1] / "fluent_tools" / "oem_workspace.ps1"
# OEM model migration can take over three minutes after the new process starts.
DEFAULT_STARTUP_TIMEOUT = 360

SECRET_KEY_PATTERN = re.compile(
    r"(password|passwd|pwd|secret|private[_-]?key|passphrase|token|credential)",
    re.IGNORECASE,
)
SECRET_VALUE_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"(?i)(password|passwd)\s*[:=]\s*\S+"),
)


class RemoteCommandError(RuntimeError):
    """Raised when a remote PowerShell command fails."""


class SimulationOnlyGuardError(RuntimeError):
    """Missing or conflicting evidence of an isolated simulator."""


def assert_simulation_only_mode(mode: str | None) -> str:
    if not isinstance(mode, str) or mode.strip().lower() != ALLOWED_MODE:
        raise SimulationOnlyGuardError("Only simulation mode is supported")
    return ALLOWED_MODE


def _host(value: str) -> str:
    name = value.strip().lower().removesuffix(".")
    try:
        addr = ipaddress.ip_address(name)
        return str(getattr(addr, "ipv4_mapped", None) or addr)
    except ValueError:
        if (not name or len(name) > 253 or not re.search("[a-z]", name)
                or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", s)
                           for s in name.split("."))):
            raise SimulationOnlyGuardError("Invalid host") from None
        return name


def _blocked():
    for item in os.getenv("FLUENT_BLOCKED_REAL_HOSTS", "").split(","):
        if item.strip():
            yield _host(item)


def assert_not_real_lab_host(host: str | None) -> str:
    name = _host(host or "")
    if (name != _host(os.getenv("FLUENT_SIM_HOST", DEFAULT_SIM_HOST))
            or name.endswith(".invalid") or name in set(_blocked())):
        raise SimulationOnlyGuardError("Simulator endpoint unconfigured, blocked or not allowlisted")
    return name


def _addresses(name: str) -> set[str]:
    return {_host(record[4][0]) for record in socket.getaddrinfo(name, 22, type=socket.SOCK_STREAM)}


@dataclass(frozen=True)
class RemoteConfig:
    host: str = field(default_factory=lambda: os.getenv("FLUENT_SIM_HOST", DEFAULT_SIM_HOST), repr=False)
    username: str = field(default_factory=lambda: os.getenv("FLUENT_SIM_USER", ""), repr=False)
    key_path: str = field(default_factory=lambda: os.getenv("FLUENT_SIM_KEY", ""), repr=False)

    def validated(self) -> RemoteConfig:
        name = assert_not_real_lab_host(self.host)
        if not self.username.strip() or not self.key_path or not Path(self.key_path).expanduser().is_file():
            raise SimulationOnlyGuardError("Explicit simulator user and key file required")
        return RemoteConfig(name, self.username, str(Path(self.key_path).expanduser()))


def validate_sim_config_name(sim_config: str | None) -> str | None:
    if sim_config is None:
        return None
    if (not isinstance(sim_config, str) or sim_config.lower() == "system.config"
            or ".." in sim_config or not SIM_CONFIG_NAME_RE.fullmatch(sim_config)):
        raise ValueError("Expected a plain simulator preset filename")
    return sim_config


def assert_ui_simulated_mode(instrument_mode_ui: str | None, expected_config_stem: str | None = None) -> str:
    text = instrument_mode_ui.strip() if isinstance(instrument_mode_ui, str) else ""
    match = re.fullmatch(r"(?:Instrument[ \t]+Mode[ \t]*:[ \t]*)?Simulated(?:[ \t]*\(([\w.-]+)\))?", text, re.I)
    if not match or re.search(r"(?:^|[^a-z])real(?:$|[^a-z])", text, re.I):
        raise SimulationOnlyGuardError("UI must unambiguously report Simulated")
    if expected_config_stem is not None:
        stem = re.sub(r"\.config$", "", expected_config_stem, flags=re.I)
        if not stem or (match[1] or "").casefold() != stem.casefold():
            raise SimulationOnlyGuardError("UI preset mismatch")
    return text


def assert_sim_process(snapshot: dict) -> int:
    """Require the sole interactive SystemSW process with an exact -sim argument."""
    processes = snapshot.get("processes")
    if not isinstance(processes, list) or len(processes) != 1 or not isinstance(processes[0], dict):
        raise SimulationOnlyGuardError("Expected exactly one SystemSW process")
    process = processes[0]
    pid, cmd = process.get("pid"), process.get("command_line")
    pattern = r'(?:"(?:[^"\r\n]*[\\/])?SystemSW\.exe"|(?:[^\s"]*[\\/])?SystemSW\.exe)[ \t]+-sim'
    if (type(pid) is not int or pid <= 0 or type(snapshot.get("systemsw_pid")) is not int
            or pid != snapshot["systemsw_pid"] or snapshot.get("systemsw_running") is not True
            or type(process.get("session_id")) is not int or process["session_id"] != 1
            or not isinstance(cmd, str) or not re.fullmatch(pattern, cmd.strip(), re.I)
            or snapshot.get("sim_process_verified") is not True):
        raise SimulationOnlyGuardError("Unverified SystemSW -sim process or changed PID")
    return pid


def assert_workspace_safe(active: str, requested: str, workspaces_present: int | None) -> None:
    """A missing inventory cannot establish that migration would be safe."""
    if not validate_sim_config_name(active) or not validate_sim_config_name(requested):
        raise SimulationOnlyGuardError("Missing active or requested preset")
    if active.casefold() != requested.casefold():
        if type(workspaces_present) is not int or workspaces_present != 0:
            raise SimulationOnlyGuardError("Shared or unknown workspace store. Preset switch blocked.")
        raise SimulationOnlyGuardError("Read-only client cannot switch presets, even with an empty store")


def inspect_snapshot(snapshot: dict, *, mode: str, preset: str) -> dict:
    """Check a recorded instant. This result never authorizes a later action."""
    assert_simulation_only_mode(mode)
    if not isinstance(snapshot, dict):
        raise SimulationOnlyGuardError("Snapshot unavailable")
    assert_workspace_safe(snapshot.get("active_preset"), preset, snapshot.get("workspaces_present"))
    pid = assert_sim_process(snapshot)
    bar = snapshot.get("status_bar")
    if (not isinstance(bar, dict) or snapshot.get("window_found") is not True
            or snapshot.get("ok", True) is not True or snapshot.get("panel_count", 1) == 0
            or snapshot.get("guard_status") != "OK" or snapshot.get("scheduled_task_cleaned") is not True
            or snapshot.get("dialog_titles") not in ([], ["TouchTools"]) or snapshot.get("open_dialogs")
            or not re.fullmatch(r"(?:Mode:\s*)?EDIT", str(bar.get("mode_ui", "")), re.I)):
        raise SimulationOnlyGuardError("Expected an idle simulator without blocking dialogs")
    assert_ui_simulated_mode(bar.get("instrument_mode_ui"), preset)
    digest = snapshot.get("active_sha256")
    if not re.fullmatch("[0-9a-fA-F]{64}", str(digest)) or digest != snapshot.get("preset_sha256"):
        raise SimulationOnlyGuardError("Active preset digest not verified")
    entries = snapshot.get("entries")
    for item in entries if isinstance(entries, list) else [entries]:
        text = (item.get("text") or item.get("message")) if isinstance(item, dict) else item
        if not isinstance(text, str) or not text.strip():
            raise SimulationOnlyGuardError("Malformed InfoPad observation")
        if isinstance(item, dict):
            hints = " ".join(str(item.get(k, "")) for k in ("severity", "severity_hint", "source_control"))
            if classify_infopad_severity(text, hints) == "error":
                raise SimulationOnlyGuardError("Blocking InfoPad observation")
    panel = parse_infopad_snapshot(snapshot)
    if (snapshot.get("infopad_found") is not True or snapshot.get("entries_truncated") is not False
            or panel["counts_by_severity"]["error"] or not parse_infopad(panel).can_run_safely):
        raise SimulationOnlyGuardError("Missing, partial or blocking InfoPad")
    return {"scope": "snapshot_only", "hardware_execution": False, "readonly_guaranteed": True,
            "mode_enforced": "sim", "systemsw_pid": pid, "counts": panel["counts_by_severity"]}


def validate_shared_switch(preset: str | None, enabled: bool) -> None:
    if type(enabled) is not bool or (enabled and preset != CONFIG_780):
        raise SimulationOnlyGuardError("Shared workspace switching is restricted to the explicit 780 preset.")


def verify_snapshot(snapshot: dict[str, Any], owner: str, original: str,
                    restored: dict[str, Any] | None = None) -> None:
    """Verify the Windows owner's proof independently of its success flag."""
    if (snapshot.get("path") != rf"{REMOTE_BACKUPS_ROOT}\{owner}"
            or snapshot.get("verified") is not True or snapshot.get("retained") is not True
            or snapshot.get("system_config_sha256") != original
            or not re.fullmatch("[a-f0-9]{64}", str(snapshot.get("worklist_sha256")))
            or snapshot.get("database_backup_sha256") != (snapshot.get("database") or {}).get("sha256")):
        raise SimulationOnlyGuardError("Missing or inconsistent shared database backup.")
    for key in ("database", "workspaces", "methods"):
        item = snapshot.get(key) or {}
        if (type(item.get("files")) is not int or item["files"] < 2
                or not re.fullmatch("[a-f0-9]{64}", str(item.get("sha256")))):
            raise SimulationOnlyGuardError("Incomplete database manifest.")
        if restored is not None and key == "database" and restored.get("working_copy"):
            # A recorded method run can advance the vendor audit repository.
            # Check every restored business file and the unchanged bookkeeping
            # of the newer checkout separately, without rolling the audit back.
            proof = restored["working_copy"]
            closed = restored.get("database") or {}
            system = proof.get("SystemSpecific") or {}
            user = proof.get("UserSpecific") or {}
            current_svn = proof.get("svn_before") or {}
            backup_svn = proof.get("svn_backup") or {}
            content = system.get("source") or {}
            for tree in (closed, content, current_svn, backup_svn):
                if (type(tree.get("files")) is not int or tree["files"] < 1
                        or not re.fullmatch("[a-f0-9]{64}", str(tree.get("sha256")))):
                    raise SimulationOnlyGuardError("Incomplete working copy evidence.")
            if (proof.get("working_files_exact") is not True or proof.get("database") != closed
                    or system.get("restored") != content or user.get("source") != snapshot.get("methods")
                    or user.get("restored") != snapshot.get("methods") or proof.get("svn_after") != current_svn
                    or content["files"] < snapshot["workspaces"]["files"]
                    or closed["files"] != content["files"] + user["source"]["files"] + current_svn["files"]
                    or item["files"] != content["files"] + user["source"]["files"] + backup_svn["files"]):
                raise SimulationOnlyGuardError("Business files or working copy metadata changed.")
        elif restored is not None and restored.get(key) != item:
            raise SimulationOnlyGuardError(f"Restored {key} fingerprint mismatch.")
    if snapshot["database"]["files"] < snapshot["workspaces"]["files"] + snapshot["methods"]["files"]:
        raise SimulationOnlyGuardError("Incomplete database snapshot.")


def _machine() -> str:
    name = os.getenv("FLUENT_SIM_MACHINE", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,62}", name) or name.lower() in set(_blocked()):
        raise SimulationOnlyGuardError("Expected a dedicated, explicitly configured simulator machine")
    return name.upper()


def _site_id(key: str) -> str:
    value = os.getenv("FLUENT_SIM_" + key + "_ID", "").lower()
    if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value):
        raise SimulationOnlyGuardError(f"Missing or invalid simulator {key} identifier")
    return value


def _shared_ps() -> str:
    return (SHARED_PS.read_text(encoding="utf-8")
            .replace("__SIM_MACHINE__", _machine())
            .replace("__VOLATILE_ID__", _site_id("VOLATILE"))
            .replace("__CONFIG_ID__", _site_id("CONFIG")))


class _SnapshotReader:
    """Optional SFTP reader of a pre-exported file in the simulator account."""

    def __init__(self, config: RemoteConfig | None = None):
        self.config = config or RemoteConfig()

    def probe(self, *, mode: str, preset: str) -> dict:
        assert_simulation_only_mode(mode)
        if not validate_sim_config_name(preset):
            raise SimulationOnlyGuardError("Explicit simulator preset required")
        cfg = self.config.validated()
        addresses = _addresses(cfg.host)
        if not addresses or any(addresses & _addresses(name) for name in _blocked()):
            raise SimulationOnlyGuardError("Blocked or unresolved simulator address")
        import paramiko

        # Connect to the checked address, keep the configured name for host-key verification.
        with paramiko.SSHClient() as client:
            client.load_system_host_keys()
            client.set_missing_host_key_policy(paramiko.RejectPolicy())
            with socket.create_connection((sorted(addresses)[0], 22), timeout=10) as sock:
                client.connect(cfg.host, sock=sock, username=cfg.username, key_filename=cfg.key_path,
                               allow_agent=False, look_for_keys=False, timeout=10,
                               banner_timeout=10, auth_timeout=10)
                with client.open_sftp() as sftp, sftp.open("fluent-sim-snapshot.json", "rb") as stream:
                    stream.settimeout(10)
                    data = stream.read(1_000_001)
        if len(data) > 1_000_000:
            raise SimulationOnlyGuardError("Snapshot too large")
        return inspect_snapshot(json.loads(data), mode=mode, preset=preset)


_INFOPAD_ERROR_RE = re.compile(
    r"\b(error|exception|failed|failure|fatal|crash|abort|aborted|invalid|"
    r"missing|not\s+found|cannot|out\s+of\s+range|collision|mismatch|incompatible)\b",
    re.IGNORECASE,
)
_INFOPAD_WARNING_RE = re.compile(
    r"\b(warning|warn|caution|clamped|insufficient|exceed|exceeds|deprecated|"
    r"skipped|notice|not\s+initialized|incomplete)\b",
    re.IGNORECASE,
)
_INFOPAD_CHROME_TEXTS = frozenset({
    "infopad",
    "worktable overview",
    "labware details",
    "search",
})


def classify_infopad_severity(text: str, source_hint: str = "") -> str:
    """Classify an InfoPad or FluentControl diagnostic entry as error/warning/info."""
    hint = (source_hint or "").lower()
    t = (text or "").strip()
    if (any(s in hint for s in ("error", "fatal", "critical", "错误"))
            or _INFOPAD_ERROR_RE.search(t) or re.search("错误|异常|失败|冲突", t)):
        return "error"
    if "warn" in hint or "警告" in hint or "警告" in t or _INFOPAD_WARNING_RE.search(t):
        return "warning"
    return "info"


def parse_infopad_snapshot(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a raw Session 1 UIA InfoPad + status bar capture into structured JSON."""
    status_raw = raw.get("status_bar") or {}
    inst_mode_ui = str(status_raw.get("instrument_mode_ui") or "").strip()
    try:
        assert_ui_simulated_mode(inst_mode_ui)
        is_sim_ui = True
    except SimulationOnlyGuardError:
        is_sim_ui = False
    status_bar = {
        "instrument_mode_ui": inst_mode_ui,
        "is_simulated_ui": is_sim_ui,
        "mode_ui": str(status_raw.get("mode_ui") or "").strip(),
        "build_ui": str(status_raw.get("build_ui") or "").strip(),
        "system_status_ui": str(status_raw.get("system_status_ui") or "").strip(),
        "flavour_ui": str(status_raw.get("flavour_ui") or "").strip(),
    }

    tabs: list[dict[str, Any]] = []
    seen_tabs: set[tuple[str, str]] = set()
    def items(value: Any) -> list[Any]:
        # Windows PowerShell can flatten a one-element array over the JSON bridge.
        return value if isinstance(value, list) else [value] if value else []

    for t in items(raw.get("tabs")):
        if not isinstance(t, dict):
            continue
        name = str(t.get("name") or "").strip()
        aid = str(t.get("automation_id") or "").strip()
        if not name and not aid:
            continue
        key = (name, aid)
        if key in seen_tabs:
            continue
        seen_tabs.add(key)
        tabs.append({
            "name": name,
            "automation_id": aid,
            "is_selected": bool(t.get("is_selected")),
        })

    entries: list[dict[str, Any]] = []
    seen_entries: set[tuple[str, str]] = set()

    def _add_entry(text: str, tab: str, source_control: str, automation_id: str, hint: str = "") -> None:
        cleaned = " ".join(str(text or "").split()).strip()
        if not cleaned:
            return
        if cleaned.lower() in _INFOPAD_CHROME_TEXTS and source_control not in ("dialog", "vx_message"):
            return
        key = (tab, cleaned)
        if key in seen_entries:
            return
        seen_entries.add(key)
        entries.append({
            "text": cleaned,
            "tab": tab,
            "source_control": source_control,
            "automation_id": automation_id,
            "severity": classify_infopad_severity(cleaned, hint or source_control),
        })

    for item in items(raw.get("entries") or raw.get("lines")):
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            continue
        _add_entry(
            text=str(item.get("text") or item.get("message") or ""),
            tab=str(item.get("tab") or "Infopad"),
            source_control=str(item.get("source_control") or ""),
            automation_id=str(item.get("automation_id") or ""),
            hint=str(item.get("severity_hint") or item.get("severity") or ""),
        )

    vx_messages: list[str] = []
    native_count = len(entries)
    for vx in items(raw.get("vx_messages")):
        s = str(vx or "").strip()
        if s and s not in vx_messages:
            vx_messages.append(s)
            _add_entry(
                text=s,
                tab="Validation",
                source_control="vx_message",
                automation_id="",
                hint="warning" if "warn" in s.lower() else ("error" if "err" in s.lower() else ""),
            )

    open_dialogs: list[dict[str, Any]] = []
    for dlg in items(raw.get("open_dialogs")):
        if not isinstance(dlg, dict):
            continue
        wname = str(dlg.get("window_name") or "").strip()
        dtexts = [str(x).strip() for x in items(dlg.get("texts")) if str(x).strip()]
        if wname or dtexts:
            open_dialogs.append({"window_name": wname, "texts": dtexts})
            for dt in dtexts:
                _add_entry(
                    text=f"[{wname}] {dt}" if wname else dt,
                    tab="Dialog",
                    source_control="dialog",
                    automation_id="",
                    hint="error" if re.search(r"error|exception|fault", wname, re.I) else "",
                )

    counts = {"error": 0, "warning": 0, "info": 0}
    for e in entries:
        sev = e["severity"]
        counts[sev] = counts.get(sev, 0) + 1

    return {
        "schema_version": "oem_fluent_infopad_v1",
        "captured_at_utc": raw.get("captured_at_utc"),
        "window_found": bool(raw.get("window_found")),
        "systemsw_pid": raw.get("systemsw_pid"),
        "status_bar": status_bar,
        "mounted_tool_detail": str(raw.get("mounted_tool_detail") or "").strip() or None,
        "tabs": tabs,
        "infopad_found": bool(raw.get("infopad_found", tabs or native_count)),
        "native_entry_count": native_count,
        "entries_truncated": bool(raw.get("entries_truncated")),
        "entry_count": len(entries),
        "counts_by_severity": counts,
        "entries": entries,
        "vx_messages": vx_messages,
        "open_dialogs": open_dialogs,
    }


def infer_instrument_model(
    instrument_size_raw: str | None,
    x_range_mm: float | int | None = None,
) -> tuple[int | None, str]:
    """Map FluentControl system.config InstrumentSize / XRange to 480/780/1080."""
    size_key = (instrument_size_raw or "").strip()
    if size_key in INSTRUMENT_SIZE_MAP:
        return INSTRUMENT_SIZE_MAP[size_key]
    if x_range_mm is not None:
        try:
            xr = float(x_range_mm)
            if xr >= 1700:
                return 1080, "Fluent 1080"
            if xr >= 1150:
                return 780, "Fluent 780"
            if xr > 0:
                return 480, "Fluent 480"
        except (TypeError, ValueError):
            pass
    return None, "unknown"


def parse_audit_trail_lines(lines: list[str]) -> list[dict[str, str]]:
    """Parse semicolon-delimited OEM FluentControl AuditTrail CSV rows."""
    parsed: list[dict[str, str]] = []
    for raw in lines:
        line = str(raw).strip()
        if not line:
            continue
        if line.startswith("--- ") or line.startswith("Date;User;"):
            continue
        if re.fullmatch(r"[0-9A-Fa-f]{64,}", line):
            continue
        records = parse_audit_trail(line + "\n")
        if not records:
            parsed.append({"record_type": "error"})
            continue
        parsed.append({k: v for k, v in vars(records[0]).items() if k != "user"})
    return parsed


def verify_audit_trail_run_success(audit_lines: list[str], method_name: str | None = None) -> dict[str, Any]:
    """Check real OEM AuditTrail lines for Running + Run finished status."""
    rows = parse_audit_trail_lines(audit_lines)
    has_running = False
    has_finished_ok = False
    has_finished_warnings = False
    has_abort = False
    has_error = False
    matched_method = False
    running_method = None
    run_finished_remark: str | None = None
    statements: list[str] = []

    for row in rows:
        remarks = row.get("remarks", "").strip()
        rec_type = row.get("record_type", "").lower()
        row_method = row.get("method", "")
        if method_name and row_method != method_name:
            if not row_method and rec_type == "error":
                has_error = True
            continue
        matched_method |= bool(row_method)
        if row.get("statement"):
            statements.append(row["statement"])
        if rec_type == "error" or "stop on error" in remarks.lower():
            has_error = True
        if "with abort" in remarks.lower() or "run aborted" in remarks.lower():
            has_abort = True
            run_finished_remark = remarks
        if rec_type not in {"run status", "run"}:
            continue
        if remarks == "Running":
            if has_running:  # Ambiguous delta containing more than one run.
                has_error = True
            has_running = True
            running_method = row_method
        elif has_running and remarks.startswith("Run finished"):
            if not running_method or row_method != running_method or has_finished_ok or has_finished_warnings:
                has_error = True
            has_finished_ok = remarks == "Run finished successfully."
            has_finished_warnings = remarks in {"Run finished with warning(s).", "Run finished with warnings."}
            run_finished_remark = remarks

    has_run_finished_clean_or_warnings = (
        (has_finished_ok or has_finished_warnings) and not has_abort and not has_error
    )

    return {
        "row_count": len(rows),
        "has_running": has_running,
        "has_run_finished_successfully": has_finished_ok,
        "has_run_finished_with_warnings": has_finished_warnings,
        "has_run_finished_clean_or_warnings": has_run_finished_clean_or_warnings,
        "has_warnings": has_finished_warnings,
        "has_abort": has_abort,
        "has_error": has_error,
        "run_finished_remark": run_finished_remark,
        "matched_method": matched_method,
        "statements": statements,
        "rows": rows,
    }


def parse_ulf_log_entries(ulf_xml_text: str, max_entries: int = 5000) -> list[dict[str, str]]:
    """Parse OEM Tecan LoggingServer .ulf <Log ...> XML entries."""
    if not ulf_xml_text.strip() or max_entries <= 0:
        return []
    return [
        {"msg_id": e.msg_id, "timestamp": e.timestamp, "channel": e.channel,
         "type": e.log_type, "severity": e.severity, "message": e.message,
         "thread_id": e.children.get("ThreadId", "")}
        for e in parse_ulf_xml(ulf_xml_text + "\n")[:max_entries]
    ]


def extract_key_trace_steps(entries: list[dict[str, str]], limit: int = 200) -> list[dict[str, str]]:
    """Filter fine-grained ULF entries to simulation-relevant execution steps."""
    interesting = re.compile(
        r"(PrepareMethod|RunMode|EditMode|LoadWorklist|ExecuteWorklist|Worklist|"
        r"Aspirate|Dispense|GetDiTi|DropDiTi|Tip|Wash|LIHA|FCA|RGA|MCA|Script|"
        r"Execution|StartRun|Finish|Simulation|Method|Error|Warning)",
        re.IGNORECASE,
    )
    steps: list[dict[str, str]] = []
    if limit <= 0:
        return []
    for e in entries:
        ch = e.get("channel", "")
        msg = e.get("message", "")
        sev = e.get("severity", "")
        if "IoTClient" in ch and "localhost:7000" in msg:
            continue
        if sev.lower() in ("error", "warning") or interesting.search(ch) or interesting.search(msg):
            steps.append(e)
            if len(steps) >= limit:
                break
    return steps


def extract_pipetting_and_warning_summary(entries: list[dict[str, str]]) -> dict[str, Any]:
    """Extract OEM FCA/scripting execution steps (with XYZ mm positions) and ALL warnings/errors."""
    pipetting_steps: list[dict[str, Any]] = []
    state_transitions: list[str] = []
    warnings_seen: dict[tuple[str, bool], int] = {}
    errors_seen: dict[str, int] = {}
    total_ulf_warning_count = 0
    non_iot_warning_count = 0
    total_ulf_error_count = 0
    xyz_re = re.compile(
        r"Modified(?:FirstTipPosition|PositionFirstTip):\s*X\s*([-\d.]+),\s*Y\s*([-\d.]+),\s*Z\s*([-\d.]+)\s*mm"
    )
    cmd_re = re.compile(r"Execution parameters for '([^']+)' at line (\d+):")
    labware_re = re.compile(r"(?:ModifiedLabware|Labware|DiTi Waste):\s*([^\r\n]+)")

    for e in entries:
        ch = e.get("channel", "")
        msg = e.get("message", "")
        sev = e.get("severity", "")
        sev_low = sev.lower()
        is_iot = "IoTClient" in ch
        first_line = msg.splitlines()[0].strip() if msg and msg.strip() else "(empty message)"
        if sev_low in WARNING_SEVERITIES:
            total_ulf_warning_count += 1
            if not is_iot:
                non_iot_warning_count += 1
            key = (first_line, is_iot)
            warnings_seen[key] = warnings_seen.get(key, 0) + 1
        elif sev_low in ERROR_SEVERITIES:
            total_ulf_error_count += 1
            errors_seen[first_line] = errors_seen.get(first_line, 0) + 1
        if ch.startswith("Tecan/Fluent Control/Scripting") or ch.startswith("Tecan/Fluent Control/Developer/StateMachine"):
            m_cmd = cmd_re.search(msg)
            m_xyz = xyz_re.search(msg)
            if "State changed from" in msg or "switched from status" in msg:
                state_transitions.append(first_line)
            if m_cmd or m_xyz:
                step: dict[str, Any] = {
                    "timestamp": e.get("timestamp", ""),
                    "channel": ch,
                    "severity": sev,
                    "summary": msg.splitlines()[0].strip() if msg else "",
                }
                if m_cmd:
                    step["command"] = m_cmd.group(1)
                    step["line"] = int(m_cmd.group(2))
                m_lw = labware_re.search(msg)
                if m_lw:
                    step["labware"] = m_lw.group(1).strip()
                if m_xyz:
                    vals = [g for g in m_xyz.groups() if g is not None]
                    if len(vals) == 3:
                        step["xyz_mm"] = [float(vals[0]), float(vals[1]), float(vals[2])]
                pipetting_steps.append(step)

    return {
        "state_transitions": state_transitions[:120],
        "pipetting_step_count": len(pipetting_steps),
        "pipetting_steps": pipetting_steps[:120],
        "total_ulf_warning_count": total_ulf_warning_count,
        "non_iot_warning_count": non_iot_warning_count,
        "total_ulf_error_count": total_ulf_error_count,
        "unique_warnings": [
            {"message": k[0], "count": v, "is_iot_client": k[1]}
            for k, v in sorted(warnings_seen.items(), key=lambda kv: (-kv[1], kv[0][0]))
        ],
        "unique_errors": [
            {"message": k, "count": v}
            for k, v in sorted(errors_seen.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
    }


def run_status(failures: list[str], *, warnings: bool, strict: bool) -> str:
    if failures or (warnings and strict):
        return "FAILED"
    return "PASSED_WITH_WARNINGS" if warnings else "PASSED"


def _snapshot_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group(required=True)
    sources.add_argument("--snapshot", type=Path)
    sources.add_argument("--remote", action="store_true", help="Read one pre-exported simulator snapshot")
    parser.add_argument("--mode", default=ALLOWED_MODE)
    parser.add_argument("--sim-config", required=True)
    args = parser.parse_args(argv)
    try:
        assert_simulation_only_mode(args.mode)
        preset = validate_sim_config_name(args.sim_config)
        if args.remote:
            result = FluentOemSimClient().probe(mode=args.mode, preset=preset)
        else:
            snapshot = json.loads(args.snapshot.read_bytes())
            result = inspect_snapshot(snapshot, mode=args.mode, preset=preset)
    except SimulationOnlyGuardError as exc:
        parser.error(str(exc))
    except Exception:
        # Transport exceptions may include a host, account or key location.
        parser.error("Could not read the simulator snapshot or configuration")
    print(json.dumps(result, separators=(",", ":")))
    return 0


def find_secret_leaks(obj: Any, path: str = "$") -> list[str]:
    """Recursively scan a JSON-serializable structure for secret keys or values."""
    leaks: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            key_str = str(k)
            child_path = f"{path}.{key_str}"
            if SECRET_KEY_PATTERN.search(key_str) and v not in (None, "", False):
                leaks.append(f"secret_key:{child_path}")
            leaks.extend(find_secret_leaks(v, child_path))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            leaks.extend(find_secret_leaks(item, f"{path}[{idx}]"))
    elif isinstance(obj, str):
        for pat in SECRET_VALUE_PATTERNS:
            if pat.search(obj):
                leaks.append(f"secret_value:{path}")
                break
    return leaks


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


class FluentOemSimClient(_SnapshotReader):
    """Simulator commands require a pinned simulator identity and a pre-trusted SSH key."""

    def __init__(self, config: RemoteConfig | None = None):
        super().__init__(config)
        self._client = None
        self._ssh_error = OSError  # Set to the transport error class upon connection.

    def __enter__(self) -> "FluentOemSimClient":
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def connect(self) -> None:
        if self._client is not None:
            return
        cfg = self.config.validated()
        machine = _machine()
        blocked = set(_blocked())
        if not blocked:
            raise SimulationOnlyGuardError("Configure the real instrument exclusion list before simulation")
        addresses = _addresses(cfg.host)
        if not addresses or any(addresses & _addresses(name) for name in blocked):
            raise SimulationOnlyGuardError("Blocked or unresolved simulator address")
        import paramiko

        client = paramiko.SSHClient()
        client.load_system_host_keys()
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        sock = socket.create_connection((sorted(addresses)[0], 22), timeout=15)
        try:
            client.connect(cfg.host, sock=sock, username=cfg.username, key_filename=cfg.key_path,
                           allow_agent=False, look_for_keys=False, timeout=15, banner_timeout=15, auth_timeout=15)
        except BaseException:
            client.close()
            sock.close()
            raise
        self._client = client
        self._ssh_error = paramiko.SSHException
        try:
            info = self.run_ps_json(
                "[ordered]@{machine=$env:COMPUTERNAME} | ConvertTo-Json -Compress", timeout=20
            )
            if str(info.get("machine", "")).upper() != machine:
                raise SimulationOnlyGuardError("SSH endpoint machine identity mismatch.")
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            finally:
                self._client = None

    def run_ps(self, script: str, timeout: int = 60) -> tuple[int, str, str]:
        if self._client is None:
            self.connect()
        assert self._client is not None
        wrapped = (
            "$ProgressPreference = 'SilentlyContinue'\n"
            "$OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
            "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
            + script
        )
        # Transport UTF-8 script losslessly over stdin (avoids Windows CreateProcess
        # 32KB command-line limit AND avoids Windows codepage mangling of Unicode usernames).
        b64 = base64.b64encode(wrapped.encode("utf-8")).decode("ascii")
        bootstrap = (
            f"$__s = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{b64}'));\n"
            "Invoke-Expression $__s\n"
        )
        stdin, stdout, stderr = self._client.exec_command(
            "pwsh -NoProfile -NonInteractive -Command -",
            timeout=timeout,
        )
        stdin.write(bootstrap.encode("ascii"))
        stdin.flush()
        stdin.channel.shutdown_write()
        out = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace")
        rc = stdout.channel.recv_exit_status()
        return rc, out, err

    def run_ps_json(self, script: str, timeout: int = 60) -> Any:
        rc, out, err = self.run_ps(script, timeout=timeout)
        # Never echo PS stdout/stderr on failure. The transport can contain
        # private source data, base64 backups and other sensitive material.
        text = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", out).lstrip("\ufeff").strip()
        if rc != 0:
            raise RemoteCommandError(f"Remote pwsh failed (rc={rc}).")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            raise RemoteCommandError("Missing or invalid remote JSON.") from None

    def probe_simulator(self) -> dict[str, Any]:
        """Probe FluentControl 3.7.12 version, processes, system.config, methods, and fluent-bridge."""
        ps = r'''
$ErrorActionPreference = 'Continue'
$exe = 'C:\Program Files (x86)\Tecan\FluentControl\SystemSW.exe'
$apiDll = 'C:\Program Files (x86)\Tecan\FluentControl\Tecan.VisionX.API.V2.dll'

$fcInfo = [ordered]@{
  exe_path = $exe
  installed = (Test-Path $exe)
  file_version = $null
  product_version = $null
  api_v2_dll_path = $apiDll
  api_v2_dll_exists = (Test-Path $apiDll)
}
if ($fcInfo.installed) {
  $vi = (Get-Item $exe).VersionInfo
  $fcInfo.file_version = $vi.FileVersion
  $fcInfo.product_version = $vi.ProductVersion
}

$swProcs = @(Get-Process SystemSW -ErrorAction SilentlyContinue | ForEach-Object {
  [ordered]@{
    pid = $_.Id
    session_id = $_.SessionId
    main_window_title = $_.MainWindowTitle
    start_time = try { $_.StartTime.ToString('o') } catch { $null }
  }
})
$tecanProcs = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.Name -match 'Tecan|Fluent' } | ForEach-Object {
  [ordered]@{
    pid = $_.Id
    session_id = $_.SessionId
    name = $_.ProcessName
  }
})
$explorer = Get-Process explorer -ErrorAction SilentlyContinue | Select-Object -First 1
$interactiveUser = try { (Get-CimInstance Win32_ComputerSystem).UserName } catch { $null }

$sysCfgPath = 'C:\ProgramData\Tecan\VisionX\InstrumentInformation\InstrumentConfiguration\system.config'
$instInfo = [ordered]@{
  active_system_config_path = $sysCfgPath
  exists = (Test-Path $sysCfgPath)
  instrument_size_raw = $null
  instrument_x_range_mm = $null
  serial_number = $null
  chassis_name = $null
  system_config_sha256 = $null
  matched_preset_config = $null
}
if ($instInfo.exists) {
  $cfgText = [System.IO.File]::ReadAllText($sysCfgPath, [System.Text.Encoding]::UTF8)
  if ($cfgText -match '<InstrumentSize>\s*<Value>(.*?)</Value>\s*</InstrumentSize>') { $instInfo.instrument_size_raw = $matches[1].Trim() }
  if ($cfgText -match '<InstrumentXRange>(.*?)</InstrumentXRange>') { $instInfo.instrument_x_range_mm = [double]$matches[1].Trim() }
  if ($cfgText -match '<SerialNumber>(.*?)</SerialNumber>') { $instInfo.serial_number = $matches[1].Trim() }
  if ($cfgText -match '<ChassisName>\s*<Value>(.*?)</Value>\s*</ChassisName>') { $instInfo.chassis_name = $matches[1].Trim() }
  $sha = (Get-FileHash -Path $sysCfgPath -Algorithm SHA256).Hash.ToLowerInvariant()
  $instInfo.system_config_sha256 = $sha
  $presetDir = 'C:\ProgramData\Tecan\VisionX\InstrumentConfigurations'
  if (Test-Path $presetDir) {
    foreach ($pf in (Get-ChildItem $presetDir -Filter '*.config' -ErrorAction SilentlyContinue)) {
      if ((Get-FileHash -Path $pf.FullName -Algorithm SHA256).Hash.ToLowerInvariant() -eq $sha) {
        $instInfo.matched_preset_config = $pf.Name
        break
      }
    }
  }
}

$db = 'C:\ProgramData\Tecan\VisionX\DataBase\UserSpecific'
$nameCounts = @{}
$rawMethods = @()
if (Test-Path $db) {
  foreach ($f in (Get-ChildItem $db -Filter '*.xmth' -ErrorAction SilentlyContinue)) {
    $t = [System.IO.File]::ReadAllText($f.FullName, [System.Text.Encoding]::UTF8)
    $mname = if ($t -match '<ObjectName>(.*?)</ObjectName>') { $matches[1].Trim() } else { '' }
    if (-not $nameCounts.ContainsKey($mname)) { $nameCounts[$mname] = 0 }
    $nameCounts[$mname]++
    $refs = [regex]::Matches($t, '<Reference>(.*?)</Reference>', 'Singleline') | ForEach-Object {
      $b = $_.Groups[1].Value
      [pscustomobject]@{
        guid = if ($b -match '<Guid>(.*?)</Guid>') { $matches[1].Trim() } else { '' }
        type = if ($b -match '<TypeId>(.*?)</TypeId>') { $matches[1].Trim() } else { '' }
        name = if ($b -match '<ObjectName>(.*?)</ObjectName>') { $matches[1].Trim() } else { '' }
      }
    }
    $sref = $refs | Where-Object { $_.type -eq 'Script' } | Select-Object -First 1
    $scriptName = $null; $wsName = $null; $wsGuid = $null; $wlPath = $null; $useLegacy = $false; $hasLoad = $false; $hasExec = $false
    if ($sref -and $sref.guid) {
      $scriptName = $sref.name
      $sp = Join-Path $db ($sref.guid + '.xscr')
      if (Test-Path $sp) {
        $st = [System.IO.File]::ReadAllText($sp, [System.Text.Encoding]::UTF8)
        $wsRef = ([regex]::Matches($st, '<Reference>(.*?)</Reference>', 'Singleline') | ForEach-Object {
          $b = $_.Groups[1].Value
          [pscustomobject]@{
            guid = if ($b -match '<Guid>(.*?)</Guid>') { $matches[1].Trim() } else { '' }
            type = if ($b -match '<TypeId>(.*?)</TypeId>') { $matches[1].Trim() } else { '' }
            name = if ($b -match '<ObjectName>(.*?)</ObjectName>') { $matches[1].Trim() } else { '' }
          }
        }) | Where-Object { $_.type -eq 'WorktableWorkspace' } | Select-Object -First 1
        if ($wsRef) { $wsName = $wsRef.name; $wsGuid = $wsRef.guid }
        if ($st -match '<WorklistPath>(.*?)</WorklistPath>') {
          $wlPath = [System.Net.WebUtility]::HtmlDecode($matches[1]).Trim().Trim('"', "'", ' ')
        }
        if ($st -match '<UseLegacyGwlFileFormat>(.*?)</UseLegacyGwlFileFormat>') {
          $useLegacy = ($matches[1].Trim().ToLowerInvariant() -eq 'true')
        }
        $hasLoad = ($st -match 'LoadWorklistStatementData')
        $hasExec = ($st -match 'ExecuteWorklistStatementData')
      }
    }
    $rawMethods += [ordered]@{
      name = $mname
      file = $f.Name
      script_name = $scriptName
      workspace_name = $wsName
      workspace_guid = $wsGuid
      worklist_path = $wlPath
      use_legacy_gwl = $useLegacy
      has_load_worklist = $hasLoad
      has_execute_worklist = $hasExec
      is_carrier = ($hasLoad -and $hasExec -and [bool]$wlPath)
    }
  }
}
foreach ($m in $rawMethods) {
  $m.duplicate_count = $nameCounts[$m.name]
}

$bridgeRoot = $env:FLUENT_SIM_BRIDGE_ROOT
$bridgeFiles = [ordered]@{
  cli_py = (Test-Path -LiteralPath (Join-Path $bridgeRoot 'tools\fluent_bridge\cli.py'))
  drive_ps1 = (Test-Path -LiteralPath (Join-Path $bridgeRoot 'tools\fluent_bridge\drive.ps1'))
  ensure_sim_ps1 = (Test-Path -LiteralPath (Join-Path $bridgeRoot 'tools\fluent_bridge\ensure_sim.ps1'))
  prepare_call_ps1 = (Test-Path -LiteralPath (Join-Path $bridgeRoot 'tools\fluent_bridge\prepare_call.ps1'))
  fluent_run_py = (Test-Path -LiteralPath (Join-Path $bridgeRoot 'tools\fluent_run.py'))
  worktable_py = (Test-Path -LiteralPath (Join-Path $bridgeRoot 'servers\fluent-mcp\core\worktable.py'))
}
$pyExe = (Get-Command python, python3 -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source)

$latestAudit = Get-ChildItem 'C:\ProgramData\Tecan\VisionX\AuditTrail' -Filter 'AuditTrail_*.csv' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
$latestUlf = Get-ChildItem 'C:\ProgramData\Tecan\LoggingServer\LogFiles' -Filter 'LogFile *.ulf' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1

$out = [ordered]@{
  computer_name = $env:COMPUTERNAME
  fluentcontrol = $fcInfo
  processes = [ordered]@{
    systemsw_running = ($swProcs.Count -gt 0)
    systemsw_processes = $swProcs
    tecan_services = $tecanProcs
    ssh_session_id = (Get-Process -Id $PID).SessionId
    explorer_session_id = if ($explorer) { $explorer.SessionId } else { $null }
    interactive_user = $interactiveUser
  }
  instrument_config = $instInfo
  methods = @($rawMethods | Sort-Object { $_.name })
  fluent_bridge = [ordered]@{
    root = $bridgeRoot
    exists = (Test-Path $bridgeRoot)
    python_exe = $pyExe
    files = $bridgeFiles
    all_present = (@($bridgeFiles.Values | Where-Object { -not $_ }).Count -eq 0)
  }
  audit_trail = if ($latestAudit) {
    [ordered]@{ file = $latestAudit.FullName; size_bytes = $latestAudit.Length; last_write = $latestAudit.LastWriteTime.ToString('o') }
  } else { $null }
  logging_server = if ($latestUlf) {
    [ordered]@{ file = $latestUlf.FullName; size_bytes = $latestUlf.Length; last_write = $latestUlf.LastWriteTime.ToString('o') }
  } else { $null }
}
$out | ConvertTo-Json -Depth 6
'''
        raw = self.run_ps_json(ps, timeout=45)
        inst = raw.get("instrument_config") or {}
        model_code, model_label = infer_instrument_model(
            inst.get("instrument_size_raw"),
            inst.get("instrument_x_range_mm"),
        )
        inst["instrument_model_code"] = model_code
        inst["instrument_model"] = model_label
        raw["instrument_config"] = inst

        methods = raw.get("methods") or []
        carrier_methods = [
            m for m in methods
            if m.get("is_carrier") and int(m.get("duplicate_count") or 0) == 1
        ]
        result = {
            "schema_version": "oem_fluent_sim_probe_v1",
            "mode_policy": "simulation_only_enforced",
            "host": self.config.host,
            "probed_at_utc": datetime.now(timezone.utc).isoformat(),
            **raw,
            "method_count": len(methods),
            "carrier_methods": carrier_methods,
        }
        leaks = find_secret_leaks(result)
        if leaks:
            raise RuntimeError(f"Secret leak detected in probe output: {leaks}")
        return result

    def export_worktable(
        self,
        out_path: Path,
        workspace: str | None = None,
        method: str | None = None,
    ) -> dict[str, Any]:
        """Export a workspace using the simulator installation of the bridge."""
        if not workspace and not method:
            workspace = "auto"

        ws_arg = (workspace or "").replace("'", "''")
        method_arg = (method or "").replace("'", "''")

        ps = f'''
$ErrorActionPreference = 'Stop'
$wsArg = '{ws_arg}'
$methodArg = '{method_arg}'
$wsDir = 'C:\\ProgramData\\Tecan\\VisionX\\DataBase\\SystemSpecific\\Worktable\\Workspaces'
$dbDir = 'C:\\ProgramData\\Tecan\\VisionX\\DataBase\\UserSpecific'

$resolvedXwsp = $null
if ($methodArg) {{
  $hits = @()
  foreach ($f in (Get-ChildItem $dbDir -Filter '*.xmth')) {{
    $t = [System.IO.File]::ReadAllText($f.FullName, [System.Text.Encoding]::UTF8)
    if ($t -match '<ObjectName>(.*?)</ObjectName>' -and $matches[1].Trim() -eq $methodArg) {{
      $hits += [pscustomobject]@{{ path = $f.FullName; text = $t }}
    }}
  }}
  if ($hits.Count -ne 1) {{ throw "Expected unique method '$methodArg', found $($hits.Count)" }}
  $sref = ([regex]::Matches($hits[0].text, '<Reference>(.*?)</Reference>', 'Singleline') | ForEach-Object {{
    $b = $_.Groups[1].Value
    [pscustomobject]@{{
      guid = if ($b -match '<Guid>(.*?)</Guid>') {{ $matches[1].Trim() }} else {{ '' }}
      type = if ($b -match '<TypeId>(.*?)</TypeId>') {{ $matches[1].Trim() }} else {{ '' }}
    }}
  }}) | Where-Object {{ $_.type -eq 'Script' }} | Select-Object -First 1
  if (-not $sref) {{ throw "Method '$methodArg' has no Script reference" }}
  $st = [System.IO.File]::ReadAllText((Join-Path $dbDir ($sref.guid + '.xscr')), [System.Text.Encoding]::UTF8)
  $wsRef = ([regex]::Matches($st, '<Reference>(.*?)</Reference>', 'Singleline') | ForEach-Object {{
    $b = $_.Groups[1].Value
    [pscustomobject]@{{
      guid = if ($b -match '<Guid>(.*?)</Guid>') {{ $matches[1].Trim() }} else {{ '' }}
      type = if ($b -match '<TypeId>(.*?)</TypeId>') {{ $matches[1].Trim() }} else {{ '' }}
    }}
  }}) | Where-Object {{ $_.type -eq 'WorktableWorkspace' }} | Select-Object -First 1
  if (-not $wsRef) {{ throw "Method '$methodArg' script has no WorktableWorkspace reference" }}
  $resolvedXwsp = Join-Path $wsDir ($wsRef.guid + '.xwsp')
}} elseif ($wsArg -eq 'auto') {{
  $resolvedXwsp = 'auto'
}} elseif (Test-Path $wsArg) {{
  $resolvedXwsp = $wsArg
}} else {{
  foreach ($wf in (Get-ChildItem $wsDir -Filter '*.xwsp')) {{
    $wt = [System.IO.File]::ReadAllText($wf.FullName, [System.Text.Encoding]::UTF8)
    if ($wt -match '<ObjectName>(.*?)</ObjectName>' -and $matches[1].Trim() -eq $wsArg) {{
      $resolvedXwsp = $wf.FullName
      break
    }}
  }}
  if (-not $resolvedXwsp) {{
    $cand = Join-Path $wsDir ($wsArg + '.xwsp')
    if (Test-Path $cand) {{ $resolvedXwsp = $cand }}
  }}
}}
if (-not $resolvedXwsp) {{ throw "Workspace not found: $wsArg" }}

$pyExe = (Get-Command python, python3 -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source)
if (-not $pyExe) {{ throw 'Simulator Python unavailable' }}
$tmpJson = Join-Path $env:TEMP ('oem_wt_' + [guid]::NewGuid().ToString('N') + '.json')
try {{
  $cliOut = & $pyExe (Join-Path $env:FLUENT_SIM_BRIDGE_ROOT 'servers\\fluent-mcp\\core\\worktable.py') $resolvedXwsp $tmpJson 2>&1 | Out-String
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path $tmpJson)) {{
    throw "worktable.py failed (rc=$LASTEXITCODE): $cliOut"
  }}
  $bytes = [System.IO.File]::ReadAllBytes($tmpJson)
  $ms = [System.IO.MemoryStream]::new()
  $gz = [System.IO.Compression.GZipStream]::new($ms, [System.IO.Compression.CompressionLevel]::Optimal, $true)
  $gz.Write($bytes, 0, $bytes.Length)
  $gz.Close()
  $b64 = [Convert]::ToBase64String($ms.ToArray())
  $ms.Close()
  [ordered]@{{
    ok = $true
    resolved_xwsp = $resolvedXwsp
    worktable_py_stdout = $cliOut.Trim()
    raw_size_bytes = $bytes.Length
    gzip_b64 = $b64
  }} | ConvertTo-Json -Depth 3 -Compress
}} finally {{
  if (Test-Path $tmpJson) {{ Remove-Item $tmpJson -Force -ErrorAction SilentlyContinue }}
}}
'''
        resp = self.run_ps_json(ps, timeout=90)
        raw_bytes = gzip.decompress(base64.b64decode(resp["gzip_b64"]))
        parsed = json.loads(raw_bytes.decode("utf-8-sig"))
        if find_secret_leaks(parsed):
            raise RuntimeError("Refused sensitive worktable export.")
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw_bytes)
        meta = parsed.get("meta") or {}
        stats = meta.get("stats") or {}
        by_kind = stats.get("by_kind") or {}
        return {
            "schema_version": "oem_worktable_export_v1",
            "ok": True,
            "host": self.config.host,
            "resolved_xwsp": resp.get("resolved_xwsp"),
            "workspace_name": meta.get("workspace_name") or (stats.get("picker") or {}).get("workspace_name"),
            "node_count": stats.get("node_count"),
            "by_kind": by_kind,
            "raw_size_bytes": len(raw_bytes),
            "sha256": sha256_bytes(raw_bytes),
            "out_path": str(out_path.resolve()),
        }

    def _get_interactive_user(self) -> str:
        res = self.run_ps_json(
            "[ordered]@{ interactive_user = (Get-CimInstance Win32_ComputerSystem).UserName } | ConvertTo-Json -Compress",
            timeout=20,
        )
        user = str(res.get("interactive_user") or "").strip()
        if not user:
            raise RuntimeError("No interactive Windows desktop user found in Session 1.")
        return user

    def _run_session1_ps(
        self,
        inner_script: str,
        task_prefix: str = "OEMFluentS1",
        timeout_sec: int = 60,
        out_filename: str = "out.json",
    ) -> dict[str, Any]:
        """Run a short-lived script in Windows Session 1 and guarantee task + dir cleanup."""
        interactive_user = self._get_interactive_user()
        uid = uuid.uuid4().hex
        safe_prefix = re.sub(r"[^A-Za-z0-9_]", "_", task_prefix)[:20]
        task_name = f"{safe_prefix}_{uid}"[:60]
        remote_dir = rf"{REMOTE_RUNS_ROOT}\_{task_name}"
        # Publish the file only once it is closed. Otherwise the parent may
        # stop the job while the image/JSON is still being written.
        inner_script += "\n[IO.File]::Move('__OUTPATH__', '__FINALPATH__')\n"
        inner_script = inner_script.replace("__FINALPATH__", rf"{remote_dir}\{out_filename}")
        script_b64 = base64.b64encode(
            inner_script.replace("__OUTPATH__", rf"{remote_dir}\result.part").replace("__RUNDIR__", remote_dir).encode("utf-8-sig")
        ).decode("ascii")

        run_dir_esc = remote_dir.replace("'", "''")
        task_esc = task_name.replace("'", "''")
        user_esc = interactive_user.replace("'", "''")
        out_esc = out_filename.replace("'", "''")

        ps = f'''
$ErrorActionPreference = 'Stop'
$runDir = '{run_dir_esc}'
$taskName = '{task_esc}'
$interactiveUser = '{user_esc}'
$outPath = Join-Path $runDir '{out_esc}'
$scriptPath = Join-Path $runDir 'task.ps1'
$scriptB64 = '{script_b64}'
$timeoutSec = {int(timeout_sec)}
$taskCleaned = $false
$errMsg = $null
$payloadText = $null

$registered = $false
New-Item -ItemType Directory -Path $runDir -ErrorAction Stop | Out-Null
try {{
  [System.IO.File]::WriteAllBytes($scriptPath, [Convert]::FromBase64String($scriptB64))
  $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + $scriptPath + '"')
  $principal = New-ScheduledTaskPrincipal -UserId $interactiveUser -LogonType Interactive -RunLevel Highest
  $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds ($timeoutSec + 60))
  Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Settings $settings -ErrorAction Stop | Out-Null
  $registered = $true
  Start-ScheduledTask -TaskName $taskName

  $sw = [Diagnostics.Stopwatch]::StartNew()
  while ($sw.Elapsed.TotalSeconds -lt $timeoutSec -and -not (Test-Path $outPath)) {{
    Start-Sleep -Milliseconds 500
    # WMI can transiently fail during an OEM restart. Never interrupt a
    # restoring task on the basis of a failed status lookup.
    if ($sw.Elapsed.TotalSeconds -gt 4) {{
      try {{
        if ((Get-ScheduledTask -TaskName $taskName -ErrorAction Stop).State -eq 'Ready') {{ break }}
      }} catch {{ continue }}
    }}
  }}
  if (Test-Path $outPath) {{
    $payloadText = [System.IO.File]::ReadAllText($outPath, [System.Text.Encoding]::UTF8)
  }} else {{
    $errMsg = "Timed out after $timeoutSec s waiting for Session 1 output $outPath"
  }}
}} catch {{
  $errMsg = $_.Exception.Message
}} finally {{
  try {{
    if ($registered) {{
      if (-not $payloadText) {{ Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue }}
      Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction Stop
    }}
    $still = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    $taskCleaned = (-not [bool]$still)
  }} catch {{
    $taskCleaned = $false
  }}
  Remove-Item -LiteralPath $runDir -Recurse -Force -ErrorAction SilentlyContinue
}}

$parsed = $null
if ($payloadText) {{
  try {{ $parsed = $payloadText | ConvertFrom-Json }} catch {{ $errMsg = "Invalid Session 1 JSON: " + $_.Exception.Message }}
}}
[ordered]@{{
  ok = ([bool]$parsed -and -not $errMsg)
  error = $errMsg
  task_name = $taskName
  scheduled_task_cleaned = ($taskCleaned -and -not (Test-Path -LiteralPath $runDir))
  payload = $parsed
}} | ConvertTo-Json -Depth 10 -Compress
'''
        result = self.run_ps_json(ps, timeout=timeout_sec + 45)
        if not result.get("scheduled_task_cleaned"):
            raise RuntimeError(f"Interactive task cleanup could not be verified: {task_name}")
        return result

    @staticmethod
    def _infopad_uia_reader_ps_function() -> str:
        """Strictly read-only PowerShell UIA helper (ZERO clicks) for StatusBar + InfoPad."""
        # Only the guard's local PS builders are used. Its remote transport
        # targets a different machine and is never called by the simulator.
        # Never query password controls, including the inactive login template.
        status = guard.build_status_ps(0).replace(
            "    $parts = New-Object", "    if ($el.Current.IsPassword) {return}\n    $parts = New-Object"
        ).replace(
            "if (-not $texts.Contains($s))",
            r"if ($s -notmatch '(?i)^(?:password|user|login|passwd|credential)\s*:?\s*$' -and -not $texts.Contains($s))",
        )
        return ("function Get-FluentGuard {\n" + status
                + "\n}\n" + r'''
function Read-FluentInfoPadSnapshot {
  $gp = Get-FluentGuard | ConvertFrom-Json
  $procs = @(Get-CimInstance Win32_Process -Filter "Name='SystemSW.exe'" -ErrorAction Stop)
  $isSim = $procs.Count -eq 1 -and $procs[0].SessionId -eq 1 -and [string]$procs[0].CommandLine -match '(?i)^\s*(?:"(?:[^"\r\n]*[\\/])?SystemSW\.exe"|(?:[^\s"]*[\\/])?SystemSW\.exe)[ \t]+-sim\s*$'

  Add-Type -AssemblyName UIAutomationClient
  Add-Type -AssemblyName UIAutomationTypes
  $root = [System.Windows.Automation.AutomationElement]::RootElement
  $tc = [System.Windows.Automation.Condition]::TrueCondition
  $swp = Get-Process SystemSW -ErrorAction SilentlyContinue | Select-Object -First 1

  $statusBar = [ordered]@{
    instrument_mode_ui = ''
    mode_ui = ''
    build_ui = ''
    username_ui = ''
    system_status_ui = ''
    flavour_ui = ''
  }
  $tabs = @()
  $entries = @()
  $vxMessages = @()
  $openDialogs = @()
  $mountedTool = ''
  $windowFound = $false

  $infoPadRoot = $null
  if ($swp -and $isSim -and $swp.Id -eq $procs[0].ProcessId) {
    foreach ($w in $root.FindAll([System.Windows.Automation.TreeScope]::Children, $tc)) {
      try {
        if ($w.Current.ProcessId -ne $swp.Id) { continue }
        $wn = [string]$w.Current.Name
        if ($wn -match '^FluentControl(?:$| - )') {
          $windowFound = $true
          $all = $w.FindAll([System.Windows.Automation.TreeScope]::Descendants, $tc)
          $infoPadRoot = $null
          foreach ($e in $all) {
            try {
              $c = $e.Current
              $aid = [string]$c.AutomationId
              $nm = [string]$c.Name
              $ct = [string]$c.ControlType.ProgrammaticName
              if ($aid -eq 'InstrumentStatusLbl') { $statusBar.instrument_mode_ui = $nm }
              elseif ($aid -eq 'ModeLbl') { $statusBar.mode_ui = $nm }
              elseif ($aid -eq 'BuildLbl') { $statusBar.build_ui = $nm }
              elseif ($aid -eq 'UsernameLbl') { $statusBar.username_ui = $nm }
              elseif ($aid -eq 'SystemStatusLbl') { $statusBar.system_status_ui = $nm }
              elseif ($aid -eq 'SystemFlavourLbl') { $statusBar.flavour_ui = $nm }
              elseif ($aid -eq 'MountedToolDetail') { $mountedTool = $nm }
              elseif ($aid -eq 'ucInfoPad' -or (-not $infoPadRoot -and
                    ($aid -match '^(InfoPad|InfoPadControl|InfoPadView)$' -or $c.ClassName -match '^InfoPad'))) { $infoPadRoot = $e }
              if ($ct -eq 'ControlType.Text' -and $nm -match '^VX_') {
                if ($vxMessages -notcontains $nm) { $vxMessages += $nm }
              }
            } catch { }
          }

          if ($infoPadRoot) {
            $activeTabName = 'Infopad'
            $ipDesc = $infoPadRoot.FindAll([System.Windows.Automation.TreeScope]::Descendants, $tc)
            foreach ($ie in $ipDesc) {
              try {
                $ic = $ie.Current
                $ict = [string]$ic.ControlType.ProgrammaticName
                $inm = [string]$ic.Name
                $iaid = [string]$ic.AutomationId
                $icls = [string]$ic.ClassName
                if ($ict -eq 'ControlType.TabItem') {
                  $isSel = $false
                  try {
                    $selPat = $ie.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern)
                    $isSel = [bool]$selPat.Current.IsSelected
                  } catch { }
                  if ($isSel -and $inm) { $activeTabName = $inm }
                  $tabs += [ordered]@{ name = $inm; automation_id = $iaid; is_selected = $isSel }
                }
              } catch { }
            }
            foreach ($ie in $ipDesc) {
              try {
                $ic = $ie.Current
                $ict = [string]$ic.ControlType.ProgrammaticName
                $inm = [string]$ic.Name
                $iaid = [string]$ic.AutomationId
                $icls = [string]$ic.ClassName
                if ($ic.IsPassword) { continue }
                if ($ict -in @('ControlType.Text', 'ControlType.ListItem', 'ControlType.TreeItem', 'ControlType.DataItem', 'ControlType.Edit')) {
                  $valText = $inm
                  if (-not $valText) {
                    try {
                      $vp = $ie.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
                      $valText = [string]$vp.Current.Value
                    } catch { }
                  }
                  if ($valText -and $valText.Trim() -ne '') {
                    $entries += [ordered]@{
                      text = $valText.Trim()
                      tab = $activeTabName
                      source_control = ($ict + ':' + $icls)
                      automation_id = $iaid
                    }
                  }
                }
              } catch { }
            }
          }
        } elseif ($wn -and $wn -ne 'TouchTools') {
          $dTexts = @()
          try {
            foreach ($de in $w.FindAll([System.Windows.Automation.TreeScope]::Descendants, $tc)) {
              $dc = $de.Current
              $dct = [string]$dc.ControlType.ProgrammaticName
              $dnm = [string]$dc.Name
              if ($dc.IsPassword) { continue }
              if ($dct -in @('ControlType.Text', 'ControlType.ListItem', 'ControlType.Edit') -and $dnm -and $dnm.Trim() -ne '') {
                if ($dTexts -notcontains $dnm.Trim()) { $dTexts += $dnm.Trim() }
              }
            }
          } catch { }
          $openDialogs += [ordered]@{ window_name = $wn; texts = @($dTexts | Select-Object -First 40) }
        }
      } catch { }
    }
  }

  return [ordered]@{
    captured_at_utc = (Get-Date).ToUniversalTime().ToString('o')
    session_id = (Get-Process -Id $PID).SessionId
    window_found = $windowFound
    sim_process_verified = $isSim
    guard = $gp
    infopad_found = [bool]$infoPadRoot
    entries_truncated = ($entries.Count -gt 200)
    systemsw_pid = if ($swp) { $swp.Id } else { $null }
    status_bar = $statusBar
    mounted_tool_detail = $mountedTool
    tabs = $tabs
    entries = @($entries | Select-Object -First 200)
    vx_messages = $vxMessages
    open_dialogs = $openDialogs
  }
}
''')

    @staticmethod
    def _require_idle(snapshot: dict[str, Any], preset: str | None) -> None:
        bar = snapshot.get("status_bar") or {}
        assert_ui_simulated_mode(bar.get("instrument_mode_ui"), preset)
        if (not snapshot.get("sim_process_verified") or not snapshot.get("window_found")
                or not snapshot.get("scheduled_task_cleaned")
                or snapshot.get("guard_status") != "OK"
                or not re.fullmatch(r"(?:Mode:\s*)?EDIT", bar.get("mode_ui", ""), re.I)
                or any(t != "TouchTools" for t in snapshot.get("dialog_titles", []))):
            raise SimulationOnlyGuardError("Expected clean, idle FluentControl -sim in EDIT mode.")

    @staticmethod
    def _startup_ps() -> str:
        # Guard checks the entire UIA text, including control labels, before
        # acknowledging the observed research-use-only notice on this build.
        red = "|".join(f"(?:{pattern})" for pattern, _ in guard.RED_PATTERNS)
        return (r'''
function Confirm-ResearchNotice($status) {
  $windows = @($status.dialogs | Where-Object { $_.title -ne 'TouchTools' })
  if ($windows.Count -ne 1 -or $windows[0].title -ne 'Warning') { return $false }
  $notice = $windows[0]
  $body = ([string]$notice.body_text).Replace([string][char]13, '')
  $hash = [Security.Cryptography.SHA256]::Create()
  try {
    $digest = [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($body))).Replace('-', '')
  } finally { $hash.Dispose() }
  if ($notice.error_ids -notcontains 'VX_APPFR_019_002' -or $notice.buttons -notcontains 'OK' -or
      $body -notmatch 'This system has not been released for Clinical Diagnostics' -or $body -match '__RED__' -or
      $digest -ne '895a52aca7331cc58eaa7d13761810e2c2320391e28fd576589714d89f875a1b') { return $false }
  $reply = & {
__NOTICE__
  } | ConvertFrom-Json
  if (-not $reply.clicked) { throw 'Research-use notice not dismissed' }
  $script:noticeCount++
  return $true
}
function Start-FluentSim {
  if (Get-Process SystemSW -ErrorAction SilentlyContinue) { throw 'Unexpected SystemSW' }
  $exe = 'C:\Program Files (x86)\Tecan\FluentControl\SystemSW.exe'
  $child = Start-Process -FilePath $exe -ArgumentList '-sim' -WorkingDirectory (Split-Path $exe) -PassThru
  return Wait-FluentSim $child.Id
}
function Wait-FluentSim([int]$childId) {
  $deadline = (Get-Date).AddSeconds($startupTimeout)
  $continued = $false
  do {
    Start-Sleep -Seconds 2
    $p = @(Get-CimInstance Win32_Process -Filter "Name='SystemSW.exe'" -ErrorAction Stop)
    if ($p.Count -ne 1 -or $p[0].ProcessId -ne $childId -or $p[0].SessionId -ne 1 -or
        $p[0].ExecutablePath -ne 'C:\Program Files (x86)\Tecan\FluentControl\SystemSW.exe' -or
        [string]$p[0].CommandLine -notmatch '(?i)^\s*(?:"(?:[^"\r\n]*[\\/])?SystemSW\.exe"|(?:[^\s"]*[\\/])?SystemSW\.exe)[ \t]+-sim\s*$') { throw 'Invalid simulation process' }
    $status = Get-FluentGuard | ConvertFrom-Json
    if ($status.main_window_title -eq 'FluentControl') {
      Start-Sleep -Seconds 3
      $ui = Read-FluentInfoPadSnapshot
      if (-not $ui.sim_process_verified -or $ui.systemsw_pid -ne $childId) { throw 'Unexpected startup PID' }
      if ($ui.status_bar.instrument_mode_ui -notmatch '^Instrument Mode: Simulated \(') { continue }
      if (Confirm-ResearchNotice $ui.guard) { continue }
      if (@($ui.guard.dialogs | Where-Object {$_.title -ne 'TouchTools'}).Count) { throw 'Unexpected startup dialog' }
      if ($ui.status_bar.mode_ui -eq 'Mode: EDIT') { return $childId }
      continue
    }
    $touch = @($status.dialogs | Where-Object { $_.title -eq 'TouchTools' -and $_.buttons -contains 'Continue' })
    if (-not $continued -and $touch.Count -eq 1) {
      $body = [string]$touch[0].body_text
      if ($body.Trim().Length -lt 8 -or $body -match '__RED__' -or
          $body -notmatch 'FluentControl|Tecan|Start|Welcome|Simulation') { throw 'Unrecognized startup notice' }
      $click = & {
__CONTINUE__
      } | ConvertFrom-Json
      if (-not $click.clicked) { throw 'Startup failed' }
      $continued = $true
    }
  } while ((Get-Date) -lt $deadline)
  throw 'FluentControl startup timeout'
}
'''.replace("__RED__", red.replace("'", "''"))
            .replace("__NOTICE__", guard.build_click_dialog_ps("Warning", "OK", 2))
            .replace("__CONTINUE__", guard.build_click_dialog_ps("TouchTools", "Continue", 1)))

    def _ensure_sim_running(self, timeout_sec: int = 180) -> None:
        check = self.run_ps_json(
            r'''$p = @(Get-CimInstance Win32_Process -Filter "Name='SystemSW.exe'" -ErrorAction Stop)
[ordered]@{ count=$p.Count; sim=($p.Count -eq 1 -and $p[0].SessionId -eq 1 -and
  [string]$p[0].CommandLine -match '(?i)^\s*(?:"(?:[^"\r\n]*[\\/])?SystemSW\.exe"|(?:[^\s"]*[\\/])?SystemSW\.exe)[ \t]+-sim\s*$') } | ConvertTo-Json -Compress'''
        )
        if check.get("sim"):
            return
        if check.get("count") != 0:
            raise SimulationOnlyGuardError("Refusing to attach to non-simulation or ambiguous processes.")
        script = (self._infopad_uia_reader_ps_function() + self._startup_ps()
                  + f"\n$startupTimeout = {int(timeout_sec)}\n"
                  + "[ordered]@{pid=Start-FluentSim} | ConvertTo-Json | Set-Content '__OUTPATH__' -Encoding UTF8")
        res = self._run_session1_ps(script, "OEMFluentStart", timeout_sec + 20)
        if not (res.get("payload") or {}).get("pid"):
            raise RuntimeError("FluentControl -sim did not start.")

    def read_infopad(
        self,
        sim_config: str | None = None,
        timeout_sec: int = 45,
        capture_screenshot_path: Path | None = None,
        startup_timeout_sec: int = DEFAULT_STARTUP_TIMEOUT,
        allow_shared_workspace_switch: bool = False,
    ) -> dict[str, Any]:
        """Capture Session 1 UIA without clicks. A requested model change is separately guarded."""
        assert_not_real_lab_host(self.config.host)
        validated_cfg = validate_sim_config_name(sim_config)
        validate_shared_switch(validated_cfg, allow_shared_workspace_switch)
        if validated_cfg:
            with self.temporary_sim_config(
                validated_cfg, startup_timeout_sec=startup_timeout_sec,
                allow_shared_workspace_switch=allow_shared_workspace_switch,
            ) as cfg_state:
                snap = self._read_infopad_now(
                    timeout_sec=timeout_sec,
                    capture_screenshot_path=capture_screenshot_path,
                )
                assert_ui_simulated_mode(snap["status_bar"]["instrument_mode_ui"], validated_cfg)
            snap["sim_config_switch"] = dict(cfg_state)
            snap["system_config_restored_sha256_match"] = cfg_state["system_config_restored_sha256_match"]
            leaks = find_secret_leaks(snap)
            if leaks:
                raise RuntimeError(f"Secret leak detected in read_infopad output: {leaks}")
            return snap
        snap = self._read_infopad_now(
            timeout_sec=timeout_sec,
            capture_screenshot_path=capture_screenshot_path,
        )
        leaks = find_secret_leaks(snap)
        if leaks:
            raise RuntimeError(f"Secret leak detected in read_infopad output: {leaks}")
        return snap

    def _read_infopad_now(
        self,
        timeout_sec: int = 45,
        capture_screenshot_path: Path | None = None,
    ) -> dict[str, Any]:
        cap_flag = "$true" if capture_screenshot_path is not None else "$false"
        inner = (
            "$ErrorActionPreference = 'Continue'\n"
            + self._infopad_uia_reader_ps_function()
            + f'''
$snap = Read-FluentInfoPadSnapshot
$shotB64 = $null
if ({cap_flag}) {{
  try {{
    Add-Type -AssemblyName System.Drawing
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class WinCapRO {{
  [StructLayout(LayoutKind.Sequential)]
  public struct RECT {{ public int Left; public int Top; public int Right; public int Bottom; }}
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr hWnd, IntPtr hdcBlt, uint nFlags);
}}
"@ -ErrorAction SilentlyContinue
    try {{ [WinCapRO]::SetProcessDPIAware() | Out-Null }} catch {{ }}
    $swp = Get-Process SystemSW -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($swp -and $swp.MainWindowHandle -ne [IntPtr]::Zero) {{
      $rect = New-Object WinCapRO+RECT
      if ([WinCapRO]::GetWindowRect($swp.MainWindowHandle, [ref]$rect)) {{
        $w = $rect.Right - $rect.Left
        $h = $rect.Bottom - $rect.Top
        if ($w -gt 200 -and $h -gt 200) {{
          $bmp = New-Object System.Drawing.Bitmap($w, $h)
          $g = [System.Drawing.Graphics]::FromImage($bmp)
          $hdc = $g.GetHdc()
          $pwOk = [WinCapRO]::PrintWindow($swp.MainWindowHandle, $hdc, 2)
          $g.ReleaseHdc($hdc)
          if (-not $pwOk) {{ throw 'Window-only capture failed' }}
          $g.Dispose()
          $ms = New-Object System.IO.MemoryStream
          $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
          $bmp.Dispose()
          $shotB64 = [Convert]::ToBase64String($ms.ToArray())
          $ms.Dispose()
        }}
      }}
    }}
  }} catch {{ }}
}}
$snap['screenshot_b64'] = $shotB64
$snap | ConvertTo-Json -Depth 8 | Set-Content -Path '__OUTPATH__' -Encoding UTF8
'''
        )
        res = self._run_session1_ps(inner, task_prefix="OEMFluentInfoPad", timeout_sec=timeout_sec)
        payload = res.get("payload") or {}
        if not res.get("ok"):
            raise RuntimeError(f"Session 1 read_infopad failed: {res.get('error')}")
        shot_b64 = payload.pop("screenshot_b64", None)
        health = payload.pop("guard", {}) or {}
        if (not payload.get("sim_process_verified") or not payload.get("window_found")
                or payload.get("session_id") != 1
                or health.get("systemsw_pids") != [payload.get("systemsw_pid")]):
            raise SimulationOnlyGuardError("Expected a single Session 1 SystemSW -sim window.")
        assert_ui_simulated_mode((payload.get("status_bar") or {}).get("instrument_mode_ui"))
        payload.get("status_bar", {}).pop("username_ui", None)
        if find_secret_leaks(payload):
            raise RuntimeError("Refused sensitive InfoPad payload.")
        shot_saved: str | None = None
        if capture_screenshot_path is not None and shot_b64:
            dst = Path(capture_screenshot_path)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(base64.b64decode(shot_b64))
            shot_saved = str(dst.resolve())
        parsed = parse_infopad_snapshot(payload)
        parsed["host"] = self.config.host
        parsed["sim_process_verified"] = True
        parsed["ui_simulated_verified"] = True
        parsed["guard_status"] = guard.assess_post_action(health, health)["status"]
        parsed["dialog_titles"] = [d.get("title", "") for d in health.get("dialogs", [])]
        parsed["raw_uia"] = payload
        parsed["diagnostics"] = parse_infopad(parsed).summary
        parsed["session_id"] = payload.get("session_id")
        parsed["scheduled_task_cleaned"] = bool(res.get("scheduled_task_cleaned"))
        if shot_saved:
            parsed["screenshot_local_path"] = shot_saved
        return parsed

    def _config_backup(self, preset: str, *, allow_shared_workspace_switch: bool = False) -> dict[str, Any]:
        validate_shared_switch(preset, allow_shared_workspace_switch)
        meta = self.run_ps_json(rf'''
$ErrorActionPreference = 'Stop'
$sys = '{REMOTE_SYSTEM_CONFIG_PATH}'
$src = '{REMOTE_PRESET_CONFIG_DIR}\{preset}'
$original = '{REMOTE_PRESET_CONFIG_DIR}\{CONFIG_1080}'
foreach ($file in $sys,$src,$original) {{
  if ((Get-Item -LiteralPath $file).Attributes -band [IO.FileAttributes]::ReparsePoint) {{ throw 'Unexpected link' }}
}}
$sha = (Get-FileHash -LiteralPath $sys -Algorithm SHA256).Hash.ToLowerInvariant()
if ($sha -ne (Get-FileHash -LiteralPath $original).Hash) {{ throw 'Expected original 1080' }}
[ordered]@{{
  workspaces_present = @(Get-ChildItem -LiteralPath '{REMOTE_WORKSPACE_DIR}' -Force -File -Recurse -Filter '*.xwsp' -ErrorAction Stop | Select-Object -First 1).Count
  orig_b64 = [Convert]::ToBase64String([IO.File]::ReadAllBytes($sys))
  orig_sha256 = $sha
  preset_sha256 = (Get-FileHash -LiteralPath $src -Algorithm SHA256).Hash.ToLowerInvariant()
}} | ConvertTo-Json -Compress
''')
        backup = base64.b64decode(meta.pop("orig_b64"), validate=True)
        if not backup or sha256_bytes(backup) != meta.get("orig_sha256"):
            raise RuntimeError("Original system.config backup SHA-256 mismatch.")
        if not re.fullmatch(r"[0-9a-f]{64}", meta.get("preset_sha256", "")):
            raise RuntimeError("Missing preset hash.")
        # The demo selector also changes the shared datastore. A byte copy
        # of system.config alone cannot protect existing .xwsp files.
        present = meta.get("workspaces_present")
        if preset != CONFIG_1080 and not (
            type(present) is int and (present == 0 or (present == 1 and allow_shared_workspace_switch))
        ):
            raise SimulationOnlyGuardError(
                "Blocked preset switch. FluentControl migrates existing workspaces even in -sim. "
                "Use an empty isolated store or explicitly authorize the 780 snapshot and copy."
            )
        return {**meta, "backup": backup}

    def _switch_owner_ps(self, name: str, state: dict[str, Any], startup: int, lease: int) -> str:
        # The backup and try/finally owner live in Session 1, independently of
        # the SSH process. A lost connection cannot leave a permanent switch.
        directory = rf"{REMOTE_RUNS_ROOT}\{name}"
        shared = state.get("allow_shared_workspace_switch", False)
        validate_shared_switch(state["requested_preset"], shared)
        return (self._infopad_uia_reader_ps_function() + self._startup_ps()
                + (_shared_ps() if shared else "") + rf'''
$ErrorActionPreference = 'Stop'
$dir = '{directory}'
$sys = '{REMOTE_SYSTEM_CONFIG_PATH}'
$src = '{REMOTE_PRESET_CONFIG_DIR}\{state["requested_preset"]}'
$orig = '{state["orig_system_config_sha256"]}'
$target = '{state["target_preset_sha256"]}'
$wsDir = '{REMOTE_WORKSPACE_DIR}'
$shared = {'$true' if shared else '$false'}
$snapshot = '{REMOTE_BACKUPS_ROOT}\{name}'
$db = 'C:\ProgramData\Tecan\VisionX\DataBase'
$wl = 'C:\ProgramData\Tecan\VisionX\Worklists\NL_Carrier.gwl'
$parts = @(
  @{{key='workspaces';rel='SystemSpecific\Worktable\Workspaces';files=@(
    '{_site_id("BASE_WORKSPACE")}.xwsp', '{_site_id("WORKSPACE")}.xwsp')}},
  @{{key='methods';rel='UserSpecific';files=@('{_site_id("METHOD")}.xmth','{_site_id("SCRIPT")}.xscr')}}
)
$initialPid = {int(state["original_pid"])}
$startupTimeout = {int(startup)}
$lease = {int(lease)}
$task = '{name}'
''' + r'''

function Get-SimWindow([int]$expected) {
  $root = [System.Windows.Automation.AutomationElement]::RootElement
  $wins = @($root.FindAll([System.Windows.Automation.TreeScope]::Children,
            [System.Windows.Automation.Condition]::TrueCondition) | Where-Object {
    $_.Current.ProcessId -eq $expected -and $_.Current.Name -eq 'FluentControl'
  })
  if ($wins.Count -ne 1) { throw 'Expected one FluentControl window' }
  return $wins[0]
}
function Get-SimControls([int]$expected) {
  $main = Get-SimWindow $expected
  return $main.FindAll([System.Windows.Automation.TreeScope]::Descendants,
                       [System.Windows.Automation.Condition]::TrueCondition)
}
function Get-DemoCombo([int]$expected) {
  Get-SimControls $expected | Where-Object {
    $_.Current.AutomationId -eq 'ComboBoxConfiguration' -and $_.Current.IsEnabled -and
    -not $_.Current.IsOffscreen -and $_.Current.ControlType.ProgrammaticName -eq 'ControlType.ComboBox'
  }
}
function Open-DemoSelector([int]$expected) {
  $combo = @(Get-DemoCombo $expected)
  if (-not $combo.Count) {
    $menu = Get-SimControls $expected | Where-Object {
      $_.Current.AutomationId -eq 'Wpf_MainWindow_SettingsItem'
    } | Select-Object -First 1
    if (-not $menu) { throw 'Settings unavailable' }
    $expand = $menu.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern)
    try {
      foreach ($retry in 1..5) {
        if ($expand.Current.ExpandCollapseState -ne 'Expanded') { $expand.Expand() }
        Start-Sleep -Milliseconds 900
        $item = Get-SimControls $expected | Where-Object {
          $_.Current.AutomationId -eq 'Wpf_MainWindow_ConfigureSystemItem' -and
          $_.Current.Name -eq 'Configure System...' -and $_.Current.IsEnabled -and -not $_.Current.IsOffscreen
        } | Select-Object -First 1
        if ($item) { break }
      }
      if (-not $item) { throw 'Configuration menu unavailable' }
      $item.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
    } finally {
      if ($expand.Current.ExpandCollapseState -eq 'Expanded') { $expand.Collapse() }
    }
    foreach ($retry in 1..6) {
      Start-Sleep -Seconds 1
      $combo = @(Get-DemoCombo $expected)
      if ($combo.Count) { break }
    }
  }
  if ($combo.Count -ne 1) { throw 'Missing or ambiguous demo selector' }
  return $combo[0]
}
function Save-DemoSelection([int]$expected, [string]$stem) {
  # Save only the active configuration page. No Save All and no implicit
  # acceptance of the generic "There are unsaved items" shutdown question.
  $s = Read-FluentInfoPadSnapshot
  if (-not $s.sim_process_verified -or $s.systemsw_pid -ne $expected -or
      $s.status_bar.instrument_mode_ui -notmatch '^Instrument Mode: Simulated \(' -or
      $s.status_bar.mode_ui -ne 'Mode: EDIT' -or
      @($s.guard.dialogs | Where-Object {$_.title -ne 'TouchTools'}).Count) { throw 'Not a clean demo UI' }
  $controls = @(Get-SimControls $expected)
  $pages = @($controls | Where-Object {
    $_.Current.Name -eq 'Configure System' -and $_.Current.ControlType.ProgrammaticName -eq 'ControlType.TabItem'
  })
  if ($pages.Count -ne 1 -or -not $pages[0].GetCurrentPattern(
       [System.Windows.Automation.SelectionItemPattern]::Pattern).Current.IsSelected) { throw 'Wrong settings tab' }
  $boxes = @(Get-DemoCombo $expected)
  if ($boxes.Count -ne 1) { throw 'Selector changed' }
  $chosen = @($boxes[0].GetCurrentPattern([System.Windows.Automation.SelectionPattern]::Pattern).Current.GetSelection())
  if ($chosen.Count -ne 1 -or $chosen[0].Current.Name -ne $stem) { throw 'Changed demo choice' }
  $save = @($controls | Where-Object {
    $_.Current.AutomationId -eq 'ApplyButton' -and $_.Current.Name -eq 'Save' -and
    $_.Current.ControlType.ProgrammaticName -eq 'ControlType.Button' -and -not $_.Current.IsOffscreen
  })
  if ($save.Count -ne 1) { throw 'Missing single page Save' }
  if ($save[0].Current.IsEnabled) {
    $save[0].GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
    Start-Sleep -Seconds 3
    $g = Get-FluentGuard | ConvertFrom-Json
    if ($g.systemsw_pids[0] -ne $expected) { throw 'SystemSW changed during Save' }
    $ask = @($g.dialogs | Where-Object { $_.title -ne 'TouchTools' })
    if (-not $ask.Count) { return }
    if ($ask.Count -ne 1 -or $ask[0].title -ne 'Information' -or $ask[0].buttons -notcontains 'Yes' -or
        $ask[0].error_ids -notcontains 'VX_APPFR_001_062') { throw 'Unexpected dialog after demo save' }
    $body = ([string]$ask[0].body_text).Replace([string][char]13, '')
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
      $digest = [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($body))).Replace('-', '')
    } finally { $hash.Dispose() }
    if ($body -notmatch 'The configuration change requires a restart.' -or
        $digest -ne '48fd8901812dc162f3df3c3edacc44cc89baade7ed0b5e5bf91f26b2f3b3244b') {
      throw 'Unrecognized restart confirmation'
    }
    $reply = & {
__RESTART_ACK__
    } | ConvertFrom-Json
    if (-not $reply.clicked) { throw 'Restart confirmation failed' }
    # On 3.7.12.125 Yes can launch a new SystemSW -sim immediately. Only
    # this exact, guard-verified OEM restart may hand off to a new PID.
    $script:restartAck = $true

  }
}
function Set-DemoPreset([int]$expected, [string]$stem) {
  # FluentControl 3.7 re-applies the remembered demo configuration at startup.
  # Use only the built-in simulation selector, never its neighbouring hardware control.
  $s = Read-FluentInfoPadSnapshot
  if (-not $s.sim_process_verified -or $s.systemsw_pid -ne $expected -or
      $s.status_bar.instrument_mode_ui -notmatch '^Instrument Mode: Simulated \([A-Za-z0-9_.-]+\)$' -or
      $s.status_bar.mode_ui -ne 'Mode: EDIT' -or
      @($s.guard.dialogs | Where-Object { $_.title -ne 'TouchTools' }).Count) { throw 'Not idle in simulation' }
  $box = Open-DemoSelector $expected
  $select = $box.GetCurrentPattern([System.Windows.Automation.SelectionPattern]::Pattern)
  $popup = $box.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern)
  $popup.Expand()
  try {
    Start-Sleep -Milliseconds 500
    $choice = @($box.FindAll([System.Windows.Automation.TreeScope]::Descendants,
                  [System.Windows.Automation.Condition]::TrueCondition) | Where-Object {
      $_.Current.Name -eq $stem -and $_.Current.ControlType.ProgrammaticName -eq 'ControlType.ListItem'
    })
    if ($choice.Count -ne 1) { throw 'Expected one exact demo choice' }
    $choice[0].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  } finally {
    if ($popup.Current.ExpandCollapseState -eq 'Expanded') { $popup.Collapse() }
  }
  Start-Sleep -Milliseconds 800
  $chosen = @($select.Current.GetSelection())
  if ($chosen.Count -ne 1 -or $chosen[0].Current.Name -ne $stem) { throw 'Wrong demo selection' }
  $buttons = @(Get-SimControls $expected | Where-Object {
    $_.Current.Name -eq 'Switch to demo mode' -and $_.Current.ControlType.ProgrammaticName -eq 'ControlType.Button' -and
    $_.Current.IsEnabled -and -not $_.Current.IsOffscreen
  })
  if ($buttons.Count -ne 1) { throw 'Missing exact demo action' }
  $buttons[0].GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
  $until = (Get-Date).AddSeconds(25)
  do {
    Start-Sleep -Seconds 1
    $g = Get-FluentGuard | ConvertFrom-Json
    if ($g.systemsw_pids.Count -ne 1 -or $g.systemsw_pids[0] -ne $expected) { throw 'Demo PID changed' }
    $windows = @($g.dialogs | Where-Object { $_.title -ne 'TouchTools' })
    if (-not $windows.Count) { continue }
    if ($windows.Count -ne 1 -or $windows[0].title -ne 'Information' -or
        $windows[0].buttons -notcontains 'OK') { throw 'Unexpected demo dialog' }
    $body = ([string]$windows[0].body_text).Replace([string][char]13, '')
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
      $digest = [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($body))).Replace('-', '')
    } finally { $hash.Dispose() }
    if ($body -notmatch 'GeneralPage_SimulationConfiguration_SwitchToDemo' -or
        $body -notmatch 'FluentControl is reset to demo mode on next restart' -or
        $digest -ne '7c8a90c21e9f320a554ee84d5a2e70ecf311a0ecfd55bfaf294738f44a82a221') {
      throw 'Unrecognized demo confirmation'
    }
    $reply = & {
__DEMO_ACK__
    } | ConvertFrom-Json
    $post = Get-FluentGuard | ConvertFrom-Json
    if (-not $reply.clicked -or $post.systemsw_pids[0] -ne $expected -or
        @($post.dialogs | Where-Object { $_.title -ne 'TouchTools' }).Count) { throw 'Demo acknowledgement failed' }
    Save-DemoSelection $expected $stem
    return
  } while ((Get-Date) -lt $until)
  throw 'Missing next-restart notice'
}
$backup = Join-Path $dir 'original.bin'
$staged = Join-Path $dir 'staged.bin'
$release = Join-Path $dir 'release'
$ready = Join-Path $dir 'active.json'
$done = Join-Path $dir 'restored.json'
$lockPath = Join-Path (Split-Path $dir) 'config-switch.lock'
function Hash-File($path) { (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant() }
function Publish-Result($path,$obj) {
  [IO.File]::WriteAllText("$path.tmp", (ConvertTo-Json -InputObject $obj -Depth 8 -Compress))
  [IO.File]::Move("$path.tmp",$path)
}
function Stop-FluentSim([int]$expected) {
  $procs = @(Get-CimInstance Win32_Process -Filter "Name='SystemSW.exe'" -ErrorAction Stop)
  if ($procs.Count -eq 0) { return }
  if ($procs.Count -ne 1 -or $procs[0].SessionId -ne 1 -or
      ($expected -and $procs[0].ProcessId -ne $expected) -or
      [string]$procs[0].CommandLine -notmatch '(?i)^\s*(?:"(?:[^"\r\n]*[\\/])?SystemSW\.exe"|(?:[^\s"]*[\\/])?SystemSW\.exe)[ \t]+-sim\s*$') { throw 'Foreign process' }
  $proc = Get-Process -Id $procs[0].ProcessId
  foreach ($attempt in 1..3) {
    if ($proc.HasExited) { break }
    $g = Get-FluentGuard | ConvertFrom-Json
    if (@($g.dialogs | Where-Object { $_.title -ne 'TouchTools' }).Count) { throw 'Unexpected shutdown dialog' }
    $win = Get-SimWindow $proc.Id
    $win.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
    if ($proc.WaitForExit(15000)) { break }
  }
  if (-not $proc.HasExited) { throw 'Graceful simulation shutdown timed out' }
  Start-Sleep -Seconds 2
}
function Set-ActiveCopy($source, $sha) {
  [IO.File]::Copy($source,$staged,$true)
  if ((Hash-File $staged) -ne $sha) { throw 'Staging hash mismatch' }
  $discard = Join-Path $dir ([guid]::NewGuid().ToString('N') + '.bin')
  [IO.File]::Replace($staged,$sys,$discard,$true)
  if ((Hash-File $sys) -ne $sha) { throw 'Active hash mismatch' }
}
function Invoke-DemoSwitch([int]$expected, [string]$stem, $file, $digest) {
  $script:restartAck = $false
  $next = 0
  $since = Get-Date
  Set-DemoPreset $expected $stem
  if ($script:restartAck) {
    $until = (Get-Date).AddSeconds(45)
    do {
      $p = @(Get-CimInstance Win32_Process -Filter "Name='SystemSW.exe'" -ErrorAction Stop)
      # Acknowledged OEM restarts can launch the replacement before the old
      # process exits. Wait without touching either window during that overlap.
      if ($p.Count -gt 2 -or ($p.Count -eq 2 -and $p.ProcessId -notcontains $expected)) {
        throw 'Ambiguous restart'
      }
      foreach ($candidate in $p) {
        if ($candidate.SessionId -ne 1 -or
            $candidate.ExecutablePath -ne 'C:\Program Files (x86)\Tecan\FluentControl\SystemSW.exe' -or
            [string]$candidate.CommandLine -notmatch '(?i)^\s*(?:"(?:[^"\r\n]*[\\/])?SystemSW\.exe"|(?:[^\s"]*[\\/])?SystemSW\.exe)[ \t]+-sim\s*$') { throw 'Foreign process' }
      }
      if ($p.Count -eq 1 -and $p[0].ProcessId -ne $expected) {
        if ($p[0].CreationDate -lt $since) { throw 'Stale PID' }
        $next = Wait-FluentSim $p[0].ProcessId
        break
      }
      Start-Sleep -Milliseconds 800
    } while ((Get-Date) -lt $until)
  }
  if (-not $next) {
    Stop-FluentSim $expected
    if ((Hash-File $sys) -notin @($orig,$target)) { throw 'Unexpected active config' }
    Set-ActiveCopy $file $digest
    $next = Start-FluentSim
  }
  $ui = Read-FluentInfoPadSnapshot
  if (-not $ui.sim_process_verified -or $ui.systemsw_pid -ne $next -or
      $ui.status_bar.instrument_mode_ui -ne "Instrument Mode: Simulated ($stem)" -or
      $ui.status_bar.mode_ui -ne 'Mode: EDIT' -or (Hash-File $sys) -ne $digest -or
      @($ui.guard.dialogs | Where-Object { $_.title -ne 'TouchTools' }).Count) { throw 'Restart guard failed' }
  return $next
}
$result = [ordered]@{restored_sha256=$null; preset_sha256=$null; restarted_pid=$null; phase='lock'; expired=$false}
$locked = $null
$armed = $false
$activePid = 0
try {
  $locked = [IO.File]::Open($lockPath,'CreateNew','ReadWrite','None')
  $result.phase = 'backup'
  if ((Hash-File $sys) -ne $orig -or (Hash-File $src) -ne $target) { throw 'Files changed' }
  [IO.File]::Copy($sys,$backup,$false)
  if ((Hash-File $backup) -ne $orig) { throw 'Bad backup' }
  $before = Read-FluentInfoPadSnapshot
  if (-not $before.sim_process_verified -or $before.systemsw_pid -ne $initialPid -or
      $before.status_bar.mode_ui -notmatch '^(Mode:\s*)?EDIT$' -or
      $before.status_bar.instrument_mode_ui -notmatch '^(Instrument Mode:\s*)?Simulated\s*\(1080_liqFCA_MCA_RGA\)$') {
    throw 'Original mode changed'
  }
  $result.phase = 'check-workspaces'
  if ($shared) {
    if (([string]$before.status_bar.build_ui).Trim() -ne 'Build: 3.7.12.125' -or
        @($before.guard.dialogs | Where-Object {$_.title -ne 'TouchTools'}).Count) { throw 'Unexpected original UI' }
    $result.phase = 'quiesce'
    $initialWorkspaces = Get-TreeFingerprint $wsDir
    $initialMethods = Get-TreeFingerprint "$db\UserSpecific"
    Stop-FluentSim $initialPid
    $armed = $true
    $result.phase = 'snapshot'
    # A snapshot with SystemSW open includes its "unclean exit" marker.
    # No demo selector is opened until a closed database is backed up.
    $result.snapshot = Save-OemSnapshot
    if ($result.snapshot.workspaces.sha256 -ne $initialWorkspaces.sha256 -or
        $result.snapshot.methods.sha256 -ne $initialMethods.sha256) { throw 'Catalog changed during shutdown' }
    $null = Test-OemCatalogs
  } elseif (@(Get-ChildItem -LiteralPath $wsDir -Force -File -Recurse -Filter '*.xwsp' -ErrorAction Stop | Select-Object -First 1).Count) {
    throw 'Existing workspaces would be migrated'
  }
  $armed = $true
  $activePid = $initialPid
  if ($shared) {
    $result.phase = 'isolate'
    $activePid = 0
    Mount-SimCopies
    $result.phase = 'isolated-startup'
    $activePid = Start-FluentSim
    $isolated = Read-FluentInfoPadSnapshot
    if (-not $isolated.sim_process_verified -or $isolated.systemsw_pid -ne $activePid -or
        $isolated.status_bar.instrument_mode_ui -ne 'Instrument Mode: Simulated (1080_liqFCA_MCA_RGA)' -or
        $isolated.status_bar.mode_ui -ne 'Mode: EDIT') { throw 'Invalid isolated startup' }
    $result.isolated_pid = $activePid
  }
  $result.phase = 'check-selector'
  $box = Open-DemoSelector $activePid
  $selection = @($box.GetCurrentPattern([System.Windows.Automation.SelectionPattern]::Pattern).Current.GetSelection())
  if ($selection.Count -ne 1 -or $selection[0].Current.Name -ne '1080_liqFCA_MCA_RGA') {
    throw 'Original demo selection differs'
  }
  if ((Hash-File $sys) -ne $orig) { throw 'Active config changed' }
  $result.phase = 'demo-selection'
  $activePid = Invoke-DemoSwitch $activePid ([IO.Path]::GetFileNameWithoutExtension($src)) $src $target
  $result.phase = 'mode-check'
  $startupUi = Read-FluentInfoPadSnapshot
  $requestedStem = [IO.Path]::GetFileNameWithoutExtension($src)
  if (([string]$startupUi.status_bar.build_ui).Trim() -ne 'Build: 3.7.12.125' -or
      $startupUi.status_bar.instrument_mode_ui -ne "Instrument Mode: Simulated ($requestedStem)" -or
      $startupUi.systemsw_pid -ne $activePid) { throw 'Selected UI mismatch' }
  if ((Hash-File $sys) -ne $target) { throw 'Selected file mismatch' }
  $result.phase = 'active'
  Publish-Result $ready ([ordered]@{active_sha256=(Hash-File $sys); backup_sha256=(Hash-File $backup)
    pid=$activePid; isolated=$result.isolated; snapshot=$result.snapshot})
  $deadline = (Get-Date).AddSeconds($lease)
  while (-not (Test-Path -LiteralPath $release) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 500 }
  $result.expired = -not (Test-Path -LiteralPath $release)
} catch {
  $result.failed_phase = $result.phase
  $result.failure_type = $_.Exception.GetType().Name
  $result.failure_line = $_.InvocationInfo.ScriptLineNumber
  $result.dialog_ids = @((Get-FluentGuard | ConvertFrom-Json).dialogs | ForEach-Object { $_.error_ids })
  try { Publish-Result (Join-Path $dir 'switch_failed.json') $result } catch { }
} finally {
  try {
    if ($armed) {
      $result.phase = 'reverse'
      $current = @(Get-CimInstance Win32_Process -Filter "Name='SystemSW.exe'" -ErrorAction Stop)
      if ($current.Count -gt 1) { throw 'Ambiguous rollback PID' }
      if ($current.Count) {
        $activePid = $current[0].ProcessId
        $currentUi = Read-FluentInfoPadSnapshot
        if (-not $currentUi.sim_process_verified -or $currentUi.systemsw_pid -ne $activePid -or
            $currentUi.status_bar.mode_ui -ne 'Mode: EDIT' -or
            @($currentUi.guard.dialogs | Where-Object { $_.title -ne 'TouchTools' }).Count) {
          throw 'Unsafe rollback UI'
        }
        if ($currentUi.status_bar.instrument_mode_ui -eq 'Instrument Mode: Simulated (780_liqFCA_MCA_RGA)') {
          # Reverse migration must also run entirely against the disposable store.
          $activePid = Invoke-DemoSwitch $activePid '1080_liqFCA_MCA_RGA' $backup $orig
          $result.reverse_pid = $activePid
        } elseif ($currentUi.status_bar.instrument_mode_ui -ne 'Instrument Mode: Simulated (1080_liqFCA_MCA_RGA)') {
          throw 'Unexpected current mode'
        }
        Stop-FluentSim $activePid
      }
      if (Get-Process SystemSW -ErrorAction SilentlyContinue) { throw 'Unclosed simulation' }
      if ((Hash-File $sys) -notin @($orig, $target)) { throw 'Unrecognized config on restore' }
      if ((Hash-File $sys) -ne $orig) { Set-ActiveCopy $backup $orig }
      $result.restored_sha256 = Hash-File $sys
      $result.phase = 'restore'
      if ($shared -and $result.snapshot) { Restore-OemCatalogs }
      if ($result.restored_sha256 -ne $orig) { throw 'Wrong original SHA' }
      $result.phase = 'postflight'
      $result.restarted_pid = Start-FluentSim
      $finalUi = Read-FluentInfoPadSnapshot
      if (-not $finalUi.sim_process_verified -or $finalUi.systemsw_pid -ne $result.restarted_pid -or
          $finalUi.status_bar.instrument_mode_ui -ne 'Instrument Mode: Simulated (1080_liqFCA_MCA_RGA)' -or
          $finalUi.status_bar.mode_ui -ne 'Mode: EDIT') { throw 'Original UI mismatch' }
      if ($shared -and $result.snapshot) {
        $result.postflight = Test-OemCatalogs
        $result.postflight.database = $result.restored_catalogs.database
        $result.postflight.working_copy = $result.working_copy
        $result.postflight.database_check = 'closed before 1080 restart'
        $result.postflight.catalog_check = 'live after 1080 restart'
        $result.postflight.worklist_sha256 = Hash-File $wl
        $result.postflight.live_database = Get-TreeFingerprint $db "$dir\live.sha256"
        $closed = [IO.File]::ReadAllLines("$dir\closed.sha256")
        $live = [IO.File]::ReadAllLines("$dir\live.sha256")
        if ($closed.Count -ne $live.Count) { throw 'Database entry count changed' }
        $changed = @()
        for ($i = 0; $i -lt $closed.Count; $i++) {
          if ($closed[$i] -ceq $live[$i]) { continue }
          if ($closed[$i].Length -lt 66 -or $closed[$i].Substring(64) -cne $live[$i].Substring(64)) {
            throw 'Database path changed'
          }
          $changed += $closed[$i].Substring(65)
        }
        $result.postflight.changed_on_startup = $changed
        foreach ($relative in $changed) {
          if ($relative -ne '.svn\wc.db') { Test-StartupMetadata $relative }
        }
        $result.postflight.startup_metadata_verified = $true
      }
    }
    $result.preset_sha256 = Hash-File $src
    $result.restored_sha256 = Hash-File $sys
  } catch {
    $result.restore_failed = $true
    $result.restore_failure_line = $_.InvocationInfo.ScriptLineNumber
    $result.restore_failure_type = $_.Exception.GetType().Name
    # Also cover a partially completed directory swap. Never swap behind a
    # running process or discard the held originals when shutdown was blocked.
    if ($shared -and $result.snapshot -and -not (Get-Process SystemSW -ErrorAction SilentlyContinue)) {
      try { Restore-OemCatalogs } catch { $result.catalog_restore_failed = $true }
    }
  } finally {
    if ($locked) {
      $locked.Dispose()
      Remove-Item -LiteralPath $lockPath -Force
    }
    $result.research_notices = [int]$script:noticeCount
    Publish-Result $done $result
    if ($result.expired -and $result.restored_sha256 -eq $orig -and $result.restarted_pid -and -not $result.restore_failed) {
      Unregister-ScheduledTask -TaskName $task -Confirm:$false
      Remove-Item -LiteralPath $dir -Recurse -Force
    }
  }
}
'''.replace("__DEMO_ACK__", guard.build_click_dialog_ps("Information", "OK", 2))
            .replace("__RESTART_ACK__", guard.build_click_dialog_ps("Information", "Yes", 3)))

    def _begin_switch(self, name: str, state: dict[str, Any], startup: int, lease: int) -> dict[str, Any]:
        script = self._switch_owner_ps(name, state, startup, lease)
        return self._start_owner(name, script, startup, lease)

    def _start_owner(self, name: str, script: str, startup: int, lease: int) -> dict[str, Any]:
        if not re.fullmatch(r"OEMFluentConfig_[a-f0-9]{32}", name):
            raise SimulationOnlyGuardError("Invalid simulation owner.")
        directory = rf"{REMOTE_RUNS_ROOT}\{name}"
        encoded = base64.b64encode(script.encode("utf-8-sig")).decode("ascii")
        return self.run_ps_json(rf'''
$ErrorActionPreference = 'Stop'
$dir = '{directory}'
$taskName = '{name}'
$user = (Get-CimInstance Win32_ComputerSystem).UserName
$path = Join-Path $dir 'owner.ps1'
New-Item -ItemType Directory -Path $dir -ErrorAction Stop | Out-Null
$registered = $false
try {{
  [IO.File]::WriteAllBytes($path, [Convert]::FromBase64String('{encoded}'))
  $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -WindowStyle Hidden -File "' + $path + '"')
  $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
  $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds {int(lease + 5 * startup + 900)})
  Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Settings $settings -ErrorAction Stop | Out-Null
  $registered = $true
  Start-ScheduledTask -TaskName $taskName
}} catch {{
  if (-not $registered) {{ Remove-Item -LiteralPath $dir -Recurse -Force }}
  throw
}}
$end = (Get-Date).AddSeconds({int(2 * startup + 420)})
$ready = Join-Path $dir 'active.json'
while ((Get-Date) -lt $end -and -not (Test-Path $ready) -and -not (Test-Path "$dir\restored.json")) {{
  Start-Sleep -Milliseconds 500
  if (Test-Path "$dir\switch_failed.json") {{ break }}
  try {{
    if ((Get-ScheduledTask -TaskName $taskName -ErrorAction Stop).State -eq 'Ready' -and
        (Get-ScheduledTaskInfo -TaskName $taskName -ErrorAction Stop).LastTaskResult -ne 267011) {{ break }}
  }} catch {{ continue }}
}}
if (Test-Path $ready) {{ [IO.File]::ReadAllText($ready) }} else {{ '{{"active":false}}' }}
''', timeout=2 * startup + 460)

    def _end_switch(self, name: str, expected_sha: str, startup: int) -> dict[str, Any]:
        return self.run_ps_json(rf'''
$ErrorActionPreference = 'Stop'
$dir = '{REMOTE_RUNS_ROOT}\{name}'
$done = Join-Path $dir 'restored.json'
$task = '{name}'
$sys = '{REMOTE_SYSTEM_CONFIG_PATH}'
if (Test-Path $dir) {{ [IO.File]::WriteAllText("$dir\release",'release') }}
$end = (Get-Date).AddSeconds({3 * int(startup) + 240})
while ((Get-Date) -lt $end -and (Test-Path $dir) -and -not (Test-Path $done)) {{
  Start-Sleep -Milliseconds 500
  try {{ $current = Get-ScheduledTask -TaskName $task -ErrorAction Stop }} catch {{ continue }}
  if ($current.State -eq 'Ready') {{ break }}
}}
if (Test-Path $done) {{ $r = [IO.File]::ReadAllText($done) | ConvertFrom-Json -AsHashtable }}
else {{ $r = @{{missing_result=$true}} }}
$r.final_sha256 = (Get-FileHash -LiteralPath $sys -Algorithm SHA256).Hash.ToLowerInvariant()
if ($r.final_sha256 -eq '{expected_sha}' -and ((Test-Path $done) -or
    (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue).State -ne 'Running')) {{
  if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) {{
    Unregister-ScheduledTask -TaskName $task -Confirm:$false
  }}
  if ((Test-Path $dir) -and -not $r.restore_failed) {{ Remove-Item -LiteralPath $dir -Recurse -Force }}
}}
$r.remaining_tasks = @(Get-ScheduledTask | Where-Object {{ $_.TaskName -eq $task }} | Select-Object -ExpandProperty TaskName)
$r.backup_cleaned = -not (Test-Path -LiteralPath $dir)
$r | ConvertTo-Json -Depth 8 -Compress
''', timeout=3 * startup + 270)

    def _recover_config(self, name: str, meta: dict[str, Any], startup: int) -> None:
        # Last resort if the Windows rollback task itself failed. Never race
        # another owner or write through a changed path.
        original = meta["orig_sha256"]
        if sha256_bytes(meta["backup"]) != original:
            raise RuntimeError("Corrupt in-memory backup.")
        data = base64.b64encode(meta["backup"]).decode("ascii")
        settled = self.run_ps_json(rf'''
$ErrorActionPreference = 'Stop'
$dir = '{REMOTE_RUNS_ROOT}\{name}'
$sys = '{REMOTE_SYSTEM_CONFIG_PATH}'
if ((Test-Path '{REMOTE_RUNS_ROOT}\config-switch.lock') -or
    (Get-ScheduledTask -TaskName '{name}' -ErrorAction SilentlyContinue).State -eq 'Running') {{
  throw 'Config still owned'
}}
if ((Get-Item -LiteralPath $sys).Attributes -band [IO.FileAttributes]::ReparsePoint) {{ throw 'Unexpected link' }}
$procs = @(Get-CimInstance Win32_Process -Filter "Name='SystemSW.exe'")
if ($procs.Count -gt 1) {{ throw 'Unexpected SystemSW' }}
foreach ($p in $procs) {{
  if ($p.SessionId -ne 1 -or [string]$p.CommandLine -notmatch '(?i)^\s*(?:"(?:[^"\r\n]*[\\/])?SystemSW\.exe"|(?:[^\s"]*[\\/])?SystemSW\.exe)[ \t]+-sim\s*$') {{ throw 'Non-sim' }}
  $gp = Get-Process -Id $p.ProcessId
  $null = $gp.CloseMainWindow()
  if (-not $gp.WaitForExit(90000)) {{ throw 'Still running' }}
}}
$staged = Join-Path $dir ([guid]::NewGuid().ToString('N') + '.restore')
$discard = Join-Path $dir ([guid]::NewGuid().ToString('N') + '.discard')
[IO.File]::WriteAllBytes($staged,[Convert]::FromBase64String('{data}'))
if ((Get-FileHash -LiteralPath $staged).Hash -ne '{original}') {{ throw 'Corrupt staged backup' }}
[IO.File]::Replace($staged,$sys,$discard,$true)
$sha = (Get-FileHash -LiteralPath $sys).Hash.ToLowerInvariant()
if ($sha -eq '{original}') {{
  if (Get-ScheduledTask -TaskName '{name}' -ErrorAction SilentlyContinue) {{
    Unregister-ScheduledTask -TaskName '{name}' -Confirm:$false
  }}
  if (Test-Path $dir) {{ Remove-Item -LiteralPath $dir -Recurse -Force }}
}}
[ordered]@{{ restored_sha256=$sha; backup_cleaned=(-not (Test-Path -LiteralPath $dir));
              task_cleaned=(-not (Get-ScheduledTask -TaskName '{name}' -ErrorAction SilentlyContinue)) }} | ConvertTo-Json -Compress
''', timeout=120)
        if settled.get("restored_sha256") != original:
            raise RuntimeError("CRITICAL: system.config restore SHA-256 mismatch.")
        self._ensure_sim_running(startup)
        self._require_idle(self._read_infopad_now(), CONFIG_1080)
        if not settled.get("backup_cleaned") or not settled.get("task_cleaned"):
            raise RuntimeError("Rollback task or temporary backup cleanup incomplete.")

    @contextmanager
    def temporary_sim_config(
        self, sim_config: str, startup_timeout_sec: int = DEFAULT_STARTUP_TIMEOUT, *, lease_sec: int = 900,
        recovery_evidence: dict[str, Any] | None = None,
        allow_shared_workspace_switch: bool = False,
    ) -> Iterator[dict[str, Any]]:
        """Double finally: release locally even on interruption, restore on the host even on disconnect."""
        assert_not_real_lab_host(self.config.host)
        preset = validate_sim_config_name(sim_config)
        validate_shared_switch(preset, allow_shared_workspace_switch)
        if not preset or startup_timeout_sec <= 0 or lease_sec <= 0:
            raise ValueError("A preset filename and positive startup timeout are required.")
        if allow_shared_workspace_switch:
            # Do not launch an unknown remembered preset against the live catalog.
            meta = self._config_backup(preset, allow_shared_workspace_switch=True)
        else:
            meta = self._config_backup(preset)
            self._ensure_sim_running(startup_timeout_sec)
        initial = self._read_infopad_now()
        self._require_idle(initial, CONFIG_1080)
        original = meta["orig_sha256"]
        target = meta["preset_sha256"]
        owner = "OEMFluentConfig_" + uuid.uuid4().hex
        state = {
            "allow_shared_workspace_switch": allow_shared_workspace_switch,
            "requested_preset": preset, "expected_config_stem": preset[:-7],
            "original_pid": initial["systemsw_pid"], "orig_system_config_sha256": original,
            "target_preset_sha256": target, "switched": False, "restored": False,
            "system_config_restored_exact": False, "system_config_restored_sha256_match": False,
        }
        if preset == CONFIG_1080:
            if original != target:
                raise SimulationOnlyGuardError("Original 1080 preset mismatch.")
            # An explicit request for the active 1080 needs no selector, writes or restart.
            state.update(startup_infopad=initial, active_during_run_sha256=original,
                         backup_sha256=original, backup_cleaned=True, cleanup_tasks_remaining=0)
            try:
                yield state
            finally:
                after = self._config_backup(preset)
                restored = self._read_infopad_now()
                self._require_idle(restored, CONFIG_1080)
                if (after["orig_sha256"] != original or after["preset_sha256"] != original or
                        restored["systemsw_pid"] != initial["systemsw_pid"]):
                    raise SimulationOnlyGuardError("1080 configuration or process changed.")
                state.update(restored=True, system_config_restored_exact=True, preset_unchanged=True,
                             restored_system_config_sha256=original, system_config_restored_sha256_match=True,
                             restored_systemsw_pid=restored["systemsw_pid"],
                             restored_instrument_mode_ui=restored["status_bar"]["instrument_mode_ui"],
                             restored_mode_ui=restored["status_bar"]["mode_ui"], restored_guard_status=restored["guard_status"])
            return
        try:
            switch = self._begin_switch(owner, state, startup_timeout_sec, lease_sec)
            if switch.get("backup_sha256") != original or switch.get("active_sha256") != target:
                raise RuntimeError("Config owner did not verify both backup and active SHA-256.")
            if allow_shared_workspace_switch:
                verify_snapshot(switch.get("snapshot") or {}, owner, original)
                if switch.get("isolated") is not True:
                    raise SimulationOnlyGuardError("Missing isolated catalog evidence.")
                state.update(snapshot=switch["snapshot"], isolated=True)
            state.update(switched=True, active_during_run_sha256=target,
                         backup_sha256=switch["backup_sha256"], sim_pid=switch["pid"])
            startup = self._read_infopad_now()
            self._require_idle(startup, preset)
            if startup["systemsw_pid"] != switch["pid"]:
                raise SimulationOnlyGuardError("SystemSW changed during startup.")
            state.update(instrument_mode_ui_after_switch=startup["status_bar"]["instrument_mode_ui"],
                         startup_infopad=startup)
            yield state
        finally:
            for attempt in range(3):
                try:
                    result = self._end_switch(owner, original, startup_timeout_sec)
                    break
                except (RemoteCommandError, OSError, EOFError, self._ssh_error):
                    if attempt == 2:
                        raise
                    self.close()
                    time.sleep(2)
            exact = result.get("restored_sha256") == result.get("final_sha256") == original
            state.update(
                research_notices_acknowledged=result.get("research_notices", 0),
                restored_system_config_sha256=result.get("final_sha256"),
                system_config_restored_exact=exact, system_config_restored_sha256_match=exact,
                cleanup_tasks_remaining=len(result.get("remaining_tasks") or []),
                backup_cleaned=result.get("backup_cleaned") is True,
                preset_unchanged=result.get("preset_sha256") == target,
            )
            # A startup exception occurs before contextmanager.__enter__ returns.
            # Preserve the verified file outcome even if the UI gate fails next.
            if recovery_evidence is not None:
                recovery_evidence.update(
                    orig_system_config_sha256=original,
                    restored_system_config_sha256=state["restored_system_config_sha256"],
                    system_config_restored_sha256_match=exact,
                    backup_cleaned=state["backup_cleaned"],
                    cleanup_tasks_remaining=state["cleanup_tasks_remaining"],
                    preset_unchanged=state["preset_unchanged"],
                )
            if allow_shared_workspace_switch:
                if recovery_evidence is not None:
                    recovery_evidence.update({k: result.get(k) for k in (
                        "snapshot", "postflight", "isolated", "failed_phase", "failure_type",
                        "failure_line", "dialog_ids", "restore_failed", "restore_failure_line",
                        "selector_restore_line", "restarted_pid", "restore_failure_type", "catalog_restore_failed",
                    )})
                if (not exact or result.get("restore_failed") or result.get("selector_restore_line")
                        or not result.get("restarted_pid") or result.get("failed_phase")):
                    raise RuntimeError(
                        f"Shared simulation owner failed at {result.get('failed_phase') or 'restore'}, "
                        f"line {result.get('failure_line')}, restore line {result.get('restore_failure_line')}. "
                        f"Check backup {owner}."
                    )
                if result.get("snapshot") != state.get("snapshot") or result.get("isolated") is not True:
                    raise SimulationOnlyGuardError("Backup evidence changed during simulation.")
                verify_snapshot(result.get("snapshot") or {}, owner, original, result.get("postflight") or {})
                post = result["postflight"]
                if post.get("startup_metadata_verified") is not True:
                    raise SimulationOnlyGuardError("Unchecked 1080 startup metadata.")
                if post.get("worklist_sha256") != result["snapshot"]["worklist_sha256"]:
                    raise SimulationOnlyGuardError("Original GWL was not restored.")
                exact_db = post["database"] == result["snapshot"]["database"]
                state.update(postflight=post, workspace_unchanged=True, methods_unchanged=True,
                             closed_business_files_restored_exact=True, closed_database_restored_exact=exact_db,
                             database_unchanged=exact_db and not post["changed_on_startup"],
                             isolated_1080_pid=result.get("isolated_pid"), reverse_1080_pid=result.get("reverse_pid"))
            if not exact:
                if result.get("final_sha256") != original:
                    self._recover_config(owner, meta, startup_timeout_sec)
                    state.update(restored_system_config_sha256=original,
                                 system_config_restored_exact=True, system_config_restored_sha256_match=True)
                    if recovery_evidence is not None:
                        recovery_evidence.update(restored_system_config_sha256=original,
                                                 system_config_restored_sha256_match=True,
                                                 fallback_recovery=True, backup_cleaned=True,
                                                 cleanup_tasks_remaining=0)
                raise RuntimeError("Config owner did not confirm the original SHA-256. "
                                   f"Phase={result.get('failed_phase')}, line={result.get('failure_line')}.")
            if not result.get("restarted_pid"):
                self._ensure_sim_running(startup_timeout_sec)
            restored = self._read_infopad_now()
            self._require_idle(restored, CONFIG_1080)
            restored_pid = restored["systemsw_pid"]
            if (result.get("expired") or result.get("restore_failed") or result.get("selector_restore_line") or result.get("failed_phase")
                    or not state["preset_unchanged"] or not state["backup_cleaned"]
                    or result.get("remaining_tasks") != [] or restored_pid != result.get("restarted_pid")
                    or restored_pid == state["original_pid"]):
                raise RuntimeError(f"Simulation switch, restart or cleanup failed at {result.get('failed_phase', 'restore')}, "
                                   f"line {result.get('failure_line')}, dialogs {result.get('dialog_ids')}, "
                                   f"restore line {result.get('restore_failure_line')}.")
            state.update(restored=True, restored_systemsw_pid=restored_pid,
                         restored_instrument_mode_ui=restored["status_bar"]["instrument_mode_ui"],
                         restored_mode_ui=restored["status_bar"]["mode_ui"],
                         restored_guard_status=restored["guard_status"])

    def run_sim(
        self,
        method_name: str,
        worklist_path: Path | None = None,
        use_existing_worklist: bool = False,
        mode: str = ALLOWED_MODE,
        out_dir: Path = DEFAULT_OUT_DIR,
        run_id: str | None = None,
        timeout_sec: int = 300,
        capture_screenshot: bool = True,
        strict_no_warnings: bool = False,
        sim_config: str | None = None,
        latest_receipt_path: Path | None = None,
        read_infopad: bool = False,
        startup_timeout_sec: int = DEFAULT_STARTUP_TIMEOUT,
        allow_shared_workspace_switch: bool = False,
    ) -> dict[str, Any]:
        """Run one end-to-end OEM FluentControl 3.7.12 -sim execution and collect real evidence."""
        assert_simulation_only_mode(mode)
        assert_not_real_lab_host(self.config.host)
        validated_sim_config = validate_sim_config_name(sim_config)
        validate_shared_switch(validated_sim_config, allow_shared_workspace_switch)
        if validated_sim_config not in (CONFIG_780, CONFIG_1080):
            raise SimulationOnlyGuardError("An explicit simulator preset is required")
        if allow_shared_workspace_switch and method_name != DEFAULT_METHOD:
            raise SimulationOnlyGuardError("Only NL_Carrier_GUV is approved for this isolated 780 run.")
        if use_existing_worklist and worklist_path is not None:
            raise ValueError("Choose exactly one worklist source.")
        if not use_existing_worklist and worklist_path is None:
            raise ValueError("Must provide --worklist <local.gwl> or pass --use-existing-worklist.")

        local_gwl_bytes: bytes | None = None
        if worklist_path is not None:
            wp = Path(worklist_path)
            if not wp.is_file():
                raise FileNotFoundError(f"Local worklist not found: {wp}")
            local_gwl_bytes = wp.read_bytes()
            if wp.suffix.lower() != ".gwl" or find_secret_leaks(local_gwl_bytes.decode("utf-8", "replace")):
                raise ValueError("Expected an ordinary .gwl worklist.")
            if not local_gwl_bytes.strip():
                raise ValueError(f"Local worklist is empty: {wp}")
        if allow_shared_workspace_switch and local_gwl_bytes is not None:
            water_worklist(local_gwl_bytes)

        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_method = re.sub(r"[^A-Za-z0-9_.-]+", "_", method_name).strip("_") or "method"
        run_id = run_id or f"{ts}_{safe_method}"
        if not method_name.strip() or re.search(r'[\x00-\x1f"]', method_name):
            raise ValueError("Expected a nonempty FluentControl method name.")
        if (timeout_sec <= 0 or startup_timeout_sec <= 0 or
                not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,120}", run_id) or ".." in run_id):
            raise ValueError("Invalid run identifier or timeout.")
        local_run_dir = Path(out_dir) / run_id
        local_run_dir.mkdir(parents=True, exist_ok=False)
        started_utc = datetime.now(timezone.utc).isoformat()
        if not validated_sim_config:
            self._ensure_sim_running(startup_timeout_sec)
        recovery_evidence: dict[str, Any] = {}
        manager = (self.temporary_sim_config(
            validated_sim_config, startup_timeout_sec,
            lease_sec=max(900, timeout_sec + 600), recovery_evidence=recovery_evidence,
            allow_shared_workspace_switch=allow_shared_workspace_switch,
        ) if validated_sim_config else nullcontext(None))
        # Publish only AFTER the original configuration and clean UI are verified.
        switch = None
        receipt = None
        stage = "startup"
        try:
            with manager as switch:
                stage = "verify_preset"
                probe = self.probe_simulator()
                inst = probe["instrument_config"]
                active = inst.get("matched_preset_config")
                if switch and (active != validated_sim_config
                               or inst.get("system_config_sha256") != switch["target_preset_sha256"]):
                    raise SimulationOnlyGuardError("Active system.config differs from the requested preset.")
                if active == CONFIG_780 and (inst.get("instrument_model") != "Fluent 780"
                                             or inst.get("instrument_x_range_mm") != 1432.0):
                    raise SimulationOnlyGuardError("Unexpected 780 model or X range.")
                if allow_shared_workspace_switch:
                    stage = "verify_780_deck"
                    matches = [m for m in probe["carrier_methods"] if m["name"] == method_name]
                    if (len(matches) != 1 or matches[0]["workspace_guid"] != _site_id("WORKSPACE")
                            or not matches[0]["use_legacy_gwl"]):
                        raise SimulationOnlyGuardError("Isolated GUV carrier binding mismatch.")
                    deck_file = local_run_dir / "active_780_worktable.json"
                    exported = self.export_worktable(deck_file, method=method_name)
                    deck = check_deck(json.loads(deck_file.read_bytes()))
                    deck.update(sha256=exported["sha256"], workspace_guid=_site_id("WORKSPACE"))
                    (local_run_dir / "deck_check.json").write_text(
                        json.dumps(deck, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    if not deck["ok"] or deck["workspace_name"] != matches[0]["workspace_name"]:
                        raise SimulationOnlyGuardError("Active 780 deck or consumables not verified.")
                before = self._read_infopad_now()
                self._require_idle(before, active)
                if switch and before["systemsw_pid"] != switch["startup_infopad"]["systemsw_pid"]:
                    raise SimulationOnlyGuardError("Unexpected simulator restart.")
                stage = "run"
                receipt = self._run_active(
                    method_name, worklist_path, local_gwl_bytes, local_run_dir, timeout_sec,
                    capture_screenshot, strict_no_warnings, inst, before,
                    read_infopad or bool(switch),
                )
                if allow_shared_workspace_switch:
                    receipt["deck_check"] = {k: v for k, v in deck.items()
                                             if k not in {"components", "fixed_frame_and_rails"}}
                stage = "restore"
        except BaseException as exc:
            # Deliberately omit arbitrary remote text, command strings and credentials.
            failure = {
                "run_id": run_id, "status": "FAILED", "stage": stage,
                "requested_preset": validated_sim_config, "started_at_utc": started_utc,
                "ended_at_utc": datetime.now(timezone.utc).isoformat(),
                "exception_type": type(exc).__name__,
                "system_config_restored_sha256_match": (
                    (switch or recovery_evidence).get("system_config_restored_sha256_match")
                ),
                "recovery_evidence": recovery_evidence,
            }
            if stage == "restore" and receipt is not None and not find_secret_leaks(receipt):
                # A failed restart must not lose the native method evidence.
                # Keep this attempt failed and do not publish a latest receipt.
                failure["method_evidence"] = {
                    **receipt, "instrument_model": inst.get("instrument_model"),
                    "instrument_x_range_mm": inst.get("instrument_x_range_mm"),
                    "active_sim_config": active, "active_system_config_sha256": inst.get("system_config_sha256"),
                    "hardware_execution": False,
                }
            (local_run_dir / "failure.json").write_text(
                json.dumps(failure, indent=2) + "\n", encoding="utf-8"
            )
            raise
        receipt.update(
            run_id=run_id, started_at_utc=started_utc, ended_at_utc=datetime.now(timezone.utc).isoformat(),
            active_sim_config=active, instrument_model=inst.get("instrument_model"),
            instrument_x_range_mm=inst.get("instrument_x_range_mm"),
            active_system_config_sha256=inst.get("system_config_sha256"),
            sim_config_switch=switch,
            machine=_machine(), hardware_execution=False,
            workspace_unchanged=(switch or {}).get("workspace_unchanged"),
            system_config_restored_sha256_match=switch["system_config_restored_sha256_match"] if switch else None,
        )
        if allow_shared_workspace_switch and receipt["ok"]:
            try:
                export_verified_780(receipt, local_run_dir)
            except (ValueError, KeyError, TypeError, OSError) as exc:
                receipt.update(ok=False, status="FAILED")
                receipt["failure_reasons"].append("trajectory_verification_failed_" + type(exc).__name__)
        if find_secret_leaks(receipt):
            raise RuntimeError("Refusing to publish a sensitive receipt.")
        text = json.dumps(receipt, ensure_ascii=False, indent=2) + "\n"
        (local_run_dir / "oem_sim_receipt.json").write_text(text, encoding="utf-8")
        if not receipt["ok"]:
            return receipt
        default_latest = "latest_oem_780_sim_receipt.json" if active == CONFIG_780 else "latest_oem_sim_receipt.json"
        latest = Path(latest_receipt_path) if latest_receipt_path else Path(out_dir) / default_latest
        latest.parent.mkdir(parents=True, exist_ok=True)
        pending = latest.with_name(f".{latest.name}.{uuid.uuid4().hex}.tmp")
        try:
            pending.write_text(text, encoding="utf-8")
            pending.replace(latest)
        finally:
            pending.unlink(missing_ok=True)
        return receipt

    def _check_archived_gwl(self, lines: list[str], local: bytes) -> dict[str, Any]:
        """Compare the OEM archive's input bytes, keeping its extra trailer separate."""
        names = re.findall(
            r"Target file: C:\\ProgramData\\Tecan\\VisionX\\AuditTrail\\Data\\"
            r"(NL_Carrier_[0-9_-]+\.gwl);", "\n".join(lines), re.I | re.ASCII,
        )
        if len(names) != 1 or not local:
            return {"matches_local": False, "reason": "missing or ambiguous archive"}
        result = self.run_ps_json(rf"""
$ErrorActionPreference='Stop'
$p='C:\ProgramData\Tecan\VisionX\AuditTrail\Data\{names[0]}'
$f=Get-Item -LiteralPath $p -ErrorAction Stop
if ($f.Attributes -band [IO.FileAttributes]::ReparsePoint -or $f.Length -gt {len(local) + 512}) {{
  throw 'Unexpected worklist archive'
}}
$b=[IO.File]::ReadAllBytes($p)
$n={len(local)}
$sha=[Security.Cryptography.SHA256]::Create()
try {{
  $payload=if ($b.Length -ge $n) {{ [BitConverter]::ToString($sha.ComputeHash($b,0,$n)).Replace('-','').ToLowerInvariant() }}
  [ordered]@{{archived_sha256=(Get-FileHash -LiteralPath $p).Hash.ToLowerInvariant()
    input_sha256=$payload;input_bytes=$n;trailer_bytes=($b.Length-$n)}} | ConvertTo-Json -Compress
}} finally {{ $sha.Dispose() }}
""")
        result.update(file=names[0], matches_local=(
            result["trailer_bytes"] in (0, 512) and result["input_sha256"] == sha256_bytes(local)
        ))
        return result

    def _verify_worklist_restore(
        self, path: str, encoded: str | None, original: str | None, used: str,
    ) -> None:
        # A failed task (including host-side timeout) may have exited before
        # its finally. Only recover a file bearing this upload's exact digest.
        ps = rf'''
$ErrorActionPreference = 'Stop'
$path = '{path.replace("'", "''")}'
function Digest {{
  if (Test-Path -LiteralPath $path) {{ return (Get-FileHash -LiteralPath $path).Hash.ToLowerInvariant() }}
  return ''
}}
if ((Digest) -eq '{used}' -and '{used}' -ne '{original or ""}') {{
  if ('{original or ""}') {{
    [IO.File]::WriteAllBytes($path,[Convert]::FromBase64String('{encoded or ""}'))
  }} else {{
    Remove-Item -LiteralPath $path -Force
  }}
}}
[ordered]@{{sha256=(Digest)}} | ConvertTo-Json -Compress
'''
        for attempt in range(3):
            try:
                if self.run_ps_json(ps).get("sha256") == (original or ""):
                    return
            except (OSError, EOFError, RemoteCommandError, self._ssh_error):
                self.close()
            if attempt < 2:
                time.sleep(1)
        raise RuntimeError("Worklist restoration SHA-256 verification failed.")

    def _restore_ulf_prefix(
        self, before: list[dict[str, Any]], touched: list[dict[str, Any]], delta: bytes,
    ) -> tuple[bytes, dict[str, Any] | None]:
        """A rotated .ulf becomes a reformatted, compressed .zlf during the run."""
        if not before or not touched:
            return delta, None
        # OEM filenames sort chronologically. The previous active file
        # disappears from *.ulf when LoggingServer has completed rotation.
        previous = max(before, key=lambda item: item["path"])
        old = PureWindowsPath(previous["path"])
        if any(PureWindowsPath(t["file"]) == old for t in touched):
            return delta, None
        if (len(touched) != 1 or touched[0]["prev_bytes"] != 0 or
                PureWindowsPath(touched[0]["file"]).name <= old.name or
                previous.get("last_msg_id") is None):
            raise ValueError("Cannot establish a unique LoggingServer rotation.")
        name = archive_name(old.name)
        data = self.run_ps_json(rf"""
$ErrorActionPreference='Stop'
$file=Get-Item -LiteralPath 'C:\ProgramData\Tecan\LoggingServer\LogFiles\{name}'
if (($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $file.Length -gt 32MB) {{
  throw 'Invalid LoggingServer archive'
}}
[ordered]@{{data=[Convert]::ToBase64String([IO.File]::ReadAllBytes($file.FullName))}}|ConvertTo-Json -Compress
""", timeout=80)
        first_id = int(previous["last_msg_id"])
        merged, proof = join_ulf_rotation(old.name, base64.b64decode(data["data"], validate=True), first_id, delta)
        proof.update(cursor_source="Pre-run ULF MsgID", preceding_msg_id=first_id)
        return merged, proof

    def _run_active(
        self, method_name: str, worklist_path: Path | None, local_gwl_bytes: bytes | None,
        local_run_dir: Path, timeout_sec: int, capture_screenshot: bool, strict_no_warnings: bool,
        inst: dict[str, Any], before: dict[str, Any], read_infopad: bool,
    ) -> dict[str, Any]:
        # Step 1: Discover carrier method & take pre-run snapshot (GWL backup + AuditTrail + ULF offsets)
        method_esc = method_name.replace("'", "''")
        pre_ps = f'''
$ErrorActionPreference = 'Stop'
$methodName = '{method_esc}'
$dbDir = 'C:\\ProgramData\\Tecan\\VisionX\\DataBase\\UserSpecific'

$hits = @()
foreach ($f in (Get-ChildItem $dbDir -Filter '*.xmth')) {{
  $t = [System.IO.File]::ReadAllText($f.FullName, [System.Text.Encoding]::UTF8)
  if ($t -match '<ObjectName>(.*?)</ObjectName>' -and $matches[1].Trim() -eq $methodName) {{
    $hits += [pscustomobject]@{{ file = $f.FullName; text = $t }}
  }}
}}
if ($hits.Count -ne 1) {{
  throw "Method '$methodName' expected unique match in UserSpecific, found $($hits.Count)"
}}
$refs = [regex]::Matches($hits[0].text, '<Reference>(.*?)</Reference>', 'Singleline') | ForEach-Object {{
  $b = $_.Groups[1].Value
  [pscustomobject]@{{
    guid = if ($b -match '<Guid>(.*?)</Guid>') {{ $matches[1].Trim() }} else {{ '' }}
    type = if ($b -match '<TypeId>(.*?)</TypeId>') {{ $matches[1].Trim() }} else {{ '' }}
    name = if ($b -match '<ObjectName>(.*?)</ObjectName>') {{ $matches[1].Trim() }} else {{ '' }}
  }}
}}
$sref = $refs | Where-Object {{ $_.type -eq 'Script' }} | Select-Object -First 1
if (-not $sref) {{ throw "Method '$methodName' has no Script reference" }}
$scriptFile = Join-Path $dbDir ($sref.guid + '.xscr')
$st = [System.IO.File]::ReadAllText($scriptFile, [System.Text.Encoding]::UTF8)
$wsRef = ([regex]::Matches($st, '<Reference>(.*?)</Reference>', 'Singleline') | ForEach-Object {{
  $b = $_.Groups[1].Value
  [pscustomobject]@{{
    guid = if ($b -match '<Guid>(.*?)</Guid>') {{ $matches[1].Trim() }} else {{ '' }}
    type = if ($b -match '<TypeId>(.*?)</TypeId>') {{ $matches[1].Trim() }} else {{ '' }}
    name = if ($b -match '<ObjectName>(.*?)</ObjectName>') {{ $matches[1].Trim() }} else {{ '' }}
  }}
}}) | Where-Object {{ $_.type -eq 'WorktableWorkspace' }} | Select-Object -First 1
$wlPath = $null
if ($st -match '<WorklistPath>(.*?)</WorklistPath>') {{
  $wlPath = [System.Net.WebUtility]::HtmlDecode($matches[1]).Trim().Trim('"', "'", ' ')
}}
$useLegacy = $false
if ($st -match '<UseLegacyGwlFileFormat>(.*?)</UseLegacyGwlFileFormat>') {{
  $useLegacy = ($matches[1].Trim().ToLowerInvariant() -eq 'true')
}}
$hasLoad = ($st -match 'LoadWorklistStatementData')
$hasExec = ($st -match 'ExecuteWorklistStatementData')

function Read-SharedLines([string]$p) {{
  $fs = [System.IO.FileStream]::new($p, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
  try {{
    $sr = [System.IO.StreamReader]::new($fs, [System.Text.Encoding]::UTF8, $true)
    $txt = $sr.ReadToEnd()
    return @($txt -split "`r?`n")
  }} finally {{ $fs.Close() }}
}}

$audit = Get-ChildItem 'C:\\ProgramData\\Tecan\\VisionX\\AuditTrail' -Filter 'AuditTrail_*.csv' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
$auditCount = 0
if ($audit) {{ $auditCount = (Read-SharedLines $audit.FullName).Count }}

$ulfs = @()
foreach ($u in (Get-ChildItem 'C:\\ProgramData\\Tecan\\LoggingServer\\LogFiles' -Filter 'LogFile *.ulf' -ErrorAction SilentlyContinue)) {{
  $realLen = $u.Length
  $lastId = $null
  try {{
    $fs = [System.IO.FileStream]::new($u.FullName, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
    try {{
      $realLen = $fs.Length
      $len = [int][Math]::Min($realLen, [long]262144)
      $buf = New-Object byte[] $len
      $fs.Position = $realLen - $len
      $n = $fs.Read($buf, 0, $len)
      $ids = [regex]::Matches([Text.Encoding]::UTF8.GetString($buf, 0, $n), '<Log\\s+MsgID="(\\d+)"')
      if ($n -eq $len -and $ids.Count) {{ $lastId = [long]$ids[$ids.Count-1].Groups[1].Value }}
    }} finally {{ $fs.Close() }}
  }} catch {{ }}
  $ulfs += [ordered]@{{ path = $u.FullName; length = $realLen; last_msg_id = $lastId }}
}}

$origGwlB64 = $null
$origGwlSha = $null
if ($wlPath -and ($wlPath -notmatch '^C:\\\\ProgramData\\\\Tecan\\\\VisionX\\\\Worklists\\\\[^\\\\/:"*?<>|]+\\.gwl$' -or
    [IO.Path]::GetFullPath($wlPath) -ne $wlPath)) {{ throw 'Unexpected WorklistPath' }}
if ($wlPath -and (Test-Path -LiteralPath $wlPath)) {{
  if ((Get-Item -LiteralPath $wlPath).Attributes -band [IO.FileAttributes]::ReparsePoint) {{ throw 'Worklist link' }}
  $gb = [System.IO.File]::ReadAllBytes($wlPath)
  $origGwlB64 = [Convert]::ToBase64String($gb)
  $origGwlSha = (Get-FileHash -LiteralPath $wlPath -Algorithm SHA256).Hash.ToLowerInvariant()
}}

$exe = 'C:\\Program Files (x86)\\Tecan\\FluentControl\\SystemSW.exe'
$fcVer = if (Test-Path $exe) {{ (Get-Item $exe).VersionInfo.FileVersion }} else {{ $null }}
$interactiveUser = (Get-CimInstance Win32_ComputerSystem).UserName
$swBefore = @(Get-Process SystemSW -ErrorAction SilentlyContinue | Select-Object Id, SessionId)

[ordered]@{{
  fluentcontrol_version = $fcVer
  interactive_user = $interactiveUser
  systemsw_before = $swBefore
  carrier = [ordered]@{{
    method = $methodName
    method_file = $hits[0].file
    script_name = $sref.name
    script_file = $scriptFile
    workspace_name = if ($wsRef) {{ $wsRef.name }} else {{ $null }}
    workspace_guid = if ($wsRef) {{ $wsRef.guid }} else {{ $null }}
    worklist_path = $wlPath
    use_legacy_gwl = $useLegacy
    has_load_worklist = $hasLoad
    has_execute_worklist = $hasExec
  }}
  orig_gwl_b64 = $origGwlB64
  orig_gwl_sha256 = $origGwlSha
  audit_before = [ordered]@{{
    file = if ($audit) {{ $audit.FullName }} else {{ $null }}
    line_count = $auditCount
  }}
  ulf_offsets_before = $ulfs
}} | ConvertTo-Json -Depth 6 -Compress
'''
        pre = self.run_ps_json(pre_ps, timeout=45)
        carrier = pre["carrier"]
        remote_wl_path = carrier.get("worklist_path")
        if inst.get("matched_preset_config") == CONFIG_780 and method_name == DEFAULT_METHOD:
            if (carrier.get("workspace_guid") != _site_id("WORKSPACE")
                    or not carrier.get("has_load_worklist") or not carrier.get("has_execute_worklist")
                    or not carrier["method_file"].lower().endswith("\\" + _site_id("METHOD") + ".xmth")
                    or not carrier["script_file"].lower().endswith("\\" + _site_id("SCRIPT") + ".xscr")
                    or remote_wl_path != r"C:\ProgramData\Tecan\VisionX\Worklists\NL_Carrier.gwl"):
                raise SimulationOnlyGuardError("Unexpected 780 worklist method chain.")
            water_worklist(local_gwl_bytes or base64.b64decode(pre.get("orig_gwl_b64") or "", validate=True))
        interactive_user = pre.get("interactive_user")
        if not interactive_user:
            raise RuntimeError("No interactive Windows desktop user found in Session 1.")

        orig_gwl_b64 = pre.get("orig_gwl_b64")
        orig_gwl_sha256 = pre.get("orig_gwl_sha256")
        if orig_gwl_b64 is not None and find_secret_leaks(
                base64.b64decode(orig_gwl_b64, validate=True).decode("utf-8", "replace")):
            raise RuntimeError("Refused sensitive remote worklist.")
        uploaded_worklist = False

        if local_gwl_bytes is not None:
            if not remote_wl_path:
                raise ValueError(
                    f"Method {method_name!r} does not define a <WorklistPath>; "
                    "pass --use-existing-worklist for non-worklist methods or choose a carrier method like NL_Carrier_GUV."
                )
            uploaded_worklist = True
            (local_run_dir / "worklist_used.gwl").write_bytes(local_gwl_bytes)
            used_gwl_sha256 = sha256_bytes(local_gwl_bytes)
        else:
            if orig_gwl_b64:
                raw_existing = base64.b64decode(orig_gwl_b64)
                (local_run_dir / "worklist_used.gwl").write_bytes(raw_existing)
                used_gwl_sha256 = sha256_bytes(raw_existing)
            else:
                used_gwl_sha256 = None

        # The interactive job restores its own file if SSH disconnects.
        if orig_gwl_b64 is not None:
            original = base64.b64decode(orig_gwl_b64, validate=True)
            if sha256_bytes(original) != orig_gwl_sha256:
                raise RuntimeError("Worklist backup SHA-256 mismatch.")
        elif orig_gwl_sha256:
            raise RuntimeError("Missing worklist backup.")
        if remote_wl_path and not uploaded_worklist and not orig_gwl_b64:
            raise ValueError("Remote worklist missing or empty.")
        upload_b64 = base64.b64encode(local_gwl_bytes or b"").decode("ascii")
        expected_ui = before["status_bar"]["instrument_mode_ui"]
        # Keep the installed bridge intact. The disposable copy re-checks the
        # guard before every main-window action, including Keep Previous / Run.
        drive_gate = self._infopad_uia_reader_ps_function() + rf'''
$gate = Read-FluentInfoPadSnapshot
if (-not $gate.sim_process_verified -or -not $gate.window_found -or
    $gate.systemsw_pid -ne {int(before["systemsw_pid"])} -or
    $gate.status_bar.instrument_mode_ui -ne '{expected_ui.replace("'", "''")}' -or
    (Get-FileHash -LiteralPath '{REMOTE_SYSTEM_CONFIG_PATH}').Hash -ne '{inst["system_config_sha256"]}' -or
    (Get-FileHash -LiteralPath '{(remote_wl_path or "").replace("'", "''")}').Hash -ne '{used_gwl_sha256}') {{
  throw 'Main-window simulation gate blocked'
}}
''' + r'''
$questions = @($gate.guard.dialogs | Where-Object { $_.title -ne 'TouchTools' })
if ($questions.Count) {
  # The installed driver tries Keep Previous while preparing a run. Invoke
  # that exact choice through the guard, only for the intact known question.
  $q = $questions[0]
  $body = ([string]$q.body_text).Replace([string][char]13, '')
  $sha = [Security.Cryptography.SHA256]::Create()
  try { $d = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($body))).Replace('-', '') }
  finally { $sha.Dispose() }
  if ($questions.Count -ne 1 -or $q.title -ne 'Question' -or $q.error_ids -notcontains 'VX_RUNTM_002_020' -or
      $q.buttons -notcontains 'Keep Previous' -or $Element.Current.Name -ne 'Keep Previous' -or
      $gate.status_bar.mode_ui -ne 'Mode: RUN' -or $body -match '__BLOCKED__' -or
      $d -ne 'ad654175ce433b99f00f5d384328dccafde0b5482b10f4f15f183b0af2535bc1') {
    throw 'Unexpected dialog during run preparation'
  }
  $reply = & {
__KEEP_RECOVERY__
  } | ConvertFrom-Json
  $post = Get-FluentGuard | ConvertFrom-Json
  if (-not $reply.clicked -or $post.systemsw_pids.Count -ne 1 -or
      $post.systemsw_pids[0] -ne $gate.systemsw_pid -or
      @($post.dialogs | Where-Object { $_.title -ne 'TouchTools' }).Count) { throw 'Recovery choice failed' }
  return $true
}
if ($Element.Current.Name -eq 'Keep Previous') { throw 'Missing recovery question' }
'''
        red = "|".join(f"(?:{p})" for p, _ in guard.RED_PATTERNS)
        drive_gate = (drive_gate.replace("__BLOCKED__", red.replace("'", "''"))
                      .replace("__KEEP_RECOVERY__", guard.build_click_dialog_ps("Question", "Keep Previous", 2)))
        gate_b64 = base64.b64encode(drive_gate.encode("utf-8")).decode("ascii")

        def literal(value: str | None) -> str:
            return "'" + (value or "").replace("'", "''") + "'"

        runner = self._infopad_uia_reader_ps_function() + rf'''
$ErrorActionPreference = 'Stop'
$runDir = '__RUNDIR__'
$evidencePath = Join-Path $runDir 'drive_evidence.json'
$shotPath = Join-Path $runDir 'fluentcontrol_sim_screenshot.png'
$runnerLog = Join-Path $runDir 'runner.log'
$methodName = {literal(method_name)}
$wlPath = {literal(remote_wl_path)}
$timeoutSec = {int(timeout_sec)}
$captureShot = {int(capture_screenshot)}
$capturePad = {int(read_infopad)}
$sharedDrive = {int(inst.get("matched_preset_config") == CONFIG_780)}
$driveGate = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{gate_b64}'))
$expectedPid = {int(before["systemsw_pid"])}
$expectedMode = {literal(expected_ui)}
$configPath = '{REMOTE_SYSTEM_CONFIG_PATH}'
$expectedSha = '{inst["system_config_sha256"]}'
$upload = {int(uploaded_worklist)}
$originalSha = {literal(orig_gwl_sha256)}
$worklistSha = {literal(used_gwl_sha256)}
$original = [Convert]::FromBase64String('{orig_gwl_b64 or ""}')
$testBytes = [Convert]::FromBase64String('{upload_b64}')
''' + r'''
function RLog([string]$m) {
  Add-Content -LiteralPath $runnerLog -Value ((Get-Date -Format 'o') + ' ' + $m) -Encoding UTF8
}
function Get-FileDigest([string]$file) {
  if ($file -and (Test-Path -LiteralPath $file)) {
    return (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()
  }
  return ''
}
function Check-RunGate {
  $s = Read-FluentInfoPadSnapshot
  if (-not $s.sim_process_verified -or -not $s.window_found -or $s.systemsw_pid -ne $expectedPid -or
      $s.status_bar.instrument_mode_ui -ne $expectedMode -or $s.status_bar.mode_ui -notmatch '^(Mode:\s*)?EDIT$' -or
      (Get-FileDigest $configPath) -ne $expectedSha -or
      @($s.guard.dialogs | Where-Object { $_.title -ne 'TouchTools' }).Count) { throw 'Simulation gate' }
}
function Save-Panel {
  $s = Read-FluentInfoPadSnapshot
  $s.status_bar.username_ui = ''
  $s.Remove('guard')
  return $s
}
# Helper: capture non-invasive FluentControl window screenshot
function Capture-FluentScreenshot([string]$OutPng) {
  $info = [ordered]@{ captured = $false; method = $null; width = 0; height = 0; error = $null }
  try {
    Add-Type -AssemblyName System.Drawing
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class WinCap {
  [StructLayout(LayoutKind.Sequential)]
  public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr hWnd, IntPtr hdcBlt, uint nFlags);
}
"@ -ErrorAction SilentlyContinue
    try { [WinCap]::SetProcessDPIAware() | Out-Null } catch { }
    $swp = Get-Process SystemSW -ErrorAction SilentlyContinue | Select-Object -First 1
    $bmp = $null
    if ($swp -and $swp.MainWindowHandle -ne [IntPtr]::Zero) {
      $rect = New-Object WinCap+RECT
      if ([WinCap]::GetWindowRect($swp.MainWindowHandle, [ref]$rect)) {
        $w = $rect.Right - $rect.Left
        $h = $rect.Bottom - $rect.Top
        if ($w -gt 200 -and $h -gt 200) {
          $bmp = New-Object System.Drawing.Bitmap($w, $h)
          $g = [System.Drawing.Graphics]::FromImage($bmp)
          $hdc = $g.GetHdc()
          $pwOk = [WinCap]::PrintWindow($swp.MainWindowHandle, $hdc, 2)
          $g.ReleaseHdc($hdc)
          if (-not $pwOk) { throw 'Window capture failed' }
          $info.method = 'PrintWindow_PW_RENDERFULLCONTENT'
          $g.Dispose()
          $info.width = $w
          $info.height = $h
        }
      }
    }
    if (-not $bmp) { throw 'No FluentControl window' }
    $bmp.Save($OutPng, [System.Drawing.Imaging.ImageFormat]::Png)
    $bmp.Dispose()
    $info.captured = (Test-Path $OutPng) -and ((Get-Item $OutPng).Length -gt 2048)
  } catch {
    $info.error = $_.Exception.Message
  }
  return $info
}

$armed = $false
$driveRc = -1
$errorStage = $null
$shotInfo = [ordered]@{captured=$false}
$panels = @()
$health = $null
$verified = $false
$stage = 'preflight'
$drivePath = (Join-Path $env:FLUENT_SIM_BRIDGE_ROOT 'tools\fluent_bridge\drive.ps1')
try {
  Check-RunGate
  if ($sharedDrive) {
    $source = [IO.File]::ReadAllText($drivePath)
    $anchor = 'function Click-Element($Element) {'
    if ([regex]::Matches($source, [regex]::Escape($anchor)).Count -ne 1) { throw 'Unrecognized drive controls' }
    $source = $source.Replace($anchor, $anchor + [Environment]::NewLine + $driveGate + [Environment]::NewLine)
    [IO.File]::Copy((Join-Path (Split-Path $drivePath) 'prepare_call.ps1'), (Join-Path $runDir 'prepare_call.ps1'), $false)
    $drivePath = Join-Path $runDir 'drive.ps1'
    [IO.File]::WriteAllText($drivePath, $source, [Text.UTF8Encoding]::new($true))
  }
  if ((Get-FileDigest $wlPath) -ne $originalSha) { throw 'Worklist changed since backup' }
  if ($upload) {
    $stage = 'upload'
    $armed = $true
    [IO.File]::WriteAllBytes($wlPath, $testBytes)
  }
  if ((Get-FileDigest $wlPath) -ne $worklistSha) { throw 'Worklist digest mismatch' }
  $stage = 'pre_drive_gate'
  Check-RunGate
  $verified = $true
  RLog 'Verified -sim, exact UI preset, PID, config and worklist'
  $stage = 'drive'
  $driveArgs = @(
    '-NoProfile', '-File', ('"' + $drivePath + '"'),
    '-MethodName', ('"' + $methodName + '"'),
    '-Mode', 'sim',
    '-EvidencePath', ('"' + $evidencePath + '"'),
    '-TimeoutSec', [string]$timeoutSec
  )
  if ($wlPath) { $driveArgs += @('-WorklistPath', ('"' + $wlPath + '"')) }
  $drive = Start-Process -FilePath 'powershell.exe' -ArgumentList $driveArgs -WindowStyle Hidden -PassThru
  $sw = [Diagnostics.Stopwatch]::StartNew()
  $during = $false
  while (-not $drive.WaitForExit(1000)) {
    if ($sw.Elapsed.TotalSeconds -gt ($timeoutSec + 65)) {
      $drive.Kill()
      throw 'Driver timeout'
    }
    if (-not $during -and $sw.Elapsed.TotalSeconds -ge 10) {
      $during = $true
      if ($capturePad) { $panels += Save-Panel }
      if ($captureShot) { $shotInfo = Capture-FluentScreenshot $shotPath }
    }
  }
  $driveRc = $drive.ExitCode
  RLog ('drive.ps1 rc=' + $driveRc)
  $stage = 'post_run'
  if ($capturePad) { $panels += Save-Panel }
  if ($captureShot) {
    $shotInfo = Capture-FluentScreenshot $shotPath
    $shotInfo.phase = 'post_run'
  }
  $health = Get-FluentGuard | ConvertFrom-Json
} catch {
  $errorStage = $stage
} finally {
  if ($armed) {
    foreach ($retry in 1..3) {
      try {
        if ($originalSha) {
          [IO.File]::WriteAllBytes($wlPath, $original)
        } elseif (Test-Path -LiteralPath $wlPath) {
          Remove-Item -LiteralPath $wlPath -Force
        }
        if ((Get-FileDigest $wlPath) -eq $originalSha) { break }
      } catch { Start-Sleep -Seconds 1 }
    }
  }
  $restoreSha = Get-FileDigest $wlPath
  $restored = ($restoreSha -eq $originalSha)
  # When preparation is refused, drive.ps1 can exit before signalling its
  # waiting helper. Release only that child, after the prepare call returned.
  if ($sharedDrive -and $drive -and $drive.HasExited) {
    $marker = Join-Path $runDir 'prepare.release'
    $prepare = Join-Path $runDir 'prepare_call.ps1'
    $log = Join-Path $runDir 'prepare_call.log'
    try {
      $children = @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" | Where-Object {
        $_.SessionId -eq 1 -and $_.ParentProcessId -eq $drive.Id -and
        ([string]$_.CommandLine).Contains($prepare) -and ([string]$_.CommandLine).Contains($marker)
      })
      if ($children.Count -eq 1 -and (Test-Path -LiteralPath $log) -and
          (Get-Content -LiteralPath $log -First 1) -match 'prepare-returned') {
        if (-not (Test-Path -LiteralPath $marker)) { [IO.File]::WriteAllText($marker, 'release') }
        $pending = Get-Process -Id $children[0].ProcessId -ErrorAction SilentlyContinue
        if ($pending -and -not $pending.WaitForExit(15000)) { throw 'Helper release timeout' }
      }
    } catch { $errorStage = 'prepare_release' }
  }
}
function Read-Optional($file) {
  if (Test-Path -LiteralPath $file) { return [IO.File]::ReadAllText($file) }
  return ''
}
$ev = if (Test-Path $evidencePath) { (Read-Optional $evidencePath) | ConvertFrom-Json } else { $null }
$swAfter = @(Get-CimInstance Win32_Process -Filter "Name='SystemSW.exe'" -ErrorAction Stop)
$alive = ($swAfter.Count -eq 1 -and $swAfter[0].ProcessId -eq $expectedPid -and
          [string]$swAfter[0].CommandLine -match '(?i)^\s*(?:"(?:[^"\r\n]*[\\/])?SystemSW\.exe"|(?:[^\s"]*[\\/])?SystemSW\.exe)[ \t]+-sim\s*$')
[ordered]@{
  exec_error = $errorStage
  worklist_uploaded = $armed
  worklist_restored = $restored
  worklist_restore_sha256 = $restoreSha
  drive_evidence = $ev
  panels = $panels
  guard = $health
  prepare_call_log = Read-Optional (Join-Path $runDir 'prepare_call.log')
  runner_log = Read-Optional $runnerLog
  screenshot_b64 = if ($shotInfo.captured) { [Convert]::ToBase64String([IO.File]::ReadAllBytes($shotPath)) } else { $null }
  runner_done = [ordered]@{
    session_id = (Get-Process -Id $PID).SessionId
    ensure_rc = if ($verified) { 0 } else { 1 }
    ui_simulated_verified = $verified
    drive_rc = $driveRc
    screenshot = $shotInfo
    systemsw_alive_after = $alive
    systemsw_pid_after = if ($alive) { $swAfter[0].ProcessId } else { $null }
    systemsw_session_after = if ($alive) { $swAfter[0].SessionId } else { $null }
    error_dialogs_after = @($health.dialogs | Where-Object { $_.title -match 'Error|Exception|Crash|Fault' } | ForEach-Object { $_.title })
  }
} | ConvertTo-Json -Depth 9 | Set-Content -LiteralPath '__OUTPATH__' -Encoding UTF8
'''
        try:
            session = self._run_session1_ps(runner, "OEMFluentSim", timeout_sec + 180)
        finally:
            if uploaded_worklist:
                self._verify_worklist_restore(remote_wl_path, orig_gwl_b64, orig_gwl_sha256, used_gwl_sha256)
        if not session.get("ok") or not session.get("payload"):
            raise RemoteCommandError("No valid Session 1 runner evidence.")
        exec_res = session["payload"]
        exec_res.update(scheduled_task_cleaned=session["scheduled_task_cleaned"],
                        scheduled_task_name=session["task_name"])
        health = exec_res.pop("guard", None) or {}
        guard_result = guard.assess_post_action(
            {"systemsw_running": True, "systemsw_pids": [before["systemsw_pid"]]}, health
        )

        # Get the AuditTrail and LoggingServer deltas while the same preset is still active.
        audit_before = pre.get("audit_before") or {}
        audit_file_before = (audit_before.get("file") or "").replace("'", "''")
        audit_line_before = int(audit_before.get("line_count") or 0)
        ulf_before_json = json.dumps(pre.get("ulf_offsets_before") or []).replace("'", "''")

        collect_ps = f'''
$ErrorActionPreference = 'Continue'
$auditFileBefore = '{audit_file_before}'
$auditLineBefore = {audit_line_before}
$ulfBefore = ConvertFrom-Json '{ulf_before_json}'
$ulfMap = @{{}}
foreach ($u in $ulfBefore) {{ $ulfMap[$u.path] = [int64]$u.length }}

function Read-SharedText([string]$p) {{
  $fs = [System.IO.FileStream]::new($p, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
  try {{
    $sr = [System.IO.StreamReader]::new($fs, [System.Text.Encoding]::UTF8, $true)
    return $sr.ReadToEnd()
  }} finally {{ $fs.Close() }}
}}

function Read-SharedBytesFromOffset([string]$p, [int64]$offset, [int]$maxBytes) {{
  $fs = [System.IO.FileStream]::new($p, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
  try {{
    if ($offset -gt $fs.Length) {{ $offset = 0 }}
    $rem = $fs.Length - $offset
    if ($rem -le 0) {{ return [byte[]]@() }}
    if ($rem -gt $maxBytes) {{
      $offset = $fs.Length - $maxBytes
      $rem = $maxBytes
    }}
    $fs.Seek($offset, [System.IO.SeekOrigin]::Begin) | Out-Null
    $buf = New-Object byte[] $rem
    $read = $fs.Read($buf, 0, [int]$rem)
    if ($read -lt $rem) {{
      $sub = New-Object byte[] $read
      [Array]::Copy($buf, $sub, $read)
      return ,$sub
    }}
    return ,$buf
  }} finally {{ $fs.Close() }}
}}

# 1. AuditTrail delta
$latestAudit = Get-ChildItem 'C:\\ProgramData\\Tecan\\VisionX\\AuditTrail' -Filter 'AuditTrail_*.csv' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
$auditDeltaLines = @()
$auditFileAfter = if ($latestAudit) {{ $latestAudit.FullName }} else {{ $null }}
if ($auditFileAfter) {{
  $allLines = @((Read-SharedText $auditFileAfter) -split "`r?`n")
  if ($auditFileAfter -eq $auditFileBefore) {{
    # AuditTrail appends before/rewrites the trailing signature hash line, so step back 1 line safely if needed
    $startIdx = [Math]::Max(0, $auditLineBefore - 1)
    $auditDeltaLines = @($allLines | Select-Object -Skip $startIdx | Where-Object {{ $_.Trim() -ne '' }})
  }} else {{
    $auditDeltaLines = @($allLines | Where-Object {{ $_.Trim() -ne '' }})
  }}
}}

# 2. ULF TraceLog delta (use FileStream.Length, NOT cached NTFS dir Length!)
$ulfChunks = [System.Collections.Generic.List[string]]::new()
$ulfFilesTouched = @()
foreach ($u in (Get-ChildItem 'C:\\ProgramData\\Tecan\\LoggingServer\\LogFiles' -Filter 'LogFile *.ulf' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime)) {{
  $prevLen = if ($ulfMap.ContainsKey($u.FullName)) {{ $ulfMap[$u.FullName] }} else {{ [int64]0 }}
  $curLen = $u.Length
  try {{
    $fsLen = [System.IO.FileStream]::new($u.FullName, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::ReadWrite)
    $curLen = $fsLen.Length
    $fsLen.Close()
  }} catch {{ }}
  if ($curLen -gt $prevLen) {{
    $b = Read-SharedBytesFromOffset $u.FullName $prevLen ($curLen - $prevLen)
    if ($b.Length -gt 0) {{
      $ulfFilesTouched += [ordered]@{{ file = $u.FullName; prev_bytes = $prevLen; new_bytes = $curLen; delta_bytes = $b.Length }}
      $ulfChunks.Add([System.Text.Encoding]::UTF8.GetString($b))
    }}
  }}
}}
$ulfCombined = ($ulfChunks -join "`n")
$ulfGzipB64 = ''
if ($ulfCombined.Length -gt 0) {{
  $ub = [System.Text.Encoding]::UTF8.GetBytes($ulfCombined)
  $ms = [System.IO.MemoryStream]::new()
  $gz = [System.IO.Compression.GZipStream]::new($ms, [System.IO.Compression.CompressionLevel]::Optimal, $true)
  $gz.Write($ub, 0, $ub.Length)
  $gz.Close()
  $ulfGzipB64 = [Convert]::ToBase64String($ms.ToArray())
  $ms.Close()
}}

[ordered]@{{
  audit_file_after = $auditFileAfter
  audit_delta_lines = $auditDeltaLines
  ulf_files_touched = $ulfFilesTouched
  ulf_gzip_b64 = $ulfGzipB64
}} | ConvertTo-Json -Depth 5 -Compress
'''
        collected = self.run_ps_json(collect_ps, timeout=90)
        collected.update({k: exec_res.get(k) for k in ("runner_log", "prepare_call_log", "screenshot_b64")})
        if find_secret_leaks([exec_res, collected]):
            raise RuntimeError("Refusing sensitive remote artifacts.")

        # Persist raw pulled OEM artifacts locally
        drive_ev = exec_res.get("drive_evidence") or {}
        runner_done = exec_res.get("runner_done") or {}

        (local_run_dir / "drive_evidence.json").write_text(
            json.dumps(drive_ev, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (local_run_dir / "ensure_sim.log").write_text(
            f"Pre-drive simulation guard verified={runner_done.get('ui_simulated_verified')}\n", encoding="utf-8"
        )
        (local_run_dir / "prepare_call.log").write_text(
            collected.get("prepare_call_log") or "", encoding="utf-8"
        )
        (local_run_dir / "runner.log").write_text(
            collected.get("runner_log") or "", encoding="utf-8"
        )

        # Merge drive.ps1 audit_new_lines & direct AuditTrail delta (deduped in order)
        drive_audit_lines = [str(x) for x in (drive_ev.get("audit_new_lines") or [])]
        direct_audit_lines = [str(x) for x in (collected.get("audit_delta_lines") or [])]
        merged_audit_lines: list[str] = []
        seen_lines: set[str] = set()
        for line in direct_audit_lines + drive_audit_lines:
            s = line.strip()
            if s and s not in seen_lines and not re.fullmatch(r"[0-9A-Fa-f]{64,}", s):
                seen_lines.add(s)
                merged_audit_lines.append(s)

        (local_run_dir / "audit_trail_delta.csv").write_text(
            "\n".join(merged_audit_lines) + ("\n" if merged_audit_lines else ""),
            encoding="utf-8",
        )
        audit_summary = verify_audit_trail_run_success(merged_audit_lines, method_name=method_name)

        # Decode ULF fine-grained trace log
        ulf_bytes = b""
        if collected.get("ulf_gzip_b64"):
            ulf_bytes = gzip.decompress(base64.b64decode(collected["ulf_gzip_b64"]))
        ulf_bytes, rollover = self._restore_ulf_prefix(
            pre.get("ulf_offsets_before") or [], collected.get("ulf_files_touched") or [], ulf_bytes,
        )
        ulf_text = ulf_bytes.decode("utf-8")
        if find_secret_leaks(ulf_text):
            raise RuntimeError("Refused sensitive trace log.")
        if rollover:
            (local_run_dir / "ulf_rollover.json").write_text(json.dumps(rollover, indent=2) + "\n", encoding="utf-8")
        (local_run_dir / "oem_tracelog_delta.ulf.xml").write_bytes(ulf_bytes)
        ulf_entries = parse_ulf_log_entries(ulf_text, max_entries=sys.maxsize)
        ulf_steps = extract_key_trace_steps(ulf_entries, limit=250)
        ulf_exec_summary = extract_pipetting_and_warning_summary(ulf_entries)
        (local_run_dir / "oem_tracelog_steps.json").write_text(
            json.dumps(
                {
                    "total_parsed_entries": len(ulf_entries),
                    **ulf_exec_summary,
                    "key_steps": ulf_steps,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        # Save screenshot if captured
        screenshot_local: str | None = None
        if collected.get("screenshot_b64"):
            shot_bytes = base64.b64decode(collected["screenshot_b64"])
            shot_dst = local_run_dir / "fluentcontrol_sim_screenshot.png"
            shot_dst.write_bytes(shot_bytes)
            screenshot_local = str(shot_dst.resolve())

        # Extract state machine sequence
        raw_states = drive_ev.get("states") or []
        state_sequence: list[str] = []
        for st in raw_states:
            if isinstance(st, dict) and st.get("state"):
                name = str(st["state"])
                if not state_sequence or state_sequence[-1] != name:
                    state_sequence.append(name)

        # Strict post-run verification & AGENTS.md failure rules
        worklist_sha_match = (
            True
            if not uploaded_worklist
            else (
                bool(exec_res.get("worklist_restored"))
                and (
                    orig_gwl_sha256 is None
                    or exec_res.get("worklist_restore_sha256") == orig_gwl_sha256
                )
            )
        )
        systemsw_alive_after = bool(runner_done.get("systemsw_alive_after"))
        error_dialogs_after = list(runner_done.get("error_dialogs_after") or [])
        instrument_mode_ui = str(drive_ev.get("instrument_mode_ui") or "")
        try:
            assert_ui_simulated_mode(instrument_mode_ui, inst.get("matched_preset_config"))
            is_simulated_ui = True
        except SimulationOnlyGuardError:
            is_simulated_ui = False
        raw_panels = exec_res.get("panels") or []
        if isinstance(raw_panels, dict):
            raw_panels = [raw_panels]
        panels = [parse_infopad_snapshot(panel) for panel in raw_panels]
        for panel in panels:
            panel["diagnostics"] = parse_infopad(panel).summary
        pad = None
        pad_path = None
        if read_infopad:
            # Keep every sample, but require a genuine post-run native panel.
            pad = panels[-1] if panels and panels[-1]["infopad_found"] else None
            pad_path = local_run_dir / "infopad_snapshot.json"
            pad_path.write_text(json.dumps({
                "infopad": pad, "pre_run": before, "raw_snapshots": raw_panels,
                "snapshots": panels,
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        failure_reasons: list[str] = []
        archived_gwl = None
        if (inst.get("matched_preset_config") == CONFIG_780 and method_name == DEFAULT_METHOD
                and "LoadWorklist" in audit_summary["statements"]):
            archived_gwl = self._check_archived_gwl(
                merged_audit_lines, (local_run_dir / "worklist_used.gwl").read_bytes()
            )
            if not archived_gwl["matches_local"]:
                failure_reasons.append("archived_worklist_mismatch")
        if not runner_done.get("ui_simulated_verified"):
            failure_reasons.append("pre_drive_gate_not_verified")
        if guard_result["status"] != "OK" or not health.get("systemsw_running"):
            failure_reasons.append("post_run_guard_failed")
        if runner_done.get("drive_rc") != 0 or not drive_ev.get("run_clicked"):
            failure_reasons.append("driver_not_completed")
        if read_infopad and not pad:
            failure_reasons.append("native_infopad_missing")
        if capture_screenshot and not screenshot_local:
            failure_reasons.append("window_screenshot_missing")
        for raw, snap in zip(raw_panels, panels):
            if (not raw.get("sim_process_verified") or raw.get("systemsw_pid") != before["systemsw_pid"]
                    or snap["status_bar"]["instrument_mode_ui"] != expected_ui):
                failure_reasons.append("infopad_mode_or_process_changed")
            if snap["counts_by_severity"]["error"] or any(
                re.search(r"error|exception|fault", d["window_name"], re.I) for d in snap["open_dialogs"]
            ):
                failure_reasons.append("infopad_error")
        if not audit_summary["matched_method"]:
            failure_reasons.append("audit_method_mismatch")
        if remote_wl_path and "LoadWorklist" not in audit_summary["statements"]:
            failure_reasons.append("audit_load_worklist_missing")
        if not ulf_entries:
            failure_reasons.append("missing_trace_log")
        if ulf_exec_summary["total_ulf_error_count"]:
            failure_reasons.append("ulf_errors")
        if exec_res.get("exec_error"):
            failure_reasons.append(f"exec_error:{exec_res['exec_error']}")
        if not bool(drive_ev.get("ok")):
            failure_reasons.append(
                f"drive_failed:{drive_ev.get('stage')}:{drive_ev.get('error')}"
            )
        if not bool(drive_ev.get("run_finished")):
            failure_reasons.append("run_finished_false")
        if drive_ev.get("final_state") != "RunModeRunFinished":
            failure_reasons.append(f"final_state:{drive_ev.get('final_state')}")
        if not is_simulated_ui:
            failure_reasons.append(f"instrument_mode_ui_not_simulated:{instrument_mode_ui!r}")
        if not audit_summary["has_running"]:
            failure_reasons.append("audit_missing_running")
        if audit_summary["has_abort"]:
            failure_reasons.append("audit_run_aborted")
        if audit_summary["has_error"]:
            failure_reasons.append("audit_has_error")
        if strict_no_warnings:
            if not audit_summary["has_run_finished_successfully"]:
                failure_reasons.append("audit_missing_run_finished_successfully")
        else:
            if not audit_summary["has_run_finished_clean_or_warnings"]:
                failure_reasons.append("audit_missing_run_finished")
        if not systemsw_alive_after:
            failure_reasons.append("systemsw_exited_unexpectedly")
        if error_dialogs_after:
            failure_reasons.append(f"error_dialogs_after:{error_dialogs_after}")
        if not bool(exec_res.get("scheduled_task_cleaned")):
            failure_reasons.append("scheduled_task_not_cleaned")
        if not worklist_sha_match:
            failure_reasons.append("worklist_restore_sha256_mismatch")

        warnings = bool(
            audit_summary["has_warnings"] or drive_ev.get("run_finished_with_warnings")
            or ulf_exec_summary["total_ulf_warning_count"]
            or any(panel["counts_by_severity"]["warning"] for panel in panels)
        )
        if strict_no_warnings and warnings:
            failure_reasons.append("warnings_forbidden")
        status_label = run_status(failure_reasons, warnings=warnings, strict=strict_no_warnings)
        overall_ok = status_label != "FAILED"

        receipt: dict[str, Any] = {
            "schema_version": "oem_fluent_sim_receipt_v1",
            "ok": overall_ok,
            "status": status_label,
            "failure_reasons": failure_reasons,
            "ended_at_utc": datetime.now(timezone.utc).isoformat(),
            "mode_enforced": ALLOWED_MODE,
            "host": self.config.host,
            "fluentcontrol_version": pre.get("fluentcontrol_version"),
            "instrument_mode_ui": instrument_mode_ui,
            "is_simulated_ui": is_simulated_ui,
            "ui_simulated_verified": is_simulated_ui and bool(runner_done.get("ui_simulated_verified")),
            "pre_drive_gate_verified": bool(runner_done.get("ui_simulated_verified")),
            "method_started": bool(audit_summary["has_running"] and drive_ev.get("run_clicked")),
            "infopad": pad,
            "infopad_entry_count": pad["native_entry_count"] if pad else None,
            "infopad_snapshots": panels,
            "warning_count": ulf_exec_summary["total_ulf_warning_count"],
            "error_count": ulf_exec_summary["total_ulf_error_count"],
            "session_bridge": {

                "runner_session_id": runner_done.get("session_id"),
                "scheduled_task_name": exec_res.get("scheduled_task_name"),
                "scheduled_task_cleaned": bool(exec_res.get("scheduled_task_cleaned")),
            },
            "carrier": carrier,
            "worklist": {
                "audit_archive": archived_gwl,
                "uploaded": uploaded_worklist,
                "loaded": "LoadWorklist" in audit_summary["statements"],
                "uploaded_from_local": uploaded_worklist,
                "local_source": str(Path(worklist_path).resolve()) if worklist_path else None,
                "remote_worklist_path": remote_wl_path,
                "used_sha256": used_gwl_sha256,
                "original_sha256": orig_gwl_sha256,
                "restored": bool(exec_res.get("worklist_restored")),
                "restore_sha256": exec_res.get("worklist_restore_sha256"),
                "restore_sha256_match": worklist_sha_match,
            },
            "api_v2_state_machine": {
                "run_clicked": bool(drive_ev.get("run_clicked")),
                "run_finished": bool(drive_ev.get("run_finished")),
                "run_finished_with_warnings": bool(drive_ev.get("run_finished_with_warnings")),
                "final_state": drive_ev.get("final_state"),
                "state_sequence": state_sequence,
                "states": raw_states,
                "dialogs": list(drive_ev.get("dialogs") or []),
                "vx_texts": list(drive_ev.get("vx_texts") or []),
                "stage": drive_ev.get("stage"),
                "error": drive_ev.get("error"),
            },
            "audit_trail": {
                "remote_file": collected.get("audit_file_after") or drive_ev.get("audit_file"),
                "new_line_count": len(merged_audit_lines),
                "has_running": audit_summary["has_running"],
                "has_run_finished_successfully": audit_summary["has_run_finished_successfully"],
                "has_run_finished_with_warnings": audit_summary["has_run_finished_with_warnings"],
                "has_run_finished_clean_or_warnings": audit_summary["has_run_finished_clean_or_warnings"],
                "run_finished_remark": audit_summary["run_finished_remark"],
                "has_warnings": audit_summary["has_warnings"],
                "has_abort": audit_summary["has_abort"],
                "has_error": audit_summary["has_error"],
                "matched_method": audit_summary["matched_method"],
                "statements": audit_summary["statements"],
                "new_lines": merged_audit_lines,
            },
            "tracelog": {
                "ulf_files_touched": collected.get("ulf_files_touched") or [],
                "rollover": rollover,
                "total_parsed_entries": len(ulf_entries),
                "key_step_count": len(ulf_steps),
                **ulf_exec_summary,
                "key_steps_sample": ulf_steps[:40],
            },
            "post_run_health": {
                "guard_status": guard_result["status"],
                "ensure_rc": runner_done.get("ensure_rc"),
                "drive_rc": runner_done.get("drive_rc"),
                "systemsw_alive_after": systemsw_alive_after,
                "systemsw_pid_after": runner_done.get("systemsw_pid_after"),
                "systemsw_session_after": runner_done.get("systemsw_session_after"),
                "error_dialogs_after": error_dialogs_after,
            },
            "screenshot": {
                **(runner_done.get("screenshot") or {}),
                "local_path": screenshot_local,
            },
            "artifacts": {
                "run_dir": str(local_run_dir.resolve()),
                "receipt_json": str((local_run_dir / "oem_sim_receipt.json").resolve()),
                "drive_evidence_json": str((local_run_dir / "drive_evidence.json").resolve()),
                "audit_trail_delta_csv": str((local_run_dir / "audit_trail_delta.csv").resolve()),
                "oem_tracelog_delta_ulf_xml": str((local_run_dir / "oem_tracelog_delta.ulf.xml").resolve()),
                "oem_tracelog_steps_json": str((local_run_dir / "oem_tracelog_steps.json").resolve()),
                "screenshot_png": screenshot_local,
                "infopad_json": str(pad_path.resolve()) if pad_path else None,
            },
        }

        return receipt


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fluent_oem_sim_client",
        description="OEM FluentControl -sim only. For read-only snapshots use --snapshot FILE or --remote with --sim-config NAME.",
    )
    parser.add_argument(
        "--mode",
        default=ALLOWED_MODE,
        help="Execution mode (hardcoded guard: ONLY 'sim' is accepted)",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_probe = sub.add_parser("probe", help="Probe FluentControl 3.7.12 status & methods")
    p_probe.add_argument("--out", type=Path, default=None, help="Optional JSON output path")

    p_wt = sub.add_parser("export-worktable", help="Export remote .xwsp to structured deck JSON")
    p_wt.add_argument("--workspace", default=None, help="Workspace name, .xwsp path, or 'auto'")
    p_wt.add_argument("--method", default=None, help="Resolve workspace bound to this method")
    p_wt.add_argument("--out", type=Path, required=True, help="Local output JSON path")

    def preset(value: str) -> str:
        try:
            return validate_sim_config_name(value)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(str(exc)) from None

    p_info = sub.add_parser("read-infopad", help="Read the Session 1 native UIA panel without clicks")
    p_info.add_argument("--out", type=Path)
    p_info.add_argument("--screenshot", type=Path, help="Optional image of the FluentControl window")
    p_info.add_argument("--timeout", type=int, default=45)

    p_run = sub.add_parser("run-sim", help="Run end-to-end FluentControl 3.7.12 -sim execution")
    for cmd in (p_run, p_info):
        cmd.add_argument("--sim-config", type=preset, help="Temporary OEM .config preset. Shared catalogs are protected by default.")
        cmd.add_argument("--allow-shared-workspace-switch", action="store_true",
                         help="Authorize 1080 to 780 -sim only, with retained backup and disposable GUV copies.")
        cmd.add_argument("--startup-timeout", type=int, default=DEFAULT_STARTUP_TIMEOUT)
    p_run.add_argument("--read-infopad", action="store_true", help="Save native InfoPad UIA snapshots")
    p_run.add_argument("--latest-receipt", "--latest-receipt-path", type=Path, dest="latest_receipt_path")
    p_run.add_argument("--worklist", type=Path, default=None, help="Local .gwl worklist file")
    p_run.add_argument(
        "--use-existing-worklist",
        action="store_true",
        help="Run using the remote carrier's existing .gwl without uploading",
    )
    p_run.add_argument("--method", default=DEFAULT_METHOD, help="Carrier method name")
    p_run.add_argument(
        "--mode",
        dest="run_mode",
        default=ALLOWED_MODE,
        help="Execution mode (hardcoded guard: ONLY 'sim' is accepted)",
    )
    p_run.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="Output runs directory")
    p_run.add_argument("--run-id", default=None, help="Optional explicit run ID")
    p_run.add_argument("--timeout", type=int, default=300, help="Run timeout in seconds")
    p_run.add_argument("--no-screenshot", action="store_true", help="Disable screenshot capture")
    p_run.add_argument(
        "--strict-no-warnings",
        action="store_true",
        help="Fail if AuditTrail reports 'Run finished with warning(s).' instead of 'Run finished successfully.'",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if any(arg in ("--snapshot", "--remote") or arg.startswith("--snapshot=") for arg in argv):
        return _snapshot_main(argv)
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    # Hardcoded simulation-only guard BEFORE any SSH connection!
    assert_simulation_only_mode(args.mode)
    if args.command == "run-sim":
        assert_simulation_only_mode(args.run_mode)
    cfg = RemoteConfig()

    if args.command in {"run-sim", "read-infopad"}:
        validate_shared_switch(args.sim_config, args.allow_shared_workspace_switch)
        if args.allow_shared_workspace_switch:
            for name in ("BASE_WORKSPACE", "WORKSPACE", "METHOD", "SCRIPT"):
                _site_id(name)
            _shared_ps()  # Validate the remaining local site bindings before opening transport.
        if args.timeout <= 0 or args.startup_timeout <= 0:
            parser.error("Timeout values must be positive.")
    if args.command == "run-sim" and args.sim_config not in (CONFIG_780, CONFIG_1080):
        parser.error("An explicit simulator preset is required")
    if args.command == "run-sim" and args.worklist and args.use_existing_worklist:
        parser.error("Choose one worklist source.")

    cfg.validated()
    _machine()

    with FluentOemSimClient(cfg) as client:
        if args.command in {"probe", "read-infopad"}:
            if args.command == "probe":
                result = client.probe_simulator()
            else:
                result = client.read_infopad(
                    sim_config=args.sim_config, timeout_sec=args.timeout,
                    allow_shared_workspace_switch=args.allow_shared_workspace_switch,
                    capture_screenshot_path=args.screenshot, startup_timeout_sec=args.startup_timeout,
                )
            text = json.dumps(result, ensure_ascii=False, indent=2)
            if args.out is not None:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(text + "\n", encoding="utf-8")
            print(text)
            return 0

        if args.command == "export-worktable":
            result = client.export_worktable(
                out_path=args.out,
                workspace=args.workspace,
                method=args.method,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if args.command == "run-sim":
            result = client.run_sim(
                method_name=args.method,
                worklist_path=args.worklist,
                use_existing_worklist=args.use_existing_worklist,
                mode=args.run_mode,
                out_dir=args.out_dir,
                run_id=args.run_id,
                timeout_sec=args.timeout,
                capture_screenshot=not args.no_screenshot,
                strict_no_warnings=args.strict_no_warnings,
                sim_config=args.sim_config,
                allow_shared_workspace_switch=args.allow_shared_workspace_switch,
                latest_receipt_path=args.latest_receipt_path,
                read_infopad=args.read_infopad,
                startup_timeout_sec=args.startup_timeout,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result.get("ok") else 1

    return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SimulationOnlyGuardError:
        print("Simulator checks blocked this request.", file=sys.stderr)
        raise SystemExit(2)
    except Exception:
        print("Simulation failed. Inspect local diagnostics and recovery evidence.", file=sys.stderr)
        raise SystemExit(1)
