---
name: biofoundry-fluent-synpan-loop
description: Plan, run and verify FluentControl API V2 worklists and Synpan plate handoffs. Use for offline previews, raw absorbance XML checks and reader recovery. Use L1 for first runs, L2 for an authorized validated loop and L3 for human decisions.
---

# Fluent 与星磐闭环

两台主机各用本机授权会话，从仓库根目录运行。按 [README](../../README.md) 配置，站点值只放 `*.local.json`，证据只放 `out/`。星磐在线预演也会选岛，独占会话。只校验 XML 可直接看第 4 步。

## 有序放权

**L1 首跑或观察**　新台面、新方法、新液类每步先 dry-run，真机单步确认。清水闭环通过一次后可升 L2。没有实验授权只做预演。

**L2 日常默认**　一次实验总授权覆盖整条已验证闭环。方法已通过原厂仿真、工艺已冻结、初始台面已核实后，AI 连续完成约定轮次，无需逐步请示。

**L3 四条红线**　命中即停，只请示三行，分别写当前状态、推荐与备选方案、最坏后果。

1. 挂头重初始化（`VX_APPFR_010_006`、`FCA_DEVAX_001_075`）。
2. 未确认换满盒就清空吸头计数。拦截 `Reset all`、`Reset`、`VX_APPFR_011_003` 选 `No` 及其他 `fresh DiTis` 确认。
3. 未知或未标定坐标移动，机械或硬件运动故障强制复位或跳步。多步报错、混合或未知故障也不得自动跳步。
4. 删除或覆盖原厂配置、固件操作、恢复出厂设置，或正文不可读时盲点。正文不全始终禁止点击。

## 执行顺序

1. **检查 Fluent**　核对模式、初始化、门、板位、吸头、本机原厂帮助和日志。按 [弹窗与动作后检查](../../PROMPT.md#弹窗与动作后检查) 采集前后快照。正文完整、目标按钮唯一且 `guard.py` 返回 `ALLOW` 和 `L2_AUTO_ALLOW` 时，组件启动点 `OK`，TouchTools 核实余量后点 `Ok`，`VX_APPFR_011_003` 点 `Yes` 保留计数。工具只判定。进程退出、换 PID 或出现 `Error` 均为 `FAILED`。
2. **移液和搬板**　`python tools/fluent_run.py "$text" --profile my_fluent --dry-run --json` 预览。按[常驻服务说明](../../docs/api_v2.md)固定预览并启动宿主，用 `--mode sim` 替换 `--dry-run` 做原厂仿真。核实回到 EditMode、新增审计含 `LoadWorklist` 和 `Run finished successfully.` 且无 Error/Fatal。本分支未开放真机，禁止回退到旧驱动。多通道候选另行仿真，见 [提速指南](references/SPEEDUP_GUIDE.md)。
3. **交给星磐**　实物已到 `3-1`、`4-1` 空、机械臂已退出，L2 执行 `python tools/synpan_run.py run --execute --auto-sync --json`。选岛并核对冻结工艺，登记还在 `4-1` 且 `3-1` 空时才同步，确认 `resourcePosition` 占位后下单、轮询并校验 XML。预演去掉 `--execute`。
4. **验收和回板**　检查本次 `cycle-ledger.json` 和 `report.json`。任务 8、设备 free、零运行和预留、板在 `4-1` 且实物相符后交还 Fluent 回板。离线复核用 `python tools/synpan_run.py verify-xml "$xml" --task-name "$name" --since-ns "$since" --json`。核对任务、波长、Cycle、空 Errors/Warnings、历史哈希和 96/96 Measured。只有有效读数才能离线反算下一轮配方并继续。缺本次证据只报“已修改未验证”。
5. **异常分支**　超时查账本，禁止重发。仅当唯一读板报错步骤的 `stepInfo` 明确是 `FormatException`、`输入字符串的格式不正确` 或 `OVER` 等纯解析异常，L2 可用 `python tools/synpan_run.py recover-skip --task-id "$task" --auto-known-parse-error --execute --json` 一次退板。复核第 4 步的板位与设备。最终报告写明异常、饱和孔和 `measurement_verified=false`，停止用该读数反算。其他情况按 [故障恢复](references/PITFALLS_AND_RECOVERY.md) 处理。
