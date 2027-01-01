"""Recheck a completed OEM 780 water simulation from its local evidence."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
from typing import Any

from .infopad_parser import parse_infopad
from .log_diagnostics import WARNING_SEVERITIES, classify_log_entry, diagnose_run, parse_ulf_xml
from .script_search import ScriptIndex
from .sim_deck import X_LIMIT_MM, check_deck
from .trajectory import TRAJECTORY_NAME, build_replay_with_labels, worklist_execution
from .zeia_parser import parse_gwl


def _digest(file: Path) -> str:
    return sha256(file.read_bytes()).hexdigest()


def warning_evidence(trace: Path, start: str, end: str) -> dict[str, Any]:
    """Split warnings by AuditTrail timestamps. Retain record numbers for every group."""
    phases = {"before_running": Counter(), "running_to_finish": Counter(), "after_finish": Counter()}
    groups = {}
    for number, entry in enumerate(parse_ulf_xml(trace), 1):
        if entry.severity.strip().lower() not in WARNING_SEVERITIES:
            continue
        phase = ("before_running" if entry.timestamp < start else
                 "after_finish" if entry.timestamp > end else "running_to_finish")
        category = classify_log_entry(entry)[0]
        msg = entry.message
        clamp = re.match(r"Move parameter '(\w+)' for 'P (\d+)' axis with value '([\d.]+)' "
                         r"is out of range and will be set to the '([\d.]+)' max value", msg)
        wait = re.match(r"Waiting in queue took (\d+) ms for (.*)\.", msg)
        if clamp:
            key = f"plunger_{clamp[1].lower()}_{clamp[3]}_to_{float(clamp[4]):.3f}"
        elif wait:
            key = "pathfinder_queue_wait"
        elif msg.startswith("Dropped Workspace called"):
            key = "workspace_drop_not_in_api"
        elif msg.startswith("GetCameraPositionOfWorkspace"):
            key = "workspace_camera_unknown"
        elif msg.startswith("WorktableVXDataStoreManager.Loading workspace delta"):
            key = "workspace_delta_id_missing"
        elif msg.startswith("VXState "):
            key = "unknown_touchtools_state"
        else:
            key = category
        phases[phase][key] += 1
        group = groups.setdefault(key, {"sample": msg[:250], "ulf_records": [], "count": 0})
        group["ulf_records"].append(number)
        group["count"] += 1
        if clamp:
            group.update(requested=float(clamp[3]), limit=float(clamp[4]))
            axes = group.setdefault("p_axes", {})
            axes[clamp[2]] = axes.get(clamp[2], 0) + 1
        if wait:
            group.setdefault("delays_ms", []).append(int(wait[1]))
    return {"audit_start": start, "audit_end": end, "groups": groups,
            "by_phase": {name: dict(counts) for name, counts in phases.items()},
            "totals": {name: sum(counts.values()) for name, counts in phases.items()}}


def _submerge_history(trace: Path, replay: dict[str, Any], detail: dict[str, Any]) -> None:
    """Correlate within a single FCA aspiration, never across two well transfers."""
    group = detail["groups"].get("liquid_submerge_insufficient")
    if not group:
        return
    entries = parse_ulf_xml(trace)
    records = []
    for step in replay["steps"]:
        if step["action"] != "aspirate":
            continue
        stop = step["liquid_event"]["ulf_record"]
        for warning in group["ulf_records"]:
            if not step["ulf_record"] < warning < stop:
                continue
            sample = {"step": step["step"], "warning_record": warning, "liquid_event_record": stop}
            for number in range(warning - 1, step["ulf_record"] - 1, -1):
                event = entries[number - 1]
                match = re.fullmatch(
                    r"Channel 1: Detection result: clld liquid detected, detected volume ([\d.]+) ul, available volume ([\d.]+)",
                    event.message.strip(), re.I,
                )
                if match and event.channel == entries[warning - 1].channel:
                    sample.update(clld_record=number, detected_volume_ul=float(match[1]),
                                  available_volume_logged=float(match[2]))
                    break
            records.append(sample)
    group["aspiration_context"] = records
    group["scope"] = ("Simulated controller values. A submerge warning alone cannot establish a low source fill. "
                      "The available-volume field has no explicit unit in this message.")


def recheck_780(directory: Path, previous: dict[str, Any]) -> dict[str, Any]:
    """Keep independent historical audits and supersede only the current 780 section."""
    trace = directory / "oem_tracelog_delta.ulf.xml"
    audit = directory / "audit_trail_delta.csv"
    gwl = directory / "worklist_used.gwl"
    ui = directory / "infopad_snapshot.json"
    receipt = json.loads((directory / "oem_sim_receipt.json").read_bytes())
    if (receipt["run_id"] != directory.name or not receipt["ok"] or not receipt["method_started"]
            or receipt["instrument_model"] != "Fluent 780" or receipt["instrument_x_range_mm"] != X_LIMIT_MM
            or receipt["mode_enforced"] != "sim" or receipt["hardware_execution"] is not False
            or not receipt["ui_simulated_verified"]):
        raise ValueError("Not a completed Fluent 780 simulation.")
    for file, expected in receipt["artifact_sha256"].items():
        if Path(file).name != file or _digest(directory / file) != expected:
            raise ValueError("Evidence digest mismatch.")
    report = json.loads(json.dumps(previous))
    if report.get("log_diagnostics", {}).get("780", {}).get("scope") != "method_run" and report.get("oem_780"):
        report.setdefault("prior_780_startup", {
            "oem_780": report["oem_780"], "log_diagnostics": report["log_diagnostics"]["780"],
            "infopad_parser": report["infopad_parser"]["780"],
        })
    d = diagnose_run(ulf_path=trace, audit_path=audit)
    a = d.audit_summary
    c = receipt["tracelog"]
    r = receipt["audit_trail"]
    replay = json.loads((directory / TRAJECTORY_NAME).read_bytes())
    if replay != build_replay_with_labels(trace, gwl):
        raise ValueError("Trajectory differs from the raw ULF or worklist.")
    warnings = {k: v.count for k, v in d.warning_categories.items()}
    errors = {k: v.count for k, v in d.error_categories.items()}
    wl = receipt["worklist"]
    deck_source = directory / "active_780_worktable.json"
    raw_deck = json.loads(deck_source.read_bytes())
    deck = check_deck(raw_deck)
    if (not deck["ok"] or _digest(deck_source) != receipt["deck_check"]["sha256"]
            or deck["workspace_name"] != receipt["carrier"]["workspace_name"]):
        raise ValueError("Unexpected worktable, consumables or X bounds.")
    local_match = _digest(gwl) == wl["used_sha256"] == wl["audit_archive"]["input_sha256"]
    match = (d.total_log_entries == c["total_parsed_entries"] and d.raw_warning_count == receipt["warning_count"]
             and warnings == c["warning_categories"] and errors == c["error_categories"]
             and d.raw_error_count == receipt["error_count"] == 0
             and len(d.motion_plans) == c["motion_plans"] == replay["counts"]["motion_plans"]
             and d.completed_positions_count == c["completed_positions"] == replay["counts"]["completed_positions"]
             and a["run_count"] == len(a["worklists_loaded"]) == 1
             and a["methods_run"] == [receipt["carrier"]["method"]]
             and a["final_run_status"] == r["run_finished_remark"])
    if not match or not local_match:
        raise ValueError("The raw evidence disagrees with the OEM receipt.")
    run = a["runs"][0]
    detail = warning_evidence(trace, run["start_time"], run["end_time"])
    _submerge_history(trace, replay, detail)
    script = worklist_execution(trace, receipt["carrier"]["script_name"], run["start_time"], run["end_time"])
    if script != c["worklist_statements"]:
        raise ValueError("Unexpected worklist script sequence.")
    if (sum(detail["totals"].values()) != d.raw_warning_count
            or run["start_time"] != r["start_time"] or run["end_time"] != r["end_time"]):
        raise ValueError("Incomplete ULF warning coverage or inconsistent run times.")
    report.setdefault("log_diagnostics", {})["780"] = {
        "run_id": directory.name, "status": receipt["status"], "scope": "method_run",
        "raw_log_sha256": _digest(trace), "audit_sha256": _digest(audit),
        "records": d.total_log_entries, "receipt_records": c["total_parsed_entries"],
        "added_by_reparse": d.total_log_entries - c["total_parsed_entries"],
        "warnings": d.raw_warning_count, "errors": d.raw_error_count,
        "actionable_warnings": d.actionable_warning_count, "other_warnings": d.benign_warning_count,
        "warning_categories": warnings, "error_categories": errors,
        "warning_evidence": detail, "worklist_statements": script,
        "warning_details": {k: {"description": v.description, "first_message": v.sample_messages[0][:450]
                                 if v.sample_messages else "", "count": v.count}
                            for k, v in d.warning_categories.items()},
        "pipetting_step_count": c["pipetting_step_count"], **replay["counts"],
        "audit_records": a["total_records"], "run_count": a["run_count"], "worklists": len(a["worklists_loaded"]),
        "matching_method": r["matched_method"], "has_running": r["has_running"],
        "finished_with_warnings": r["has_run_finished_with_warnings"],
        "finished_successfully": r["has_run_finished_successfully"],
        "has_error": r["has_error"], "has_abort": r["has_abort"],
        "matches_client_parser": match, "gwl_matches_local": local_match,
    }
    captured = json.loads(ui.read_bytes())
    native = captured["infopad"]
    panel = parse_infopad(captured)
    raw = captured["raw_snapshots"]
    measured = [parse_infopad(sample).total_lines_parsed for sample in raw]
    agree = (panel.summary["capture_available"] and native["infopad_found"]
             and raw[-1]["systemsw_pid"] == receipt["sim_config_switch"]["sim_pid"]
             and native == captured["snapshots"][-1] == receipt["infopad"]
             and panel.total_lines_parsed == native["entry_count"]
             and measured[-1] == native["native_entry_count"] == receipt["infopad_entry_count"])
    if not agree:
        raise ValueError("Missing or inconsistent native InfoPad capture.")
    report.setdefault("infopad_parser", {})["780"] = {
        "run_id": directory.name, "capture_scope": "method_post_run", "capture_sha256": _digest(ui),
        "native_panel_located": native["infopad_found"], "tabs": len(native["tabs"]),
        "samples": len(raw), "native_counts": measured, "selected_native_count": measured[-1],
        "all_messages": panel.total_lines_parsed, "warnings": len(panel.warnings),
        "errors": len(panel.blocking_errors), "infos": len(panel.infos),
        "capture_available": panel.summary["capture_available"], "matches_client_parser": agree,
    }
    commands = parse_gwl(gwl.read_text(encoding="utf-8-sig"), gwl.name).commands
    hits = ScriptIndex.build(gwl).search(limit=len(commands) + 1)
    if len(hits) != len(commands):
        raise ValueError("GWL index mismatch.")
    report.setdefault("zeia_parser", {})["local_gwl"] = {
        "records": len(commands), "record_types": dict(Counter(cmd.raw_command for cmd in commands)),
        "run_id": directory.name, "sha256": _digest(gwl),
    }
    report.setdefault("script_search", {})["local_gwl_hits"] = len(hits)
    report["oem_780"] = {
        k: receipt[k] for k in ("run_id", "status", "method_started", "ui_simulated_verified",
                                "system_config_restored_sha256_match", "workspace_unchanged", "trajectory")
    }
    report["oem_780"].update(methods_unchanged=receipt["sim_config_switch"]["methods_unchanged"],
                             receipt_sha256=_digest(directory / "oem_sim_receipt.json"))
    if c.get("rollover"):
        proof = json.loads((directory / "ulf_rollover.json").read_bytes())
        first, split = proof["archive_msg_ids"]
        next_id, last = proof["active_msg_ids"]
        ids = [int(entry.msg_id) for entry in parse_ulf_xml(trace)]
        if (proof != c["rollover"] or _digest(trace) != proof["combined_sha256"]
                or not proof["contiguous"] or next_id != split + 1
                or not first <= split < last or last - first + 1 != len(ids)
                or proof["records"] != len(ids) or ids != list(range(first, last + 1))):
            raise ValueError("Inconsistent native ULF rollover evidence.")
        report["oem_780"]["rollover"] = proof
    report["oem_780"]["worktable"] = {
        "name": deck["workspace_name"], "base": deck["base_unit"], "checked": deck["checked"],
        "x_extents_mm": [min(v["x_mm"][0] for v in deck["components"]),
                         max(v["x_mm"][1] for v in deck["components"])],
        "x_violations": deck["x_violation_count"], "fixed_frame_and_rails": len(deck["fixed_frame_and_rails"]),
        "scope": deck["scope"],
        "static_box_overlaps": [{"pair": [o["a"]["name"], o["b"]["name"]], "fraction": o["ratio"]}
                                for o in raw_deck["meta"].get("overlaps_top", [])],
    }
    # Keep startup / model migration events distinct from the worklist
    # interval. A clean method trace says nothing about the other phases.
    switch_log = directory / "switch_log_review.json"
    if switch_log.exists():
        phases = json.loads(switch_log.read_bytes())
        severity = phases["run_capture"]["severities"]
        if (sum(severity.values()) != d.raw_warning_count
                or any(k.lower() not in WARNING_SEVERITIES for k in severity)):
            raise ValueError("Independent simulator ULF interval disagrees with method trace.")
        report["oem_780"]["switch_log_review"] = dict(phases, sha256=_digest(switch_log))
    postflight = directory / "postflight_verification.json"
    if postflight.exists():
        final = json.loads(postflight.read_bytes())
        sw = receipt["sim_config_switch"]
        if (not final["sim_process_verified"] or final["systemsw_count"] != 1
                or final["systemsw_pid"] != sw["restored_systemsw_pid"]
                or final["guard_status"] != "OK" or final["mode_ui"] != "Mode: EDIT"
                or final["instrument_mode_ui"] != sw["restored_instrument_mode_ui"]
                or final["system_config_sha256"] != sw["orig_system_config_sha256"]
                or final["worklist_sha256"] != wl["original_sha256"]
                or final["workspaces"] != sw["snapshot"]["workspaces"]
                or final["methods"] != sw["snapshot"]["methods"]
                or any(final[k] != 0 for k in ("remaining_oem_tasks", "remaining_runner_processes",
                                               "runner_directories"))):
            raise ValueError("Independent final simulator check failed.")
        report["oem_780"]["postflight"] = dict(final, sha256=_digest(postflight))
    report["logs_rechecked_utc"] = report["generated_utc"] = datetime.now(timezone.utc).isoformat()
    report["scope_notes"] = [s for s in report.get("scope_notes", []) if not s.startswith("780 evidence ")]
    report["scope_notes"].append(
        "780 evidence covers one OEM simulation, including the worklist and the final native UIA panel. "
        "Earlier startup failures are separate. Commanded volumes and motion are simulated.")
    return report
