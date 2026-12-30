"""Local configuration fingerprints and checks for one archived driver invocation."""
from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET


def require(condition, message):
    if not condition:
        raise ValueError(message)


def payload(root):
    if root.tag.split("}")[-1] == "VxData":
        nodes = root.findall("{*}Payload")
        require(len(nodes) == 1, "Expected one XML payload")
        return nodes[0]
    return root


def object_name(root):
    names = payload(root).findall("{*}ObjectName")
    require(len(names) == 1 and (names[0].text or "").strip(), "Missing or ambiguous ObjectName")
    return names[0].text.strip()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def request_digest(request):
    data = json.dumps(request, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def read_object(path):
    obj = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(obj, dict):
        raise ValueError(f"{path} 需要 JSON 对象")
    return obj


def _values(root, tag):
    return [(n.text or "").strip() for n in root.iter()
            if n.tag.split("}")[-1] == tag and (n.text or "").strip()]


def references(root, kind):
    return [ref for ref in root.findall(".//{*}Reference")
            if ref.findtext("{*}TypeId", "").strip().casefold() == kind]


def reference_name(ref):
    """A GUID-only reference is valid, but never pick one of several names."""
    names = ref.findall("{*}ObjectName")
    require(len(names) <= 1, "Ambiguous reference ObjectName")
    return (names[0].text or "").strip() if names else ""


def snapshot(script, *, method=None, deck=None, worklist=None):
    """Keep script deltas separate from the base workspace. Never follow XML paths."""
    raw = Path(script).read_bytes()
    root = ET.fromstring(raw)
    data = {"script_sha256": hashlib.sha256(raw).hexdigest(),
            "script_name": object_name(root),
            "workspace": [reference_name(ref) for ref in references(root, "worktableworkspace")],
            "worklist_paths": [(node.text or "").strip().strip("\"' ")
                               for node in root.findall(".//{*}WorklistPath")],
            "tool_types": _values(root, "DitiType"),
            "liquid_classes": _values(root, "LiquidClassName"),
            "delta_jobs": []}
    for node in root.iter():
        if not (node.text or "").lstrip().startswith("<VxWorkspaceDelta"):
            continue
        delta = ET.fromstring(node.text.strip())
        for job in delta.findall(".//{*}Job"):
            data["delta_jobs"].append({"values": _values(job, "Value"),
                                       "locations": _values(job, "Location"),
                                       "base_ids": _values(job, "BaseLocationIdentifier")})
    if len(data["worklist_paths"]) != 1 or not data["worklist_paths"][0]:
        raise ValueError("工作单路径缺失或不唯一")
    if method is not None:
        raw = Path(method).read_bytes()
        root = ET.fromstring(raw)
        refs = references(root, "script")
        ids = [ref.findtext("{*}Guid", "").strip() for ref in refs]
        if len(ids) != 1 or not ids[0] or ids[0].casefold() != Path(script).stem.casefold():
            raise ValueError("方法与脚本引用不唯一或不匹配")
        name = reference_name(refs[0])
        require(not name or name == data["script_name"], "方法引用名称与脚本 ObjectName 不一致")
        data.update(method_sha256=hashlib.sha256(raw).hexdigest(),
                    method=object_name(root), script_guid=ids[0])
    for key, path in (("deck_sha256", deck), ("worklist_sha256", worklist)):
        if path is not None:
            data[key] = digest(path)
    return data


def diff(old, new):
    return {key: {"before": old.get(key), "after": new.get(key)}
            for key in sorted(old.keys() | new.keys()) if old.get(key) != new.get(key)}


def parse_time(value):
    require(isinstance(value, str), "Missing timestamp")
    # .NET "o" has seven fractional digits, Python 3.10 accepts at most six.
    value = re.sub(r"(\.\d{6})\d+(?=Z|[+-]|$)", r"\1", value.replace("Z", "+00:00"))
    return datetime.fromisoformat(value)


FATAL_STATUSES = {"Run failed.", "Run aborted.", "Run finished with abort."}
WARNING_STATUSES = {"Recovery Starting run", "Run finished with warning(s)."}
AUDIT_ERROR = re.compile(r"\b(?:error|fatal|exception)\b", re.I)


def _audit_rows(lines):
    require(isinstance(lines, list) and all(isinstance(line, str) for line in lines), "Missing audit")
    rows = []
    for row in csv.reader(lines, delimiter=";", strict=True):
        if len(row) == 8:
            rows.append(row)
    return rows


def audit_warnings(lines, method):
    """Known non-fatal status rows that must be reported as warnings."""
    return [row[6] for row in _audit_rows(lines)
            if row[2] == "Run Status" and row[3] == method and row[6] in WARNING_STATUSES]


def audit_blockers(lines, method):
    """Explain fatal status/error rows, including on older failed archives. Never grants a pass."""
    blockers = []
    for row in _audit_rows(lines):
        if row[2] == "Run Status" and row[3] == method and row[6] in WARNING_STATUSES:
            continue
        if row[2] == "Run Status" and row[3] == method and row[6] in FATAL_STATUSES:
            blockers.append(row[6])
        elif AUDIT_ERROR.search(" ".join(row)):
            blockers.append(row[6] or row[2])
    return blockers


def _vendor_time(value, start):
    stamp = parse_time(value)
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=start.tzinfo)


def _millisecond(stamp):
    # Vendor timestamps are truncated to milliseconds.
    return stamp.replace(microsecond=stamp.microsecond // 1000 * 1000)


def verify_audit(lines, method, target, start, end, *, script, decision_at=None, expect_worklist=True):
    require(isinstance(lines, list) and all(isinstance(line, str) for line in lines), "Missing audit")
    events = []
    times = []
    previous = _millisecond(start)
    for row in csv.reader(lines, delimiter=";", strict=True):
        require(len(row) == 8, "Unsupported audit record")
        stamp, _, kind, name, actual_script, statement, message, _ = row
        when = _vendor_time(stamp, start)
        require(previous <= when <= end, "Audit outside current call or out of order")
        previous = when
        if kind in {"Run Status", "Statement"} and actual_script:
            require(actual_script == script, "Unexpected audit script")
        benign = kind == "Run Status" and message in WARNING_STATUSES
        checked = " ".join(row[:6] + row[7:]) if benign else " ".join(row)
        require(not re.search(r"\b(?:error|fatal|warning|exception|abort|recovery)\b", checked, re.I),
                "Audit contains a warning or error")
        if kind == "Run Status":
            require(name == method, "Overlapping or unexpected method")
            if message == "Recovery Starting run":
                continue
            if message == "Running" and decision_at is not None:
                require(when >= decision_at or when == _millisecond(decision_at), "Running before recovery check")
            events.append((kind, message))
            times.append(when)
        elif kind == "Statement":
            require(name == method, "Unexpected statement method")
            if statement == "LoadWorklist":
                if not expect_worklist:
                    continue
                require(script and actual_script == script, "Missing or wrong LoadWorklist script")
                source, delimiter, _ = message.partition(", Target file: ")
                require(delimiter and source == "Source file: " + str(target), "Wrong worklist")
                events.append((kind, statement))
                times.append(when)
        else:
            require(kind == "Datastore Change" and not any((name, actual_script, statement)),
                    "Unexpected audit record or connection change")
    terminal = {"Run finished successfully.", "Run finished with warning(s)."}
    if expect_worklist:
        require(len(events) == 3 and events[0] == ("Run Status", "Running")
                and events[1] == ("Statement", "LoadWorklist")
                and events[2][0] == "Run Status" and events[2][1] in terminal,
                "Missing or ambiguous audit sequence")
    else:
        require(len(events) == 2 and events[0] == ("Run Status", "Running")
                and events[1][0] == "Run Status" and events[1][1] in terminal,
                "Missing or ambiguous audit sequence")
    return times


STATE_CHANNEL = "Tecan/Fluent Control/Developer/StateMachine"


def verify_auto_return(proof, audit_times, window, end):
    """The API sampled Running then EditMode. Require the missing native transitions independently."""
    trace = proof["auto_return"]
    require(isinstance(trace, dict) and type(trace["pid"]) is int and trace["pid"] == proof["pid"]
            and trace["method"] == proof["method"] and type(proof["timings_ms"]["close"]) in (int, float)
            and proof["timings_ms"]["close"] == 0,
            "Wrong automatic completion context")
    dispatch = aware_time(trace["requested_at"])
    observed = aware_time(trace["observed_at"])
    require(window <= dispatch <= observed <= end, "Invalid automatic return window")
    lines = trace["transitions"]
    require(isinstance(lines, list) and 4 <= len(lines) <= 8, "Incomplete native state trace")
    path = ["EditMode"]
    stamps = {}
    previous, number = _millisecond(window), -1
    for line in lines:
        require(isinstance(line, str), "Invalid native state record")
        try:
            row = ET.fromstring(line)
        except ET.ParseError as exc:
            raise ValueError("Malformed native state record") from exc
        when = _vendor_time(row.get("TimeStamp"), window)
        msg_id = row.get("MsgID", "")
        match = re.fullmatch(r"State changed from '(\w+)' to '(\w+)'\.", row.get("Message", ""))
        require(row.tag == "Log" and row.get("Channel") == STATE_CHANNEL and row.get("Severity") == "Info"
                and row.get("Type") == "GeneralMessage" and msg_id.isdecimal() and int(msg_id) > number
                and previous <= when <= observed and match and match[1] == path[-1],
                "Unexpected native state, severity or order")
        number, previous = int(msg_id), when
        path.append(match[2])
        stamps[match[2]] = when
    require(re.fullmatch(r"EditMode (?:RunModePreRunChecks )?RunModePreparingRun "
                         r"(?:RunModeResetTips )?(?:RunModeWaitingForSystem )?(?:RunModeBeginRun )?"
                         r"RunModeRunning RunModeRunFinished EditMode", " ".join(path)),
            "Unconfirmed native completion")
    # A poll may skip intermediate states, but cannot add or reorder them.
    iterator = iter(path)
    require(all(item["state"] in iterator for item in proof["states"]), "Poll and native states disagree")
    running, success = audit_times[0], audit_times[-1]
    loaded = audit_times[1] if len(audit_times) == 3 else None
    if loaded is None:
        require(stamps["RunModePreparingRun"] <= dispatch
                and _millisecond(dispatch) <= stamps["RunModeRunning"] <= running
                <= stamps["RunModeRunFinished"] <= success <= stamps["EditMode"],
                "Native completion does not match this run's audit")
    else:
        require(stamps["RunModePreparingRun"] <= dispatch
                and _millisecond(dispatch) <= stamps["RunModeRunning"] <= running <= loaded
                <= stamps["RunModeRunFinished"] <= success <= stamps["EditMode"],
                "Native completion does not match this run's audit")


def aware_time(value):
    stamp = parse_time(value)
    require(stamp.tzinfo is not None, "Missing timestamp offset")
    return stamp


def simulated(mode):
    return isinstance(mode, str) and bool(re.fullmatch(
        r"(?:Instrument Mode: *)?Simulated(?: \(TECAN,FLUENT,[0-9]+\))?", mode.strip()))


def real_mode(mode):
    return isinstance(mode, str) and bool(re.fullmatch(
        r"(?:Instrument Mode: *)?Real(?: \(TECAN,FLUENT,[0-9]+\))?", mode.strip()))


def parse_mode(label):
    """Return 'sim', 'real' or None. Mixed or ambiguous labels never qualify."""
    if not isinstance(label, str):
        return None
    if simulated(label):
        return "sim"
    if real_mode(label):
        return "real"
    return None


RECOVERY_ID = "VX_RUNTM_002_020"
RECOVERY_LABEL = re.compile(r"\bMethod\s+to\s+recover\b", re.I)
RECOVERY_BODY = ("A different method has a saved Recovery Point. Do you want to discard it? "
                 "Discard = Run with Method Recovery active Keep = Run with Method Recovery disabled, "
                 "and keep the saved Recovery Point")


def recovery_receipt(lines, start, end, *, discard=False):
    """Read the prompt and actual response from the local LoggingServer XML."""
    require(isinstance(lines, list) and len(lines) == 2, "Missing or repeated recovery prompt/response")
    messages = []
    last = _millisecond(start)
    for line in lines:
        require(isinstance(line, str), "Malformed dialog log")
        try:
            row = ET.fromstring(line)
        except ET.ParseError as exc:
            raise ValueError("Malformed dialog log") from exc
        stamp = _vendor_time(row.get("TimeStamp"), start)
        require(row.tag == "Log" and row.get("Channel") == "Tecan/Fluent Control/Scripting/Common Dialog"
                and row.get("Severity") == "Info" and last <= stamp <= end, "Wrong dialog log or time")
        last = stamp
        messages.append(" ".join(row.get("Message", "").split()))
    choice = "Discard Previous" if discard else "Keep Previous"
    require(messages[0] == f"ErrorID: {RECOVERY_ID}, Description: {RECOVERY_BODY}" and
            messages[1].replace(" .", ".") == f"Button '{choice}' has been pressed for dialog "
            f"{RECOVERY_ID} / {RECOVERY_BODY}.", f"Missing native receipt for {choice}")


def _touch_text(snapshot):
    dialogs = snapshot["dialogs"]
    require(isinstance(dialogs, list) and len(dialogs) == 1 and isinstance(dialogs[0], dict)
            and dialogs[0]["title"] == "TouchTools" and dialogs[0]["body_complete"] is True
            and isinstance(dialogs[0]["body_text"], str), "Missing complete TouchTools text")
    return dialogs[0]["body_text"]


def check_manual_point(snapshot, previous, method, pid, mode):
    require(isinstance(previous, str) and previous.strip() and previous == previous.strip()
            and previous.casefold() != method.casefold(), "Expected a different saved method")
    require(snapshot["systemsw_running"] is True and snapshot["systemsw_pids"] == [pid]
            and type(snapshot["systemsw_pids"][0]) is int and snapshot["main_window_title"] == "FluentControl"
            and parse_mode(mode) is not None and snapshot["instrument_mode_ui"] == mode, "Simulator changed")
    body = _touch_text(snapshot)
    require(len(RECOVERY_LABEL.findall(body)) == 1 and "Method to recover: " + previous in body.splitlines(),
            "Saved method not uniquely confirmed")


def check_manual_removal(snapshot):
    body = _touch_text(snapshot)
    require("Method Starter" in body.splitlines() and not RECOVERY_LABEL.search(body),
            "Cannot confirm removal of the old recovery point")


def validate_dialogs(dialogs, verified, *, reviewed_crash=False):
    require(isinstance(dialogs, list) and len(dialogs) <= 1, "Unknown or repeated dialog")
    if not dialogs:
        return
    item = dialogs[0]
    if reviewed_crash and isinstance(item, dict) and item.get("deferred") is True:
        require(item.get("id") == RECOVERY_ID and isinstance(item.get("body"), str)
                and " ".join(item["body"].split()) == RECOVERY_BODY and item.get("answered") is False
                and item.get("candidate") == -1
                and item.get("buttons") == [None, "Discard Previous", "Keep Previous", "Cancel"],
                "Unexpected recovery dialog")
        return
    require(isinstance(item, dict) and item.get("answered") is True
            and item.get("id") == "VX_APPFR_011_003"
            and item.get("body") == "Start run with stored DiTi positions? Select No if you want to run with fresh DiTis."
            and item.get("buttons") in (["Yes", "No"], ["No", "Yes"])
            and type(item.get("candidate")) is int and item["candidate"] == item["buttons"].index("Yes"),
            "Unconfirmed dialog answer")


def validate_simulation(proof):
    """Recheck the actual audit records independently of the live worker's verdict."""
    mode = proof.get("mode_expected")
    require(proof.get("driver") == "api-v2" and mode in ("sim", "real")
            and parse_mode(proof.get("instrument_mode_ui")) == mode, "Expected V2 instrument mode")
    write_worklist = proof.get("write_worklist", True)
    require(type(write_worklist) is bool, "Invalid worklist flag")
    warnings = proof.get("warnings", [])
    require(isinstance(warnings, list) and all(isinstance(item, str) for item in warnings),
            "Invalid warning list")
    require(proof.get("ok") is True and proof.get("stage") == "done" and not proof.get("error")
            and proof.get("audit_verified") is True and proof.get("run_clicked") is False
            and type(proof.get("run_requests")) is int and proof["run_requests"] == 1
            and proof.get("run_finished") is True
            and type(proof.get("run_finished_with_warnings")) is bool,
            "Unconfirmed run outcome")
    if proof["run_finished_with_warnings"]:
        require(any("Run finished with warning(s)." in line for line in proof.get("audit_new_lines", [])),
                "Missing warning terminal in audit")
    require(type(proof.get("pid")) is int and proof["pid"] > 0, "Missing SystemSW PID")
    states = [item["state"] for item in proof["states"]]
    require(all(isinstance(s, str) and s.isalnum() for s in states), "Invalid state name")
    terminal = "RunModeRunning EditMode" if "auto_return" in proof else "RunModeRunFinished EditMode"
    require(proof["final_state"] == "RunModeRunFinished" and re.fullmatch(
            r"EditMode (?:RunModePreRunChecks )?RunModePreparingRun "
            r"(?:RunModeResetTips )?(?:(?:RunModeBeginRun|RunModeWaitingForSystem|RunModeRunning) )*"
            + terminal,
            " ".join(states)),
            "Incomplete state sequence")
    start, window, end, finished = (aware_time(proof[k]) for k in
                                   ("started_at", "audit_started_at", "audit_ended_at", "ended_at"))
    require(start <= window <= end <= finished, "Invalid run time window")
    pin = proof["inputs"]
    prior = proof.get("prior_failure")
    manual = proof.get("manual_previous")
    require(prior is None or manual is None, "Conflicting recovery policies")
    if manual is None:
        require("discard_log" not in proof and "discard_checked_at" not in proof, "Unexpected discard receipt")
    if prior is None:
        require("keep_log" not in proof and "keep_checked_at" not in proof, "Unexpected keep receipt")
    boundary = None
    validate_dialogs(proof["dialogs"], pin["verified_zero_based_stored_tips"],
                     reviewed_crash=prior is not None or manual is not None)
    if manual is not None:
        require(isinstance(manual, dict) and pin["verified_zero_based_stored_tips"] is False
                and len(proof["dialogs"]) == 1 and proof["dialogs"][0].get("deferred") is True,
                "Missing manual recovery decision")
        check_manual_point(manual["before"], manual["method"], proof["method"], proof["pid"],
                           proof["instrument_mode_ui"])
        boundary = aware_time(proof["discard_checked_at"])
        age = start - aware_time(manual["before"]["captured_at"])
        require(0 <= age.total_seconds() <= 300 and window <= boundary <= end,
                "Invalid decision window")
        recovery_receipt(proof["discard_log"], window, boundary, discard=True)
    if prior is not None:
        require(isinstance(prior, dict) and prior["verdict"] == "FAILED" and prior["pid"] == proof["pid"]
                and prior["physical_state_verified"] is False and prior["expected_mode"] == proof["instrument_mode_ui"]
                and prior["failed_method"] != proof["method"] and len(proof["dialogs"]) == 1
                and proof["dialogs"][0].get("deferred") is True, "Missing reviewed recovery")
        boundary = aware_time(proof["keep_checked_at"])
        require(window <= boundary <= end, "Invalid recovery window")
        recovery_receipt(proof["keep_log"], window, boundary)
    require(pin["method"] == proof["method"] and pin["mode"] == mode, "Method or mode mismatch")
    times = verify_audit(proof["audit_new_lines"], pin["method"], pin["target"], window, end,
                         script=pin["script_name"], decision_at=boundary, expect_worklist=write_worklist)
    if "auto_return" in proof:
        verify_auto_return(proof, times, window, end)
    return start, finished


def _archive_inputs(folder, proof):
    """Read each fixed input once. Never open a path supplied by the archive."""
    request = read_object(folder / "request.json")
    pin = read_object(folder / "inputs.json")
    write_worklist = proof.get("write_worklist", True)
    require(type(write_worklist) is bool, "Invalid worklist flag")
    worklist = (folder / "nlrun_normalized.gwl").read_bytes() if write_worklist else None
    require(request["job"] == proof["job"] == folder.name and request["dry_run"] is False,
            "Wrong job or preview")
    require(proof["request_sha256"] == request_digest(request), "Archived request changed")
    for key in ("method_sha256", "script_sha256", "deck_sha256"):
        value = pin.get(key)
        if write_worklist:
            require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value),
                    f"Missing or invalid input digest: {key}")
        else:
            require(value is None or (isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)),
                    f"Invalid input digest: {key}")
    if write_worklist:
        require(pin == proof["inputs"] and pin.get("gwl") == hashlib.sha256(worklist).hexdigest(),
                "Archived inputs or worklist changed")
    else:
        require(pin == proof["inputs"] and pin.get("gwl") is None, "Archived inputs changed")
    policy = pin["verified_zero_based_stored_tips"]
    require(type(policy) is bool and request["verified_zero_based_stored_tips"] is policy
            and proof["inputs"]["verified_zero_based_stored_tips"] is policy, "Dialog policy mismatch")
    for key in ("method", "mode"):
        require(isinstance(pin.get(key), str) and pin[key].strip() and request.get(key) == pin[key],
                f"Request mismatch: {key}")
    require(pin["mode"] in ("sim", "real"), "Unsupported mode")
    if write_worklist:
        for key in ("workspace", "profile"):
            require(isinstance(pin[key], str) and pin[key].strip() and request[key] == pin[key],
                    f"Request mismatch: {key}")
        require(isinstance(pin["target"], str) and pin["target"].strip()
                and request["worklist_target"] == pin["target"], "Target mismatch")
        for key in ("script_name", "script_guid"):
            require(isinstance(pin[key], str) and pin[key].strip() and request["carrier"][key] == pin[key],
                    f"Script mismatch: {key}")
    else:
        for key, request_key in (("workspace", "workspace"), ("profile", "profile"),
                                 ("target", "worklist_target")):
            value = pin.get(key)
            require(value is None or isinstance(value, str), f"Invalid input: {key}")
            require(request.get(request_key) == value, f"Request mismatch: {key}")
        for key in ("script_name", "script_guid"):
            value = pin.get(key)
            if value is not None:
                require(request.get("carrier", {}).get(key) == value, f"Script mismatch: {key}")
    return request, worklist, write_worklist


def validate_archive(folder, proof):
    """Client check before result.json exists."""
    _archive_inputs(folder, proof)
    return validate_simulation(proof)


def _receipt_path(value):
    # Preserve the originating path even if copied to another OS or parent directory.
    require(isinstance(value, str) and value.strip(), "Missing receipt path")
    return PurePosixPath(value.replace("\\", "/"))


RUN_FIELDS = ("job", "pid", "started_at", "ended_at", "method", "mode_expected", "instrument_mode_ui",
              "final_state", "driver", "run_requests", "timings_ms", "run_clicked", "run_finished",
              "run_finished_with_warnings", "write_worklist", "warnings", "states", "dialogs")
OPTIONAL_RUN_FIELDS = ("resident_id", "preview_job", "auto_return")


def _run_json(record):
    # JSON distinguishes booleans from numeric PIDs and counters, including in nested data.
    fields = RUN_FIELDS + tuple(key for key in OPTIONAL_RUN_FIELDS if key in record)
    return json.dumps({key: record[key] for key in fields}, sort_keys=True, allow_nan=False)


def validate_receipt(folder, proof):
    """Recheck the full archive and return its time bounds for comparison with snapshots."""
    request, worklist, write_worklist = _archive_inputs(folder, proof)
    window = validate_simulation(proof)
    result = read_object(folder / "result.json")
    origin = _receipt_path(result["run_dir"])
    require(origin.name == folder.name, "Client job directory mismatch")
    paths = [("request", "request.json"), ("evidence", "evidence.json")]
    if write_worklist:
        paths.append(("worklist_preview", "nlrun_normalized.gwl"))
    for key, name in paths:
        require(_receipt_path(result[key]) == origin / name, f"Client path mismatch: {key}")
    for key in ("method", "mode", "profile", "workspace", "deck", "text", "worklist_target"):
        value = request.get(key)
        if write_worklist:
            require(isinstance(value, str) and value.strip() and result[key] == value,
                    f"Client input mismatch: {key}")
        else:
            require(result.get(key) == value, f"Client input mismatch: {key}")
    if write_worklist:
        require(result["worklist_lines"] == worklist.decode("utf-8").splitlines(), "Client worklist mismatch")
    else:
        require(result.get("worklist_lines") in (None, []), "Unexpected client worklist")
    require(result["audit_file"] == proof["audit_file"] and isinstance(proof["audit_file"], str)
            and proof["audit_file"].strip(), "Client audit file mismatch")
    require(result["state_sequence"] == [item["state"] for item in proof["states"]], "Client states mismatch")
    require(result["ok"] is True and result["dry_run"] is False and result["stage"] == "done"
            and result.get("script_name") == proof["inputs"].get("script_name")
            and result.get("script_guid") == proof["inputs"].get("script_guid")
            and not result.get("error") and result["audit_lines"] == [line.strip() for line in proof["audit_new_lines"]]
            and _run_json(result["run"]) == _run_json(proof),
            "Client receipt mismatch")
    return window


def review(folder):
    """Archive consistency only. On-site snapshot checks are performed separately by guard."""
    report = {"ok": False, "stage": "SIM", "method": None, "folder": str(folder),
              "issues": [], "warnings": ["仅核对 V2 归档，现场前后快照需由 guard 另行检查"]}
    try:
        proof = read_object(folder / "evidence.json")
        report["method"] = proof.get("method")
        if proof.get("ok") is False and proof.get("audit_new_lines"):
            report["issues"].extend(audit_blockers(proof["audit_new_lines"], report["method"]))
        validate_receipt(folder, proof)
        report["timings_ms"] = proof["timings_ms"]
        report["ok"] = True
    except (OSError, ValueError, TypeError, KeyError, csv.Error) as exc:
        report["issues"].append(str(exc))
    return report
