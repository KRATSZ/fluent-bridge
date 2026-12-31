"""Rejoin a single LoggingServer rotation without importing prior runs."""

from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import re
from typing import Any
from xml.etree import ElementTree as ET
from zipfile import ZipFile


def archive_name(ulf_name: str) -> str:
    if not re.fullmatch(r"LogFile \d{4}-\d{2}-\d{2} \d{2}\.\d{2}\.\d{2}\.\d{3}\.ulf", ulf_name, re.ASCII):
        raise ValueError("Unexpected LoggingServer filename.")
    return ulf_name[:-3] + "zlf"


def join_ulf_rotation(ulf_name: str, zlf: bytes, last_before: int, active: bytes) -> tuple[bytes, dict[str, Any]]:
    """Use the native MsgID cursor. The OEM rewrites indentation when archiving.

    Only the records after the cursor enter the new XML document. Do not
    extract the ZIP to disk, or infer an offset from the reformatted bytes.
    """
    name = archive_name(ulf_name)
    if last_before < 0 or len(zlf) > 32 * 1024**2:
        raise ValueError("Invalid ULF cursor or oversized archive.")
    with ZipFile(BytesIO(zlf)) as archive:
        files = archive.infolist()
        if len(files) != 1 or files[0].filename != ulf_name or files[0].file_size > 64 * 1024**2:
            raise ValueError("Unexpected LoggingServer archive contents.")
        source = archive.read(files[0])
    first = last_before + 1
    start = re.search(rb'<Log\b[^>]*\bMsgID="' + str(first).encode() + rb'"', source)
    stop = source.rfind(b"</xmllog>")
    cut = re.search(rb"<Log\b", active)
    if (not start or stop <= start.start() or not cut or
            b"<!DOCTYPE" in source or b"<!DOCTYPE" in active):
        raise ValueError("Missing complete ULF rotation boundaries.")
    prefix = source[start.start():stop]
    tail = active[cut.start():].removesuffix(b"</xmllog>")
    combined = b"<xmllog>\r\n" + prefix + tail + b"</xmllog>\r\n"
    nodes = ET.fromstring(combined)
    for number, node in enumerate(nodes, first):
        if node.tag != "Log" or node.get("MsgID") != str(number) or not node.get("TimeStamp"):
            raise ValueError("Missing, duplicated or unordered ULF records.")
    count = len(re.findall(rb"<Log\b", prefix))
    if not (0 < count < len(nodes)):
        raise ValueError("Empty ULF rotation segment.")
    return combined, {
        "archive": name, "archive_sha256": sha256(zlf).hexdigest(),
        "archive_member_sha256": sha256(source).hexdigest(),
        "archive_start_byte": start.start(), "archive_end_byte_exclusive": stop,
        "archive_delta_sha256": sha256(prefix).hexdigest(),
        "active_delta_sha256": sha256(active).hexdigest(), "active_delta_bytes": len(active),
        "archive_msg_ids": [first, first + count - 1], "active_msg_ids": [first + count, first + len(nodes) - 1],
        "first_timestamp": nodes[0].get("TimeStamp"), "last_timestamp": nodes[-1].get("TimeStamp"),
        "records": len(nodes), "contiguous": True, "combined_sha256": sha256(combined).hexdigest(),
    }
