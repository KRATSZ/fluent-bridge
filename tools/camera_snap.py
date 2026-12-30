# -*- coding: utf-8 -*-
"""双摄一键拍静帧（只读单帧，脱敏通用）。

用法（根目录执行）:
    python tools/camera_snap.py --zoom --json
    python tools/camera_snap.py --local --zoom --json
    python tools/camera_snap.py --config tools/camera.local.json --ssh-host <host> --out-dir out/camera_check --json

配置默认读取 tools/camera.local.json（复制 tools/camera.example.json 后填写真实设备；
`*.local.json` 已被 .gitignore 忽略）。抓帧仅执行 ffmpeg `-frames:v 1 -q:v 2` 拍一张静帧，
不启动后台常驻进程；远端抓帧经 ssh 调远端 ffmpeg，再用 scp 拉回本地，并尽力清理远端临时帧。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DEFAULT_CONFIG_PATH = HERE / 'camera.local.json'
EXAMPLE_CONFIG_PATH = HERE / 'camera.example.json'
DEFAULT_OUT_DIR = 'out/camera_check'
DEFAULT_VIDEO_SIZE = '1920x1080'
DEFAULT_CAMERAS = 'cam1,cam2'
COMMAND_TIMEOUT_SEC = 60


class CameraError(RuntimeError):
    pass


def load_config(path=None) -> dict:
    cfg_path = Path(path) if path else DEFAULT_CONFIG_PATH
    if not cfg_path.is_absolute():
        cfg_path = (Path.cwd() / cfg_path).resolve()
    if not cfg_path.is_file():
        if path is None:
            raise CameraError('找不到配置文件 %s；请复制 %s 为 camera.local.json 并填写真实设备。'
                              % (cfg_path, EXAMPLE_CONFIG_PATH.name))
        raise CameraError('配置文件不存在：%s' % cfg_path)
    try:
        data = json.loads(cfg_path.read_text(encoding='utf-8-sig'))
    except Exception as exc:
        raise CameraError('配置文件解析失败：%s：%s' % (cfg_path, exc)) from exc
    if not isinstance(data, dict):
        raise CameraError('配置文件必须是 JSON 对象：%s' % cfg_path)
    return data


def _parse_video_size(value: str) -> tuple[int, int]:
    match = re.fullmatch(r'(\d+)x(\d+)', str(value or '').strip())
    if not match:
        raise CameraError('video_size 格式应为 WxH（如 1920x1080）：%r' % value)
    width, height = int(match.group(1)), int(match.group(2))
    if width <= 0 or height <= 0:
        raise CameraError('video_size 宽高必须大于 0：%r' % value)
    return width, height


def resolve_settings(config: dict, args) -> dict:
    local = bool(getattr(args, 'local', False))
    mode = 'local' if local else 'remote'
    ffmpeg = getattr(args, 'ffmpeg', None) or config.get('ffmpeg')
    if not isinstance(ffmpeg, str) or not ffmpeg.strip():
        raise CameraError('缺少 ffmpeg 路径（配置 ffmpeg 或 --ffmpeg）')
    ssh_host = getattr(args, 'ssh_host', None) or config.get('ssh_host')
    if not local:
        if not isinstance(ssh_host, str) or not ssh_host.strip():
            raise CameraError('远端模式缺少 ssh_host（本机抓帧请加 --local）')
        if 'YOUR_' in ssh_host.upper():
            raise CameraError('ssh_host 仍是示例占位符，请在 tools/camera.local.json 填写真实主机')
    cameras_cfg = config.get('cameras')
    if not isinstance(cameras_cfg, dict) or not cameras_cfg:
        raise CameraError('配置缺少 cameras 映射')
    raw = getattr(args, 'cameras', None)
    if raw is None:
        raw = DEFAULT_CAMERAS
    cameras: list[str] = []
    for item in str(raw).split(','):
        name = item.strip()
        if name and name not in cameras:
            cameras.append(name)
    if not cameras:
        raise CameraError('--cameras 不能为空')
    for name in cameras:
        device = cameras_cfg.get(name)
        if not isinstance(device, str) or not device.strip():
            raise CameraError('配置缺少摄像头 %s 的设备路径' % name)
        if 'YOUR_CAM' in device.upper():
            raise CameraError('摄像头 %s 的设备路径仍是示例占位符' % name)

    video_size = str(config.get('video_size') or DEFAULT_VIDEO_SIZE)
    width, height = _parse_video_size(video_size)

    crops: dict[str, list[int]] = {}
    if getattr(args, 'zoom', False):
        if 'cam1' not in cameras:
            raise CameraError('--zoom 需要抓取 cam1 以裁剪 deck/hotels 放大图')
        raw_crops = config.get('crops')
        if not isinstance(raw_crops, dict) or not raw_crops:
            raise CameraError('配置缺少 crops（deck/hotels 裁剪框）')
        for name, box in raw_crops.items():
            if (not isinstance(box, (list, tuple)) or len(box) != 4
                    or not all(type(v) is int and v >= 0 for v in box)):
                raise CameraError('crops.%s 必须是 4 个非负整数 [x, y, w, h]' % name)
            x, y, w, h = (int(v) for v in box)
            if w <= 0 or h <= 0:
                raise CameraError('crops.%s 宽度/高度必须大于 0' % name)
            if x + w > width or y + h > height:
                raise CameraError('crops.%s 超出 video_size %s' % (name, video_size))
            crops[str(name)] = [x, y, w, h]

    resolved = dict(config)
    resolved['ffmpeg'] = ffmpeg
    resolved['video_size'] = video_size
    if isinstance(ssh_host, str) and ssh_host.strip():
        resolved['ssh_host'] = ssh_host
    return {
        'mode': mode,
        'local': local,
        'ffmpeg': ffmpeg,
        'ssh_host': ssh_host,
        'video_size': video_size,
        'cameras': cameras,
        'crops': crops,
        'config': resolved,
    }


def build_ffmpeg_args(ffmpeg: str, device: str, video_size: str, output_path) -> list[str]:
    """本机/远端共用的单帧抓取参数：严格 -frames:v 1 -q:v 2。"""
    return [str(ffmpeg), '-y', '-f', 'dshow', '-video_size', str(video_size),
            '-i', str(device), '-frames:v', '1', '-q:v', '2', str(output_path)]


def build_local_command(ffmpeg: str, device: str, video_size: str, output_path) -> list[str]:
    return build_ffmpeg_args(ffmpeg, device, video_size, output_path)


def _quote_remote(arg) -> str:
    text = str(arg)
    if re.fullmatch(r'[A-Za-z0-9_@%+=:,./\\-]+', text):
        return text
    return '"' + text.replace('"', '\\"') + '"'


def build_remote_ffmpeg_command(ffmpeg: str, device: str, video_size: str, output_path) -> str:
    return ' '.join(_quote_remote(part) for part in build_ffmpeg_args(
        ffmpeg, device, video_size, output_path))


def build_remote_commands(host: str, ffmpeg: str, device: str, video_size: str,
                          remote_path: str, local_path) -> tuple[list[str], list[str]]:
    remote_cmd = build_remote_ffmpeg_command(ffmpeg, device, video_size, remote_path)
    ssh_cmd = ['ssh', str(host), remote_cmd]
    scp_cmd = ['scp', '%s:%s' % (host, remote_path), str(local_path)]
    return ssh_cmd, scp_cmd


def _run_command(cmd, timeout=None) -> tuple[bool, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8',
                              errors='replace', timeout=timeout or COMMAND_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        return False, '命令超时'
    except OSError as exc:
        return False, '无法运行命令：%s' % exc
    if proc.returncode != 0:
        lines = (proc.stderr or proc.stdout or '').strip().splitlines()
        detail = lines[-1][:200] if lines else ''
        return False, '退出码 %s%s' % (proc.returncode, ('：' + detail) if detail else '')
    return True, ''


def capture_camera(config: dict, camera: str, out_dir, *, local: bool, stamp: str,
                   run=None) -> tuple[Path | None, str | None]:
    run = run or _run_command
    out_dir = Path(out_dir)
    device = config['cameras'][camera]
    ffmpeg = config['ffmpeg']
    video_size = str(config.get('video_size') or DEFAULT_VIDEO_SIZE)
    out_path = out_dir / ('%s_%s.jpg' % (camera, stamp))
    if local:
        cmd = build_local_command(ffmpeg, device, video_size, out_path)
        ok, err = run(cmd)
        if not ok:
            return None, '本机抓帧 %s 失败：%s' % (camera, err)
        if not out_path.is_file():
            return None, '本机抓帧 %s 未生成文件：%s' % (camera, out_path)
        return out_path, None
    host = config['ssh_host']
    remote_name = 'camera_snap_%s_%s.jpg' % (stamp, camera)
    ssh_cmd, scp_cmd = build_remote_commands(host, ffmpeg, device, video_size, remote_name, out_path)
    ok, err = run(ssh_cmd)
    if not ok:
        return None, '远端抓帧 %s 失败：%s' % (camera, err)
    ok, err = run(scp_cmd)
    if not ok:
        return None, '远端回传 %s 失败：%s' % (camera, err)
    if not out_path.is_file():
        return None, '远端回传 %s 未生成本地文件：%s' % (camera, out_path)
    # 尽力清理远端临时帧；失败不影响已回传的本地文件。
    run(['ssh', str(host), 'cmd', '/c', 'del', '/q', remote_name], timeout=15)
    return out_path, None


def _crop_with_system_drawing(src: Path, dst: Path, box) -> tuple[bool, str]:
    if os.name != 'nt':
        return False, '缺少裁剪依赖：请安装 Pillow（pip install pillow）或使用 Windows System.Drawing'
    x, y, w, h = (int(v) for v in box)

    def ps_str(value) -> str:
        return "'" + str(value).replace("'", "''") + "'"

    command = (
        "Add-Type -AssemblyName System.Drawing; "
        "$src=[System.Drawing.Image]::FromFile(%s); "
        "try { $bmp=New-Object System.Drawing.Bitmap(%d,%d); "
        "$g=[System.Drawing.Graphics]::FromImage($bmp); "
        "try { $g.DrawImage($src, (New-Object System.Drawing.Rectangle(0,0,%d,%d)), "
        "(New-Object System.Drawing.Rectangle(%d,%d,%d,%d)), "
        "[System.Drawing.GraphicsUnit]::Pixel); "
        "$bmp.Save(%s, [System.Drawing.Imaging.ImageFormat]::Jpeg); } "
        "finally { $g.Dispose(); $bmp.Dispose() } } finally { $src.Dispose() }"
        % (ps_str(src), w, h, w, h, x, y, w, h, ps_str(dst))
    )
    try:
        proc = subprocess.run(
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, 'System.Drawing 裁剪失败：%s' % exc
    if proc.returncode != 0 or not dst.is_file():
        tail = (proc.stderr or proc.stdout or '').strip().splitlines()
        return False, 'System.Drawing 裁剪失败：%s' % (tail[-1][:200] if tail else '未生成文件')
    return True, 'system.drawing'


def crop_image(src, dst, box) -> tuple[bool, str]:
    src, dst = Path(src), Path(dst)
    if not src.is_file():
        return False, '源图不存在：%s' % src
    dst.parent.mkdir(parents=True, exist_ok=True)
    x, y, w, h = (int(v) for v in box)
    try:
        from PIL import Image  # type: ignore
    except Exception:
        Image = None
    if Image is not None:
        try:
            with Image.open(src) as image:
                image.crop((x, y, x + w, y + h)).save(dst, format='JPEG', quality=95)
        except Exception as exc:
            return False, 'Pillow 裁剪失败：%s' % exc
        if dst.is_file():
            return True, 'pillow'
        return False, 'Pillow 未生成输出文件'
    return _crop_with_system_drawing(src, dst, box)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description='双摄一键拍静帧（只读单帧，不启动常驻进程）；默认读 tools/camera.local.json。')
    ap.add_argument('--config', help='配置文件路径（默认 tools/camera.local.json）')
    ap.add_argument('--ssh-host', help='摄像头所在主机（覆盖配置 ssh_host）')
    ap.add_argument('--local', action='store_true', help='在摄像头所在机直接调用 ffmpeg（不走 ssh/scp）')
    ap.add_argument('--ffmpeg', help='ffmpeg 可执行文件路径（覆盖配置 ffmpeg）')
    ap.add_argument('--out-dir', default=DEFAULT_OUT_DIR, help='输出目录（默认 out/camera_check）')
    ap.add_argument('--cameras', default=DEFAULT_CAMERAS, help='摄像头列表，逗号分隔（默认 cam1,cam2）')
    ap.add_argument('--zoom', action='store_true', help='从 cam1 自动裁剪 crops.deck / crops.hotels 放大图')
    ap.add_argument('--json', action='store_true', help='只输出一个结构化 JSON 结果')
    return ap


def _print_human(result: dict) -> None:
    print('%s | 模式=%s 耗时=%.1f ms' % ('成功' if result.get('ok') else '失败',
                                      result.get('mode'), float(result.get('elapsed_ms') or 0)))
    for name, path in (result.get('files') or {}).items():
        print('文件 %s: %s' % (name, path))
    for name, path in (result.get('zoom_files') or {}).items():
        print('放大图 %s: %s' % (name, path))
    if result.get('error'):
        print('错误:', result.get('error'))


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    started = time.perf_counter()
    result = {
        'ok': False,
        'captured_at': datetime.now().astimezone().isoformat(timespec='seconds'),
        'mode': 'local' if args.local else 'remote',
        'files': {},
        'zoom_files': {},
        'elapsed_ms': 0.0,
        'error': None,
    }
    try:
        config = load_config(args.config)
        settings = resolve_settings(config, args)
        result['mode'] = settings['mode']
        out_dir = Path(args.out_dir) if args.out_dir else Path(DEFAULT_OUT_DIR)
        if not out_dir.is_absolute():
            out_dir = (ROOT / out_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')[:-3]
        result['captured_at'] = datetime.now().astimezone().isoformat(timespec='seconds')
        run_config = dict(settings['config'])
        run_config['ffmpeg'] = settings['ffmpeg']
        run_config['video_size'] = settings['video_size']
        for camera in settings['cameras']:
            path, err = capture_camera(run_config, camera, out_dir,
                                       local=settings['local'], stamp=stamp)
            if err:
                raise CameraError(err)
            result['files'][camera] = str(path)
        if args.zoom:
            source = Path(result['files']['cam1'])
            for name, box in settings['crops'].items():
                dst = out_dir / ('%s_%s.jpg' % (name, stamp))
                ok, detail = crop_image(source, dst, box)
                if not ok:
                    raise CameraError('裁剪 %s 失败：%s' % (name, detail))
                result['zoom_files'][name] = str(dst)
        result['ok'] = True
    except CameraError as exc:
        result['error'] = str(exc)
    except Exception as exc:
        result['error'] = '%s: %s' % (type(exc).__name__, exc)
    result['elapsed_ms'] = round((time.perf_counter() - started) * 1000.0, 1)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        _print_human(result)
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
