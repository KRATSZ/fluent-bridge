"""Offline parser for Tecan FluentControl .zeia packages and VxData XML files.

Supports both ZIP-archived ``.zeia`` exports and extracted directories containing
FluentControl datastore artifacts:
- ``.xmth`` (Method)
- ``.xscr`` (Script)
- ``.xwsp`` (Workspace / Worktable)
- ``.xlc``  (LiquidClass)
- ``.xlw``  (Labware definition)
- ``.xcr``  (Carrier definition)

Pure Python standard library; zero external dependencies.
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import asdict, dataclass, field
import html
import json
from pathlib import Path
import re
import sys
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

EXTENSION_TYPE_MAP: dict[str, str] = {
    ".xmth": "method",
    ".xscr": "script",
    ".xwsp": "workspace",
    ".xlc": "liquid_class",
    ".xlqc": "liquid_class",
    ".xcmp": "worktable_component",
    ".gwl": "worklist",
    ".xlw": "labware",
    ".xcr": "carrier",
}

GUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
GWL_PATH_RE = re.compile(r"""(?:[A-Za-z]:\\|/)?[^\s"'<>|;*?]+\.gwl\b""", re.IGNORECASE)
DEVICE_PREFIX_RE = re.compile(r"^(?:FCA|RGA|MCA(?:384|96)?|LiHa|RoMa)\d*_+", re.IGNORECASE)


@dataclass
class ObjectReference:
    guid: str
    type_id: str = ""
    object_name: str = ""


@dataclass
class LabwareSpec:
    length_mm: float | None = None
    width_mm: float | None = None
    height_mm: float | None = None
    z_max_mm: float | None = None
    z_dispense_mm: float | None = None
    z_start_mm: float | None = None
    well_depth_mm: float | None = None
    well_diameter_mm: float | None = None
    pitch_x_mm: float | None = None
    pitch_y_mm: float | None = None
    rows: int | None = None
    columns: int | None = None
    max_volume_ul: float | None = None


@dataclass
class CarrierSpec:
    length_mm: float | None = None
    width_mm: float | None = None
    height_mm: float | None = None
    grid_width: int | None = None
    site_count: int | None = None


@dataclass
class LiquidClassSpec:
    aspirate_speed_ul_s: float | None = None
    dispense_speed_ul_s: float | None = None
    aspirate_acceleration: float | None = None
    aspirate_deceleration: float | None = None
    dispense_acceleration: float | None = None
    dispense_deceleration: float | None = None
    z_offset_mm: float | None = None
    submerge_depth_mm: float | None = None
    clld_enabled: bool | None = None
    liquid_tracking_enabled: bool | None = None
    subclasses: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class CommandSummary:
    line_number: int
    command_type: str
    raw_command: str
    module: str = ""
    disabled: bool = False
    parameters: dict[str, str] = field(default_factory=dict)


@dataclass
class ZeiaObject:
    object_type: str
    name: str
    guid: str
    source_path: str
    comment: str = ""
    tags: list[str] = field(default_factory=list)
    references: list[ObjectReference] = field(default_factory=list)
    base_workspace_guid: str = ""
    placed_labware: list[str] = field(default_factory=list)
    worklist_paths: list[str] = field(default_factory=list)
    commands: list[CommandSummary] = field(default_factory=list)
    labware_spec: LabwareSpec | None = None
    carrier_spec: CarrierSpec | None = None
    liquid_class_spec: LiquidClassSpec | None = None


@dataclass
class MethodChain:
    method_name: str
    method_guid: str
    scripts: list[dict[str, str]] = field(default_factory=list)
    workspaces: list[dict[str, str]] = field(default_factory=list)
    worklist_paths: list[str] = field(default_factory=list)


@dataclass
class ZeiaPackage:
    source: str
    is_archive: bool
    counts: dict[str, int] = field(default_factory=dict)
    objects: list[ZeiaObject] = field(default_factory=list)
    method_chains: list[MethodChain] = field(default_factory=list)
    parse_errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def local_tag(tag: str) -> str:
    """Strip XML namespace URI from an ElementTree tag."""
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def decode_xml_bytes(raw: bytes) -> str:
    """Decode UTF-8 / UTF-16 XML bytes cleanly."""
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    if b"\x00" in raw[:64]:
        try:
            return raw.decode("utf-16-be" if raw[:64:2].count(0) > raw[1:64:2].count(0) else "utf-16-le")
        except UnicodeDecodeError:
            pass
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="replace")


def _parse_nested_xml(text: str, max_passes: int = 3) -> ET.Element | None:
    """Iteratively unescape HTML-encoded XML and stop as soon as valid XML is parsed.

    Stopping on the first valid parse preserves inner escaped literals such as
    ``<Location>&lt;BASE&gt;</Location>`` inside FluentControl ExecutionSettings.
    """
    current = text.strip()
    if not current:
        return None
    for _ in range(max_passes + 1):
        if current.startswith("<"):
            try:
                return ET.fromstring(current)
            except ET.ParseError:
                pass
        decoded = html.unescape(current)
        if decoded == current:
            break
        current = decoded
    return None


def unescape_nested_xml(text: str, max_passes: int = 2) -> str:
    """Unescape HTML-encoded XML payloads (up to ``max_passes`` passes)."""
    current = text.strip()
    for _ in range(max_passes):
        decoded = html.unescape(current)
        if decoded == current:
            break
        current = decoded
    return current


def normalize_command_name(raw_name: str) -> str:
    """Normalize a FluentControl macro/command name (e.g. RGA1_TransferLabware -> TransferLabware)."""
    cleaned = raw_name.strip()
    if not cleaned:
        return ""
    stripped = DEVICE_PREFIX_RE.sub("", cleaned)
    return stripped or cleaned


def detect_object_type(path_str: str) -> str | None:
    """Determine FluentControl object type from filename extension."""
    lower = path_str.lower()
    if lower.endswith(".xml"):
        lower = lower[:-4]
    for ext, obj_type in EXTENSION_TYPE_MAP.items():
        if lower.endswith(ext):
            return obj_type
    return None


def _to_float(value: str | None) -> float | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _to_int(value: str | None) -> int | None:
    num = _to_float(value)
    if num is None:
        return None
    return int(round(num))


def _to_bool(value: str | None) -> bool | None:
    if value is None:
        return None
    text = value.strip().lower()
    if text in {"true", "1", "yes", "on", "enabled"}:
        return True
    if text in {"false", "0", "no", "off", "disabled"}:
        return False
    return None


def _find_first_text(root: ET.Element, names: tuple[str, ...]) -> str | None:
    wanted = {n.lower() for n in names}
    for el in root.iter():
        if local_tag(el.tag).lower() in wanted and el.text and el.text.strip():
            return el.text.strip()
        for k, v in el.attrib.items():
            if local_tag(k).lower() in wanted and v.strip():
                return v.strip()
    return None


def _extract_guid(root: ET.Element, source_path: str) -> str:
    for attr_name in ("guid", "objectguid", "id", "objectid"):
        for k, v in root.attrib.items():
            if local_tag(k).lower() == attr_name and GUID_RE.fullmatch(v.strip()):
                return v.strip().lower()
    # UserSpecific filenames are datastore IDs. Method payloads also have
    # unrelated <Id> nodes for schedule and batch instances.
    match = GUID_RE.fullmatch(Path(source_path.replace("\\", "/").split("::")[-1]).name.split(".")[0])
    if match:
        return match[0].lower()
    for el in root.iter():
        tag = local_tag(el.tag).lower()
        if tag in {"objectguid", "guid", "id", "internalid"} and el.text:
            candidate = el.text.strip()
            if GUID_RE.fullmatch(candidate) and candidate != "00000000-0000-0000-0000-000000000000":
                # Avoid picking a <Reference><Guid> as the object's own GUID
                parent_hint = tag != "guid"
                if parent_hint:
                    return candidate.lower()
        if tag == "singleattribute":
            attr_n = ""
            attr_v = ""
            for child in el:
                ct = local_tag(child.tag).lower()
                if ct == "objattrname" and child.text:
                    attr_n = child.text.strip().lower()
                elif ct == "objattrvalue" and child.text:
                    attr_v = child.text.strip()
            if attr_n in {"guid", "objectguid", "id"} and GUID_RE.fullmatch(attr_v):
                if attr_v != "00000000-0000-0000-0000-000000000000":
                    return attr_v.lower()
    stem = Path(source_path).name
    match = GUID_RE.search(stem)
    if match:
        return match.group(0).lower()
    return ""


def _extract_references(root: ET.Element) -> list[ObjectReference]:
    refs: list[ObjectReference] = []
    seen: set[tuple[str, str, str]] = set()
    for el in root.iter():
        tag = local_tag(el.tag).lower()
        if tag == "reference":
            guid = ""
            type_id = ""
            obj_name = ""
            for child in el:
                ct = local_tag(child.tag).lower()
                val = (child.text or "").strip()
                if ct == "guid":
                    guid = val.lower()
                elif ct == "typeid":
                    type_id = val
                elif ct == "objectname":
                    obj_name = val
            if not guid and el.attrib:
                guid = el.attrib.get("Guid", el.attrib.get("guid", "")).strip().lower()
                type_id = type_id or el.attrib.get("TypeId", el.attrib.get("typeId", "")).strip()
                obj_name = obj_name or el.attrib.get("ObjectName", el.attrib.get("name", "")).strip()
            key = (guid, type_id, obj_name)
            if (guid or obj_name) and key not in seen:
                seen.add(key)
                refs.append(ObjectReference(guid=guid, type_id=type_id, object_name=obj_name))
        elif tag in {"scriptid", "mainscriptguid", "scriptguid", "workspaceid", "workspaceguid"}:
            val = (el.text or "").strip().lower()
            if val and val != "00000000-0000-0000-0000-000000000000":
                inferred_type = "Script" if "script" in tag else "WorktableWorkspace"
                key = (val, inferred_type, "")
                if key not in seen:
                    seen.add(key)
                    refs.append(ObjectReference(guid=val, type_id=inferred_type))
    return refs


def _extract_workspace_deltas(root: ET.Element) -> tuple[str, list[str]]:
    base_ws = ""
    placed: list[str] = []
    seen_labware: set[str] = set()
    for el in root.iter():
        tag = local_tag(el.tag).lower()
        if tag in {"baseworkspacename", "baseworkspaceguid"} and el.text and el.text.strip():
            base_ws = el.text.strip().lower()
        elif tag in {"string", "vxworkspacedelta"} and el.text and "LabwareName" in el.text:
            delta_root = _parse_nested_xml(el.text)
            if delta_root is None:
                continue
            for sub in delta_root.iter():
                if local_tag(sub.tag).lower() == "labwarename":
                    for kv in sub.iter():
                        if local_tag(kv.tag).lower() == "value" and kv.text and kv.text.strip():
                            lw = kv.text.strip()
                            if lw not in seen_labware:
                                seen_labware.add(lw)
                                placed.append(lw)
        elif tag == "labwarename":
            for kv in el.iter():
                if local_tag(kv.tag).lower() == "value" and kv.text and kv.text.strip():
                    lw = kv.text.strip()
                    if lw not in seen_labware:
                        seen_labware.add(lw)
                        placed.append(lw)
            if el.text and el.text.strip() and el.text.strip() not in seen_labware:
                lw = el.text.strip()
                seen_labware.add(lw)
                placed.append(lw)
        elif tag in {"labwareinstance", "carrierinstance"}:
            lw = el.attrib.get("Name", el.attrib.get("name", "")).strip()
            if lw and lw not in seen_labware:
                seen_labware.add(lw)
                placed.append(lw)
    return base_ws, placed


def _extract_execution_params(settings_text: str) -> dict[str, str]:
    params: dict[str, str] = {}
    sub = _parse_nested_xml(settings_text)
    if sub is None:
        decoded = unescape_nested_xml(settings_text)
        return {"raw": decoded[:240]} if decoded else params
    for child in sub.iter():
        if child is sub:
            continue
        text = (child.text or "").strip()
        if text and len(list(child)) == 0:
            key = local_tag(child.tag)
            if key not in params:
                params[key] = text
    return params


def _extract_commands_and_worklists(root: ET.Element) -> tuple[list[CommandSummary], list[str]]:
    commands: list[CommandSummary] = []
    worklists: list[str] = []
    seen_gwl: set[str] = set()

    def _record_gwl(text: str) -> None:
        text = html.unescape(text.strip())
        quoted = re.findall(r"""["']([^"'<>]+?\.gwl)["']""", text, re.I)
        if not quoted and re.fullmatch(r'(?:[a-z]:\\|/)[^<>"\r\n]+\.gwl', text, re.I):
            quoted = [text]
        for m in quoted or GWL_PATH_RE.findall(text):
            cleaned = m.strip()
            if cleaned and cleaned not in seen_gwl:
                seen_gwl.add(cleaned)
                worklists.append(cleaned)

    # Restrict command extraction to <Commands> subtree when present so metadata
    # tags like <Payload><Comment>...</Comment> are never mistaken for script steps.
    commands_roots = [el for el in root.iter() if local_tag(el.tag).lower() == "commands"]
    scan_roots = commands_roots if commands_roots else [root]

    line_fallback = 0
    for scan_root in scan_roots:
        for el in scan_root.iter():
            tag = local_tag(el.tag)
            tag_l = tag.lower()
            # Native 3.7 scripts wrap these in ScriptGroup/Object. The
            # version suffix and nested *BaseData are not extra statements.
            worklist_cmd = re.fullmatch(r"(LoadWorklist|ExecuteWorklist)StatementData(?:V\d+)?", tag, re.I)
            if worklist_cmd:
                line_fallback += 1
                params = {}
                for field_name in ("WorklistPath", "UseLegacyGwlFileFormat", "DeleteGwlScripts"):
                    val = _find_first_text(el, (field_name,))
                    if val:
                        params[field_name] = val.strip().strip("\"'")
                if "WorklistPath" in params:
                    _record_gwl(params["WorklistPath"])
                commands.append(CommandSummary(
                    line_number=_to_int(_find_first_text(el, ("LineNumber",))) or line_fallback,
                    command_type=worklist_cmd[1], raw_command=tag,
                    disabled=bool(_to_bool(_find_first_text(el, ("IsDisabledForExecution",)))),
                    parameters=params,
                ))
            elif tag_l == "applicationdrivermacro":
                line_fallback += 1
                raw_name = el.attrib.get("Name", "").strip()
                module = el.attrib.get("ModuleName", "").strip()
                line_no = _to_int(el.attrib.get("LineNumber")) or line_fallback
                disabled = _to_bool(el.attrib.get("IsDisabledForExecution")) or False
                params: dict[str, str] = {}
                for child in el:
                    if local_tag(child.tag).lower() == "executionsettings" and child.text:
                        params = _extract_execution_params(child.text)
                        _record_gwl(unescape_nested_xml(child.text))
                commands.append(
                    CommandSummary(
                        line_number=line_no,
                        command_type=normalize_command_name(raw_name),
                        raw_command=raw_name,
                        module=module,
                        disabled=disabled,
                        parameters=params,
                    )
                )
            elif tag_l in {
                "loadworklist",
                "executeworklist",
                "transferlabware",
                "aspirate",
                "dispense",
                "gettips",
                "droptips",
                "mix",
                "wash",
                "comment",
                "setvariable",
                "command",
                "statement",
            }:
                if tag_l == "comment" and not commands_roots:
                    continue
                if any(local_tag(c.tag).lower() == "applicationdrivermacro" for c in el.iter()):
                    continue
                line_fallback += 1
                raw_name = el.attrib.get("Name", el.attrib.get("Type", tag)).strip()
                module = el.attrib.get("ModuleName", el.attrib.get("Device", "")).strip()
                line_no = _to_int(el.attrib.get("LineNumber")) or line_fallback
                disabled = _to_bool(el.attrib.get("IsDisabledForExecution")) or False
                params = {
                    local_tag(k): v.strip()
                    for k, v in el.attrib.items()
                    if local_tag(k).lower() not in {"name", "type", "modulename", "linenumber", "isdisabledforexecution"}
                    and v.strip()
                }
                for child in el:
                    if len(list(child)) == 0 and child.text and child.text.strip():
                        params[local_tag(child.tag)] = child.text.strip()
                if params or tag_l not in {"command", "statement"}:
                    for v in params.values():
                        _record_gwl(v)
                    commands.append(
                        CommandSummary(
                            line_number=line_no,
                            command_type=normalize_command_name(raw_name),
                            raw_command=raw_name,
                            module=module,
                            disabled=disabled,
                            parameters=params,
                        )
                    )

    for el in root.iter():
        if local_tag(el.tag).lower() in {"worklistpath", "worklistfile", "sourcefile", "filepath", "filename"}:
            if el.text and el.text.strip():
                _record_gwl(el.text.strip())

    # Scan full serialized text for any remaining .gwl path references
    if not worklists:
        _record_gwl(ET.tostring(root, encoding="unicode"))
    return commands, worklists


def _extract_labware_spec(root: ET.Element) -> LabwareSpec:
    return LabwareSpec(
        length_mm=_to_float(_find_first_text(root, ("Length", "DimensionX", "SizeX", "FootprintX"))),
        width_mm=_to_float(_find_first_text(root, ("Width", "DimensionY", "SizeY", "FootprintY"))),
        height_mm=_to_float(_find_first_text(root, ("Height", "DimensionZ", "SizeZ", "TotalHeight"))),
        z_max_mm=_to_float(_find_first_text(root, ("ZMax", "ZBottom", "WellBottom"))),
        z_dispense_mm=_to_float(_find_first_text(root, ("ZDispense", "DispenseHeight"))),
        z_start_mm=_to_float(_find_first_text(root, ("ZStart", "ZTravel"))),
        well_depth_mm=_to_float(_find_first_text(root, ("WellDepth", "Depth"))),
        well_diameter_mm=_to_float(_find_first_text(root, ("WellDiameter", "Diameter"))),
        pitch_x_mm=_to_float(_find_first_text(root, ("PitchX", "WellPitchX", "SpacingX", "DeltaX"))),
        pitch_y_mm=_to_float(_find_first_text(root, ("PitchY", "WellPitchY", "SpacingY", "DeltaY"))),
        rows=_to_int(_find_first_text(root, ("Rows", "NumberOfRows", "YCount", "RowCount"))),
        columns=_to_int(_find_first_text(root, ("Columns", "NumberOfColumns", "XCount", "ColumnCount"))),
        max_volume_ul=_to_float(_find_first_text(root, ("MaxVolume", "WellMaxVolume", "Capacity"))),
    )


def _extract_carrier_spec(root: ET.Element) -> CarrierSpec:
    site_count = _to_int(_find_first_text(root, ("NumberOfSites", "SiteCount")))
    if site_count is None:
        sites = [el for el in root.iter() if local_tag(el.tag).lower() in {"site", "carriersite"}]
        if sites:
            site_count = len(sites)
    return CarrierSpec(
        length_mm=_to_float(_find_first_text(root, ("Length", "DimensionX", "SizeX"))),
        width_mm=_to_float(_find_first_text(root, ("Width", "DimensionY", "SizeY"))),
        height_mm=_to_float(_find_first_text(root, ("Height", "DimensionZ", "SizeZ"))),
        grid_width=_to_int(_find_first_text(root, ("GridWidth", "Grids", "GridSpan"))),
        site_count=site_count,
    )


def _extract_liquid_class_spec(root: ET.Element) -> LiquidClassSpec:
    spec = LiquidClassSpec(
        aspirate_speed_ul_s=_to_float(_find_first_text(root, ("AspirationSpeed", "AspirateSpeed"))),
        dispense_speed_ul_s=_to_float(_find_first_text(root, ("DispenseSpeed", "DispensingSpeed"))),
        aspirate_acceleration=_to_float(_find_first_text(root, ("AspirationAcceleration", "AspirateAcceleration"))),
        aspirate_deceleration=_to_float(_find_first_text(root, ("AspirationDeceleration", "AspirateDeceleration"))),
        dispense_acceleration=_to_float(_find_first_text(root, ("DispenseAcceleration", "DispensingAcceleration"))),
        dispense_deceleration=_to_float(_find_first_text(root, ("DispenseDeceleration", "DispensingDeceleration"))),
        z_offset_mm=_to_float(_find_first_text(root, ("ZOffset", "DispenseZOffset", "AspirateZOffset"))),
        submerge_depth_mm=_to_float(_find_first_text(root, ("SubmergeDepth", "Submerge", "ImmersionDepth"))),
        clld_enabled=_to_bool(
            _find_first_text(
                root,
                ("UseCLLD", "CLLD", "ConductiveLLD", "LiquidLevelDetection", "DetectLiquid", "CLLDEnabled"),
            )
        ),
        liquid_tracking_enabled=_to_bool(
            _find_first_text(root, ("LiquidTracking", "UseLiquidTracking", "TrackLiquid"))
        ),
    )

    for el in root.iter():
        tag_l = local_tag(el.tag).lower()
        if tag_l in {"aspiration", "aspirate", "aspirationparameters"}:
            if spec.aspirate_speed_ul_s is None:
                spec.aspirate_speed_ul_s = _to_float(_find_first_text(el, ("Speed", "FlowRate")))
            if spec.aspirate_acceleration is None:
                spec.aspirate_acceleration = _to_float(_find_first_text(el, ("Acceleration", "Accel")))
            if spec.aspirate_deceleration is None:
                spec.aspirate_deceleration = _to_float(_find_first_text(el, ("Deceleration", "Decel")))
            if spec.submerge_depth_mm is None:
                spec.submerge_depth_mm = _to_float(_find_first_text(el, ("SubmergeDepth", "Submerge")))
            if spec.z_offset_mm is None:
                spec.z_offset_mm = _to_float(_find_first_text(el, ("ZOffset", "OffsetZ")))
            if spec.clld_enabled is None:
                spec.clld_enabled = _to_bool(
                    _find_first_text(el, ("UseCLLD", "CLLD", "ConductiveLLD", "DetectLiquid", "Enabled"))
                )
        elif tag_l in {"dispense", "dispensing", "dispenseparameters"}:
            if spec.dispense_speed_ul_s is None:
                spec.dispense_speed_ul_s = _to_float(_find_first_text(el, ("Speed", "FlowRate")))
            if spec.dispense_acceleration is None:
                spec.dispense_acceleration = _to_float(_find_first_text(el, ("Acceleration", "Accel")))
            if spec.dispense_deceleration is None:
                spec.dispense_deceleration = _to_float(_find_first_text(el, ("Deceleration", "Decel")))
            if spec.z_offset_mm is None:
                spec.z_offset_mm = _to_float(_find_first_text(el, ("ZOffset", "OffsetZ")))
        elif tag_l == "subclass":
            sub_info: dict[str, Any] = {}
            for k in ("Name", "VolumeRange", "MinVolume", "MaxVolume", "TipType"):
                val = el.attrib.get(k) or _find_first_text(el, (k,))
                if val:
                    sub_info[k.lower()] = val
            if sub_info:
                spec.subclasses.append(sub_info)

    # Generic fallback for single Acceleration/Deceleration tags if scoped tags were absent
    generic_acc = _to_float(_find_first_text(root, ("Acceleration",)))
    generic_dec = _to_float(_find_first_text(root, ("Deceleration",)))
    if spec.aspirate_acceleration is None and generic_acc is not None:
        spec.aspirate_acceleration = generic_acc
    if spec.aspirate_deceleration is None and generic_dec is not None:
        spec.aspirate_deceleration = generic_dec
    return spec


def parse_gwl(text: str, source_path: str) -> ZeiaObject:
    """Index worklist record types and labels, without evaluating expressions."""
    name = Path(source_path.replace("\\", "/").split("::")[-1]).name
    obj = ZeiaObject("worklist", name, "", source_path, worklist_paths=[name])
    codes = {"C": "Comment", "A": "Aspirate", "D": "Dispense", "B": "Break"}
    for number, line in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        if not line.strip():
            continue
        fields = next(csv.reader([line], delimiter=";"))
        code = fields[0].strip().upper()
        if not re.fullmatch(r"[A-Z]\d*", code):
            continue
        params = {}
        if code in {"A", "D"} and len(fields) >= 9:
            # Legacy GWL names the liquid class immediately after the volume.
            # Some exports include an extra field before the class.
            params = {"Labware": fields[1].strip(), "LiquidClass": (fields[8] or fields[7]).strip()}
        command = "Wash" if code.startswith("W") else codes.get(code, code)
        obj.commands.append(CommandSummary(number, command, code, "GWL", parameters=params))
    return obj


def parse_vxdata_xml(xml_text: str, source_path: str, object_type: str | None = None) -> ZeiaObject:
    """Parse a single FluentControl VxData XML artifact into a ZeiaObject."""
    inferred_type = object_type or detect_object_type(source_path) or "unknown"
    if inferred_type == "worklist":
        return parse_gwl(xml_text, source_path)
    root = ET.fromstring(xml_text)
    name = _find_first_text(root, ("ObjectName",)) or Path(source_path).stem
    comment = _find_first_text(root, ("Comment",)) or ""
    tags_raw = _find_first_text(root, ("Tags",)) or ""
    tags = [t.strip() for t in re.split(r"[,;]", tags_raw) if t.strip()]
    guid = _extract_guid(root, source_path)
    references = _extract_references(root)
    base_ws, placed_labware = _extract_workspace_deltas(root)
    commands, worklists = ([], [])
    if inferred_type in {"script", "method", "unknown"}:
        commands, worklists = _extract_commands_and_worklists(root)

    obj = ZeiaObject(
        object_type=inferred_type,
        name=name,
        guid=guid,
        source_path=source_path,
        comment=comment,
        tags=tags,
        references=references,
        base_workspace_guid=base_ws,
        placed_labware=placed_labware,
        worklist_paths=worklists,
        commands=commands,
    )
    if inferred_type == "labware":
        obj.labware_spec = _extract_labware_spec(root)
    elif inferred_type == "carrier":
        obj.carrier_spec = _extract_carrier_spec(root)
    elif inferred_type == "liquid_class":
        obj.liquid_class_spec = _extract_liquid_class_spec(root)
    return obj


def _build_method_chains(objects: list[ZeiaObject]) -> list[MethodChain]:
    by_guid: dict[str, ZeiaObject] = {o.guid.lower(): o for o in objects if o.guid}
    by_type_name: dict[tuple[str, str], ZeiaObject] = {
        (o.object_type, o.name.lower()): o for o in objects
    }

    chains: list[MethodChain] = []
    for method in objects:
        if method.object_type != "method":
            continue
        linked_scripts: list[ZeiaObject] = []
        script_entries: list[dict[str, str]] = []
        seen_scripts: set[str] = set()

        for ref in method.references:
            if "script" in ref.type_id.lower() or (ref.guid and ref.guid in by_guid and by_guid[ref.guid].object_type == "script"):
                target = by_guid.get(ref.guid) if ref.guid else by_type_name.get(("script", ref.object_name.lower()))
                if target and target.object_type != "script":
                    target = None
                key = (target.guid if target else ref.guid) or (target.name if target else ref.object_name)
                if key and key not in seen_scripts:
                    seen_scripts.add(key)
                    if target:
                        linked_scripts.append(target)
                        script_entries.append({"name": target.name, "guid": target.guid})
                    else:
                        script_entries.append({"name": ref.object_name, "guid": ref.guid})

        workspaces: list[dict[str, str]] = []
        seen_ws: set[str] = set()

        def _add_ws_ref(ws_guid: str, ws_name: str = "") -> None:
            target = by_guid.get(ws_guid.lower()) if ws_guid else None
            if not ws_guid and ws_name:
                target = by_type_name.get(("workspace", ws_name.lower()))
            resolved_guid = target.guid if target else ws_guid.lower()
            resolved_name = target.name if target else ws_name
            key = resolved_guid or resolved_name
            if key in seen_ws and resolved_name:
                for previous in workspaces:
                    if previous["guid"] == resolved_guid and not previous["name"]:
                        previous["name"] = resolved_name
            if key and key not in seen_ws:
                seen_ws.add(key)
                workspaces.append({"name": resolved_name, "guid": resolved_guid})

        for obj_src in [method, *linked_scripts]:
            if obj_src.base_workspace_guid:
                _add_ws_ref(obj_src.base_workspace_guid)
            for ref in obj_src.references:
                if "workspace" in ref.type_id.lower() or "worktable" in ref.type_id.lower() and ref.type_id.lower() != "worktablecomponent":
                    _add_ws_ref(ref.guid, ref.object_name)
                elif ref.guid and ref.guid in by_guid and by_guid[ref.guid].object_type == "workspace":
                    _add_ws_ref(ref.guid, ref.object_name)

        worklists: list[str] = []
        seen_wl: set[str] = set()
        for obj_src in [method, *linked_scripts]:
            for wl in obj_src.worklist_paths:
                if wl not in seen_wl:
                    seen_wl.add(wl)
                    worklists.append(wl)

        chains.append(
            MethodChain(
                method_name=method.name,
                method_guid=method.guid,
                scripts=script_entries,
                workspaces=workspaces,
                worklist_paths=worklists,
            )
        )
    return chains


def parse_zeia(path: str | Path) -> ZeiaPackage:
    """Parse a FluentControl ``.zeia`` ZIP archive, extracted directory, or single VxData file."""
    target = Path(path)
    if not target.exists():
        raise FileNotFoundError(f"ZEIA path not found: {target}")

    objects: list[ZeiaObject] = []
    parse_errors: list[str] = []
    is_archive = target.is_file() and zipfile.is_zipfile(target)

    if is_archive:
        with zipfile.ZipFile(target, "r") as zf:
            for member in sorted(zf.namelist()):
                if member.endswith("/"):
                    continue
                obj_type = detect_object_type(member)
                if not obj_type:
                    continue
                try:
                    xml_text = decode_xml_bytes(zf.read(member))
                    objects.append(parse_vxdata_xml(xml_text, f"{target.name}::{member}", obj_type))
                except Exception as exc:  # noqa: BLE001
                    parse_errors.append(f"{member}: {exc}")
    elif target.is_dir():
        for file_path in sorted(target.rglob("*")):
            if not file_path.is_file():
                continue
            obj_type = detect_object_type(file_path.name)
            if not obj_type:
                continue
            try:
                xml_text = decode_xml_bytes(file_path.read_bytes())
                rel = str(file_path.relative_to(target))
                objects.append(parse_vxdata_xml(xml_text, rel, obj_type))
            except Exception as exc:  # noqa: BLE001
                parse_errors.append(f"{file_path}: {exc}")
    else:
        obj_type = detect_object_type(target.name)
        if not obj_type:
            raise ValueError(f"Unsupported FluentControl artifact: {target}")
        xml_text = decode_xml_bytes(target.read_bytes())
        objects.append(parse_vxdata_xml(xml_text, target.name, obj_type))

    counts: dict[str, int] = {}
    for obj in objects:
        counts[obj.object_type] = counts.get(obj.object_type, 0) + 1

    return ZeiaPackage(
        source=str(target),
        is_archive=is_archive,
        counts=counts,
        objects=objects,
        method_chains=_build_method_chains(objects),
        parse_errors=parse_errors,
    )


def format_summary(pkg: ZeiaPackage) -> str:
    """Format a concise human-readable summary of a parsed ZEIA package."""
    lines = [
        f"Source: {pkg.source} ({'ZIP archive' if pkg.is_archive else 'Directory/File'})",
        "Objects: " + (", ".join(f"{k}={v}" for k, v in sorted(pkg.counts.items())) or "none"),
    ]
    if pkg.method_chains:
        lines.append("Method chains:")
        for mc in pkg.method_chains:
            scripts = ", ".join(s["name"] or s["guid"] for s in mc.scripts) or "-"
            ws = ", ".join(w["name"] or w["guid"] for w in mc.workspaces) or "-"
            wls = ", ".join(mc.worklist_paths) or "-"
            lines.append(f"  - {mc.method_name} -> Script[{scripts}] -> Workspace[{ws}] -> Worklist[{wls}]")
    else:
        scripts = [o for o in pkg.objects if o.object_type == "script"]
        if scripts:
            lines.append("Scripts:")
            for s in scripts:
                ws_refs = [r.object_name or r.guid for r in s.references if "workspace" in r.type_id.lower()]
                ws_str = ", ".join(ws_refs) or s.base_workspace_guid or "-"
                lines.append(f"  - {s.name} (commands={len(s.commands)}, workspace={ws_str}, worklists={len(s.worklist_paths)})")
    for obj in pkg.objects:
        if obj.object_type == "labware" and obj.labware_spec:
            lw = obj.labware_spec
            lines.append(
                f"Labware {obj.name}: {lw.length_mm}x{lw.width_mm}x{lw.height_mm} mm, "
                f"grid={lw.rows}x{lw.columns}, pitch=({lw.pitch_x_mm},{lw.pitch_y_mm}) mm"
            )
        elif obj.object_type == "liquid_class" and obj.liquid_class_spec:
            lc = obj.liquid_class_spec
            lines.append(
                f"LiquidClass {obj.name}: asp={lc.aspirate_speed_ul_s} uL/s, "
                f"disp={lc.dispense_speed_ul_s} uL/s, acc={lc.aspirate_acceleration}, "
                f"z_offset={lc.z_offset_mm} mm, cLLD={lc.clld_enabled}"
            )
    if pkg.parse_errors:
        lines.append(f"Parse errors: {len(pkg.parse_errors)}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Parse Tecan FluentControl .zeia packages or directories.")
    parser.add_argument("path", help="Path to a .zeia archive, extracted directory, or VxData XML file.")
    parser.add_argument("--summary", action="store_true", help="Print a concise human-readable summary.")
    parser.add_argument("--json", action="store_true", help="Print full structured JSON output.")
    args = parser.parse_args(argv)

    pkg = parse_zeia(args.path)
    if args.summary and not args.json:
        print(format_summary(pkg))
    else:
        print(json.dumps(pkg.to_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
