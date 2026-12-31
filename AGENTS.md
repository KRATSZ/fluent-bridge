# Fluent + 星磐操作约定

**已放权：纯自然语言 → 仿真验证 → 真机执行，仅守 3 条保命底线。** 根目录；`*.local.json`、`out/` 不提交。

## 3 条保命底线（L3）
停即三行：状态/推荐与备选/最坏后果。
1. **防串台**：请求模式 `sim`/`real` 必须与 FluentControl 实际 `Instrument Mode: Simulated/Real` 一致。
2. **防撞机毁耗材**：挂头/硬件故障（`VX_APPFR_010_006`、`FCA_DEVAX_001_075`）不自动重初始化或盲跳步；不清空吸头计数（拦截 `Reset all`/`Reset`/`fresh DiTis`/`VX_APPFR_011_003` 选 `No`）；不移动未知坐标、不删改原厂配置/固件；正文不可读/乱码禁点。
3. **防重复下单与冲突**：同板同时仅一个控制方并守互斥锁；超时/断线先查状态与账本，不盲重发 `RunMethod` 或星磐下单。

## 路由与工具
| 意图 | 入口 | 详情 |
|---|---|---|
| Fluent | `python tools/fluent_run.py "<中文>" --dry-run --json`；`--mode sim/real`；`--from-sim <sim> --mode real`；`--switch-mode sim/real`（免重启热切）；`--auto-touchtools-ok`（安全过 TouchTools Ok） | [PROMPT](PROMPT.md) · [api_v2](docs/api_v2.md) |
| 看台面/交接位 | `python tools/camera_snap.py --zoom --json`（双摄只读单帧；配置 `tools/camera.local.json`） | |
| 星磐 | `python tools/synpan_run.py status --json`；`run --execute --auto-sync --json` | [SKILL](skills/biofoundry-fluent-synpan-loop/SKILL.md) |
| 代码 | `.\.venv\Scripts\code-review-graph.exe search/query/impact/architecture/update` | |
| 开发/交接 | [PROJECT_STATE](docs/PROJECT_STATE.md) → 阶段 `tasks.md`/`handoff.md`；[DECISIONS](docs/DECISIONS.md) | [README](README.md) · [总计划](docs/development_plan.md) |

**反馈≤4行**：动作与模式 / 结果与耗时 / 关键证据或告警 / 下一步。

## 开发会话
- **继续开发**：查 `git status/log/diff`；用户指定优先，否则做交接首项并验收更新。
- **交接当前工作**：停在边界，写 `tasks.md`/`acceptance.md`/`handoff.md` 并同步 `PROJECT_STATE.md`；不提交/推送/改设备。
- **记录边界**：长输出留 `out/`；旧记录非现状或授权；口令仅授权离线；阶段切换核 `acceptance.md` 后写 `summary.md`。
