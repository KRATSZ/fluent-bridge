# Fluent + Synpan 操作约定

从仓库根目录运行。先读 [操作提示](PROMPT.md) 和 [闭环 Skill](skills/biofoundry-fluent-synpan-loop/SKILL.md)。只用本机已授权的会话，站点值放 `*.local.json`，记录留在 `out/`。不提交台面、原始 XML、编号、快照或日志。

## 先分级

- **A** 可直接做离线测试、检查日志、生成预览和原厂仿真。星磐在线预演会选岛，使用独占会话。
- **B** 常规真机动作先确认任务授权、同一工作单和方法已通过原厂仿真。再查三项，① 模式、初始化和现场板位、门、吸头 ② 本机原厂帮助和当前日志无冲突 ③ 弹窗正文完整且目标唯一。现场未确认就停。同步登记也要核实实物位置。
- **C** 挂头初始化、重置吸头、未知坐标、删除或覆盖原厂配置、卡板跳步，先停并向人确认。只报三行，分别是当前状态、推荐与备选、最坏后果。`--execute` 和红灯参数都不代表人已授权。

## 常用命令

```powershell
python tools/fluent_run.py --list-profiles
python tools/fluent_run.py "$text" --profile my_fluent --dry-run --json
python tools/fluent_bridge/guard.py --print-status-ps
python tools/fluent_bridge/gwl_fast.py tools/fluent_bridge/transfers.example.json --json
python tools/synpan_run.py status --json
python tools/synpan_run.py sync-material --target 3-1 --json
python tools/synpan_run.py run --json
python tools/synpan_run.py recover-skip --task-id "$task" --json
python tools/synpan_run.py verify-xml "$xml" --task-name "$name" --since-ns "$since" --json
```

变量取自本地配置、操作员或本次账本，具体见 [README](README.md)。Fluent 和星磐分主机执行，同一块板一次只能有一个控制方。Fluent 显式写 `--dry-run`、`--mode sim` 或 `--mode real`，禁止依赖 profile 默认模式。

## 失败与验收

- 空正文、按钮不唯一或红灯未授权，禁止点击。`guard.py` 只判定，不会接管旧驱动。`SystemSW` 消失、换进程或出现 `Error` 一律 `FAILED`。
- 星磐超时先读 `cycle-ledger.json`，核对当前任务、占位和现场，禁止重新下单或重复跳步。恢复后需任务 8、设备 free、零预留、板回 `4-1` 且现场确认。恢复成功不能代替读数。
- 仿真查本次状态和新增 AuditTrail，原始 XML 查任务名、波长、时间、历史哈希和 96/96 Measured。`OVER` 逐孔报告，停止下游计算。缺本次证据只报“已修改未验证”。
