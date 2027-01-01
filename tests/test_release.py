"""Offline release invariants. All inputs come from the public tree or synthetic fixtures."""

import json
import math
import shutil
import subprocess
from pathlib import Path

import pytest

from metabiofab_d28.evidence.common import assert_no_private_leaks, redact_fluent_unit_labels, sha256_file
from metabiofab_d28.fluent_family.specs import FLUENT_FAMILY_SPECS
from metabiofab_d28.sandbox import compile_nl_storyboard, validate_storyboard
from metabiofab_d28.sandbox.build_sandbox import REPO_ROOT, build_sandbox_data
from metabiofab_d28.sandbox.oem_trajectory import build_trajectory, optional_trajectory, validate_trajectories
from metabiofab_d28.sandbox.oem_validation import read_oem_validation
from metabiofab_d28.sandbox.public_data import SAMPLE_DATA_DIR, checked_payload, read_public
from metabiofab_d28.sandbox.serve import create_handler
from .test_sandbox import request


@pytest.mark.parametrize("path,value", [
    (("geometry", "summary_counts", "exact_matches"), 44),
    (("verification", "island", "bvh_hits"), 1),
    (("fluent_tools", "log_diagnostics", "480", "steps"), 999),
    (("fluent_tools", "log_diagnostics", "780", "actionable_warnings"), 10000),
    (("fluent_tools", "infopad_parser", "780", "capture_scope"), "standalone_idle"),
    (("oem_sim_trajectories", 3, "status"), "PASSED"),
], ids=["exact-matches", "island-bvh", "480-worklist", "warning-split", "780-idle", "guv-clean-pass"])
def test_p0_4_reject_tampered_snapshot(tmp_path, path, value):
    data = json.loads((SAMPLE_DATA_DIR / "oem_validation.json").read_bytes())
    item = data
    for key in path[:-1]:
        item = item[key]
    assert item[path[-1]] != value
    item[path[-1]] = value
    snapshot = tmp_path / "oem_validation.json"
    snapshot.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        read_oem_validation(snapshot)


def test_completion_keyframes_preserve_real_arm_clocks():
    tracks = read_oem_validation(SAMPLE_DATA_DIR / "oem_validation.json")["oem_sim_trajectories"]
    assert len(tracks) == 4
    for track in tracks:
        frames = track["completion_keyframes"]
        assert len(frames) == track["completed_position_count"]
        assert frames == sorted(frames, key=lambda p: p["t_sec"])
        last = {}
        for p in frames:
            prev = last.get(p["arm"])
            if prev and round(p["t_sec"] - prev["t_sec"], 6) <= .010:
                assert math.dist(p["mapped_xyz_mm"], prev["mapped_xyz_mm"]) == 0
            last[p["arm"]] = p
        visible = {p["arm"]: p for p in track["initial_positions"]}
        for row in track["waypoints"]:
            target = row["planned_waypoints"][-1]["oem_xyz_mm"]
            assert target == row["oem_xyz_mm"]
            matches = [p for p in row["completed_positions"] if p["oem_xyz_mm"] == target]
            assert row["completion_confirmed"] is bool(matches)
            assert row["t_sec"] == (matches[0]["t_sec"] if matches else None)
            points = row["path"] + row["completed_positions"]
            assert points == sorted(points, key=lambda p: p["t_sec"])
            for point in points:
                prev = visible.get(row["arm"])
                if prev and round(point["t_sec"] - prev["t_sec"], 6) <= .010:
                    assert math.dist(point["mapped_xyz_mm"], prev["mapped_xyz_mm"]) <= .01
                visible[row["arm"]] = point
    copy = tracks[0]
    mca = [(p["t_sec"], p["mapped_xyz_mm"][0]) for p in copy["completion_keyframes"]
           if p["arm"] == "MCA384" and 5.99 <= p["t_sec"] <= 7.31]
    assert mca == [(5.992, 313.63), (7.301, 557.25)]
    assert copy["waypoints"][3]["t_sec"] == 7.301
    assert all(not w["completion_confirmed"] for w in copy["waypoints"][:2])


def test_target_only_plan_cannot_precede_a_different_first_return():
    source = {"motion_plans": [{
        "timestamp": "2026-12-31T00:00:00", "xyz": [500, 0, 0],
        "completed_positions": [
            {"timestamp": "2026-12-31T00:00:01", "xyz": [300, 0, 0]},
            {"timestamp": "2026-12-31T00:00:02", "xyz": [500, 0, 0]},
        ],
    }]}
    track = build_trajectory("780", source, {})
    validate_trajectories([track])
    row = track["waypoints"][0]
    assert row["t_sec"] == 2 and row["completion_confirmed"]
    assert row["path"] == [] and len(row["planned_waypoints"]) == 1
    assert [p["oem_xyz_mm"][0] for p in track["completion_keyframes"]] == [300, 500]


def test_oem_timeline_and_interpolation_in_rebuilt_ui(tmp_path: Path) -> None:
    public = tmp_path / "sandbox"
    build_sandbox_data(repo_root=tmp_path, out_dir=public, from_sample=True)
    page = (public / "index.html").read_text()
    app = (public / "assets/app.js").read_text()
    scene = (public / "assets/island_3d.js").read_text()
    for name in ("btnPlayPause", "timelineSlider", "btnPrevStep", "btnNextStep", "oemTrajectorySelect",
                 "oemPlanXYZ", "oemMappedXYZ", "oemDelta", "oemStepList", "oemCompletionDelta",
                 "oemCadStatus", "oemWellButtons", "oemAlignment", "oemAxisXYZ", "oemWellDelta"):
        assert page.count(f'id="{name}"') == 1
    for token in ("模式 A · 规则三维预演", "模式 B · 真机日志对齐", "模式 C · 原厂 -sim 规划轨迹驱动",
                  "jumpOemStep", "stepTimeline", "Space", "ArrowLeft", "ArrowRight", "engine.setOemTrack"):
        assert token in app
    for part in ('group(body, name + "_X_Bridge")', 'group(bridge, name + "_TCP")', "ULF_Plan",
                 "this._driveDeckArms(s.deckPose)", "this._driveDeckArms(positions)", "arm.move("):
        assert part in scene
    # Execute the actual standalone sampler. Check all targets, a via point, a completion,
    # interpolation in flight and the same time again after a backwards scrub.
    node = """
    import {sampleOemFrame, oemStepTime, trackOption} from './assets/sandbox.js';
    import fs from 'node:fs';
    import assert from 'node:assert/strict';
    const tracks = JSON.parse(fs.readFileSync('data/oem_validation.json')).oem_sim_trajectories;
    assert.deepEqual(tracks.map(t => t.track_id), ["780_copy3", "480", "1080", "780"]);
    const [copy, compact, t, water] = tracks;
    for (const track of [copy, compact, t]) {
      for (const [i, row] of track.waypoints.entries()) {
        if (!row.completion_confirmed) {
          assert.equal(row.t_sec, null);
          continue;
        }
        const f = sampleOemFrame(track, row.t_sec);
        assert.equal(f.index, i);
        assert.deepEqual(f.raw, row.oem_xyz_mm);
        assert.deepEqual(f.positions[row.arm].xyz, row.mapped_xyz_mm);
        if (row.action !== "Dispense") continue;
        const end = row.completed_positions.at(-1);
        const frame = sampleOemFrame(track, row.liquid_position_sec ?? end.t_sec);
        assert.equal(frame.target.well, row.well);
        assert.equal(frame.timestamp, end.timestamp);
        assert.deepEqual(frame.positions.FCA.xyz, end.oem_xyz_mm);
        assert.equal(frame.positions.FCA.channel, track.active_channel);
        if (track === copy) {
          assert.equal(frame.target.station, "33/4");
          assert.ok(Math.abs(frame.axis[1] - frame.mapped[1] - 63) < 1e-9);
          assert.ok(Math.hypot(...row.reference_xy_mm.map((x,j)=>x-frame.raw[j])) < .305);
        }
      }
    }
    for (const track of tracks) {
      for (const p of track.completion_keyframes) {
        assert.deepEqual(sampleOemFrame(track, p.t_sec).positions[p.arm].xyz, p.mapped_xyz_mm);
      }
    }
    assert.deepEqual(tracks.map(trackOption), ["780_copy3", "480", "1080", "780_guv"]);
    for (const track of tracks) {
      for (const [i,row] of track.waypoints.entries()) {
        const t = oemStepTime(row);
        assert.ok(Number.isFinite(t));
        const pos = sampleOemFrame(track, t, i);
        assert.equal(pos.index, i);
        assert.deepEqual(pos.positions, sampleOemFrame(track, t).positions);
        if (!row.completion_confirmed) assert.equal(row.t_sec, null);
      }
    }
    for (const [t, x] of [[5.992,313.63],[7.301,557.25]]) {
      assert.equal(sampleOemFrame(copy, t).positions.MCA384.xyz[0], x);
    }
    let prior = sampleOemFrame(copy, 5.990).positions.MCA384.xyz[0];
    for (let ms=5991; ms<=7310; ms++) {
      const x = sampleOemFrame(copy, ms / 1000).positions.MCA384.xyz[0];
      assert.ok(x >= prior && x - prior < 1);
      prior = x;
    }
    const a1 = sampleOemFrame(copy, 39.043);
    assert.deepEqual(a1.raw, [934.73,212.78,19.4]);
    assert.deepEqual(a1.axis, [934.73,275.78,111.8]);
    assert.deepEqual(sampleOemFrame(compact, 34.093).raw, [509.73,212.78,19.4]);
    assert.deepEqual(sampleOemFrame(copy, 39.043), a1);
    assert.equal(water.instrument_model, "780");
    assert.equal(t.instrument_model, "1080");
    const startPose = sampleOemFrame(water, .3);
    assert.equal(startPose.index, -1);
    assert.deepEqual(startPose.positions.MCA384.xyz, [207.75,114.75,228.71]);
    for (const [i, row] of water.waypoints.entries()) {
      if (!row.completion_confirmed) {
        assert.equal(row.t_sec, null);
        continue;
      }
      const f = sampleOemFrame(water, row.t_sec);
      assert.equal(f.index, i);
      assert.deepEqual(f.raw, row.oem_xyz_mm);
      assert.deepEqual(f.positions[row.arm].xyz, row.mapped_xyz_mm);
    }
    const overlap = sampleOemFrame(water, 34.2);
    assert.equal(overlap.target.action, "Aspirate");
    assert.equal(overlap.interpolating, true);
    assert.equal(Object.keys(overlap.positions).length, 3);
    for (const arm of ["FCA", "MCA384", "RGA"]) {
      assert.notDeepEqual(overlap.positions[arm], sampleOemFrame(water, 34.5).positions[arm]);
    }
    assert.deepEqual(sampleOemFrame(water, .3), startPose);
    assert.deepEqual(sampleOemFrame(water, 39.207).positions.FCA.xyz, [809.42,404.98,48]);
    const at = time => sampleOemFrame(t,time);
    for (const [i,row] of t.waypoints.entries()) {
      const f=at(row.t_sec);
      assert.equal(f.index,i);
      assert.deepEqual(f.raw,row.oem_xyz_mm);
      assert.deepEqual(f.positions.FCA.xyz,row.mapped_xyz_mm);
      assert.ok(Math.abs(f.delta-row.delta_mm)<1e-6);
      assert.equal(f.onTarget,true);
    }
    const [start,turn]=t.waypoints[1].path;
    const mid=at((start.t_sec+turn.t_sec)/2);
    assert.ok(mid.interpolating);
    assert.ok(Math.abs(mid.mapped[0]-(start.mapped_xyz_mm[0]+turn.mapped_xyz_mm[0])/2)<1e-6);
    assert.deepEqual(at(turn.t_sec).mapped,turn.mapped_xyz_mm);
    const done=t.waypoints[1].completed_positions[3];
    assert.deepEqual(at(done.t_sec).mapped,done.mapped_xyz_mm);
    assert.ok(at(done.t_sec).reporting);
    assert.equal(at(t.duration_sec).index,7);
    assert.deepEqual(at((start.t_sec+turn.t_sec)/2),mid);
    """
    if shutil.which("node"):
        subprocess.run(["node", "--input-type=module", "-e", node], cwd=public, check=True)


@pytest.mark.parametrize("model,dimensions,bounds,travel,grid,arms", [
    ("480", [1150.0, 920.8, 1152.0], [-92.0, 1058.0], 932, 32, ["FCA", "RGA"]),
    ("780", [1650.0, 919.32, 1152.0], [-93.0, 1557.0], 1432, 52, ["FCA", "MCA96", "RGA"]),
    ("1080", [2150.0, 919.49, 1152.0], [-93.5, 2056.5], 1932, 72, ["FCA", "MCA96", "RGA"]),
])
def test_fluent_chassis_geometry_and_public_package(model, dimensions, bounds, travel, grid, arms) -> None:
    public = REPO_ROOT / "sandbox/data"
    sample = json.loads((SAMPLE_DATA_DIR / "oem_validation.json").read_text())
    family = sample["fluent_family"]
    assert list(family) == ["480", "780", "1080"]
    for filename in ("manifest.json", "oem_validation.json"):
        assert json.loads((public / filename).read_text())["fluent_family"] == family
    spec = family[model]
    assert spec["instrument_model"] == model
    assert [spec[k] for k in ("width_mm", "depth_mm", "height_mm")] == dimensions
    assert spec["x_bounds_mm"] == bounds and spec["bbox_min_mm"][0] == bounds[0]
    cad = FLUENT_FAMILY_SPECS[model]
    assert spec["x_range_mm"] == travel == cad["instrument_x_range_mm"]
    assert spec["grid_count"] == grid == cad["grid_count"]
    for key in ("asset_id", "grid_origin_x_mm", "grid_pitch_mm"):
        assert spec[key] == cad[key]
    assert spec["arms"] == arms and spec["has_island"] is (model == "780")
    stations = spec["preview_stations_mm"]
    assert sum(st.startswith("plate_") for st in stations) == {"480": 2, "780": 0, "1080": 4}[model]
    for x, y, z in stations.values():
        assert 0 <= x <= travel and 0 <= y < dimensions[1] and 0 <= z < dimensions[2]


@pytest.mark.parametrize("model,prompt,devices,dest", [
    ("480", "FCA 加液，再用 RGA 从板位 1 搬到板位 2", {"fluent480_fca", "fluent480_rga"}, "plate_2"),
    ("480", "MCA96 整板移液", set(), None),
    ("480", "", set(), None),
    ("480", "完全不相关的句子", set(), None),
    ("1080", "完全不相关的句子", set(), None),
    ("480", "MCA96 加液并使用 RGA 搬板，最后送入酶标仪", {"fluent480_rga"}, "plate_2"),
    ("480", "FCA 给板位 4 加液", set(), None),
    ("780", "FCA 加液，RGA 交接，大族机械臂经转向台送入酶标仪",
     {"fluent780_fca", "fluent780_rga", "hans_arm_rail", "turntable", "reader_200pro"}, "4-1"),
    ("1080", "MCA96 从板位 3 操作，再用 RGA 搬到板位 4", {"fluent1080_mca96", "fluent1080_rga"}, "plate_4"),
    ("1080", "FCA dispense to plate 3", {"fluent1080_fca"}, "waste"),
])
def test_multimodel_storyboard_and_available_browser_compiler(model, prompt, devices, dest) -> None:
    sb = compile_nl_storyboard(prompt, instrument_model=model)
    validate_storyboard(sb)
    assert sb["instrument_model"] == model and set(sb["devices_involved"]) == devices
    assert sb["non_operational"] and sb["evidence_level"] == "visual_illustration"
    if dest:
        assert sb["steps"][-1]["to_station"] == dest
    else:
        assert sb["steps"] == [] and sb["total_duration_sec"] == 0 and sb["warnings"]
    if model == "480" and "MCA96" in prompt:
        assert "无 MCA96" in " ".join(sb["warnings"])
    if model == "1080" and dest:
        assert "plate_3" in sb["stations_involved"]
    node = """
    import {compileNLStoryboard,validateStoryboard} from './assets/nl_storyboard.js';
    const doc = compileNLStoryboard(process.argv[1], null, process.argv[2]);
    validateStoryboard(doc);
    console.log(JSON.stringify(doc));
    """
    # Python-only checkouts still validate every Python storyboard contract above.
    if not shutil.which("node"):
        return
    result = subprocess.run(["node", "--input-type=module", "-e", node, prompt, model],
                            cwd=REPO_ROOT / "sandbox", text=True, capture_output=True, check=True)
    browser = json.loads(result.stdout)
    for key in ("instrument_model", "total_duration_sec", "warnings", "model_standard"):
        assert browser[key] == sb[key]
    assert len(browser["steps"]) == len(sb["steps"])
    for web_step, step in zip(browser["steps"], sb["steps"]):
        for field in ("device", "action", "from_station", "t_start_sec", "t_end_sec"):
            assert web_step[field] == step[field]
        if model == "780" and step["action"] == "drop_tips":
            assert step["to_station"] == "waste_chute"
        assert web_step["to_station"] == step["to_station"]


def test_chassis_rejects_unknown_models_and_cross_deck_devices() -> None:
    with pytest.raises(ValueError, match="无 580 型号"):
        compile_nl_storyboard("FCA", instrument_model="580")
    sb = compile_nl_storyboard("FCA", instrument_model="480")
    for field, extra in (("devices_involved", "fluent1080_mca96"), ("stations_involved", "plate_4")):
        with pytest.raises(ValueError):
            validate_storyboard(dict(sb, **{field: sb[field] + [extra]}))


def test_copy3_exposes_actual_residuals_without_snapping_to_wells() -> None:
    track = read_oem_validation()["oem_sim_trajectories"][0]
    alignment = track["alignment"]
    assert alignment["site_origin_delta_mm"] == {k: [0., 0., 0.] for k in ("27/4", "33/5", "33/4")}
    assert alignment["template_minus_nominal_xy_mm"] == [-.12, .275]
    assert alignment["observed_xy_offsets_mm"] == [[-.12, .27], [-.12, .28]]
    assert len(alignment["limitations"]) == 3
    for station in ("27/4", "33/4"):
        assert [r["well"] for r in track["waypoints"] if r["station"] == station] == [x+"1" for x in "ABCDEFGH"]
    samples = [math.dist(pt["mapped_xyz_mm"][:2], row["reference_xy_mm"])
               for row in track["waypoints"] if row["station"] in {"27/4", "33/4", "33/5"}
               for pt in [row, *row["completed_positions"]]]
    assert len(samples) == alignment["well_approach_samples"] == 144
    assert round(max(samples), 6) == alignment["max_radial_xy_mm"] == .304631
    a1 = track["waypoints"][9]
    assert a1["axis_xyz_mm"] == [934.73, 275.78, 111.8]
    assert a1["mapped_xyz_mm"] == [934.73, 212.78, 29.4]
    assert a1["liquid_position_sec"] == 39.043
    assert a1["completed_positions"][-1]["mapped_xyz_mm"] == [934.73, 212.78, 19.4]
    assert a1["reference_xy_mm"] == [934.85, 212.5]
    a1["reference_xy_mm"][0] -= .12
    with pytest.raises(ValueError):
        validate_trajectories([track])


def test_scoped_model_hashes_and_bvh_sources():
    proofs = read_oem_validation(SAMPLE_DATA_DIR / "oem_validation.json")["verification"]
    current = proofs["standalone"]
    temporary = proofs["round8_island_temp_compat"]
    historical = proofs["island_historical"]
    replay = proofs["real_sync_replay_historical"]
    for name in ("standalone", "round8_island_temp_compat", "island_historical", "real_sync_replay_historical"):
        check = proofs[name]
        assert check["scope"] == name
        assert check["source_sha256_prefix"] == check["source_fluent780_sha256"][:8]
        assert check["bvh_hits"] == 0
    for suffix in ("blend", "glb"):
        actual = current[suffix + "_sha256"]
        assert len(bytes.fromhex(actual)) == 32
        assert current[suffix + "_sha256_prefix"] == actual[:8]
    assert (current["frames_checked"], current["hotel_poses_checked"], current["drive_frames_checked"]) == (200, 26, 360)
    assert temporary["source_fluent780_sha256"] == current["blend_sha256"] == current["source_fluent780_sha256"]
    assert current["glb_sha256"] == current["report_glb_sha256"]
    assert temporary["blend_sha256"] != historical["blend_sha256"] == replay["island_blend_sha256"]
    assert current["source_sha256_prefix"] == "58ca6dd6"
    assert (temporary["support_extension_mm"], temporary["x_datum_shift_mm"]) == (18.848, 15.456)
    assert temporary["official_island_reassembled"] is False
    assert historical["round"] == 5 and historical["frames_checked"] == temporary["frames_checked"] == 699
    assert historical["source_sha256_prefix"] == replay["source_sha256_prefix"] == "88eb61cc"
    assert replay["poses_checked"] == sum(s["bvh_poses_checked"] for s in replay["step_checks"]) == 196


def test_infopad_per_run_and_1080_parser_scopes():
    snapshot = read_oem_validation(SAMPLE_DATA_DIR / "oem_validation.json")
    panels = snapshot["infopad_by_track"]
    assert set(panels) == {"780_copy3", "780", "480", "1080"}
    for track in snapshot["oem_sim_trajectories"]:
        key = track["track_id"]
        panel = panels[key]
        assert panel["track_id"] == key and panel["track_run_id"] == track["run_id"]
        assert panel["status_note"] and panel["is_post_run"] is (key != "1080")
        if key != "1080":
            assert panel["capture_scope"] == "method_post_run" and panel["run_id"] == track["run_id"]
        else:
            assert panel["capture_scope"] == "standalone_idle" and panel["run_id"] is None
            assert "不能证明" in panel["status_note"]
            assert snapshot["simulations"][key]["parse_scopes"] == {
                "run_id": track["run_id"], "original_receipt": {"ulf_records": 747, "pipetting_logs": 31},
                "reparse": {"ulf_records": 750, "pipetting_steps": 15, "motion_plans": 8},
            }
    guv = snapshot["historical_780_guv"]
    assert guv["simulation"]["run_id"] == panels["780"]["run_id"] != panels["780_copy3"]["run_id"]
    assert guv["simulation"]["status"] == "PASSED_WITH_WARNINGS"
    assert guv["log_diagnostics"]["warnings"] == 118 and guv["log_diagnostics"]["actionable_warnings"] == 80


@pytest.mark.parametrize("case", ["borrowed-panel", "forged-geometry", "hidden-bvh", "swapped-model",
                                  "wrong-warning-split", "guv-borrowed-receipt", "short-worklist", "bad-parsing"])
def test_reject_inconsistent_details_even_with_plausible_totals(tmp_path, case):
    data = json.loads((SAMPLE_DATA_DIR / "oem_validation.json").read_bytes())
    checks = data["verification"]
    if case == "borrowed-panel":
        other = data["infopad_by_track"]["780"]["run_id"]
        data["fluent_tools"]["infopad_parser"]["780"]["run_id"] = other
        data["infopad_by_track"]["780_copy3"]["run_id"] = other
    elif case == "forged-geometry":
        data["geometry"]["comparisons"][0]["our_value"] += 1
    elif case == "hidden-bvh":
        checks["round8_island_temp_compat"]["full_bvh_collisions"]["gripper_vs_dynamic_hits"] = 1
    elif case == "swapped-model":
        checks["round8_island_temp_compat"]["source_fluent780_sha256"] = checks["island"]["source_fluent780_sha256"]
    elif case == "wrong-warning-split":
        log = data["fluent_tools"]["log_diagnostics"]["480"]
        log["actionable_warnings"] -= 1
        log["other_warnings"] += 1
    elif case == "guv-borrowed-receipt":
        data["historical_780_guv"]["simulation"] = data["simulations"]["780"]
    elif case == "short-worklist":
        data["oem_sim_trajectories"][1]["waypoints"][-1]["command_step"] = None
        data["fluent_tools"]["log_diagnostics"]["480"]["steps"] -= 1
    else:
        data["simulations"]["1080"]["parse_scopes"]["reparse"]["pipetting_steps"] = 31
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        read_oem_validation(path)


def test_device_redaction_and_public_scanners():
    from metabiofab_d28.sandbox.public_data import assert_no_private_leaks as public_scan
    payloads = [{"instrument_serial": "USB:TECAN,FLUENT,9876543210"}, {"serial_number": "EXAMPLE42"},
                {"remarks": "serial number: QZ-55824"}, {"note": "机号 5432"}, {"note": "98765432100123"},
                {"text": "SN_DEMO65"}, {"note": "USB:TEST,READER,A56F2"},
                {"camera": "AB0123456789", "view": "Fluent"}, {"equipmentId": 5432}, {"note": "Fluent 5432"}]
    for item in payloads:
        text = json.dumps(item, ensure_ascii=False)
        clean = checked_payload(item, "fixture")
        assert clean != item and checked_payload(clean, "fixture") == clean
        for scanner in (assert_no_private_leaks, public_scan):
            assert scanner(text)
            assert not scanner(json.dumps(clean, ensure_ascii=False))
            assert not scanner('{"time":1700000000.123,"avg_frame_rate":"123456789/1234567"}')
    assert checked_payload(payloads[0], "audit")["instrument_serial"] == "FLUENT-780-D28"
    assert checked_payload(payloads[1], "reader")["serial_number"] == "READER-200PRO-D28"
    assert checked_payload(payloads[6], "usb")["note"] == "<USB_SERIAL_REDACTED>"
    assert checked_payload(payloads[-1], "label")["note"] == "FLUENT-780-D28"
    assert redact_fluent_unit_labels("Fluent 480 / Fluent 780 / Fluent 1080") == "Fluent 480 / Fluent 780 / Fluent 1080"


@pytest.mark.parametrize("field,value", [
    (("return_transfer", "evidence_level"), "L1_AUDIT_TRAIL"),
    (("return_transfer", "duration_is_estimated"), False),
    (("return_transfer", "duration_sec"), 9.137),
    (("return_transfer", "note"), ""),
    (("summary", "fluent_return_duration_is_estimated"), False),
    (("summary", "fluent_return_evidence_level"), "L1_AUDIT_TRAIL"),
    (("ownership_13_segments", -1, "end_is_estimated"), False),
    (("tip_provenance", "after_run", "post_ui_readback_captured"), True),
    (("tip_provenance", "after_run", "evidence_level"), "L1_FLUENT_UI_READBACK"),
    (("tip_provenance", "consumed_by_gwl", "count"), 40),
])
def test_m3_cannot_promote_estimates_to_measured(field, value):
    from metabiofab_d28.evidence.build_evidence_manifest import check_replay_evidence
    m2, m3 = [read_public(SAMPLE_DATA_DIR / f"real_sync/{name}_real_run.json") for name in ("m2_water", "m3_r1_ink")]
    for run in (m2, m3):
        check_replay_evidence(run)
    assert m2["return_transfer"]["evidence_level"] == "L1_AUDIT_TRAIL"
    assert m3["return_transfer"]["evidence_level"] == "L2_DERIVED"
    assert m3["tip_provenance"]["after_run"]["tips_remaining"] == 80 - 41
    assert m3["plate_reader_xml"]["over_count"] == 12
    item = m3
    for key in field[:-1]:
        item = item[key]
    assert item[field[-1]] != value
    item[field[-1]] = value
    with pytest.raises(ValueError):
        check_replay_evidence(m3)


@pytest.fixture(scope="module")
def safe():
    return create_handler(REPO_ROOT, public_safe=True)


@pytest.mark.parametrize("verb", ["POST", "DELETE", "PATCH", "PUT", "OPTIONS", "TRACE", "CONNECT", "CUSTOM"])
def test_public_safe_rejects_writes(safe, verb):
    for path in ("/api/runs", "/media/", "/", "/sandbox/index.html"):
        status, headers, _ = request(safe, path, verb)
        assert status == 405 and b"Allow: GET, HEAD" in headers


@pytest.mark.parametrize("path", ["/media/", "/media/demo", "/api/live_state", "/.git/HEAD",
                                  "/sandbox/vendor/", "/sandbox/preview/demo", "/sandbox/%2e%2e/README.md",
                                  "/sandbox/data/real_sync/unknown.json", "/sandbox/data/%2f..%2f", "/api/run"])
def test_public_safe_denies_local_resources(safe, path):
    assert request(safe, path)[0] == request(safe, path, "HEAD")[0] == 404


def test_public_safe_release(safe, tmp_path):
    status, headers, body = request(safe, "/api/assets")
    assert status == 200 and b"Content-Security-Policy" in headers
    assert json.loads(body) == {"public_safe": True, "found_glbs": [], "media_available": {}, "live_bridge_enabled": False}
    for path in ("/sandbox/", "/sandbox/assets/app.js", "/api/oem_validation", "/api/runs/m3", "/api/health"):
        assert request(safe, path)[0] == 200
        status, _, body = request(safe, path, "HEAD")
        assert status == 200 and body == b""
    with pytest.raises(ValueError):
        create_handler(REPO_ROOT, public_safe=True, live_state_path=tmp_path / "state.json")
    dest = tmp_path / "sandbox"
    build_sandbox_data(out_dir=dest)
    extra = dest / "other.html"
    extra.write_text("extra file")
    assert request(create_handler(dest, public_safe=True), "/sandbox/other.html")[0] == 404
    index = dest / "index.html"
    index.write_text(index.read_text() + "extra content")
    with pytest.raises(ValueError):
        create_handler(dest, public_safe=True)
    index.unlink()
    index.symlink_to(REPO_ROOT / "sandbox/index.html")
    with pytest.raises(ValueError):
        create_handler(dest, public_safe=True)


def test_device_aliases_are_stable_in_all_public_samples():
    from metabiofab_d28.sandbox.public_data import SAMPLES, assert_no_private_leaks as scan
    assert len(SAMPLES) == 9
    for folder in (SAMPLE_DATA_DIR, REPO_ROOT / "sandbox/data"):
        for name in SAMPLES:
            data = read_public(folder / name)
            assert not scan(json.dumps(data, ensure_ascii=False))
            assert checked_payload(data, name) == data
            assert (folder / name).read_bytes() == (SAMPLE_DATA_DIR / name).read_bytes()


def test_rotated_boxes_and_frame_children_are_checked():
    from metabiofab_d28.fluent_tools.sim_deck import check_deck

    def component(name, x, children=None):
        return {"kind": "component", "uid": name, "name": name, "matrix": [[0, -1, 0, x]],
                "size": [1, 12, 1], "children": children or []}

    fixture = component("20 Grid Back Extension[002]", 1800, [component("nested station", 11)])
    deck = {"worktables": [{"kind": "worktable", "name": "780 Base Unit", "children": [fixture]}],
            "meta": {"units": "mm", "workspace_name": "unit", "stats": {"by_kind": {"component": 2}}}}
    result = check_deck(deck)
    assert len(result["fixed_frame_and_rails"]) == 1
    assert result["x_violation_count"] == 1 and result["x_violations"][0]["x_mm"] == [-1, 11]
    fixture["children"][0]["matrix"][0][3] = 1432.01
    assert check_deck(deck)["x_violation_count"] == 1
    fixture["children"][0]["matrix"][0][3] = 1432
    assert check_deck(deck)["x_violation_count"] == 0
    assert not check_deck(deck)["ok"]  # missing required labware
    fixture["children"].clear()
    with pytest.raises(ValueError, match="Partial"):
        check_deck(deck)


def test_ulf_rejects_missing_axes(tmp_path):
    from metabiofab_d28.fluent_tools.trajectory import build_trajectory
    trace = tmp_path / "partial.ulf.xml"
    trace.write_text('<Log MsgID="1" TimeStamp="2026-01-01 12:00:01.123" '
                     'Channel="Tecan/Fluent Control/Instrument/PathFinding/FCA 1" Severity="Info" '
                     'Message="Try-Path. Success path found!&#xA;X=183; Y=291"><ThreadId>1</ThreadId></Log>')
    with pytest.raises(ValueError, match="Missing axes"):
        build_trajectory(trace, run_id="partial", model="Fluent 780", x_range_mm=1432)


def test_tip_axis_conversion_uses_native_spacing_and_individual_z():
    from metabiofab_d28.fluent_tools.trajectory import fca_tip_xyz
    raw = dict(xyz_mm=[781., 216., 170.], spacing_mm=9.5, z_channels_mm={"Z0": 170., "Z7": 47.4})
    assert fca_tip_xyz(raw, 8) == [781., 149.5, 47.4]
    assert fca_tip_xyz(raw, 1) == [781., 216., 170.]
    assert raw["xyz_mm"] == [781., 216., 170.]
    with pytest.raises(ValueError):
        fca_tip_xyz(raw, 7)
    with pytest.raises(ValueError):
        fca_tip_xyz(dict(raw, spacing_mm=None), 8)


def test_oem_native_780_is_allowlisted() -> None:
    stations = read_public(SAMPLE_DATA_DIR / "deck_780_key_stations.json")["stations"]
    source = {
        "instrument_model": "Fluent 780", "status": "PASSED_WITH_WARNINGS", "well_pitch_mm": 9,
        "hardware_execution": False, "mode_enforced": "sim", "machine": "sim-host.example",
        "motion_plans": [
            {"timestamp": "2026-12-31 15:00:00.125", "arm": "FCA 1", "phase": "Dispense",
             "start_xyz": [905, 200, 90], "xyz": [935.15, 212.9, 37], "channel": 2, "volume_ul": 4,
             "station": "33/4", "well": "A1", "message": "192.0.2.10", "username": "private"},
            {"timestamp": "2026-12-31 15:00:03.250", "arm": "RGA", "action": "Transfer",
             "path": [[1100, 405, 80], [1150, 410, 180]], "station": "sim-host.example"},
        ],
        "completed_positions": [
            {"timestamp": "2026-12-31 15:00:01.125", "xyz_mm": [935.15, 212.9, 37.25]},
            {"timestamp": "2026-12-31 15:00:04.250", "x_mm": 1150, "y_mm": 410, "z_mm": 180},
        ],
    }
    a = build_trajectory("780", source, stations)
    assert a["status"] == "PASSED_WITH_WARNINGS" and a["step_count"] == 2
    fca, rga = a["waypoints"]
    assert fca["mapping"] == "direct_780" and fca["delta_mm"] == 0
    assert fca["channel"] == 2 and fca["mapped_xyz_mm"] == fca["oem_xyz_mm"]
    assert fca["station_delta_xy_mm"] == .5 and fca["completion_delta_mm"] == .25
    assert rga["arm"] == "RGA" and rga["channel"] is None and rga["station_delta_xy_mm"] is None
    assert rga["mapped_xyz_mm"] == [1150, 410, 180] and a["duration_sec"] == 4.125
    assert not any(value in json.dumps(a) for value in ("sim-host.example", "private", "192.0.2.10", "username"))


def test_oem_no_fake_native_motion_or_zero_precision() -> None:
    assert build_trajectory("780", {"status": "FAILED", "motion_plans": []}, {}) is None
    t = build_trajectory("780", {"waypoints": [{"xyz_mm": [123, 230, 41]}]}, {})
    w = t["waypoints"][0]
    assert t["status"] == "UNKNOWN" and t["timing"] == "illustrative" and t["well_pitch_mm"] is None
    assert w["completion_delta_mm"] is w["station_delta_xy_mm"] is w["volume_ul"] is None
    assert not w["arrival_recorded"] and not w["completed_positions"]
    for bad in [{"hardware_execution": True}, {"mode_enforced": "real"}, {"instrument_model": "1080"},
                {"motion_plans": [{"xyz": [1, 2, float("nan")]}]}, {"motion_plans": [{"xyz": [1, 2]}]}]:
        with pytest.raises(ValueError):
            build_trajectory("780", bad, {})


def test_oem_780_v1_step_join_and_timing() -> None:
    # Native v1 uses one-based command/well numbers, zero-based volume keys, and
    # distinct plan timestamps. Multiple plans may share a single command.
    stamps = [f"2026-12-31T12:00:0{i}.000" for i in range(6)]
    xyz = [[934.85, 212.5, 60], [934.85, 212.5, 44], [934.85, 203.5, 44]]
    plans = [{"step": s, "timestamp": stamps[2*i], "arm": "FCA 1", "xyz_mm": xyz[i],
              "waypoints": [{"xyz_mm": v} for v in [xyz[max(i-1, 0)], xyz[i]]]} for i, s in enumerate([2, 2, 4])]
    trace = {"schema_version": "oem_sim_3d_trajectory_v1", "mode": "sim", "instrument_model": "780",
             "steps": [{"step": s, "action": "dispense", "well": w, "channels_ul": {"0": 8}}
                       for s, w in [(2, 1), (4, 2)]],
             "motion_plans": plans,
             "completed_positions": [dict(p, timestamp=stamps[2*i+1]) for i, p in enumerate(plans)]}
    t = build_trajectory("780", trace, {})
    assert t["duration_sec"] == 5 and t["well_pitch_mm"] == 9
    assert [w["t_sec"] for w in t["waypoints"]] == [1, 3, 5]
    assert [w["well"] for w in t["waypoints"]] == ["A1", "A1", "B1"]
    assert all(w["channel"] == 1 and w["volume_ul"] == 8 for w in t["waypoints"])
    assert all(w["completion_delta_mm"] == 0 for w in t["waypoints"])
    assert build_trajectory("780", trace, {}) == t
    trace["steps"][1]["well"] = 3
    assert build_trajectory("780", trace, {})["well_pitch_mm"] is None


def test_optional_export_selection_and_redaction(tmp_path: Path) -> None:
    # A temporary export fixture. No files are placed in a local OEM archive.
    assert optional_trajectory(tmp_path, "480", {}) is None
    assert optional_trajectory(tmp_path, "780_copy3", {}) is None
    (tmp_path / "run").mkdir()
    for key, model, folder in [("780_copy3", "780", tmp_path / "run"), ("480", "480", tmp_path)]:
        source = {"mode": "sim", "instrument_model": model, "status": "PASSED", "hardware_execution": False,
                  "run_id": "SAMPLE-ONLY", "username": "sim-host.example", "host": "192.0.2.10",
                  "motion_plans": [{"arm": "FCA", "action": "Move", "xyz_mm": [130, 240, 95]},
                                   {"arm": "RGA", "action": "Grip", "xyz_mm": [712.5, 155, 21]}]}
        (folder / f"oem_{key}_sim_3d_trajectory.json").write_text(json.dumps(source))
    # Unverified fixture imports must never replace the production track selection.
    tracks = [optional_trajectory(tmp_path, key, {}) for key in ("780_copy3", "480")]
    assert [t["track_id"] for t in tracks] == ["780_copy3", "480"]
    assert [t["instrument_model"] for t in tracks] == ["780", "480"]
    validate_trajectories(tracks)
    for item in (tracks[0], tracks[-1]):
        assert item["waypoints"][1]["mapped_xyz_mm"] == [712.5, 155, 21]
        assert all(r["delta_mm"] == 0 for r in item["waypoints"])
        text = json.dumps(item)
        assert not assert_no_private_leaks(text, item["track_id"])
        assert not any(v in text for v in ["SAMPLE-ONLY", "sim-host.example", "192.0.2.10", "username"])
    with pytest.raises(ValueError):
        validate_trajectories([*tracks, tracks[0]])
    with pytest.raises(ValueError):
        validate_trajectories([dict(tracks[-1], instrument_model="1080")])
    tracks[0]["waypoints"][0]["path"][0]["mapped_xyz_mm"][0] += .01
    with pytest.raises(ValueError):
        validate_trajectories(tracks)


@pytest.mark.parametrize("invalid", [
    {"instrument_model": "780"}, {"mode": "hardware"}, {"hardware_execution": True},
    {"motion_plans": [{"arm": "MCA96", "xyz_mm": [0, 0, 0]}]},
])
def test_optional_export_refuses_contradictory_data(tmp_path: Path, invalid) -> None:
    fixture = {"mode": "sim", "instrument_model": "480",
               "motion_plans": [{"arm": "FCA", "xyz_mm": [50, 50, 10]}], **invalid}
    (tmp_path / "oem_480_sim_3d_trajectory.json").write_text(json.dumps(fixture))
    with pytest.raises(ValueError):
        optional_trajectory(tmp_path, "480", {})


def test_optional_export_checks_receipt_and_preserves_full_xyz(tmp_path: Path) -> None:
    run = "example-run"
    folder = tmp_path / run
    folder.mkdir()
    xyz = [201.12345678, 400.125, 79.1]
    path = folder / "oem_480_sim_3d_trajectory.json"
    path.write_text(json.dumps({"run_id": run, "instrument_model": "Fluent 480", "mode": "sim",
                                "x_range_mm": 932, "waypoints": [xyz]}))
    receipt_path = folder / "oem_sim_receipt.json"
    receipt_path.write_text(json.dumps({"run_id": run, "mode_enforced": "sim", "status": "PASSED_WITH_WARNINGS",
                                       "artifact_sha256": {path.name: sha256_file(path)}}))
    track = optional_trajectory(tmp_path, "480", {})
    assert track["run_id"] == "local-480" and track["status"] == "PASSED_WITH_WARNINGS"
    assert track["waypoints"][0]["mapped_xyz_mm"] == xyz
    path.write_text(path.read_text() + " ")
    with pytest.raises(ValueError, match="Conflicting receipt"):
        optional_trajectory(tmp_path, "480", {})


@pytest.mark.parametrize("model,count,channel", [(480, 3, 1), (480, 4, 1), (780, 8, 8)])
def test_generic_simulated_water_layout(model, count, channel):
    from metabiofab_d28.fluent_tools import copy3
    from metabiofab_d28.fluent_tools.sim_deck import water_worklist
    worklist = copy3.worklist(model, count)
    rows = water_worklist(worklist, model=model)
    assert [row["well"] for row in rows[1::2]] == list(range(1, count+1))
    assert sum(row["volume_ul"] for row in rows[1::2]) == 100 * count
    assert copy3.CHANNEL[model] == channel
    assert copy3.RANGES[model] == FLUENT_FAMILY_SPECS[str(model)]["instrument_x_range_mm"]
    for bad in (worklist.replace(b"W1;", b"W;"), worklist.replace(b";100;", b";101;"), worklist + b"D;"):
        with pytest.raises(ValueError):
            water_worklist(bad, model=model)


def test_public_trajectory_tools_and_reference():
    from metabiofab_d28.fluent_tools import compare_copy3, export_verified_780, export_verified_trajectory
    from metabiofab_d28.fluent_tools.alignment import REFERENCE, SITES
    from metabiofab_d28.real_sync.parse_fluent_gwl import position_to_station_xyz
    assert export_verified_780 is export_verified_trajectory
    assert callable(compare_copy3)
    stations = read_public(REFERENCE)["stations"]
    assert all(station in stations for station, _ in SITES.values())
    track = read_oem_validation()["oem_sim_trajectories"][0]
    for waypoint in track["waypoints"]:
        if waypoint["station"] == "33/4":
            well = "ABCDEFGH".index(waypoint["well"][0]) + 1
            xyz = position_to_station_xyz("33/4", well, stations)["local_xyz_m"]
            assert [round(v * 1000, 6) for v in xyz[:2]] == waypoint["reference_xy_mm"]
