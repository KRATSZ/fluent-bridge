# -*- coding: utf-8 -*-
"""FluentControl 桥接的快速离线自检。

不启动 FluentControl、不运行方法。检查示例 profile、载体方法发现、工作区校验、
纯自然语言中文别名、dry-run CLI、sim 凭证与 --from-sim 复用、--run-method、设备控制、
--transfers、统一 feedback、受控弹窗脚本存在性等。
    python tools/test_fluent_bridge.py

首次使用先在 tools/fluent_bridge/profiles.local.json 配好 deck/method（可复制
profiles.example.json）并把一个可用配方放进 profile 的 smoke_tests。
没有配置时本脚本跳过依赖本机数据的检查（仍然退出 0），方便在无机器的环境运行。
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import camera_snap  # noqa: E402
from fluent_bridge import cli, guard, resident  # noqa: E402


FEEDBACK_KEYS = {'action', 'mode', 'ok', 'stage', 'elapsed_ms', 'summary', 'warnings', 'next_hint'}


def _mode_label(mode: str) -> str:
    return ('Instrument Mode: Real (TECAN,FLUENT,4321)' if mode == 'real'
            else 'Instrument Mode: Simulated (TECAN,FLUENT,4321)')


def _fake_instances(extra_trough: bool = False):
    def inst(name, fg, size):
        return {'name': name, 'uid': name, 'size': list(size), 'pos': [0, 0, 0],
                'labware': None, 'functional_group': fg, 'mesh_name': name}
    deck = [
        inst('15ml x 12 Channel SBS Trough[001]', 'Labware.Trough', (45, 350, 70)),
        inst('96 Well Flat[001]', 'Labware.Microplate', (127.76, 85.48, 14)),
        inst('96 Deep Well 2ml[001]', 'Labware.Microplate', (127.76, 85.48, 41)),
        inst('MCA Thru Deck Waste Chute_1', 'Labware.Wash and Waste', (134, 95, 197)),
        inst('4 Landscape 61mm Nest Thru Deck Waste[001]', 'Carrier.Deck Segment', (150, 583.5, 4)),
    ]
    if extra_trough:
        deck.append(inst('15ml x 12 Channel SBS Trough[002]', 'Labware.Trough', (45, 350, 70)))
    return deck


class CliFixture:
    """Isolated fake carrier/deck/profile/worker for offline CLI contract tests."""

    def __init__(self, td: Path):
        self.td = td
        self.deck = td / 'deck.json'
        self.deck.write_text(json.dumps({'meta': {'workspace_name': 'Bench'}}), encoding='utf-8')
        self.target = td / 'target.gwl'
        self.target.write_bytes(b'previous')
        self.method_file = td / 'method.xmth'
        self.method_file.write_text('<Method/>', encoding='utf-8')
        self.script_file = td / 'script.xscr'
        self.script_file.write_text('<Script/>', encoding='utf-8')
        self.carrier = cli.Carrier(
            method='Demo', method_file=str(self.method_file), script_guid='s',
            script_name='Sample', script_file=str(self.script_file), workspace_name='Bench',
            worklist_path=str(self.target), use_legacy=True, has_load=True, has_execute=True)
        self.profile = {
            'description': 'offline fixture', 'deck': str(self.deck), 'method': 'Demo',
            'expected_script': 'Sample', 'expected_script_guid': 's', 'mode': 'sim',
            'verified_zero_based_stored_tips': False,
            'default_liquid_class': 'Water Free Single_50ul_NoLLD',
            'aliases': {'蓝墨水': '15ml x 12 Channel SBS Trough[001]'},
        }
        self.calls = []
        CliFixture.liquid_class_calls = []

    def submit(self, mode: str, ok: bool = True):
        def submit_action(action, *, timeout=30, job=None, extra=None):
            self.calls.append({'action': action, 'timeout': timeout, 'job': job, 'extra': extra})
            if action != 'run_gwl':
                return {'ok': ok, 'stage': 'done' if ok else 'run',
                        'error': None if ok else 'run-method failed',
                        'method': (extra or {}).get('method'),
                        'mode_expected': mode, 'instrument_mode_ui': _mode_label(mode),
                        'audit_verified': ok, 'driver': 'api-v2',
                        'pid': 4321, 'final_state': 'RunModeRunFinished',
                        'states': [{'state': 'EditMode'}, {'state': 'RunModeRunFinished'},
                                   {'state': 'EditMode'}],
                        'dialogs': [], 'audit_new_lines': ['LoadWorklist'],
                        'audit_file': str(self.td / 'audit.csv'), 'timings_ms': {'total': 1.0}}
            preview = self.td / 'out' / str(job) / 'nlrun_normalized.gwl'
            data = {
                'ok': ok, 'stage': 'done' if ok else 'run',
                'error': None if ok else 'FluentControl run failed',
                'audit_verified': ok, 'job': job, 'mode_expected': mode,
                'instrument_mode_ui': _mode_label(mode), 'driver': 'api-v2',
                'pid': 4321, 'run_clicked': False, 'run_requests': 1, 'run_finished': ok,
                'run_finished_with_warnings': False, 'final_state': 'RunModeRunFinished',
                'states': [{'state': 'EditMode'}, {'state': 'RunModeRunFinished'},
                           {'state': 'EditMode'}],
                'dialogs': [], 'audit_new_lines': ['LoadWorklist'],
                'audit_file': str(self.td / 'audit.csv'), 'timings_ms': {'total': 1.0},
            }
            if preview.is_file():
                data['inputs'] = {'gwl': hashlib.sha256(preview.read_bytes()).hexdigest()}
            return data
        return submit_action

    @staticmethod
    def fake_generate(text, deck_path, run_dir, liquid_class=None):
        CliFixture.liquid_class_calls.append(liquid_class)
        gwl = Path(run_dir) / 'nlrun.gwl'
        gwl.write_text('A;Trough;;;1;;10;%s;;;1;\nW;\n' % (liquid_class or ''), encoding='utf-8')
        summary = {
            'source': 'Trough', 'dest': 'Plate', 'volume_ul': 10.0, 'wells': 'A1',
            'channels': 1, 'change_tips': None,
            'operations': [{'op': 'transfer', 'from': 'Trough', 'to': 'Plate', 'wells': 'A1',
                            'volume_ul': 10.0, 'channels': 1}],
            'liquid_class': liquid_class,
        }
        return gwl, Path(run_dir) / 'ir_nlrun.json', summary

    @staticmethod
    def fake_normalize(gwl_path, deck_path):
        return ['A;Trough;;RackType;1;;10;;;1;', 'W;'], ['RackType normalized']


def main() -> int:
    failures = []
    skipped = []

    def finish():
        print('-' * 72)
        print('offline bridge: %d failed, %d skipped' % (len(failures), len(skipped)))
        return 1 if failures else 0

    def check(name, ok, detail=''):
        print('%-4s %-42s %s' % ('PASS' if ok else 'FAIL', name, detail))
        if not ok:
            failures.append(name)

    def skip(name, why):
        print('%-4s %-42s %s' % ('SKIP', name, why))
        skipped.append(name)

    def run_cli(args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(args)
        try:
            data = json.loads(out.getvalue())
        except Exception:
            data = None
        return rc, data, out.getvalue(), err.getvalue()

    def check_feedback(label, data):
        fb = (data or {}).get('feedback')
        ok = isinstance(fb, dict) and FEEDBACK_KEYS <= set(fb) and isinstance(fb.get('warnings'), list)
        check(label + ' feedback shape', ok, str(sorted(fb)) if isinstance(fb, dict) else str(fb))

    check('bridge entry files exist',
          all((cli.PKG_DIR / f).is_file() for f in ('api_worker.ps1', 'ApiSession.cs', 'resident.py')),
          'API V2 worker and resident host')
    ensure = (cli.PKG_DIR / 'ensure_sim.ps1').read_text(encoding='utf-8-sig')
    check('ensure_sim unblocked and starts -sim',
          'Legacy UI driver disabled' not in ensure and '-sim' in ensure and 'Simulated' in ensure,
          'one-click simulator start waits for Simulated mode')
    click_script = cli.PKG_DIR / 'click_dialog.ps1'
    click_src = click_script.read_text(encoding='utf-8-sig') if click_script.is_file() else ''
    check('click_dialog.ps1 strict contract',
          click_script.is_file() and 'ExpectedPid' in click_src and 'ButtonName' in click_src
          and 'InvokePattern' in click_src and 'DialogTitle' in click_src, str(click_script))
    check('legacy UI driver zombies removed',
          not (cli.PKG_DIR / 'drive.ps1').exists() and not (cli.PKG_DIR / 'prepare_call.ps1').exists())
    if cli.EXAMPLE_PROFILES_PATH.is_file():
        try:
            ex = json.loads(cli._read_text(cli.EXAMPLE_PROFILES_PATH))
            ok = isinstance(ex.get('profiles'), dict) and bool(ex['profiles'])
            check('profiles.example.json parses', ok)
        except Exception as ex:
            check('profiles.example.json parses', False, str(ex))
    else:
        check('profiles.example.json exists', False, str(cli.EXAMPLE_PROFILES_PATH))

    # ---------------- 纯自然语言中文别名（无需 profile 文件） ----------------
    if str(cli.MCP_DIR) not in sys.path:
        sys.path.insert(0, str(cli.MCP_DIR))
    from core import nl  # noqa: E402

    deck = _fake_instances()
    rep = nl.parse('从墨水槽取 100 µL 到 96孔板的 A1，1 通道', deck)
    check('NL alias trough -> 96-well flat',
          bool(rep['operations']) and rep['source'] == '15ml x 12 Channel SBS Trough[001]'
          and rep['dest'] == '96 Well Flat[001]' and rep['volume_ul'] == 100.0,
          '%s -> %s' % (rep.get('source'), rep.get('dest')))
    rep = nl.parse('从深孔板取 50 µL 到废液槽的 A1，1 通道', deck)
    check('NL alias deep well -> waste',
          bool(rep['operations']) and rep['source'] == '96 Deep Well 2ml[001]'
          and rep['dest'] == 'MCA Thru Deck Waste Chute_1',
          '%s -> %s' % (rep.get('source'), rep.get('dest')))
    rep = nl.parse('从 槽板 取 50 微升 到 平底板 的 A1，1 通道', deck)
    check('NL alias 槽板/平底板',
          rep.get('source') == '15ml x 12 Channel SBS Trough[001]'
          and rep.get('dest') == '96 Well Flat[001]')
    rep = nl.parse('从蓝墨水取 20 µL 到目标板的 A1，1 通道', deck,
                   aliases={'蓝墨水': '15ml x 12 Channel SBS Trough[001]',
                            '目标板': '96 Well Flat[001]'})
    check('NL profile custom aliases',
          rep.get('source') == '15ml x 12 Channel SBS Trough[001]'
          and rep.get('dest') == '96 Well Flat[001]', str(rep.get('unparsed')))
    rep = nl.parse('从 15ml x 12 Channel SBS Trough[001] 取 20 µL 到 96 Well Flat[001] 的 A1，1 通道', deck)
    check('NL exact instance name backward compatible',
          rep.get('source') == '15ml x 12 Channel SBS Trough[001]'
          and rep.get('dest') == '96 Well Flat[001]')
    ambiguous = _fake_instances(extra_trough=True)
    rep = nl.parse('从墨水槽取 100 µL 到 96孔板的 A1，1 通道', ambiguous)
    check('NL alias ambiguity refuses to guess',
          not rep['operations'] and rep.get('fatal') is True
          and '15ml x 12 Channel SBS Trough[001]' in ' '.join(rep['unparsed'])
          and '15ml x 12 Channel SBS Trough[002]' in ' '.join(rep['unparsed']),
          '; '.join(rep['unparsed'])[:80])
    try:
        nl.match_name('墨水槽', ambiguous)
        raised = False
    except nl.AliasError as exc:
        raised = bool(exc.candidates) and 'Trough[002]' in str(exc)
    check('NL match_name ambiguous raises AliasError', raised)

    # ---------------- CLI 契约（mock 宿主/DB/台面） ----------------
    with tempfile.TemporaryDirectory(prefix='fluent_bridge_cli_') as tmp:
        td = Path(tmp)
        fx = CliFixture(td)
        profile = fx.profile

        def patched(submit_side_effect, profile_obj=None, **overrides):
            stack = contextlib.ExitStack()
            selected = profile if profile_obj is None else profile_obj
            stack.enter_context(patch.object(cli, 'load_profiles', return_value=({'demo': selected}, 'demo')))
            stack.enter_context(patch.object(cli, 'discover_carrier', return_value=fx.carrier))
            stack.enter_context(patch.object(cli, 'generate_worklist', side_effect=CliFixture.fake_generate))
            stack.enter_context(patch.object(cli, 'normalize_rack_types', side_effect=CliFixture.fake_normalize))
            stack.enter_context(patch.object(resident, 'submit_action', side_effect=submit_side_effect,
                                             create=True))
            for key, value in overrides.items():
                stack.enter_context(patch.object(cli, key, value))
            return stack

        from core import expand as core_expand, ir as core_ir, nl as core_nl, validate as core_validate
        from types import SimpleNamespace

        def protocol_patches():
            proto = core_ir.Protocol(name='fixture', labware=[
                core_ir.Labware(label='Trough', ltype='96 Well Flat', slot=1)])
            proto.steps += [
                core_ir.Step(op='aspirate', labware='Trough', wells='A1', volume_ul=10.0, channels=1),
                core_ir.Step(op='dispense', labware='Trough', wells='A1', volume_ul=10.0, channels=1),
            ]
            report = {
                'source': 'Trough', 'dest': 'Trough', 'volume_ul': 10.0, 'wells': 'A1',
                'channels': 1, 'change_tips': None,
                'operations': [{'op': 'transfer', 'from': 'Trough', 'to': 'Trough', 'wells': 'A1',
                                'volume_ul': 10.0, 'channels': 1}],
            }
            return [
                patch.object(core_nl, 'deck_names', return_value=[]),
                patch.object(core_nl, 'parse', return_value=report),
                patch.object(core_nl, 'build_protocol', return_value=(proto, {})),
                patch.object(core_expand, 'expand', side_effect=lambda p, s: p),
                patch.object(core_validate, 'validate', return_value=SimpleNamespace(issues=[])),
            ]

        def passthrough_normalize(gwl_path, deck_path):
            return Path(gwl_path).read_text(encoding='utf-8').splitlines(), []

        def run_real_generate(profile_obj, extra_args, out_name):
            stack = contextlib.ExitStack()
            for item in protocol_patches():
                stack.enter_context(item)
            stack.enter_context(patch.object(cli, 'load_profiles',
                                             return_value=({'demo': profile_obj}, 'demo')))
            stack.enter_context(patch.object(cli, 'discover_carrier', return_value=fx.carrier))
            stack.enter_context(patch.object(cli, 'normalize_rack_types', side_effect=passthrough_normalize))
            with stack:
                return run_cli(['从墨水槽取 10 µL 到 96孔板的 A1，1 通道', '--profile', 'demo',
                                '--dry-run', '--json', '--out-dir', str(td / out_name), *extra_args])

        # 1) --mode sim -> sim_verified.json + feedback + submit_action 契约
        out_dir = td / 'out'
        fx.td = td
        with patched(fx.submit('sim')):
            rc, data, out, err = run_cli(
                ['从墨水槽取 10 µL 到 96孔板的 A1，1 通道', '--profile', 'demo',
                 '--mode', 'sim', '--json', '--out-dir', str(out_dir)])
        check('CLI sim rc=0', rc == 0 and data and data.get('ok') is True, 'rc=%s err=%s' % (rc, (err or '')[-120:]))
        check_feedback('CLI sim', data)
        run_dir = Path(data.get('run_dir', '')) if data else Path('')
        manifest_path = run_dir / 'sim_verified.json'
        manifest = {}
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        preview = run_dir / 'nlrun_normalized.gwl'
        sha = hashlib.sha256(preview.read_bytes()).hexdigest() if preview.is_file() else ''
        check('CLI sim writes sim_verified.json',
              manifest.get('ok') is True and manifest.get('job') == run_dir.name
              and manifest.get('text', '').startswith('从墨水槽')
              and manifest.get('profile') == 'demo' and manifest.get('method') == 'Demo'
              and manifest.get('gwl_sha256') == sha
              and manifest.get('worklist_preview') == str(preview)
              and bool(manifest.get('verified_at')),
              str(manifest_path))
        check('CLI sim feedback next_hint from-sim',
              '--from-sim' in str((data or {}).get('feedback', {}).get('next_hint'))
              and '--mode real' in str((data or {}).get('feedback', {}).get('next_hint')))
        check('CLI sim submit_action run_gwl contract',
              len(fx.calls) == 1 and fx.calls[0]['action'] == 'run_gwl'
              and fx.calls[0]['job'] == run_dir.name and fx.calls[0]['timeout'] == 300,
              str(fx.calls[:1]))
        request = json.loads((run_dir / 'request.json').read_text(encoding='utf-8'))
        check('CLI request carries profile aliases',
              request.get('aliases', {}).get('蓝墨水') == '15ml x 12 Channel SBS Trough[001]')

        # 2) --from-sim --mode real 复用同一份已仿真 GWL（不重新解析）
        fx.calls.clear()
        out_real = td / 'out_real'
        gen_mock = MagicMock(side_effect=AssertionError('must not regenerate'))
        norm_mock = MagicMock(side_effect=AssertionError('must not normalize'))
        with patched(fx.submit('real'), generate_worklist=gen_mock, normalize_rack_types=norm_mock):
            rc, data2, out2, err2 = run_cli(
                ['--from-sim', str(run_dir), '--mode', 'real', '--json', '--out-dir', str(out_real)])
        check('CLI from-sim real rc=0', rc == 0 and data2 and data2.get('ok') is True,
              'rc=%s err=%s' % (rc, ((data2 or {}).get('error') or '')[:100] + (err2 or '')[-80:]))
        check_feedback('CLI from-sim', data2)
        real_dir = Path(data2.get('run_dir', '')) if data2 else Path('')
        same_gwl = (real_dir / 'nlrun_normalized.gwl').is_file() and \
            (real_dir / 'nlrun_normalized.gwl').read_bytes() == preview.read_bytes()
        real_req = {}
        if (real_dir / 'request.json').is_file():
            real_req = json.loads((real_dir / 'request.json').read_text(encoding='utf-8'))
        check('CLI from-sim reuses exact GWL + real mode',
              same_gwl and real_dir != run_dir and data2.get('mode') == 'real'
              and real_req.get('mode') == 'real' and real_req.get('text') == manifest.get('text')
              and real_req.get('method') == 'Demo'
              and data2.get('from_sim') == str(run_dir)
              and not gen_mock.called and not norm_mock.called, str(real_dir))
        check('CLI from-sim submit real run_gwl',
              len(fx.calls) == 1 and fx.calls[0]['action'] == 'run_gwl'
              and fx.calls[0]['job'] == real_dir.name)
        real_manifest = real_dir / 'sim_verified.json'
        check('CLI real run does not write sim_verified.json', not real_manifest.exists())

        # 默认模式：--from-sim 不带 --mode 时默认 real
        fx.calls.clear()
        with patched(fx.submit('real')):
            rc, data2b, _, _ = run_cli(
                ['--from-sim', str(run_dir), '--json', '--out-dir', str(td / 'out_real2')])
        check('CLI from-sim defaults to real',
              rc == 0 and data2b and data2b.get('mode') == 'real'
              and ((data2b or {}).get('request') is not None), 'rc=%s' % rc)

        # 3) sim_verified 哈希不一致 / ok=false 必须拒绝，不提交
        fx.calls.clear()
        tampered = td / 'tampered_sim'
        shutil.copytree(run_dir, tampered)
        with open(tampered / 'nlrun_normalized.gwl', 'ab') as fh:
            fh.write(b'\n#tampered\n')
        with patched(fx.submit('real')):
            rc, bad, _, _ = run_cli(
                ['--from-sim', str(tampered), '--mode', 'real', '--json', '--out-dir', str(td / 'out_bad')])
        check('CLI from-sim rejects gwl hash mismatch',
              rc != 0 and bad and bad.get('stage') == 'from-sim'
              and 'gwl_sha256' in str(bad.get('error')) and not fx.calls,
              str((bad or {}).get('error'))[:80])
        bad_manifest_dir = td / 'bad_manifest'
        shutil.copytree(run_dir, bad_manifest_dir)
        bad_manifest = json.loads((bad_manifest_dir / 'sim_verified.json').read_text(encoding='utf-8'))
        bad_manifest['ok'] = False
        (bad_manifest_dir / 'sim_verified.json').write_text(
            json.dumps(bad_manifest, ensure_ascii=False), encoding='utf-8')
        with patched(fx.submit('real')):
            rc, bad, _, _ = run_cli(
                ['--from-sim', str(bad_manifest_dir), '--mode', 'real', '--json', '--out-dir', str(td / 'out_bad2')])
        check('CLI from-sim rejects ok=false manifest',
              rc != 0 and bad and bad.get('stage') == 'from-sim' and not fx.calls)

        # 4) --run-method（sim 与 real）
        for mode in ('sim', 'real'):
            fx.calls.clear()
            with patched(fx.submit(mode)):
                rc, data, _, _ = run_cli([
                    '--run-method', 'Demo_Return_Plate', '--mode', mode,
                    '--json', '--out-dir', str(td / ('out_method_' + mode))])
            check('CLI --run-method %s' % mode,
                  rc == 0 and data and data.get('ok') is True and data.get('method') == 'Demo_Return_Plate'
                  and data.get('mode') == mode and len(fx.calls) == 1
                  and fx.calls[0]['action'] == 'run_method'
                  and fx.calls[0]['extra']['method'] == 'Demo_Return_Plate'
                  and fx.calls[0]['extra']['mode'] == mode,
                  'rc=%s calls=%s' % (rc, fx.calls[:1]))
            check_feedback('CLI --run-method ' + mode, data)

        # 5) 设备操控：--status/--list-methods/--pause/--resume/--stop/--clear-pending
        control_replies = {
            'status': {'ok': True, 'state': 'EditMode', 'mode': 'Instrument Mode: Simulated (TECAN,FLUENT,1)', 'pid': 42},
            'list_methods': {'ok': True, 'methods': ['Demo', 'Demo_Return_Plate']},
            'pause': {'ok': True, 'state': 'Paused'},
            'resume': {'ok': True, 'state': 'Running'},
            'stop': {'ok': True, 'state': 'EditMode'},
            'clear_pending': {'ok': True, 'cleared': True},
        }
        for action, reply in control_replies.items():
            fx.calls.clear()
            flag = '--' + action.replace('_', '-')
            with patch.object(resident, 'submit_action', return_value=reply, create=True) as mocked:
                rc, data, _, _ = run_cli([flag, '--json'])
            called_ok = mocked.call_count == 1 and mocked.call_args.args[0] == action
            check('CLI %s action' % flag,
                  rc == 0 and data and data.get('ok') is True and data.get('action_result') == reply
                  and data.get('action') == action and called_ok,
                  'rc=%s calls=%s' % (rc, mocked.call_count))
            check_feedback('CLI ' + action, data)
        with patch.object(resident, 'submit_action',
                          return_value={'ok': False, 'error': 'not idle', 'stage': 'state'}, create=True):
            rc, data, _, _ = run_cli(['--status', '--json'])
        check('CLI --status failure rc=1 no retry',
              rc == 1 and data and data.get('ok') is False
              and data.get('feedback', {}).get('ok') is False)
        with patch.object(resident, 'submit_action', return_value=control_replies['status'], create=True):
            rc, data, out, _ = run_cli(['--status'])
        check('CLI --status human feedback lines',
              rc == 0 and '下一步:' in out and '状态' in out, out.strip().splitlines()[:2])

        # 6) --start-sim 调用 ensure_sim.ps1（mock 启动器）
        with patch.object(cli, '_start_simulator',
                          return_value={'ok': True, 'returncode': 0, 'log': 'RESULT=OK'}) as starter:
            rc, data, _, _ = run_cli(['--start-sim', '--json', '--out-dir', str(td / 'out_simstart')])
        check('CLI --start-sim ok',
              rc == 0 and data and data.get('ok') is True and data.get('action') == 'start_sim'
              and starter.call_count == 1)
        check_feedback('CLI --start-sim', data)
        with patch.object(cli, '_start_simulator',
                          return_value={'ok': False, 'error': 'timeout', 'returncode': 1, 'log': ''}):
            rc, data, _, _ = run_cli(['--start-sim', '--json', '--out-dir', str(td / 'out_simstart2')])
        check('CLI --start-sim failure rc=1',
              rc == 1 and data and data.get('ok') is False and 'timeout' in str(data.get('error')))

        # 6b) --switch-mode sim|real（常驻宿主热切 + 宿主未运行离线回退）
        for target in ('sim', 'real'):
            with patch.object(resident, 'submit_action',
                              return_value={'ok': True, 'mode': target, 'stage': 'done'},
                              create=True) as mocked:
                rc, data, _, _ = run_cli(['--switch-mode', target, '--json'])
            called_ok = (mocked.call_count == 1 and mocked.call_args.args[0] == 'switch_mode'
                         and mocked.call_args.kwargs.get('timeout') == 300
                         and mocked.call_args.kwargs.get('extra') == {'mode': target})
            check('CLI --switch-mode %s via resident' % target,
                  rc == 0 and data and data.get('ok') is True
                  and data.get('action') == 'switch_mode' and data.get('mode') == target
                  and (data.get('action_result') or {}).get('stage') == 'done' and called_ok,
                  'rc=%s calls=%s' % (rc, mocked.call_args))
            check_feedback('CLI --switch-mode ' + target, data)

        with patch.object(resident, 'submit_action',
                          return_value={'ok': False, 'error': 'mode mismatch', 'stage': 'mode'},
                          create=True) as mocked:
            rc, data, _, _ = run_cli(['--switch-mode', 'sim', '--json'])
        check('CLI --switch-mode resident failure no fallback',
              rc == 1 and data and data.get('ok') is False and data.get('stage') == 'mode'
              and 'mode mismatch' in str(data.get('error')) and mocked.call_count == 1)

        for fake_exc in (ValueError('本机 API 服务未启动。先预览并运行 tools/fluent_host.py'),
                         ConnectionRefusedError('connection refused')):
            with patch.object(resident, 'submit_action', side_effect=fake_exc, create=True), \
                 patch.object(cli, '_switch_mode_offline',
                              return_value={'ok': True, 'mode': 'real', 'stage': 'done',
                                            'via': 'switch_mode.ps1'}) as offline:
                rc, data, _, _ = run_cli(['--switch-mode', 'real', '--json'])
            check('CLI --switch-mode offline fallback (%s)' % type(fake_exc).__name__,
                  rc == 0 and data and data.get('ok') is True and data.get('mode') == 'real'
                  and offline.call_count == 1 and offline.call_args.args[0] == 'real',
                  'rc=%s error=%s' % (rc, (data or {}).get('error')))

        fake_pkg = td / 'fake_pkg'
        fake_pkg.mkdir()
        fake_script = fake_pkg / 'switch_mode.ps1'
        fake_script.write_text('# fake switch_mode', encoding='utf-8')
        fake_proc = MagicMock(returncode=0, stdout='{"ok": true, "mode": "sim", "stage": "done"}',
                              stderr='')
        with patch.object(cli, 'PKG_DIR', fake_pkg), \
             patch.object(cli.subprocess, 'run', return_value=fake_proc) as run_mock:
            off = cli._switch_mode_offline('sim', 30)
        cmd = run_mock.call_args.args[0] if run_mock.call_args else []
        check('switch_mode.ps1 fallback command',
              off.get('ok') is True and '-File' in cmd and str(fake_script) in cmd
              and '-TargetMode' in cmd and cmd[cmd.index('-TargetMode') + 1] == 'sim',
              str(cmd))
        with patch.object(cli, 'PKG_DIR', td / 'no_such_pkg'):
            missing = cli._switch_mode_offline('real', 10)
        check('switch_mode.ps1 missing reports error',
              missing.get('ok') is False and 'switch_mode.ps1' in str(missing.get('error')))

        # 6c) --auto-touchtools-ok（后台轮询 + 严格 ALLOW 才点唯一 Ok 一次）
        def touch_dialog(body='Remaining tips: 16', buttons=('Ok', 'Reset', 'Reset all'),
                         complete=True):
            return {'title': 'TouchTools', 'body_text': body, 'buttons': list(buttons),
                    'body_complete': complete}

        def touch_snapshot(dialogs=None, pids=None):
            return {'systemsw_running': True, 'systemsw_pids': [4321] if pids is None else pids,
                    'main_window_title': 'FluentControl',
                    'instrument_mode_ui': _mode_label('sim'),
                    'dialogs': dialogs if dialogs is not None else [touch_dialog()]}

        def run_watch(snapshot, clicker=None):
            stop = threading.Event()
            state = {}
            seen = []

            def capture():
                seen.append(1)
                stop.set()
                return snapshot

            clicker = clicker or MagicMock(return_value={'ok': True, 'invoked': True})
            cli._watch_and_confirm_touchtools(stop, state, capture=capture, clicker=clicker,
                                              interval=0.001)
            return state, clicker, seen

        allow_snap = touch_snapshot()
        state, clicker, seen = run_watch(allow_snap)
        check('auto-touchtools ALLOW clicks Ok once',
              state.get('clicked') is True and state.get('attempts') == 1
              and state.get('decision') == 'ALLOW' and clicker.call_count == 1
              and clicker.call_args.args[0] == allow_snap, str(state))
        with patch.object(guard, 'invoke_click', return_value={'ok': True, 'invoked': True}) as inv:
            cli._touchtools_click(allow_snap)
        check('auto-touchtools clicker targets only Ok',
              inv.call_count == 1 and inv.call_args.args[:2] == (4321, 'Ok')
              and inv.call_args.kwargs.get('dialog_title') == 'TouchTools', str(inv.call_args))
        bad_clicker = MagicMock(side_effect=ValueError('click boom'))
        state, _, seen = run_watch(allow_snap, clicker=bad_clicker)
        check('auto-touchtools clicker error recorded once no retry',
              bad_clicker.call_count == 1 and len(seen) == 1
              and state.get('attempts') == 1 and state.get('clicked') is False
              and 'click boom' in str(state.get('click_error')), str(state))
        blocked_cases = [
            ('Reset all in body', touch_snapshot([touch_dialog('Remaining tips: 16. Reset all?')])),
            ('fresh DiTis in body', touch_snapshot([touch_dialog('Remaining tips: 16; use fresh DiTis?')])),
            ('unreadable body', touch_snapshot([touch_dialog('Remaining tips: 16', complete=False)])),
            ('garbled body', touch_snapshot([touch_dialog('Remaining tips: 16\ufffd')])),
            ('duplicate Ok', touch_snapshot([touch_dialog(buttons=('Ok', 'Ok', 'Reset'))])),
            ('no tips text', touch_snapshot([touch_dialog('Method Starter')])),
            ('two TouchTools dialogs', touch_snapshot([touch_dialog(), touch_dialog()])),
            ('no dialog', touch_snapshot([])),
        ]
        for label, snap in blocked_cases:
            state, clicker, seen = run_watch(snap)
            check('auto-touchtools refuses: ' + label,
                  clicker.call_count == 0 and not state.get('clicked') and bool(seen),
                  str(state))

        # 默认关闭：不带 --auto-touchtools-ok 不启动轮询
        with patched(fx.submit('sim')), \
             patch.object(guard, 'capture_snapshot',
                          side_effect=AssertionError('must not poll without flag')):
            rc, data, _, _ = run_cli(['从墨水槽取 10 µL 到 96孔板的 A1，1 通道', '--profile', 'demo',
                                      '--mode', 'sim', '--json', '--out-dir', str(td / 'out_tt_off')])
        check('CLI auto-touchtools off by default',
              rc == 0 and data and data.get('auto_touchtools_click') is None)

        # dry-run 即使带 flag 也不轮询
        with patched(fx.submit('sim')), \
             patch.object(guard, 'capture_snapshot',
                          side_effect=AssertionError('must not poll on dry-run')):
            rc, data, _, _ = run_cli(['从墨水槽取 10 µL 到 96孔板的 A1，1 通道', '--profile', 'demo',
                                      '--mode', 'sim', '--dry-run', '--auto-touchtools-ok',
                                      '--json', '--out-dir', str(td / 'out_tt_dry')])
        check('CLI auto-touchtools skipped on dry-run',
              rc == 0 and data and data.get('ok') is True
              and data.get('auto_touchtools_click') is None)

        # 非 dry-run（text run_gwl）在 ALLOW 时自动点一次
        clicked_event = threading.Event()
        invoke_calls = []

        def fake_invoke(pid, button, dialog_title=None, timeout=10):
            invoke_calls.append((pid, button, dialog_title))
            clicked_event.set()
            return {'ok': True, 'invoked': True}

        base_submit = fx.submit('sim')

        def waiting_submit(action, *, timeout=30, job=None, extra=None):
            clicked_event.wait(5)
            return base_submit(action, timeout=timeout, job=job, extra=extra)

        fx.calls.clear()
        stack = patched(waiting_submit)
        stack.enter_context(patch.object(guard, 'capture_snapshot', return_value=allow_snap))
        stack.enter_context(patch.object(guard, 'invoke_click', side_effect=fake_invoke))
        with stack:
            rc, data, _, err = run_cli(['从墨水槽取 10 µL 到 96孔板的 A1，1 通道', '--profile', 'demo',
                                        '--mode', 'sim', '--auto-touchtools-ok', '--json',
                                        '--out-dir', str(td / 'out_tt_on')])
        tt = (data or {}).get('auto_touchtools_click') or {}
        check('CLI auto-touchtools ALLOW clicks during run_gwl',
              rc == 0 and data and data.get('ok') is True and invoke_calls == [(4321, 'Ok', 'TouchTools')]
              and tt.get('clicked') is True and tt.get('attempts') == 1 and tt.get('click_ok') is True
              and tt.get('decision') == 'ALLOW',
              'rc=%s tt=%s calls=%s err=%s' % (rc, tt, invoke_calls, (err or '')[-80:]))
        check_feedback('CLI auto-touchtools on', data)

        # --run-method 同样生效
        clicked_event.clear()
        invoke_calls.clear()
        base_method_submit = fx.submit('real')

        def waiting_method_submit(action, *, timeout=30, job=None, extra=None):
            clicked_event.wait(5)
            return base_method_submit(action, timeout=timeout, job=job, extra=extra)

        real_touch_snap = touch_snapshot()
        real_touch_snap['instrument_mode_ui'] = _mode_label('real')
        stack = patched(waiting_method_submit)
        stack.enter_context(patch.object(guard, 'capture_snapshot', return_value=real_touch_snap))
        stack.enter_context(patch.object(guard, 'invoke_click', side_effect=fake_invoke))
        with stack:
            rc, data, _, err = run_cli(['--run-method', 'Demo_Return_Plate', '--mode', 'real',
                                        '--auto-touchtools-ok', '--json',
                                        '--out-dir', str(td / 'out_tt_method')])
        tt = (data or {}).get('auto_touchtools_click') or {}
        check('CLI auto-touchtools ALLOW clicks during run_method',
              rc == 0 and data and data.get('ok') is True and invoke_calls == [(4321, 'Ok', 'TouchTools')]
              and tt.get('clicked') is True and tt.get('attempts') == 1,
              'rc=%s tt=%s calls=%s' % (rc, tt, invoke_calls))

        # 后台线程异常只进 warnings，不弄崩主流程
        error_event = threading.Event()

        def broken_capture():
            error_event.set()
            raise ValueError('snapshot boom')

        base_submit_err = fx.submit('sim')

        def waiting_err_submit(action, *, timeout=30, job=None, extra=None):
            error_event.wait(5)
            return base_submit_err(action, timeout=timeout, job=job, extra=extra)

        stack = patched(waiting_err_submit)
        stack.enter_context(patch.object(guard, 'capture_snapshot', side_effect=broken_capture))
        stack.enter_context(patch.object(guard, 'invoke_click',
                                         side_effect=AssertionError('must not click')))
        with stack:
            rc, data, _, _ = run_cli(['从墨水槽取 10 µL 到 96孔板的 A1，1 通道', '--profile', 'demo',
                                      '--mode', 'sim', '--auto-touchtools-ok', '--json',
                                      '--out-dir', str(td / 'out_tt_err')])
        warns = ' '.join((data or {}).get('warnings') or [])
        check('CLI auto-touchtools exception only warns',
              rc == 0 and data and data.get('ok') is True
              and 'auto-touchtools' in warns and 'snapshot boom' in warns
              and ((data or {}).get('auto_touchtools_click') or {}).get('clicked') is False,
              warns[:160])

        # 6d) camera_snap 配置/命令/抓帧 mock（脱敏、只读单帧）
        ex_cfg = camera_snap.load_config(camera_snap.EXAMPLE_CONFIG_PATH)
        check('camera.example.json parses',
              isinstance(ex_cfg.get('cameras'), dict) and set(ex_cfg['cameras']) >= {'cam1', 'cam2'}
              and isinstance(ex_cfg.get('crops'), dict) and 'deck' in ex_cfg['crops']
              and 'hotels' in ex_cfg['crops'] and ex_cfg.get('video_size') == '1920x1080')
        try:
            camera_snap.load_config(td / 'missing_camera.json')
            missing_raised = False
        except camera_snap.CameraError:
            missing_raised = True
        check('camera_snap missing config rejected', missing_raised)
        forbidden = ('220100' + '4668', 'D28_' + 'Ink_', 'C:' + '\\' + 'Users' + '\\')
        for fname in ('camera_snap.py', 'camera.example.json'):
            text = (HERE / fname).read_text(encoding='utf-8')
            check('camera_snap desensitized ' + fname,
                  not any(token in text for token in forbidden))

        local_cmd = camera_snap.build_local_command('ffmpeg', 'video=@device_pnp_TEST_CAM_1',
                                                    '1920x1080', td / 'cam1.jpg')
        check('camera_snap local command single frame',
              local_cmd[0] == 'ffmpeg' and '-frames:v' in local_cmd
              and local_cmd[local_cmd.index('-frames:v') + 1] == '1'
              and local_cmd[local_cmd.index('-q:v') + 1] == '2'
              and 'video=@device_pnp_TEST_CAM_1' in local_cmd
              and local_cmd[-1] == str(td / 'cam1.jpg'), str(local_cmd))
        remote_cmd = camera_snap.build_remote_ffmpeg_command(
            r'D:\Program Files (x86)\EVCapture\ffmpeg.exe', 'video=@device_pnp_TEST_CAM_1',
            '1920x1080', 'remote.jpg')
        check('camera_snap remote command quoted single frame',
              '"D:\\Program Files (x86)\\EVCapture\\ffmpeg.exe"' in remote_cmd
              and '-frames:v 1 -q:v 2' in remote_cmd and 'video=@device_pnp_TEST_CAM_1' in remote_cmd
              and remote_cmd.endswith(' remote.jpg'), remote_cmd)
        ssh_cmd, scp_cmd = camera_snap.build_remote_commands(
            'camhost', 'ffmpeg', 'video=@device_pnp_TEST_CAM_1', '1920x1080',
            'remote.jpg', td / 'cam1.jpg')
        check('camera_snap remote ssh/scp assembly',
              ssh_cmd[:2] == ['ssh', 'camhost'] and '-frames:v 1 -q:v 2' in ssh_cmd[2]
              and scp_cmd[0] == 'scp' and scp_cmd[1] == 'camhost:remote.jpg'
              and scp_cmd[2] == str(td / 'cam1.jpg'), str((ssh_cmd, scp_cmd)))

        cam_cfg = {
            'ssh_host': 'camhost', 'ffmpeg': 'ffmpeg', 'video_size': '1920x1080',
            'cameras': {'cam1': 'video=@device_pnp_TEST_CAM_1',
                        'cam2': 'video=@device_pnp_TEST_CAM_2'},
            'crops': {'deck': [0, 420, 1150, 660], 'hotels': [1020, 120, 900, 720]},
        }
        cam_cfg_path = td / 'camera_test.json'
        cam_cfg_path.write_text(json.dumps(cam_cfg), encoding='utf-8')
        cam_out = td / 'cam_local'
        cam_commands = []

        def fake_cam_run(cmd, timeout=None):
            cam_commands.append(list(cmd))
            if str(cmd[0]) == 'ffmpeg':
                Path(cmd[-1]).write_bytes(b'fake-jpg')
            return True, ''

        crop_calls = []

        def fake_crop(src, dst, box):
            crop_calls.append((Path(src).name, Path(dst).name, list(box)))
            Path(dst).write_bytes(b'fake-crop')
            return True, 'mock'

        with patch.object(camera_snap, '_run_command', side_effect=fake_cam_run), \
             patch.object(camera_snap, 'crop_image', side_effect=fake_crop):
            out_buf = io.StringIO()
            with contextlib.redirect_stdout(out_buf):
                rc = camera_snap.main(['--config', str(cam_cfg_path), '--local', '--zoom',
                                       '--ffmpeg', 'ffmpeg', '--out-dir', str(cam_out),
                                       '--cameras', 'cam1,cam2', '--json'])
        try:
            cam_data = json.loads(out_buf.getvalue())
        except Exception:
            cam_data = {}
        check('camera_snap local capture + zoom JSON',
              rc == 0 and cam_data.get('ok') is True and cam_data.get('mode') == 'local'
              and set(cam_data.get('files') or {}) == {'cam1', 'cam2'}
              and all(Path(p).is_file() for p in (cam_data.get('files') or {}).values())
              and set(cam_data.get('zoom_files') or {}) == {'deck', 'hotels'}
              and all(Path(p).is_file() for p in (cam_data.get('zoom_files') or {}).values())
              and {'ok', 'captured_at', 'mode', 'files', 'zoom_files', 'elapsed_ms', 'error'}
              <= set(cam_data), 'rc=%s data=%s' % (rc, cam_data))
        check('camera_snap local used single frame only, no ssh/scp',
              len(cam_commands) == 2 and all(str(c[0]) == 'ffmpeg' for c in cam_commands)
              and all('-frames:v' in c and c[c.index('-frames:v') + 1] == '1'
                      and c[c.index('-q:v') + 1] == '2' for c in cam_commands)
              and [call[2] for call in crop_calls] == [[0, 420, 1150, 660], [1020, 120, 900, 720]],
              str(cam_commands))

        cam_out_remote = td / 'cam_remote'
        remote_commands = []

        def fake_remote_run(cmd, timeout=None):
            remote_commands.append(list(cmd))
            if str(cmd[0]) == 'scp':
                Path(cmd[-1]).write_bytes(b'fake-remote-jpg')
            return True, ''

        with patch.object(camera_snap, '_run_command', side_effect=fake_remote_run):
            out_buf = io.StringIO()
            with contextlib.redirect_stdout(out_buf):
                rc = camera_snap.main(['--config', str(cam_cfg_path),
                                       '--out-dir', str(cam_out_remote),
                                       '--cameras', 'cam1', '--json'])
        try:
            cam_data = json.loads(out_buf.getvalue())
        except Exception:
            cam_data = {}
        scp_cmds = [c for c in remote_commands if c and c[0] == 'scp']
        ssh_cmds = [c for c in remote_commands if c and c[0] == 'ssh']
        check('camera_snap remote capture uses ssh ffmpeg + scp',
              rc == 0 and cam_data.get('ok') is True and cam_data.get('mode') == 'remote'
              and 'cam1' in (cam_data.get('files') or {})
              and Path(cam_data['files']['cam1']).is_file()
              and len(scp_cmds) == 1 and scp_cmds[0][1].startswith('camhost:camera_snap_')
              and any('-frames:v 1 -q:v 2' in c[2] for c in ssh_cmds)
              and any(c[:4] == ['ssh', 'camhost', 'cmd', '/c'] for c in ssh_cmds),
              'rc=%s cmds=%s' % (rc, remote_commands[:3]))

        with patch.object(camera_snap, '_run_command',
                          side_effect=AssertionError('must not capture placeholder config')):
            out_buf = io.StringIO()
            with contextlib.redirect_stdout(out_buf):
                rc = camera_snap.main(['--config', str(camera_snap.EXAMPLE_CONFIG_PATH), '--local',
                                       '--out-dir', str(td / 'cam_placeholder'), '--json'])
        try:
            cam_data = json.loads(out_buf.getvalue())
        except Exception:
            cam_data = {}
        check('camera_snap placeholder example rejected safely',
              rc == 1 and cam_data.get('ok') is False and '占位符' in str(cam_data.get('error'))
              and not (td / 'cam_placeholder' / 'cam1_placeholder.jpg').exists(),
              str(cam_data.get('error')))

        # 7) --transfers + --multi-dispense（gwl_fast 真实规划 + mock 归一化/宿主）
        transfers_path = td / 'transfers.json'
        transfers_path.write_text(json.dumps({'transfers': [
            {'source': 'Trough', 'source_pos': 1, 'dest': 'Plate', 'dest_pos': 1,
             'volume_ul': 50, 'liquid': 'water', 'clean_empty': True},
            {'source': 'Trough', 'source_pos': 2, 'dest': 'Plate', 'dest_pos': 2,
             'volume_ul': 50, 'liquid': 'water', 'clean_empty': True},
        ]}), encoding='utf-8')
        out_tr = td / 'out_transfers'
        fx.calls.clear()
        with patched(fx.submit('sim')):
            rc, data, _, err = run_cli([
                '--transfers', str(transfers_path), '--multi-dispense', '--mode', 'sim',
                '--json', '--out-dir', str(out_tr)])
        tr_dir = Path(data.get('run_dir', '')) if data else Path('')
        raw_gwl = tr_dir / 'nlrun.gwl'
        tr_raw = raw_gwl.read_text(encoding='utf-8').splitlines() if raw_gwl.is_file() else []
        tr_rows = [line.split(';') for line in tr_raw if line[:1] in ('A', 'D')]
        check('CLI --transfers sim rc=0',
              rc == 0 and data and data.get('ok') is True
              and data.get('action') == 'transfers'
              and (data.get('summary') or {}).get('transfers') == 2
              and 'A;Trough;' in '\n'.join(tr_raw)
              and len(tr_rows) == 4
              and all(f[7] == 'Water Free Single_50ul_NoLLD' for f in tr_rows)
              and (data.get('summary') or {}).get('liquid_class') == 'Water Free Single_50ul_NoLLD'
              and (tr_dir / 'sim_verified.json').is_file(),
              'rc=%s err=%s' % (rc, ((data or {}).get('error') or '')[:80] + err[-80:]))
        check_feedback('CLI --transfers', data)
        check('CLI --transfers uses run_gwl chain',
              len(fx.calls) == 1 and fx.calls[0]['action'] == 'run_gwl')

        # 7b) 液类：profile 默认 / --liquid-class 覆盖 / 缺省与非法拒绝 / --from-sim 拒绝
        lc_default = 'Water Free Single_50ul_NoLLD'
        rc, data, _, err = run_real_generate(profile, [], 'out_lc_real_default')
        lc_dir = Path(data.get('run_dir', '')) if data else Path('')
        lc_raw = (lc_dir / 'nlrun.gwl').read_text(encoding='utf-8').splitlines() \
            if (lc_dir / 'nlrun.gwl').is_file() else []
        lc_rows = [line.split(';') for line in lc_raw if line[:1] in ('A', 'D')]
        lc_req = json.loads((lc_dir / 'request.json').read_text(encoding='utf-8')) \
            if (lc_dir / 'request.json').is_file() else {}
        check('CLI profile default_liquid_class writes GWL col 8',
              rc == 0 and data and data.get('ok') is True and len(lc_rows) == 2
              and all(f[7] == lc_default for f in lc_rows)
              and all(f[7] != 'Water Free Single' for f in lc_rows)
              and (data.get('summary') or {}).get('liquid_class') == lc_default
              and lc_req.get('liquid_class') == lc_default,
              'rc=%s cols=%s err=%s' % (rc, [f[7] for f in lc_rows], (err or '')[-120:]))

        override_lc = 'Water Free Single_50ul_NoLLD_Alt'
        rc, data, _, err = run_real_generate(profile, ['--liquid-class', override_lc],
                                             'out_lc_override')
        ov_dir = Path(data.get('run_dir', '')) if data else Path('')
        ov_raw = (ov_dir / 'nlrun.gwl').read_text(encoding='utf-8').splitlines() \
            if (ov_dir / 'nlrun.gwl').is_file() else []
        ov_rows = [line.split(';') for line in ov_raw if line[:1] in ('A', 'D')]
        ov_req = json.loads((ov_dir / 'request.json').read_text(encoding='utf-8')) \
            if (ov_dir / 'request.json').is_file() else {}
        check('CLI --liquid-class overrides profile default',
              rc == 0 and data and data.get('ok') is True and len(ov_rows) == 2
              and all(f[7] == override_lc for f in ov_rows)
              and (data.get('summary') or {}).get('liquid_class') == override_lc
              and ov_req.get('liquid_class') == override_lc,
              'rc=%s cols=%s err=%s' % (rc, [f[7] for f in ov_rows], (err or '')[-120:]))

        no_lc = {k: v for k, v in profile.items() if k != 'default_liquid_class'}
        with patch.object(cli, 'load_profiles', return_value=({'demo': no_lc}, 'demo')), \
             patch.object(cli, 'discover_carrier', return_value=fx.carrier), \
             patch.object(cli, 'normalize_rack_types', side_effect=AssertionError('must not normalize')):
            rc, data, _, _ = run_cli(['从墨水槽取 10 µL 到 96孔板的 A1，1 通道', '--profile', 'demo',
                                      '--dry-run', '--json', '--out-dir', str(td / 'out_lc_missing')])
        check('CLI missing liquid class rejected (rc=2 config)',
              rc == 2 and data and data.get('stage') == 'config'
              and 'Water Free Single' in str(data.get('error'))
              and 'default_liquid_class' in str(data.get('error')),
              'rc=%s stage=%s err=%s' % (rc, (data or {}).get('stage'),
                                         str((data or {}).get('error'))[:90]))

        for i, bad in enumerate(('Bad;Class', ' Leading', 'Trailing ', 'Tab\tClass')):
            with patched(fx.submit('sim'),
                         generate_worklist=MagicMock(side_effect=AssertionError('must not generate'))):
                rc, data, _, _ = run_cli(['从墨水槽取 10 µL 到 96孔板的 A1，1 通道', '--profile', 'demo',
                                          '--liquid-class', bad, '--dry-run', '--json',
                                          '--out-dir', str(td / ('out_lc_bad_%d' % i))])
            check('CLI invalid liquid class rejected #%d' % i,
                  rc == 2 and data and data.get('stage') == 'config',
                  'rc=%s stage=%s' % (rc, (data or {}).get('stage')))

        bad_profile = dict(profile, default_liquid_class='Bad;Profile')
        with patched(fx.submit('sim'), profile_obj=bad_profile,
                     generate_worklist=MagicMock(side_effect=AssertionError('must not generate'))):
            rc, data, _, _ = run_cli(['从墨水槽取 10 µL 到 96孔板的 A1，1 通道', '--profile', 'demo',
                                      '--dry-run', '--json', '--out-dir', str(td / 'out_lc_bad_profile')])
        check('CLI invalid profile default_liquid_class rejected',
              rc == 2 and data and data.get('stage') == 'config',
              'rc=%s stage=%s' % (rc, (data or {}).get('stage')))

        fx.calls.clear()
        with patched(fx.submit('real')):
            rc, data, _, _ = run_cli(['--from-sim', str(run_dir), '--liquid-class', override_lc,
                                      '--mode', 'real', '--json', '--out-dir', str(td / 'out_lc_fromsim')])
        check('CLI from-sim rejects --liquid-class',
              rc == 2 and data and data.get('stage') == 'args'
              and '重新仿真' in str(data.get('error')) and not fx.calls,
              'rc=%s stage=%s err=%s' % (rc, (data or {}).get('stage'),
                                         str((data or {}).get('error'))[:90]))

        with patched(fx.submit('sim')):
            rc, data, _, _ = run_cli(['--run-method', 'Demo_Return_Plate', '--liquid-class', override_lc,
                                      '--mode', 'sim', '--json', '--out-dir', str(td / 'out_lc_runmethod')])
        check('CLI run-method rejects --liquid-class',
              rc == 2 and data and data.get('stage') == 'args',
              'rc=%s stage=%s' % (rc, (data or {}).get('stage')))

        with patched(fx.submit('sim'), profile_obj=no_lc):
            rc, data, _, _ = run_cli(['--transfers', str(transfers_path), '--dry-run',
                                      '--json', '--out-dir', str(td / 'out_lc_tr_missing')])
        check('CLI transfers missing liquid class rejected',
              rc == 2 and data and data.get('stage') == 'config'
              and 'liquid_class' in str(data.get('error')),
              'rc=%s stage=%s err=%s' % (rc, (data or {}).get('stage'),
                                         str((data or {}).get('error'))[:90]))

        inline_path = td / 'transfers_inline.json'
        inline_path.write_text(json.dumps({'transfers': [
            {'source': 'Trough', 'source_pos': 1, 'dest': 'Plate', 'dest_pos': 1,
             'volume_ul': 50, 'liquid_class': 'InlineNoLLD'},
            {'source': 'Trough', 'source_pos': 2, 'dest': 'Plate', 'dest_pos': 2,
             'volume_ul': 50, 'liquid_class': 'InlineNoLLD'},
        ]}), encoding='utf-8')
        fx.calls.clear()
        with patched(fx.submit('sim'), profile_obj=no_lc):
            rc, data, _, err = run_cli(['--transfers', str(inline_path), '--dry-run',
                                        '--json', '--out-dir', str(td / 'out_lc_tr_inline')])
        in_dir = Path(data.get('run_dir', '')) if data else Path('')
        in_raw = (in_dir / 'nlrun.gwl').read_text(encoding='utf-8').splitlines() \
            if (in_dir / 'nlrun.gwl').is_file() else []
        in_rows = [line.split(';') for line in in_raw if line[:1] in ('A', 'D')]
        check('CLI transfers row liquid_class works without profile default',
              rc == 0 and data and data.get('ok') is True and len(in_rows) == 4
              and all(f[7] == 'InlineNoLLD' for f in in_rows)
              and (data.get('summary') or {}).get('liquid_class') is None,
              'rc=%s cols=%s err=%s' % (rc, [f[7] for f in in_rows], (err or '')[-100:]))

        # 8) 解除过度阻断：缺 expected_script 只 warning，但配置不一致仍拦截
        no_expected = dict(profile)
        no_expected.pop('expected_script', None)
        no_expected.pop('expected_script_guid', None)
        fx.calls.clear()
        out_warn = td / 'out_warn'
        with patch.object(cli, 'load_profiles', return_value=({'demo': no_expected}, 'demo')), \
             patch.object(cli, 'discover_carrier', return_value=fx.carrier), \
             patch.object(cli, 'generate_worklist', side_effect=CliFixture.fake_generate), \
             patch.object(cli, 'normalize_rack_types', side_effect=CliFixture.fake_normalize), \
             patch.object(resident, 'submit_action', side_effect=fx.submit('sim'), create=True):
            rc, data, _, _ = run_cli(['从墨水槽取 10 µL 到 96孔板的 A1，1 通道',
                                      '--profile', 'demo', '--mode', 'sim', '--json',
                                      '--out-dir', str(out_warn)])
        warnings_text = ' '.join((data or {}).get('warnings') or [])
        check('CLI missing expected_script only warns (sim runs)',
              rc == 0 and data and data.get('ok') is True
              and 'expected_script' in warnings_text and 'expected_script_guid' in warnings_text,
              warnings_text[:120])
        wrong = dict(profile, expected_script='WrongName')
        with patch.object(cli, 'load_profiles', return_value=({'demo': wrong}, 'demo')), \
             patch.object(cli, 'discover_carrier', return_value=fx.carrier), \
             patch.object(cli, 'generate_worklist') as gen:
            rc, data, _, _ = run_cli(['从墨水槽取 10 µL 到 96孔板的 A1，1 通道',
                                      '--profile', 'demo', '--mode', 'sim', '--json',
                                      '--out-dir', str(td / 'out_wrong')])
        check('CLI wrong expected_script still blocks',
              rc != 0 and data and data.get('stage') == 'validation'
              and 'expected_script' in str(data.get('error')) and not gen.called,
              str((data or {}).get('error')))

        # 9) --mode real 可通过（dry-run 预览）
        with patch.object(cli, 'load_profiles', return_value=({'demo': profile}, 'demo')), \
             patch.object(cli, 'discover_carrier', return_value=fx.carrier), \
             patch.object(cli, 'generate_worklist', side_effect=CliFixture.fake_generate), \
             patch.object(cli, 'normalize_rack_types', side_effect=CliFixture.fake_normalize):
            rc, data, _, _ = run_cli(['从墨水槽取 10 µL 到 96孔板的 A1，1 通道', '--profile', 'demo',
                                      '--mode', 'real', '--dry-run', '--json',
                                      '--out-dir', str(td / 'out_real_dry')])
        check('CLI --mode real unlocked (dry-run)',
              rc == 0 and data and data.get('mode') == 'real' and data.get('dry_run') is True,
              str((data or {}).get('error')))
        check_feedback('CLI --mode real dry-run', data)

    # ---------------- 依赖本机 profile/deck/DB 的检查 ----------------
    try:
        profiles, default = cli.load_profiles()
    except cli.BridgeError as ex:
        skip('profile configuration', str(ex))
        return finish()
    check('default profile exists', default in profiles, default)
    if default not in profiles:
        return finish()
    profile = profiles[default] or {}

    deck_raw = profile.get('deck')
    if not deck_raw:
        skip('profile deck', 'profile has no deck field')
        return finish()
    deck_path = Path(deck_raw)
    if not deck_path.is_absolute():
        deck_path = (ROOT / deck_path).resolve()
    if not deck_path.is_file():
        check('profile deck exists', False, str(deck_path))
        return finish()
    try:
        deck = json.loads(cli._read_text(deck_path))
    except Exception as ex:
        check('profile deck JSON parses', False, str(ex))
        return finish()
    workspace = (deck.get('meta') or {}).get('workspace_name')
    check('deck declares workspace', bool(workspace), str(workspace))

    carrier = None
    method_name = profile.get('method')
    if not method_name:
        skip('carrier discovery', 'profile has no method field')
    elif not cli.DEFAULT_DB_DIR.is_dir():
        skip('carrier discovery', 'FluentControl DB not found')
    else:
        try:
            carrier = cli.discover_carrier(method_name)
        except cli.BridgeError as ex:
            check('carrier method discovered', False, str(ex))
    if carrier:
        check('carrier method discovered', carrier.method == method_name, carrier.method_file)
        check('carrier worklist path', bool(carrier.worklist_path) and
              carrier.worklist_path.lower().endswith('.gwl'), carrier.worklist_path or '')
        check('carrier has load + execute', carrier.has_load and carrier.has_execute)
        check('carrier uses legacy numeric wells', carrier.use_legacy)
        try:
            notes = cli.validate_carrier(carrier, deck)
            check('deck/carrier workspace match', True, '; '.join(notes))
        except cli.BridgeError as ex:
            check('deck/carrier workspace match', False, str(ex))
        bad = json.loads(json.dumps(deck))
        bad.setdefault('meta', {})['workspace_name'] = '__wrong__'
        try:
            cli.validate_carrier(carrier, bad)
            check('wrong workspace rejected', False)
        except cli.BridgeError as ex:
            check('wrong workspace rejected', True, str(ex)[:90])

    smoke_tests = profile.get('smoke_tests') or []
    if not smoke_tests:
        skip('CLI dry-run', 'profile has no smoke_tests')
        return finish()
    case = smoke_tests[0]
    text = case.get('text') if isinstance(case, dict) else None
    if not text:
        skip('CLI dry-run', 'first smoke_test has no text')
        return finish()
    if carrier is None:
        skip('CLI dry-run', 'carrier not available')
        return finish()

    with tempfile.TemporaryDirectory(prefix='fluent_bridge_test_') as td:
        td = Path(td)
        target = Path(carrier.worklist_path)
        target_before = target.read_bytes() if target.exists() else None
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main([text, '--profile', default, '--dry-run', '--json', '--out-dir', str(td / 'out')])
        try:
            data = json.loads(out.getvalue())
        except Exception as ex:
            data = {}
            check('CLI dry-run JSON', False, str(ex))
        else:
            check('CLI dry-run JSON', True)
        check('CLI dry-run rc=0', rc == 0, str(rc))
        check('CLI dry-run ok', data.get('ok') is True and data.get('dry_run') is True)
        check_feedback('CLI dry-run', data)
        check('CLI uses discovered worklist target', data.get('worklist_target') == carrier.worklist_path,
              str(data.get('worklist_target')))
        summary = data.get('summary') or {}
        if case.get('volume_ul') is not None:
            check('CLI dry-run volume', summary.get('volume_ul') == case.get('volume_ul'), str(summary.get('volume_ul')))
        if case.get('source') is not None:
            check('CLI dry-run source', summary.get('source') == case.get('source'), str(summary.get('source')))
        if case.get('dest') is not None:
            check('CLI dry-run dest', summary.get('dest') == case.get('dest'), str(summary.get('dest')))
        check('CLI dry-run did not claim evidence', data.get('evidence') is None)
        preview = Path(data.get('worklist_preview', ''))
        check('CLI preview file written', preview.is_file())
        target_after = target.read_bytes() if target.exists() else None
        check('CLI dry-run did not touch target', target_before == target_after)

        # 非法自然语言必须在生成阶段被拒。只有 smoke test 给了源/目标实例名时才构造。
        if case.get('source') and case.get('dest'):
            bad_text = '从 %s 取 -5 µL 到 %s 的 A1，1 通道' % (case['source'], case['dest'])
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = cli.main([bad_text, '--profile', default, '--dry-run', '--json',
                               '--out-dir', str(td / 'out_bad')])
            try:
                data = json.loads(out.getvalue())
            except Exception:
                data = {}
            check('invalid NL rejected', rc != 0 and data.get('stage') == 'generate', str(data.get('stage')))

    return finish()


if __name__ == '__main__':
    if any(a in ('-h', '--help') for a in sys.argv[1:]):
        print(__doc__)
        raise SystemExit(0)
    raise SystemExit(main())
