"""Shared release boundary for the builder, web server and read-only bridge."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..evidence.common import assert_no_private_leaks, sanitize_obj

SAMPLE_DATA_DIR = Path(__file__).resolve().parent / "sample_data"
RUN_IDS = ("m2_water_real_run", "m3_r1_ink_real_run", "island_real_run")
SAMPLES = ("deck_780_key_stations.json", "live_state.json", "oem_validation.json",
           *(f"real_sync/{name}.json" for name in RUN_IDS))
_RAW = re.compile(r"(?i)<\?xml|<(?:X3D|Scene|Configuration)\b|\.(?:x3d|config|zeia|xmth|xscr|xwsp|dll|ulf|blend|glb|mp4)\b")


def compact(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def checked_payload(payload: Any, label: str) -> Any:
    text = compact(payload)
    if _RAW.search(text) or assert_no_private_leaks(text, label) or sanitize_obj(payload) != payload:
        raise ValueError(f"Private data blocked in {label}")
    return payload


def read_public(path: Path) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
        raise ValueError("Unavailable public sample")
    obj = checked_payload(json.loads(path.read_text(encoding="utf-8")), path.name)
    if not isinstance(obj, dict):
        raise ValueError("Expected a JSON object")
    return obj


def write_public_json(files: dict[Path, Any]) -> None:
    """Validate the complete batch before publishing any part of it."""
    checked = {p: compact(checked_payload(obj, p.name)) + "\n" for p, obj in files.items()}
    for path, text in checked.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_file() or path.read_bytes() != text.encode():
            path.write_bytes(text.encode())


def public_live_state(payload: dict) -> dict:
    """Project a trusted local export onto a small set of typed telemetry fields."""
    from datetime import datetime, timezone

    if (not isinstance(payload, dict) or payload.get("readonly_guaranteed") is not True
            or payload.get("connected") is not True or payload.get("source_mode") != "live_readonly"):
        raise ValueError("Not an explicit read-only live observation")
    stamp = datetime.fromisoformat(str(payload.get("captured_at", "")).replace("Z", "+00:00"))
    if stamp.tzinfo is None or not 0 <= (datetime.now(timezone.utc) - stamp).total_seconds() <= 30:
        raise ValueError("Stale or future observation")
    state = {"schema": "D28.RealSync.LiveState.v1", "captured_at": stamp.isoformat(),
             "readonly_guaranteed": True, "connected": True, "source_mode": "live_readonly"}
    mode = payload.get("fluent_mode")
    if mode not in ("Real", "Simulated", "Simulation", "Offline", "Unknown"):
        raise ValueError("Unrecognized instrument mode")
    state["fluent_mode"] = mode
    for field in ("systemsw_running", "fluent_initialized"):
        val = payload.get(field)
        state[field] = val if type(val) is bool else None
    for field, maximum in (("tip_27_4_remaining", 96), ("synpan_running_tasks", 9999)):
        val = payload.get(field)
        state[field] = val if type(val) is int and 0 <= val <= maximum else None
    positions = payload.get("plate_positions")
    if isinstance(positions, dict):
        state["plate_positions"] = {
            key: {"occupied": item["occupied"]} for key, item in positions.items()
            if key in ("33/4", "3-1", "4-1", "turntable", "reader_200pro")
            and isinstance(item, dict) and type(item.get("occupied")) is bool
        }
    return checked_payload(state, "live state")
