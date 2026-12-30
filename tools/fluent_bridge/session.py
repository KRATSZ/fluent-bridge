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
from datetime import datetime
from pathlib import Path

AUDIT = Path(r"C:\ProgramData\Tecan\VisionX\AuditTrail")
WORKER = Path(__file__).with_name("api_worker.ps1")
FINISHED = "RunModeRunFinished"
PREPARING = "RunModePreparingRun"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fingerprint(request, preview):
    carrier = request["carrier"]
    return dict(method=request["method"], profile=request["profile"], workspace=request["workspace"],
                target=request["worklist_target"], mode=request["mode"], gwl=digest(preview),
                method_sha256=digest(carrier["method_file"]), script_sha256=digest(carrier["script_file"]),
                deck_sha256=digest(request["deck"]))


def latest(directory):
    return max(directory.glob("AuditTrail_*.csv"), key=lambda p: p.stat().st_mtime_ns)


def records(path):
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    return [line for line in lines if line.strip() and not re.fullmatch(r"[a-fA-F0-9]{64}", line.strip())]


def baseline_for(path):
    lines = records(path)
    require("Date;User;Record Type;Method;Script;Statement;Remarks;Reason" in lines[:3],
            "Unrecognized AuditTrail header")
    for row in reversed(lines):
        if ";Run Status;" in row:
            fields = next(csv.reader([row], delimiter=";", strict=True))
            require(len(fields) == 8 and fields[2] == "Run Status" and
                    fields[6] in {"Run finished successfully.", "Run finished with abort.",
                                  "Run failed.", "Run aborted.", "Run finished with warning(s)."},
                    "Previous run unresolved. Reconcile before starting a new session")
            break
    return lines


def verify_audit(lines, method, target, start, end):
    events = []
    for row in csv.reader(lines, delimiter=";", strict=True):
        require(len(row) == 8, "Unsupported audit record")
        stamp, _, kind, name, _, statement, message, _ = row
        when = datetime.fromisoformat(stamp)
        require(start <= when <= end, "Audit outside current call")
        require(not re.search(r"\b(?:error|fatal|warning|exception|abort|recovery)\b", " ".join(row), re.I),
                "Audit contains a warning or error")
        if kind == "Run Status":
            require(name == method, "Overlapping or unexpected method")
            events.append(message)
        elif kind == "Statement":
            require(name == method, "Unexpected statement method")
            if statement == "LoadWorklist":
                source, delimiter, _ = message.partition(", Target file: ")
                require(delimiter and source == "Source file: " + str(target), "Wrong worklist")
                events.append("LoadWorklist")
    require(events == ["Running", "LoadWorklist", "Run finished successfully."],
            "Missing or ambiguous audit sequence")


class Worker:
    """Private stdin/stdout of a single resident .NET client, never a shell command stream."""

    def __init__(self, method, verified, log):
        args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(WORKER), "-Method", method]
        if verified:
            args.append("-VerifiedStoredTips")
        self.process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=log, encoding="utf-8", bufsize=1)
        self.replies = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            for line in self.process.stdout:
                self.replies.put(line)
        finally:
            self.replies.put(None)

    def __call__(self, command, timeout):
        expires_ms = int((time.time() + timeout) * 1000)
        self.process.stdin.write(f"{command} {expires_ms}\n")
        self.process.stdin.flush()
        try:
            raw = self.replies.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError(f"{command} timed out; do not retry") from exc
        require(raw is not None, "API worker disconnected; check worker.log")
        answer = json.loads(raw)
        require(answer["command"] in {command, "blocked"}, "Unexpected worker reply")
        return answer


def execute(call, run_dir, pinned, request, preview, timeout, audit_dir=AUDIT):
    """Caller holds the host-wide lock. Any failure latches the host for manual review."""
    report = dict(ok=False, driver="api-v2", mode_expected="sim", method=request["method"],
                  states=[], dialogs=[], run_clicked=False, run_requests=0, run_finished=False,
                  timings_ms={}, stage="preflight")
    evidence = run_dir / "evidence.json"
    target = Path(request["worklist_target"])
    started = time.monotonic()
    deadline = started + timeout

    def elapsed():
        return round((time.monotonic() - started) * 1000, 2)

    def step(command):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Deadline exceeded; do not resend")
        before = elapsed()
        reply = call(command, remaining)
        report["dialogs"] = reply["dialogs"]
        report["instrument_mode_ui"] = reply["mode"]
        require(not reply["error"], reply["error"])
        require(re.fullmatch(r"(?:Instrument Mode:\s*)?Simulated", (reply["mode"] or "").strip()),
                "Simulated mode not confirmed")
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
        while True:
            reply = step("poll")
            state = reply["state"]
            if state == goal and (goal != PREPARING or reply["ready"] is True):
                return
            require(state in allowed, f"Unexpected {report['stage']} state: {state}")
            time.sleep(0.1)

    def unchanged():
        require(pinned == fingerprint(request, preview), "Preview or carrier changed")
        require(digest(target) == pinned["gwl"], "Target worklist changed")

    try:
        require(pinned["mode"] == request["mode"] == "sim" and request["dry_run"] is False, "SIM only")
        require(pinned == fingerprint(request, preview), "Inputs differ from approved preview")
        require(step("check")["state"] == "EditMode", "Not idle")
        audit = latest(audit_dir)
        report["audit_file"] = str(audit)
        baseline = baseline_for(audit)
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
        window = datetime.now()
        window = window.replace(microsecond=window.microsecond // 1000 * 1000)
        step("prepare")
        wait_for(PREPARING, {"RunModePreRunChecks", PREPARING})
        unchanged()
        report.update(stage="run", run_requests=1)
        save(evidence, report)  # Record intent before the only possible RunMethod call.
        report["timings_ms"]["dispatch"] = elapsed()
        step("run")
        wait_for(FINISHED, {PREPARING, "RunModeBeginRun", "RunModeWaitingForSystem", "RunModeRunning"})
        report.update(stage="close", final_state=FINISHED, run_finished=True)
        step("close")
        wait_for("EditMode", {FINISHED})
        require(step("complete")["state"] == "EditMode", "EditMode not confirmed")
        report["stage"] = "audit"
        unchanged()
        require(latest(audit_dir) == audit, "Audit rotated; review both files manually")
        rows = records(audit)
        require(rows[:len(baseline)] == baseline, "Audit prefix changed")
        report["audit_new_lines"] = rows[len(baseline):]
        verify_audit(report["audit_new_lines"], request["method"], target, window, datetime.now())
        report.update(ok=True, stage="done", run_finished_with_warnings=False, audit_verified=True)
    except Exception as exc:
        report["error"] = str(exc) or type(exc).__name__
    report["timings_ms"]["total"] = elapsed()
    save(evidence, report)
    return report
