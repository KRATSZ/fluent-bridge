"""Validate the internal consistency of the released historical OEM summary."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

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
            or counts != {"exact_match": 31, "minor_delta": 1, "material_gap": 12}
            or geometry["summary_counts"] != dict(total_comparisons=len(rows), exact_matches=31,
                                                   minor_deltas=1, material_gaps=12)):
        raise ValueError("Inconsistent historical geometry totals")
    sims = data["simulations"]
    stages = {stage["id"]: stage["status"] for stage in data["stages"]}
    logs = data["fluent_tools"]["log_diagnostics"]
    for model, status in (("1080", "PASSED_WITH_WARNINGS"), ("780", "FAILED")):
        sim, log = sims[model], logs[model]
        ran = model == "1080"
        if (sim["status"] != status or stages["oem"][model] != status
                or sim["mode_enforced"] != "sim" or sim["is_simulated_ui"] is not True
                or sim["scope"] != ("method_run" if ran else "startup_only")
                or any(sim[k] is not ran for k in ("method_started", "worklist_loaded", "run_finished"))
                or log["run_count"] != int(ran)
                or any(sum(log[k+"_categories"].values()) != log[k+"s"] for k in ("error", "warning"))):
            raise ValueError("Inconsistent simulation or diagnostic evidence")
    blocked = sims["780"]
    if (blocked["guard_verified_on_shared_store"] is not True or blocked["workspace_unchanged"] is not False
            or blocked["worklist_uploaded"] is not False or blocked["system_config_restored_sha256_match"] is not True):
        raise ValueError("Inconsistent shared workspace record")
    return data
