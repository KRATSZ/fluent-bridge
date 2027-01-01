"""Public Fluent chassis dimensions. The optional illustrated nests are not OEM targets."""

from __future__ import annotations

from metabiofab_d28.fluent_family.specs import FLUENT_FAMILY_SPECS

MODEL_HINT = "Tecan Fluent 全系 480 / 780 / 1080，无 580 型号"


def _chassis(model, spec):
    # Round the endpoints and the measured span independently for display.
    size = spec["size_mm"]
    origin = [round(v, 2) for v in spec["bbox_min_mm"]]
    return {
        "instrument_model": model, "asset_id": spec["asset_id"],
        "width_mm": size[0], "depth_mm": size[1], "height_mm": size[2],
        "x_bounds_mm": [origin[0], round(spec["bbox_max_mm"][0], 2)], "bbox_min_mm": origin,
        "x_range_mm": spec["instrument_x_range_mm"],
        "instrument_size": spec["instrument_size"],
        **{k: spec[k] for k in ("grid_count", "grid_pitch_mm", "grid_origin_x_mm")},
        "arms": list(spec["standard_arms"]),
        "has_island": model == "780", "preview_stations_mm": _PREVIEW.get(model, {}),
    }


_PREVIEW = {
    "480": {
        "tips": [125, 215, 96], "trough": [330, 215, 48], "waste": [125, 450, 85],
        "plate_1": [530, 215, 25], "plate_2": [775, 335, 25],
    },
    "1080": {
        "tips": [160, 225, 96], "trough": [480, 325, 48], "waste": [160, 470, 85],
        "plate_1": [775, 225, 25], "plate_2": [1090, 325, 25],
        "plate_3": [1390, 225, 25], "plate_4": [1690, 325, 25],
    },
}
FLUENT_FAMILY = {model: _chassis(model, spec) for model, spec in FLUENT_FAMILY_SPECS.items()}
