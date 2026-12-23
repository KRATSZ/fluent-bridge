# fluent-bridge

**受控中文 → FluentControl 工作单 → 真机/仿真执行 → 审计回读。**

这是给已经有 **FluentControl + 真机 + 能执行命令的 AI/终端** 的实验室用的薄控制层。
软件、仪器、授权、台面数据和方法模板都在你自己的环境里；本仓库只包含控制桥、最少的工作单内核、配置示例和 AI 提示词。

## 需要你自备

- Windows 主机，已安装并授权 FluentControl（开发验证版本 3.7.12）。
- 仪器连接正常；运行前由人启动 FluentControl、切到 **real** 模式并进入 `EditMode`。
- 一个 **载体方法**：脚本里同时有 `Load Worklist` + `Execute Worklist`，见 [真机接入文档](docs/real_machine_onboarding.md)。
- 一份从同一工作区导出的台面 JSON（下面有导出命令）。
- 运行 AI 时，AI 需要能在台主机上执行命令；本仓库不包含聊天界面或远程执行服务。
- Python 3.10+（只用标准库，不需要 pip 安装依赖）。
- Windows PowerShell 5.1（Windows 自带；桥接脚本通过它调用 FluentControl API/UI）。

本仓库不含 FluentControl、Tecan 的 DLL/工作区/方法模板、账号凭据或原厂资产。
本桥接也不处理登录窗口：请先把软件带到 `EditMode` 再调用命令。

## 快速开始

```powershell
# 1. 导出台面 JSON（建议传载体方法绑定的那份 .xwsp）
python servers\fluent-mcp\core\worktable.py "C:\ProgramData\Tecan\VisionX\DataBase\SystemSpecific\Worktable\Workspaces\<workspace>.xwsp" out\my_worktable.json

# 2. 复制配置并填写自己的 deck、载体方法、自检配方
copy tools\fluent_bridge\profiles.example.json tools\fluent_bridge\profiles.local.json
```

`profiles.local.json` 里的 `deck` 填第 1 步的 JSON，`method` 填载体方法名。先用仿真验证：

> 也可以把参数换成 `auto` 让工具自动选工作区，但运行/仿真时可能选中 `RuntimeWorkspace`；
> 用 `auto` 时请检查 JSON 里的 `meta.workspace_name` 是否和载体方法绑定的工作区一致。

```powershell
# 只生成/校验工作单，不运行软件
python tools\fluent_run.py "从 YOUR_SOURCE[001] 取 10 µL 到 YOUR_DEST[001] 的 A1，1 通道" --profile my_fluent --dry-run

# 仿真运行
python tools\fluent_run.py "从 YOUR_SOURCE[001] 取 10 µL 到 YOUR_DEST[001] 的 A1，1 通道" --profile my_fluent --mode sim

# 真机最小实验（软件必须已在 real + EditMode；首次用清水、10 µL、人工在场）
python tools\fluent_run.py "从 YOUR_SOURCE[001] 取 10 µL 到 YOUR_DEST[001] 的 A1，1 通道" --profile my_fluent --mode real --json
```

`--profile` 的名字可自己取，`YOUR_SOURCE[001]` / `YOUR_DEST[001]` 必须换成你台面 JSON 里的真实实例名。
完整设置和验收步骤见 [docs/real_machine_onboarding.md](docs/real_machine_onboarding.md)。

## 给 AI 用

把 [PROMPT.md](PROMPT.md) 作为系统/操作提示词交给能执行命令的 AI，并把本仓库、FluentControl 主机和实际 profile 交给它。
AI 只调用 `tools\fluent_run.py`，不需要自己点击 FluentControl 界面。

## 当前支持范围

- 单通道、LiHa/FCA、通过载体方法执行 `Load Worklist`。
- 正常状态从 `EditMode` 到 `RunModeRunFinished` 再回 `EditMode`，证据写入 `out\fluent_bridge\<时间戳>\`。
- MCA96/MCA384、RGA/夹爪、初始化/回零、洗站和其他模块尚未接入；要扩展时先建对应载体方法和 profile，再验证。
- UI 驱动依赖 FluentControl 3.7.12 英文界面的元素名，其他版本/语言包需要重新核对。

## 自检

```powershell
python tools\test_fluent_bridge.py        # 离线；没有配置时跳过本机部分并返回 0
python tools\test_fluent_bridge_live.py   # 仅仿真；按 profile 的 smoke_tests 顺序运行
```

## 授权

MIT License，见 [LICENSE](LICENSE)。第三方声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
