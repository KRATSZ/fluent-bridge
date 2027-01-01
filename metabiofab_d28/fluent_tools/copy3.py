"""Public replay labels for the two isolated, simulated water layouts."""

from __future__ import annotations

from ..fluent_family.specs import FLUENT_FAMILY_SPECS

RANGES = {int(n): spec["instrument_x_range_mm"] for n, spec in FLUENT_FAMILY_SPECS.items()}
TIPS, PLATE, TROUGH, TANK, WASTE = "tips", "plate", "trough", "tank", "waste"
SOURCE = {780: TROUGH, 480: TANK}
NAMES = {TIPS: "FCA_ 1000ul SBS[002]", PLATE: "96 Well Flat[001]",
         TROUGH: "15ml x 12 Channel SBS Trough[001]", TANK: "300ml SBS[001]",
         WASTE: "MCA Thru Deck Waste Chute_1"}
GRIDS = {780: (27, 33), 480: (10, 16)}
SOURCE_SITE = {780: 5, 480: 2}
# A single selected channel per dispense. FCA axis Y describes the back
# channel. Front channel 8 can reach the middle of the low-Y D28 trough.
CHANNEL = {780: 8, 480: 1}


def worklist(model: int, wells: int | None = None) -> bytes:
    """One disposable tip per well. The same single FCA channel visits A1 through H1."""
    if wells is None:
        wells = {780: 8, 480: 4}[model]
    if wells not in {780: (8,), 480: (3, 4)}[model]:
        raise ValueError("Unsupported water well count.")
    lines = [f"C;Water {model} -sim"]
    for well in range(1, wells + 1):
        for verb, ident, pos in [("A", SOURCE[model], 1), ("D", PLATE, well)]:
            label = NAMES[ident]
            lines.append(f"{verb};{label};;{label.split('[')[0]};{pos};;100;Water Free Single;;{1 << (CHANNEL[model]-1)};")
        lines.append("W1;")
    return ("\r\n".join(lines) + "\r\n").encode("ascii")
