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
| [C · 原厂仿真与诊断](http://127.0.0.1:8780/sandbox/index.html?mode=oem) | Follow the default Fluent 780 water run, step through wells or choose [1080](http://127.0.0.1:8780/sandbox/index.html?mode=oem&track=1080). | The playhead drives the 3D heads, coordinate table and log selection. Refresh only reads the bundled record. |

## Four stages of Sim2Real

1. **Preview.** Inspect candidate motions visually. The simplified scene provides context and cannot establish reachability or collision clearance.
2. **Check handoffs.** Round 7 matched 38/44 OEM dimensions exactly. Six differences remain in the gantry rail, combined arm span, RGA, FCA and MCA96 heights and FCA tip length. The three archived BVH checks recorded zero hits. Standalone checks cover 200 mesh frames, 360 drive frames and 200 GLB readback frames. The island and historical replay checks cover 699 frames and 196 poses. The browser does not repeat these tests.
3. **Review OEM simulation.** Fluent 780 and Fluent 1080 both finished with `PASSED_WITH_WARNINGS`. The 1080 reparse counted 750 ULF records, 40 warnings, nine actionable warnings and zero errors. Its 15 pipetting steps differ from the original receipt’s 31 steps and 747 records.
4. **Compare against observations.** The water and island runs have 96 measured wells each. The ink run has 84 measurements and 12 `OVER` values stored as null. The island track has 58 events and no Fluent dispense. Use differences to revise the next preview. No stage grants permission to run hardware.

## Reading the 780 trajectory

**八孔清水**　模式 C 默认播放 `20261231T111536Z_D28_780_water8`，数据来自这次原厂 `-sim` 日志。41 段规划共 127 个路径点，另有 225 条位置回报。可按空格暂停，左右键逐段定位，也可直接查看 [A1 排液](http://127.0.0.1:8780/sandbox/index.html?mode=oem&t=38.997&pause=1)。吸排各 800 µL 是指令量。模型耗材位置与本次仿真台面尚未对齐。几何精确匹配 38/44，三组 BVH 均为零仅适用于各自采样范围。

- **Motion.** The export retains 41 plans, 127 path vertices and 225 completion positions. Thirteen positions precede their arm’s first plan. The remaining 212 attach by arm and time to 39 plans. Two replans lack a completion. Playback interpolates time along original polylines, including an illustrative end time for those two segments. The 780 view projects XYZ directly. The tool marker represents the reported MCA384 point independently of the MCA96 geometry. The 1080 view uses station-based XY translations and preserves Z.
- **Differences.** Mapping Δ measures coordinate translation. The other distance compares a plan endpoint with the first same-arm return. It was zero for 37 of the 39 paired plans, including all 16 liquid actions. The other two first returns differed by 65 and 243.62 mm. Subsequent returns reached both endpoints. These comparisons cannot measure physical accuracy.
- **Method.** Eight aspirations and eight dispenses of 100 µL each moved a commanded 800 µL to A1–H1. Across 2,211 method-window records, there were zero errors and 118 warnings. Acceleration limits account for 48, unavailable simulated hardware interfaces for 26, speed limits for 24, inhibited path evasion for 8, insufficient submersion for 8, path queue waits for 2 and end-of-run notifications for 2. Two `method_post_run` InfoPad samples cover three tabs and show zero native messages. The panel and the ULF log have different coverage.
- **Boundaries.** A separate worktable check found three static bounding-box overlaps and no X-limit violations across 59 components. The earlier startup-only failure changed shared workspaces and never ran a method. The successful run used explicitly authorized isolated copies. Configuration and worklist hashes matched after restoration, as did workspace and method fingerprints. The database as a whole changed. Separate switch/startup, reverse-switch and restored-1080 startup windows logged 81, 78 and 3 errors respectively. These are outside the method count.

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

It requires one verified interactive SystemSW process with the exact `-sim` argument, an idle EDIT window, a matching `Simulated` preset, consistent digests and a complete InfoPad without blocking errors. Missing evidence blocks the check. Snapshot checks refuse preset changes even with an empty workspace inventory. These checks cannot start a method or write a configuration.

Optional `--remote` replaces `--snapshot FILE` and lazily imports Paramiko. It only reads `fluent-sim-snapshot.json` over SFTP from the explicitly configured simulator account. Set `FLUENT_SIM_HOST`, `FLUENT_SIM_USER`, `FLUENT_SIM_KEY` (key file location) and `FLUENT_BLOCKED_REAL_HOSTS` (comma-separated names or addresses). Use an independently verified simulator and pre-trusted SSH host key. The default endpoint is disabled. A snapshot describes one instant and cannot certify the present state.

## Separate simulator CLI

The web server cannot invoke the simulator. The optional command-line subcommands `probe`, `export-worktable`, `read-infopad` and `run-sim` require a dedicated simulator. Review available arguments with `python3 -m metabiofab_d28.real_sync.fluent_oem_sim_client run-sim --help`. The offline viewer and tests need none of these settings.

The runner needs Paramiko and the endpoint variables above, a nonempty real-host exclusion list and `FLUENT_SIM_MACHINE` matching the simulator’s Windows computer name. Configure `FLUENT_SIM_BRIDGE_ROOT` on that machine for the simulator account. Keep all values and any raw receipts, archives and logs outside the repository. The host key must already be trusted. A missing identity, blocked address, non-simulation mode, ambiguous SystemSW process or mismatched `Simulated` UI blocks the corresponding operation.

For a shared 1080 catalog, the switch is denied by default. `--allow-shared-workspace-switch` applies only to the explicit `780_liqFCA_MCA_RGA.config` preset on `read-infopad` or `run-sim`. The owner checks a retained backup, isolates the workspace and method copies before switching, then restores the original catalogs and verifies their fingerprints. Unknown inventory still blocks the switch. The shared run is restricted to the expected water carrier. Site identifiers are UUIDs supplied locally through `FLUENT_SIM_BASE_WORKSPACE_ID`, `FLUENT_SIM_WORKSPACE_ID`, `FLUENT_SIM_METHOD_ID`, `FLUENT_SIM_SCRIPT_ID`, `FLUENT_SIM_VOLATILE_ID` and `FLUENT_SIM_CONFIG_ID`. No site identifiers or machine defaults ship here. Local unit tests exercise guards and recovery evidence with fixtures. They do not qualify an installation for hardware use.

## Reproducibility

```sh
python3 -m metabiofab_d28.evidence.build_evidence_manifest
python3 -m unittest discover -s tests -v
```

The tests use synthetic archives, in-memory HTTP requests and simulated transport. The viewer uses [Three.js r170 under MIT](../licenses/three-MIT.txt).
