"""No vendor libraries or devices. The loopback test uses a temporary directory and fake worker."""
import contextlib
from datetime import datetime
import io
import json
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch

from fluent_bridge import cli, guard, resident, session


class SessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / "20000101-010101"
        self.folder.mkdir()
        self.audit = self.root / "AuditTrail_today.csv"
        self.audit.write_text("Date;User;Record Type;Method;Script;Statement;Remarks;Reason\n"
                              + "a" * 64 + "\n", encoding="utf-8")
        self.target = self.root / "target.gwl"
        self.target.write_bytes(b"previous")
        self.preview = self.folder / "nlrun_normalized.gwl"
        self.preview.write_bytes(b"fixture")
        method = self.root / "method.xmth"
        script = self.root / "s.xscr"
        deck = self.root / "deck.json"
        session.save(deck, {"meta": {"workspace_name": "Bench"}})
        method.write_text("<ObjectName>Demo</ObjectName><Reference><Guid>s</Guid>"
                          "<TypeId>Script</TypeId></Reference>", encoding="utf-8")
        script.write_text("<Reference><ObjectName>Bench</ObjectName><TypeId>WorktableWorkspace</TypeId>"
                          f"</Reference><WorklistPath>{self.target}</WorklistPath>"
                          "<UseLegacyGwlFileFormat>True</UseLegacyGwlFileFormat>"
                          "LoadWorklistStatementData ExecuteWorklistStatementData", encoding="utf-8")
        self.req = dict(dry_run=False, method="Demo", mode="sim", workspace="Bench", profile="demo",
                        worklist_target=str(self.target), deck=str(deck),
                        carrier=dict(method_file=str(method), script_file=str(script)))
        self.pin = session.fingerprint(self.req, self.preview)
        session.save(self.folder / "request.json", self.req)
        session.save(self.folder / "inputs.json", self.pin)
        self.calls = []
        self.states = [session.PREPARING, session.FINISHED, "EditMode"]
        self.mode = "Simulated"
        self.fail = {}
        self.events = ["Running", "LoadWorklist", "Run finished successfully."]

    def fake(self, command, timeout):
        self.calls.append(command)
        state = "EditMode" if command in ("check", "complete") else None
        if command == "poll":
            state = self.states.pop(0)
        if command == "run":
            with self.audit.open("a", encoding="utf-8") as f:
                for item in self.events:
                    body = ("Statement;Demo;;LoadWorklist;Source file: %s, Target file: archive" % self.target
                            if item == "LoadWorklist" else "Run Status;Demo;;;" + item)
                    f.write(f"{datetime.now().isoformat(' ')};user;{body};\n")
        reply = dict(state=state, mode=self.mode, pid=1, ready=True, error=None, dialogs=[])
        if command in self.fail:
            extra = self.fail[command]
            if isinstance(extra, Exception):
                raise extra
            reply.update(extra)
        return reply

    def execute(self):
        return session.execute(self.fake, self.folder, self.pin, self.req, self.preview, 3, self.root)

    def test_once_and_verified(self):
        result = self.execute()
        self.assertTrue(result["ok"], result)
        self.assertTrue(guard._simulation(result))
        self.assertFalse(guard._simulation(dict(result, audit_verified=False)))
        self.assertEqual(self.calls, ["check", "prepare", "poll", "run", "poll", "close", "poll", "complete"])
        self.assertEqual((self.folder / "previous_worklist.gwl").read_bytes(), b"previous")
        self.assertIn("dispatch", result["timings_ms"])

    def test_not_ready_no_run(self):
        self.fail["poll"] = dict(ready=False)
        self.assertFalse(self.execute()["ok"])
        self.assertNotIn("run", self.calls)

    def test_unknown_never_closes(self):
        self.states[1] = "Unknown"
        self.assertFalse(self.execute()["ok"])
        self.assertEqual(self.calls.count("run"), 1)
        self.assertNotIn("close", self.calls)

    def test_timeout_no_resend_or_close(self):
        self.fail["run"] = TimeoutError("lost")
        result = self.execute()
        self.assertFalse(result["ok"])
        self.assertEqual(result["run_requests"], 1)
        self.assertEqual(self.calls.count("run"), 1)
        self.assertNotIn("close", self.calls)

    def test_unanswered_dialog(self):
        self.fail["prepare"] = dict(error="blocked", dialogs=[dict(id="FCA_DEVAX_001_075", body="")])
        result = self.execute()
        self.assertFalse(result["ok"])
        self.assertEqual(result["dialogs"][0]["body"], "")
        self.assertNotIn("run", self.calls)

    def test_process_changed(self):
        self.fail["poll"] = dict(pid=2)
        self.assertFalse(self.execute()["ok"])
        self.assertNotIn("run", self.calls)

    def test_before_target_write(self):
        for mode in ["Real", None, "Not Simulated", "Simulated / Real"]:
            with self.subTest(mode=mode):
                self.mode = mode
                self.assertFalse(self.execute()["ok"])
                self.assertEqual(self.target.read_bytes(), b"previous")

    def test_real_rejected(self):
        self.req["mode"] = "real"
        self.pin["mode"] = "real"
        self.assertFalse(self.execute()["ok"])
        self.assertEqual(self.calls, [])

    def test_drift(self):
        self.preview.write_bytes(b"changed")
        self.assertFalse(self.execute()["ok"])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.target.read_bytes(), b"previous")

    def test_audit_not_inferred_from_state(self):
        self.events = []
        self.assertFalse(self.execute()["ok"])

    def test_previous_run_without_terminal_state(self):
        with self.audit.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now()};u;Run Status;Demo;;;Running;\n")
        self.assertFalse(self.execute()["ok"])
        self.assertEqual(self.calls, ["check"])
        self.assertEqual(self.target.read_bytes(), b"previous")

    def test_audit_mismatch(self):
        t = datetime.now()
        begin = f"{t};u;Run Status;Demo;;;Running;"
        load = f"{t};u;Statement;Demo;;LoadWorklist;Source file: target, Target file: archive;"
        end = f"{t};u;Run Status;Demo;;;Run finished successfully.;"
        for lines in ([begin, end], [begin, load, end, end], [load, begin, end],
                      [begin, load.replace("target", "another"), end],
                      [begin, load, end.replace("Demo", "Demo2")],
                      [begin, load, f"{t};u;Fatal;Demo;;;message;", end]):
            with self.subTest(lines=lines), self.assertRaises(ValueError):
                session.verify_audit(lines, "Demo", "target", t, t)

    def test_cli_mode_mandatory(self):
        with patch.object(cli, "load_profiles", return_value=({"demo": {}}, "demo")):
            for args in ([], ["--mode", "real"]):
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertNotEqual(cli.main(["text", "--json", *args]), 0)
                self.assertEqual(json.loads(output.getvalue())["stage"], "mode")

    @contextlib.contextmanager
    def listening(self):
        profiles = {"demo": dict(method="Demo", deck=self.req["deck"])}
        endpoint = self.root / "session.local.json"
        pending = self.root / "pending.local.json"
        execute = session.execute
        with (patch.multiple(resident, ROOT=self.root, ENDPOINT=endpoint, PENDING=pending),
              patch.object(cli, "DEFAULT_DB_DIR", self.root),
              patch.object(cli, "load_profiles", return_value=(profiles, "demo")),
              patch.object(resident, "execute", side_effect=lambda *a: execute(*a, audit_dir=self.root)),
              socket.socket() as listener):
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            session.save(endpoint, {"port": listener.getsockname()[1], "key": "test"})
            thread = threading.Thread(target=resident.serve, args=(listener, self.fake, self.pin, "test"),
                                      daemon=True)
            thread.start()
            yield thread, pending

    def test_loopback_reuses_worker_rejects_duplicate(self):
        with self.listening() as (thread, pending):
            self.assertTrue(resident.submit(self.folder, 4)["ok"])
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                resident.submit(self.folder, 4)
            self.assertFalse(pending.exists())
            second = self.root / "20000101-010102"
            second.mkdir()
            for f in ("request.json", "inputs.json", "nlrun_normalized.gwl"):
                (second / f).write_bytes((self.folder / f).read_bytes())
            self.states = [session.PREPARING, "Unknown"]
            result = resident.submit(second, 4)
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertFalse(result["ok"])
            self.assertEqual(self.calls.count("run"), 2)
            self.assertEqual(self.calls.count("close"), 1)
            self.assertEqual(resident.read(pending)["job"], second.name)

    def test_loopback_latches_after_failure(self):
        self.fail["run"] = TimeoutError("uncertain")
        with self.listening() as (thread, pending):
            report = resident.submit(self.folder, 4)
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertFalse(report["ok"])
            self.assertEqual(resident.read(pending)["job"], self.folder.name)
            self.assertEqual(self.calls.count("run"), 1)
