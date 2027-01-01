"""Build an inventory of the nine public samples, never the underlying archives."""

from __future__ import annotations

import argparse
from pathlib import Path

from .common import EVIDENCE_LEVELS, sha256_file
from ..sandbox.public_data import SAMPLE_DATA_DIR, SAMPLES, compact, read_public


def check_replay_evidence(data: dict) -> None:
    """Keep the return timing and tip-count grades tied to each released run."""
    if data["id"] not in ("m2_water_real_run", "m3_r1_ink_real_run"):
        return
    estimated = data["id"] == "m3_r1_ink_real_run"
    level = "L2_DERIVED" if estimated else "L1_AUDIT_TRAIL"
    duration = 9.0 if estimated else 9.137
    summary, move = data["summary"], data["return_transfer"]
    if (move["duration_is_estimated"] is not estimated or move["evidence_level"] != level
            or summary["fluent_return_duration_is_estimated"] is not estimated
            or summary["fluent_return_evidence_level"] != level
            or move["duration_sec"] != duration or summary["fluent_return_duration_sec"] != duration
            or data["ownership_13_segments"][-1].get("end_is_estimated", False) is not estimated
            or (estimated and "缺少原始事件日志" not in move.get("note", ""))):
        raise ValueError("Incorrect return timing or evidence grade")
    tips = data["tip_provenance"]
    before, used, after = tips["before_run"], tips["consumed_by_gwl"], tips["after_run"]
    counts = (before["tips_remaining"], used["count"], after["tips_remaining"])
    if (counts != ((80, 41, 39) if estimated else (88, 8, 80))
            or counts != tuple(summary["tip_27_4_" + k] for k in ("before", "consumed", "after"))
            or before["evidence_level"] != "L1_FLUENT_UI_READBACK"
            or used["evidence_level"] != "L1_GWL_LOCAL"
            or after["evidence_level"] != ("L2_DERIVED_FROM_L1_PRE_MINUS_GWL" if estimated else "L1_FLUENT_UI_READBACK")
            or (estimated and after.get("post_ui_readback_captured") is not False)):
        raise ValueError("Incorrect tip accounting or evidence grade")


def build_manifest(sample_dir: Path = SAMPLE_DATA_DIR) -> dict:
    files = []
    for name in SAMPLES:
        path = sample_dir / name
        data = read_public(path)
        entry = {"file": name, "bytes": path.stat().st_size, "sha256": sha256_file(path)}
        if name.endswith("_real_run.json"):
            plate = data["plate_reader_xml"]
            wells = plate["wells"]
            over = {k for k, v in wells.items() if v["status"] == "OVER" and v["value"] is None}
            measured = sum(v["status"] == "Measured" and type(v["value"]) in (int, float)
                           for v in wells.values())
            if (data["id"] != path.stem or len(data["ownership_13_segments"]) != 13
                    or set(wells) != {f"{r}{i}" for r in "ABCDEFGH" for i in range(1, 13)}
                    or measured + len(over) != 96 or measured != plate["measured_count"]
                    or len(over) != plate["over_count"] or over != set(plate["over_wells"])):
                raise ValueError("Inconsistent playback record")
            check_replay_evidence(data)
            entry.update(measured=measured, over=len(over))
        files.append(entry)
    return {"scope": "bundled_deidentified_sample", "original_files_verified": 0,
            "evidence_levels": EVIDENCE_LEVELS, "files": files}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="Write the manifest here instead of stdout")
    args = parser.parse_args()
    text = compact(build_manifest())
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)


if __name__ == "__main__":
    main()
