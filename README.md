# fluent-bridge

纯自然语言 → FluentControl 仿真验证 → 真机执行 → 星磐读板闭环的本机控制桥。两台控制电脑各用本机命令，同一块板顺序交接；Python 3.10+ 仅标准库。

[PROMPT 命令速查](PROMPT.md) · [常驻控制器](docs/api_v2.md) · [操作约定/红线](AGENTS.md) · [项目状态](docs/PROJECT_STATE.md) · [开发计划](docs/development_plan.md) · [闭环 Skill](skills/biofoundry-fluent-synpan-loop/SKILL.md)

## 架构流

```mermaid
flowchart LR
  A[自然语言 / transfers] --> B[预览 dry-run]
  B --> C[原厂仿真 sim_verified.json]
  C --> D[真机执行 --from-sim / --mode real]
  D -->|移液搬板到 3-1| E[星磐读板 run --execute --auto-sync]
  E --> F[verify-xml 96/96]
  F -->|有效读数| A
  E -->|唯一纯解析错| G[recover-skip 退板]
  E -->|其他异常| H[L3 停下请示]
```

## 5 分钟配置

1. **离线自检**（根目录）：`python tools/test_fluent_bridge.py`、`python tools/bridge_review.py check --json`。无本机 profile 会跳过配置自检。
2. **Fluent 主机**：复制 [profiles.example.json](tools/fluent_bridge/profiles.example.json) 为 `tools/fluent_bridge/profiles.local.json`，填 `deck`、`method`、`expected_script`、`expected_script_guid` 与耗材别名 `aliases`：

```json
"aliases": {
  "蓝墨水": "15ml x 12 Channel SBS Trough[001]",
  "目标板": "96 Well Flat[001]"
}
```

另填 `smoke_tests` 清水测试句与 `default_liquid_class`（非导电吸头须填本机已核实关闭 cLLD 的液类，如 `Water Free Single_50ul_NoLLD`；缺失且未传 `--liquid-class` 时拒绝生成，不回退 `Water Free Single`）。`aliases` 键为别名、值为台面实例精确名；内置墨水槽/96 孔板等常见别名，profile 优先；多实例歧义会报错列候选。载体与台面准备见[真机接入](docs/real_machine_onboarding.md)。
3. **星磐主机**：复制 [site.example.json](tools/synpan_bridge/site.example.json) 为 `tools/synpan_bridge/site.local.json`，填工作岛、设备、`3-1`/`4-1` 位置、物料、`reference_order_no`、`frozen_craft_sha256`、`known_empty_sha256`、`documents_dir`、`wavelength_nm`。`3-1` 为交出、`4-1` 为返回；保持独占会话。
4. **启动控制器**：Fluent 主机先 `python tools/fluent_run.py --start-sim --json` 开仿真，再在同一交互桌面运行 `python tools/fluent_host.py`（`--mode auto|sim|real` 默认锁定当前界面模式；换配方/方法不重启）。

## 核心命令

| 场景 | 命令 |
|---|---|
| 自然语言 → 预览/仿真/真机 | `python tools/fluent_run.py "<中文>" --dry-run --json`；`--mode sim --json`；`--mode real --json`（`--liquid-class <名>` 覆盖 profile 的 `default_liquid_class`，仅用于生成工作单） |
| 复用已过仿真方案真机 | `python tools/fluent_run.py --from-sim <sim_run_dir> --mode real --json` |
| 现成方法/状态/控制 | `--run-method <名> --mode sim\|real`、`--status`、`--list-methods`、`--pause`/`--resume`/`--stop`/`--clear-pending`（均 `--json`） |
| 受控弹窗 | `python tools/fluent_bridge/guard.py --click-button "OK" --snapshot <snap.json>`（现场可用 `--live`） |
| 星磐闭环 | `python tools/synpan_run.py status --json`；`run --execute --auto-sync --json`；`verify-xml "$xml" --task-name "$name" --json` |
| 复盘/代码图谱 | `python tools/bridge_review.py check\|review\|timings --json`；`.\.venv\Scripts\code-review-graph.exe search/query/impact/architecture/update` |

`sim_verified.json` 由 `--mode sim` 通过后写入本次 run 目录，`--from-sim` 校验工作单摘要后复用。

## 安全底线与记录

**3 条保命底线**：① **防串台**：请求 `sim`/`real` 与 FluentControl 实际 `Instrument Mode: Simulated/Real` 严格一致；② **防撞机毁耗材**：挂头/硬件故障不自动重初始化或盲跳步，不自动清空吸头计数，不移动未知坐标、不删改原厂配置/固件，正文不可读/乱码禁点；③ **防重复下单与冲突**：同板同时仅一个控制方并守互斥锁，超时/断线先查状态与账本，不盲重发 `RunMethod` 或星磐下单。命中 L3 即停并三行请示，详见 [AGENTS.md](AGENTS.md)。

现场数据与证据留本机 `out/`；`*.local.json` 与 `out/` 不提交。[MIT 许可](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md)。
