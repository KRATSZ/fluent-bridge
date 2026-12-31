# 真机接入步骤

本仓库只做控制桥。你需要在 **已安装 FluentControl、连接真机** 的 Windows 主机上准备方法、台面 JSON 和 profile。
当前验证范围是 **单通道 LiHa/FCA + Load Worklist**；其他机械臂和模块需另建载体。

## 1. 准备载体方法

在 FluentControl 里建一个只做“加载并执行工作单”的方法。新建脚本，按顺序放入：

1. **`Load Worklist`**
2. **`Execute Worklist`**

关键设置：

- Worklist Path 指向你的 `.gwl`（建议放在 `C:\ProgramData\Tecan\VisionX\Worklists\`）。
- 勾选 **GWL file uses Well Index Numbers**（对应脚本里的 `UseLegacyGwlFileFormat=True`）。
  桥接会检查这个值；否则拒绝运行。
- 用数字孔位工作单；`Ignore GWL file content until Run` 保持不勾选，方便提前校验。
- `Tip Selection` 选实际要用的通道。先做单通道，只选一个。
- `Get Tips` 的 DiTi 类型、箱位，以及 `Drop DiTis` / `Empty Tips` 的废液位置，要和实际台面一致。
- `If Labware not found` 设为 **StopWithError**，缺耗材时直接失败。
- 保存方法并确认它绑定在你要使用的那个工作区上。

桥接会自动从载体脚本读取 `<WorklistPath>`，并检查：
`LoadWorklistStatementData`、`ExecuteWorklistStatementData`、`UseLegacyGwlFileFormat=True`，
以及工作区与台面 JSON 是否一致。方法重名时桥接会拒绝猜测。

## 2. 导出台面 JSON

```powershell
# 明确指定载体方法绑定的工作区（推荐）
python servers\fluent-mcp\core\worktable.py "C:\ProgramData\Tecan\VisionX\DataBase\SystemSpecific\Worktable\Workspaces\<workspace>.xwsp" out\my_worktable.json

# 也可以让工具自动选；运行/仿真时可能选到 RuntimeWorkspace，务必核对下面的 workspace_name
python servers\fluent-mcp\core\worktable.py auto out\my_worktable.json
```

输出 JSON 里的 `meta.workspace_name` 要和载体方法绑定的工作区一致。台面 JSON 属于本地数据，不要提交到 Git。

## 3. 配置 profile

```powershell
if (!(Test-Path tools/fluent_bridge/profiles.local.json)) { Copy-Item tools/fluent_bridge/profiles.example.json tools/fluent_bridge/profiles.local.json }
```

编辑副本：

```json
{
  "default": "my_fluent",
  "profiles": {
    "my_fluent": {
      "deck": "out/my_worktable.json",
      "method": "YOUR_CARRIER_METHOD",
      "expected_script": "YOUR_REVIEWED_SCRIPT_NAME",
      "expected_script_guid": "YOUR_REVIEWED_SCRIPT_GUID",
      "mode": "sim",
      "default_liquid_class": "Water Free Single_50ul_NoLLD",
      "smoke_tests": [
        {
          "name": "water_50ul",
          "text": "从 YOUR_SOURCE[001] 取 50 µL 到 YOUR_DEST[001] 的 A1，1 通道",
          "volume_ul": 50.0,
          "source": "YOUR_SOURCE[001]",
          "dest": "YOUR_DEST[001]"
        }
      ]
    }
  }
}
```

`profiles.local.json` 已加入 `.gitignore`。`smoke_tests` 是 `tools/test_fluent_bridge_live.py` 使用的仿真检查配方。`default_liquid_class` 写入 GWL 第 8 列，可用 `--liquid-class` 临时覆盖；非导电吸头必须填本机已核实关闭 cLLD 的液类（如 `Water Free Single_50ul_NoLLD`），缺失时生成直接拒绝，不会回退 `Water Free Single`。

从独立审阅过的脚本和方法记录中核对 `expected_script`（脚本自身的 ObjectName）和 `expected_script_guid`（方法 Script 引用的 Guid，与脚本文件名去掉扩展名一致）。不要把刚发现的未知绑定直接设为可信值。缺字段只允许预览，不一致时连预览也会停止。变更后必须重新预览。

## 4. 原厂仿真

本分支仅开放预览和仿真。确认仪器为 Simulated、应用为 EditMode 且没有未决任务。按[常驻服务说明](api_v2.md)核对上轮终态、启动宿主和提交预览。请保持交互桌面和 FluentControl 常开。仿真可能影响吸头计数，后续真机验收前需重新核实实物。

## 5. 验收与边界

查看当次运行目录的 `inputs.json`、`evidence.json` 和 `result.json`。按[验收说明](api_v2.md#执行与验收)复核方法、工作单、模式、状态、弹窗和增量审计。此路径没有接入机械臂、回零或洗站。真机验收和后续闭环须另按 [L1/L2/L3](../AGENTS.md) 执行。
