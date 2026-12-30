"""Local, single-owner simulation service. Clients can only request an already pinned plan."""
from __future__ import annotations

import json
import os
import re
import secrets
import socket
import time
from pathlib import Path

from . import cli
from .session import AUDIT, Worker, baseline_for, execute, fingerprint, latest, require, save

ROOT = cli.DEFAULT_OUT_DIR
ENDPOINT = ROOT / "session.local.json"
PENDING = ROOT / "pending.local.json"


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def submit(run_dir, timeout):
    require(run_dir.resolve().parent == ROOT.resolve(), "Use default output directory for simulation")
    require(1 <= timeout <= 3600, "Timeout must be between 1 and 3600 seconds")
    require(ENDPOINT.exists(), "本机 API 服务未启动。先预览并运行 tools/fluent_host.py")
    session = read(ENDPOINT)
    with socket.create_connection(("127.0.0.1", session["port"]), timeout=2) as conn:
        # No request is sent until the idle host responds. Busy callers cannot queue work.
        with conn.makefile("rb") as stream:
            nonce = stream.readline(128).decode("ascii").strip()
            require(re.fullmatch("[0-9a-f]{32}", nonce), "Host unavailable")
            data = dict(nonce=nonce, key=session["key"], job=run_dir.name, timeout=timeout)
            conn.sendall(json.dumps(data).encode() + b"\n")
            conn.settimeout(timeout + 5)
            reply = json.loads(stream.readline(4096))
            require(reply.get("job") == run_dir.name, reply.get("error", "No matching receipt"))
            result = read(run_dir / "evidence.json")
            conn.sendall(b"ACK\n")
            return result


def plan(folder, dry_run):
    req = read(folder / "request.json")
    require(req["dry_run"] is dry_run and req["mode"] == "sim", "Expected explicit simulation")
    profile = cli.load_profiles()[0][req["profile"]]
    require(req["method"] == profile["method"] and req["method"].strip() == req["method"],
            "Use the exact configured method")
    require(Path(req["deck"]).resolve() == (cli.ROOT / profile["deck"]).resolve(), "Deck override")
    carrier = cli.discover_carrier(req["method"])
    require(not cli.validate_carrier(carrier, read(Path(req["deck"]))), "Missing workspace binding")
    require(carrier.workspace_name == req["workspace"] and carrier.worklist_path == req["worklist_target"]
            and carrier.method_file == req["carrier"]["method_file"]
            and carrier.script_file == req["carrier"]["script_file"], "Carrier binding changed")
    target = Path(carrier.worklist_path)
    require(target.suffix.lower() == ".gwl" and not str(target).startswith("\\\\")
            and not target.is_symlink(), "Expected local .gwl target")
    preview = folder / "nlrun_normalized.gwl"
    inputs = fingerprint(req, preview)
    require(inputs == read(folder / "inputs.json"), "Inputs have changed since preview")
    return req, preview, inputs


def receive(conn, key):
    nonce = secrets.token_hex(16)
    conn.settimeout(2)
    conn.sendall(nonce.encode("ascii") + b"\n")
    with conn.makefile("rb") as stream:
        packet = json.loads(stream.readline(2048))
    require(packet["nonce"] == nonce and secrets.compare_digest(packet["key"], key), "Unauthorized")
    require(re.fullmatch(r"\d{8}-\d{6}(?:-\d+)?", packet["job"]), "Invalid job ID")
    timeout = packet["timeout"]
    require(type(timeout) is int and 1 <= timeout <= 3600, "Invalid timeout")
    folder = ROOT / packet["job"]
    require(folder.resolve().parent == ROOT.resolve() and not (folder / "evidence.json").exists(),
            "Duplicate or invalid job")
    return folder, timeout


def serve(listener, worker, pinned, key):
    while True:
        conn, _ = listener.accept()
        with conn:
            try:
                folder, timeout = receive(conn, key)
                req, preview, inputs = plan(folder, False)
                require(inputs == pinned, "Does not match reviewed preview")
            except (ValueError, KeyError, TypeError, OSError, cli.BridgeError) as exc:
                try:
                    conn.sendall(json.dumps({"error": str(exc)}).encode() + b"\n")
                except OSError:
                    pass
                continue
            with PENDING.open("x", encoding="utf-8") as stream:
                json.dump({"job": folder.name, "started": time.time()}, stream)
            result = execute(worker, folder, pinned, req, preview, timeout)
            try:
                conn.sendall(json.dumps({"job": folder.name}).encode() + b"\n")
                with conn.makefile("rb") as stream:
                    if stream.readline(5) != b"ACK\n":
                        return
            except OSError:
                return
            if not result["ok"]:
                return
            PENDING.unlink()


def host(folder):
    require(os.name == "nt", "Requires x64 Windows PowerShell on the FluentControl computer")
    require(not PENDING.exists(), "Pending job. Reconcile with AuditTrail before restarting")
    require(read(folder / "result.json")["ok"] is True, "Dry-run failed")
    req, _, pinned = plan(folder, True)
    baseline_for(latest(AUDIT))  # Check before attaching even a read-only client.
    profile = cli.load_profiles()[0][req["profile"]]
    verified = profile.get("verified_zero_based_stored_tips") is True
    # A stale endpoint is intentional after an unclean exit. No automatic takeover.
    with ENDPOINT.open("x", encoding="utf-8") as stream:
        json.dump({"starting": True}, stream)
    try:
        with socket.socket() as listener, (ROOT / "worker.log").open("ab") as log:
            listener.bind(("127.0.0.1", 0))
            worker = Worker(req["method"], verified, log)
            initial = worker("check", 30)
            require(not initial["error"] and initial["state"] == "EditMode", initial["error"] or "Not idle")
            listener.listen(1)
            key = secrets.token_hex(32)
            save(ENDPOINT, {"port": listener.getsockname()[1], "key": key})
            print("API V2 ready (sim only). Ctrl+C when idle to stop.", flush=True)
            serve(listener, worker, pinned, key)
            if PENDING.exists():
                listener.close()
                print("Unresolved request. No further calls. Inspect pending.local.json and AuditTrail.", flush=True)
                # Retain the live API connection until an operator has reconciled the run.
                while True:
                    time.sleep(60)
    finally:
        ENDPOINT.unlink(missing_ok=True)
