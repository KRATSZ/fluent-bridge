"""One pinned, pre-reviewed simulation. No device recovery, retries or mode changes."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import queue
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .evidence import (RECOVERY_ID, STATE_CHANNEL, audit_blockers, audit_warnings, aware_time,
                       check_manual_point, digest, parse_mode, parse_time, recovery_receipt, request_digest,
                       require, validate_dialogs, verify_audit, verify_auto_return)

AUDIT = Path(r"C:\ProgramData\Tecan\VisionX\AuditTrail")
LOGS = Path(r"C:\ProgramData\Tecan\LoggingServer\LogFiles")
WORKER = Path(__file__).with_name("api_worker.ps1")
FINISHED = "RunModeRunFinished"
PREPARING = "RunModePreparingRun"


def save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def fingerprint(request, preview=None):
    carrier = request.get("carrier") or {}
    deck = request.get("deck")
    return dict(method=request.get("method"), profile=request.get("profile"),
                workspace=request.get("workspace"), target=request.get("worklist_target"),
                mode=request.get("mode"), gwl=digest(preview) if preview is not None else None,
                script_name=carrier.get("script_name"), script_guid=carrier.get("script_guid"),
                verified_zero_based_stored_tips=request.get("verified_zero_based_stored_tips") is True,
                method_sha256=digest(carrier["method_file"]) if carrier.get("method_file") else None,
                script_sha256=digest(carrier["script_file"]) if carrier.get("script_file") else None,
                deck_sha256=digest(deck) if isinstance(deck, str) and deck and Path(deck).is_file() else None)


def latest(directory):
    return max(directory.glob("AuditTrail_*.csv"), key=lambda p: p.stat().st_mtime_ns)


def records(path):
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    return [line for line in lines if line.strip() and not re.fullmatch(r"[a-fA-F0-9]{64}", line.strip())]


def crash_record(record_id):
    """Read one reviewed Windows crash and verify a new, dedicated simulator in this session."""
    require(os.name == "nt" and type(record_id) is int and record_id > 0, "Expected local event record ID")
    script = r"""
$ErrorActionPreference = 'Stop'
$event = Get-WinEvent -LogName Application -FilterXPath '*[System[EventRecordID=RECORD_ID]]'
$sw = @(Get-CimInstance Win32_Process -Filter "Name='SystemSW.exe'")
$exe = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Tecan\FluentControl\SystemSW.exe'
if ($event.Id -ne 1000 -or $event.ProviderName -ne 'Application Error' -or
    $event.Properties[10].Value -ne $exe -or $sw.Count -ne 1 -or $sw[0].ExecutablePath -ne $exe -or
    $sw[0].CommandLine -cne ('"' + $exe + '" -sim') -or
    $sw[0].SessionId -ne (Get-Process -Id $PID).SessionId -or $sw[0].SessionId -eq 0) {
    throw 'Expected SystemSW crash and a dedicated interactive simulator'
}
[pscustomobject]@{
  record=$event.RecordId; failed_pid=$event.Properties[8].Value
  old_start=[datetime]::FromFileTime([long]$event.Properties[9].Value).ToString('s')
  crash=$event.TimeCreated.ToString('s'); pid=$sw[0].ProcessId
  sim_start=$sw[0].CreationDate.ToString('s')
} | ConvertTo-Json -Compress
"""
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                             script.replace("RECORD_ID", str(record_id))],
                            capture_output=True, check=True, timeout=20, encoding="utf-8")
    return json.loads(result.stdout)


def reconcile_crash(path, method, event):
    """Record the prior method as FAILED. Never resume it or edit the vendor audit."""
    lines = records(path)
    header = "Date;User;Record Type;Method;Script;Statement;Remarks;Reason"
    require(header in lines[:3], "Unknown audit header")
    rows = list(csv.reader(lines[lines.index(header)+1:], delimiter=";", strict=True))
    require(all(len(row) == 8 for row in rows), "Unrecognized audit during reconciliation")
    runs = [i for i, row in enumerate(rows) if row[2] == "Run Status"]
    require(runs and rows[runs[-1]][6] == "Running", "Expected interrupted run")
    previous = rows[runs[-1]]
    require(previous[3] and previous[3].casefold() != method.casefold(), "Cannot resume failed method")
    start, crash, sim = (parse_time(event[key]) for key in ("old_start", "crash", "sim_start"))
    require(start < parse_time(previous[0]) < crash < sim and event["failed_pid"] != event["pid"],
            "Crash does not cover previous run")
    tail = rows[runs[-1]+1:]
    require(all(parse_time(row[0]) < crash for row in tail if row[2] == "Statement" or row[3]),
            "Additional method activity after crash")
    lifecycle = [(parse_time(row[0]), row[6]) for row in tail if row[2] == "FluentControl Status"
                 and row[6] != "API Client connected"]
    require(len(lifecycle) >= 3, "Missing simulator handover")
    (closed, closing), (opened, startup), (connected, connection) = lifecycle[-3:]
    require(crash < closed < sim <= opened <= connected and closing.endswith(" FluentControl Closing")
            and startup.endswith(" FluentControl Started")
            and re.fullmatch(r"[\d.]+ Simulated instrument connected: USB:TECAN,FLUENT,[0-9]+", connection),
            "Missing clean close and new simulated connection")
    index = max(i for i, row in enumerate(tail) if row[6] == connection)
    require(all(row[2:] == ["FluentControl Status", "", "", "", "API Client connected", ""]
                for row in tail[index+1:]), "Unexpected activity since simulator connected")
    return dict(event, verdict="FAILED", failed_method=previous[3], failed_run_at=previous[0],
                expected_mode="Instrument Mode: Simulated (" + connection.split("USB:")[1] + ")",
                audit_file=path.name, line_count=len(lines), audit_prefix=request_digest(lines),
                physical_state_verified=False)


def baseline_for(path, *, prior_failure=None):
    lines = records(path)
    if prior_failure is not None:
        count = prior_failure["line_count"]
        require(prior_failure["verdict"] == "FAILED" and path.name == prior_failure["audit_file"]
                and request_digest(lines[:count]) == prior_failure["audit_prefix"], "Reconciled audit changed")
        require(all(next(csv.reader([line], delimiter=";"))[2:7] ==
                    ["FluentControl Status", "", "", "", "API Client connected"]
                    for line in lines[count:]), "Unexpected activity since reconciliation")
        return lines
    header = "Date;User;Record Type;Method;Script;Statement;Remarks;Reason"
    require(header in lines[:3], "Unrecognized AuditTrail header")
    for row in reversed(lines[lines.index(header) + 1:]):
        fields = next(csv.reader([row], delimiter=";", strict=True))
        require(len(fields) == 8, "Unrecognized previous audit record")
        if fields[2] == "Run Status":
            require(fields[6] in {"Run finished successfully.", "Run finished with abort.",
                                  "Run failed.", "Run aborted.", "Run finished with warning(s)."},
                    "Previous run unresolved. Reconcile before starting a new session")
            break
    return lines


class Worker:
    """Private stdin/stdout of a single resident .NET client, never a shell command stream."""

    def __init__(self, method="", verified=False, log=None, *, reviewed_crash=False, mode="auto",
                 auto_answer_tips=True):
        args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(WORKER)]
        if method:
            args += ["-Method", method]
        if reviewed_crash:
            args.append("-ReviewedCrash")
        if verified:
            args.append("-VerifiedStoredTips")
        args += ["-Mode", mode]
        if not auto_answer_tips:
            args += ["-AutoAnswerStoredTips", "false"]
        self.process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=log, encoding="utf-8", bufsize=1)
        self.replies = queue.Queue()
        self.task_method = None
        self.task_mode = None
        threading.Thread(target=self._read, daemon=True).start()

    def bind(self, method=None, mode=None):
        self.task_method = method or None
        self.task_mode = mode or None

    def _read(self):
        try:
            for line in self.process.stdout:
                self.replies.put(line)
        finally:
            self.replies.put(None)

    def __call__(self, command, timeout):
        expires_ms = int((time.time() + timeout) * 1000)
        payload = {"cmd": command, "expires": expires_ms}
        if self.task_method and command in ("check", "prepare"):
            payload["method"] = self.task_method
        if self.task_mode and command in ("check", "prepare", "run"):
            payload["mode"] = self.task_mode
        self.process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self.process.stdin.flush()
        try:
            raw = self.replies.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError(f"{command} timed out; do not retry") from exc
        require(raw is not None, "API worker disconnected; check worker.log")
        answer = json.loads(raw)
        require(answer.get("command") in {command, "blocked"}, "Unexpected worker reply")
        return answer


def log_cursor():
    path = max(LOGS.glob("LogFile *.ulf"), key=lambda p: p.stat().st_mtime_ns, default=None)
    return (path, path.stat()) if path else None


def completion_trace(cursor, deadline):
    require(cursor is not None, "Missing native state log at prepare")
    path, original = cursor
    flush_until = min(deadline, time.monotonic() + 3)
    while True:
        current = log_cursor()
        require(current and current[0] == path and os.path.samestat(original, current[1])
                and current[1].st_size >= original.st_size, "Native state log rotated or truncated")
        with path.open("rb") as stream:
            stream.seek(original.st_size)
            lines = stream.read().decode("utf-8").splitlines()
        states = [line for line in lines if STATE_CHANNEL in line]
        if any("to 'EditMode'." in line for line in states) or time.monotonic() >= flush_until:
            return states
        time.sleep(0.1)


def execute(call, run_dir, pinned, request, preview, timeout, audit_dir=AUDIT, *, prior_failure=None,
            manual_previous=None, resident_id=None, preview_job=None, write_worklist=True):
    """Caller holds the host-wide lock. Failures are recorded; uncertain runs stay pending."""
    report = dict(started_at=datetime.now(timezone.utc).isoformat(), job=run_dir.name, inputs=pinned,
                  request_sha256=request_digest(request),
                  ok=False, driver="api-v2", mode_expected=request.get("mode"), method=request.get("method"),
                  write_worklist=bool(write_worklist), warnings=[], states=[], dialogs=[], run_clicked=False,
                  run_requests=0, run_finished=False, run_finished_with_warnings=False,
                  timings_ms={}, stage="preflight")
    if resident_id is not None and preview_job is not None:
        report.update(resident_id=resident_id, preview_job=preview_job)
    evidence = run_dir / "evidence.json"
    target = Path(request["worklist_target"]) if request.get("worklist_target") else None
    started = time.perf_counter()
    deadline = time.monotonic() + timeout
    manual = manual_previous is not None
    wait_for_choice = manual or prior_failure is not None
    decision_at = None
    bind = getattr(call, "bind", None)
    if bind is not None:
        bind(method=request.get("method"), mode=request.get("mode"))

    def elapsed():
        return round((time.perf_counter() - started) * 1000, 2)

    def step(command):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Deadline exceeded; do not resend")
        before = elapsed()
        reply = call(command, remaining)
        report["dialogs"] = reply["dialogs"]
        require(reply["mode"] == report.setdefault("instrument_mode_ui", reply["mode"]),
                "Instrument mode label changed")
        detected = reply.get("detected_mode")
        if detected is None:
            detected = parse_mode(reply["mode"])
        require(detected == request.get("mode"),
                f"Instrument mode mismatch: requested {request.get('mode')}, actual {detected}")
        require(not reply["error"], reply["error"])
        validate_dialogs(reply["dialogs"], pinned.get("verified_zero_based_stored_tips", False),
                         reviewed_crash=wait_for_choice)
        require(type(reply["pid"]) is int and reply["pid"] > 0, "Missing SystemSW PID")
        require(reply["pid"] == report.setdefault("pid", reply["pid"]), "SystemSW changed")
        require(time.monotonic() <= deadline, "Late API reply; do not retry")
        if command != "poll":
            report["timings_ms"][command] = round(elapsed() - before, 2)
        states = report["states"]
        state = reply["state"]
        if state and (not states or states[-1]["state"] != state):
            states.append(dict(state=state, ms=elapsed()))
        return reply

    def wait_for(goal, allowed):
        idle_until = time.monotonic() + 5
        while True:
            reply = step("poll")
            state = reply["state"]
            if (goal == PREPARING and state == "EditMode" and len(report["states"]) == 1
                    and time.monotonic() < idle_until):
                time.sleep(0.05)
                continue
            if state == goal and (goal != PREPARING or reply["ready"] is True):
                return state
            if (goal == FINISHED and state == "EditMode" and len(report["states"]) >= 2
                    and report["states"][-2]["state"] == "RunModeRunning"):
                return state
            require(state in allowed, f"Unexpected {report['stage']} state: {state}")
            time.sleep(0.05 if goal == PREPARING else 0.1)

    def unchanged():
        require(pinned == fingerprint(request, preview if write_worklist else None),
                "Preview or carrier changed")
        if write_worklist:
            require(target is not None and digest(target) == pinned["gwl"], "Target worklist changed")

    try:
        require(request["job"] == run_dir.name, "Job mismatch")
        require(request.get("mode") in ("sim", "real"), "Invalid mode")
        require(pinned["mode"] == request["mode"] and request["dry_run"] is False, "Mode mismatch or dry run")
        require(pinned == fingerprint(request, preview if write_worklist else None),
                "Inputs differ from approved preview")
        require(not manual or (write_worklist and prior_failure is None
                               and pinned["verified_zero_based_stored_tips"] is False),
                "Manual decision requires a separate, non-answering session")
        require(step("check")["state"] == "EditMode", "Not idle")
        if manual:
            snapshot = manual_previous["before"]
            check_manual_point(snapshot, manual_previous["method"], request["method"], report["pid"],
                               report["instrument_mode_ui"])
            age = aware_time(report["started_at"]) - aware_time(snapshot["captured_at"])
            require(0 <= age.total_seconds() <= 300, "Stale simulator snapshot")
        try:
            audit = latest(audit_dir)
        except (OSError, ValueError):
            audit = None
        report["audit_file"] = str(audit) if audit is not None else None
        baseline = None
        audit_identity = None
        if audit is not None:
            baseline = baseline_for(audit, prior_failure=prior_failure)
            stat = audit.stat()
            audit_identity = (stat.st_dev, stat.st_ino)
            if prior_failure is not None:
                require(report["pid"] == prior_failure["pid"] and
                        report["instrument_mode_ui"] == prior_failure["expected_mode"], "Simulator changed")
                report["prior_failure"] = prior_failure
        elif prior_failure is not None or manual:
            raise ValueError("Missing audit file for reviewed recovery")
        cursor = log_cursor()
        if wait_for_choice:
            require(cursor is not None, "Missing recovery log")
            log, offset = cursor[0], cursor[1].st_size
        if write_worklist:
            if target.exists():
                (run_dir / "previous_worklist.gwl").write_bytes(target.read_bytes())
            payload = preview.read_bytes()
            require(hashlib.sha256(payload).hexdigest() == pinned["gwl"], "Preview changed")
            temp = target.with_name("." + target.name + ".pending.gwl")
            with temp.open("xb") as stream:
                stream.write(payload)
            os.replace(temp, target)
        unchanged()
        report["stage"] = "prepare"
        save(evidence, report)
        window = datetime.now().astimezone()
        report["audit_started_at"] = window.isoformat()
        step("prepare")
        before = elapsed()
        wait_for(PREPARING, {"RunModePreRunChecks", "RunModeWaitingForSystem", PREPARING})
        report["timings_ms"]["prepare_wait"] = round(elapsed() - before, 2)
        if wait_for_choice:
            require(len(report["dialogs"]) == 1 and report["dialogs"][0].get("deferred") is True,
                    "Expected a reviewed recovery prompt before running")
            if manual:
                report["manual_previous"] = manual_previous
            action = "discard" if manual else "keep"
            flush_until = min(deadline, time.monotonic() + 5)
            while True:
                with log.open("rb") as stream:
                    stream.seek(offset)
                    entries = re.findall(r"<Log [^>]+/>", stream.read().decode("utf-8"))
                receipt = [line for line in entries if RECOVERY_ID in line and
                           'Channel="Tecan/Fluent Control/Scripting/Common Dialog"' in line]
                if len(receipt) >= 2 or time.monotonic() >= flush_until:
                    break
                time.sleep(0.1)
            decision_at = datetime.now().astimezone()
            report[action + "_log"] = receipt
            report[action + "_checked_at"] = decision_at.isoformat()
            recovery_receipt(receipt, window, decision_at, discard=manual)
            require(records(audit) == baseline, "Audit changed during recovery decision")
            report["timings_ms"][action + "_check"] = round(elapsed() - before - report["timings_ms"]["prepare_wait"], 2)
        unchanged()
        if audit is not None:
            current = latest(audit_dir)
            stat = current.stat() if current == audit else None
            require(current == audit and (stat.st_dev, stat.st_ino) == audit_identity
                    and records(audit) == baseline,
                    "Audit changed before Run; check for concurrent activity")
        report.update(stage="run", run_requests=1)
        save(evidence, report)  # Record intent before the only possible RunMethod call.
        report["timings_ms"]["dispatch"] = elapsed()
        requested_at = datetime.now().astimezone()
        step("run")
        before = elapsed()
        # Waiting for a tip prompt does not authorize answering it or resetting any counter.
        terminal = wait_for(FINISHED, {PREPARING, "RunModeResetTips", "RunModeBeginRun",
                                       "RunModeWaitingForSystem", "RunModeRunning"})
        report["timings_ms"]["run_wait"] = round(elapsed() - before, 2)
        report["stage"] = "close"
        if terminal == FINISHED:
            report.update(final_state=FINISHED, run_finished=True)
            if step("close")["state"] == "EditMode":
                report["timings_ms"]["close_check"] = report["timings_ms"]["close"]
                report["timings_ms"]["close"] = 0
        else:
            report["timings_ms"]["close"] = 0
            report["auto_return"] = dict(pid=report["pid"], method=request["method"],
                                         requested_at=requested_at.isoformat(),
                                         observed_at=datetime.now().astimezone().isoformat())
        before = elapsed()
        if terminal == FINISHED:
            wait_for("EditMode", {FINISHED})
        require(step("complete")["state"] == "EditMode", "EditMode not confirmed")
        report["timings_ms"]["close_wait"] = round(elapsed() - before, 2)
        report["stage"] = "audit"
        before = elapsed()
        unchanged()
        audit_end = datetime.now().astimezone()
        report["audit_ended_at"] = audit_end.isoformat()
        audit_problem = None
        if audit is None:
            audit_problem = "Audit file missing before run; audit verification skipped"
        else:
            try:
                current_audit = latest(audit_dir)
            except (OSError, ValueError):
                current_audit = None
            if current_audit is None:
                audit_problem = "Audit file missing after run; audit verification skipped"
            elif current_audit != audit:
                audit_problem = "Audit file rotated; audit verification skipped"
            else:
                stat = current_audit.stat()
                if (stat.st_dev, stat.st_ino) != audit_identity:
                    audit_problem = "Audit file rotated; audit verification skipped"
        if audit_problem is not None:
            report["warnings"].append(audit_problem)
            report["audit_new_lines"] = []
            report["audit_verified"] = False
            if "auto_return" in report:
                try:
                    report["auto_return"]["transitions"] = completion_trace(cursor, deadline)
                except Exception as trace_exc:
                    report["warnings"].append("Native state trace unavailable: " + str(trace_exc))
                report.update(final_state=FINISHED, run_finished=True)
        else:
            if "auto_return" in report:
                report["auto_return"]["transitions"] = completion_trace(cursor, deadline)
            rows = records(audit)
            require(rows[:len(baseline)] == baseline, "Audit prefix changed")
            report["audit_new_lines"] = rows[len(baseline):]
            warnings = audit_warnings(report["audit_new_lines"], request["method"])
            blockers = audit_blockers(report["audit_new_lines"], request["method"])
            if "Run finished with warning(s)." in warnings:
                report["run_finished_with_warnings"] = True
            report["warnings"].extend(warnings)
            require(not blockers, "Audit rejected: " + " / ".join(blockers))
            times = verify_audit(report["audit_new_lines"], request["method"], target, window, audit_end,
                                 script=pinned.get("script_name"), decision_at=decision_at,
                                 expect_worklist=write_worklist)
            if "auto_return" in report:
                verify_auto_return(report, times, window, audit_end)
                report.update(final_state=FINISHED, run_finished=True)
            report["audit_verified"] = True
        require(time.monotonic() <= deadline, "Audit exceeded deadline")
        report["timings_ms"]["audit"] = round(elapsed() - before, 2)
        report["warnings"] = list(dict.fromkeys(report["warnings"]))
        report.update(ok=True, stage="done")
    except Exception as exc:
        report["error"] = str(exc) or type(exc).__name__
    report["ended_at"] = datetime.now(timezone.utc).isoformat()
    report["timings_ms"]["total"] = elapsed()
    save(evidence, report)
    return report
