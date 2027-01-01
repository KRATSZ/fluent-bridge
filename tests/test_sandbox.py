"""Offline reproducibility, privacy and HTTP contract, without binding a port."""

import io
import json
import tempfile
import unittest
from pathlib import Path

from metabiofab_d28.evidence import assert_no_private_leaks, sanitize_obj, sanitize_text
from metabiofab_d28.evidence.build_evidence_manifest import build_manifest
from metabiofab_d28.real_sync.live_readonly_bridge import create_readonly_handler
from metabiofab_d28.sandbox import compile_nl_storyboard, validate_storyboard
from metabiofab_d28.sandbox.build_sandbox import REPO_ROOT, build_sandbox_data
from metabiofab_d28.sandbox.oem_validation import read_oem_validation
from metabiofab_d28.sandbox.public_data import (
    SAMPLE_DATA_DIR, RUN_IDS, checked_payload, compact, read_public, write_public_json,
)
from metabiofab_d28.sandbox.serve import create_handler


def request(handler, target, method="GET"):
    class Connection:
        def makefile(self, *args):
            return io.BytesIO(f"{method} {target} HTTP/1.0\r\nHost: sim-host.example\r\n\r\n".encode())

        def sendall(self, data):
            output.write(data)

    output = io.BytesIO()
    handler(Connection(), ("192.0.2.10", 1234), None)
    headers, body = output.getvalue().split(b"\r\n\r\n", 1)
    return int(headers.split()[1]), headers, body


class Samples(unittest.TestCase):
    def test_clean_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = build_sandbox_data(out_dir=root, from_sample=True)
            self.assertEqual(manifest["evidence"], build_manifest())
            self.assertEqual(manifest["evidence"]["original_files_verified"], 0)
            self.assertEqual(manifest["preset_count"], 5)
            self.assertEqual(manifest["renderer"], "procedural")

            def tree(folder):
                return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

            self.assertEqual(tree(root), tree(REPO_ROOT / "sandbox"))
            self.assertEqual(request(create_handler(root), "/sandbox/index.html")[0], 200)
            self.assertRaises(ValueError, build_sandbox_data, out_dir=root, from_sample=False)

    def test_compact_samples(self):
        for folder in (SAMPLE_DATA_DIR, REPO_ROOT / "sandbox/data"):
            for path in folder.rglob("*.json"):
                self.assertEqual(path.read_bytes(), (compact(json.loads(path.read_bytes())) + "\n").encode())

    def test_storyboards_are_non_operational(self):
        presets = json.loads((REPO_ROOT / "sandbox/data/presets.json").read_bytes())
        for row in presets:
            storyboard = compile_nl_storyboard(row["prompt"], row["id"])
            self.assertEqual(storyboard, row["storyboard"])
            validate_storyboard(storyboard)
            storyboard["steps"][0]["non_operational"] = False
            self.assertRaises(ValueError, validate_storyboard, storyboard)
        self.assertRaises(ValueError, validate_storyboard, {"non_operational": False})

    def test_three_recordings(self):
        water, ink, island = [read_public(SAMPLE_DATA_DIR / f"real_sync/{name}.json") for name in RUN_IDS]
        for run, measured in ((water, 96), (ink, 84), (island, 96)):
            self.assertEqual(len(run["ownership_13_segments"]), 13)
            plate = run["plate_reader_xml"]
            self.assertEqual(plate["measured_count"], measured)
            self.assertEqual(plate["over_count"], 96 - measured)
            self.assertTrue(all(plate["wells"][w]["value"] is None for w in plate["over_wells"]))
        self.assertEqual(water["summary"]["tip_27_4_consumed"], 8)
        self.assertEqual(ink["summary"]["tip_27_4_consumed"], 41)
        self.assertEqual(island["summary"]["event_count"], 58)
        self.assertFalse(island["summary"]["fluent_dispense_executed"])

    def test_historical_boundary(self):
        data = read_oem_validation()
        self.assertEqual(data["geometry"]["summary_counts"]["exact_matches"], 38)
        self.assertEqual(len(data["geometry"]["comparisons"]), 44)
        self.assertEqual([r["bvh_hits"] for r in data["verification"].values() if "scope" in r], [0] * 6)
        self.assertEqual(data["simulations"]["1080"]["status"], "PASSED_WITH_WARNINGS")
        current = data["simulations"]["780"]
        self.assertEqual(current["status"], "PASSED_WITH_WARNINGS")
        self.assertTrue(current["method_started"] and current["workspace_unchanged"])
        self.assertTrue(current["methods_unchanged"] and current["isolated"])
        self.assertFalse(current["database_unchanged"])
        self.assertEqual(len(current["worktable"]["static_box_overlaps"]), 1)
        self.assertEqual(data["fluent_tools"]["infopad_parser"]["780"]["capture_scope"], "method_post_run")
        log = data["fluent_tools"]["log_diagnostics"]["780"]
        self.assertEqual((log["errors"], log["warnings"], sum(log["warning_categories"].values())), (0, 118, 118))
        block = data["prior_780_startup"]["simulation"]
        self.assertFalse(block["workspace_unchanged"])
        self.assertFalse(block["method_started"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invalid.json"
            block["method_started"] = True
            path.write_text(compact(data), encoding="utf-8")
            self.assertRaises(ValueError, read_oem_validation, path)

    def test_native_water_and_mapped_tracks(self):
        tracks = read_oem_validation()["oem_sim_trajectories"]
        self.assertEqual([r["track_id"] for r in tracks], ["780_copy3", "480", "1080", "780"])
        counts = [(39, 131, 215, 8, 800), (19, 68, 119, 4, 400), (8, 25, 39, 3, 45), (41, 127, 225, 8, 800)]
        for track, expected in zip(tracks, counts):
            self.assertEqual((track["step_count"], track["plan_vertex_count"], track["completed_position_count"],
                              track["well_count"], track["dispensed_ul"]), expected)
            self.assertEqual(track["aspirated_ul"], track["dispensed_ul"])
            self.assertEqual(track["status"], "PASSED_WITH_WARNINGS")
        native = tracks[-1]
        self.assertEqual(native["run_id"], "sim-780-guv")
        self.assertEqual((len(native["initial_positions"]), native["paired_plan_count"]), (13, 39))
        self.assertEqual(native["max_first_report_delta_mm"], 243.62)
        water = [w for w in native["waypoints"] if w["action"] in ("Aspirate", "Dispense")]
        self.assertEqual(len(water), 16)
        self.assertEqual([w["well"] for w in water if w["action"] == "Dispense"], [c+"1" for c in "ABCDEFGH"])
        self.assertTrue(all(w["volume_ul"] == 100 and w["completion_delta_mm"] == 0 for w in water))
        self.assertEqual(native["waypoints"][23]["oem_xyz_mm"], [809.42, 377.98, 57])
        manifest = read_public(REPO_ROOT / "sandbox/data/manifest.json")
        self.assertEqual(manifest["oem_default_track"], "780_copy3")
        self.assertEqual(manifest["oem_trajectory_models"], ["780", "480", "1080", "780"])

    def test_reject_inconsistent_sample(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invalid.json"
            for field, value in (("run_id", "different"), ("completed_position_count", 212),
                                 ("well_count", 7), ("paired_plan_count", 41), ("aspirated_ul", 0)):
                data = read_oem_validation()
                data["oem_sim_trajectories"][0][field] = value
                path.write_text(compact(data), encoding="utf-8")
                with self.subTest(field=field):
                    self.assertRaises(ValueError, read_oem_validation, path)

    def test_privacy_patterns_are_generic(self):
        for value in ("DESKTOP-EXAMPLE", "3" * 9, "user=example", "person@example.org"):
            self.assertNotEqual(sanitize_text(value), value)
            hits = assert_no_private_leaks(value, "input")
            self.assertTrue(hits)
            self.assertNotIn(value, " ".join(hits))
        self.assertEqual(sanitize_obj({"operator": "example", "nested": [{"host": "example"}]}),
                         {"nested": [{}]})
        for data in ({"raw": "<X3D>"}, {"nested": {"apiKey": None}}, {"log": "raw.ulf"}):
            self.assertRaises(ValueError, checked_payload, data, "input")

    def test_batch_checked_before_any_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = (Path(tmp) / name for name in ("a.json", "b.json"))
            self.assertRaises(ValueError, write_public_json, {a: {}, b: {"serial": "example"}})
            self.assertFalse(a.exists())
            self.assertFalse(b.exists())


class HTTPContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.handlers = (create_handler(), create_readonly_handler())

    def test_allowlisted_endpoints(self):
        for handler in self.handlers:
            for route in ("health", "live_state", "oem_validation", "runs", "runs/m2", "runs/m3", "runs/island"):
                code, headers, body = request(handler, "/api/" + route)
                self.assertEqual(code, 200)
                self.assertIn(b"X-D28-Sandbox: readonly", headers)
                self.assertIsInstance(json.loads(body), dict)
            code, headers, body = request(handler, "/api/live_state", "HEAD")
            self.assertEqual((code, body), (200, b""))
            self.assertNotIn(b"Content-Length: 0", headers)

    def test_read_only_even_without_flag(self):
        self.assertRaises(ValueError, create_handler, readonly_only=False)
        for handler in self.handlers:
            for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "MOVE"):
                code, headers, body = request(handler, "/api/live_state", method)
                self.assertEqual(code, 405)
                self.assertIn(b"Allow: GET, HEAD", headers)

    def test_only_bundled_files_exposed(self):
        handler = self.handlers[0]
        for route in ("/README.md", "/sandbox/data/", "/api/runs/other", "/sandbox/../README.md"):
            self.assertEqual(request(handler, route)[0], 404)
        self.assertEqual(request(handler, "/sandbox/")[0], 200)
        self.assertEqual(request(handler, "/sandbox/vendor/three.module.js")[0], 200)
