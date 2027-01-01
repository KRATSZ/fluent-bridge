"""Native-frame ULF replay. Only numbers, parsed times and closed vocabularies leave here."""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime
from pathlib import Path

from .chassis import FLUENT_FAMILY

TRACK_MODELS = {"780_copy3": "780", "480": "480", "1080": "1080", "780": "780"}
# Explicitly select the accepted runs. Failed attempts also have dated directories.
RUN_IDS = {
    "780_copy3": "sim-780-copy3",
    "480": "sim-480",
    "1080": "sim-1080",
    "780": "sim-780-guv",
}

_ACTIONS = {
    "gettips": "TipPick", "tippick": "TipPick", "picktips": "TipPick",
    "droptips": "TipDrop", "tipdrop": "TipDrop", "aspirate": "Aspirate",
    "dispense": "Dispense", "move": "Move", "transfer": "Transfer",
    "grip": "Grip", "release": "Release",
}
_STATIONS = {"27/4", "33/4", "33/5", "waste_chute", "3-1", "4-1", "mca_nest"}
_STATUSES = {"PASSED", "PASSED_WITH_WARNINGS", "FAILED", "UNKNOWN", "PARTIAL"}
_COORD = re.compile(r"\b(X|Y|Y1|S|Z\d*)\s*[:=]\s*(-?\d+(?:\.\d+)?)")
_EXEC = re.compile(r"Execution parameters for '([^']+)' at line (\d+)")


def _paired(left, right):
    """All pairs are sized lists. Reject truncation on older Python runtimes too."""
    if len(left) != len(right):
        raise ValueError("Mismatched trajectory lengths")
    return zip(left, right)


def _number(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)) or not math.isfinite(float(value)):
        raise ValueError("Non-numeric OEM trajectory value")
    return float(value)


def _xyz(point) -> list[float]:
    if isinstance(point, dict):
        for key in ("oem_xyz_mm", "active_tip_xyz_mm", "xyz_mm", "xyz", "target_xyz_mm", "planned_xyz_mm", "position_mm", "target"):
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
    return [_number(v) for v in point]


def _action(value: str) -> str:
    return _ACTIONS.get(re.sub(r"[\s_-]", "", value.lower()), "Move")


def _arm(value: str) -> str:
    match = re.fullmatch(r"(FCA|RGA|MCA96|MCA384)(?:\s*\d+)?", value.strip().upper())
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
    for a, b in _paired(limited, plans):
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
    if station == "33/5" and well == "Ch1":
        x -= 49.5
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
        if "active_tip_xyz_mm" in p:
            p["channel"] = source["active_channel"]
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


def _normalise(plans: list[dict], stations: dict) -> list[dict]:
    result = []
    for i, p in enumerate(plans):
        arm = _arm(p.get("arm", "FCA"))
        action = _action(p.get("action") or p.get("phase") or p.get("command") or "Move")
        station = p.get("station", p.get("station_id"))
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
            "step": i + 1, "command_step": p.get("step"), "arm": arm, "action": action,
            "channel": ch if arm == "FCA" else None,
            "volume_ul": _number(volume) if volume is not None else None, "channels": channels,
            "timestamp": _timestamp(p), "station": station, "well": well,
            "reference_xy_mm": _deck_xy(stations, station, well), "oem_xyz_mm": target, "path": path,
        })
    return result


def _point(raw: list, t: float | None = None) -> dict:
    # The deck and the overlay share one rigid frame. Never snap, clamp or
    # translate an OEM vertex onto a different model's consumables.
    mapped = list(raw)
    return {"t_sec": round(t, 6) if t is not None else None, "oem_xyz_mm": raw, "mapped_xyz_mm": mapped,
            "delta_mm": math.dist(raw, mapped)}


def _arrival(row: dict) -> float | None:
    """Only an actual matching return confirms the planned endpoint."""
    return next((p["t_sec"] for p in row["completed_positions"]
                 if p["timestamp"] and p["oem_xyz_mm"] == row["oem_xyz_mm"]), None)


def _completion_keyframes(initial: list, rows: list) -> list[dict]:
    # Preserve duplicates and simultaneous arms. Never insert plans or estimated times.
    frames = [dict(p, step=None, channel=None) for p in initial]
    frames.extend(dict(p, arm=row["arm"], step=row["step"], channel=row["channel"])
                  for row in rows for p in row["completed_positions"] if p["timestamp"])
    return sorted(frames, key=lambda p: p["t_sec"])


def _playback_prefix(row: dict, timed: bool) -> list[dict]:
    """Legacy consumers append completed_positions to path. End it before the first report.

    On a replan or a nonmatching first return, start from the initial point and
    let the reports drive the tool. Never project a future target onto that return.
    """
    path, reports = row["planned_waypoints"], row["completed_positions"]
    start = row["start_sec"]
    if timed and (not reports or reports[0]["t_sec"] != row["t_sec"]
                  or reports[0]["oem_xyz_mm"] != row["oem_xyz_mm"]):
        if reports and len(path) == 1:
            # A target on its own supplies no starting position. A renderer
            # can continue from the previous arm state or wait for a report.
            return []
        return [dict(path[0], t_sec=start)]
    end = row["t_sec"] if timed else row["estimated_end_sec"]
    lengths = [0.]
    for a, b in zip(path, path[1:]):
        lengths.append(lengths[-1] + math.dist(a["oem_xyz_mm"], b["oem_xyz_mm"]))
    return [dict(p, t_sec=round(start + (end - start) * s / lengths[-1] if lengths[-1] else end, 6))
            for p, s in _paired(path, lengths)]


def _keep_axes(point: dict, raw: dict, channel: int) -> None:
    """Retain OEM X/Y/Z0 alongside the actual tool point. No well coordinates enter this transform."""
    axis, pitch = _xyz(raw["xyz_mm"]), _number(raw["spacing_mm"])
    if type(channel) is not int or not 1 <= channel <= 8 or pitch <= 0:
        raise ValueError("Invalid native FCA geometry")
    tip = [axis[0], round(axis[1] - (channel - 1) * pitch, 6), _number(raw["z_channels_mm"][f"Z{channel-1}"])]
    if tip != point["oem_xyz_mm"] or tip != raw["active_tip_xyz_mm"]:
        raise ValueError("Active tip disagrees with native FCA axes")
    point.update(axis_xyz_mm=axis, spacing_mm=pitch)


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
    track_id = model
    model = TRACK_MODELS.get(track_id)
    if not model or not isinstance(source, dict) or source.get("hardware_execution", False) is not False:
        raise ValueError("Expected simulation only")
    if (any(source.get(k, "sim") not in ("sim", "-sim") for k in ("mode_enforced", "mode"))
            or source.get("is_simulated_ui", True) is not True
            or ("x_range_mm" in source and _number(source["x_range_mm"]) != FLUENT_FAMILY[model]["x_range_mm"])
            or not re.fullmatch(rf"(?:Fluent\s*)?{model}(?:\s*-sim|_(?:liq|air)FCA(?:_MCA(?:96)?)?(?:_RGA)?)?",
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
    rows = _normalise(plans, stations if model == "780" else {})
    if model == "480" and any(row["arm"] not in FLUENT_FAMILY[model]["arms"] for row in rows):
        raise ValueError("Fluent 480 has no MCA in this sandbox")
    timed = all(r["timestamp"] for r in rows)
    origin = min(datetime.fromisoformat(_timestamp(r)) for r in [rows[0], *initial]) if timed else None

    def elapsed(stamp: str) -> float:
        return round((datetime.fromisoformat(stamp) - origin).total_seconds(), 6)

    starts = [elapsed(r["timestamp"]) if timed else float(i) for i, r in enumerate(rows)]
    if any(b < a for a, b in zip(starts, starts[1:])):
        raise ValueError("Non-monotonic ULF plans")
    if initial and not timed:
        raise ValueError("Initial OEM positions require ordered plan times")

    def completion(r, fallback=None):
        stamp = _timestamp(r) if isinstance(r, dict) else None
        if stamp and not timed:
            raise ValueError("Cannot align a timed return without the plan clock")
        time = elapsed(stamp) if stamp and timed else fallback
        return {**_point(_xyz(r), time), "timestamp": stamp}

    unplanned = [{**completion(r), "arm": _arm(r["arm"])} for r in initial]
    for i, (plan, row) in enumerate(_paired(plans, rows)):
        start = starts[i]
        # Other arms can plan and finish during this one. Only a new plan on
        # this arm supersedes it. Never invent a completion for a replan.
        following = next((j for j in range(i + 1, len(rows)) if rows[j]["arm"] == row["arm"]), None)
        end = starts[following] if following is not None else start + 1
        reports = [completion(r, start + .85 * (end - start)) for r in plan.get("completed_positions", [])]
        dest = row["oem_xyz_mm"]
        if (any(r["t_sec"] < start for r in reports)
                or any(b["t_sec"] < a["t_sec"] for a, b in zip(reports, reports[1:]))):
            raise ValueError("Non-monotonic ULF positions")
        if following is not None and reports and reports[-1]["t_sec"] > end:
            raise ValueError("Completion after next ULF plan")
        row["completed_positions"] = reports
        arrival = _arrival(row)
        row.update(_point(dest, arrival))
        row["start_sec"] = start
        row["arrival_recorded"] = row["completion_confirmed"] = arrival is not None
        row["estimated_end_sec"] = None if reports and timed else round(start + .85 * (end - start), 6)
        row["mapping"] = f"direct_{model}"
        ref = row["reference_xy_mm"]
        row["station_delta_xy_mm"] = round(math.dist(row["mapped_xyz_mm"][:2], ref), 6) if ref else None
        row["completion_delta_mm"] = round(math.dist(dest, reports[0]["oem_xyz_mm"]), 6) if reports else None
        row["planned_waypoints"] = [_point(p) for p in row.pop("path")]
        if "active_tip_xyz_mm" in plan:
            _keep_axes(row, plan, row["channel"])
            for point, raw_point in _paired(row["planned_waypoints"], plan["waypoints"]):
                _keep_axes(point, raw_point, row["channel"])
            for point, raw_point in _paired(reports, plan["completed_positions"]):
                _keep_axes(point, raw_point, row["channel"])
        row["path"] = _playback_prefix(row, timed)
    paired = [w["completion_delta_mm"] for w in rows if w["completion_delta_mm"] is not None]
    last_sec = max(w["completed_positions"][-1]["t_sec"] if w["completed_positions"]
                   else w["estimated_end_sec"] for w in rows)
    status = source.get("status", "UNKNOWN")
    return {
        "track_id": track_id, "instrument_model": model, "label": f"Fluent {model} -sim",
        "status": status if status in _STATUSES else "UNKNOWN",
        "step_count": len(rows), "well_pitch_mm": _pitch(rows, source.get("well_pitch_mm")),
        "plan_vertex_count": sum(len(w["planned_waypoints"]) for w in rows),
        "completion_keyframes": _completion_keyframes(unplanned, rows),
        "playback_source": "completion_keyframes" if timed else "illustrative",
        "initial_positions": unplanned,
        "completed_position_count": len(unplanned) + sum(len(w["completed_positions"]) for w in rows),
        "paired_plan_count": len(paired),
        "max_first_report_delta_mm": max(paired, default=None),
        "duration_sec": max(last_sec, .001),
        "timing": ("illustrative" if not timed else "ulf_with_interpolated_vertices"
                   if all(w["arrival_recorded"] for w in rows) else "ulf_with_unconfirmed_plans"),
        "mapping_note": (f"Fluent {model} 原厂 XYZ 以 1:1 毫米坐标回放。"
                         + ("历史 GUV 与 D28 Copy 3 的耗材位置不同。MCA384 仅标示工具点，模型为 MCA96。"
                            if track_id == "780" else "机身尺寸与耗材位置应分别核对。")),
        "delta_definition": "Δ 为映射与原厂坐标的三维距离，仅表示换算量。回报差为同臂首条完成位置与规划终点的距离，可能包含中间动作，不能当作真机误差。",
        "waypoints": rows,
    }


def attach_copy3_alignment(track: dict, source: dict, alignment: dict, centers: dict, stations: dict) -> None:
    """Join by the ULF record number, including all repeated completion samples."""
    sites = {"TipPick": "27/4", "Aspirate": "33/5", "Dispense": "33/4", "TipDrop": "waste_chute"}
    offsets = [c["template_minus_nominal_xy_mm"] for c in centers.values()]
    if (set(centers) != {"27/4", "33/5", "33/4"} or any(d != offsets[0] for d in offsets)
            or alignment["run_id"] != track["run_id"] or alignment["fca_channel"] != source["active_channel"]
            or alignment["hardware_execution"] is not False or alignment["units"] != "mm"):
        raise ValueError("Unexpected Copy 3 reference")
    track["alignment"] = {
        **{k: alignment[k] for k in ("site_origin_delta_mm", "observed_xy_offsets_mm", "well_approach_samples",
                                    "max_radial_xy_mm", "sub_mm_xy", "fca_channel")},
        "template_minus_nominal_xy_mm": offsets[0],
        "max_site_origin_delta_mm": max(math.hypot(*v) for v in alignment["site_origin_delta_mm"].values()),
        "limitations": ["12 槽深度为仿真近似值", "96 孔板材质待现场核对", "废料槽净空未单独验证"],
    }
    targets = {item["plan"]["record"]: item for item in alignment["rows"]}
    for row, plan in _paired(track["waypoints"], source["motion_plans"]):
        if row["action"] not in sites:
            continue
        item = targets.pop(plan["ulf_record"])
        site, well = item["site"], item["well"]
        if (item["step"] != plan["step"] or item["action"] != plan["action"] or sites[row["action"]] != site
                or item["plan"]["xyz_mm"] != row["oem_xyz_mm"]
                or (row["well"] and row["well"] != well)):
            raise ValueError("Wrong Copy 3 station or tip")
        row["station"] = site
        if site == "waste_chute":
            continue
        ref = _deck_xy(stations, site, well)
        if not ref or ref != item["deck_xyz_mm"][:2]:
            raise ValueError("Copy 3 reference does not match the D28 deck")
        row.update(well=well, reference_xy_mm=ref, station_delta_xy_mm=item["plan"]["radial_xy_mm"])
        for pt, observed in _paired(row["completed_positions"], item["approach_completions"]):
            if pt["oem_xyz_mm"] != observed["xyz_mm"]:
                raise ValueError("Copy 3 completion differs from alignment")
            if observed["record"] == item.get("last_before_liquid", {}).get("record"):
                row["liquid_position_sec"] = pt["t_sec"]
    if targets:
        raise ValueError("Missing Copy 3 plans")
    track["mapping_note"] = ("按原厂 FCA 第 8 通道的间距和 Z7 还原吸头，保留轴坐标。"
                             "孔心偏差按活动吸头与台面标称位置计算，废料槽不计入。MCA384 仅标示工具点。")
    _validate_alignment(track)


def _validate_alignment(track: dict) -> None:
    alignment = track["alignment"]
    origins = alignment["site_origin_delta_mm"]
    offsets, radii = set(), []
    visits = {site: [] for site in ("27/4", "33/5", "33/4")}
    for row in track["waypoints"]:
        site = row["station"]
        if site not in visits:
            continue
        visits[site].append(row["well"])
        if row["action"] in ("Aspirate", "Dispense") and not any(
                p["t_sec"] == row.get("liquid_position_sec") for p in row["completed_positions"]):
            raise ValueError("Missing Copy 3 pre-liquid position")
        if row["channel"] != alignment["fca_channel"]:
            raise ValueError("Wrong Copy 3 channel")
        for pt in [row, *row["completed_positions"]]:
            delta = tuple(round(a - b, 6) for a, b in _paired(pt["oem_xyz_mm"][:2], row["reference_xy_mm"]))
            offsets.add(delta)
            radii.append(round(math.hypot(*delta), 6))
            if pt is row and row["station_delta_xy_mm"] != radii[-1]:
                raise ValueError("Wrong Copy 3 well residual")
    if (set(origins) != set(visits) or max(math.hypot(*v) for v in origins.values()) != alignment["max_site_origin_delta_mm"]
            or visits["27/4"] != visits["33/4"] or visits["33/4"] != [x + "1" for x in "ABCDEFGH"]
            or visits["33/5"] != ["Ch1"] * 8 or len(radii) != alignment["well_approach_samples"]
            or max(radii) != alignment["max_radial_xy_mm"] or not alignment["sub_mm_xy"] or max(radii) >= 1
            or [list(d) for d in sorted(offsets)] != alignment["observed_xy_offsets_mm"]
            or any(abs(a-b) > .005001 for d in offsets for a, b in _paired(d, alignment["template_minus_nominal_xy_mm"]))):
        raise ValueError("Copy 3 alignment summary disagrees with measured positions")


def optional_trajectory(runs: Path, track_id: str, stations: dict) -> dict | None:
    """Newest named simulator export, either directly in sim_runs or in a dated run.

    Do not follow any path supplied by the input. The raw payload and arbitrary
    run IDs stay local. Existing receipt digests, if present, must match.
    """
    if track_id not in {"780_copy3", "480"}:
        raise ValueError("Not an optional trajectory")
    name = f"oem_{track_id}_sim_3d_trajectory.json"
    candidates = [*sorted(runs.glob(f"*/{name}"), reverse=True), runs / name]
    for path in candidates:
        if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
            continue
        raw = path.read_bytes()
        source = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(source, dict) or not any(k in source for k in ("mode", "mode_enforced")):
            raise ValueError(f"Missing simulation metadata for {track_id}")
        receipt_path = path.with_name("oem_sim_receipt.json")
        if receipt_path.is_symlink():
            raise ValueError("Unexpected simulator receipt link")
        model = TRACK_MODELS[track_id]
        if receipt_path.is_file():
            receipt = json.loads(receipt_path.read_text(encoding="utf-8-sig"))
            digest = receipt.get("artifact_sha256", {}).get(name)
            expected = receipt.get("trajectory", {}).get("sha256")
            actual = hashlib.sha256(raw).hexdigest()
            if ((digest and actual != digest) or (expected and actual != expected)
                    or ("artifact_sha256" in receipt and not digest)
                    or receipt.get("run_id") != source.get("run_id")
                    or str(receipt.get("instrument_model", model)) not in (model, "Fluent " + model)
                    or ("instrument_x_range_mm" in receipt and
                        _number(receipt["instrument_x_range_mm"]) != FLUENT_FAMILY[model]["x_range_mm"])
                    or ("status" in source and "status" in receipt and source["status"] != receipt["status"])
                    or receipt.get("hardware_execution", False) is not False
                    or receipt.get("mode_enforced", "sim") != "sim"
                    or receipt.get("is_simulated_ui", True) is not True):
                raise ValueError(f"Conflicting receipt for {track_id}")
            if (digest or expected) and "status" in receipt:
                source["status"] = receipt["status"]
        track = build_trajectory(track_id, source, stations)
        if track:
            # Local imports never inherit a reviewed run identity or a private method name.
            track["run_id"] = "local-" + track_id
            validate_trajectories([track])
            return track
    return None


def validate_trajectories(tracks: list[dict]) -> None:
    """Reject inconsistent snapshots on build and before serving a static or bundled copy."""
    if not isinstance(tracks, list) or not tracks:
        raise ValueError("Missing OEM trajectories")
    ids = set()
    for track in tracks:
        model, rows = track["instrument_model"], track["waypoints"]
        initial = track.get("initial_positions", [])
        key = track["track_id"]
        if (key not in TRACK_MODELS or model != TRACK_MODELS[key] or key in ids
                or track["label"] != f"Fluent {model} -sim"
                or track["status"] not in _STATUSES or not rows or track["step_count"] != len(rows)
                or track["plan_vertex_count"] != sum(len(w["planned_waypoints"]) for w in rows)
                or track["completion_keyframes"] != _completion_keyframes(initial, rows)
                or track["completed_position_count"] != len(initial) + sum(len(w["completed_positions"]) for w in rows)):
            raise ValueError("Inconsistent OEM trajectory summary")
        ids.add(key)
        if "alignment" in track:
            if key != "780_copy3":
                raise ValueError("Unexpected station calibration")
            _validate_alignment(track)
        last_by_arm = {}
        paired = []
        timed = track["timing"] != "illustrative"
        if timed and (not all(w["timestamp"] for w in rows) or track["timing"] != (
                "ulf_with_interpolated_vertices" if all(w["completion_confirmed"] for w in rows)
                else "ulf_with_unconfirmed_plans")):
            raise ValueError("Inconsistent OEM clock or completion coverage")
        if track["playback_source"] != ("completion_keyframes" if timed else "illustrative"):
            raise ValueError("Invalid playback source")
        origin = min(datetime.fromisoformat(p["timestamp"]) for p in [rows[0], *initial]) if timed else None

        def check_clock(pt, field="t_sec"):
            if timed and pt["timestamp"]:
                elapsed = (datetime.fromisoformat(pt["timestamp"]) - origin).total_seconds()
                if elapsed != pt[field]:
                    raise ValueError("Time differs from native ULF clock")

        def check_point(pt, previous):
            a, b = pt["oem_xyz_mm"], pt["mapped_xyz_mm"]
            if (any(_xyz(x) != x for x in (a, b)) or a != b
                    or _number(pt["delta_mm"]) != 0 or _number(pt["t_sec"]) < previous):
                raise ValueError("Invalid OEM point")
            return pt["t_sec"]

        for point in initial:
            check_clock(point)
            arm = _arm(point["arm"])
            if arm not in {row["arm"] for row in rows}:
                raise ValueError("Unrecognized initial arm")
            last_by_arm[arm] = check_point(point, last_by_arm.get(arm, 0))
        for i, row in enumerate(rows, 1):
            path, reports, arm = row["path"], row["completed_positions"], row["arm"]
            check_clock(row, "start_sec")
            planned = row["planned_waypoints"]
            arrival = _arrival(row)
            if (row["step"] != i or row["action"] not in _ACTIONS.values() or arm != _arm(arm)
                    or (not path and not reports) or row["start_sec"] < last_by_arm.get(arm, 0)
                    or (i > 1 and row["start_sec"] < rows[i-2]["start_sec"])
                    or row["station"] not in _STATIONS | {None}
                    or (model == "480" and arm not in FLUENT_FAMILY[model]["arms"])
                    or row["mapping"] != f"direct_{model}"
                    or not planned or path != _playback_prefix(row, timed)
                    or row["t_sec"] != arrival or row["completion_confirmed"] is not (arrival is not None)
                    or row["arrival_recorded"] is not row["completion_confirmed"]
                    or any(row[k] != planned[-1][k] for k in ("oem_xyz_mm", "mapped_xyz_mm", "delta_mm"))):
                raise ValueError("Inconsistent OEM waypoint")
            for pt in planned:
                if (pt["t_sec"] is not None or pt["oem_xyz_mm"] != _xyz(pt)
                        or pt["mapped_xyz_mm"] != pt["oem_xyz_mm"] or _number(pt["delta_mm"]) != 0):
                    raise ValueError("Invalid untimed plan vertex")
            for pt in reports:
                check_clock(pt)
            if "liquid_position_sec" in row and row["liquid_position_sec"] not in [p["t_sec"] for p in reports]:
                raise ValueError("Unrecorded liquid position")
            if "axis_xyz_mm" in row:
                for pt in [row, *planned, *reports]:
                    x, y, _ = _xyz(pt["axis_xyz_mm"])
                    if [x, round(y - (row["channel"] - 1) * _number(pt["spacing_mm"]), 6)] != pt["oem_xyz_mm"][:2]:
                        raise ValueError("Invalid native tip mapping")
            last = row["start_sec"]
            for pt in [*path, *reports]:
                last = check_point(pt, last)
            last_by_arm[arm] = last if reports else max(last, _number(row["estimated_end_sec"]))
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
