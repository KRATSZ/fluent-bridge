# 故障与恢复

## 星磐卡板

**先确认板位、本次任务和出板路径。** 查原始 XML、驱动日志与现场。禁止拉托盘、再派板、重启设备或试跳其他步骤。等原命令结束，从本次 `cycle-ledger.json` 读取 `$task = $ledger.taskId`，保持独占控制。

### L2 已知纯解析异常

[授权和现场条件](../SKILL.md#有序放权) 均满足时，直接执行一次，无需预演或手抄 `stepId`。

```powershell
python tools/synpan_run.py recover-skip --task-id "$task" --auto-known-parse-error --execute --json
```

工具核实唯一运行任务、读板仪 `working`、Fluent `free`、交接位空且无其他任务预留。运行日志只能有一个 `componentStatus=执行错误` 的步骤。`equipmentId` 须对应读板仪，`stepInfo` 须明确是 `FormatException`、`输入字符串的格式不正确` 或 `OVER` 等纯解析错误。发出 `skip` 前再次读取状态和日志，步骤或诊断改变即停。

### L1 预演与 L3 人工恢复

L1 每步预演，真机单步确认。多步报错、机械或硬件运动故障、混合或未知原因均转 `L3_HUMAN_REQUIRED`。停下请示三行，写当前状态、推荐与备选、最坏后果（碰撞、掉板、读数丢失）。先核对手册、故障日志和现场，未排除机械风险不得强行跳步。

```powershell
python tools/synpan_run.py recover-skip --task-id "$task" --json
```

仅限预演返回唯一可跳过步骤，且本次任务、步骤和安全出板路径已获明确批准时执行。手动模式必须指定 `--step-id`，不能用它强行覆盖自动模式的拒绝。

```powershell
$step = Read-Host "本次预演已获批的 stepId"
python tools/synpan_run.py recover-skip --task-id "$task" --step-id "$step" --execute --json
```

**两条路径都要核实退板。** 只在 `taskStatus=8`、零运行、零预留、两台设备 `free`、目标板登记在 `4-1` 且 `3-1` 空时通过软件检查。再核实实物归位。最终报告写明异常、`parse_markers`（如有）和 `measurement_verified=false`。失去回执时，查 `writes` 末项和 `stage`，`sending` 表示结果未知，禁止再次跳步。

## 原始文件

- 星磐的解析结果可能漏列。取本次原始 XML，核对任务名与 `Section.Name` 和 `ReadingLabel.name` 完全一致、双重波长、单周期、空 Errors/Warnings 和 96 个不重复的实测值。`OVER` 报出所有饱和孔，禁止补零或拟合。
- `run` 只取部署后最新文件，时间相同的多个候选、旧文件、未来时间、任一校验失败都不向前寻找“能通过”的旧文件。复制文件时保留 UTC 修改时间，不要用复制时间冒充测量时间。原始目录应隔离其他读板作业。
- 任务卡住或超时也可单独复核已落盘的原始 XML。使用账本的 `taskName` 和 `deployed_after_ns`，按 [命令表](../../../README.md) 执行 `verify-xml`。文件写入不完整时先等设备完成写盘，只重新校验本地文件。

## 其他常见问题

| 现象 | 先做什么 |
|---|---|
| 选错岛或位置不匹配 | 停止共享会话，核对配置与控制器。每条在线命令先设置 `currentCellId` 并回读，仍有冲突就停 |
| 台账显示位置滞后 | 检查 `resourcePosition` 占用和实物。`craftMateriel/query` 需要显式 `id`，不能仅按名称写入 |
| 参考工艺不符或没有启动回执 | 不改冻结值、不重发。按新订单号、任务号和账本去控制器核实，见 [工艺冻结](SPEEDUP_GUIDE.md#冻结工艺) |
| 弹窗正文缺失、登录框、进程崩退 | [门禁](../../../PROMPT.md#弹窗与动作后检查) 只读复核。不能仅凭标题或按钮判断，进程消失或 Error 强制失败 |
| Recovery Point、未激活工作台或初始化异常 | 查当前方法、载体、工作区、挂头和日志。保持现场，等待操作员按帮助处理。不要自动点恢复或初始化 |
| 仿真后吸头计数异常 | 核对实物余量和工作区。L2 可在 TouchTools 核准支数后点 `Ok`，`VX_APPFR_011_003` 点 `Yes` 保留计数。`No`、`Reset all`、`Reset` 和其他 `fresh DiTis` 确认转 L3，未确认换满盒不得重置 |
| 无液报警或吸液不准 | 核对槽位、实物、吸头导电性、液类、余量和高度。仅改副本，按本机手册在仿真 TraceLog 核实液面检测与 Z 轨迹。禁止照搬别处固定高度 |
| 小体积挂滴、源孔被吸空 | 检查吸头规格、最小单步、源孔死体积和重复吸取次数。先做现场清水验证 |
| 远程输出截断 | 优先在本机运行并留存原文件，只回传摘要。分段传输时校验大小和摘要，不接受半份 JSON |
