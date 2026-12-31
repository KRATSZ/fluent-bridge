"""自然语言 / 结构化规划 -> 预览 -> 本机 API V2 仿真/真机执行客户端。"""
from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import io
import json
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

from . import evidence, guard

ROOT = Path(__file__).resolve().parents[2]
PKG_DIR = Path(__file__).resolve().parent
MCP_DIR = ROOT / 'servers' / 'fluent-mcp'
BASE_PROFILES_PATH = PKG_DIR / 'profiles.json'
LOCAL_PROFILES_PATH = PKG_DIR / 'profiles.local.json'
EXAMPLE_PROFILES_PATH = PKG_DIR / 'profiles.example.json'
DEFAULT_OUT_DIR = ROOT / 'out' / 'fluent_bridge'
DEFAULT_DB_DIR = Path(r'C:\ProgramData\Tecan\VisionX\DataBase\UserSpecific')

CONTROL_ACTIONS = ('status', 'list_methods', 'pause', 'resume', 'stop', 'clear_pending')
ACTION_FLAGS = (
    ('run_method', 'run_method'), ('from_sim', 'from_sim'), ('transfers', 'transfers'),
    ('status', 'status'), ('list_methods', 'list_methods'), ('pause', 'pause'),
    ('resume', 'resume'), ('stop', 'stop'), ('clear_pending', 'clear_pending'),
    ('start_sim', 'start_sim'), ('switch_mode', 'switch_mode'),
)


class BridgeError(RuntimeError):
    def __init__(self, stage: str, message: str):
        self.stage = stage
        super().__init__(message)


@dataclass
class Carrier:
    method: str
    method_file: str
    script_guid: str
    script_name: str
    script_file: str
    workspace_name: str | None
    worklist_path: str | None
    use_legacy: bool
    has_load: bool
    has_execute: bool


def _read_text(path: Path) -> str:
    return path.read_text(encoding='utf-8-sig', errors='replace')


def discover_carrier(method_name: str, db_dir: str | Path | None = None) -> Carrier:
    db = Path(db_dir) if db_dir else DEFAULT_DB_DIR
    if not db.is_dir():
        raise BridgeError('carrier', 'FluentControl 方法数据库不存在：%s' % db)
    try:
        hits = []
        for path in sorted(db.glob('*.xmth')):
            method = ET.parse(path).getroot()
            if evidence.object_name(method) == method_name:
                hits.append((path, method))
        if len(hits) != 1:
            raise BridgeError('carrier', f'载体方法 {method_name!r} 匹配到 {len(hits)} 个文件，要求唯一')
        method_file, method = hits[0]
        refs = evidence.references(method, 'script')
        if len(refs) != 1 or len(refs[0].findall('{*}Guid')) != 1:
            raise BridgeError('carrier', '载体必须且只能引用一个脚本 GUID')
        guid = refs[0].findtext('{*}Guid', '').strip()
        if not re.fullmatch(r'[A-Za-z0-9_{}-]+', guid):
            raise BridgeError('carrier', '脚本 GUID 缺失或非法')
        script_file = db / (guid + '.xscr')
        script = ET.parse(script_file).getroot()
        name = evidence.object_name(script)
        reference_name = evidence.reference_name(refs[0])
        if reference_name and reference_name != name:
            raise BridgeError('carrier', '方法引用名称与脚本 ObjectName 不一致')
        workspaces = evidence.references(script, 'worktableworkspace')
        if len(workspaces) > 1:
            raise BridgeError('carrier', '脚本引用多个工作区')
        workspace = evidence.reference_name(workspaces[0]) if workspaces else None
        paths = script.findall('.//{*}WorklistPath')
        if len(paths) != 1:
            raise BridgeError('carrier', '载体必须且只能绑定一个工作单')
        target = (paths[0].text or '').strip().strip("\"' ")
        flags = script.findall('.//{*}UseLegacyGwlFileFormat')
        legacy = len(flags) == 1 and (flags[0].text or '').strip().lower() == 'true'
        statements = []
        # FluentControl 3.1 wraps each versioned payload in an Object with
        # the same Type. Count the command once, not its serialization twice.
        payloads = set()
        for node in script.iter():
            if node in payloads:
                continue
            kind = node.get('Type', node.tag.split('}')[-1]).split(',')[0].split('.')[-1]
            match = re.fullmatch(r'(Load|Execute)WorklistStatementData(?:V[0-9]+)?', kind)
            if match:
                if node.tag.split('}')[-1] == 'Object' and len(node):
                    if len(node) != 1 or node[0].tag.split('}')[-1] != kind:
                        raise BridgeError('carrier', '工作单指令类型与 XML 内容不一致')
                    payloads.add(node[0])
                statements.append(match[1])
        if statements and statements != ['Load', 'Execute']:
            raise BridgeError('carrier', '需唯一且有序的 Load 和 Execute Worklist')
        return Carrier(method=method_name, method_file=str(method_file), script_guid=guid,
                       script_name=name, script_file=str(script_file), workspace_name=workspace,
                       worklist_path=target, use_legacy=legacy, has_load='Load' in statements,
                       has_execute='Execute' in statements)
    except (ET.ParseError, ValueError, OSError) as exc:
        raise BridgeError('carrier', f'无法核实方法或脚本 XML：{exc}') from exc


def check_binding(carrier, profile, *, required=False):
    """核对独立操作者预期。缺少 expected_* 只记 warning（不再阻断）；
    但只要 profile 配置了 expected_script / expected_script_guid，与实际不一致必须报错拦截。
    """
    warnings = []
    for key, actual in (('expected_script', carrier.script_name), ('expected_script_guid', carrier.script_guid)):
        expected = profile.get(key)
        if expected is None or (isinstance(expected, str) and not expected.strip()):
            warnings.append(f'缺少 {key}，未做独立脚本核对（仅提示，不阻断）；建议在本地 profile 补齐')
            continue
        if not isinstance(expected, str):
            raise BridgeError('validation', f'{key} 必须是字符串')
        left = expected.casefold() if key == 'expected_script_guid' else expected
        right = actual.casefold() if key == 'expected_script_guid' else actual
        if left != right:
            raise BridgeError('validation', f'{key} 与实际绑定不一致')
    return warnings


def validate_carrier(carrier: Carrier, deck_data: dict) -> list[str]:
    warnings = []
    if not carrier.has_load or not carrier.has_execute:
        raise BridgeError(
            'validation',
            '载体脚本 %s 需要同时包含 Load Worklist 和 Execute Worklist 语句。' % carrier.script_file,
        )
    if not carrier.use_legacy:
        raise BridgeError(
            'validation',
            '载体脚本 %s 的 UseLegacyGwlFileFormat 不是 True；当前生成器输出数字孔位，'
            '不能直接交给字母孔位解析器。' % carrier.script_file,
        )
    if not carrier.worklist_path:
        raise BridgeError('validation', '载体脚本没有可用的 WorklistPath：%s' % carrier.script_file)
    target = Path(carrier.worklist_path)
    if not target.is_absolute():
        raise BridgeError('validation', 'WorklistPath 不是绝对路径：%s' % target)
    if not target.parent.is_dir():
        raise BridgeError('validation', 'WorklistPath 的目录不存在：%s' % target.parent)
    deck_ws = (deck_data.get('meta') or {}).get('workspace_name')
    if deck_ws and carrier.workspace_name:
        if str(deck_ws).strip().lower() != carrier.workspace_name.strip().lower():
            raise BridgeError(
                'validation',
                '台面工作区不匹配：deck JSON 是 %r，载体方法绑定的是 %r。请换用对应 profile 或重新生成台面 JSON。'
                % (deck_ws, carrier.workspace_name),
            )
    elif not deck_ws:
        warnings.append('deck JSON 没有 meta.workspace_name，工作区一致性校验已跳过')
    elif not carrier.workspace_name:
        warnings.append('载体脚本没有 WorktableWorkspace 引用，工作区一致性校验已跳过')
    return warnings


def load_profiles() -> tuple[dict, str]:
    profiles = {}
    default = None
    sources = []
    for path in (BASE_PROFILES_PATH, LOCAL_PROFILES_PATH):
        if not path.is_file():
            continue
        sources.append(path)
        try:
            data = json.loads(_read_text(path))
        except Exception as ex:
            raise BridgeError('config', 'profile 文件解析失败：%s：%s' % (path, ex))
        part = data.get('profiles') or {}
        if not isinstance(part, dict):
            raise BridgeError('config', 'profile 文件里的 profiles 不是对象：%s' % path)
        profiles.update(part)
        if data.get('default'):
            default = str(data['default'])
    if not sources:
        raise BridgeError(
            'config',
            '找不到 profile 配置。请复制 %s 为 %s，填写自己的 deck 和 method。'
            % (EXAMPLE_PROFILES_PATH.name, LOCAL_PROFILES_PATH.name),
        )
    if not profiles:
        raise BridgeError('config', 'profile 配置里没有 profiles 定义：%s' % '; '.join(str(p) for p in sources))
    if default is not None and default not in profiles:
        raise BridgeError('config', '默认 profile %r 不存在；可用：%s' % (default, ', '.join(profiles)))
    if default is None:
        default = next(iter(profiles))
    return profiles, default


def normalize_rack_types(gwl_path: Path, deck_path: Path):
    """把 A/D 行的 RackType 改成目标工作区真实耗材模板名。"""
    if str(MCP_DIR) not in sys.path:
        sys.path.insert(0, str(MCP_DIR))
    from core import nl, labware  # noqa: E402

    instances = nl.deck_names(str(deck_path))
    mapping = {}
    for inst in instances:
        if not inst.get('labware'):
            continue
        model = labware.model_for_instance(inst)
        if model:
            actual = model.get('object_name') or model.get('name')
            if actual:
                mapping[inst['name']] = actual
    notes = []
    out = []
    for line_no, line in enumerate(_read_text(gwl_path).splitlines(), 1):
        if not line or line.startswith('#'):
            out.append(line)
            continue
        fields = line.split(';')
        if fields[0] in ('A', 'D') and len(fields) >= 4:
            label = fields[1].strip().strip('"')
            actual = mapping.get(label)
            if not actual:
                raise BridgeError(
                    'normalize',
                    '工作单第 %d 行引用了台面上不存在的耗材实例：%r' % (line_no, label),
                )
            if fields[3] != actual:
                notes.append('RackType %r -> %r' % (fields[3], actual))
                fields[3] = actual
            out.append(';'.join(fields))
        else:
            out.append(line)
    return out, notes


def _validate_liquid_class(value) -> str:
    if (not isinstance(value, str) or not value.strip() or value != value.strip()
            or not value.isprintable() or ';' in value):
        raise BridgeError('config', 'liquid_class 非法：须为非空字符串、无首尾空白、可打印且不含分号')
    return value


def resolve_liquid_class(args, profile) -> str:
    """优先级：--liquid-class > profile.default_liquid_class；非法值一律拒绝。"""
    raw = getattr(args, 'liquid_class', None)
    if raw is None:
        raw = (profile or {}).get('default_liquid_class')
    if raw in (None, ''):
        return ''
    return _validate_liquid_class(raw)


def generate_worklist(text: str, deck_path: Path, run_dir: Path, liquid_class=None):
    if not liquid_class:
        raise BridgeError(
            'config',
            '未配置 default_liquid_class 且未提供 --liquid-class：拒绝回退到会触发 cLLD 的 '
            'Water Free Single，请配置关闭 cLLD 的液类')
    liquid_class = _validate_liquid_class(liquid_class)
    if str(MCP_DIR) not in sys.path:
        sys.path.insert(0, str(MCP_DIR))
    from core import expand, nl, validate, worklist  # noqa: E402

    aliases = None
    req_path = run_dir / 'request.json'
    if req_path.is_file():
        try:
            req = json.loads(_read_text(req_path))
            if isinstance(req.get('aliases'), dict) and req['aliases']:
                aliases = req['aliases']
        except Exception:
            aliases = None

    gwl = run_dir / 'nlrun.gwl'
    ir_path = run_dir / 'ir_nlrun.json'
    out_buf, err_buf = io.StringIO(), io.StringIO()
    rep = None
    try:
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            instances = nl.deck_names(str(deck_path))
            rep = nl.parse(text, instances, aliases)
            if rep.get('fatal') or not rep.get('operations'):
                raise ValueError('没有解析出操作：%s' % (rep.get('unparsed') or '未知原因'))
            proto, spec = nl.build_protocol(rep, instances)
            proto = expand.expand(proto, spec)
            vr = validate.validate(proto)
            errors = [i for i in vr.issues if i.level == 'error']
            if errors:
                raise ValueError('校验未通过：' + '; '.join(
                    '%s: %s' % (getattr(i, 'code', ''), getattr(i, 'message', str(i))) for i in errors[:5]))
            ir_path.write_text(
                json.dumps({'protocol': proto.to_dict(), 'report': rep}, ensure_ascii=False, indent=1),
                encoding='utf-8',
            )
            worklist.write_file(proto, str(gwl), liquid_class=liquid_class)
            recs, _meta = worklist.parse_file(str(gwl))
            if not any(r.kind in ('A', 'D') for r in recs):
                raise ValueError('这个协议没有 pipetting 记录（工作单只表达吸/排/丢枪头）')
    except Exception as ex:
        log = (out_buf.getvalue() + err_buf.getvalue()).strip()
        (run_dir / 'generate.log').write_text(
            (log + '\n' if log else '') + 'ERROR: ' + str(ex) + '\n', encoding='utf-8')
        raise BridgeError('generate', '工作单生成失败：%s' % ex)

    log = (out_buf.getvalue() + err_buf.getvalue()).strip()
    if log:
        (run_dir / 'generate.log').write_text(log + '\n', encoding='utf-8')
    else:
        (run_dir / 'generate.log').write_text('OK\n', encoding='utf-8')

    report = rep or {}
    summary = {
        'source': report.get('source'),
        'dest': report.get('dest'),
        'volume_ul': report.get('volume_ul'),
        'wells': report.get('wells'),
        'channels': report.get('channels'),
        'change_tips': report.get('change_tips'),
        'operations': report.get('operations') or [],
        'liquid_class': liquid_class,
    }
    return gwl, ir_path, summary


def generate_transfers_worklist(transfers_path: Path, deck_path: Path, run_dir: Path, multi_dispense: bool,
                                liquid_class=None):
    """可选结构化多通道规划：transfers JSON -> gwl_fast 优化 GWL（复用同一套预览/执行链路）。"""
    from . import gwl_fast

    gwl = run_dir / 'nlrun.gwl'
    plan = None
    try:
        raw = json.loads(_read_text(transfers_path), parse_float=Decimal)
        if not isinstance(raw, dict) or raw.keys() - {'transfers', 'tip_ul', 'max_aspirate_ul'}:
            raise ValueError('规划 JSON 只能包含 transfers / tip_ul / max_aspirate_ul')
        if liquid_class:
            _validate_liquid_class(liquid_class)
        transfers = raw.get('transfers')
        if not liquid_class and isinstance(transfers, list) and any(
                not isinstance(row, dict) or 'liquid_class' not in row for row in transfers):
            raise BridgeError(
                'config',
                '未配置 default_liquid_class 且未提供 --liquid-class：transfers 中存在未指定 '
                'liquid_class 的行，拒绝静默空液类')
        plan = gwl_fast.plan_gwl(
            transfers, tip_ul=raw.get('tip_ul', 1000),
            max_aspirate_ul=raw.get('max_aspirate_ul'), multi_dispense=bool(multi_dispense),
            default_liquid_class=liquid_class or '')
        gwl.write_text('\r\n'.join(plan['lines']) + '\r\n', encoding='utf-8', newline='')
        (run_dir / 'transfers_plan.json').write_text(
            json.dumps({key: plan[key] for key in
                        ('estimated_tips', 'transfers', 'barriers', 'min_step_ul', 'max_step_ul', 'warnings')},
                       ensure_ascii=False, indent=2),
            encoding='utf-8')
    except BridgeError as ex:
        log = 'ERROR: ' + str(ex) + '\n'
        (run_dir / 'generate.log').write_text(log, encoding='utf-8')
        raise
    except Exception as ex:
        log = 'ERROR: ' + str(ex) + '\n'
        (run_dir / 'generate.log').write_text(log, encoding='utf-8')
        raise BridgeError('generate', '多通道规划工作单生成失败：%s' % ex)
    (run_dir / 'generate.log').write_text('OK\n', encoding='utf-8')
    summary = {
        'source': None,
        'dest': None,
        'volume_ul': None,
        'wells': '',
        'channels': None,
        'change_tips': None,
        'operations': [{'op': 'transfers'}],
        'estimated_tips': plan['estimated_tips'],
        'transfers': plan['transfers'],
        'barriers': plan['barriers'],
        'min_step_ul': plan['min_step_ul'],
        'max_step_ul': plan['max_step_ul'],
        'plan_warnings': list(plan.get('warnings') or []),
        'liquid_class': liquid_class or None,
    }
    return gwl, None, summary


def _unique_run_dir(parent: Path) -> Path:
    base = time.strftime('%Y%m%d-%H%M%S')
    candidate = parent / base
    i = 2
    while candidate.exists():
        candidate = parent / ('%s-%d' % (base, i))
        i += 1
    candidate.mkdir(parents=True)
    return candidate


def _state_sequence(evidence_data: dict) -> list[str]:
    out = []
    for item in evidence_data.get('states') or []:
        if isinstance(item, dict):
            s = item.get('state')
            if s and (not out or out[-1] != s):
                out.append(str(s))
    return out


def _key_audit_lines(lines) -> list[str]:
    out = []
    for item in lines or []:
        line = str(item).strip()
        if not line:
            continue
        if re.fullmatch(r'[0-9A-Fa-f]{64,}', line):
            continue  # 审计文件末尾的签名行
        out.append(line)
    return out


def _write_sim_verified(run_dir: Path, result: dict, data: dict) -> Path:
    preview = run_dir / 'nlrun_normalized.gwl'
    payload = preview.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    inputs = data.get('inputs') if isinstance(data.get('inputs'), dict) else {}
    expected = inputs.get('gwl')
    if expected and expected != digest:
        raise BridgeError('verify', '仿真证据中的工作单哈希与归档文件不一致，拒绝签发 sim_verified.json')
    manifest = {
        'ok': True,
        'job': data.get('job') or run_dir.name,
        'text': result.get('text') or '',
        'profile': result.get('profile'),
        'method': result.get('method'),
        'gwl_sha256': digest,
        'worklist_preview': str(preview),
        'verified_at': datetime.now().astimezone().isoformat(timespec='seconds'),
        'workspace': result.get('workspace'),
        'script_name': result.get('script_name'),
        'script_guid': result.get('script_guid'),
        'verified_zero_based_stored_tips': result.get('verified_zero_based_stored_tips') is True,
    }
    carrier = result.get('carrier') or {}
    for key, src in (('deck_sha256', result.get('deck')),
                     ('method_sha256', carrier.get('method_file')),
                     ('script_sha256', carrier.get('script_file'))):
        if src and Path(src).is_file():
            manifest[key] = evidence.digest(src)
    path = run_dir / 'sim_verified.json'
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return path


def _read_sim_verified(sim_dir: Path) -> tuple[dict, Path, bytes, str]:
    manifest_path = sim_dir / 'sim_verified.json'
    if not manifest_path.is_file():
        raise BridgeError('from-sim', '找不到仿真凭证：%s' % manifest_path)
    try:
        sim = json.loads(_read_text(manifest_path))
    except Exception as exc:
        raise BridgeError('from-sim', 'sim_verified.json 解析失败：%s' % exc)
    if not isinstance(sim, dict) or sim.get('ok') is not True:
        raise BridgeError('from-sim', 'sim_verified.json 不是已通过仿真的凭证（ok != true）')
    for key in ('text', 'profile', 'method', 'gwl_sha256'):
        if not isinstance(sim.get(key), str) or not sim[key].strip():
            raise BridgeError('from-sim', 'sim_verified.json 缺少字段：%s' % key)
    preview = sim_dir / 'nlrun_normalized.gwl'
    if not preview.is_file():
        raise BridgeError('from-sim', '仿真目录缺少 nlrun_normalized.gwl：%s' % sim_dir)
    payload = preview.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    if digest != str(sim.get('gwl_sha256')).lower():
        raise BridgeError('from-sim', 'nlrun_normalized.gwl 与 sim_verified.json 的 gwl_sha256 不一致（仿真方案已变化，请重新仿真）')
    return sim, preview, payload, digest


def _verify_manifest_inputs(sim: dict, deck_path: Path | None, carrier: Carrier | None):
    pairs = (('deck_sha256', deck_path, '台面'),
             ('method_sha256', Path(carrier.method_file) if carrier else None, '载体方法'),
             ('script_sha256', Path(carrier.script_file) if carrier else None, '脚本'))
    for key, path, label in pairs:
        expected = sim.get(key)
        if not expected or path is None:
            continue
        if not path.is_file() or evidence.digest(path) != str(expected).lower():
            raise BridgeError('from-sim', '%s 自仿真后已变化（%s 不一致），请重新仿真后再上真机' % (label, key))


def _submit_gwl(run_dir: Path, timeout: int):
    from . import resident
    action = getattr(resident, 'submit_action', None)
    if callable(action):
        return action('run_gwl', timeout=timeout, job=run_dir.name)
    return resident.submit(run_dir, timeout)


TOUCHTOOLS_DIALOG_TITLE = 'TouchTools'
TOUCHTOOLS_EXPECT_TEXT = 'tips'
TOUCHTOOLS_POLL_SECONDS = 0.25
TOUCHTOOLS_JOIN_SECONDS = 2.0


def _is_resident_unavailable(exc: BaseException) -> bool:
    """仅当常驻宿主未运行/连接不上时返回 True；业务拒绝或协议错误不触发回退。"""
    if isinstance(exc, (ConnectionError, TimeoutError, FileNotFoundError)):
        return True
    if isinstance(exc, OSError):
        return True
    text = str(exc)
    return any(token in text for token in (
        '本机 API 服务未启动', 'Host unavailable', 'Host disconnected',
        'Connection refused', '拒绝连接', 'actively refused',
    ))


def _switch_mode_offline(mode: str, timeout: int) -> dict:
    """常驻宿主未运行时的回退：直接调用 switch_mode.ps1 -TargetMode <mode>。"""
    script = PKG_DIR / 'switch_mode.ps1'
    if not script.is_file():
        return {'ok': False, 'mode': mode, 'stage': 'switch-mode', 'via': 'switch_mode.ps1',
                'error': '常驻宿主未运行，且找不到回退脚本：%s' % script}
    cmd = ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
           '-File', str(script), '-TargetMode', str(mode)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8',
                              errors='replace', timeout=max(10, int(timeout)))
    except subprocess.TimeoutExpired:
        return {'ok': False, 'mode': mode, 'stage': 'switch-mode', 'via': 'switch_mode.ps1',
                'error': 'switch_mode.ps1 超时', 'returncode': None}
    except OSError as exc:
        return {'ok': False, 'mode': mode, 'stage': 'switch-mode', 'via': 'switch_mode.ps1',
                'error': '无法运行 switch_mode.ps1：%s' % exc, 'returncode': None}
    payload = {}
    raw = (proc.stdout or '').strip()
    if raw:
        for line in reversed(raw.splitlines()):
            line = line.strip()
            if not line.startswith('{'):
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                payload = parsed
                break
    ok = (proc.returncode == 0 and payload.get('ok', True) is not False
          and not payload.get('error'))
    detail = payload.get('error')
    if not ok and not detail:
        tail = (proc.stderr or proc.stdout or '').strip().splitlines()
        detail = tail[-1][-300:] if tail else 'switch_mode.ps1 退出码 %s' % proc.returncode
    out = {
        'ok': bool(ok),
        'mode': payload.get('mode') or mode,
        'stage': str(payload.get('stage') or ('done' if ok else 'switch-mode')),
        'error': None if ok else str(detail),
        'via': 'switch_mode.ps1',
        'returncode': proc.returncode,
    }
    if isinstance(payload.get('warnings'), list):
        out['warnings'] = [str(item) for item in payload['warnings']]
    return out


def _switch_mode_dispatch(mode: str, timeout: int) -> tuple[dict, str]:
    """优先常驻宿主热切；宿主未运行时回退脚本。返回 (data, via)。"""
    from . import resident
    fn = getattr(resident, 'submit_action', None)
    try:
        if not callable(fn):
            raise ConnectionError('常驻宿主未提供 submit_action')
        data = fn('switch_mode', timeout=timeout, extra={'mode': mode})
        if not isinstance(data, dict):
            raise ValueError('常驻宿主返回非对象')
        return data, 'resident'
    except BridgeError:
        raise
    except Exception as exc:
        if _is_resident_unavailable(exc):
            return _switch_mode_offline(mode, timeout), 'switch_mode.ps1'
        raise BridgeError('api', '常驻宿主切换模式调用失败：%s' % exc) from exc


def _touchtools_click(snapshot: dict) -> dict:
    pids = snapshot.get('systemsw_pids') if isinstance(snapshot, dict) else None
    if not (isinstance(pids, list) and len(pids) == 1 and type(pids[0]) is int and pids[0] > 0):
        raise ValueError('TouchTools 自动确认缺少唯一 SystemSW PID')
    return guard.invoke_click(pids[0], 'Ok', dialog_title=TOUCHTOOLS_DIALOG_TITLE)


def _watch_and_confirm_touchtools(stop_event, state, *, capture=None, clicker=None, interval=None):
    """只读轮询唯一 TouchTools 窗；仅 guard ALLOW 且正文含 tips 时点唯一 Ok 一次。

    红线、Reset/Reset all、正文不可读、按钮不唯一或任何异常都绝不点击。
    """
    capture = capture or guard.capture_snapshot
    clicker = clicker or _touchtools_click
    interval = TOUCHTOOLS_POLL_SECONDS if interval is None else interval
    state.setdefault('polls', 0)
    state.setdefault('attempts', 0)
    state.setdefault('clicked', False)
    while not stop_event.is_set():
        try:
            snapshot = capture()
            state['polls'] = int(state.get('polls') or 0) + 1
            dialogs = snapshot.get('dialogs') if isinstance(snapshot, dict) else None
            touches = ([d for d in dialogs if isinstance(d, dict)
                        and d.get('title') == TOUCHTOOLS_DIALOG_TITLE]
                       if isinstance(dialogs, list) else [])
            if len(touches) == 1:
                body = touches[0].get('body_text')
                if isinstance(body, str) and TOUCHTOOLS_EXPECT_TEXT in body.casefold():
                    state['dialog_seen'] = True
                    decision = guard.evaluate_click_policy(
                        snapshot, 'Ok', dialog_title=TOUCHTOOLS_DIALOG_TITLE,
                        expect_text=TOUCHTOOLS_EXPECT_TEXT)
                    state['decision'] = decision.get('decision')
                    state['code'] = decision.get('code')
                    if decision.get('decision') == 'ALLOW' and not decision.get('red_reasons'):
                        state['attempts'] = int(state.get('attempts') or 0) + 1
                        try:
                            clicked = clicker(snapshot)
                        except Exception as exc:
                            state['clicked'] = False
                            state['click_error'] = '%s: %s' % (type(exc).__name__, exc)
                            return
                        state['clicked'] = True
                        state['click'] = clicked
                        return
        except Exception as exc:
            state.setdefault('errors', []).append('%s: %s' % (type(exc).__name__, exc))
        if stop_event.wait(max(0.01, float(interval))):
            return


def _record_touchtools_result(result: dict, state: dict, thread) -> None:
    warnings = result.setdefault('warnings', [])
    for err in state.get('errors') or []:
        warnings.append('auto-touchtools 轮询异常：%s' % err)
    if thread is not None and thread.is_alive():
        warnings.append('auto-touchtools 后台线程未在等待时间内退出（已请求停止）')
    click = state.get('click')
    info = {
        'enabled': True,
        'clicked': bool(state.get('clicked')),
        'attempts': int(state.get('attempts') or 0),
        'polls': int(state.get('polls') or 0),
        'dialog_seen': bool(state.get('dialog_seen')),
        'decision': state.get('decision'),
        'code': state.get('code'),
    }
    if state.get('click_error'):
        info['clicked'] = False
        info['click_ok'] = False
        info['click_error'] = str(state['click_error'])
        warnings.append('auto-touchtools 点击 Ok 异常：%s' % state['click_error'])
    elif isinstance(click, dict):
        info['click_ok'] = bool(click.get('ok'))
        info['invoked'] = bool(click.get('invoked', click.get('ok')))
        if click.get('error'):
            info['click_error'] = str(click['error'])
        if not info['click_ok']:
            warnings.append('auto-touchtools 点击 Ok 未成功：%s' % (click.get('error') or '未知原因'))
    elif state.get('clicked'):
        info['click_ok'] = False
        warnings.append('auto-touchtools 点击 Ok 返回非对象结果')
    result['auto_touchtools_click'] = info


def _submit_with_touchtools_watch(args, result: dict, submit_fn):
    """提交期间后台监听 TouchTools 确认窗；返回后立即触发 Event 优雅退出。"""
    if not getattr(args, 'auto_touchtools_ok', False) or getattr(args, 'dry_run', False):
        return submit_fn()
    stop = threading.Event()
    state: dict = {}
    thread = None
    try:
        thread = threading.Thread(target=_watch_and_confirm_touchtools, args=(stop, state),
                                  name='touchtools-watch', daemon=True)
        thread.start()
    except Exception as exc:
        state.setdefault('errors', []).append('%s: %s' % (type(exc).__name__, exc))
        thread = None
    try:
        return submit_fn()
    finally:
        stop.set()
        if thread is not None:
            try:
                thread.join(timeout=TOUCHTOOLS_JOIN_SECONDS)
            except Exception as exc:
                state.setdefault('errors', []).append('%s: %s' % (type(exc).__name__, exc))
        _record_touchtools_result(result, state, thread)


def _start_simulator(log_path: Path, timeout: int) -> dict:
    script = PKG_DIR / 'ensure_sim.ps1'
    if not script.is_file():
        return {'ok': False, 'error': '找不到 ensure_sim.ps1', 'returncode': None, 'log': ''}
    log_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
           '-File', str(script), '-LogPath', str(log_path), '-TimeoutSec', str(int(timeout))]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=timeout + 30)
    except subprocess.TimeoutExpired:
        log = _read_text(log_path) if log_path.is_file() else ''
        return {'ok': False, 'error': 'ensure_sim 超时', 'returncode': None, 'log': log}
    except OSError as exc:
        return {'ok': False, 'error': '无法运行 PowerShell：%s' % exc, 'returncode': None, 'log': ''}
    log = _read_text(log_path) if log_path.is_file() else ''
    ok = proc.returncode == 0
    err = None
    if not ok:
        tail = (proc.stderr or proc.stdout or log).strip().splitlines()
        err = tail[-1] if tail else ('ensure_sim 退出码 %d' % proc.returncode)
    return {'ok': ok, 'error': err, 'returncode': proc.returncode, 'log': log,
            'stdout': (proc.stdout or '')[-2000:], 'stderr': (proc.stderr or '')[-2000:]}


def _apply_run_data(result: dict, data: dict):
    result['run'] = {key: data.get(key) for key in evidence.RUN_FIELDS}
    result['run'].update({key: data[key] for key in evidence.OPTIONAL_RUN_FIELDS if key in data})
    result['run'].update(states=data.get('states') or [], dialogs=data.get('dialogs') or [])
    result['audit_lines'] = _key_audit_lines(data.get('audit_new_lines') or [])
    result['state_sequence'] = _state_sequence(data)
    result['audit_file'] = data.get('audit_file')


def _default_summary_text(result: dict) -> str:
    if not result.get('ok'):
        reason = result.get('error') or '未知错误'
        return '失败（阶段=%s）：%s' % (result.get('stage'), reason)
    summary = result.get('summary') or {}
    if summary.get('source') and summary.get('dest'):
        return '解析并执行 %s -> %s | %s µL | 孔位 %s | %s 通道' % (
            summary.get('source'), summary.get('dest'), summary.get('volume_ul'),
            summary.get('wells'), summary.get('channels'))
    ops = [str(op.get('op')) for op in (summary.get('operations') or []) if isinstance(op, dict)]
    if ops:
        return '操作: %s' % ', '.join(ops)
    if result.get('action_result'):
        return '动作结果已返回'
    return '完成'


def _finalize(result: dict, as_json: bool, action: str, started: float, next_hint: str):
    summary_text = result.pop('feedback_summary', None) or _default_summary_text(result)
    result['feedback'] = {
        'action': action,
        'mode': result.get('mode'),
        'ok': bool(result.get('ok')),
        'stage': result.get('stage'),
        'elapsed_ms': round((time.perf_counter() - started) * 1000.0, 1),
        'summary': summary_text,
        'warnings': list(result.get('warnings') or []),
        'next_hint': next_hint,
    }
    _emit(result, as_json)


def _emit(result: dict, as_json: bool):
    run_dir = result.get('run_dir')
    if run_dir:
        try:
            (Path(run_dir) / 'result.json').write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError as exc:
            result.update(ok=False, stage='archive', error=f'结果归档失败，请核对本轮记录，禁止重发。{exc}')
            if isinstance(result.get('feedback'), dict):
                result['feedback'].update(ok=False, stage='archive',
                                          summary='结果归档失败：%s' % exc)
    if as_json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        _print_human(result)


def _print_human(result: dict) -> None:
    fb = result.get('feedback') or {}
    head = '成功' if result.get('ok') else '失败'
    print('%s | 动作=%s 模式=%s 阶段=%s 耗时=%.1f ms' % (
        head, fb.get('action'), fb.get('mode'), fb.get('stage'), float(fb.get('elapsed_ms') or 0)))
    if result.get('text') and str(result.get('text')) != '':
        print('输入:', result.get('text'))
    summary = result.get('summary') or {}
    if result.get('ok') and summary.get('source') and summary.get('dest'):
        print('理解: %s -> %s | %s µL | 孔位 %s | %s 通道' % (
            summary.get('source'), summary.get('dest'),
            summary.get('volume_ul'), summary.get('wells'), summary.get('channels')))
    if fb.get('summary'):
        print('结果:', fb.get('summary'))
    if result.get('profile') or result.get('method') or result.get('mode'):
        print('配置: profile=%s method=%s mode=%s' % (
            result.get('profile'), result.get('method'), result.get('mode')))
    if result.get('dry_run'):
        if result.get('worklist_preview'):
            print('工作单预览:', result.get('worklist_preview'))
        print('dry-run：没有写载体工作单路径，也没有启动 FluentControl。')
    lines = result.get('worklist_lines') or []
    if lines and not result.get('dry_run'):
        for line in lines[:12]:
            print('  ' + line)
        if len(lines) > 12:
            print('  ...（共 %d 行，完整内容见预览文件）' % len(lines))
    if not result.get('dry_run'):
        run = result.get('run') or {}
        if run.get('run_finished'):
            warns = '（有警告）' if run.get('run_finished_with_warnings') else ''
            print('运行: 成功%s | 最终状态 %s' % (warns, run.get('final_state')))
            seq = result.get('state_sequence') or []
            if seq:
                print('状态: %s' % ' -> '.join(seq))
        elif result.get('ok') and result.get('action_result'):
            pass
        elif result.get('error'):
            print('原因:', result.get('error'))
    if result.get('evidence'):
        print('证据:', result.get('evidence'))
    tt = result.get('auto_touchtools_click')
    if isinstance(tt, dict) and tt.get('enabled'):
        print('TouchTools 自动确认: clicked=%s attempts=%s decision=%s' % (
            tt.get('clicked'), tt.get('attempts'), tt.get('decision')))
    if result.get('sim_verified'):
        print('仿真凭证:', result.get('sim_verified'))
    if result.get('start_log'):
        print('启动日志:', result.get('start_log'))
    if result.get('run_dir'):
        print('运行目录:', result.get('run_dir'))
    for w in result.get('warnings') or []:
        print('提示:', w)
    if fb.get('next_hint'):
        print('下一步:', fb.get('next_hint'))


def build_parser() -> argparse.ArgumentParser:
    epilog = ('示例: python tools/fluent_run.py "从墨水槽取 100 µL 到 96孔板的 A1，8 通道" --mode sim --json\n'
              '      python tools/fluent_run.py --from-sim <sim_run_dir> --mode real --json\n'
              '      python tools/fluent_run.py --run-method Demo_Return_Plate --mode sim --json\n'
              '      python tools/fluent_run.py --switch-mode sim --json\n'
              '      python tools/fluent_run.py --status --json')
    ap = argparse.ArgumentParser(
        description='纯自然语言 / 结构化规划 -> FluentControl 工作单 -> 仿真验证 -> 真机执行。',
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument('text', nargs='?', help='受控句式的一句中文（或配合 --transfers/--from-sim/--run-method）')
    ap.add_argument('--profile', help='台面 profile 名称（默认取 profiles.json/local 中的 default）')
    ap.add_argument('--deck', help='覆盖 profile 里的台面 JSON 路径')
    ap.add_argument('--method', help='覆盖 profile 里的载体方法名')
    ap.add_argument('--mode', choices=['sim', 'real'], help='执行模式：须显式指定 sim 或 real（--from-sim 省略时默认 real）')
    ap.add_argument('--dry-run', action='store_true', help='只生成并校验工作单，不动 FluentControl')
    ap.add_argument('--no-start', action='store_true', help='兼容旧参数，API 服务始终不自动启动 FluentControl')
    ap.add_argument('--json', action='store_true', help='只向 stdout 输出一个 JSON 结果（过程信息走 stderr）')
    ap.add_argument('--timeout', type=int, default=300, help='本轮 API/启动流程总超时时间（秒，默认 300）')
    ap.add_argument('--out-dir', default=str(DEFAULT_OUT_DIR), help='每次运行的证据目录根')
    ap.add_argument('--list-profiles', action='store_true', help='列出可用 profile 后退出')
    # 一键仿真与设备操控
    ap.add_argument('--start-sim', action='store_true', help='一键拉起仿真器（SystemSW -sim）并等待进入 EditMode')
    ap.add_argument('--status', action='store_true', help='查询 FluentControl 当前状态（经常驻宿主）')
    ap.add_argument('--list-methods', action='store_true', help='列出 FluentControl 现有方法（经常驻宿主）')
    ap.add_argument('--pause', action='store_true', help='暂停当前运行（经常驻宿主）')
    ap.add_argument('--resume', action='store_true', help='恢复当前运行（经常驻宿主）')
    ap.add_argument('--stop', action='store_true', help='停止当前运行（经常驻宿主）')
    ap.add_argument('--clear-pending', action='store_true', help='清理待处理状态（经常驻宿主，先核对账本）')
    ap.add_argument('--switch-mode', choices=['sim', 'real'], metavar='sim|real',
                    help='免重启热切 Instrument Mode（优先常驻宿主，宿主未运行回退 switch_mode.ps1）')
    ap.add_argument('--auto-touchtools-ok', action='store_true',
                    help='非 dry-run 执行期间自动确认唯一 TouchTools Ok（仅正文含 tips 且 guard ALLOW 时点一次）')
    # 直接运行无 GWL 方法
    ap.add_argument('--run-method', metavar='METHOD', help='不生成 GWL，直接经常驻宿主运行现成方法（支持 --mode sim|real）')
    # 仿真凭证复用
    ap.add_argument('--from-sim', metavar='SIM_DIR', help='复用 sim_verified.json + nlrun_normalized.gwl 上真机（默认 --mode real）')
    # 可选结构化多通道规划
    ap.add_argument('--transfers', metavar='JSON', help='transfers JSON 规划（gwl_fast 优化 GWL），复用预览/仿真/真机链路')
    ap.add_argument('--multi-dispense', action='store_true', help='配合 --transfers：仅对可清洗的清水目标启用多排')
    ap.add_argument('--liquid-class', metavar='CLASS',
                    help='覆盖 profile 的 default_liquid_class，仅用于生成工作单（非导电吸头须指定关闭 cLLD 的液类）')
    return ap


def _action_from_args(args) -> str | None:
    using = []
    if args.text:
        using.append('text')
    for attr, name in ACTION_FLAGS:
        if getattr(args, attr, None):
            using.append(name)
    if len(using) > 1:
        raise SystemExit('一次只能指定一种动作：%s' % ', '.join(using))
    return using[0] if using else None


def _mode_tag(value):
    if value in ('sim', 'real'):
        return value
    fn = getattr(evidence, 'parse_mode', None)
    if callable(fn):
        try:
            mode = fn(value)
            if mode in ('sim', 'real'):
                return mode
        except (TypeError, ValueError):
            pass
    return None


def _control_summary(action: str, data: dict) -> str:
    if action == 'status':
        bits = []
        for key in ('state', 'mode', 'instrument_mode_ui', 'pid', 'method'):
            if data.get(key) not in (None, ''):
                bits.append('%s=%s' % (key, data.get(key)))
        return '状态: ' + (' '.join(bits) if bits else '已返回')
    if action == 'list_methods':
        methods = data.get('methods') if isinstance(data.get('methods'), list) else []
        return '共 %d 个方法' % len(methods)
    labels = {'pause': '已提交暂停', 'resume': '已提交恢复', 'stop': '已提交停止',
              'clear_pending': '已清理待处理状态'}
    return labels.get(action, action)


def _control_hint(action: str, ok: bool) -> str:
    if not ok:
        return '先 --status 核对设备状态与账本，禁止自动重发。'
    return {
        'status': '按当前 mode 选择 --mode sim 或 --mode real 提交方案。',
        'list_methods': '可用 --run-method <名称> --mode sim|real --json 直接运行。',
        'pause': '确认状态后用 --resume 恢复。',
        'resume': '用 --status 跟踪运行状态。',
        'stop': '用 --status 核对状态与账本后再决定下一步；禁止自动重发。',
        'clear_pending': '确认无运行后再继续；不要重复提交同一 job。',
    }.get(action, '')


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass
    started = time.perf_counter()
    ap = build_parser()
    args = ap.parse_args(argv)

    def say(msg: str):
        print(msg, file=sys.stderr if args.json else sys.stdout)

    # 先处理 profile 列表，此时不需要 text。
    if args.list_profiles:
        try:
            profiles, default = load_profiles()
        except BridgeError as ex:
            print('失败: %s' % ex, file=sys.stderr)
            return 2
        for name, p in profiles.items():
            mark = '*' if name == default else ' '
            print('%s %-10s %s' % (mark, name, (p or {}).get('description', '')))
            print('            deck=%s' % (p or {}).get('deck'))
            print('            method=%s mode=%s' % ((p or {}).get('method'), (p or {}).get('mode', 'sim')))
            print('            default_liquid_class=%s' % (
                (p or {}).get('default_liquid_class') or '(未配置，生成工作单必须用 --liquid-class 指定)'))
        return 0

    try:
        action = _action_from_args(args)
    except SystemExit as exc:
        ap.error(str(exc))
    if action is None:
        ap.error('缺少中文指令或动作参数；如果只想看 profile，用 --list-profiles。')

    result = {
        'ok': False,
        'action': action,
        'dry_run': bool(args.dry_run),
        'stage': 'init',
        'error': None,
        'profile': None,
        'mode': None,
        'method': None,
        'workspace': None,
        'deck': None,
        'text': args.text if action == 'text' else None,
        'worklist_target': None,
        'worklist_preview': None,
        'worklist_lines': [],
        'run_dir': None,
        'request': None,
        'evidence': None,
        'start_log': None,
        'summary': {},
        'audit_lines': [],
        'state_sequence': [],
        'run': {},
        'warnings': [],
        'feedback': {},
        'sim_verified': None,
        'from_sim': None,
        'action_result': None,
        'carrier': None,
        'start_returncode': None,
        'auto_touchtools_click': None,
    }

    # ---- 免重启热切 sim/real ----
    if action == 'switch_mode':
        target = args.switch_mode
        result['mode'] = target
        try:
            data, via = _switch_mode_dispatch(target, args.timeout)
            if not isinstance(data, dict):
                data = {'ok': False, 'error': '切换模式返回非对象'}
            if via == 'resident' and not isinstance(data.get('mode'), str):
                data['mode'] = target
            ok = bool(data.get('ok')) and not data.get('error')
            result.update(
                ok=ok,
                stage=str(data.get('stage') or ('done' if ok else 'switch-mode')),
                error=None if ok else str(data.get('error') or '切换模式失败'),
                action_result=data,
                mode=_mode_tag(data.get('mode')) or target,
            )
            if isinstance(data.get('warnings'), list):
                result['warnings'].extend(str(w) for w in data['warnings'])
            label = '仿真' if target == 'sim' else '真机'
            if ok:
                result['feedback_summary'] = '已热切换到%s模式（免重启，via=%s）' % (label, via)
                hint = '先 --status --json 核对 Instrument Mode 与请求模式一致，再提交方案。'
            else:
                result['feedback_summary'] = '切换%s模式失败：%s' % (label, result['error'])
                hint = '先 --status --json 核对 Instrument Mode 与设备状态；不要盲重试或重启 FluentControl。'
            _finalize(result, args.json, action, started, hint)
            return 0 if ok else 1
        except BridgeError as ex:
            result.update(ok=False, stage=ex.stage, error=str(ex))
            result['feedback_summary'] = '切换模式失败：%s' % ex
            _finalize(result, args.json, action, started,
                      '先 --status --json 核对 Instrument Mode 与常驻宿主；不要盲重试。')
            return 2
        except Exception as ex:
            result.update(ok=False, stage='internal', error='%s: %s' % (type(ex).__name__, ex))
            result['feedback_summary'] = '切换模式失败：%s' % ex
            _finalize(result, args.json, action, started,
                      '查看错误与日志后重试；不要盲重试或重启 FluentControl。')
            return 3

    # ---- 设备控制 / 一键启仿真（不需要 profile / 不产生 run_dir） ----
    if action in CONTROL_ACTIONS or action == 'start_sim':
        try:
            if action == 'start_sim':
                log_path = Path(args.out_dir) / 'start_sim.log'
                timeout = max(10, int(args.timeout or 180))
                data = _start_simulator(log_path, timeout)
                ok = bool(data.get('ok'))
                result.update(ok=ok, stage='done' if ok else 'start-sim',
                              error=None if ok else (data.get('error') or 'ensure_sim.ps1 未成功进入仿真 EditMode'),
                              start_log=str(log_path), start_returncode=data.get('returncode'),
                              action_result=data, mode='sim')
                result['feedback_summary'] = ('仿真器已就绪（Simulated / EditMode）' if ok else '仿真器启动失败')
                hint = ('可用: python tools/fluent_run.py --status --json 核对状态；随后 --mode sim 提交方案。'
                        if ok else '查看 start_log；先确认 SystemSW 进程与窗口状态，不要重复盲点。')
                _finalize(result, args.json, action, started, hint)
                return 0 if ok else 1
            from . import resident
            fn = getattr(resident, 'submit_action', None)
            if not callable(fn):
                raise BridgeError('api', '常驻宿主未提供 submit_action（请重启新版 tools/fluent_host.py）')
            try:
                data = fn(action, timeout=args.timeout)
            except (OSError, ValueError, TypeError, KeyError, csv.Error) as exc:
                raise BridgeError('api', '常驻宿主调用失败：%s' % exc)
            if not isinstance(data, dict):
                data = {'ok': False, 'error': '常驻宿主返回非对象', 'raw': data}
            ok = bool(data.get('ok', not data.get('error'))) and not data.get('error')
            result.update(ok=ok, stage=str(data.get('stage') or ('done' if ok else action)),
                          error=None if ok else str(data.get('error') or '常驻操作失败'),
                          action_result=data,
                          mode=_mode_tag(data.get('mode')) or _mode_tag(data.get('instrument_mode_ui'))
                          or result.get('mode'),
                          method=data.get('method') or result.get('method'))
            if isinstance(data.get('summary'), dict):
                result['summary'] = data['summary']
            result['feedback_summary'] = _control_summary(action, data)
            _finalize(result, args.json, action, started, _control_hint(action, ok))
            return 0 if ok else 1
        except BridgeError as ex:
            result.update(ok=False, stage=ex.stage, error=str(ex))
            result['feedback_summary'] = '失败：%s' % ex
            _finalize(result, args.json, action, started, '核对常驻服务与设备状态后再试；不要自动重发。')
            return 2
        except Exception as ex:  # 保底：不让 CLI 直接吐 traceback
            result.update(ok=False, stage='internal', error='%s: %s' % (type(ex).__name__, ex))
            result['feedback_summary'] = '失败：%s' % ex
            _finalize(result, args.json, action, started, '查看错误与日志后重试；不要自动重发。')
            return 3

    run_dir = None
    try:
        if args.liquid_class is not None and action in ('run_method', 'from_sim'):
            if action == 'from_sim':
                raise BridgeError('args', '--from-sim 复用已仿真字节，不接受 --liquid-class；改液类须重新仿真')
            raise BridgeError('args', '--run-method 不生成工作单，不接受 --liquid-class')
        # ---- profile / 模式解析 ----
        profiles = {}
        default_name = None
        try:
            profiles, default_name = load_profiles()
        except BridgeError:
            if action != 'run_method':
                raise
            if args.profile:
                raise

        if action == 'from_sim':
            sim_dir = Path(args.from_sim)
            if not sim_dir.is_absolute():
                sim_dir = (Path.cwd() / sim_dir).resolve()
            sim, sim_preview, sim_payload, sim_sha = _read_sim_verified(sim_dir)
            result['from_sim'] = str(sim_dir)
            result['sim_verified'] = str(sim_dir / 'sim_verified.json')
            result['text'] = sim['text']
            if args.profile and args.profile != sim['profile']:
                raise BridgeError('from-sim', 'profile %r 与仿真凭证 %r 不一致' % (args.profile, sim['profile']))
            pname = args.profile or sim['profile'] or default_name
            if not pname or pname not in profiles:
                raise BridgeError('config', 'profile %r 不存在；可用：%s' % (pname, ', '.join(profiles)))
            profile = profiles[pname] or {}
            if args.method and args.method != sim['method']:
                raise BridgeError('from-sim', 'method %r 与仿真凭证 %r 不一致' % (args.method, sim['method']))
            method = sim['method']
            if profile.get('method') and profile.get('method') != method:
                raise BridgeError('from-sim', 'profile 的 method %r 与仿真凭证 %r 不一致' % (profile.get('method'), method))
            mode = args.mode or 'real'
            deck_raw = args.deck or profile.get('deck')
        else:
            pname = args.profile or default_name
            if pname is None:
                if action == 'run_method':
                    profile = {}
                else:
                    raise BridgeError('config', '尚未配置 profile，请复制 profiles.example.json 为 profiles.local.json')
            elif pname not in profiles:
                raise BridgeError('config', 'profile %r 不存在；可用：%s' % (pname, ', '.join(profiles)))
            else:
                profile = profiles[pname] or {}
            deck_raw = args.deck or profile.get('deck')
            if action == 'run_method':
                method = args.run_method
            else:
                method = args.method or profile.get('method')
            if args.mode:
                mode = args.mode
            elif args.dry_run:
                mode = profile.get('mode') or 'sim'
            else:
                raise BridgeError('mode', '执行须显式指定 --mode sim 或 --mode real。')
            sim_dir = sim = sim_preview = sim_payload = None

        if action != 'run_method':
            if not method:
                raise BridgeError('config', 'profile %r 没有 method' % pname)
            if not deck_raw:
                raise BridgeError('config', 'profile %r 没有 deck 路径' % pname)

        # aliases 校验（仅 profile 自定义别名）
        aliases = profile.get('aliases')
        if aliases is not None and not isinstance(aliases, dict):
            raise BridgeError('config', 'profile %r 的 aliases 必须是对象（{"别名": "台面实例名"}）' % pname)

        deck_path = None
        deck_data = {}
        if deck_raw:
            deck_path = Path(deck_raw)
            if not deck_path.is_absolute():
                deck_path = (ROOT / deck_path).resolve()
            if action != 'run_method' or deck_path.is_file():
                if not deck_path.is_file():
                    raise BridgeError('config', '台面 JSON 不存在：%s' % deck_path)
                try:
                    deck_data = json.loads(_read_text(deck_path))
                except Exception as ex:
                    raise BridgeError('config', '台面 JSON 解析失败：%s' % ex)

        # ---- 直接运行无 GWL 方法 ----
        if action == 'run_method':
            if not isinstance(method, str) or not method.strip():
                raise BridgeError('args', '--run-method 需要非空的方法名')
            pname = pname or ''
            deck_value = str(deck_path) if deck_path else ''
            verified_tips = (profile or {}).get('verified_zero_based_stored_tips') is True
            run_dir = _unique_run_dir(Path(args.out_dir))
            result.update(run_dir=str(run_dir), profile=pname, method=method, mode=mode,
                          deck=deck_value, workspace='', script_name=None, script_guid=None,
                          request=str(run_dir / 'request.json'),
                          text='--run-method %s' % method,
                          verified_zero_based_stored_tips=verified_tips)
            request = {
                'job': run_dir.name,
                'created_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
                'action': 'run_method',
                'text': result['text'],
                'profile': pname,
                'deck': deck_value,
                'workspace': '',
                'worklist_target': None,
                'carrier': {},
                'method': method,
                'mode': mode,
                'verified_zero_based_stored_tips': verified_tips,
                'dry_run': bool(args.dry_run),
            }
            (run_dir / 'request.json').write_text(
                json.dumps(request, ensure_ascii=False, indent=2), encoding='utf-8')
            if args.dry_run:
                result.update(ok=True, stage='dry-run', error=None)
                result['feedback_summary'] = 'dry-run：准备直接运行方法 %s（%s）' % (method, mode)
                _finalize(result, args.json, action, started,
                          '去掉 --dry-run 后执行: python tools/fluent_run.py --run-method %s --mode %s --json'
                          % (method, mode))
                return 0
            say('[1/2] 提交给本机常驻宿主直接运行方法...')
            from . import resident
            fn = getattr(resident, 'submit_action', None)
            if not callable(fn):
                raise BridgeError('api', '常驻宿主未提供 submit_action，无法直接运行方法（请重启新版 tools/fluent_host.py）')
            extra = {'method': method, 'mode': mode, 'profile': pname,
                     'deck': deck_value}
            try:
                data = _submit_with_touchtools_watch(
                    args, result,
                    lambda: fn('run_method', timeout=args.timeout, job=run_dir.name, extra=extra))
            except (OSError, ValueError, TypeError, KeyError, csv.Error) as exc:
                raise BridgeError('api', '未获得有效回执，请核对本轮记录，禁止自动重发。%s' % exc)
            if not isinstance(data, dict):
                raise BridgeError('api', '常驻宿主返回非对象，请核对本轮记录，禁止自动重发。')
            say('[2/2] 读取本轮状态和审计...')
            result['action_result'] = data
            if data.get('evidence') or (run_dir / 'evidence.json').is_file():
                result['evidence'] = str(data.get('evidence') or (run_dir / 'evidence.json'))
            _apply_run_data(result, data)
            if data.get('ok') is True and data.get('error') in (None, ''):
                result.update(ok=True, stage='done', error=None)
                result['feedback_summary'] = '方法 %s 已在 %s 模式运行完成' % (method, mode)
                hint = '核对运行结果与证据；真机请按实验流程确认实物。'
                _finalize(result, args.json, action, started, hint)
                return 0
            result.update(ok=False, stage=str(data.get('stage') or 'run'),
                          error=str(data.get('error') or 'FluentControl 方法运行未成功'))
            result['feedback_summary'] = '方法 %s 未成功：%s' % (method, result['error'])
            _finalize(result, args.json, action, started,
                      '先 --status 核对设备状态与账本，再决定下一步；禁止自动重发。')
            return 1

        # ---- 载体验证 ----
        carrier = discover_carrier(method)
        notes = validate_carrier(carrier, deck_data)
        notes.extend(check_binding(carrier, profile, required=not args.dry_run))
        carrier_info = {
            'method_file': carrier.method_file,
            'script_file': carrier.script_file,
            'script_guid': carrier.script_guid,
            'script_name': carrier.script_name,
            'use_legacy_gwl': carrier.use_legacy,
            'has_load_worklist': carrier.has_load,
            'has_execute_worklist': carrier.has_execute,
        }
        result.update(profile=pname, method=method, mode=mode, deck=str(deck_path),
                      workspace=carrier.workspace_name, script_name=carrier.script_name,
                      script_guid=carrier.script_guid, warnings=notes, carrier=carrier_info,
                      verified_zero_based_stored_tips=profile.get('verified_zero_based_stored_tips') is True)
        liquid_class = '' if action == 'from_sim' else resolve_liquid_class(args, profile)
        target = Path(carrier.worklist_path)

        if action == 'from_sim':
            _verify_manifest_inputs(sim, deck_path, carrier)
            if sim.get('workspace') and carrier.workspace_name and sim['workspace'] != carrier.workspace_name:
                raise BridgeError('from-sim', '工作区 %r 与仿真凭证 %r 不一致' % (
                    carrier.workspace_name, sim['workspace']))
            if sim.get('script_guid') and str(sim['script_guid']).casefold() != carrier.script_guid.casefold():
                raise BridgeError('from-sim', '脚本 GUID 与仿真凭证不一致')
            if sim.get('script_name') and sim['script_name'] != carrier.script_name:
                raise BridgeError('from-sim', '脚本名与仿真凭证不一致')
            if sim.get('method') != method:
                raise BridgeError('from-sim', '方法名与仿真凭证不一致')
            if 'verified_zero_based_stored_tips' in sim and (
                    bool(sim.get('verified_zero_based_stored_tips'))
                    != bool(profile.get('verified_zero_based_stored_tips'))):
                raise BridgeError('from-sim', 'profile 的弹窗回答策略（verified_zero_based_stored_tips）自仿真后已变化，请重新仿真')

        run_dir = _unique_run_dir(Path(args.out_dir))
        result['run_dir'] = str(run_dir)
        result['request'] = str(run_dir / 'request.json')
        result['worklist_preview'] = str(run_dir / 'nlrun_normalized.gwl')
        result['worklist_target'] = str(target)
        if action == 'from_sim':
            request_text = sim['text']
        elif action == 'transfers':
            request_text = '--transfers %s' % Path(args.transfers)
            result['text'] = request_text
        else:
            request_text = args.text
        request = {
            'job': run_dir.name,
            'verified_zero_based_stored_tips': profile.get('verified_zero_based_stored_tips') is True,
            'created_at': time.strftime('%Y-%m-%dT%H:%M:%S'),
            'action': action,
            'text': request_text,
            'profile': pname,
            'deck': str(deck_path),
            'method': method,
            'mode': mode,
            'workspace': carrier.workspace_name,
            'worklist_target': str(target),
            'dry_run': bool(args.dry_run),
            'aliases': aliases if isinstance(aliases, dict) else {},
            'carrier': carrier_info,
            'liquid_class': liquid_class or None,
        }
        if action == 'from_sim':
            request['sim_source'] = str(sim_dir)
            request['sim_job'] = sim.get('job')
        (run_dir / 'request.json').write_text(
            json.dumps(request, ensure_ascii=False, indent=2), encoding='utf-8')

        preview = run_dir / 'nlrun_normalized.gwl'
        if action == 'from_sim':
            # 复用已通过仿真的工作单字节，绝不重新解析，避免仿真/真机偏差
            (run_dir / 'nlrun_normalized.gwl').write_bytes(sim_payload)
            result['worklist_lines'] = sim_payload.decode('utf-8', errors='replace').splitlines()
            sim_result_path = sim_dir / 'result.json'
            if sim_result_path.is_file():
                try:
                    sim_result = json.loads(_read_text(sim_result_path))
                    if isinstance(sim_result.get('summary'), dict):
                        result['summary'] = sim_result['summary']
                except Exception:
                    pass
            norm_lines, notes = result['worklist_lines'], []
            say('[1/3] 复用已通过仿真的工作单（哈希已核验）...')
        else:
            say('[1/3] 生成工作单...')
            if action == 'transfers':
                transfers_path = Path(args.transfers)
                if not transfers_path.is_file():
                    raise BridgeError('config', 'transfers JSON 不存在：%s' % transfers_path)
                gwl, ir_path, summary = generate_transfers_worklist(
                    transfers_path, deck_path, run_dir, args.multi_dispense, liquid_class=liquid_class)
                plan_warnings = summary.pop('plan_warnings', []) or []
                result['warnings'].extend(plan_warnings)
            else:
                gwl, ir_path, summary = generate_worklist(
                    args.text, deck_path, run_dir, liquid_class=liquid_class)
            result['summary'] = summary
            norm_lines, notes = normalize_rack_types(gwl, deck_path)
            result['warnings'].extend(notes)
            preview.write_text('\n'.join(norm_lines) + '\n', encoding='utf-8', newline='\n')
            result['worklist_lines'] = norm_lines
        from .session import fingerprint, save
        save(run_dir / 'inputs.json', fingerprint(request, preview))

        if args.dry_run:
            result.update(ok=True, stage='dry-run', error=None)
            result['feedback_summary'] = 'dry-run 工作单已生成并校验（%s）' % mode
            _finalize(result, args.json, action, started,
                      '用同一方案加 --mode sim --json 提交仿真（先确认 tools/fluent_host.py 已启动）。')
            return 0

        say('[2/3] 提交给本机常驻 V2 %s 服务...' % ('真机' if mode == 'real' else '仿真'))
        evidence_path = run_dir / 'evidence.json'
        try:
            data = _submit_with_touchtools_watch(
                args, result, lambda: _submit_gwl(run_dir, args.timeout))
        except (OSError, ValueError, TypeError, KeyError, csv.Error) as exc:
            raise BridgeError('api', '未获得有效回执，请核对本轮记录，禁止自动重发。%s' % exc)
        if not isinstance(data, dict):
            raise BridgeError('api', '常驻宿主返回非对象，请核对本轮记录，禁止自动重发。')
        say('[3/3] 读取本轮状态和审计...')
        result['evidence'] = str(evidence_path)
        _apply_run_data(result, data)

        run_ok = data.get('ok') is True
        if data.get('audit_verified') is False:
            run_ok = False
        if mode == 'sim' and data.get('audit_verified') is not True:
            run_ok = False
        if run_ok:
            result.update(ok=True, stage='done', error=None)
            if mode == 'sim':
                manifest_path = _write_sim_verified(run_dir, result, data)
                result['sim_verified'] = str(manifest_path)
                result['feedback_summary'] = '仿真运行完成并通过审计，已签发 sim_verified.json'
                hint = '可执行: python tools/fluent_run.py --from-sim %s --mode real --json' % run_dir
            else:
                result['feedback_summary'] = '真机运行完成并通过审计'
                hint = '核对实物与证据记录；如需清理/回板可用 --run-method 或 --status。'
            _finalize(result, args.json, action, started, hint)
            return 0
        result.update(
            ok=False,
            stage=str(data.get('stage') or 'run'),
            error=str(data.get('error') or 'FluentControl 运行未成功'),
        )
        result['feedback_summary'] = '运行未成功：%s' % result['error']
        _finalize(result, args.json, action, started,
                  '先 --status 核对状态与账本，再决定下一步；禁止自动重发。')
        return 1
    except BridgeError as ex:
        result.update(ok=False, stage=ex.stage, error=str(ex))
        result['feedback_summary'] = '失败（%s）：%s' % (ex.stage, ex)
        _finalize(result, args.json, action, started,
                  '根据错误提示修正输入或配置后重试；禁止自动重发同一任务。')
        return 2
    except Exception as ex:  # 保底：不让 CLI 直接吐 traceback
        result.update(ok=False, stage='internal', error='%s: %s' % (type(ex).__name__, ex))
        result['feedback_summary'] = '内部错误：%s: %s' % (type(ex).__name__, ex)
        _finalize(result, args.json, action, started, '查看错误与运行目录后重试；禁止自动重发。')
        return 3


if __name__ == '__main__':
    raise SystemExit(main())
