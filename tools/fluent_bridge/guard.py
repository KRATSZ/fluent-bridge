"""Read-only FluentControl UIA snapshot generator and offline action/evidence policy."""
from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

if __package__:
    from . import evidence as checks
else:  # python tools/fluent_bridge/guard.py
    import evidence as checks

L1 = "L1_OBSERVE"
L2 = "L2_AUTO_ALLOW"
L3 = "L3_HUMAN_REQUIRED"
RED = {
    "VX_APPFR_010_006": r"VX_APPFR_010_006",
    "FCA_DEVAX_001_075": r"FCA_DEVAX_001_075",
    "re-initialize": r"\bre[\s‐‑–—-]*initiali[sz]|重新初始化",
    "Reset all": r"\breset\s*all\b|全部重置|重置全部",
    "reset tip counters": (r"\b(?:reset(?:ting|s)?|(?:clear|zero)(?:ing|s)?)\s+(?:the\s+)?(?:stored\s+)?"
                           r"(?:tips?|ditis?|counters?|positions?)\b"
                           r"|(?:清零|重置|清空)(?:当前|已有|剩余)?(?:吸头|计数)|吸头(?:位置|计数)?(?:清零|重置|清空)"),
    "fresh DiTis": r"\bfresh\s*ditis?\b",
    "Delete": r"\bdelet(?:e|ing|ion)|删除",
    "Overwrite": r"\bover[\s-]*writ|覆盖",
    "firmware": r"\bfirmware\b|固件",
    "factory reset": r"\bfactory[\s-]*reset\b|恢复出厂",
    "unknown coordinates": r"\b(?:unknown|uncalibrated)\s+coordinates?\b|(?:未知|未标定)坐标",
}
STORED_DITI = re.compile(
    r"\b(?:(?:start|run|continue|proceed)\s+with|use|keep|retain|reuse|preserve)\s+"
    r"(?:the\s+)?stored\s+diti\s+positions?\b|(?:沿用|保留|使用)已(?:保存|存储)的?吸头位置", re.I)
# Only the explanation of the No branch is harmless when selecting Yes.
FRESH_ON_NO = re.compile(
    r"""\bno\b['"’”]?\s*(?:[=:→]|->|for|(?:if\s+you\s+want\s+)?(?:to\s+)?"""
    r"(?:(?:run|start)\s+with|use|load))\s*fresh\s*ditis?\b", re.I)
FATAL = re.compile(r"\b(?:NullReferenceException|Unhandled\s+Exception|VX_APPSM_001_002)\b", re.I)


def build_status_ps():
    """Emit ASCII PowerShell 5.1. Never attach to the runtime, press a key or invoke a control."""
    return r"""$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$processes = @(Get-Process -Name SystemSW -ErrorAction SilentlyContinue)
$ids = @($processes | ForEach-Object { $_.Id })
$root = [System.Windows.Automation.AutomationElement]::RootElement
$children = [System.Windows.Automation.TreeScope]::Children
$descendants = [System.Windows.Automation.TreeScope]::Descendants
$all = [System.Windows.Automation.Condition]::TrueCondition
$windows = [System.Windows.Automation.PropertyCondition]::new(
    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
    [System.Windows.Automation.ControlType]::Window)
$dialogs = @()
$mode = $null
$main = $null
foreach ($top in $root.FindAll($children, $all)) {
    if ($ids -notcontains $top.Current.ProcessId) { continue }
    $candidates = @($top) + @($top.FindAll($descendants, $windows))
    foreach ($win in $candidates) {
        $title = $win.Current.Name
        if ($win -eq $top -and $title -eq 'FluentControl') {
            $main = $title
            $filter = [System.Windows.Automation.PropertyCondition]::new(
                [System.Windows.Automation.AutomationElement]::AutomationIdProperty, 'InstrumentStatusLbl')
            $labels = $win.FindAll($descendants, $filter)
            if ($labels.Count -eq 1) { $mode = $labels[0].Current.Name }
            continue
        }
        $parts = @()
        $buttons = @()
        $complete = $true
        foreach ($element in $win.FindAll($descendants, $all)) {
            $info = $element.Current
            if ($info.ControlType -eq [System.Windows.Automation.ControlType]::Button) {
                if ($info.IsEnabled) { $buttons += $info.Name }
                continue
            }
            if ($info.IsPassword) { $complete = $false; continue }
            if ($info.ControlType.ProgrammaticName -notmatch '\.(Text|Edit|Document|Custom)$') { continue }
            try {
                $pattern = $null
                if ($element.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$pattern)) {
                    $parts += $pattern.DocumentRange.GetText(-1)
                }
                if ($element.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) {
                    $parts += $pattern.Current.Value
                }
                $parts += $info.Name
            } catch { $complete = $false }
        }
        $body = (@($parts | Where-Object { $_ } | Select-Object -Unique) -join [Environment]::NewLine)
        $dialogs += [pscustomobject]@{
            title = $title; body_text = $body; buttons = $buttons; body_complete = $complete
        }
    }
}
[pscustomobject]@{
    captured_at = [DateTime]::UtcNow.ToString('o')
    systemsw_running = ($ids.Count -gt 0); systemsw_pids = $ids
    main_window_title = $main; instrument_mode_ui = $mode; dialogs = $dialogs
} | ConvertTo-Json -Depth 6 -Compress
"""


def _normalize(value):
    text = unicodedata.normalize("NFKC", value)
    return re.sub(r"[\u200b-\u200f\ufeff]", "", text).strip()


def _readable(dialog):
    body = dialog.get("body_text")
    if not isinstance(body, str) or dialog.get("body_complete", True) is not True:
        return False
    text = _normalize(body)
    if "\ufffd" in text or "\x00" in text:
        return False
    for chrome in [dialog.get("title"), *dialog.get("buttons", [])]:
        if isinstance(chrome, str) and chrome.strip():
            text = re.sub(r"(?im)^\s*" + re.escape(chrome.strip()) + r"\s*$", "", text)
    text = re.sub(r"(?i)this dialog closes automatically in (?:\{\d+\}|\d+) seconds\.?"
                  r"|\b(?:id\s*:\s*)?[a-z]+_[a-z0-9]+_\d{3}_\d{3}\b"
                  r"|\b_?(?:yes|no|ok|cancel|retry|mute|login|do not show again)\b", "", text)
    text = text.strip()
    return (len(re.findall(r"[^\W\d_]", text)) >= 4 and not text.endswith(("...", "…"))
            and text.strip("[]()<> ").casefold() not in {"unreadable", "unavailable", "无法读取", "正文不可读"})


def detect_red_triggers(dialog, button=""):
    action = _normalize(button).lstrip("_&").casefold()
    body = _normalize(str(dialog.get("body_text", "")))
    context = _normalize("\n".join(str(dialog.get(key, "")) for key in
                                   ("title", "error_ids", "error_id", "dialog_id", "id")))
    stored = (re.search(r"\bVX_APPFR_011_003\b", context + "\n" + body, re.I)
              or STORED_DITI.search(body))
    if stored and action == "yes":
        body = FRESH_ON_NO.sub("", body)
    text = "\n".join([context, body, action])
    reasons = [label for label, pattern in RED.items() if re.search(pattern, text, re.I)]
    if stored and action == "no":
        reasons.append("discard stored DiTi positions")
    if (stored and action == "yes" and "reset tip counters" not in reasons
            and re.search(r"\breset(?:ting|s)?\b|清零|重置", body, re.I)):
        reasons.append("reset tip counters")
    if action in ("reset", "重置"):
        reasons.append("Reset")
    if action in ("initialize", "initialise", "初始化"):
        reasons.append("Initialize")
    return reasons


def _single_pid(snapshot):
    ids = snapshot.get("systemsw_pids")
    return isinstance(ids, list) and len(ids) == 1 and type(ids[0]) is int and ids[0] > 0


def _error_dialog(dialog):
    # Inspect actual multiline text. The repr of a dict escapes newlines and hides word boundaries.
    return (re.search(r"\berror\b|错误", _normalize(str(dialog.get("title", ""))), re.I)
            or FATAL.search(_normalize("\n".join(map(str, dialog.values())))))


def evaluate_click_policy(snapshot, button, dialog_title=None, expect_text=None,
                          allow_red_action=False, reason=""):
    """Policy only. An ALLOW response does not perform a click."""
    def blocked(code, level=L1):
        return {"decision": "BLOCKED", "code": code, "autonomy_level": level}

    if snapshot.get("systemsw_running") is not True:
        return blocked("SYSTEMSW_NOT_RUNNING")
    if "main_window_title" in snapshot and not snapshot["main_window_title"]:
        return blocked("MAIN_WINDOW_MISSING")
    if not _single_pid(snapshot):
        ids = snapshot.get("systemsw_pids")
        return blocked("MULTIPLE_PROCESSES" if isinstance(ids, list) and len(ids) > 1 else "INVALID_PID")
    dialogs = snapshot.get("dialogs")
    if not isinstance(dialogs, list) or not all(isinstance(d, dict) for d in dialogs):
        return blocked("INVALID_SNAPSHOT")
    if any(_error_dialog(d) for d in dialogs):
        return blocked("ERROR_DIALOG", L3)
    candidates = [d for d in dialogs if dialog_title is None or d.get("title") == dialog_title]
    if len(candidates) != 1:
        return blocked("AMBIGUOUS_DIALOGS" if candidates else "NO_MATCHING_DIALOG")
    dialog = candidates[0]
    buttons = dialog.get("buttons")
    if not isinstance(buttons, list) or not button.strip() or buttons.count(button) != 1:
        return blocked("BUTTON_MISSING_OR_AMBIGUOUS")
    if not _readable(dialog):
        return blocked("UNREADABLE_DIALOG_BODY", L3)
    if expect_text and expect_text.casefold() not in dialog["body_text"].casefold():
        return blocked("EXPECT_TEXT_MISMATCH")
    red = detect_red_triggers(dialog, button)
    if red and not (allow_red_action is True and isinstance(reason, str) and reason.strip()):
        return {"decision": "RED_ACTION_BLOCKED", "code": "RED_GATE_REQUIRED",
                "autonomy_level": L3, "red_reasons": red}
    return {"decision": "ALLOW", "code": "OK", "button": button, "red_reasons": red,
            "autonomy_level": L3 if red else L2, "reason": reason.strip() if red else None}


def assess_post_action(before, after):
    issues = []
    if before.get("systemsw_running") is not True or after.get("systemsw_running") is not True:
        issues.append("SystemSW absent or unconfirmed")
    if "main_window_title" in after and not after["main_window_title"]:
        issues.append("FluentControl main window not found")
    if (not _single_pid(before) or not _single_pid(after)
            or before["systemsw_pids"] != after["systemsw_pids"]):
        issues.append("SystemSW process changed")
    for snapshot in (before, after):
        dialogs = snapshot.get("dialogs")
        if not isinstance(dialogs, list) or not all(isinstance(d, dict) for d in dialogs):
            issues.append("dialog status unknown")
            continue
        if any(_error_dialog(d) for d in dialogs):
            issues.append("Error dialog or fatal exception")
    return {"status": "FAILED" if issues else "OK", "issues": issues,
            "autonomy_level": L3 if issues else L2}


def verify_milestone_claim(before, after, sim_passed=False, xml_verified=False):
    post = assess_post_action(before, after)
    verdict = "MODIFIED_UNVERIFIED"
    if post["issues"]:
        verdict = "FAILED"
    elif sim_passed is True or xml_verified is True:
        verdict = "VERIFIED"
    return {"verdict": verdict, "can_claim_verified": verdict == "VERIFIED",
            "autonomy_level": L1 if verdict == "MODIFIED_UNVERIFIED" else post["autonomy_level"],
            "reasons": post["issues"]}


def _read(path):
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("expected JSON object")
    return value


def _parse_mode(label):
    """Instrument Mode 文本 -> 'sim' / 'real' / None（优先用 evidence.parse_mode，带安全 fallback）。"""
    fn = getattr(checks, "parse_mode", None)
    if callable(fn):
        try:
            mode = fn(label)
            if mode in ("sim", "real"):
                return mode
        except (TypeError, ValueError):
            pass
    if not isinstance(label, str):
        return None
    match = re.fullmatch(
        r"(?:Instrument Mode:\s*)?(Simulated|Real)(?:\s*\(TECAN,FLUENT,[0-9]+\))?", label.strip())
    if not match:
        return None
    return "sim" if match.group(1) == "Simulated" else "real"


def _simulation(proof):
    """True 仅当这是一份通过核验的 V2 **仿真**证据（模拟模式）。"""
    if not isinstance(proof, dict) or proof.get("mode_expected") != "sim":
        return False
    try:
        checks.validate_simulation(proof)
        return True
    except (ValueError, TypeError, KeyError, csv.Error):
        return False


def verify_simulation(before, after, path, *, mode_expected=None):
    """Verify a V2 sim or real archive against before/after snapshots (never cross modes)."""
    result = verify_milestone_claim(before, after)
    if result["verdict"] == "FAILED":
        return result
    try:
        checks.require(path.name == "evidence.json", "Expected the job's evidence.json")
        proof = _read(path)
        expected = mode_expected or proof.get("mode_expected") or "sim"
        checks.require(expected in ("sim", "real"), "Unknown expected mode")
        checks.require(proof.get("mode_expected") == expected, "Evidence mode mismatch")
        if proof.get("pid") is not None and [proof["pid"]] != before["systemsw_pids"]:
            result.update(verdict="FAILED", autonomy_level=L3, reasons=["Evidence SystemSW PID mismatch"])
            return result
        if proof.get("error") or proof.get("ok") is False:
            label = "simulation" if expected == "sim" else "real run"
            result.update(verdict="FAILED", autonomy_level=L3,
                          reasons=[proof.get("error") or "V2 %s failed or incomplete" % label])
            return result
        checks.require(_parse_mode(proof.get("instrument_mode_ui")) == expected,
                       "Evidence instrument mode mismatch")
        start, end = checks.validate_receipt(path.parent, proof)
        if proof.get("manual_previous") is not None:
            manual = proof["manual_previous"]
            checks.require(before == manual["before"], "Manual decision bound to another snapshot")
            checks.check_manual_removal(after)
        checks.require(checks.aware_time(before["captured_at"]) <= start <= end
                       <= checks.aware_time(after["captured_at"]), "Outside snapshot interval")
        for snapshot in (before, after):
            label = snapshot.get("instrument_mode_ui")
            checks.require(_parse_mode(label) == expected, "Snapshot mode unconfirmed or mismatched")
            checks.require(isinstance(label, str) and label.strip() == proof["instrument_mode_ui"].strip(),
                           "Instrument configuration changed")
    except (OSError, TypeError, ValueError, KeyError, csv.Error) as exc:
        result["reasons"].append(str(exc))
        return result
    return verify_milestone_claim(before, after, sim_passed=True)


def capture_snapshot(timeout=30):
    """Capture a read-only live snapshot with the same PowerShell script as --print-status-ps."""
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", build_status_ps()],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    raw = (proc.stdout or "").strip()
    if proc.returncode != 0 or not raw:
        detail = (proc.stderr or "").strip()[-300:] or "returncode=%s" % proc.returncode
        raise ValueError("snapshot capture failed: %s" % detail)
    value = json.loads(raw.splitlines()[-1])
    if not isinstance(value, dict):
        raise ValueError("snapshot is not a JSON object")
    return value


def invoke_click(expected_pid, button, dialog_title=None, timeout=10):
    """Invoke the strict click_dialog.ps1 (single PID, single window, single enabled button)."""
    script = Path(__file__).with_name("click_dialog.ps1")
    if not script.is_file():
        return {"ok": False, "invoked": False, "error": "click_dialog.ps1 not found"}
    command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
               "-File", str(script), "-ExpectedPid", str(int(expected_pid)),
               "-ButtonName", str(button), "-TimeoutSec", str(int(timeout))]
    if dialog_title:
        command.extend(["-DialogTitle", str(dialog_title)])
    try:
        proc = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout + 20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "invoked": False, "error": str(exc)}
    raw = (proc.stdout or "").strip()
    data = {}
    if raw:
        try:
            data = json.loads(raw.splitlines()[-1])
        except ValueError:
            data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("ok", False)
    data.setdefault("invoked", bool(data.get("ok")))
    data["returncode"] = proc.returncode
    if proc.stderr and proc.stderr.strip():
        data.setdefault("stderr", proc.stderr.strip()[-500:])
    if proc.returncode != 0:
        data["ok"] = False
    return data


def _current_proof(before, after, at):
    if not before.get("captured_at") or not after.get("captured_at") or not at:
        return False
    return (checks.aware_time(before["captured_at"]).timestamp() <= at
            <= checks.aware_time(after["captured_at"]).timestamp())


def _measurement(report):
    result = report.get("measurement")
    fresh = (report.get("freshness_checked") is True or
             (report.get("command") == "run" and report.get("dry_run") is False
              and report.get("task_statuses", [])[-1:] in ([8], ["8"])))
    stamp, since = report.get("xml_mtime_ns"), report.get("deployed_after_ns")
    return (report.get("ok") is True and fresh and isinstance(result, dict)
            and type(stamp) is int and type(since) is int and 0 < since <= stamp
            and result.get("measured") == 96 and result.get("over_wells") == []
            and result.get("cycles") == 1 and result.get("mode") == "Absorbance"
            and bool(result.get("taskName")) and bool(result.get("wavelength_nm"))
            and bool(re.fullmatch("[0-9a-f]{64}", str(result.get("xml_sha256")))))


def _click_with_guard(before, args):
    """Evaluate policy first; only ALLOW ever reaches click_dialog.ps1, then re-snapshot & assess."""
    decision = evaluate_click_policy(before, args.click_button, args.dialog_title, args.expect_text,
                                     args.allow_red_action, args.reason or "")
    result = {
        "decision": decision["decision"],
        "code": decision["code"],
        "autonomy_level": decision["autonomy_level"],
        "policy": decision,
        "button": args.click_button,
        "clicked": False,
        "ok": False,
    }
    if "red_reasons" in decision:
        result["red_reasons"] = decision["red_reasons"]
    if decision["decision"] != "ALLOW":
        return result, False
    clicked = invoke_click(before["systemsw_pids"][0], args.click_button,
                           args.dialog_title, getattr(args, "click_timeout", 10))
    result["click"] = clicked
    result["clicked"] = bool(clicked.get("ok")) and bool(clicked.get("invoked", clicked.get("ok")))
    if not result["clicked"]:
        result.update(decision="CLICK_FAILED", ok=False, autonomy_level=L3)
        return result, False
    try:
        after = capture_snapshot()
        result["after_snapshot"] = after
        post = assess_post_action(before, after)
        result.update(post=post, status=post["status"], issues=post["issues"],
                      autonomy_level=post["autonomy_level"], ok=post["status"] == "OK")
        return result, result["ok"]
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        result.update(decision="POST_SNAPSHOT_FAILED", status="FAILED", issues=[str(exc)],
                      autonomy_level=L3, ok=False)
        return result, False


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    action = p.add_mutually_exclusive_group(required=True)
    action.add_argument("--print-status-ps", action="store_true", help="print a read-only PowerShell 5.1 script")
    action.add_argument("--button", help="evaluate this exact enabled button, without clicking")
    action.add_argument("--after", type=Path, help="post-action JSON snapshot for milestone assessment")
    action.add_argument("--click-button", help="evaluate policy then invoke this exact enabled button via click_dialog.ps1")
    p.add_argument("--snapshot", "--before", type=Path, help="initial PowerShell JSON snapshot")
    p.add_argument("--live", action="store_true", help="capture the snapshot live with the read-only status script")
    p.add_argument("--dialog-title")
    p.add_argument("--expect-text")
    p.add_argument("--allow-red-action", action="store_true", help="only after explicit L3 approval")
    p.add_argument("--reason")
    p.add_argument("--click-timeout", type=int, default=10, help="seconds to wait for the exact dialog/button")
    proof = p.add_mutually_exclusive_group()
    proof.add_argument("--sim-evidence", type=Path, help="current sim or real evidence.json")
    proof.add_argument("--xml-report", type=Path, help="current run or freshness-checked verify-xml JSON")
    args = p.parse_args(argv)
    if args.print_status_ps:
        print(build_status_ps())
        return 0
    if args.click_button:
        if args.snapshot and args.live:
            p.error("--snapshot and --live are mutually exclusive")
        if not args.snapshot and not args.live:
            p.error("--click-button requires --snapshot or --live")
    elif not args.snapshot:
        if not args.live or args.after:
            p.error("--snapshot is required")
    try:
        if args.click_button:
            before = capture_snapshot() if args.live else _read(args.snapshot)
            result, ok = _click_with_guard(before, args)
        else:
            before = capture_snapshot() if args.live else _read(args.snapshot)
            if args.after:
                after = _read(args.after)
                if args.sim_evidence:
                    result = verify_simulation(before, after, args.sim_evidence)
                else:
                    result = verify_milestone_claim(before, after)
                    if args.xml_report and result["verdict"] != "FAILED":
                        report = _read(args.xml_report)
                        xml = _measurement(report) and _current_proof(
                            before, after, report["xml_mtime_ns"] / 1e9)
                        result = verify_milestone_claim(before, after, xml_verified=xml)
                ok = result["can_claim_verified"]
            else:
                result = evaluate_click_policy(before, args.button, args.dialog_title, args.expect_text,
                                               args.allow_red_action, args.reason or "")
                ok = result["decision"] == "ALLOW"
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        result, ok = {"error": str(exc), "autonomy_level": L3}, False
    print(json.dumps(result, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
