[CmdletBinding(DefaultParameterSetName='Host')]
param(
    [Parameter(ParameterSetName='Host')][string]$Method = '',
    [Parameter(ParameterSetName='Host')][switch]$VerifiedStoredTips,
    [Parameter(ParameterSetName='Host')][switch]$ReviewedCrash,
    [Parameter(ParameterSetName='Host')][ValidateSet('auto','sim','real')][string]$Mode = 'auto',
    [Parameter(ParameterSetName='Host')][string]$AutoAnswerStoredTips = 'true',
    [Parameter(Mandatory=$true, ParameterSetName='Test')][switch]$CheckOnly
)
$ErrorActionPreference = 'Stop'
if (-not [Environment]::Is64BitProcess) { throw 'x64 PowerShell required' }
$install = Join-Path ${env:ProgramFiles(x86)} 'Tecan\FluentControl'
$dll = Join-Path $install 'Tecan.VisionX.API.V2.dll'
$actualVersion = (Get-Item -LiteralPath $dll).VersionInfo.FileVersion
if ($actualVersion -ne '3.1.11000.57898') {
    [Console]::Error.WriteLine("WARNING: Unreviewed API file version $actualVersion (expected 3.1.11000.57898); continuing.")
}
[void][Reflection.Assembly]::LoadFrom($dll)
$wpf = Join-Path ([Runtime.InteropServices.RuntimeEnvironment]::GetRuntimeDirectory()) 'WPF'
$refs = @($dll, "$install\Tecan.VisionX.API.ServiceInterfaces.V1.dll", 'System.dll', 'System.Core.dll', 'System.Web.Extensions.dll',
          "$wpf\UIAutomationClient.dll", "$wpf\UIAutomationTypes.dll", "$wpf\WindowsBase.dll")
Add-Type -Path (Join-Path $PSScriptRoot 'ApiSession.cs') -ReferencedAssemblies $refs
if ($CheckOnly) {
    if (-not [ApiSession]::IsSimulated('Instrument Mode: Simulated (TECAN,FLUENT,123)')) { throw 'Instrument mode' }
    if (-not [ApiSession]::IsSimulated('Instrument Mode: Simulated (TECAN,FLUENT,1234567890)')) { throw 'Instrument mode serial' }
    if (-not [ApiSession]::IsReal('Instrument Mode: Real (TECAN,FLUENT,1234567890)')) { throw 'Real instrument mode' }
    if ([ApiSession]::IsReal('Instrument Mode: Simulated (TECAN,FLUENT,1234567890)')) { throw 'Simulated is not real' }
    if ([ApiSession]::IsReal('Instrument Mode: Real (TECAN,FLUENT,Real)')) { throw 'Ambiguous real serial' }
    foreach ($bad in @('Real', 'Real (TECAN,FLUENT,123)', 'Not Simulated', 'Simulated / Real',
                       'Simulated (TECAN,FLUENT,123) Real', 'Instrument Mode: Simulated / Real (TECAN,FLUENT,123)',
                       'Instrument Mode: Real (TECAN,FLUENT,123) Simulated')) {
        if ($bad -eq 'Real' -or $bad -eq 'Real (TECAN,FLUENT,123)') {
            if ([ApiSession]::IsSimulated($bad)) { throw 'Ambiguous instrument mode' }
            if ([ApiSession]::DetectMode($bad) -ne 'real') { throw 'Bare real label' }
        } else {
            if ([ApiSession]::IsSimulated($bad) -or [ApiSession]::IsReal($bad)) { throw 'Ambiguous instrument mode' }
            if ($null -ne [ApiSession]::DetectMode($bad)) { throw 'DetectMode ambiguous' }
        }
    }
    if ([ApiSession]::DetectMode('Instrument Mode: Simulated (TECAN,FLUENT,1234567890)') -ne 'sim') { throw 'Detect sim' }
    if ([ApiSession]::DetectMode('Instrument Mode: Real (TECAN,FLUENT,1234567890)') -ne 'real') { throw 'Detect real' }
    if ($null -ne [ApiSession]::DetectMode($null)) { throw 'Detect null' }
    if ($null -ne [ApiSession]::DetectMode('')) { throw 'Detect empty' }
    $q = 'Start run with stored DiTi positions? Select No if you want to run with fresh DiTis.'
    $id = 'VX_APPFR_011_003'
    if ([ApiSession]::Choice($id, $q, @('Yes','No')) -ne 0) { throw 'Stored tips' }
    if ([ApiSession]::Choice($id, $q, @('No','Yes')) -ne 1) { throw 'Button order' }
    if ([ApiSession]::Choice($id, $q, @('Yes','Yes')) -ne -1) { throw 'Duplicate' }
    if ([ApiSession]::Choice($id, '', @('Yes','No')) -ne -1) { throw 'Empty' }
    if ([ApiSession]::Choice($id, ($q+' Reset'), @('Yes','No')) -ne -1) { throw 'Mixed' }
    if ([ApiSession]::Choice($id, $q, @('No','Reset')) -ne -1) { throw 'Reset button' }
    if ([ApiSession]::Choice('FCA_DEVAX_001_075', $q, @('Yes','No')) -ne -1) { throw 'Hardware' }
    if ([ApiSession]::Choice('VX_APPFR_010_006', $q, @('Yes','No')) -ne -1) { throw 'Reinitialize' }
    if ([ApiSession]::Choice('VX_APPFR_011_003', ($q -replace 'stored DiTi positions','fresh DiTis'), @('Yes','No')) -ne -1) { throw 'Fresh DiTis' }
    $msg = 'A different method has a saved Recovery Point. Do you want to discard it? Discard = Run with Method Recovery active Keep = Run with Method Recovery disabled, and keep the saved Recovery Point'
    $buttons = [string[]]::new(4)
    $buttons[1]='Discard Previous'; $buttons[2]='Keep Previous'; $buttons[3]='Cancel'
    if (-not [ApiSession]::RecoveryQuestion('VX_RUNTM_002_020', $msg, $buttons)) { throw 'Recovery prompt' }
    if ([ApiSession]::RecoveryQuestion('VX_RUNTM_002_020', ($msg+' Reset'), $buttons)) { throw 'Extra text' }
    $buttons[2]='Discard Previous'
    if ([ApiSession]::RecoveryQuestion('VX_RUNTM_002_020', $msg, $buttons)) { throw 'Ambiguous recovery' }
    $json = [ApiSession]::ParseCommand('{"cmd":"prepare","expires":12345,"method":"Demo","mode":"sim"}')
    if ($json['cmd'] -ne 'prepare' -or $json['expires'] -ne 12345 -or $json['method'] -ne 'Demo' -or $json['mode'] -ne 'sim') {
        throw 'JSON command parse'
    }
    $run = [ApiSession]::ParseCommand('{"cmd":"run","expires":999,"mode":"real"}')
    if ($run['cmd'] -ne 'run' -or $run['expires'] -ne 999 -or $run['mode'] -ne 'real') { throw 'JSON run parse' }
    $set = [ApiSession]::ParseCommand('{"cmd":"set-var","name":"V1","value":"hello"}')
    if ($set['cmd'] -ne 'set-var' -or $set['name'] -ne 'V1' -or $set['value'] -ne 'hello') { throw 'JSON set-var parse' }
    $light = [ApiSession]::ParseCommand('{"cmd":"light","on":true}')
    if ($light['cmd'] -ne 'light' -or -not $light['hasBool'] -or -not $light['bool']) { throw 'JSON light parse' }
    $legacy = [ApiSession]::ParseCommand('check 456')
    if ($legacy['cmd'] -ne 'check' -or $legacy['expires'] -ne 456) { throw 'Legacy command parse' }
    $legacyMethod = [ApiSession]::ParseCommand('prepare 789 Demo sim')
    if ($legacyMethod['cmd'] -ne 'prepare' -or $legacyMethod['expires'] -ne 789 -or
        $legacyMethod['method'] -ne 'Demo' -or $legacyMethod['mode'] -ne 'sim') { throw 'Legacy prepare parse' }
    Write-Output 'V2 compile and static rules passed. No client instantiated.'
    return
}
Set-Location -LiteralPath $install
[Environment]::CurrentDirectory = $install
$autoTipsText = $AutoAnswerStoredTips.Trim().ToLowerInvariant().TrimStart('$')
$autoTips = switch ($autoTipsText) {
    'true' { $true }
    '1' { $true }
    'false' { $false }
    '0' { $false }
    default { throw "Invalid -AutoAnswerStoredTips value: $AutoAnswerStoredTips" }
}
[ApiSession]::Serve($Method, $VerifiedStoredTips.IsPresent, $ReviewedCrash.IsPresent, $Mode, $autoTips)
