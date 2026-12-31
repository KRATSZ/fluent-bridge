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

# One set of patterns for detection and redaction. Never echo a match.
FORBIDDEN_LEAK_PATTERNS = (
    ("network", re.compile(r"\b(?:10[.]\d{1,3}|192[.]168|172[.](?:1[6-9]|2\d|3[01]))(?:[.]\d{1,3}){2}\b")),
    ("path", re.compile(r"""(?i)(?:[a-z]:[\\/]+|[\\/](?:users|home|volumes|private|root|\.ssh)[\\/]|\\\\[^\\\s]+\\)[^\s"'<>]*""")),
    ("machine", re.compile(r"(?i)\b(?:desktop|laptop|workstation|dell|sim-pc|d\d{2})-[a-z][a-z0-9-]*\b")),
    ("remote_id", re.compile(r"(?<![\d.])\d{9}(?!\d)")),
    ("identity", re.compile(r"(?i)\b(?:host(?:name)?|user(?:name)?|operator|login|account)\s*[:=]\s*\S+")),
    ("email", re.compile(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}")),
    ("credential", re.compile(
        r"(?i)\b(?:password|passwd|pwd|secret|passphrase|(?:api|private)[_-]?key|(?:access[_-]?)?token)"
        r"\s*[:=]\s*\S+|\bbearer\s+\S+|BEGIN [\w ]*PRIVATE KEY|(?:gh[pousr]_|sk-)[\w-]{16,}"
    )),
)

PRIVATE_FIELD = re.compile(
    r"(?i)(?:^|[_-])(?:user(?:name|_?id)?|operator|login|host(?:name)?|machine|ip|serial(?:_number)?|"
    r"credential|password|passwd|pwd|secret|passphrase|token|(?:api|ssh|private)[_-]?key|todesk)(?:$|[_-])"
    r"|userId$|^(?:raw_)?(?:zeia|config|x3d)$"
)


def sanitize_text(text: str) -> str:
    for label, pattern in FORBIDDEN_LEAK_PATTERNS:
        text = pattern.sub(f"<{label.upper()}>", text)
    return text


def sanitize_obj(obj: Any) -> Any:
    if isinstance(obj, str):
        return sanitize_text(obj)
    if isinstance(obj, (tuple, list)):
        return [sanitize_obj(item) for item in obj]
    if isinstance(obj, dict):
        return {sanitize_text(str(k)): sanitize_obj(v) for k, v in obj.items()
                if not PRIVATE_FIELD.search(str(k))}
    return obj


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
