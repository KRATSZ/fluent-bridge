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
      "mode": "sim",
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

`profiles.local.json` 已加入 `.gitignore`。`smoke_tests` 是 `tools/test_fluent_bridge_live.py` 使用的仿真检查配方。

## 4. 软件状态

- 在 Windows 主机上启动 FluentControl，并进入 `EditMode`。
- 真机运行前，由人把仪器连接好并切到 **real** 模式。
- 本桥接不会自动启动 real 模式，也不会处理登录窗口；请先完成登录/进入主界面。
- 保持 Windows 处于已登录、桌面未锁定的交互会话，界面自动化依赖这一点。
- 仿真模式下桥接可以自动启动 FluentControl；真机模式要求软件已经开着。

## 5. 先预演，再原厂仿真，最后才是真机

```powershell
# 只生成并检查工作单，不按 Run
python tools\fluent_run.py "从 YOUR_SOURCE[001] 取 50 µL 到 YOUR_DEST[001] 的 A1，1 通道" --profile my_fluent --dry-run

# 核对工作单和参数后在原厂仿真模式执行
python tools\fluent_run.py "从 YOUR_SOURCE[001] 取 50 µL 到 YOUR_DEST[001] 的 A1，1 通道" --profile my_fluent --mode sim --json
```

先按 [弹窗与动作后检查](../PROMPT.md#弹窗与动作后检查) 采集快照。确认本站允许示例体积，且同一方法和工作单已通过本次原厂仿真。按 [L1 首跑约定](../AGENTS.md) 逐项核实，清水闭环通过一次后可升 L2。

- 源/目标耗材实例名与台面一致；体积、孔位、通道数正确。
- 源槽/源板有足够液体，目标孔不会溢出。
- 枪头盒类型、盒位和余量正确，废液槽位置正确。
- FluentControl 已连接真机、在 real 模式和 `EditMode`，当前没有别的运行或准备任务。
- 急停位置清楚，先从小体积水转移开始。

经操作员确认后，按 [README](../README.md) 单独运行 `--mode real` 命令。仿真可能影响运行工作区的吸头计数，切换真机前重新核实实物。

## 6. 验收证据

每次运行写入 `out\fluent_bridge\<时间戳>\`。主要看：

- `result.json`：桥接结果摘要；成功时 `ok=true`。
- `evidence.json`：
  - `run_clicked`：是否真正点击了 Run；
  - `run_finished` 和 `final_state`：是否到达 `RunModeRunFinished`；
  - `states` / `state_sequence`：是否从 `EditMode` 开始并回到 `EditMode`；
  - `audit_new_lines`：应包含 `LoadWorklist` 和执行状态；
  - `run_finished_with_warnings`：完成但有警告。
- `prepare_call.log`、`driver.log`：准备和驱动阶段日志。
- 失败时看 `stage`、`error` 以及对应运行目录。桥接不会自动重试真机命令。

旧驱动可能自动选择 Recovery Point 的 `Keep Previous`。若有未处置的恢复点，先停下核查。独立 `guard.py` 不会拦截驱动内部按钮。出现 `Error`、`SystemSW` 退出或重启时，即使生成回执也要判 `FAILED`。

## 7. 当前边界

- 只支持单通道 LiHa/FCA 的 `Load Worklist` 执行；MCA96/MCA384、RGA/夹爪、初始化/回零、洗站等动作尚未接入。
- UI 驱动依赖 FluentControl 3.7.12 英文界面的元素名；其他版本或语言包需要重新核对。
- 第一次接入真机时，建议按 [README](../README.md) 的 `--dry-run` 和最小水转移顺序逐项验收。
