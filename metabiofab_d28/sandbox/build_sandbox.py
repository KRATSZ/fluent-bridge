"""Rebuild the offline D28 viewer using only committed, de-identified samples."""

from __future__ import annotations

import argparse
from pathlib import Path

from .. import MODEL_STANDARD
from ..evidence.build_evidence_manifest import build_manifest
from .chassis import FLUENT_FAMILY
from .nl_storyboard import build_all_presets
from .oem_validation import read_oem_validation
from .public_data import RUN_IDS, SAMPLE_DATA_DIR, SAMPLES, read_public, write_public_json

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_FILES = (
    "index.html", "assets/app.js", "assets/island_3d.js", "assets/nl_storyboard.js",
    "assets/sandbox.js", "assets/sandbox.css", "vendor/three.module.js", "vendor/OrbitControls.js",
)
DATA_FILES = ("manifest.json", "presets.json", *SAMPLES)


def build_sandbox_data(repo_root: Path | None = None, out_dir: Path | None = None,
                       from_sample: bool = True) -> dict:
    """Copy a fixed asset list. There is no private build mode."""
    if not from_sample:
        raise ValueError("Only bundled samples are supported")
    source = REPO_ROOT / "sandbox"
    dest = (out_dir or (repo_root or REPO_ROOT) / "sandbox").resolve()
    evidence = build_manifest()
    payloads = {s: read_public(SAMPLE_DATA_DIR / s) for s in SAMPLES if s != "oem_validation.json"}
    payloads["oem_validation.json"] = read_oem_validation()
    if payloads["live_state.json"].get("connected") is not False:
        raise ValueError("An archive cannot be a live connection")
    runs = []
    for name in RUN_IDS:
        run = payloads[f"real_sync/{name}.json"]
        runs.append({"file": f"{name}.json",
                     **{k: run[k] for k in ("id", "title_en", "title_zh", "date", "summary")}})
    index = payloads["real_sync/index.json"]
    if index["bundle_count"] != len(runs) or index["raw_archive_available"] is not False or index["runs"] != runs:
        raise ValueError("Replay index differs from the de-identified runs")
    payloads["presets.json"] = build_all_presets()
    manifest = payloads["manifest.json"] = {
        "schema": "metabiofab.d28.sandbox_manifest.v1", "model_standard": MODEL_STANDARD,
        "static_bundle_zero_private_dependency": True, "rebuild_source": evidence["scope"],
        "has_local_three_vendor": True, "renderer": "procedural",
        "live_state_file": "data/live_state.json", "oem_validation_file": "data/oem_validation.json",
        "real_sync_index": "data/real_sync/index.json", "preset_count": len(payloads["presets.json"]),
        "fluent_family": FLUENT_FAMILY, "oem_default_model": "780", "oem_default_track": "780_copy3",
        "oem_trajectory_tracks": [t["track_id"] for t in payloads["oem_validation.json"]["oem_sim_trajectories"]],
        "oem_trajectory_models": [t["instrument_model"] for t in payloads["oem_validation.json"]["oem_sim_trajectories"]],
        "deck_780_key_stations": payloads["deck_780_key_stations.json"],
        "evidence": evidence,
    }

    assets = {}
    for name in WEB_FILES:
        path = source / name
        if path.resolve() != path:
            raise ValueError("Linked assets cannot be bundled")
        assets[name] = path.read_bytes()
    for name in (*WEB_FILES, *("data/" + s for s in DATA_FILES)):
        if (dest / name).resolve() != dest / name:
            raise ValueError("Refusing to write through a symlink")
    write_public_json({dest / "data" / k: v for k, v in payloads.items()})
    if dest != source:
        for name, data in assets.items():
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-sample", action="store_true", default=True, help="Use bundled samples (default)")
    parser.add_argument("--out-dir", type=Path, default=REPO_ROOT / "sandbox")
    args = parser.parse_args()
    info = build_sandbox_data(out_dir=args.out_dir, from_sample=args.from_sample)
    print(f"Built {args.out_dir} from {info['rebuild_source']} ({info['preset_count']} presets)")


if __name__ == "__main__":
    main()
