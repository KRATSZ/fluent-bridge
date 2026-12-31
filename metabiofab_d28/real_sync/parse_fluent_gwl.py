"""Tecan FluentControl native .gwl Worklist, worklist-spec.json, AuditTrail CSV, and TraceLog parser.

Supports:
  - Native FluentControl .gwl commands: A; (Aspirate), D; (Dispense), W; (Wash/Replace DiTi),
    B; (Break/Stage barrier), C; (Comment), F; (Flush).
  - Column-major 1..96 well index <-> A1..H12 mapping (A1=1, B1=2, ..., H1=8, A2=9, ..., D6=44, H12=96).
  - Station coordinate mapping for 33/4 (96-well microplate), 33/5 (12-channel trough), and 27/4 (1000 uL DiTi box)
    using `deck_780.json` and optional `build_island_serial_manifest.json`.
  - Exact 27/4 DiTi consumption tracking (e.g. M2 88->80, M3-R1 80->39), per-well liquid volume (uL) accounting,
    and liquid class Z-height metadata (aspirate 14.2 mm, dispense 19.4 mm for no-cLLD Water Free Single_4).
  - Semicolon-delimited FluentControl AuditTrail_*.csv parsing with millisecond timestamps and run pairing.
  - Optional fine-grained TraceLog alignment (L2_TRACE_LOG) with deterministic fallback scheduling inside
    measured AuditTrail windows (L2_WORKLIST_SCHEDULED).
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

TZ_SHANGHAI = timezone(timedelta(hours=8))

EVIDENCE_L1_AUDIT_TRAIL = "L1_AUDIT_TRAIL"
EVIDENCE_L1_GWL_LOCAL = "L1_GWL_LOCAL"
EVIDENCE_L1_FLUENT_UI_READBACK = "L1_FLUENT_UI_READBACK"
EVIDENCE_L1_SYNPAN_EVENT = "L1_SYNPAN_EVENT"
EVIDENCE_L1_RAW_XML = "L1_RAW_XML"
EVIDENCE_L2_TRACE_LOG = "L2_TRACE_LOG"
EVIDENCE_L2_WORKLIST_SCHEDULED = "L2_WORKLIST_SCHEDULED"
EVIDENCE_L2_DERIVED_FROM_L1_PRE_MINUS_GWL = "L2_DERIVED_FROM_L1_PRE_MINUS_GWL"
EVIDENCE_L3_KINEMATIC_INTERP = "L3_KINEMATIC_INTERP"

EVIDENCE_TAXONOMY: dict[str, dict[str, str]] = {
    EVIDENCE_L1_AUDIT_TRAIL: {
        "code": EVIDENCE_L1_AUDIT_TRAIL,
        "tier": "L1",
        "label_zh": "FluentControl 审计日志实测",
        "label_en": "FluentControl AuditTrail Measured",
    },
    EVIDENCE_L1_GWL_LOCAL: {
        "code": EVIDENCE_L1_GWL_LOCAL,
        "tier": "L1",
        "label_zh": "本地真机下发 GWL 源文件",
        "label_en": "Local Real-Run GWL Source File",
    },
    EVIDENCE_L1_FLUENT_UI_READBACK: {
        "code": EVIDENCE_L1_FLUENT_UI_READBACK,
        "tier": "L1",
        "label_zh": "FluentControl UI 实测回读",
        "label_en": "FluentControl UI Readback Measured",
    },
    EVIDENCE_L1_SYNPAN_EVENT: {
        "code": EVIDENCE_L1_SYNPAN_EVENT,
        "tier": "L1",
        "label_zh": "星磐调度实时事件流",
        "label_en": "Synpan Orchestrator Event Stream",
    },
    EVIDENCE_L1_RAW_XML: {
        "code": EVIDENCE_L1_RAW_XML,
        "tier": "L1",
        "label_zh": "酶标仪原始 XML 落盘",
        "label_en": "Infinite 200 PRO Raw XML",
    },
    EVIDENCE_L2_TRACE_LOG: {
        "code": EVIDENCE_L2_TRACE_LOG,
        "tier": "L2",
        "label_zh": "FluentControl 细粒度 TraceLog 对齐",
        "label_en": "FluentControl TraceLog Aligned",
    },
    EVIDENCE_L2_WORKLIST_SCHEDULED: {
        "code": EVIDENCE_L2_WORKLIST_SCHEDULED,
        "tier": "L2",
        "label_zh": "AuditTrail 实测窗口内 GWL 步序排程",
        "label_en": "GWL Steps Scheduled in AuditTrail Window",
    },
    EVIDENCE_L2_DERIVED_FROM_L1_PRE_MINUS_GWL: {
        "code": EVIDENCE_L2_DERIVED_FROM_L1_PRE_MINUS_GWL,
        "tier": "L2",
        "label_zh": "由运行前 L1 UI 回读减去 GWL 消耗推导",
        "label_en": "Derived from L1 Pre-Run UI Readback Minus Executed GWL",
    },
    EVIDENCE_L3_KINEMATIC_INTERP: {
        "code": EVIDENCE_L3_KINEMATIC_INTERP,
        "tier": "L3",
        "label_zh": "基于 实测比例的运动学插值",
        "label_en": "Kinematic Interpolation from Timing Model",
    },
}

WELL_ROWS = "ABCDEFGH"
SBS_PITCH_M = 0.009  # 9.0 mm standard 96-well SBS pitch

DEFAULT_LIQUID_CLASS_PROFILE: dict[str, Any] = {
    "name": "Water Free Single_4",
    "clld_enabled": False,
    "aspirate_z_mm": 14.2,
    "dispense_z_mm": 19.4,
    "trough_bottom_clearance_mm": 2.0,
    "tip_nominal_ul": 1000,
    "tip_type": "TOOLTYPE:LiHa.TecanDiTi/TOOLNAME:FCA, 1000ul SBS",
    "waste_chute": "MCA Thru Deck Waste Chute_1",
}

_HEX64_RE = re.compile(r"^[0-9A-Fa-f]{64}$")
_LOAD_WL_RE = re.compile(
    r"Source file:\s*(?P<src>[^,]+?),\s*Target file:\s*(?P<tgt>.+?)\s*$",
    re.IGNORECASE,
)
_TRACE_TS_RE = re.compile(
    r"(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?)"
)
_UI_TIPS_RE = re.compile(r"\((\d+)\s+tips\)", re.IGNORECASE)


def parse_fluent_ui_tip_readback(
    ui_json_path: Path,
    *,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Parse 27/4 remaining tip count dynamically from a FluentControl TouchTools UI snapshot JSON.

    Matches `r"\\((\\d+)\\s+tips\\)"` inside `dialogs[].body_text` (e.g. `1 in use on worktable (88 tips)`).
    """
    raw_bytes = ui_json_path.read_bytes()
    payload = json.loads(raw_bytes.decode("utf-8-sig"))
    sha256_hex = hashlib.sha256(raw_bytes).hexdigest()

    rel_path = ui_json_path.name
    if repo_root is not None:
        try:
            rel_path = str(ui_json_path.resolve().relative_to(repo_root.resolve()))
        except ValueError:
            rel_path = ui_json_path.name

    for idx, dlg in enumerate(payload.get("dialogs") or []):
        body = str(dlg.get("body_text") or "")
        m = _UI_TIPS_RE.search(body)
        if m:
            matched_line = next(
                (ln.strip() for ln in body.splitlines() if m.group(0).lower() in ln.lower()),
                m.group(0),
            )
            return {
                "tips_remaining": int(m.group(1)),
                "station": "27/4",
                "evidence_level": EVIDENCE_L1_FLUENT_UI_READBACK,
                "source_file": rel_path,
                "sha256": sha256_hex,
                "captured_at": payload.get("captured_at"),
                "dialog_index": idx,
                "dialog_title": dlg.get("title"),
                "matched_text": matched_line,
            }
    raise ValueError(f"No '(N tips)' TipStatusInformation match found in {ui_json_path}")


def cross_check_phase8_runtime_tips(
    phase8_json_path: Path,
    expected_tips: int,
    *,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Cross-verify UI readback tip count against `phase8-water-island.json` `rack.runtimeCount`."""
    raw_bytes = phase8_json_path.read_bytes()
    payload = json.loads(raw_bytes.decode("utf-8-sig"))
    rack = payload.get("rack") or {}
    runtime_count = rack.get("runtimeCount")
    if not isinstance(runtime_count, int):
        raise ValueError(f"Missing integer rack.runtimeCount in {phase8_json_path}")

    rel_path = phase8_json_path.name
    if repo_root is not None:
        try:
            rel_path = str(phase8_json_path.resolve().relative_to(repo_root.resolve()))
        except ValueError:
            rel_path = phase8_json_path.name

    return {
        "source_file": rel_path,
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "site": rack.get("site"),
        "runtime_count": runtime_count,
        "used_indexes": rack.get("usedIndexes") or [],
        "expected_tips": expected_tips,
        "matches": runtime_count == expected_tips,
    }


def well_index_to_name(position: int) -> str:
    """Convert FluentControl column-major 1..96 index to A1..H12 (A1=1, H1=8, A2=9, D6=44, H12=96)."""
    if not isinstance(position, int) or isinstance(position, bool) or not 1 <= position <= 96:
        raise ValueError(f"Expected 96-well index in 1..96, got {position!r}")
    col = (position - 1) // 8 + 1
    row = WELL_ROWS[(position - 1) % 8]
    return f"{row}{col}"


def well_name_to_index(well: str) -> int:
    """Convert A1..H12 well name to column-major 1..96 index."""
    cleaned = well.strip().upper()
    if len(cleaned) < 2 or cleaned[0] not in WELL_ROWS:
        raise ValueError(f"Invalid well name: {well!r}")
    try:
        col = int(cleaned[1:])
    except ValueError as exc:
        raise ValueError(f"Invalid well column in {well!r}") from exc
    if not 1 <= col <= 12:
        raise ValueError(f"Well column out of range 1..12: {well!r}")
    row_idx = WELL_ROWS.index(cleaned[0])
    return (col - 1) * 8 + row_idx + 1


def parse_local_timestamp(ts_str: str, tz: timezone = TZ_SHANGHAI) -> datetime:
    """Parse local FluentControl / Synpan timestamps with optional fractional seconds."""
    text = ts_str.strip().replace("T", " ").replace(",", ".")
    if text.endswith("Z"):
        dt = datetime.fromisoformat(text[:-1] + "+00:00")
        return dt.astimezone(tz)
    if re.search(r"[+-]\d{2}:\d{2}$", text):
        return datetime.fromisoformat(text).astimezone(tz)
    # Truncate sub-microsecond (>6 digits) fractional seconds if present
    m = re.match(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\.(\d+)$", text)
    if m:
        frac = (m.group(2) + "000000")[:6]
        text = f"{m.group(1)}.{frac}"
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=tz)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y%m%d-%H%M%S.%f", "%Y%m%d-%H%M%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    raise ValueError(f"Unrecognized timestamp format: {ts_str!r}")


def format_local_ms(dt: datetime) -> str:
    """Format a timezone-aware datetime as 'YYYY-MM-DD HH:MM:SS.mmm' in UTC+08."""
    local_dt = dt.astimezone(TZ_SHANGHAI)
    ms = local_dt.microsecond // 1000
    return f"{local_dt.strftime('%Y-%m-%d %H:%M:%S')}.{ms:03d}"


def load_deck_stations(
    deck_json_path: Path | None = None,
    island_manifest_path: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Load key deck station coordinates from deck_780.json and optional island serial manifest."""
    deck_path = deck_json_path or Path(__file__).parents[1] / "sandbox/sample_data/deck_780_key_stations.json"
    deck = json.loads(deck_path.read_text(encoding="utf-8"))
    stations = {k: dict(v) for k, v in (deck.get("key_stations") or deck["stations"]).items()}
    if island_manifest_path is not None:
        manifest = json.loads(island_manifest_path.read_text(encoding="utf-8"))
        for sid, info in (manifest.get("mounted_world_stations") or {}).items():
            entry = stations.setdefault(sid, {})
            entry["world_center_m"] = info.get("world_center_m")
            if "local_center_m" in info and "center_m" not in entry:
                entry["center_m"] = info["local_center_m"]

    return stations


def resolve_labware_station(rack_label: str) -> str:
    """Map a FluentControl GWL RackLabel string to its canonical D28 deck station ID."""
    lbl = (rack_label or "").strip().lower()
    if any(k in lbl for k in ("trough", "channel", "reservoir", "33/5")):
        return "33/5"
    if any(k in lbl for k in ("96 well", "microplate", "plate", "33/4")) or lbl in ("r1", "dst", "dest"):
        return "33/4"
    if any(k in lbl for k in ("diti", "tip", "27/4")):
        return "27/4"
    if any(k in lbl for k in ("waste", "chute")):
        return "waste_chute"
    if "3-1" in lbl or "3_1" in lbl:
        return "3-1"
    if "4-1" in lbl or "4_1" in lbl:
        return "4-1"
    return "33/5" if lbl == "a1" else "33/4"


def position_to_station_xyz(
    station: str,
    position: int,
    deck_stations: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute local Fluent 780 deck (meters) and optional island world coordinates for a well/channel/tip."""
    stations = deck_stations if deck_stations is not None else load_deck_stations()
    st_info = stations.get(station) or {}
    center = st_info.get("center_m") or [0.0, 0.0, 0.0]
    world_center = st_info.get("world_center_m")

    if station == "33/5":
        if not 1 <= position <= 12:
            raise ValueError(f"12-channel trough position out of range 1..12: {position}")
        ch_x = (st_info.get("ch_x") or {}).get(str(position))
        x = float(ch_x) if ch_x is not None else (float(center[0]) + (position - 6.5) * SBS_PITCH_M)
        y = float(center[1])
        z = float(center[2])
        local_xyz = [round(x, 6), round(y, 6), round(z, 6)]
        label = f"Ch{position}"
    elif station == "33/4":
        well = well_index_to_name(position)
        row_idx = WELL_ROWS.index(well[0])
        col_num = int(well[1:])
        col_x = (st_info.get("col_x") or {}).get(str(col_num))
        x = float(col_x) if col_x is not None else (float(center[0]) + (col_num - 6.5) * SBS_PITCH_M)
        # Row A sits at +3.5*pitch, Row H at -3.5*pitch around center Y
        y = float(center[1]) + (3.5 - row_idx) * SBS_PITCH_M
        z = float(center[2])
        local_xyz = [round(x, 6), round(y, 6), round(z, 6)]
        label = well
    elif station == "27/4":
        well = well_index_to_name(position)
        row_idx = WELL_ROWS.index(well[0])
        col_num = int(well[1:])
        col1_x = float(st_info.get("col1_x", float(center[0]) - 5.5 * SBS_PITCH_M))
        x = col1_x + (col_num - 1) * SBS_PITCH_M
        y = float(center[1]) + (3.5 - row_idx) * SBS_PITCH_M
        z = float(st_info.get("tip_collar_z", center[2]))
        local_xyz = [round(x, 6), round(y, 6), round(z, 6)]
        label = well
    else:
        local_xyz = [round(float(c), 6) for c in center]
        label = str(position)

    # Approximate world transform relative to station center when world_center is known:
    # From build_island_serial_manifest.json, Fluent mount rotates deck by -90 deg around Z:
    # delta_world_x = -delta_local_y, delta_world_y = +delta_local_x, delta_world_z = +delta_local_z
    world_xyz = None
    if world_center is not None and len(world_center) == 3:
        dx = local_xyz[0] - float(center[0])
        dy = local_xyz[1] - float(center[1])
        dz = local_xyz[2] - float(center[2])
        world_xyz = [
            round(float(world_center[0]) - dy, 6),
            round(float(world_center[1]) + dx, 6),
            round(float(world_center[2]) + dz, 6),
        ]

    return {
        "station": station,
        "position": position,
        "well_or_channel": label,
        "local_xyz_m": local_xyz,
        "world_xyz_m": world_xyz,
    }


def _count_tip_mask(tip_mask_str: str) -> int:
    if not tip_mask_str.strip():
        return 1
    try:
        mask = int(tip_mask_str.strip())
    except ValueError:
        return 1
    if mask <= 0:
        return 1
    return bin(mask).count("1")


def _classify_transfer_stage(
    source_station: str,
    dest_station: str,
    source_pos: int,
    dest_pos: int,
    water_slots: tuple[int, ...] = (1, 2),
) -> str:
    if source_station == dest_station == "33/4":
        return "mix" if source_pos == dest_pos else "withdraw"
    if source_station == "33/5":
        return "water" if source_pos in water_slots else "stock"
    return "transfer"


def parse_gwl(
    source: Path | str,
    *,
    initial_tips_27_4: int = 96,
    liquid_class_profile: dict[str, Any] | None = None,
    deck_stations: dict[str, dict[str, Any]] | None = None,
    water_slots: tuple[int, ...] = (1, 2),
) -> dict[str, Any]:
    """Parse a FluentControl native .gwl file (or raw GWL text) into structured records, transfers,
    per-well liquid volumes, and exact 27/4 DiTi consumption.
    """
    if isinstance(source, Path):
        raw_bytes = source.read_bytes()
        text = raw_bytes.decode("utf-8-sig", errors="replace")
        source_name = source.name
        sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
    else:
        text = source
        source_name = "<inline.gwl>"
        sha256_hex = hashlib.sha256(text.encode("utf-8")).hexdigest()

    lc = dict(DEFAULT_LIQUID_CLASS_PROFILE)
    if liquid_class_profile:
        lc.update(liquid_class_profile)
    stations = deck_stations if deck_stations is not None else load_deck_stations()

    records: list[dict[str, Any]] = []
    counts: dict[str, int] = {"A": 0, "D": 0, "W": 0, "B": 0, "C": 0, "F": 0}
    comments: list[dict[str, Any]] = []

    transfers: list[dict[str, Any]] = []
    batch_index = 1
    pending_aspirate: dict[str, Any] | None = None
    tip_mounted = False
    current_tip_count = 0
    tips_remaining = int(initial_tips_27_4)
    next_tip_slot_index = 96 - tips_remaining + 1  # 1-based slot in 96-tip box (27/4)
    tip_wells_used: list[str] = []

    # Per-well liquid tracking on 33/4 and trough demand on 33/5
    wells_state: dict[str, dict[str, Any]] = {}
    trough_demand_ul: dict[str, float] = {}

    def _ensure_well(w: str, pos: int) -> dict[str, Any]:
        if w not in wells_state:
            wells_state[w] = {
                "well": w,
                "position": pos,
                "water_ul": 0.0,
                "ink_ul": 0.0,
                "premix_in_ul": 0.0,
                "withdrawn_ul": 0.0,
                "net_ul": 0.0,
                "mix_count": 0,
                "mix_ul": 0.0,
                "operations": [],
            }
        return wells_state[w]

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        parts = next(csv.reader([line], delimiter=";"))
        cmd_raw = parts[0].strip().upper()

        if cmd_raw == "C":
            counts["C"] += 1
            comment_text = ";".join(parts[1:]).strip()
            rec = {"line_no": line_no, "cmd": "C", "comment": comment_text}
            records.append(rec)
            comments.append(rec)
            continue

        if cmd_raw == "B":
            counts["B"] += 1
            records.append({"line_no": line_no, "cmd": "B", "batch_before": batch_index, "batch_after": batch_index + 1})
            batch_index += 1
            continue

        if cmd_raw.startswith("W"):
            counts["W"] += 1
            records.append({"line_no": line_no, "cmd": "W", "raw_cmd": cmd_raw, "batch_index": batch_index})
            if transfers and transfers[-1]["wash_after"] is False:
                transfers[-1]["wash_after"] = True
            tip_mounted = False
            current_tip_count = 0
            pending_aspirate = None
            continue

        if cmd_raw == "F":
            counts["F"] += 1
            records.append({"line_no": line_no, "cmd": "F", "batch_index": batch_index})
            continue

        if cmd_raw in ("A", "D"):
            counts[cmd_raw] += 1
            # Pad to at least 10 fields: cmd;RackLabel;RackID;RackType;Position;TubeID;Volume;LiquidClass;TipType;TipMask
            padded = parts + [""] * max(0, 10 - len(parts))
            rack_label = padded[1].strip()
            rack_id = padded[2].strip()
            rack_type = padded[3].strip()
            pos_str = padded[4].strip()
            tube_id = padded[5].strip()
            vol_str = padded[6].strip()
            lc_override = padded[7].strip()
            tip_type = padded[8].strip() or lc["tip_type"]
            tip_mask_str = padded[9].strip()

            position = int(pos_str)
            volume_ul = round(float(vol_str), 6)
            station = resolve_labware_station(rack_label)
            coord = position_to_station_xyz(station, position, stations)
            tip_mask = int(tip_mask_str) if tip_mask_str else None
            tips_needed = _count_tip_mask(tip_mask_str)

            rec = {
                "line_no": line_no,
                "cmd": cmd_raw,
                "batch_index": batch_index,
                "rack_label": rack_label,
                "rack_id": rack_id or None,
                "rack_type": rack_type or None,
                "station": station,
                "position": position,
                "well_or_channel": coord["well_or_channel"],
                "local_xyz_m": coord["local_xyz_m"],
                "world_xyz_m": coord["world_xyz_m"],
                "tube_id": tube_id or None,
                "volume_ul": volume_ul,
                "liquid_class": lc_override or lc["name"],
                "tip_type": tip_type,
                "tip_mask": tip_mask,
                "z_mm": lc["aspirate_z_mm"] if cmd_raw == "A" else lc["dispense_z_mm"],
            }
            records.append(rec)

            if cmd_raw == "A":
                pending_aspirate = rec
            else:
                # Dispense pairs with the active pending_aspirate
                if pending_aspirate is None:
                    raise ValueError(f"Line {line_no}: Dispense (D;) without preceding Aspirate (A;)")

                tips_before = tips_remaining
                consumed_now = 0
                tip_slots_now: list[int] = []
                tip_wells_now: list[str] = []
                if not tip_mounted:
                    consumed_now = tips_needed
                    for _ in range(consumed_now):
                        slot_idx = next_tip_slot_index
                        next_tip_slot_index += 1
                        tip_slots_now.append(slot_idx)
                        if 1 <= slot_idx <= 96:
                            tw = well_index_to_name(slot_idx)
                            tip_wells_now.append(tw)
                            tip_wells_used.append(tw)
                    tips_remaining -= consumed_now
                    tip_mounted = True
                    current_tip_count = consumed_now

                stage = _classify_transfer_stage(
                    pending_aspirate["station"],
                    station,
                    pending_aspirate["position"],
                    position,
                    water_slots=water_slots,
                )

                # Liquid volume accounting
                if pending_aspirate["station"] == "33/5":
                    ch_key = str(pending_aspirate["position"])
                    trough_demand_ul[ch_key] = round(trough_demand_ul.get(ch_key, 0.0) + volume_ul, 4)

                dest_well_name = coord["well_or_channel"]
                if station == "33/4":
                    ws = _ensure_well(dest_well_name, position)
                    if stage == "water":
                        ws["water_ul"] = round(ws["water_ul"] + volume_ul, 4)
                        ws["net_ul"] = round(ws["net_ul"] + volume_ul, 4)
                    elif stage == "stock":
                        ws["ink_ul"] = round(ws["ink_ul"] + volume_ul, 4)
                        ws["net_ul"] = round(ws["net_ul"] + volume_ul, 4)
                    elif stage == "mix":
                        ws["mix_count"] += 1
                        ws["mix_ul"] = round(volume_ul, 4)
                        # Aspirating and dispensing back to same well preserves net volume
                    elif stage == "withdraw":
                        src_well_name = pending_aspirate["well_or_channel"]
                        src_ws = _ensure_well(src_well_name, pending_aspirate["position"])
                        src_ws["withdrawn_ul"] = round(src_ws["withdrawn_ul"] + volume_ul, 4)
                        src_ws["net_ul"] = round(src_ws["net_ul"] - volume_ul, 4)
                        src_ws["operations"].append(
                            {
                                "transfer_index": len(transfers) + 1,
                                "op": "withdraw_out",
                                "to_well": dest_well_name,
                                "volume_ul": volume_ul,
                            }
                        )
                        ws["premix_in_ul"] = round(ws["premix_in_ul"] + volume_ul, 4)
                        ws["net_ul"] = round(ws["net_ul"] + volume_ul, 4)
                    else:
                        ws["net_ul"] = round(ws["net_ul"] + volume_ul, 4)
                    ws["operations"].append(
                        {
                            "transfer_index": len(transfers) + 1,
                            "op": stage,
                            "from_station": pending_aspirate["station"],
                            "from_well_or_channel": pending_aspirate["well_or_channel"],
                            "volume_ul": volume_ul,
                        }
                    )

                tip_coord = (
                    position_to_station_xyz("27/4", tip_slots_now[0], stations)
                    if tip_slots_now and 1 <= tip_slots_now[0] <= 96
                    else None
                )

                transfers.append(
                    {
                        "index": len(transfers) + 1,
                        "batch_index": batch_index,
                        "stage": stage,
                        "aspirate_line": pending_aspirate["line_no"],
                        "dispense_line": line_no,
                        "source_label": pending_aspirate["rack_label"],
                        "source_station": pending_aspirate["station"],
                        "source_position": pending_aspirate["position"],
                        "source_well_or_channel": pending_aspirate["well_or_channel"],
                        "source_local_xyz_m": pending_aspirate["local_xyz_m"],
                        "source_world_xyz_m": pending_aspirate["world_xyz_m"],
                        "dest_label": rack_label,
                        "dest_station": station,
                        "dest_position": position,
                        "dest_well": dest_well_name,
                        "dest_local_xyz_m": coord["local_xyz_m"],
                        "dest_world_xyz_m": coord["world_xyz_m"],
                        "volume_ul": volume_ul,
                        "liquid_class": rec["liquid_class"],
                        "aspirate_z_mm": lc["aspirate_z_mm"],
                        "dispense_z_mm": lc["dispense_z_mm"],
                        "clld_enabled": lc["clld_enabled"],
                        "tip_consumed": consumed_now,
                        "tip_slots_27_4": tip_slots_now,
                        "tip_wells_27_4": tip_wells_now,
                        "tip_coord_27_4": tip_coord,
                        "tips_remaining_before": tips_before,
                        "tips_remaining_after": tips_remaining,
                        "wash_after": False,
                    }
                )
            continue

        raise ValueError(f"Line {line_no}: Unsupported GWL command {cmd_raw!r} in {source_name}")

    ordered_wells = dict(sorted(wells_state.items(), key=lambda kv: kv[1]["position"]))
    total_consumed = int(initial_tips_27_4) - tips_remaining
    return {
        "schema": "D28.FluentGWL.Parsed.v1",
        "source_name": source_name,
        "sha256": sha256_hex,
        "evidence_level": EVIDENCE_L1_GWL_LOCAL,
        "counts": counts,
        "batch_count": batch_index,
        "transfer_count": len(transfers),
        "liquid_class_profile": lc,
        "tip_27_4": {
            "station": "27/4",
            "initial_remaining": int(initial_tips_27_4),
            "consumed": total_consumed,
            "final_remaining": tips_remaining,
            "tip_wells_used": tip_wells_used,
        },
        "source_trough_33_5_demand_ul": dict(sorted(trough_demand_ul.items(), key=lambda kv: int(kv[0]))),
        "plate_33_4_wells": ordered_wells,
        "active_well_count": len(ordered_wells),
        "comments": comments,
        "transfers": transfers,
        "records": records,
    }


def verify_gwl_vs_csv(parsed_gwl: dict[str, Any], csv_path: Path) -> dict[str, Any]:
    """Cross-check parsed GWL transfers against companion 5-column Worklist.csv (100% row parity)."""
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    transfers = parsed_gwl.get("transfers") or []
    mismatches: list[str] = []
    if len(rows) != len(transfers):
        mismatches.append(f"row count mismatch: csv={len(rows)} vs gwl={len(transfers)}")
    for idx, (row, tr) in enumerate(zip(rows, transfers), start=1):
        src_lbl = (row.get("SourceLabel") or "").strip()
        src_pos = int((row.get("SourcePosition") or "0").strip())
        dst_lbl = (row.get("DestLabel") or "").strip()
        dst_pos = int((row.get("DestPosition") or "0").strip())
        vol = float((row.get("Volume") or "0").strip())
        if (
            src_lbl != tr["source_label"]
            or src_pos != tr["source_position"]
            or dst_lbl != tr["dest_label"]
            or dst_pos != tr["dest_position"]
            or abs(vol - float(tr["volume_ul"])) > 1e-6
        ):
            mismatches.append(f"row {idx} differs: csv={(src_lbl, src_pos, dst_lbl, dst_pos, vol)}")
    return {
        "csv_file": csv_path.name,
        "csv_sha256": hashlib.sha256(csv_path.read_bytes()).hexdigest(),
        "csv_row_count": len(rows),
        "gwl_transfer_count": len(transfers),
        "exact_match": len(mismatches) == 0,
        "mismatches": mismatches,
    }


def parse_worklist_spec(spec_path: Path) -> dict[str, Any]:
    """Parse local worklist-spec.json into a clean structured summary."""
    raw = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    scripts_summary: dict[str, Any] = {}
    for key, sc in (raw.get("scripts") or {}).items():
        scripts_summary[key] = {
            "name": sc.get("name"),
            "worktable": sc.get("worktable"),
            "liquid_class": sc.get("liquidClass"),
            "sha256": sc.get("sha256"),
            "command_names": [c.get("name") for c in (sc.get("commands") or [])],
            "csv_mapping": next(
                (c.get("mapping") for c in (sc.get("commands") or []) if c.get("mapping")),
                None,
            ),
        }

    common = raw.get("common") or {}
    return {
        "schema": raw.get("schema", "D28.worklist.v1"),
        "sha256": hashlib.sha256(spec_path.read_bytes()).hexdigest(),
        "csv_columns": common.get("csvColumns") or [],
        "device": common.get("Device"),
        "selected_tips": common.get("SelectedTips") or [],
        "diti_type_legacy": common.get("DitiType"),
        "drop_labware": common.get("dropLabware"),
        "airgap_volume_ul": common.get("AirgapVolume"),
        "airgap_speed": common.get("AirgapSpeed"),
        "liquid_class_aspirate": raw.get("liquidClassAspirate") or {},
        "scripts": scripts_summary,
        "historical_gwl_evidence_count": len(raw.get("evidence") or []),
        "policy": raw.get("policy"),
    }


def parse_audit_trail(csv_path: Path) -> dict[str, Any]:
    """Parse FluentControl semicolon-delimited AuditTrail_*.csv with millisecond timestamps."""
    raw_bytes = csv_path.read_bytes()
    text = raw_bytes.decode("utf-8-sig", errors="replace")

    records: list[dict[str, Any]] = []
    instrument_serial: str | None = None
    software_version: str | None = None
    checksum_footer: str | None = None

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("---"):
            continue
        if line.startswith("Date;User;Record Type;"):
            continue
        if ";" not in line:
            if _HEX64_RE.fullmatch(line):
                checksum_footer = line.upper()
            continue

        parts = next(csv.reader([line], delimiter=";"))
        if len(parts) < 7:
            continue
        ts_str = parts[0].strip()
        user = parts[1].strip()
        rec_type = parts[2].strip()
        method = parts[3].strip()
        script = parts[4].strip()
        statement = parts[5].strip()
        remarks = parts[6].strip()
        reason = parts[7].strip() if len(parts) > 7 else ""

        dt = parse_local_timestamp(ts_str)
        epoch = dt.timestamp()

        if rec_type == "FluentControl Status":
            m_usb = re.search(r"(\d+\.\d+\.\d+\.\d+)\s+Real instrument connected:\s*(\S+)", remarks)
            if m_usb:
                software_version = m_usb.group(1)
                instrument_serial = m_usb.group(2)

        rec: dict[str, Any] = {
            "line_no": line_no,
            "timestamp_local": format_local_ms(dt),
            "timestamp_raw": ts_str,
            "epoch_sec": round(epoch, 6),
            "user": user,
            "record_type": rec_type,
            "method": method,
            "script": script,
            "statement": statement,
            "remarks": remarks,
            "reason": reason,
            "evidence_level": EVIDENCE_L1_AUDIT_TRAIL,
        }
        if statement == "LoadWorklist":
            m_wl = _LOAD_WL_RE.search(remarks)
            if m_wl:
                rec["worklist_source_file"] = m_wl.group("src").strip()
                rec["worklist_target_file"] = m_wl.group("tgt").strip()
                rec["worklist_archive_name"] = Path(m_wl.group("tgt").strip().replace("\\", "/")).name
        records.append(rec)

    # Pair Running -> LoadWorklist -> Run finished / aborted
    runs: list[dict[str, Any]] = []
    active: dict[str, Any] | None = None
    for rec in records:
        if rec["record_type"] == "Run Status" and rec["remarks"] == "Running":
            active = {
                "run_index": len(runs) + 1,
                "method": rec["method"],
                "start_ts_local": rec["timestamp_local"],
                "start_epoch": rec["epoch_sec"],
                "load_worklist_ts_local": None,
                "load_worklist_epoch": None,
                "worklist_source_file": None,
                "worklist_target_file": None,
                "worklist_archive_name": None,
                "end_ts_local": None,
                "end_epoch": None,
                "duration_sec": None,
                "status": "running",
                "evidence_level": EVIDENCE_L1_AUDIT_TRAIL,
            }
        elif active is not None and rec["record_type"] == "Statement" and rec["statement"] == "LoadWorklist":
            active["load_worklist_ts_local"] = rec["timestamp_local"]
            active["load_worklist_epoch"] = rec["epoch_sec"]
            active["worklist_source_file"] = rec.get("worklist_source_file")
            active["worklist_target_file"] = rec.get("worklist_target_file")
            active["worklist_archive_name"] = rec.get("worklist_archive_name")
        elif active is not None and rec["record_type"] == "Run Status" and rec["method"] == active["method"]:
            if "finished successfully" in rec["remarks"].lower():
                active["status"] = "succeeded"
            else:
                active["status"] = rec["remarks"]
            active["end_ts_local"] = rec["timestamp_local"]
            active["end_epoch"] = rec["epoch_sec"]
            active["duration_sec"] = round(rec["epoch_sec"] - active["start_epoch"], 3)
            runs.append(active)
            active = None

    if active is not None:
        runs.append(active)

    return {
        "schema": "D28.FluentAuditTrail.Parsed.v1",
        "source_name": csv_path.name,
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "software_version": software_version,
        "instrument_serial": instrument_serial,
        "checksum_footer": checksum_footer,
        "record_count": len(records),
        "records": records,
        "run_count": len(runs),
        "runs": runs,
    }


def _classify_trace_action(text: str) -> str | None:
    low = text.lower()
    if "getditi" in low or "get diti" in low or "mount tip" in low:
        return "get_diti"
    if "dropditi" in low or "drop diti" in low or "discard tip" in low:
        return "drop_diti"
    if "aspirate" in low:
        return "aspirate"
    if "dispense" in low:
        return "dispense"
    if "transferlabware" in low or "transfer labware" in low or "rga" in low or "pickandplace" in low:
        return "rga_transfer"
    if "loadworklist" in low or "load worklist" in low:
        return "load_worklist"
    return None


def parse_trace_log(
    log_paths: list[Path],
    *,
    start_epoch: float | None = None,
    end_epoch: float | None = None,
) -> list[dict[str, Any]]:
    """Parse optional FluentControl fine-grained TraceLog files (.log/.txt/.csv/.jsonl)."""
    events: list[dict[str, Any]] = []
    for path in sorted(log_paths):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        if path.suffix.lower() == ".jsonl":
            for line_no, raw in enumerate(text.splitlines(), start=1):
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    item = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                ts_val = item.get("timestamp") or item.get("time") or item.get("ts")
                if not ts_val:
                    continue
                try:
                    dt = parse_local_timestamp(str(ts_val))
                except ValueError:
                    continue
                ep = dt.timestamp()
                if start_epoch is not None and ep < start_epoch - 1.0:
                    continue
                if end_epoch is not None and ep > end_epoch + 1.0:
                    continue
                action = item.get("action") or _classify_trace_action(str(item.get("message") or ""))
                if not action:
                    continue
                events.append(
                    {
                        "source_file": path.name,
                        "line_no": line_no,
                        "timestamp_local": format_local_ms(dt),
                        "epoch_sec": round(ep, 6),
                        "action": action,
                        "transfer_index": item.get("transfer_index"),
                        "well": item.get("well"),
                        "volume_ul": item.get("volume_ul"),
                        "raw_message": str(item.get("message") or ""),
                        "evidence_level": EVIDENCE_L2_TRACE_LOG,
                    }
                )
            continue

        for line_no, raw in enumerate(text.splitlines(), start=1):
            line = raw.strip()
            if not line:
                continue
            m = _TRACE_TS_RE.search(line)
            if not m:
                continue
            action = _classify_trace_action(line)
            if not action:
                continue
            try:
                dt = parse_local_timestamp(m.group("ts"))
            except ValueError:
                continue
            ep = dt.timestamp()
            if start_epoch is not None and ep < start_epoch - 1.0:
                continue
            if end_epoch is not None and ep > end_epoch + 1.0:
                continue
            events.append(
                {
                    "source_file": path.name,
                    "line_no": line_no,
                    "timestamp_local": format_local_ms(dt),
                    "epoch_sec": round(ep, 6),
                    "action": action,
                    "raw_message": line[:240],
                    "evidence_level": EVIDENCE_L2_TRACE_LOG,
                }
            )

    events.sort(key=lambda e: (e["epoch_sec"], e["line_no"]))
    return events


def schedule_gwl_on_audit_window(
    parsed_gwl: dict[str, Any],
    audit_run: dict[str, Any],
    *,
    trace_events: list[dict[str, Any]] | None = None,
    include_rga_transfer: bool = True,
) -> dict[str, Any]:
    """Align GWL pipetting steps + optional final RGA 33/4->3-1 transfer onto a real AuditTrail window.

    If `trace_events` covers every transfer's aspirate & dispense timestamps inside the run window,
    step timestamps are taken directly from TraceLog (`L2_TRACE_LOG`). Otherwise steps are scheduled
    with a calibrated per-action duration model normalized exactly to `[load_worklist_epoch, end_epoch]`
    and explicitly labeled `L2_WORKLIST_SCHEDULED`.
    """
    start_ep = float(audit_run["start_epoch"])
    end_ep = float(audit_run["end_epoch"])
    load_ep = float(audit_run.get("load_worklist_epoch") or start_ep)
    transfers = parsed_gwl.get("transfers") or []
    lc = parsed_gwl.get("liquid_class_profile") or DEFAULT_LIQUID_CLASS_PROFILE

    steps: list[dict[str, Any]] = []
    # Step 0: Run Start & LoadWorklist anchored directly to L1_AUDIT_TRAIL
    steps.append(
        {
            "step_index": 1,
            "action": "load_worklist",
            "device": "fluent780_controller",
            "station": "33/4",
            "start_epoch": round(start_ep, 6),
            "end_epoch": round(load_ep, 6),
            "start_ts_local": format_local_ms(datetime.fromtimestamp(start_ep, tz=TZ_SHANGHAI)),
            "end_ts_local": format_local_ms(datetime.fromtimestamp(load_ep, tz=TZ_SHANGHAI)),
            "duration_sec": round(load_ep - start_ep, 3),
            "evidence_level": EVIDENCE_L1_AUDIT_TRAIL,
            "detail": f"LoadWorklist {parsed_gwl.get('source_name')}",
        }
    )

    trace_list = [e for e in trace_events or [] if load_ep <= e["epoch_sec"] <= end_ep]
    trace_aspirates = [e for e in trace_list if e["action"] == "aspirate"]
    trace_dispenses = [e for e in trace_list if e["action"] == "dispense"]
    trace_rga = [e for e in trace_list if e["action"] == "rga_transfer"]

    use_trace = (0 < len(transfers) == len(trace_aspirates) == len(trace_dispenses)
                 and all(a["epoch_sec"] <= d["epoch_sec"] for a, d in zip(trace_aspirates, trace_dispenses)))

    if use_trace:
        step_evidence = EVIDENCE_L2_TRACE_LOG
        trace_get = [e for e in trace_list if e["action"] == "get_diti"]
        trace_drop = [e for e in trace_list if e["action"] == "drop_diti"]
        for i, tr in enumerate(transfers):
            asp_ep = float(trace_aspirates[i]["epoch_sec"])
            dsp_ep = float(trace_dispenses[i]["epoch_sec"])
            get_ep = float(trace_get[i]["epoch_sec"]) if i < len(trace_get) else max(load_ep, asp_ep - 1.1)
            drop_ep = float(trace_drop[i]["epoch_sec"]) if i < len(trace_drop) else min(end_ep, dsp_ep + 1.1)
            sub_specs = [
                ("get_diti", "fluent780_fca", "27/4", get_ep, asp_ep, None),
                ("aspirate", "fluent780_fca", tr["source_station"], asp_ep, (asp_ep + dsp_ep) * 0.5, tr["aspirate_z_mm"]),
                ("dispense", "fluent780_fca", tr["dest_station"], (asp_ep + dsp_ep) * 0.5, dsp_ep, tr["dispense_z_mm"]),
                ("drop_diti", "fluent780_fca", "waste_chute", dsp_ep, drop_ep, None),
            ]
            for act, dev, st, s_ep, e_ep, z_mm in sub_specs:
                steps.append(
                    {
                        "step_index": len(steps) + 1,
                        "transfer_index": tr["index"],
                        "batch_index": tr["batch_index"],
                        "stage": tr["stage"],
                        "action": act,
                        "device": dev,
                        "station": st,
                        "source_well_or_channel": tr["source_well_or_channel"],
                        "dest_well": tr["dest_well"],
                        "volume_ul": tr["volume_ul"],
                        "z_mm": z_mm,
                        "tip_wells_27_4": tr["tip_wells_27_4"],
                        "tips_remaining_after": tr["tips_remaining_after"] if act in ("get_diti", "aspirate", "dispense", "drop_diti") else tr["tips_remaining_before"],
                        "start_epoch": round(s_ep, 6),
                        "end_epoch": round(max(s_ep, e_ep), 6),
                        "start_ts_local": format_local_ms(datetime.fromtimestamp(s_ep, tz=TZ_SHANGHAI)),
                        "end_ts_local": format_local_ms(datetime.fromtimestamp(max(s_ep, e_ep), tz=TZ_SHANGHAI)),
                        "duration_sec": round(max(0.0, e_ep - s_ep), 3),
                        "evidence_level": EVIDENCE_L2_TRACE_LOG,
                    }
                )
        if include_rga_transfer:
            rga_start = float(trace_rga[0]["epoch_sec"]) if trace_rga else steps[-1]["end_epoch"]
            rga_end = end_ep
            steps.append(
                {
                    "step_index": len(steps) + 1,
                    "action": "rga_transfer_33_4_to_3_1",
                    "device": "fluent780_rga",
                    "station": "3-1",
                    "from_station": "33/4",
                    "to_station": "3-1",
                    "start_epoch": round(rga_start, 6),
                    "end_epoch": round(rga_end, 6),
                    "start_ts_local": format_local_ms(datetime.fromtimestamp(rga_start, tz=TZ_SHANGHAI)),
                    "end_ts_local": format_local_ms(datetime.fromtimestamp(rga_end, tz=TZ_SHANGHAI)),
                    "duration_sec": round(max(0.0, rga_end - rga_start), 3),
                    "evidence_level": EVIDENCE_L2_TRACE_LOG if trace_rga else EVIDENCE_L2_WORKLIST_SCHEDULED,
                }
            )
    else:
        step_evidence = EVIDENCE_L2_WORKLIST_SCHEDULED
        # Calibrated nominal weights (seconds) for FCA single-transfer substeps + RGA handoff to 3-1:
        #   get_diti (~1.0 s), aspirate (~1.2 s + vol/250), dispense (~1.1 s + vol/250), drop_diti (~1.0 s),
        #   rga_transfer_33_4_to_3_1 (~7.5 s).
        # Scaled proportionally so cumulative duration matches exact measured (end_ep - load_ep).
        proto: list[dict[str, Any]] = []
        for tr in transfers:
            vol_s = float(tr["volume_ul"]) / 250.0
            if tr["tip_consumed"] > 0:
                proto.append({"tr": tr, "action": "get_diti", "device": "fluent780_fca", "station": "27/4", "z_mm": None, "weight": 1.0})
            proto.append({"tr": tr, "action": "aspirate", "device": "fluent780_fca", "station": tr["source_station"], "z_mm": tr["aspirate_z_mm"], "weight": 1.2 + vol_s})
            proto.append({"tr": tr, "action": "dispense", "device": "fluent780_fca", "station": tr["dest_station"], "z_mm": tr["dispense_z_mm"], "weight": 1.1 + vol_s})
            if tr["wash_after"]:
                proto.append({"tr": tr, "action": "drop_diti", "device": "fluent780_fca", "station": "waste_chute", "z_mm": None, "weight": 1.0})
        if include_rga_transfer:
            proto.append(
                {
                    "tr": None,
                    "action": "rga_transfer_33_4_to_3_1",
                    "device": "fluent780_rga",
                    "station": "3-1",
                    "z_mm": None,
                    "weight": 7.5,
                }
            )

        avail_sec = max(0.0, end_ep - load_ep)
        total_w = sum(p["weight"] for p in proto) or 1.0
        cursor = load_ep
        for idx, p in enumerate(proto):
            dur = (end_ep - cursor) if idx == len(proto) - 1 else (avail_sec * p["weight"] / total_w)
            nxt = end_ep if idx == len(proto) - 1 else (cursor + dur)
            tr = p["tr"]
            item: dict[str, Any] = {
                "step_index": len(steps) + 1,
                "action": p["action"],
                "device": p["device"],
                "station": p["station"],
                "start_epoch": round(cursor, 6),
                "end_epoch": round(nxt, 6),
                "start_ts_local": format_local_ms(datetime.fromtimestamp(cursor, tz=TZ_SHANGHAI)),
                "end_ts_local": format_local_ms(datetime.fromtimestamp(nxt, tz=TZ_SHANGHAI)),
                "duration_sec": round(nxt - cursor, 3),
                "evidence_level": EVIDENCE_L2_WORKLIST_SCHEDULED,
            }
            if tr is not None:
                item.update(
                    {
                        "transfer_index": tr["index"],
                        "batch_index": tr["batch_index"],
                        "stage": tr["stage"],
                        "source_well_or_channel": tr["source_well_or_channel"],
                        "dest_well": tr["dest_well"],
                        "volume_ul": tr["volume_ul"],
                        "z_mm": p["z_mm"],
                        "tip_wells_27_4": tr["tip_wells_27_4"],
                        "tips_remaining_after": tr["tips_remaining_after"],
                    }
                )
            else:
                item["from_station"] = "33/4"
                item["to_station"] = "3-1"
            steps.append(item)
            cursor = nxt

    rga_step = next((s for s in reversed(steps) if s["action"] == "rga_transfer_33_4_to_3_1"), None)
    pipette_end_ep = rga_step["start_epoch"] if rga_step else end_ep

    return {
        "method": audit_run["method"],
        "audit_start_ts_local": audit_run["start_ts_local"],
        "audit_end_ts_local": audit_run["end_ts_local"],
        "audit_duration_sec": audit_run["duration_sec"],
        "load_worklist_ts_local": audit_run.get("load_worklist_ts_local"),
        "pipette_phase": {
            "start_epoch": round(start_ep, 6),
            "end_epoch": round(pipette_end_ep, 6),
            "start_ts_local": format_local_ms(datetime.fromtimestamp(start_ep, tz=TZ_SHANGHAI)),
            "end_ts_local": format_local_ms(datetime.fromtimestamp(pipette_end_ep, tz=TZ_SHANGHAI)),
            "duration_sec": round(pipette_end_ep - start_ep, 3),
            "evidence_level": EVIDENCE_L1_AUDIT_TRAIL if not include_rga_transfer else step_evidence,
        },
        "rga_transfer_phase": (
            {
                "start_epoch": rga_step["start_epoch"],
                "end_epoch": rga_step["end_epoch"],
                "start_ts_local": rga_step["start_ts_local"],
                "end_ts_local": rga_step["end_ts_local"],
                "duration_sec": rga_step["duration_sec"],
                "evidence_level": rga_step["evidence_level"],
            }
            if rga_step
            else None
        ),
        "step_evidence_level": step_evidence,
        "trace_aligned": use_trace,
        "liquid_class": lc["name"],
        "aspirate_z_mm": lc["aspirate_z_mm"],
        "dispense_z_mm": lc["dispense_z_mm"],
        "step_count": len(steps),
        "steps": steps,
    }
