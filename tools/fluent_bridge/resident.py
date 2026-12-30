"""Local, single-owner Fluent API V2 service for sim or real mode."""
from __future__ import annotations

import json
import os
import re
import secrets
import socket
import subprocess
import time
from pathlib import Path

from . import cli, evidence
from .session import (AUDIT, Worker, baseline_for, crash_record, execute, fingerprint, latest,
                      reconcile_crash, require, save)

ROOT = cli.DEFAULT_OUT_DIR
ENDPOINT = ROOT / "session.local.json"
PENDING = ROOT / "pending.local.json"
SWITCH_MODE = Path(__file__).with_name("switch_mode.ps1")
ACTIONS = {"run_gwl", "run_method", "status", "list_methods", "pause", "resume", "stop",
           "clear_pending", "switch_mode"}
JOB_ACTIONS = {"run_gwl", "run_method"}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _send(conn, obj):
    try:
        conn.sendall(json.dumps(obj, ensure_ascii=False).encode() + b"\n")
    except OSError:
        pass


def submit_action(action, *, timeout=30, job=None, extra=None):
    """Submit one action to the local resident host and return its result dict."""
    require(action in ACTIONS, "Unknown action")
    require(type(timeout) is int and 1 <= timeout <= 3600, "Timeout must be between 1 and 3600 seconds")
    require(ENDPOINT.exists(), "本机 API 服务未启动。先预览并运行 tools/fluent_host.py")
    endpoint = read(ENDPOINT)
    data = {"action": action, "timeout": timeout}
    job_name = None
    if action in JOB_ACTIONS:
        if isinstance(job, Path):
            require(job.resolve().parent == ROOT.resolve(), "Use default output directory for simulation")
            job_name = job.name
        else:
            job_name = job
        require(isinstance(job_name, str) and re.fullmatch(r"\d{8}-\d{6}(?:-\d+)?", job_name),
                "Invalid job ID")
        data["job"] = job_name
        if extra is not None:
            require(isinstance(extra, dict), "Invalid extra")
            data["extra"] = extra
    else:
        require(job in (None, ""), "Unexpected job for control action")
        if action == "switch_mode":
            if extra is not None:
                require(isinstance(extra, dict), "Invalid extra")
                data["extra"] = extra
    with socket.create_connection(("127.0.0.1", endpoint["port"]), timeout=2) as conn:
        # No request is sent until the idle host responds. Busy callers cannot queue work.
        with conn.makefile("rb") as stream:
            nonce = stream.readline(128).decode("ascii").strip()
            require(re.fullmatch("[0-9a-f]{32}", nonce), "Host unavailable")
            data.update(nonce=nonce, key=endpoint["key"])
            conn.sendall(json.dumps(data).encode() + b"\n")
            conn.settimeout(timeout + 5)
            raw = stream.readline(65536)
            require(raw, "Host disconnected")
            reply = json.loads(raw)
            if action in JOB_ACTIONS:
                require(reply.get("job") == job_name, reply.get("error", "No matching receipt"))
                folder = ROOT / job_name
                result = read(folder / "evidence.json")
                require(result.get("job") == job_name, "Wrong run evidence")
                if result.get("ok") is True and result.get("audit_verified") is True:
                    evidence.validate_archive(folder, result)
                conn.sendall(b"ACK\n")
                return result
            result = dict(reply)
            if "ok" not in result:
                result["ok"] = "error" not in result
            return result


def submit(run_dir, timeout):
    run_dir = Path(run_dir)
    require(run_dir.resolve().parent == ROOT.resolve(), "Use default output directory for simulation")
    require(1 <= timeout <= 3600, "Timeout must be between 1 and 3600 seconds")
    require(ENDPOINT.exists(), "本机 API 服务未启动。先预览并运行 tools/fluent_host.py")
    return submit_action("run_gwl", timeout=timeout, job=run_dir.name)


def plan(folder, dry_run):
    req = read(folder / "request.json")
    require(req["job"] == folder.name, "Job mismatch")
    require(req["dry_run"] is dry_run and req["mode"] in ("sim", "real"), "Expected explicit sim or real mode")
    profile = cli.load_profiles()[0][req["profile"]]
    require(req["method"] == profile["method"] and req["method"].strip() == req["method"],
            "Use the exact configured method")
    require(Path(req["deck"]).resolve() == (cli.ROOT / profile["deck"]).resolve(), "Deck override")
    carrier = cli.discover_carrier(req["method"])
    cli.check_binding(carrier, profile, required=False)
    require(req["verified_zero_based_stored_tips"] is (profile.get("verified_zero_based_stored_tips") is True),
            "Dialog policy changed since preview")
    require(not cli.validate_carrier(carrier, read(Path(req["deck"]))), "Missing workspace binding")
    require(carrier.workspace_name == req["workspace"] and carrier.worklist_path == req["worklist_target"]
            and carrier.method_file == req["carrier"]["method_file"]
            and carrier.script_name == req["carrier"]["script_name"]
            and carrier.script_guid == req["carrier"]["script_guid"]
            and carrier.script_file == req["carrier"]["script_file"], "Carrier binding changed")
    target = Path(carrier.worklist_path)
    require(target.suffix.lower() == ".gwl" and not str(target).startswith("\\\\")
            and not target.is_symlink(), "Expected local .gwl target")
    preview = folder / "nlrun_normalized.gwl"
    inputs = fingerprint(req, preview)
    require(inputs == read(folder / "inputs.json"), "Inputs have changed since preview")
    if dry_run:
        result = read(folder / "result.json")
        require(result["ok"] is True and result["dry_run"] is True and result["stage"] == "dry-run"
                and all(result[key] == req[key] for key in ("method", "profile", "mode", "workspace",
                                                           "worklist_target", "text"))
                and result["script_name"] == carrier.script_name and result["script_guid"] == carrier.script_guid
                and result["worklist_lines"] == preview.read_text(encoding="utf-8").splitlines(),
                "Reviewed preview does not match its inputs")
    return req, preview, inputs


def receive(conn, key):
    nonce = secrets.token_hex(16)
    conn.settimeout(2)
    conn.sendall(nonce.encode("ascii") + b"\n")
    with conn.makefile("rb") as stream:
        raw = stream.readline(65536)
    require(raw, "Empty request")
    packet = json.loads(raw)
    require(packet.get("nonce") == nonce
            and secrets.compare_digest(str(packet.get("key", "")), key), "Unauthorized")
    action = packet.get("action", "run_gwl")
    require(action in ACTIONS, "Unknown action")
    timeout = packet.get("timeout")
    require(type(timeout) is int and 1 <= timeout <= 3600, "Invalid timeout")
    extra = packet.get("extra") or {}
    require(isinstance(extra, dict), "Invalid extra")
    if action in JOB_ACTIONS:
        job = packet.get("job")
        require(isinstance(job, str) and re.fullmatch(r"\d{8}-\d{6}(?:-\d+)?", job), "Invalid job ID")
        folder = ROOT / job
        require(folder.resolve().parent == ROOT.resolve() and not (folder / "evidence.json").exists(),
                "Duplicate or invalid job")
        require(folder.is_dir(), "Job directory missing")
        if action == "run_gwl":
            require((folder / "request.json").is_file(), "Job directory missing request.json")
        return action, timeout, job, folder, extra
    require(packet.get("job") in (None, ""), "Unexpected job for control action")
    return action, timeout, None, None, extra


def _run_switch_mode_script(target_mode, timeout):
    """Invoke the pure-UIA mode menu switch script and return its JSON result."""
    require(target_mode in ("sim", "real"), "Invalid target mode")
    require(type(timeout) is int and 1 <= timeout <= 3600, "Invalid timeout")
    args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(SWITCH_MODE), "-TargetMode", target_mode, "-TimeoutSec", str(timeout)]
    try:
        completed = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                                   timeout=timeout + 10)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "switch_mode script timed out", "target_mode": target_mode}
    lines = [line.strip() for line in (completed.stdout or "").splitlines() if line.strip()]
    if not lines:
        detail = (completed.stderr or "").strip()
        return {"ok": False, "target_mode": target_mode,
                "error": detail or f"switch_mode script failed with exit code {completed.returncode}"}
    try:
        result = json.loads(lines[-1])
    except json.JSONDecodeError:
        return {"ok": False, "error": "Invalid switch_mode script output", "target_mode": target_mode}
    if not isinstance(result, dict):
        return {"ok": False, "error": "Invalid switch_mode script output", "target_mode": target_mode}
    return result


def current_mode(worker, timeout=10):
    status = worker("status", timeout)
    require(not status.get("error"), status.get("error") or "Worker status failed")
    detected = status.get("detected_mode") or evidence.parse_mode(status.get("mode"))
    require(detected in ("sim", "real"), "Ambiguous instrument mode")
    return detected, status


def method_request(folder, extra):
    """Build a request for a direct (no worklist) method run."""
    path = folder / "request.json"
    existing = read(path) if path.is_file() else {}
    require(isinstance(existing, dict), "Invalid request.json")
    extra = extra or {}

    def pick(key):
        first, second = extra.get(key), existing.get(key)
        require(first is None or second is None or first == second, f"Conflicting {key}")
        return first if first is not None else second

    method = pick("method")
    mode = pick("mode")
    require(isinstance(method, str) and method.strip() == method and method, "Method required")
    require(mode in ("sim", "real"), "Expected sim or real mode")
    profile = pick("profile") or ""
    deck = pick("deck") or ""
    workspace = pick("workspace") or ""
    request = dict(existing)
    request.update(job=folder.name, method=method, mode=mode, profile=profile, deck=deck,
                   workspace=workspace, dry_run=False, write_worklist=False,
                   text=existing.get("text", ""),
                   created_at=existing.get("created_at") or time.strftime("%Y-%m-%dT%H:%M:%S"),
                   worklist_target=existing.get("worklist_target"),
                   carrier=existing.get("carrier") or {})
    verified = existing.get("verified_zero_based_stored_tips")
    if verified is None:
        try:
            profiles, _ = cli.load_profiles()
            verified = (profiles.get(profile) or {}).get("verified_zero_based_stored_tips") is True
        except Exception:
            verified = False
    require(type(verified) is bool, "Invalid dialog policy")
    request["verified_zero_based_stored_tips"] = verified
    save(path, request)
    pinned = fingerprint(request, None)
    save(folder / "inputs.json", pinned)
    return request, None, pinned


def prepare_job(action, folder, extra, worker, pinned, preview_job, host_mode):
    if action == "run_gwl":
        req, preview, inputs = plan(folder, False)
        if pinned is not None:
            require(inputs == pinned, "Does not match reviewed preview")
            if preview_job is not None:
                require(folder.name == preview_job, "Wrong preview job")
        if host_mode in ("sim", "real"):
            require(req["mode"] == host_mode, "Requested mode does not match host mode")
        detected, _ = current_mode(worker)
        require(detected == req["mode"],
                f"Instrument mode mismatch: request {req['mode']}, actual {detected}")
        return req, preview, inputs
    if action == "run_method":
        req, preview, inputs = method_request(folder, extra)
        if host_mode in ("sim", "real"):
            require(req["mode"] == host_mode, "Requested mode does not match host mode")
        detected, _ = current_mode(worker)
        require(detected == req["mode"],
                f"Instrument mode mismatch: request {req['mode']}, actual {detected}")
        return req, preview, inputs
    raise ValueError("Unsupported job action")


def control_action(action, worker, timeout, extra=None, mode=None):
    try:
        if action == "status":
            result = dict(worker("status", timeout))
            result["ok"] = result.get("error") is None
            result["pending"] = read(PENDING) if PENDING.exists() else None
            return result
        if action == "list_methods":
            result = dict(worker("list-methods", timeout))
            result["ok"] = result.get("error") is None
            result["methods"] = result.get("runnable_methods", [])
            return result
        if action in ("pause", "resume", "stop"):
            result = dict(worker(action, timeout))
            result["ok"] = result.get("error") is None
            result["action"] = action
            return result
        if action == "clear_pending":
            status = dict(worker("status", timeout))
            state = status.get("state")
            if status.get("blocked_fatal"):
                return {"ok": False, "action": "clear_pending", "state": state,
                        "error": status.get("error") or "Fatal error cannot be cleared"}
            if state != "EditMode":
                return {"ok": False, "action": "clear_pending", "state": state,
                        "error": status.get("error") or f"Not in EditMode: {state}"}
            reset = dict(worker("reset-error", timeout))
            if reset.get("error") or reset.get("state") != "EditMode":
                return {"ok": False, "action": "clear_pending", "state": reset.get("state"),
                        "error": reset.get("error") or f"Not in EditMode: {reset.get('state')}"}
            cleared = PENDING.exists()
            PENDING.unlink(missing_ok=True)
            result = dict(reset)
            result.update(ok=True, action="clear_pending", cleared=cleared, error=None)
            return result
        if action == "switch_mode":
            if PENDING.exists():
                return {"ok": False, "action": "switch_mode",
                        "error": "Pending job. Confirm EditMode and use clear_pending before switching mode"}
            extra = extra or {}
            target = extra.get("mode")
            if target not in ("sim", "real"):
                return {"ok": False, "action": "switch_mode", "error": "Target mode must be sim or real"}
            script_timeout = extra.get("timeout", timeout)
            if type(script_timeout) is not int or not 1 <= script_timeout <= 3600:
                return {"ok": False, "action": "switch_mode", "error": "Invalid switch timeout"}
            status = dict(worker("status", timeout))
            state = status.get("state")
            if status.get("blocked_fatal") or status.get("blocked"):
                return {"ok": False, "action": "switch_mode", "state": state,
                        "error": status.get("error") or "Blocked session"}
            if state != "EditMode":
                return {"ok": False, "action": "switch_mode", "state": state,
                        "error": f"Not in EditMode: {state}"}
            switched = _run_switch_mode_script(target, script_timeout)
            if not switched.get("ok"):
                return {"ok": False, "action": "switch_mode", "state": state,
                        "error": switched.get("error") or "Mode switch failed"}
            refreshed = dict(worker("refresh-mode", timeout))
            if refreshed.get("error") or refreshed.get("state") != "EditMode":
                return {"ok": False, "action": "switch_mode", "state": refreshed.get("state"),
                        "error": refreshed.get("error") or f"Not in EditMode: {refreshed.get('state')}",
                        "switch": switched}
            detected = refreshed.get("detected_mode")
            if detected != target:
                return {"ok": False, "action": "switch_mode", "state": refreshed.get("state"),
                        "error": f"Instrument mode mismatch: requested {target}, detected {detected}",
                        "switch": switched}
            result = dict(refreshed)
            result.update(ok=True, action="switch_mode", target_mode=target,
                          changed=switched.get("changed"), switch=switched)
            return result
    except (OSError, ValueError, AttributeError, KeyError, TypeError, json.JSONDecodeError) as exc:
        return {"ok": False, "action": action, "error": str(exc)}
    return {"ok": False, "action": action, "error": "Unsupported action"}


def serve(listener, worker, pinned, key, prior_failure=None, *, manual_previous=None, preview_job=None,
          mode="auto", auto_answer_tips=True):
    # Public correlation ID, independent of the private endpoint key.
    resident_id = secrets.token_hex(16)
    host_mode = mode
    while True:
        try:
            conn, _ = listener.accept()
        except socket.timeout:
            continue
        except (OSError, StopIteration):
            return
        with conn:
            try:
                action, timeout, job, folder, extra = receive(conn, key)
            except (ValueError, KeyError, TypeError, OSError, json.JSONDecodeError) as exc:
                _send(conn, {"error": str(exc)})
                continue
            if action not in JOB_ACTIONS:
                result = control_action(action, worker, timeout, extra=extra, mode=host_mode)
                if action == "switch_mode" and result.get("ok"):
                    host_mode = result.get("detected_mode") or result.get("target_mode") or host_mode
                _send(conn, result)
                continue
            try:
                if PENDING.exists():
                    raise ValueError("Pending job. Confirm EditMode and use clear_pending before new work")
                req, preview, inputs = prepare_job(action, folder, extra, worker, pinned, preview_job, host_mode)
                require(pinned is None or inputs == pinned, "Does not match reviewed preview")
            except (ValueError, KeyError, TypeError, OSError, cli.BridgeError) as exc:
                _send(conn, {"error": str(exc)})
                continue
            with PENDING.open("x", encoding="utf-8") as stream:
                json.dump({"job": folder.name, "action": action, "started": time.time()}, stream)
            try:
                result = execute(worker, folder, inputs, req, preview, timeout, prior_failure=prior_failure,
                                 manual_previous=manual_previous, resident_id=resident_id,
                                 preview_job=preview_job, write_worklist=(action == "run_gwl"))
            except Exception as exc:  # Defensive: keep evidence and host alive.
                result = dict(job=folder.name, ok=False, stage="internal", run_requests=0,
                              error=f"{type(exc).__name__}: {exc}", warnings=[],
                              write_worklist=(action == "run_gwl"))
                save(folder / "evidence.json", result)
            if result.get("ok"):
                PENDING.unlink(missing_ok=True)
            _send(conn, {"job": folder.name, "ok": bool(result.get("ok")), "error": result.get("error")})
            try:
                with conn.makefile("rb") as stream:
                    stream.readline(5)
            except OSError:
                pass
            if prior_failure is not None or manual_previous is not None:
                return  # A reviewed recovery question is scoped to one run.


def host(folder=None, *, mode="auto", auto_answer_tips=True, failed_session_event=None,
         manual_previous=None):
    require(os.name == "nt", "Requires x64 Windows PowerShell on the FluentControl computer")
    require(mode in ("auto", "sim", "real"), "Mode must be auto, sim or real")
    require(not PENDING.exists(), "Pending job. Reconcile with AuditTrail before restarting")
    if failed_session_event is not None or manual_previous is not None:
        require(folder is not None, "--preview is required for reviewed recovery options")
    req = None
    pinned = None
    preview_job = None
    worker_method = ""
    verified = False
    expected = mode
    if folder is not None:
        folder = Path(folder)
        req, _, pinned = plan(folder, True)
        preview_job = folder.name
        worker_method = req["method"]
        verified = pinned["verified_zero_based_stored_tips"] is True
        if mode != "auto":
            require(mode == pinned["mode"], "Preview mode does not match host mode")
        expected = mode if mode != "auto" else pinned["mode"]
        if manual_previous is not None:
            require(failed_session_event is None and not pinned["verified_zero_based_stored_tips"],
                    "Manual decision and crash reconciliation are exclusive. Disable automated answers.")
    if manual_previous is not None:
        auto_answer_tips = False
    prior_failure = None
    if failed_session_event is not None:
        prior_failure = reconcile_crash(latest(AUDIT), req["method"], crash_record(failed_session_event))
        save(folder / "prior_failure.json", prior_failure)
    if pinned is not None:
        baseline_for(latest(AUDIT), prior_failure=prior_failure)
    # A stale endpoint is intentional after an unclean exit. No automatic takeover.
    with ENDPOINT.open("x", encoding="utf-8") as stream:
        json.dump({"starting": True}, stream)
    try:
        with socket.socket() as listener, (ROOT / "worker.log").open("ab") as log:
            listener.bind(("127.0.0.1", 0))
            worker = Worker(worker_method, verified, log,
                            reviewed_crash=prior_failure is not None or manual_previous is not None,
                            mode=expected, auto_answer_tips=auto_answer_tips)
            initial = worker("check", 30)
            require(not initial.get("error") and initial.get("state") == "EditMode",
                    initial.get("error") or "Not idle")
            detected = initial.get("detected_mode") or evidence.parse_mode(initial.get("mode"))
            require(detected in ("sim", "real"), "Ambiguous instrument mode")
            if expected in ("sim", "real"):
                require(detected == expected, "Instrument mode mismatch")
            if prior_failure:
                require(initial["pid"] == prior_failure["pid"] and initial["mode"] == prior_failure["expected_mode"],
                        "Wrong simulator after crash")
            if manual_previous is not None:
                evidence.check_manual_point(manual_previous["before"], manual_previous["method"],
                                            req["method"], initial["pid"], initial["mode"])
            listener.listen(1)
            key = secrets.token_hex(32)
            save(ENDPOINT, {"port": listener.getsockname()[1], "key": key})
            print("API V2 ready (mode=%s%s). Ctrl+C when idle to stop." % (
                expected, ", auto tips off" if not auto_answer_tips else ""), flush=True)
            serve(listener, worker, pinned, key, prior_failure, manual_previous=manual_previous,
                  preview_job=preview_job, mode=expected, auto_answer_tips=auto_answer_tips)
            if PENDING.exists():
                print("Unresolved request remains in pending.local.json. "
                      "Reconcile and clear_pending before restarting.", flush=True)
    finally:
        ENDPOINT.unlink(missing_ok=True)
