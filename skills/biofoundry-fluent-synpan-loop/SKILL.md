---
name: biofoundry-fluent-synpan-loop
description: Run safe, auditable real-hardware closed-loop liquid-handling and plate-reader experiments across Tecan FluentControl and Synpan workcell dispatchers. Enforces A/B/C risk tiers, dialog-text-before-click gating, simulation-before-real verification, raw XML measurement authority, and error recovery without blind retries.
---

# Biofoundry Fluent + Synpan Closed-Loop Execution Skill

Use this skill when an AI agent operates or supervises a real automated biofoundry workcell combining a **Tecan Fluent** liquid handler (`FluentControl`) and a **Synpan** island scheduler + plate reader (e.g., Tecan Infinite 200 PRO).

All host addresses, device IDs, workcell IDs, and credentials must live in local site configuration outside the repository (e.g., `site.local.json` or local credential stores). Never commit passwords, tokens, internal IPs, or remote-desktop IDs.

## 1. Safety Tiers (A / B / C)

Classify every operation before executing it:

- **Tier A — Direct execute (read-only, offline code, OEM simulation)**:
  - Query process/API/task status, capture dual-camera stills/video, read AuditTrail/TraceLog/XML, edit local scripts, run unit tests, create method/liquid-class copies, run **OEM Simulation**.
- **Tier B — Execute after 3 mandatory pre-checks (routine real-hardware execution)**:
  - Run an OEM-simulation-verified transfer or pipetting method; run `Drop Tips` on an initialized instrument; dispatch a verified frozen Synpan craft when the workcell has 0 running tasks.
  - Mandatory 3 pre-checks before acting:
    1. Confirm instrument mode (`Real` vs `Simulated`), initialization state, and physical deck state (camera + operator confirmation).
    2. Confirm no conflict in local OEM Help / logs.
    3. Read the **complete body text** of any target dialog via UI Automation (`TextPattern` + `ValuePattern` + `Name`) before clicking.
- **Tier C — Pause and request 3-line human confirmation (high-risk / irreversible)**:
  - Re-initializing with mounted tips (`VX_APPFR_010_006` / `FCA_DEVAX_001_075`), resetting tip inventory (`Reset all` / `fresh DiTis` when partial racks are on deck), unknown coordinate moves, overwriting OEM default liquid classes/configs, or terminating/skipping a stuck task while a plate is inside a reader.
  - Escalation format (3 items only): **Current state**, **Recommended vs. Alternative**, **Worst-case consequence**.

## 2. Hard Invariants

1. **Never click a dialog blindly.** Use a guarded helper (like `scripts/d28_fluent_guard.py`) that extracts full text, defaults to dry-run, blocks red-tier keywords (`re-initialize`, `Reset all`, `fresh DiTis`, `Delete`, `Overwrite`), and marks `FAILED` if `SystemSW` exits or raises an `Error` dialog.
2. **Never claim "fixed" or "verified" without fresh proof.** Code or liquid-class edits remain `MODIFIED_UNVERIFIED` until the current OEM simulation passes (`Run finished successfully.` + 0 `Error`/`Fatal`) or a fresh 96-well raw XML passes structural validation.
3. **Raw reader XML is the sole measurement authority.** Never trust Synpan's parsed `OD` field alone (older reader drivers drop columns or crash on `OVER`). Validate every raw XML for exact `taskName`/`ReadingLabel`, wavelength, cycle count, 96/96 `Measured` wells, and non-historical SHA-256.
4. **Never retry a timeout blindly.** On any transport or task timeout, inspect the ledger, remote task status, and camera view first.
5. **Physical state overrides stale software ledgers.** Operator visual confirmation > live camera > software DB.
6. **Clean up only your own remote terminal sessions** and serialize remote commands per host.

## 3. Standard Closed-Loop Workflow

### Phase 0: Preflight & Physical Verification (Tier A)
1. Capture dual-camera stills to verify: bare FCA cones (0 mounted tips), front door closed, target plate on deck nest, reagent trough present, handoff hotel slots empty, central robot arm parked.
2. Check FluentControl status (`SystemSW` PID, mode, dialogs) and Synpan status (`workCellId`, `simulation=false`, `runningTaskNum=0`, `runningEquipmentNum=0`, `reserved=0`).
3. Verify the Synpan login session's **active workcell** matches the target workcell (`POST /exp/system/subject/set/current/work/cell` with `{"currentCellId": "<WORKCELL_ID>"}`) before querying positions or orders.

### Phase 1: Liquid Class & OEM Simulation Gate (Tier A)
1. For **non-conductive transparent tips**, never use default cLLD liquid classes. Duplicate an OEM liquid class, disable cLLD (`SelectedClld = 0`), set `RetractOutOfLiquidPosition = Z_DISPENSE`, and set a safe `ZOffset` (e.g., `1.5 mm` above `Z_MAX`, ~`2.0 mm` above bottom).
2. Switch FluentControl to **Simulated** mode and run the target method once with the exact worklist.
3. Verify in TraceLog & AuditTrail:
   - `Run finished successfully.` with 0 `Error`/`Fatal`.
   - Zero `DetectionMode=Clld` / `Capacitive liquid detection` calls.
   - Safe aspiration Z and dispense Z heights.
4. **Tip-count caution**: Simulation updates `RuntimeWorkspace` (`00000001-...xwsp`). Run simulation *before* locking Real-mode tip counts, and always inspect the TouchTools tip summary (`N tips` vs `1 full on worktable`) before confirming `Ok` in Real mode.

### Phase 2: Milestone 2 — Water Blank End-to-End Verification (Tier B)
1. Switch to **Real** mode, deploy the water-blank worklist, verify its remote SHA-256, and stage the method.
2. Confirm TouchTools displays the exact physical tip count (never click `Reset all` on a partial rack). Record dual-camera video (keep clips ≤ 45–60 s for fast retrieval) and click `Ok`.
3. Verify AuditTrail `Run finished successfully.`, tip decrement, and camera view showing the plate moved to handoff slot `3-1`.
4. Run Synpan dry-run (`run` without `--execute`) verifying frozen craft snapshot hash and `blockers: []`. Sync material position to `3-1` if needed, then execute ONE new order (`--execute`).
5. Wait for `taskStatus = 8`, pull the newest raw XML (preserving remote UTC mtime), and verify 96/96 `Measured` at target wavelength. Confirm water blanks vs dry controls behave physically.
6. Run Fluent's return method (`4-1 → deck nest`). On `VX_APPFR_011_003` ("Start run with stored DiTi positions?"), click **`Yes`** to preserve remaining tips (never `No`).

### Phase 3: Milestone 3 — Two-Round Feedback Optimization (Tier B)
1. **Concentration sanity check**: Ensure reagent stock concentration places the calibration gradient cleanly inside the reader's unsaturated linear range (e.g., OD `0.1–2.0`, well below reader `OVER` cutoff ~`4.0`). Avoid `< 20 µL` free-dispense with `1000 µL` tips (droplet cling degrades precision).
2. Execute **Round 1** (calibration standards + prior targets in disjoint column band) → read 600 nm raw XML → return plate to deck.
3. Fit isotonic/piecewise-linear calibration curve offline from Round 1 raw XML, compute Round 2 formulations targeting the same OD setpoints in a disjoint column band, and verify tip budget.
4. Execute **Round 2** → read 600 nm raw XML → return plate to deck.
5. Run offline evaluator verifying MAE, RMSE, and MaxAbsError all decrease from Round 1 to Round 2 with zero saturated wells.
6. Dispatch an independent read-only verifier to audit raw XMLs, SHA-256 hashes, AuditTrail, camera artifacts, and regression tests before marking the milestone complete.

## 4. Reference Guides

- Field-tested failure modes and exact recovery procedures: [references/PITFALLS_AND_RECOVERY.md](references/PITFALLS_AND_RECOVERY.md)
- Practical speedups for transport, video, and scheduling: [references/SPEEDUP_GUIDE.md](references/SPEEDUP_GUIDE.md)
