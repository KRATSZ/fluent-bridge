"""No vendor libraries or devices. The loopback test uses a temporary directory and fake worker."""
import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

from fluent_bridge import cli, evidence, guard, resident, session


class SessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        log_patch = patch.object(session, "LOGS", self.root)
        log_patch.start()
        self.addCleanup(log_patch.stop)
        self.folder = self.root / "20000101-010101"
        self.folder.mkdir()
        self.audit = self.root / "AuditTrail_today.csv"
        self.audit.write_text("Date;User;Record Type;Method;Script;Statement;Remarks;Reason\n"
                              + "a" * 64 + "\n", encoding="utf-8")
        self.target = self.root / "target.gwl"
        self.target.write_bytes(b"previous")
        self.preview = self.folder / "nlrun_normalized.gwl"
        self.preview.write_bytes(b"fixture\n")
        method = self.root / "method.xmth"
        script = self.root / "s.xscr"
        deck = self.root / "deck.json"
        session.save(deck, {"meta": {"workspace_name": "Bench"}})
        method.write_text("<VxData><Payload><ObjectName>Demo</ObjectName><Reference><Guid>s</Guid>"
                          "<TypeId>Script</TypeId></Reference></Payload></VxData>", encoding="utf-8")
        script.write_text("<VxData xmlns='urn:test'><Payload><ObjectName>Sample</ObjectName>"
                          "<Reference><ObjectName>Bench</ObjectName><TypeId>WorktableWorkspace</TypeId>"
                          f"</Reference><WorklistPath>{self.target}</WorklistPath>"
                          "<UseLegacyGwlFileFormat>True</UseLegacyGwlFileFormat>"
                          "<Object Type='Demo.LoadWorklistStatementDataV4'/>"
                          "<Object Type='Demo.ExecuteWorklistStatementDataV1'/></Payload></VxData>", encoding="utf-8")
        self.profile = dict(method="Demo", deck=str(deck), expected_script="Sample", expected_script_guid="s",
                            default_liquid_class="Water Free Single_50ul_NoLLD")
        self.req = dict(dry_run=False, method="Demo", mode="sim", workspace="Bench", profile="demo",
                        job=self.folder.name, verified_zero_based_stored_tips=False,
                        worklist_target=str(self.target), deck=str(deck),
                        carrier=dict(method_file=str(method), script_file=str(script), script_guid="s",
                                     script_name="Sample"))
        self.pin = session.fingerprint(self.req, self.preview)
        session.save(self.folder / "request.json", self.req)
        session.save(self.folder / "inputs.json", self.pin)
        self.calls = []
        self.states = [session.PREPARING, session.FINISHED, "EditMode"]
        self.mode = "Simulated"
        self.worker_overrides = {}
        self.events = ["Running", "LoadWorklist", "Run finished successfully."]
        self.status_only = False

    def fake(self, command, timeout):
        self.calls.append(command)
        state = "EditMode" if command in ("check", "complete", "status", "reset-error", "pause",
                                          "resume", "stop", "refresh-mode") else None
        if command == "poll":
            state = self.states.pop(0)
        if command == "run":
            method = getattr(self, "audit_method", "Demo")
            with self.audit.open("a", encoding="utf-8") as f:
                for item in self.events:
                    body = (f"Statement;{method};Sample;LoadWorklist;Source file: {self.target}, Target file: archive"
                            if item == "LoadWorklist" and not self.status_only
                            else f"Run Status;{method};;;" + item)
                    f.write(f"{datetime.now().isoformat(' ')};user;{body};\n")
            if getattr(self, "rotate_on_run", False):
                rotated = self.root / "AuditTrail_rotated.csv"
                self.audit.rename(rotated)
                self.audit.write_text("Date;User;Record Type;Method;Script;Statement;Remarks;Reason\n"
                                      + "b" * 64 + "\n", encoding="utf-8")
        reply = dict(state=state, mode=self.mode, detected_mode=evidence.parse_mode(self.mode),
                     pid=1, ready=True, error=None, dialogs=[], progress=0)
        if command == "list-methods":
            reply.update(runnable_methods=["Demo", "Demo_Return_Plate"],
                         maintenance_methods=["Maint"])
        if command in self.worker_overrides:
            extra = self.worker_overrides[command]
            if isinstance(extra, Exception):
                raise extra
            reply.update(extra)
        return reply

    def execute(self):
        return session.execute(self.fake, self.folder, self.pin, self.req, self.preview, 3, self.root)

    def set_request(self, **changes):
        self.req.update(changes)
        self.pin = session.fingerprint(self.req, self.preview)
        session.save(self.folder / "request.json", self.req)
        session.save(self.folder / "inputs.json", self.pin)

    def make_job(self, name, preview=b"fixture\n", **changes):
        folder = self.root / name
        folder.mkdir()
        (folder / "nlrun_normalized.gwl").write_bytes(preview)
        req = dict(self.req, job=name, **changes)
        session.save(folder / "request.json", req)
        session.save(folder / "inputs.json", session.fingerprint(req, folder / "nlrun_normalized.gwl"))
        return folder, req

    def test_once_and_verified(self):
        result = self.execute()
        self.assertTrue(result["ok"], result)
        self.assertTrue(guard._simulation(result))
        self.assertFalse(guard._simulation(dict(result, audit_verified=False)))
        self.assertEqual(self.calls, ["check", "prepare", "poll", "run", "poll", "close", "poll", "complete"])
        self.assertEqual((self.folder / "previous_worklist.gwl").read_bytes(), b"previous")
        self.assertIn("dispatch", result["timings_ms"])
        self.assertFalse(result["warnings"])
        self.assertTrue(result["write_worklist"])

    def test_snapshot_rejects_even_empty_second_worklist_path(self):
        script = Path(self.req["carrier"]["script_file"])
        raw = script.read_text(encoding="utf-8")
        script.write_text(raw.replace("</Payload>", "<WorklistPath/></Payload>"), encoding="utf-8")
        with self.assertRaises(ValueError):
            evidence.snapshot(script)

    def run_client(self, expected_code=0, mode="sim"):
        with (self.listening(1), patch.object(cli, "generate_worklist", return_value=(self.preview, None, {})),
              patch.object(cli, "normalize_rack_types", return_value=(["fixture"], [])),
              contextlib.redirect_stderr(io.StringIO())):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                rc = cli.main(["fixture", "--mode", mode, "--json", "--out-dir", str(self.root)])
            self.assertEqual(rc, expected_code, output.getvalue())
            return Path(json.loads(output.getvalue())["run_dir"])

    def snapshots(self):
        frame = dict(systemsw_running=True, systemsw_pids=[1], dialogs=[], main_window_title="FluentControl",
                     instrument_mode_ui=self.mode)
        now = datetime.now(timezone.utc)
        return (dict(frame, captured_at=(now - timedelta(minutes=1)).isoformat()),
                dict(frame, captured_at=(now + timedelta(minutes=1)).isoformat()))

    def standalone_guard(self, folder, expected):
        before, after = self.snapshots()
        session.save(folder / "before.json", before)
        session.save(folder / "after.json", after)
        command = [sys.executable, "-B", guard.__file__, "--before", str(folder / "before.json"),
                   "--after", str(folder / "after.json"), "--sim-evidence", str(folder / "evidence.json")]
        result = subprocess.run(command, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0 if expected == "VERIFIED" else 1, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["verdict"], expected)

    def test_client_archive_and_standalone_guard(self):
        self.mode = "Instrument Mode: Simulated (TECAN,FLUENT,123)"
        folder = self.run_client()
        self.standalone_guard(folder, "VERIFIED")
        self.assertTrue(evidence.review(folder)["ok"])
        self.assertEqual(self.calls.count("run"), 1)
        (folder / "nlrun_normalized.gwl").write_bytes(b"unrelated")
        self.assertFalse(evidence.review(folder)["ok"])
        self.standalone_guard(folder, "MODIFIED_UNVERIFIED")

    def test_loadworklist_status_is_not_a_statement(self):
        self.status_only = True
        folder = self.run_client(expected_code=1)
        proof = resident.read(folder / "evidence.json")
        self.assertFalse(proof["ok"])
        self.assertIn("audit sequence", proof["error"])
        self.assertFalse(resident.read(folder / "result.json")["ok"])
        self.assertEqual(resident.read(self.root / "pending.local.json")["job"], folder.name)
        self.assertEqual(self.calls.count("run"), 1)
        self.assertFalse(evidence.review(folder)["ok"])
        self.standalone_guard(folder, "FAILED")

    def test_loadworklist_status_in_otherwise_successful_archive(self):
        folder = self.run_client()
        proof = resident.read(folder / "evidence.json")
        result = resident.read(folder / "result.json")
        lines = proof["audit_new_lines"]
        lines[1] = lines[1].split(";", 1)[0] + ";user;Run Status;Demo;;;LoadWorklist;"
        session.save(folder / "evidence.json", proof)
        session.save(folder / "result.json", dict(result, audit_lines=lines))
        self.assertIn("Missing or ambiguous audit sequence", evidence.review(folder)["issues"])
        self.standalone_guard(folder, "MODIFIED_UNVERIFIED")

    def assert_archive_rejected(self, folder):
        self.assertFalse(evidence.review(folder)["ok"])
        verdict = guard.verify_simulation(*self.snapshots(), folder / "evidence.json")
        self.assertFalse(verdict["can_claim_verified"])
        self.assertTrue(verdict["reasons"])

    def test_archive_requires_each_input_digest(self):
        folder = self.run_client()
        proof = resident.read(folder / "evidence.json")
        for key in ("method_sha256", "script_sha256", "deck_sha256"):
            for value in (None, "x" * 64, "a" * 63, 1):
                with self.subTest(key=key, value=value):
                    pin = dict(proof["inputs"])
                    if value is None:
                        del pin[key]
                    else:
                        pin[key] = value
                    session.save(folder / "inputs.json", pin)
                    session.save(folder / "evidence.json", dict(proof, inputs=pin))
                    self.assert_archive_rejected(folder)
        session.save(folder / "inputs.json", proof["inputs"])
        policy = dict(proof["inputs"], verified_zero_based_stored_tips=0)
        session.save(folder / "evidence.json", dict(proof, inputs=policy))
        self.assert_archive_rejected(folder)

    def test_receipt_must_match_inputs_paths_and_run_types(self):
        folder = self.run_client()
        path = folder / "result.json"
        result = resident.read(path)
        changes = {key: "other" for key in ("profile", "workspace", "deck", "text", "worklist_target",
                                            "audit_file", "run_dir", "request", "evidence", "worklist_preview")}
        changes.update(worklist_lines=["other"], state_sequence=["EditMode"])
        for key, value in changes.items():
            with self.subTest(key=key):
                session.save(path, dict(result, **{key: value}))
                self.assert_archive_rejected(folder)
        for key, value in (("pid", True), ("run_requests", True), ("run_finished", 1), ("run_clicked", 0)):
            with self.subTest(key=key):
                session.save(path, dict(result, run=dict(result["run"], **{key: value})))
                self.assert_archive_rejected(folder)
        session.save(path, result)
        self.assertTrue(evidence.review(folder)["ok"])

    def test_whole_archive_can_be_reviewed_elsewhere(self):
        folder = self.run_client()
        copy = shutil.copytree(folder, self.root / "archive" / folder.name)
        folder.rename(self.root / "no-longer-at-source")
        self.assertTrue(evidence.review(copy)["ok"])
        self.standalone_guard(copy, "VERIFIED")
        result = resident.read(copy / "result.json")
        origin = "C:\\archive\\" + copy.name
        result.update(run_dir=origin, request=origin + "\\request.json", evidence=origin + "\\evidence.json",
                      worklist_preview=origin + "\\nlrun_normalized.gwl")
        session.save(copy / "result.json", result)
        self.assertTrue(evidence.review(copy)["ok"])
        result["request"] = str(self.root / "other" / copy.name / "request.json")
        session.save(copy / "result.json", result)
        self.standalone_guard(copy, "MODIFIED_UNVERIFIED")

    def test_guard_unrelated_or_stale_proof(self):
        folder = self.run_client()
        path = folder / "evidence.json"
        proof = resident.read(path)
        before, after = self.snapshots()
        changes = [
            {"pid": 2}, {"job": "other"}, {"ended_at": None}, {"method": "Old"},
            {"instrument_mode_ui": "Not Simulated"}, {"driver": "legacy"},
            {"dialogs": [{"id": "unknown", "answered": True}]},
            {"audit_new_lines": [line.replace(";Sample;", ";Old;") for line in proof["audit_new_lines"]]},
            {"started_at": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()},
            {"ended_at": before["captured_at"]}, {"started_at": "2021-01-01T12:00:00"},
        ]
        for change in changes:
            with self.subTest(change=change):
                session.save(path, dict(proof, **change))
                verdict = guard.verify_simulation(before, after, path)
                self.assertFalse(verdict["can_claim_verified"])
                self.assertTrue(verdict["reasons"])
                if "pid" in change:
                    self.assertEqual(verdict["verdict"], "FAILED")
        session.save(path, proof)
        for change in [{"dialogs": [{"title": "Error"}]}, {"systemsw_pids": []}, {"systemsw_pids": [8]}]:
            self.assertEqual(guard.verify_simulation(dict(before, **change), after, path)["verdict"], "FAILED")
        session.save(folder / "result.json", {"ok": False})
        self.assertFalse(guard.verify_simulation(before, after, path)["can_claim_verified"])

    def test_profile_and_request_are_independently_verified(self):
        with patch.object(cli, "DEFAULT_DB_DIR", self.root):
            for change in [{"expected_script": "Old"}, {"expected_script_guid": "old"},
                           {"verified_zero_based_stored_tips": True}]:
                with self.subTest(change=change), patch.object(
                        cli, "load_profiles", return_value=({"demo": dict(self.profile, **change)}, "demo")):
                    with self.assertRaises((ValueError, cli.BridgeError)):
                        resident.plan(self.folder, False)
            for change in [{"expected_script": None}, {"expected_script_guid": None}]:
                with self.subTest(change=change), patch.object(
                        cli, "load_profiles", return_value=({"demo": dict(self.profile, **change)}, "demo")):
                    self.assertEqual(resident.plan(self.folder, False)[2], self.pin)
            for key in ("script_name", "script_guid"):
                changed = dict(self.req, carrier=dict(self.req["carrier"], **{key: "other"}))
                session.save(self.folder / "request.json", changed)
                with patch.object(cli, "load_profiles", return_value=({"demo": self.profile}, "demo")):
                    with self.assertRaisesRegex(ValueError, "Carrier binding"):
                        resident.plan(self.folder, False)
                session.save(self.folder / "request.json", self.req)
        self.assertEqual(self.target.read_bytes(), b"previous")

    def test_wrong_profile_stops_preview_before_generation(self):
        with patch.object(cli, "DEFAULT_DB_DIR", self.root), patch.object(
                cli, "load_profiles", return_value=({"demo": dict(self.profile, expected_script="Old")}, "demo")
        ), patch.object(cli, "generate_worklist") as generate, contextlib.redirect_stdout(io.StringIO()) as out:
            rc = cli.main(["fixture", "--dry-run", "--json", "--out-dir", str(self.root)])
            self.assertNotEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue())["stage"], "validation")
            generate.assert_not_called()

    def test_ambiguous_reference_names_stop_preview_and_host(self):
        method = Path(self.req["carrier"]["method_file"])
        script = Path(self.req["carrier"]["script_file"])
        originals = {p: p.read_text(encoding="utf-8") for p in (method, script)}
        with (patch.object(cli, "DEFAULT_DB_DIR", self.root),
              patch.object(cli, "load_profiles", return_value=({"demo": self.profile}, "demo")),
              patch.object(cli, "generate_worklist") as generate):
            self.assertEqual(resident.plan(self.folder, False)[2], self.pin)  # GUID-only reference
            for path in (method, script):
                with self.subTest(path=path.name):
                    for file, content in originals.items():
                        file.write_text(content, encoding="utf-8")
                    ref = "<ObjectName>Sample</ObjectName>" if path == method else ""
                    conflict = ref + "<ObjectName>Other</ObjectName><TypeId>"
                    path.write_text(originals[path].replace("<TypeId>", conflict), encoding="utf-8")
                    # Keep the fingerprint current so a stale digest cannot mask the ambiguity.
                    session.save(self.folder / "inputs.json", session.fingerprint(self.req, self.preview))
                    with self.assertRaises(cli.BridgeError):
                        resident.plan(self.folder, False)
                    with self.assertRaisesRegex(ValueError, "Ambiguous reference ObjectName"):
                        evidence.snapshot(script, method=method)
                    with contextlib.redirect_stdout(io.StringIO()) as output:
                        rc = cli.main(["fixture", "--dry-run", "--json", "--out-dir", str(self.root)])
                    self.assertNotEqual(rc, 0)
                    self.assertEqual(json.loads(output.getvalue())["stage"], "carrier")
            generate.assert_not_called()

    def test_vendor_statement_wrapper_is_one_command(self):
        script = Path(self.req["carrier"]["script_file"])
        source = script.read_text(encoding="utf-8")
        for kind in ("LoadWorklistStatementDataV4", "ExecuteWorklistStatementDataV1"):
            wrapped = f"<Object Type='Demo.{kind}'><{kind}/></Object>"
            source = source.replace(f"<Object Type='Demo.{kind}'/>", wrapped)
        script.write_text(source, encoding="utf-8")
        carrier = cli.discover_carrier("Demo", self.root)
        self.assertTrue(carrier.has_load and carrier.has_execute)
        for bad in (source.replace(wrapped, wrapped * 2),
                    source.replace("<ExecuteWorklistStatementDataV1/>", "<LoadWorklistStatementDataV4/>")):
            script.write_text(bad, encoding="utf-8")
            with self.assertRaises(cli.BridgeError):
                cli.discover_carrier("Demo", self.root)

    def test_reviewed_preview_matches_host_and_rejects_changed_display(self):
        with (patch.object(cli, "DEFAULT_DB_DIR", self.root),
              patch.object(cli, "load_profiles", return_value=({"demo": self.profile}, "demo")),
              patch.object(cli, "generate_worklist", return_value=(self.preview, None, {})),
              patch.object(cli, "normalize_rack_types", return_value=(["fixture"], [])),
              contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO())):
            rc = cli.main(["fixture", "--dry-run", "--mode", "sim", "--json", "--out-dir", str(self.root)])
            self.assertEqual(rc, 0, output.getvalue())
            result = json.loads(output.getvalue())
            folder = Path(result["run_dir"])
            self.assertEqual(resident.plan(folder, True)[2], self.pin)
            session.save(folder / "result.json", dict(result, worklist_lines=["different"]))
            with self.assertRaisesRegex(ValueError, "Reviewed preview"):
                resident.plan(folder, True)

    def test_archive_rejects_changed_request_and_wrong_receipt(self):
        folder = self.run_client()
        original = resident.read(folder / "request.json")
        session.save(folder / "request.json", dict(original, text="different"))
        self.assertFalse(evidence.review(folder)["ok"])
        session.save(folder / "request.json", original)
        result = resident.read(folder / "result.json")
        result["run"]["mode_expected"] = "real"
        session.save(folder / "result.json", result)
        self.assertFalse(evidence.review(folder)["ok"])

    def test_quoted_unresolved_previous_run_is_not_skipped(self):
        with self.audit.open("a", encoding="utf-8") as f:
            f.write(f'{datetime.now()};u;"Run Status";Demo;;;Running;\n')
        self.assertFalse(self.execute()["ok"])
        self.assertEqual(self.calls, ["check"])
        self.assertEqual(self.target.read_bytes(), b"previous")

    def test_unexpected_worker_dialog_blocks_even_without_error_flag(self):
        self.worker_overrides["prepare"] = dict(dialogs=[{"answered": True, "id": "unknown"}])
        result = self.execute()
        self.assertFalse(result["ok"])
        self.assertIn("ended_at", result)
        self.assertNotIn("run", self.calls)

    def test_not_ready_no_run(self):
        self.worker_overrides["poll"] = dict(ready=False)
        self.assertFalse(self.execute()["ok"])
        self.assertNotIn("run", self.calls)

    def test_unknown_never_closes(self):
        self.states[1] = "Unknown"
        self.assertFalse(self.execute()["ok"])
        self.assertEqual(self.calls.count("run"), 1)
        self.assertNotIn("close", self.calls)

    def test_automatic_return_rechecks_native_log_and_audit(self):
        log = self.root / "LogFile synthetic.ulf"
        log.write_text("older unrelated text\n", encoding="utf-8")
        self.states = [session.PREPARING, "RunModeRunning", "EditMode"]
        worker = self.fake

        def transition(i, at, old, new):
            with log.open("a", encoding="utf-8") as stream:
                stream.write(f'<Log MsgID="{i}" TimeStamp="{at}" Channel="{evidence.STATE_CHANNEL}" '
                             f'Type="GeneralMessage" Severity="Info" '
                             f'Message="State changed from \'{old}\' to \'{new}\'."><ThreadId>1</ThreadId></Log>\n')

        def auto_worker(command, timeout):
            now = datetime.now()
            result = worker(command, timeout)
            if command == "prepare":
                transition(1, now, "EditMode", session.PREPARING)
            if command == "run":
                transition(2, now, session.PREPARING, "RunModeRunning")
                done = self.audit.read_text(encoding="utf-8").splitlines()[-1].split(";")[0]
                transition(3, done, "RunModeRunning", session.FINISHED)
                transition(4, datetime.fromisoformat(done) + timedelta(milliseconds=565), session.FINISHED, "EditMode")
            if command == "poll" and result["state"] == "EditMode":
                time.sleep(0.57)
            return result

        self.fake = auto_worker
        folder = self.run_client()
        self.assertEqual(self.calls.count("run"), 1)
        self.assertNotIn("close", self.calls)
        self.standalone_guard(folder, "VERIFIED")
        proof = resident.read(folder / "evidence.json")
        self.assertTrue(evidence.review(folder)["ok"])
        self.assertNotIn(session.FINISHED, [s["state"] for s in proof["states"]])
        trace = proof["auto_return"]
        rows = trace["transitions"]
        for change in (dict(pid=2), dict(method="Other"), dict(transitions=rows[:-1]),
                       dict(transitions=rows[::-1]), dict(transitions=rows + rows),
                       dict(transitions=[row.replace("Info", "Warning") for row in rows])):
            with self.subTest(change=change):
                self.assertFalse(guard._simulation(dict(proof, auto_return=dict(trace, **change))))
        for bad in (False, 1):
            self.assertFalse(guard._simulation(dict(proof, timings_ms=dict(proof["timings_ms"], close=bad))))
        del proof["auto_return"]
        session.save(folder / "evidence.json", proof)
        self.standalone_guard(folder, "MODIFIED_UNVERIFIED")

    def test_edit_on_close_check_after_observed_finish(self):
        self.worker_overrides["close"] = dict(state="EditMode")
        result = self.execute()
        self.assertTrue(result["ok"])
        self.assertTrue(guard._simulation(result))
        self.assertEqual(result["timings_ms"]["close"], 0)
        self.assertIn("close_check", result["timings_ms"])
        self.assertEqual(self.calls.count("close"), 1)

    def test_edit_alone_or_missing_native_log_never_closes(self):
        for states in (["EditMode"], ["RunModeRunning", "EditMode"]):
            self.states = [session.PREPARING, *states]
            self.assertFalse(self.execute()["ok"])
            self.assertNotIn("close", self.calls)

    def test_timeout_no_resend_or_close(self):
        self.worker_overrides["run"] = TimeoutError("lost")
        result = self.execute()
        self.assertFalse(result["ok"])
        self.assertEqual(result["run_requests"], 1)
        self.assertEqual(self.calls.count("run"), 1)
        self.assertNotIn("close", self.calls)

    def test_unanswered_dialog(self):
        self.worker_overrides["prepare"] = dict(error="blocked", dialogs=[dict(id="FCA_DEVAX_001_075", body="")])
        result = self.execute()
        self.assertFalse(result["ok"])
        self.assertEqual(result["dialogs"][0]["body"], "")
        self.assertNotIn("run", self.calls)

    def test_process_changed(self):
        self.worker_overrides["poll"] = dict(pid=2)
        self.assertFalse(self.execute()["ok"])
        self.assertNotIn("run", self.calls)

    def test_simulator_identity_changed_during_prepare(self):
        self.worker_overrides["prepare"] = dict(mode="Simulated (TECAN,FLUENT,2)")
        self.assertFalse(self.execute()["ok"])
        self.assertNotIn("run", self.calls)

    def test_concurrent_audit_before_run(self):
        worker = self.fake
        def concurrent(command, timeout):
            if command == "prepare":
                with self.audit.open("a", encoding="utf-8") as stream:
                    stream.write(f"{datetime.now()};u;Run Status;Other;;;Running;\n")
            return worker(command, timeout)
        self.fake = concurrent
        self.run_client(expected_code=1)
        self.assertNotIn("run", self.calls)
        self.assertTrue((self.root / "pending.local.json").exists())

    def test_audit_unknown_and_disconnect(self):
        proof = self.execute()
        self.assertTrue(proof["ok"])
        last = proof["audit_new_lines"][-1].split(";")[0]
        for extra in ("FluentControl Status;;;;API Client disconnected;",
                      "FluentControl Status;;;;3.1 FluentControl Closing;", "Unknown;Demo;;;message;"):
            with self.subTest(extra=extra):
                self.assertFalse(guard._simulation(dict(proof, audit_new_lines=proof["audit_new_lines"]
                                                        + [last + ";u;" + extra])))

    def test_before_target_write(self):
        for mode in ["Real", None, "Not Simulated", "Simulated / Real", "Simulated (TECAN,FLUENT,Real)",
                     "Instrument Mode: Real (TECAN,FLUENT,123)", "Simulated (TECAN,FLUENT,123) Real"]:
            with self.subTest(mode=mode):
                self.mode = mode
                self.assertFalse(self.execute()["ok"])
                self.assertEqual(self.target.read_bytes(), b"previous")

    def test_mode_parsing_strict(self):
        for label, expected in [
            ("Instrument Mode: Simulated (TECAN,FLUENT,1234567890)", "sim"),
            ("Instrument Mode: Real (TECAN,FLUENT,1234567890)", "real"),
            ("Simulated", "sim"), ("Real", "real"),
            ("Simulated / Real", None), ("Not Simulated", None),
            ("Instrument Mode: Simulated / Real (TECAN,FLUENT,123)", None),
            ("Instrument Mode: Simulated (TECAN,FLUENT,123) Real", None),
            ("Simulated (TECAN,FLUENT,Real)", None), (None, None)]:
            with self.subTest(label=label):
                self.assertEqual(evidence.parse_mode(label), expected)
        self.assertTrue(evidence.simulated("Instrument Mode: Simulated (TECAN,FLUENT,123)"))
        self.assertTrue(evidence.real_mode("Instrument Mode: Real (TECAN,FLUENT,123)"))
        self.assertFalse(evidence.real_mode("Instrument Mode: Simulated (TECAN,FLUENT,123)"))

    def test_real_mode_succeeds_only_with_matching_instrument(self):
        self.set_request(mode="real")
        self.mode = "Instrument Mode: Real (TECAN,FLUENT,1234567890)"
        result = self.execute()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["mode_expected"], "real")
        self.assertTrue(evidence.validate_simulation(result))
        # Request real while UI is simulated: refuse before touching the worklist target.
        self.states = [session.PREPARING, session.FINISHED, "EditMode"]
        self.calls.clear()
        self.target.write_bytes(b"previous")
        self.mode = "Instrument Mode: Simulated (TECAN,FLUENT,1234567890)"
        result = self.execute()
        self.assertFalse(result["ok"])
        self.assertIn("mode mismatch", result["error"].lower())
        self.assertEqual(self.target.read_bytes(), b"previous")
        # Request sim while UI is real: refuse before any run.
        self.set_request(mode="sim")
        self.states = [session.PREPARING, session.FINISHED, "EditMode"]
        self.calls.clear()
        self.mode = "Instrument Mode: Real (TECAN,FLUENT,1234567890)"
        result = self.execute()
        self.assertFalse(result["ok"])
        self.assertIn("mode mismatch", result["error"].lower())
        self.assertNotIn("run", self.calls)

    def test_real_mode_client_archive_receipt_roundtrip(self):
        self.set_request(mode="real")
        self.mode = "Instrument Mode: Real (TECAN,FLUENT,1234567890)"
        folder = self.run_client(mode="real")
        proof = resident.read(folder / "evidence.json")
        self.assertTrue(proof["ok"], proof)
        self.assertEqual(proof["mode_expected"], "real")
        self.assertTrue(evidence.review(folder)["ok"])
        self.assertTrue(resident.read(folder / "result.json")["ok"])
        self.assertFalse((folder / "sim_verified.json").exists())

    def test_drift(self):
        self.preview.write_bytes(b"changed")
        self.assertFalse(self.execute()["ok"])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.target.read_bytes(), b"previous")

    def test_audit_not_inferred_from_state(self):
        self.events = []
        self.assertFalse(self.execute()["ok"])

    def test_warning_terminal_recorded_without_killing_run(self):
        self.events = ["Recovery Starting run", "Running", "LoadWorklist", "Run finished with warning(s)."]
        proof = self.execute()
        self.assertTrue(proof["ok"], proof)
        self.assertTrue(proof["run_finished"])
        self.assertTrue(proof["run_finished_with_warnings"])
        self.assertTrue(proof["audit_verified"])
        self.assertIn("Run finished with warning(s).", proof["warnings"])
        self.assertIn("Recovery Starting run", proof["warnings"])
        self.assertEqual(self.calls.count("run"), 1)
        self.assertTrue(evidence.validate_simulation(proof))
        self.assertTrue(guard._simulation(proof))
        self.assertNotIn("Run finished with warning(s).",
                         evidence.audit_blockers(proof["audit_new_lines"], "Demo"))

    def test_warning_terminal_does_not_lock_resident_host(self):
        self.events = ["Running", "LoadWorklist", "Run finished with warning(s)."]
        folder = self.run_client()
        proof = resident.read(folder / "evidence.json")
        self.assertTrue(proof["ok"], proof)
        self.assertTrue(proof["run_finished_with_warnings"])
        self.assertIn("Run finished with warning(s).", proof["warnings"])
        self.assertFalse((self.root / "pending.local.json").exists())
        result = resident.read(folder / "result.json")
        self.assertTrue(result["ok"], result)

    def test_fatal_audit_outcomes_are_rejected(self):
        header = "Date;User;Record Type;Method;Script;Statement;Remarks;Reason\n" + "a" * 64 + "\n"
        for terminal in ("Run failed.", "Run aborted.", "Run finished with abort.", "Error"):
            with self.subTest(terminal=terminal):
                self.audit.write_text(header, encoding="utf-8")
                self.events = ["Running", "LoadWorklist", terminal]
                self.states = [session.PREPARING, session.FINISHED, "EditMode"]
                self.calls.clear()
                result = self.execute()
                self.assertFalse(result["ok"])
                self.assertIn("Audit rejected", result["error"])
                self.assertEqual(self.calls.count("run"), 1)

    def test_missing_or_rotated_audit_becomes_warning_not_lock(self):
        self.audit.unlink()
        result = self.execute()
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["audit_verified"])
        self.assertTrue(any("Audit" in item for item in result["warnings"]))
        self.assertEqual(result["audit_new_lines"], [])
        with self.assertRaises(ValueError):
            evidence.validate_simulation(result)

    def test_rotated_audit_during_run_becomes_warning(self):
        self.rotate_on_run = True
        result = self.execute()
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["audit_verified"])
        self.assertTrue(any("rotated" in item.lower() for item in result["warnings"]))
        self.assertEqual(self.calls.count("run"), 1)

    def test_l3_dialog_policy_strict_and_stored_tips_exact(self):
        prompt = "Start run with stored DiTi positions? Select No if you want to run with fresh DiTis."
        good = dict(answered=True, id="VX_APPFR_011_003", body=prompt,
                    buttons=["Yes", "No"], candidate=0)
        evidence.validate_dialogs([good], False)
        for bad in [dict(good, id="FCA_DEVAX_001_075"), dict(good, id="VX_APPFR_010_006"),
                    dict(good, body=prompt + " Reset"), dict(good, body=""),
                    dict(good, buttons=["No", "Yes"], candidate=0),
                    dict(good, body="Start run with fresh DiTis?"),
                    dict(good, answered=False), dict(good, candidate=-1),
                    dict(good, buttons=["Yes", "Yes"], candidate=0)]:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    evidence.validate_dialogs([bad], True)

    def test_exact_stored_tips_answer_allowed_each_round(self):
        prompt = "Start run with stored DiTi positions? Select No if you want to run with fresh DiTis."
        dialog = dict(answered=True, id="VX_APPFR_011_003", body=prompt,
                      buttons=["Yes", "No"], candidate=0)
        for round_no in range(2):
            with self.subTest(round=round_no):
                self.states = [session.PREPARING, session.FINISHED, "EditMode"]
                self.calls.clear()
                original = self.fake

                def with_dialog(command, timeout, original=original):
                    reply = original(command, timeout)
                    if command != "check":
                        reply["dialogs"] = [dialog]
                    return reply
                self.fake = with_dialog
                result = self.execute()
                self.fake = original
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["dialogs"], [dialog])

    def test_previous_run_without_terminal_state(self):
        with self.audit.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now()};u;Run Status;Demo;;;Running;\n")
        self.assertFalse(self.execute()["ok"])
        self.assertEqual(self.calls, ["check"])
        self.assertEqual(self.target.read_bytes(), b"previous")

    def test_reconcile_only_proven_failure_in_different_session_and_method(self):
        event = dict(old_start="2026-01-01T09:00:00", crash="2026-01-01T10:01:00",
                     sim_start="2026-01-01T10:03:00", pid=7, failed_pid=1, record=99)
        header = self.audit.read_text(encoding="utf-8")
        rows = ("2026-01-01 10:00:00;u;Run Status;Other;;;Running;\n"
                "2026-01-01 10:02:00;u;FluentControl Status;;;;3.1 FluentControl Closing;\n"
                "2026-01-01 10:04:00;u;FluentControl Status;;;;3.1 FluentControl Started;\n"
                "2026-01-01 10:04:01;u;FluentControl Status;;;;3.1 Simulated instrument connected: USB:TECAN,FLUENT,123;\n")
        self.audit.write_text(header + rows, encoding="utf-8")
        history = session.reconcile_crash(self.audit, "Demo", event)
        self.assertEqual(history["verdict"], "FAILED")
        self.assertFalse(history["physical_state_verified"])
        with self.assertRaises(ValueError):
            session.baseline_for(self.audit)
        session.baseline_for(self.audit, prior_failure=history)
        for bad in (dict(event, pid=1), dict(event, crash="2026-01-01T09:58:00"),
                    dict(event, sim_start="2026-01-01T10:02:00")):
            with self.assertRaises(ValueError):
                session.reconcile_crash(self.audit, "Demo", bad)
        for changed in (rows.replace("Simulated", "Real"), rows.replace("Other", "Demo"),
                        rows.replace("Closing", "Started"), rows + rows.splitlines()[0] + "\n"):
            self.audit.write_text(header + changed, encoding="utf-8")
            with self.assertRaises(ValueError):
                session.baseline_for(self.audit, prior_failure=history)
            with self.assertRaises(ValueError):
                session.reconcile_crash(self.audit, "Demo", event)

    def test_tip_wait_does_not_send_any_answer(self):
        self.states.insert(1, "RunModeResetTips")
        self.assertTrue(guard._simulation(self.execute()))
        self.assertEqual(self.calls, ["check", "prepare", "poll", "run", "poll", "poll", "close", "poll", "complete"])

    def test_async_prepare_can_initially_report_idle(self):
        self.states[:0] = ["EditMode", "RunModePreRunChecks"]
        self.assertTrue(guard._simulation(self.execute()))
        self.assertEqual(self.calls.count("prepare"), 1)
        self.assertEqual(self.calls.count("run"), 1)

    def test_return_to_idle_after_prechecks_stops(self):
        self.states[:0] = ["RunModePreRunChecks", "EditMode"]
        self.assertFalse(self.execute()["ok"])
        self.assertNotIn("run", self.calls)

    def test_reviewed_recovery_needs_native_keep_receipt(self):
        prompt = dict(id=evidence.RECOVERY_ID, body=evidence.RECOVERY_BODY,
                      buttons=[None, "Discard Previous", "Keep Previous", "Cancel"],
                      deferred=True, answered=False, candidate=-1)
        stamp = datetime.now().astimezone()
        lines = [f'<Log TimeStamp="{stamp.replace(tzinfo=None)}" Severity="Info" '
                 f'Channel="Tecan/Fluent Control/Scripting/Common Dialog" Message="{msg}" />'
                 for msg in (f"ErrorID: {prompt['id']}, Description: {prompt['body']}",
                             f"Button 'Keep Previous' has been pressed for dialog {prompt['id']} / {prompt['body']} .")]
        evidence.recovery_receipt(lines, stamp, stamp)
        for bad in [lines[:1], lines * 2, [lines[0], lines[1].replace("Keep Previous", "Discard Previous")]]:
            with self.assertRaises(ValueError):
                evidence.recovery_receipt(bad, stamp, stamp)
        with self.assertRaises(ValueError):
            evidence.recovery_receipt(lines, stamp + timedelta(seconds=1), stamp + timedelta(seconds=2))
        with self.assertRaises(ValueError):
            evidence.validate_dialogs([prompt], False)
        with self.assertRaises(ValueError):
            evidence.validate_dialogs([dict(prompt, answered=True)], False, reviewed_crash=True)
        evidence.validate_dialogs([prompt], False, reviewed_crash=True)

    def test_recovery_checked_before_single_run_and_rechecked_offline(self):
        history = dict(verdict="FAILED", failed_method="Other", physical_state_verified=False, pid=1,
                       expected_mode=self.mode, line_count=1, audit_file=self.audit.name,
                       audit_prefix=evidence.request_digest(session.records(self.audit)))
        question = dict(id=evidence.RECOVERY_ID, body=evidence.RECOVERY_BODY, deferred=True, answered=False,
                        candidate=-1, buttons=[None, "Discard Previous", "Keep Previous", "Cancel"])
        log = self.root / "LogFile fixture.ulf"
        log.touch()

        def respond(command, timeout):
            reply = self.fake(command, timeout)
            if command == "prepare":
                with log.open("a", encoding="utf-8") as stream:
                    for prefix in ("ErrorID: VX_RUNTM_002_020, Description: ",
                                   "Button 'Keep Previous' has been pressed for dialog VX_RUNTM_002_020 / "):
                        msg = prefix + question["body"] + (" ." if prefix.startswith("Button") else "")
                        stream.write(f'<Log TimeStamp="{datetime.now()}" Severity="Info" '
                                     f'Channel="Tecan/Fluent Control/Scripting/Common Dialog" Message="{msg}" />')
            if command != "check":
                reply["dialogs"] = [question]
            return reply

        with patch.object(session, "LOGS", self.root):
            report = session.execute(respond, self.folder, self.pin, self.req, self.preview, 3,
                                     self.root, prior_failure=history)
        self.assertTrue(guard._simulation(report), report)
        self.assertEqual(self.calls.count("run"), 1)
        self.assertFalse(guard._simulation(dict(report, keep_log=[])))
        self.assertFalse(guard._simulation(dict(report, discard_log=report["keep_log"])))

    def manual_point_fixture(self, choice, *, log_offset=""):
        before, after = self.snapshots()
        touch = dict(title="TouchTools", body_complete=True, body_text="Method Starter")
        before["dialogs"] = [dict(touch, body_text="Method Starter\nMethod to recover: Other")]
        after["dialogs"] = [touch]
        manual = dict(method="Other", before=before)
        question = dict(id=evidence.RECOVERY_ID, body=evidence.RECOVERY_BODY, deferred=True, answered=False,
                        candidate=-1, buttons=[None, "Discard Previous", "Keep Previous", "Cancel"])
        log = self.root / "LogFile fixture.ulf"
        log.touch()
        original = self.fake

        def respond(command, timeout):
            reply = original(command, timeout)
            if command == "prepare":
                with log.open("a", encoding="utf-8") as stream:
                    for prefix in ("ErrorID: VX_RUNTM_002_020, Description: ",
                                   f"Button '{choice}' has been pressed for dialog VX_RUNTM_002_020 / "):
                        msg = prefix + question["body"] + (" ." if prefix.startswith("Button") else "")
                        stream.write(f'<Log TimeStamp="{datetime.now()}{log_offset}" Severity="Info" '
                                     f'Channel="Tecan/Fluent Control/Scripting/Common Dialog" Message="{msg}" />')
            if command != "check":
                reply["dialogs"] = [question]
            return reply
        return manual, after, respond

    def manual_archive(self):
        manual, after, respond = self.manual_point_fixture("Discard Previous")
        serve = resident.serve
        with (patch.object(self, "fake", respond), patch.object(session, "LOGS", self.root),
              patch.object(resident, "serve", side_effect=lambda *a, **kw: serve(*a, manual_previous=manual, **kw))):
            folder = self.run_client()
        return folder, manual["before"], after

    def test_manual_previous_is_single_use_with_fresh_receipt_and_snapshots(self):
        folder, before, after = self.manual_archive()
        path = folder / "evidence.json"
        proof = resident.read(path)
        self.assertEqual(self.calls.count("run"), 1)
        self.assertTrue(evidence.review(folder)["ok"])
        self.assertTrue(guard.verify_simulation(before, after, path)["can_claim_verified"])
        unchanged = dict(after, dialogs=before["dialogs"])
        other = dict(before, captured_at=proof["started_at"])
        self.assertFalse(guard.verify_simulation(before, unchanged, path)["can_claim_verified"])
        self.assertFalse(guard.verify_simulation(other, after, path)["can_claim_verified"])
        self.assertFalse(guard._simulation(dict(proof, discard_log=[])))
        self.assertFalse(guard._simulation(dict(proof, prior_failure={})))
        self.assertFalse(guard._simulation(dict(proof, manual_previous=None)))

    def test_manual_previous_rejects_ambiguous_snapshots(self):
        folder, before, after = self.manual_archive()
        path = folder / "evidence.json"
        for body in ("Unavailable Method Starter", ["Method Starter"], "Method Starter\nMethod To Recover: Other",
                     "Method Starter\n Method to recover : Other"):
            with self.subTest(body=body):
                changed = dict(after, dialogs=[dict(after["dialogs"][0], body_text=body)])
                self.assertFalse(guard.verify_simulation(before, changed, path)["can_claim_verified"])
        for extra in (" Method to recover: Another", "Method To Recover: Another"):
            with self.subTest(extra=extra):
                dialog = before["dialogs"][0]
                changed = dict(before, dialogs=[dict(dialog, body_text=dialog["body_text"] + "\n" + extra)])
                with self.assertRaises(ValueError):
                    evidence.check_manual_point(changed, "Other", "Demo", 1, self.mode)

    def test_manual_previous_respects_explicit_log_offset_before_run(self):
        offset = "-12:00" if datetime.now().astimezone().utcoffset() >= timedelta() else "+12:00"
        manual, _, respond = self.manual_point_fixture("Discard Previous", log_offset=offset)
        with patch.object(session, "LOGS", self.root):
            report = session.execute(respond, self.folder, self.pin, self.req, self.preview, 3, self.root,
                                     manual_previous=manual)
        self.assertNotIn("run", self.calls)
        self.assertIn("Wrong dialog log or time", report["error"])

    def test_manual_previous_decision_order_and_offset_in_archive(self):
        folder, _, _ = self.manual_archive()
        proof = resident.read(folder / "evidence.json")
        start = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=8)))

        def stamp(seconds):
            return start + timedelta(seconds=seconds)

        def log_at(line, when):
            row = ET.fromstring(line)
            row.set("TimeStamp", when.isoformat())
            return ET.tostring(row, encoding="unicode")

        proof.update(started_at=start.isoformat(), audit_started_at=start.isoformat(),
                     discard_checked_at=stamp(3).isoformat(), audit_ended_at=stamp(8).isoformat(),
                     ended_at=stamp(9).isoformat())
        proof["manual_previous"]["before"]["captured_at"] = stamp(-300).isoformat()
        proof["discard_log"] = [log_at(line, stamp(i)) for i, line in enumerate(proof["discard_log"], 1)]
        proof["audit_new_lines"] = [stamp(i).isoformat() + ";" + line.split(";", 1)[1]
                                    for i, line in enumerate(proof["audit_new_lines"], 4)]
        self.assertTrue(guard._simulation(proof))
        # A millisecond-truncated Running row can coincide with the decision check.
        same_ms = stamp(4).replace(microsecond=999)
        self.assertTrue(guard._simulation(dict(proof, discard_checked_at=same_ms.isoformat())))
        earlier = proof["audit_new_lines"].copy()
        earlier[0] = earlier[0].replace(stamp(4).isoformat(), stamp(4).replace(microsecond=100).isoformat())
        self.assertFalse(guard._simulation(dict(proof, audit_new_lines=earlier, discard_checked_at=same_ms.isoformat())))
        question, answer = proof["discard_log"]
        utc = log_at(answer, stamp(2).astimezone(timezone.utc))
        with self.subTest("same instant in UTC"):
            self.assertTrue(guard._simulation(dict(proof, discard_log=[question, utc])))
        for change in (dict(discard_checked_at=stamp(4).replace(microsecond=1000).isoformat()),
                       dict(discard_checked_at=stamp(6).isoformat(), discard_log=[question, log_at(answer, stamp(5))]),
                       dict(keep_log=[question, answer.replace("Discard Previous", "Keep Previous")]),
                       dict(keep_checked_at=stamp(3).isoformat())):
            with self.subTest(change=change):
                self.assertFalse(guard._simulation(dict(proof, **change)))

    def test_manual_previous_rejects_keep_before_run(self):
        manual, _, respond = self.manual_point_fixture("Keep Previous")
        with patch.object(session, "LOGS", self.root):
            report = session.execute(respond, self.folder, self.pin, self.req, self.preview, 3, self.root,
                                     manual_previous=manual)
        self.assertIn("Missing native receipt", report["error"])
        self.assertNotIn("run", self.calls)

    def test_manual_previous_checks_identity_before_prepare(self):
        manual, _, respond = self.manual_point_fixture("Discard Previous")
        for bad in (dict(manual, method="Demo"), dict(manual, method="Different"),
                    dict(manual, before=dict(manual["before"], captured_at="2000-01-01T00:00:00Z")),
                    dict(manual, before=dict(manual["before"], systemsw_pids=[9]))):
            result = session.execute(respond, self.folder, self.pin, self.req, self.preview, 3, self.root,
                                     manual_previous=bad)
            self.assertFalse(result["ok"])
            self.assertNotIn("prepare", self.calls)
        self.assertEqual(self.target.read_bytes(), b"previous")

    def test_audit_mismatch(self):
        t = datetime.now()
        begin = f"{t};u;Run Status;Demo;;;Running;"
        load = f"{t};u;Statement;Demo;Sample;LoadWorklist;Source file: target, Target file: archive;"
        end = f"{t};u;Run Status;Demo;;;Run finished successfully.;"
        for lines in ([begin, end], [begin, load, end, end], [load, begin, end],
                      [begin, load.replace("target", "another"), end],
                      [begin, load.replace("Sample", "OldScript"), end],
                      [begin, load.replace("Sample", ""), end],
                      [begin, load, end.replace("Demo", "Demo2")],
                      [begin, load, f"{t};u;Fatal;Demo;;;message;", end]):
            with self.subTest(lines=lines), self.assertRaises(ValueError):
                session.verify_audit(lines, "Demo", "target", t, t, script="Sample")

    def test_fluent_host_accepts_no_preview_and_reports_options(self):
        result = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("fluent_host.py")), "--help"],
                                capture_output=True, text=True, timeout=10, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--mode", result.stdout)
        self.assertIn("--no-auto-tips", result.stdout)
        self.assertNotIn("required: --preview", result.stdout)

    def test_cli_mode_mandatory(self):
        with patch.object(cli, "load_profiles", return_value=({"demo": {}}, "demo")):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertNotEqual(cli.main(["text", "--json"]), 0)
            self.assertEqual(json.loads(output.getvalue())["stage"], "mode")
            with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()):
                self.assertNotEqual(cli.main(["text", "--mode", "real", "--json"]), 0)
            self.assertNotEqual(json.loads(output.getvalue())["stage"], "mode")

    @contextlib.contextmanager
    def listening(self, accepts=1, *, pinned="default", preview_job=None, mode="auto"):
        profiles = {"demo": self.profile}
        endpoint = self.root / "session.local.json"
        pending = self.root / "pending.local.json"
        execute = session.execute
        pin = self.pin if pinned == "default" else pinned
        with (patch.multiple(resident, ROOT=self.root, ENDPOINT=endpoint, PENDING=pending),
              patch.object(cli, "DEFAULT_DB_DIR", self.root),
              patch.object(cli, "load_profiles", return_value=(profiles, "demo")),
              patch.object(resident, "execute", side_effect=lambda *a, **kw: execute(*a, audit_dir=self.root, **kw)),
              socket.socket() as listener):
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            session.save(endpoint, {"port": listener.getsockname()[1], "key": "test"})
            budget = {"left": accepts}

            class Limited:
                def accept(self):
                    if budget["left"] <= 0:
                        raise StopIteration()
                    budget["left"] -= 1
                    return listener.accept()

                def __getattr__(self, name):
                    return getattr(listener, name)

            limited = Limited()

            def serve():
                resident.serve(limited, self.fake, pin, "test", preview_job=preview_job, mode=mode)

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            yield thread, pending
            thread.join(2)

    def test_loopback_reuses_worker_rejects_duplicate(self):
        with self.listening(3) as (thread, pending):
            self.assertTrue(resident.submit(self.folder, 4)["ok"])
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                resident.submit(self.folder, 4)
            self.assertFalse(pending.exists())
            second = self.root / "20000101-010102"
            second.mkdir()
            for f in ("request.json", "inputs.json", "nlrun_normalized.gwl"):
                (second / f).write_bytes((self.folder / f).read_bytes())
            session.save(second / "request.json", dict(self.req, job=second.name))
            self.states = [session.PREPARING, "Unknown"]
            result = resident.submit(second, 4)
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertFalse(result["ok"])
            self.assertEqual(self.calls.count("run"), 2)
            self.assertEqual(self.calls.count("close"), 1)
            self.assertEqual(resident.read(pending)["job"], second.name)

    def test_loopback_stays_alive_after_failure_and_clear_pending(self):
        self.worker_overrides["run"] = TimeoutError("uncertain")
        with self.listening(4, pinned=None) as (thread, pending):
            report = resident.submit(self.folder, 4)
            self.assertFalse(report["ok"])
            self.assertTrue(thread.is_alive())
            self.assertEqual(resident.read(pending)["job"], self.folder.name)
            self.assertEqual(self.calls.count("run"), 1)
            status = resident.submit_action("status", timeout=3)
            self.assertTrue(status["ok"], status)
            self.assertEqual(status["pending"]["job"], self.folder.name)
            pending_job = resident.submit_action("clear_pending", timeout=3)
            self.assertTrue(pending_job["ok"], pending_job)
            self.assertTrue(pending_job["cleared"])
            self.assertFalse(pending.exists())
            # The same resident host accepts the next job without restarting.
            self.worker_overrides.pop("run")
            second, _ = self.make_job("20000101-010103")
            self.states = [session.PREPARING, session.FINISHED, "EditMode"]
            self.audit.write_text("Date;User;Record Type;Method;Script;Statement;Remarks;Reason\n"
                                  + "a" * 64 + "\n", encoding="utf-8")
            result = resident.submit(second, 4)
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertTrue(result["ok"], result)
            self.assertFalse(pending.exists())

    def test_clear_pending_requires_edit_mode(self):
        with self.listening(2, pinned=None) as (thread, pending):
            pending.write_text(json.dumps({"job": "20000101-000000"}), encoding="utf-8")
            self.worker_overrides["status"] = dict(state="RunModeRunning")
            blocked = resident.submit_action("clear_pending", timeout=3)
            self.assertFalse(blocked["ok"])
            self.assertTrue(pending.exists())
            self.worker_overrides.pop("status")
            cleared = resident.submit_action("clear_pending", timeout=3)
            self.assertTrue(cleared["ok"], cleared)
            self.assertFalse(pending.exists())

    def test_resident_host_runs_multiple_gwl_without_preview_lock(self):
        second, req2 = self.make_job("20000101-010104", b"other fixture\n")
        with self.listening(2, pinned=None) as (thread, pending):
            first_result = resident.submit_action("run_gwl", timeout=4, job=self.folder.name)
            self.states = [session.PREPARING, session.FINISHED, "EditMode"]
            second_result = resident.submit_action("run_gwl", timeout=4, job=second.name)
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertTrue(first_result["ok"], first_result)
            self.assertTrue(second_result["ok"], second_result)
            self.assertNotEqual(first_result["inputs"]["gwl"], second_result["inputs"]["gwl"])
            self.assertFalse(pending.exists())

    def test_resident_host_runs_method_without_gwl(self):
        folder = self.root / "20000101-010105"
        folder.mkdir()
        req = dict(job=folder.name, method="Demo_Return_Plate", mode="sim",
                   profile="demo", deck=str(self.root / "deck.json"), text="direct",
                   verified_zero_based_stored_tips=False)
        session.save(folder / "request.json", req)
        self.events = ["Running", "Run finished successfully."]
        self.audit_method = "Demo_Return_Plate"
        with self.listening(1, pinned=None) as (thread, pending):
            result = resident.submit_action(
                "run_method", timeout=4, job=folder.name,
                extra={"method": "Demo_Return_Plate", "mode": "sim", "profile": "demo",
                       "deck": str(self.root / "deck.json")})
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertTrue(result["ok"], result)
            self.assertFalse(result["write_worklist"])
            self.assertTrue(result["audit_verified"])
            self.assertEqual(result["method"], "Demo_Return_Plate")
            self.assertFalse((folder / "nlrun_normalized.gwl").exists())
            self.assertEqual(self.target.read_bytes(), b"previous")
            saved = resident.read(folder / "request.json")
            self.assertEqual(saved["mode"], "sim")
            self.assertIs(saved["write_worklist"], False)
            self.assertIsNone(resident.read(folder / "inputs.json")["gwl"])
            self.assertFalse(pending.exists())

    def test_control_actions_dispatch(self):
        with self.listening(5, pinned=None) as (thread, pending):
            status = resident.submit_action("status", timeout=3)
            self.assertTrue(status["ok"], status)
            self.assertEqual(status["state"], "EditMode")
            self.assertEqual(status["pid"], 1)
            self.assertEqual(status["detected_mode"], "sim")
            self.assertIn("dialogs", status)
            methods = resident.submit_action("list_methods", timeout=3)
            self.assertTrue(methods["ok"], methods)
            self.assertIn("Demo", methods["runnable_methods"])
            self.assertIn("Demo", methods["methods"])
            self.assertEqual(methods["maintenance_methods"], ["Maint"])
            for action in ("pause", "resume", "stop"):
                reply = resident.submit_action(action, timeout=3)
                self.assertTrue(reply["ok"], reply)
                self.assertIn(action, self.calls)
            thread.join(2)
            self.assertFalse(thread.is_alive())

    def test_nonfatal_dialog_block_clear_pending_recovers_without_restart(self):
        with self.listening(3, pinned=None) as (thread, pending):
            pending.write_text(json.dumps({"job": "20000101-000000"}), encoding="utf-8")
            self.worker_overrides["status"] = dict(
                state="EditMode", mode="Instrument Mode: Simulated (TECAN,FLUENT,1234567890)",
                detected_mode="sim", error="Unanswered CommonErrorDialog; inspect locally",
                blocked_fatal=False,
                dialogs=[{"id": "FCA_DEVAX_001_075", "body": "", "answered": False}])
            status = resident.submit_action("status", timeout=3)
            self.assertFalse(status["ok"])
            self.assertEqual(status["state"], "EditMode")
            self.assertEqual(status["pending"]["job"], "20000101-000000")
            cleared = resident.submit_action("clear_pending", timeout=3)
            self.assertTrue(cleared["ok"], cleared)
            self.assertTrue(cleared["cleared"])
            self.assertEqual(cleared["action"], "clear_pending")
            self.assertEqual(cleared["dialogs"], [])
            self.assertFalse(pending.exists())
            self.assertEqual(self.calls, ["status", "status", "reset-error"])
            self.worker_overrides.pop("status")
            second, _ = self.make_job("20000101-010106")
            self.states = [session.PREPARING, session.FINISHED, "EditMode"]
            self.audit.write_text("Date;User;Record Type;Method;Script;Statement;Remarks;Reason\n"
                                  + "a" * 64 + "\n", encoding="utf-8")
            result = resident.submit(second, 4)
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertTrue(result["ok"], result)
            self.assertFalse(pending.exists())

    def test_clear_pending_refuses_fatal_block(self):
        with self.listening(1, pinned=None) as (thread, pending):
            pending.write_text(json.dumps({"job": "20000101-000000"}), encoding="utf-8")
            self.worker_overrides["status"] = dict(state="EditMode", error="API error: hardware fault",
                                                   blocked_fatal=True)
            result = resident.submit_action("clear_pending", timeout=3)
            self.assertFalse(result["ok"])
            self.assertIn("hardware fault", result["error"])
            self.assertTrue(pending.exists())
            self.assertEqual(self.calls, ["status"])

    def test_prepare_waits_through_waiting_for_system(self):
        self.states = ["RunModeWaitingForSystem", session.PREPARING, session.FINISHED, "EditMode"]
        result = self.execute()
        self.assertTrue(result["ok"], result)
        self.assertEqual([item["state"] for item in result["states"]],
                         ["EditMode", "RunModeWaitingForSystem", session.PREPARING,
                          "RunModeRunFinished", "EditMode"])
        self.assertEqual(self.calls.count("run"), 1)

    def test_switch_mode_hot_sync_and_rejects_busy_or_pending(self):
        script_calls = []

        def switch_script(target, timeout):
            script_calls.append((target, timeout))
            if target == "real":
                self.mode = "Instrument Mode: Real (TECAN,FLUENT,1234567890)"
            else:
                self.mode = "Instrument Mode: Simulated (TECAN,FLUENT,1234567890)"
            return {"ok": True, "changed": True, "before_mode": "sim" if target == "real" else "real",
                    "after_mode": target, "target_mode": target, "pid": 1, "elapsed_ms": 5, "error": None}

        stale_folder = self.root / "20000101-010120"
        stale_folder.mkdir()
        real_folder = self.root / "20000101-010121"
        real_folder.mkdir()
        with self.listening(6, pinned=None, mode="sim") as (thread, pending):
            with patch.object(resident, "_run_switch_mode_script", side_effect=switch_script) as script:
                pending.write_text(json.dumps({"job": "20000101-000000"}), encoding="utf-8")
                blocked = resident.submit_action("switch_mode", timeout=3, extra={"mode": "real"})
                self.assertFalse(blocked["ok"])
                self.assertIn("Pending", blocked["error"])
                self.assertEqual(script.call_count, 0)
                pending.unlink()
                self.worker_overrides["status"] = dict(state="RunModeRunning")
                busy = resident.submit_action("switch_mode", timeout=3, extra={"mode": "real"})
                self.assertFalse(busy["ok"])
                self.assertIn("Not in EditMode", busy["error"])
                self.assertEqual(script.call_count, 0)
                self.worker_overrides.pop("status")
                bad = resident.submit_action("switch_mode", timeout=3, extra={"mode": "auto"})
                self.assertFalse(bad["ok"])
                self.assertIn("sim or real", bad["error"])
                self.assertEqual(script.call_count, 0)
                result = resident.submit_action("switch_mode", timeout=3, extra={"mode": "real"})
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["action"], "switch_mode")
                self.assertEqual(result["detected_mode"], "real")
                self.assertEqual(result["target_mode"], "real")
                self.assertTrue(result["changed"])
                self.assertEqual(script_calls, [("real", 3)])
                self.assertEqual(self.mode, "Instrument Mode: Real (TECAN,FLUENT,1234567890)")
                self.assertIn("refresh-mode", self.calls)
                # The stale sim request is rejected after the hot switch.
                with self.assertRaisesRegex(ValueError, "Requested mode does not match host mode"):
                    resident.submit_action(
                        "run_method", timeout=4, job=stale_folder.name,
                        extra={"method": "Demo_Return_Plate", "mode": "sim", "profile": "demo",
                               "deck": str(self.root / "deck.json")})
                self.assertFalse((self.root / "pending.local.json").exists())
                # A real-mode request is accepted by the same resident without restart.
                self.events = ["Running", "Run finished successfully."]
                self.audit_method = "Demo_Return_Plate"
                self.states = [session.PREPARING, session.FINISHED, "EditMode"]
                real = resident.submit_action(
                    "run_method", timeout=4, job=real_folder.name,
                    extra={"method": "Demo_Return_Plate", "mode": "real", "profile": "demo",
                           "deck": str(self.root / "deck.json")})
                thread.join(2)
                self.assertFalse(thread.is_alive())
                self.assertTrue(real["ok"], real)
                self.assertEqual(real["mode_expected"], "real")
                self.assertFalse(pending.exists())

    def test_switch_mode_script_failure_does_not_refresh_worker(self):
        with self.listening(1, pinned=None, mode="sim") as (thread, pending):
            with patch.object(resident, "_run_switch_mode_script",
                              return_value={"ok": False, "error": "Not in EditMode: Mode: RUNNING"}) as script:
                result = resident.submit_action("switch_mode", timeout=3, extra={"mode": "real"})
                self.assertFalse(result["ok"])
                self.assertIn("Not in EditMode", result["error"])
                script.assert_called_once_with("real", 3)
                self.assertNotIn("refresh-mode", self.calls)

    @unittest.skipUnless(shutil.which("powershell.exe"), "Windows PowerShell not available")
    def test_switch_mode_script_parses_without_errors(self):
        script = Path(session.WORKER).with_name("switch_mode.ps1")
        command = ("$errors = $null; "
                   f"[void][System.Management.Automation.Language.Parser]::ParseFile('{script}', [ref]$null, [ref]$errors); "
                   "if ($errors.Count -gt 0) { $errors | ForEach-Object { $_.Message }; exit 1 }")
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                                capture_output=True, text=True, timeout=30, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
