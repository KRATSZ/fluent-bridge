"""Offline ULF projection. Only numbers, parsed times and closed vocabularies leave here."""

from __future__ import annotations

import hashlib
import math
import re
from datetime import datetime
from pathlib import Path

_ACTIONS = {
    "gettips": "TipPick", "tippick": "TipPick", "picktips": "TipPick",
    "droptips": "TipDrop", "tipdrop": "TipDrop", "aspirate": "Aspirate",
    "dispense": "Dispense", "move": "Move", "transfer": "Transfer",
    "grip": "Grip", "release": "Release",
}
_STATIONS = {"27/4", "33/4", "33/5", "waste_chute", "3-1", "4-1", "mca_nest"}
_GUV = {"TipPick": "27/4", "Aspirate": "33/5", "Dispense": "33/4", "TipDrop": "waste_chute"}
_STATUSES = {"PASSED", "PASSED_WITH_WARNINGS", "FAILED", "UNKNOWN", "PARTIAL"}
_COORD = re.compile(r"\b(X|Y|Y1|S|Z\d*)\s*[:=]\s*(-?\d+(?:\.\d+)?)")
_EXEC = re.compile(r"Execution parameters for '([^']+)' at line (\d+)")


def _number(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)) or not math.isfinite(float(value)):
        raise ValueError("Non-numeric OEM trajectory value")
    return float(value)


def _xyz(point) -> list[float]:
    if isinstance(point, dict):
        for key in ("oem_xyz_mm", "xyz_mm", "xyz", "target_xyz_mm", "planned_xyz_mm", "position_mm", "target"):
            if key in point:
                return _xyz(point[key])
        if "x_mm" in point:
            point = [point.get(k) for k in ("x_mm", "y_mm", "z_mm")]
        elif "X" in point:
            point = [point["X"], point.get("Y"), point.get("Z0", point.get("Z"))]
        else:
            point = [point.get(k) for k in "xyz"]
    if not isinstance(point, (tuple, list)) or len(point) != 3:
        raise ValueError("Incomplete OEM position")
    return [round(_number(v), 6) for v in point]


def _action(value: str) -> str:
    return _ACTIONS.get(re.sub(r"[\s_-]", "", value.lower()), "Move")


def _arm(value: str) -> str:
    match = re.fullmatch(r"(FCA|RGA|MCA384)(?:\s*\d+)?", value.strip().upper())
    if not match:
        raise ValueError("Unsupported OEM arm")
    return match[1]


def _well(index: int) -> str:
    if index not in range(96):
        raise ValueError("Invalid 96-well index")
    return f"{'ABCDEFGH'[index % 8]}{index // 8 + 1}"


def _trace_rows(entries) -> list[dict]:
    """Parse all vertices, including the via points omitted by target-only summaries."""
    plans = []
    command = {}
    for ts, channel, message in entries:
        match = _EXEC.search(message)
        if match:
            line = int(match[2])
            if line != command.get("line"):
                command = {"line": line, "action": _action(match[1])}
            tip = re.search(r"(?:Tip Selection \(no label\)|ModifiedSelectedTipIndexes):\s*(\d+)", message)
            if tip:
                command["channel"] = int(tip[1]) + 1  # ULF Z0 -> FCA_CH1
            volume = re.search(r"Volumes:\s*\(0,\s*([\d.]+)\)", message)
            if volume:
                command["volume_ul"] = _number(volume[1])
            well = re.search(r"(?:Selection of Wells|ModifiedSelectedWellIndexes):\s*(\d+)", message)
            if well and command["action"] in {"Dispense", "TipPick"}:
                command["well"] = _well(int(well[1]))
        elif "Try-Path" in message and "X=" in message:
            points = [dict(_COORD.findall(row)) for row in message.splitlines() if "X=" in row and "Y=" in row]
            if not points:
                raise ValueError("Missing ULF plan vertices")
            plans.append({**command, "timestamp": ts, "arm": channel.rsplit("/", 1)[-1],
                          "path": [_xyz(p) for p in points], "xyz": _xyz(points[-1]), "completed_positions": []})
        elif "Current position after move" in message and plans:
            plans[-1]["completed_positions"].append({"timestamp": ts, "xyz": _xyz(dict(_COORD.findall(message)))})
    return plans


def audited_plans(run_dir: Path, steps: dict, audit: dict) -> list[dict]:
    """The 1080 JSON caps key_steps at 250. Check its prefix against this same run's audited ULF."""
    if steps.get("total_parsed_entries") != audit["receipt_records"]:
        raise ValueError("OEM trace and receipt counts disagree")
    if isinstance(steps.get("motion_plans"), list):
        return steps["motion_plans"]
    limited = _trace_rows((e["timestamp"], e["channel"], e["message"]) for e in steps["key_steps"])
    full = run_dir / "oem_tracelog_delta.ulf.xml"
    if not full.exists():
        return limited
    # Optional private input parser is never imported by a sample-only build.
    from metabiofab_d28.fluent_tools.log_diagnostics import parse_ulf_xml

    if hashlib.sha256(full.read_bytes()).hexdigest() != audit["raw_log_sha256"]:
        raise ValueError("ULF digest differs from audited run")
    entries = parse_ulf_xml(full)
    plans = _trace_rows((e.timestamp, e.channel, e.message) for e in entries)
    if len(entries) != audit["records"] or len(limited) > len(plans):
        raise ValueError("ULF audit length mismatch")
    for a, b in zip(limited, plans):
        if any(a[key] != b[key] for key in ("timestamp", "path", "action", "line")):
            raise ValueError("JSON summary and ULF plans disagree")
    targets = [(s["line"], _action(s["command"]), _xyz(s)) for s in steps["pipetting_steps"] if s.get("xyz_mm")]
    if targets != [(p["line"], p["action"], p["xyz"]) for p in plans]:
        raise ValueError("ULF commands or target coordinates differ from action summary")
    return plans


def _deck_xy(stations: dict, station: str, well: str | None) -> list[float] | None:
    """D28 deck CAD: +Y toward row A. No independent Z match for different labware."""
    if station not in stations:
        return None
    x, y, _ = stations[station]["center_m"]
    x, y = x * 1000, y * 1000
    if well and station in {"27/4", "33/4"}:
        x += (int(well[1:]) - 6.5) * 9
        y += (3.5 - "ABCDEFGH".index(well[0])) * 9
    return [round(x, 6), round(y, 6)]


def _timestamp(row: dict) -> str | None:
    value = row.get("timestamp") or row.get("timestamp_local") or row.get("timestamp_utc")
    if not value:
        return None
    return datetime.fromisoformat(value).isoformat(timespec="milliseconds")


def _plan_commands(plans: list[dict], source: dict) -> None:
    """Join the v1 trajectory producer's one-based step IDs and zero-based channel IDs."""
    steps = {s["step"]: s for s in source.get("steps", []) if isinstance(s, dict) and "step" in s}
    for p in plans:
        command = steps.get(p.get("step"), {})
        for key in ("arm", "action", "well", "station", "volume_ul", "channel", "channels_ul"):
            if command.get(key) is not None and p.get(key) is None:
                p[key] = command[key]
        wells = p.get("well")
        if (type(wells) is int and source.get("schema_version") == "oem_sim_3d_trajectory_v1"
                and _action(p.get("action") or "") in {"Dispense", "TipPick"}):
            p["well"] = _well(wells - 1)
        if "completed_positions" in p:
            p["completed_positions"] = list(p["completed_positions"])


def _split_reports(plans: list[dict], reports: list) -> list[dict]:
    """Match within each arm. Preserve initial telemetry that predates its first plan."""
    if not reports:
        return []
    if not isinstance(reports, list) or any(p.get("completed_positions") for p in plans):
        raise ValueError("Ambiguous OEM completion sources")
    times = [_timestamp(p) for p in plans]
    initial = []
    for i, report in enumerate(reports):
        row = report if isinstance(report, dict) else {"xyz": report}
        stamp, step = _timestamp(row), row.get("step")
        arm = _arm(row["arm"]) if row.get("arm") else None
        matches = [j for j, p in enumerate(plans)
                   if (arm is None or _arm(p.get("arm", "FCA")) == arm)
                   and (step is None or p.get("step", j + 1) == step)]
        if not matches:
            raise ValueError("Orphan OEM completion")
        if stamp and all(times):
            idx = max((j for j in matches if datetime.fromisoformat(times[j]) <= datetime.fromisoformat(stamp)),
                      default=-1)
            if idx < 0 and arm and step is None:
                initial.append(row)
                continue
        elif len(matches) == 1:
            idx = matches[0]
        elif len(reports) == len(plans) and i in matches:
            idx = i
        else:
            raise ValueError("Ambiguous OEM completion association")
        if idx < 0:
            raise ValueError("Orphan OEM completion")
        plans[idx].setdefault("completed_positions", []).append(row)
    return initial


def _normalise(plans: list[dict], cross: bool, stations: dict) -> list[dict]:
    result = []
    for i, p in enumerate(plans):
        arm = _arm(p.get("arm", "FCA"))
        action = _action(p.get("action") or p.get("phase") or p.get("command") or "Move")
        station = _GUV[action] if cross else p.get("station", p.get("station_id"))
        station = station if station in _STATIONS else None
        well = p.get("well", p.get("dest_well"))
        well = well if isinstance(well, str) and re.fullmatch(r"[A-H](?:[1-9]|1[0-2])", well) else None
        channels = []
        if arm == "FCA" and p.get("channels_ul"):
            for k, v in p["channels_ul"].items():
                if not re.fullmatch("[0-7]", str(k)):
                    raise ValueError("Invalid ULF channel index")
                channels.append({"channel": int(k) + 1, "volume_ul": _number(v)})
        ch = p.get("channel")
        if ch is None and len(channels) == 1:
            ch = channels[0]["channel"]
        if ch is None and "channel_index" in p:
            ch = int(p["channel_index"]) + 1
        if arm == "FCA" and ch is not None:
            ch = int(ch) or 1
            if not 1 <= ch <= 8:
                raise ValueError("Invalid ULF channel")
        volume = p.get("volume_ul", p.get("volume_uL"))
        if volume is None and channels:
            volume = sum(c["volume_ul"] for c in channels)
        path = [_xyz(pt) for pt in (p.get("path") or p.get("waypoints") or p.get("path_xyz_mm") or [])]
        target = _xyz(p) if not path or any(k in p for k in ("xyz", "xyz_mm", "target_xyz_mm", "oem_xyz_mm")) else path[-1]
        start = p.get("start_xyz", p.get("start_xyz_mm"))
        if start is not None and (not path or path[0] != _xyz(start)):
            path.insert(0, _xyz(start))
        if not path or path[-1] != target:
            path.append(target)
        result.append({
            "step": i + 1, "arm": arm, "action": action, "channel": ch if arm == "FCA" else None,
            "volume_ul": _number(volume) if volume is not None else None, "channels": channels,
            "timestamp": _timestamp(p), "station": station, "well": well,
            "reference_xy_mm": _deck_xy(stations, station, well), "oem_xyz_mm": target, "path": path,
        })
    return result


def _project(rows: list[dict], cross: bool):
    # First ULF target per functional station sets its XY translation. All subsequent
    # wells use the SAME translation; B1/C1 are checks, not snapped onto CAD points.
    offsets = {}
    anchors = {}
    if cross:
        for w in rows:
            dest, ref = w["oem_xyz_mm"], w["reference_xy_mm"]
            w["is_alignment_anchor"] = w["station"] not in offsets
            offsets.setdefault(w["station"], [ref[i] - dest[i] for i in range(2)])
            anchors[tuple(dest[:2])] = offsets[w["station"]]

    def point(raw: list, t: float) -> dict:
        dx, dy = anchors[tuple(raw[:2])] if cross else (0, 0)
        return {
            "t_sec": round(t, 6), "oem_xyz_mm": raw,
            "mapped_xyz_mm": [round(raw[0] + dx, 6), round(raw[1] + dy, 6), raw[2]],
            "delta_mm": round(math.hypot(dx, dy), 6),
        }
    return point


def _pitch(rows: list[dict], supplied) -> float | None:
    if supplied is not None:
        return _number(supplied)
    wells = [r for r in rows if r["action"] == "Dispense" and r["well"]]
    gaps = []
    for a, b in zip(wells, wells[1:]):
        aw, bw = a["well"], b["well"]
        if a["station"] != b["station"] or abs(ord(aw[0]) - ord(bw[0])) + abs(int(aw[1:]) - int(bw[1:])) != 1:
            continue
        gap = math.dist(a["oem_xyz_mm"][:2], b["oem_xyz_mm"][:2])
        if gap > 0:
            gaps.append(round(gap, 5))
    return gaps[0] if gaps and len(set(gaps)) == 1 else None


def build_trajectory(model: str, source: dict, stations: dict) -> dict | None:
    """Accept motion_plans / waypoints, optional per-plan or flat completed_positions.

    xyz (mm) is the active tool point. A bare target list has no recorded arrival
    times, so only the explicitly marked presentation clock can be inferred.
    """
    if not isinstance(source, dict) or source.get("hardware_execution", False) is not False:
        raise ValueError("Expected simulation only")
    if (source.get("mode_enforced", source.get("mode", "sim")) not in ("sim", "-sim")
            or source.get("is_simulated_ui") is False
            or model not in ("780", "1080")
            or not re.fullmatch(rf"(?:Fluent\s*)?{model}(?:\s*-sim|_liqFCA_MCA_RGA)?",
                                str(source.get("instrument_model", model)), re.I)):
        raise ValueError("Unexpected OEM simulation model or mode")
    raw = source.get("motion_plans")
    if not isinstance(raw, list) or not raw:
        raw = source.get("waypoints")
    if not isinstance(raw, list) or not raw:
        return None
    plans = [dict(p) if isinstance(p, dict) else {"xyz": _xyz(p)} for p in raw]
    _plan_commands(plans, source)
    initial = _split_reports(plans, source.get("completed_positions", []))
    cross = model == "1080"
    rows = _normalise(plans, cross, stations)
    project = _project(rows, cross)
    timed = all(r["timestamp"] for r in rows)
    origin = min(datetime.fromisoformat(_timestamp(r)) for r in [rows[0], *initial]) if timed else None

    def elapsed(stamp: str) -> float:
        return round((datetime.fromisoformat(stamp) - origin).total_seconds(), 6)

    starts = [elapsed(r["timestamp"]) if timed else float(i) for i, r in enumerate(rows)]
    if any(b <= a for a, b in zip(starts, starts[1:])):
        timed = False
        starts = list(range(len(rows)))
    if initial and not timed:
        raise ValueError("Initial OEM positions require ordered plan times")

    def completion(r, fallback=None):
        stamp = _timestamp(r) if isinstance(r, dict) else None
        time = elapsed(stamp) if stamp and timed else fallback
        return {**project(_xyz(r), time), "timestamp": stamp}

    unplanned = [{**completion(r), "arm": _arm(r["arm"])} for r in initial]
    for i, (plan, row) in enumerate(zip(plans, rows)):
        start = starts[i]
        # Other arms can plan and finish during this one. Only a new plan on
        # this arm supersedes it. Never invent a completion for a replan.
        following = next((j for j in range(i + 1, len(rows)) if rows[j]["arm"] == row["arm"]), None)
        end = starts[following] if following is not None else start + 1
        reports = [completion(r, start + .85 * (end - start)) for r in plan.get("completed_positions", [])]
        dest = row["oem_xyz_mm"]
        # Time of the first simulator return, NOT plan computation time.
        arrival = reports[0]["t_sec"] if reports else start + .85 * (end - start)
        if arrival < start or any(b["t_sec"] < a["t_sec"] for a, b in zip(reports, reports[1:])):
            raise ValueError("Non-monotonic ULF positions")
        if following is not None and reports and reports[-1]["t_sec"] > end:
            raise ValueError("Completion after next ULF plan")
        row.update(project(dest, arrival))
        row["start_sec"] = start
        row["arrival_recorded"] = bool(timed and reports and reports[0]["timestamp"])
        row["mapping"] = "station_xy_translation" if cross else "direct_780"
        ref = row["reference_xy_mm"]
        row["station_delta_xy_mm"] = round(math.dist(row["mapped_xyz_mm"][:2], ref), 6) if ref else None
        row["completion_delta_mm"] = round(math.dist(dest, reports[0]["oem_xyz_mm"]), 6) if reports else None
        # Preserve every Try-Path vertex. ULF provides a plan timestamp, not per-vertex
        # execution times. Interpolate along the original polyline by travel distance.
        path = row["path"]
        lengths = [0.]
        for a, b in zip(path, path[1:]):
            lengths.append(lengths[-1] + math.dist(a, b))
        row["path"] = [project(p, start + (arrival - start) * s / lengths[-1] if lengths[-1] else arrival)
                       for p, s in zip(path, lengths)]
        row["completed_positions"] = reports
    paired = [w["completion_delta_mm"] for w in rows if w["completion_delta_mm"] is not None]
    last_sec = max((w["completed_positions"] or [w])[-1]["t_sec"] for w in rows)
    status = source.get("status", "UNKNOWN")
    return {
        "instrument_model": model, "label": f"Fluent {model} -sim",
        "status": status if status in _STATUSES else "UNKNOWN",
        "step_count": len(rows), "well_pitch_mm": _pitch(rows, source.get("well_pitch_mm")),
        "plan_vertex_count": sum(len(w["path"]) for w in rows),
        "initial_positions": unplanned,
        "completed_position_count": len(unplanned) + sum(len(w["completed_positions"]) for w in rows),
        "paired_plan_count": len(paired),
        "max_first_report_delta_mm": max(paired, default=None),
        "duration_sec": max(last_sec, .001),
        "timing": ("illustrative" if not timed else "ulf_with_interpolated_vertices"
                   if all(w["arrival_recorded"] for w in rows) else "ulf_with_unconfirmed_plans"),
        "mapping_note": ("1080 → 780 按工位平移 XY，保留原始 Z。吸头架对齐 27/4 A1，储液槽对齐 33/5 中心，"
                         "深孔板以 33/4 A1 为基准，废料口对齐模型废料口。两机耗材不同，未校准高度。"
                         if cross else "780 原厂 XYZ 直接投影，台面布局与模型不同，未对齐耗材。MCA384 仅标示工具点，模型为 MCA96。"),
        "delta_definition": "Δ 为映射与原厂坐标的三维距离，仅表示换算量。回报差为同臂首条完成位置与规划终点的距离，可能包含中间动作，不能当作真机误差。",
        "waypoints": rows,
    }


def validate_trajectories(tracks: list[dict]) -> None:
    """Reject inconsistent snapshots on build and before serving a static or bundled copy."""
    if not isinstance(tracks, list) or not tracks:
        raise ValueError("Missing OEM trajectories")
    models = set()
    for track in tracks:
        model, rows = track["instrument_model"], track["waypoints"]
        initial = track.get("initial_positions", [])
        if (model not in ("780", "1080") or model in models or track["label"] != f"Fluent {model} -sim"
                or track["status"] not in _STATUSES or not rows or track["step_count"] != len(rows)
                or track["plan_vertex_count"] != sum(len(w["path"]) for w in rows)
                or track["completed_position_count"] != len(initial) + sum(len(w["completed_positions"]) for w in rows)):
            raise ValueError("Inconsistent OEM trajectory summary")
        models.add(model)
        last_by_arm = {}
        paired = []
        def check_point(pt, previous):
            a, b = pt["oem_xyz_mm"], pt["mapped_xyz_mm"]
            if (any(_xyz(x) != x for x in (a, b)) or a[2] != b[2] or (model == "780" and a != b)
                    or abs(math.dist(a, b) - _number(pt["delta_mm"])) > 1e-6 or _number(pt["t_sec"]) < previous):
                raise ValueError("Invalid OEM point")
            return pt["t_sec"]

        for point in initial:
            arm = _arm(point["arm"])
            if arm not in {row["arm"] for row in rows}:
                raise ValueError("Unrecognized initial arm")
            last_by_arm[arm] = check_point(point, last_by_arm.get(arm, 0))
        for i, row in enumerate(rows, 1):
            path, reports, arm = row["path"], row["completed_positions"], row["arm"]
            if (row["step"] != i or row["action"] not in _ACTIONS.values() or arm != _arm(arm)
                    or not path or row["start_sec"] < last_by_arm.get(arm, 0)
                    or (i > 1 and row["start_sec"] < rows[i-2]["start_sec"])
                    or row["station"] not in _STATIONS | {None}
                    or row["mapping"] != ("direct_780" if model == "780" else "station_xy_translation")
                    or any(row[k] != path[-1][k] for k in ("t_sec", "oem_xyz_mm", "mapped_xyz_mm", "delta_mm"))):
                raise ValueError("Inconsistent OEM waypoint")
            last = row["start_sec"]
            for pt in [*path, *reports]:
                last = check_point(pt, last)
            last_by_arm[arm] = last
            first = round(math.dist(row["oem_xyz_mm"], reports[0]["oem_xyz_mm"]), 6) if reports else None
            if first != row["completion_delta_mm"] or (not reports and row["arrival_recorded"]):
                raise ValueError("Invalid OEM completion delta")
            if first is not None:
                paired.append(first)
        if (track.get("paired_plan_count", len(paired)) != len(paired)
                or track.get("max_first_report_delta_mm", max(paired, default=None)) != max(paired, default=None)):
            raise ValueError("Invalid OEM completion summary")
        if "well_count" in track:
            dispenses = [w for w in rows if w["action"] == "Dispense"]
            aspirations = [w for w in rows if w["action"] == "Aspirate"]
            wells = {w["well"] for w in dispenses}
            if (None in wells or track["well_count"] != len(wells)
                    or track["dispensed_ul"] != sum(_number(w["volume_ul"]) for w in dispenses)
                    or track["aspirated_ul"] != sum(_number(w["volume_ul"]) for w in aspirations)):
                raise ValueError("Inconsistent OEM liquid summary")
        if track["duration_sec"] != max(*last_by_arm.values(), .001):
            raise ValueError("Invalid OEM duration")
