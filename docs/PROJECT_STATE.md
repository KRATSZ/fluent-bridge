# 当前项目状态

更新于 2026-12-30 · 分支 `feat/full-autonomy-nl-real` · Phase 1.6。

**核心改造已完成**
- 双模式防串台 V2 万能常驻宿主（`fluent_host.py --mode auto|sim|real`），换配方/方法不重启。
- 纯自然语言中文别名 → 仿真凭证 `sim_verified.json` → 真机执行（`--from-sim` 复用）；默认关闭 cLLD 液类，缺失/非法拒绝回退 `Water Free Single`。
- `--switch-mode sim/real` 免重启热切；`--auto-touchtools-ok` 自动安全过唯一 TouchTools `Ok`（严守红线）；`camera_snap.py --zoom --json` 双摄抓帧；项目瘦身与 Code Graph。

**真机实测成果**
已完成一次跨主机真机全闭环验证：Fluent 零移液搬 96 孔板到 `3-1` → 星磐同步并送酶标仪测出 96/96 有效读数 → 退回 `4-1` → Fluent 真机回板到甲板原位；双摄全程验明实物，回板方法已在 FluentControl 启用 TouchTools。

**已知待办与下一窗口切入点**
1. GitHub 推送权限：当前账号对上游 `origin` 无写权限，需指定目标 remote 或取得权限后推送。
2. 新窗口可直接用纯自然语言开展清水/墨水实验（先仿真再真机）。

按需查阅 [技术决策](DECISIONS.md) · [阶段交接](phases/phase-1.6/handoff.md) · [api_v2](api_v2.md)
