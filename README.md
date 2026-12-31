# fluent-bridge

**已验证的实验只需一次总授权，AI 可以连续完成多轮移液、搬板、读板、回板和配方反算。** 两台控制电脑各用本机命令，同一块板顺序交接。Python 3.10+，仅标准库。

| 在哪台电脑运行 | 入口 | 负责什么 |
|---|---|---|
| FluentControl 主机 | [fluent_run.py](tools/fluent_run.py) · [guard.py](tools/fluent_bridge/guard.py) · [gwl_fast.py](tools/fluent_bridge/gwl_fast.py) | 中文指令生成 GWL，API V2 准备方法，UI 自动化运行并回读审计。独立弹窗门禁和多通道工作单预览 |
| 星磐总控主机 | [synpan_run.py](tools/synpan_run.py) | 本机回环选岛、物料登记、冻结工艺下单、卡板恢复、原始 XML 校验 |
| AI 操作员 | [AGENTS.md](AGENTS.md) · [PROMPT.md](PROMPT.md) · [Skill](skills/biofoundry-fluent-synpan-loop/SKILL.md) | 分级、交接、核对证据。[故障排查](skills/biofoundry-fluent-synpan-loop/references/PITFALLS_AND_RECOVERY.md) · [提速指南](skills/biofoundry-fluent-synpan-loop/references/SPEEDUP_GUIDE.md) |

## 数字孪生沙盒与原厂诊断工具链

**D28 digital twin · offline, read-only.** 在仓库根目录用 Python 3.10+ 启动，无需安装依赖或连接设备。

```sh
python3 -m metabiofab_d28.sandbox.build_sandbox --from-sample --out-dir sandbox
python3 -m metabiofab_d28.sandbox.serve --root . --port 8780
```

打开 [本机 D28 沙盒](http://127.0.0.1:8780/sandbox/index.html)。模式 A 预演自然语言指令，模式 B 回放三组脱敏记录。

[模式 C](http://127.0.0.1:8780/sandbox/index.html?mode=oem) 默认播放 **Fluent 780 -sim 八孔清水工作单**（`20261231T111536Z_D28_780_water8`）。41 段规划、127 个路径点、225 条完成位置与三维机械臂和坐标表同步显示。可直接跳到 [首孔排液](http://127.0.0.1:8780/sandbox/index.html?mode=oem&t=38.997&pause=1)，也可切换到 [1080 仿真](http://127.0.0.1:8780/sandbox/index.html?mode=oem&track=1080)。

- 两次原厂仿真均为 `PASSED_WITH_WARNINGS`。780 在工作单时段内有 0 条错误、118 条警告。A1–H1 各 100 µL，吸液、排液指令各计 800 µL。体积未经实物测量。
- 第七轮几何校准 **38/44** 项精确匹配，保留 6 项差异。单机及 GLB 回读、整岛 699 帧、历史回放三组 BVH 碰撞计数均为 0。780 原厂工作台另有 3 对静态包围盒重叠。
- 浏览器仅读取归档，使用程序化模型。先前共享工作台启动失败的记录单列保留。独立仿真客户端默认禁止切换共享工作台。

[English guide & 中文边界说明](docs/d28_digital_twin_sandbox.md) · ZEIA 解析、脚本检索、日志诊断、InfoPad 解析均可离线使用。

## 有序放权

**L1 首跑或观察**　新台面、新方法、新液类每步先 dry-run，真机单步确认。清水闭环通过一次后可升 L2。没有实验授权只做预演。

**L2 日常默认**　一次实验总授权覆盖整条已验证闭环。方法已通过原厂仿真、工艺已冻结、初始台面已核实后，AI 连续完成约定轮次，无需逐步请示。

**L3 四条红线**　命中即停，只请示三行，分别写当前状态、推荐与备选方案、最坏后果。

1. 挂头重初始化（`VX_APPFR_010_006`、`FCA_DEVAX_001_075`）。
2. 未确认换满盒就清空吸头计数。拦截 `Reset all`、`Reset`、`VX_APPFR_011_003` 选 `No` 及其他 `fresh DiTis` 确认。
3. 未知或未标定坐标移动，机械或硬件运动故障强制复位或跳步。多步报错、混合或未知故障也不得自动跳步。
4. 删除或覆盖原厂配置、固件操作、恢复出厂设置，或正文不可读时盲点。正文不全始终禁止点击。

```mermaid
flowchart LR
  A[Fluent 移液并送到 3-1] --> B[星磐按需同步并下单读板]
  B --> C[核实退到 4-1 和原始 XML]
  C -->|96 孔有效| D[Fluent 回板并离线反算]
  D -->|还有授权轮次| A
  B -->|唯一已知纯解析异常| E[退到 4-1 并报告读数无效]
  B -->|机械故障或故障不明| F[L3 停下请示]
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

核对 `summary`、`worklist_lines` 和 `worklist_preview`。按 [L1 / L2 / L3 约定](AGENTS.md) 执行。显式指定模式，省略 `--dry-run` 时会按所选模式执行。

| 步骤 | 命令 |
|---|---|
| 生成只读弹窗检查脚本 | `python tools/fluent_bridge/guard.py --print-status-ps` |
| 原厂仿真 | `python tools/fluent_run.py "$text" --profile my_fluent --mode sim --json` |
| 仿真通过，已核实授权、初始化、真机模式、板位和吸头 | `python tools/fluent_run.py "$text" --profile my_fluent --mode real --json` |

L2 可处理完整可读的常规弹窗。组件启动点 `OK`，TouchTools 核实剩余支数后点 `Ok`，`VX_APPFR_011_003` 点 `Yes` 保留原吸头计数。`guard.py` 输出 `autonomy_level`，只判定当前快照，不执行点击。操作后 `SystemSW` 消失、换进程或出现 `Error` 一律 `FAILED`。

完整快照、弹窗判定和操作后验收命令见 [PROMPT](PROMPT.md#弹窗与动作后检查)。现有载体入口覆盖单通道 LiHa/FCA。`gwl_fast.py` 输出候选工作单，不会自动接入载体。搬板、回板须走现场已验证的独立方法。这里没有远程执行服务或夹爪指令。

**4. 星磐主机，L2 一条命令完成读板。** 先核实实物在 `3-1`、`4-1` 空、机械臂已退出。保持独占会话。除 `verify-xml` 外，每条命令都会选岛并回读。`--site` 可指定其他 `*.local.json`。

```powershell
python tools/synpan_run.py run --execute --auto-sync --json
```

只有目标板唯一登记在 `4-1` 且 `3-1` 为空时才改登记，核对 `sync_material.after.occupancy` 后才下单。已在 `3-1` 时直接下单。同步不移动实物。`--auto-sync` 默认关闭。省略 `--execute` 只预演，若需同步，`planned_steps` 首项为 `sync_material`。

| 目的 | 命令 |
|---|---|
| 查模式、设备、占位和物料 | `python tools/synpan_run.py status --json` |
| 单独预演登记，核实后可追加 `--execute` | `python tools/synpan_run.py sync-material --target 3-1 --json` |
| 预演按需同步和冻结工艺 | `python tools/synpan_run.py run --auto-sync --json` |
| 只接受已登记在 3-1 的板 | `python tools/synpan_run.py run --execute --json` |
| L2 唯一已知酶标仪纯解析错误，自动识别步骤并退板 | `python tools/synpan_run.py recover-skip --task-id "$task" --auto-known-parse-error --execute --json` |
| 人工恢复前查失败步骤 | `python tools/synpan_run.py recover-skip --task-id "$task" --json` |
| L3 明确批准后仅跳过指定步骤 | `python tools/synpan_run.py recover-skip --task-id "$task" --step-id "$step" --execute --json` |
| 离线复核并导出新 CSV | `python tools/synpan_run.py verify-xml "$xml" --task-name "$name" --since-ns "$since" --csv out/recheck.csv --json` |

下单前须 `simulation=false`、零运行、零预留、两台设备 `free`、物料登记唯一。以 `resourcePosition` 回读占位。结束后核实任务 8、设备空闲、零运行和预留、实物及登记均回 `4-1`。

自动恢复只接受读板仪唯一报错步骤，`stepInfo` 明确是 `FormatException`、`输入字符串的格式不正确` 或 `OVER` 等纯解析错误。无需预演或手抄步骤号。成功只表示退板检查通过，`measurement_verified=false`。最终报告写明异常和退板结果，禁止使用异常读数。

**5. 按证据验收。** 看命令退出码和 JSON 的 `ok`。Fluent 查 `out/fluent_bridge/` 的 `evidence.json`、新增审计和状态序列。星磐执行时在 `out/synpan/` 建独立目录，`cycle-ledger.json` 记录发送进度，`report.json` 记录结果。成功读板另有 `measurement.xml` 和 `measurement.csv`。

```powershell
# $dir 指向本次 run 的目录，失败时也从这份账本取任务号
$dir = Read-Host "本次 run 目录"
$ledger = Get-Content (Join-Path $dir cycle-ledger.json) -Raw -Encoding UTF8 | ConvertFrom-Json
$task = $ledger.taskId
$name = $ledger.taskName
$since = $ledger.deployed_after_ns
$xml = Join-Path $dir measurement.xml
```

仅人工恢复时，从预演结果取已获批准的 `stepId` 赋给 `$step`。

时间戳使用原始文件的 UTC 修改时间。复核复制件时保留原时间。独立 `verify-xml` 未给 `--since-ns` 时只做内容校验，没有站点配置时可用 `--deny-sha256` 逐项指定旧哈希。无拒绝清单时输出 `denied_hash_count=0`。

**停止条件**　超时或崩退先查账本和现场，禁止重复发单。任务结束和卡板恢复都不能证明读数有效。只有本次任务、波长、Cycle、零错误警告及 96 孔全部有效才接受。出现 `OVER` 要报告孔位，不能当零值。详见 [故障与恢复](skills/biofoundry-fluent-synpan-loop/references/PITFALLS_AND_RECOVERY.md)。

## 分发

本仓库不含厂商程序、DLL、授权、真实台面或站点数据。`*.local.json`、`out/` 和工作单默认忽略。交付前仍需检查 Git 变更，禁止提交现场回执。[MIT 许可](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md)
