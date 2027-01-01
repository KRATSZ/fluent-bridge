/**
 * MetaBioFab Fluent family Interactive Workbench Controller
 * Mode A: Natural Language -> Non-Operational 3D Previz
 * Mode B: Real-Sync Experiment Replay (M2 Water, M3-R1 Blue Ink, Island)
 * Mode C: Read-only ULF trajectory replay, simulator receipts and OEM diagnostics
 * Top Bar: Live Read-Only Twin Status (data/live_state.json)
 */

import {
  PRESET_SCENARIOS,
  compileNLStoryboard,
} from "./nl_storyboard.js";
import {
  CAMERA_PRESETS,
  D28IslandEngine,
  STATION_COORDS,
  readerTraySeat,
} from "./island_3d.js";
import { initOemPanel, restoreFamilyStatus, updateOemTwin, renderOemTrack, sampleOemFrame, oemStepTime, trackOption, showOemFrame } from "./sandbox.js";

const EVIDENCE_BADGES = {
  // Real-Sync L1 / L2 / L3 taxonomy
  L1_AUDIT_TRAIL: { code: "L1_AUDIT_TRAIL", zh: "L1_AUDIT_TRAIL · 审计日志", color: "#10b981" },
  L1_GWL_LOCAL: { code: "L1_GWL_LOCAL", zh: "L1_GWL_LOCAL · 校验 GWL", color: "#14b8a6" },
  L1_SYNPAN_EVENT: { code: "L1_SYNPAN_EVENT", zh: "L1_SYNPAN_EVENT · 星磐实测", color: "#10b981" },
  L1_RAW_XML: { code: "L1_RAW_XML", zh: "L1_RAW_XML · 原始 XML", color: "#06b6d4" },
  L2_DERIVED: { code: "L2_DERIVED", zh: "L2_DERIVED · 记录推定", color: "#fbbf24" },
  L2_TRACE_LOG: { code: "L2_TRACE_LOG", zh: "L2_TRACE_LOG · 细粒度日志", color: "#60a5fa" },
  L2_WORKLIST_SCHEDULED: { code: "L2_WORKLIST_SCHEDULED", zh: "L2_WORKLIST_SCHEDULED · 窗口排程", color: "#3b82f6" },
  L3_KINEMATIC_INTERP: { code: "L3_KINEMATIC_INTERP", zh: "L3_KINEMATIC_INTERP · 运动学插值", color: "#f59e0b" },
  // Legacy / Mode A levels
  verified_real_video_and_log: { code: "verified_real_video_and_log", zh: "实拍+回执", color: "#10b981" },
  log_receipt_only: { code: "log_receipt_only", zh: "仅日志回执", color: "#60a5fa" },
  factory_sim_verified: { code: "factory_sim_verified", zh: "原厂仿真", color: "#a78bfa" },
  visual_illustration: { code: "visual_illustration", zh: "3D 预演", color: "#38bdf8" },
};

const ACTION_LABELS_ZH = {
  load_worklist: "载入 Worklist.gwl",
  get_diti: "27/4 取 DiTi 吸头",
  aspirate: "33/5 吸液 (Aspirate)",
  dispense: "33/4 吐液 (Dispense)",
  drop_diti: "弃置 DiTi 吸头",
  rga_transfer_33_4_to_3_1: "RGA 搬板 33/4 → 3-1",
  rga_return_4_1_to_33_4: "RGA 收板 4-1 → 33/4",
};

const OWNER_SHORT_LABELS = {
  fluent_33_4: "33/4",
  rga_gripper: "RGA",
  hotel_3_1: "3-1",
  hans_gripper: "Hans",
  turntable: "转台",
  reader_tray: "托盘",
  reader_internal: "200PRO",
  hotel_4_1: "4-1",
  return_33_4: "回33/4",
};

const ROWS = "ABCDEFGH";
const COLS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];

const DATASET_ALIASES = {
  run_island: "island_real_run",
  island: "island_real_run",
  run_m2_m3_ink: "m3_r1_ink_real_run",
  m2: "m2_water_real_run",
  m2_water: "m2_water_real_run",
  m3: "m3_r1_ink_real_run",
  m3_r1: "m3_r1_ink_real_run",
};

const state = {
  mode: "nl",
  model: "780",
  beforeReplayModel: "780",
  drafts: new Map(),
  inspectedMode: null,
  oemTracks: [],
  oemTrack: null,
  oemTime: 0,
  oemAutoFocus: false,
  oemSelectedStep: null,
  playing: false,
  speed: 1.0,
  currentTime: 0,
  duration: 45,
  storyboard: null,
  activePresetId: PRESET_SCENARIOS[0].id,
  realSyncIndex: null,
  realSyncBundles: {}, // id -> raw bundle JSON
  compiledTimelines: {}, // id -> compiled playback model
  legacyDatasets: {}, // run_island (for legacy 32-well mismatch diff)
  activeDatasetId: "m2_water_real_run",
  plateViewMode: "xml", // "xml" | "gwl_highlight" | "legacy_diff" | "m2_compare"
  selectedWell: "A1",
  overCursor: 0,
  hasSandboxServer: false,
  liveState: null,
};

let engine = null;
let lastTickMs = performance.now();

function $(id) {
  return document.getElementById(id);
}

function fmtSec(s) {
  const t = Math.max(0, Number(s) || 0);
  const m = Math.floor(t / 60);
  const sec = Math.floor(t % 60);
  return `${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}`;
}

function fmtDurationExact(s) {
  if (!Number.isFinite(s)) return "—";
  const v = s;
  if (v >= 100) return `${v.toFixed(1)}s`;
  return `${v.toFixed(3)}s`;
}

const reading = n => Number.isFinite(n) ? String(n) : "—";
const od = n => Number.isFinite(n) ? n.toFixed(4) : "—";

function segmentDuration(seg) {
  if (!Number.isFinite(seg?.real_duration_sec)) return "—";
  if (seg.duration_is_estimated || seg.evidence_level === "L2_DERIVED")
    return `约 ${seg.real_duration_sec} 秒（依据进度记录与静帧推定，缺原始事件日志）`;
  return (seg.owner === "return_33_4" && seg.evidence_level === "L1_AUDIT_TRAIL" ? "审计日志实测 " : "") + fmtDurationExact(seg.real_duration_sec);
}

function getEvidenceInfo(levelCode) {
  return EVIDENCE_BADGES[levelCode] || {
    code: String(levelCode || "visual_illustration"),
    zh: String(levelCode || "3D 预演"),
    color: "#38bdf8",
  };
}

function setEvidenceBadge(levelCode) {
  const info = getEvidenceInfo(levelCode);
  const pill = $("evidencePill");
  if (pill) pill.style.setProperty("--status", info.color);
  const lbl = $("evidenceLabel");
  if (lbl) lbl.textContent = state.mode === "nl" ? "模式 A · 规则三维预演" : "模式 B · 真机日志对齐 · " + info.zh;
  const rsBadge = $("rsEvidenceBadge");
  if (rsBadge) {
    rsBadge.textContent = info.code;
    rsBadge.style.setProperty("--ev-color", info.color);
  }
}

function stationCoord(id) {
  return STATION_COORDS[id] || STATION_COORDS["3-1"];
}

function ownerToStation(owner, segIndex) {
  if (owner === "fluent_33_4") return "33/4";
  if (owner === "rga_gripper") return segIndex === 14 ? "33/4" : "3-1";
  if (owner === "hotel_3_1") return "3-1";
  if (owner === "turntable") return "turntable";
  if (owner === "reader_tray" || owner === "reader_internal") return "reader";
  if (owner === "hotel_4_1") return "4-1";
  if (owner === "hans_gripper") {
    if (segIndex === 4) return "turntable";
    if (segIndex === 6) return "reader";
    if (segIndex === 10) return "turntable";
    return "4-1";
  }
  return "3-1";
}

/* ---------- Live Read-Only Twin Status Controller ---------- */
function renderLiveTwinBar(liveData) {
  if (!liveData) return;
  state.liveState = liveData;

  const isOnline = Boolean(liveData.connected) && liveData.source_mode !== "archive_fallback";
  updateOemTwin(isOnline);
  const badge = $("liveTwinModeBadge");
  const modeText = $("liveTwinModeText");
  if (badge) badge.classList.toggle("is-online", isOnline);
  if (modeText) {
    modeText.textContent = isOnline ? "在线实时只读" : "离线归档 · 只读";
  }

  // Anonymous D28 status
  const ref = liveData.archive_fallback_reference || {};
  const fMode = liveData.fluent_mode || "Offline";
  const initLabel = liveData.fluent_initialized === true
    ? "已初始化"
    : (liveData.fluent_initialized === false ? "未初始化" : "");
  const fluentStr = isOnline
    ? `${fMode}${initLabel ? ` · ${initLabel}` : ""}`
    : `${fMode}${ref.last_known_fluent_mode ? ` (归档 ${ref.last_known_fluent_mode})` : ""}`;
  if ($("liveFluentStatus")) $("liveFluentStatus").textContent = fluentStr;

  // 27/4 Tip Remaining (+ provenance tooltip when available)
  const tips = liveData.tip_27_4_remaining;
  const tipEl = $("liveTipRemaining");
  if (tipEl) {
    const prov = liveData.tip_provenance;
    const derived = prov?.evidence_level === "L2_DERIVED_FROM_L1_PRE_MINUS_GWL";
    tipEl.textContent = tips != null ? `${tips} 支${derived ? "（推算）" : ""}` : "—";
    if (prov && prov.evidence_level) {
      const formula = prov.derived_from && prov.derived_from.arithmetic_formula ? ` (${prov.derived_from.arithmetic_formula})` : "";
      tipEl.title = `${prov.evidence_level}${formula}${prov.note ? ` · ${prov.note}` : ""}`;
    } else {
      tipEl.title = "";
    }
  }

  // Latest AuditTrail Event
  const audit = liveData.last_audit_event;
  const auditEl = $("liveAuditEvent");
  if (auditEl) {
    if (audit && audit.timestamp_local) {
      const shortTs = String(audit.timestamp_local).replace(/\.\d+$/, "");
      auditEl.textContent = `${shortTs} · ${audit.method || audit.record_type || "Audit"}`;
      auditEl.title = `${audit.timestamp_local} | ${audit.record_type || ""} | ${audit.method || ""} | ${audit.remarks || ""}`;
    } else {
      auditEl.textContent = "无记录";
      auditEl.title = "";
    }
  }

  // Synpan running tasks & plate positions
  const running = reading(liveData.synpan_running_tasks);
  const posObj = liveData.plate_positions || {};
  const occupiedList = [];
  for (const [loc, info] of Object.entries(posObj)) {
    if (info && typeof info === "object" && info.occupied) {
      occupiedList.push(info.plate_id ? `${loc}(${info.plate_id})` : loc);
    }
  }
  const posSummary = occupiedList.length ? occupiedList.join(", ") : Object.keys(posObj).length ? "各工位空" : "板位未知";
  const synEl = $("liveSynpanStatus");
  if (synEl) {
    synEl.textContent = `${running} 在跑 · ${posSummary}`;
    const fullPosNote = Object.entries(posObj)
      .filter(([, v]) => v && typeof v === "object")
      .map(([k, v]) => `${k}: ${v.occupied ? (v.plate_id || "占用") : "空"}${v.note ? ` (${v.note})` : ""}`)
      .join("\n");
    synEl.title = fullPosNote;
  }

  const updEl = $("liveUpdatedAt");
  if (updEl) {
    const cap = liveData.captured_at ? String(liveData.captured_at).replace("T", " ").replace("+00:00", "Z") : "";
    updEl.textContent = isOnline ? `LIVE ${cap}` : (cap ? `归档 ${cap.slice(0, 16)}` : "");
  }
}

/* ---------- Real-Sync Timeline Compiler ---------- */
function compileRealSyncTimeline(bundle) {
  const id = bundle.id;
  const o13 = bundle.ownership_13_segments || [];
  const summary = bundle.summary || {};

  if (id === "island_real_run") {
    const duration = summary.video_duration_sec ?? summary.task_duration_sec ?? 0;
    const synEvents = (bundle.synpan && bundle.synpan.events) || [];
    const taskStartVidT = bundle.video_alignment?.task_start_video_t_sec ?? 0;
    const taskStartEpoch = Number((bundle.synpan && bundle.synpan.task_start_epoch) || (o13[2] && o13[2].start_epoch) || 0);

    const segments = o13.map((seg) => {
      const startVid = seg.executed && taskStartEpoch
        ? Math.max(0, taskStartVidT + (Number(seg.start_epoch || taskStartEpoch) - taskStartEpoch))
        : 0;
      const endVid = seg.executed
        ? Math.min(duration, startVid + Math.max(0.5, Number(seg.duration_sec || 0)))
        : 0;
      return {
        ...seg,
        replay_t_start: Number(startVid.toFixed(3)),
        replay_t_end: Number(endVid.toFixed(3)),
        real_duration_sec: seg.duration_sec,
        compressed: false,
      };
    });

    const timelineItems = synEvents.map((ev) => ({
      index: ev.index,
      replay_t: Number(ev.video_t_sec || 0),
      time_local: ev.time_local || ev.time_raw || "",
      evidence_level: ev.evidence_level || "L1_SYNPAN_EVENT",
      title: `${ev.step_name || "事件"}${ev.component_name ? ` · ${ev.component_name}` : ""}`,
      detail: ev.step_info || "",
      owner: ev.plate_owner || "hotel_3_1",
      raw_event: ev,
    }));

    return {
      id,
      kind: "synpan_island",
      duration,
      segments,
      fluentSteps: [],
      transferSteps: [],
      timelineItems,
      totalSummaryText: `任务耗时 ${fmtDurationExact(summary.task_duration_sec)} · ${summary.event_count ?? synEvents.length} 条星磐事件`,
    };
  }

  // M2 Water & M3-R1 Blue Ink: 1:1 real-time Fluent .gwl steps + Synpan 13-segment island + RGA return
  const sched = (bundle.fluent && bundle.fluent.scheduled_execution) || {};
  const rawSteps = sched.steps || [];
  const t0Epoch = rawSteps.length ? Number(rawSteps[0].start_epoch || 0) : 0;
  const tipInit = summary.tip_27_4_before;
  const gwlParsed = (bundle.fluent && bundle.fluent.gwl_parsed) || {};
  const transfers = new Map((gwlParsed.transfers || []).map(tr => [tr.index, tr]));
  const transferCount = gwlParsed.transfer_count ?? transfers.size;

  let runningTips = tipInit;
  const fluentSteps = rawSteps.map((st) => {
    const startSec = Number((Number(st.start_epoch || t0Epoch) - t0Epoch).toFixed(3));
    const endSec = Number((Number(st.end_epoch || st.start_epoch || t0Epoch) - t0Epoch).toFixed(3));
    if (typeof st.tips_remaining_after === "number") {
      runningTips = st.tips_remaining_after;
    }
    return {
      ...st,
      transfer: transfers.get(st.transfer_index),
      replay_t_start: startSec,
      replay_t_end: Math.max(startSec + 0.05, endSec),
      tips_remaining_live: runningTips,
      total_transfers: transferCount,
    };
  });

  const transferSteps = fluentSteps.filter((st) => st.action === "dispense");
  const fluentDur = sched.audit_duration_sec ?? summary.fluent_dispense_duration_sec ?? fluentSteps.at(-1)?.replay_t_end ?? 0;
  const pipetteDur = sched.pipette_phase?.duration_sec ?? fluentSteps.find(s => s.action.startsWith("rga"))?.replay_t_start ?? fluentDur;

  const segments = [];
  let cursor = 0;

  for (const seg of o13) {
    const idx = seg.segment_index;
    const realDur = seg.duration_sec;
    if (idx === 1) {
      segments.push({
        ...seg,
        replay_t_start: 0,
        replay_t_end: Number(pipetteDur.toFixed(3)),
        real_duration_sec: realDur,
        compressed: false,
      });
      cursor = pipetteDur;
    } else if (idx === 2) {
      segments.push({
        ...seg,
        replay_t_start: Number(cursor.toFixed(3)),
        replay_t_end: Number(fluentDur.toFixed(3)),
        real_duration_sec: realDur,
        compressed: false,
      });
      cursor = fluentDur;
    } else {
      // Compress long idle waiting windows (> 65s, e.g. 2773s wait at 3-1 or 1510s fault hold) to 6s replay window
      const compressed = realDur > 65;
      const playDur = compressed ? 6.0 : Math.max(2.0, realDur ?? 0);
      segments.push({
        ...seg,
        replay_t_start: Number(cursor.toFixed(3)),
        replay_t_end: Number((cursor + playDur).toFixed(3)),
        real_duration_sec: realDur,
        compressed,
      });
      cursor += playDur;
    }
  }

  // Append Segment #14: Fluent Return Transfer (4-1 -> 33/4)
  if (bundle.return_transfer) {
    const rt = bundle.return_transfer;
    const estimated = rt.duration_is_estimated === true || rt.evidence_level === "L2_DERIVED";
    const rtDur = Number.isFinite(rt.duration_sec) && rt.duration_sec > 0 ? rt.duration_sec : 2;
    segments.push({
      segment_index: 14,
      owner: "return_33_4",
      executed: true,
      start_ts_local: rt.start_ts_local,
      end_ts_local: rt.end_ts_local,
      duration_sec: rt.duration_sec,
      real_duration_sec: rt.duration_sec,
      duration_is_estimated: estimated,
      evidence_level: estimated ? "L2_DERIVED" : rt.evidence_level ?? "L3_KINEMATIC_INTERP",
      label_zh: `Fluent RGA 收板归位 4-1 → 33/4${rt.method ? " (" + rt.method + ")" : ""}`,
      label_en: "Fluent RGA return plate 4-1 -> 33/4",
      replay_t_start: Number(cursor.toFixed(3)),
      replay_t_end: Number((cursor + rtDur).toFixed(3)),
      compressed: false,
    });
    cursor += rtDur;
  }

  // Build concise clickable timeline event list (Load + each GWL transfer + RGA + Synpan segments 3..14)
  const timelineItems = [];
  let itemIdx = 1;
  if (fluentSteps.length > 0 && fluentSteps[0].action === "load_worklist") {
    const st0 = fluentSteps[0];
    timelineItems.push({
      index: itemIdx++,
      replay_t: st0.replay_t_start,
      time_local: st0.start_ts_local,
      evidence_level: st0.evidence_level || "L1_AUDIT_TRAIL",
      title: `载入 ${bundle.fluent.gwl_file || "Worklist.gwl"} (${transferCount} 笔移液)`,
      detail: `27/4 初始吸头 ${reading(tipInit)} 支 · 液类 ${sched.liquid_class ?? "—"}`,
      owner: "fluent_33_4",
    });
  }
  for (const tr of transferSteps) {
    const srcLabel = tr.source_well_or_channel ? `${tr.transfer?.source_station ?? "—"} ${tr.source_well_or_channel}` : "—";
    timelineItems.push({
      index: itemIdx++,
      replay_t: tr.replay_t_start,
      time_local: tr.start_ts_local,
      evidence_level: tr.evidence_level || "L2_WORKLIST_SCHEDULED",
      title: `Step ${tr.transfer_index}/${transferCount} · ${srcLabel} → ${tr.dest_well ?? "—"} (${reading(tr.volume_ul)} µL)`,
      detail: `27/4 余量 ${reading(tr.tips_remaining_live)} 支 · Z ${reading(sched.aspirate_z_mm)}/${reading(sched.dispense_z_mm)} mm`,
      owner: "fluent_33_4",
    });
  }
  for (const seg of segments) {
    if (seg.segment_index <= 1) continue;
    const waitNote = ` · ${segmentDuration(seg)}`;
    timelineItems.push({
      index: itemIdx++,
      replay_t: seg.replay_t_start,
      time_local: seg.start_ts_local || "",
      evidence_level: seg.evidence_level || "L3_KINEMATIC_INTERP",
      title: `段 #${seg.segment_index} ${seg.owner} · ${seg.label_zh}${waitNote}`,
      detail: seg.note || "",
      owner: seg.owner,
    });
  }

  const totalSummaryText = `Fluent ${fmtDurationExact(summary.fluent_dispense_duration_sec)} · ` +
    (id === "m2_water_real_run" ? `星磐 ${fmtDurationExact(summary.synpan_duration_sec)}`
      : `27/4 ${reading(tipInit)}→${reading(summary.tip_27_4_after)}`);

  return {
    id,
    kind: "fluent_and_island",
    duration: Number(cursor.toFixed(3)),
    segments,
    fluentSteps,
    transferSteps,
    timelineItems,
    totalSummaryText,
  };
}

// Pose coordinates use the Fluent base frame (mm, Z up). The rack position
// is a collar datum. Liquid heights are relative to the labware bottom.
const toMm = xyz => xyz?.map(v => v * 1000);
const deckCenter = id => toMm(engine.deckStations[id]?.center_m);
const blend = (a, b, k) => a.map((x, i) => x + (b[i] - x) * k);
function ramp(t, start, end) {
  const x = Math.max(0, Math.min(1, (t - start) / (end - start)));
  return x * x * (3 - 2 * x);
}

function fcaTarget(step) {
  const tr = step?.transfer;
  if (step?.action === "drop_diti") return deckCenter("waste_chute");
  if (!tr) return null;
  if (step.action === "get_diti") return toMm(tr.tip_coord_27_4?.local_xyz_m);
  const source = step.action === "aspirate";
  const point = toMm(source ? tr.source_local_xyz_m : tr.dest_local_xyz_m);
  const height = step.z_mm ?? (source ? tr.aspirate_z_mm : tr.dispense_z_mm);
  if (!point || !Number.isFinite(height)) return null;
  point[2] += height;
  return point;
}

// Routes between scheduled actions are illustrative. Finish lateral travel
// above the target before descending, and lift before the next traverse.
function positionFca(next, from, to, phase, { pick, drop, all = false, channel = 5 }) {
  if (!to) return;
  const xyz = blend(from || to, to, ramp(phase, 0, .30));
  const dip = ramp(phase, .30, .46) - ramp(phase, .80, 1);
  const length = engine.tipLengthMm(channel);
  const seated = !pick || phase >= .5;
  const loaded = seated && (!drop || phase < .7);
  const targetSeat = pick ? to[2] : to[2] + length;
  const seat = 285 + (targetSeat - 285) * dip;
  xyz[2] = seat - (loaded ? length : 0);
  next.deckPose.FCA = { xyz, channel, all, loaded };
}

function previewFca(next, step, phase) {
  // The 780 example uses an eight-tip column, then columns 3–6 of 33/4.
  // A is the first channel. This preview has no measured hole timestamps.
  const column = (id, n, z) => {
    const [x, y, base] = deckCenter(id);
    return [x + 9 * (n - 6.5), y + 31.5, base + z];
  };
  const tips = column("27/4", 1, 106);
  const source = column("33/5", 4, 14.2);
  const dest = n => column("33/4", n, 19.4);
  const move = (a, b, p, flags) => positionFca(next, a, b, p, { all: true, channel: 1, ...flags });
  if (step.action === "pick_tips") {
    next.previewTarget = "27/4 · A1–H1";
    move(tips, tips, phase, { pick: true });
  }
  if (step.action === "aspirate_dispense") {
    if (phase < .40) {
      next.activeStation = "33/5";
      next.previewTarget = "33/5 · 第 4 槽";
      move(tips, source, phase / .40);
    } else {
      next.previewTarget = "33/4 · A3–H3";
      move(source, dest(3), (phase - .40) / .60);
    }
  }
  if (step.action === "serial_dilution_mix") {
    const i = Math.min(3, Math.floor(phase * 4));
    next.previewTarget = `33/4 · A${3 + i}–H${3 + i}`;
    move(dest(Math.max(3, 2 + i)), dest(3 + i), phase * 4 - i);
  }
  if (step.action === "drop_tips") {
    next.previewTarget = "废料口 · waste_chute";
    const mixed = state.storyboard.steps.some(s => s.action === "serial_dilution_mix");
    move(dest(mixed ? 6 : 3), deckCenter("waste_chute"), phase, { drop: true });
  }
}

function positionRga(next, from, to, phase) {
  const start = deckCenter(from), end = deckCenter(to);
  const travel = ramp(phase, .24, .76);
  const xyz = blend(start, end, travel);
  const lift = ramp(phase, .12, .24) - ramp(phase, .76, .88);
  xyz[2] += (Math.max(start[2], end[2]) + 22 - xyz[2]) * lift;
  const angle = id => id === "33/4" ? Math.PI / 2 : 0;
  const yaw = angle(from) + (angle(to) - angle(from)) * travel;
  next.activeDevice = "fluent780_rga";
  next.activeStation = phase < .5 ? from : to;
  next.deckPose.RGA = { xyz, yaw, grip: ramp(phase, .04, .12) - ramp(phase, .88, .96) };
  next.deckPlate = { xyz, yaw: yaw - Math.PI / 2 };
}

function trayOpeningAt(events, t, fallback) {
  // A command flips tray_open at its start. Animate the tray until the
  // completion event, including when rail and rotation events share that time.
  const i = events.findLastIndex(ev => ev.video_t_sec <= t && ["tray_in", "tray_out"].includes(ev.action));
  const move = events[i];
  if (!move || move.status_code !== 0) return fallback;
  const end = events.find((ev, j) => j > i && ev.action === move.action && ev.status_code === 1);
  if (!end || end.video_t_sec <= move.video_t_sec) return fallback;
  const k = ramp(t, move.video_t_sec, end.video_t_sec);
  return move.action === "tray_out" ? k : 1 - k;
}

function islandTransfer(next, from, to, phase) {
  const a = stationCoord(from), b = stationCoord(to);
  const k = ramp(phase, .15, .85);
  const lift = ramp(phase, 0, .15) - ramp(phase, .85, 1);
  const y = a.y + (b.y - a.y) * k;
  next.armTarget = { x: a.x + (b.x - a.x) * k, y: y + lift * (Math.max(a.y, b.y) + .10 - y),
    z: a.z + (b.z - a.z) * k };
  next.railX = next.armTarget.x;
  next.armHoldPlate = true;
  if (from === "reader" || to === "reader") next.plateRotY = Math.PI / 2;
  next.platePos = next.armTarget;
  next.activeStation = k < .5 ? from : to;
}

/* ---------- 3D State Evaluation from Storyboard (Mode A) ---------- */
function evaluateStoryboardAt(sb, t, selectedIndex = null) {
  if (!sb) return;
  $("hudRealSyncPill").classList.add("hidden");
  if (!sb.steps.length) {
    engine.applyState({ preview: null, activeStation: null, isPlaying: false, deckPose: {}, deckPlate: null, rackRemaining: null, armHoldPlate: false });
    setEvidenceBadge("visual_illustration");
    $("tickerAction").textContent = "仅查看机身与台面";
    $("tickerSub").textContent = sb.warnings.join(" ");
    return;
  }
  const activeSteps = sb.steps.filter((s) => t >= s.t_start_sec && t < s.t_end_sec);
  const primary = activeSteps.find((s) => s.step_index === selectedIndex)
    || activeSteps[0]
    || sb.steps.find((s) => t < s.t_start_sec)
    || sb.steps[sb.steps.length - 1];

  const next = {
    timelineTimeSec: t,
    isPlaying: state.playing,
    deckPose: {}, deckPlate: null,
    rackRemaining: sb.steps.some(s => s.action === "pick_tips" && t >= (s.t_start_sec + s.t_end_sec) / 2) ? 96 - 8 : 96,
    activeStation: primary.to_station,
    activeDevice: primary.device,
    turntableAngle: 0, plateRotY: 0,
    armHoldPlate: false,
    armSafePark: false,
    railX: -.45,
    armTarget: { x: -.45, y: 1.24, z: .12 },
    readerScanning: false,
    readerFault: Boolean(primary.fault_sim),
    readerTrayOpen: 0,
    centrifugeLidOpen: 0,
    centrifugeSpin: false,
    centrifugeGantryZ: 0,
    xpeelActive: false,
  };

  if (sb.instrument_model !== "780") {
    const plateStation = sb.stations_involved.find(id => id.startsWith("plate_"));
    next.preview = { step: primary, plateStation,
      progress: Math.max(0, Math.min(1, (t - primary.t_start_sec) / (primary.t_end_sec - primary.t_start_sec))) };
  } else for (const st of activeSteps.length ? activeSteps : [primary]) {
    const sk = st.t_end_sec > st.t_start_sec
      ? Math.max(0, Math.min(1, (t - st.t_start_sec) / (st.t_end_sec - st.t_start_sec)))
      : 1;
    if (st.device === "fluent780_fca") {
      previewFca(next, st, sk);
      next.deckPlate = { xyz: deckCenter("33/4"), yaw: 0 };
    } else if (st.device === "fluent780_mca96") {
      const point = blend(deckCenter(st.from_station), deckCenter(st.to_station), ramp(sk, .35, .65));
      point[2] += 160 - 140 * Math.sin(sk * 2 * Math.PI) ** 2;
      next.deckPose.MCA96 = { xyz: point };
      if (!activeSteps.some(a => a.device === "hans_arm_rail"))
        next.deckPlate = { xyz: deckCenter("33/4"), yaw: 0 };
    } else if (st.device === "fluent780_rga") {
      positionRga(next, st.from_station, st.to_station, sk);
    } else if (st.device === "hans_arm_rail") {
      if (st.action === "safe_avoidance_park") {
        next.railX = -0.35;
        next.armTarget = { x: -0.35, y: 1.36, z: 0.26 };
        next.armSafePark = true;
        next.platePos = readerTraySeat(0);
      } else {
        islandTransfer(next, st.from_station, st.to_station, sk);
        if (st.to_station === "reader" || st.from_station === "reader") next.readerTrayOpen = 1;
      }
    } else if (st.device === "turntable") {
      next.turntableAngle = Math.round(sk * 90);
      next.platePos = { ...stationCoord("turntable") };
      next.plateRotY = (sk * Math.PI) / 2;
    } else if (st.device === "reader_200pro") {
      next.readerTrayOpen = st.action === "eject_tray" ? sk : 0;
      next.platePos = readerTraySeat(next.readerTrayOpen);
      next.plateRotY = Math.PI / 2;
      next.readerScanning = st.action === "measure_od600";
      next.readerFault = st.action === "fault_over_alert";
    } else if (st.device === "centrifuge_gantry") {
      next.centrifugeLidOpen = sk < 0.3 ? sk / 0.3 : (sk > 0.75 ? (1 - sk) / 0.25 : 0);
      next.centrifugeGantryZ = sk < 0.25 ? Math.sin((sk / 0.25) * Math.PI) : 0;
      next.centrifugeSpin = sk >= 0.32 && sk <= 0.72;
      next.platePos = { ...stationCoord("centrifuge") };
    } else if (st.device === "xpeel") {
      next.xpeelActive = true;
      next.platePos = { ...stationCoord("xpeel") };
    }
  }

  engine.updatePlateTexture(null, primary.liquid_state || "empty");
  engine.applyState(next);
  setEvidenceBadge("visual_illustration");
  $("tickerAction").textContent = `[Step ${primary.step_index}/${sb.steps.length}] ${primary.title_zh}`;
  $("tickerSub").textContent = next.previewTarget ? "预演目标 " + next.previewTarget : primary.title_en;

  document.querySelectorAll("#nlStepList .step-row").forEach((el) => {
    el.classList.toggle("active", Number(el.dataset.stepIndex) === primary.step_index);
  });
}

/* ---------- 3D State & Telemetry Evaluation from Real-Sync Replay (Mode B) ---------- */
function updateFluentStepperCard(bundle, timeline, activeFluentStep, t) {
  const isSynpanOnly = timeline.kind === "synpan_island";
  $("fluentNotExecutedNote").classList.toggle("hidden", !isSynpanOnly);
  $("fluentStepperBody").classList.toggle("hidden", isSynpanOnly);

  const gwlBadge = $("fluentGwlBadge");
  if (isSynpanOnly) {
    if (gwlBadge) {
      gwlBadge.textContent = "NO_GWL";
      gwlBadge.style.setProperty("--ev-color", "#94a3b8");
    }
    $("fluentStepCounter").textContent = "0/0";
    return;
  }

  const summary = bundle.summary || {};
  const sched = (bundle.fluent && bundle.fluent.scheduled_execution) || {};
  const gwlEv = (bundle.fluent && bundle.fluent.gwl_evidence_level) || "L1_GWL_LOCAL";
  const totalTr = timeline.transferSteps.length;
  const tipBefore = summary.tip_27_4_before;
  const tipAfter = summary.tip_27_4_after;

  if (gwlBadge) {
    const info = getEvidenceInfo(gwlEv);
    gwlBadge.textContent = info.code;
    gwlBadge.style.setProperty("--ev-color", info.color);
  }

  const st = activeFluentStep || timeline.fluentSteps[timeline.fluentSteps.length - 1];
  const pastFluent = t > (timeline.fluentSteps.length ? timeline.fluentSteps[timeline.fluentSteps.length - 1].replay_t_end : 0);

  const curTransferIdx = pastFluent
    ? totalTr
    : Number((st && st.transfer_index) || (st && st.action === "rga_transfer_33_4_to_3_1" ? totalTr : 0));
  $("fluentStepCounter").textContent = `Step ${curTransferIdx}/${totalTr}`;

  const returning = timeline.segments.some(s => s.owner === "return_33_4" && t >= s.replay_t_start);
  const actionText = returning ? "收板归位 · 4-1 → 33/4" : pastFluent
    ? "Fluent 移液已完成 · 整岛转运中"
    : (ACTION_LABELS_ZH[st && st.action] || (st && st.action) || "准备就绪");
  $("fsAction").textContent = actionText;

  const srcCh = st && st.source_well_or_channel;
  const srcText = srcCh ? `${st.transfer?.source_station ?? "—"} · ${srcCh}${srcCh === "D6" ? " (预混)" : ""}` : "—";
  $("fsSource").textContent = srcText;
  $("fsDestWell").textContent = (st && st.dest_well) || "—";
  $("fsVolume").textContent = Number.isFinite(st?.volume_ul) ? `${Number(st.volume_ul).toFixed(1)} µL` : "—";

  const aspZ = reading(sched.aspirate_z_mm ?? summary.aspirate_z_mm);
  const dispZ = reading(sched.dispense_z_mm ?? summary.dispense_z_mm);
  const activeZ = st && st.z_mm != null ? ` (${st.z_mm})` : "";
  $("fsZHeight").textContent = `${aspZ} / ${dispZ} mm${activeZ}`;

  const liveTips = pastFluent
    ? tipAfter
    : st?.tips_remaining_live;
  $("fsTipRemaining").textContent = reading(liveTips);
  const tipWells = st && Array.isArray(st.tip_wells_27_4) && st.tip_wells_27_4.length
    ? `(${st.tip_wells_27_4.join(",")})`
    : "";
  $("fsTipWell").textContent = tipWells;
  const consumed = Number.isFinite(tipBefore) && Number.isFinite(tipAfter) ? tipBefore - tipAfter : null;
  $("fsTipRange").textContent = `${reading(tipBefore)} → ${reading(tipAfter)} (耗 ${reading(consumed)})`;
  const pct = Number.isFinite(liveTips) ? Math.max(0, Math.min(100, (liveTips / 96) * 100)) : 0;
  $("fsTipBarFill").style.width = `${pct.toFixed(1)}%`;
}

function evaluateReplayAt(datasetId, t) {
  const bundle = state.realSyncBundles[datasetId];
  const timeline = state.compiledTimelines[datasetId];
  if (!bundle || !timeline) return;

  const isSynpanOnly = timeline.kind === "synpan_island";
  const segments = timeline.segments;
  const executedSegs = segments.filter((s) => s.executed);

  // Locate active ownership segment
  let activeSeg = executedSegs[0] || segments[0];
  for (const seg of executedSegs) {
    if (t >= seg.replay_t_start) activeSeg = seg;
    else break;
  }

  let activeFluentStep = null;
  let activeSynpanEv = null;
  let activeEvidence = activeSeg ? activeSeg.evidence_level : "L1_AUDIT_TRAIL";
  let activeTimestamp = (activeSeg && activeSeg.start_ts_local) || "";
  let tickerTitle = "";
  let tickerSub = "";

  const isM3 = datasetId === "m3_r1_ink_real_run";
  const xmlWells = (bundle.plate_reader_xml && bundle.plate_reader_xml.wells) || null;
  const liquidVisual = datasetId === "island_real_run" ? "empty" : (isM3 ? "blue_ink" : "water");

  const next = {
    timelineTimeSec: t,
    isPlaying: state.playing,
    deckPose: {}, deckPlate: null,
    rackRemaining: bundle.summary?.tip_27_4_after,
    activeStation: ownerToStation(activeSeg.owner, activeSeg.segment_index),
    activeDevice: "hans_arm_rail",
    armHoldPlate: false,
    armSafePark: false,
    railX: -.45,
    armTarget: { x: -.45, y: 1.24, z: .12 },
    turntableAngle: 0,
    readerTrayOpen: 0,
    readerScanning: false,
    readerFault: false,
    centrifugeLidOpen: 0,
    centrifugeSpin: false,
    xpeelActive: false,
    platePos: { ...stationCoord(ownerToStation(activeSeg.owner, activeSeg.segment_index)) },
    plateRotY: (activeSeg.plate_orientation_deg ?? 0) * Math.PI / 180,
  };

  if (isSynpanOnly) {
    const evs = (bundle.synpan && bundle.synpan.events) || [];
    activeSynpanEv = evs[0] || null;
    for (const ev of evs) {
      if (Number(ev.video_t_sec || 0) <= t) activeSynpanEv = ev;
      else break;
    }
    if (activeSynpanEv) {
      activeEvidence = activeSynpanEv.evidence_level || activeSeg.evidence_level || "L1_SYNPAN_EVENT";
      activeTimestamp = activeSynpanEv.time_local || activeTimestamp;
      const stName = activeSynpanEv.station || ownerToStation(activeSeg.owner, activeSeg.segment_index);
      const owner = activeSynpanEv.plate_owner || activeSeg.owner;
      const plateStation = owner === "hans_gripper" ? stName : ownerToStation(owner, activeSeg.segment_index);

      next.activeStation = stName;
      next.activeDevice = activeSynpanEv.device || "hans_arm_rail";
      next.armHoldPlate = owner === "hans_gripper";
      next.turntableAngle = Number(activeSynpanEv.turntable_angle_deg || 0);
      next.readerTrayOpen = trayOpeningAt(evs, t, activeSynpanEv.tray_open ? 1 : 0);
      next.readerScanning = owner === "reader_internal";
      next.platePos = { ...stationCoord(plateStation) };
      if (activeSeg.owner === "turntable") next.plateRotY = (next.turntableAngle * Math.PI) / 180;

      // This archive contains island events only. Keep Fluent parked and
      // interpolate the gripper between the two ownership handoffs.
      const legs = { 4: ["3-1", "turntable"], 6: ["turntable", "reader"],
        10: ["reader", "turntable"], 12: ["turntable", "4-1"] };
      const leg = legs[activeSeg.segment_index];
      const phase = (t - activeSeg.replay_t_start) / (activeSeg.replay_t_end - activeSeg.replay_t_start);
      if (leg) {
        islandTransfer(next, ...leg, phase);
      } else {
        const station = ownerToStation(activeSeg.owner, activeSeg.segment_index);
        const sc = stationCoord(station);
        next.armHoldPlate = false;
        next.platePos = station === "reader" ? readerTraySeat(next.readerTrayOpen) : { ...sc };
        next.railX = sc.x;
        next.armTarget = { ...sc, y: sc.y + .055 };
      }

      tickerTitle = `[#${activeSynpanEv.index}/${evs.length} · ${activeTimestamp}] ${activeSynpanEv.step_name || ""}`;
      tickerSub = `${activeSynpanEv.component_name ? `${activeSynpanEv.component_name} · ` : ""}${activeSynpanEv.step_info || ""}`;
    }
  } else {
    // M2 Water & M3-R1 Blue Ink
    const fluentSteps = timeline.fluentSteps;
    const fluentEndT = fluentSteps.length ? fluentSteps[fluentSteps.length - 1].replay_t_end : 0;

    if (t <= fluentEndT && fluentSteps.length) {
      activeFluentStep = fluentSteps[0];
      for (const st of fluentSteps) {
        if (t >= st.replay_t_start) activeFluentStep = st;
        else break;
      }
      activeEvidence = activeFluentStep.evidence_level || activeSeg.evidence_level;
      activeTimestamp = activeFluentStep.start_ts_local || activeTimestamp;
      const sk = activeFluentStep.replay_t_end > activeFluentStep.replay_t_start
        ? Math.max(0, Math.min(1, (t - activeFluentStep.replay_t_start) / (activeFluentStep.replay_t_end - activeFluentStep.replay_t_start)))
        : 1;
      next.activeDevice = activeFluentStep.device;
      next.rackRemaining = activeFluentStep.tips_remaining_live;
      if (activeFluentStep.action === "get_diti" && sk < .5 && Number.isFinite(next.rackRemaining))
        next.rackRemaining++;
      if (activeFluentStep.action === "rga_transfer_33_4_to_3_1") {
        positionRga(next, "33/4", "3-1", sk);
      } else {
        const st = activeFluentStep;
        const previous = fluentSteps[fluentSteps.indexOf(st) - 1];
        next.activeStation = st.action === "drop_diti" ? "waste_chute" :
          st.action === "aspirate" ? st.transfer?.source_station ?? st.station : st.station;
        positionFca(next, fcaTarget(previous), fcaTarget(st), sk, {
          pick: st.action === "get_diti", drop: st.action === "drop_diti",
        });
        next.deckPlate = { xyz: deckCenter("33/4"), yaw: 0 };
      }

      const trIdx = activeFluentStep.transfer_index;
      const totTr = activeFluentStep.total_transfers;
      const site = activeFluentStep.action === "get_diti" ? activeFluentStep.transfer?.tip_coord_27_4?.well_or_channel :
        activeFluentStep.action === "dispense" ? activeFluentStep.dest_well :
        activeFluentStep.action === "aspirate" ? activeFluentStep.source_well_or_channel : "";
      const stepPrefix = trIdx ? `Step ${trIdx}/${totTr}` : (activeFluentStep.action === "rga_transfer_33_4_to_3_1" ? "RGA 交接" : "LoadWorklist");
      tickerTitle = `[${stepPrefix} · ${activeTimestamp}] ${ACTION_LABELS_ZH[activeFluentStep.action] || activeFluentStep.action}${site ? " · " + site : ""}`;
      tickerSub = trIdx
        ? `源 ${activeFluentStep.source_well_or_channel || "—"} → ${activeFluentStep.dest_well || "—"} · ${reading(activeFluentStep.volume_ul)} µL · 27/4 余 ${reading(activeFluentStep.tips_remaining_live)} 支`
        : (activeFluentStep.detail || `${activeSeg.label_zh}`);
    } else {
      // Synpan Island segments 3..13 & Fluent Return segment 14
      const sk = activeSeg.replay_t_end > activeSeg.replay_t_start
        ? Math.max(0, Math.min(1, (t - activeSeg.replay_t_start) / (activeSeg.replay_t_end - activeSeg.replay_t_start)))
        : 1;
      const idx = activeSeg.segment_index;
      next.readerTrayOpen = activeSeg.tray_open ? 1 : 0;

      if (idx === 3) {
        next.platePos = { ...stationCoord("3-1") };
        next.activeStation = "3-1";
      } else if (idx === 4) {
        islandTransfer(next, "3-1", "turntable", sk);
      } else if (idx === 5) {
        next.turntableAngle = Math.round(sk * 90);
        next.platePos = { ...stationCoord("turntable") };
        next.plateRotY = (sk * Math.PI) / 2;
        next.activeStation = "turntable";
        next.activeDevice = "turntable";
      } else if (idx === 6) {
        islandTransfer(next, "turntable", "reader", sk);
        next.readerTrayOpen = 1;
        next.turntableAngle = 90;
      } else if (idx === 7) {
        next.readerTrayOpen = 1 - sk;
        next.turntableAngle = 90;
        next.platePos = readerTraySeat(next.readerTrayOpen);
        next.activeStation = "reader";
        next.activeDevice = "reader_200pro";
      } else if (idx === 8) {
        next.readerTrayOpen = 0;
        next.readerScanning = true;
        next.readerFault = isM3 && sk > 0.78;
        next.turntableAngle = 90;
        next.platePos = readerTraySeat(next.readerTrayOpen);
        next.activeStation = "reader";
        next.activeDevice = "reader_200pro";
      } else if (idx === 9) {
        next.readerTrayOpen = ramp(sk, 0, 1);
        next.readerFault = isM3;
        next.turntableAngle = 90;
        next.platePos = readerTraySeat(next.readerTrayOpen);
        next.activeStation = "reader";
        next.activeDevice = "reader_200pro";
      } else if (idx === 10) {
        islandTransfer(next, "reader", "turntable", sk);
        next.readerTrayOpen = 1 - ramp(sk, .15, .85);
        next.turntableAngle = 90;
      } else if (idx === 11) {
        next.turntableAngle = Math.round((1 - sk) * 90);
        next.platePos = { ...stationCoord("turntable") };
        next.plateRotY = ((1 - sk) * Math.PI) / 2;
        next.activeStation = "turntable";
        next.activeDevice = "turntable";
      } else if (idx === 12) {
        islandTransfer(next, "turntable", "4-1", sk);
      } else if (idx === 13) {
        next.platePos = { ...stationCoord("4-1") };
        next.activeStation = "4-1";
      } else if (idx === 14) {
        positionRga(next, "4-1", "33/4", sk);
      }

      tickerTitle = `[段 #${activeSeg.segment_index} · ${activeTimestamp}] ${activeSeg.label_zh}`;
      tickerSub = segmentDuration(activeSeg) +
        (activeSeg.compressed ? "（等待压缩至 6s）" : ` · ${activeSeg.evidence_level}`);
    }
  }

  engine.updatePlateTexture(xmlWells, liquidVisual);
  engine.applyState(next);
  setEvidenceBadge(activeEvidence);

  // Update 3D HUD & Real-Sync telemetry card
  $("hudRealSyncPill").classList.remove("hidden");
  $("hudOwnerTag").textContent = activeSeg.owner;
  $("hudTimestampTag").textContent = activeTimestamp || "—";

  $("rsRealTimestamp").textContent = activeTimestamp || "—";
  $("rsRealDuration").textContent = `${timeline.totalSummaryText} · 当前段 ${segmentDuration(activeSeg)}`;
  $("rsCurrentOwnerPill").textContent = `#${activeSeg.segment_index} ${activeSeg.owner}`;
  $("ownership13Caption").textContent = `段 #${activeSeg.segment_index}/${segments.length} · ${activeSeg.label_zh} · ${activeSeg.evidence_level}`;

  document.querySelectorAll("#ownership13Strip .own-chip").forEach((chip) => {
    chip.classList.toggle("active", Number(chip.dataset.segIdx) === activeSeg.segment_index);
  });

  updateFluentStepperCard(bundle, timeline, activeFluentStep, t);

  $("tickerAction").textContent = tickerTitle;
  $("tickerSub").textContent = tickerSub;

  // Highlight nearest active item in event list
  let activeItemIdx = 1;
  for (const item of timeline.timelineItems) {
    if (item.replay_t <= t + 0.05) activeItemIdx = item.index;
    else break;
  }
  document.querySelectorAll("#replayEventList .step-row").forEach((el) => {
    el.classList.toggle("active", Number(el.dataset.evIndex) === activeItemIdx);
  });

}

/* ---------- Mode A UI Rendering ---------- */
function modelPresets() {
  if (state.model === "780") return PRESET_SCENARIOS;
  const wide = state.model === "1080";
  const options = [
    ["deck_fca", "FCA 加液与 RGA 搬板", "FCA & RGA", "FCA 加液，然后 RGA 将孔板从板位 1 搬到板位 2。"],
    ["deck_rga", "RGA 机内搬板", "On-deck transfer", "RGA 从板位 1 搬板到板位 " + (wide ? "4" : "2") + "。"],
  ];
  if (wide) options.push(["deck_mca", "MCA96 整板移液与转移", "MCA96 & RGA", "MCA96 向板位 3 整板移液，然后 RGA 搬板至板位 4。"]);
  return options.map(([id, title_zh, title_en, prompt]) => ({ id, title_zh, title_en, prompt }));
}

function renderPresets() {
  const presets = modelPresets();
  const list = $("presetList");
  list.innerHTML = presets.map((p) => `
    <button class="preset-item ${p.id === state.activePresetId ? "active" : ""}" data-preset-id="${p.id}">
      <strong>${p.title_zh}</strong>
      <span>${p.title_en}</span>
    </button>
  `).join("");
  list.querySelectorAll(".preset-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = presets.find((x) => x.id === btn.dataset.presetId);
      if (!p) return;
      state.activePresetId = p.id;
      $("nlPrompt").value = p.prompt;
      compileAndLoadPrompt(p.prompt, p.id);
    });
  });
}

function compileAndLoadPrompt(promptText, presetId = null, autoplay = true) {
  const sb = compileNLStoryboard(promptText, presetId, state.model);
  state.storyboard = sb;
  renderStoryboardPanel();
  renderPresets();
  state.duration = sb.total_duration_sec;
  state.currentTime = 0;
  state.playing = Boolean(state.duration && autoplay && !sb.warnings.length);
  lastTickMs = performance.now();
  updatePlayButton();
  updateTimelineBounds();
  evaluateStoryboardAt(sb, 0);
}

function loadModelDraft() {
  const item = state.drafts.get(state.model) || modelPresets()[0];
  state.activePresetId = item.id;
  $("nlPrompt").value = item.prompt;
  $("nlPrompt").placeholder = state.model === "780" ? "描述 FCA、MCA96、RGA 或 D28 整岛预演…" :
    state.model === "480" ? "例如，FCA 加液后由 RGA 搬至板位 2" : "例如，MCA96 加液后由 RGA 搬至板位 4";
  compileAndLoadPrompt(item.prompt, item.id, false);
}

function renderStoryboardPanel() {
  const sb = state.storyboard;
  if (!sb) return;
  $("nlWarnings").textContent = sb.warnings.join(" ");
  $("nlWarnings").classList.toggle("hidden", !sb.warnings.length);
  $("nlStepCount").textContent = `${sb.steps.length} steps · ${sb.total_duration_sec}s`;
  $("nlStepList").innerHTML = sb.steps.map((s) => `
    <button class="step-row" data-step-index="${s.step_index}" data-start="${s.t_start_sec}">
      <div class="step-row-top">
        <span>#${s.step_index} · ${fmtSec(s.t_start_sec)}–${fmtSec(s.t_end_sec)} · ${s.device}</span>
        <span>${s.from_station} → ${s.to_station}</span>
      </div>
      <div class="step-row-title">${s.title_zh}</div>
    </button>
  `).join("");
  $("nlStepList").querySelectorAll(".step-row").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.playing = false;
      state.currentTime = Number(btn.dataset.start) || 0;
      updatePlayButton();
      syncTimelineUI();
      evaluateStoryboardAt(state.storyboard, state.currentTime, Number(btn.dataset.stepIndex));
    });
  });
  $("storyboardJsonBox").textContent = JSON.stringify(sb, null, 2);
}

/* ---------- Mode B UI Rendering (Real-Sync Replay + 96-Well Raw XML Heatmap) ---------- */
function wellColor(val, isInk) {
  if (!Number.isFinite(val)) return "#334155";
  const maxRef = isInk ? 0.45 : 0.10;
  const minRef = 0.038;
  const norm = Math.max(0, Math.min(1, (val - minRef) / Math.max(0.01, maxRef - minRef)));
  if (isInk) {
    const r = Math.round(18 + norm * 30);
    const g = Math.round(70 + (1 - norm) * 115);
    const b = Math.round(150 + norm * 105);
    return `rgb(${r},${g},${b})`;
  }
  const r = Math.round(15 + norm * 45);
  const g = Math.round(105 + norm * 90);
  const b = Math.round(135 + norm * 85);
  return `rgb(${r},${g},${b})`;
}

function renderFaultRecoveryCard(bundle) {
  const card = $("faultRecoveryCard");
  const body = $("faultRecoveryBody");
  const fr = bundle && bundle.fault_and_recovery;
  if (!fr) {
    card.classList.add("hidden");
    return;
  }
  card.classList.remove("hidden");
  const overCount = reading(fr.over_wells?.length);
  $("faultCount").textContent = overCount + " 个 OVER 孔";
  const slot6Text = fr.slot6_anomaly_wells
    ? Object.entries(fr.slot6_anomaly_wells).map(([k, v]) => `${k}: ${v}`).join(" · ")
    : "";
  body.innerHTML = `
    <p><strong>驱动故障：</strong><code>${fr.driver} v${fr.driver_version} · ${fr.exception_type}</code>（${fr.error_message || ""}）</p>
    <p><strong>触发原因：</strong>${fr.trigger_cause || ""}</p>
    <p><strong>${overCount} 个 OVER 孔：</strong><code>${fr.over_wells?.join(", ") ?? "—"}</code></p>
    <p><strong>安全恢复：</strong>${fr.recovery_action || ""}</p>
    ${slot6Text ? `<p><strong>Slot 6 低值备注：</strong>${slot6Text}</p>` : ""}
  `;
}

function renderHeatmap() {
  const bundle = state.realSyncBundles[state.activeDatasetId];
  if (!bundle?.plate_reader_xml) {
    for (const id of ["plateGrid", "plateModeControls", "plateSummaryBar", "wellDetailBox"]) $(id).textContent = "—";
    return;
  }

  const id = bundle.id;
  const px = bundle.plate_reader_xml;
  const stats = px.stats || {};
  const colMeans = stats.col_means || {};
  const grid = $("plateGrid");
  const controls = $("plateModeControls");
  const summaryBar = $("plateSummaryBar");

  const legacyRun1 = state.legacyDatasets.run_island;
  const m2Bundle = state.realSyncBundles.m2_water_real_run;
  const gwlWells = (bundle.fluent && bundle.fluent.gwl_parsed && bundle.fluent.gwl_parsed.plate_33_4_wells) || {};
  const gwlActiveSet = new Set(Object.keys(gwlWells));
  const activeCount = reading(bundle.summary?.active_dispensed_wells);
  const measured = reading(px.measured_count), over = reading(px.over_count);

  if (id === "m2_water_real_run") {
    if (!["xml", "gwl_highlight"].includes(state.plateViewMode)) state.plateViewMode = "xml";
    const col1 = od(colMeans["1"]);
    const col2 = od(colMeans["2"]);
    summaryBar.innerHTML = `<strong>${measured}/96 Measured · ${over} OVER</strong> · 第 1 列清水均值 <b>${col1}</b> OD vs 第 2 列干空 <b>${col2}</b> OD`;
    controls.innerHTML = `
      <button class="btn-ghost btn-xs ${state.plateViewMode === "xml" ? "active" : ""}" data-pm="xml">原始 XML (${measured}/96)</button>
      <button class="btn-ghost btn-xs ${state.plateViewMode === "gwl_highlight" ? "active" : ""}" data-pm="gwl_highlight">标出 GWL 第 1 列加液孔 (${activeCount} 孔)</button>
    `;
  } else if (id === "m3_r1_ink_real_run") {
    if (!["xml", "m2_compare"].includes(state.plateViewMode)) state.plateViewMode = "xml";
    summaryBar.innerHTML = `<strong>${measured} Measured + <span style="color:#f87171">${over} OVER</span></strong> · 蓝墨水加液区 ${activeCount} 孔`;
    controls.innerHTML = `
      <button class="btn-ghost btn-xs ${state.plateViewMode === "xml" ? "active" : ""}" data-pm="xml">M3 原始 XML (${measured}+${over} OVER)</button>
      <button class="btn-ghost btn-xs ${state.plateViewMode === "m2_compare" ? "active" : ""}" data-pm="m2_compare">对照 M2 清水板</button>
      <button class="btn-ghost btn-xs" id="btnNextOver">下个 OVER 孔 →</button>
    `;
  } else {
    if (!["xml", "legacy_diff"].includes(state.plateViewMode)) state.plateViewMode = "xml";
    const meanOd = od(stats.mean);
    summaryBar.innerHTML = `<strong>${measured}/96 Measured · ${over} OVER</strong> · 空板均值 <b>${meanOd}</b> OD (600 nm)`;
    controls.innerHTML = `
      <button class="btn-ghost btn-xs ${state.plateViewMode === "xml" ? "active" : ""}" data-pm="xml">原始 XML 校准 (${measured}/96)</button>
      ${legacyRun1 ? `<button class="btn-ghost btn-xs ${state.plateViewMode === "legacy_diff" ? "active" : ""}" data-pm="legacy_diff">标出旧驱动 ${reading(legacyRun1.plate?.legacy_mismatch_wells?.length)} 孔错位</button>` : ""}
    `;
  }

  controls.querySelectorAll("button[data-pm]").forEach((b) => {
    b.addEventListener("click", () => {
      state.plateViewMode = b.dataset.pm;
      renderHeatmap();
    });
  });

  const nextOverBtn = $("btnNextOver");
  if (nextOverBtn && id === "m3_r1_ink_real_run") {
    nextOverBtn.addEventListener("click", () => {
      const overs = px.over_wells || [];
      if (!overs.length) return;
      state.plateViewMode = "xml";
      state.selectedWell = overs[state.overCursor % overs.length];
      state.overCursor = (state.overCursor + 1) % overs.length;
      renderHeatmap();
    });
  }

  const displayPx = (id === "m3_r1_ink_real_run" && state.plateViewMode === "m2_compare" && m2Bundle && m2Bundle.plate_reader_xml)
    ? m2Bundle.plate_reader_xml
    : px;
  const mismatchSet = new Set(
    (id === "island_real_run" && legacyRun1 && legacyRun1.plate)
      ? legacyRun1.plate.legacy_mismatch_wells
      : []
  );
  const isInk = id === "m3_r1_ink_real_run" && state.plateViewMode !== "m2_compare";

  let html = `<div class="plate-hdr"></div>` + COLS.map((c) => `<div class="plate-hdr">${c}</div>`).join("");
  for (const r of ROWS) {
    html += `<div class="plate-hdr">${r}</div>`;
    for (const c of COLS) {
      const pos = `${r}${c}`;
      const w = (displayPx.wells && displayPx.wells[pos]) || { status: "Unknown", value: null };
      const isOver = w.status === "OVER";
      const isMis = id === "island_real_run" && state.plateViewMode === "legacy_diff" && mismatchSet.has(pos);
      const isGwl = (state.plateViewMode === "gwl_highlight" || isInk) && gwlActiveSet.has(pos) && !isOver;
      const bg = isOver ? "" : wellColor(w.value, isInk);
      const cls = [
        "well-cell",
        isOver ? "is-over" : "",
        isMis ? "is-mismatch" : "",
        isGwl ? "is-gwl-active" : "",
        state.selectedWell === pos ? "selected" : "",
      ].filter(Boolean).join(" ");
      html += `<button class="${cls}" data-well="${pos}" style="${bg ? `background:${bg}` : ""}" title="${pos}: ${isOver ? "OVER" : od(w.value)}">${isOver ? "!" : ""}</button>`;
    }
  }
  grid.innerHTML = html;
  grid.querySelectorAll(".well-cell").forEach((cell) => {
    cell.addEventListener("click", () => {
      state.selectedWell = cell.dataset.well;
      renderHeatmap();
    });
  });

  renderWellDetail();
}

function renderWellDetail() {
  const bundle = state.realSyncBundles[state.activeDatasetId];
  if (!bundle || !bundle.plate_reader_xml) return;
  const pos = state.selectedWell || "A1";
  const box = $("wellDetailBox");
  const w = bundle.plate_reader_xml.wells?.[pos];
  const gwlInfo = bundle.fluent && bundle.fluent.gwl_parsed && bundle.fluent.gwl_parsed.plate_33_4_wells
    ? bundle.fluent.gwl_parsed.plate_33_4_wells[pos]
    : null;

  const odText = !w
    ? "—"
    : (w.status === "OVER"
      ? `<span style="color:#f87171;font-weight:700">OVER (超量程饱和)</span>`
      : `<b>${od(w.value)}</b> OD`);

  if (bundle.id === "island_real_run") {
    const legacy = state.legacyDatasets.run_island;
    const oldVal = legacy && legacy.plate && legacy.plate.legacy_driver_wells ? legacy.plate.legacy_driver_wells[pos] : null;
    const isDiff = legacy && legacy.plate && legacy.plate.legacy_mismatch_wells
      ? legacy.plate.legacy_mismatch_wells.includes(pos)
      : false;
    box.innerHTML = `
      <strong>孔位 ${pos}</strong> · 原始 XML 600 nm: ${odText}
      ${oldVal != null ? (isDiff ? `<span style="color:#fb923c"> · 旧驱动错读 ${oldVal}</span>` : `<span style="color:#10b981"> · 旧驱动一致</span>`) : ""}
    `;
  } else {
    const m2Ref = state.realSyncBundles.m2_water_real_run;
    const m2Well = bundle.id === "m3_r1_ink_real_run" && m2Ref && m2Ref.plate_reader_xml
      ? m2Ref.plate_reader_xml.wells?.[pos]
      : null;
    const gwlSummary = gwlInfo
      ? ` · GWL: 水 ${reading(gwlInfo.water_ul)} µL + 墨 ${reading(gwlInfo.ink_ul)} µL (净 ${reading(gwlInfo.net_ul)} µL)`
      : " · GWL: —";
    const m2Note = m2Well ? ` · M2 基准: <b>${od(m2Well.value)}</b>` : "";
    box.innerHTML = `<strong>孔位 ${pos}</strong> · ${m2Well ? "M3 " : ""}600 nm: ${odText}${m2Note}${gwlSummary}`;
  }
}

function loadReplayDataset(datasetId) {
  const canonicalId = DATASET_ALIASES[datasetId] || datasetId;
  const bundle = state.realSyncBundles[canonicalId];
  const timeline = state.compiledTimelines[canonicalId];
  if (!bundle || !timeline) return;

  state.activeDatasetId = canonicalId;
  document.querySelectorAll("#datasetTabs .exp-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.ds === canonicalId);
  });

  state.duration = timeline.duration;
  state.currentTime = 0;
  state.playing = false;
  updatePlayButton();
  state.plateViewMode = "xml";
  state.selectedWell = canonicalId === "m3_r1_ink_real_run" ? "A4" : "A1";
  state.overCursor = 0;
  updateTimelineBounds();

  // Render 13-segment (+ return) ownership strip
  $("ownershipHeading").textContent = bundle.return_transfer
    ? "13 个实验步骤 + 1 个收板步骤" : "13 个归属阶段 · 未执行项置灰";
  const strip = $("ownership13Strip");
  strip.innerHTML = timeline.segments.map((seg) => {
    const shortLbl = OWNER_SHORT_LABELS[seg.owner] || seg.owner;
    const unexecCls = seg.executed ? "" : "is-unexecuted";
    return `
      <button class="own-chip ${unexecCls}" data-seg-idx="${seg.segment_index}" data-t="${seg.replay_t_start}" title="#${seg.segment_index} ${seg.owner}: ${seg.label_zh} (${seg.evidence_level}) · ${segmentDuration(seg)}">
        <span>#${seg.segment_index}</span><span>${shortLbl}</span>
      </button>
    `;
  }).join("");
  strip.querySelectorAll(".own-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const segIdx = Number(chip.dataset.segIdx);
      const seg = timeline.segments.find((s) => s.segment_index === segIdx);
      if (!seg || !seg.executed) return;
      state.playing = false;
      state.currentTime = seg.replay_t_start;
      updatePlayButton();
      syncTimelineUI();
      evaluateReplayAt(canonicalId, state.currentTime);
    });
  });

  // Render Fault & Recovery Card (for M3-R1)
  renderFaultRecoveryCard(bundle);

  // Render Event / Step List
  const evList = $("replayEventList");
  $("replayEventCount").textContent = `${timeline.timelineItems.length} 条记录`;
  evList.innerHTML = timeline.timelineItems.map((item) => {
    const badge = getEvidenceInfo(item.evidence_level);
    return `
      <button class="step-row" style="--c:${badge.color}" data-ev-index="${item.index}" data-t="${item.replay_t}">
        <div class="step-row-top">
          <span>#${item.index} · ${fmtSec(item.replay_t)} · ${item.time_local}</span>
          <span style="color:${badge.color};font-weight:600">${badge.code}</span>
        </div>
        <div class="step-row-title">${item.title}</div>
      </button>
    `;
  }).join("");
  evList.querySelectorAll(".step-row").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.playing = false;
      state.currentTime = Number(btn.dataset.t) || 0;
      updatePlayButton();
      syncTimelineUI();
      evaluateReplayAt(canonicalId, state.currentTime);
    });
  });

  // Render Data Gaps / Blind Spots
  const gaps = bundle.data_gaps || [];
  $("replayBlindSpots").innerHTML = gaps.map((g) => `<li>${g}</li>`).join("");

  renderHeatmap();
  evaluateReplayAt(canonicalId, 0);
}

function stepFluentTransfer(delta) {
  const timeline = state.compiledTimelines[state.activeDatasetId];
  if (!timeline || !timeline.transferSteps.length) return;
  const trs = timeline.transferSteps;
  let idx = -1;
  for (let i = 0; i < trs.length; i += 1) {
    if (trs[i].replay_t_start <= state.currentTime + 0.05) idx = i;
  }
  const nextIdx = Math.max(0, Math.min(trs.length - 1, idx + delta));
  state.playing = false;
  state.currentTime = trs[nextIdx].replay_t_start;
  updatePlayButton();
  syncTimelineUI();
  evaluateReplayAt(state.activeDatasetId, state.currentTime);
}

/* ---------- Mode Switching & Playback Loop ---------- */
const modeTabs = { nl: "btnModeNL", replay: "btnModeReplay", oem: "btnModeOEM" };

function selectCamera(id, instant = false) {
  if (state.model !== "780" && ["centrifuge_xpeel", "arm_reader"].includes(id)) id = "overview";
  for (const b of document.querySelectorAll("#camPresetGroup .cam-btn")) {
    b.classList.toggle("active", b.dataset.cam === id);
  }
  engine.setCameraPreset(id, instant);
}

function renderChassisCard() {
  const model = state.model;
  const spec = engine.family[model];
  const source = "程序化机身";
  $("modelName").textContent = "Fluent " + model;
  $("modelSource").textContent = source + (spec.has_island ? "" : " · 独立工作站");
  $("assetModeLabel").textContent = source + " · Fluent " + model;
  $("modelSize").textContent = [spec.width_mm, spec.depth_mm, spec.height_mm].join(" × ");
  $("modelBounds").textContent = "X 外框 " + spec.x_bounds_mm.join(" 至 ") + " mm";
  $("modelRange").textContent = spec.instrument_size + " · X 行程 " + spec.x_range_mm + " mm";
  $("modelArms").textContent = spec.arms.join(" + ");
  $("modelLayout").textContent = model === "480" ? "紧凑双臂 · 无 MCA96" :
    spec.has_island ? "质谱岛 · 三臂" : "宽台面 · 三臂";
}

function showModel(model) {
  const changed = model !== state.model;
  if (changed) {
    state.model = model;
    engine.setInstrumentModel(model);
    engine.applyState({ preview: null, oemFrame: null, activeStation: null });
  }
  document.body.dataset.model = model;
  for (const btn of document.querySelectorAll(".chassis-switch button"))
    btn.setAttribute("aria-pressed", String(btn.dataset.model === model));
  for (const btn of document.querySelectorAll(".cam-btn")) {
    const id = btn.dataset.cam;
    btn.hidden = model !== "780" && ["centrifuge_xpeel", "arm_reader"].includes(id);
    if (id === "overview") btn.textContent = model === "780" ? "全岛全景" : "整机全景";
    if (id === "fluent_deck") btn.textContent = "Fluent " + model + " 机内特写";
    btn.title = btn.textContent;
  }
  renderChassisCard();
  if (changed) selectCamera("overview", true);
}

function rememberPrompt() {
  if (state.mode === "nl") state.drafts.set(state.model, {
    prompt: $("nlPrompt").value, id: state.activePresetId,
  });
}

function switchModel(model) {
  if (model === state.model || !Object.hasOwn(engine.family, model)) return;
  if (state.mode === "replay") {
    state.beforeReplayModel = model;
    setMode("nl");
  } else if (state.mode === "oem") {
    selectOemTrack(state.oemTracks.find(t => t.instrument_model === model)?.track_id || model);
  } else {
    rememberPrompt();
    showModel(model);
    loadModelDraft();
  }
  document.querySelector(".inspector-col").scrollTop = 0;
}

function selectOemTrack(id, preserve = false) {
  const old = state.oemTrack;
  const track = state.oemTracks.find(t => trackOption(t) === id || t.track_id === id) || null;
  const model = track?.instrument_model || id;
  if (!Object.hasOwn(engine.family, model)) return;
  showModel(model);
  state.oemTrack = track;
  const resume = preserve && old && old.track_id === track?.track_id;
  if (!resume) {
    state.oemTime = 0;
    state.oemSelectedStep = null;
  }
  renderOemTrack(track, jumpOemStep, model);
  enterOemPlayback(resume ? state.playing : true);
}

function enterOemPlayback(autoplay = true) {
  const track = state.oemTrack;
  state.playing = Boolean(track && autoplay && state.oemTime < track.duration_sec);
  lastTickMs = performance.now();
  state.duration = track?.duration_sec || 0;
  state.currentTime = Math.min(state.oemTime, state.duration);
  engine.setOemTrack(track);
  state.oemAutoFocus = Boolean(track?.alignment && !engine.cameraLocked);
  $("hudRealSyncPill").classList.add("hidden");
  $("evidencePill").style.setProperty("--status", "var(--oem-warn)");
  $("evidenceLabel").textContent = track
    ? (track.completion_keyframes.length ? "模式 C · 原厂 -sim 回报驱动" : "模式 C · 原厂 -sim 规划轨迹驱动 · 示意")
    : "模式 C · 无可用原厂轨迹";
  $("oemHud").classList.toggle("hidden", !track);
  $("oemLegend").classList.toggle("hidden", !track || !engine.webglReady);
  $("transportBar").classList.toggle("hidden", !track);
  if (!track) {
    engine.applyState({ preview: null, activeStation: null, oemFrame: null });
    $("oemDelta").textContent = "—";
    $("tickerAction").textContent = "暂无原厂轨迹";
    $("tickerSub").textContent = "";
  }
  if (!engine.cameraLocked) selectCamera(track && state.model === "780" ? "fluent_deck" : "overview");
  updatePlayButton();
  updateTimelineBounds();
  evaluateCurrentFrame();
}

function setMode(nextMode) {
  if (nextMode === state.mode) return;
  const previous = state.mode;
  rememberPrompt();
  state.mode = nextMode;
  document.body.dataset.mode = nextMode;
  for (const [name, id] of Object.entries(modeTabs)) {
    const selected = nextMode === name;
    const tab = $(id);
    tab.classList.toggle("active", selected);
    tab.setAttribute("aria-selected", String(selected));
    $(tab.getAttribute("aria-controls")).classList.toggle("hidden", !selected);
  }
  document.querySelector(".inspector-col").scrollTop = 0;
  $("oemStages").classList.toggle("hidden", nextMode !== "oem");
  state.playing = false;
  const priorModel = state.model;
  if (previous === "oem") {
    state.oemTime = state.currentTime;
    restoreFamilyStatus();
    engine.setOemTrack(null);
    $("oemHud").classList.add("hidden");
    $("oemLegend").classList.add("hidden");
    $("transportBar").classList.remove("hidden");
  }
  if (nextMode === "replay") {
    state.beforeReplayModel = state.model;
    showModel("780");
  } else if (previous === "replay") {
    showModel(state.beforeReplayModel);
  }
  if (nextMode === "oem") {
    state.inspectedMode = { mode: previous, model: priorModel, time: state.currentTime,
      duration: state.duration, camera: engine.activePreset };
    const requested = state.oemTracks.find(t => t.track_id === state.requestedTrack);
    state.requestedTrack = null;
    const id = requested?.track_id || (state.oemTrack?.instrument_model === state.model ? state.oemTrack.track_id :
      state.oemTracks.find(t => t.instrument_model === state.model)?.track_id || state.model);
    selectOemTrack(id, true);
    return;
  }
  const returning = previous === "oem" && state.inspectedMode.mode === nextMode &&
    state.inspectedMode.model === state.model;
  if (previous === "oem" && !engine.cameraLocked)
    selectCamera(returning ? state.inspectedMode.camera : "overview", true);
  state.currentTime = returning ? state.inspectedMode.time : 0;
  if (nextMode === "nl") {
    if (state.storyboard?.instrument_model !== state.model) {
      loadModelDraft();
      return;
    }
    state.duration = state.storyboard.total_duration_sec;
  } else if (returning) {
    state.duration = state.inspectedMode.duration;
  } else {
    loadReplayDataset(state.activeDatasetId);
    return;
  }
  updatePlayButton();
  updateTimelineBounds();
  evaluateCurrentFrame();
}

function updatePlayButton() {
  for (const id of ["btnPlayPause", "btnNextStep", "btnPrevStep", "timelineSlider"]) $(id).disabled = !state.duration;
  $("btnPlayPause").textContent = state.playing ? "❚❚" : "▶";
  $("btnPlayPause").setAttribute("aria-pressed", String(state.playing));
  if (engine) engine.applyState({ isPlaying: state.playing, timelineTimeSec: state.currentTime });
}

function evaluateCurrentFrame() {
  if (state.mode === "nl") evaluateStoryboardAt(state.storyboard, state.currentTime);
  else if (state.mode === "replay") evaluateReplayAt(state.activeDatasetId, state.currentTime);
  else if (state.oemTrack) {
    state.oemTime = state.currentTime;
    const frame = sampleOemFrame(state.oemTrack, state.currentTime, state.oemSelectedStep);
    // Frame all arms during startup. Zoom once at the first Copy 3 approach,
    // leaving manual camera selections and orbit gestures untouched.
    if (state.oemAutoFocus && frame.target.reference_xy_mm) {
      state.oemAutoFocus = false;
      if (!engine.cameraLocked && !engine.userOrbited && engine.activePreset === "fluent_deck")
        selectCamera("oem_wells");
    }
    engine.applyState({ timelineTimeSec: state.currentTime, isPlaying: state.playing,
      activeStation: frame.target.station,
      activeDevice: frame.target.arm, oemFrame: frame });
    showOemFrame(state.oemTrack, frame, state.currentTime);
  }
}

function seek(t, pause = true, selectedIndex = null) {
  if (!Number.isFinite(t)) return;
  state.oemSelectedStep = selectedIndex;
  state.currentTime = Math.max(0, Math.min(state.duration, t));
  if (pause) state.playing = false;
  updatePlayButton();
  syncTimelineUI();
  evaluateCurrentFrame();
}

function togglePlayback() {
  if (!state.duration) return;
  if (!state.playing && state.currentTime >= state.duration) seek(0);
  state.playing = !state.playing;
  lastTickMs = performance.now();
  updatePlayButton();
}

function jumpOemStep(index, toWell = false) {
  const row = state.oemTrack?.waypoints[index];
  if (!row || state.mode !== "oem") return;
  const cam = toWell || row.reference_xy_mm ? "oem_wells" : "fluent_deck";
  if (!engine.cameraLocked && (engine.activePreset !== cam || engine.userOrbited)) selectCamera(cam);
  seek(oemStepTime(row, toWell), true, index);
}

function stepTimeline(delta) {
  if (state.mode === "oem") {
    if (!state.oemTrack) return;
    const { index } = sampleOemFrame(state.oemTrack, state.currentTime, state.oemSelectedStep);
    jumpOemStep(Math.max(0, Math.min(state.oemTrack.step_count - 1, index + delta)));
    return;
  }
  const steps = state.mode === "nl"
    ? state.storyboard?.steps.map(s => s.t_start_sec)
    : state.compiledTimelines[state.activeDatasetId]?.timelineItems.map(s => s.replay_t);
  if (!steps?.length) return;
  const times = [...new Set([0, ...steps])].sort((a, b) => a - b);
  const i = times.findLastIndex(t => t <= state.currentTime + 1e-6);
  seek(times[Math.max(0, Math.min(times.length - 1, i + delta))]);
}

function updateTimelineBounds() {
  const slider = $("timelineSlider");
  slider.step = "0.001";
  slider.max = String(state.duration || 1);
  syncTimelineUI();
}

function syncTimelineUI() {
  $("timelineSlider").value = String(state.currentTime);
  const clock = s => Number.isFinite(s) ? s.toFixed(3) + "s" : "—";
  $("timeReadout").textContent = clock(state.currentTime) + " / " + clock(state.duration);
}

function playbackLoop(now) {
  const elapsed = Math.max(0, (now - lastTickMs) / 1000);
  const dt = state.mode === "oem" ? elapsed : Math.min(0.1, elapsed);
  lastTickMs = now;
  if (state.playing) {
    state.oemSelectedStep = null;
    state.currentTime += dt * state.speed;
    if (state.currentTime >= state.duration) {
      state.currentTime = state.mode === "nl" ? 0 : state.duration;
      if (state.mode !== "nl") {
        state.playing = false;
        updatePlayButton();
      }
    }
    syncTimelineUI();
    evaluateCurrentFrame();
  }
}

/* ---------- Bootstrap ---------- */
async function init() {
  const manifestResponse = await fetch("data/manifest.json");
  const manifestResp = await manifestResponse.json();
  const server = manifestResponse.headers.get("X-D28-Sandbox");
  state.hasSandboxServer = server === "local" || server === "readonly";
  const params = new URLSearchParams(window.location.search);
  const requested = params.get("track") === "780_guv" ? "780" : params.get("track");
  const initial = requested === "780_copy3" ? "780" : (requested || params.get("model"));
  if (params.get("mode") !== "replay" && Object.hasOwn(manifestResp.fluent_family, initial))
    state.model = initial;
  document.body.dataset.mode = state.mode;
  document.body.dataset.model = state.model;
  // Load packaged sanitized datasets, real-sync bundles & live_state.json
  const fetchJson = (url) => fetch(url).then((response) => {
    return response.ok ? response.json() : null;
  }).catch(() => null);
  const datasets = Promise.all([
    fetchJson("data/live_state.json"),
    fetchJson("data/real_sync/index.json"),
    fetchJson("data/real_sync/m2_water_real_run.json"),
    fetchJson("data/real_sync/m3_r1_ink_real_run.json"),
    fetchJson("data/real_sync/island_real_run.json"),
    fetchJson("data/run_island.json"),
  ]);

  engine = new D28IslandEngine($("viewport3d"), $("labelsLayer"), {
    model: state.model, family: manifestResp.fluent_family, deckStations: manifestResp.deck_780_key_stations.stations,
  });

  // Fixed camera presets
  const camGroup = $("camPresetGroup");
  camGroup.innerHTML = Object.values(CAMERA_PRESETS).map((p) => `
    <button class="cam-btn ${p.id === "overview" ? "active" : ""}" data-cam="${p.id}" title="${p.label_en}">
      ${p.label_zh}
    </button>
  `).join("");
  camGroup.querySelectorAll(".cam-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.oemAutoFocus = false;
      selectCamera(btn.dataset.cam);
    });
  });

  // Fixed Camera Lock Toggle
  $("btnCamLock").addEventListener("click", () => {
    const nextLock = !engine.cameraLocked;
    engine.setCameraLock(nextLock);
    $("btnCamLock").classList.toggle("locked", nextLock);
    $("btnCamLock").textContent = nextLock ? "🔒 已锁定固定机位" : "🔓 固定机位锁";
    $("camLockBadge").classList.toggle("visible", nextLock);
  });

  // Theme / Labels / Enclosure Toggles
  $("btnTheme").addEventListener("click", () => {
    const isLight = document.body.classList.toggle("theme-light");
    engine.setTheme(isLight ? "light" : "dark");
    $("btnTheme").textContent = isLight ? "🌙 深色实验室" : "☀ 浅色实验室";
  });
  $("btnLabels").addEventListener("click", () => {
    const next = !engine.showLabels;
    engine.setShowLabels(next);
    $("btnLabels").classList.toggle("active", next);
  });
  $("btnEnclosure").addEventListener("click", () => {
    const next = !engine.showEnclosure;
    engine.setShowEnclosure(next);
    $("btnEnclosure").classList.toggle("active", next);
  });

  // Transport Controls
  $("btnPlayPause").addEventListener("click", togglePlayback);
  $("btnPrevStep").addEventListener("click", () => stepTimeline(-1));
  $("btnNextStep").addEventListener("click", () => stepTimeline(1));
  $("oemTrajectorySelect").addEventListener("change", e => selectOemTrack(e.target.value));
  document.addEventListener("keydown", e => {
    if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.isComposing || e.target.isContentEditable ||
        e.target.closest("textarea,select,video,input:not([type=range])")) return;
    if (!["Space", "ArrowLeft", "ArrowRight"].includes(e.code)) return;
    e.preventDefault();
    if (e.code === "Space") {
      if (!e.repeat) togglePlayback();
    } else stepTimeline(e.code === "ArrowLeft" ? -1 : 1);
  });
  $("speedSelect").addEventListener("change", (e) => {
    state.speed = Number(e.target.value) || 1.0;
  });
  $("timelineSlider").addEventListener("input", e => seek(Number(e.target.value)));

  // Mode A Compile & JSON Export
  $("nlPrompt").addEventListener("input", () => { state.activePresetId = null; });
  $("btnOemPreview").addEventListener("click", () => setMode("nl"));
  $("btnCompileNL").addEventListener("click", () => {
    state.activePresetId = null;
    compileAndLoadPrompt($("nlPrompt").value, null);
  });
  $("btnDownloadJson").addEventListener("click", () => {
    if (!state.storyboard) return;
    const blob = new Blob([JSON.stringify(state.storyboard, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "d28_storyboard_non_operational.json";
    a.click();
    URL.revokeObjectURL(a.href);
  });

  // Mode B Dataset Tabs & GWL Stepper Prev/Next
  document.querySelectorAll("#datasetTabs .exp-tab").forEach((b) => {
    b.addEventListener("click", () => loadReplayDataset(b.dataset.ds));
  });
  $("btnPrevGwlStep").addEventListener("click", () => stepFluentTransfer(-1));
  $("btnNextGwlStep").addEventListener("click", () => stepFluentTransfer(1));

  const [liveStateResp, rsIndexResp, m2Resp, m3Resp, islandResp, legacyRun1Resp] = await datasets;
  if (liveStateResp) {
    renderLiveTwinBar(liveStateResp);
  }
  if (rsIndexResp) state.realSyncIndex = rsIndexResp;
  if (legacyRun1Resp) state.legacyDatasets.run_island = legacyRun1Resp;

  for (const b of [m2Resp, m3Resp, islandResp]) {
    if (b && b.id) {
      state.realSyncBundles[b.id] = b;
      const timeline = compileRealSyncTimeline(b);
      state.compiledTimelines[b.id] = timeline;
      const caption = document.querySelector(`.exp-tab[data-ds="${b.id}"] span`);
      const last = timeline.segments.find(s => s.owner === "return_33_4");
      const xml = b.plate_reader_xml;
      if (caption) caption.textContent = `${reading(xml?.measured_count)} 读数 · ${reading(xml?.over_count)} OVER` +
        (last ? ` · 收板${last.duration_is_estimated ? "约 " + reading(last.real_duration_sec) + " 秒" : segmentDuration(last)}` : " · 未移液");
    }
  }

  await initOemPanel(manifestResp, state.hasSandboxServer, (tracks) => {
    state.oemTracks = tracks;
    if (state.mode === "oem") {
      const id = tracks.find(t => t.track_id === state.oemTrack?.track_id)?.track_id ||
        tracks.find(t => t.instrument_model === state.model)?.track_id || state.model;
      selectOemTrack(id, true);
    }
  });
  const selected = state.oemTracks.find(t => t.track_id === requested);
  const model = selected?.instrument_model || params.get("model") || requested;
  showModel(Object.hasOwn(engine.family, model) ? model : "780");
  state.requestedTrack = selected?.track_id || (params.get("mode") === "oem" && params.has("model")
    ? state.oemTracks.find(t => t.instrument_model === state.model)?.track_id : manifestResp.oem_default_track);
  const preset = modelPresets().find(p => p.id === params.get("preset"));
  if (preset) state.drafts.set(state.model, preset);
  loadModelDraft();
  for (const btn of document.querySelectorAll(".chassis-switch button"))
    btn.addEventListener("click", () => switchModel(btn.dataset.model));
  if (!params.has("mode") || params.get("mode") === "nl") state.playing = true;
  const tabs = Object.values(modeTabs).map($);
  for (const [name, id] of Object.entries(modeTabs)) {
    $(id).addEventListener("click", event => {
      setMode(name);
      if (event.detail) event.currentTarget.blur(); // Pointer selection leaves ←/→ for playback.
    });
    $(id).addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
      event.preventDefault();
      const step = event.key === "ArrowRight" ? 1 : -1;
      const tab = tabs[(tabs.indexOf(event.currentTarget) + step + tabs.length) % tabs.length];
      tab.focus();
      tab.click();
    });
  }
  $("liveOemStatus").addEventListener("click", () => setMode("oem"));

  // Deep-link URL params (?mode=nl|replay|oem&ds=...&cam=...&lock=1&t=...&pause=1)
  const qCam = params.get("cam") === "fluent" ? "fluent_deck" : params.get("cam");
  if (qCam && CAMERA_PRESETS[qCam]) selectCamera(qCam, true);
  if (params.get("lock") === "1") {
    engine.setCameraLock(true);
    $("btnCamLock").classList.add("locked");
    $("btnCamLock").textContent = "🔒 已锁定固定机位";
    $("camLockBadge").classList.add("visible");
  }
  if (params.get("mode") === "oem") {
    setMode("oem");
    if (qCam && CAMERA_PRESETS[qCam]) {
      state.oemAutoFocus = false;
      selectCamera(qCam, true);
    }
    if (state.oemTrack && params.has("t")) seek(Number(params.get("t")) || 0, params.get("pause") === "1");
  } else if (params.get("mode") === "replay") {
    const qDs = params.get("ds");
    const mappedDs = qDs ? (DATASET_ALIASES[qDs] || qDs) : null;
    if (mappedDs && state.realSyncBundles[mappedDs]) state.activeDatasetId = mappedDs;
    setMode("replay");
    const qT = params.get("t");
    if (qT != null && !Number.isNaN(Number(qT))) {
      state.currentTime = Number(qT);
      syncTimelineUI();
      evaluateReplayAt(state.activeDatasetId, state.currentTime);
    }
  } else if (params.get("t") != null && !Number.isNaN(Number(params.get("t")))) {
    state.currentTime = Number(params.get("t"));
    syncTimelineUI();
    evaluateStoryboardAt(state.storyboard, state.currentTime);
  }
  if (params.get("pause") === "1") {
    state.playing = false;
  }

  updatePlayButton();
  engine.beforeRender = playbackLoop;
}

init();
