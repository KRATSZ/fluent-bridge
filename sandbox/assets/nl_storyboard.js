/**
 * MetaBioFab D28 Natural Language -> Non-Operational 3D Storyboard Compiler (Browser ES Module)
 * Synced with metabiofab_d28/sandbox/nl_storyboard.py so static/offline HTML runs without a backend.
 */

export const STORYBOARD_SCHEMA = "metabiofab.d28.nl_storyboard.v1";
export const MODEL_STANDARD = "Tecan Fluent 780 + D28 Mass Spec Island";
export const SAFETY_NOTICE_ZH = "仅用于非操作性三维展示预演，不可直接驱动真机。";
export const SAFETY_NOTICE_EN = "Non-operational 3D visual previz only. Must NOT be used to drive physical lab hardware.";

export const DEVICES = {
  fluent780_fca: { id: "fluent780_fca", name_zh: "Fluent 780 FCA 8通道移液臂", name_en: "Fluent 780 FCA 8-Channel Arm", zone: "fluent_deck" },
  fluent780_mca96: { id: "fluent780_mca96", name_zh: "Fluent 780 MCA96 96通道移液头", name_en: "Fluent 780 MCA96 96-Channel Head", zone: "fluent_deck" },
  fluent780_rga: { id: "fluent780_rga", name_zh: "Fluent 780 RGA 机内夹爪", name_en: "Fluent 780 RGA Internal Gripper", zone: "fluent_deck" },
  hans_arm_rail: { id: "hans_arm_rail", name_zh: "大族 6 轴机械臂 + 第七轴中轨", name_en: "Hans 6-Axis Arm + 7th-Axis Linear Rail", zone: "arm_reader" },
  turntable: { id: "turntable", name_zh: "岛台转向台", name_en: "Plate Orientation Turntable", zone: "arm_reader" },
  reader_200pro: { id: "reader_200pro", name_zh: "Infinite 200 PRO 酶标仪", name_en: "Tecan Infinite 200 PRO Plate Reader", zone: "arm_reader" },
  centrifuge_gantry: { id: "centrifuge_gantry", name_zh: "Hettich 离心机装板龙门", name_en: "Hettich Centrifuge Loading Gantry", zone: "centrifuge_xpeel" },
  xpeel: { id: "xpeel", name_zh: "Brooks XPeel 揭膜机", name_en: "Brooks XPeel Automated De-sealer", zone: "centrifuge_xpeel" },
};

export const STATIONS = {
  waste_chute: { id: "waste_chute", label_zh: "废料口", label_en: "Waste chute" },
  "27/4": { id: "27/4", label_zh: "27/4 1000µL 吸头位", label_en: "27/4 1000µL Tip Rack" },
  "33/4": { id: "33/4", label_zh: "33/4 96孔透明底黑板位", label_en: "33/4 96-Well Assay Plate" },
  "33/5": { id: "33/5", label_zh: "33/5 12槽试剂槽", label_en: "33/5 12-Channel Trough" },
  "3-1": { id: "3-1", label_zh: "3-1 出板交接位 (Hotel Pos 11)", label_en: "3-1 Outbound Handover (Pos 11)" },
  "4-1": { id: "4-1", label_zh: "4-1 回板交接位 (Hotel Pos 16)", label_en: "4-1 Inbound Handover (Pos 16)" },
  turntable: { id: "turntable", label_zh: "转向台 (90° 换向)", label_en: "Turntable (90° Orientation)" },
  reader: { id: "reader", label_zh: "Infinite 200 PRO 读板托盘", label_en: "Infinite 200 PRO Reader Tray" },
  centrifuge: { id: "centrifuge", label_zh: "Hettich 离心机装板位", label_en: "Hettich Centrifuge Bay" },
  xpeel: { id: "xpeel", label_zh: "Brooks XPeel 揭膜工位", label_en: "Brooks XPeel Stage" },
};

export const PRESET_SCENARIOS = [
  {
    id: "preset_ink_full_loop",
    title_zh: "① 蓝墨水加液→RGA交接→机械臂经转向台送入酶标仪读板全流程",
    title_en: "1. Blue Ink Dispense → RGA Handover → Turntable → Reader Full Loop",
    prompt:
      "Fluent 780 FCA 8通道从 27/4 取吸头，从 33/5 吸取蓝墨水加液至 33/4 孔板，然后 RGA 机内夹爪将板交接至 3-1，大族机械臂沿中轨取板经转向台 90度转向送入 Infinite 200 PRO 酶标仪读 OD600，最后机械臂经转向台送回 4-1 并由 RGA 收回 33/4。",
  },
  {
    id: "preset_fca8_gradient",
    title_zh: "② Fluent 780 机内 8 通道梯度稀释特写",
    title_en: "2. Fluent 780 Internal 8-Channel Serial Gradient Dilution Close-up",
    prompt:
      "Fluent 780 FCA 8通道在 27/4 取 1000µL 吸头，从 33/5 吸取清水与蓝墨水在 33/4 进行 8 通道梯度稀释混匀，完成后退头。",
  },
  {
    id: "preset_island_parallel",
    title_zh: "③ 全岛多设备并行协同演示",
    title_en: "3. Multi-Device Parallel Island Choreography",
    prompt:
      "Fluent 780 MCA96 在 33/4 执行 96通道整板移液，同时大族机械臂将待测板送入 Brooks XPeel 揭膜机揭膜，接着经 Hettich 离心机装板龙门离心，随后经转向台送入 Infinite 200 PRO 酶标仪进行 600nm 吸光度扫描。",
  },
  {
    id: "preset_Island_replay",
    title_zh: "④ 整岛空板读板路线预演",
    title_en: "4. Island Empty-Plate Reader Transfer Previz",
    prompt:
      "大族机械臂从 3-1 取空板送至转向台转向，然后装入 Infinite 200 PRO 酶标仪测量 OD600，读板结束后出板经转向台回程放回 4-1。",
  },
  {
    id: "preset_recovery_avoidance",
    title_zh: "⑤ 异常恢复与机械臂安全避让演示",
    title_en: "5. Fault Recovery & Robot Safe-Avoidance Previz",
    prompt:
      "酶标仪检测到 OVER 饱和异常告警，暂停任务并触发大族机械臂安全避让回安全点，确认无干涉后出板经转向台送回 4-1，再由 Fluent RGA 回收孔板至 33/4。",
  },
];

const SPLIT_RE = /(?:->|→|然后|接着|随后|之后|最后|再由|再|同时|并行|then|next|followed by|afterward|finally|simultaneously|in parallel|while|[;；。\n]+)/i;

function hasAny(text, keywords) {
  const low = text.toLowerCase();
  return keywords.some((k) => low.includes(k));
}

function extractStations(text) {
  const checks = [
    ["27/4", ["27/4", "tip rack", "吸头"]],
    ["33/5", ["33/5", "trough", "12槽", "试剂槽", "蓝墨水", "清水", "reagent"]],
    ["33/4", ["33/4", "黑板", "assay plate", "孔板", "33-4"]],
    ["3-1", ["3-1", "3_1", "pos 11", "出板交接"]],
    ["4-1", ["4-1", "4_1", "pos 16", "回板交接"]],
    ["turntable", ["turntable", "转向台", "转向", "rotate", "90度"]],
    ["reader", ["reader", "infinite", "200 pro", "200pro", "酶标仪", "读板", "od600", "600nm", "600 nm", "absorbance", "吸光度"]],
    ["centrifuge", ["centrifuge", "hettich", "离心机", "离心", "龙门", "gantry", "spin"]],
    ["xpeel", ["xpeel", "brooks", "揭膜", "撕膜", "peel", "deseal", "de-seal"]],
  ];
  return checks.filter(([, kws]) => hasAny(text, kws)).map(([id]) => id);
}

export function compileNLStoryboard(prompt, presetId = null, instrumentModel = "780") {
  const model = String(instrumentModel);
  if (!["480", "780", "1080"].includes(model)) throw new Error("Tecan Fluent 全系 480 / 780 / 1080，无 580 型号");
  const island = model === "780", warnings = [];
  let cleanPrompt = String(prompt || "").trim();
  if (!cleanPrompt) {
    if (island) {
      warnings.push("描述为空。以下是 D28 默认示例，请输入实验描述或选择预设。");
      cleanPrompt = PRESET_SCENARIOS[0].prompt;
    } else warnings.push("描述为空。请输入实验描述或选择预设。");
  }

  const low = cleanPrompt.toLowerCase();
  const clauses = cleanPrompt.split(SPLIT_RE).map((c) => c.trim()).filter(Boolean);
  const isParallelHint = hasAny(cleanPrompt, ["同时", "并行", "simultaneously", "in parallel"]);

  let wantFca = hasAny(low, ["fca", "8通道", "八通道", "加液", "移液", "吸液", "吐液", "稀释", "gradient", "dilution", "pipette", "dispense", "aspirate", "蓝墨水", "ink", "清水", "water", "27/4", "33/5"]);
  let wantMca = hasAny(low, ["mca96", "mca", "96通道", "整板移液", "96-channel", "stamp"]);
  let wantRga = hasAny(low, ["rga", "机内夹爪", "交接", "收回", "回收", "33/4", "return", "internal gripper"]);
  let wantArm = hasAny(low, ["机械臂", "大族", "中轨", "导轨", "第七轴", "hans", "robot", "arm", "rail", "搬运", "转运", "transfer", "transport", "4-1"]) || (hasAny(low, ["3-1"]) && !wantRga);
  let wantTurntable = hasAny(low, ["转向台", "转向", "turntable", "rotate", "90度"]);
  let wantReader = hasAny(low, ["酶标仪", "读板", "od600", "600nm", "600 nm", "infinite", "200 pro", "200pro", "reader", "absorbance", "吸光度", "测量"]);
  const wantCentrifuge = hasAny(low, ["离心机", "离心", "hettich", "龙门", "centrifuge", "gantry", "spin"]);
  const wantXpeel = hasAny(low, ["xpeel", "brooks", "揭膜", "撕膜", "peel", "deseal", "de-seal"]);
  const wantRecovery = hasAny(low, ["异常", "避让", "恢复", "告警", "over", "fault", "recovery", "avoid", "pause", "safe park", "安全点"]);
  const wantGradient = hasAny(low, ["梯度", "稀释", "混匀", "gradient", "serial dilution", "mix"]);
  const wantReturn334 = hasAny(low, ["收回", "回收", "回到 33/4", "回 33/4", "return to 33/4", "back to 33/4"]);

  if (!island) {
    wantRga ||= hasAny(low, ["搬板", "搬运", "transfer", "move plate"]);
    if (wantReader || wantTurntable || wantCentrifuge || wantXpeel || hasAny(low, ["大族", "hans", "整岛"]))
      warnings.push("Fluent " + model + " 为独立工作站，已略过 D28 外部设备。");
    if (wantMca && model === "480") {
      warnings.push("Fluent 480 无 MCA96。可改用 FCA 或 RGA 预演。");
      wantMca = false;
      wantFca = hasAny(low, ["fca", "8通道", "8-channel"]);
    }
    if (!warnings.length && !(wantRga || wantMca || wantFca))
      warnings.push("未识别到支持的动作。请尝试“FCA 加液”或“RGA 搬板”。");
  }
  if (island && !(wantFca || wantMca || wantRga || wantArm || wantTurntable || wantReader || wantCentrifuge || wantXpeel || wantRecovery)) {
    warnings.push("未识别到具体动作。以下是 D28 默认示例。");
    wantFca = wantRga = wantArm = wantTurntable = wantReader = true;
  }

  const steps = [];
  let t = 0;
  let plateLoc = (wantFca || wantMca || wantRga) ? "33/4" : (wantRecovery ? "reader" : "3-1");
  const liquidTag = hasAny(low, ["蓝墨水", "ink", "dye"]) ? "blue_ink" : (hasAny(low, ["清水", "water", "buffer"]) ? "water" : "empty");

  const addStep = (device, action, duration, fromSt, toSt, titleZh, titleEn, plateState, cameraHint, opts = {}) => {
    const tStart = Math.round(((opts.overlapStart != null ? opts.overlapStart : t)) * 100) / 100;
    const tEnd = Math.round((tStart + duration) * 100) / 100;
    steps.push({
      step_index: steps.length + 1,
      t_start_sec: tStart,
      t_end_sec: tEnd,
      device,
      action,
      from_station: fromSt,
      to_station: toSt,
      title_zh: titleZh,
      title_en: titleEn,
      plate_state: plateState,
      liquid_state: liquidTag,
      camera_hint: cameraHint,
      evidence_level: "visual_illustration",
      non_operational: true,
      parallel_group: opts.parallelGroup || null,
      fault_sim: Boolean(opts.faultSim),
    });
    t = Math.max(t, tEnd);
    if (opts.movePlate !== false) plateLoc = toSt;
  };

  if (!island) {
    const plates = [...low.matchAll(/(?:板位|plate[_ ]?|孔板)\s*(\d+)/g)].map(m => "plate_" + m[1]);
    if (plates.some(id => !previewStations(model).includes(id))) {
      warnings.push("Fluent " + model + " 示例台面没有指定板位，请重新选择。");
    } else {
      const plate = plates.length && (!wantRga || plates.length > 1) ? plates[0] : "plate_1";
      const arm = "fluent" + model + "_";
      if (wantFca && (!wantMca || low.includes("fca"))) {
        addStep(arm + "fca", "pick_tips", 3.5, "tips", "tips", "FCA 取吸头", "FCA picks tips", "on_deck", "fluent_deck");
        addStep(arm + "fca", "aspirate_dispense", 6.5, "trough", plate, "FCA 向板位 " + plate.at(-1) + " 加液",
          "FCA dispenses to " + plate, "dispensing_fca", "fluent_deck");
        if (wantGradient) addStep(arm + "fca", "serial_dilution_mix", 6, plate, plate, "FCA 混匀", "FCA mixes", "gradient_mixed", "fluent_deck");
        addStep(arm + "fca", "drop_tips", 2.5, plate, "waste", "FCA 退头", "FCA drops tips", "on_deck", "fluent_deck");
      }
      if (wantMca) addStep(arm + "mca96", "mca96_bulk_dispense", 7, "trough", plate,
        "MCA96 整板移液至板位 " + plate.at(-1), "MCA96 dispenses to " + plate, "dispensing_mca96", "fluent_deck");
      if (wantRga) {
        const dest = plates.at(-1) || "plate_2";
        addStep(arm + "rga", "rga_transfer", 5, plate, dest, "RGA 搬板 · 板位 " + plate.at(-1) + " → " + dest.at(-1),
          "RGA transfers " + plate + " to " + dest, "on_deck", "fluent_deck");
      }
    }
  } else if (wantRecovery) {
    addStep("reader_200pro", "fault_over_alert", 4.0, "reader", "reader", "酶标仪触发 OVER 饱和告警，暂停自动解析并锁定当前任务", "Infinite 200 PRO raises OVER saturation alert; workflow pauses safely", "reader_fault_hold", "arm_reader", { faultSim: true });
    addStep("hans_arm_rail", "safe_avoidance_park", 4.5, "reader", "reader", "大族 6 轴机械臂沿中轨退避至安全停泊位，解除碰撞干涉风险", "Hans 6-axis arm retracts along rail to safe avoidance park posture", "reader_fault_hold", "overview", { faultSim: true });
    addStep("reader_200pro", "eject_tray", 3.5, "reader", "reader", "确认安全后，酶标仪开放托盘出板", "After clearance check, Infinite 200 PRO extends tray to eject plate", "reader_tray_out", "arm_reader");
    addStep("hans_arm_rail", "pick_and_transfer", 5.5, "reader", "turntable", "大族机械臂取板并转运至转向台", "Hans robot picks plate from reader tray and transfers to turntable", "on_turntable", "arm_reader");
    addStep("turntable", "rotate_90", 2.5, "turntable", "turntable", "转向台带板旋转 90° 恢复 Fluent 进板朝向", "Turntable rotates plate 90° to align with Fluent hotel orientation", "on_turntable", "arm_reader");
    addStep("hans_arm_rail", "place_plate", 5.5, "turntable", "4-1", "机械臂将板送回 Fluent 回板位 4-1", "Hans robot returns plate to Fluent inbound handover site 4-1", "at_4_1", "overview");
    addStep("fluent780_rga", "rga_return", 5.0, "4-1", "33/4", "Fluent RGA 机内夹爪将板从 4-1 安全收回 33/4", "Fluent RGA internal gripper recovers plate from 4-1 back to 33/4", "at_33_4", "fluent_deck");
  } else {
    let parallelAnchorT = 0;
    if (wantMca) {
      parallelAnchorT = t;
      addStep("fluent780_mca96", "mca96_bulk_dispense", 7.0, "33/5", "33/4", "Fluent 780 MCA96 执行 96 通道整板同步移液至 33/4", "Fluent 780 MCA96 executes 96-channel bulk stamp dispense to 33/4", "dispensing_mca96", "fluent_deck", { parallelGroup: isParallelHint ? "parallel_deck_and_island" : null });
    } else if (wantFca) {
      addStep("fluent780_fca", "pick_tips", 3.5, "27/4", "27/4", "Fluent 780 FCA 8 通道从 27/4 装载 1000 µL 一次性吸头", "Fluent 780 FCA 8-channel arm picks 1000 µL tips from 27/4", "at_33_4", "fluent_deck", { movePlate: false });
      addStep("fluent780_fca", "aspirate_dispense", 6.5, "33/5", "33/4", "FCA 8 通道自 33/5 试剂槽吸液并分液至 33/4 96 孔板", "FCA 8-channel arm aspirates reagent from 33/5 trough and dispenses into 33/4", "dispensing_fca", "fluent_deck", { movePlate: false });
      if (wantGradient) {
        addStep("fluent780_fca", "serial_dilution_mix", 6.0, "33/4", "33/4", "FCA 8 通道在 33/4 执行跨列梯度稀释与吹打混匀", "FCA 8-channel arm performs cross-column serial dilution and mixing in 33/4", "gradient_mixed", "fluent_deck", { movePlate: false });
      }
      addStep("fluent780_fca", "drop_tips", 2.5, "33/4", "waste_chute", "FCA 8 通道移至废头位退头并复位", "FCA 8-channel arm drops tips to waste chute and homes", "at_33_4", "fluent_deck", { movePlate: false });
    }

    const needIsland = wantArm || wantTurntable || wantReader || wantCentrifuge || wantXpeel;
    if ((wantFca || wantMca || wantRga) && needIsland && plateLoc === "33/4" && !(isParallelHint && wantMca)) {
      addStep("fluent780_rga", "rga_handover_out", 5.0, "33/4", "3-1", "Fluent RGA 机内夹爪将孔板从 33/4 移送至交接位 3-1", "Fluent RGA gripper transfers plate from deck 33/4 to handover site 3-1", "at_3_1", "fluent_deck");
    } else if (wantRga && !needIsland) {
      addStep("fluent780_rga", "rga_handover_out", 4.5, "33/4", "3-1", "Fluent RGA 机内夹爪搬板：33/4 → 3-1", "Fluent RGA internal transfer: 33/4 → 3-1", "at_3_1", "fluent_deck");
      addStep("fluent780_rga", "rga_return", 4.5, "3-1", "33/4", "Fluent RGA 机内夹爪搬板回位：3-1 → 33/4", "Fluent RGA returns plate: 3-1 → 33/4", "at_33_4", "fluent_deck");
    }

    if (wantXpeel) {
      const overlap = (isParallelHint && wantMca) ? parallelAnchorT + 1.0 : null;
      const src = overlap != null ? "3-1" : plateLoc;
      addStep("hans_arm_rail", "pick_and_transfer", 5.0, src, "xpeel", "大族机械臂沿中轨将孔板送入 Brooks XPeel 揭膜工位", "Hans robot transports plate along linear rail to Brooks XPeel stage", "at_xpeel", "centrifuge_xpeel", { parallelGroup: overlap != null ? "parallel_deck_and_island" : null, overlapStart: overlap });
      addStep("xpeel", "peel_seal", 4.5, "xpeel", "xpeel", "Brooks XPeel 揭膜机自动撕除封板膜并收卷", "Brooks XPeel automatically removes plate seal film", "unsealed_xpeel", "centrifuge_xpeel");
    }

    if (wantCentrifuge) {
      addStep("hans_arm_rail", "pick_and_transfer", 4.5, plateLoc, "centrifuge", "大族机械臂将板送至 Hettich 离心机装板龙门交接位", "Hans robot delivers plate to Hettich centrifuge gantry handover bay", "at_centrifuge", "centrifuge_xpeel");
      addStep("centrifuge_gantry", "centrifuge_spin", 6.0, "centrifuge", "centrifuge", "Hettich 离心机装板龙门入仓、闭盖并执行瞬时离心脱泡", "Hettich centrifuge gantry loads rotor, closes lid, and spins down bubbles", "centrifuged", "centrifuge_xpeel");
    }

    if (wantReader || wantTurntable || (wantArm && !wantCentrifuge && !wantXpeel)) {
      if (wantTurntable || wantReader) {
        addStep("hans_arm_rail", "pick_and_transfer", 5.5, plateLoc, "turntable", `大族 6 轴机械臂从 ${plateLoc} 夹取孔板并运送至转向台`, `Hans 6-axis arm picks plate from ${plateLoc} and transfers to turntable`, "on_turntable", "arm_reader");
        addStep("turntable", "rotate_90", 2.5, "turntable", "turntable", "转向台带板旋转 90° 匹配酶标仪进板方向", "Turntable rotates plate 90° for Infinite 200 PRO tray entry", "on_turntable", "arm_reader");
      }
      if (wantReader) {
        addStep("hans_arm_rail", "load_reader", 5.0, "turntable", "reader", "大族机械臂将板装入 Infinite 200 PRO 酶标仪托盘", "Hans robot loads plate onto Infinite 200 PRO tray", "at_reader", "arm_reader");
        addStep("reader_200pro", "measure_od600", 8.0, "reader", "reader", "Infinite 200 PRO 托盘收回并执行 600 nm 全板吸光度扫描", "Infinite 200 PRO retracts tray and scans 96-well 600 nm absorbance", "reading_od600", "arm_reader");
        addStep("hans_arm_rail", "unload_reader", 5.0, "reader", "turntable", "酶标仪出板，机械臂取出孔板并放回转向台", "Reader ejects tray; Hans robot unloads plate to turntable", "on_turntable", "arm_reader");
        addStep("turntable", "rotate_90", 2.5, "turntable", "turntable", "转向台回程带板旋转 90°", "Turntable rotates plate 90° for return transfer", "on_turntable", "arm_reader");
        addStep("hans_arm_rail", "place_plate", 5.5, "turntable", "4-1", "机械臂沿中轨将孔板送回 Fluent 回板交接位 4-1", "Hans robot travels along rail and places plate at Fluent site 4-1", "at_4_1", "overview");
      } else if (wantArm && !wantTurntable) {
        addStep("hans_arm_rail", "pick_and_transfer", 5.5, plateLoc, "4-1", `大族 6 轴机械臂沿中轨将孔板从 ${plateLoc} 转运至 4-1`, `Hans 6-axis arm transports plate from ${plateLoc} to 4-1`, "at_4_1", "overview");
      }
    }

    if (wantReturn334 && plateLoc === "4-1") {
      addStep("fluent780_rga", "rga_return", 4.5, "4-1", "33/4", "Fluent RGA 机内夹爪将板从 4-1 收回台面 33/4", "Fluent RGA gripper returns plate from 4-1 back to deck 33/4", "at_33_4", "fluent_deck");
    }
  }

  const devicesInvolved = [...new Set(steps.map((s) => s.device))];
  const stationsSet = new Set();
  for (const s of steps) {
    if (!island || STATIONS[s.from_station]) stationsSet.add(s.from_station);
    if (!island || STATIONS[s.to_station]) stationsSet.add(s.to_station);
  }
  if (island) for (const st of extractStations(cleanPrompt)) stationsSet.add(st);

  const totalDuration = Math.round(Math.max(0, ...steps.map((s) => s.t_end_sec)) * 100) / 100;

  const doc = {
    schema: STORYBOARD_SCHEMA,
    non_operational: true,
    evidence_level: "visual_illustration",
    instrument_model: model,
    model_standard: island ? MODEL_STANDARD : "Tecan Fluent " + model,
    warnings,
    safety_notice_zh: SAFETY_NOTICE_ZH,
    safety_notice_en: SAFETY_NOTICE_EN,
    preset_id: presetId,
    source_prompt: cleanPrompt,
    parsed_clause_count: clauses.length,
    devices_involved: devicesInvolved,
    stations_involved: [...stationsSet],
    total_duration_sec: totalDuration,
    steps,
  };
  validateStoryboard(doc);
  return doc;
}

function previewStations(model) {
  return ["tips", "trough", "waste", "plate_1", "plate_2", ...(model === "1080" ? ["plate_3", "plate_4"] : [])];
}

export function validateStoryboard(doc) {
  if (!doc || typeof doc !== "object") throw new Error("Invalid storyboard object");
  if (doc.schema !== STORYBOARD_SCHEMA) throw new Error("Invalid schema");
  if (doc.non_operational !== true) throw new Error("non_operational must be true");
  if (doc.evidence_level !== "visual_illustration") throw new Error("evidence_level must be visual_illustration");
  const model = doc.instrument_model ?? "780", island = model === "780";
  if (!["480", "780", "1080"].includes(model) || doc.model_standard !== (island ? MODEL_STANDARD : "Tecan Fluent " + model))
    throw new Error("model_standard mismatch");
  if (!island && doc.warnings?.length && doc.steps?.length === 0 && doc.devices_involved.length === 0 &&
      doc.stations_involved.length === 0 && doc.total_duration_sec === 0) return true;
  if (!Array.isArray(doc.steps) || doc.steps.length === 0) throw new Error("steps must be non-empty");
  const allowed = island ? Object.keys(DEVICES) :
    (model === "480" ? ["fca", "rga"] : ["fca", "mca96", "rga"]).map(a => "fluent" + model + "_" + a);
  const stations = island ? Object.keys(STATIONS) : previewStations(model);
  if (!doc.devices_involved.every(d => allowed.includes(d)) || !doc.stations_involved.every(st => stations.includes(st)) ||
      doc.steps.some(s => !doc.devices_involved.includes(s.device) || !doc.stations_involved.includes(s.from_station) ||
        !doc.stations_involved.includes(s.to_station) || s.non_operational !== true || s.evidence_level !== "visual_illustration"))
    throw new Error("Invalid preview for Fluent " + model);
  return true;
}
