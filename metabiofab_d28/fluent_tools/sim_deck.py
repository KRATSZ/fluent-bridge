"""Read-only checks for the isolated Fluent 780 water demonstration."""

from __future__ import annotations

import math
import re
from typing import Any


SOURCE = "300ml SBS[001]"
PLATE = "96 Deep Well 2mL U bottom[001]"
WASTE = "FCA Thru Deck Waste Chute_1"
TIPS = "FCA_ 200ul SBS[001]"
X_LIMIT_MM = 1432.0

# Fixed frame and rear rail surround the arm travel. Check all their children
# independently, including any stations, nests and labware on the rear rail.
_FRAME = re.compile(
    r"(?:FrameSideWall(?:Left|Right)|Plexiglas Pane|Front Wall (?:780|1080)|"
    r"Production Cart (?:780|1080)|20 Grid Back Extension)\[\d+\]"
)


def water_worklist(data: bytes) -> list[dict[str, Any]]:
    """Read the literal water-only GWL subset supported by this isolated carrier."""
    rows = []
    for line in data.decode("utf-8-sig").splitlines():
        if not line.strip() or line.startswith("C;") or line in ("W;", "W1;"):
            continue
        fields = line.split(";")
        if len(fields) != 11 or fields[0] not in ("A", "D"):
            raise ValueError("Unexpected GWL record in the isolated water run.")
        action, name, rack_id, kind, well, tube_id, volume, liquid, tip_type, mask, extra = fields
        expected = SOURCE if action == "A" else PLATE
        if (any((rack_id, tube_id, tip_type, extra)) or name != expected
                or kind != expected.split("[")[0] or liquid != "Water Free Single"
                or mask != "1" or not re.fullmatch(r"[0-9]{1,2}", well)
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


def check_deck(deck: dict[str, Any]) -> dict[str, Any]:
    """Project every component's rotated box onto X in the OEM worktable frame."""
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
    violations = [c for c in components if c["x_mm"][0] < 0 or c["x_mm"][1] > X_LIMIT_MM]
    names = [c["name"] for c in components]
    missing = [name for name in (SOURCE, PLATE, TIPS, WASTE) if names.count(name) != 1]
    return {
        "workspace_name": deck["meta"]["workspace_name"], "base_unit": roots[0]["name"],
        "x_range_mm": [0, X_LIMIT_MM], "checked": len(components), "components": components,
        "fixed_frame_and_rails": fixed, "x_violations": violations, "x_violation_count": len(violations),
        "missing_or_ambiguous": missing,
        "ok": roots[0]["name"] == "780 Base Unit" and not violations and not missing,
        "scope": "Static X bounds only. Frame and rails listed separately. No swept-volume claim.",
    }
