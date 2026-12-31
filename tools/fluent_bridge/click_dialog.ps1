param(
  [Parameter(Mandatory=$true)][int]$ExpectedPid,
  [Parameter(Mandatory=$true)][string]$ButtonName,
  [string]$DialogTitle = '',
  [int]$TimeoutSec = 10
)
$ErrorActionPreference = 'Stop'

function Emit-Fail([string]$Code, [string]$Message) {
  $obj = [pscustomobject]@{
    ok = $false
    invoked = $false
    code = $Code
    error = $Message
    expected_pid = $ExpectedPid
    button = $ButtonName
    dialog_title = $DialogTitle
    checked_at = [DateTime]::UtcNow.ToString('o')
  }
  $obj | ConvertTo-Json -Depth 5 -Compress
  exit 1
}

try {
  Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
  if ($ExpectedPid -le 0) { Emit-Fail 'INVALID_PID' 'ExpectedPid must be a positive integer' }
  if ([string]::IsNullOrWhiteSpace($ButtonName)) { Emit-Fail 'INVALID_BUTTON' 'ButtonName is empty' }

  $root = [System.Windows.Automation.AutomationElement]::RootElement
  $tc = [System.Windows.Automation.Condition]::TrueCondition
  $children = [System.Windows.Automation.TreeScope]::Children
  $descendants = [System.Windows.Automation.TreeScope]::Descendants
  $winCond = [System.Windows.Automation.PropertyCondition]::new(
    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
    [System.Windows.Automation.ControlType]::Window)
  $deadline = [DateTime]::UtcNow.AddSeconds([Math]::Max(1, $TimeoutSec))
  $lastCode = 'NO_MATCHING_DIALOG'
  $lastMessage = 'no matching dialog'

  while ($true) {
    $procs = @(Get-Process SystemSW -ErrorAction SilentlyContinue)
    if ($procs.Count -eq 0) {
      if ([DateTime]::UtcNow -ge $deadline) { Emit-Fail 'SYSTEMSW_NOT_RUNNING' 'SystemSW is not running' }
    } elseif ($procs.Count -gt 1) {
      Emit-Fail 'MULTIPLE_PROCESSES' ('multiple SystemSW processes: ' + (($procs | ForEach-Object { $_.Id }) -join ','))
    } elseif ($procs[0].Id -ne $ExpectedPid) {
      Emit-Fail 'PID_MISMATCH' ('SystemSW pid is ' + $procs[0].Id + ', expected ' + $ExpectedPid)
    } else {
      $dialogs = @()
      foreach ($top in $root.FindAll($children, $tc)) {
        try {
          if ($top.Current.ProcessId -ne $ExpectedPid) { continue }
          $candidates = @($top) + @($top.FindAll($descendants, $winCond))
          foreach ($win in $candidates) {
            try {
              $title = [string]$win.Current.Name
              if (($win -eq $top) -and ($title -eq 'FluentControl')) { continue }
              $dialogs += $win
            } catch { }
          }
        } catch { }
      }
      if ($DialogTitle -ne '') {
        $matched = @()
        foreach ($d in $dialogs) {
          try { if ([string]$d.Current.Name -ceq $DialogTitle) { $matched += $d } } catch { }
        }
      } else {
        $matched = @($dialogs)
      }
      if ($matched.Count -eq 0) {
        $lastCode = 'NO_MATCHING_DIALOG'
        $lastMessage = 'no matching dialog'
      } elseif ($matched.Count -gt 1) {
        Emit-Fail 'AMBIGUOUS_DIALOGS' ('multiple matching dialogs: ' + $matched.Count)
      } else {
        $target = $matched[0]
        $actualTitle = ''
        try { $actualTitle = [string]$target.Current.Name } catch { }
        $buttons = @()
        foreach ($e in $target.FindAll($descendants, $tc)) {
          try {
            $c = $e.Current
            if ($c.ControlType.ProgrammaticName -ne 'ControlType.Button') { continue }
            if (-not $c.IsEnabled) { continue }
            if ([string]$c.Name -ceq $ButtonName) { $buttons += $e }
          } catch { }
        }
        if ($buttons.Count -eq 0) {
          $lastCode = 'BUTTON_MISSING_OR_AMBIGUOUS'
          $lastMessage = 'matching enabled button not found'
        } elseif ($buttons.Count -gt 1) {
          Emit-Fail 'BUTTON_MISSING_OR_AMBIGUOUS' ('multiple enabled buttons named ' + $ButtonName)
        } else {
          $button = $buttons[0]
          $invokePattern = $null
          if (-not $button.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$invokePattern)) {
            Emit-Fail 'INVOKE_PATTERN_UNAVAILABLE' 'button has no InvokePattern'
          }
          $procs2 = @(Get-Process SystemSW -ErrorAction SilentlyContinue)
          if ($procs2.Count -ne 1 -or $procs2[0].Id -ne $ExpectedPid) {
            Emit-Fail 'PID_CHANGED' 'SystemSW process changed before click'
          }
          try {
            $invokePattern.Invoke()
          } catch {
            Emit-Fail 'INVOKE_FAILED' $_.Exception.Message
          }
          $out = [pscustomobject]@{
            ok = $true
            invoked = $true
            code = 'OK'
            expected_pid = $ExpectedPid
            pid = $procs2[0].Id
            dialog_title = $actualTitle
            button = $ButtonName
            clicked_at = [DateTime]::UtcNow.ToString('o')
          }
          $out | ConvertTo-Json -Depth 5 -Compress
          exit 0
        }
      }
    }
    if ([DateTime]::UtcNow -ge $deadline) {
      Emit-Fail $lastCode $lastMessage
    }
    Start-Sleep -Milliseconds 250
  }
} catch {
  Emit-Fail 'CLICK_ERROR' $_.Exception.Message
}
