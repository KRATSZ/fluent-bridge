# 提速指南

**L2 用一次总授权连续完成已验证闭环。** 方法已过原厂仿真、工艺已冻结、初始台面已核实后，每轮自动复核状态。新台面、新方法或新液类按 L1 逐步预演和确认，跑通一次清水闭环再升 L2。遇 [L3 四条红线](../SKILL.md#有序放权) 停下三行请示。速度看本次账本和审计时间，工作单统计只是估算。

## 减少跨主机往返

在各自本机运行。从 Fluent 主机用 `python tools/fluent_bridge/guard.py --print-status-ps` 生成一次只读脚本。每个关键动作前后重新采集快照，不复用旧弹窗。仪器健康且操作者允许时，可在轮次之间保持 FluentControl 打开。仿真可能改变运行工作区的计数，真机前重新核对实物。

实物已交到 `3-1`、`4-1` 为空、机械臂已退出后，在星磐主机运行一条命令。

```powershell
python tools/synpan_run.py run --execute --auto-sync --json
```

命令已包含选岛和状态检查，不必另跑 `status`。仅在目标物料登记在 `4-1` 且 `3-1` 空时，同步登记到 `3-1` 并回读 `resourcePosition`，再下单、轮询和校验本次原始 XML。显示名滞后无需重写。省略 `--execute` 可在 `planned_steps` 查 `sync_material`。`--auto-sync` 默认关闭，未启用时仍要求已登记在 `3-1`。

每个登录会话只用一个控制方。默认每 0.5 秒轮询一次，可在本地调整 `poll_interval_s`、`http_timeout_s`、`task_timeout_s`、`xml_timeout_s`。超时不要重发。唯一读板步骤发生已知纯解析异常时，按 [L2 退板流程](PITFALLS_AND_RECOVERY.md#l2-已知纯解析异常) 执行 `recover-skip --task-id "$task" --auto-known-parse-error --execute`。跳步不产生有效读数。

## 冻结工艺

在星磐主机审阅参考订单的工作岛、工艺、路径、物料类型、读板波长和单任务输入输出。当前新任务沿用单板 `M` 输入，输出同板 `M` 和读数矩阵 `OD`。其他工艺不要套用。将审阅过的 `craftSnapshot` 本身作为 JSON 放到本机 `out/reviewed.json`，不含外层订单。

```powershell
python -c "import sys,pathlib; sys.path.insert(0,'tools'); from synpan_bridge.client import load_json,snapshot_hash; print(snapshot_hash(load_json(pathlib.Path('out/reviewed.json').read_text(encoding='utf-8-sig'))))"
```

只规范化 `craftVersion`、`id`、`name`、`nodeData`、`res1`、`version`。其中 `nodeData` 和 `res1` 若为 JSON 字符串会先解码。按键排序、无额外空格、UTF-8 编码后取 SHA-256。六键外的字段未受该摘要保护，必须单独审阅原工艺和本次站点映射。将确认值填入 `site.local.json` 的 `frozen_craft_sha256`。若不匹配，查版本和改动，不自动接受新值。

用 `python tools/synpan_run.py run --auto-sync --json` 预演。执行时先核对参考工艺，再按需同步。用新订单和唯一任务按 `add(2) → examine(3) → task/deployOrder → task/start` 发送。如果部署后已经运行，无需再次启动。仅当任务启动接口明确不支持，且任务回读仍待启动时，才改用 `order/order/start`。业务拒绝或超时都要停。

## 省吸头与机械时间

```powershell
# 可直接离线比较，示例只含占位标签
python tools/fluent_bridge/gwl_fast.py tools/fluent_bridge/transfers.example.json --json
python tools/fluent_bridge/gwl_fast.py tools/fluent_bridge/transfers.example.json --multi-dispense --json
```

本机把 [示例](../../../tools/fluent_bridge/transfers.example.json) 复制为 `tools/fluent_bridge/transfers.local.json`。替换实际标签、数值、液类与安全吸取上限后生成新文件。

```powershell
python tools/fluent_bridge/gwl_fast.py tools/fluent_bridge/transfers.local.json --multi-dispense --output out/candidate.gwl --json
```

- `source`、`dest` 是精确架位标签。`source_pos`、`dest_pos` 用数字 1–96 或 96 孔坐标 A1–H12，列优先。非板源槽用本机核实过的数字槽号。`volume_ul` 最多三位小数。可填 `liquid_class`，留空时沿用载体设置。核对液类、吸头和余量后，把 `max_aspirate_ul` 设在真实可用容量以内。
- 默认独立转移按目标列排布，A–H 对应掩码 1、2、4、8、16、32、64、128。只在前后读写同一孔或重复写同一孔时插入 `B;`。未声明的物理依赖、混匀或孵育需拆分方法，不能靠重排推断。
- 只有 `--multi-dispense` 且同源同槽、同目标架、同液类、每一项都明确 `"liquid":"water"` 与 `"clean_empty":true` 时才可合并。一次吸取对应多次同通道分配，随后 `W;`。软件不能确认孔内实物，需现场确认清水、空孔和无接触风险。核实载体把 `W;` 配成换头。
- 示例的 8 个 50 µL 目标由 8 支转为预计 1 支。检查 `estimated_tips`、`min_step_ul`、`max_step_ul`、`warnings`。1000 µL 吸头配小于 20 µL 步骤会告警，分配量和合并后的吸取量都参与统计。
- 候选 GWL 不会运行。`fluent_run.py` 从中文重新生成自己的文件，不接受候选文件作为输入。多通道路径需在单独的载体副本中核对数字孔位、掩码、吸头、液类、Z 高度及每一行的实际动作。通过本次原厂仿真后再评估真机。
