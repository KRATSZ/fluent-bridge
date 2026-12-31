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
export function updateOemTwin(online) {
  twinOnline = online;
  if ($("oemTwinState")) $("oemTwinState").textContent = online ? "在线实时只读" : "离线 · 归档回放";
}

function simulationStatus(data, model) {
  const track = data.oem_sim_trajectories?.find(t => t.instrument_model === model);
  return status(model, track || data.simulations[model]);
}

function renderStages(data) {
  const { island } = data.verification;
  const stages = data.stages.map((stage, index) => {
    const info = el("span");
    if (stage.id === "previz") info.textContent = "离线预演";
    if (stage.id === "handoff") {
      info.textContent = stage.status === "collision_free"
        ? `${island.frames_checked} 帧 · 0 BVH 碰撞` : "交接待复核";
    }
    if (stage.id === "oem") {
      info.append(simulationStatus(data, "1080"), " · ", simulationStatus(data, "780"));
    }
    if (stage.id === "twin") info.id = "oemTwinState";
    return el("li", "", el("b", "", String(index + 1).padStart(2, "0")), el("strong", "", stage.label), info);
  });
  $("oemStages").replaceChildren(...stages);
  updateOemTwin(twinOnline);
}

function renderReceipt(model, sim, log, prior) {
  const startup = sim.scope === "startup_only";
  const title = el("h3", "", `Fluent ${model} · ${startup ? "历史启动记录" : "工作单仿真"}`,
    el("code", statusTone[sim.status], sim.status));
  const article = el("article", "oem-receipt", title);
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
      el("p", "oem-meta", sim.run_id),
      el("details", "oem-ulf",
        el("summary", "oem-warn", `静态包围盒重叠 ${deck.static_box_overlaps.length} 对 · X 越界 ${deck.x_violations} 项`),
        ...deck.static_box_overlaps.map(o => el("p", "", pairs[o.pair] + " · " + (100 * o.fraction).toFixed(2) + "%")),
        el("p", "oem-meta", `静态检查覆盖 ${deck.checked} 项的 X 范围。包围盒重叠需复核，三组 BVH 检查另有采样范围。`)),
      el("details", "oem-ulf",
        el("summary", "", "共享工作台保护与切换日志"),
        el("p", "", sim.isolated && sim.allow_shared_workspace_switch ? "本次明确授权后在隔离副本中切换。默认禁止切换共享工作台。" : "未确认授权隔离切换。"),
        el("p", "", restored ? "工作台、方法、系统配置和工作单复核一致。" : "还原待复核。",
          sim.database_unchanged ? "数据库摘要一致。" : "数据库整体摘要有变化。"),
        el("p", "oem-meta", `工作单采集时段之外另有错误。切换启动 ${outside.switch_and_startup} 条，副本回切 ${outside.reverse_switch_on_copy} 条，1080 恢复启动 ${outside.restored_1080_startup} 条。`),
        ...(prior ? [renderReceipt("780", prior.simulation, prior.log_diagnostics)] : [])),
    );
  } else {
    article.append(
      el("p", "", `${sim.run_finished ? "已完成" : "未完成"} · ${log.pipetting_step_count} 个移液步 · ${log.motion_plans} 组规划 · ${log.actionable_warnings} 条可操作警告`),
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
    el("p", "oem-meta", `ULF 原收据 ${log.receipt_records} 条，复核 ${log.records} 条。`,
      startup ? `启动弹窗共 ${sim.workspace_review.failed_dialog_lines} 行，涉及 ${sim.workspace_review.unique_names_in_dialog} 个名称。`
        : `移液日志条目 · 收据 ${sim.receipt_pipetting_step_count}，复核 ${log.pipetting_step_count}。`),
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
  const { standalone: single, island, replay } = verification;
  const table = el("table", "oem-table oem-checks");
  table.append(el("thead", "", el("tr", "", el("th", "", "离线核验"), el("th", "", "BVH 碰撞"), el("th", "", "最大误差 · mm"))));
  const body = el("tbody");
  for (const [name, check, error] of [
    [`单机 GLB ${single.frames_checked} 帧`, single, `TCP ${single.tcp_integer_mm} / ${single.tcp_half_frame_mm}`],
    [`整岛 ${island.frames_checked} 帧`, island, `持板 ${island.max_rga_hold_tcp_err_mm} / ${island.max_hans_hold_tcp_err_mm}`],
    [`回放 ${replay.poses_checked} 姿态`, replay, `尖端 ${replay.mesh_apex_vs_cad_target_err_mm}`],
  ]) {
    body.append(el("tr", "", el("th", "", name), el("td", check.bvh_hits ? "oem-fail" : "oem-ok", String(check.bvh_hits)), el("td", "", error)));
  }
  table.append(body);
  $("oemVerification").replaceChildren(table, el("p", "oem-meta", "TCP 按整帧 / 半帧，持板按 RGA / HANS。回放对照 CAD 靶点。"));
  if (single.mesh_frames_checked) $("oemVerification").append(el("p", "oem-meta",
    `单机原网格 · 三臂 ${single.mesh_frames_checked} 帧 / ${single.mesh_bvh_hits} 碰撞，驱动路径 ${single.drive_frames_checked} 帧 / ${single.drive_bvh_hits} 碰撞。以上为离线采样结果。`));
  if (!single.glb_matches_report) {
    $("oemVerification").prepend(el("p", "oem-warn", "单机核验对应历史模型。构建时未匹配到该版 GLB，当前模型待复核。"));
  }
}

function renderTools(tools) {
  const { zeia_parser: zeia, script_search: search, log_diagnostics: logs, infopad_parser: panels } = tools;
  const snapshots = ["780", "1080"].map((model) => {
    const panel = panels[model];
    const scope = { method_post_run: "方法运行后", standalone_idle: "独立空闲",
      startup_only_after_file_restoration_before_ui_restart: "配置还原后、界面重启前" }[panel.capture_scope];
    const count = panel.capture_available && panel.native_panel_located
      ? `${panel.samples} 次采集 · ${panel.tabs} 标签 · ${panel.selected_native_count} 条原生消息` : "未取得快照";
    return el("div", "oem-snapshot", el("strong", "", model), el("span", "", scope), el("span", "", count));
  });
  $("oemInfoPad").replaceChildren(...snapshots);
  const matches = Object.values(panels).every((p) => p.matches_client_parser);
  const list = el("dl", "oem-list");
  for (const [tool, summary] of [
    ["zeia_parser", `识别 ${zeia.recognized} / ${zeia.member_count} 项 · ${zeia.parse_errors} 解析错误`],
    ["script_search", `${search.scripts} 个脚本 · ${search.statements} 条语句 · ${search.search_results} 命中`],
    ["log_diagnostics", `780 / 1080 · ${logs["780"].records} / ${logs["1080"].records} 条 ULF`],
    ["infopad_parser", `${panels["1080"].samples + panels["780"].samples} 份快照 · ${matches ? "解析结果一致" : "解析有差异"}`],
  ]) list.append(el("dt", "", el("code", "", tool)), el("dd", "", summary));
  $("oemTools").replaceChildren(list);
}

function renderOem(data) {
  const { simulations, geometry, fluent_tools: tools } = data;
  const receipts = ["780", "1080"].map((m) => renderReceipt(m, simulations[m], tools.log_diagnostics[m], data.prior_780_startup));
  renderGeometry(geometry, data.verification);
  renderTools(tools);
  renderStages(data);
  $("oemSimulations").replaceChildren(...receipts);
  const c = geometry.summary_counts;
  $("liveOemStatus").replaceChildren(`OEM ${c.exact_matches}/${c.total_comparisons}`,
    simulationStatus(data, "1080"), simulationStatus(data, "780"));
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
            t.waypoints?.length && t.duration_sec > 0 && ["780", "1080"].includes(t.instrument_model));
          const options = tracks.map(track => {
            const option = el("option", "", track.label + (track.well_count ? ` · 清水 ${track.well_count} 孔` : track.instrument_model === "780" ? " · 原坐标" : " · 映射至 780"));
            option.value = track.instrument_model;
            return option;
          });
          if (!tracks.some(t => t.instrument_model === "780")) {
            const unavailable = el("option", "", "Fluent 780 -sim · 暂无轨迹");
            unavailable.value = "780";
            unavailable.disabled = true;
            options.push(unavailable);
          }
          $("oemTrajectorySelect").replaceChildren(...options);
          $("oemTrajectorySelect").disabled = !tracks.length;
          onTracks(tracks);
          const sample = response.headers.get("X-OEM-Source") === "sample" ||
            manifest?.rebuild_source === "bundled_deidentified_sample";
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
const locationName = row => [stationNames[row.station] || row.station, row.well].filter(Boolean).join(" ");
const clockTime = stamp => stamp ? stamp.slice(11, 23) : "无时戳";

// Each arm has its own clock. A parallel move never consumes another arm's
// completion, and seeking backwards never reuses a future pose.
function sampleArm(row, t, previous) {
  const frames = [...row.path, ...row.completed_positions];
  if (previous && frames[0].t_sec > row.start_sec)
    frames.unshift({ ...(previous.completed_positions.at(-1) || previous), t_sec: row.start_sec });
  let i = 0;
  while (i + 1 < frames.length && frames[i + 1].t_sec <= t) i++;
  const a = frames[i], b = frames[i + 1] || a;
  const f = b.t_sec > a.t_sec ? Math.max(0, Math.min(1, (t - a.t_sec) / (b.t_sec - a.t_sec))) : 0;
  const k = f * f * (3 - 2 * f);
  const mix = key => a[key].map((x, axis) => x + k * (b[key][axis] - x));
  const onTarget = Math.abs(t - row.t_sec) < 1e-6;
  const raw = onTarget ? row.oem_xyz_mm : mix("oem_xyz_mm");
  const mapped = onTarget ? row.mapped_xyz_mm : mix("mapped_xyz_mm");
  const delta = Math.hypot(...mapped.map((x, axis) => x - raw[axis]));
  const reporting = !onTarget && t > row.t_sec && row.completed_positions.length > 0;
  const interpolating = f > 0 && b.oem_xyz_mm.some((x, j) => x !== a.oem_xyz_mm[j]);
  return { raw, mapped, delta, reporting, interpolating, onTarget };
}

export function sampleOemFrame(track, t) {
  const steps = track.waypoints;
  const positions = {}, latest = {}, previous = {};
  let first, index = -1, exact = -1;
  for (const p of track.initial_positions || []) {
    if (p.t_sec > t) break;
    positions[p.arm] = { xyz: p.mapped_xyz_mm, channel: null };
    first = p;
  }
  for (const [i, row] of steps.entries()) {
    if (row.start_sec > t) break;
    previous[row.arm] = latest[row.arm];
    latest[row.arm] = row;
    index = i;
    if (Math.abs(row.t_sec - t) < 1e-6) exact = i;
  }
  if (index < 0 && first) {
    return { index, positions, target: first, raw: first.oem_xyz_mm, mapped: first.mapped_xyz_mm,
      delta: first.delta_mm, reporting: true, interpolating: false, onTarget: false };
  }
  // A step jump always selects its own arm. During concurrent water
  // operations keep the liquid command in focus while all arms advance.
  if (exact >= 0) index = exact;
  else if (["Aspirate", "Dispense"].includes(latest.FCA?.action) && steps[index].action === "Move")
    index = latest.FCA.step - 1;
  const target = steps[index];
  let focus;
  for (const row of Object.values(latest)) {
    const frame = sampleArm(row, t, previous[row.arm]);
    positions[row.arm] = { xyz: frame.mapped, channel: row.channel };
    if (row === target) focus = frame;
  }
  return { index, target, positions, ...focus };
}

export function renderOemTrack(track, onJump) {
  const list = $("oemStepList");
  list.replaceChildren();
  $("oemTicks").replaceChildren();
  $("oemTargetInfo").replaceChildren();
  $("oemPlanTarget").textContent = "";
  $("oemStepCounter").textContent = "";
  $("oemMappingDetails").classList.toggle("hidden", !track);
  if (!track) {
    $("oemTrackSummary").textContent = "暂无可回放的仿真规划，诊断记录仍可查阅。";
    return;
  }
  const native = track.instrument_model === "780";
  $("oemTrajectorySelect").value = track.instrument_model;
  const pitch = track.well_pitch_mm == null ? "孔距未知" : "孔距 " + mm(track.well_pitch_mm);
  $("oemTrackSummary").replaceChildren(
    status(track.instrument_model, track), ` · ${track.step_count} 段规划 · ${track.plan_vertex_count} 个路径点 · ${track.completed_position_count} 条完成位置`);
  if (track.well_count) $("oemTrackSummary").append(el("div", "oem-dose",
    `A1–H1 · 吸液 / 排液各 ${track.dispensed_ul} µL · ${pitch}`));
  const paired = track.paired_plan_count;
  $("oemMappingTitle").textContent = native ? "原坐标投影 · 耗材未与台面模型对齐" : "1080 → 780 台面换算 · 非真机误差";
  const diff = paired == null ? "" : `${paired} 段可对照，最大首报差 ${mm(track.max_first_report_delta_mm)}。另有 ${track.step_count - paired} 段无独立回报、${track.initial_positions.length} 条位置早于对应臂首段规划。`;
  const markers = native ? "深蓝点标示排液规划终点，工位编号来自台面模型。" : "";
  $("oemMappingNote").textContent = track.mapping_note + markers + track.delta_definition + diff +
    (track.timing === "illustrative" ? "缺少完整时戳，使用示意时序。" :
      "步骤时刻为规划生成时间。中间点按路径长度分时，点间运动为插值。无回报的终点仅示意时间。") +
    "点击步骤定位到规划终点。FCA 使用 Z0，未注明通道时仅展示第一通道。";
  const firstLiquid = track.waypoints.findIndex(r => r.action === "Aspirate");
  $("btnOemWater").hidden = firstLiquid < 0;
  $("btnOemWater").onclick = () => onJump(firstLiquid);
  const buttons = track.waypoints.map((row, index) => {
    const btn = el("button", "oem-step",
      el("span", "oem-index", String(index + 1).padStart(2, "0")),
      el("strong", "", stepName(row)),
      el("span", "oem-location", locationName(row) || row.arm),
      el("span", "oem-volume", volume(row) || "—"),
      el("time", "", clockTime(row.timestamp)));
    btn.dataset.oemStep = index;
    btn.title = row.action + " · 定位至规划终点 " + row.oem_xyz_mm.join(", ") + " mm";
    btn.addEventListener("click", () => onJump(index));
    const tick = el("i");
    tick.style.left = (row.t_sec / track.duration_sec * 100) + "%";
    $("oemTicks").append(tick);
    return btn;
  });
  list.replaceChildren(...buttons);
  list.scrollTop = 0;
  $("oemHudSource").textContent = track.label;
}

export function showOemFrame(track, frame, t) {
  const { index, target, raw, mapped, delta, reporting, interpolating, onTarget } = frame;
  const list = $("oemStepList");
  const btn = list.children[index];
  const selected = target.channels?.length > 1 ? target.channels.map(c => c.channel).join(",") : target.channel;
  const ch = selected == null ? target.arm : target.arm + " · CH" + selected;
  if (index < 0) {
    list.querySelector("[aria-current]")?.removeAttribute("aria-current");
    $("oemStepCounter").textContent = "首段规划前";
    $("oemHudAction").textContent = ch + " · 初始位置";
    $("oemHudClock").textContent = clockTime(target.timestamp);
    $("oemCompletionDelta").textContent = "—";
    $("oemTargetInfo").textContent = "初始位置 · 暂无对应规划";
    $("oemPlanTarget").textContent = "";
    $("tickerAction").textContent = ch + " · 首段规划前的仿真回报";
  } else if (!btn.hasAttribute("aria-current")) {
    list.querySelector("[aria-current]")?.removeAttribute("aria-current");
    btn.setAttribute("aria-current", "step");
    if (btn.offsetTop < list.scrollTop) list.scrollTop = btn.offsetTop;
    if (btn.offsetTop + btn.offsetHeight > list.scrollTop + list.clientHeight)
      list.scrollTop = btn.offsetTop + btn.offsetHeight - list.clientHeight;
    $("oemStepCounter").textContent = "第 " + (index + 1) + " / " + track.step_count + " 段";
    $("oemHudAction").textContent = [ch, stepName(target), locationName(target), volume(target)].filter(Boolean).join(" · ");
    $("oemHudClock").textContent = clockTime(target.timestamp);
    $("oemCompletionDelta").textContent = mm(target.completion_delta_mm);
    const dest = target.station === "waste_chute" ? "废料口" : [target.station, target.well].filter(Boolean).join(" ");
    $("oemTargetInfo").replaceChildren(
      el("strong", "", "目标  " + (dest || target.arm)),
      el("span", "", target.mapping === "direct_780" ?
        (target.completed_positions.length ? "同臂完成位置 " + target.completed_positions.length + " 条" : "无独立回报") :
        target.is_alignment_anchor ? "XY 对齐基准" :
        "工位 XY 差  " + mm(target.station_delta_xy_mm)));
    $("oemPlanTarget").textContent = "规划终点（mm）  " + target.oem_xyz_mm.map((v, i) => "XYZ"[i] + " " + v.toFixed(2)).join("   ");
    $("tickerAction").textContent = "#" + (index + 1) + "  " + target.action + " · " + ch;
  }
  const kind = onTarget ? (target.arrival_recorded ? "规划终点" : "示意终点") : interpolating ? "插值" : reporting ? "位置回报" : "规划点";
  $("oemPointKind").textContent = kind + " · mm";
  $("oemPlanXYZ").firstElementChild.textContent = interpolating ? "插值坐标" : reporting ? "仿真回报" : "原厂规划";
  for (const [id, xyz] of [["oemPlanXYZ", raw], ["oemMappedXYZ", mapped]]) {
    const cells = $(id).cells;
    xyz.forEach((v, i) => { cells[i + 1].textContent = v.toFixed(2); });
  }
  $("oemDelta").textContent = mm(delta);
  $("tickerSub").textContent = (track.timing === "illustrative" ? "示意时序" : "ULF +" + t.toFixed(3) + " s") +
    "  ·  " + (interpolating ? "点间插值" : kind) + "  ·  空格 播放 / 暂停   ← → 逐步";
}
