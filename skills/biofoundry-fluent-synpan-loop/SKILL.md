---
name: biofoundry-fluent-synpan-loop
description: 纯自然语言→Fluent 仿真→真机+星磐读板闭环；用于预览、执行、读板与 XML 校验，仅守 3 条保命底线。
---

# Fluent 与星磐闭环

根目录执行；两机各用本机授权会话。配置 [README](../../README.md) · 命令 [PROMPT](../../PROMPT.md) · 规则 [AGENTS](../../AGENTS.md) · 控制器 [api_v2](../../docs/api_v2.md)。

## 有序放权
已放权：纯自然语言 → 仿真 → 真机，仅守 3 条保命底线（见 [AGENTS.md](../../AGENTS.md)）。命中 L3 即停，三行：状态/推荐与备选/最坏后果。

## 闭环步骤
1. **准备**：`python tools/fluent_run.py --start-sim --json`；同桌面启动 `python tools/fluent_host.py`；`--status`/`--list-methods` 查现状。
2. **预览→仿真**：`python tools/fluent_run.py "<中文>" --dry-run --json` 核工作单；`--mode sim --json` 执行并生成 `sim_verified.json`；核对回 EditMode、审计含 `LoadWorklist` 与 `Run finished successfully.`、无 Error/Fatal。
3. **真机**：优先 `python tools/fluent_run.py --from-sim <sim_dir> --mode real --json` 复用仿真方案；或 `--mode real` 直接自然语言；搬板/回板/清洗用 `--run-method <方法> --mode real --json`；控制 `--pause/--resume/--stop`。
4. **星磐读板**：实物在 `3-1`、`4-1` 空、机械臂退出且独占会话；`python tools/synpan_run.py status --json` → `run --execute --auto-sync --json`（预演去掉 `--execute`）。
5. **验收回板**：核 `cycle-ledger.json`/`report.json`、任务 8、设备 free、零运行/预留、板回 `4-1`，交还 Fluent 回板；`python tools/synpan_run.py verify-xml "$xml" --task-name "$name" --json` 过 96/96 才反算下一轮。
6. **异常**：仅唯一读板步骤 `stepInfo` 为纯解析错（`FormatException`/`输入字符串的格式不正确`/`OVER`）时用 `python tools/synpan_run.py recover-skip --task-id "$task" --auto-known-parse-error --execute --json` 退板并报 `measurement_verified=false`；其余或红线命中即停。超时/断线查账本，不重发或跳步。

## 弹窗与证据
弹窗须正文完整、按钮唯一且 guard 允许：`OK`/`Ok`/`VX_APPFR_011_003` 选 `Yes` 保留计数；正文不可读禁点。受控点击 `guard.py --click-button "OK" --snapshot <snap.json>`，动作后复核（见 [PROMPT](../../PROMPT.md#弹窗与动作后检查)）。证据留 `out/`；缺本轮证据只报“已修改未验证”；复盘 `python tools/bridge_review.py check|review|timings --json`。
