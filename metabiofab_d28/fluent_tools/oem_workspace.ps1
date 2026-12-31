# Loaded only by the Session 1 -sim switch owner, inside its exclusive lease.
# Originals never live in a task scratch directory that cleanup can delete.
function Assert-PlainPath([string]$path) {
  $item = Get-Item -LiteralPath $path -Force -ErrorAction Stop
  while ($item) {
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Link in simulator path' }
    if ($item -is [IO.DirectoryInfo]) { $item = $item.Parent } else { $item = $item.Directory }
  }
}

function Get-TreeFingerprint([string]$path, [string]$manifest = '') {
  Assert-PlainPath $path
  $items = @(Get-ChildItem -LiteralPath $path -Recurse -Force -ErrorAction Stop | Sort-Object FullName)
  $lines = [Collections.Generic.List[string]]::new()
  $sha = [Security.Cryptography.SHA256]::Create()
  $count = 0
  try {
    foreach ($entry in $items) {
      if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked catalog entry' }
      $relative = $entry.FullName.Substring($path.Length + 1)
      if ($entry.PSIsContainer) { $lines.Add("D $relative"); continue }
      $file = [IO.File]::OpenRead($entry.FullName)
      try { $digest = [BitConverter]::ToString($sha.ComputeHash($file)).Replace('-', '') }
      finally { $file.Dispose() }
      $lines.Add("$digest $relative")
      $count++
    }
    if (-not $count) { throw 'Empty database' }
    $bytes = [Text.Encoding]::UTF8.GetBytes([string]::Join([char]10, $lines.ToArray()))
    if ($manifest) { [IO.File]::WriteAllBytes($manifest, $bytes) }
    $digest = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '').ToLowerInvariant()
    return [ordered]@{files=$count; directories=$items.Count-$count; sha256=$digest}
  } finally { $sha.Dispose() }
}

function Save-OemSnapshot {
  if ($env:COMPUTERNAME -ne '__SIM_MACHINE__' -or
      [IO.Path]::GetFileName($src) -ne '780_liqFCA_MCA_RGA.config' -or
      $task -notmatch '^OEMFluentConfig_[a-f0-9]{32}$') { throw 'Wrong simulation target' }
  Assert-PlainPath $db
  Assert-PlainPath $sys
  Assert-PlainPath $src
  Assert-PlainPath $wl
  [void][IO.Directory]::CreateDirectory((Split-Path $snapshot))
  Assert-PlainPath (Split-Path $snapshot)
  New-Item -ItemType Directory -Path $snapshot -ErrorAction Stop | Out-Null
  [IO.File]::Copy($sys, "$snapshot\system.config", $false)
  [IO.File]::Copy($wl, "$snapshot\NL_Carrier.gwl", $false)
  $cfgHash = Hash-File "$snapshot\system.config"
  $wlHash = Hash-File "$snapshot\NL_Carrier.gwl"
  if ($cfgHash -ne $orig -or $wlHash -ne (Hash-File $wl)) { throw 'Unverified config or GWL backup' }
  $source = Get-TreeFingerprint $db "$snapshot\database.sha256"
  $null = & robocopy.exe $db "$snapshot\DataBase" /E /COPY:DAT /DCOPY:DAT /R:1 /W:1 /XJ /NFL /NDL /NJH /NJS /NP
  if ($LASTEXITCODE -ge 8) { throw 'Database backup failed' }
  $copied = Get-TreeFingerprint "$snapshot\DataBase"
  if ($copied.sha256 -ne $source.sha256 -or (Hash-File "$snapshot\database.sha256") -ne $source.sha256) {
    throw 'Database fingerprint mismatch'
  }
  $report = [ordered]@{
    path=$snapshot; verified=$true; system_config_sha256=$cfgHash; worklist_sha256=$wlHash
    database=$source; database_backup_sha256=$copied.sha256; retained=$true
  }
  foreach ($part in $parts) {
    $saved = Join-Path "$snapshot\DataBase" $part.rel
    $report[$part.key] = Get-TreeFingerprint $saved
    foreach ($leaf in $part.files) {
      if (-not [IO.File]::Exists("$saved\$leaf")) { throw 'Required catalog entry missing' }
    }
  }
  # Saving the demo selector may *immediately* restart SystemSW and migrate
  # other workspaces as well as system-specific entries outside Workspaces.
  $null = & robocopy.exe "$snapshot\DataBase" "$dir\isolated" /E /COPY:DAT /DCOPY:DAT /R:1 /W:1 /XJ /NFL /NDL /NJH /NJS /NP
  if ($LASTEXITCODE -ge 8 -or (Get-TreeFingerprint "$dir\isolated").sha256 -ne $source.sha256) {
    throw 'Isolated database mismatch'
  }
  $report | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath "$snapshot\backup.json" -Encoding UTF8
  return $report
}

function Test-OemCatalogs {
  $checks = [ordered]@{}
  foreach ($part in $parts) {
    $tree = Get-TreeFingerprint (Join-Path $db $part.rel)
    if ($tree.sha256 -ne $result.snapshot[$part.key].sha256) { throw 'Shared catalog drift' }
    $checks[$part.key] = $tree
  }
  if ((Hash-File $wl) -ne $result.snapshot.worklist_sha256) { throw 'Worklist drift' }
  return $checks
}

function Test-StartupMetadata([string]$relative) {
  # Distinguish the live application's dirty flag from an edit to a setting.
  $volatile = $relative -eq 'SystemSpecific\Configuration\__VOLATILE_ID__.xvfg'
  if (-not $volatile -and $relative -ne 'SystemSpecific\Configuration\__CONFIG_ID__.xcfg') {
    throw 'Unexpected database changes on restart'
  }
  $tag = if ($volatile) { 'VolatileConfiguration' } else { 'Configuration' }
  $normalized = foreach ($root in @("$snapshot\DataBase", $db)) {
    $xml = New-Object Xml.XmlDocument
    $xml.XmlResolver = $null
    $xml.LoadXml([IO.File]::ReadAllText((Join-Path $root $relative)))
    $rev = $xml.SelectNodes("//*[local-name()='$tag' and @dataVersion]")
    $sum = $xml.SelectNodes("//*[local-name()='Checksum']")
    if ($rev.Count -ne 1 -or $sum.Count -ne 1) { throw 'Unexpected system XML' }
    $rev[0].RemoveAttribute('dataVersion')
    $sum[0].InnerText = ''
    if ($volatile) {
      $flag = $xml.SelectNodes("//*[local-name()='Dirty']")
      $expected = if ($root -eq $db) { 'True' } else { 'False' }
      if ($flag.Count -ne 1 -or $flag[0].InnerText -ne $expected) { throw 'Unexpected Dirty state' }
      $flag[0].InnerText = ''
    }
    $xml.OuterXml
  }
  if ($normalized.Count -ne 2 -or $normalized[0] -cne $normalized[1]) { throw 'Configuration content changed' }
}

function Mount-SimCopies {
  if (Get-Process SystemSW -ErrorAction SilentlyContinue) { throw 'Cannot swap an open catalog' }
  $null = Test-OemCatalogs
  if ((Get-TreeFingerprint $db).sha256 -ne $result.snapshot.database.sha256) { throw 'Source changed' }
  [IO.Directory]::Move($db, "$snapshot\held-DataBase")
  try { [IO.Directory]::Move("$dir\isolated", $db) }
  catch { [IO.Directory]::Move("$snapshot\held-DataBase", $db); throw }
  $result.isolated = $true
}

function Restore-WorkingFiles([string]$working) {
  # Executing a method advances FluentControl's local audit repository. Restore
  # the files into the OEM's up-to-date working copy, leaving SVN bookkeeping
  # intact. Reinstalling an older working copy can trigger VX_APPFR_003_002.
  if (Get-Process SystemSW -ErrorAction SilentlyContinue) { throw 'Open working copy' }
  $baseline = "$snapshot\DataBase"
  Assert-PlainPath $working
  Assert-PlainPath $baseline
  foreach ($root in @($working,$baseline)) {
    $names = @(Get-ChildItem -LiteralPath $root -Force | Sort-Object Name | ForEach-Object { $_.Name })
    if ($names.Count -ne 3 -or @($names | Where-Object {
        $_ -notin @('SystemSpecific','UserSpecific','.svn') }).Count) { throw 'Unexpected database layout' }
  }
  $svn = Get-TreeFingerprint "$working\.svn"
  $proof = [ordered]@{svn_before=$svn; svn_backup=Get-TreeFingerprint "$baseline\.svn"}
  foreach ($sub in @('SystemSpecific','UserSpecific')) {
    $from = Join-Path $baseline $sub
    $to = Join-Path $working $sub
    $expected = Get-TreeFingerprint $from
    $current = Get-TreeFingerprint $to
    if ($current.sha256 -ne $expected.sha256) {
      $null = & robocopy.exe $from $to /E /COPY:DAT /DCOPY:DAT /IS /IT /R:1 /W:1 /XJ /NFL /NDL /NJH /NJS /NP
      if ($LASTEXITCODE -ge 8) { throw 'Working file restore failed' }
    }
    $after = Get-TreeFingerprint $to
    if ($after.sha256 -ne $expected.sha256) { throw 'Working file mismatch' }
    $proof[$sub] = [ordered]@{source=$expected; restored=$after}
  }
  $proof.svn_after = Get-TreeFingerprint "$working\.svn"
  if ($proof.svn_after.sha256 -ne $svn.sha256) { throw 'Versioning metadata changed during restore' }
  $proof.database = Get-TreeFingerprint $working
  $proof.working_files_exact = $true
  return $proof
}

function Restore-OemCatalogs {
  if (Get-Process SystemSW -ErrorAction SilentlyContinue) { throw 'Cannot restore an open catalog' }
  $held = "$snapshot\held-DataBase"
  if ([IO.Directory]::Exists($held)) {
    if ((Get-TreeFingerprint $held).sha256 -ne $result.snapshot.database.sha256) { throw 'Original changed' }
    if ((Get-TreeFingerprint "$snapshot\DataBase").sha256 -ne $result.snapshot.database.sha256) {
      throw 'Backup changed'
    }
    if ([IO.Directory]::Exists($db)) {
      Assert-PlainPath $db
      $result.working_copy = Restore-WorkingFiles $db
      # The independently verified, complete snapshot remains outside the
      # temporary tree. Retire the held twin only after working file checks.
      $null = Test-OemCatalogs
      [IO.Directory]::Move($held, "$dir\retired-DataBase")
    } else {
      [IO.Directory]::Move($held, $db)
    }
  }
  $result.restored_catalogs = Test-OemCatalogs
  $result.restored_catalogs.database = Get-TreeFingerprint $db "$dir\closed.sha256"
  $expected = if ($result.working_copy) { $result.working_copy.database } else { $result.snapshot.database }
  if ($result.restored_catalogs.database.sha256 -ne $expected.sha256) { throw 'Restored database mismatch' }
}
