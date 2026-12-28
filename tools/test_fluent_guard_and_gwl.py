"""Offline safety policy, evidence and numeric worklist checks."""
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from fluent_bridge import guard, gwl_fast
from core.worklist import parse_line


def snapshot(body="The carrier method is ready. Continue?", **dialog):
    return dict(systemsw_running=True, systemsw_pids=[1], dialogs=[
        {"title": "Confirm", "body_text": body, "buttons": ["OK", "Cancel"], **dialog}])


class GuardTests(unittest.TestCase):
    def test_stored_diti_decision_depends_on_the_button(self):
        question = "Start run with stored DiTi positions? Select No if you want to run with fresh DiTis."
        for dialog in (dict(body=question, error_ids=["VX_APPFR_011_003"]),
                       dict(body=question), dict(body="Use stored DiTi positions?"),
                       dict(body="Continue with stored DiTi positions?"),
                       dict(body="Use stored DiTi positions? No = fresh DiTis."),
                       dict(body="Start with stored DiTi positions? Press No to start with fresh DiTis."),
                       dict(body="Keep the current positions?", title="VX_APPFR_011_003")):
            with self.subTest(dialog=dialog):
                state = snapshot(buttons=["Yes", "No"], **dialog)
                keep = guard.evaluate_click_policy(state, "Yes")
                self.assertEqual((keep["decision"], keep["autonomy_level"], keep["red_reasons"]),
                                 ("ALLOW", "L2_AUTO_ALLOW", []))
                reset = guard.evaluate_click_policy(state, "No")
                self.assertEqual((reset["decision"], reset["autonomy_level"]),
                                 ("RED_ACTION_BLOCKED", "L3_HUMAN_REQUIRED"))

    def test_stored_diti_exception_cannot_mask_another_red_action(self):
        body = "Start run with stored DiTi positions? Select No if you want to run with fresh DiTis."
        for warning in ("Reset all", "re-initialize", "Delete", "Overwrite", "firmware", "factory reset",
                        "VX_APPFR_010_006", "FCA_DEVAX_001_075", "Yes will use fresh DiTis."):
            state = snapshot(body + "\n" + warning, error_ids=["VX_APPFR_011_003"], buttons=["Yes"])
            with self.subTest(warning=warning):
                self.assertEqual(guard.evaluate_click_policy(state, "Yes")["decision"], "RED_ACTION_BLOCKED")
        for button in ("Reset all", "Reset", "_Reset"):
            state = snapshot(buttons=[button])
            decision = guard.evaluate_click_policy(state, button)
            self.assertEqual((decision["decision"], decision["autonomy_level"]),
                             ("RED_ACTION_BLOCKED", "L3_HUMAN_REQUIRED"))
        other = snapshot("Start with fresh DiTis?", buttons=["Yes"])
        self.assertEqual(guard.evaluate_click_policy(other, "Yes")["decision"], "RED_ACTION_BLOCKED")

    def test_stored_diti_id_cannot_override_unreadable_body(self):
        for body in ("", "ID: VX_APPFR_011_003", "Start run with stored DiTi positions...",
                     "[Unreadable]", "Start run with stored DiTi positions?\ufffd"):
            state = snapshot(body, error_ids=["VX_APPFR_011_003"], buttons=["Yes"])
            result = guard.evaluate_click_policy(state, "Yes", allow_red_action=True, reason="reviewed")
            self.assertEqual((result["code"], result["autonomy_level"]),
                             ("UNREADABLE_DIALOG_BODY", "L3_HUMAN_REQUIRED"))

    def test_no_dialog_or_no_substantive_body(self):
        frames = [dict(snapshot(), systemsw_running=False), dict(snapshot(), dialogs=[]),
                  dict(snapshot(), dialogs=snapshot()["dialogs"] * 2),
                  snapshot(body_complete=False), snapshot(buttons=["OK", "OK"]),
                  snapshot("Confirm\nOK\nCancel"), snapshot("ID: VX_APPFR_010_006"),
                  snapshot("This dialog closes automatically in {0} seconds."),
                  snapshot(None), snapshot(""), snapshot("Incomplete message...")]
        for frame in frames:
            with self.subTest(frame=frame):
                result = guard.evaluate_click_policy(frame, "OK", allow_red_action=True, reason="reviewed")
                self.assertEqual(result["decision"], "BLOCKED")

    def test_exact_button_and_optional_guards(self):
        result = guard.evaluate_click_policy(snapshot(), "OK", "Confirm", "method")
        self.assertEqual((result["decision"], result["autonomy_level"]), ("ALLOW", "L2_AUTO_ALLOW"))
        for args in [("Ok",), ("OK", "different"), ("OK", "Confirm", "other")]:
            self.assertEqual(guard.evaluate_click_policy(snapshot(), *args)["decision"], "BLOCKED")

    def test_risk_gate_checks_reason_and_flag(self):
        for phrase in ("VX_APPFR_010_006", "re-initialize", "Re‐initialize", "RESET ALL",
                       "fresh DiTis", "Delete", "Overwrite", "重新初始化"):
            state = snapshot("Do you want to " + phrase + " now?")
            for allow, reason in ((False, "reviewed"), (True, "  "), (False, "")):
                decision = guard.evaluate_click_policy(state, "OK", allow_red_action=allow, reason=reason)
                self.assertEqual(decision["decision"], "RED_ACTION_BLOCKED", phrase)
            self.assertEqual(guard.evaluate_click_policy(
                state, "OK", allow_red_action=True, reason="operator confirmed")["decision"], "ALLOW")

    def test_button_title_and_error_id_are_covered(self):
        for state, button in [(snapshot(title="Reset all"), "OK"), (snapshot(buttons=["Delete"]), "Delete"),
                              (snapshot(error_ids=["VX_APPFR_010_006"]), "OK")]:
            self.assertEqual(guard.evaluate_click_policy(state, button)["decision"], "RED_ACTION_BLOCKED")

    def test_failure_dominates_success_evidence(self):
        for after in [dict(snapshot(), systemsw_running=False), snapshot(title="Error"),
                      dict(snapshot(), systemsw_pids=[7]), snapshot("Unhandled Exception"),
                      dict(systemsw_running=True)]:
            verdict = guard.verify_milestone_claim(snapshot(), after, True, True)
            self.assertEqual(verdict["verdict"], "FAILED")
            self.assertEqual(verdict["autonomy_level"], "L3_HUMAN_REQUIRED")
            self.assertFalse(verdict["can_claim_verified"])

    def test_need_evidence(self):
        self.assertEqual(guard.verify_milestone_claim(snapshot(), snapshot())["verdict"], "MODIFIED_UNVERIFIED")
        self.assertTrue(guard.verify_milestone_claim(snapshot(), snapshot(), xml_verified=True)["can_claim_verified"])
        self.assertFalse(guard._measurement({"ok": True, "command": "recover-skip"}))

    def test_real_driver_evidence_shape(self):
        data = dict(ok=True, mode_expected="sim", instrument_mode_ui="Simulated",
                    run_clicked=True, run_finished=True, run_finished_with_warnings=False,
                    final_state="RunModeRunFinished", states=[dict(state=s) for s in
                    ("EditMode", "RunModeRunning", "RunModeRunFinished", "EditMode")],
                    audit_new_lines=["LoadWorklist", "Run finished successfully."])
        self.assertTrue(guard._simulation(data))
        for partial in [dict(mode_expected="real"), dict(run_finished_with_warnings=True),
                        dict(states=[]), dict(audit_new_lines=data["audit_new_lines"] + ["Fatal"])]:
            self.assertFalse(guard._simulation(dict(data, **partial)))

    def test_print_only_and_cli(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(guard.main(["--print-status-ps"]), 0)
        script = out.getvalue()
        for word in ("TextPattern", "ValuePattern", "GetText(-1)", "IsPassword", "SystemSW", "ConvertTo-Json"):
            self.assertIn(word, script)
        self.assertNotIn("InvokePattern", script)
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "snapshot.json"
            path.write_text(json.dumps(snapshot("Delete selected worklist?")), encoding="utf-8-sig")
            args = ["--snapshot", str(path), "--button", "OK"]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(guard.main(args), 1)
                self.assertEqual(guard.main(args + ["--allow-red-action", "--reason", "reviewed"]), 0)


def transfer(pos, amount=50, **extras):
    return {"source": "source", "source_pos": 1, "dest": "plate", "dest_pos": pos, "volume_ul": amount,
            "liquid": "water", "clean_empty": True, **extras}


class WorklistTests(unittest.TestCase):
    def test_align_columns_and_masks(self):
        transfers = [transfer(r + "2") for r in "HBCGDFEA"]
        result = gwl_fast.plan_gwl(transfers)
        self.assertEqual(result["estimated_tips"], 8)
        self.assertEqual(result["barriers"], 0)
        for i in range(8):
            a, d, w = map(parse_line, result["lines"][3*i:3*i+3])
            self.assertEqual((a.kind, d.kind, w.kind), ("A", "D", "W"))
            self.assertEqual((a.tip_mask, d.tip_mask), (str(1 << i), str(1 << i)))
            self.assertEqual(d.position, str(9 + i))
            self.assertEqual(a.dialect, "canonical11")

    def test_multi_dispense_capacity_and_balance(self):
        result = gwl_fast.plan_gwl([transfer(i, 40) for i in range(1, 9)],
                                   max_aspirate_ul=150, multi_dispense=True)
        self.assertEqual((result["estimated_tips"], result["barriers"]), (3, 0))
        self.assertEqual((result["min_step_ul"], result["max_step_ul"]), (40, 120))
        balance, disps = 0, 0
        for record in map(parse_line, result["lines"]):
            if record.kind == "A":
                self.assertEqual(balance, 0)
                balance = int(record.volume)
                mask = record.tip_mask
            elif record.kind == "D":
                balance -= int(record.volume)
                self.assertEqual(record.tip_mask, mask)
                disps += 1
            else:
                self.assertEqual((record.kind, balance), ("W", 0))
        self.assertEqual(disps, 8)

    def test_qualified_clean_water_only(self):
        for change in [dict(clean_empty=False), dict(liquid="other"), dict(source_pos=2),
                       dict(dest="plate2"), dict(liquid_class="other")]:
            result = gwl_fast.plan_gwl([transfer(1), transfer(2, **change)], multi_dispense=True)
            self.assertEqual(result["estimated_tips"], 2)
        rows = [transfer(1), transfer(2)]
        for row in rows:
            del row["clean_empty"]
        self.assertEqual(gwl_fast.plan_gwl(rows, multi_dispense=True)["estimated_tips"], 2)

    def test_barrier_only_for_dependencies(self):
        rows = [transfer("A2"), transfer("A1"), transfer("A3", source="plate", source_pos="A2"),
                transfer("B3", source="plate", source_pos="A1")]
        lines = gwl_fast.plan_gwl(rows)["lines"]
        self.assertEqual(lines.count("B;"), 1)
        self.assertEqual(lines.index("B;"), 6)
        self.assertEqual(parse_line(lines[7]).rack_label, "plate")
        rows = [transfer(1), transfer(1, clean_empty=False)]
        self.assertEqual(gwl_fast.plan_gwl(rows)["barriers"], 1)

    def test_small_dispenses_warn_even_with_large_aspiration(self):
        result = gwl_fast.plan_gwl([transfer("A1", 10), transfer("B1", 10)], multi_dispense=True)
        self.assertEqual(result["estimated_tips"], 1)
        self.assertEqual(result["max_step_ul"], 20)
        self.assertTrue(result["warnings"])
        self.assertFalse(gwl_fast.plan_gwl([transfer(1, 20)])["warnings"])
        self.assertFalse(gwl_fast.plan_gwl([transfer(1, 10)], tip_ul=50)["warnings"])

    def test_reject_dangerous_or_ambiguous_plans(self):
        plans = [[], [transfer(97)], [transfer(1, 0)], [transfer(1, float("inf"))], [transfer(1, -1)],
                 [transfer(1, 0.0001)], [transfer(1, 101)], [transfer(1), transfer("A1")],
                 [transfer("A0")], [transfer(1, source="bad;label")], [transfer(1, dest="bad\nlabel")],
                 [transfer(1, clean_empty="true")], [transfer(1, source="plate")]]
        for plan in plans:
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                gwl_fast.plan_gwl(plan, max_aspirate_ul=100, multi_dispense=True)

    def test_example_cli_does_not_overwrite(self):
        example = Path(gwl_fast.__file__).with_name("transfers.example.json")
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            path = Path(td) / "preview.gwl"
            args = [str(example), "--multi-dispense", "--output", str(path)]
            self.assertEqual(gwl_fast.main(args), 0)
            self.assertEqual(path.read_bytes().count(b"\r\n"), 10)
            self.assertEqual(gwl_fast.main(args), 1)


if __name__ == "__main__":
    unittest.main()
