# Phase 1.6 现状交接卡片 · 2026-12-30

分支 `feat/full-autonomy-nl-real` · 根目录工作。**核心改造已完成**：双模式防串台 V2 万能宿主、自然语言中文别名→仿真凭证→真机、关闭 cLLD 默认液类（拒绝回退 `Water Free Single`）、免重启 `--switch-mode sim/real`、`--auto-touchtools-ok` 自动安全过 TouchTools `Ok`、双摄 `camera_snap.py --zoom --json`、项目瘦身与 Code Graph。

**真机实测**：已完成一次跨主机真机全闭环验证——Fluent 零移液搬 96 孔板到 `3-1` → 星磐同步并送酶标仪测出 96/96 有效读数 → 退回 `4-1` → Fluent 真机回板到甲板原位，双摄全程验明实物；回板方法已在 FluentControl 启用 TouchTools。

**已知待办 / 下一窗口切入点**
1. GitHub 推送权限：当前账号对上游 `origin` 无写权限，需指定目标 remote 或权限后推送。
2. 新窗口可直接用纯自然语言开展清水/墨水实验：先 `--dry-run`，再 `--mode sim` 产出凭证，最后 `--from-sim <sim> --mode real` 上真机。

入口：[项目状态](../../PROJECT_STATE.md) · [api_v2](../../api_v2.md) · [AGENTS](../../../AGENTS.md) · [任务清单](tasks.md) · [验收记录](acceptance.md)。规则与红线以 [AGENTS](../../../AGENTS.md) 为准；历史记录不作现状或授权。
