# Fluent API V2 常驻仿真服务

本分支开放 L1 预览和原厂仿真，尚未完成现场仿真验收。禁止从旧驱动回退执行。FluentControl 由操作员保持常开，服务与它使用同一交互会话。服务不登录、不切模式、不初始化、不清计数、不复位。每次只接收与已核对预览完全一致的仿真任务。

## 接入

1. 在 Fluent 主机核实上轮已结束，处理完所有警报且没有其他控制方。出现挂头、恢复提示或缺少上轮终态时，先按现场规程核实。只在确认仪器为 Simulated 且应用为 EditMode 后启动。SSH 服务会话不能运行此宿主。
2. 按[接入说明](real_machine_onboarding.md)配置本地 profile。核对载体、脚本、工作区和耗材。透明非导电吸头沿用现场已核实关闭 cLLD 的液类副本。本工具不修改液类。方法文件的摘要不覆盖外部液类定义。
3. 用 x64 Windows PowerShell 5.1 在仓库根目录做编译检查和预览。以下使用本地配置中首条已审阅的清水测试。

```powershell
powershell.exe -NoProfile -File tools/fluent_bridge/api_worker.ps1 -CheckOnly
$profile = (Get-Content tools/fluent_bridge/profiles.local.json -Raw -Encoding UTF8 | ConvertFrom-Json).profiles.my_fluent
$text = $profile.smoke_tests[0].text
python tools/fluent_run.py "$text" --profile my_fluent --mode sim --dry-run --json
```

`-CheckOnly` 只编译和检查候选按钮，不创建原厂客户端。核对预览的工作单和方法后，在同一桌面的另一个终端启动服务。保留第一个终端的 `$text`。

```powershell
$preview = Read-Host '刚才成功预览的 run_dir'
python tools/fluent_host.py --preview "$preview"
```

看到 `API V2 ready` 后，回到第一个终端，只发一次。

```powershell
python tools/fluent_run.py "$text" --profile my_fluent --mode sim --json
```

仅在空闲时用 Ctrl+C 退出。服务绑定本机回环，发现文件和随机会话密钥保存在 `out/fluent_bridge/session.local.json`。限制目录访问权限，不转发端口，不共享登录会话。客户端只提交本轮目录名。服务重新检查本地 profile、方法、脚本、台面及工作单摘要。更换计划时先核实空闲，重新预览并重启宿主，FluentControl 保持常开。

## 执行与验收

- `ApiSession.cs` 使用现场 DLL 文件版本 `3.1.11000.57898` 的 RuntimeController。动作只调用 PrepareMethod、RunMethod、CloseMethod。每 100 毫秒轮询一次，只有准备态和 IsReady 同时成立才允许启动。V2 没有暴露仪器模式读接口，因此独立只读核对 InstrumentStatusLbl。无法唯一确认 Simulated 时拒绝执行。
- CommonErrorDialog 通过同步引用参数处理。默认不代答。仅在独立仿真已验证索引从零开始、正文与代码样本逐字一致且已获相应授权后，才考虑在本地 profile 启用 `verified_zero_based_stored_tips`。候选仅限 `VX_APPFR_011_003` 的唯一 Yes。重复弹窗、其他提示、未知按钮和不完整正文均停止，原厂保留人工处理权。未证实 TouchTools 或启动提示都能通过该事件收到。
- 核对 `evidence.json` 中 `driver=api-v2`、`run_requests=1`、`run_clicked=false`、完成态和返回 EditMode。单独的请求标记只表示发送意图。还需本轮新增审计按顺序记录目标方法 Running、指定源文件 LoadWorklist、成功终态且无警告或错误。审计轮转或格式不符时人工核对。
- `timings_ms.dispatch` 从宿主开始处理到请求 RunMethod 前，含准备等待。另看 `run`、`close` 调用耗时和 `total`。它们不含客户端生成工作单和首次编译。两秒目标需在同一份预览、常驻连接下记录实际样本，单列弹窗和机械时间。
- 超时、未处理弹窗、断线、PID 变化或审计失败时，检查本轮 `evidence.json`、`out/fluent_bridge/worker.log`、`pending.local.json` 和原厂记录。服务拒绝继续。保留现场，禁止重发。仅在现场确认任务已结束、旧宿主已退出后，人工归档残留的会话文件和未决记录。不要删除原厂审计或修改签名。

## 后续验证

第一次仿真先验证回调正文、按钮顺序、状态迁移和加载文件，未通过前保持真机关闭。第三阶段仅确认 DLL 暴露 IExecutionChannel.ExecuteCommand 以及原厂帮助要求宿主方法创建通道。现有证据不能证明支持直接吸排液、换头或跨轮保持。未发送通道命令。
