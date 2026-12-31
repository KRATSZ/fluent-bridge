"""开发机离线自检、归档复核和交接。不会连接设备或执行归档内的命令。"""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from xml.etree.ElementTree import ParseError

from fluent_bridge import cli, evidence, guard

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out"
GUIDE = ROOT / "skills/biofoundry-fluent-synpan-loop/references/PITFALLS_AND_RECOVERY.md"


def check():
    tests = {}
    for name, command in [
        ("profile", ["tools/test_fluent_bridge.py"]),
        ("unit", ["-m", "unittest", "discover", "-s", "tools", "-p", "test_*.py"]),
    ]:
        proc = subprocess.run([sys.executable, "-X", "utf8", *command], cwd=ROOT, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=120)
        log = (proc.stdout + proc.stderr).splitlines()
        tests[name] = {"exit": proc.returncode, "summary": [line for line in log if
                       line.startswith(("Ran ", "OK", "offline bridge:", "SKIP", "FAIL"))]}
        if proc.returncode:
            tests[name]["tail"] = log[-18:]
    return {"ok": all(t["exit"] == 0 for t in tests.values()), "tests": tests}


def _timing_sample(folder):
    before = evidence.read_object(folder / "before.json")
    after = evidence.read_object(folder / "after.json")
    path = folder / "evidence.json"
    proof = evidence.read_object(path)
    verdict = guard.verify_simulation(before, after, path)
    if not verdict["can_claim_verified"]:
        raise ValueError(f"{verdict['verdict']} · {verdict['reasons']}")
    evidence.require(proof == evidence.read_object(path), "Evidence changed during review")
    host, preview = proof["resident_id"], proof["preview_job"]
    evidence.require(isinstance(host, str) and re.fullmatch("[a-f0-9]{32}", host)
                     and isinstance(preview, str) and preview.strip(), "Missing resident or preview identity")
    identity = (host, preview, proof["pid"], proof["instrument_mode_ui"], proof["inputs"])
    interval = (evidence.aware_time(before["captured_at"]), evidence.aware_time(after["captured_at"]))
    row = proof["timings_ms"]
    required = {"check", "prepare", "prepare_wait", "dispatch", "run", "run_wait",
                "close", "complete", "close_wait", "audit", "total"}
    evidence.require(isinstance(row, dict) and required <= row.keys()
                     and all(type(v) in (int, float) and 0 <= v <= sys.float_info.max
                             for v in row.values()) and 0 < row["total"] and max(row.values()) <= row["total"],
                     "Invalid or missing timings")
    previous = 0
    for item in proof["states"]:
        stamp = item["ms"]
        evidence.require(type(stamp) in (int, float) and previous <= stamp <= row["total"],
                         "Invalid or unordered state timing")
        if item["state"] == "RunModePreparingRun":
            evidence.require(stamp <= row["dispatch"], "Preparation observed after dispatch")
        previous = stamp
    # dispatch includes check and preparation. close_wait includes complete.
    # Times are rounded to hundredths of a millisecond.
    if "close_check" in row or proof.get("auto_return") is not None:
        evidence.require(row["close"] == 0, "Unexpected Close timing on automatic return")
    evidence.require(row["check"] + row["prepare"] + row["prepare_wait"] <= row["dispatch"] + 0.05
                     and row["complete"] <= row["close_wait"] + 0.05
                     and sum(row[k] for k in ("dispatch", "run", "run_wait", "close", "close_wait", "audit"))
                     + row.get("close_check", 0) <= row["total"] + 0.05, "Inconsistent timing intervals")
    return identity, interval, row


def timings(folders):
    """Nearest-rank percentiles for verified jobs on the same pinned resident."""
    samples = []
    failures = []
    seen = set()
    pin = None
    intervals = []
    for folder in folders:
        if folder.name in seen:
            raise ValueError("重复任务，不能重复计入统计")
        seen.add(folder.name)
        try:
            identity, interval, sample = _timing_sample(folder)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            failures.append({"job": folder.name, "issues": [str(exc)]})
            continue
        if pin is not None and identity != pin:
            raise ValueError("不同常驻连接、进程、预览或输入需分别统计")
        pin = identity
        intervals.append(interval)
        samples.append(sample)
    intervals.sort()
    for previous, current in zip(intervals, intervals[1:]):
        if previous[1] > current[0] or previous == current:
            raise ValueError("快照区间重叠，需逐轮独立采集")
    stats = {}
    if samples:
        for key in sorted(set.intersection(*(set(row) for row in samples))):
            values = sorted(row[key] for row in samples)
            stats[key] = {f"p{p}": values[math.ceil(p * len(values) / 100) - 1] for p in (50, 95)}
    return {"ok": bool(samples) and not failures, "samples": len(samples), "failed": len(failures),
            "failures": failures, "timings_ms": stats}


def search(query):
    terms = query.casefold().split()
    if not terms:
        raise ValueError("需要故障码或关键词")
    matches = []
    for i, line in enumerate(GUIDE.read_text(encoding="utf-8-sig").splitlines(), 1):
        if all(term in line.casefold() for term in terms):
            matches.append({"line": i, "text": line.strip(" |")})
    return {"ok": bool(matches), "source": str(GUIDE.relative_to(ROOT)), "matches": matches}


def record(category, data):
    directory = OUT / category
    directory.mkdir(parents=True, exist_ok=True)
    name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ.json")
    path = directory / name
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return str(path)


def handoff(args):
    if args.goal is None:
        if any((args.done, args.blocker, args.next, args.proof)):
            raise ValueError("写交接时必须给出 --goal")
        files = sorted((OUT / "handoffs").glob("*.json"))
        if not files:
            return {"ok": False, "error": "尚无交接记录"}
        return {"ok": True, "file": str(files[-1]), "note": evidence.read_object(files[-1])}
    if not all(s and s.strip() for s in (args.goal, args.done, args.blocker, args.next)):
        raise ValueError("交接需要 --goal、--done、--blocker 和 --next")
    note = {"at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "goal": args.goal, "done": args.done, "blocker": args.blocker,
            "next": args.next, "proof": args.proof or []}
    return {"ok": True, "file": record("handoffs", note), "note": note}


def snapshot(args):
    if args.method is not None:
        carrier = cli.discover_carrier(args.method, args.db)
        data = evidence.snapshot(carrier.script_file, method=carrier.method_file,
                                 deck=args.deck, worklist=args.worklist)
    else:
        if args.db:
            raise ValueError("--db 需配合 --method")
        data = evidence.snapshot(args.script, deck=args.deck, worklist=args.worklist)
    result = {"ok": True, "snapshot": data}
    if not data["worklist_paths"][0] or len(data["workspace"]) > 1:
        raise ValueError("工作单路径为空或工作区引用不唯一")
    if args.expect_script is not None and data["script_name"] != args.expect_script:
        result.update(ok=False, error=f"SCRIPT_MISMATCH · 预期 {args.expect_script}，实际 {data['script_name']}")
    if args.compare:
        previous = evidence.read_object(args.compare)
        if "delta_jobs" not in previous:
            raise ValueError("对照文件应由 snapshot --save 生成")
        result["changes"] = evidence.diff(previous, data)
        result["ok"] = result["ok"] and not result["changes"]
    if args.save:
        result["file"] = record("snapshots", data)
    return result


def render(data):
    if "error" in data:
        return "未完成 · " + data["error"]
    if "samples" in data:
        lines = [f"有效样本 {data['samples']}，失败或证据不足 {data['failed']}"]
        lines.extend(f"{key} (ms)  P50={row['p50']}  P95={row['p95']}"
                     for key, row in data["timings_ms"].items())
        lines.extend(f"{item['job']}  {item['issues']}" for item in data["failures"])
        return "\n".join(lines)
    if "tests" in data:
        return "\n".join(f"{name} · " + " | ".join(test["summary"] + test.get("tail", []))
                         for name, test in data["tests"].items())
    if "matches" in data:
        return "\n".join(f"{data['source']}:{m['line']}  {m['text']}" for m in data["matches"]) or "未找到匹配项"
    if "note" in data:
        n = data["note"]
        return (f"{n['at']} · {n['goal']}\n已完成　{n['done']}\n待核实　{n['blocker']}\n"
                f"下一步　{n['next']}\n依据　{' / '.join(n['proof']) or '未附证据'}\n{data['file']}")
    if "snapshot" in data:
        item = data["snapshot"]
        lines = [f"脚本　{item['script_name']} · 台面增量 {len(item['delta_jobs'])} 项"]
        if "changes" in data:
            lines.append("差异　" + ("、".join(data["changes"]) or "所列字段一致"))
        else:
            lines.append("工作单　" + "、".join(item["worklist_paths"]))
        lines.append(data.get("file", "详细字段请加 --json"))
        return "\n".join(lines)
    status = "归档检查通过" if data["ok"] else "未通过 · " + ", ".join(data["issues"])
    return (f"{data['stage']} · {data['method']} · {status}\n"
            f"依据　{data['folder']}\n提示　{' / '.join(data['warnings']) or '无'}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, help_text):
        p = commands.add_parser(name, help=help_text, allow_abbrev=False)
        p.add_argument("--json", action="store_true")
        return p

    command("check", "汇总离线测试和跳过项")
    command("review", "复查本地运行目录").add_argument("folder", type=Path)
    command("timings", "汇总同一预览的仿真耗时").add_argument("folders", nargs="+", type=Path)
    command("find", "搜索故障库").add_argument("query")
    snap = command("snapshot", "读取本地配置，可与已存快照对比")
    source = snap.add_mutually_exclusive_group(required=True)
    source.add_argument("--script", type=Path)
    source.add_argument("--method")
    snap.add_argument("--expect-script", help="独立指定预期的脚本名称")
    for key in ("db", "deck", "worklist", "compare"):
        snap.add_argument("--" + key, type=Path)
    snap.add_argument("--save", action="store_true")
    note = command("handoff", "查看最新交接，提供四个字段时新建记录")
    for key in ("goal", "done", "blocker", "next"):
        note.add_argument("--" + key)
    note.add_argument("--proof", action="append", help="证据路径或说明，可重复")
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            data = check()
        elif args.command == "review":
            data = evidence.review(args.folder)
        elif args.command == "timings":
            data = timings(args.folders)
        elif args.command == "find":
            data = search(args.query)
        elif args.command == "snapshot":
            data = snapshot(args)
        else:
            data = handoff(args)
        output = json.dumps(data, ensure_ascii=False) if args.json else render(data)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ParseError,
            cli.BridgeError, subprocess.TimeoutExpired) as exc:
        data = {"ok": False, "error": str(exc)}
        print(json.dumps(data, ensure_ascii=False) if args.json else render(data))
        return 2
    print(output)
    return 0 if data["ok"] else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
