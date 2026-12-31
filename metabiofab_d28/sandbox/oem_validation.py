"""Validate the internal consistency of the released historical OEM summary."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from .oem_trajectory import validate_trajectories
from .public_data import SAMPLE_DATA_DIR, read_public

SCHEMA = "D28.Sandbox.OEMValidation.v1"
SAMPLE_FILE = SAMPLE_DATA_DIR / "oem_validation.json"


def read_oem_validation(path: Path = SAMPLE_FILE) -> dict:
    data = read_public(path)
    if (data.get("schema") != SCHEMA or data.get("readonly_guaranteed") is not True
            or data.get("hardware_execution") is not False):
        raise ValueError("Expected a read-only simulation record")
    geometry = data["geometry"]
    rows = geometry["comparisons"]
    counts = Counter(r["status"] for r in rows)
    if (len({r["id"] for r in rows}) != len(rows)
            or counts != {"exact_match": 38, "material_gap": 6}
            or geometry["summary_counts"] != dict(total_comparisons=len(rows), exact_matches=38,
                                                   minor_deltas=0, material_gaps=6)):
        raise ValueError("Inconsistent historical geometry totals")
    sims = data["simulations"]
    stages = {stage["id"]: stage["status"] for stage in data["stages"]}
    logs = data["fluent_tools"]["log_diagnostics"]
    tracks = data["oem_sim_trajectories"]
    validate_trajectories(tracks)
    if [t["instrument_model"] for t in tracks] != ["780", "1080"]:
        raise ValueError("Expected native 780 and mapped 1080 tracks")
    for track in tracks:
        model, status = track["instrument_model"], "PASSED_WITH_WARNINGS"
        sim, log = sims[model], logs[model]
        if (sim["status"] != status or stages["oem"][model] != status or track["status"] != status
                or sim["mode_enforced"] != "sim" or sim["is_simulated_ui"] is not True
                or sim["scope"] != "method_run" or log["run_count"] != 1 or log["errors"] != 0
                or not all(sim[k] is True for k in ("method_started", "worklist_loaded", "run_finished"))
                or any(sum(log[k+"_categories"].values()) != log[k+"s"] for k in ("error", "warning"))):
            raise ValueError("Inconsistent simulation or diagnostic evidence")
    water, sim, log = tracks[0], sims["780"], logs["780"]
    panel = data["fluent_tools"]["infopad_parser"]["780"]
    if (water["run_id"] != sim["run_id"] or water["run_id"] != "20261231T111536Z_D28_780_water8"
            or (water["step_count"], water["plan_vertex_count"], water["completed_position_count"]) != (41, 127, 225)
            or (log["motion_plans"], log["waypoints"], log["completed_positions"]) != (41, 127, 225)
            or (log["warnings"], log["aspirations"], log["dispenses"]) != (118, 8, 8)
            or (water["well_count"], water["aspirated_ul"], water["dispensed_ul"]) != (8, 800, 800)
            or [w["well"] for w in water["waypoints"] if w["action"] == "Dispense"] != [f"{r}1" for r in "ABCDEFGH"]
            or panel["capture_scope"] != "method_post_run" or not panel["matches_client_parser"]
            or not all(sim[k] is True for k in ("isolated", "allow_shared_workspace_switch",
                       "workspace_unchanged", "methods_unchanged", "system_config_restored_sha256_match",
                       "worklist_restored_sha256_match", "pre_drive_gate_verified"))):
        raise ValueError("Inconsistent 780 method or protection record")
    blocked = data["prior_780_startup"]["simulation"]
    if (blocked["status"] != "FAILED" or blocked["method_started"] is not False
            or blocked["guard_verified_on_shared_store"] is not True or blocked["workspace_unchanged"] is not False
            or blocked["worklist_uploaded"] is not False or blocked["system_config_restored_sha256_match"] is not True):
        raise ValueError("Inconsistent shared workspace record")
    return data
