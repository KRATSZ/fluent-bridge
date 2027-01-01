"""Fluent calibration constants. Pure stdlib, no local files required for import.

Run with python -m metabiofab_d28.fluent_family.specs to export the browser JSON.
X3D dimensions exclude the furniture and refer to instrument coordinates at Z=0.
Do not infer allowed bridge centres, commanded positions or hardware limits from a
chassis span. Both reviewed Size100 profiles specify 932 mm for the 480.
"""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

METADATA = {
    "schema": "D28.FluentFamily.v1",
    "units": "mm",
    "axes": ["X right", "Y rear", "Z up"],
    "origin": "FluentControl instrument frame, deck Z=0, no lower cabinet",
    "model_note": "Tecan Fluent 480 / 780 / 1080. No official Fluent 580. The compact model is Fluent 480.",
    "grid_basis": "25 mm front grid. 52 and 72 from library deck ticks, 32 inferred by a 500 mm decrement. Excludes rear extension.",
    "grid_origin_basis": "X=84.5 from the 780 carrier edges, excluding the -0.15 mm nest centre offset. Shared reference for 480 and 1080 inserts.",
    "arm_basis": "Project layouts. Liquid FCA and standard Z travel, MCA96 reference model and the 780 MCA96 adapter profile. The liquid profiles flag a 384 head. Options vary.",
    "model_source": "https://www.tecan.com/fluent-automated-workstation",
    "travel_basis": "InstrumentXRange is a nominal range, not the reach of any one arm. Both Size100 profiles specify 932 mm.",
    "precision": "X3D extrema retained to 0.000001 mm for transforms. Round spans after subtraction to 0.01 mm.",
}

# Config ArmWidth is the allocated envelope. The moving mesh can be narrower.
_ARMS = {
    "FCA": dict(arm_width_mm=130.0, mesh_width_mm=128.0, arm_displacement_mm=83.0, channels=8,
                nom_range_y_mm=505.0, nom_range_z_mm=228.5, pitch_limits_mm=[9.0, 38.0]),
    "MCA96": dict(arm_width_mm=223.0, mesh_width_mm=223.0, arm_displacement_mm=129.5, channels=96,
                  nom_range_y_mm=494.5, nom_range_z_mm=209.5,
                  s_limits_mm=[16.4, 17.6], p_limits_mm=[60.2, 61.0]),
    "RGA": dict(arm_width_mm=130.0, mesh_width_mm=127.0, arm_displacement_mm=83.0,
                nom_range_y_mm=477.0, nom_range_z_mm=335.0, optional_long_z_mm=645.0,
                nom_range_r_deg=360.0, nom_range_g_mm=61.0),
}


def _model(model, asset_id, lo, hi, travel, grids, layout, config):
    names = ["FCA", "RGA"] if model == "480" else ["FCA", "MCA96", "RGA"]
    return {
        "model": f"Fluent {model}", "asset_id": asset_id, "layout": layout,
        "origin_mm": [0.0, 0.0, 0.0],
        "bbox_min_mm": lo, "bbox_max_mm": hi,
        "size_mm": [round(b - a, 2) for a, b in zip(lo, hi)],
        "instrument_x_range_mm": travel,
        "x_range_source": "InstrumentXRange",
        "config": config,
        "instrument_size": {"compact": "Size100", "standard": "Size150", "wide": "Size200"}[layout],
        "grid_count": grids, "grid_pitch_mm": 25.0, "grid_origin_x_mm": 84.5,
        "grid_count_source": "inferred_from_780" if model == "480" else "library_ticks",
        "grid_width_mm": grids * 25.0,
        "standard_arms": names,
        "arms": {name: deepcopy(_ARMS[name]) for name in names},
        "long_z_enabled_in_reference": model in ("480", "780"),
        "arm_limits_source": "reviewed profiles",
    }


FLUENT_FAMILY_SPECS = {
    "480": _model("480", "fluent480", [-92.0, -160.801006, -140.000073],
                  [1058.0, 759.998533, 1012.002792], 932.0, 32, "compact", "480_liqFCA_RGA.config"),
    "780": _model("780", "tecan-fluent780", [-93.0, -156.773072, -139.152029],
                  [1557.0, 762.543509, 1012.850791], 1432.0, 52, "standard", "780_liqFCA_MCA_RGA.config"),
    "1080": _model("1080", "fluent1080", [-93.5, -151.415042, -141.231018],
                   [2056.5, 768.077527, 1010.771861], 1932.0, 72, "wide", "1080_liqFCA_MCA_RGA.config"),
}


def export_specs(dest: Path | None = None) -> Path:
    if dest is None:
        dest = Path("out/fluent_family_specs.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    data = {"metadata": METADATA, "models": FLUENT_FAMILY_SPECS}
    dest.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    return dest


if __name__ == "__main__":
    print(export_specs())
