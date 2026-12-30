# 当前项目状态

更新于 2026-12-30 · Phase 1.5 · `codex/fluent-v2-validation` · HEAD `a78b94b`，工作区有未提交改动。

**最新状态：放权升级与项目瘦身已落地工作区（未提交）。**

- **放权架构**：纯自然语言 → 预览 → 原厂仿真（`sim_verified.json`）→ 真机执行（`--from-sim` 复用已过仿真方案）；仅保留 3 条保命底线（防串台 / 防撞机毁耗材 / 防重复下单与冲突，L3 命中即停）。真机入口按 `--mode real` / `--from-sim` 开放。
- **工具**：双模式通用 V2 常驻控制器（`fluent_host.py --mode auto|sim|real`，同桌面常驻、换配方/方法不重启）；支持 `--run-method`、`--status`/`--list-methods`、`--pause`/`--resume`/`--stop`/`--clear-pending`、`--transfers` 多通道、`--start-sim` 一键仿真、`guard.py --click-button` 受控点击。
- **文档**：`AGENTS.md`、`PROMPT.md`、`README.md`、`docs/api_v2.md`、`SKILL.md` 已瘦身去重并按意图路由；过时临时评估单已删除；内部相对链接已核对，历史阶段记录保留但不默认加载。
- **验证待办**：离线回归与独立复验（`python -X utf8 tools/bridge_review.py check --json`）及真机/现场验收尚未记录。此前 V15-06 下发 P95 未达 2 s、V15-05C 现场适配未通过等历史结论见 [V15 验收记录](phases/phase-1.5/acceptance.md#v15-06-性能与放行) 与 [当前交接](phases/phase-1.5/handoff.md)，不得以本次改造替代现场放行。

**下一阶段** 仍规划为 [Phase 1.6 真机接入与墨水闭环](phases/phase-1.6/plan.md)（[任务清单](phases/phase-1.6/tasks.md)）。阶段切换与交接按 [AGENTS.md](../AGENTS.md#开发会话) 执行。

按需查阅 [阶段范围](phases/phase-1.5/plan.md) · [技术决策](DECISIONS.md) · [后续路线](development_plan.md)
