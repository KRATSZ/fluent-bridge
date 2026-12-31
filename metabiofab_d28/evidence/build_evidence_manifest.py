"""Build an inventory of the six public samples, never the underlying archives."""

from __future__ import annotations

import argparse
from pathlib import Path

from .common import EVIDENCE_LEVELS, sha256_file
from ..sandbox.public_data import SAMPLE_DATA_DIR, SAMPLES, compact, read_public


def build_manifest(sample_dir: Path = SAMPLE_DATA_DIR) -> dict:
    files = []
    for name in SAMPLES:
        path = sample_dir / name
        data = read_public(path)
        entry = {"file": name, "bytes": path.stat().st_size, "sha256": sha256_file(path)}
        if name.startswith("real_sync/"):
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
