"""Natural Language -> Non-Operational 3D Previz Storyboard Compiler for MetaBioFab D28.

Deterministic bilingual (Chinese + English) compiler producing schema-validated storyboard.json
for 3D visual demonstration only (`non_operational: true`, `evidence_level: "visual_illustration"`).
"""

from __future__ import annotations

import argparse
import json
import re
from typing import Any

from metabiofab_d28 import MODEL_STANDARD
from metabiofab_d28.evidence.common import sanitize_text

from .chassis import FLUENT_FAMILY, MODEL_HINT

STORYBOARD_SCHEMA = "metabiofab.d28.nl_storyboard.v1"
SAFETY_NOTICE_ZH = "仅用于非操作性三维展示预演，不可直接驱动真机。"
SAFETY_NOTICE_EN = "Non-operational 3D visual previz only. Must NOT be used to drive physical lab hardware."

DEVICES: dict[str, dict[str, str]] = {
    "fluent780_fca": {
        "id": "fluent780_fca",
        "name_zh": "Fluent 780 FCA 8通道移液臂",
        "name_en": "Fluent 780 FCA 8-Channel Arm",
        "zone": "fluent_deck",
    },
    "fluent780_mca96": {
        "id": "fluent780_mca96",
        "name_zh": "Fluent 780 MCA96 96通道移液头",
        "name_en": "Fluent 780 MCA96 96-Channel Head",
        "zone": "fluent_deck",
    },
    "fluent780_rga": {
        "id": "fluent780_rga",
        "name_zh": "Fluent 780 RGA 机内夹爪",
        "name_en": "Fluent 780 RGA Internal Gripper",
        "zone": "fluent_deck",
    },
    "hans_arm_rail": {
        "id": "hans_arm_rail",
        "name_zh": "大族 6 轴机械臂 + 第七轴中轨",
        "name_en": "Hans 6-Axis Arm + 7th-Axis Linear Rail",
        "zone": "arm_reader",
    },
    "turntable": {
        "id": "turntable",
        "name_zh": "岛台转向台",
        "name_en": "Plate Orientation Turntable",
        "zone": "arm_reader",
    },
    "reader_200pro": {
        "id": "reader_200pro",
        "name_zh": "Infinite 200 PRO 酶标仪",
        "name_en": "Tecan Infinite 200 PRO Plate Reader",
        "zone": "arm_reader",
    },
    "centrifuge_gantry": {
        "id": "centrifuge_gantry",
        "name_zh": "Hettich 离心机装板龙门",
        "name_en": "Hettich Centrifuge Loading Gantry",
        "zone": "centrifuge_xpeel",
    },
    "xpeel": {
        "id": "xpeel",
        "name_zh": "Brooks XPeel 揭膜机",
        "name_en": "Brooks XPeel Automated De-sealer",
        "zone": "centrifuge_xpeel",
    },
}

STATIONS: dict[str, dict[str, str]] = {
    "27/4": {"id": "27/4", "label_zh": "27/4 1000µL 吸头位", "label_en": "27/4 1000µL Tip Rack"},
    "waste_chute": {"id": "waste_chute", "label_zh": "废吸头槽", "label_en": "Tip Waste Chute"},
    "33/4": {"id": "33/4", "label_zh": "33/4 96孔透明底黑板位", "label_en": "33/4 96-Well Assay Plate"},
    "33/5": {"id": "33/5", "label_zh": "33/5 12槽试剂槽", "label_en": "33/5 12-Channel Trough"},
    "3-1": {"id": "3-1", "label_zh": "3-1 出板交接位 (Hotel Pos 11)", "label_en": "3-1 Outbound Handover (Pos 11)"},
    "4-1": {"id": "4-1", "label_zh": "4-1 回板交接位 (Hotel Pos 16)", "label_en": "4-1 Inbound Handover (Pos 16)"},
    "turntable": {"id": "turntable", "label_zh": "转向台 (90° 换向)", "label_en": "Turntable (90° Orientation)"},
    "reader": {"id": "reader", "label_zh": "Infinite 200 PRO 读板托盘", "label_en": "Infinite 200 PRO Reader Tray"},
    "centrifuge": {"id": "centrifuge", "label_zh": "Hettich 离心机装板位", "label_en": "Hettich Centrifuge Bay"},
    "xpeel": {"id": "xpeel", "label_zh": "Brooks XPeel 揭膜工位", "label_en": "Brooks XPeel Stage"},
}

D28_STATIONS = frozenset(STATIONS)
D28_DEVICES = frozenset(DEVICES)
for _model, _spec in FLUENT_FAMILY.items():
    for _arm in _spec["arms"]:
        _id = f"fluent{_model}_{_arm.lower()}"
        DEVICES.setdefault(_id, {"id": _id, "name_zh": f"Fluent {_model} {_arm}",
                                 "name_en": f"Fluent {_model} {_arm}", "zone": "fluent_deck"})
    for _id in _spec["preview_stations_mm"]:
        STATIONS[_id] = {"id": _id, "label_zh": _id, "label_en": _id}


PRESET_SCENARIOS: list[dict[str, str]] = [
    {
        "id": "preset_ink_full_loop",
        "title_zh": "① 蓝墨水加液→RGA交接→机械臂经转向台送入酶标仪读板全流程",
        "title_en": "1. Blue Ink Dispense → RGA Handover → Turntable → Reader Full Loop",
        "prompt": (
            "Fluent 780 FCA 8通道从 27/4 取吸头，从 33/5 吸取蓝墨水加液至 33/4 孔板，"
            "然后 RGA 机内夹爪将板交接至 3-1，大族机械臂沿中轨取板经转向台 90度转向送入 Infinite 200 PRO 酶标仪读 OD600，"
            "最后机械臂经转向台送回 4-1 并由 RGA 收回 33/4。"
        ),
    },
    {
        "id": "preset_fca8_gradient",
        "title_zh": "② Fluent 780 机内 8 通道梯度稀释特写",
        "title_en": "2. Fluent 780 Internal 8-Channel Serial Gradient Dilution Close-up",
        "prompt": (
            "Fluent 780 FCA 8通道在 27/4 取 1000µL 吸头，从 33/5 吸取清水与蓝墨水在 33/4 进行 8 通道梯度稀释混匀，完成后退头。"
        ),
    },
    {
        "id": "preset_island_parallel",
        "title_zh": "③ 全岛多设备并行协同演示",
        "title_en": "3. Multi-Device Parallel Island Choreography",
        "prompt": (
            "Fluent 780 MCA96 在 33/4 执行 96通道整板移液，同时大族机械臂将待测板送入 Brooks XPeel 揭膜机揭膜，"
            "接着经 Hettich 离心机装板龙门离心，随后经转向台送入 Infinite 200 PRO 酶标仪进行 600nm 吸光度扫描。"
        ),
    },
    {
        "id": "preset_Island_replay",
        "title_zh": "④ 整岛空板读板路线预演",
        "title_en": "4. Island Empty-Plate Reader Transfer Previz",
        "prompt": (
            "大族机械臂从 3-1 取空板送至转向台转向，然后装入 Infinite 200 PRO 酶标仪测量 OD600，"
            "读板结束后出板经转向台回程放回 4-1。"
        ),
    },
    {
        "id": "preset_recovery_avoidance",
        "title_zh": "⑤ 异常恢复与机械臂安全避让演示",
        "title_en": "5. Fault Recovery & Robot Safe-Avoidance Previz",
        "prompt": (
            "酶标仪检测到 OVER 饱和异常告警，暂停任务并触发大族机械臂安全避让回安全点，"
            "确认无干涉后出板经转向台送回 4-1，再由 Fluent RGA 回收孔板至 33/4。"
        ),
    },
]

_SPLIT_RE = re.compile(r"(?:->|→|然后|接着|随后|之后|最后|再由|再|同时|并行|then|next|followed by|afterward|finally|simultaneously|in parallel|while|[;；。\n]+)", re.IGNORECASE)


def _has_any(text: str, keywords: tuple[str, ...]) -> bool:
    low = text.lower()
    return any(k in low for k in keywords)


def _extract_stations(text: str) -> list[str]:
    found: list[str] = []
    checks: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("27/4", ("27/4", "tip rack", "吸头")),
        ("33/5", ("33/5", "trough", "12槽", "试剂槽", "蓝墨水", "清水", "reagent")),
        ("33/4", ("33/4", "黑板", "assay plate", "孔板", "33-4")),
        ("3-1", ("3-1", "3_1", "pos 11", "出板交接")),
        ("4-1", ("4-1", "4_1", "pos 16", "回板交接")),
        ("turntable", ("turntable", "转向台", "转向", "rotate", "90度")),
        ("reader", ("reader", "infinite", "200 pro", "200pro", "酶标仪", "读板", "od600", "600nm", "600 nm", "absorbance", "吸光度")),
        ("centrifuge", ("centrifuge", "hettich", "离心机", "离心", "龙门", "gantry", "spin")),
        ("xpeel", ("xpeel", "brooks", "揭膜", "撕膜", "peel", "deseal", "de-seal")),
    )
    for st_id, kws in checks:
        if _has_any(text, kws):
            found.append(st_id)
    return found


def compile_nl_storyboard(prompt: str, preset_id: str | None = None,
                          instrument_model: str = "780") -> dict[str, Any]:
    """Compile a Chinese or English natural language experiment prompt into a validated storyboard."""
    model = str(instrument_model)
    if model not in FLUENT_FAMILY:
        raise ValueError(MODEL_HINT)
    spec = FLUENT_FAMILY[model]
    warnings = []
    clean_prompt = sanitize_text((prompt or "").strip())
    if not clean_prompt:
        if spec["has_island"]:
            warnings.append("描述为空。以下是 D28 默认示例，请输入实验描述或选择预设。")
            clean_prompt = PRESET_SCENARIOS[0]["prompt"]
        else:
            warnings.append("描述为空。请输入实验描述或选择预设。")

    low = clean_prompt.lower()
    clauses = [c.strip() for c in _SPLIT_RE.split(clean_prompt) if c.strip()]
    is_parallel_hint = _has_any(clean_prompt, ("同时", "并行", "simultaneously", "in parallel"))

    want_fca = _has_any(low, ("fca", "8通道", "八通道", "加液", "移液", "吸液", "吐液", "稀释", "gradient", "dilution", "pipette", "dispense", "aspirate", "蓝墨水", "ink", "清水", "water", "27/4", "33/5"))
    want_mca = _has_any(low, ("mca96", "mca", "96通道", "整板移液", "96-channel", "stamp"))
    want_rga = _has_any(low, ("rga", "机内夹爪", "交接", "收回", "回收", "33/4", "return", "internal gripper"))
    want_arm = _has_any(low, ("机械臂", "大族", "中轨", "导轨", "第七轴", "hans", "robot", "arm", "rail", "搬运", "转运", "transfer", "transport", "4-1")) or (
        _has_any(low, ("3-1",)) and not want_rga
    )
    want_turntable = _has_any(low, ("转向台", "转向", "turntable", "rotate", "90度"))
    want_reader = _has_any(low, ("酶标仪", "读板", "od600", "600nm", "600 nm", "infinite", "200 pro", "200pro", "reader", "absorbance", "吸光度", "测量"))
    want_centrifuge = _has_any(low, ("离心机", "离心", "hettich", "龙门", "centrifuge", "gantry", "spin"))
    want_xpeel = _has_any(low, ("xpeel", "brooks", "揭膜", "撕膜", "peel", "deseal", "de-seal"))
    want_recovery = _has_any(low, ("异常", "避让", "恢复", "告警", "over", "fault", "recovery", "avoid", "pause", "safe park", "安全点"))
    want_gradient = _has_any(low, ("梯度", "稀释", "混匀", "gradient", "serial dilution", "mix"))
    want_return_33_4 = _has_any(low, ("收回", "回收", "回到 33/4", "回 33/4", "return to 33/4", "back to 33/4"))

    if not spec["has_island"]:
        want_rga = want_rga or _has_any(low, ("搬板", "搬运", "transfer", "move plate"))
        if want_reader or want_turntable or want_centrifuge or want_xpeel or _has_any(low, ("大族", "hans", "整岛")):
            warnings.append(f"Fluent {model} 为独立工作站，已略过 D28 外部设备。")
        if want_mca and "MCA96" not in spec["arms"]:
            warnings.append("Fluent 480 无 MCA96。可改用 FCA 或 RGA 预演。")
            want_mca = False
            want_fca = _has_any(low, ("fca", "8通道", "8-channel"))
        if not warnings and not (want_rga or want_mca or want_fca):
            warnings.append("未识别到支持的动作。请尝试“FCA 加液”或“RGA 搬板”。")

    # The existing D28 default is the complete Fluent -> Reader loop.
    if spec["has_island"] and not any((want_fca, want_mca, want_rga, want_arm, want_turntable, want_reader,
                                      want_centrifuge, want_xpeel, want_recovery)):
        warnings.append("未识别到具体动作。以下是 D28 默认示例。")
        want_fca = want_rga = want_arm = want_turntable = want_reader = True

    steps: list[dict[str, Any]] = []
    t = 0.0
    plate_loc = "33/4" if (want_fca or want_mca or want_rga) else ("reader" if want_recovery else "3-1")
    liquid_tag = "blue_ink" if _has_any(low, ("蓝墨水", "ink", "dye")) else ("water" if _has_any(low, ("清水", "water", "buffer")) else "empty")

    def add_step(
        device: str,
        action: str,
        duration: float,
        from_st: str,
        to_st: str,
        title_zh: str,
        title_en: str,
        plate_state: str,
        camera_hint: str,
        parallel_group: str | None = None,
        overlap_start: float | None = None,
        fault_sim: bool = False,
        move_plate: bool = True,
    ) -> None:
        nonlocal t, plate_loc
        t_start = round(overlap_start if overlap_start is not None else t, 2)
        t_end = round(t_start + duration, 2)
        steps.append(
            {
                "step_index": len(steps) + 1,
                "t_start_sec": t_start,
                "t_end_sec": t_end,
                "device": device,
                "action": action,
                "from_station": from_st,
                "to_station": to_st,
                "title_zh": title_zh,
                "title_en": title_en,
                "plate_state": plate_state,
                "liquid_state": liquid_tag,
                "camera_hint": camera_hint,
                "evidence_level": "visual_illustration",
                "non_operational": True,
                "parallel_group": parallel_group,
                "fault_sim": fault_sim,
            }
        )
        t = max(t, t_end)
        if move_plate:
            plate_loc = to_st

    # A standalone preview uses only named, illustrative nests inside this
    # chassis. Never send a D28 hotel or reader coordinate to another deck.
    if not spec["has_island"]:
        numbers = re.findall(r"(?:板位|plate[_ ]?|孔板)\s*(\d+)", low)
        plates = [f"plate_{n}" for n in numbers]
        if any(st not in spec["preview_stations_mm"] for st in plates):
            warnings.append(f"Fluent {model} 示例台面没有指定板位，请重新选择。")
        else:
            plate = plates[0] if plates and (not want_rga or len(plates) > 1) else "plate_1"
            if want_fca and (not want_mca or "fca" in low):
                device = f"fluent{model}_fca"
                add_step(device, "pick_tips", 3.5, "tips", "tips", "FCA 取吸头", "FCA picks tips",
                         "on_deck", "fluent_deck")
                add_step(device, "aspirate_dispense", 6.5, "trough", plate, f"FCA 向板位 {plate[-1]} 加液",
                         f"FCA dispenses to {plate}", "dispensing_fca", "fluent_deck")
                if want_gradient:
                    add_step(device, "serial_dilution_mix", 6, plate, plate, "FCA 混匀", "FCA mixes",
                             "gradient_mixed", "fluent_deck")
                add_step(device, "drop_tips", 2.5, plate, "waste", "FCA 退头", "FCA drops tips",
                         "on_deck", "fluent_deck")
            if want_mca:
                add_step(f"fluent{model}_mca96", "mca96_bulk_dispense", 7, "trough", plate,
                         f"MCA96 整板移液至板位 {plate[-1]}", f"MCA96 dispenses to {plate}",
                         "dispensing_mca96", "fluent_deck")
            if want_rga:
                dest = plates[-1] if plates else "plate_2"
                add_step(f"fluent{model}_rga", "rga_transfer", 5, plate, dest,
                         f"RGA 搬板 · 板位 {plate[-1]} → {dest[-1]}", f"RGA transfers {plate} to {dest}",
                         "on_deck", "fluent_deck")

    elif want_recovery:
        add_step(
            device="reader_200pro",
            action="fault_over_alert",
            duration=4.0,
            from_st="reader",
            to_st="reader",
            title_zh="酶标仪触发 OVER 饱和告警，暂停自动解析并锁定当前任务",
            title_en="Infinite 200 PRO raises OVER saturation alert; workflow pauses safely",
            plate_state="reader_fault_hold",
            camera_hint="arm_reader",
            fault_sim=True,
        )
        add_step(
            device="hans_arm_rail",
            action="safe_avoidance_park",
            duration=4.5,
            from_st="reader",
            to_st="reader",
            title_zh="大族 6 轴机械臂沿中轨退避至安全停泊位，解除碰撞干涉风险",
            title_en="Hans 6-axis arm retracts along rail to safe avoidance park posture",
            plate_state="reader_fault_hold",
            camera_hint="overview",
            fault_sim=True,
        )
        add_step(
            device="reader_200pro",
            action="eject_tray",
            duration=3.5,
            from_st="reader",
            to_st="reader",
            title_zh="确认安全后，酶标仪开放托盘出板",
            title_en="After clearance check, Infinite 200 PRO extends tray to eject plate",
            plate_state="reader_tray_out",
            camera_hint="arm_reader",
        )
        add_step(
            device="hans_arm_rail",
            action="pick_and_transfer",
            duration=5.5,
            from_st="reader",
            to_st="turntable",
            title_zh="大族机械臂取板并转运至转向台",
            title_en="Hans robot picks plate from reader tray and transfers to turntable",
            plate_state="on_turntable",
            camera_hint="arm_reader",
        )
        add_step(
            device="turntable",
            action="rotate_90",
            duration=2.5,
            from_st="turntable",
            to_st="turntable",
            title_zh="转向台带板旋转 90° 恢复 Fluent 进板朝向",
            title_en="Turntable rotates plate 90° to align with Fluent hotel orientation",
            plate_state="on_turntable",
            camera_hint="arm_reader",
        )
        add_step(
            device="hans_arm_rail",
            action="place_plate",
            duration=5.5,
            from_st="turntable",
            to_st="4-1",
            title_zh="机械臂将板送回 Fluent 回板位 4-1",
            title_en="Hans robot returns plate to Fluent inbound handover site 4-1",
            plate_state="at_4_1",
            camera_hint="overview",
        )
        add_step(
            device="fluent780_rga",
            action="rga_return",
            duration=5.0,
            from_st="4-1",
            to_st="33/4",
            title_zh="Fluent RGA 机内夹爪将板从 4-1 安全收回 33/4",
            title_en="Fluent RGA internal gripper recovers plate from 4-1 back to 33/4",
            plate_state="at_33_4",
            camera_hint="fluent_deck",
        )

    else:
        # --- Branch 2: Standard / Parallel Biofoundry Workflow ---
        parallel_anchor_t = 0.0
        if want_mca:
            parallel_anchor_t = t
            add_step(
                device="fluent780_mca96",
                action="mca96_bulk_dispense",
                duration=7.0,
                from_st="33/5",
                to_st="33/4",
                title_zh="Fluent 780 MCA96 执行 96 通道整板同步移液至 33/4",
                title_en="Fluent 780 MCA96 executes 96-channel bulk stamp dispense to 33/4",
                plate_state="dispensing_mca96",
                camera_hint="fluent_deck",
                parallel_group="parallel_deck_and_island" if is_parallel_hint else None,
            )
        elif want_fca:
            add_step(
                device="fluent780_fca",
                action="pick_tips",
                duration=3.5,
                from_st="27/4",
                to_st="27/4",
                title_zh="Fluent 780 FCA 8 通道从 27/4 装载 1000 µL 一次性吸头",
                title_en="Fluent 780 FCA 8-channel arm picks 1000 µL tips from 27/4",
                plate_state="at_33_4",
                camera_hint="fluent_deck",
                move_plate=False,
            )
            add_step(
                device="fluent780_fca",
                action="aspirate_dispense",
                duration=6.5,
                from_st="33/5",
                to_st="33/4",
                title_zh="FCA 8 通道自 33/5 试剂槽吸液并分液至 33/4 96 孔板",
                title_en="FCA 8-channel arm aspirates reagent from 33/5 trough and dispenses into 33/4",
                plate_state="dispensing_fca",
                camera_hint="fluent_deck",
                move_plate=False,
            )
            if want_gradient:
                add_step(
                    device="fluent780_fca",
                    action="serial_dilution_mix",
                    duration=6.0,
                    from_st="33/4",
                    to_st="33/4",
                    title_zh="FCA 8 通道在 33/4 执行跨列梯度稀释与吹打混匀",
                    title_en="FCA 8-channel arm performs cross-column serial dilution and mixing in 33/4",
                    plate_state="gradient_mixed",
                    camera_hint="fluent_deck",
                    move_plate=False,
                )
            add_step(
                device="fluent780_fca",
                action="drop_tips",
                duration=2.5,
                from_st="33/4",
                to_st="waste_chute",
                title_zh="FCA 8 通道移至废头位退头并复位",
                title_en="FCA 8-channel arm drops tips to waste chute and homes",
                plate_state="at_33_4",
                camera_hint="fluent_deck",
                move_plate=False,
            )

        need_island = want_arm or want_turntable or want_reader or want_centrifuge or want_xpeel
        if (want_fca or want_mca or want_rga) and need_island and plate_loc == "33/4" and not (is_parallel_hint and want_mca):
            add_step(
                device="fluent780_rga",
                action="rga_handover_out",
                duration=5.0,
                from_st="33/4",
                to_st="3-1",
                title_zh="Fluent RGA 机内夹爪将孔板从 33/4 移送至交接位 3-1",
                title_en="Fluent RGA gripper transfers plate from deck 33/4 to handover site 3-1",
                plate_state="at_3_1",
                camera_hint="fluent_deck",
            )
        elif want_rga and not need_island:
            add_step(
                device="fluent780_rga",
                action="rga_handover_out",
                duration=4.5,
                from_st="33/4",
                to_st="3-1",
                title_zh="Fluent RGA 机内夹爪搬板：33/4 → 3-1",
                title_en="Fluent RGA internal transfer: 33/4 → 3-1",
                plate_state="at_3_1",
                camera_hint="fluent_deck",
            )
            add_step(
                device="fluent780_rga",
                action="rga_return",
                duration=4.5,
                from_st="3-1",
                to_st="33/4",
                title_zh="Fluent RGA 机内夹爪搬板回位：3-1 → 33/4",
                title_en="Fluent RGA returns plate: 3-1 → 33/4",
                plate_state="at_33_4",
                camera_hint="fluent_deck",
            )

        if want_xpeel:
            overlap = parallel_anchor_t + 1.0 if (is_parallel_hint and want_mca) else None
            src = "3-1" if overlap is not None else plate_loc
            add_step(
                device="hans_arm_rail",
                action="pick_and_transfer",
                duration=5.0,
                from_st=src,
                to_st="xpeel",
                title_zh="大族机械臂沿中轨将孔板送入 Brooks XPeel 揭膜工位",
                title_en="Hans robot transports plate along linear rail to Brooks XPeel stage",
                plate_state="at_xpeel",
                camera_hint="centrifuge_xpeel",
                parallel_group="parallel_deck_and_island" if overlap is not None else None,
                overlap_start=overlap,
            )
            add_step(
                device="xpeel",
                action="peel_seal",
                duration=4.5,
                from_st="xpeel",
                to_st="xpeel",
                title_zh="Brooks XPeel 揭膜机自动撕除封板膜并收卷",
                title_en="Brooks XPeel automatically removes plate seal film",
                plate_state="unsealed_xpeel",
                camera_hint="centrifuge_xpeel",
            )

        if want_centrifuge:
            add_step(
                device="hans_arm_rail",
                action="pick_and_transfer",
                duration=4.5,
                from_st=plate_loc,
                to_st="centrifuge",
                title_zh="大族机械臂将板送至 Hettich 离心机装板龙门交接位",
                title_en="Hans robot delivers plate to Hettich centrifuge gantry handover bay",
                plate_state="at_centrifuge",
                camera_hint="centrifuge_xpeel",
            )
            add_step(
                device="centrifuge_gantry",
                action="centrifuge_spin",
                duration=6.0,
                from_st="centrifuge",
                to_st="centrifuge",
                title_zh="Hettich 离心机装板龙门入仓、闭盖并执行瞬时离心脱泡",
                title_en="Hettich centrifuge gantry loads rotor, closes lid, and spins down bubbles",
                plate_state="centrifuged",
                camera_hint="centrifuge_xpeel",
            )

        if want_reader or want_turntable or (want_arm and not want_centrifuge and not want_xpeel):
            if want_turntable or want_reader:
                add_step(
                    device="hans_arm_rail",
                    action="pick_and_transfer",
                    duration=5.5,
                    from_st=plate_loc,
                    to_st="turntable",
                    title_zh=f"大族 6 轴机械臂从 {plate_loc} 夹取孔板并运送至转向台",
                    title_en=f"Hans 6-axis arm picks plate from {plate_loc} and transfers to turntable",
                    plate_state="on_turntable",
                    camera_hint="arm_reader",
                )
                add_step(
                    device="turntable",
                    action="rotate_90",
                    duration=2.5,
                    from_st="turntable",
                    to_st="turntable",
                    title_zh="转向台带板旋转 90° 匹配酶标仪进板方向",
                    title_en="Turntable rotates plate 90° for Infinite 200 PRO tray entry",
                    plate_state="on_turntable",
                    camera_hint="arm_reader",
                )
            if want_reader:
                add_step(
                    device="hans_arm_rail",
                    action="load_reader",
                    duration=5.0,
                    from_st="turntable",
                    to_st="reader",
                    title_zh="大族机械臂将板装入 Infinite 200 PRO 酶标仪托盘",
                    title_en="Hans robot loads plate onto Infinite 200 PRO tray",
                    plate_state="at_reader",
                    camera_hint="arm_reader",
                )
                add_step(
                    device="reader_200pro",
                    action="measure_od600",
                    duration=8.0,
                    from_st="reader",
                    to_st="reader",
                    title_zh="Infinite 200 PRO 托盘收回并执行 600 nm 全板吸光度扫描",
                    title_en="Infinite 200 PRO retracts tray and scans 96-well 600 nm absorbance",
                    plate_state="reading_od600",
                    camera_hint="arm_reader",
                )
                add_step(
                    device="hans_arm_rail",
                    action="unload_reader",
                    duration=5.0,
                    from_st="reader",
                    to_st="turntable",
                    title_zh="酶标仪出板，机械臂取出孔板并放回转向台",
                    title_en="Reader ejects tray; Hans robot unloads plate to turntable",
                    plate_state="on_turntable",
                    camera_hint="arm_reader",
                )
                add_step(
                    device="turntable",
                    action="rotate_90",
                    duration=2.5,
                    from_st="turntable",
                    to_st="turntable",
                    title_zh="转向台回程带板旋转 90°",
                    title_en="Turntable rotates plate 90° for return transfer",
                    plate_state="on_turntable",
                    camera_hint="arm_reader",
                )
                add_step(
                    device="hans_arm_rail",
                    action="place_plate",
                    duration=5.5,
                    from_st="turntable",
                    to_st="4-1",
                    title_zh="机械臂沿中轨将孔板送回 Fluent 回板交接位 4-1",
                    title_en="Hans robot travels along rail and places plate at Fluent site 4-1",
                    plate_state="at_4_1",
                    camera_hint="overview",
                )
            elif want_arm and not want_turntable:
                add_step(
                    device="hans_arm_rail",
                    action="pick_and_transfer",
                    duration=5.5,
                    from_st=plate_loc,
                    to_st="4-1",
                    title_zh=f"大族 6 轴机械臂沿中轨将孔板从 {plate_loc} 转运至 4-1",
                    title_en=f"Hans 6-axis arm transports plate from {plate_loc} to 4-1",
                    plate_state="at_4_1",
                    camera_hint="overview",
                )

        if want_return_33_4 and plate_loc == "4-1":
            add_step(
                device="fluent780_rga",
                action="rga_return",
                duration=4.5,
                from_st="4-1",
                to_st="33/4",
                title_zh="Fluent RGA 机内夹爪将板从 4-1 收回台面 33/4",
                title_en="Fluent RGA gripper returns plate from 4-1 back to deck 33/4",
                plate_state="at_33_4",
                camera_hint="fluent_deck",
            )

    devices_involved = list(dict.fromkeys(s["device"] for s in steps))
    stations_involved = list(
        dict.fromkeys(
            st
            for s in steps
            for st in (s["from_station"], s["to_station"])
            if st in STATIONS
        )
    )
    # Also retain explicitly mentioned valid stations
    for st in _extract_stations(clean_prompt) if spec["has_island"] else ():
        if st not in stations_involved:
            stations_involved.append(st)

    total_duration = round(max((s["t_end_sec"] for s in steps), default=0.0), 2)

    storyboard: dict[str, Any] = {
        "schema": STORYBOARD_SCHEMA,
        "non_operational": True,
        "evidence_level": "visual_illustration",
        "instrument_model": model,
        "model_standard": MODEL_STANDARD if spec["has_island"] else f"Tecan Fluent {model}",
        "warnings": warnings,
        "safety_notice_zh": SAFETY_NOTICE_ZH,
        "safety_notice_en": SAFETY_NOTICE_EN,
        "preset_id": preset_id,
        "source_prompt": clean_prompt,
        "parsed_clause_count": len(clauses),
        "devices_involved": devices_involved,
        "stations_involved": stations_involved,
        "total_duration_sec": total_duration,
        "steps": steps,
    }
    validate_storyboard(storyboard)
    return storyboard


def validate_storyboard(doc: dict[str, Any]) -> None:
    """Strictly validate storyboard schema and mandatory non-operational safety invariants."""
    if not isinstance(doc, dict):
        raise ValueError("storyboard must be a dict")
    if doc.get("schema") != STORYBOARD_SCHEMA:
        raise ValueError(f"invalid schema: {doc.get('schema')!r}")
    if doc.get("non_operational") is not True:
        raise ValueError("non_operational MUST be boolean True")
    if doc.get("evidence_level") != "visual_illustration":
        raise ValueError("evidence_level MUST be 'visual_illustration'")
    model = doc.get("instrument_model", "780")
    if model not in FLUENT_FAMILY:
        raise ValueError(MODEL_HINT)
    spec = FLUENT_FAMILY[model]
    standard = MODEL_STANDARD if spec["has_island"] else f"Tecan Fluent {model}"
    if doc.get("model_standard") != standard:
        raise ValueError(f"model_standard MUST be {standard!r}")
    allowed_devices = D28_DEVICES if spec["has_island"] else {f"fluent{model}_{a.lower()}" for a in spec["arms"]}
    allowed_stations = D28_STATIONS if spec["has_island"] else spec["preview_stations_mm"]
    if not doc.get("safety_notice_zh") or not doc.get("safety_notice_en"):
        raise ValueError("bilingual safety notices are required")
    devices = doc.get("devices_involved")
    if (not spec["has_island"] and doc.get("warnings") and doc.get("steps") == []
            and devices == [] and doc.get("stations_involved") == [] and doc.get("total_duration_sec") == 0):
        return  # Unsupported request: keep its explanation, no invented activity.
    if not isinstance(devices, list) or not devices or any(d not in allowed_devices for d in devices):
        raise ValueError(f"invalid devices_involved: {devices!r}")
    stations = doc.get("stations_involved")
    if not isinstance(stations, list) or not stations or any(s not in allowed_stations for s in stations):
        raise ValueError(f"invalid stations_involved: {stations!r}")
    steps = doc.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps must be a non-empty list")

    max_end = 0.0
    for idx, step in enumerate(steps, start=1):
        if step.get("step_index") != idx:
            raise ValueError(f"step_index mismatch at {idx}")
        if step.get("device") not in devices:
            raise ValueError(f"unknown device at step {idx}: {step.get('device')!r}")
        if step.get("from_station") not in stations or step.get("to_station") not in stations:
            raise ValueError(f"unknown station at step {idx}")
        if model == "780" and step.get("action") == "drop_tips" and step["to_station"] != "waste_chute":
            raise ValueError("Fluent 780 drops tips only at the waste chute")
        if step.get("evidence_level") != "visual_illustration" or step.get("non_operational") is not True:
            raise ValueError(f"step {idx} violates non-operational visual_illustration guard")
        t0, t1 = float(step["t_start_sec"]), float(step["t_end_sec"])
        if t0 < 0 or t1 <= t0:
            raise ValueError(f"invalid time interval [{t0}, {t1}] at step {idx}")
        max_end = max(max_end, t1)

    if abs(float(doc.get("total_duration_sec", -1)) - round(max_end, 2)) > 0.05:
        raise ValueError("total_duration_sec does not match step timeline end")


def build_all_presets() -> list[dict[str, Any]]:
    """Compile and validate all 5 curated research preset scenarios."""
    compiled: list[dict[str, Any]] = []
    for item in PRESET_SCENARIOS:
        sb = compile_nl_storyboard(item["prompt"], preset_id=item["id"])
        compiled.append(
            {
                "id": item["id"],
                "title_zh": item["title_zh"],
                "title_en": item["title_en"],
                "prompt": item["prompt"],
                "storyboard": sb,
            }
        )
    return compiled


def main() -> None:
    parser = argparse.ArgumentParser(description="Compile NL experiment description to non-operational 3D storyboard.")
    parser.add_argument("prompt", nargs="?", default="")
    parser.add_argument("--instrument-model", choices=FLUENT_FAMILY, default="780")
    args = parser.parse_args()
    sb = compile_nl_storyboard(args.prompt, instrument_model=args.instrument_model)
    print(json.dumps(sb, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
