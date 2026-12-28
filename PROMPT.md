# 给 Claude Code、Codex 和 DeepSeek Harness 的操作提示

从本仓库根目录工作。先读 [AGENTS.md](AGENTS.md) 和 [闭环 Skill](skills/biofoundry-fluent-synpan-loop/SKILL.md)。[README](README.md) 提供配置、变量和命令表。遇到异常查 [故障与恢复](skills/biofoundry-fluent-synpan-loop/references/PITFALLS_AND_RECOVERY.md)，优化工作单或核对快照查 [提速指南](skills/biofoundry-fluent-synpan-loop/references/SPEEDUP_GUIDE.md)。

目标是按授权完成多轮闭环，用本次原始 XML 验收读数。两个软件各用自己的本地会话。不要远程暴露星磐回环服务。站点值只读本机 `*.local.json`，现场文件和日志留在本地。

## 有序放权

**L1 首跑或观察**　新台面、新方法、新液类每步先 dry-run，真机单步确认。清水闭环通过一次后可升 L2。没有实验授权只做预演。

**L2 日常默认**　一次实验总授权覆盖整条已验证闭环。方法已通过原厂仿真、工艺已冻结、初始台面已核实后，AI 连续完成约定轮次，无需逐步请示。

**L3 四条红线**　命中即停，只请示三行，分别写当前状态、推荐与备选方案、最坏后果。

1. 挂头重初始化（`VX_APPFR_010_006`、`FCA_DEVAX_001_075`）。
2. 未确认换满盒就清空吸头计数。拦截 `Reset all`、`Reset`、`VX_APPFR_011_003` 选 `No` 及其他 `fresh DiTis` 确认。
3. 未知或未标定坐标移动，机械或硬件运动故障强制复位或跳步。多步报错、混合或未知故障也不得自动跳步。
4. 删除或覆盖原厂配置、固件操作、恢复出厂设置，或正文不可读时盲点。正文不全始终禁止点击。

每轮自动复核模式、初始化、门、板位、吸头、原厂帮助和最新日志。

## 第一次打开

1. 在两边检查 Python 3.10+，跑 `python tools/test_fluent_bridge.py` 和 `python -m unittest discover -s tools -p "test_*.py" -v`。无 profile 的跳过项要列出来。
2. Fluent 主机用 `python tools/fluent_run.py --list-profiles`，确认台面名称、载体和耗材实例。参考 [接入说明](docs/real_machine_onboarding.md)。星磐主机用 `python tools/synpan_run.py status --json`，它会选择配置的工作岛。确认独占会话，不能与另一位操作者同时切岛。
3. 只用用户确认的参数生成 `$text`，句式如 `从 YOUR_SOURCE[001] 取 50 µL 到 YOUR_DEST[001] 的 A1，1 通道`。校对实例、通道、孔位、体积、液类和吸头。缺关键值时停下问清，不从示例推断。

## 弹窗与动作后检查

在 FluentControl 本机的 Windows PowerShell 5.1 中生成只读脚本，检查内容后按本地脚本策略执行。

```powershell
New-Item -ItemType Directory -Force out | Out-Null
python tools/fluent_bridge/guard.py --print-status-ps | Set-Content out/status.ps1 -Encoding UTF8
Get-Content out/status.ps1
& ./out/status.ps1 | Set-Content out/before.json -Encoding UTF8
Get-Content out/before.json -Raw -Encoding UTF8
```

有弹窗时，核实完整正文、标题和唯一匹配的启用按钮。`$title`、`$button`、`$expected` 取实际值。正文残缺、只有编号、界面无法读取时一律停下。

```powershell
python tools/fluent_bridge/guard.py --snapshot out/before.json --dialog-title "$title" --button "$button" --expect-text "$expected"
```

L2 看 `decision=ALLOW` 和 `autonomy_level=L2_AUTO_ALLOW`。组件启动提示点 `OK`，TouchTools 核实余量后点 `Ok`，`VX_APPFR_011_003` 点 `Yes` 保留吸头位置。`No` 会清空计数。遇 `L3_HUMAN_REQUIRED` 停下。明确批准后才可在同一条件下追加 `--allow-red-action --reason "$approvedReason"` 复核。正文不可读始终禁止点击。

`guard.py` 只判定当前快照，不点击，无法拦截旧 `drive.ps1` 内部动作。旧驱动可能自动选择 `Keep Previous`，有未决恢复点或必须逐窗批准时不要启动。

每次有动作后重新采样。`$evidence` 来自刚完成的仿真 JSON 的 `evidence` 路径。也可用 `--xml-report` 指向本次星磐成功报告或做过时间检查的 `verify-xml` 输出，二选一。

```powershell
& ./out/status.ps1 | Set-Content out/after.json -Encoding UTF8
python tools/fluent_bridge/guard.py --before out/before.json --after out/after.json --sim-evidence "$evidence"
```

先看进程和 Error 窗口，异常一律 `FAILED`。没有传证据只可判“已修改未验证”。复核证据的任务、方法和时间属于本轮，不能拿上一轮通过结果替代。

## 顺序执行

| 阶段 | 单条命令 | 放行条件 |
|---|---|---|
| 预览 | `python tools/fluent_run.py "$text" --profile my_fluent --dry-run --json` | `ok=true`，核对 `summary`、`worklist_lines` 和 `worklist_preview` |
| 原厂仿真 | `python tools/fluent_run.py "$text" --profile my_fluent --mode sim --json` | 运行完成、回到 EditMode、审计无错误，重新核对实物吸头余量 |
| 真机移液 | `python tools/fluent_run.py "$text" --profile my_fluent --mode real --json` | 核对 `run_clicked`、`run_finished`、`LoadWorklist` 和警告。用已验证的独立方法搬板到 3-1，核实 4-1 空、机械臂已退出 |
| L1 星磐预演 | `python tools/synpan_run.py run --auto-sync --json` | 如有 `sync_material`，先核实实物，单独预演 `sync-material --target 3-1` 并逐步确认执行 |
| L2 星磐调度 | `python tools/synpan_run.py run --execute --auto-sync --json` | 选岛、核验冻结工艺。登记在 4-1 且 3-1 空才同步并回读 `resourcePosition`。下单、轮询、校验原始 XML |
| 离线复核 | `python tools/synpan_run.py verify-xml "$xml" --task-name "$name" --since-ns "$since" --json` | 原始 XML 本轮有效，96 孔全部 Measured，无 OVER |
| 仅遇唯一已知纯解析异常 | `python tools/synpan_run.py recover-skip --task-id "$task" --auto-known-parse-error --execute --json` | L2 自动识别读板仪 `stepInfo` 中的 `FormatException`、`输入字符串的格式不正确` 或 `OVER`。多步、硬件、混合或未知错误转 L3 |

等任务 8、双设备 free、零运行和预留、登记和实物均回 `4-1`，再由 Fluent 用已验证方法回板。L2 仅用当次有效读数离线反算下一轮配方，继续完成授权轮次。跳步退板保留 `measurement_verified=false`，异常读数不得参与反算。超时查 `cycle-ledger.json`、控制器、原始文件和现场，不重复下单或跳步。

## 交付结果

首行写动作、模式和结论。然后给出当前板位、状态序列、警告或饱和孔、仅本地的证据路径。最后写下一项允许动作或需要现场确认的事项。
