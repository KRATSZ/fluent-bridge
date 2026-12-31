"""Fail-closed simulator checks. No connections or credentials are needed."""

import copy
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from metabiofab_d28.real_sync import fluent_oem_sim_client as sim


def snapshot():
    return {
        "active_preset": sim.CONFIG_1080, "workspaces_present": 2,
        "active_sha256": "a" * 64, "preset_sha256": "a" * 64,
        "processes": [{"pid": 41, "session_id": 1, "command_line": '"SystemSW.exe" -sim'}],
        "systemsw_running": True, "systemsw_pid": 41, "sim_process_verified": True,
        "window_found": True, "guard_status": "OK", "scheduled_task_cleaned": True, "dialog_titles": [],
        "status_bar": {"mode_ui": "Mode: EDIT", "instrument_mode_ui": f"Simulated ({sim.CONFIG_1080[:-7]})"},
        "infopad_found": True, "entries_truncated": False, "entries": [{"text": "Warning: inspect"}],
    }


def inspect(data):
    return sim.inspect_snapshot(data, mode="sim", preset=sim.CONFIG_1080)


class Simulator(unittest.TestCase):
    def test_switch_needs_explicit_780(self):
        cli = sim.build_arg_parser()
        for command in ("run-sim", "read-infopad"):
            args = [command, "--sim-config", sim.CONFIG_780]
            self.assertFalse(cli.parse_args(args).allow_shared_workspace_switch)
            self.assertTrue(cli.parse_args(args+["--allow-shared-workspace-switch"]).allow_shared_workspace_switch)
        for preset in (None, sim.CONFIG_1080, "other.config"):
            self.assertRaises(sim.SimulationOnlyGuardError, sim.validate_shared_switch, preset, True)
        self.assertRaises(sim.SimulationOnlyGuardError, sim.validate_shared_switch, sim.CONFIG_780, 1)
        with patch.dict(os.environ, {}, clear=True), patch.object(sim, "_addresses") as resolve:
            self.assertRaises(sim.SimulationOnlyGuardError, sim.main, ["--mode", "real", "run-sim"])
            self.assertRaises(sim.SimulationOnlyGuardError, sim.main, ["run-sim", "--mode", "real"])
            self.assertRaises(sim.SimulationOnlyGuardError, sim.main, ["run-sim", "--sim-config", sim.CONFIG_780])
            resolve.assert_not_called()

    def test_default_denial_and_unknown_workspace_inventory(self):
        client = sim.FluentOemSimClient()
        for present in (1, None, True, -1, 2, "1", 0):
            for allow in (False, True):
                meta = {"orig_b64": "YQ==", "orig_sha256": sim.sha256_bytes(b"a"),
                        "preset_sha256": sim.sha256_bytes(b"780"), "workspaces_present": present}
                with patch.object(client, "run_ps_json", return_value=meta):
                    if type(present) is int and (present == 0 or (present == 1 and allow)):
                        checked = client._config_backup(sim.CONFIG_780, allow_shared_workspace_switch=allow)
                        self.assertEqual(checked["backup"], b"a")
                    else:
                        self.assertRaises(sim.SimulationOnlyGuardError, client._config_backup,
                                          sim.CONFIG_780, allow_shared_workspace_switch=allow)

    def test_shared_copy_and_recovery_order(self):
        client = sim.FluentOemSimClient()
        state = dict(allow_shared_workspace_switch=True, requested_preset=sim.CONFIG_780, original_pid=1,
                     orig_system_config_sha256="a"*64, target_preset_sha256="b"*64)
        keys = ("BASE_WORKSPACE", "WORKSPACE", "METHOD", "SCRIPT", "VOLATILE", "CONFIG")
        env = {f"FLUENT_SIM_{key}_ID": f"00000000-0000-4000-8000-{i:012d}" for i, key in enumerate(keys)}
        owner = "OEMFluentConfig_" + "0"*32
        with patch.dict(os.environ, {}, clear=True):
            self.assertRaises(sim.SimulationOnlyGuardError, client._switch_owner_ps, owner, state, 360, 900)
        with patch.dict(os.environ, dict(env, FLUENT_SIM_MACHINE="SIM-EXAMPLE"), clear=True):
            script = client._switch_owner_ps(owner, state, 360, 900)
        body = script.split("$result = [ordered]@{restored_sha256=")[1]
        ordered = ("Stop-FluentSim $initialPid", "Save-OemSnapshot", "Mount-SimCopies", "Open-DemoSelector",
                   "Invoke-DemoSwitch", "Publish-Result $ready", "$result.phase = 'reverse'", "Restore-OemCatalogs",
                   "$result.restarted_pid = Start-FluentSim", "$result.postflight = Test-OemCatalogs")
        sequence = [body.index(word) for word in ordered]
        self.assertEqual(sequence, sorted(sequence))
        for value in (*env.values(), "SIM-EXAMPLE", "ArgumentList '-sim'", "Simulated", "working_files_exact"):
            self.assertIn(value, script)
        self.assertNotIn("Stop-Process", script)
        self.assertNotIn("Stop-Service", script)

    def test_proof_requires_matching_restored_catalogs(self):
        owner = "OEMFluentConfig_" + "0"*32
        restored = {key: dict(files=n, sha256=c*64)
                    for key, n, c in (("database", 10, "d"), ("methods", 3, "a"), ("workspaces", 2, "b"))}
        snapshot = dict(restored, verified=True, retained=True, path=sim.REMOTE_BACKUPS_ROOT + chr(92) + owner,
                        system_config_sha256="e"*64, worklist_sha256="a"*64, database_backup_sha256="d"*64)
        sim.verify_snapshot(snapshot, owner, "e"*64, restored)
        for key in restored:
            bad = dict(restored, **{key: {"files": 4, "sha256": "f"*64}})
            self.assertRaises(sim.SimulationOnlyGuardError, sim.verify_snapshot, snapshot, owner, "e"*64, bad)

    def test_only_simulation(self):
        self.assertEqual(sim.assert_simulation_only_mode(" SIM "), "sim")
        for mode in ("", None, "real", "simulation", "sim -real", "auto"):
            with self.subTest(mode=mode), self.assertRaises(sim.SimulationOnlyGuardError):
                sim.assert_simulation_only_mode(mode)

    def test_disabled_by_default(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(sim.SimulationOnlyGuardError):
            sim.RemoteConfig().validated()

    def test_allowlist_and_explicit_block_precedence(self):
        env = {"FLUENT_SIM_HOST": "192.0.2.10", "FLUENT_BLOCKED_REAL_HOSTS": "198.51.100.10"}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(sim.assert_not_real_lab_host(env["FLUENT_SIM_HOST"]), "192.0.2.10")
            for host in ("", "198.51.100.10", "192.0.2.11", "unlisted.example"):
                with self.assertRaises(sim.SimulationOnlyGuardError):
                    sim.assert_not_real_lab_host(host)
            for host, blocked in (("sim.example", "device.example, SIM.EXAMPLE."),
                                  ("192.0.2.10", "::ffff:192.0.2.10")):
                os.environ.update(FLUENT_SIM_HOST=host, FLUENT_BLOCKED_REAL_HOSTS=blocked)
                with self.assertRaises(sim.SimulationOnlyGuardError):
                    sim.assert_not_real_lab_host(host)

    def test_blocked_alias_before_connection(self):
        with patch.dict(os.environ, {"FLUENT_SIM_HOST": "sim.example", "FLUENT_SIM_USER": "example",
                                    "FLUENT_SIM_KEY": __file__, "FLUENT_BLOCKED_REAL_HOSTS": "blocked.example"}), \
                patch.object(sim, "_addresses", return_value={"192.0.2.10"}), \
                patch.object(sim.socket, "create_connection") as connect:
            with self.assertRaises(sim.SimulationOnlyGuardError):
                sim.FluentOemSimClient().probe(mode="sim", preset=sim.CONFIG_780)
            connect.assert_not_called()

    def test_optional_transport_reads_one_export(self):
        ssh = MagicMock()
        client = ssh.SSHClient.return_value.__enter__.return_value
        sftp = client.open_sftp.return_value.__enter__.return_value
        sftp.open.return_value.__enter__.return_value.read.return_value = json.dumps(snapshot()).encode()
        with patch.dict(sys.modules, {"paramiko": ssh}), patch.dict(os.environ, {
                "FLUENT_SIM_HOST": "sim.example", "FLUENT_SIM_USER": "example",
                "FLUENT_SIM_KEY": __file__, "FLUENT_BLOCKED_REAL_HOSTS": ""}), \
                patch.object(sim, "_addresses", return_value={"192.0.2.10"}), \
                patch.object(sim.socket, "create_connection"):
            result = sim.FluentOemSimClient().probe(mode="sim", preset=sim.CONFIG_1080)
        self.assertEqual(result["scope"], "snapshot_only")
        self.assertFalse(result["hardware_execution"])
        client.set_missing_host_key_policy.assert_called_once_with(ssh.RejectPolicy.return_value)
        self.assertFalse(client.connect.call_args.kwargs["allow_agent"])
        self.assertFalse(client.connect.call_args.kwargs["look_for_keys"])
        client.exec_command.assert_not_called()
        sftp.open.assert_called_once_with("fluent-sim-snapshot.json", "rb")

    def test_no_host_or_file_access_for_real_mode(self):
        with patch.object(sim.RemoteConfig, "validated") as validate, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                sim.main(["--mode", "real", "--sim-config", sim.CONFIG_780, "--remote"])
            validate.assert_not_called()

    def test_invalid_preset_names(self):
        for name in ("system.config", "../a.config", "test", "x.config/extra", r"sub\a.config", ".config"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                sim.validate_sim_config_name(name)

    def test_ui_requires_simulated_and_exact_model(self):
        for value in (None, "", "Real", "Not Simulated", "Unsimulated", "Simulated / Real",
                      "Simulated", "Simulated (other)", "Simulated (780_liqFCA_MCA_RGA_fake)"):
            with self.subTest(value=value), self.assertRaises(sim.SimulationOnlyGuardError):
                sim.assert_ui_simulated_mode(value, sim.CONFIG_780)
        self.assertTrue(sim.assert_ui_simulated_mode("Instrument Mode: Simulated"))

    def test_single_process_with_exact_switch(self):
        for cmd in ("SystemSW.exe", "SystemSW.exe -simulated", "SystemSW.exe -sim -real",
                    "other.exe -sim", "SystemSW.exe -real", "SystemSW.exe /sim"):
            data = snapshot()
            data["processes"][0]["command_line"] = cmd
            with self.subTest(cmd=cmd), self.assertRaises(sim.SimulationOnlyGuardError):
                inspect(data)

    def test_missing_or_conflicting_evidence_blocks(self):
        good = snapshot()
        for key, bad in (("systemsw_pid", 42), ("pid", None), ("systemsw_running", False),
                         ("sim_process_verified", False), ("window_found", False), ("guard_status", "Error"),
                         ("dialog_titles", ["Error"]), ("open_dialogs", [{"window_name": "Error"}]),
                         ("entries_truncated", True), ("infopad_found", False), ("entries", ["Error: conflict"]),
                         ("scheduled_task_cleaned", False), ("active_sha256", "b" * 64),
                         ("processes", good["processes"] * 2), ("status_bar", {})):
            data = copy.deepcopy(good)
            if key == "pid":
                data["processes"][0].pop(key)
            else:
                data[key] = bad
            with self.subTest(field=key), self.assertRaises(sim.SimulationOnlyGuardError):
                inspect(data)

    def test_info_cannot_hide_a_conflict(self):
        for entry in (None, [False], {}, {"text": "冲突", "severity": "Info"},
                      [{"text": "Note"}, {"text": "Note", "severity": "Critical"}],
                      {"text": "Undefined variable", "severity_hint": "Info"}):
            data = snapshot()
            data["entries"] = entry
            with self.subTest(entry=entry), self.assertRaises(sim.SimulationOnlyGuardError):
                inspect(data)
        data = snapshot()
        del data["sim_process_verified"]
        self.assertRaises(sim.SimulationOnlyGuardError, inspect, data)

    def test_shared_or_unknown_workspace_blocks_before_process_check(self):
        for count in (None, False, -1, 1, "0"):
            with self.subTest(count=count), self.assertRaisesRegex(sim.SimulationOnlyGuardError, "workspace"):
                sim.inspect_snapshot({"active_preset": sim.CONFIG_1080, "workspaces_present": count},
                                     mode="sim", preset=sim.CONFIG_780)
        with self.assertRaisesRegex(sim.SimulationOnlyGuardError, "empty"):
            sim.assert_workspace_safe(sim.CONFIG_1080, sim.CONFIG_780, 0)

    def test_offline_cli_returns_counts_only(self):
        with TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out:
            path = Path(tmp) / "snapshot.json"
            path.write_text(json.dumps(snapshot()))
            self.assertEqual(sim.main(["--snapshot", str(path), "--sim-config", sim.CONFIG_1080]), 0)
            data = json.loads(out.getvalue())
            self.assertEqual(data["counts"], {"error": 0, "warning": 1, "info": 0})
            self.assertNotIn("entries", data)

    def test_native_infopad_deduplicates_but_keeps_dialog_errors(self):
        raw = snapshot()
        raw.update(tabs={"name": "Search"}, entries=["Search", "Warning: test", "Warning:  test"],
                   open_dialogs={"window_name": "Error", "texts": "Review"}, vx_messages="VX_TEST")
        panel = sim.parse_infopad_snapshot(raw)
        self.assertEqual(panel["native_entry_count"], 1)
        self.assertEqual(panel["counts_by_severity"], {"error": 1, "warning": 1, "info": 1})

    def test_audit_must_describe_one_matching_run(self):
        start = "t;;Run;Demo;;;Running;"
        end = "t;;Run;Demo;;;Run finished successfully.;"
        warn = end.replace("successfully", "with warning(s)")
        self.assertTrue(sim.verify_audit_trail_run_success([start, warn], "Demo")["has_warnings"])
        self.assertTrue(sim.verify_audit_trail_run_success([start, end], "Demo")["has_run_finished_clean_or_warnings"])
        for rows in ([start], [end, start], [start, start, end], [start, end, end],
                     [start, end.replace("Demo", "Other")], [start, end, "t;;Error;Demo;;;Run aborted;"]):
            with self.subTest(rows=rows):
                self.assertFalse(sim.verify_audit_trail_run_success(rows)["has_run_finished_clean_or_warnings"])

    def test_trace_positions_and_full_warning_counts(self):
        text = ('<Log MsgID="2" Channel="Tecan/Fluent Control/Scripting/FCA" Severity="Info" '
                'Message="ModifiedPositionFirstTip: X 12, Y 15, Z 30 mm"><ThreadId>4</ThreadId></Log>'
                '<Log Severity="Warning" Message="Sample notice"/><Log Severity="Warning" Message="Sample notice"/>')
        entries = sim.parse_ulf_log_entries(text)
        self.assertEqual(sim.extract_key_trace_steps(entries)[0]["thread_id"], "4")
        result = sim.extract_pipetting_and_warning_summary(entries)
        self.assertEqual(result["pipetting_steps"][0]["xyz_mm"], [12, 15, 30])
        self.assertEqual(result["total_ulf_warning_count"], 2)
        self.assertEqual(result["unique_warnings"][0]["count"], 2)

    def test_model_and_warning_policy(self):
        self.assertEqual(sim.infer_instrument_model("Size150")[0], 780)
        self.assertEqual(sim.infer_instrument_model(None, 1900)[0], 1080)
        self.assertEqual(sim.run_status([], warnings=True, strict=False), "PASSED_WITH_WARNINGS")
        self.assertEqual(sim.run_status([], warnings=True, strict=True), "FAILED")
        self.assertEqual(sim.run_status(["error"], warnings=False, strict=False), "FAILED")
