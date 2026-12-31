/** Read-only OEM inspector. The scene remains paused at the selected A/B frame. */
const $ = (id) => document.getElementById(id);
const categories = {
  sim_hardware_interface_missing: "仿真硬件接口缺失",
  pathfinder_evasion_inhibited: "路径避让受限",
  liquid_submerge_insufficient: "液面浸没不足",
  pipetting_accel_clamped: "移液加速度受限",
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
  const labels = { FAILED: "失败", PASSED_WITH_WARNINGS: "有警告", PASSED: "通过" };
  return el("span", statusTone[sim.status], model + " " + (labels[sim.status] || sim.status));
}

let twinOnline = false;
export function updateOemTwin(online) {
  twinOnline = online;
  if ($("oemTwinState")) $("oemTwinState").textContent = online ? "在线实时只读" : "离线 · 归档回放";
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
      info.append(status("1080", data.simulations["1080"]), " · ", status("780", data.simulations["780"]));
    }
    if (stage.id === "twin") info.id = "oemTwinState";
    return el("li", "", el("b", "", String(index + 1).padStart(2, "0")), el("strong", "", stage.label), info);
  });
  $("oemStages").replaceChildren(...stages);
  updateOemTwin(twinOnline);
}

function renderReceipt(model, sim, log) {
  const startup = sim.scope === "startup_only";
  const title = el("h3", "", `Fluent ${model} · ${startup ? "启动验证" : "工作单仿真"}`,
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
      el("strong", "oem-fail", sim.guard_verified_on_shared_store ? "共享工作台保护已拦截后续运行" : "未确认保护拦截"),
    );
  } else {
    article.append(
      el("p", "", `${sim.run_finished ? "已完成" : "未完成"} · ${log.pipetting_step_count} 个移液步 · ${log.motion_plans} 组规划 · ${log.actionable_warnings} 条可操作警告`),
      el("p", "oem-meta", `液面浸没不足 ${log.warning_categories.liquid_submerge_insufficient || 0} 条，移液加速度受限 ${log.warning_categories.pipetting_accel_clamped || 0} 条。`),
    );
  }
  const details = el("details", "oem-ulf",
    el("summary", "", `ULF 分类 · ${log.warnings} 条警告 / ${log.errors} 条错误`));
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
        : `原收据移液计数为 ${sim.receipt_pipetting_step_count}，面板采用 log_diagnostics 复核的 ${log.pipetting_step_count} 步。`),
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
    [`单机 ${single.frames_checked} 帧`, single, `TCP ${single.tcp_integer_mm} / ${single.tcp_half_frame_mm}`],
    [`整岛 ${island.frames_checked} 帧`, island, `持板 ${island.max_rga_hold_tcp_err_mm} / ${island.max_hans_hold_tcp_err_mm}`],
    [`回放 ${replay.poses_checked} 姿态`, replay, `尖端 ${replay.mesh_apex_vs_cad_target_err_mm}`],
  ]) {
    body.append(el("tr", "", el("th", "", name), el("td", check.bvh_hits ? "oem-fail" : "oem-ok", String(check.bvh_hits)), el("td", "", error)));
  }
  table.append(body);
  $("oemVerification").replaceChildren(table, el("p", "oem-meta", "TCP 按整帧 / 半帧，持板按 RGA / HANS。回放对照 CAD 靶点。"));
}

function renderTools(tools) {
  const { zeia_parser: zeia, script_search: search, log_diagnostics: logs, infopad_parser: panels } = tools;
  const snapshots = ["1080", "780"].map((model) => {
    const panel = panels[model];
    const scope = panel.capture_scope === "standalone_idle" ? "独立空闲快照" : "配置还原后、界面重启前";
    const count = panel.capture_available && panel.native_panel_located
      ? `${panel.tabs} 标签 · ${panel.selected_native_count} 条原生消息` : "未取得快照";
    return el("div", "oem-snapshot", el("strong", "", model), el("span", "", scope), el("span", "", count));
  });
  $("oemInfoPad").replaceChildren(...snapshots);
  const matches = Object.values(panels).every((p) => p.matches_client_parser);
  const list = el("dl", "oem-list");
  for (const [tool, summary] of [
    ["zeia_parser", `识别 ${zeia.recognized} / ${zeia.member_count} 项 · ${zeia.parse_errors} 解析错误`],
    ["script_search", `${search.scripts} 个脚本 · ${search.statements} 条语句 · ${search.search_results} 命中`],
    ["log_diagnostics", `复核 ${logs["1080"].records} + ${logs["780"].records} 条 ULF`],
    ["infopad_parser", `${panels["1080"].samples + panels["780"].samples} 份快照 · ${matches ? "解析结果一致" : "解析有差异"}`],
  ]) list.append(el("dt", "", el("code", "", tool)), el("dd", "", summary));
  $("oemTools").replaceChildren(list);
}

function renderOem(data) {
  const { simulations, geometry, fluent_tools: tools } = data;
  const receipts = ["780", "1080"].map((m) => renderReceipt(m, simulations[m], tools.log_diagnostics[m]));
  renderGeometry(geometry, data.verification);
  renderTools(tools);
  renderStages(data);
  $("oemSimulations").replaceChildren(...receipts);
  const c = geometry.summary_counts;
  $("liveOemStatus").replaceChildren(`OEM ${c.exact_matches}/${c.total_comparisons}`,
    status("1080", simulations["1080"]), status("780", simulations["780"]));
  $("oemContent").classList.remove("hidden");
}

export function initOemPanel(manifest, hasServer) {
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
  refreshOemValidation();
}
