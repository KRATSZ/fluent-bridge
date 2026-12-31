"""FluentControl TraceLog (.ulf XML) and AuditTrail (.csv) smart diagnostics.

Features:
- Parses UTF-8 / UTF-16 and fragment-style ``<Log .../>`` XML TraceLogs.
- Parses semicolon-delimited ``AuditTrail_*.csv`` (with or without headers/banners/checksums).
- Honest full-count warning & error reporting (zero silent drops) + root-cause classification.
- Extracts timestamped FCA/RGA/MCA 3D motion-planning coordinates ``[X, Y, Z]``
  and verifies adjacent well pitch (e.g. 9.00 mm SBS 96-well / 4.50 mm 384-well).

Pure Python standard library; zero external dependencies.
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
import sys
from typing import Any
import xml.etree.ElementTree as ET

from .zeia_parser import decode_xml_bytes

HEX_CHECKSUM_RE = re.compile(r"^[0-9A-Fa-f]{32,}$")
TRY_PATH_TIME_RE = re.compile(r"Time to find\s*=\s*(\d+(?:\.\d+)?)\s*ms", re.IGNORECASE)
PATH_ARM_RE = re.compile(r"PathFinding/([^/]+)$", re.IGNORECASE)
KV_COORD_RE = re.compile(r"\b(X|Y|Y1|S|Z\d*|R|G)\s*[:=]\s*(-?\d+(?:\.\d+)?)")
BRACKET_XYZ_RE = re.compile(
    r"\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\]"
)
GWL_AUDIT_RE = re.compile(r"Source file:\s*(.+?)(?:,\s*Target file:\s*(.+))?$", re.IGNORECASE)

STANDARD_PITCHES_MM: list[tuple[str, float]] = [
    ("96-well (9.00 mm)", 9.0),
    ("384-well (4.50 mm)", 4.5),
    ("48-well (13.08 mm)", 13.08),
    ("24-well (19.30 mm)", 19.3),
]

WARNING_SEVERITIES = {"warning", "warn"}
ERROR_SEVERITIES = {"error", "fatal", "critical"}


@dataclass
class LogEntry:
    msg_id: str
    timestamp: str
    channel: str
    log_type: str
    severity: str
    message: str
    children: dict[str, str] = field(default_factory=dict)


@dataclass
class AuditRecord:
    date: str
    user: str
    record_type: str
    method: str
    script: str
    statement: str
    remarks: str
    reason: str = ""


@dataclass
class DiagnosticCategory:
    category: str
    severity: str
    actionable: bool
    count: int
    description: str
    suggested_fix: str
    sample_messages: list[str] = field(default_factory=list)
    timestamps: list[str] = field(default_factory=list)


@dataclass
class MotionPlan:
    timestamp: str
    arm: str
    xyz: list[float]
    start_xyz: list[float]
    spacing_mm: float | None = None
    plan_time_ms: float | None = None
    waypoints_count: int = 1
    z_channels: dict[str, float] = field(default_factory=dict)
    source: str = "try_path"


@dataclass
class WellPitchStep:
    arm: str
    axis: str
    from_xyz: list[float]
    to_xyz: list[float]
    delta_mm: float
    standard_match: str


@dataclass
class DiagnosticReport:
    ulf_source: str = ""
    audit_source: str = ""
    total_log_entries: int = 0
    raw_warning_count: int = 0
    raw_error_count: int = 0
    actionable_warning_count: int = 0
    benign_warning_count: int = 0
    deduplicated_warning_category_count: int = 0
    deduplicated_error_category_count: int = 0
    warning_categories: dict[str, DiagnosticCategory] = field(default_factory=dict)
    error_categories: dict[str, DiagnosticCategory] = field(default_factory=dict)
    motion_plans: list[MotionPlan] = field(default_factory=list)
    completed_positions_count: int = 0
    well_pitch_verification: dict[str, Any] = field(default_factory=dict)
    audit_summary: dict[str, Any] = field(default_factory=dict)
    recommendations: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# Ordered fault knowledge base (more specific patterns first; benign sim delta warning
# intentionally precedes generic exception checks so warnings are not misclassified).
FAULT_RULES: list[dict[str, Any]] = [
    {
        "category": "liquid_submerge_insufficient",
        "actionable": True,
        "description": "The controller reported that it could not maintain the configured submerge depth.",
        "suggested_fix": "Compare the logged level detection, available volume and tracking records before attributing this to a low fill.",
        "patterns": [
            re.compile(r"insufficient liquid available to maintain submerge depth", re.IGNORECASE),
            re.compile(r"insufficient liquid.*submerge", re.IGNORECASE),
            re.compile(r"not enough liquid.*(aspirat|submerge)", re.IGNORECASE),
        ],
    },
    {
        "category": "pipetting_accel_clamped",
        "actionable": True,
        "description": "Plunger (P-axis) acceleration or deceleration exceeded hardware limits and was clamped.",
        "suggested_fix": "Reduce aspiration/dispense plunger acceleration and deceleration in the active LiquidClass below the hardware maximum.",
        "patterns": [
            re.compile(r"Move parameter '(?:Acceleration|Deceleration)' for 'P\s*\d+' axis.*out of range", re.IGNORECASE),
            re.compile(r"(?:Acceleration|Deceleration).*(?:out of range|clamped|max value).*P\s*\d+", re.IGNORECASE),
            re.compile(r"plunger.*(?:accel|decel).*(?:out of range|clamped)", re.IGNORECASE),
        ],
    },
    {
        "category": "pipetting_speed_clamped",
        "actionable": True,
        "description": "The controller limited a plunger speed request to its maximum.",
        "suggested_fix": "Check the requested and applied speeds against the corresponding P-axis record.",
        "patterns": [re.compile(r"Move parameter 'Speed' for 'P\s*\d+' axis.*out of range", re.I)],
    },
    {
        "category": "pathfinder_queue_wait",
        "actionable": False,
        "description": "The simulator reported a delay in its motion planning queue.",
        "suggested_fix": "Use the recorded waiting time separately from movement time.",
        "patterns": [re.compile(r"^Waiting in queue took \d+ ms for (?:Update after MoveFree|PreparePathfinder)", re.I)],
    },
    {
        "category": "clld_nonconductive_tip",
        "actionable": True,
        "description": "Capacitive liquid level detection (cLLD) failed or was triggered with non-conductive/transparent tips.",
        "suggested_fix": "Switch to a LiquidClass without cLLD (fixed Z / bottom-following) or load conductive Tecan DiTi tips.",
        "patterns": [
            re.compile(r"\bcLLD\b.*(?:fail|error|not detected|non-?conductive|transparent)", re.IGNORECASE),
            re.compile(r"(?:non-?conductive|transparent).*tip.*(?:LLD|liquid level)", re.IGNORECASE),
            re.compile(r"(?:conductive|capacitive).*liquid level detection.*fail", re.IGNORECASE),
            re.compile(r"no liquid detected.*(?:cLLD|LLD)", re.IGNORECASE),
        ],
    },
    {
        "category": "instrument_worktable_size_mismatch",
        "actionable": True,
        "description": "Instrument size conflicts with the saved worktables. Changing frames can remove carriers.",
        "suggested_fix": "Stop model changes on shared data and compare the affected workspaces against the preflight copies.",
        "patterns": [re.compile(r"instrument size does not match the worktable representations", re.I)],
    },
    {
        "category": "startup_configuration_error",
        "actionable": True,
        "description": "The simulator reported an instrument type fallback or invalid logging configuration.",
        "suggested_fix": "Check the startup log and verify the active preset and UI before interpreting any run.",
        "patterns": [re.compile(r"Couldn't set Instrument Type|enum of LOG_LEVEL in configuration file", re.I)],
    },
    {
        "category": "connection_monitor_error",
        "actionable": True,
        "description": "The connection monitor reported an exception.",
        "suggested_fix": "Inspect the associated log channel and exception details.",
        "patterns": [re.compile(r"Exception during monitoring connection status", re.I)],
    },
    {
        "category": "workspace_creation_failed",
        "actionable": True,
        "description": "The OEM workspace creation job failed.",
        "suggested_fix": "Check workspace identifiers and the original error details before any method validation.",
        "patterns": [re.compile(r"Error during CreateWorktableJob", re.I)],
    },
    {
        "category": "workspace_carrier_collision",
        "actionable": True,
        "description": "FluentControl rejected a carrier placement during workspace conversion.",
        "suggested_fix": "Compare the frame and carrier references in an isolated simulator copy.",
        "patterns": [re.compile(r"Unable to move carrier.*Collision with", re.I | re.S)],
    },
    {
        "category": "carrier_reference_missing",
        "actionable": True,
        "description": "A lid or base location referenced by a carrier could not be found.",
        "suggested_fix": "Review missing references against the original workspace in a separate datastore.",
        "patterns": [re.compile(r"(?:Lid|Base Location)\s+\S+\s+of carrier\s+\S+\s+not found", re.I)],
    },
    {
        "category": "sim_hardware_interface_missing",
        "actionable": False,
        "description": "Benign offline simulator / workspace API / camera / peripheral interface notice.",
        "suggested_fix": "No hardware action needed in offline simulation mode; verify on physical instrument only if seen in real mode.",
        "patterns": [
            re.compile(r"Dropped Workspace called but workspace is not in the api", re.IGNORECASE),
            re.compile(r"GetCameraPositionOfWorkspace\(\): Workspace .* is currently not known", re.IGNORECASE),
            re.compile(r"WorktableVXDataStoreManager\.Loading workspace delta got ArgumentNullException", re.IGNORECASE),
            re.compile(r"VXState\s+\S+\s+is unknown", re.IGNORECASE),
            re.compile(r"(?:camera|peripheral|hardware interface|sensor|barcode).*(?:not found|not available|not connected|missing|unavailable)", re.IGNORECASE),
            re.compile(r"simulated.*interface.*missing", re.IGNORECASE),
        ],
    },
    {
        "category": "pathfinder_evasion_inhibited",
        "actionable": False,
        "description": "Pathfinder set arm evasion inhibition flag during planned move.",
        "suggested_fix": "Informational pathfinder flag; verify deck clearance only if multi-arm concurrent motion is active.",
        "patterns": [
            re.compile(r"Inhibit evasion set to TRUE", re.IGNORECASE),
        ],
    },
    {
        "category": "run_finished_with_warnings",
        "actionable": False,
        "description": "Run completion summary entry indicating one or more warnings occurred during execution.",
        "suggested_fix": "Inspect actionable warning categories above to resolve the underlying warning causes.",
        "patterns": [
            re.compile(r"^Run finished with warning\(s\)\.?$", re.IGNORECASE),
            re.compile(r"^RunEnd:.*FinishedWithWarnings", re.IGNORECASE),
        ],
    },
    {
        "category": "run_aborted_or_exception",
        "actionable": True,
        "description": "Run aborted, crashed, or raised a runtime exception/hardware error.",
        "suggested_fix": "Inspect the failing step timestamp and stack trace, clear hardware/deck faults, and re-validate in simulation before retrying.",
        "patterns": [
            re.compile(r"\b(?:run aborted|execution aborted|aborted by|emergency stop|collision detected)\b", re.IGNORECASE),
            re.compile(r"\b(?:unhandled exception|fatal error|system exception|run failed)\b", re.IGNORECASE),
            re.compile(r"Exception:", re.IGNORECASE),
        ],
    },
]


def _parse_single_log_element(el: ET.Element) -> LogEntry:
    children: dict[str, str] = {}
    for ch in el:
        if ch.text and ch.text.strip():
            children[ch.tag] = ch.text.strip()
    return LogEntry(
        msg_id=el.attrib.get("MsgID", ""),
        timestamp=el.attrib.get("TimeStamp", ""),
        channel=el.attrib.get("Channel", ""),
        log_type=el.attrib.get("Type", ""),
        severity=el.attrib.get("Severity", ""),
        message=el.attrib.get("Message", ""),
        children=children,
    )


def parse_ulf_xml(source: str | Path) -> list[LogEntry]:
    """Parse a FluentControl ``.ulf`` / ``.ulf.xml`` TraceLog file or XML text."""
    if isinstance(source, Path) or (isinstance(source, str) and "\n" not in source and "<Log" not in source and Path(source).exists()):
        text = decode_xml_bytes(Path(source).read_bytes())
    else:
        text = str(source)

    stripped = text.lstrip("\ufeff").strip()
    if not stripped:
        return []
    # Strip optional XML declaration before fragment wrapping
    stripped = re.sub(r"^\s*<\?xml[^>]*\?>\s*", "", stripped)

    entries: list[LogEntry] = []
    try:
        root = ET.fromstring(f"<Root>{stripped}</Root>")
        for el in root.iter("Log"):
            entries.append(_parse_single_log_element(el))
        return entries
    except ET.ParseError:
        pass

    # Resilient fallback: extract complete <Log ...>...</Log> or <Log .../> blocks
    # Bound each candidate by the next opening tag. A partial preceding
    # record must not absorb a valid self-closing warning or the next error.
    starts = [m.start() for m in re.finditer(r"<Log\b", stripped)]
    for start, end in zip(starts, starts[1:] + [len(stripped)]):
        block = stripped[start:end]
        match = re.match(r'<Log\b(?:[^>"\']|"[^"]*"|\'[^\']*\')*?(?:/>|>.*?</Log\s*>)', block, re.S)
        if not match:
            continue
        try:
            entries.append(_parse_single_log_element(ET.fromstring(match[0])))
        except ET.ParseError:
            continue
    return entries


def parse_audit_trail(source: str | Path) -> list[AuditRecord]:
    """Parse a FluentControl ``AuditTrail_*.csv`` (semicolon-delimited) file or text."""
    if isinstance(source, Path) or (isinstance(source, str) and "\n" not in source and ";" not in source and Path(source).exists()):
        text = decode_xml_bytes(Path(source).read_bytes())
    else:
        text = str(source)

    records: list[AuditRecord] = []
    for raw_line in text.lstrip("\ufeff").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("---") and line.endswith("---"):
            continue
        if HEX_CHECKSUM_RE.fullmatch(line):
            continue
        if line.lower().startswith("date;user;record type"):
            continue
        parts = next(csv.reader([line], delimiter=";"))
        if len(parts) < 3:
            continue
        while len(parts) < 8:
            parts.append("")
        records.append(
            AuditRecord(
                date=parts[0].strip(),
                user=parts[1].strip(),
                record_type=parts[2].strip(),
                method=parts[3].strip(),
                script=parts[4].strip(),
                statement=parts[5].strip(),
                remarks=parts[6].strip(),
                reason=";".join(parts[7:]).strip(),
            )
        )
    return records


def summarize_audit_trail(records: list[AuditRecord]) -> dict[str, Any]:
    """Summarize AuditTrail records into runs, worklists, instrument status, and errors."""
    methods_run: list[str] = []
    worklists_loaded: list[dict[str, str]] = []
    instrument_events: list[str] = []
    user_interactions: list[dict[str, str]] = []
    runs: list[dict[str, Any]] = []
    current_run: dict[str, Any] | None = None
    final_run_status = ""

    for rec in records:
        rt_low = rec.record_type.lower()
        rem_low = rec.remarks.lower()

        if rt_low == "fluentcontrol status" and rec.remarks:
            instrument_events.append(rec.remarks)
        elif rt_low == "user interaction":
            user_interactions.append({"date": rec.date, "remarks": rec.remarks})

        if rec.method and rec.method not in methods_run:
            methods_run.append(rec.method)

        if rt_low in {"run status", "run"}:
            if rem_low == "running":
                final_run_status = "Running"
                current_run = {
                    "method": rec.method,
                    "start_time": rec.date,
                    "end_time": "",
                    "status": "Running",
                    "worklists": [],
                    "statements": 0,
                }
                runs.append(current_run)
            elif any(tok in rem_low for tok in ("finished", "aborted", "stopped", "error", "failed")):
                final_run_status = rec.remarks
                if current_run is not None and (not rec.method or current_run["method"] == rec.method):
                    current_run["end_time"] = rec.date
                    current_run["status"] = rec.remarks
                    current_run = None
                else:
                    runs.append(
                        {
                            "method": rec.method,
                            "start_time": rec.date,
                            "end_time": rec.date,
                            "status": rec.remarks,
                            "worklists": [],
                            "statements": 0,
                        }
                    )
        elif rt_low in {"statement", "command"}:
            if current_run is not None:
                current_run["statements"] += 1
            if rec.statement.lower() == "loadworklist" or ".gwl" in rem_low:
                m = GWL_AUDIT_RE.search(rec.remarks)
                entry = {
                    "date": rec.date,
                    "method": rec.method,
                    "script": rec.script,
                    "source_file": m.group(1).strip() if m else rec.remarks,
                    "target_file": m.group(2).strip() if m and m.group(2) else "",
                }
                worklists_loaded.append(entry)
                if current_run is not None:
                    current_run["worklists"].append(entry["source_file"])

    return {
        "total_records": len(records),
        "methods_run": methods_run,
        "run_count": len(runs),
        "runs": runs,
        "worklists_loaded": worklists_loaded,
        "instrument_events": instrument_events,
        "user_interactions": user_interactions,
        "final_run_status": final_run_status,
    }


def classify_log_entry(entry: LogEntry) -> tuple[str, bool, str, str]:
    """Classify a Warning/Error LogEntry into (category, actionable, description, suggested_fix)."""
    combined = entry.message
    if entry.children.get("ResultStatus"):
        combined = f"{combined} {entry.children['ResultStatus']}"
    if entry.children.get("Exception") and "Loading workspace delta" not in combined:
        combined = f"{combined}\n{entry.children['Exception']}"

    for rule in FAULT_RULES:
        for pat in rule["patterns"]:
            if pat.search(combined):
                return (
                    rule["category"],
                    rule["actionable"],
                    rule["description"],
                    rule["suggested_fix"],
                )

    if entry.severity.lower() in ERROR_SEVERITIES:
        return (
            "run_aborted_or_exception",
            True,
            "Runtime error reported by FluentControl.",
            "Inspect the raw error message and surrounding trace entries before re-running.",
        )

    return (
        "unclassified",
        True,
        "Unclassified FluentControl warning.",
        "Review raw warning message and channel to determine whether deck or method adjustment is required.",
    )


def _parse_waypoint_line(line: str) -> dict[str, float]:
    values: dict[str, float] = {}
    for key, num in KV_COORD_RE.findall(line):
        values[key.upper()] = float(num)
    return values


def _extract_motion_plans(entries: list[LogEntry]) -> tuple[list[MotionPlan], int]:
    plans: list[MotionPlan] = []
    completed_positions = 0

    for entry in entries:
        msg = entry.message
        arm_match = PATH_ARM_RE.search(entry.channel)
        arm = arm_match.group(1).strip() if arm_match else ""
        if not arm:
            for candidate in ("FCA", "RGA", "MCA384", "MCA96", "MCA"):
                if candidate in entry.channel.upper():
                    arm = candidate
                    break

        if "Try-Path" in msg and "X=" in msg:
            waypoints: list[dict[str, float]] = []
            for line in msg.splitlines():
                if "X=" in line and "Y=" in line:
                    wp = _parse_waypoint_line(line)
                    if "X" in wp and "Y" in wp:
                        waypoints.append(wp)
            if not waypoints:
                continue
            start = waypoints[0]
            target = waypoints[-1]
            start_z = start.get("Z0", start.get("Z", 0.0))
            target_z = target.get("Z0", target.get("Z", 0.0))
            z_channels = {k: v for k, v in target.items() if k.startswith("Z")}
            spacing = target.get("Y1", target.get("S"))
            t_match = TRY_PATH_TIME_RE.search(msg)
            plans.append(
                MotionPlan(
                    timestamp=entry.timestamp,
                    arm=arm or "Unknown",
                    xyz=[round(target["X"], 3), round(target["Y"], 3), round(target_z, 3)],
                    start_xyz=[round(start["X"], 3), round(start["Y"], 3), round(start_z, 3)],
                    spacing_mm=round(spacing, 3) if spacing is not None else None,
                    plan_time_ms=float(t_match.group(1)) if t_match else None,
                    waypoints_count=len(waypoints),
                    z_channels=z_channels,
                    source="try_path",
                )
            )
        elif "Current position after move" in msg:
            completed_positions += 1
        elif arm and BRACKET_XYZ_RE.search(msg):
            m = BRACKET_XYZ_RE.search(msg)
            if m:
                xyz = [round(float(m.group(1)), 3), round(float(m.group(2)), 3), round(float(m.group(3)), 3)]
                plans.append(
                    MotionPlan(
                        timestamp=entry.timestamp,
                        arm=arm,
                        xyz=xyz,
                        start_xyz=xyz,
                        source="bracket_xyz",
                    )
                )

    return plans, completed_positions


def _match_standard_pitch(delta_mm: float, tolerance: float = 0.15) -> str:
    for label, pitch in STANDARD_PITCHES_MM:
        if abs(delta_mm - pitch) <= tolerance:
            return label
    return "custom"


def _verify_well_pitches(plans: list[MotionPlan]) -> dict[str, Any]:
    tip_spacings = sorted({p.spacing_mm for p in plans if p.spacing_mm is not None})
    steps: list[WellPitchStep] = []

    # Group distinct target (X, Y) coordinates per arm
    by_arm: dict[str, list[list[float]]] = {}
    for plan in plans:
        pts = by_arm.setdefault(plan.arm, [])
        if not any(abs(p[0] - plan.xyz[0]) < 0.05 and abs(p[1] - plan.xyz[1]) < 0.05 for p in pts):
            pts.append(plan.xyz)

    for arm, pts in by_arm.items():
        # Check same-X columns (varying Y)
        cols: dict[float, list[list[float]]] = {}
        for pt in pts:
            key = round(pt[0], 1)
            cols.setdefault(key, []).append(pt)
        for col_pts in cols.values():
            if len(col_pts) < 2:
                continue
            ordered = sorted(col_pts, key=lambda p: p[1], reverse=True)
            for a, b in zip(ordered, ordered[1:]):
                delta = round(abs(a[1] - b[1]), 3)
                if 2.0 <= delta <= 30.0:
                    steps.append(
                        WellPitchStep(
                            arm=arm,
                            axis="Y",
                            from_xyz=a,
                            to_xyz=b,
                            delta_mm=delta,
                            standard_match=_match_standard_pitch(delta),
                        )
                    )

        # Check same-Y rows (varying X)
        rows: dict[float, list[list[float]]] = {}
        for pt in pts:
            key = round(pt[1], 1)
            rows.setdefault(key, []).append(pt)
        for row_pts in rows.values():
            if len(row_pts) < 2:
                continue
            ordered = sorted(row_pts, key=lambda p: p[0])
            for a, b in zip(ordered, ordered[1:]):
                delta = round(abs(b[0] - a[0]), 3)
                if 2.0 <= delta <= 30.0:
                    steps.append(
                        WellPitchStep(
                            arm=arm,
                            axis="X",
                            from_xyz=a,
                            to_xyz=b,
                            delta_mm=delta,
                            standard_match=_match_standard_pitch(delta),
                        )
                    )

    sbs_96_verified = any(s.standard_match.startswith("96-well") for s in steps) or (
        len(plans) > 0 and all(p.spacing_mm == 9.0 for p in plans if p.spacing_mm is not None)
    )
    return {
        "total_motion_plans": len(plans),
        "tip_spacing_values_mm": tip_spacings,
        "adjacent_well_steps": [asdict(s) for s in steps],
        "sbs_96_pitch_verified": sbs_96_verified,
    }


def diagnose_run(
    *,
    ulf_path: str | Path | None = None,
    ulf_text: str | None = None,
    audit_path: str | Path | None = None,
    audit_text: str | None = None,
) -> DiagnosticReport:
    """Run full diagnostic analysis on a FluentControl ULF TraceLog and/or AuditTrail CSV."""
    entries: list[LogEntry] = []
    ulf_source = ""
    if ulf_path is not None:
        ulf_source = str(ulf_path)
        entries = parse_ulf_xml(Path(ulf_path))
    elif ulf_text is not None:
        ulf_source = "<inline>"
        entries = parse_ulf_xml(ulf_text)

    audit_records: list[AuditRecord] = []
    audit_source = ""
    if audit_path is not None:
        audit_source = str(audit_path)
        audit_records = parse_audit_trail(Path(audit_path))
    elif audit_text is not None:
        audit_source = "<inline>"
        audit_records = parse_audit_trail(audit_text)

    warning_cats: dict[str, DiagnosticCategory] = {}
    error_cats: dict[str, DiagnosticCategory] = {}
    raw_warnings = 0
    raw_errors = 0
    actionable_warnings = 0
    benign_warnings = 0

    # An isolated workspace API notice also occurs on ordinary 1080 runs.
    # During a failed frame conversion the same notice needs investigation.
    migration = any(
        "instrument size does not match the worktable representations" in e.message.lower()
        or "VX_APPFR_001_043" in e.message
        or "Error during CreateWorktableJob" in e.message
        for e in entries
    )
    for entry in entries:
        sev = entry.severity.strip().lower()
        if sev not in WARNING_SEVERITIES and sev not in ERROR_SEVERITIES:
            continue
        is_error = sev in ERROR_SEVERITIES
        cat_name, actionable, desc, fix = classify_log_entry(entry)
        if migration and "workspace is not in the api" in entry.message.lower():
            cat_name, actionable = "workspace_api_missing_during_migration", True
            desc = "The workspace API did not recognize a workspace during a failed worktable conversion."
            fix = "Check workspace hashes and transfer errors before using this datastore."
        bucket = error_cats if is_error else warning_cats

        if is_error:
            raw_errors += 1
        else:
            raw_warnings += 1
            if actionable:
                actionable_warnings += 1
            else:
                benign_warnings += 1

        if cat_name not in bucket:
            bucket[cat_name] = DiagnosticCategory(
                category=cat_name,
                severity="error" if is_error else "warning",
                actionable=actionable,
                count=0,
                description=desc,
                suggested_fix=fix,
            )
        cat = bucket[cat_name]
        cat.count += 1
        compact_msg = " ".join(entry.message.split())[:220]
        if compact_msg and compact_msg not in cat.sample_messages and len(cat.sample_messages) < 3:
            cat.sample_messages.append(compact_msg)
        if entry.timestamp and len(cat.timestamps) < 10:
            cat.timestamps.append(entry.timestamp)

    motion_plans, completed_positions = _extract_motion_plans(entries)
    pitch_info = _verify_well_pitches(motion_plans)
    audit_summary = summarize_audit_trail(audit_records) if audit_records else {}

    recommendations: list[str] = []
    for bucket in (error_cats, warning_cats):
        for cat in bucket.values():
            if cat.actionable and cat.suggested_fix not in recommendations:
                recommendations.append(f"[{cat.category} x{cat.count}] {cat.suggested_fix}")

    return DiagnosticReport(
        ulf_source=ulf_source,
        audit_source=audit_source,
        total_log_entries=len(entries),
        raw_warning_count=raw_warnings,
        raw_error_count=raw_errors,
        actionable_warning_count=actionable_warnings,
        benign_warning_count=benign_warnings,
        deduplicated_warning_category_count=len(warning_cats),
        deduplicated_error_category_count=len(error_cats),
        warning_categories=warning_cats,
        error_categories=error_cats,
        motion_plans=motion_plans,
        completed_positions_count=completed_positions,
        well_pitch_verification=pitch_info,
        audit_summary=audit_summary,
        recommendations=recommendations,
    )


def format_report(report: DiagnosticReport) -> str:
    """Format a concise human-readable diagnostic report."""
    lines = [
        f"TraceLog entries: {report.total_log_entries}",
        f"Raw warnings: {report.raw_warning_count} "
        f"(actionable={report.actionable_warning_count}, benign={report.benign_warning_count}, "
        f"categories={report.deduplicated_warning_category_count})",
        f"Raw errors: {report.raw_error_count} (categories={report.deduplicated_error_category_count})",
    ]
    if report.error_categories:
        lines.append("Error categories:")
        for cat in report.error_categories.values():
            lines.append(f"  - {cat.category}: {cat.count} ({cat.description})")
    if report.warning_categories:
        lines.append("Warning categories:")
        for cat in report.warning_categories.values():
            tag = "actionable" if cat.actionable else "benign"
            lines.append(f"  - {cat.category} [{tag}]: {cat.count} ({cat.description})")
    if report.motion_plans:
        pitch = report.well_pitch_verification
        lines.append(
            f"Motion plans: {len(report.motion_plans)} | "
            f"Tip spacing={pitch.get('tip_spacing_values_mm')} mm | "
            f"Adjacent well steps={len(pitch.get('adjacent_well_steps', []))} | "
            f"SBS 96-well verified={pitch.get('sbs_96_pitch_verified')}"
        )
    if report.audit_summary:
        lines.append(
            f"AuditTrail: records={report.audit_summary.get('total_records', 0)}, "
            f"runs={report.audit_summary.get('run_count', 0)}, "
            f"final_status={report.audit_summary.get('final_run_status') or '-'}"
        )
    if report.recommendations:
        lines.append("Recommendations:")
        for rec in report.recommendations:
            lines.append(f"  * {rec}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Diagnose FluentControl .ulf TraceLog XML and AuditTrail CSV files.")
    parser.add_argument("--ulf", help="Path to FluentControl .ulf / .ulf.xml TraceLog.")
    parser.add_argument("--audit", help="Path to FluentControl AuditTrail_*.csv.")
    parser.add_argument("--json", action="store_true", help="Output structured JSON.")
    args = parser.parse_args(argv)

    if not args.ulf and not args.audit:
        parser.error("Provide at least one of --ulf or --audit.")

    report = diagnose_run(ulf_path=args.ulf, audit_path=args.audit)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
