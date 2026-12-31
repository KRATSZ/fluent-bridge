"""Synthetic fixtures exercise all four tools without vendor input files."""

import io
import json
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from metabiofab_d28.fluent_tools import (
    INFOPAD_UIA_PS1, ScriptIndex, diagnose_run, parse_audit_trail, parse_infopad, parse_ulf_xml, parse_zeia,
)
from metabiofab_d28.fluent_tools import infopad_parser, log_diagnostics, script_search, zeia_parser


class Tools(unittest.TestCase):
    def test_water_only_worklist(self):
        from metabiofab_d28.fluent_tools.sim_deck import water_worklist, PLATE, SOURCE

        def row(kind, name, well):
            return f"{kind};{name};;{name.split('[')[0]};{well};;100;Water Free Single;;1;\n"

        data = "".join(row("A", SOURCE, 1) + row("D", PLATE, n) for n in range(1, 9)).encode()
        rows = water_worklist(data)
        self.assertEqual(len(rows), 16)
        self.assertEqual([r["well"] for r in rows[1::2]], list(range(1, 9)))
        self.assertEqual(sum(r["volume_ul"] for r in rows[1::2]), 800)
        for old, new in ((b"Water Free Single", b"other"), (b";;100;", b";;99;"), (b";;100;", b";;201;")):
            self.assertRaises(ValueError, water_worklist, data.replace(old, new, 1))

    def test_log_rotation_preserves_unique_message_ids(self):
        from metabiofab_d28.fluent_tools.ulf_rollover import join_ulf_rotation

        def row(n):
            return f'<Log MsgID="{n}" TimeStamp="2026-12-31 19:24:50.00{n}" Severity="Info" Message="move"/>'.encode()

        name = "LogFile 2026-12-31 00.39.18.161.ulf"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(name, b"<xmllog>\n " + row(7) + b"\n  " + row(8) + b"\n</xmllog>")
        data = buf.getvalue()
        merged, proof = join_ulf_rotation(name, data, 7, b"<xmllog>\n"+row(9))
        self.assertTrue(proof["contiguous"])
        self.assertEqual(proof["records"], 2)
        self.assertEqual(merged.count(b"MsgID="), 2)
        for broken in (row(8), row(10), row(9)+row(9)):
            self.assertRaises(ValueError, join_ulf_rotation, name, data, 7, broken)


    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.archive = self.dir / "fixture.zip"
        m, s, w = (str(UUID(int=i)) for i in (1, 2, 3))
        self.ids = m, s, w
        method = f"""<Payload><ObjectName>Demo</ObjectName><Reference>
            <Guid>{s}</Guid><TypeId>Script</TypeId><ObjectName>Read</ObjectName>
            </Reference></Payload>"""
        script = f"""<Payload><ObjectName>Read</ObjectName>
            <Reference><Guid>{w}</Guid><TypeId>WorktableWorkspace</TypeId></Reference>
            <ScriptGroup><Object><LoadWorklistStatementDataV4>
            <WorklistPath>&quot;demo.gwl&quot;</WorklistPath><LoadWorklistStatementBaseData/>
            </LoadWorklistStatementDataV4></Object><Object><ExecuteWorklistStatementDataV1/>
            </Object></ScriptGroup></Payload>"""
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr(f"Methods/{m}.xmth", method)
            z.writestr(f"Scripts/{s}.xscr", script.encode("utf-16"))
            z.writestr("metadata.txt", "ignored")

    def test_archive_links_method_script_and_workspace(self):
        pkg = parse_zeia(self.archive)
        self.assertTrue(pkg.is_archive)
        self.assertEqual(pkg.parse_errors, [])
        self.assertEqual(pkg.counts, {"method": 1, "script": 1})
        chain, = pkg.method_chains
        self.assertEqual(chain.method_guid, self.ids[0])
        self.assertEqual(chain.scripts[0]["guid"], self.ids[1])
        self.assertEqual(chain.workspaces[0]["guid"], self.ids[2])
        self.assertEqual(chain.worklist_paths, ["demo.gwl"])
        self.assertEqual(list(self.dir.iterdir()), [self.archive])

    def test_search_context_and_index_roundtrip(self):
        index = ScriptIndex.build(self.archive)
        path = self.dir / "index.json"
        index.save_json(path)
        loaded = ScriptIndex.load_json(path)
        hit, = loaded.search(method="Demo", command_type="LoadWorklist", fuzzy=False, context_lines=1)
        self.assertEqual(hit.script_guid, self.ids[1])
        self.assertIn("ExecuteWorklist", hit.context_after[0])
        self.assertTrue(loaded.search(query=r"demo\.gwl", regex=True))
        self.assertFalse(loaded.search(query="missing", fuzzy=False))

    def test_gwl_index_uses_strict_filters(self):
        sample = self.dir / "demo.gwl"
        sample.write_text('\ufeffC;demo\nA;"label;one";;;1;;;1;first;\nD;two;;;1;;;1;second;\nW1;\n')
        index = ScriptIndex.build(self.dir)
        entry, = index.entries
        self.assertEqual([s.command_type for s in entry.statements], ["Comment", "Aspirate", "Dispense", "Wash"])
        self.assertEqual(len(index.search(labware="label;one", liquid_class="first", fuzzy=False)), 1)
        self.assertFalse(index.search(labware="two", liquid_class="first", fuzzy=False))

    def test_partial_ulf_and_quoted_audit(self):
        text = ('previous</Log><Log Message="truncated"><Log Severity="Warning" Message="a &amp; b"/>'
                '<Log Severity="Error" Message="bad"><Detail>detail</Detail></Log><Log Severity="Info"')
        rows = parse_ulf_xml(text)
        self.assertEqual([(r.severity, r.message) for r in rows], [("Warning", "a & b"), ("Error", "bad")])
        self.assertEqual(rows[1].children["Detail"], "detail")
        row, = parse_audit_trail('t;;Statement;m;s;LoadWorklist;"a;b.gwl";"x;y"')
        self.assertEqual((row.remarks, row.reason), ("a;b.gwl", "x;y"))

    def test_utf16_logging_and_migration_context(self):
        trace = self.dir / "trace.xml"
        trace.write_bytes(('<Log Severity="Error" Message="Error during CreateWorktableJob"/>'
                           '<Log Severity="Warning" Message="workspace is not in the API"/>' * 2).encode("utf-16"))
        report = diagnose_run(ulf_path=trace)
        self.assertEqual((report.raw_error_count, report.raw_warning_count), (2, 2))
        self.assertEqual(report.warning_categories["workspace_api_missing_during_migration"].count, 2)
        self.assertEqual(report.actionable_warning_count, 2)

    def test_infopad_unknown_and_incomplete(self):
        for missing in ({"infopad_found": False}, {"window_found": False}, {"entries_truncated": True}):
            report = parse_infopad({"entries": [], **missing})
            self.assertFalse(report.can_run_safely)
            self.assertFalse(report.summary["capture_available"])

    def test_infopad_message_classification_and_reader(self):
        raw = {"tabs": [{"name": "Search"}], "entries": [
            {"text": "Search"}, {"text": "Line 4 (Dispense) Undefined variable 'x'", "severity_hint": "Error"},
            {"text": "Warning: Worktable conflict - Carrier overlaps with site 4"}]}
        report = parse_infopad(json.dumps({"infopad": raw}))
        self.assertEqual(report.total_lines_parsed, 2)
        self.assertEqual(report.blocking_errors[0].category, "undefined_variable")
        self.assertEqual(report.blocking_errors[0].line_number, 4)
        self.assertEqual(len(report.warnings), 1)
        for action in ("InvokePattern", ".Invoke(", "SendKeys", "SetFocus", "mouse_event", "TogglePattern"):
            self.assertNotIn(action, INFOPAD_UIA_PS1)

    def test_four_json_commands(self):
        path = self.dir / "panel.txt"
        path.write_text("Warning: review trace")
        audit = self.dir / "audit.csv"
        audit.write_text("t;;Run;demo;;;Running;")
        for module, args, key in (
            (zeia_parser, [str(self.archive)], "method_chains"),
            (script_search, [str(self.archive), "--command", "LoadWorklist"], "matches"),
            (log_diagnostics, ["--audit", str(audit)], "audit_summary"),
            (infopad_parser, [str(path)], "warnings"),
        ):
            with self.subTest(module=module.__name__), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(module.main([*args, "--json"]), 0)
                self.assertTrue(json.loads(out.getvalue())[key])
