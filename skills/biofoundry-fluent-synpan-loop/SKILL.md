---
name: biofoundry-fluent-synpan-loop
description: Plan and verify Tecan FluentControl API V2 worklists and Synpan plate handoffs, validate raw 96-well absorbance XML, and diagnose stuck reader steps. Use for these instruments, including offline rehearsals. Live writes require separate authorization.
---

# Fluent 与星磐闭环

从仓库根目录运行。两台主机各用本机工具，站点值只放 `*.local.json`，证据只放 `out/`。按 [配置和变量说明](../../README.md) 建立本地配置。只做 XML 校验时可直接跳到第 4 步。

## 安全分级

- **A** 允许离线预览、查日志、取状态和原厂仿真。星磐在线查询会切换登录会话的当前岛，确认无人并用。只用已授权的后台终端。
- **B** 常规真机运行前确认授权和本次原厂仿真，再查模式、初始化和现场状态，核对本机原厂帮助及日志，读完整弹窗正文。现场肉眼确认优先于缓存。一次只让一个控制方使用交接区。
- **C** 挂头初始化、清空计数、未知移动、删除覆盖、卡板跳步，先停，核对手册和日志，只报当前状态、推荐与备选、最坏后果三行。获得明确人工确认后才处理该项。

## 执行顺序

1. **Fluent 主机**　`python tools/fluent_bridge/guard.py --print-status-ps` 生成只读 PowerShell。按 [弹窗检查](../../PROMPT.md#弹窗与动作后检查) 采集前后快照。`python tools/fluent_bridge/guard.py --snapshot out/before.json --button "$button" --dialog-title "$title"` 只评估，不能代替读取正文。红灯需人工确认和 `--allow-red-action --reason`，正文不明不能放行。进程退出、换 PID 或出现 Error 均为 `FAILED`。
2. **移液**　先 `python tools/fluent_run.py "$text" --profile my_fluent --dry-run --json`，逐项核对工作单。原厂仿真用 `--mode sim` 替换 `--dry-run`，用同一份方法及参数核实状态回到 EditMode、新增审计含 `LoadWorklist` 和 `Run finished successfully.` 且无 Error/Fatal。B 类通过后才可 `--mode real`。多通道预览用 `python tools/fluent_bridge/gwl_fast.py tools/fluent_bridge/transfers.example.json --multi-dispense --json`，见 [提速指南](references/SPEEDUP_GUIDE.md)。该输出须独立仿真。
3. **星磐主机**　现场确认板到 3-1、4-1 空置。`python tools/synpan_run.py status --json` 查岛号、模式、任务、设备和预留。实物与登记不一致才用 `python tools/synpan_run.py sync-material --target 3-1 --json` 预演，确认后追加 `--execute`，检查占位回读。`python tools/synpan_run.py run --json` 核对工艺哈希和阻塞项，通过 B 类才运行一次 `python tools/synpan_run.py run --execute --json`。不复用历史任务，不自动重跑。
4. **核验**　查本次 `cycle-ledger.json` 和 `report.json`。只有任务 8、设备 free、零运行和预留、板回 4-1 并现场核实才算交接完成。用 `python tools/synpan_run.py verify-xml "$xml" --task-name "$name" --since-ns "$since" --json` 复核原始文件。检查波长、Cycle、空 Errors/Warnings、历史哈希与 96/96 Measured。出现 `OVER` 列出所有饱和孔，停止计算。无本次证据保留“已修改未验证”。
5. **异常**　超时先查账本和现场。卡板时 `python tools/synpan_run.py recover-skip --task-id "$task" --json` 只预览。按 [故障恢复](references/PITFALLS_AND_RECOVERY.md) 复核后走 C 类，获准才追加 `--step-id "$step" --execute`。恢复只说明任务和板位状态，不能补作读数。
