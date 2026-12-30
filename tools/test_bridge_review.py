"""Offline regression tests. The driver and profile are replaced with local fixtures."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import bridge_review as review
from fluent_bridge import evidence, session


def script(location="original"):
    return f"""<Script><ObjectName>Sample</ObjectName>
    <WorklistPath>"input.gwl"</WorklistPath>
    <Details>&lt;VxWorkspaceDelta xmlns="urn:test"&gt;&lt;Job&gt;
    &lt;Value&gt;item&lt;/Value&gt;&lt;Location&gt;{location}&lt;/Location&gt;
    &lt;/Job&gt;&lt;/VxWorkspaceDelta&gt;</Details></Script>"""


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.method = self.folder / "method.xmth"
        self.method.write_text("<Method><ObjectName>M</ObjectName><Reference><Guid>sample</Guid>"
                               "<TypeId>Script</TypeId></Reference></Method>", encoding="utf-8")
        self.source = self.folder / "sample.xscr"
        self.source.write_text(script(), encoding="utf-8")
        self.target = self.folder / "input.gwl"
        self.deck = self.folder / "data.json"
        self.deck.write_text("{}", encoding="utf-8")
        prefix = patch.object(review, "OUT", self.folder)
        prefix.start()
        self.addCleanup(prefix.stop)

    def command(self, *args, code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(review.main([*map(str, args), "--json"]), code, out.getvalue())
        return json.loads(out.getvalue())

    def test_snapshot_delta_diff_and_immutable_history(self):
        first = self.command("snapshot", "--script", self.source, "--save")
        self.source.write_text(script("changed"), encoding="utf-8")
        second = self.command("snapshot", "--script", self.source, "--compare", first["file"], code=1)
        change = second["changes"]["delta_jobs"]
        self.assertEqual(change["before"], [{"values": ["item"], "locations": ["original"], "base_ids": []}])
        self.assertEqual(change["after"][0]["locations"], ["changed"])
        self.assertEqual(first["snapshot"], evidence.read_object(Path(first["file"])))

    def test_ambiguous_binding(self):
        self.method.write_text(self.method.read_text().replace("</Method>",
                               "<Reference><TypeId>Script</TypeId><Guid>old</Guid></Reference></Method>"))
        self.command("snapshot", "--method", "M", "--db", self.folder, code=2)

    def test_wrong_script_name(self):
        result = self.command("snapshot", "--method", "M", "--db", self.folder,
                              "--expect-script", "New", code=1)
        self.assertIn("SCRIPT_MISMATCH", result["error"])
        self.assertEqual(result["snapshot"]["script_name"], "Sample")

    def test_explicit_empty_expected_script_and_ambiguous_source(self):
        self.command("snapshot", "--script", self.source, "--expect-script", "", code=1)
        ref = "<Reference><TypeId>WorktableWorkspace</TypeId><ObjectName>WS</ObjectName></Reference>"
        for xml in (script().replace("input.gwl", ""), script().replace("</Script>", ref * 2 + "</Script>")):
            self.source.write_text(xml, encoding="utf-8")
            self.command("snapshot", "--script", self.source, code=2)

    def test_snapshot_scope_and_history(self):
        self.target.write_bytes(b"original")
        args = ["snapshot", "--method", "M", "--db", self.folder, "--deck", self.deck,
                "--worklist", self.target]
        first = Path(self.command(*args, "--save")["file"])
        original = (first.read_bytes(), first.stat().st_mtime_ns)
        self.command(*args, "--compare", first)
        self.deck.write_bytes(b'{"id":1}')
        self.target.write_bytes(b"changed")
        second = self.command(*args, "--save", "--compare", first, code=1)
        self.assertEqual(set(second["changes"]), {"deck_sha256", "worklist_sha256"})
        self.assertNotEqual(str(first), second["file"])
        self.assertEqual(original, (first.read_bytes(), first.stat().st_mtime_ns))

    def test_invalid_xml(self):
        self.source.write_text("<incomplete>")
        self.command("snapshot", "--script", self.source, code=2)

    def test_reference_cannot_supply_script_identity(self):
        self.source.write_text("<Script><Reference><ObjectName>Wrong</ObjectName></Reference>"
                               "<WorklistPath>input.gwl</WorklistPath></Script>", encoding="utf-8")
        self.command("snapshot", "--script", self.source, code=2)

    def archive(self, name, change=None):
        # Use the in-process fake worker only. Construct the local receipt without a socket.
        from test_api_session import SessionTests
        if not hasattr(self, "fixture"):
            self.fixture = SessionTests()
            self.fixture.setUp()
            self.addCleanup(self.fixture.doCleanups)
        fake = self.fixture
        folder = fake.folder = self.folder / name
        folder.mkdir()
        fake.preview = folder / "nlrun_normalized.gwl"
        fake.preview.write_bytes(b"fixture\n")
        fake.req.update(job=name, text="fixture")
        fake.states = [session.PREPARING, session.FINISHED, "EditMode"]
        with patch.object(session, "LOGS", fake.root):
            proof = fake.execute()
        self.assertTrue(proof["ok"], proof)
        proof.update(resident_id="a" * 32, preview_job="20000101-000000")
        # The fake worker can finish inside a single Windows clock tick.
        proof["timings_ms"].update(check=1, prepare=2, prepare_wait=1, dispatch=5, run=1, run_wait=2,
                                   close=1, complete=1, close_wait=1, audit=1, total=12)
        for item, ms in zip(proof["states"], (1, 4, 8, 9)):
            item["ms"] = ms
        if change:
            change(proof)
        before, after = fake.snapshots()
        before.update(captured_at=proof["started_at"], systemsw_pids=[proof["pid"]])
        after.update(captured_at=proof["ended_at"], systemsw_pids=[proof["pid"]])
        fields = evidence.RUN_FIELDS + evidence.OPTIONAL_RUN_FIELDS
        result = dict(fake.req, ok=True, stage="done", run_dir=str(folder), request=str(folder / "request.json"),
                      evidence=str(folder / "evidence.json"), worklist_preview=str(fake.preview),
                      worklist_lines=["fixture"], audit_file=proof["audit_file"], audit_lines=proof["audit_new_lines"],
                      script_name=fake.pin["script_name"], script_guid=fake.pin["script_guid"],
                      state_sequence=[item["state"] for item in proof["states"]],
                      run={k: proof[k] for k in fields if k in proof})
        for key, data in (("request", fake.req), ("inputs", proof["inputs"]), ("evidence", proof),
                          ("result", result), ("before", before), ("after", after)):
            session.save(folder / (key + ".json"), data)
        return folder

    def test_timings_separate_failures_and_nearest_rank(self):
        folders = []
        for n in range(1, 21):
            def change(proof):
                proof["timings_ms"].update(check=0, prepare=0, prepare_wait=0, dispatch=n, total=10000)
                for item, stamp in zip(proof["states"], (0, n, n + 1, n + 2)):
                    item["ms"] = stamp
            folders.append(self.archive(str(n), change))
        result = self.command("timings", *reversed(folders), self.folder / "missing", code=1)
        self.assertEqual((result["samples"], result["failed"]), (20, 1))
        self.assertEqual(result["timings_ms"]["dispatch"], {"p50": 10, "p95": 19})

    def test_timings_reject_mixed_and_duplicate_runs(self):
        first = self.archive("first")
        self.command("timings", first, first, code=2)
        for field, value in (("resident_id", "b" * 32), ("preview_job", "other"), ("pid", 2),
                             ("inputs", dict(self.fixture.pin, deck_sha256="a" * 64))):
            with self.subTest(field=field):
                other = self.archive(field, lambda d: d.update({field: value}))
                self.command("timings", first, other, code=2)
        second = self.archive("second")
        self.command("timings", second, first)
        (second / "before.json").write_bytes((first / "before.json").read_bytes())
        self.command("timings", first, second, code=2)

    def test_timings_exclude_missing_or_failed_guard_and_legacy(self):
        first = self.archive("valid")
        failed = self.archive("failed")
        path = failed / "after.json"
        session.save(path, dict(evidence.read_object(path), dialogs=[{"title": "Error"}]))
        missing = self.archive("missing")
        (missing / "before.json").unlink()
        legacy = self.archive("old", lambda d: (d.pop("resident_id"), d.pop("preview_job")))
        self.command("review", legacy)
        result = self.command("timings", first, failed, missing, legacy, code=1)
        self.assertEqual((result["samples"], result["failed"]), (1, 3))
        self.assertIn("FAILED", result["failures"][0]["issues"][0])

    def test_timings_exclude_invalid_and_incomplete_intervals(self):
        for index, change in enumerate((
                lambda t: t.pop("run"), lambda t: t.update(run=-1), lambda t: t.update(run=True),
                lambda t: t.update(run=10 ** 500), lambda t: t.update(run=t["total"]),
                lambda t: t.update(prepare=t["total"], dispatch=0),
                lambda t: t.update(close_check=1, close=1, total=10000),
                lambda t: t.update(close_check=t["total"], close=0),
                lambda t: t.update(complete=1, close_wait=0, total=10000))):
            with self.subTest(index=index):
                folder = self.archive(str(index), lambda d: change(d["timings_ms"]))
                result = self.command("timings", folder, code=1)
                self.assertEqual((result["samples"], result["failed"]), (0, 1))

    def test_timings_require_chronological_state_stamps(self):
        for index, change in enumerate((
                lambda p: p.update(timings_ms={k: 0 for k in p["timings_ms"]}),
                lambda p: p["states"][0].update(ms=p["timings_ms"]["total"]),
                lambda p: p["states"][1].update(ms=p["timings_ms"]["dispatch"] + 1),
                lambda p: p["states"][-1].update(ms=p["timings_ms"]["total"] + 1),
                lambda p: p["states"][0].update(ms=-1),
                lambda p: p["states"][0].update(ms=False),
                lambda p: p["states"][0].pop("ms"))):
            with self.subTest(index=index):
                folder = self.archive(str(index), change)
                result = self.command("timings", folder, code=1)
                self.assertEqual((result["samples"], result["failed"]), (0, 1))
        def checked(proof):
            row = proof["timings_ms"]
            row.update(close_check=row["close"], close=0)
        self.command("timings", self.archive("checked", checked))

    def test_seven_digit_utc_snapshot_timestamp(self):
        self.assertEqual(evidence.aware_time("2026-01-01T09:30:00.1234567Z"),
                         evidence.aware_time("2026-01-01T17:30:00.123456+08:00"))

    def test_legacy_scripts_removed_and_helper_scripts_ready(self):
        base = Path(evidence.__file__).parent
        for removed in ("drive.ps1", "prepare_call.ps1"):
            self.assertFalse((base / removed).exists())
        ensure_sim = (base / "ensure_sim.ps1").read_text(encoding="utf-8-sig")
        self.assertNotIn("throw 'Legacy UI driver disabled.", ensure_sim)
        self.assertTrue((base / "click_dialog.ps1").is_file())

    def test_no_handoff_then_record(self):
        self.command("handoff", code=1)
        self.command("handoff", "--done", "partial", code=2)
        args = ["handoff", "--goal", "g", "--done", "d", "--blocker", "b", "--next", "n", "--proof", "ref"]
        first = self.command(*args)
        self.assertEqual(self.command("handoff"), first)
        self.assertEqual(first["note"]["proof"], ["ref"])
