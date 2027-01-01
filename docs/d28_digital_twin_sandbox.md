# D28 数字孪生沙盒

**用浏览器查看动作、坐标和证据。** 公开版只读取 9 份脱敏样本，不连接设备。浏览器使用程序生成的三维模型，所有依赖随仓库提供。

## 启动

在仓库根目录运行以下命令。需要 Python 3.10+ 和支持 WebGL 2 的浏览器。

```sh
python3 -m metabiofab_d28.sandbox.serve --root . --public-safe --port 8780
```

打开 [沙盒首页](http://127.0.0.1:8780/sandbox/index.html)。拖动时间轴、按空格播放或暂停，用左右方向键逐步定位。若 WebGL 不可用，二维示意图无法验证三维关节位置。

| 模式 | 可直接打开的例子 | 如何解读 |
|---|---|---|
| A · 自然语言 | [480](http://127.0.0.1:8780/sandbox/index.html?mode=nl&model=480) · [780](http://127.0.0.1:8780/sandbox/index.html?mode=nl&model=780) · [1080](http://127.0.0.1:8780/sandbox/index.html?mode=nl&model=1080) | 按规则编排动作，驱动可见关节。无设备指令，不能据此判定可执行。 |
| B · 实验回放 | [M2 清水](http://127.0.0.1:8780/sandbox/index.html?mode=replay&ds=m2&t=8&pause=1) · [M3 墨水](http://127.0.0.1:8780/sandbox/index.html?mode=replay&ds=m3&t=8&pause=1) · [空板整岛](http://127.0.0.1:8780/sandbox/index.html?mode=replay&ds=island) | 仅 780 有整岛实录。按工作单、审计时间和事件记录重建动作，镜头中没有现场视频。 |
| C · 原厂仿真 | [Copy 3](http://127.0.0.1:8780/sandbox/index.html?mode=oem&track=780_copy3&t=39.043&pause=1) · [480](http://127.0.0.1:8780/sandbox/index.html?mode=oem&track=480) · [1080](http://127.0.0.1:8780/sandbox/index.html?mode=oem&track=1080) · [历史 GUV](http://127.0.0.1:8780/sandbox/index.html?mode=oem&track=780_guv) | 播放 FluentControl 的原厂 `-sim` 轨迹。可查动作、规划点、完成回报、警告和对应的 InfoPad。 |

## 三种机身

[Tecan 官方产品页](https://www.tecan.com/fluent-automated-workstation)列出 Fluent 480、780、1080，无 580 型号。仓内机身、行程和关节参数由 [specs.py](../metabiofab_d28/fluent_family/specs.py) 统一定义，[chassis.py](../metabiofab_d28/sandbox/chassis.py) 直接引用。下表为本项目参考配置。

| 型号 | 机身宽度 mm | 标称 X 行程 mm | 前排格数 | 参考机械臂 |
|---|---:|---:|---:|---|
| 480 | 1150 | 932 | 32，推定 | FCA、RGA |
| 780 | 1650 | 1432 | 52 | FCA、MCA96、RGA |
| 1080 | 2150 | 1932 | 72 | FCA、MCA96、RGA |

行程不能用来推断某一只机械臂的可达范围。480 和 1080 采用各自的原厂轨迹，耗材和板位示意不能用于定位。原始记录出现 MCA384 时，页面仅画出它的工具点，不将其套到 MCA96 上。

## Copy 3 的 0.305 mm 怎么算

从 780 Copy 3 的 FCA 第 8 通道取数。按每条记录中的通道间距和该通道独立的 Z 值换算吸头坐标，保留原始轴坐标。用取头位、液槽和目标板的台面参考值逐点计算水平距离 `sqrt(ΔX² + ΔY²)`，没有做拟合或把轨迹吸附到孔心。

- 三处站位原点差为 0 mm。144 个接近点的偏移为 `(-0.12, +0.27)` 或 `(-0.12, +0.28)` mm，最大径向偏差 **0.304631 mm**，约 **0.305 mm**。
- 首孔 A1 的参考 XY 为 `(934.85, 212.50)` mm，仿真吸头为 `(934.73, 212.78)` mm。在 39.043 秒处可查看对应动作。
- 结果只覆盖水平对齐。液槽深度为仿真近似，板材质待核，废料槽开口不计入孔位偏差，净空未独立验证。没有验证真机精度、Z 高度、动态避碰或实际交付液量。

模式 C 按每只臂的完成回报时钟播放，回报之间连续插值。只有规划终点、没有到达回报时，保留“未确认”状态。Copy 3 的 MCA384 在 5.992 秒回报 X 为 313.63 mm，7.301 秒回报 557.25 mm。两者之间的 243.62 mm 是两次回报的位置差，不能解释为定位误差。

## 四条轨迹与警告

四次工作单采集区间均为 `PASSED_WITH_WARNINGS`，区间内错误计数为 0。下表的体积是指令量。“完成位置”包含运动过程中的回报，不等于已完成的规划数。

| 轨迹 | 规划段 | 路径点 | 完成位置 | 孔数 | 排液指令合计 µL | 警告 |
|---|---:|---:|---:|---:|---:|---:|
| 780 Copy 3 | 39 | 131 | 215 | 8 | 800 | 118 |
| 480 | 19 | 68 | 119 | 4 | 400 | 100 |
| 1080 | 8 | 25 | 39 | 3 | 45 | 40 |
| 780 历史 GUV | 41 | 127 | 225 | 8 | 800 | 118 |

Copy 3 的 39 段规划中有 37 段能配对。历史 GUV 的耗材位置不同，不能沿用 Copy 3 的对齐结果。两条 780 轨迹分别使用 `780_copy3` 和 `780` 作为内部键，浏览器用 `780_guv` 选择后者。InfoPad 逐条核对轨迹与运行别名。1080 只有独立空闲快照，不能证明运行后面板无警告。1080 原收据统计 747 条日志和 31 条移液日志，重解析得到 750 条日志、15 个移液步骤和 8 段规划，口径分开保留。

**区间外另有异常。** 早先一次 780 启动失败，未开始方法，工作台发生变化。Copy 3 记录了恢复失败后的补救。当前 480、780 的工作台和方法核对相符，但数据库整体有变化。两者各有 1 对静态包围盒重叠。历史 GUV 另有自己的记录。这些情况不能由工作单区间的零错误抵消。

## 模式 B 的证据等级

这里的等级描述证据来源，和主仓的设备授权等级分开。

- **L1** 表示直接记录，如审计事件、本地工作单、界面读数或读板 XML。M2 收板 9.137 秒有审计记录，96 孔有数值。本地工作单没有与机上副本逐字核对。
- **L2** 表示推算或排程。M3 缺少收板原始事件日志，约 9 秒来自进度记录和静帧。余量 39 支来自运行前 80 支减去工作单 41 支，缺少运行后界面回读。M3 有 84 孔数值和 12 孔 OVER，超量程孔不填数值。
- **L3** 表示运动插值。缺少逐步日志时，动作时间按审计窗口分配，搬运过程参考空板时间比例。空板整岛记录有 58 个事件，没有执行 Fluent 加液。

## SHA-256 与碰撞检查的归属

780 几何比对共 44 项，38 项精确匹配，6 项保留差异。下表是历史报告中的核对范围。所列检查的 BVH 碰撞计数为 0，仅适用于当时检查的模型和姿态。

| 对象 | 源单机 SHA-256 前缀 | 成果 SHA-256 前缀 | 检查范围 |
|---|---|---|---|
| Round 8 单机 | `58ca6dd6` | 导出模型 `5c5c5471` | 200 帧、26 个交接位姿、360 帧驱动检查 |
| Round 8 临时整岛适配 | `58ca6dd6` | `2388f44c` | 699 帧，支脚加高 18.848 mm，X 基准调整 15.456 mm |
| Round 5 正式整岛 | `88eb61cc` | `341dd8b8` | 699 帧 |
| 历史实验回放 | `88eb61cc` | 沿用 `341dd8b8` | 49 步 × 4 个姿态，共 196 个姿态 |

**正式整岛尚未用 Round 8 重装。** [脱敏验证样本](../metabiofab_d28/sandbox/sample_data/oem_validation.json) 中的 `verification` 保存完整 SHA-256，校验器另存受审版本的完整摘要并核对归属。公开包不含原始模型、原始收据、录像或现场文件。重建会复核已发布明细和摘要的一致性，不能重新测量原始资产或证明文件来源。清单中的 `original_files_verified` 为 0。

## 只读边界与离线重建

`--public-safe` 只监听本机回环地址，启动时核对固定文件清单和整包摘要。允许 GET、HEAD。写请求返回 405。媒体路径、现场状态接口、目录列举及清单外文件不可访问。不能同时传入 `--state-file`。允许访问的接口包括 `/api/health`、`/api/assets`、`/api/runs`、`/api/runs/m3` 和 `/api/oem_validation`。顶部状态来自离线归档。

```sh
python3 -m metabiofab_d28.sandbox.build_sandbox --from-sample --out-dir sandbox
python3 -m metabiofab_d28.evidence.build_evidence_manifest
python3 tools/test_fluent_bridge.py
python3 -m unittest discover -s tools -p "test_*.py" -v
PYTHONPATH=. python3 -m pytest -v tests/
```

公开包测试需要 pytest。当 PATH 中有 Node.js 22.7+ 时，同一套测试还会执行前端采样与自然语言跨语言比对。原桥接脚本在缺少本机 profile 时会跳过现场配置检查。重建只用 [9 个紧凑样本](../metabiofab_d28/sandbox/sample_data/)，另生成清单与预设。改动静态资源后须重新核查发布内容与 `serve.py` 中的整包 SHA-256。该摘要可发现文件漂移，不能替代对代码本身的审核。

## 本地诊断工具

以下命令的文件参数均由使用者提供。工具会读取原始文件，诊断输出可能包含本地字段，应仅在本地保留。

```sh
python3 -m metabiofab_d28.fluent_tools.zeia_parser ARCHIVE --summary
python3 -m metabiofab_d28.fluent_tools.script_search ARCHIVE --command LoadWorklist --json
python3 -m metabiofab_d28.fluent_tools.log_diagnostics --ulf TRACE --audit CSV --json
python3 -m metabiofab_d28.fluent_tools.infopad_parser PANEL --json
```

[trajectory.py](../metabiofab_d28/fluent_tools/trajectory.py) 提供原生轨迹提取、通道换算与工作单交叉检查。[alignment.py](../metabiofab_d28/fluent_tools/alignment.py) 按命令顺序对照公开台面参考。台面检查只覆盖名称、尺寸、姿态与位置，不认证原厂模板身份。旧版 GUV 的复查入口仍限于该布局。

## 独立仿真客户端

网页服务没有调用此客户端的入口。默认不配置主机、账户、密钥或外部程序。离线核对一份自行导出的快照可用以下命令。

```sh
python3 -m metabiofab_d28.real_sync.fluent_oem_sim_client --snapshot FILE --mode sim --sim-config 1080_liqFCA_MCA_RGA.config
```

可选的 `--remote` 需要 Paramiko 和显式设置的 `FLUENT_SIM_HOST`、`FLUENT_SIM_USER`、`FLUENT_SIM_KEY`。主机示例为 `sim-host.example` 或 `192.0.2.10`。可用 `FLUENT_BLOCKED_REAL_HOSTS` 指定阻止列表，例如 `198.51.100.10`。阻止列表优先，解析地址也要核对。SFTP 只读取账号目录中的 `fluent-sim-snapshot.json`，未知主机密钥会被拒绝。快照核对只适用于记录瞬间。

`read-infopad` 和 `run-sim` 只接受显式配置的、受信任的本地仿真适配器，路径由 `--adapter` 或 `FLUENT_SIM_ADAPTER` 提供。运行方法还须明确 `--method`。公开包不提供现场部署脚本。适配器必须在执行时再次核对进程、配置和仿真状态，并在连接中断或租约到期时自行恢复。

每次调用通过标准输入和输出交换一个 JSON 对象。请求含 `operation`、`mode=sim`，响应须有 `ok=true`。先以 `probe` 核对唯一交互进程的精确 `-sim` 参数、界面 `Simulated`、目标预设、配置摘要、空闲状态及完整 InfoPad。执行时绑定 PID 和配置摘要，之后再次核对，方法运行还要求对应的 AuditTrail 起止记录。

共享工作台默认禁止切换。只有从 1080 切至 480 或 780 的隔离副本，且明确给出 `--allow-shared-workspace-switch`，才允许在单个共享工作台的条件下请求切换。库存不明会被拒绝。切换按 `backup`、`switch-copy`、执行、`restore`、`probe` 顺序检查，要求备份保留且恢复后目录、配置和工作单摘要一致。详见[合成测试](../tests/test_oem_sim.py)。这里的测试不执行原厂软件，也不接触真实设备。

Three.js 和 OrbitControls 的版权及使用条件见 [第三方声明](../THIRD_PARTY_NOTICES.md) 和 [MIT 许可全文](../licenses/three-MIT.txt)。
