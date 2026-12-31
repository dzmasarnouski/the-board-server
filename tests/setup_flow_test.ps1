<#
Flow test of windows\installer\run-setup.ps1 with stub scripts in a temporary folder: which steps
run, the messages and the exit code. It installs nothing and touches no real service or task.

    powershell -ExecutionPolicy Bypass -File tests\setup_flow_test.ps1
#>
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$src = Join-Path ([IO.Path]::GetTempPath()) ('theboard-flow-' + [guid]::NewGuid())
$win = Join-Path $src 'windows'
$desk = Join-Path $src 'desktop'
$note = Join-Path $desk 'The Board address.txt'
$data = Join-Path $src 'root/data'
New-Item -ItemType Directory -Force $win, $desk, $data | Out-Null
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
function global:Set-Clipboard { param($Value) $global:clip = $Value }
function global:Get-ScheduledTask { param($TaskName, $ErrorAction) $global:task }

$script:bad = 0
function Check($what, $cond) {
    if ($cond) { Write-Output "  ok  $what" } else { Write-Output "FAIL  $what"; $script:bad++ }
}
function Run($params, $failing = @(), $task = $null) {
    $global:calls = @(); $global:shown = ''; $global:clip = ''; $global:fail = $failing; $global:task = $task
    & (Join-Path $repo 'windows/installer/run-setup.ps1') -Source $src -ToolsDir 'x' -Desktop $desk @params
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

    Remove-Item $note
    Run $tsBackup @('install')
    Check 'install fails: exit 1, nothing after it' ($exit -eq 1 -and $calls.Count -eq 2 -and $shown -match 'SETUP FAILED')

    Check 'install fails: no address file, clipboard untouched' (-not $clip -and -not (Test-Path $note))

    # A new board and a folder that holds another board's backups (journal 2523): --keep would
    # prune them, so the new board gets a numbered folder next to it.
    $bk = Join-Path $src 'Board Backup'
    New-Item -ItemType Directory -Force (Join-Path $bk 'theboard-backup-20261230-003000Z') | Out-Null
    $newRoot = Join-Path $src 'newroot'
    Run @{ Tailscale = $true; BackupTo = $bk; Root = $newRoot }
    Check 'new board, folder with old backups: numbered folder, shown' ($exit -eq 0 -and $calls -contains "backup $bk-2" -and $shown.Contains("this board's backups go to $bk-2"))
    New-Item -ItemType Directory -Force (Join-Path "$bk-2" 'theboard-backup-20261231-003000Z') | Out-Null
    Run @{ Tailscale = $true; BackupTo = $bk; Root = $newRoot }
    Check 'new board, -2 taken too: next number' ($calls -contains "backup $bk-3")
    $emptyBk = Join-Path $src 'Empty Backup'
    New-Item -ItemType Directory -Force $emptyBk | Out-Null
    Run @{ Tailscale = $true; BackupTo = $emptyBk; Root = $newRoot }
    Check 'new board, empty folder: used as given' ($calls -contains "backup $emptyBk" -and $shown -notmatch 'another board')
    $oldRoot = Join-Path $src 'oldroot'
    New-Item -ItemType Directory -Force (Join-Path $oldRoot 'data') | Out-Null
    '{}' | Set-Content (Join-Path $oldRoot 'data/config.json')
    Run @{ Tailscale = $true; BackupTo = $bk; Root = $oldRoot }
    Check 'existing board: continues in its own folder' ($exit -eq 0 -and $calls -contains "backup $bk" -and $shown -notmatch 'another board')

    # Name with Cyrillic and quotes, written as code points: this file must stay ASCII for 5.1.
    $name = 'Test "' + [char]0x0414 + [char]0x043E + [char]0x043C + '"'
    [IO.File]::WriteAllText((Join-Path $data 'config.json'), (@{ board_name = $name } | ConvertTo-Json))
    Run @{ Tailscale = $true; Root = (Join-Path $src 'root') } @() $ready
    $text = if (Test-Path $note) { [IO.File]::ReadAllText($note) } else { '' }
    Check 'address: clipboard and file, with the board name' ($clip -eq 'https://pc.example.ts.net/mcp' -and ($text -split '\r?\n') -contains $clip -and ($text -split '\r?\n') -contains $name)

    Run @{ PublicUrl = 'https://board.example.com' } @() $ready
    Check 'a second run replaces the address in the file' ([IO.File]::ReadAllText($note).Contains('https://board.example.com/mcp') -and -not [IO.File]::ReadAllText($note).Contains('pc.example'))

    Run @{ PublicUrl = 'https://board.example.com' } @() $ready
    Check 'own address: no Tailscale step' ($exit -eq 0 -and ($calls -join '|') -eq 'install https://board.example.com')
} finally {
    Remove-Item -Recurse -Force $src
    Remove-Item Function:\Read-Host, Function:\Write-Host, Function:\Set-Clipboard, Function:\Get-ScheduledTask -ErrorAction SilentlyContinue
}
if ($bad) { Write-Output "FAILED: $bad"; exit 1 }
Write-Output 'PASS'
