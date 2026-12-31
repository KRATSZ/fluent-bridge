# MetaBioFab D28 digital twin sandbox

Explore a Fluent 780 island in a browser. The viewer runs offline, with a procedural Three.js scene, five illustrative storyboards and three de-identified replays. No equipment, vendor installation, network download or API key is required.

## One-minute start

From the repository root, use Python 3.10+ and a browser with WebGL 2. The checked-in viewer is ready to serve. The first command reproduces its data from the public samples.

```sh
python3 -m metabiofab_d28.sandbox.build_sandbox --from-sample --out-dir sandbox
python3 -m metabiofab_d28.sandbox.serve --root . --port 8780 --readonly-only
```

Open [the viewer](http://127.0.0.1:8780/sandbox/index.html). Stop the server with Ctrl+C. To reproduce the bundle elsewhere, pass an empty directory to `--out-dir` and serve that directory with `--root`. Keep the checked-in `sandbox/index.html`, `assets/` and `vendor/` as the build templates.

| Mode | Try this | What it tells you |
|---|---|---|
| [A · 自然语言预演](http://127.0.0.1:8780/sandbox/index.html?mode=nl) | Select a preset, move the timeline, export JSON. | A local ruleset turns text into a visual storyboard marked `non_operational`. |
| [B · 真机回放](http://127.0.0.1:8780/sandbox/index.html?mode=replay&ds=m3_r1_ink_real_run&pause=1) | Choose the ink run and step through the OVER wells. | Follow 13 ownership segments and distinguish measurements from interpolated movements. |
| [C · 原厂仿真与诊断](http://127.0.0.1:8780/sandbox/index.html?mode=oem) | Expand the geometry and ULF tables. | Review historical receipts alongside the paused A/B scene. Refresh reads the same summary. |

## Four stages of Sim2Real

1. **Preview.** Inspect candidate motions visually. The simplified scene provides context and cannot establish reachability or collision clearance.
2. **Check handoffs.** Of 44 historical geometry comparisons, 31 matched exactly, one showed a small difference and 12 showed larger gaps. Three archived BVH checks recorded zero hits each across 200 standalone frames, 699 island frames and 196 replay poses. The browser does not repeat those checks.
3. **Review OEM simulation.** Fluent 1080 finished with `PASSED_WITH_WARNINGS`. The historical reparse counted 750 ULF records, 40 warnings, nine actionable warnings and zero errors. Its 15 pipetting steps differ from the original receipt’s 31 steps and 747 records. Fluent 780 reached the Simulated UI but failed at startup on a worktable size mismatch. The system configuration digest was restored. Shared workspaces changed. The guard blocked a subsequent switch. No 780 worklist was uploaded, loaded or run.
4. **Compare against observations.** The water and island runs have 96 measured wells each. The ink run has 84 measurements and 12 `OVER` values stored as null. The island track has 58 events and no Fluent dispense. Use differences to revise the next preview. No stage grants permission to run hardware.

**校验边界**　31/44 是历史几何比对结果，3×0 BVH 仅覆盖上述采样范围。1080 带警告通过，780 启动失败且共享工作台发生变化，保护拦截了后续操作。还原配置文件不能证明工作台也已还原。程序化模型、原厂仿真和现场实测分别展示。墨水板的 12 个超量程孔无有效数值，剩余 39 支吸头由 80 减 41 推算，缺少运行后界面读数。

The viewer labels recorded events, local worklists and reader observations **L1**, derived counts and scheduled timing **L2**, and interpolated motion **L3**. A local worklist does not prove that each operation ran. The public manifest hashes six sanitized JSON files only. Original XML, logs, media, software and vendor geometry are excluded. The original files cannot be independently revalidated from the bundle.

## Four offline tools

Use local files you are entitled to inspect. Replace the uppercase arguments with your own paths. Keep the raw inputs and CLI output private. They can contain names, paths or proprietary content.

```sh
python3 -m metabiofab_d28.fluent_tools.zeia_parser ARCHIVE --summary
python3 -m metabiofab_d28.fluent_tools.script_search ARCHIVE --command LoadWorklist --json
python3 -m metabiofab_d28.fluent_tools.log_diagnostics --ulf TRACE --audit CSV --json
python3 -m metabiofab_d28.fluent_tools.infopad_parser PANEL --json
```

These commands inspect archive objects and references, find historical script statements, group ULF and AuditTrail diagnostics, and classify InfoPad text or JSON. An empty panel alone cannot establish simulator readiness. For a self-contained demonstration using synthetic fixtures, run `python3 -m unittest tests.test_fluent_tools -v`.

## Read-only boundaries

The server binds to loopback. GET and HEAD serve only listed viewer files and the following endpoints. Writes receive HTTP 405. The flag `--readonly-only` is always in effect. There is no route from this server to the existing machine-control scripts.

| Endpoint | Response |
|---|---|
| `/api/live_state` | Defaults to `archive_fallback` with `connected=false`. |
| `/api/oem_validation` | Historical geometry comparisons, simulation receipts and diagnostics. |
| `/api/runs`, `/api/runs/m2`, `/api/runs/m3`, `/api/runs/island` | Bundled replay index and individual records. |
| `/api/health` | Local service status only. |

For the standalone bridge, run `python3 -m metabiofab_d28.real_sync.live_readonly_bridge --once` to print the default state. Without `--once`, the bridge serves only the API on loopback port 8765. Both servers optionally accept `--state-file FILE` for an independently exported, trusted local JSON observation. It must declare `readonly_guaranteed=true`, `connected=true`, `source_mode=live_readonly`, an explicit `fluent_mode` and a timezone-aware `captured_at` within the last 30 seconds. Only typed telemetry is forwarded. Missing, stale, future or invalid observations fall back to the archive. There is no device probe.

The simulator client checks a pre-exported snapshot. For example, with a local snapshot corresponding to the named preset, run

```sh
python3 -m metabiofab_d28.real_sync.fluent_oem_sim_client --snapshot FILE --mode sim --sim-config 1080_liqFCA_MCA_RGA.config
```

It requires one verified interactive SystemSW process with the exact `-sim` argument, an idle EDIT window, a matching `Simulated` preset, consistent digests and a complete InfoPad without blocking errors. Missing evidence blocks the check. Preset changes are refused even with an empty workspace inventory. There is no method execution or configuration write.

Optional `--remote` replaces `--snapshot FILE` and lazily imports Paramiko. It only reads `fluent-sim-snapshot.json` over SFTP from the explicitly configured simulator account. Set `FLUENT_SIM_HOST`, `FLUENT_SIM_USER`, `FLUENT_SIM_KEY` (key file location) and `FLUENT_BLOCKED_REAL_HOSTS` (comma-separated names or addresses). Use an independently verified simulator and pre-trusted SSH host key. The default endpoint is disabled. A snapshot describes one instant and cannot certify the present state.

## Reproducibility

```sh
python3 -m metabiofab_d28.evidence.build_evidence_manifest
python3 -m unittest discover -s tests -v
```

The tests use synthetic archives, in-memory HTTP requests and simulated transport. The viewer uses [Three.js r170 under MIT](../licenses/three-MIT.txt).
