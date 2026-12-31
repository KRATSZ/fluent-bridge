param(
  [Parameter(Mandatory=$true)][ValidateSet('sim','real')][string]$TargetMode,
  [int]$TimeoutSec = 60
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

$script:Watch = [System.Diagnostics.Stopwatch]::StartNew()
$script:PidValue = $null
$script:BeforeMode = $null
$script:AfterMode = $null

function Emit-Result {
  param(
    [bool]$Ok,
    [bool]$Changed,
    [string]$ErrorMessage = ''
  )
  $errorValue = $null
  if ($ErrorMessage -ne '') { $errorValue = $ErrorMessage }
  $obj = [ordered]@{
    ok = $Ok
    changed = $Changed
    before_mode = $script:BeforeMode
    after_mode = $script:AfterMode
    target_mode = $TargetMode
    pid = $script:PidValue
    elapsed_ms = [int]$script:Watch.ElapsedMilliseconds
    error = $errorValue
  }
  $line = $obj | ConvertTo-Json -Compress -Depth 4
  [Console]::Out.WriteLine($line)
  if ($Ok) { exit 0 } else { exit 1 }
}

function Stop-WithFailure([string]$Message) {
  $changed = ($null -ne $script:AfterMode) -and ($script:AfterMode -ne $script:BeforeMode)
  Emit-Result -Ok $false -Changed $changed -ErrorMessage $Message
}

try {
  Add-Type -AssemblyName UIAutomationClient
  Add-Type -AssemblyName UIAutomationTypes
  $root = [System.Windows.Automation.AutomationElement]::RootElement
  $children = [System.Windows.Automation.TreeScope]::Children
  $descendants = [System.Windows.Automation.TreeScope]::Descendants
  $trueCondition = [System.Windows.Automation.Condition]::TrueCondition

  function Get-SystemSw {
    $procs = @(Get-Process SystemSW -ErrorAction SilentlyContinue)
    if ($procs.Count -ne 1) {
      throw ('Expected exactly one SystemSW process, found ' + $procs.Count)
    }
    $p = $procs[0]
    if ($p.SessionId -eq 0 -or $p.SessionId -ne (Get-Process -Id $PID).SessionId) {
      throw 'SystemSW is not in this interactive session'
    }
    return $p
  }

  function Get-MainWindow([int]$ExpectedPid) {
    $windows = @()
    try {
      foreach ($w in $root.FindAll($children, $trueCondition)) {
        try {
          if ($w.Current.ProcessId -ne $ExpectedPid) { continue }
          if ($w.Current.Name -ne 'FluentControl') { continue }
          if ($w.Current.IsOffscreen) { continue }
          $windows += $w
        } catch { }
      }
    } catch { }
    if ($windows.Count -ne 1) {
      throw ('Expected one visible FluentControl main window, found ' + $windows.Count)
    }
    return $windows[0]
  }

  function Get-Label([System.Windows.Automation.AutomationElement]$Window, [string]$AutomationId) {
    $cond = New-Object System.Windows.Automation.PropertyCondition(
      [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $AutomationId)
    $labels = $Window.FindAll($descendants, $cond)
    if ($labels.Count -ne 1) {
      throw ('Expected one ' + $AutomationId + ', found ' + $labels.Count)
    }
    return [string]$labels[0].Current.Name
  }

  function Get-ModeClass([string]$StatusLabel) {
    if ($null -eq $StatusLabel) { return $null }
    $text = $StatusLabel.Trim()
    # Same anchored rules as ApiSession.IsSimulated / IsReal / DetectMode.
    if ($text -cmatch '\A(?:Instrument Mode: *)?Simulated(?: \(TECAN,FLUENT,[0-9]+\))?\z') { return 'sim' }
    if ($text -cmatch '\A(?:Instrument Mode: *)?Real(?: \(TECAN,FLUENT,[0-9]+\))?\z') { return 'real' }
    return $null
  }

  function Test-EditModeLabel([string]$Label) {
    if ($null -eq $Label) { return $false }
    return ($Label.Trim() -cmatch '^Mode:\s*EDIT$')
  }

  function Get-RunMenuItem([System.Windows.Automation.AutomationElement]$Window) {
    $byId = @()
    $idCond = New-Object System.Windows.Automation.PropertyCondition(
      [System.Windows.Automation.AutomationElement]::AutomationIdProperty, 'Wpf_MainWindow_RunItem')
    foreach ($e in $Window.FindAll($descendants, $idCond)) { $byId += $e }
    if ($byId.Count -eq 1) { return $byId[0] }
    if ($byId.Count -gt 1) { throw ('Ambiguous Run menu item by AutomationId: ' + $byId.Count) }
    $byName = @()
    $menuCond = New-Object System.Windows.Automation.PropertyCondition(
      [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
      [System.Windows.Automation.ControlType]::MenuItem)
    foreach ($e in $Window.FindAll($descendants, $menuCond)) {
      try { if ([string]$e.Current.Name -ceq 'Run') { $byName += $e } } catch { }
    }
    if ($byName.Count -ne 1) { throw ('Run menu item not found or ambiguous: ' + $byName.Count) }
    return $byName[0]
  }

  function Get-TargetMenuItem([int]$ExpectedPid, [string]$Label) {
    $found = @()
    $topLevel = @()
    try {
      foreach ($w in $root.FindAll($children, $trueCondition)) {
        try { if ($w.Current.ProcessId -eq $ExpectedPid) { $topLevel += $w } } catch { }
      }
    } catch { }
    $menuCond = New-Object System.Windows.Automation.PropertyCondition(
      [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
      [System.Windows.Automation.ControlType]::MenuItem)
    foreach ($w in $topLevel) {
      try {
        foreach ($e in $w.FindAll($descendants, $menuCond)) {
          try {
            if ([string]$e.Current.Name -ieq $Label) { $found += $e }
          } catch { }
        }
      } catch { }
    }
    return $found
  }

  $proc = Get-SystemSw
  $script:PidValue = $proc.Id
  $main = Get-MainWindow $proc.Id
  $modeLabel = Get-Label $main 'ModeLbl'
  if (-not (Test-EditModeLabel $modeLabel)) {
    Stop-WithFailure ('Not in EditMode: ' + $modeLabel)
  }
  $statusLabel = Get-Label $main 'InstrumentStatusLbl'
  $before = Get-ModeClass $statusLabel
  if ($null -eq $before) {
    Stop-WithFailure ('Ambiguous instrument mode: ' + [string]$statusLabel)
  }
  $script:BeforeMode = $before
  $script:AfterMode = $before
  if ($before -eq $TargetMode) {
    Emit-Result -Ok $true -Changed $false
  }

  $runItem = Get-RunMenuItem $main
  $expand = $null
  if (-not $runItem.TryGetCurrentPattern(
      [System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$expand)) {
    Stop-WithFailure 'Run menu has no ExpandCollapsePattern'
  }
  try {
    if ($expand.Current.ExpandCollapseState -ne [System.Windows.Automation.ExpandCollapseState]::Expanded) {
      $expand.Expand()
    }
  } catch {
    Stop-WithFailure ('Expand Run menu failed: ' + $_.Exception.Message)
  }

  $expectedLabel = if ($TargetMode -eq 'real') { 'Switch to Real Mode' } else { 'Switch to Simulation Mode' }
  $menuDeadline = [DateTime]::UtcNow.AddSeconds([Math]::Min(5, [Math]::Max(1, $TimeoutSec)))
  $items = @()
  while ($true) {
    $items = @(Get-TargetMenuItem $proc.Id $expectedLabel)
    if ($items.Count -gt 1) {
      Stop-WithFailure ('Ambiguous menu item: ' + $expectedLabel + ' (' + $items.Count + ')')
    }
    if ($items.Count -eq 1) { break }
    if ([DateTime]::UtcNow -ge $menuDeadline) {
      Stop-WithFailure ('Menu item not found: ' + $expectedLabel)
    }
    Start-Sleep -Milliseconds 150
  }
  $item = $items[0]
  try {
    if (-not $item.Current.IsEnabled) {
      Stop-WithFailure ('Menu item disabled: ' + $expectedLabel)
    }
  } catch {
    Stop-WithFailure ('Unreadable menu item: ' + $_.Exception.Message)
  }
  $invoke = $null
  if (-not $item.TryGetCurrentPattern(
      [System.Windows.Automation.InvokePattern]::Pattern, [ref]$invoke)) {
    Stop-WithFailure 'Menu item has no InvokePattern'
  }
  try {
    $invoke.Invoke()
  } catch {
    Stop-WithFailure ('Invoke menu item failed: ' + $_.Exception.Message)
  }

  $deadline = [DateTime]::UtcNow.AddSeconds([Math]::Max(1, $TimeoutSec))
  $lastStatus = $null
  $lastModeLabel = $null
  while ($true) {
    try {
      $currentProc = Get-SystemSw
      if ($currentProc.Id -ne $script:PidValue) {
        Stop-WithFailure ('SystemSW pid changed: ' + $currentProc.Id)
      }
      $currentMain = Get-MainWindow $currentProc.Id
      $lastStatus = Get-Label $currentMain 'InstrumentStatusLbl'
      $lastModeLabel = Get-Label $currentMain 'ModeLbl'
      $detected = Get-ModeClass $lastStatus
      if ($null -ne $detected) { $script:AfterMode = $detected }
      if ($detected -eq $TargetMode -and (Test-EditModeLabel $lastModeLabel)) {
        $changed = ($script:BeforeMode -ne $script:AfterMode)
        Emit-Result -Ok $true -Changed $changed
      }
    } catch {
      if ($_.Exception.Message -like 'SystemSW pid changed*') {
        Stop-WithFailure $_.Exception.Message
      }
    }
    if ([DateTime]::UtcNow -ge $deadline) {
      Stop-WithFailure ('Timeout waiting for mode ' + $TargetMode + '; last status: ' +
        [string]$lastStatus + '; last mode label: ' + [string]$lastModeLabel)
    }
    Start-Sleep -Milliseconds 250
  }
} catch {
  Stop-WithFailure $_.Exception.Message
}
