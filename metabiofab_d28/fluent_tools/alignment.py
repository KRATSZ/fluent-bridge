"""Direct, unregistered comparison of OEM FCA positions to D28 deck coordinates."""
from hashlib import sha256
import json
import math
from pathlib import Path
import re

from . import copy3
from .log_diagnostics import parse_ulf_xml
from .sim_deck import verify_water_deck
from .trajectory import fca_tip_xyz
from ..real_sync.parse_fluent_gwl import position_to_station_xyz

ALIGNMENT_NAME = "oem_780_copy3_alignment_mm.json"
REFERENCE = Path(__file__).resolve().parents[1] / "sandbox/sample_data/deck_780_key_stations.json"
SITES = {"get_tips": ("27/4", copy3.TIPS), "aspirate": ("33/5", copy3.TROUGH),
         "dispense": ("33/4", copy3.PLATE), "drop_tips": ("waste_chute", copy3.WASTE)}


def _mm(coords):
    return [round(x * 1000, 6) for x in coords]


def _delta(measured, expected):
    if len(measured) != 3 or not all(map(math.isfinite, measured)):
        raise ValueError("Invalid coordinate.")
    return [round(a - b, 6) for a, b in zip(measured, expected)]


def _offset(point, target):
    tip = fca_tip_xyz(point, copy3.CHANNEL[780])
    delta = _delta(tip, target)
    return {"record": point["ulf_record"], "axis_xyz_mm": point["xyz_mm"], "xyz_mm": tip,
            "spacing_mm": point["spacing_mm"], "axis_delta_mm": _delta(point["xyz_mm"], target),
            "delta_mm": delta, "radial_xy_mm": round(math.hypot(*delta[:2]), 6)}


def _location(step, raw):
    station, role = SITES[step["action"]]
    index0 = copy3.CHANNEL[780] - 1
    if (step["arm"] != "FCA 1" or (step["action"] in ("get_tips", "drop_tips")
                                   and f"ModifiedSelectedTipIndexes: {index0}" not in raw.splitlines())):
        raise ValueError("Wrong FCA channel.")
    if step["action"] == "get_tips":
        match = re.search(r"^ModifiedSelectedWellIndexes: (\d+)\r?$", raw, re.M)
        if not match or "ModifiedLabware: " + copy3.NAMES[role] not in raw.splitlines():
            raise ValueError("Tip box or selected well is missing.")
        index = int(match[1]) + 1
    elif step["action"] == "drop_tips":
        if "DiTi Waste: " + copy3.NAMES[role] not in raw.splitlines():
            raise ValueError("Wrong waste chute.")
        index = 1
    else:
        if (step["labware"] != copy3.NAMES[role] or "ModifiedLabware: " + copy3.NAMES[role] not in raw.splitlines()
                or step["channels_ul"] != {str(index0): 100.}):
            raise ValueError("Wrong water labware.")
        index = step["well"]
    return station, index


def compare_copy3(directory: Path, replay: dict) -> dict:
    """Pair by command and record order, never by distance to a desired point."""
    deck = REFERENCE.read_bytes()
    stations = json.loads(deck)["stations"]
    export = (directory / "active_780_worktable.json").read_bytes()
    checked = verify_water_deck(json.loads(export), 780)
    trace = directory / "oem_tracelog_delta.ulf.xml"
    if (not checked["ok"] or replay["source_ulf_sha256"] != sha256(trace.read_bytes()).hexdigest()
            or replay["instrument_model"] != "Fluent 780" or replay["run_id"] != directory.name
            or [s["action"] for s in replay["steps"]] != list(SITES) * 8):
        raise ValueError("Wrong Copy 3 run or native trace.")
    origins = {}
    for station, role in SITES.values():
        if station == "waste_chute":
            continue
        item = checked["stations"][copy3.NAMES[role]]
        ref = stations[station]
        if len(item["ancestors"]) != 2 or item["ancestors"][-1] != ref["nest_name"]:
            raise ValueError("Unexpected nest hierarchy.")
        origins[station] = _delta(item["origin_mm"], _mm(ref["site_origin_m"]))
    entries = parse_ulf_xml(trace)
    rows = []
    for step in replay["steps"]:
        start = step["target_record"]
        stop = (replay["steps"][step["step"]]["ulf_record"]
                if step["step"] < len(replay["steps"]) else len(entries) + 1)
        station, well = _location(step, entries[start - 1].message)
        target = position_to_station_xyz(station, well, deck_stations=stations)
        xyz = _mm(target["local_xyz_m"])

        def in_step(group):
            return [p for p in replay[group] if p["step"] == step["step"] and p["arm"] == step["arm"]
                    and start < p["ulf_record"] < stop]

        plans = in_step("motion_plans")
        if not plans or math.dist([*plans[0]["xyz_mm"][:2], fca_tip_xyz(plans[0], copy3.CHANNEL[780])[2]],
                                  step["xyz_mm"]) > .02:
            raise ValueError(f"No first approach matching target at ULF record {start}")
        plan = plans[0]
        end = plans[1]["ulf_record"] if len(plans) > 1 else stop
        done = [p for p in in_step("completed_positions") if plan["ulf_record"] < p["ulf_record"] < end]
        if not done:
            raise ValueError(f"Missing completion for target at ULF record {start}")
        row = {"step": step["step"], "action": step["action"], "target_record": start, "site": station,
               "well": target["well_or_channel"] if station != "waste_chute" else "opening",
               "deck_xyz_mm": xyz, "plan": _offset(plan, xyz), "completed": _offset(done[0], xyz),
               "approach_completions": [_offset(p, xyz) for p in done],
               "native_target_mm": step["xyz_mm"],
               "completed_minus_plan_mm": _delta(fca_tip_xyz(done[0], copy3.CHANNEL[780]),
                                                  fca_tip_xyz(plan, copy3.CHANNEL[780]))}
        if "liquid_event" in step:
            event_id = step["liquid_event"]["ulf_record"]
            previous = [p for p in done if p["ulf_record"] < event_id]
            if not previous or event_id >= end:
                raise ValueError("Missing completion before FCA liquid event.")
            row.update(liquid_record=event_id, last_before_liquid=_offset(previous[-1], xyz))
        rows.append(row)
    for action in ("get_tips", "dispense"):
        if [r["well"] for r in rows if r["action"] == action] != [c + "1" for c in "ABCDEFGH"]:
            raise ValueError(f"Unexpected well sequence for {action}.")
    samples = [p for r in rows if r["site"] != "waste_chute"
               for p in [r["plan"], *r["approach_completions"]]]
    offsets = [list(pair) for pair in sorted(set(tuple(p["delta_mm"][:2]) for p in samples))]
    worst = max(p["radial_xy_mm"] for p in samples)
    return {"run_id": directory.name, "units": "mm", "hardware_execution": False,
            "deck_780_sha256": sha256(deck).hexdigest(), "worktable_sha256": sha256(export).hexdigest(),
            "ulf_sha256": replay["source_ulf_sha256"], "delta_convention": "OEM active tip - local deck, no fitted transform",
            "fca_channel": copy3.CHANNEL[780], "mechanics": replay["active_tip_coordinates"],
            "z_reference": "Tip collar, plate/trough station datum and chute center. Approach Z is travel height. "
                           "Last completion before FCA liquid command is reported separately.",
            "scope": "One FCA tip at a time. Reconstructed 12-slot template for simulation only. "
                     "Waste is an opening, excluded from well residuals. No physical calibration.",
            "site_origin_delta_mm": origins, "observed_xy_offsets_mm": offsets,
            "well_approach_samples": len(samples),
            "max_radial_xy_mm": worst, "sub_mm_xy": worst < 1., "rows": rows}
