"""Build a replay from native ULF records without embedding user or host data."""

from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from typing import Any

from .log_diagnostics import KV_COORD_RE, PATH_ARM_RE, TRY_PATH_TIME_RE, diagnose_run, parse_ulf_xml
from . import copy3
from .sim_deck import water_worklist

TRAJECTORY_NAME = "oem_780_sim_3d_trajectory.json"
TRAJECTORY_FILES = {None: TRAJECTORY_NAME, 780: "oem_780_copy3_sim_3d_trajectory.json",
                    480: "oem_480_sim_3d_trajectory.json", 1080: "oem_1080_sim_3d_trajectory.json"}


_COMMAND = re.compile(r"Execution parameters for '(Get Tips|Drop Tips|Aspirate|Dispense)' at line (\d+):")
_ARM = re.compile(r"(?:FCA|RGA|MCA(?:96|384)?) ?\d*", re.I)
_TARGET = re.compile(
    r"Modified(?:FirstTipPosition|PositionFirstTip):\s*X\s*([-\d.]+),\s*Y\s*([-\d.]+),\s*Z\s*([-\d.]+)\s*mm"
)
_VOLUME = re.compile(r"\((\d+),\s*(\d+(?:\.\d+)?)\)\s*[uµμ]l\b", re.I)
_MICRO = re.compile(
    r"Channel:\s*(\d+)\s+Executing Microscript Command: (Aspirate|Dispense) Liquid\s+"
    r"Liquid Volume:\s*(-?\d+(?:\.\d+)?)\[ul\]"
)


def _position(text: str) -> dict[str, Any]:
    axes = {axis: float(value) for axis, value in KV_COORD_RE.findall(text)}
    z = axes.get("Z0", axes.get("Z"))
    if "X" not in axes or "Y" not in axes or z is None or not all(map(math.isfinite, axes.values())):
        raise ValueError("Incomplete OEM position. Missing axes cannot be inferred.")
    return {"xyz_mm": [axes["X"], axes["Y"], z], "spacing_mm": axes.get("Y1", axes.get("S")),
            "z_channels_mm": {k: v for k, v in axes.items() if k.startswith("Z")}}


def fca_tip_xyz(point: dict, channel: int) -> list[float]:
    """Convert the rear FCA axis reference into a physical channel position.

    Use Y1 from each Try-Path waypoint, S from each completion and the
    corresponding Z axis. Do not use any station or nominal pitch here.
    """
    index = channel - 1
    pitch = point["spacing_mm"]
    z_key = f"Z{index}"
    if not 0 <= index < 8 or not pitch or pitch <= 0 or z_key not in point["z_channels_mm"]:
        raise ValueError("Missing native FCA channel geometry.")
    x, y, _ = point["xyz_mm"]
    return [x, round(y - index * pitch, 6), point["z_channels_mm"][z_key]]


def build_trajectory(trace: Path, *, run_id: str, model: str, x_range_mm: float) -> dict[str, Any]:
    """Join parameter and modified-target records by command, line and arm.

    Plan waypoints share the planning timestamp. Each move completion has its
    own timestamp. Volume belongs to the command, never to each repeated move.
    """
    steps, plans, positions = [], [], []
    current: dict[str, dict[str, Any]] = {}
    first_time = None
    for number, entry in enumerate(parse_ulf_xml(trace), 1):
        msg = entry.message
        path = PATH_ARM_RE.search(entry.channel)
        arm = entry.channel.rsplit("/", 1)[-1].strip()
        if not _ARM.fullmatch(arm):
            continue
        command = _COMMAND.search(msg) if "/Scripting/" in entry.channel else None
        plan = path and "Try-Path" in msg and "X=" in msg
        completion = path and "Current position after move" in msg
        if not (command or plan or completion):
            continue
        stamp = datetime.fromisoformat(entry.timestamp)
        if first_time is None:
            first_time = stamp
        base = {"timestamp": entry.timestamp, "t_ms": round((stamp - first_time).total_seconds() * 1000, 3),
                "arm": arm, "ulf_record": number}
        if command:
            action = command[1].lower().replace(" ", "_")
            line = int(command[2])
            step = current.get(arm)
            target = _TARGET.search(msg)
            if (not step or step["action"] != action or step["line"] != line
                    or not target or step.get("xyz_mm") is not None):
                step = {**base, "step": len(steps) + 1, "action": action, "line": line,
                        "volume_ul": None, "channels_ul": {}, "xyz_mm": None}
                current[arm] = step
                steps.append(step)
            volumes = re.search(r"^Volumes:\s*([^\r\n]+)", msg, re.M)
            if volumes:
                values = {k: float(v) for k, v in _VOLUME.findall(volumes[1]) if float(v) > 0}
                if values:
                    step.update(channels_ul=values, volume_ul=sum(values.values()))
            wells = re.search(r"^Selection of Wells:\s*(\d+)\s*$", msg, re.M)
            if wells:
                step["well"] = int(wells[1]) + 1
            if target:
                step.update(xyz_mm=[float(v) for v in target.groups()], target_record=number,
                            target_timestamp=entry.timestamp)
            continue
        step = current.get(arm, {})
        base.update(step=step.get("step"), action=step.get("action", "move"), volume_ul=step.get("volume_ul"))
        if plan:
            points = [_position(line) for line in msg.splitlines() if "X=" in line or "Y=" in line]
            if not points:
                raise ValueError("Path record has no XYZ samples.")
            timing = TRY_PATH_TIME_RE.search(msg)
            plans.append({**base, **points[-1], "waypoints": points,
                          "plan_time_ms": float(timing[1]) if timing else None})
        elif completion:
            positions.append({**base, **_position(msg)})

    points = [p for plan in plans for p in plan["waypoints"]]
    actions = [s for s in steps if s["action"] in ("aspirate", "dispense")]
    return {
        "schema_version": "oem_sim_3d_trajectory_v1", "run_id": run_id, "instrument_model": model,
        "mode": "sim", "hardware_execution": False, "x_range_mm": x_range_mm,
        "source_ulf_sha256": sha256(trace.read_bytes()).hexdigest(),
        "coordinates": "OEM X,Y,Z0 (mm). Additional Z axes are per channel. Well numbers start at 1.",
        "timing": "OEM local timestamps. t_ms is relative to the first event. Waypoints have no individual clock.",
        "volume_scope": "Commanded uL per step, repeated on associated records. Null means no reported volume.",
        "counts": {"steps": len(steps), "liquid_steps": len(actions), "motion_plans": len(plans),
                   "waypoints": len(points), "completed_positions": len(positions),
                   "x_violations": sum(not 0 <= p["xyz_mm"][0] <= x_range_mm
                                       for p in points + positions + steps if p["xyz_mm"] is not None)},
        "steps": steps, "motion_plans": plans, "completed_positions": positions,
    }


def build_replay_with_labels(trace: Path, gwl: Path, *, water_model: int | None = None) -> dict[str, Any]:
    """Label OEM transfer coordinates only after matching every dose in order."""
    audit = trace.parent / "audit_trail_delta.csv"
    worklist = gwl.read_bytes()
    digest = sha256(worklist).hexdigest()
    model = water_model or 780
    replay = build_trajectory(trace, run_id=trace.parent.name, model=f"Fluent {model}", x_range_mm=copy3.RANGES[model])
    counts = replay["counts"]
    # The preserved 1080 simulation used the original GUV labware. Confirm
    # the model from the same run's native UI before applying that layout.
    if water_model == 1080:
        receipt = json.loads((trace.parent / "oem_sim_receipt.json").read_bytes())
        if (not receipt["ok"] or receipt["mode_enforced"] != "sim" or not receipt["is_simulated_ui"]
                or receipt["instrument_mode_ui"] != f"Instrument Mode: Simulated ({copy3.FLUENT_FAMILY_SPECS['1080']['config'][:-7]})"
                or receipt["worklist"]["used_sha256"] != digest or receipt["run_id"] != trace.parent.name):
            raise ValueError("Unverified 1080 simulation or worklist.")
    expected = water_worklist(worklist, model=None if water_model == 1080 else water_model)
    actual = [s for s in replay["steps"] if s["action"] in ("aspirate", "dispense")]
    if len(actual) != len(expected):
        raise ValueError("Liquid action count mismatch.")
    entries = parse_ulf_xml(trace)
    channel = copy3.CHANNEL.get(water_model, 1)
    zero = min(datetime.fromisoformat(x["timestamp"]) for k in ("steps", "motion_plans", "completed_positions")
               for x in replay[k])
    for cmd, step in zip(expected, actual):
        if any(cmd[k] != step.get(k) for k in ("action", "well", "volume_ul")):
            raise ValueError("GWL and ULF liquid steps disagree.")
        raw = entries[step["ulf_record"] - 1].message.splitlines()
        if ("Labware: " + cmd["labware"] not in raw or "Liquid class: Water Free Single" not in raw
                or step["channels_ul"] != {str(channel - 1): cmd["volume_ul"]} or step["arm"] != "FCA 1"):
            raise ValueError("ULF labware, channel or liquid class mismatch.")
        # Restrict the low-level motion event to this command's interval.
        # Initial instrument preparation has its own unrelated fluid motions.
        stop = (replay["steps"][step["step"]]["ulf_record"] - 1
                if step["step"] < len(replay["steps"]) else len(entries))
        events = []
        for index in range(step["ulf_record"], stop):
            e = entries[index]
            event = _MICRO.search(e.message) if e.channel.endswith("/Pipetting/FCA") else None
            if event and int(event[1]) == channel and event[2].lower() == step["action"]:
                elapsed = (datetime.fromisoformat(e.timestamp) - zero).total_seconds()
                events.append({"timestamp": e.timestamp, "t_ms": round(elapsed * 1000, 3),
                               "ulf_record": index + 1, "channel": channel,
                               "signed_command_ul": float(event[3])})
        if len(events) != 1:
            raise ValueError("Expected one FCA liquid microscript event per water transfer command.")
        step["liquid_event"] = events[0]
        step["labware"] = cmd["labware"]
        step["well_label"] = (chr(65 + (cmd["well"] - 1) % 8) + str((cmd["well"] - 1) // 8 + 1)
                              if cmd["action"] == "dispense" else "1")
    if water_model:
        replay["active_channel"] = channel
        replay["active_tip_coordinates"] = "X, Y - (channel - 1) * (Y1 or S), Z[channel - 1]. Raw xyz_mm retained."
        for step in replay["steps"]:
            if step["action"] in ("get_tips", "drop_tips"):
                raw = entries[step["target_record"] - 1].message.splitlines()
                if f"ModifiedSelectedTipIndexes: {channel - 1}" not in raw:
                    raise ValueError("Inconsistent DiTi channel.")
        for point in replay["motion_plans"] + replay["completed_positions"]:
            if point["arm"] == "FCA 1" and point["step"]:
                for p in [point, *point.get("waypoints", [])]:
                    p["active_tip_xyz_mm"] = fca_tip_xyz(p, channel)
    counts.update(aspirations=len(actual)//2, dispenses=len(actual)//2,
                  dispensed_ul=sum(s["volume_ul"] for s in actual if s["action"] == "dispense"))
    replay.update(source_gwl_sha256=digest, source_audit_sha256=sha256(audit.read_bytes()).hexdigest(),
                  labware_source="GWL and ULF agree on labware, well, volume, liquid class and active channel.",
                  liquid_event_scope="Signed microscript commands in uL at event time. Use step.volume_ul for "
                                     "the requested dose. Neither number is a measurement of delivered liquid.")
    return replay


def worklist_execution(trace: Path, script: str, start: str, end: str) -> list[dict[str, Any]]:
    """AuditTrail lists the load. The Scripting channel records both calls."""
    pattern = re.compile(re.escape(script) + r":Line\s+(\d+)\s*:\s*(Load|Execute) Worklist \(Worklist\)")
    events = []
    for index, entry in enumerate(parse_ulf_xml(trace), 1):
        match = pattern.fullmatch(entry.message.strip())
        if match and entry.channel == "Tecan/Fluent Control/Scripting" and start <= entry.timestamp <= end:
            events.append({"statement": match[2] + "Worklist", "line": int(match[1]),
                           "ulf_record": index, "msg_id": entry.msg_id, "timestamp": entry.timestamp})
    if [e["statement"] for e in events] != ["LoadWorklist", "ExecuteWorklist"]:
        raise ValueError("Missing or ambiguous ULF evidence of Load / Execute Worklist.")
    return events


def export_verified_trajectory(receipt: dict[str, Any], directory: Path, *, water_model: int | None = None) -> None:
    """Cross-check the replay against the actual GWL, AuditTrail and raw ULF.

    Refuse a replay with missing positions or volume, mismatched wells, a
    startup-only trace or an unverified rollback. Never backfill from a deck.
    """
    model = water_model or 780
    if (receipt["instrument_model"] != f"Fluent {model}" or receipt["instrument_x_range_mm"] != copy3.RANGES[model]
            or receipt["run_id"] != directory.name or receipt["mode_enforced"] != "sim"
            or receipt["hardware_execution"] is not False or not receipt["ui_simulated_verified"]
            or not receipt["method_started"] or not receipt["workspace_unchanged"]
            or not receipt["system_config_restored_sha256_match"] or not receipt["deck_check"]["ok"]
            or not receipt["worklist"]["audit_archive"]["matches_local"]):
        raise ValueError("Missing OEM simulation or rollback evidence.")
    trace = directory / "oem_tracelog_delta.ulf.xml"
    audit = directory / "audit_trail_delta.csv"
    worklist = (directory / "worklist_used.gwl").read_bytes()
    digest = sha256(worklist).hexdigest()
    if digest != receipt["worklist"]["used_sha256"] or digest != receipt["worklist"]["audit_archive"]["input_sha256"]:
        raise ValueError("Worklist digest mismatch.")
    diag = diagnose_run(ulf_path=trace, audit_path=audit)
    replay = build_replay_with_labels(trace, directory / "worklist_used.gwl", water_model=water_model)
    counts = replay["counts"]
    summary = diag.audit_summary
    if (summary["run_count"] != 1 or len(summary["worklists_loaded"]) != 1
            or summary["methods_run"] != [receipt["carrier"]["method"]]
            or summary["final_run_status"] not in ("Run finished successfully.", "Run finished with warning(s).")
            or not summary["runs"][0]["start_time"] or not summary["runs"][0]["end_time"]
            or diag.raw_error_count or diag.raw_warning_count != receipt["warning_count"]
            or not counts["motion_plans"] or not counts["completed_positions"] or counts["x_violations"]
            or counts["motion_plans"] != len(diag.motion_plans)
            or counts["completed_positions"] != diag.completed_positions_count
            or counts["waypoints"] != sum(plan.waypoints_count for plan in diag.motion_plans)
            or any(not step["xyz_mm"] for step in replay["steps"])):
        raise ValueError("Unconfirmed or incomplete OEM trajectory.")
    for key in ("warning", "error"):
        categories = getattr(diag, key + "_categories")
        receipt["tracelog"][key + "_categories"] = {k: v.count for k, v in categories.items()}
    receipt["tracelog"].update(liquid_step_count=counts["liquid_steps"], motion_plans=counts["motion_plans"],
                               waypoints=counts["waypoints"], completed_positions=counts["completed_positions"])
    receipt["audit_trail"].update(run_count=summary["run_count"], worklists_loaded=len(summary["worklists_loaded"]),
                                  start_time=summary["runs"][0]["start_time"], end_time=summary["runs"][0]["end_time"])
    receipt["tracelog"]["worklist_statements"] = worklist_execution(
        trace, receipt["carrier"]["script_name"], summary["runs"][0]["start_time"], summary["runs"][0]["end_time"]
    )
    if water_model:
        ids = [int(e.msg_id) for e in parse_ulf_xml(trace)]
        actions = ["get_tips", "aspirate", "dispense", "drop_tips"] * counts["aspirations"]
        if (ids != list(range(ids[0], ids[0] + len(ids))) or len(ids) != receipt["tracelog"]["total_parsed_entries"]
                or not receipt["infopad"]["infopad_found"] or not receipt["screenshot"]["captured"]
                or [s["action"] for s in replay["steps"]] != actions):
            raise ValueError("Missing contiguous native evidence for the water run.")
        receipt["tracelog"].update(first_msg_id=ids[0], last_msg_id=ids[-1], contiguous=True)
    dest = directory / TRAJECTORY_FILES[water_model]
    dest.write_text(json.dumps(replay, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    receipt["trajectory"] = dict(counts, sha256=sha256(dest.read_bytes()).hexdigest(),
                                 liquid_steps_match_worklist=True)
    receipt["artifacts"].update(trajectory_json=dest.name,
                                worklist_gwl="worklist_used.gwl",
                                deck_json=f"active_{model}_worktable.json",
                                deck_check_json="deck_check.json")
    if water_model == 780:
        from .alignment import ALIGNMENT_NAME, compare_copy3
        alignment = compare_copy3(directory, replay)
        evidence = directory / ALIGNMENT_NAME
        evidence.write_text(json.dumps(alignment, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        receipt["artifacts"]["alignment_json"] = evidence.name
        receipt["alignment"] = {k: v for k, v in alignment.items() if k != "rows"}
        if not alignment["sub_mm_xy"]:
            raise ValueError("Copy 3 XY alignment exceeds submillimetre tolerance.")
    receipt["artifact_sha256"] = {
        p.name: sha256(p.read_bytes()).hexdigest() for p in sorted(directory.iterdir())
        if p.is_file() and p.name != "oem_sim_receipt.json" and not p.name.startswith(".")
    }


# Backwards compatibility for existing simulation clients.
export_verified_780 = export_verified_trajectory
