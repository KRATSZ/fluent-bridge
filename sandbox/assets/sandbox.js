/** Read-only OEM inspector and deterministic ULF trajectory sampler. */
const $ = (id) => document.getElementById(id);
const categories = {
  sim_hardware_interface_missing: "仿真接口与工作台通知",
  pathfinder_queue_wait: "路径规划排队",
  pipetting_speed_clamped: "移液速度受限",
  pathfinder_evasion_inhibited: "路径避让受限",
  liquid_submerge_insufficient: "液面浸没不足",
  pipetting_accel_clamped: "移液加减速度受限",
  run_finished_with_warnings: "带警告结束",
  unclassified: "未分类",
  carrier_reference_missing: "缺少载架引用",
  workspace_api_missing_during_migration: "迁移时缺少工作台接口",
  instrument_worktable_size_mismatch: "仪器与工作台尺寸不匹配",
  startup_configuration_error: "启动配置错误",
  connection_monitor_error: "连接监测错误",
  workspace_creation_failed: "创建工作台失败",
  workspace_carrier_collision: "工作台载架冲突",
};

// Insert evidence as text, including strings returned by the local API.
function el(tag, className, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...children);
  return node;
}

const statusTone = { FAILED: "oem-fail", PASSED_WITH_WARNINGS: "oem-warn", PASSED: "oem-ok" };
function status(model, sim) {
  const labels = { FAILED: "失败", PASSED_WITH_WARNINGS: "带警告通过", PASSED: "通过", UNKNOWN: "状态未知", PARTIAL: "部分记录" };
  return el("span", statusTone[sim.status], model + (sim.scope === "startup_only" ? " 启动" : " ") + (labels[sim.status] || sim.status));
}

let twinOnline = false;
let snapshot;
const bvhTone = hits => hits === 0 ? "oem-ok" : Number.isFinite(hits) ? "oem-fail" : "oem-warn";
const bvhText = hits => Number.isFinite(hits) ? `BVH 碰撞 ${hits}` : "BVH 待核验";
const trackName = id => ({ "780_copy3": "780 Copy 3", "780": "780 历史 GUV", "780_guv": "780 历史 GUV" })[id] || id;
const historicalGuv = id => id === "780" || id === "780_guv";
export const trackOption = t => t.track_id === "780" ? "780_guv" : t.track_id;
export function updateOemTwin(online) {
  twinOnline = online;
  if ($("oemTwinState")) $("oemTwinState").textContent = online ? "在线实时只读" : "离线 · 归档回放";
}

function familyStatus(data) {
  const models = ["480", "780", "1080"];
  const errors = models.reduce((n, m) => n + data.fluent_tools.log_diagnostics[m].errors, 0);
  const labels = models.map(m => m === "780" ? "780 Copy 3" : m);
  const sims = models.map(m => data.simulations[m]);
  const items = sims.every(s => s.status === sims[0].status)
    ? [status(labels.join(" / ") + " 均", sims[0])]
    : sims.map((s, i) => status(labels[i], s));
  return [...items, el("span", errors ? "oem-fail" : "oem-ok", " · " + errors + " 错误")];
}

function renderStages(data) {
  const island = data.verification.island_historical;
  const stages = data.stages.map((stage, index) => {
    const info = el("span");
    if (stage.id === "previz") info.textContent = "离线预演";
    if (stage.id === "handoff") {
      info.append(`源 ${island.source_sha256_prefix} · ${island.frames_checked} 帧 · `,
        el("b", bvhTone(island.bvh_hits), bvhText(island.bvh_hits)));
    }
    if (stage.id === "oem") {
      info.id = "oemStageReceipt";
    }
    if (stage.id === "twin") info.id = "oemTwinState";
    return el("li", "", el("b", "", String(index + 1).padStart(2, "0")), el("strong", "", stage.label), info);
  });
  $("oemStages").replaceChildren(...stages);
  updateOemTwin(twinOnline);
}

function renderReceipt(model, sim, log) {
  const startup = sim.scope === "startup_only";
  const title = el("h3", "", `Fluent ${model} · ${startup ? "历史启动记录" : "工作单仿真"}`,
    el("code", statusTone[sim.status], sim.status));
  const article = el("article", "oem-receipt", title);
  article.dataset.trackId = sim.track_id;
  article.dataset.runId = sim.run_id;
  article.append(el("p", "oem-meta", "Run ID · ", el("code", "", sim.run_id)),
    el("p", "", `工作单采集区间 · ${log.errors} 错误 · ${log.warnings} 条警告`,
      el("strong", "oem-warn", `（可处理 ${log.actionable_warnings} 条）`)));
  const scopes = sim.parse_scopes;
  if (scopes && scopes.run_id === sim.run_id) {
    const { original_receipt: original, reparse } = scopes;
    article.append(el("p", "", `原始收据 · ${original.ulf_records} ULF / ${original.pipetting_logs} 移液日志`),
      el("p", "", `复核重解析 · ${reparse.ulf_records} ULF / ${reparse.pipetting_steps} 移液步 / ${reparse.motion_plans} 规划`));
  }
  if (startup) {
    const mode = sim.ui_simulated_verified ? "仅确认 UI Simulated" : "未确认模拟模式";
    const size = sim.worktable_size_mismatch ? "工作台尺寸不符" : "启动异常";
    article.append(
      el("p", "", `${mode}。${size}，${sim.worklist_loaded ? "已载入工作单" : "未运行工作单"}。`),
      el("p", "oem-meta",
        `system.config 的 SHA-256 ${sim.system_config_restored_sha256_match ? "已还原" : "未还原"}。`,
        sim.workspace_unchanged ? "共享工作台未变更。" : "共享工作台已变更。"),
      el("strong", "oem-fail", sim.guard_verified_on_shared_store ? "共享工作台保护曾拦截切换" : "未确认保护拦截"),
    );
  } else if (sim.worktable) {
    const deck = sim.worktable;
    const pairs = { cleaner_waste: "清洗槽与废液槽", rear_right: "后延伸板与右侧壁", rear_left: "后延伸板与左侧壁" };
    const outside = sim.outside_run_errors;
    const restored = sim.workspace_unchanged && sim.methods_unchanged &&
      sim.system_config_restored_sha256_match && sim.worklist_restored_sha256_match;
    article.append(
      el("p", "", `清水工作单 · ${log.steps} 步 · 吸液 ${log.aspirations} 次，排液 ${log.dispenses} 次，共 ${log.dispensed_ul} µL。仅为指令量。`),
      el("details", "oem-ulf",
        el("summary", "oem-warn", `静态包围盒重叠 ${deck.static_box_overlaps.length} 对 · X 越界 ${deck.x_violations} 项`),
        ...deck.static_box_overlaps.map(o => el("p", "", pairs[o.pair] + " · " + (100 * o.fraction).toFixed(2) + "%")),
        el("p", "oem-meta", `静态检查覆盖 ${deck.checked} 项的 X 范围。包围盒重叠需复核，BVH 检查范围另列。`)),
      el("details", "oem-ulf",
        el("summary", "", "共享工作台保护与切换日志"),
        el("p", "", sim.isolated && sim.allow_shared_workspace_switch ? "本次明确授权后在隔离副本中切换。默认禁止切换共享工作台。" : "未确认授权隔离切换。"),
        el("p", "", restored ? "工作台、方法、系统配置和工作单复核一致。" : "还原待复核。",
          sim.database_unchanged ? "数据库摘要一致。" : "数据库整体摘要有变化。"),
        el("p", "oem-meta", `切换日志另计错误，工作单采集前 ${outside.before_capture} 条，采集后 ${outside.after_capture} 条。` +
          (sim.recovered_after_restore_failure ? "首次还原失败，恢复后已复核。" : "")),
      ),
    );
  } else {
    article.append(
      el("p", "", `${sim.run_finished ? "已完成" : "未完成"} · ${log.aspirations} 次吸液 · ${log.dispenses} 次排液 · ${log.dispensed_ul} µL 指令量`),
      el("p", "oem-meta", `液面浸没不足 ${log.warning_categories.liquid_submerge_insufficient || 0} 条，移液加速度受限 ${log.warning_categories.pipetting_accel_clamped || 0} 条。`),
    );
  }
  const details = el("details", "oem-ulf",
    el("summary", "", `ULF 分类 · ${log.warnings} 条警告 / ${log.errors} 条错误`));
  if (sim.worktable) details.append(el("p", "oem-meta", `工作单采集时段内 · 可处理 ${log.actionable_warnings} 条，其他 ${log.other_warnings} 条。`));
  const list = el("dl", "oem-list");
  for (const [severity, counts] of [["警告", log.warning_categories], ["错误", log.error_categories]]) {
    for (const [key, count] of Object.entries(counts)) {
      const label = el("dt", "", severity + " · " + (categories[key] || key));
      label.title = key;
      list.append(label, el("dd", "", String(count)));
    }
  }
  details.append(list,
    el("p", "oem-meta", `AuditTrail ${log.audit_records} 条 · 方法运行 ${log.run_count} 次 · 工作单 ${log.worklists} 份`),
    ...(scopes ? [] : [el("p", "oem-meta", `ULF 原收据 ${log.receipt_records} 条，复核 ${log.records} 条。`,
      startup ? `启动弹窗共 ${sim.workspace_review.failed_dialog_lines} 行。`
        : `移液日志条目 · 收据 ${sim.receipt_pipetting_step_count}，复核 ${log.pipetting_step_count}。`)]),
    el("p", "oem-meta", `FluentControl ${sim.fluentcontrol_version} -sim · ${sim.started_at_utc.slice(0, 19).replace("T", " ")} UTC`));
  article.append(details);
  return article;
}

function renderGeometry(geometry, verification) {
  const counts = geometry.summary_counts;
  const values = [
    [counts.exact_matches, "精确匹配", "oem-ok"],
    [counts.minor_deltas, "小差", "oem-warn"],
    [counts.material_gaps, "保留差异", "oem-gap"],
  ];
  const legend = el("div", "oem-legend");
  const bar = el("div", "oem-bar");
  bar.setAttribute("aria-hidden", "true");
  for (const [n, label, tone] of values) {
    const segment = el("span", tone);
    segment.style.flex = String(n);
    bar.append(segment);
    const value = tone === "oem-ok" ? `${n}/${counts.total_comparisons}` : String(n);
    legend.append(el("span", "", el("b", tone, value), " 项" + label));
  }
  $("oemGeometry").replaceChildren(legend, bar);
  const filter = $("oemDiffOnly");
  const labels = { exact_match: "一致", minor_delta: "小差", material_gap: "差异" };
  const units = { mm: "", deg: "°", count: " 个" };
  function drawRows() {
    const rows = geometry.comparisons.filter((r) => !filter.checked || r.status !== "exact_match").map((r) => {
      const row = el("tr", r.status, el("th", "", r.label_zh),
        el("td", "", r.oem_value + units[r.unit]), el("td", "", r.our_value + units[r.unit]),
        el("td", "", (r.delta > 0 ? "+" : "") + r.delta), el("td", "", labels[r.status]));
      row.title = r.id;
      return row;
    });
    $("oemGeometryRows").replaceChildren(...rows);
  }
  filter.onchange = drawRows;
  drawRows();
  const checks = [
    ["standalone", "Round 8 单机", p => `TCP 整帧 / 半帧误差 ${p.tcp_integer_mm} / ${p.tcp_half_frame_mm} mm · 驱动 ${p.drive_frames_checked} 帧 · ${bvhText(p.drive_bvh_hits)}`],
    ["round8_island_temp_compat", "Round 8 临时整岛适配", p =>
      `需支脚 +${p.support_extension_mm} mm，X 基准调整 ${p.x_datum_shift_mm} mm。` +
      (p.official_island_reassembled === false ? "正式整岛未重装。" : p.status_note)],
    ["island_historical", "历史整岛 · Round 5", p => `持板误差 RGA / HANS ${p.max_rga_hold_tcp_err_mm} / ${p.max_hans_hold_tcp_err_mm} mm`],
    ["real_sync_replay_historical", "历史真机日志回放", p => `尖端与 CAD 靶点最大差 ${p.mesh_apex_vs_cad_target_err_mm} mm · 离线采样`],
  ];
  $("oemVerification").replaceChildren(...checks.map(([scope, name, describe]) => {
    const proof = verification[scope];
    const count = proof.frames_checked == null ? proof.poses_checked + " 姿态" : proof.frames_checked + " 帧";
    const card = el("article", "oem-proof",
      el("div", "", el("strong", "", name), el("strong", bvhTone(proof.bvh_hits), bvhText(proof.bvh_hits))),
      el("div", "", "源单机 SHA-256 ", el("code", "", proof.source_sha256_prefix), " · " + count),
      el("p", "oem-meta", describe(proof)));
    card.dataset.scope = scope;
    card.title = proof.source_fluent780_sha256;
    return card;
  }));
  if (!verification.standalone.glb_matches_report) {
    $("oemVerification").prepend(el("p", "oem-warn", "单机报告和 GLB 未核对一致。"));
  }
  $("geometryBoundary").textContent = `780 几何 ${counts.exact_matches}/${counts.total_comparisons} 精确匹配，保留 ${counts.material_gaps} 项差异`;
}

function renderTrackEvidence(track) {
  const receipts = $("oemSimulations"), infoPad = $("oemInfoPad");
  receipts.replaceChildren();
  infoPad.replaceChildren();
  $("oemTools").replaceChildren();
  $("oemAuditHeading").textContent = "原厂收据与诊断";
  $("oemAudit").scrollTop = 0;
  if (!track || !snapshot) {
    $("liveOemStatus").textContent = "当前机型暂无配对收据";
    $("oemStageReceipt")?.replaceChildren();
    renderCaptureBoundary([]);
    return;
  }
  const { track_id: id, instrument_model: model, run_id: run } = track;
  const { fluent_tools: tools, infopad_by_track } = snapshot;
  const historical = historicalGuv(id) ? snapshot.historical_780_guv : null;
  const sim = historical ? historical.simulation : snapshot.simulations[model];
  const log = historical ? historical.log_diagnostics : tools.log_diagnostics[model];
  const name = trackName(id);
  $("oemAuditHeading").textContent = "原厂收据与诊断 · " + name;
  const paired = sim?.track_id === id && sim.run_id === run && log;
  const active = () => paired ? [status(name, sim),
    el("span", log.errors === 0 ? "oem-ok" : "oem-fail", ` · ${log.errors} 错误`),
    el("span", "oem-warn", ` · ${log.warnings} 条警告`)] : [el("span", "oem-warn", "当前轨迹无配对收据")];
  $("liveOemStatus").replaceChildren("原厂仿真 · 工作单内", ...active());
  $("oemStageReceipt").replaceChildren(...active());
  renderCaptureBoundary(paired ? [log] : []);
  receipts.append(paired ? renderReceipt(name, sim, log) :
    el("p", "oem-warn", "未找到与当前轨迹和运行编号一致的收据。"));
  const panel = infopad_by_track[id];
  const match = panel?.track_id === id && panel.track_run_id === run &&
    (panel.is_post_run ? panel.run_id === run : panel.capture_scope === "standalone_idle" && panel.run_id == null);
  const available = match && panel.capture_available && panel.native_panel_located;
  if (match) {
    const unit = el("div", "oem-snapshot", el("strong", "", name),
      el("span", "", panel.is_post_run ? "方法运行后" : "独立空闲"),
      el("span", "", available ? `${panel.samples} 次采集 · ${panel.tabs} 标签 · ${panel.selected_native_count} 条原生消息` : "未取得快照"));
    unit.dataset.trackId = id;
    unit.dataset.runId = panel.run_id ?? "";
    infoPad.append(unit, el("p", panel.is_post_run ? "oem-meta" : "oem-warn",
      panel.is_post_run ? `${panel.status_note} · ${panel.run_id}` : "独立空闲快照，不可作为本次运行无警告证明"));
  } else infoPad.append(el("p", "oem-warn", "当前轨迹没有可核对的 InfoPad 快照。"));
  const { zeia_parser: zeia, script_search: search } = tools;
  const list = el("dl", "oem-list");
  for (const [tool, summary] of [
    ["zeia_parser", `识别 ${zeia.recognized} / ${zeia.member_count} 项 · ${zeia.parse_errors} 解析错误`],
    ["script_search", `${search.scripts} 个脚本 · ${search.statements} 条语句 · ${search.search_results} 命中`],
    ["log_diagnostics", paired ? `${name} · ${log.records} 条 ULF` : "—"],
    ["infopad_parser", available ? `${panel.samples} 份快照 · ` + (panel.matches_client_parser ? "解析结果一致" : "解析有差异") : "—"],
  ]) list.append(el("dt", "", el("code", "", tool)), el("dd", "", summary));
  $("oemTools").append(list);
}

function renderCaptureBoundary(logs) {
  const errors = logs.reduce((n, log) => n + log.errors, 0);
  const warnings = logs.some(log => log.actionable_warnings > 0);
  $("captureBoundary").textContent = logs.length ?
    `工作单采集区间 ${errors} 错误${warnings ? "，含可处理警告" : ""}` : "工作单采集区间待核对";
  $("captureBoundary").className = errors ? "oem-fail" : warnings ? "oem-warn" : "";
}

export function restoreFamilyStatus() {
  if (!snapshot) return;
  $("liveOemStatus").replaceChildren("原厂仿真 · 工作单内", ...familyStatus(snapshot));
  renderCaptureBoundary(Object.values(snapshot.fluent_tools.log_diagnostics));
}

function renderOem(data) {
  snapshot = data;
  renderGeometry(data.geometry, data.verification);
  renderStages(data);
  restoreFamilyStatus();
  const { round8, standalone } = data.verification;
  const maxSize = Math.max(...Object.values(round8.models).flatMap(m => m.size_delta_mm.map(Math.abs)));
  const maxTravel = Math.max(...Object.values(round8.models).map(m => Math.abs(m.x_range_delta_mm)));
  const hits = Object.values(round8.models).map(m => m.bvh_hits);
  const bvh = hits.length && hits.every(Number.isFinite) ? hits.reduce((a, b) => a + b) : null;
  $("oemCadStatus").className = bvhTone(bvh);
  $("oemCadStatus").textContent = `Round 8 · 外尺寸差 ${maxSize.toFixed(2)} mm · X 行程差 ${maxTravel.toFixed(2)} mm · 机身 ${bvhText(bvh)}`;
  $("oemCadStatus").title = `机身 BVH 碰撞 ${bvh} · 780 GLB 报告 SHA-256 ${standalone.report_glb_sha256}`;
  $("oemContent").classList.remove("hidden");
}

export function initOemPanel(manifest, hasServer, onTracks) {
  const file = manifest?.oem_validation_file || "data/oem_validation.json";
  const button = $("btnOemRefresh");
  if (!hasServer) button.title = "重新读取静态校验记录";
  async function refreshOemValidation(event) {
    button.disabled = true;
    $("oemSource").textContent = "正在读取校验记录…";
    const urls = hasServer ? ["/api/oem_validation", file] : [file];
    try {
      for (const url of urls) {
        try {
          const response = await fetch(url, { method: "GET", cache: "no-store" });
          if (!response.ok) continue;
          const data = await response.json();
          if (!data.readonly_guaranteed || data.hardware_execution !== false) continue;
          renderOem(data);
          const tracks = (data.oem_sim_trajectories || []).filter(t =>
            t.waypoints?.length && t.duration_sec > 0 && data.fluent_family?.[t.instrument_model]);
          const options = tracks.map(track => {
            const n = track.well_count, steps = track.step_count;
            const travel = `（${steps} 段 · X 行程 ${track.x_range_mm} mm）`;
            const title = {
              "780_copy3": () => `D28 Copy 3 · 清水 ${n} 孔 · ${steps} 段`,
              "480": () => `紧凑机型 ${n} 孔清水${travel}`,
              "1080": () => `宽台面 ${n} 孔 GUV${travel}`,
              "780_guv": () => `历史 GUV · ${n} 孔 · ${steps} 段`,
            }[trackOption(track)]();
            const option = el("option", "", "Fluent " + track.instrument_model + " · " + title);
            option.value = trackOption(track);
            return option;
          });
          for (const model of Object.keys(data.fluent_family)) {
            if (tracks.some(t => t.instrument_model === model)) continue;
            const empty = el("option", "", "Fluent " + model + " · 暂无轨迹");
            empty.value = model;
            options.push(empty);
          }
          $("oemTrajectorySelect").replaceChildren(...options);
          const sample = response.headers.get("X-OEM-Source") === "sample" ||
            manifest?.rebuild_source === "bundled_deidentified_sample";
          const single = data.verification.standalone;
          onTracks(tracks, single);
          const source = sample ? "随仓样本" : url === file ? (hasServer ? "接口不可用，显示归档" : "静态归档") : "只读收据";
          const refreshed = event && url !== file ? " · 已刷新" : "";
          $("oemSource").textContent = `-sim · ${source} · ${data.audited_at_utc.slice(0, 10)}${refreshed}`;
          return;
        } catch {
          // An unavailable API still allows a static, de-identified inspection.
        }
      }
      const empty = $("oemContent").classList.contains("hidden");
      $("oemSource").textContent = empty ? "校验记录不可用，请重试" : "刷新失败，保留上次记录";
      if (empty) $("liveOemStatus").textContent = "OEM · 暂无记录";
    } finally {
      button.disabled = false;
    }
  }
  button.addEventListener("click", refreshOemValidation);
  return refreshOemValidation();
}

const actionNames = {
  TipPick: "取吸头", TipDrop: "退吸头", Aspirate: "吸液", Dispense: "吐液",
  Move: "移动", Grip: "夹取", Release: "释放", Transfer: "转运",
};
const stationNames = { "27/4": "吸头架", "33/5": "储液槽", "33/4": "孔板", waste_chute: "废料口" };
const mm = value => Number.isFinite(value) ? value.toFixed(2) + " mm" : "—";
const stepName = row => actionNames[row.action] || row.action;
const volume = row => row.volume_ul == null ? "" : row.volume_ul + " µL";
const locationName = row => [row.station === "waste_chute" ? stationNames[row.station] : row.station, row.well].filter(Boolean).join(" ");
const signed = value => (value < 0 ? "−" : "+") + Math.abs(value).toFixed(3);
const clockTime = stamp => stamp ? stamp.slice(11, 23) : "无时戳";

// Give each arm a monotonic clock. The completion stream owns the times and
// positions. A timed approach can guide interpolation up to the FIRST report,
// but cannot replace a report, even when the planned endpoint differs.
const clocksByTrack = new WeakMap();
function armClocks(track) {
  if (clocksByTrack.has(track)) return clocksByTrack.get(track);
  const clocks = new Map();
  function clock(arm) {
    if (!clocks.has(arm)) clocks.set(arm, { reports: [], knots: [] });
    return clocks.get(arm);
  }
  for (const p of track.completion_keyframes) {
    if (Number.isFinite(p.t_sec)) clock(p.arm).reports.push(p);
  }
  for (const c of clocks.values()) c.reports.sort((a, b) => a.t_sec - b.t_sec);
  for (const row of track.waypoints) {
    const c = clock(row.arm);
    const first = c.reports.find(p => p.step === row.step);
    if (!first && c.reports.length) continue;
    for (const p of row.path) {
      if (!Number.isFinite(p.t_sec) || (first && p.t_sec >= first.t_sec)) continue;
      if (first && !row.completion_confirmed) continue;
      if (c.reports.some(r => r.t_sec === p.t_sec)) continue;
      c.knots.push({ ...p, arm: row.arm, channel: row.channel, step: row.step });
    }
  }
  for (const c of clocks.values()) {
    c.knots.push(...c.reports);
    c.knots.sort((a, b) => a.t_sec - b.t_sec);
  }
  clocksByTrack.set(track, clocks);
  return clocks;
}

function sampleArm({ reports, knots }, t) {
  const i = knots.findLastIndex(p => p.t_sec <= t);
  if (i < 0) return null;
  const a = knots[i], b = knots[i + 1] || a;
  const report = reports.findLast(p => p.t_sec <= t);
  // Pre-plan idle samples have no move start. Hold the last position until
  // the final second of the interval, then ease into the next recorded pose.
  const start = b.step == null ? Math.max(a.t_sec, b.t_sec - 1) : a.t_sec;
  const f = b.t_sec > start ? Math.max(0, (t - start) / (b.t_sec - start)) : 0;
  const k = f * f * (3 - 2 * f);
  const mix = key => !k ? a[key] : a[key].map((x, j) => x + k * (b[key][j] - x));
  const raw = mix("oem_xyz_mm"), mapped = mix("mapped_xyz_mm");
  const axis = a.axis_xyz_mm && (!k || b.axis_xyz_mm) ? mix("axis_xyz_mm") : null;
  const delta = Math.hypot(...mapped.map((x, j) => x - raw[j]));
  const interpolating = k > 0 && b.mapped_xyz_mm.some((v, j) => v !== a.mapped_xyz_mm[j]);
  return { raw, mapped, axis, delta, report, interpolating, channel: a.channel ?? b.channel,
    reporting: Boolean(report && !interpolating), timestamp: report?.timestamp };
}

export function oemStepTime(row, toWell = false) {
  const reports = row.completed_positions;
  const liquid = row.liquid_position_sec ?? reports.at(-1)?.t_sec;
  const step = row.t_sec ?? reports[0]?.t_sec ?? row.estimated_end_sec ?? row.start_sec;
  return toWell ? liquid ?? step : step;
}

export function sampleOemFrame(track, t, selectedIndex = null) {
  const steps = track.waypoints, positions = {}, samples = {};
  let initial;
  for (const [arm, clock] of armClocks(track)) {
    const sample = sampleArm(clock, t);
    if (!sample) continue;
    samples[arm] = sample;
    positions[arm] = { xyz: sample.mapped, channel: sample.channel };
    if (sample.report && (!initial || sample.report.t_sec >= initial.t_sec)) initial = sample.report;
  }
  // Selection affects the inspector only, never the visible arm coordinates.
  let index = steps.findLastIndex(row => row.start_sec <= t);
  const arrival = steps.findIndex(row => Number.isFinite(row.t_sec) && Math.abs(row.t_sec - t) < 1e-7);
  if (steps[selectedIndex]) index = selectedIndex;
  else if (arrival >= 0) index = arrival;
  else if (steps[index]?.action === "Move") {
    const fca = steps.findLastIndex(row => row.arm === "FCA" && row.start_sec <= t);
    if (["TipPick", "Aspirate", "Dispense"].includes(steps[fca]?.action)) index = fca;
    else if (initial?.step != null && steps[initial.step - 1]?.action === "Move" &&
             initial.t_sec >= steps[index].start_sec) index = initial.step - 1;
  }
  const target = steps[index] || initial || steps[0];
  const focus = samples[target.arm] || { raw: null, mapped: null, axis: null };
  return { index, target, positions, ...focus, onTarget: index >= 0 && arrival === index };
}

export function renderOemTrack(track, onJump, model) {
  const list = $("oemStepList");
  list.replaceChildren();
  $("oemMappingDetails").open = false;
  list.closest(".oem-trajectory").scrollTop = 0;
  $("oemTicks").replaceChildren();
  $("oemTargetInfo").replaceChildren();
  $("oemPlanTarget").textContent = "";
  $("oemStepCounter").textContent = "";
  $("oemMappingDetails").classList.toggle("hidden", !track);
  $("oemPlanPanel").hidden = !track;
  const historical = historicalGuv(track?.track_id);
  renderTrackEvidence(track);
  $("oemWellButtons").replaceChildren();
  $("oemAlignment").hidden = !track?.alignment;
  $("oemAlignment").replaceChildren();
  $("btnOemPreview").classList.toggle("hidden", Boolean(track));
  const select = $("oemTrajectorySelect");
  select.value = track ? trackOption(track) : model;
  select.title = select.selectedOptions[0]?.text || "";
  if (!track) {
    $("oemTrackSummary").textContent = "Fluent " + model + " 暂无原厂仿真轨迹。可旋转查看机身和台面，或使用模式 A 预演。";
    $("oemHudSource").textContent = "";
    for (const cell of document.querySelectorAll("#oemPlanXYZ td, #oemMappedXYZ td, #oemCompletionDelta"))
      cell.textContent = "—";
    $("oemMappingNote").textContent = "";
    $("btnOemWater").onclick = null;
    return;
  }
  const pitch = track.well_pitch_mm == null ? "孔距未知" : "孔距 " + mm(track.well_pitch_mm);
  $("oemTrackSummary").replaceChildren(
    status(track.instrument_model, track), ` · ${track.step_count} 段规划 · ${track.plan_vertex_count} 个路径点 · ${track.completed_position_count} 条完成位置`);
  const dispenses = track.waypoints.filter(r => r.action === "Dispense" && r.well);
  if (dispenses.length) {
    const range = dispenses[0].well + "–" + dispenses.at(-1).well;
    const water = track.track_id === "780_copy3" || model === "480" ? "清水" : "GUV";
    $("oemTrackSummary").append(el("div", "oem-dose",
      `${water} · ${range} · 排液指令 ${track.dispensed_ul} µL · ${pitch}`));
    $("oemWellButtons").append(el("strong", "", "吐液"));
    for (const row of dispenses) {
      const btn = el("button", "btn-ghost", row.well);
      btn.title = "定位到 " + locationName(row) + " 的仿真完成位置";
      btn.dataset.step = row.step;
      btn.addEventListener("click", () => onJump(row.step - 1, true));
      $("oemWellButtons").append(btn);
    }
  }
  let alignmentDetails = "";
  if (track.alignment) {
    const a = track.alignment, [dx, dy] = a.template_minus_nominal_xy_mm;
    $("oemAlignment").append(
      el("strong", "", `${a.sub_mm_xy ? "亚毫米级水平对齐" : "水平偏差"} · 最大 ${a.max_radial_xy_mm.toFixed(3)} mm`),
      " · " + a.well_approach_samples + " 点");
    alignmentDetails = `站位原点差 ${a.max_site_origin_delta_mm.toFixed(3)} mm · 模板偏移 ${signed(dx)} / ${signed(dy)} mm。` +
      a.limitations.join(" · ") + "。";
  }
  const paired = track.paired_plan_count;
  $("oemMappingTitle").textContent = historical ? "历史轨迹 · 耗材位置与 Copy 3 不同" :
    track.alignment ? "27/4 吸头架 → 33/5 储液槽 → 33/4 孔板" : "耗材按轨迹示意 · 孔心偏差未独立核验";
  const diff = !paired ? "没有独立完成位置可供对照。" : `${paired} 段可对照，最大首报差 ${mm(track.max_first_report_delta_mm)}。另有 ${track.step_count - paired} 段无独立回报、${track.initial_positions.length} 条位置早于对应臂首段规划。`;
  const markers = model === "780" ? "工位编号来自台面模型。" : "耗材依据轨迹示意，未核验孔心偏差。";
  $("oemMappingNote").textContent = alignmentDetails + track.run_id + " · " + track.mapping_note + markers + track.delta_definition + diff +
    (track.timing === "illustrative" ? "缺少完整时戳，使用示意时序。" :
      "虚线仅作规划参考，实心工具点按同臂回报时间插值。首段规划前的长间隔仅在最后一秒插值。") +
    "步骤定位到确认回报，未确认时取首报或推算时刻。孔号和首孔按钮均定位到吐液位置。";
  const firstWell = track.waypoints.indexOf(dispenses[0]);
  $("btnOemWater").hidden = firstWell < 0;
  $("btnOemWater").onclick = firstWell < 0 ? null : () => onJump(firstWell, true);
  const buttons = track.waypoints.map((row, index) => {
    const btn = el("button", "oem-step",
      el("span", "oem-index", String(index + 1).padStart(2, "0")),
      el("strong", "", stepName(row)),
      el("span", "oem-location", locationName(row) || row.arm),
      el("span", "oem-volume", volume(row) || "—"),
      el("time", "", clockTime(row.timestamp)));
    btn.dataset.oemStep = index;
    const unconfirmed = row.completion_confirmed === false;
    if (unconfirmed) btn.append(el("span", "oem-unconfirmed oem-warn", "推算/未确认回报"));
    btn.title = row.action + (unconfirmed ? " · 推算/未确认回报" : " · 已确认到达") +
      " · 规划 XYZ " + row.oem_xyz_mm.join(", ") + " mm";
    btn.addEventListener("click", () => onJump(index));
    const tick = el("i");
    if (unconfirmed) tick.className = "oem-estimated";
    tick.style.left = (oemStepTime(row) / track.duration_sec * 100) + "%";
    $("oemTicks").append(tick);
    return btn;
  });
  list.replaceChildren(...buttons);
  list.scrollTop = 0;
  $("oemHudSource").textContent = "Fluent " + model + (track.alignment ? " · Copy 3" : historical ? " · 历史 GUV" : " · -sim");
}

export function showOemFrame(track, frame, t) {
  const { index, target, mapped, report, interpolating } = frame;
  const list = $("oemStepList");
  const btn = list.children[index];
  const unconfirmed = target.completion_confirmed === false;
  $("oemHudClock").textContent = "+" + t.toFixed(3) + " s";
  const selected = target.channels?.length > 1 ? target.channels.map(c => c.channel).join(",") : target.channel;
  const ch = selected == null ? target.arm : target.arm + " · CH" + selected;
  if (index < 0) {
    list.querySelector("[aria-current]")?.removeAttribute("aria-current");
    $("oemStepCounter").textContent = "首段规划前";
    $("oemHudAction").textContent = ch + " · 初始位置";
    $("oemCompletionDelta").textContent = "—";
    $("oemTargetInfo").textContent = "初始位置 · 暂无对应规划";
    $("oemPlanTarget").textContent = "";
    $("tickerAction").textContent = ch + " · 首段规划前的仿真回报";
  } else if (!btn.hasAttribute("aria-current")) {
    list.querySelector("[aria-current]")?.removeAttribute("aria-current");
    btn.setAttribute("aria-current", "step");
    $("oemStepCounter").textContent = "第 " + (index + 1) + " / " + track.step_count + " 段";
    $("oemHudAction").textContent = [ch, stepName(target), locationName(target), volume(target),
      unconfirmed && "推算/未确认回报"].filter(Boolean).join(" · ");
    $("oemCompletionDelta").textContent = mm(target.completion_delta_mm);
    const dest = target.station === "waste_chute" ? "废料口" : [target.station, target.well].filter(Boolean).join(" ");
    $("oemTargetInfo").replaceChildren(
      el("strong", "", "目标  " + (dest || target.arm)),
      el("span", unconfirmed ? "oem-warn" : "", unconfirmed ? "推算/未确认回报" : target.completed_positions.length ?
        "同臂完成位置 " + target.completed_positions.length + " 条" : "无独立回报"));
    $("oemPlanTarget").textContent = "规划终点（mm）  " + target.oem_xyz_mm.map((v, i) => "XYZ"[i] + " " + v.toFixed(2)).join("   ");
    $("tickerAction").textContent = "#" + (index + 1) + "  " + target.action + " · " + ch;
    // Measure after the details below the list acquire their final height.
    if (btn.offsetTop < list.scrollTop) list.scrollTop = btn.offsetTop;
    if (btn.offsetTop + btn.offsetHeight > list.scrollTop + list.clientHeight)
      list.scrollTop = btn.offsetTop + btn.offsetHeight - list.clientHeight;
  }
  for (const b of $("oemWellButtons").querySelectorAll("button")) {
    b.setAttribute("aria-pressed", String(index >= 0 && +b.dataset.step === target.step));
  }
  const residual = $("oemWellDelta");
  residual.hidden = !track.alignment;
  residual.textContent = "";
  if (track.alignment && target.reference_xy_mm && mapped) {
    const [x, y] = target.reference_xy_mm;
    const distance = Math.hypot(mapped[0] - x, mapped[1] - y);
    const name = target.station === "33/5" ? "槽心" : "孔心";
    residual.textContent = `距台面标称${name} ΔXY ${distance.toFixed(3)} mm\n标称${name} X ${x.toFixed(2)} · Y ${y.toFixed(2)} mm`;
  } else if (track.alignment) residual.textContent = "此段不计孔心偏差";
  const kind = !report ? "回报前推算" : interpolating ? "回报间插值" :
    report.t_sec === t ? "位置回报" : "最近回报";
  $("oemPointKind").textContent = kind + " · mm";
  $("oemAxisXYZ").hidden = !(track.alignment && report?.axis_xyz_mm);
  $("oemPlanXYZ").firstElementChild.textContent = target.arm === "FCA" ? "原厂回报吸头坐标" : "原厂回报工具坐标";
  for (const [id, xyz] of [["oemAxisXYZ", report?.axis_xyz_mm], ["oemPlanXYZ", report?.oem_xyz_mm],
      ["oemMappedXYZ", mapped]]) {
    for (let i = 0; i < 3; i++) {
      $(id).cells[i + 1].textContent = Number.isFinite(xyz?.[i]) ? xyz[i].toFixed(2) : "—";
    }
  }
  const stamp = report ? clockTime(report.timestamp) + " (+" + report.t_sec.toFixed(3) + " s)" : "暂无回报";
  $("oemReturnZ").textContent = `规划 Z ${index < 0 ? "—" : mm(target.oem_xyz_mm[2])} · 当前回报 Z ${mm(report?.oem_xyz_mm[2])}\n回报时间 ${stamp}`;
  $("oemDelta").textContent = mm(report?.delta_mm);
  $("tickerSub").textContent = (track.timing === "illustrative" ? "示意时序" : "ULF +" + t.toFixed(3) + " s") +
    "  ·  " + (unconfirmed ? "推算/未确认回报" : kind) + "  ·  空格 播放 / 暂停   ← → 逐步";
}
