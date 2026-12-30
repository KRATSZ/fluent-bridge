"""仅在已启动常驻仿真服务后测试对应的一条已预览 smoke_test。只跑 sim，不调用 real。"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / 'tools'
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

from fluent_bridge import cli  # noqa: E402

CLI = TOOLS / 'fluent_run.py'
REPORT = ROOT / 'out' / 'fluent_bridge' / 'live_test_report.json'


def _run_cli(args: list[str], timeout: int = 480):
    env = os.environ.copy()
    env['PYTHONUTF8'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    cmd = [sys.executable, str(CLI)] + args
    r = subprocess.run(cmd, cwd=str(ROOT), env=env, text=True, capture_output=True,
                       encoding='utf-8', errors='replace', timeout=timeout)
    data = None
    try:
        data = json.loads(r.stdout)
    except Exception:
        pass
    return r, data


def _check_case(case, r, data):
    errs = []
    if r.returncode != 0:
        errs.append('exit=%d' % r.returncode)
    if not isinstance(data, dict):
        errs.append('stdout 不是 JSON')
        return errs
    if data.get('ok') is not True:
        errs.append('ok=%r stage=%r error=%r' % (data.get('ok'), data.get('stage'), data.get('error')))
    run = data.get('run') or {}
    if run.get('run_finished') is not True:
        errs.append('run_finished=%r' % run.get('run_finished'))
    if run.get('final_state') != 'RunModeRunFinished':
        errs.append('final_state=%r' % run.get('final_state'))
    if 'Simulated' not in str(run.get('instrument_mode_ui')):
        errs.append('instrument_mode_ui=%r' % run.get('instrument_mode_ui'))
    seq = data.get('state_sequence') or []
    if not seq or seq[0] != 'EditMode' or seq[-1] != 'EditMode':
        errs.append('state_sequence=%r' % seq)
    summary = data.get('summary') or {}
    if case.get('volume_ul') is not None and summary.get('volume_ul') != case.get('volume_ul'):
        errs.append('volume=%r' % summary.get('volume_ul'))
    if case.get('source') is not None and summary.get('source') != case.get('source'):
        errs.append('source=%r' % summary.get('source'))
    if case.get('dest') is not None and summary.get('dest') != case.get('dest'):
        errs.append('dest=%r' % summary.get('dest'))
    if not any('LoadWorklist' in x for x in (data.get('audit_lines') or [])):
        errs.append('audit has no LoadWorklist')
    if not data.get('evidence') or not Path(data['evidence']).is_file():
        errs.append('evidence missing')
    feedback = data.get('feedback')
    if not isinstance(feedback, dict) or not {
            'action', 'mode', 'ok', 'stage', 'elapsed_ms', 'summary', 'warnings', 'next_hint'} <= set(feedback):
        errs.append('feedback missing or incomplete')
    run_dir = Path(str(data.get('run_dir') or ''))
    manifest_path = run_dir / 'sim_verified.json'
    if not manifest_path.is_file():
        errs.append('sim_verified.json missing')
    else:
        try:
            manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
            preview = run_dir / 'nlrun_normalized.gwl'
            if (manifest.get('ok') is not True or manifest.get('job') != run_dir.name
                    or manifest.get('profile') != data.get('profile')
                    or manifest.get('method') != data.get('method')
                    or not preview.is_file()
                    or hashlib.sha256(preview.read_bytes()).hexdigest() != manifest.get('gwl_sha256')):
                errs.append('sim_verified.json invalid')
        except Exception as ex:
            errs.append('sim_verified.json unreadable: %s' % ex)
    return errs


def main() -> int:
    try:
        profiles, profile_name = cli.load_profiles()
    except cli.BridgeError as ex:
        print('SKIP: no usable profile configuration:', ex)
        return 0
    profile = profiles.get(profile_name) or {}
    cases = profile.get('smoke_tests') or []
    if not cases:
        print('SKIP: profile %r has no smoke_tests; configure them before running the live smoke test.' % profile_name)
        return 0

    report = {'started_at': time.strftime('%Y-%m-%dT%H:%M:%S'), 'profile': profile_name, 'cases': []}
    failures = 0

    if len(cases) != 1:
        print("Select one reviewed smoke test for the pinned host.")
        return 2
    for c in cases:
        print('=' * 78)
        print('CASE', c.get('name') or c.get('text', '')[:40])
        t0 = time.time()
        r, data = _run_cli([c['text'], '--profile', profile_name, '--mode', 'sim', '--json'])
        dt = time.time() - t0
        if data is None:
            print('FAIL stdout:', r.stdout[-2000:])
            print('stderr:', r.stderr[-3000:])
            report['cases'].append({'name': c.get('name'), 'ok': False, 'seconds': round(dt, 1),
                                    'error': 'stdout is not JSON'})
            failures += 1
            break
        errs = _check_case(c, r, data)
        ok = not errs
        print('%-4s %-26s %.1fs  evidence=%s' % ('PASS' if ok else 'FAIL', c.get('name'), dt, data.get('evidence')))
        if not ok:
            print('     ', '; '.join(errs))
            if r.stderr.strip():
                print('     stderr tail:', r.stderr.strip().splitlines()[-2:])
            failures += 1
            report['cases'].append({'name': c.get('name'), 'ok': False, 'seconds': round(dt, 1), 'errors': errs,
                                    'run_dir': data.get('run_dir')})
            break
        report['cases'].append({
            'name': c.get('name'), 'ok': True, 'seconds': round(dt, 1),
            'volume_ul': (data.get('summary') or {}).get('volume_ul'),
            'warnings': (data.get('run') or {}).get('run_finished_with_warnings'),
            'state_sequence': data.get('state_sequence'),
            'worklist': data.get('worklist_target'),
            'evidence': data.get('evidence'),
            'run_dir': data.get('run_dir'),
        })
    report['finished_at'] = time.strftime('%Y-%m-%dT%H:%M:%S')
    report['failures'] = failures
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print('=' * 78)
    print('report:', REPORT)
    print('LIVE RESULT:', 'PASS' if failures == 0 else 'FAIL', '(%d failures)' % failures)
    return 1 if failures else 0


if __name__ == '__main__':
    if any(a in ('-h', '--help') for a in sys.argv[1:]):
        print(__doc__)
        raise SystemExit(0)
    raise SystemExit(main())
