"""Privacy checks for public bundles. Keep source files and parser output local."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from ..real_sync.parse_synpan_run import parse_infinite200_xml

EVIDENCE_LEVELS = {
    "L1": "Recorded event, local worklist, UI readback or reader result",
    "L2": "Derived count or timing within a recorded window",
    "L3": "Interpolated motion",
}

FLUENT_ALIAS = "FLUENT-780-D28"
READER_ALIAS = "READER-200PRO-D28"
USB_ALIAS = "<USB_SERIAL_REDACTED>"
_DEVICE_ALIAS = (r"(?:FLUENT-780-D28|READER-200PRO-D28|D28-EQUIPMENT-[0-9]{2}|CAMERA-(?:FLUENT|ARM-RAIL)-D28"
                 r"|<DEVICE_REDACTED>|<USB_SERIAL_REDACTED>)")
_SERIAL_FIELD = re.compile(
    rf'(?i)"(?:(?:instrument|reader|equipment|camera)[_ -]?serial(?:[_ -]?number)?|serial(?:[_ -]?(?:number|no))?|usb[_ -]?serial|'
    rf'device[_ -]?(?:id|serial(?:[_ -]?number)?)|equipment[_ -]?id|machine[_ -]?(?:id|number)|camera(?:[_ -]?id)?|sn)"\s*:\s*'
    rf'(?!\s*(?:"{_DEVICE_ALIAS}"|null))(?:"[^"]*"|\d+)'
)
_USB = re.compile(r"(?i)\bUSB\s*:\s*(?:[\w.-]+\s*,\s*){0,3}[a-z0-9._-]+")
_MAC = re.compile(r"(?i)(?<![a-z0-9])(?:(?:[a-f\d]{2}[:-]){5}[a-f\d]{2}|(?=\d*[a-f])[a-f\d]{12})(?![a-z0-9])")
_FLUENT_LABEL = re.compile(r"(?i)\bFluent[ \t]+(?!1080(?!\d))\d{4,}(?!\d)")
_SERIAL_TEXT = re.compile(
    r"(?i)(?<![a-z0-9])(?:S/?N[_:#= -]+|(?:USB[ _-]+|instrument[ _-]+|device[ _-]+)?"
    r"serial(?:[ _-]?(?:number|no\.?))?\s*[:=#-]\s*|(?:设备编号|设备号|机号|序列号)\s*[:：#]?\s*)"
    r"[a-z0-9][a-z0-9._-]{2,}|(?<!\d)\d{4,}\s*(?:号机|机号|机\b)|"
    r"\breader\s+\d{4,}\b|"
    r"(?<![a-z0-9])(?:fluent|reader|device|machine|equipment)\s*[_:#-]\s*\d{4,}(?!\d)|"
    r"\b(?:serial[ _-]?(?:number|no\.?)|USB[ _-]?serial)\s+[a-z0-9._-]{3,}"
)
# Exclude numeric timestamps, frame-rate fractions and hex digest substrings.
_LONG_ID = re.compile(r"(?<![a-zA-Z0-9.])\d{9,}(?![a-zA-Z0-9]|\.\d|/\d)")

# One set of patterns for detection and redaction. Never echo a match.
FORBIDDEN_LEAK_PATTERNS = (
    ("device_serial_field", _SERIAL_FIELD),
    ("usb_serial", _USB),
    ("hardware_address", _MAC),
    ("fluent_unit_label", _FLUENT_LABEL),
    ("device_serial", _SERIAL_TEXT),
    ("numeric_device_id", _LONG_ID),
    ("archive_identifier", re.compile(r"(?i)(?<![0-9a-f])[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?![0-9a-f])")),
    ("network", re.compile(r"\b(?:10[.]\d{1,3}|192[.]168|172[.](?:1[6-9]|2\d|3[01]))(?:[.]\d{1,3}){2}\b")),
    ("path", re.compile(r"""(?i)(?:[a-z]:[\\/]+|[\\/](?:users|home|volumes|private|root|\.ssh)[\\/]|\\\\[^\\\s]+\\)[^\s"'<>]*""")),
    ("machine", re.compile(r"(?i)\b(?:desktop|laptop|workstation|sim-pc|d\d{2}(?!-(?:equipment|plate)\b))-[a-z0-9][a-z0-9-]*\b")),
    ("local_endpoint", re.compile(r"\b127[.]0[.]0[.]1:\d{2,5}\b")),
    ("identity", re.compile(r"(?i)\b(?:host(?:name)?|user(?:name)?|operator|login|account)\s*[:=]\s*\S+")),
    ("email", re.compile(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}")),
    ("credential", re.compile(
        r"(?i)\b(?:password|passwd|pwd|secret|passphrase|(?:api|private)[_-]?key|(?:access[_-]?)?token)"
        r"\s*[:=]\s*\S+|\bbearer\s+\S+|BEGIN [\w ]*PRIVATE KEY|(?:gh[pousr]_|sk-)[\w-]{16,}"
    )),
)

PRIVATE_FIELD = re.compile(
    r"(?i)(?:^|[_-])(?:user(?:name|_?id)?|operator|login|host(?:name)?|machine|ip|serial|"
    r"credential|password|passwd|pwd|secret|passphrase|token|(?:api|ssh|private)[_-]?key|todesk)(?:$|[_-])"
    r"|(?:create|update|adscription)?userId$|^(?:order|task|workcell|occupationtask|material|position|skippedstep)[_-]?id$"
    r"|^(?:interactive_user|username_ui|artifact_sha256|session_bridge|active_sim_config|template_file|"
    r"(?:remote_)?worklist_path|raw_snapshots|raw_log_sha256|workspace_guid|migrated_xml_sha256|remote_reachability)$"
    r"|^(?:raw_)?(?:zeia|config|x3d)$"
)


def redact_fluent_unit_labels(text: str) -> str:
    """Replace only instrument display labels, leaving JavaScript syntax and numeric data intact."""
    return _FLUENT_LABEL.sub(FLUENT_ALIAS, text)


def sanitize_text(text: str) -> str:
    text = redact_fluent_unit_labels(_USB.sub(USB_ALIAS, text))
    for label, pattern in FORBIDDEN_LEAK_PATTERNS:
        if pattern is not _SERIAL_FIELD:
            text = pattern.sub(f"<{label.upper()}>", text)
    return text


def sanitize_obj(obj: Any) -> Any:
    """Replace typed serials before inspecting free text. Never retain a mapping."""
    if isinstance(obj, str):
        return sanitize_text(obj)
    if isinstance(obj, (tuple, list)):
        return [sanitize_obj(item) for item in obj]
    if not isinstance(obj, dict):
        return obj
    clean = {}
    for key, value in obj.items():
        name = re.sub(r"[ _-]", "", str(key)).lower()
        if name in ("instrumentserial", "instrumentserialnumber"):
            value = FLUENT_ALIAS
        elif name in ("serialnumber", "serialno", "readerserial", "readerserialnumber"):
            value = READER_ALIAS
        elif name == "usbserial":
            value = USB_ALIAS
        elif (name in {"deviceid", "equipmentid", "machineid", "machinenumber", "sn", "camera", "cameraid"}
              or re.fullmatch(r"(?:device|camera|equipment|usb)serial(?:number|no)?", name)):
            value = "<DEVICE_REDACTED>"
        elif PRIVATE_FIELD.search(str(key)):
            continue
        else:
            value = sanitize_obj(value)
        clean[sanitize_text(str(key))] = value
    return clean


def assert_no_private_leaks(text: str, source_label: str = "") -> list[str]:
    return [f"{source_label}:{name}" for name, pat in FORBIDDEN_LEAK_PATTERNS if pat.search(text)]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_tecan_xml(xml_path: Path) -> dict:
    """Extract measured and over-range wells without identifiers or source paths."""
    result = parse_infinite200_xml(xml_path)
    return {key: result[key] for key in (
        "sha256", "mode", "wavelength_nm", "total_wells", "measured_count",
        "over_count", "over_wells", "stats", "wells",
    )}
