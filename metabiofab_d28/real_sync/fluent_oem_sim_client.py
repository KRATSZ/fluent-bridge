"""Inspect read-only snapshots or explicitly invoke the separate OEM -sim CLI.

Only the command-line simulator runner can start an OEM simulation. It has
no configured endpoint by default and is never routed through the sandbox.
"""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import socket
import sys
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any

from ..fluent_family.specs import FLUENT_FAMILY_SPECS as FAMILY
from ..fluent_tools.infopad_parser import parse_infopad
from ..fluent_tools.log_diagnostics import (
    ERROR_SEVERITIES, WARNING_SEVERITIES, parse_audit_trail, parse_ulf_xml,
)

CONFIG_480, CONFIG_780, CONFIG_1080 = (FAMILY[n]["config"] for n in ("480", "780", "1080"))
ALLOWED_MODE = "sim"
SIM_CONFIG_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.config", re.I)
INSTRUMENT_SIZE_MAP = {spec["instrument_size"]: (int(n), spec["model"]) for n, spec in FAMILY.items()}

SECRET_KEY_PATTERN = re.compile(
    r"(password|passwd|pwd|secret|private[_-]?key|passphrase|token|credential)",
    re.IGNORECASE,
)
SECRET_VALUE_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"(?i)(password|passwd)\s*[:=]\s*\S+"),
)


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
    if (name != _host(os.getenv("FLUENT_SIM_HOST", ""))
            or name.endswith(".invalid") or name in set(_blocked())):
        raise SimulationOnlyGuardError("Simulator endpoint unconfigured, blocked or not allowlisted")
    return name


def _addresses(name: str) -> set[str]:
    return {_host(record[4][0]) for record in socket.getaddrinfo(name, 22, type=socket.SOCK_STREAM)}


@dataclass(frozen=True)
class RemoteConfig:
    host: str = field(default_factory=lambda: os.getenv("FLUENT_SIM_HOST", ""), repr=False)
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
    if type(enabled) is not bool or (enabled and preset not in (CONFIG_480, CONFIG_780)):
        raise SimulationOnlyGuardError("Shared workspace switching is restricted to the explicit 480 or 780 preset.")


def verify_snapshot(snapshot: dict[str, Any], owner: str, original: str,
                    restored: dict[str, Any] | None = None) -> None:
    """Verify the Windows owner's proof independently of its success flag."""
    if (not isinstance(snapshot, dict) or not re.fullmatch(r"OEMFluentConfig_[a-f0-9]{32}", owner)
            or PureWindowsPath(str(snapshot.get("path", ""))).name != owner
            or not re.fullmatch("[a-f0-9]{64}", original)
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
            closest = min(FAMILY.values(), key=lambda spec: abs(xr - spec["instrument_x_range_mm"]))
            if abs(xr - closest["instrument_x_range_mm"]) <= 50:
                return INSTRUMENT_SIZE_MAP[closest["instrument_size"]]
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
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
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
    """Drive only an explicitly configured local simulator adapter.

    Each call exchanges one JSON object over standard I/O. The trusted adapter
    owns the simulator, rechecks the pinned PID and hash at the point of use,
    and must restore any temporary switch on lease expiry or client loss.
    """

    def __init__(self, config: RemoteConfig | None = None, *, adapter: Path | None = None):
        super().__init__(config)
        self.adapter = adapter or os.environ.get("FLUENT_SIM_ADAPTER")

    def _request(self, operation: str, **params) -> dict:
        if not self.adapter or not Path(self.adapter).is_absolute() or not Path(self.adapter).is_file():
            raise SimulationOnlyGuardError("Supply a trusted local simulator adapter by absolute path")
        data = json.dumps(dict(operation=operation, mode="sim", **params)).encode()
        try:
            run = subprocess.run([str(self.adapter)], input=data, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, timeout=300, check=True)
            result = json.loads(run.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            raise SimulationOnlyGuardError("Simulator adapter failed") from None
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise SimulationOnlyGuardError("Simulator adapter rejected request")
        return result

    def execute(self, command: str, *, mode: str, preset: str, method: str | None = None,
                allow_shared_workspace_switch: bool = False, strict: bool = False) -> dict:
        assert_simulation_only_mode(mode)
        validate_shared_switch(preset, allow_shared_workspace_switch)
        if command not in ("run-sim", "read-infopad") or preset not in (CONFIG_480, CONFIG_780, CONFIG_1080):
            raise SimulationOnlyGuardError("Explicit simulator command and model required")
        if command == "run-sim" and (not method or not re.fullmatch(r"[\w .-]{1,128}", method) or not method.strip()):
            raise SimulationOnlyGuardError("Explicit simulator method required")
        before = self._request("probe")
        active = before.get("active_preset")
        if active not in (CONFIG_480, CONFIG_780, CONFIG_1080):
            raise SimulationOnlyGuardError("Unrecognized active configuration")
        inspect_snapshot(before, mode=mode, preset=active)
        if active == preset:
            return self._execute_active(command, before, method, strict)
        count = before.get("workspaces_present")
        if type(count) is not int or count not in (0, 1) or (count and not allow_shared_workspace_switch):
            raise SimulationOnlyGuardError("Shared or unknown workspace store. Preset switch blocked.")
        if count and active != CONFIG_1080:
            raise SimulationOnlyGuardError("Unsupported shared workspace transition")
        owner = "OEMFluentConfig_" + uuid.uuid4().hex
        original = before["active_sha256"]
        pin = dict(owner=owner, expected_pid=before["systemsw_pid"], expected_sha256=original,
                   preset=preset, allow_shared_workspace_switch=allow_shared_workspace_switch)
        backup = self._request("backup", **pin)
        verify_snapshot(backup, owner, original)
        target = backup.get("target_sha256")
        if not isinstance(target, str) or not re.fullmatch("[a-f0-9]{64}", target) or target == original:
            raise SimulationOnlyGuardError("Missing target fingerprint")
        try:
            switched = self._request("switch-copy", target_sha256=target, **pin)
            inspect_snapshot(switched, mode=mode, preset=preset)
            if switched["active_sha256"] != target or switched.get("isolated_copy") is not True:
                raise SimulationOnlyGuardError("Unverified simulator copy")
            result = self._execute_active(command, switched, method, strict)
        finally:
            restored = self._request("restore", owner=owner, original_sha256=original)
            verify_snapshot(backup, owner, original, restored)
            after = self._request("probe")
            inspect_snapshot(after, mode=mode, preset=active)
            if after["active_sha256"] != original or restored.get("worklist_sha256") != backup["worklist_sha256"]:
                raise SimulationOnlyGuardError("Original configuration or worklist not restored")
        return dict(result, restore_verified=True, readonly_guaranteed=False)

    def _execute_active(self, command: str, state: dict, method: str | None, strict: bool) -> dict:
        result = self._request(command, expected_pid=state["systemsw_pid"], expected_sha256=state["active_sha256"],
                               preset=state["active_preset"], method=method)
        checked = inspect_snapshot(result, mode="sim", preset=state["active_preset"])
        if result["systemsw_pid"] != state["systemsw_pid"] or result["active_sha256"] != state["active_sha256"]:
            raise SimulationOnlyGuardError("Simulator identity changed")
        warnings = bool(checked["counts"]["warning"])
        if command == "run-sim":
            audit = verify_audit_trail_run_success(result.get("audit_lines") or [], method)
            if not audit["has_run_finished_clean_or_warnings"]:
                raise SimulationOnlyGuardError("Missing or conflicting AuditTrail evidence")
            warnings |= audit["has_warnings"]
        return dict(checked, scope=command, readonly_guaranteed=command == "read-infopad",
                    status=run_status([], warnings=warnings, strict=strict))


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--mode", default=ALLOWED_MODE)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("read-infopad", "run-sim"):
        child = sub.add_parser(command, allow_abbrev=False)
        child.add_argument("--mode", dest="run_mode", default=ALLOWED_MODE)
        child.add_argument("--sim-config")
        child.add_argument("--adapter", type=Path)
        child.add_argument("--allow-shared-workspace-switch", action="store_true",
                           help="Allow an isolated 480 or 780 copy from 1080 with backup and verified restoration")
        child.add_argument("--strict-no-warnings", action="store_true")
        if command == "run-sim":
            child.add_argument("--method")
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if any(option == "--remote" or option.split("=", 1)[0] == "--snapshot" for option in argv):
        return _snapshot_main(argv)
    args = build_arg_parser().parse_args(argv)
    assert_simulation_only_mode(args.mode)
    result = FluentOemSimClient(adapter=args.adapter).execute(
        args.command, mode=args.run_mode, preset=args.sim_config, method=getattr(args, "method", None),
        allow_shared_workspace_switch=args.allow_shared_workspace_switch, strict=args.strict_no_warnings)
    print(json.dumps(result, separators=(",", ":")))
    return int(result["status"] == "FAILED")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SimulationOnlyGuardError as exc:
        sys.exit(str(exc))
