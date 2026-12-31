"""Offline tests. All IDs, orders, device replies and XML are synthetic."""
from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.response import addinfourl

import synpan_run
from synpan_bridge import client as c, xml_reader as xml


def measurement(name="blank", over=()):
    wells = []
    for pos in xml.POSITIONS:
        value = "OVER" if pos in over else "0.0150"
        wells.append(f'<Well Pos="{pos}" Type="Single"><Single Status="Measured">{value}</Single></Well>')
    return (f'<MeasurementResultData><Script><Steps xmlns="urn:test"><ReadingLabel name="{name}">'
            '<ReadingFilter usage="ABS" wavelength="6000"/></ReadingLabel></Steps></Script>'
            f'<Section Name="{name}"><Errors/><Warnings/><Parameters>'
            '<Parameter Name="Mode" Value="Absorbance"/><Parameter Name="Wavelength" Value="600" Unit="nm"/>'
            '</Parameters><Data Cycle="1">' + "".join(wells) +
            '</Data></Section></MeasurementResultData>').encode()


def snapshot():
    return dict(craftVersion=1, id="recipe", name="water", nodeData='[{"v":1}]',
                res1='{"unit":"模拟"}', version=1, extra="ignored")


def config(folder):
    return {
        "bridge_url": "http://localhost:30081/exp/", "workcell_id": "cell",
        "fluent_equipment_id": "handler", "reader_equipment_id": "reader",
        "material": {"name": "blank", "id": "plate", "kind": "example"},
        "handoff_sites": {
            "3-1": {"position_id": "1", "location": "input", "location_another_name": "in"},
            "4-1": {"position_id": "2", "location": "output", "location_another_name": "out"},
        },
        "reference_order_no": "template", "frozen_craft_sha256": c.snapshot_hash(snapshot()),
        "known_empty_sha256": [], "documents_dir": str(folder), "poll_interval_s": 0.001,
        "task_timeout_s": 0.05, "xml_timeout_s": 0.01,
    }


class MockBridge:
    def __init__(self, folder):
        self.calls, self.writes = [], []
        self.cell = "other"
        self.docs = folder
        self.plate = "3-1"
        self.simulation = False
        self.running = False
        self.reserved = None
        self.reader = "free"
        self.task = {}
        self.ticks = 0
        self.over = []
        self.start_failure = None
        self.failed = [{"componentStatus": "执行错误", "stepId": "step", "equipmentId": "reader"}]
        self.ref = dict(id="ref", orderNo="template", taskIds="old", islandId="cell",
                        craftId="recipe", craftNo="example", craftName="water",
                        craftSnapshot=json.dumps(snapshot()), tasks=[dict(id="old")])
        self.material = {"id": "plate", "materielName": "blank", "locationId": 2,
                         "workCellId": "cell", "location": "stale display"}
        self.hook = lambda path, result: result

    @property
    def sent(self):
        return [path for path, _ in self.writes]

    def stuck(self):
        self.running, self.plate, self.reader = True, None, "working"
        self.task = dict(id="active", taskStatus=3, taskName="stuck")

    def post(self, path, body, *, write=False):
        self.calls.append((path, copy.deepcopy(body)))
        if write:
            assert path in c.WRITES
            self.writes.append(self.calls[-1])
        else:
            assert path in c.READS | {c.SELECT}
        result = self.respond(path, body)
        return self.hook(path, copy.deepcopy(result))

    def respond(self, path, body):
        if path == c.SELECT:
            self.cell = body["currentCellId"]
            return True
        if path == c.CELL:
            return {"workCellId": self.cell}
        assert self.cell == "cell"
        if path == c.SIM:
            return self.simulation
        if path == c.OVERVIEW:
            return dict(runningTaskNum=int(self.running), runningEquipmentNum=int(self.reader != "free"))
        if path == c.RUNNING:
            return [self.task] if self.running else []
        if path == c.DEVICE:
            key = body["equipmentId"]
            return dict(equipmentId=key, equipmentStatus=self.reader if key == "reader" else "free")
        if path == c.SITES:
            return [dict(coordinate=key, positionId=i, equipmentId="handler",
                         positionOccupancyStatus="plate" if key == self.plate else None,
                         occupationTaskId=self.reserved) for i, key in enumerate(("3-1", "4-1"), 1)]
        if path == c.MATERIALS:
            return [self.material]
        if path == c.QUERY:
            assert body["id"] == "plate"
            return {"records": [self.material]}
        if path == c.UPDATE:
            self.plate = {1: "3-1", 2: "4-1"}[body["locationId"]]
            return True
        if path == c.ORDERS:
            return {"records": [self.ref]}
        if path == c.ORDER:
            return {"order": self.ref if body["id"] == "ref" else self.order}
        if path == c.ADD:
            self.order = dict(body, id="new", orderNo="fresh", tasks=[])
            return "new"
        if path == c.EXAMINE:
            assert body == {"id": "new", "orderStatus": 3}
            return True
        if path == c.DEPLOY:
            assert body == {"id": "new"}
            draft = next(b for p, b in self.writes if p == c.ADD)
            self.task = dict(draft["tasks"][0], id="active", orderId="new", taskStatus=2)
            self.order["tasks"] = [self.task]
            return True
        if path in (c.START, c.START_ORDER, c.SKIP):
            assert body == {"id": {c.START: "active", c.START_ORDER: "new", c.SKIP: "step"}[path]}
            if path == c.START and self.start_failure:
                raise self.start_failure
            self.running, self.reader, self.plate, self.ticks = True, "working", None, 2
            self.task["taskStatus"] = 3
            return True
        if path == c.TASK:
            assert body == {"id": "active"}
            if self.ticks > 0:
                self.ticks -= 1
                if not self.ticks:
                    self.task["taskStatus"] = 8
                    self.running, self.reader, self.plate = False, "free", "4-1"
                    if c.SKIP not in self.sent:
                        data = measurement(self.task["taskName"], self.over)
                        (self.docs / "new.xml").write_bytes(data)
            return {"task": self.task}
        if path == c.LOG:
            assert body == {"taskId": "active"}
            return self.failed
        raise AssertionError(path)


class XMLTests(unittest.TestCase):
    def test_valid_plate_csv(self):
        plate = xml.read_plate(measurement(), "blank")
        self.assertEqual(len(plate.values), 96)
        self.assertEqual(len(plate.csv_bytes().splitlines()), 97)
        self.assertIn(b"H12,0.0150", plate.csv_bytes())

    def test_reject_malformed_data(self):
        raw = measurement()
        for old, new in [
            (b"MeasurementResultData", b"Test"), (b"<Errors/>", b"<Errors>1</Errors>"),
            (b"<Warnings/>", b"<Warnings><Warning/></Warnings>"),
            (b'Section Name="blank"', b'Section Name="other"'),
            (b'ReadingLabel name="blank"', b'ReadingLabel name="other"'),
            (b"Absorbance", b"Other"), (b"6000", b"600"), (b'Value="600"', b'Value="500"'),
            (b'Cycle="1"', b'Cycle="2"'), (b"H12", b"A1"), (b"H12", b"H13"),
            (b"Measured", b"Unknown"), (b"0.0150", b"NaN"), (b"0.0150", b"1,2"),
            (b"<Errors/>", b"<Errors/><Errors/>"), (b"Single", b"Multiple"),
        ]:
            with self.subTest(old=old), self.assertRaises(xml.MeasurementError):
                xml.read_plate(raw.replace(old, new), "blank")
        bad = [raw[:raw.index(b'<Well Pos="H12"')] + raw[raw.index(b"</Data>"):],
               b"<!DOCTYPE x>" + raw, b"\0" + raw, raw[:-1], b"x" * (xml.MAX_BYTES + 1)]
        for data in bad:
            with self.assertRaises(xml.MeasurementError):
                xml.read_plate(data, "blank")

    def test_all_over_positions_reported(self):
        data = measurement(over=["A1", "B2"]).replace(b'="Measured">OVER', b'="Overflow">OVER')
        with self.assertRaises(xml.MeasurementError) as err:
            xml.read_plate(data, "blank")
        self.assertEqual(err.exception.over_wells, ["A1", "B2"])
        self.assertEqual(err.exception.measured, 94)

    def test_historical_hash_rejected(self):
        raw = measurement()
        with self.assertRaisesRegex(xml.MeasurementError, "historical"):
            xml.read_plate(raw, "blank", known_empty_sha256=[hashlib.sha256(raw).hexdigest().upper()])

    def test_offline_cli_without_bridge(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "read.xml"
            out = path.with_suffix(".csv")
            site = Path(td) / "site.local.json"
            site.write_text('{"known_empty_sha256":[]}')
            for over, expected in [(["C1"], 1), ([], 0)]:
                path.write_bytes(measurement(over=over))
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout), patch.object(c.HttpBridge, "post", side_effect=AssertionError):
                    rc = synpan_run.main(["--site", str(site), "verify-xml", str(path), "--task-name",
                                          "blank", "--csv", str(out), "--json"])
                self.assertEqual(rc, expected)
                self.assertEqual(json.loads(stdout.getvalue())["ok"], not expected)
                self.assertEqual(out.exists(), not expected)


class TransportTests(unittest.TestCase):
    def test_loopback_only(self):
        for base in ["https://localhost/exp/", "http://example.invalid/exp/", "http://0.0.0.0/exp/",
                     "http://localhost/exp/?q", "http://[::]/exp/", "http://localhost@localhost/exp/"]:
            with self.subTest(base=base), self.assertRaises(c.BridgeError):
                c.HttpBridge(base)
        self.assertEqual(c.HttpBridge("http://localhost/exp/").base, "http://127.0.0.1:80/exp/")
        bridge = c.HttpBridge("http://[::1]:30081/exp/")
        for path in [c.ADD, "../", "http://example.invalid"]:
            with self.assertRaises(c.BridgeError):
                bridge.post(path, {})

    def test_urllib_post_does_not_use_proxy_or_follow_redirect(self):
        bridge = c.HttpBridge("http://localhost:30081/exp/")
        self.assertFalse(any(isinstance(h, c.request.ProxyHandler) for h in bridge.opener.handlers))
        response = addinfourl(io.BytesIO(), {"location": "http://example.invalid/"},
                              bridge.base, code=302)
        response.msg = "moved"
        with patch.object(c.request.HTTPHandler, "http_open", return_value=response) as opened:
            bridge = c.HttpBridge(bridge.base)
            with self.assertRaisesRegex(c.BridgeError, "redirect"):
                bridge.post(c.SELECT, {})
            self.assertEqual(opened.call_count, 1)

    def test_timeout_and_bad_envelopes(self):
        bridge = c.HttpBridge("http://localhost/exp/")
        with patch.object(bridge.opener, "open", side_effect=TimeoutError) as opened:
            with self.assertRaisesRegex(c.BridgeError, "transport"):
                bridge.post(c.ADD, {}, write=True)
            self.assertEqual(opened.call_count, 1)
        for body in [b'{"success":false}', b"no", b'{"success":true,"success":false}']:
            with patch.object(bridge.opener, "open", return_value=io.BytesIO(body)):
                with self.assertRaises(c.BridgeError):
                    bridge.post(c.CELL, {})

    def test_snapshot_projection(self):
        changed = dict(snapshot(), extra=2, nodeData=[{"v": 1}], res1={"unit": "模拟"})
        self.assertEqual(c.snapshot_hash(snapshot()), c.snapshot_hash(json.dumps(changed)))
        for key in c.SNAPSHOT_KEYS:
            self.assertNotEqual(c.snapshot_hash(changed), c.snapshot_hash(dict(changed, **{key: "change"})))
        with self.assertRaises(c.BridgeError):
            c.snapshot_hash({})


class PollClock:
    """Advance polling deadlines on sleep only. XML freshness uses real file time."""
    time_ns = staticmethod(time.time_ns)

    def __init__(self):
        self.elapsed = 0.0

    def monotonic(self):
        return self.elapsed

    def sleep(self, seconds):
        self.elapsed += seconds


class CycleTests(unittest.TestCase):
    def setUp(self):
        # A Windows monotonic tick can exceed the entire 10 ms test deadline.
        clock = patch.object(c, "time", PollClock())
        clock.start()
        self.addCleanup(clock.stop)
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.folder = Path(td.name)
        self.docs = self.folder / "reader"
        self.docs.mkdir()
        self.site = config(self.docs)
        self.bridge = MockBridge(self.docs)
        self.out = self.folder / "cycle"

    def command(self, name="run", **options):
        return c.SynpanClient(self.site, self.bridge).command(name, out_dir=self.out, **options)

    def test_status_switches_cell_first(self):
        state = self.command("status")
        self.assertTrue(state["ok"], state)
        self.assertEqual(self.bridge.calls[0], (c.SELECT, {"currentCellId": "cell"}))
        self.assertEqual(state["registered_site"], "3-1")
        self.assertFalse(self.bridge.sent)

    def cli(self, *args, ok=True):
        site = self.folder / "site.local.json"
        site.write_text(json.dumps(self.site))
        stdout = io.StringIO()
        output = ["--out-dir", str(self.out)] if "--execute" in args else []
        with (contextlib.redirect_stdout(stdout), patch.object(c, "HttpBridge", return_value=self.bridge),
              patch.object(synpan_run, "ROOT", self.folder)):
            rc = synpan_run.main([*args, "--json", "--site", str(site), *output])
        result = json.loads(stdout.getvalue())
        self.assertEqual(rc, 0 if ok else 1, result)
        self.assertIs(result["ok"], ok, result)
        return result

    def test_status_cli(self):
        self.assertEqual(self.cli("status")["devices"]["reader"], "free")

    def test_status_fails_closed(self):
        cases = [(c.CELL, {"workCellId": "other"}), (c.SIM, None), (c.SIM, 0), (c.SIM, True),
                 (c.OVERVIEW, {}), (c.OVERVIEW, dict(runningTaskNum=0, runningEquipmentNum=1)),
                 (c.RUNNING, [{"id": "foreign"}]), (c.SITES, []), (c.MATERIALS, []),
                 (c.MATERIALS, [self.bridge.material] * 2),
                 (c.MATERIALS, [dict(self.bridge.material, id="wrong")])]
        for route, response in cases:
            self.bridge.hook = lambda path, data: response if path == route else data
            with self.subTest(route=route):
                self.assertFalse(self.command("status")["ok"])
                self.assertFalse(self.command()["ok"])
        self.assertFalse(self.bridge.writes)

    def test_reservations_and_occupied_destination(self):
        self.bridge.reserved = "busy"
        self.assertFalse(self.command("status")["ok"])
        self.bridge.reserved = None
        self.bridge.hook = lambda p, d: [d[0], dict(d[1], positionOccupancyStatus="foreign")] if p == c.SITES else d
        self.assertFalse(self.command(execute=True)["ok"])
        self.assertFalse(self.bridge.writes)

    def test_sync_and_cached_display(self):
        self.bridge.plate = "4-1"
        self.assertFalse(self.command()["ok"])
        self.assertTrue(self.command("sync-material")["change_needed"])
        self.assertIn(c.QUERY, [p for p, _ in self.bridge.calls])
        self.assertFalse(self.bridge.writes)
        result = self.command("sync-material", execute=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.bridge.sent, [c.UPDATE])
        patch_body = self.bridge.writes[0][1]
        self.assertEqual((patch_body["location"], patch_body["locationId"],
                          patch_body["locationAnotherName"]), ("input", 1, "in"))
        self.assertEqual(result["after"]["registered_site"], "3-1")
        self.assertFalse(self.command("sync-material")["change_needed"])

    def test_sync_readback_refuses_display_only(self):
        self.bridge.plate = "4-1"

        def stale(path, data):
            if path == c.UPDATE:
                self.bridge.plate = "4-1"
                self.bridge.material["location"] = "input"
            return data
        self.bridge.hook = stale
        self.assertFalse(self.command("sync-material", execute=True)["ok"])
        self.assertEqual(self.bridge.sent, [c.UPDATE])

    def test_auto_sync_cli_preview_and_run(self):
        self.bridge.plate = "4-1"
        self.cli("run", ok=False)
        preview = self.cli("run", "--auto-sync")
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["planned_steps"][:2], ["sync_material", c.ADD])
        self.assertEqual(preview["sync_material"], {"from": "4-1", "target": "3-1", "change_needed": True})
        self.assertFalse(self.bridge.writes)
        self.assertEqual(self.bridge.plate, "4-1")
        self.assertFalse(self.out.exists())

        result = self.cli("run", "--execute", "--auto-sync")
        self.assertEqual(self.bridge.sent, [c.UPDATE, c.ADD, c.EXAMINE, c.DEPLOY, c.START])
        paths = [p for p, _ in self.bridge.calls]
        self.assertIn(c.SITES, paths[paths.index(c.UPDATE) + 1:paths.index(c.ADD)])
        self.assertEqual(result["sync_material"]["after"]["occupancy"], {"3-1": "plate", "4-1": None})
        self.assertEqual(result["task_statuses"], [3, 8])
        self.assertEqual(result["after"]["registered_site"], "4-1")
        self.assertEqual(result["measurement"]["measured"], 96)
        self.assertTrue((self.out / "measurement.xml").is_file())
        self.assertEqual(json.loads((self.out / "cycle-ledger.json").read_text(encoding="utf-8")), result)

    def test_auto_sync_does_not_change_correct_registration(self):
        result = self.command(auto_sync=True, execute=True)
        self.assertTrue(result["ok"], result)
        self.assertNotIn("sync_material", result["planned_steps"])
        self.assertEqual(self.bridge.sent, [c.ADD, c.EXAMINE, c.DEPLOY, c.START])

    def test_auto_sync_refuses_unknown_occupied_or_unreviewed_input(self):
        self.bridge.plate = None
        self.assertFalse(self.command(auto_sync=True)["ok"])
        self.bridge.plate = "4-1"
        self.bridge.hook = lambda p, d: [dict(d[0], positionOccupancyStatus="foreign"), d[1]] if p == c.SITES else d
        self.assertFalse(self.command(auto_sync=True)["ok"])
        self.bridge.hook = lambda p, d: d
        self.site["frozen_craft_sha256"] = "0" * 64
        self.assertFalse(self.command(auto_sync=True, execute=True)["ok"])
        self.assertFalse(self.bridge.writes)

    def test_auto_sync_refuses_stale_readback_before_order(self):
        self.bridge.plate = "4-1"

        def stale(path, data):
            if path == c.UPDATE:
                self.bridge.plate = "4-1"
                self.bridge.material["location"] = "input"
            return data

        self.bridge.hook = stale
        result = self.cli("run", "--execute", "--auto-sync", ok=False)
        self.assertEqual(result["sync_material"]["after"]["registered_site"], "4-1")
        self.assertEqual(self.bridge.sent, [c.UPDATE])

    def test_auto_sync_rechecks_occupancy_before_write(self):
        self.bridge.plate = "4-1"

        def change(path, data):
            if path == c.QUERY:
                self.bridge.plate = None
            return data

        self.bridge.hook = change
        result = self.command(auto_sync=True, execute=True)
        self.assertFalse(result["ok"])
        self.assertIn("occupancy changed", result["error"])
        self.assertFalse(self.bridge.writes)

    def test_lost_update_or_skip_ack_never_repeats_or_continues(self):
        def lose_ack(path, data):
            if path in (c.UPDATE, c.SKIP):
                raise TimeoutError("ack missing")
            return data

        self.bridge.hook = lose_ack
        self.bridge.plate = "4-1"
        result = self.cli("run", "--auto-sync", "--execute", ok=False)
        self.assertEqual(self.bridge.sent, [c.UPDATE])
        self.assertEqual(result["writes"][-1]["state"], "sending")

        self.out = self.folder / "recover"
        self.bridge.stuck()
        self.bridge.failed[0]["stepInfo"] = "FormatException"
        result = self.cli("recover-skip", "--task-id", "active", "--auto-known-parse-error",
                          "--execute", ok=False)
        self.assertEqual(self.bridge.sent, [c.UPDATE, c.SKIP])
        self.assertEqual(result["writes"][-1]["state"], "sending")
        self.assertEqual(result["autonomy_level"], "L3_HUMAN_REQUIRED")
        self.assertFalse(result["measurement_verified"])

    def test_preview_and_hash_gate(self):
        self.assertTrue(self.command()["ok"])
        self.assertFalse(self.out.exists())
        self.site["frozen_craft_sha256"] = "0" * 64
        self.assertFalse(self.command(execute=True)["ok"])
        self.assertFalse(self.bridge.sent)

    def test_execute_one_order(self):
        result = self.command(execute=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.bridge.sent, [c.ADD, c.EXAMINE, c.DEPLOY, c.START])
        draft = self.bridge.writes[0][1]
        self.assertEqual(draft["orderStatus"], 2)
        self.assertEqual(len(draft["tasks"]), 1)
        self.assertEqual(draft["tasks"][0]["inputs"][0]["inputObjId"], "plate")
        self.assertFalse(set(draft).intersection({"id", "orderNo", "taskIds"}))
        self.assertEqual(result["task_statuses"], [3, 8])
        self.assertEqual(result["measurement"]["measured"], 96)
        for name in ("cycle-ledger.json", "report.json"):
            self.assertEqual(json.loads((self.out / name).read_text(encoding="utf-8")), result)
        self.assertEqual((self.out / "measurement.xml").read_bytes(), (self.docs / "new.xml").read_bytes())
        self.assertEqual(len((self.out / "measurement.csv").read_bytes().splitlines()), 97)
        with self.assertRaises(FileExistsError):
            self.command(execute=True)

    def test_switch_between_reads_and_write(self):
        def switch(path, data):
            if path == c.EXAMINE:
                self.bridge.cell = "other"
            return data
        self.bridge.hook = switch
        self.assertFalse(self.command(execute=True)["ok"])
        self.assertEqual(self.bridge.sent, [c.ADD, c.EXAMINE])

    def test_wrong_new_snapshot(self):
        def change(path, data):
            if path == c.ORDER and data["order"]["id"] == "new":
                data["order"]["craftSnapshot"] = dict(snapshot(), version=9)
            return data
        self.bridge.hook = change
        self.assertFalse(self.command(execute=True)["ok"])
        self.assertEqual(self.bridge.sent, [c.ADD])

    def test_refuse_recycled_ids(self):
        self.bridge.hook = lambda p, d: "ref" if p == c.ADD else d
        self.assertFalse(self.command(execute=True)["ok"])
        self.assertEqual(self.bridge.sent, [c.ADD])

    def test_refuse_old_task(self):
        def recycle(path, data):
            if path == c.DEPLOY:
                self.bridge.task["id"] = "old"
            return data
        self.bridge.hook = recycle
        self.assertFalse(self.command(execute=True)["ok"])
        self.assertNotIn(c.START, self.bridge.sent)

    def test_no_fallback_on_timeout(self):
        self.bridge.start_failure = TimeoutError("unconfirmed")
        result = self.command(execute=True)
        self.assertFalse(result["ok"])
        self.assertEqual(self.bridge.sent, [c.ADD, c.EXAMINE, c.DEPLOY, c.START])
        self.assertEqual(result["writes"][-1]["state"], "sending")
        self.assertIn("taskId", json.loads((self.out / "cycle-ledger.json").read_text(encoding="utf-8")))

    def test_explicit_start_fallback(self):
        self.bridge.start_failure = c.UnsupportedRoute("method unavailable")
        self.assertTrue(self.command(execute=True)["ok"])
        self.assertEqual(self.bridge.sent[-2:], [c.START, c.START_ORDER])

    def test_saturated_task_is_not_success(self):
        self.bridge.over = ["A1", "H12"]
        result = self.command(execute=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["over_wells"], self.bridge.over)
        self.assertTrue((self.out / "measurement.xml").exists())
        self.assertFalse((self.out / "measurement.csv").exists())

    def test_stale_matching_xml(self):
        def age(path, data):
            if path == c.TASK and data["task"]["taskStatus"] == 8:
                os.utime(self.docs / "new.xml", (1, 1))
            return data
        self.bridge.hook = age
        result = self.command(execute=True)
        self.assertFalse(result["ok"])
        self.assertIn("fresh", result["error"])

    def test_preview_and_skip(self):
        self.bridge.stuck()
        preview = self.command("recover-skip", task_id="active")
        self.assertTrue(preview["ok"], preview)
        self.assertFalse(self.bridge.sent)
        result = self.command("recover-skip", task_id="active", step_id=preview["stepId"], execute=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.bridge.writes, [(c.SKIP, {"id": "step"})])
        self.assertEqual(result["after"]["devices"]["reader"], "free")
        self.assertEqual(result["after"]["registered_site"], "4-1")
        self.assertFalse(result["measurement_verified"])

    def test_auto_known_parse_error_cli_returns_plate_only(self):
        for index, info in enumerate(("FormatException", "输入字符串的格式不正确。",
                                      "System.FormatException: Input string was not in a correct format.",
                                      "FormatException: The input string 'OVER' was not in a correct format.",
                                      "酶标仪读取结果时解析异常：输入字符串的格式不正确。",
                                      "酶标仪驱动解析失败：输入字符串的格式不正确。", "OVER",
                                      "System.FormatException: 输入字符串的格式不正确 (OVER)")):
            with self.subTest(info=info):
                self.bridge = MockBridge(self.docs)
                self.out = self.folder / f"recover-{index}"
                self.bridge.stuck()
                self.bridge.failed[0]["stepInfo"] = info
                result = self.cli("recover-skip", "--task-id", "active", "--auto-known-parse-error", "--execute")
                self.assertEqual(result["autonomy_level"], "L2_AUTO_ALLOW")
                self.assertTrue(result["parse_markers"])
                self.assertEqual(result["stepId"], "step")
                self.assertEqual(self.bridge.writes, [(c.SKIP, {"id": "step"})])
                self.assertEqual(result["task_statuses"], [3, 8])
                self.assertEqual(result["after"]["registered_site"], "4-1")
                self.assertFalse(result["measurement_verified"])
                self.assertNotIn("measurement", result)
                self.assertEqual(json.loads((self.out / "report.json").read_text(encoding="utf-8")), result)

    def test_auto_parse_preview_and_manual_execute_without_step(self):
        self.bridge.stuck()
        self.bridge.failed[0]["stepInfo"] = "FormatException"
        preview = self.cli("recover-skip", "--task-id", "active", "--auto-known-parse-error")
        self.assertEqual(preview["autonomy_level"], "L2_AUTO_ALLOW")
        self.assertFalse(preview["measurement_verified"])
        refused = self.cli("recover-skip", "--task-id", "active", "--execute", ok=False)
        self.assertEqual(refused["autonomy_level"], "L3_HUMAN_REQUIRED")
        self.assertIn("--step-id", refused["error"])
        self.assertFalse(self.bridge.writes)

    def test_auto_skip_refuses_hardware_unknown_and_ambiguous_errors(self):
        self.bridge.stuck()
        step = dict(self.bridge.failed[0], stepInfo="FormatException")
        failures = [[dict(step, stepInfo=info)] for info in (
            "", None, "机械臂运动故障", "未知异常", "Motor overload", "COVER", "OVERHEAT", "OVERREAD",
            "FormatException: motor jam", "输入字符串的格式不正确。机械臂碰撞", "OVER 读板超时",
            "FormatException: unexpected second fault")]
        failures.extend([[], [step, dict(step, stepId="other")],
                         [step, dict(step, stepId="other", componentStatus="执行失败")],
                         [dict(step, equipmentId="handler")], [dict(step, equipmentId=None)],
                         [dict(step, taskId="different")], [dict(step, componentName="机械臂")],
                         [dict(step, errorMessage="motion fault")], [dict(step, errorInfo="unknown")],
                         {"rows": [step], "children": [{"items": [dict(step, stepId="other")]}]}])
        for index, failed in enumerate(failures):
            with self.subTest(failed=failed):
                self.out = self.folder / f"refuse-{index}"
                self.bridge.failed = failed
                result = self.cli("recover-skip", "--task-id", "active", "--auto-known-parse-error",
                                  "--execute", ok=False)
                self.assertEqual(result["autonomy_level"], "L3_HUMAN_REQUIRED")
                self.assertFalse(result["measurement_verified"])
                self.assertFalse(self.bridge.writes)

    def test_auto_skip_rechecks_diagnostic_even_for_same_step_id(self):
        for index, changed in enumerate(("运动故障", "OVER")):
            with self.subTest(changed=changed):
                self.out = self.folder / f"changed-{index}"
                self.bridge.stuck()
                self.bridge.failed[0]["stepInfo"] = "FormatException"

                def change(path, data):
                    if path == c.LOG:
                        self.bridge.failed[0]["stepInfo"] = changed
                    return data

                self.bridge.hook = change
                result = self.command("recover-skip", task_id="active", auto_known_parse_error=True, execute=True)
                self.assertFalse(result["ok"])
                self.assertEqual(result["autonomy_level"], "L3_HUMAN_REQUIRED")
                self.assertFalse(self.bridge.writes)

    def test_skip_refuses_wrong_task_step_or_multiple_errors(self):
        self.bridge.stuck()
        self.assertFalse(self.command("recover-skip", task_id="other")["ok"])
        self.assertFalse(self.command("recover-skip", task_id="active", step_id="old")["ok"])
        self.bridge.failed.append(dict(self.bridge.failed[0], stepId="other"))
        self.assertFalse(self.command("recover-skip", task_id="active", execute=True)["ok"])
        self.assertFalse(self.bridge.sent)

    def test_task_timeout_before_completion(self):
        self.bridge.stuck()

        def stay_running(path, data):
            if path == c.SKIP:
                self.bridge.ticks = 0
            return data

        self.bridge.hook = stay_running
        result = self.command("recover-skip", task_id="active", step_id="step", execute=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["task_statuses"], [3])
        self.assertIn("task timeout", result["error"])
        self.assertEqual(self.bridge.sent, [c.SKIP])

    def test_finished_but_not_returned(self):
        self.bridge.stuck()
        self.site["task_timeout_s"] = 0.01
        self.bridge.hook = lambda p, d: [dict(row, positionOccupancyStatus=None) for row in d] if p == c.SITES else d
        result = self.command("recover-skip", task_id="active", step_id="step", execute=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["task_statuses"], [3, 8])
        self.assertIn("unconfirmed", result["error"])
        self.assertEqual(self.bridge.sent, [c.SKIP])


if __name__ == "__main__":
    unittest.main()
