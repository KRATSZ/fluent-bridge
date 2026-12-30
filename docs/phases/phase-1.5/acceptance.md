# Phase 1.5 验收记录

**2026-12-30，V15-07 独立审查不放行。** `codex/fluent-v2-validation`，HEAD `a78b94b` 加工作区。依据[总计划](../../development_plan.md#phase-1-与-15--完成-v2-验收)与[常驻服务说明](../../api_v2.md)。三轮清水仿真通过桥接验收，下发性能未达标，现场适配问题未关闭。未执行真机、星磐或旧 UI 驱动。历史失败与未决记录保留。

## 本轮离线开发与独立复验

| 编号 | 判定 | 覆盖和证据 |
|---|---|---|
| V15-01、01D | 独立复验通过 | 原 91 例和人工回执 38 例符合预期。超窗假进程只收到 check、prepare 和 poll，等时 UTC 正例通过。完整 guard 拒绝乱序、混用和快照错绑。见 `out/tests/p15-receipts/` 下 `manual.json`、`probe.json` 及整合复跑 |
| V15-02 | 修复后独立复验通过 | 初查 36 例发现 10 个缺口。guard 拦截并存或选中的 Error、致命异常、混合清零正文和无 PID。会话拦截模拟标识改变、断线、关闭、未知审计类型和准备期间其他活动。复验 36/36，连接异常与 ACK 另测 7/7。见 `p15-receipts/failures-before.json`、`p15-review/failures-final.json`、`p15-receipts/disconnect-accepted.json`。现场没有主动注入崩溃或断线 |
| V15-03 | 修复后独立复验通过 | 拒绝多余空工作单路径、歧义工作区、无效时长与乱序状态。计时须过完整 guard，同预览、常驻标识、PID、模式和输入，独立快照区间不得重叠。复核禁网络和子进程，历史字节和修改时间未变。32/32，含 20 个逆序合成样本的最近秩统计。见 `p15-receipts/review-before.json`、`review-accepted.json` |
| V15-04 | 已修复 | 测试限时 10 ms 小于开发机单调钟分辨率 15.625 ms。自然复现 2/100，注入延迟失败 10/10。仅在星磐测试中使用可控时钟，补持续未完成的超时反例。修复后 100+10 次通过。见 `p15-regression/before-clock.json`、`after-clock.json`。计时夹具另固定合成时间线，拒绝全零总时长 |
| V15-05A | 离线与原厂通过 | 保留轮询原序列。自动结束须以同一 PID、方法、时间窗、原厂迁移和审计交叉证明，禁止再发 Close。独立复验先发现布尔 false 冒充数值 0，修复后 38/38，含 565 ms 正例及缺证、乱序、警告反例。见 `p15-regression/auto-final.json` |
| V15-05B | 离线与原厂通过 | Windows 主窗口句柄可能属于 TouchTools。按 PID 和精确标题查找唯一可见 FluentControl，复核唯一模式标签。独立 C# 替身测试窗口 11/11、静态规则 19/19，注入时钟 7/7，见 `p15-review/v15-05B-*.log` |

上述短索引均相对本机 `out/tests/`。初期并行整合时曾出现接口参数不同步、计时夹具未更新及零时长导致的失败。保留早期记录，最终以完整同版复跑为准。

**整合验证**　`python -X utf8 tools/bridge_review.py check --json` 在开发机与控制机各通过 125 项，开发机因无本机 profile 跳过配置自检，控制机无跳过。控制机用仅限进程的 RemoteSigned 运行本地已核对脚本，`api_worker.ps1 -CheckOnly` 编译通过，未更改持久策略。开发机 `python -X utf8 out/tests/p15-receipts/integrated.py` 的 204 例和复核单测 15 项通过，`python -X utf8 out/tests/p15-regression/auto.py` 38 例通过。独立核对发布包 37 个文件和源码一致。最终包及现场目录见本机 `out/handoffs/20261230T084549.127846Z.json`。

## V15-05 原厂仿真和适配

1. 本次第一版新预览经核对后独立提交一次。原厂审计和实际工作单正确，完成态 622 ms。TouchTools 成为 Windows 主窗口，桥接在完成检查时失败，guard 为 FAILED。确认原厂回编辑态后停止该宿主，保留未决记录，不计入性能。
2. V15-05B 修复后另建本地发布目录，编译、自检并重新生成已审阅的清水预览。独立 profile、脚本名和 GUID、工作区、各文件摘要及目标工作单均匹配。一个常驻连接上连续三轮各一次 Run。前后同一 Simulated 进程，均从 EditMode 经预检查、准备、吸头确认、等待、开始、Running、RunFinished 回到 EditMode。完成态持续 595、635、615 ms，均由本轮原厂迁移记录补证，未请求 Close。
3. 每轮 TouchTools 均单独读取完整正文，显示同一型号和逐轮递减的模拟余量。非空按钮依次为 Back、Ok、Reset all、Reset。仅在 guard 允许且重新验证模式、状态和唯一按钮后确认 Ok，未重置。三轮 V2 对话回调均为空，不能据此启用回调代答。未出现旧恢复提示。原厂审计成功且无警告，实际归档逐字节匹配预览，另有 64 个十六进制字符。完整 guard、review 各通过 3/3。结束后临时宿主和工作进程已停，临时任务已撤，仍为同一仿真进程。无实物验收。
4. **V15-05C 仍待核实。** 本机帮助、工作单、液类 XML 与原厂执行日志交叉核对。通道指定液类覆盖脚本默认，三轮均有 cLLD 检测和无法维持浸没深度的诊断警告。废弃物目标和吸头类型已从参数读回，实物规格及可达性未验。台面基准位置告警均指向目标板，静态工作区中对应 ID 唯一且与脚本位置一致，不能解释运行时告警。未见本轮清理错误，不能证明旧问题已解决。保持原厂配置不变。

## V15-06 性能与放行

同一新预览、同一常驻连接，3 个有效样本，0 个失败。上一版桥接失败另列，未合并。最近秩，单位 ms。样本少，P95 等于最大值。原始结果和分段核查见控制机本轮 `out/acceptance/` 的 `timings.json`、`metrics.json` 和 `diagnosis.json`。

| 区间 | P50 | P95 |
|---|---:|---:|
| check | 419.79 | 454.61 |
| prepare 调用 | 430.04 | 469.53 |
| prepare_wait | 1761.71 | 2065.34 |
| **dispatch** | **2795.77** | **3014.65** |
| run 调用 | 865.60 | 919.62 |
| run_wait | 28010.84 | 28672.65 |
| 吸头确认状态持续时间 | 15960.00 | 16717.00 |
| 原厂 Running 至完成 | 10196.00 | 10202.00 |
| Close 调用（自动返回，未发） | 0 | 0 |
| close_wait（含 complete） | 455.86 | 519.72 |
| audit | 63.82 | 68.11 |
| 宿主 total | 32216.08 | 32698.93 |
| 客户端启动至进入 execute | 773.88 | 907.42 |
| 整轮客户端墙钟 | 33165.36 | 33480.36 |

常驻冷启动约 1877 ms，新预览生成 743 ms，各测一次。客户端至 execute 包含启动、生成与宿主接收校验。现有 dispatch 从会话 execute 计时起点至调用 run 前，含检查和准备等待，不含更早的 resident.plan 和 run 内的原厂调用前复核。吸头确认在下发后，保留在原始等待中。区间重叠不相加。

**V15-07 独立复核不放行。** 独立审查人核对离线证据并按本轮摘要复算，现场原件由控制机本地复核。三次 dispatch 依次 3014.65、2640.80、2795.77 ms，均超过 2000 ms。原厂预检查到准备态分别占 1546、1308、1346 ms。最慢轮的 prepare_wait 单项已超过目标。只读窗口查询对照中，现有实现约 371–461 ms，原生 UIA 约 425–516 ms，未采用后者。保留唯一模式检查、审计与就绪要求。下一项 V15-06 需新的可验证提速依据，V15-05C 并行保留。不得按测试通过切换阶段。

## 早期验收记录（保留当时判定）

## V15-01A 至 C 独立离线复验

2026-12-30，`codex/fluent-v2-validation`，HEAD `a78b94b` 加已有改动，Python 3.12.10。下两节证据均在本机 `out/tests/v15-01-recheck-20261230-161136/`。先核对源码、夹具和原始标准，改动前重跑原审查脚本，按组别和用例名逐项比对初审失败项。新旧输出分开保存。

| 项目 | 复验结果及依据 |
|---|---|
| A | 假工作进程只写同名状态时，客户端失败、保留未决、guard 判 FAILED。仅替换归档与回执的唯一加载行也被拒。正常语句、UTC 起止边界和恢复原样的正例均通过。见 `unit.log` 的 `test_loadworklist_status_*` 及 `matrix.json` |
| B | 三项必需摘要逐项缺失、回执 11 个输入或路径字段逐项错配、3 个布尔与数字互换全部被 guard 和 review 拒绝。整目录复制正例通过。含 A 在内，完整 guard 子进程 3 个正例通过、64 个反例被拒 |
| C | `resident.plan` 读临时独立 profile，重算输入摘要后两个冲突名称均被拒，目标文件不变。仅 GUID 和大小写正例通过。见 `matrix.json` 的 plan 组及 `unit.log` 的 `test_ambiguous_reference_names_stop_preview_and_host` |

原 91 例符合预期，含原误放行 20 例。修复 D 前单测 105 项通过，缺本地 profile 跳过配置自检（`profile.log`）。归档一致性仍不能证明现场来源。

## V15-01D 人工选择回执与快照

**独立审查未通过。** 在上述版本用合成归档、完整 guard 和假工作进程另测 38 例，10 例不符合预期（`manual-before.json`）。其中 guard 误放行 8 例、误拒 1 例，另有假工作进程收到不应发出的 Run。新增仓库回归在修复前有 12 个失败断言或子用例（`before-tests.log`）。

| 范围 | 复现与影响 |
|---|---|
| 原厂回执时间 | 保持墙上时间不变，替换 XML 时区使答复超窗，guard 和假工作进程都接受。将合法答复等时转换为 UTC 却被拒。原因是 `recovery_receipt` 覆盖显式偏移 |
| 审计和选择 | 检查晚于 Running、答复及检查均晚于 Running、另附相反选择的回执，三者均被 review 和 guard 接受 |
| 快照 | 前快照追加缩进的第二个待恢复方法，同时更新内嵌副本。后快照分别换成仅含标题子串的文本、列表、大小写变化的恢复提示。四例均获 VERIFIED。独立后快照只交 guard 检查 |

**修复后开发自测通过，待新窗口独立复验。** 保留显式时区，仅无偏移的记录沿用现场时间。回执检查不能晚于 Running，兼容毫秒截断。拒绝混用两种回执和含糊的 TouchTools 正文。单测见 `tools/test_api_session.py` 的 `test_manual_previous_*` 和 `test_recovery_checked_before_single_run_and_rechecked_offline`。

- `python -X utf8 out/tests/v15-01-recheck-20261230-161136/manual.py` 退出 0。完整 guard 4 例 VERIFIED、31 例 MODIFIED_UNVERIFIED、2 例 FAILED。超窗假工作进程仅收到 check、prepare、poll。见 `manual-final.json`。
- `python -X utf8 out/tests/v15-01-20261230-152025/probe.py` 退出 0，91 例符合预期（`matrix-final.json`）。两份最终矩阵均含源码摘要。
- `python -X utf8 -m unittest discover -s tools -p "test_*.py" -v` 与 `python -X utf8 tools/bridge_review.py check --json` 各通过 108 项（`unit-final.log`、`check.json`），后者跳过本机 profile 配置自检。未连接控制机或启动仿真。V15-04 的历史失败及 V15-05、06 结论不变。

## 交接核对 · 2026-12-30

分支 `codex/fluent-v2-validation`，HEAD `a78b94b` 加未提交改动。核对本机 `out/releases/fluent-bridge-p15-a8155360c1f4/` 的发布包清单，所列 `tools/` 和 `servers/` 下 37 个文件与当前工作区摘要一致。`check.json` 记录 105 项通过及配置自检跳过，`matrix.json` 记录 91 例符合预期，所列源码摘要一致。控制机与现场证据索引见 `out/handoffs/20261230T080626.675465Z.json`。本次只核对既有记录，未重跑测试、连接控制机或进行独立验收。

## V15-01 修复后开发自测

2026-12-30，`codex/fluent-v2-validation`，HEAD `a78b94b` 加工作区改动，Python 3.12.10。**待新窗口按原标准独立复验。** 本机证据目录为 `out/tests/v15-01-fix-20261230-153301/`。原审查证据保留在下节索引中。

| 编号 | 修复与仓库回归用例（`tools/test_api_session.py`） |
|---|---|
| V15-01A | 按审计记录类型和内容共同核对顺序。`test_loadworklist_status_is_not_a_statement` 验证假工作进程只写同名状态时，客户端失败、只发一次、保留未决、guard 判 FAILED。`test_loadworklist_status_in_otherwise_successful_archive` 确认仅替换归档及回执审计行也无法通过 |
| V15-01B | `test_archive_requires_each_input_digest`、`test_receipt_must_match_inputs_paths_and_run_types` 和 `test_whole_archive_can_be_reviewed_elsewhere` 覆盖 17 项反例、摘要格式、策略类型、状态序列、整目录复制及异地同名文件错配。归档复核只核对摘要格式及副本一致性，无法证明原厂配置来源 |
| V15-01C | `test_ambiguous_reference_names_stop_preview_and_host` 验证方法或脚本引用含多个名称时，预览、宿主配置检查和快照均拒绝。仅 GUID 的方法引用仍通过 |

- 修复前测试夹具的 `self.fail` 遮蔽了 unittest 断言方法（`before.log`）。更名后，新增用例在旧实现上有 33 个失败断言或子用例（`before-assertions.log`），包括原反例和补充边界。
- `python -X utf8 out/tests/v15-01-20261230-152025/probe.py` 退出 0。最终源码摘要和逐例结果见 `final-matrix.json`。完整 guard 3 个正例通过、64 个反例被拒，独立临时配置 3 个正例通过、21 个反例被拒。原误放行的 20 例全部被拒。
- `python -X utf8 tools/test_fluent_bridge.py` 缺 profile 跳过配置自检（`profile.log`）。`python -X utf8 -m unittest discover -s tools -p "test_*.py" -v` 和 `python -X utf8 tools/bridge_review.py check --json` 各通过 102 项（`unit.log`、`check.json`）。V15-04 的偶发失败仍待定位。
- 开发机缺本地配置、默认方法库和运行中的 SystemSW。未启动原厂仿真，V15-05、V15-06 结论不变。

## V15-01 独立离线审查

2026-12-30，`codex/fluent-v2-validation`，HEAD `a78b94b` 加已有改动，Python 3.12.10。未改被审代码及测试。仅使用临时目录、合成配置和假工作进程。以下计数按用例统计，包含恢复原样后的正例。

| 入口 | 已核实的覆盖 | 未通过 |
|---|---|---|
| `guard.py --before … --after … --sim-evidence …` 子进程 | 3 个正例通过，含快照恰好覆盖起止的 UTC 边界。46 个反例被拒，覆盖改名、缺五件套之一、请求与摘要或工作单变更、方法与脚本错配、审计来源不符、时间过期、缺时区、模式异常。进程错配及 Error 均为 FAILED | 18 个反例退出 0 且 VERIFIED，`evidence.review` 同样通过 |
| `resident.plan` 读取独立的临时 `profiles.local.json` | 3 个正例通过，含 GUID 大小写差异。19 个反例被拒，覆盖预期名及 GUID 缺值、空值、错配，方法、台面、工作区、脚本和工作单路径冲突。检查期间目标文件未变 | 2 个引用名称冲突反例被接受 |

**复现和影响**　各组从正常合成样本独立变更。归档仅检验内部一致性，不能据此确认来源或现场配置。

- **V15-01A（1 例）**　把唯一的 `Statement` 加载行换成正文为 `LoadWorklist` 的 `Run Status` 行，脚本、语句和来源均为空或缺失。`verify_audit` 将两类记录拼成相同的字符串序列。另在假工作进程写入审计时复现，未经事后修改归档，会话、客户端、review 和 guard 均成功。此问题同时影响执行结果和离线验收。
- **V15-01B（17 例）**　分别从 `inputs.json` 与证据内嵌输入同时去掉方法、脚本或台面摘要（3 例）。只改 `result.json` 的 `profile/workspace/deck/text/worklist_target/worklist_lines` 或 `audit_file/run_dir/request/evidence/worklist_preview` 之一（11 例）。回执 `run` 中将值为 1 的 PID 或请求次数换成 true，或将完成标志 true 换成 1（3 例）。结果均未反映缺失或矛盾。归档路径只比较归属，不应追读回执指向的外部文件。
- **V15-01C（2 例）**　在脚本的工作区引用或方法的脚本引用中放两个冲突的 `ObjectName`，首个匹配。重新生成合成输入摘要以隔离配置检查。`discover_carrier` 取首值，宿主接受歧义引用。

**本机依据**　`out/tests/v15-01-20261230-152025/` 下的 `matrix.json` 含源码摘要、逐例预期、退出码及判定，`status.json` 为两种审计的对照。根目录运行 `python -X utf8 out/tests/v15-01-20261230-152025/probe.py` 复查矩阵（本次退出 1），同目录 `status.py` 打印假工作进程对照，判断看输出。脚本只生成临时合成数据。修复时将反例纳入仓库测试。

**已有回归**　`python -X utf8 tools/test_fluent_bridge.py` 跳过 `profile configuration`，本机无 profile。`python -X utf8 -m unittest discover -s tools -p "test_*.py" -v` 96 项全过，含 `test_client_archive_and_standalone_guard`、`test_guard_unrelated_or_stale_proof`、`test_profile_and_request_are_independently_verified` 和 `test_audit_mismatch`。输出见同目录 `profile.log`、`unit.log`。此次通过未解释 V15-04 的历史失败。

## 授权关闭旧恢复点及新仿真 · 2026-12-30

**V15-05 原厂成功，桥接验收失败。** 经明确授权，核对旧任务已停止和上一轮取消回执后，归档已停宿主的未决记录。单独准备并选择 Discard Previous 后退回编辑态，旧入口仍显示。新版本在显式单次模式下等待人工处置，常规模式及崩溃保留路径不变。开发机和控制机各通过 105 项测试，开发机跳过本地配置自检，控制机编译和配置通过。原 91 个合成用例符合预期。新增三项 `test_manual_previous_*` 属于开发自测。

1. 核对新预览、同一仿真进程、完整回调、可见正文、按钮和目标旧方法，按授权选 Discard Previous。读到原厂本轮回执后只发一次 Run。TouchTools 确认现有模拟吸头数，未重置。未操作真机。
2. 审计包含 Running、匹配方法、脚本和源文件的 LoadWorklist，以及 Run finished successfully.。原厂归档正文与预览逐字节一致，另附 64 个十六进制字符。重查方法、脚本、台面和工作单摘要一致。原厂日志记录 Running → RunFinished → EditMode，完成态持续 565 毫秒。停宿主后复核同一 Simulated 进程，两处旧恢复入口均消失。
3. 桥接轮询从 Running 直接看到 EditMode，错误为 `Unexpected run state: EditMode`，没有发 Close。guard 和归档复核失败。独立读取原厂记录只解释差异，未补写归档，未重发，不计入性能。诊断日志另见浸没深度、台面基准位置和日志目录清理警告，原厂成功终态不能证明这些问题已解决。

证据索引见本机 `out/handoffs/20261230T080626.675465Z.json`。控制机本轮 `out/acceptance/` 中的 `terminal.txt`、`audit-tail.txt`、`vendor-check.json`、`guard.txt` 和前后快照分别保留原厂与桥接结论。

## 修复版控制机验证 · 2026-12-30

V15-05 仍未通过。分支 `codex/fluent-v2-validation`，HEAD `a78b94b` 加 V15-01A 至 C 修复。发布包逐文件核对通过，控制机 `api_worker.ps1 -CheckOnly` 编译通过，`python -X utf8 tools/bridge_review.py check --json` 配置及 102 项单测通过，无跳过。独立配置、方法及脚本摘要、工作区和目标文件与审阅记录一致。首次预览因终端重定向中断，未提交。重新生成的清水预览通过，无警告。

仅提交一次新仿真。原厂记录从 EditMode 进入 RunModePreRunChecks，收到其他方法的恢复点提示。常规会话未代答并停止，`run_requests=0`。核对回调、可见正文、按钮和旧方法，guard 允许后选择 Cancel。原厂日志确认已取消并回到 EditMode。审计只新增客户端连接，未加载工作单。前后快照和停宿主后均为同一 Simulated 进程，旧恢复点保留。验收 guard 为 FAILED。临时宿主及工作进程已停，保留失败目录和未决记录。未重发、未操作真机。

证据索引见维护机 `out/handoffs/20261230T075004.802940Z.json`。控制机本次包的 `out/acceptance/` 下保留快照、策略判定、终态和复核结果。此前的崩溃复核仅限一次独立仿真，不能复用。V15-06 未增加样本。

## 原厂仿真复核 · 2026-12-30

依据本机 `out/diagnostics/20261230-fluent/diagnosis.md` 和 `out/handoffs/` 中本次交接。以下均为已记录的现场结果，交接时未连接设备。

- 首次准备因异步返回后仍见 EditMode 而失败，未请求 Run。已确认取消并回编辑态。修正等待逻辑后，独立仿真接到恢复提示回调，核对原厂保留旧恢复点的回执后仅请求一次 Run。TouchTools 另经界面确认，自动代答未验收。
- 前后同一进程、Simulated，工作单正文匹配，V2 关闭后回到 EditMode。审计同时出现 `Recovery Starting run` 与 `Run finished with warning(s).`。不得按成功计入性能。恢复点、废弃物位置与液类问题需分别核查，警告来源尚未唯一确定。
- 后续诊断版在控制机通过编译、配置检查和 96 项测试，只读复核原归档仍失败。该版未经新仿真。交接时比对本地发布包清单，诊断版所含工具源码与工作区一致。无新增现场放行依据。

## 离线回归 · 2026-12-30

Python 3.12.10，HEAD `a78b94b` 加未提交改动。两次 `python -X utf8 tools/bridge_review.py check --json` 期间 `tools/` 和 `servers/` 的版本控制内及未忽略源码内容一致。

| 本机摘要索引 | 结果 |
|---|---|
| `out/tests/dev-20261230-151257/check.json` | 96 项中 1 项失败。星磐离线用例 `test_finished_but_not_returned` 预期错误包含 `unconfirmed`，实际为 `task timeout` |
| `out/tests/dev-20261230-151307/check.json` | 重跑 96 项全部通过，保留 V15-04 |

两次均因缺本机 profile 跳过自检中的 `profile configuration`，独立于 96 项单测。索引指向本机忽略目录，其他机器若缺文件，按当前版本重新验证。
