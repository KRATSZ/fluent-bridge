"""Fail-closed parser for a single Tecan 96-well absorbance read."""
from __future__ import annotations

import csv
import hashlib
import io
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

POSITIONS = tuple(f"{row}{col}" for row in "ABCDEFGH" for col in range(1, 13))
MAX_BYTES = 2_000_000
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?")


class MeasurementError(ValueError):
    def __init__(self, message, *, over=(), measured=None):
        super().__init__(message)
        self.over_wells = list(over)
        self.measured = measured


def digest_list(values):
    if not isinstance(values, (tuple, list)) or any(
        not isinstance(v, str) or not re.fullmatch("[0-9a-fA-F]{64}", v) or v == "0" * 64
        for v in values
    ):
        raise ValueError("expected a list of SHA-256 digests, replace template values")
    return {v.lower() for v in values}


@dataclass(frozen=True)
class Plate:
    task_name: str
    wavelength_nm: int
    sha256: str
    values: dict[str, Decimal]

    def csv_bytes(self) -> bytes:
        buf = io.StringIO(newline="")
        writer = csv.writer(buf)
        writer.writerow(["Pos", f"Absorbance_{self.wavelength_nm}nm"])
        writer.writerows((pos, format(self.values[pos], "f")) for pos in POSITIONS)
        return buf.getvalue().encode("utf-8")

    def summary(self) -> dict:
        return {
            "taskName": self.task_name, "wavelength_nm": self.wavelength_nm,
            "mode": "Absorbance", "cycles": 1, "measured": len(self.values),
            "over_wells": [], "xml_sha256": self.sha256,
            "csv_sha256": hashlib.sha256(self.csv_bytes()).hexdigest(),
            "min_od": str(min(self.values.values())), "max_od": str(max(self.values.values())),
        }


def _one(node, path):
    hits = node.findall(path)
    if len(hits) != 1:
        raise MeasurementError(f"expected one {path}, found {len(hits)}")
    return hits[0]


def read_bytes(path: Path) -> bytes:
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise MeasurementError("XML too large")
    return data


def read_plate(data: bytes, task_name: str, wavelength_nm: int = 600,
               known_empty_sha256=()) -> Plate:
    if not isinstance(task_name, str) or not task_name.strip() or task_name != task_name.strip():
        raise MeasurementError("provide the exact task name")
    if type(wavelength_nm) is not int or wavelength_nm <= 0:
        raise MeasurementError("expected a positive integer wavelength in nm")
    if not data or len(data) > MAX_BYTES or b"\0" in data or b"<!DOCTYPE" in data:
        raise MeasurementError("unsupported or empty XML")
    digest = hashlib.sha256(data).hexdigest()
    if digest in digest_list(known_empty_sha256):
        raise MeasurementError("historical empty plate XML rejected")
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, LookupError, ValueError) as exc:
        raise MeasurementError("invalid measurement XML") from exc
    if root.tag != "MeasurementResultData":
        raise MeasurementError("expected MeasurementResultData")
    section = _one(root, "Section")
    script = _one(root, "Script")
    label = _one(script, ".//{*}ReadingLabel")
    if section.get("Name") != task_name or label.get("name") != task_name:
        raise MeasurementError("task name, Section and ReadingLabel must match")
    params = _one(section, "Parameters")
    mode = _one(params, "Parameter[@Name='Mode']")
    wave = _one(params, "Parameter[@Name='Wavelength']")
    filt = _one(label, "{*}ReadingFilter")
    # ReadingFilter uses tenths of a nanometre.
    if (mode.get("Value") != "Absorbance" or wave.get("Value") != str(wavelength_nm)
            or wave.get("Unit") != "nm" or filt.get("usage") != "ABS"
            or filt.get("wavelength") != str(10 * wavelength_nm)):
        raise MeasurementError(f"expected {wavelength_nm} nm absorbance in both parameters and filter")
    plate = _one(section, "Data")
    if plate.get("Cycle") != "1":
        raise MeasurementError("expected Cycle=1")
    issues = []
    for tag in ("Errors", "Warnings"):
        status = _one(section, tag)
        if root.findall(tag):
            issues.append(f"unexpected top-level {tag}")
        if len(status) or status.attrib or (status.text or "").strip():
            issues.append(f"non-empty {tag}")

    values, seen, over, invalid = {}, set(), [], []
    for well in plate:
        pos = well.get("Pos")
        if well.tag != "Well" or pos not in POSITIONS or pos in seen:
            raise MeasurementError("invalid or duplicate well position")
        seen.add(pos)
        if well.get("Type") != "Single" or len(well) != 1:
            raise MeasurementError(f"expected one reading at {pos}")
        single = _one(well, "Single")
        raw = (single.text or "").strip()
        status = single.get("Status", "")
        if raw.upper() == "OVER" or status.upper() == "OVER":
            over.append(pos)
        elif len(single) or status != "Measured" or len(raw) > 48 or not NUMBER.fullmatch(raw):
            invalid.append(pos)
        else:
            values[pos] = Decimal(raw)
    missing = [p for p in POSITIONS if p not in seen]
    for kind, wells in (("OVER", over), ("invalid/unmeasured", invalid), ("missing", missing)):
        if wells:
            issues.append(f"{kind} " + ", ".join(wells))
    if issues:
        raise MeasurementError(f"{len(values)}/96 Measured. " + ". ".join(issues),
                               over=over, measured=len(values))
    return Plate(task_name, wavelength_nm, digest, {p: values[p] for p in POSITIONS})
