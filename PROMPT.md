# 给 Claude Code、Codex 和 DeepSeek Harness 的操作提示

从本仓库根目录工作。先读 [AGENTS.md](AGENTS.md) 和 [闭环 Skill](skills/biofoundry-fluent-synpan-loop/SKILL.md)。[README](README.md) 提供配置、变量和命令表。遇到异常查 [故障与恢复](skills/biofoundry-fluent-synpan-loop/references/PITFALLS_AND_RECOVERY.md)，优化工作单或核对快照查 [提速指南](skills/biofoundry-fluent-synpan-loop/references/SPEEDUP_GUIDE.md)。

目标是让一块板从 Fluent 安全交给星磐，并拿到能独立核验的读数。没有现场任务授权时停在预演。先辨认当前主机，两个软件各用自己的本地会话。不要远程暴露星磐回环服务。站点值只读本机 `*.local.json`，别把这些文件、原始快照或审计正文发到公共渠道。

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

有弹窗时，核实完整正文、标题和唯一启用按钮。`$title`、`$button`、`$expected` 取实际值。正文残缺、只有编号、界面无法读取时一律停下。

```powershell
python tools/fluent_bridge/guard.py --snapshot out/before.json --dialog-title "$title" --button "$button" --expect-text "$expected"
```

`ALLOW` 只表示这份快照的策略通过。工具不点击，不会拦截旧 `drive.ps1` 内置的动作，包括可能自动选择 `Keep Previous`。有未决恢复点或必须逐窗人工批准时，不要启动旧驱动。红灯先走 C 类人工确认，确认后只能在相同快照条件下追加 `--allow-red-action --reason "$approvedReason"` 复核。不得拿旧快照批准新窗口。

每次有动作后重新采样。`$evidence` 来自刚完成的仿真 JSON 的 `evidence` 路径。也可用 `--xml-report` 指向本次星磐成功报告或做过时间检查的 `verify-xml` 输出，二选一。

```powershell
& ./out/status.ps1 | Set-Content out/after.json -Encoding UTF8
python tools/fluent_bridge/guard.py --before out/before.json --after out/after.json --sim-evidence "$evidence"
```

先看进程和 Error 窗口，异常一律 `FAILED`。没有传证据只可判“已修改未验证”。人工复核证据的任务、方法和时间属于本轮，不能拿上一轮通过结果替代。

## 顺序执行

| 阶段 | 单条命令 | 放行条件 |
|---|---|---|
| 预览 | `python tools/fluent_run.py "$text" --profile my_fluent --dry-run --json` | `ok=true`，核对 `summary`、`worklist_lines` 和 `worklist_preview` |
| 原厂仿真 | `python tools/fluent_run.py "$text" --profile my_fluent --mode sim --json` | 运行完成、回到 EditMode、审计无错误，重新核对实物吸头余量 |
| B 类真机 | `python tools/fluent_run.py "$text" --profile my_fluent --mode real --json` | 已获授权并满足三项检查，核对 `run_clicked`、`run_finished`、`LoadWorklist` 和警告 |
| 交接 | `python tools/synpan_run.py status --json` | 现场已用独立方法将目标板放到 3-1，4-1 为空，机械臂已退出 |
| 登记有误 | `python tools/synpan_run.py sync-material --target 3-1 --json` | 先人工核实，再追加 `--execute`。核对 `after.occupancy`，登记正确时跳过 |
| 工艺预演 | `python tools/synpan_run.py run --json` | `ok=true`、无阻塞、六键哈希通过，物料与岛号一致 |
| B 类单次调度 | `python tools/synpan_run.py run --execute --json` | 回读新订单和唯一新任务，任务 8、双设备 free、板回 4-1，现场复核 |
| 离线复核 | `python tools/synpan_run.py verify-xml "$xml" --task-name "$name" --since-ns "$since" --json` | 原始 XML 本轮有效，96 孔全部 Measured，无 OVER |
| 卡板诊断 | `python tools/synpan_run.py recover-skip --task-id "$task" --json` | 对照日志和现场。C 类批准后才能追加 `--step-id "$step" --execute`。恢复后重新检查位置和设备 |

同一块板的下一动作要等上一方释放。原厂仿真、真实执行、读板和恢复分开报告。GWL 优化器只做候选预览，旧入口不会加载它生成的文件。超时不要重跑，优先核读本次 `cycle-ledger.json`、控制器、原始文件和现场。

## 交付结果

首行写动作、模式和结论。然后给出当前板位、状态序列、警告或饱和孔、仅本地的证据路径。最后写下一项允许动作或需要现场确认的事项。
