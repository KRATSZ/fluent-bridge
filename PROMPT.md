# Fluent + 星磐实战速查

根目录执行。规则 [AGENTS.md](AGENTS.md) · 配置 [README.md](README.md) · 常驻 [api_v2.md](docs/api_v2.md) · 闭环 [SKILL.md](skills/biofoundry-fluent-synpan-loop/SKILL.md)。

## Fluent
```powershell
python tools/fluent_run.py --start-sim --json          # 一键开仿真
python tools/fluent_host.py                            # 常驻 V2，同交互桌面开一次；--mode auto|sim|real
$q = "从墨水槽取 50 µL 到 96 孔板 A1"
python tools/fluent_run.py "$q" --dry-run --json       # 预览
python tools/fluent_run.py "$q" --mode sim --json      # 仿真，产出 sim_verified.json
python tools/fluent_run.py --from-sim <sim_run_dir> --mode real --json  # 真机复用
python tools/fluent_run.py "$q" --mode real --json     # 直接真机
python tools/fluent_run.py --transfers <json> [--multi-dispense] --mode sim --json
python tools/fluent_run.py --run-method Demo_Return_Plate --mode sim --json
python tools/fluent_run.py --switch-mode sim|real --json  # 免重启热切模式（宿主优先，未运行回退 switch_mode.ps1）
python tools/fluent_run.py "$q" --mode real --auto-touchtools-ok --json  # 自动安全过 TouchTools Ok（仅唯一 ALLOW 含 tips 点一次）
python tools/fluent_run.py --status --json             # 另有 --list-methods / --pause / --resume / --stop / --clear-pending
python tools/camera_snap.py --zoom --json              # 双摄抓帧看台面/交接位（只读单帧；配置 tools/camera.local.json）
```
`--auto-touchtools-ok` 默认关闭；仅非 dry-run 的 text/from-sim/transfers/run-method 生效，红线/Reset/不可读正文坚决不点。

## 弹窗与动作后检查
```powershell
python tools/fluent_bridge/guard.py --print-status-ps | Set-Content out/status.ps1 -Encoding UTF8
& ./out/status.ps1 | Set-Content out/before.json -Encoding UTF8
python tools/fluent_bridge/guard.py --click-button "OK" --snapshot out/before.json  # 自动红线检查；可 --live
python tools/fluent_bridge/guard.py --before out/before.json --after out/after.json --sim-evidence "$evidence"
```
正文完整、按钮唯一且 guard 允许才点；正文不可读/乱码禁点。红线见 [AGENTS.md](AGENTS.md)。

## 星磐（星磐主机）
```powershell
python tools/synpan_run.py status --json
python tools/synpan_run.py run --execute --auto-sync --json
python tools/synpan_run.py recover-skip --task-id "$task" --auto-known-parse-error --execute --json
python tools/synpan_run.py verify-xml "$xml" --task-name "$name" --json
```
仅唯一读板步骤 `stepInfo` 为纯解析错（`FormatException`/`输入字符串的格式不正确`/`OVER`）才自动退板，`measurement_verified=false`；超时查账本，禁止重发或跳步。

代码图谱：`.\.venv\Scripts\code-review-graph.exe search / query / impact / architecture / update`；历史复盘：`python tools/bridge_review.py check|review|timings --json`。

反馈 ≤4 行：动作与模式 / 结果与耗时 / 关键证据或告警 / 下一步。`*.local.json`、`out/` 不提交。
