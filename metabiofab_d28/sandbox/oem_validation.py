"""Recompute the public simulator and geometry summaries from their released details."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from metabiofab_d28.fluent_tools.log_diagnostics import FAULT_RULES

from .chassis import FLUENT_FAMILY
from .oem_trajectory import RUN_IDS, validate_trajectories
from .public_data import read_public

SCHEMA = "D28.Sandbox.OEMValidation.v1"
SAMPLE_FILE = Path(__file__).parent / "sample_data/oem_validation.json"
_GUV_RECEIPT_SHA256 = "e20e177b0a586d580854981fe667768f6f81b74a1493fee02a974e200eb9b053"
_BENIGN_WARNINGS = frozenset(rule["category"] for rule in FAULT_RULES if not rule["actionable"])
# Anchor reviewed versions outside the replaceable snapshot. Prefixes are display-only.
_BLEND_SHA256 = {
    "standalone": "58ca6dd6caf9a457ab28906618a0e99183a3c58791e15c9e03a21e88f313cd25",
    "round8_island_temp_compat": "2388f44cd2cb30c01b510aad6821376c7c9f5352006a0e4e4b935787844d43c0",
    "island_historical": "341dd8b8c6213c2cba8843740cfd23be0783d7cb0ecaec9feec55e8aa2d9447e",
}
_HISTORICAL_780_SHA256 = "88eb61ccf6455121b26ed2a45b19963684f3a7036c4d52f311903d52a5abff2e"
_STANDALONE_GLB_SHA256 = "5c5c5471f8f1ac149dd0febce0fd7f58f9df7833747bca9ddee42968f82e13f5"

# Public labels also restrict the geometry export to reviewed measurements.
_METRICS = {
    "inst_frame_sidewall_width_x": "台面侧壁外宽 X",
    "inst_cabinet_top_frame_width_x": "底柜顶框宽 X",
    "inst_hood_shell_width_x": "上罩壳宽 X",
    "inst_upper_housing_width_x": "上机身含侧板宽 X",
    "inst_upper_housing_depth_y": "上机身深 Y",
    "inst_upper_housing_height_z": "上机身高 Z",
    "inst_gantry_x_rail_vs_range": "导轨长度与可用行程 X",
    "inst_combined_arm_x_span": "三臂覆盖与可用行程 X",
    "rga_eccentric_center_offset_kin": "RGA 偏心距",
    "rga_eccentric_z_offset_kin": "RGA 高度偏移",
    "rga_eccentric_z_drop_blend": "RGA 驱动盒至夹垫落差",
    "rga_finger_thickness_x_blend": "RGA 夹指厚 X",
    "rga_finger_total_length_y_blend": "RGA 夹指长 Y",
    "rga_finger_total_height_z_blend": "RGA 夹指含垫高 Z",
    "rga_grippad_length_y_blend": "RGA 夹垫长 Y",
    "rga_grippad_height_z_blend": "RGA 夹垫高 Z",
    "rga_arm_width_kin_vs_config": "RGA 配置臂宽 X",
    "rga_assembly_width_x_blend": "RGA 总成宽 X",
    "rga_assembly_depth_y_blend": "RGA 总成深 Y",
    "rga_assembly_height_z_blend": "RGA 总成高 Z",
    "rga_y_travel_range": "RGA 行程 Y",
    "rga_z_travel_range_std": "RGA 标准行程 Z",
    "rga_r_rotation_range": "RGA 腕部转角",
    "rga_g_jaw_stroke": "RGA 夹爪开合行程",
    "fca_channel_count": "FCA 通道数",
    "fca_arm_width_kin_vs_config": "FCA 配置臂宽 X",
    "fca_assembly_width_x_blend": "FCA 总成宽 X",
    "fca_assembly_depth_y_blend": "FCA 总成深 Y",
    "fca_assembly_height_z_blend": "FCA 总成高 Z",
    "fca_channel_z_rod_height": "FCA 单通道杆高 Z",
    "fca_tip_length_z": "FCA 吸头长（不同型号）",
    "fca_y_travel_range": "FCA 行程 Y",
    "fca_z_travel_range": "FCA 行程 Z",
    "fca_pitch_min": "FCA 最小通道间距",
    "fca_pitch_max": "FCA 最大通道间距",
    "mca96_arm_width_kin_vs_config": "MCA96 配置臂宽 X",
    "mca96_assembly_width_x_blend": "MCA96 总成宽 X",
    "mca96_assembly_depth_y_blend": "MCA96 总成深 Y",
    "mca96_assembly_height_z_blend": "MCA96 总成高 Z",
    "mca96_head_width_x_blend": "MCA96 移液头宽 X",
    "mca96_head_depth_y_blend": "MCA96 移液头深 Y",
    "mca96_head_height_z_blend": "MCA96 移液头高 Z",
    "mca96_y_travel_range": "MCA96 行程 Y",
    "mca96_z_travel_range": "MCA96 行程 Z",
}


def _numbers(data: dict, fields: str) -> dict:
    result = {key: data[key] for key in fields.split()}
    if any(type(value) not in (int, float, bool) for value in result.values()):
        raise ValueError(f"Expected numeric OEM metrics for {fields}")
    return result


def _geometry(audit: dict) -> dict:
    counts = _numbers(audit["honest_gaps"]["summary_counts"],
                      "total_comparisons exact_matches minor_deltas material_gaps")
    rows = []
    statuses = {"exact_match": "exact_matches", "minor_delta": "minor_deltas", "material_gap": "material_gaps"}
    for row in audit["delta_comparison"]:
        key = row["id"]
        delta = round(row["our_value"] - row["oem_value"], 6)
        tolerance = 5 if row["unit"] == "deg" else 10
        expected = "exact_match" if delta == 0 else "minor_delta" if abs(delta) <= tolerance else "material_gap"
        if (key not in _METRICS or row["status"] != expected or abs(delta - row["delta"]) > 1e-5
                or row["unit"] not in ("count", "deg", "mm")):
            raise ValueError("Unknown geometry comparison")
        rows.append({
            "id": key, "label_zh": _METRICS[key], "unit": row["unit"], "status": row["status"],
            **_numbers(row, "oem_value our_value delta"),
        })
    actual = {field: sum(row["status"] == status for row in rows) for status, field in statuses.items()}
    if (counts != dict(actual, total_comparisons=len(rows)) or len(rows) != len(_METRICS)
            or {r["id"] for r in rows} != set(_METRICS) or any(type(n) is not int for n in counts.values())):
        raise ValueError("Geometry summary disagrees with measured comparisons")
    return {"summary_counts": counts, "comparisons": rows}


def _origin(scope: str, digest: str) -> dict:
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Missing model SHA-256")
    return dict(scope=scope, source_fluent780_sha256=digest, source_sha256_prefix=digest[:8])


def _diagnostics(data: dict) -> dict:
    result = _numbers(data, "records receipt_records added_by_reparse warnings actionable_warnings "
                      "other_warnings errors pipetting_step_count motion_plans completed_positions "
                      "audit_records run_count worklists matches_client_parser")
    for severity in ("warning", "error"):
        field = severity + "_categories"
        categories = data[field]
        if any(not re.fullmatch("[a-z_]+", k) or type(v) is not int or v < 0 for k, v in categories.items()):
            raise ValueError("Invalid ULF category")
        if sum(categories.values()) != result[severity + "s"]:
            raise ValueError("ULF totals disagree with categories")
        result[field] = categories
    other = sum(v for k, v in result["warning_categories"].items() if k in _BENIGN_WARNINGS)
    if (result["other_warnings"] != other or result["actionable_warnings"] != result["warnings"] - other
            or result["records"] != result["receipt_records"] + result["added_by_reparse"]
            or any(type(v) is not int or v < 0 for k, v in result.items()
                   if k != "matches_client_parser" and not k.endswith("_categories"))):
        raise ValueError("ULF warning split disagrees with total")
    if "waypoints" in data:
        result.update(_numbers(data, "steps liquid_steps waypoints aspirations dispenses dispensed_ul x_violations"))
    return result


def _infopad(data: dict) -> dict:
    scope = data["capture_scope"]
    if scope not in ("method_post_run", "standalone_idle", "startup_only_after_file_restoration_before_ui_restart"):
        raise ValueError("Unexpected InfoPad capture scope")
    return {
        "capture_scope": scope, "run_id": data.get("run_id"),
        **_numbers(data, "native_panel_located tabs samples selected_native_count all_messages "
                   "errors warnings infos capture_available matches_client_parser"),
    }


def _parse_scopes(sim: dict, log: dict) -> dict:
    return {"run_id": sim["run_id"],
            "original_receipt": {"ulf_records": sim["receipt_ulf_records"],
                                 "pipetting_logs": sim["receipt_pipetting_step_count"]},
            "reparse": {"ulf_records": log["records"], "pipetting_steps": log["pipetting_step_count"],
                        "motion_plans": log["motion_plans"]}}


def _panel_for_track(key: str, panel: dict) -> dict:
    post = key != "1080"
    expected = RUN_IDS[key] if post else None
    if (panel["run_id"] != expected or panel["capture_scope"] != ("method_post_run" if post else "standalone_idle")
            or panel["samples"] != (2 if post else 1) or panel["native_panel_located"] is not True
            or panel["matches_client_parser"] is not True or panel["capture_available"] is not True
            or panel["all_messages"] != sum(panel[k] for k in ("infos", "errors", "warnings"))):
        raise ValueError("InfoPad capture does not belong to this run")
    title = {"780": "780 历史 GUV", "780_copy3": "780 Copy 3", "480": "480", "1080": "1080"}[key]
    note = "运行后快照，面板消息与 ULF 警告分开统计。" if post else "独立空闲快照，不能证明运行后无警告。"
    return {**panel, "track_id": key, "track_run_id": RUN_IDS[key], "is_post_run": post, "status_note": title + note}


def _check_verification(checks: dict) -> None:
    single, temp = checks["standalone"], checks["round8_island_temp_compat"]
    historical, replay = checks["island_historical"], checks["real_sync_replay_historical"]
    if (checks["island"] != historical or checks["replay"] != replay
            or single["round"] != 8 or historical["round"] != 5
            or temp["official_island_reassembled"] is not False or temp["support_extension_mm"] != 18.848
            or temp["x_datum_shift_mm"] != 15.456 or temp["report"] != "round8_island_compatibility.json"
            or replay["island_blend_sha256"] != historical["blend_sha256"]):
        raise ValueError("Ambiguous island evidence")
    for key, digest in (("standalone", single["blend_sha256"]),
                        ("round8_island_temp_compat", single["blend_sha256"]),
                        ("island_historical", historical["source_fluent780_sha256"]),
                        ("real_sync_replay_historical", historical["source_fluent780_sha256"])):
        entry = checks[key]
        if (any(entry[k] != v for k, v in _origin(key, digest).items()) or entry["bvh_hits"] != 0
                or type(entry["bvh_hits"]) is not int):
            raise ValueError("Invalid verification scope or collision count")
    for key, digest in _BLEND_SHA256.items():
        if checks[key]["blend_sha256"] != digest or checks[key]["blend_sha256_prefix"] != digest[:8]:
            raise ValueError("Wrong model revision")
    if (historical["source_fluent780_sha256"] != _HISTORICAL_780_SHA256
            or single["glb_matches_report"] is not True or single["glb_bytes"] != single["report_glb_bytes"]
            or single["glb_sha256"] != single["report_glb_sha256"] or single["glb_sha256_prefix"] != _STANDALONE_GLB_SHA256[:8]
            or single["glb_sha256"] != _STANDALONE_GLB_SHA256):
        raise ValueError("Wrong historical source or standalone GLB")
    for detail in (single["mesh_checks"], single["glb_checks"]):
        hotel = detail["hotel_steps"]
        if (single["frames_checked"] != 200 or detail["frames_checked"] != single["frames_checked"]
                or single["mesh_frames_checked"] != detail["frames_checked"] or detail["drive_frames_checked"] != 360
                or single["drive_frames_checked"] != detail["drive_frames_checked"]
                or hotel["total_poses"] != 26 or single["hotel_poses_checked"] != hotel["total_poses"]
                or sum(hotel[k] for k in ("slide_in", "seat_down", "jaw_open", "retract_out")) != hotel["total_poses"]
                or single["mesh_bvh_hits"] or single["drive_bvh_hits"]
                or any(detail[k] != 0 for k in ("bvh_hits", "drive_path_hits", "shell_fit_hits",
                                                "rear_plate_corridors_hits", "hotel_mid_shelf_4step_handover_hits"))):
            raise ValueError("Inconsistent standalone BVH checks")
    for entry in (temp, historical):
        bvh = entry["full_bvh_collisions"]
        if (entry["handoff_coupled"] is not True or bvh["frame_skip"] != 0
                or any(n != 699 for n in (bvh["frames_checked"], bvh["plate_bvh_checked_frames"],
                                          entry["frames_checked"], entry["timeline_frames"], entry["integer_frames_checked"]))
                or any(bvh[k] != 0 for k in ("total_hits", "arm_vs_static_hits", "arm_self_collision_hits",
                                            "plate_full_cycle_hits", "gripper_vs_dynamic_hits"))):
            raise ValueError("Inconsistent island BVH checks")
    steps = replay["step_checks"]
    if (len(steps) != 49 or replay["gwl_steps_verified"] != len(steps)
            or any(row["bvh_poses_checked"] != 4 or row["bvh_hits"] != 0 for row in steps)
            or replay["poses_checked"] != sum(row["bvh_poses_checked"] for row in steps)
            or any(replay["phases_checked"][k] != len(steps) or replay["phases_hits"][k] for k in
                   ("tip_pick", "travel_safe_z", "aspirate", "dispense"))
            or replay["island_event_panels_bvh_hits"] or len(replay["panel_hits"]) != 6 or any(replay["panel_hits"])):
        raise ValueError("Inconsistent historical BVH poses")


def _check_commands(track: dict, log: dict) -> None:
    rows = track["waypoints"]
    commands = [w for w in rows if w["command_step"] is not None]
    model = track["instrument_model"]
    sequence = (["TipPick", *(["Aspirate", "Dispense"] * 3), "TipDrop"] if model == "1080"
                else ["TipPick", "Aspirate", "Dispense", "TipDrop"] * (4 if model == "480" else 8))
    if ([(w["command_step"], w["action"]) for w in commands] != list(enumerate(sequence, 1))
            or any(type(w["command_step"]) is not int for w in commands)
            or any(w["command_step"] is None and w["action"] != "Move" for w in rows)):
        raise ValueError("Unexpected worklist action or step order")
    aspirations = [w for w in commands if w["action"] == "Aspirate"]
    dispenses = [w for w in commands if w["action"] == "Dispense"]
    points = [*track["initial_positions"], *(pt for w in rows for pt in w["planned_waypoints"] + w["completed_positions"])]
    counts = dict(steps=len(commands), liquid_steps=len(aspirations) + len(dispenses),
                  aspirations=len(aspirations), dispenses=len(dispenses),
                  dispensed_ul=sum(w["volume_ul"] for w in dispenses),
                  waypoints=sum(len(w["planned_waypoints"]) for w in rows),
                  x_violations=sum(not 0 <= p["oem_xyz_mm"][0] <= track["x_range_mm"] for p in points))
    if (counts["x_violations"] or track["well_count"] != len(dispenses)
            or [w["well"] for w in dispenses] != [row + "1" for row in "ABCDEFGH"[:len(dispenses)]]
            or any(w["channel"] != track["active_channel"] for w in aspirations + dispenses)
            or any(log[k] != v for k, v in counts.items())
            or len(rows) != log["motion_plans"] or len(track["completion_keyframes"]) != log["completed_positions"]):
        raise ValueError("Inconsistent worklist, plans or completion records")


def _check_snapshot(data: dict) -> None:
    """Recompute all summaries on sample-only builds and HTTP reads, without private inputs."""
    blocked = data["prior_780_startup"]["simulation"]
    if (blocked["status"] != "FAILED" or blocked["scope"] != "startup_only" or blocked["method_started"] is not False
            or blocked["guard_verified_on_shared_store"] is not True or blocked["workspace_unchanged"] is not False
            or blocked["worklist_uploaded"] is not False or blocked["system_config_restored_sha256_match"] is not True):
        raise ValueError("Inconsistent shared workspace record")
    tracks, simulations = data["oem_sim_trajectories"], data["simulations"]
    validate_trajectories(tracks)
    geometry = data["geometry"]
    if _geometry({"honest_gaps": geometry, "delta_comparison": geometry["comparisons"]}) != geometry:
        raise ValueError("Inconsistent geometry details")
    checks = data["verification"]
    _check_verification(checks)
    calibration = checks["round8"]
    tools, guv = data["fluent_tools"], data["historical_780_guv"]
    if (set(calibration["models"]) != set(FLUENT_FAMILY)
            or [t["track_id"] for t in tracks] != list(RUN_IDS) or set(simulations) != set(FLUENT_FAMILY)
            or set(data["infopad_by_track"]) != set(RUN_IDS) or "alignment" not in tracks[0]
            or calibration["housing_offset_mm"] != 0 or guv["simulation"]["receipt_sha256"] != _GUV_RECEIPT_SHA256
            or data["stages"][1]["verification_scope"] != "island_historical"
            or data["stages"][2]["status"] != {m: sim["status"] for m, sim in simulations.items()}):
        raise ValueError("Invalid OEM family snapshot")
    for track in tracks:
        key, model = track["track_id"], track["instrument_model"]
        if (track["run_id"] != RUN_IDS[key] or track["x_range_mm"] != FLUENT_FAMILY[model]["x_range_mm"]
                or track["playback_source"] != "completion_keyframes" or not track["completion_keyframes"]
                or any(not pt["timestamp"] for pt in track["completion_keyframes"])):
            raise ValueError("Invalid public run identity")
        if key == "780":
            sim, log, panel = guv["simulation"], guv["log_diagnostics"], guv["infopad_parser"]
        else:
            sim, log, panel = simulations[model], tools["log_diagnostics"][model], tools["infopad_parser"][model]
        if (_diagnostics(log) != log or _infopad(panel) != panel
                or data["infopad_by_track"][key] != _panel_for_track(key, panel)
                or (key == "1080" and sim["parse_scopes"] != _parse_scopes(sim, log))):
            raise ValueError("Conflicting diagnostics or InfoPad evidence")
        _check_commands(track, log)
        cad = calibration["models"][model]
        if (sim["track_id"] != key or track["run_id"] != sim["run_id"] or sim["status"] != track["status"]
                or sim["instrument_size"] != FLUENT_FAMILY[model]["instrument_size"]
                or sim["x_range_mm"] != track["x_range_mm"] or sim["scope"] != "method_run"
                or sim["mode_enforced"] != "sim" or log["matches_client_parser"] is not True
                or any(sim[k] is not True for k in ("method_started", "worklist_loaded", "run_finished",
                                                     "is_simulated_ui", "worklist_restored_sha256_match"))
                or log["worklists"] != 1 or log["run_count"] != 1 or log["errors"]
                or sim["receipt_ulf_records"] != log["receipt_records"]
                or sim["finished_with_warnings"] is not bool(log["warnings"])
                or sim["status"] != ("PASSED_WITH_WARNINGS" if log["warnings"] else "PASSED")
                or cad["bvh_pairs_checked"] <= 0 or not 0 <= cad["max_abs_endpoint_error_mm"] < .005
                or cad["size_delta_mm"] != [0, 0, 0] or cad["x_range_delta_mm"] or cad["bvh_hits"]):
            raise ValueError("Inconsistent simulator or CAD summary")


def read_oem_validation(path: Path = SAMPLE_FILE) -> dict:
    data = read_public(path)
    if (not isinstance(data, dict) or data.get("schema") != SCHEMA or data.get("readonly_guaranteed") is not True
            or data.get("hardware_execution") is not False or data.get("fluent_family") != FLUENT_FAMILY):
        raise ValueError("Invalid sandbox OEM validation snapshot")
    try:
        _check_snapshot(data)
    except (KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
        raise ValueError("Invalid public OEM trajectory") from exc
    return data
