# Speedup Guide (Cutting End-to-End Loop Time by 50%–70%)

Concrete engineering optimizations identified during D28 closed-loop execution.

## 1. Persistent Remote Session / Direct Local Worker on Synpan (Saves ~60–90 s per cycle)
- **Bottleneck**: Opening a fresh `todesk-cli term` session per HTTP POST adds ~4–5 s overhead × ~15–25 calls per Synpan cycle (~90 s wasted in connection handshakes).
- **Optimization**: Since the Synpan host already has a local Python runtime, upload a single self-contained runner script once and run the entire `sync → add → examine → deploy → start → poll → export XML` state machine **locally on loopback (`127.0.0.1:30081`)** inside ONE ToDesk session (or run it over LAN SSH once routing is enabled). Polling latency drops from ~5 s/call to < 20 ms/call.

## 2. Keep Dual-Camera Video Clips Focused & Short (Saves 3–5 min per run)
- **Bottleneck**: Transferring 120 s of dual-camera 720p H.264 MP4 in Base64 over a ToDesk terminal takes ~6–8 minutes and risks timing out.
- **Optimization**:
  - Use **30–45 s** video clips focused on key transitions (e.g., first aspiration/dispense batch or RGA transfer) — 45 s transfers reliably in ~90 s.
  - For full-run archival without transfer bottleneck, save full MP4s to a local folder on the Synpan host (`D:\D28_Recordings\<run_id>\`) and only pull key stills + metadata/SHA-256 immediately, downloading full videos asynchronously or via LAN file share afterward.

## 3. Avoid Redundant Synpan `sync_material` Double-Trips (Saves ~15–20 s per cycle)
- **Bottleneck**: `materiel/craftMateriel/selectLocationMateriel` caches the display string `location`, causing strict display-string readback to fail even after `resourcePosition` (`3-1` occupancy) has already updated cleanly.
- **Optimization**: Treat `resourcePosition` occupancy (`3-1 == MATERIAL_ID` and `4-1 is None`) as the authoritative readback after `materiel/craftMateriel/update` (while also updating `locationAnotherName`), avoiding a second run invocation.

## 4. Keep `FluentControl` Open Across Rounds & Batch Multi-Channel Transfers (Saves 5+ min)
- **Bottleneck**: Cold-starting FluentControl 3.1.11 takes ~5–6 minutes to load the VisionX database.
- **Optimization**:
  - Keep `SystemSW` running in `Real / EDIT` between rounds — subsequent runs start in < 10 s with zero re-initialization.
  - In worklists, order transfers into 8-channel parallelizable groups where possible (same source/destination column spacing, `B;` only between true stage dependencies) so Fluent executes 4–8 channels simultaneously instead of sequentially.

## 5. Pre-Dilute Stock to Eliminate Premix Wells & Tip Waste (Saves ~1–2 min + ~10 tips/round)
- **Bottleneck**: Using undiluted stock forced a 1:10 in-plate premix well (`D6`) + extra mixing step + extra `B;` barriers + 5 sequential low-volume withdrawals, AND still saturated the reader (`OVER`).
- **Optimization**: Pre-dilute stock ~1:50–1:100 so direct transfers (`20–160 µL` ink + `40–180 µL` water = `200 µL`) span `0.1–2.0 OD` cleanly in 1 stage — faster pipetting, fewer tips, higher accuracy with `1000 µL` tips, and zero `OVER` risk.

## 6. Clean Up Only One-Time Startup Diagnostics
- Never run `Get-ChildItem -Recurse` or `[xml]` XPath `//*[...]` over multi-MB Tecan `.xlqc`/`.xwsp` files in PowerShell 5.1; use targeted `LastWriteTime` filtering and linear string/regex scans (drops check time from >60 s timeout to < 1 s).
