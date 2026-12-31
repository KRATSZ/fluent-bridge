"""Plan numeric-well GWL offline. Always qualify the exact result in the OEM simulator."""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

CORE = Path(__file__).resolve().parents[2] / "servers" / "fluent-mcp"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))
from core.worklist import WlRecord


def _label(text):
    if (not isinstance(text, str) or not text.strip() or text != text.strip()
            or not text.isprintable() or ";" in text):
        raise ValueError("expected a non-empty GWL label without separators or control characters")
    return text


def _position(value):
    if type(value) is int and 1 <= value <= 96:
        return value
    if isinstance(value, str) and re.fullmatch(r"[A-H](?:[1-9]|1[0-2])", value):
        return (int(value[1:]) - 1) * 8 + ord(value[0]) - ord("A") + 1
    raise ValueError("position must be A1..H12 or a one-based integer in 1..96")


def _volume(value):
    if type(value) not in (int, float, Decimal):
        raise ValueError("volume must be a number")
    v = Decimal(str(value))
    if not v.is_finite() or not 0 < v <= 1000 or v != v.quantize(Decimal("0.001")):
        raise ValueError("expected 0 < volume <= 1000 with at most three decimal places")
    return v


@dataclass(frozen=True)
class Transfer:
    source: tuple[str, int]
    dest: tuple[str, int]
    volume: Decimal
    liquid_class: str
    clean_water: bool

    @classmethod
    def parse(cls, row, default_liquid_class=""):
        required = {"source", "source_pos", "dest", "dest_pos", "volume_ul"}
        if not isinstance(row, dict) or not required <= row.keys() or (
                row.keys() - required - {"liquid", "liquid_class", "clean_empty"}):
            raise ValueError("invalid transfer fields, see transfers.example.json")
        src = (_label(row["source"]), _position(row["source_pos"]))
        dst = (_label(row["dest"]), _position(row["dest_pos"]))
        if src == dst:
            raise ValueError("same-well mixing is not supported")
        empty = row.get("clean_empty", False)
        if type(empty) is not bool:
            raise ValueError("clean_empty must be a boolean")
        if "liquid_class" in row:
            liquid_class = _label(row["liquid_class"])
        elif default_liquid_class:
            liquid_class = _label(default_liquid_class)
        else:
            liquid_class = ""
        return cls(src, dst, _volume(row["volume_ul"]), liquid_class,
                   empty and row.get("liquid") == "water")

    @property
    def channel(self):
        return (self.dest[1] - 1) % 8


def _stages(rows, default_liquid_class=""):
    """Preserve the input order for read/write conflicts. Only reorder independent records."""
    reads, writes, seen = set(), set(), set()
    stage = []
    for row in rows:
        item = Transfer.parse(row, default_liquid_class)
        if row.get("clean_empty") and item.dest in seen:
            raise ValueError("destination already used, cannot claim clean_empty")
        if item.source in writes or item.dest in reads or item.dest in writes:
            yield stage
            reads, writes, stage = set(), set(), []
        stage.append(item)
        reads.add(item.source)
        writes.add(item.dest)
        seen.update((item.source, item.dest))
    if stage:
        yield stage


def _loads(stage, capacity, multi):
    # Keep compatible channels adjacent in column-major order. A load never shares
    # a tip with another source, destination rack, class, or unqualified well.
    groups, batches = {}, []
    for item in sorted(stage, key=lambda t: (t.dest, t.source)):
        if item.volume > capacity:
            raise ValueError("single dispense exceeds configured aspiration limit")
        if not (multi and item.clean_water):
            batches.append([item])
            continue
        key = (item.source, item.dest[0], item.liquid_class)
        groups.setdefault(key, []).append(item)
    for group in groups.values():
        batch, total = [], Decimal(0)
        for item in group:
            if total + item.volume > capacity:
                batches.append(batch)
                batch, total = [], Decimal(0)
            batch.append(item)
            total += item.volume
        batches.append(batch)
    return sorted(batches, key=lambda batch: batch[0].dest)


def _line(kind, address, volume, liquid_class, mask):
    return WlRecord(kind, rack_label=address[0], position=str(address[1]),
                    volume=format(volume.normalize(), "f"), liquid_class=liquid_class,
                    tip_mask=str(mask)).to_line()


def plan_gwl(transfers, *, tip_ul=1000, max_aspirate_ul=None, multi_dispense=False,
             default_liquid_class=""):
    if not isinstance(transfers, list) or not transfers:
        raise ValueError("expected a non-empty transfers array")
    tip = _volume(tip_ul)
    capacity = tip if max_aspirate_ul is None else _volume(max_aspirate_ul)
    if capacity > tip or type(multi_dispense) is not bool:
        raise ValueError("check tip capacity and multi_dispense flag")
    lines, steps, warnings = [], [], []
    tips = barriers = 0
    for stage in _stages(transfers, default_liquid_class):
        if lines:
            lines.append("B;")
            barriers += 1
        for batch in _loads(stage, capacity, multi_dispense):
            first = batch[0]
            mask = 1 << first.channel
            total = sum(item.volume for item in batch)
            lines.append(_line("A", first.source, total, first.liquid_class, mask))
            steps.append(total)
            for item in batch:
                lines.append(_line("D", item.dest, item.volume, item.liquid_class, mask))
                steps.append(item.volume)
            lines.append("W;")
            tips += 1
    if tip == 1000 and min(steps) < 20:
        warnings.append("A step below 20 µL with 1000 µL tips risks inaccurate delivery. Review before simulation.")
    return {"estimated_tips": tips, "transfers": len(transfers), "barriers": barriers,
            "min_step_ul": float(min(steps)), "max_step_ul": float(max(steps)),
            "warnings": warnings, "lines": lines}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("plan", type=Path, help="JSON plan, see transfers.example.json")
    p.add_argument("--multi-dispense", action="store_true",
                   help="combine only water to explicitly clean, empty destinations")
    p.add_argument("--liquid-class", default="",
                   help="default liquid class for rows without liquid_class (e.g. a no-cLLD class)")
    p.add_argument("--output", type=Path, help="create a new .gwl, never overwrite an active worklist")
    p.add_argument("--json", action="store_true", help="compact JSON")
    args = p.parse_args(argv)
    try:
        plan = json.loads(args.plan.read_text(encoding="utf-8-sig"), parse_float=Decimal)
        if not isinstance(plan, dict) or plan.keys() - {"transfers", "tip_ul", "max_aspirate_ul"}:
            raise ValueError("unexpected plan fields")
        result = plan_gwl(plan.get("transfers"), tip_ul=plan.get("tip_ul", 1000),
                          max_aspirate_ul=plan.get("max_aspirate_ul"),
                          multi_dispense=args.multi_dispense,
                          default_liquid_class=args.liquid_class or "")
        if args.output:
            if args.output.suffix.lower() != ".gwl":
                raise ValueError("output must be a .gwl file")
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("xb") as stream:
                stream.write(("\r\n".join(result["lines"]) + "\r\n").encode("utf-8"))
        result.update(ok=True, preview_only=True)
    except (ValueError, OSError) as exc:
        result = {"ok": False, "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
