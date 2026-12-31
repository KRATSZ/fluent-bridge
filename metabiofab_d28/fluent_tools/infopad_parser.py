"""Structured parser for Tecan FluentControl native InfoPad UIA text.

Also provides a strictly read-only PowerShell UIAutomation capture script
template (``INFOPAD_UIA_PS1``) that inspects FluentControl's InfoPad panel
without clicking, focusing, or mutating any UI element.

Pure Python standard library; zero external dependencies.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
import sys
from typing import Any, Sequence

INFOPAD_UIA_PS1 = r"""<#
.SYNOPSIS
  Read-only UIAutomation snapshot of Tecan FluentControl's InfoPad panel.
  Strictly inspects AutomationElements without clicking, invoking, or focusing any control.
#>
param(
    [string]$ProcessName = "SystemSW"
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$proc = Get-Process -Name $ProcessName -ErrorAction SilentlyContinue |
    Where-Object { $_.MainWindowHandle -ne 0 } |
    Select-Object -First 1

if (-not $proc) {
    @{
        ok = $false
        error = "Process '$ProcessName' with active main window not found."
        lines = @()
        raw_text = ""
    } | ConvertTo-Json -Depth 4
    exit 0
}

$root = [System.Windows.Automation.AutomationElement]::FromHandle($proc.MainWindowHandle)
$all = $root.FindAll(
    [System.Windows.Automation.TreeScope]::Descendants,
    [System.Windows.Automation.Condition]::TrueCondition
)

$panelCandidates = @()
foreach ($el in $all) {
    try {
        $name = [string]$el.Current.Name
        $aid  = [string]$el.Current.AutomationId
        if ($name -match "(?i)InfoPad|Validation|Error\s*List" -or $aid -match "(?i)InfoPad|Validation|ErrorList") {
            $panelCandidates += $el
        }
    } catch { }
}

$lines = New-Object System.Collections.Generic.List[string]
$seen = New-Object System.Collections.Generic.HashSet[string]

foreach ($panel in $panelCandidates) {
    $children = $panel.FindAll(
        [System.Windows.Automation.TreeScope]::Descendants,
        [System.Windows.Automation.Condition]::TrueCondition
    )
    foreach ($child in $children) {
        try {
            if ($child.Current.IsPassword) { continue }
            $ct = $child.Current.ControlType.ProgrammaticName
            if ($ct -notin @("ControlType.DataItem", "ControlType.ListItem", "ControlType.Text", "ControlType.TreeItem")) {
                continue
            }
            $parts = New-Object System.Collections.Generic.List[string]
            if ($ct -eq "ControlType.DataItem") {
                $cells = $child.FindAll(
                    [System.Windows.Automation.TreeScope]::Children,
                    [System.Windows.Automation.Condition]::TrueCondition
                )
                foreach ($cell in $cells) {
                    if ($cell.Current.IsPassword) { continue }
                    $txt = [string]$cell.Current.Name
                    $valObj = $null
                    if ($cell.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$valObj)) {
                        $v = [string]$valObj.Current.Value
                        if (-not [string]::IsNullOrWhiteSpace($v)) { $txt = $v }
                    }
                    if (-not [string]::IsNullOrWhiteSpace($txt)) { $parts.Add($txt.Trim()) }
                }
            }
            $line = if ($parts.Count -gt 0) {
                ($parts -join " | ")
            } else {
                ([string]$child.Current.Name).Trim()
            }
            if (-not [string]::IsNullOrWhiteSpace($line) -and $seen.Add($line)) {
                $lines.Add($line)
            }
        } catch { }
    }
}

@{
    ok = $true
    process_id = $proc.Id
    window_title = $proc.MainWindowTitle
    panel_count = $panelCandidates.Count
    lines = $lines.ToArray()
    raw_text = ($lines -join "`n")
} | ConvertTo-Json -Depth 4
"""

SEVERITY_PREFIX_RE = re.compile(
    r"^\s*(?:(?:\d{4}-\d{2}-\d{2}\s+)?\d{2}:\d{2}:\d{2}(?:\.\d+)?\s*)?"
    r"(?:\[\s*)?(?P<sev>Error|Fatal|Critical|Warning|Warn|Info|Information|错误|警告|信息)(?:\s*\])?"
    r"\s*(?:[:：|\t\-–—]\s*|\s+)(?P<rest>.+?)\s*$",
    re.IGNORECASE,
)
LINE_NUM_RE = re.compile(r"\b(?:Line|Row|Step|第)\s*#?\s*(\d+)\s*行?", re.IGNORECASE)
CMD_HINT_RE = re.compile(
    r"\b(LoadWorklist|ExecuteWorklist|TransferLabware|Aspirate|Dispense|GetTips|DropTips|Mix|Wash|SetVariable|Loop|If|Subroutine)\b",
    re.IGNORECASE,
)

CATEGORY_RULES: list[dict[str, Any]] = [
    {
        "category": "missing_labware",
        "default_severity": "error",
        "suggested_fix": "Place or rename the missing labware/carrier on the active worktable so its label matches the script.",
        "patterns": [
            re.compile(r"labware.*(?:not (?:found|on|present)|missing|unknown|does not exist)", re.IGNORECASE),
            re.compile(r"(?:missing|unknown|undefined)\s+labware", re.IGNORECASE),
            re.compile(r"not on the worktable", re.IGNORECASE),
            re.compile(r"缺失耗材|耗材.*不存在|未找到耗材", re.IGNORECASE),
        ],
    },
    {
        "category": "undefined_variable",
        "default_severity": "error",
        "suggested_fix": "Declare and initialize the referenced variable in Script Properties -> Variable Declarations before execution.",
        "patterns": [
            re.compile(r"(?:undefined|undeclared|unknown|unassigned)\s+variable", re.IGNORECASE),
            re.compile(r"variable\s+['\"][^'\"]+['\"].*(?:not defined|not declared|not found|unknown)", re.IGNORECASE),
            re.compile(r"未定义变量|变量.*未声明", re.IGNORECASE),
        ],
    },
    {
        "category": "worktable_conflict",
        "default_severity": "error",
        "suggested_fix": "Resolve deck slot overlap, collision, or occupied-site conflict on the method worktable before running.",
        "patterns": [
            re.compile(r"worktable\s+(?:conflict|mismatch|overlap)", re.IGNORECASE),
            re.compile(r"(?:overlaps? with|collision|already occupied|site .* occupied|cannot place .* on)", re.IGNORECASE),
            re.compile(r"工作台冲突|载架重叠|位置已被占用", re.IGNORECASE),
        ],
    },
    {
        "category": "liquid_class_mismatch",
        "default_severity": "error",
        "suggested_fix": "Select a LiquidClass compatible with the configured arm, tip type, and transfer volume range.",
        "patterns": [
            re.compile(r"liquid\s*class.*(?:not found|incompatible|mismatch|does not exist|not valid|invalid)", re.IGNORECASE),
            re.compile(r"(?:incompatible|unknown|missing)\s+liquid\s*class", re.IGNORECASE),
            re.compile(r"液类不匹配|液类.*不兼容|未找到液类", re.IGNORECASE),
        ],
    },
    {
        "category": "path_unreachable",
        "default_severity": "error",
        "suggested_fix": "Verify that the referenced file/worklist/directory path exists on the FluentControl host and is readable.",
        "patterns": [
            re.compile(r"(?:file|path|directory|worklist).*(?:not found|unreachable|does not exist|cannot be accessed|access denied)", re.IGNORECASE),
            re.compile(r"(?:could not find|unable to access|invalid)\s+(?:file|path|worklist)", re.IGNORECASE),
            re.compile(r"路径不可达|文件不存在|找不到.*路径", re.IGNORECASE),
        ],
    },
    {
        "category": "tip_or_volume_error",
        "default_severity": "error",
        "suggested_fix": "Check tip box availability, DiTi capacity, and configured aspiration/dispense volumes.",
        "patterns": [
            re.compile(r"(?:insufficient|no)\s+(?:tips|ditis)|tip\s+type.*not\s+available", re.IGNORECASE),
            re.compile(r"volume.*(?:out of range|exceeds|too large|negative)", re.IGNORECASE),
            re.compile(r"吸头不足|体积超限", re.IGNORECASE),
        ],
    },
    {
        "category": "syntax_or_parameter_error",
        "default_severity": "error",
        "suggested_fix": "Fix the invalid command parameter or expression syntax on the reported script line.",
        "patterns": [
            re.compile(r"(?:syntax error|invalid parameter|missing required|expression error|parse error)", re.IGNORECASE),
            re.compile(r"语法错误|参数无效", re.IGNORECASE),
        ],
    },
]


@dataclass
class InfoPadItem:
    severity: str
    category: str
    message: str
    raw_line: str
    line_number: int | None = None
    command: str = ""
    suggested_fix: str = ""


@dataclass
class InfoPadReport:
    blocking_errors: list[InfoPadItem] = field(default_factory=list)
    warnings: list[InfoPadItem] = field(default_factory=list)
    infos: list[InfoPadItem] = field(default_factory=list)
    can_run_safely: bool = True
    suggested_fixes: list[str] = field(default_factory=list)
    total_lines_parsed: int = 0
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _normalize_severity(token: str) -> str:
    low = token.strip().lower()
    if low in {"error", "fatal", "critical", "错误"}:
        return "error"
    if low in {"warning", "warn", "警告"}:
        return "warning"
    return "info"


def _classify_message(message: str, explicit_severity: str | None) -> tuple[str, str, str]:
    for rule in CATEGORY_RULES:
        for pat in rule["patterns"]:
            if pat.search(message):
                sev = rule["default_severity"] if explicit_severity == "info" else explicit_severity or rule["default_severity"]
                return sev, rule["category"], rule["suggested_fix"]

    if explicit_severity == "error" or re.search(r"\b(error|failed|exception|invalid|missing|cannot)\b|错误|失败|异常", message, re.IGNORECASE):
        sev = "error"
    elif explicit_severity == "warning" or re.search(r"\b(warning|warn|caution|deprecated)\b|警告", message, re.IGNORECASE):
        sev = "warning"
    else:
        sev = "info"

    default_fix = {
        "error": "Inspect the reported InfoPad error in FluentControl EditMode before starting a run.",
        "warning": "Review the InfoPad warning and confirm it is acceptable for the intended run.",
        "info": "",
    }[sev]
    return sev, f"general_{sev}", default_fix


def parse_infopad(raw_input: str | Sequence[str] | dict[str, Any]) -> InfoPadReport:
    """Read native UIA snapshots, JSON from the client or plain InfoPad text."""
    if isinstance(raw_input, str) and raw_input.lstrip("\ufeff \t\r\n").startswith(("{", "[")):
        try:
            decoded = json.loads(raw_input.lstrip("\ufeff"))
        except json.JSONDecodeError:
            pass  # Plain text such as "[Error] ...".
        else:
            if isinstance(decoded, (dict, list)):
                raw_input = decoded
    available = True
    tab_labels: set[str] = set()
    if isinstance(raw_input, dict):
        panel = raw_input.get("infopad") if "infopad" in raw_input else raw_input
        if not isinstance(panel, dict):
            panel = {"infopad_found": False, "entries": []}
        tabs = panel.get("tabs") or []
        if isinstance(tabs, dict):
            tabs = [tabs]
        # The native panel exposes tab captions a second time as TextBlocks.
        tab_labels = {str(t.get("name", "")).strip().casefold() for t in tabs if isinstance(t, dict)}
        if "panel_count" in panel:
            tab_labels.update({"worktable overview", "labware details", "search"})
        available = (panel.get("ok", True) and panel.get("window_found", True)
                     and panel.get("infopad_found", True) and not panel.get("entries_truncated")
                     and panel.get("panel_count", 1) != 0)
        if "entries" in panel or "lines" in panel:
            lines = panel.get("entries", panel.get("lines")) or []
            if isinstance(lines, (str, dict)):
                lines = [lines]
        elif "raw_text" in panel:
            lines = str(panel["raw_text"]).splitlines()
        elif not available:
            lines = []
        else:
            raise ValueError("Unrecognized InfoPad snapshot.")
    elif isinstance(raw_input, str):
        lines = raw_input.splitlines()
    else:
        lines = list(raw_input)

    blocking_errors: list[InfoPadItem] = []
    warnings: list[InfoPadItem] = []
    infos: list[InfoPadItem] = []
    category_counts: dict[str, int] = {}
    fixes: list[str] = []
    parsed_count = 0

    for row in lines:
        explicit_sev = None
        if isinstance(row, dict):
            raw_line = str(row.get("text") or row.get("message") or "")
            level = row.get("severity_hint") or row.get("severity")
            if level:
                if str(level).lower() in {"info", "information", "信息", "error", "fatal", "critical",
                                          "错误", "warning", "warn", "警告"}:
                    explicit_sev = _normalize_severity(str(level))
        else:
            raw_line = str(row or "")
        cleaned = raw_line.strip()
        if not cleaned or cleaned.casefold() in tab_labels:
            continue
        parsed_count += 1

        body = cleaned
        m_pref = SEVERITY_PREFIX_RE.match(cleaned)
        if m_pref:
            if explicit_sev != "error":
                explicit_sev = _normalize_severity(m_pref.group("sev"))
            body = m_pref.group("rest").strip()

        # Normalize tab/pipe delimited UIA grid rows into a clean readable body
        body_norm = re.sub(r"\s*\t+\s*", " | ", body)
        body_norm = re.sub(r"\s*\|\s*", " | ", body_norm).strip(" |")

        m_line = LINE_NUM_RE.search(body_norm)
        line_no = int(m_line.group(1)) if m_line else None
        m_cmd = CMD_HINT_RE.search(body_norm)
        command = m_cmd.group(1) if m_cmd else ""

        severity, category, fix = _classify_message(body_norm, explicit_sev)
        item = InfoPadItem(
            severity=severity,
            category=category,
            message=body_norm,
            raw_line=raw_line,
            line_number=line_no,
            command=command,
            suggested_fix=fix,
        )

        category_counts[category] = category_counts.get(category, 0) + 1
        if severity == "error":
            blocking_errors.append(item)
        elif severity == "warning":
            warnings.append(item)
        else:
            infos.append(item)

        if fix and severity in {"error", "warning"} and fix not in fixes:
            fixes.append(fix)

    return InfoPadReport(
        blocking_errors=blocking_errors,
        warnings=warnings,
        infos=infos,
        can_run_safely=bool(available) and len(blocking_errors) == 0,
        suggested_fixes=fixes,
        total_lines_parsed=parsed_count,
        summary={
            "capture_available": bool(available),
            "error_count": len(blocking_errors),
            "warning_count": len(warnings),
            "info_count": len(infos),
            "categories": category_counts,
        },
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Parse FluentControl InfoPad text into structured diagnostics.")
    parser.add_argument("input", nargs="?", default="-", help="Path to captured InfoPad text file, or '-' for stdin.")
    parser.add_argument("--json", action="store_true", help="Print structured JSON output.")
    parser.add_argument("--dump-ps1", action="store_true", help="Print read-only PowerShell UIA capture script.")
    args = parser.parse_args(argv)

    if args.dump_ps1:
        print(INFOPAD_UIA_PS1)
        return 0

    raw = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8", errors="replace")
    report = parse_infopad(raw)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(
            f"can_run_safely={report.can_run_safely} | "
            f"errors={len(report.blocking_errors)} | warnings={len(report.warnings)} | infos={len(report.infos)}"
        )
        for err in report.blocking_errors:
            loc = f"L{err.line_number} " if err.line_number is not None else ""
            print(f"  [ERROR:{err.category}] {loc}{err.message}")
        for warn in report.warnings:
            loc = f"L{warn.line_number} " if warn.line_number is not None else ""
            print(f"  [WARN:{warn.category}] {loc}{warn.message}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
