"""Local guard builders for the standalone simulator client. No remote transport."""

from __future__ import annotations

import re
from typing import Any


RED_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\bvx_appfr_010_006\b", "强制重初始化确认弹窗 (VX_APPFR_010_006)"),
    (r"\bre-?initializ", "强制重新初始化仪器 (Initialize)"),
    (r"\binitialize\s+instrument\b", "初始化仪器 (Initialize Instrument)"),
    (r"\breset\s+all\b", "清空全部吸头/耗材库存 (Reset all)"),
    (r"\bfresh\s+diti", "重置吸头为满盒 (fresh DiTis)"),
    (r"\bdelete\b|\bremove\s+permanently\b", "删除对象/脚本 (Delete)"),
    (r"\boverwrite\b", "覆盖已有配置/方法 (Overwrite)"),
    (r"\bfirmware\b|\bfactory\s+reset\b", "固件或出厂级修改"),
)


FATAL_ERROR_PATTERNS: tuple[str, ...] = (
    r"FCA_DEVAX_001_075",
    r"NullReferenceException",
    r"VX_RUNTM_002_002",
    r"uninitialized",
    r"not\s+completely\s+initialized",
)


def build_status_ps(history_limit: int = 5) -> str:
    """PowerShell script that reads SystemSW state + full dialog text (TextPattern + ValuePattern + Name)."""
    return rf"""
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$procs = @(Get-Process SystemSW -ErrorAction SilentlyContinue)
$drv = @(Get-Process AutoMachineClientFluent -ErrorAction SilentlyContinue)
$mainTitle = ""
$dialogs = @()

function Get-ElementFullText($el) {{
    $parts = New-Object System.Collections.Generic.List[string]
    try {{
        $tp = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$tp)) {{
            $t = $tp.DocumentRange.GetText(4000)
            if ($t -and $t.Trim()) {{ $parts.Add($t.Trim()) }}
        }}
    }} catch {{}}
    try {{
        $vp = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {{
            $v = $vp.Current.Value
            if ($v -and $v.Trim()) {{ $parts.Add($v.Trim()) }}
        }}
    }} catch {{}}
    try {{
        $n = $el.Current.Name
        if ($n -and $n.Trim()) {{ $parts.Add($n.Trim()) }}
    }} catch {{}}
    return $parts
}}

if ($procs.Count -gt 0) {{
    $root = [System.Windows.Automation.AutomationElement]::RootElement
    $pidSet = @($procs | ForEach-Object {{ [int]$_.Id }})
    $topWins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
    for ($i = 0; $i -lt $topWins.Count; $i++) {{
        $w = $topWins.Item($i)
        if ($pidSet -notcontains [int]$w.Current.ProcessId) {{ continue }}
        if (-not $mainTitle -and $w.Current.Name -match 'FluentControl') {{
            $mainTitle = $w.Current.Name
        }}
        $candWins = @($w)
        $subWins = $w.FindAll([System.Windows.Automation.TreeScope]::Children, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Window)))
        for ($j = 0; $j -lt $subWins.Count; $j++) {{ $candWins += $subWins.Item($j) }}
        foreach ($cw in $candWins) {{
            if ($cw.Current.Name -match '^FluentControl' -and $cw -eq $w) {{ continue }}
            $desc = $cw.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
            $texts = New-Object System.Collections.Generic.List[string]
            $buttons = New-Object System.Collections.Generic.List[string]
            for ($k = 0; $k -lt $desc.Count; $k++) {{
                $e = $desc.Item($k)
                $ct = $e.Current.ControlType.ProgrammaticName
                if ($ct -eq 'ControlType.Button' -and $e.Current.Name) {{
                    if (-not $buttons.Contains($e.Current.Name)) {{ $buttons.Add($e.Current.Name) }}
                }} else {{
                    foreach ($s in (Get-ElementFullText $e)) {{
                        if (-not $texts.Contains($s)) {{ $texts.Add($s) }}
                    }}
                }}
            }}
            $joined = ($texts -join "`n")
            $ids = @([regex]::Matches($joined, '[A-Z]{{2,5}}_[A-Z0-9]{{3,8}}_\d{{3}}_\d{{3}}') | ForEach-Object {{ $_.Value }} | Select-Object -Unique)
            $dialogs += [PSCustomObject]@{{
                title = $cw.Current.Name
                error_ids = $ids
                body_text = $joined
                buttons = @($buttons)
            }}
        }}
    }}
}}

$hist = @()
$histPath = "C:\ProgramData\Tecan\Tecan Error Handling\v1.0\Tecan.VisionX.CommonDialog.Core.History.xml"
if (Test-Path $histPath) {{
    try {{
        [xml]$doc = Get-Content $histPath -Raw -Encoding UTF8
        $nodes = @($doc.SelectNodes("//*[local-name()='HistoryEntry' or local-name()='Entry' or local-name()='Dialog']"))
        if ($nodes.Count -gt 0) {{
            $tail = $nodes | Select-Object -Last {int(history_limit)}
            foreach ($n in $tail) {{
                $hist += [PSCustomObject]@{{ raw = ($n.OuterXml.Substring(0, [Math]::Min(500, $n.OuterXml.Length))) }}
            }}
        }}
    }} catch {{}}
}}

$out = [PSCustomObject]@{{
    systemsw_running = ($procs.Count -gt 0)
    systemsw_pids = @($procs | ForEach-Object {{ [int]$_.Id }})
    main_window_title = $mainTitle
    driver_running = ($drv.Count -gt 0)
    dialogs = @($dialogs)
    recent_history = @($hist)
}}
$out | ConvertTo-Json -Depth 6 -Compress
"""


def build_click_dialog_ps(dialog_title: str, button_name: str, wait_after_s: int = 4) -> str:
    safe_title = dialog_title.replace("'", "''")
    safe_btn = button_name.replace("'", "''")
    return rf"""
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$procs = @(Get-Process SystemSW -ErrorAction SilentlyContinue)
if ($procs.Count -eq 0) {{ Write-Output '{{"clicked":false,"error":"SystemSW not running"}}'; exit 0 }}
$root = [System.Windows.Automation.AutomationElement]::RootElement
$pidSet = @($procs | ForEach-Object {{ [int]$_.Id }})
$topWins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
$clicked = $false
for ($i = 0; $i -lt $topWins.Count -and -not $clicked; $i++) {{
    $w = $topWins.Item($i)
    if ($pidSet -notcontains [int]$w.Current.ProcessId) {{ continue }}
    $cands = @($w)
    $sub = $w.FindAll([System.Windows.Automation.TreeScope]::Children, (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Window)))
    for ($j = 0; $j -lt $sub.Count; $j++) {{ $cands += $sub.Item($j) }}
    foreach ($cw in $cands) {{
        if ($cw.Current.Name -ne '{safe_title}') {{ continue }}
        $btn = $cw.FindFirst([System.Windows.Automation.TreeScope]::Descendants, (New-Object System.Windows.Automation.AndCondition(
            (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Button)),
            (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty, '{safe_btn}'))
        )))
        if ($btn) {{
            $btn.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
            $clicked = $true
            break
        }}
    }}
}}
Start-Sleep -Seconds {int(wait_after_s)}
[PSCustomObject]@{{ clicked = $clicked; dialog_title = '{safe_title}'; button = '{safe_btn}' }} | ConvertTo-Json -Compress
"""


def assess_post_action(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Compare pre/post snapshots; crash or fatal error dialog forces FAILED."""
    issues: list[str] = []
    if before.get("systemsw_running") and not after.get("systemsw_running"):
        issues.append("SystemSW 进程在动作后消失（疑似崩退），强制判 FAILED。")

    before_pids = set(before.get("systemsw_pids") or [])
    after_pids = set(after.get("systemsw_pids") or [])
    if before_pids and after_pids and before_pids != after_pids:
        issues.append(f"SystemSW PID 发生变化 ({sorted(before_pids)} -> {sorted(after_pids)})。")

    for dlg in after.get("dialogs") or []:
        title = str(dlg.get("title", ""))
        body = str(dlg.get("body_text", ""))
        ids = " ".join(dlg.get("error_ids") or [])
        blob = f"{title} {ids} {body}"
        if title.lower() == "error":
            issues.append(f"动作后弹出 Error 窗口：{body[:180]}")
        for pat in FATAL_ERROR_PATTERNS:
            if re.search(pat, blob, flags=re.IGNORECASE):
                issues.append(f"命中阻断/崩溃特征 {pat!r}：{body[:180]}")
                break

    if issues:
        return {"status": "FAILED", "issues": issues}
    return {"status": "OK", "issues": []}
