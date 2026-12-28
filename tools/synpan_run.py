"""Run on the Synpan host. Only verify-xml is completely offline."""
from __future__ import annotations

import argparse
import contextlib
import json
import sys
import time
from pathlib import Path

from synpan_bridge import xml_reader
from synpan_bridge.client import ROOT, BridgeError, SynpanClient, load_json

DEFAULT_SITE = Path(__file__).resolve().parent / "synpan_bridge" / "site.local.json"


@contextlib.contextmanager
def controller_session(directory):
    """Serialize online CLIs within this checkout. OS locks release on process exit."""
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "controller.lock").open("a+b") as stream:
        try:
            if sys.platform == "win32":
                import msvcrt
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise BridgeError("cannot lock this checkout. Check for another Synpan command") from exc
        yield


def parser():
    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument("--site", type=Path, help="local site JSON (default tools/synpan_bridge/site.local.json)")
    common.add_argument("--json", action="store_true", help="compact machine-readable output")
    p = argparse.ArgumentParser(description=__doc__, parents=[common], allow_abbrev=False,
                                epilog="Online commands select the configured workcell, including previews.")
    cmds = p.add_subparsers(dest="command", required=True)

    def command(name, description, live=False):
        sub = cmds.add_parser(name, help=description, description=description, parents=[common],
                              allow_abbrev=False)
        if live:
            sub.add_argument("--execute", action="store_true",
                             help="send controller writes once after physical checks and authorization")
            sub.add_argument("--out-dir", type=Path, help="new execution directory (default out/synpan/...)")
        return sub

    command("status", "Select the workcell and inspect readiness and handoff occupancy")
    sync = command("sync-material", "Preview a registration change. Does not move the plate", True)
    sync.add_argument("--target", default="3-1", choices=("3-1", "4-1"))
    run = command("run", "Check the frozen order and preview one new task", True)
    run.add_argument("--auto-sync", action="store_true",
                     help="sync registration from 4-1 only if the physical plate is already at 3-1")
    recover = command("recover-skip", "Check one failed reader step and verify the plate return", True)
    recover.add_argument("--task-id", required=True, help="exact active task ID")
    recover.add_argument("--step-id", help="exact step approved after L3 review for manual recovery")
    recover.add_argument("--auto-known-parse-error", action="store_true",
                         help="L2 only for a unique, known reader parsing error. Never validates the reading")
    verify = command("verify-xml", "Validate one local XML file. No HTTP or workcell selection")
    verify.add_argument("xml", type=Path)
    verify.add_argument("--task-name", required=True)
    verify.add_argument("--wavelength-nm", type=int, help="default from site, otherwise 600")
    verify.add_argument("--since-ns", type=int, help="minimum UTC file mtime in epoch ns from ledger")
    verify.add_argument("--deny-sha256", action="append", default=[], help="additional rejected digest")
    verify.add_argument("--csv", type=Path, help="create a new CSV only after validation")
    return p


def verify(args, site):
    denied = list(xml_reader.digest_list(site.get("known_empty_sha256", []))) + args.deny_sha256
    wave = args.wavelength_nm if args.wavelength_nm is not None else site.get("wavelength_nm", 600)
    stamp = args.xml.stat().st_mtime_ns
    if args.since_ns is not None and not (0 < args.since_ns <= stamp <= time.time_ns()):
        raise ValueError("XML timestamp outside the current run")
    data = xml_reader.read_bytes(args.xml)
    if args.xml.stat().st_mtime_ns != stamp:
        raise ValueError("XML changed while reading")
    plate = xml_reader.read_plate(data, args.task_name, wave, denied)
    if args.csv:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        with args.csv.open("xb") as stream:
            stream.write(plate.csv_bytes())
    return {"ok": True, "measurement": plate.summary(), "denied_hash_count": len(denied),
            "freshness_checked": args.since_ns is not None, "xml_mtime_ns": stamp,
            "deployed_after_ns": args.since_ns,
            "csv": str(args.csv) if args.csv else None}


def main(argv=None):
    args = parser().parse_args(argv)
    path = getattr(args, "site", DEFAULT_SITE)
    try:
        offline = args.command == "verify-xml"
        site = {}
        if not offline or hasattr(args, "site") or path.exists():
            site = load_json(path.read_text(encoding="utf-8-sig"))
            if not isinstance(site, dict):
                raise ValueError("expected a site object")
        if offline:
            result = verify(args, site)
        else:
            options = {k: v for k, v in vars(args).items() if k not in ("site", "json", "command")}
            client = SynpanClient(site)
            with controller_session(ROOT / "out" / "synpan"):
                result = client.command(args.command, **options)
    except xml_reader.MeasurementError as exc:
        result = {"ok": False, "error": str(exc), "measured": exc.measured, "over_wells": exc.over_wells}
    except (BridgeError, OSError, ValueError) as exc:
        result = {"ok": False, "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False, indent=None if getattr(args, "json", False) else 2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
