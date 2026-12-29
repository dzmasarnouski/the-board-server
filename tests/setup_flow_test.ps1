<#
Flow test of windows\installer\run-setup.ps1 with stub scripts in a temporary folder: which steps
run, the messages and the exit code. It installs nothing and touches no real service or task.

    powershell -ExecutionPolicy Bypass -File tests\setup_flow_test.ps1
#>
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$src = Join-Path ([IO.Path]::GetTempPath()) ('theboard-flow-' + [guid]::NewGuid())
$win = Join-Path $src 'windows'
New-Item -ItemType Directory -Force $win | Out-Null
@'
param([string]$PublicUrl, [string]$ToolsDir, [string]$Root)
$global:calls += "install $PublicUrl"
if ($global:fail -contains 'install') { throw 'simulated install failure' }
'@ | Set-Content (Join-Path $win 'install.ps1')
@'
param([string]$Step)
$global:calls += "tailscale $Step"
if ($Step -eq 'Address') { return 'https://pc.example.ts.net' }
if ($global:fail -contains 'funnel') { throw 'simulated funnel failure' }
'@ | Set-Content (Join-Path $win 'tailscale.ps1')
@'
param([string]$To, [string]$Root)
$global:calls += "backup $To"
if ($global:fail -contains 'backup') { throw 'simulated backup failure' }
'@ | Set-Content (Join-Path $win 'backup-task.ps1')

# These functions hide the real commands from run-setup.ps1.
function global:Read-Host { }
function global:Write-Host { param($Object, $ForegroundColor) $global:shown += "$Object`n" }
function global:Get-ScheduledTask { param($TaskName, $ErrorAction) $global:task }

$script:bad = 0
function Check($what, $cond) {
    if ($cond) { Write-Output "  ok  $what" } else { Write-Output "FAIL  $what"; $script:bad++ }
}
function Run($params, $failing = @(), $task = $null) {
    $global:calls = @(); $global:shown = ''; $global:fail = $failing; $global:task = $task
    & (Join-Path $repo 'windows/installer/run-setup.ps1') -Source $src -ToolsDir 'x' @params
    $script:exit = $LASTEXITCODE
}
$ts = @{ Tailscale = $true }
$tsBackup = @{ Tailscale = $true; BackupTo = 'D:\Board Backup' }
$ready = [pscustomobject]@{ State = 'Ready' }
$backupCmd = 'C:\TheBoard\app\windows\backup-task.ps1 -To'
$funnelCmd = 'C:\TheBoard\app\windows\tailscale.ps1 -Step Funnel'
try {
    Run $tsBackup
    Check 'folder given: address, install, backup, funnel in this order' (($calls -join '|') -eq 'tailscale Address|install https://pc.example.ts.net|backup D:\Board Backup|tailscale Funnel')
    Check 'folder given: finished, exit 0, no backup warning' ($exit -eq 0 -and $shown -match 'Setup finished' -and $shown -notmatch 'NO nightly backups')

    Run $ts
    Check 'empty, no task: finished with a warning and the installed command' ($exit -eq 0 -and $shown -match 'has NO nightly backups' -and $shown.Contains($backupCmd) -and -not $shown.Contains($src))

    Run $ts @() $ready
    Check 'empty, task exists: it stays, no warning, not registered again' ($exit -eq 0 -and $shown -match 'stays as it is' -and $shown -notmatch 'WARNING' -and -not ($calls -match '^backup'))

    Run $ts @() ([pscustomobject]@{ State = 'Disabled' })
    Check 'empty, task turned off: warning' ($exit -eq 0 -and $shown -match 'turned off')

    Run $tsBackup @('funnel')
    Check 'funnel fails: the backup still ran' ($calls -contains 'backup D:\Board Backup')
    Check 'funnel fails: exit 2, not finished, how to finish' ($exit -eq 2 -and $shown -match 'NOT COMPLETE' -and $shown -notmatch 'Setup finished' -and $shown.Contains($funnelCmd))

    Run $ts @('funnel')
    Check 'funnel fails, no folder: the backup warning is shown too' ($exit -eq 2 -and $shown -match 'has NO nightly backups')

    Run $tsBackup @('backup')
    Check 'backup fails: funnel still ran, exit 2, how to finish' ($exit -eq 2 -and $calls -contains 'tailscale Funnel' -and $shown.Contains($backupCmd))

    Run $tsBackup @('install')
    Check 'install fails: exit 1, nothing after it' ($exit -eq 1 -and $calls.Count -eq 2 -and $shown -match 'SETUP FAILED')

    Run @{ PublicUrl = 'https://board.example.com' } @() $ready
    Check 'own address: no Tailscale step' ($exit -eq 0 -and ($calls -join '|') -eq 'install https://board.example.com')
} finally {
    Remove-Item -Recurse -Force $src
    Remove-Item Function:\Read-Host, Function:\Write-Host, Function:\Get-ScheduledTask -ErrorAction SilentlyContinue
}
if ($bad) { Write-Output "FAILED: $bad"; exit 1 }
Write-Output 'PASS'
