# Fluent API V2 常驻控制器

Fluent 主机的通用常驻控制器：同一交互桌面常开 FluentControl，`fluent_host.py` 复用一条本机 V2 连接，换配方/方法不重启。不改仪器状态；只绑本机回环，不远程暴露。接入见 [真机接入](real_machine_onboarding.md)。

## 启动与接入

1. 保持 FluentControl 常开且无其他控制方；备好 profile。
2. 一键开仿真：`python tools/fluent_run.py --start-sim --json`（调 `ensure_sim.ps1`，等待主窗 EditMode）。
3. 启动常驻：`python tools/fluent_host.py`，可选 `--mode auto|sim|real`（默认 `auto` 锁定界面模式）、`--no-auto-tips`；旧 `--preview <dir>` 仍可锁定单份预览。会话/密钥在 `out/fluent_bridge/session.local.json`。
4. profile 核对 `expected_script`/`expected_script_guid`、台面与载体；`aliases` 映射耗材别名到台面实例精确名；改配置后重新预览。

## 双模式防串台

- 每次动作（check/prepare/run/close/complete）只读唯一主窗 `InstrumentStatusLbl`，严格解析 `Simulated`/`Real`；标签混合、含糊或 PID 变化即拒绝。
- 请求 `--mode sim|real` 必须与界面实际模式一致；`auto` 首次锁定后不允许漂移，不自动切换模式。
- 共用审计/证据结构，`mode`/`mode_expected` 与 UI 标签一致才过 guard/归档复核。

## 动态方法与 GWL

- 自然语言或 `--transfers <json> [--multi-dispense]`：`--dry-run` 预览；`--mode sim` 执行并写 `sim_verified.json`；`--from-sim <sim_dir> --mode real` 校验工作单 sha256 后复用；`--mode real` 可直接执行新方案。
- 液类：优先级 `--liquid-class` > profile `default_liquid_class`（GWL 第 8 列）；非导电吸头须指定本机核实关闭 cLLD 的液类（如 `Water Free Single_50ul_NoLLD`）。两者皆缺或 transfers 行未写 `liquid_class` 时拒绝生成，绝不回退 `Water Free Single`；`--from-sim`/`--run-method` 不接受 `--liquid-class`（改液类须重新仿真）。
- `--switch-mode sim|real`：免重启热切锁定的 `Instrument Mode`。优先经 `resident.submit_action("switch_mode", timeout=..., extra={"mode": ...})`；常驻宿主未运行（端点缺失/连接失败）时回退 `tools/fluent_bridge/switch_mode.ps1 -TargetMode <mode>`。输出统一 `feedback`（`action="switch_mode"`、`mode`、`ok`、`stage`、`elapsed_ms`、`summary`、`warnings`、`next_hint`）；切换后仍须以 `--status` 核对界面模式防串台。
- `--auto-touchtools-ok`（默认关）：非 dry-run 的 text/from-sim/transfers/run-method 提交期间，后台轻线程只读轮询 `guard.capture_snapshot()`；仅当唯一 `TouchTools` 窗口正文含 `tips` 且 `guard.evaluate_click_policy(snap, "Ok", dialog_title="TouchTools", expect_text="tips")` 返回 `ALLOW` 时，用 `click_dialog.ps1` 点击唯一 `Ok` 一次，并记录 `auto_touchtools_click`。命中 Reset/红线、正文不可读/乱码、按钮不唯一或任何异常绝不点击，只记 `warnings`；提交返回后立即以 `threading.Event` 停止后台线程。
- 现成方法：`--run-method <method_name> --mode sim|real`（搬板/回板/清洗等无 GWL 方法）；`--list-methods --json`。
- 查询与控制：`--status --json`、`--pause`、`--resume`、`--stop`、`--clear-pending`（均可 `--json`）。JSON 顶层含 `feedback`：`action/mode/ok/stage/elapsed_ms/summary/warnings/next_hint`。
- 台面核验：`python tools/camera_snap.py --zoom --json`（配置 `tools/camera.local.json`，模板 `camera.example.json`，支持 `--local`/`--ssh-host`/`--ffmpeg`/`--out-dir`/`--cameras`）。仅拍单帧（`-frames:v 1 -q:v 2`，无后台常驻），远端经 ssh + scp 拉回，`cam1` 按 `crops` 裁 `deck`/`hotels` 放大图；返回 `{"ok","captured_at","mode","files","zoom_files","elapsed_ms","error"}`，100% 脱敏。

## 执行与验收

- 每轮保留 `request.json`、`inputs.json`、`nlrun_normalized.gwl`、`evidence.json`、`result.json`；成功仿真另有 `sim_verified.json`。快照与审计覆盖本轮；`SystemSW` 退出、PID 变化或出现 `Error` 判 `FAILED`。
- 弹窗仅允许正文完整、标题/按钮唯一且启用：组件启动 `OK`、TouchTools 核实余量后 `Ok`、`VX_APPFR_011_003` 选 `Yes` 保留吸头计数（精确匹配才自动应答，`--no-auto-tips` 关）。拦截 `Reset all`/`Reset`/`fresh DiTis`/`VX_APPFR_011_003` 选 `No`、挂头 `VX_APPFR_010_006`/`FCA_DEVAX_001_075`、未知坐标、改配置/固件、正文不可读/乱码；命中 L3 停止并三行请示。
- `guard.py` 只判定：`--print-status-ps` 输出只读快照脚本；`--click-button "OK" --snapshot <snap.json>`（或 `--live`）自动过红线检查，被拦截时非零退出且不点击；`--before ... --after ... --sim-evidence <evidence.json>`（或 `--xml-report`）做动作后验收。
- 超时/断线先查 `--status`、`worker.log` 与本轮证据/账本，不重发 `RunMethod`；确认任务已结束且宿主空闲后才 `--clear-pending`。

## 离线复核

```powershell
python tools/bridge_review.py check --json
python tools/bridge_review.py review "$runDir" --json
python tools/bridge_review.py timings "$runDir1" "$runDir2" --json
```

check 汇总测试/跳过项；review 只读归档复核输入、方法、模式、状态与审计；timings 汇总同预览/同连接 P50/P95，失败/缺证单列。归档复核不能替代现场验收；证据留 `out/`，`*.local.json` 不提交。
