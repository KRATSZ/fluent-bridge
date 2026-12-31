"""Synpan orchestrator events, cycle-ledger, error log, and Infinite 200 PRO raw XML parser.

Maps real Synpan task runs onto the canonical 13-segment single-plate ownership sequence
with explicit per-segment evidence levels:
  - L1_AUDIT_TRAIL
  - L1_SYNPAN_EVENT
  - L1_RAW_XML
  - L2_TRACE_LOG
  - L2_WORKLIST_SCHEDULED
  - L3_KINEMATIC_INTERP

Raw Infinite 200 PRO XML parsing checks the result structure while
explicitly preserving `OVER` wells as `status="OVER", value=None, raw="OVER"` (never
silently coercing `OVER` to `0`).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from metabiofab_d28.real_sync.parse_fluent_gwl import (
    EVIDENCE_L1_AUDIT_TRAIL,
    EVIDENCE_L1_RAW_XML,
    EVIDENCE_L1_SYNPAN_EVENT,
    EVIDENCE_L2_TRACE_LOG,
    EVIDENCE_L2_WORKLIST_SCHEDULED,
    EVIDENCE_L3_KINEMATIC_INTERP,
    TZ_SHANGHAI,
    WELL_ROWS,
    format_local_ms,
    parse_local_timestamp,
)

WELL_COLS = tuple(range(1, 13))
WELL_POSITIONS = tuple(f"{r}{c}" for r in WELL_ROWS for c in WELL_COLS)
_NUMBER_RE = re.compile(r"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?$")

# Canonical 13-segment single-plate ownership sequence (exact match to verify_island_serial_report.json)
STANDARD_13_OWNERSHIP_SEGMENTS: tuple[dict[str, Any], ...] = (
    {
        "segment_index": 1,
        "owner": "fluent_33_4",
        "label_zh": "Fluent 780 台面 33/4 孔板位（加液与备板）",
        "label_en": "Fluent 780 Deck 33/4 Plate Nest (Pipetting / Standby)",
        "plate_orientation_deg": 0,
        "tray_open": False,
    },
    {
        "segment_index": 2,
        "owner": "rga_gripper",
        "label_zh": "Fluent 780 RGA 机械爪搬板至 3-1 交接窗",
        "label_en": "Fluent 780 RGA Gripper Transfer to Hotel 3-1",
        "plate_orientation_deg": 0,
        "tray_open": False,
    },
    {
        "segment_index": 3,
        "owner": "hotel_3_1",
        "label_zh": "Fluent 背面交接窗 3-1 待取",
        "label_en": "Fluent Rear Pass-Through Hotel 3-1 (Awaiting Hans Pick)",
        "plate_orientation_deg": 0,
        "tray_open": True,
    },
    {
        "segment_index": 4,
        "owner": "hans_gripper",
        "label_zh": "大族机械臂夹取 3-1 孔板运至转向台",
        "label_en": "Hans Robot Picks from 3-1 and Carries to Turntable",
        "plate_orientation_deg": 0,
        "tray_open": True,
    },
    {
        "segment_index": 5,
        "owner": "turntable",
        "label_zh": "转向台 1-1 带板旋转 0° → 90°",
        "label_en": "Turntable 1-1 Rotates Plate 0° -> 90°",
        "plate_orientation_deg": 90,
        "tray_open": True,
    },
    {
        "segment_index": 6,
        "owner": "hans_gripper",
        "label_zh": "大族机械臂复夹转向后孔板送入酶标仪托盘",
        "label_en": "Hans Robot Re-Grasps at 90° and Loads Reader Tray",
        "plate_orientation_deg": 90,
        "tray_open": True,
    },
    {
        "segment_index": 7,
        "owner": "reader_tray",
        "label_zh": "Infinite 200 PRO 托盘承板并入仓关闭",
        "label_en": "Infinite 200 PRO Tray Retracts Plate Into Chamber",
        "plate_orientation_deg": 90,
        "tray_open": False,
    },
    {
        "segment_index": 8,
        "owner": "reader_internal",
        "label_zh": "Infinite 200 PRO 仓内 600 nm 吸光度测量",
        "label_en": "Infinite 200 PRO Internal 600 nm Absorbance Measurement",
        "plate_orientation_deg": 90,
        "tray_open": False,
    },
    {
        "segment_index": 9,
        "owner": "reader_tray",
        "label_zh": "Infinite 200 PRO 测完出板等待取回",
        "label_en": "Infinite 200 PRO Tray Ejects Plate for Unload",
        "plate_orientation_deg": 90,
        "tray_open": True,
    },
    {
        "segment_index": 10,
        "owner": "hans_gripper",
        "label_zh": "大族机械臂从酶标仪取板运回转向台",
        "label_en": "Hans Robot Unloads Reader and Carries to Turntable",
        "plate_orientation_deg": 90,
        "tray_open": False,
    },
    {
        "segment_index": 11,
        "owner": "turntable",
        "label_zh": "转向台 1-1 带板反旋 90° → 0°",
        "label_en": "Turntable 1-1 Reverse Rotates Plate 90° -> 0°",
        "plate_orientation_deg": 0,
        "tray_open": False,
    },
    {
        "segment_index": 12,
        "owner": "hans_gripper",
        "label_zh": "大族机械臂复夹 0° 孔板送回 Fluent 4-1",
        "label_en": "Hans Robot Re-Grasps at 0° and Returns to Fluent 4-1",
        "plate_orientation_deg": 0,
        "tray_open": False,
    },
    {
        "segment_index": 13,
        "owner": "hotel_4_1",
        "label_zh": "Fluent 背面交接窗 4-1 落座（待 RGA 收回 33/4）",
        "label_en": "Fluent Rear Pass-Through Hotel 4-1 Seated",
        "plate_orientation_deg": 0,
        "tray_open": False,
    },
)

# Measured timing proportions from real run (used ONLY for L3_KINEMATIC_INTERP
# when per-step Synpan event streams are absent, scaled precisely to measured L1 pre-read / post-read windows)
_REF_ISLAND_PRE_READ_WEIGHTS = {
    3: 16.0,  # hotel_3_1 (14:50:25 -> 14:50:41)
    4: 9.0,   # hans_gripper 3-1->tt (14:50:41 -> 14:50:50)
    5: 8.0,   # turntable 0->90 (14:50:50 -> 14:50:58)
    6: 12.0,  # hans_gripper tt->reader (14:50:58 -> 14:51:10)
    7: 5.0,   # reader_tray in (14:51:10 -> 14:51:15)
}
_REF_ISLAND_POST_READ_WEIGHTS = {
    9: 11.0,  # reader_tray out + pick (14:52:14 -> 14:52:25)
    10: 9.0,  # hans_gripper reader->tt (14:52:25 -> 14:52:34)
    11: 8.0,  # turntable 90->0 (14:52:34 -> 14:52:42)
    12: 15.0, # hans_gripper tt->4-1 (14:52:42 -> 14:52:57)
    13: 2.0,  # hotel_4_1 seated until task finish (14:52:57 -> 14:52:59)
}


def _single(node: ET.Element, path: str) -> ET.Element:
    found = node.findall(path)
    if len(found) != 1:
        raise ValueError(f"Expected exactly one {path}, got {len(found)}")
    return found[0]


def _parse_iso_utc(ts_str: str) -> datetime:
    text = ts_str.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\.(\d+)([+-]\d{2}:\d{2})$", text)
    if m:
        frac = (m.group(2) + "000000")[:6]
        text = f"{m.group(1)}.{frac}{m.group(3)}"
    return datetime.fromisoformat(text).astimezone(timezone.utc)


def parse_infinite200_xml(
    xml_path: Path,
    *,
    expected_task_name: str | None = None,
    allow_over: bool = True,
) -> dict[str, Any]:
    """Parse an Infinite 200 PRO 600 nm raw XML file.

    Distinguishes `Measured` vs `OVER` wells explicitly:
      - `Measured` -> `{"status": "Measured", "value": float, "raw": str}`
      - `OVER`     -> `{"status": "OVER", "value": None, "raw": "OVER"}`
    Never coerces `OVER` to `0`.
    """
    data = xml_path.read_bytes()
    if len(data) > 2_000_000 or b"<!DOCTYPE" in data or b"\x00" in data:
        raise ValueError(f"Unsupported XML construct or oversized file: {xml_path.name}")

    root = ET.fromstring(data)
    if root.tag != "MeasurementResultData":
        raise ValueError(f"Not a Tecan MeasurementResultData XML: {xml_path.name}")

    section = _single(root, "Section")
    label = _single(root, "Script//{*}ReadingLabel")
    section_name = (section.get("Name") or "").strip()
    label_name = (label.get("name") or "").strip()
    if section_name != label_name:
        raise ValueError(f"Section Name {section_name!r} != ReadingLabel name {label_name!r}")
    if expected_task_name is not None and section_name != expected_task_name:
        raise ValueError(f"Task label mismatch: expected {expected_task_name!r}, got {section_name!r}")

    for tag in ("Errors", "Warnings"):
        status_el = _single(section, tag)
        if len(status_el) or (status_el.text or "").strip() or status_el.attrib:
            raise ValueError(f"XML {tag} element is non-empty and requires review")

    mode = _single(section, "Parameters/Parameter[@Name='Mode']")
    wave = _single(section, "Parameters/Parameter[@Name='Wavelength']")
    if (mode.get("Value"), wave.get("Value"), wave.get("Unit")) != ("Absorbance", "600", "nm"):
        raise ValueError("Expected 600 nm Absorbance XML")

    filt = _single(label, "{*}ReadingFilter")
    if (filt.get("usage"), filt.get("wavelength")) != ("ABS", "6000"):
        raise ValueError("Unexpected reading filter (expected ABS / 6000)")

    plate = _single(section, "Data")
    if plate.get("Cycle") != "1":
        raise ValueError("Expected Cycle='1'")

    wells_raw: dict[str, dict[str, Any]] = {}
    measured_vals: list[float] = []
    over_wells: list[str] = []

    for well_el in plate:
        pos = (well_el.get("Pos") or "").strip()
        if well_el.tag != "Well" or pos not in WELL_POSITIONS or pos in wells_raw:
            raise ValueError(f"Invalid or duplicate well position {pos!r}")
        if well_el.get("Type") != "Single" or len(well_el) != 1:
            raise ValueError(f"Ambiguous well structure at {pos}")
        reading = _single(well_el, "Single")
        raw_text = (reading.text or "").strip()
        status_attr = reading.get("Status")

        if len(reading):
            raise ValueError(f"Ambiguous reading at {pos}")
        if raw_text.upper() == "OVER":
            if not allow_over:
                raise ValueError(f"Unmeasured OVER value at {pos}")
            wells_raw[pos] = {"status": "OVER", "value": None, "raw": "OVER"}
            over_wells.append(pos)
        elif status_attr == "Measured" and _NUMBER_RE.fullmatch(raw_text) and len(raw_text) <= 48:
            dec = Decimal(raw_text)
            val_f = float(dec)
            if not math.isfinite(val_f):
                raise ValueError(f"Non-finite reading at {pos}")
            wells_raw[pos] = {"status": "Measured", "value": round(val_f, 6), "raw": raw_text}
            measured_vals.append(val_f)
        else:
            raise ValueError(f"Unmeasured or invalid reading at {pos}: status={status_attr!r}, text={raw_text!r}")

    missing = set(WELL_POSITIONS).difference(wells_raw)
    if missing:
        raise ValueError(f"Missing wells: {sorted(missing)}")

    ordered_wells = {pos: wells_raw[pos] for pos in WELL_POSITIONS}
    over_wells_sorted = sorted(over_wells, key=lambda p: (WELL_ROWS.index(p[0]), int(p[1:])))

    col_means: dict[str, float | None] = {}
    for c in WELL_COLS:
        vals = [
            ordered_wells[f"{r}{c}"]["value"]
            for r in WELL_ROWS
            if ordered_wells[f"{r}{c}"]["status"] == "Measured"
            and ordered_wells[f"{r}{c}"]["value"] is not None
        ]
        col_means[str(c)] = round(sum(vals) / len(vals), 6) if vals else None

    time_start_utc = (section.get("Time_Start") or "").strip()
    time_end_utc = (section.get("Time_End") or "").strip()
    dt_start = _parse_iso_utc(time_start_utc) if time_start_utc else None
    dt_end = _parse_iso_utc(time_end_utc) if time_end_utc else None
    dur_sec = round((dt_end - dt_start).total_seconds(), 3) if (dt_start and dt_end) else None

    return {
        "schema": "D28.Infinite200ProXML.Parsed.v1",
        "source_name": xml_path.name,
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "instrument": root.findtext("Header/Instrument/Name") or "infinite 200Pro",
        "serial_number": root.findtext("Header/Instrument/SerialNumber") or "",
        "task_name": section_name,
        "mode": "Absorbance",
        "wavelength_nm": 600,
        "date_utc": (root.get("Date") or "").strip(),
        "time_start_utc": time_start_utc,
        "time_end_utc": time_end_utc,
        "time_start_local": format_local_ms(dt_start) if dt_start else None,
        "time_end_local": format_local_ms(dt_end) if dt_end else None,
        "start_epoch": round(dt_start.timestamp(), 6) if dt_start else None,
        "end_epoch": round(dt_end.timestamp(), 6) if dt_end else None,
        "measurement_duration_sec": dur_sec,
        "total_wells": len(ordered_wells),
        "measured_count": len(measured_vals),
        "over_count": len(over_wells_sorted),
        "over_wells": over_wells_sorted,
        "d28_od600_strict_pass": len(over_wells_sorted) == 0 and len(measured_vals) == 96,
        "evidence_level": EVIDENCE_L1_RAW_XML,
        "stats": {
            "min": round(min(measured_vals), 6) if measured_vals else None,
            "max": round(max(measured_vals), 6) if measured_vals else None,
            "mean": round(sum(measured_vals) / len(measured_vals), 6) if measured_vals else None,
            "col_means": col_means,
        },
        "wells": ordered_wells,
    }


def _decode_labware_position(raw_lp: Any) -> dict[str, Any]:
    if isinstance(raw_lp, dict):
        return raw_lp
    if isinstance(raw_lp, str) and raw_lp.strip():
        try:
            obj = json.loads(raw_lp)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
    return {}


def _classify_synpan_event(step_name: str, step_info: str, lp_str: str) -> dict[str, str]:
    sn = step_name or ""
    si = step_info or ""
    lp = lp_str or ""
    if "酶标仪200pro出板" in sn:
        return {"device": "reader_200pro", "station": "reader", "action": "tray_out"}
    if "酶标仪200pro入板" in sn:
        return {"device": "reader_200pro", "station": "reader", "action": "tray_in"}
    if "移液工作站_3_1" in sn:
        return {"device": "hans_arm_rail", "station": "3-1", "action": "move_rail_3_1"}
    if "移液工作站_4_1" in sn:
        return {"device": "hans_arm_rail", "station": "4-1", "action": "move_rail_4_1"}
    if "转向台_1_1" in sn:
        return {"device": "hans_arm_rail", "station": "turntable", "action": "move_rail_turntable"}
    if "酶标仪200pro_1_1" in sn:
        return {"device": "hans_arm_rail", "station": "reader", "action": "move_rail_reader"}
    if "带板转向" in sn:
        return {"device": "turntable", "station": "turntable", "action": "rotate_with_plate"}
    if sn == "转向":
        return {"device": "turntable", "station": "turntable", "action": "rotate_empty"}
    if "机器人夹取物料" in sn:
        st = "3-1" if "3_1" in lp else ("turntable" if "转向台" in lp else ("reader" if "酶标仪" in lp else "arm"))
        return {"device": "hans_arm_rail", "station": st, "action": "pick_plate"}
    if "机器人放置物料" in sn:
        st = "4-1" if "4_1" in lp else ("turntable" if "转向台" in lp else ("reader" if "酶标仪" in lp else "arm"))
        return {"device": "hans_arm_rail", "station": st, "action": "place_plate"}
    if sn == "功能" and ("酶标仪" in lp or "OD =" in si or "测量" in si):
        return {"device": "reader_200pro", "station": "reader", "action": "measure_od600"}
    return {"device": "synpan_orchestrator", "station": "4-1" if "4_1" in lp else "3-1", "action": "orchestrator_status"}


def parse_synpan_events_json(events_path: Path) -> dict[str, Any]:
    """Parse a Synpan task events JSON (such as `island/events.json` or raw exported task logs)."""
    raw_bytes = events_path.read_bytes()
    raw = json.loads(raw_bytes.decode("utf-8-sig"))

    if isinstance(raw, list):
        raw_events = raw
        meta: dict[str, Any] = {}
    elif isinstance(raw, dict):
        raw_events = (
            raw.get("events")
            or raw.get("records")
            or (raw.get("data") if isinstance(raw.get("data"), list) else None)
            or []
        )
        meta = raw
    else:
        raise ValueError(f"Unsupported Synpan events JSON structure in {events_path.name}")

    start_ms = meta.get("startMs")
    finish_ms = meta.get("finishMs")

    # Determine task_t0 from startMs or first "任务启动成功" / first event
    task_t0_epoch: float | None = None
    if isinstance(start_ms, (int, float)):
        task_t0_epoch = float(start_ms) / 1000.0
    else:
        for ev in raw_events:
            if "启动" in str(ev.get("stepName") or "") and ev.get("createTime"):
                task_t0_epoch = parse_local_timestamp(str(ev["createTime"])).timestamp()
                break
        if task_t0_epoch is None and raw_events and raw_events[0].get("createTime"):
            task_t0_epoch = parse_local_timestamp(str(raw_events[0]["createTime"])).timestamp()

    parsed_events: list[dict[str, Any]] = []
    plate_owner = "hotel_3_1"
    tray_open = False
    turntable_angle = 0
    embedded_od_payload: dict[str, Any] | None = None

    for idx, ev in enumerate(raw_events, start=1):
        create_time = str(ev.get("createTime") or "")
        dt = parse_local_timestamp(create_time)
        ep = dt.timestamp()
        step_name = str(ev.get("stepName") or "")
        step_info = str(ev.get("stepInfo") or "")
        lp_raw = ev.get("labwarePosition")
        lp_str = lp_raw if isinstance(lp_raw, str) else json.dumps(lp_raw or {}, ensure_ascii=False)
        lp_dict = _decode_labware_position(lp_raw)
        status_code = ev.get("statusCode")

        if "OD = {" in step_info and embedded_od_payload is None:
            json_part = step_info.split("OD = ", 1)[1].strip()
            try:
                embedded_od_payload = json.loads(json_part)
            except json.JSONDecodeError:
                pass

        info_clean = (
            step_info.split("OD = {")[0].strip() + " [OD 96-well payload parsed separately]"
            if "OD = {" in step_info
            else step_info
        )
        cls = _classify_synpan_event(step_name, step_info, lp_str)
        action = cls["action"]
        station = cls["station"]

        if action == "tray_out":
            tray_open = True
            if plate_owner == "reader_internal":
                plate_owner = "reader_tray"
        elif action == "tray_in":
            tray_open = False
            if plate_owner == "reader_tray" and status_code == 1:
                plate_owner = "reader_internal"
        elif action == "pick_plate" and status_code == 1:
            plate_owner = "hans_gripper"
        elif action == "place_plate" and status_code == 1:
            if station == "turntable":
                plate_owner = "turntable"
            elif station == "reader":
                plate_owner = "reader_tray"
            elif station == "4-1":
                plate_owner = "hotel_4_1"
            elif station == "3-1":
                plate_owner = "hotel_3_1"
        elif action == "rotate_with_plate" and status_code == 1:
            turntable_angle = 90 if turntable_angle == 0 else 0

        parsed_events.append(
            {
                "index": idx,
                "time_local": format_local_ms(dt),
                "time_raw": create_time,
                "epoch_sec": round(ep, 6),
                "task_t_sec": round(ep - task_t0_epoch, 3) if task_t0_epoch is not None else 0.0,
                "step_name": step_name,
                "component_name": ev.get("componentName"),
                "step_info": info_clean,
                "status_code": status_code,
                "labware_position": lp_dict,
                "device": cls["device"],
                "station": station,
                "action": action,
                "plate_owner": plate_owner,
                "tray_open": tray_open,
                "turntable_angle_deg": turntable_angle,
                "evidence_level": EVIDENCE_L1_SYNPAN_EVENT,
            }
        )

    duration_sec: float | None = None
    if isinstance(start_ms, (int, float)) and isinstance(finish_ms, (int, float)):
        duration_sec = round((float(finish_ms) - float(start_ms)) / 1000.0, 3)
    elif len(parsed_events) >= 2:
        duration_sec = round(parsed_events[-1]["epoch_sec"] - parsed_events[0]["epoch_sec"], 3)

    return {
        "schema": "D28.SynpanEvents.Parsed.v1",
        "source_name": events_path.name,
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "order_no": meta.get("order") or meta.get("orderNo"),
        "task_no": meta.get("task") or meta.get("taskNo"),
        "task_name": meta.get("taskName"),
        "craft_version": meta.get("version"),
        "order_status": meta.get("orderStatus"),
        "task_status": meta.get("taskStatus"),
        "material": meta.get("material"),
        "start_ms": start_ms,
        "finish_ms": finish_ms,
        "duration_sec": duration_sec,
        "positions_after": meta.get("positions") or [],
        "embedded_od_present": embedded_od_payload is not None,
        "event_count": len(parsed_events),
        "events": parsed_events,
        "evidence_level": EVIDENCE_L1_SYNPAN_EVENT,
    }


def parse_cycle_ledger(ledger_path: Path, report_path: Path | None = None) -> dict[str, Any]:
    """Parse a D28 `cycle-ledger.json` (and optional `report.json`) receipt."""
    raw_bytes = ledger_path.read_bytes()
    ledger = json.loads(raw_bytes.decode("utf-8-sig"))
    report = ledger.get("report") if isinstance(ledger.get("report"), dict) else {}
    if report_path is not None and report_path.is_file():
        rep_raw = json.loads(report_path.read_text(encoding="utf-8-sig"))
        merged = dict(report)
        merged.update(rep_raw)
        report = merged

    started_utc = report.get("startedAt") or ledger.get("updatedAt") or ledger.get("at")
    finished_utc = report.get("finishedAt")
    dt_start = _parse_iso_utc(str(started_utc)) if started_utc else None
    dt_end = _parse_iso_utc(str(finished_utc)) if finished_utc else None

    dur = report.get("taskDurationSeconds")
    if dur is None and dt_start and dt_end:
        dur = round((dt_end - dt_start).total_seconds(), 3)

    return {
        "schema": "D28.SynpanCycleLedger.Parsed.v1",
        "source_name": ledger_path.name,
        "sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "stage": ledger.get("stage"),
        "ok": report.get("ok", ledger.get("ok")),
        "error": report.get("error", ledger.get("error")),
        "order_id": report.get("newOrderId") or ledger.get("newOrderId"),
        "order_no": report.get("newOrderNo") or ledger.get("newOrderNo"),
        "task_id": report.get("newTaskId") or ledger.get("newTaskId"),
        "task_no": report.get("newTaskNo"),
        "task_name": report.get("taskName"),
        "started_at_utc": started_utc,
        "finished_at_utc": finished_utc,
        "started_at_local": format_local_ms(dt_start) if dt_start else None,
        "finished_at_local": format_local_ms(dt_end) if dt_end else None,
        "start_epoch": round(dt_start.timestamp(), 6) if dt_start else None,
        "end_epoch": round(dt_end.timestamp(), 6) if dt_end else None,
        "task_duration_sec": round(float(dur), 3) if dur is not None else None,
        "transitions": report.get("taskTransitions") or [],
        "status_before": report.get("statusBefore") or {},
        "evidence_level": EVIDENCE_L1_SYNPAN_EVENT,
    }


def parse_synpan_error_log(log_path: Path) -> list[dict[str, Any]]:
    """Parse Synpan / TecanBio200ProEPlex driver error log entries (e.g. FormatException on OVER)."""
    if not log_path.is_file():
        return []
    text = log_path.read_text(encoding="utf-8-sig", errors="replace")
    hits: list[dict[str, Any]] = []
    ts_re = re.compile(r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?)")
    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        if any(k in line for k in ("FormatException", "TecanBio200ProEPlex", "输入字符串的格式不正确", "OVER", "Exception")):
            m = ts_re.search(line)
            ts_local = None
            if m:
                try:
                    ts_local = format_local_ms(parse_local_timestamp(m.group(1)))
                except ValueError:
                    ts_local = m.group(1)
            hits.append(
                {
                    "source_file": log_path.name,
                    "line_no": line_no,
                    "timestamp_local": ts_local,
                    "message": line[:400],
                    "is_format_exception": ("FormatException" in line or "输入字符串的格式不正确" in line),
                    "evidence_level": EVIDENCE_L1_SYNPAN_EVENT,
                }
            )
    return hits


def _make_segment(
    template: dict[str, Any],
    start_epoch: float,
    end_epoch: float,
    base_epoch: float,
    evidence_level: str,
    evidence_sources: list[str],
    *,
    executed: bool = True,
    notes: str = "",
) -> dict[str, Any]:
    s_ep = float(start_epoch)
    e_ep = max(s_ep, float(end_epoch))
    return {
        "segment_index": template["segment_index"],
        "owner": template["owner"],
        "label_zh": template["label_zh"],
        "label_en": template["label_en"],
        "plate_orientation_deg": template["plate_orientation_deg"],
        "tray_open": template["tray_open"],
        "executed": executed,
        "start_epoch": round(s_ep, 6),
        "end_epoch": round(e_ep, 6),
        "start_ts_local": format_local_ms(datetime.fromtimestamp(s_ep, tz=TZ_SHANGHAI)),
        "end_ts_local": format_local_ms(datetime.fromtimestamp(e_ep, tz=TZ_SHANGHAI)),
        "duration_sec": round(e_ep - s_ep, 3),
        "relative_start_sec": round(s_ep - base_epoch, 3),
        "relative_end_sec": round(e_ep - base_epoch, 3),
        "evidence_level": evidence_level,
        "evidence_sources": evidence_sources,
        "notes": notes,
    }


def _extract_synpan_event_boundaries(synpan_events: dict[str, Any]) -> dict[int, tuple[float, float, list[str]]]:
    """Extract exact L1_SYNPAN_EVENT boundaries for segments 3..13 from a full Synpan event list."""
    evs = synpan_events.get("events") or []
    if not evs:
        return {}

    def _first(pred) -> dict[str, Any] | None:
        return next((e for e in evs if pred(e)), None)

    def _after(after_idx: int, pred) -> dict[str, Any] | None:
        return next((e for e in evs if e["index"] > after_idx and pred(e)), None)

    # Task start (prefer "任务启动成功" or first tray_out / move_rail_3_1)
    ev_start = (
        _first(lambda e: "任务启动成功" in e["step_name"])
        or _first(lambda e: e["action"] in ("tray_out", "move_rail_3_1"))
        or evs[0]
    )
    ev_pick_3_1_done = _after(
        ev_start["index"] - 1,
        lambda e: e["action"] == "pick_plate" and e["status_code"] == 1,
    )
    if not ev_pick_3_1_done:
        return {}

    ev_place_tt1_done = _after(
        ev_pick_3_1_done["index"],
        lambda e: e["action"] == "place_plate" and e["station"] == "turntable" and e["status_code"] == 1,
    )
    ev_pick_tt1_done = (
        _after(
            ev_place_tt1_done["index"],
            lambda e: e["action"] == "pick_plate" and e["status_code"] == 1,
        )
        if ev_place_tt1_done
        else None
    )
    ev_place_reader_done = (
        _after(
            ev_pick_tt1_done["index"],
            lambda e: e["action"] == "place_plate" and e["station"] == "reader" and e["status_code"] == 1,
        )
        if ev_pick_tt1_done
        else None
    )
    ev_tray_in_done = (
        _after(
            ev_place_reader_done["index"],
            lambda e: e["action"] == "tray_in" and e["status_code"] == 1,
        )
        if ev_place_reader_done
        else None
    )
    ev_tray_out2_start = (
        _after(
            ev_tray_in_done["index"],
            lambda e: e["action"] == "tray_out" and e["status_code"] == 0,
        )
        if ev_tray_in_done
        else None
    )
    ev_pick_reader_done = (
        _after(
            ev_tray_out2_start["index"],
            lambda e: e["action"] == "pick_plate" and e["status_code"] == 1,
        )
        if ev_tray_out2_start
        else None
    )
    ev_place_tt2_done = (
        _after(
            ev_pick_reader_done["index"],
            lambda e: e["action"] == "place_plate" and e["station"] == "turntable" and e["status_code"] == 1,
        )
        if ev_pick_reader_done
        else None
    )
    ev_pick_tt2_done = (
        _after(
            ev_place_tt2_done["index"],
            lambda e: e["action"] == "pick_plate" and e["status_code"] == 1,
        )
        if ev_place_tt2_done
        else None
    )
    ev_place_4_1_done = (
        _after(
            ev_pick_tt2_done["index"],
            lambda e: e["action"] == "place_plate" and e["station"] == "4-1" and e["status_code"] == 1,
        )
        if ev_pick_tt2_done
        else None
    )
    ev_last = evs[-1]

    required = (
        ev_start,
        ev_pick_3_1_done,
        ev_place_tt1_done,
        ev_pick_tt1_done,
        ev_place_reader_done,
        ev_tray_in_done,
        ev_tray_out2_start,
        ev_pick_reader_done,
        ev_place_tt2_done,
        ev_pick_tt2_done,
        ev_place_4_1_done,
    )
    if any(x is None for x in required):
        return {}

    return {
        3: (ev_start["epoch_sec"], ev_pick_3_1_done["epoch_sec"], [f"synpan_ev#{ev_start['index']}..#{ev_pick_3_1_done['index']}"]),
        4: (ev_pick_3_1_done["epoch_sec"], ev_place_tt1_done["epoch_sec"], [f"synpan_ev#{ev_pick_3_1_done['index']}..#{ev_place_tt1_done['index']}"]),
        5: (ev_place_tt1_done["epoch_sec"], ev_pick_tt1_done["epoch_sec"], [f"synpan_ev#{ev_place_tt1_done['index']}..#{ev_pick_tt1_done['index']}"]),
        6: (ev_pick_tt1_done["epoch_sec"], ev_place_reader_done["epoch_sec"], [f"synpan_ev#{ev_pick_tt1_done['index']}..#{ev_place_reader_done['index']}"]),
        7: (ev_place_reader_done["epoch_sec"], ev_tray_in_done["epoch_sec"], [f"synpan_ev#{ev_place_reader_done['index']}..#{ev_tray_in_done['index']}"]),
        8: (ev_tray_in_done["epoch_sec"], ev_tray_out2_start["epoch_sec"], [f"synpan_ev#{ev_tray_in_done['index']}..#{ev_tray_out2_start['index']}"]),
        9: (ev_tray_out2_start["epoch_sec"], ev_pick_reader_done["epoch_sec"], [f"synpan_ev#{ev_tray_out2_start['index']}..#{ev_pick_reader_done['index']}"]),
        10: (ev_pick_reader_done["epoch_sec"], ev_place_tt2_done["epoch_sec"], [f"synpan_ev#{ev_pick_reader_done['index']}..#{ev_place_tt2_done['index']}"]),
        11: (ev_place_tt2_done["epoch_sec"], ev_pick_tt2_done["epoch_sec"], [f"synpan_ev#{ev_place_tt2_done['index']}..#{ev_pick_tt2_done['index']}"]),
        12: (ev_pick_tt2_done["epoch_sec"], ev_place_4_1_done["epoch_sec"], [f"synpan_ev#{ev_pick_tt2_done['index']}..#{ev_place_4_1_done['index']}"]),
        13: (ev_place_4_1_done["epoch_sec"], ev_last["epoch_sec"], [f"synpan_ev#{ev_place_4_1_done['index']}..#{ev_last['index']}"]),
    }


def map_to_standard_13_segments(
    *,
    fluent_schedule: dict[str, Any] | None = None,
    synpan_events: dict[str, Any] | None = None,
    cycle_ledger: dict[str, Any] | None = None,
    xml_parsed: dict[str, Any] | None = None,
    return_run: dict[str, Any] | None = None,
    synpan_end_override_epoch: float | None = None,
) -> list[dict[str, Any]]:
    """Build the canonical 13-segment single-plate ownership sequence with exact timestamps & evidence levels."""
    tpl_by_idx = {t["segment_index"]: t for t in STANDARD_13_OWNERSHIP_SEGMENTS}

    # Determine global base_epoch (start of the run)
    ev_bounds = _extract_synpan_event_boundaries(synpan_events) if synpan_events else {}
    if fluent_schedule is not None:
        base_epoch = float(fluent_schedule["pipette_phase"]["start_epoch"])
    elif 3 in ev_bounds:
        base_epoch = ev_bounds[3][0]
    elif cycle_ledger and cycle_ledger.get("start_epoch") is not None:
        base_epoch = float(cycle_ledger["start_epoch"])
    elif xml_parsed and xml_parsed.get("start_epoch") is not None:
        base_epoch = float(xml_parsed["start_epoch"]) - 50.0
    else:
        raise ValueError("Insufficient timestamp anchors to build 13-segment ownership timeline")

    segments: list[dict[str, Any]] = []

    # Segments 1 & 2: Fluent deck 33/4 + RGA gripper to 3-1
    if fluent_schedule is not None:
        pp = fluent_schedule["pipette_phase"]
        rga = fluent_schedule.get("rga_transfer_phase")
        seg1_ev = EVIDENCE_L2_TRACE_LOG if fluent_schedule.get("trace_aligned") else EVIDENCE_L1_AUDIT_TRAIL
        seg2_ev = rga["evidence_level"] if rga else EVIDENCE_L2_WORKLIST_SCHEDULED
        segments.append(
            _make_segment(
                tpl_by_idx[1],
                pp["start_epoch"],
                pp["end_epoch"],
                base_epoch,
                seg1_ev,
                [f"Fluent AuditTrail ({fluent_schedule['method']})"],
            )
        )
        if rga is not None:
            segments.append(
                _make_segment(
                    tpl_by_idx[2],
                    rga["start_epoch"],
                    rga["end_epoch"],
                    base_epoch,
                    seg2_ev,
                    [f"Fluent AuditTrail end={fluent_schedule['audit_end_ts_local']}"],
                )
            )
        else:
            segments.append(
                _make_segment(
                    tpl_by_idx[2],
                    pp["end_epoch"],
                    pp["end_epoch"],
                    base_epoch,
                    EVIDENCE_L2_WORKLIST_SCHEDULED,
                    ["No RGA transfer phase"],
                    executed=False,
                )
            )
        fluent_end_ep = float(rga["end_epoch"] if rga else pp["end_epoch"])
    else:
        # Plate starts already seated at hotel 3-1 (e.g. empty-plate island run)
        segments.append(
            _make_segment(
                tpl_by_idx[1],
                base_epoch,
                base_epoch,
                base_epoch,
                EVIDENCE_L1_SYNPAN_EVENT,
                ["Plate pre-seated at 3-1 before Synpan task start"],
                executed=False,
                notes="本实验空板起始即位于 3-1，无 Fluent 机内加液阶段",
            )
        )
        segments.append(
            _make_segment(
                tpl_by_idx[2],
                base_epoch,
                base_epoch,
                base_epoch,
                EVIDENCE_L1_SYNPAN_EVENT,
                ["Plate pre-seated at 3-1 before Synpan task start"],
                executed=False,
                notes="本实验空板起始即位于 3-1，无 Fluent RGA 送板阶段",
            )
        )
        fluent_end_ep = base_epoch

    # Segments 3..13: Prefer L1_SYNPAN_EVENT boundaries when full events exist;
    # otherwise anchor seg 8 to L1_RAW_XML and scale segs 3..7 and 9..13 using timing proportions (L3_KINEMATIC_INTERP).
    if ev_bounds:
        for seg_idx in range(3, 14):
            s_ep, e_ep, srcs = ev_bounds[seg_idx]
            ev_lvl = EVIDENCE_L1_SYNPAN_EVENT
            if seg_idx == 3 and fluent_schedule is not None and fluent_end_ep < s_ep:
                # Include dwell time at 3-1 between Fluent finish and Synpan pick
                s_ep = fluent_end_ep
                srcs = [f"Fluent finish {fluent_schedule['audit_end_ts_local']}"] + srcs
            if seg_idx == 8 and xml_parsed is not None:
                ev_lvl = EVIDENCE_L1_RAW_XML
                srcs = srcs + [
                    f"Raw XML {xml_parsed['source_name']} ({xml_parsed['time_start_local']}..{xml_parsed['time_end_local']})"
                ]
            if seg_idx == 13 and return_run is not None and return_run.get("start_epoch"):
                ret_s = float(return_run["start_epoch"])
                if ret_s > e_ep:
                    e_ep = ret_s
                    srcs = srcs + [f"Until Fluent Return start {return_run['start_ts_local']}"]
            segments.append(
                _make_segment(tpl_by_idx[seg_idx], s_ep, e_ep, base_epoch, ev_lvl, srcs)
            )
    else:
        # Anchor to cycle_ledger + raw XML (L1_RAW_XML + L1_SYNPAN_EVENT outer bounds + L3_KINEMATIC_INTERP inner splits)
        if xml_parsed is None or xml_parsed.get("start_epoch") is None or xml_parsed.get("end_epoch") is None:
            raise ValueError("Raw XML Time_Start/Time_End required when per-step Synpan events are absent")

        xml_start = float(xml_parsed["start_epoch"])
        xml_end = float(xml_parsed["end_epoch"])
        synpan_start = (
            float(cycle_ledger["start_epoch"])
            if (cycle_ledger and cycle_ledger.get("start_epoch") is not None)
            else xml_start - 50.0
        )
        if synpan_end_override_epoch is not None:
            synpan_end = float(synpan_end_override_epoch)
        elif cycle_ledger and cycle_ledger.get("end_epoch") is not None:
            synpan_end = float(cycle_ledger["end_epoch"])
        else:
            synpan_end = xml_end + 45.0

        # Pre-read window: synpan_start -> xml_start (split across segments 3..7)
        # Note: segment 3 (hotel_3_1) begins at fluent_end_ep (dwell at 3-1) and ends when Hans picks plate.
        pre_window = max(10.0, xml_start - synpan_start)
        pre_total_w = sum(_REF_ISLAND_PRE_READ_WEIGHTS.values())
        cursor = synpan_start
        for seg_idx in (3, 4, 5, 6, 7):
            w = _REF_ISLAND_PRE_READ_WEIGHTS[seg_idx]
            nxt = xml_start if seg_idx == 7 else (cursor + pre_window * (w / pre_total_w))
            seg_s = fluent_end_ep if (seg_idx == 3 and fluent_schedule is not None and fluent_end_ep <= cursor) else cursor
            srcs = [
                f"Synpan ledger start={cycle_ledger['started_at_local']}" if cycle_ledger else "Synpan start estimate",
                f"Raw XML Time_Start={xml_parsed['time_start_local']}",
            ]
            segments.append(
                _make_segment(
                    tpl_by_idx[seg_idx],
                    seg_s,
                    nxt,
                    base_epoch,
                    EVIDENCE_L3_KINEMATIC_INTERP,
                    srcs,
                    notes="外边界由 L1 日志/XML 锚定，中间交接子段按 实测比例插值（待补全星磐逐条事件后自动升级 L1）",
                )
            )
            cursor = nxt

        # Segment 8: reader_internal — directly anchored to L1_RAW_XML!
        segments.append(
            _make_segment(
                tpl_by_idx[8],
                xml_start,
                xml_end,
                base_epoch,
                EVIDENCE_L1_RAW_XML,
                [f"Raw XML {xml_parsed['source_name']} ({xml_parsed['time_start_local']}..{xml_parsed['time_end_local']})"],
            )
        )

        # Post-read window: xml_end -> synpan_end (split across segments 9..13)
        post_window = max(10.0, synpan_end - xml_end)
        # If there was a long fault pause (e.g. M3-R1 FormatException recovery ~26 min),
        # keep segment 9..12 at realistic transfer durations and put the fault/recovery dwell in segment 9 (reader_tray/fault) or 13!
        if post_window > 180.0:
            # Cap mechanical transfer segments 10..12 to nominal durations; segment 9 absorbs reader recovery pause
            nominal_10_13 = (
                _REF_ISLAND_POST_READ_WEIGHTS[10]
                + _REF_ISLAND_POST_READ_WEIGHTS[11]
                + _REF_ISLAND_POST_READ_WEIGHTS[12]
                + _REF_ISLAND_POST_READ_WEIGHTS[13]
            )
            seg9_end = max(xml_end + 11.0, synpan_end - nominal_10_13)
            seg_times = {
                9: (xml_end, seg9_end),
                10: (seg9_end, seg9_end + _REF_ISLAND_POST_READ_WEIGHTS[10]),
                11: (
                    seg9_end + _REF_ISLAND_POST_READ_WEIGHTS[10],
                    seg9_end + _REF_ISLAND_POST_READ_WEIGHTS[10] + _REF_ISLAND_POST_READ_WEIGHTS[11],
                ),
                12: (
                    seg9_end + _REF_ISLAND_POST_READ_WEIGHTS[10] + _REF_ISLAND_POST_READ_WEIGHTS[11],
                    synpan_end - _REF_ISLAND_POST_READ_WEIGHTS[13],
                ),
                13: (synpan_end - _REF_ISLAND_POST_READ_WEIGHTS[13], synpan_end),
            }
        else:
            post_total_w = sum(_REF_ISLAND_POST_READ_WEIGHTS.values())
            c_post = xml_end
            seg_times = {}
            for seg_idx in (9, 10, 11, 12, 13):
                w = _REF_ISLAND_POST_READ_WEIGHTS[seg_idx]
                nxt = synpan_end if seg_idx == 13 else (c_post + post_window * (w / post_total_w))
                seg_times[seg_idx] = (c_post, nxt)
                c_post = nxt

        for seg_idx in (9, 10, 11, 12, 13):
            s_ep, e_ep = seg_times[seg_idx]
            srcs = [f"Raw XML Time_End={xml_parsed['time_end_local']}"]
            if cycle_ledger and cycle_ledger.get("finished_at_local"):
                srcs.append(f"Synpan ledger finished={cycle_ledger['finished_at_local']}")
            if seg_idx == 13 and return_run is not None and return_run.get("start_epoch"):
                ret_s = float(return_run["start_epoch"])
                if ret_s > e_ep:
                    e_ep = ret_s
                    srcs.append(f"Until Fluent Return start {return_run['start_ts_local']}")
            segments.append(
                _make_segment(
                    tpl_by_idx[seg_idx],
                    s_ep,
                    e_ep,
                    base_epoch,
                    EVIDENCE_L3_KINEMATIC_INTERP,
                    srcs,
                    notes="外边界由 L1 XML/账本锚定，中间交接子段按 实测比例插值",
                )
            )

    return segments
