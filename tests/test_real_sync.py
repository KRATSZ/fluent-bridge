"""Small synthetic inputs for worklists, telemetry and measurement records."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from metabiofab_d28 import real_sync as sync
from metabiofab_d28.evidence.common import parse_tecan_xml
from metabiofab_d28.real_sync.live_readonly_bridge import collect_live_state

WORKLIST = ("C;example\nA;15ml x 12 Channel SBS Trough[001];;;1;;50;;;3;\n"
            "D;96 Well Flat[001];;;1;;50;;;3;\nW;\nB;\n")


class ReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def fixture(self, text, name="input.txt"):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_coordinates(self):
        self.assertEqual(sync.well_index_to_name(44), "D6")
        for i in range(1, 97):
            self.assertEqual(sync.well_name_to_index(sync.well_index_to_name(i)), i)
        for i in (0, True, 97, -3):
            self.assertRaises(ValueError, sync.well_index_to_name, i)
        for name in ("", "A13", "I1", "A0"):
            self.assertRaises(ValueError, sync.well_name_to_index, name)
        self.assertEqual(len(sync.load_deck_stations()["33/4"]["center_m"]), 3)

    def test_worklist(self):
        parsed = sync.parse_gwl(WORKLIST)
        self.assertEqual(parsed["tip_27_4"]["consumed"], 2)
        self.assertEqual(parsed["tip_27_4"]["final_remaining"], 94)
        self.assertEqual(parsed["plate_33_4_wells"]["A1"]["water_ul"], 50)
        self.assertEqual(parsed["transfer_count"], 1)
        self.assertRaises(ValueError, sync.parse_gwl, WORKLIST.splitlines()[2])

    def test_evidence_alignment(self):
        audit = self.fixture(
            "2026-01-01 12:00:00.000;;Run Status;demo;;;Running;\n"
            "2026-01-01 12:00:01.000;;Statement;demo;;LoadWorklist;Source file: a.gwl, Target file: b.gwl;\n"
            "2026-01-01 12:00:31.000;;Run Status;demo;;;Run finished successfully.;\n")
        run, = sync.parse_audit_trail(audit)["runs"]
        self.assertEqual(run["status"], "succeeded")
        parsed = sync.parse_gwl(WORKLIST)
        scheduled = sync.schedule_gwl_on_audit_window(parsed, run)
        self.assertEqual(scheduled["step_evidence_level"], sync.EVIDENCE_L2_WORKLIST_SCHEDULED)
        actions = ["GetDiTi", "Aspirate", "Dispense", "DropDiTi", "TransferLabware RGA"]
        trace = sync.parse_trace_log([self.fixture("".join(
            f"2026-01-01 12:00:0{i}.000 INFO {a}\n" for i, a in enumerate(actions, 2)))])
        aligned = sync.schedule_gwl_on_audit_window(parsed, run, trace_events=trace)
        self.assertEqual(aligned["step_evidence_level"], sync.EVIDENCE_L2_TRACE_LOG)
        for event in trace:
            event["epoch_sec"] += 120
        self.assertFalse(sync.schedule_gwl_on_audit_window(parsed, run, trace_events=trace)["trace_aligned"])

    def test_ui_readback(self):
        path = self.fixture(json.dumps({"dialogs": [{"body_text": "1 in use on worktable (88 tips)"}]}))
        state = sync.parse_fluent_ui_tip_readback(path, repo_root=self.root / "elsewhere")
        self.assertEqual(state["source_file"], path.name)
        self.assertEqual(state["tips_remaining"], 88)
        self.assertEqual(state["evidence_level"], sync.EVIDENCE_L1_FLUENT_UI_READBACK)

    def plate(self, first="0.1"):
        wells = "".join(f'<Well Pos="{sync.well_index_to_name(i)}" Type="Single">'
                        f'<Single Status="Measured">{first if i == 1 else "0.1"}</Single></Well>'
                        for i in range(1, 97))
        return self.fixture(
            '<MeasurementResultData><Script><ReadingLabel name="demo">'
            '<ReadingFilter usage="ABS" wavelength="6000"/></ReadingLabel></Script>'
            '<Section Name="demo" Time_Start="2026-01-01T00:01:00Z" Time_End="2026-01-01T00:02:00Z">'
            '<Errors/><Warnings/><Parameters><Parameter Name="Mode" Value="Absorbance"/>'
            '<Parameter Name="Wavelength" Value="600" Unit="nm"/></Parameters>'
            f'<Data Cycle="1">{wells}</Data></Section></MeasurementResultData>')

    def test_measurement_and_ownership(self):
        result = sync.parse_infinite200_xml(self.plate(), expected_task_name="demo")
        self.assertTrue(result["d28_od600_strict_pass"])
        segments = sync.map_to_standard_13_segments(xml_parsed=result)
        self.assertEqual(len(segments), 13)
        self.assertFalse(segments[0]["executed"])
        self.assertEqual(segments[7]["evidence_level"], sync.EVIDENCE_L1_RAW_XML)
        self.assertEqual(segments[7]["duration_sec"], 60)
        self.assertIn(sync.EVIDENCE_L3_KINEMATIC_INTERP, {s["evidence_level"] for s in segments})

    def test_over_preserved(self):
        path = self.plate("OVER")
        result = sync.parse_infinite200_xml(path)
        self.assertEqual(parse_tecan_xml(path)["over_wells"], ["A1"])
        self.assertIsNone(result["wells"]["A1"]["value"])
        self.assertFalse(result["d28_od600_strict_pass"])
        self.assertRaises(ValueError, sync.parse_infinite200_xml, path, allow_over=False)

    def test_ambiguous_or_invalid_readings(self):
        for val in ("NaN", "1e999", "OVER<x/>", "", "1.2.3"):
            self.assertRaises(ValueError, sync.parse_infinite200_xml, self.plate(val))
        original = self.plate().read_text()
        for old, new in (("H12", "A1"), ("<Warnings/>", "<Warnings>review</Warnings>"),
                         ('Unit="nm"', 'Unit="m"'), ('Cycle="1"', 'Cycle="2"')):
            self.assertRaises(ValueError, sync.parse_infinite200_xml, self.fixture(original.replace(old, new)))

    def test_events_ledger_and_faults(self):
        events = [{"createTime": f"2026-01-01 12:00:0{i}", "stepName": str(i)} for i in (0, 3)]
        report = sync.parse_synpan_events_json(self.fixture(json.dumps(events)))
        self.assertEqual(report["event_count"], 2)
        self.assertEqual(report["events"][-1]["task_t_sec"], 3)
        self.assertEqual(report["evidence_level"], sync.EVIDENCE_L1_SYNPAN_EVENT)
        ledger = {"report": {"startedAt": "2026-01-01T00:00:00Z", "finishedAt": "2026-01-01T00:01:00Z"}}
        self.assertEqual(sync.parse_cycle_ledger(self.fixture(json.dumps(ledger)))["task_duration_sec"], 60)
        self.assertTrue(sync.parse_synpan_error_log(self.fixture("FormatException: OVER")))

    def test_local_readonly_projection(self):
        data = {"connected": True, "readonly_guaranteed": True, "source_mode": "live_readonly",
                "captured_at": datetime.now(timezone.utc).isoformat(), "fluent_mode": "Simulated",
                "tip_27_4_remaining": 50, "systemsw_running": "yes", "synpan_running_tasks": False,
                "plate_positions": {"33/4": {"occupied": True, "id": 1}, "elsewhere": {"occupied": False}},
                "untrusted_extra": "internal note"}
        state = collect_live_state(self.fixture(json.dumps(data)))
        self.assertTrue(state["connected"])
        self.assertEqual(state["tip_27_4_remaining"], 50)
        self.assertEqual(state["plate_positions"], {"33/4": {"occupied": True}})
        self.assertIsNone(state["systemsw_running"])
        self.assertIsNone(state["synpan_running_tasks"])
        self.assertNotIn("untrusted_extra", state)

    def test_archive_on_missing_stale_future_or_invalid(self):
        now = datetime.now(timezone.utc)
        data = {"connected": True, "readonly_guaranteed": True, "source_mode": "live_readonly",
                "captured_at": now.isoformat(), "fluent_mode": "Real"}
        offline = collect_live_state()
        self.assertFalse(offline["connected"])
        self.assertEqual(offline["source_mode"], "archive_fallback")
        self.assertEqual(offline["tip_27_4_remaining"], 39)
        self.assertFalse(offline["tip_provenance"]["post_ui_readback_captured"])
        for patch in ({"captured_at": (now + timedelta(seconds=120)).isoformat()},
                      {"captured_at": (now - timedelta(seconds=120)).isoformat()},
                      {"connected": 1}, {"fluent_mode": "other"}, {"readonly_guaranteed": False}):
            self.assertEqual(collect_live_state(self.fixture(json.dumps({**data, **patch}))), offline)
        self.assertEqual(collect_live_state(self.fixture("{")), offline)
        self.assertEqual(collect_live_state(self.root / "missing"), offline)
