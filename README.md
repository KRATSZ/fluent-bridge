# fluent-bridge

**一个 Agent 可以在两台控制电脑上完成移液、交接、读板和核验。** 两边分别在本机执行命令，同一块板按顺序交接。Python 3.10+，仅标准库，无需 pip。

| 在哪台电脑运行 | 入口 | 负责什么 |
|---|---|---|
| FluentControl 主机 | [fluent_run.py](tools/fluent_run.py) · [guard.py](tools/fluent_bridge/guard.py) · [gwl_fast.py](tools/fluent_bridge/gwl_fast.py) | 中文指令生成 GWL，API V2 准备方法，UI 自动化运行并回读审计。独立弹窗门禁和多通道工作单预览 |
| 星磐总控主机 | [synpan_run.py](tools/synpan_run.py) | 本机回环选岛、物料登记、冻结工艺下单、卡板恢复、原始 XML 校验 |
| AI 操作员 | [AGENTS.md](AGENTS.md) · [PROMPT.md](PROMPT.md) · [Skill](skills/biofoundry-fluent-synpan-loop/SKILL.md) | 分级、交接、核对证据。[故障排查](skills/biofoundry-fluent-synpan-loop/references/PITFALLS_AND_RECOVERY.md) · [提速指南](skills/biofoundry-fluent-synpan-loop/references/SPEEDUP_GUIDE.md) |

```mermaid
flowchart LR
  A[同一份计划] --> B[Fluent 预演和原厂仿真]
  B --> C[现场确认后真机移液]
  C --> D[现场确认板在 3-1]
  D --> E[星磐单任务与读板]
  E --> F[任务 8 / 设备空闲 / 板回 4-1]
  F --> G[本次 XML 与 96 孔 CSV]
  E -->|卡板| H[查日志并请求人工确认]
  H --> I[按批准的步骤恢复并核对板位]
```

## 五分钟上手

按 Windows PowerShell 写法，在仓库根目录执行。前五分钟可以完成离线检查和配置准备。完整真机流程还需要已授权的软件、现场操作员和通过原厂仿真的方法。无需把两台机器的配置相互复制。

**1. 先跑离线检查。** macOS / Linux 可把 `python` 换为 `python3`。

```powershell
python --version
python tools/test_fluent_bridge.py
python -m unittest discover -s tools -p "test_*.py" -v
python tools/fluent_bridge/gwl_fast.py tools/fluent_bridge/transfers.example.json --multi-dispense --json
```

没有本机 profile 时，第一项自检会跳过依赖实机配置的部分。其余测试使用合成数据和模拟总控。GWL 示例预期生成一次吸取、八次分配，预计用一支吸头。

**2. 只在各自主机复制一次模板，已有配置保留。**

```powershell
# Fluent 主机
if (!(Test-Path tools/fluent_bridge/profiles.local.json)) { Copy-Item tools/fluent_bridge/profiles.example.json tools/fluent_bridge/profiles.local.json }
# 星磐主机
if (!(Test-Path tools/synpan_bridge/site.local.json)) { Copy-Item tools/synpan_bridge/site.example.json tools/synpan_bridge/site.local.json }
```

- **Fluent** 按 [载体方法与台面导出](docs/real_machine_onboarding.md) 准备 Windows PowerShell 5.1、FluentControl、带 `Load Worklist` 和 `Execute Worklist` 的载体。填 [profile](tools/fluent_bridge/profiles.example.json) 的 `deck`、`method`、`smoke_tests`，保持 `mode` 为 `sim`。把测试句换成现场认可的清水转移。重新跑第一项自检。
- **星磐** 保持本机桥已登录，按 [站点模板](tools/synpan_bridge/site.example.json) 填工作岛、两台设备、两个位置的 ID、显示名和别名、物料 ID、名称及类型。`3-1` 为交出，`4-1` 为返回。`documents_dir` 指向该读板仪独立的本地 XML 目录，证据目录放在它外面。`known_empty_sha256` 填已知旧空板哈希数组，核实无历史样本时可填 `[]`。不把凭据放进 URL。
- **工艺冻结** 由操作员选定已审阅的单板读数订单，填 `reference_order_no` 和 `frozen_craft_sha256`。从已审阅的 `craftSnapshot` 本身离线算摘要，方法见 [提速指南](skills/biofoundry-fluent-synpan-loop/references/SPEEDUP_GUIDE.md#冻结工艺)。不得把未知订单的回显直接设为可信值。

**3. Fluent 先预演，再仿真，最后才是真机。** 逐行核对结果。先由操作员在 FluentControl 登录并进入 `EditMode`。

```powershell
python tools/fluent_run.py --list-profiles
$text = (Get-Content tools/fluent_bridge/profiles.local.json -Raw -Encoding UTF8 | ConvertFrom-Json).profiles.my_fluent.smoke_tests[0].text
python tools/fluent_run.py "$text" --profile my_fluent --dry-run --json
```

核对 `summary`、`worklist_lines` 和 `worklist_preview`。以下命令**分阶段单独运行**，先查 [A/B/C 门禁](AGENTS.md)。保留原入口的行为，省略 `--dry-run` 时会按所选模式执行。

| 步骤 | 命令 |
|---|---|
| 生成只读弹窗检查脚本 | `python tools/fluent_bridge/guard.py --print-status-ps` |
| 原厂仿真 | `python tools/fluent_run.py "$text" --profile my_fluent --mode sim --json` |
| 操作员确认通过仿真、已初始化、真机模式、板位和吸头后 | `python tools/fluent_run.py "$text" --profile my_fluent --mode real --json` |

完整快照、弹窗判定和操作后验收命令见 [PROMPT](PROMPT.md#弹窗与动作后检查)。现有载体入口覆盖单通道 LiHa/FCA。`gwl_fast.py` 输出候选工作单，不会自动接入载体。搬板、回板须走现场已验证的独立方法。这里没有远程执行服务或夹爪指令。

**4. 板已交出，才在星磐主机下单。** 保持一个控制会话。除 `verify-xml` 外，每次命令都会先切换当前会话的工作岛并回读核对。预演不写物料、订单、任务或跳步。`--site` 可指定其他 `*.local.json`。

| 目的 | 命令 |
|---|---|
| 查模式、设备、占位和物料 | `python tools/synpan_run.py status --json` |
| 实物在 3-1，登记滞后时先预演 | `python tools/synpan_run.py sync-material --target 3-1 --json` |
| 现场确认后只改登记 | `python tools/synpan_run.py sync-material --target 3-1 --execute --json` |
| 核对工艺与单任务计划 | `python tools/synpan_run.py run --json` |
| 获准后创建并启动一个新订单 | `python tools/synpan_run.py run --execute --json` |
| 卡板，查本次失败步骤 | `python tools/synpan_run.py recover-skip --task-id "$task" --json` |
| C 类人工确认后，仅跳过刚复核的步骤 | `python tools/synpan_run.py recover-skip --task-id "$task" --step-id "$step" --execute --json` |
| 离线复核并导出新 CSV | `python tools/synpan_run.py verify-xml "$xml" --task-name "$name" --since-ns "$since" --csv out/recheck.csv --json` |

`status` 要求 `simulation=false`、运行任务和设备数均为零、零预留、两台设备 `free`、物料登记唯一。`run` 还要求目标物料已占 `3-1` 且 `4-1` 为空。同步只改台账，不会移动板。`resourcePosition` 是占位回读依据，现场实物优先。

**5. 按证据验收。** 看命令退出码和 JSON 的 `ok`。Fluent 查 `out/fluent_bridge/` 的 `evidence.json`、新增审计和状态序列。星磐执行时在 `out/synpan/` 建独立目录，`cycle-ledger.json` 记录发送进度，`report.json` 记录结果。成功读板另有 `measurement.xml` 和 `measurement.csv`。

```powershell
# $dir 指向本次 run 的目录，失败时也从这份账本取任务号
$dir = Read-Host "本次 run 目录"
$ledger = Get-Content (Join-Path $dir cycle-ledger.json) -Raw -Encoding UTF8 | ConvertFrom-Json
$task = $ledger.taskId
$name = $ledger.taskName
$since = $ledger.deployed_after_ns
$xml = Join-Path $dir measurement.xml
# 仅在 recover-skip 预演后，从输出取 stepId 并对照现场
$step = Read-Host "预演返回的 stepId"
```

时间戳使用原始文件的 UTC 修改时间。复核复制件时保留原时间。独立 `verify-xml` 未给 `--since-ns` 时只做内容校验，没有站点配置时可用 `--deny-sha256` 逐项指定旧哈希。无拒绝清单时输出 `denied_hash_count=0`。

**停止条件**　超时或崩退先查账本和现场，禁止重复发单。任务结束和卡板恢复都不能证明读数有效。只有本次任务、波长、Cycle、零错误警告及 96 孔全部有效才接受。出现 `OVER` 要报告孔位，不能当零值。详见 [故障与恢复](skills/biofoundry-fluent-synpan-loop/references/PITFALLS_AND_RECOVERY.md)。

## 分发

本仓库不含厂商程序、DLL、授权、真实台面或站点数据。`*.local.json`、`out/` 和工作单默认忽略。交付前仍需检查 Git 变更，禁止提交现场回执。[MIT 许可](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md)
