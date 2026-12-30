param(
    [Parameter(Mandatory=$true, ParameterSetName='Host')][string]$Method,
    [Parameter(ParameterSetName='Host')][switch]$VerifiedStoredTips,
    [Parameter(Mandatory=$true, ParameterSetName='Test')][switch]$CheckOnly
)
$ErrorActionPreference = 'Stop'
if (-not [Environment]::Is64BitProcess) { throw 'x64 PowerShell required' }
$install = Join-Path ${env:ProgramFiles(x86)} 'Tecan\FluentControl'
$dll = Join-Path $install 'Tecan.VisionX.API.V2.dll'
if ((Get-Item -LiteralPath $dll).VersionInfo.FileVersion -ne '3.1.11000.57898') {
    throw 'Unreviewed API file version'
}
[void][Reflection.Assembly]::LoadFrom($dll)
$wpf = Join-Path ([Runtime.InteropServices.RuntimeEnvironment]::GetRuntimeDirectory()) 'WPF'
$refs = @($dll, "$install\Tecan.VisionX.API.ServiceInterfaces.V1.dll", 'System.dll', 'System.Core.dll', 'System.Web.Extensions.dll',
          "$wpf\UIAutomationClient.dll", "$wpf\UIAutomationTypes.dll", "$wpf\WindowsBase.dll")
Add-Type -Path (Join-Path $PSScriptRoot 'ApiSession.cs') -ReferencedAssemblies $refs
if ($CheckOnly) {
    $q = 'Start run with stored DiTi positions? Select No if you want to run with fresh DiTis.'
    $id = 'VX_APPFR_011_003'
    if ([ApiSession]::Choice($id, $q, @('Yes','No')) -ne 0) { throw 'Stored tips' }
    if ([ApiSession]::Choice($id, $q, @('No','Yes')) -ne 1) { throw 'Button order' }
    if ([ApiSession]::Choice($id, $q, @('Yes','Yes')) -ne -1) { throw 'Duplicate' }
    if ([ApiSession]::Choice($id, '', @('Yes','No')) -ne -1) { throw 'Empty' }
    if ([ApiSession]::Choice($id, ($q+' Reset'), @('Yes','No')) -ne -1) { throw 'Mixed' }
    if ([ApiSession]::Choice('FCA_DEVAX_001_075', $q, @('Yes','No')) -ne -1) { throw 'Hardware' }
    Write-Output 'V2 compile and static rules passed. No client instantiated.'
    return
}
Set-Location -LiteralPath $install
[Environment]::CurrentDirectory = $install
[ApiSession]::Serve($Method, $VerifiedStoredTips.IsPresent)
