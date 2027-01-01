"""Read-only checks for the isolated Fluent water demonstrations."""

from __future__ import annotations

from . import copy3 as layout

import math
import re
from typing import Any


SOURCE = "300ml SBS[001]"
PLATE = "96 Deep Well 2mL U bottom[001]"
WASTE = "FCA Thru Deck Waste Chute_1"
TIPS = "FCA_ 200ul SBS[001]"
X_LIMIT_MM = layout.RANGES[780]

# Fixed frame and rear rail surround the arm travel. Check all their children
# independently, including any stations, nests and labware on the rear rail.
_FRAME = re.compile(
    r"(?:FrameSideWall(?:Left|Right)|Plexiglas Pane|Front Wall (?:480|780|1080)|"
    r"Production Cart (?:480|780|1080)|20 Grid Back Extension)\[\d+\]"
)


def water_worklist(data: bytes, *, model: int | None = None) -> list[dict[str, Any]]:
    """Read the literal water-only GWL subset supported by this isolated carrier."""
    if model is not None:
        # Exported comments may contain private method names. Compare only
        # the exact command rows, preserving every wash and channel mask.
        counts = {780: (8,), 480: (3, 4)}.get(model, ())
        body = [line for line in data.splitlines() if not line.startswith(b"C;")]
        if not any(body == layout.worklist(model, n).splitlines()[1:] for n in counts):
            raise ValueError("Unexpected simulated water sequence.")
    rows = []
    for line in data.decode("utf-8-sig").splitlines():
        if not line.strip() or line.startswith("C;") or line in ("W;", "W1;"):
            continue
        fields = line.split(";")
        if len(fields) != 11 or fields[0] not in ("A", "D"):
            raise ValueError("Unexpected GWL record in the isolated water run.")
        action, name, rack_id, kind, well, tube_id, volume, liquid, tip_type, mask, extra = fields
        expected = SOURCE if action == "A" else PLATE
        if model is not None:
            expected = layout.NAMES[layout.SOURCE[model] if action == "A" else layout.PLATE]
        if (any((rack_id, tube_id, tip_type, extra)) or name != expected
                or kind != expected.split("[")[0] or liquid != "Water Free Single"
                or mask != str(1 << (layout.CHANNEL.get(model, 1) - 1)) or not re.fullmatch(r"[0-9]{1,2}", well)
                or not 1 <= int(well) <= (1 if action == "A" else 96)
                or not re.fullmatch(r"\d+(?:\.\d+)?", volume) or not 0 < float(volume) <= 200):
            raise ValueError("Water worklist does not match the verified carrier.")
        rows.append({"action": "aspirate" if action == "A" else "dispense", "labware": name,
                     "well": int(well), "volume_ul": float(volume)})
    if not rows or len(rows) % 2 or any(
        a["action"] != "aspirate" or d["action"] != "dispense" or a["volume_ul"] != d["volume_ul"]
        for a, d in zip(rows[::2], rows[1::2])
    ):
        raise ValueError("Expected balanced water transfers.")
    return rows


def check_deck(deck: dict[str, Any], *, model: int = 780,
               names: tuple[str, ...] = (SOURCE, PLATE, TIPS, WASTE)) -> dict[str, Any]:
    """Project every component's rotated box onto X in the OEM worktable frame."""
    limit = layout.RANGES[model]
    roots = deck["worktables"]
    if len(roots) != 1 or deck["meta"]["units"] != "mm":
        raise ValueError("Expected one millimetre worktable.")
    components, fixed = [], []

    def visit(node: dict[str, Any]) -> None:
        if node["kind"] == "component":
            row, size = node["matrix"][0], node["size"]
            if (len(row) != 4 or len(size) != 3 or not all(math.isfinite(v) for v in [*row, *size])
                    or size[0] <= 0 or any(v < 0 for v in size)):
                raise ValueError("Invalid worktable transform or dimensions.")
            dx = [v * width for v, width in zip(row, size)]
            bounds = [row[3] + sum(min(0, x) for x in dx), row[3] + sum(max(0, x) for x in dx)]
            name = node["name"]
            record = {"name": name, "uid": node["uid"], "x_mm": [round(x, 6) for x in bounds]}
            (fixed if _FRAME.fullmatch(name) else components).append(record)
        elif node["kind"] not in {"worktable", "site"}:
            raise ValueError("Unknown worktable node type.")
        for child in node.get("children", []):
            visit(child)

    visit(roots[0])
    if len(components) + len(fixed) != deck["meta"]["stats"]["by_kind"]["component"]:
        raise ValueError("Partial component export.")
    violations = [c for c in components if c["x_mm"][0] < 0 or c["x_mm"][1] > limit]
    labels = [c["name"] for c in components]
    missing = [name for name in names if labels.count(name) != 1]
    return {
        "workspace_name": deck["meta"]["workspace_name"], "base_unit": roots[0]["name"],
        "x_range_mm": [0, limit], "checked": len(components), "components": components,
        "fixed_frame_and_rails": fixed, "x_violations": violations, "x_violation_count": len(violations),
        "missing_or_ambiguous": missing,
        "ok": roots[0]["name"] == f"{model} Base Unit" and not violations and not missing,
        "scope": "Static X bounds only. Frame and rails listed separately. No swept-volume claim.",
    }


def verify_water_deck(deck: dict[str, Any], model: int) -> dict[str, Any]:
    """Check deck slots, actual labware, orientation, nest ancestry and physical XYZ."""
    required = (layout.TIPS, layout.PLATE, layout.SOURCE[model], layout.WASTE)
    report = check_deck(deck, model=model, names=tuple(layout.NAMES[i] for i in required))
    grids = layout.GRIDS[model]
    targets = {layout.TIPS: (grids[0], 4), layout.PLATE: (grids[1], 4),
               layout.SOURCE[model]: (grids[1], layout.SOURCE_SITE[model]), layout.WASTE: (0, 4)}
    dimensions = {layout.TIPS: [127.76, 85.5, 106.], layout.PLATE: [127.76, 85.48, 14.4],
                  layout.TANK: [127.8, 85.5, 40.], layout.TROUGH: [127.76, 85.48, 35.],
                  layout.WASTE: [134., 95., 197.]}
    observed, problems, auxiliary = {}, [], []

    def walk(node, chain):
        if node["kind"] == "component":
            chain = chain + [node]
            role = next((k for k, v in layout.NAMES.items() if node["name"] == v), None)
            if node["name"] == "Wash Station Waste_1":
                point = [round(row[3], 6) for row in node["matrix"][:3]]
                if ([n["site_index"] for n in chain] != [7, 0]
                        or point != [269.5, 295., 0.]):
                    problems.append("Misplaced liqFCA wash station")
                auxiliary.append({"name": node["name"], "origin_mm": point, "grid": 7,
                                  "simulation_only": True})
            if role in targets:
                grid, site = targets[role]
                label = layout.NAMES[role]
                if label in observed:
                    problems.append(label + " ambiguous")
                xyz = [round(row[3], 6) for row in node["matrix"][:3]]
                path = [c["site_index"] for c in chain]
                expected = [grid, site, 0]
                origin = [round(95.35 + grid * 25, 6), round(42.535 + 96 * (5 - site), 6), 7.]
                if role == layout.WASTE:
                    expected = [0, 4]
                    origin = [92.45, 133.5, -110.]
                if (path != expected or not math.dist(xyz, origin) <= 0.001 or node.get("rot_z_deg") != 0
                        or node["size"] != dimensions[role]
                        or [row[:3] for row in node["matrix"][:3]] != [[1, 0, 0], [0, 1, 0], [0, 0, 1]]):
                    problems.append(label + " misplaced")
                observed[label] = {"path": path, "origin_mm": xyz, "role": role,
                                   "ancestors": [item["name"] for item in chain[:-1]], "size_mm": node["size"]}
        for child in node.get("children", []):
            walk(child, chain)

    walk(deck["worktables"][0], [])
    if len(auxiliary) != 1:
        problems.append("Missing or ambiguous liqFCA liquid waste")
    report.update(stations=observed, auxiliary=auxiliary, placement_errors=problems)
    report["ok"] = report["ok"] and not problems and len(observed) == len(required)
    report["scope"] += " Names, dimensions and placement only. Template identity is not certified."
    return report
