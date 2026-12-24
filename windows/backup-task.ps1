<#
Register a daily backup task for The Board Server. Run in PowerShell as Administrator:

    powershell -ExecutionPolicy Bypass -File C:\TheBoard\app\windows\backup-task.ps1 -To D:\BoardBackup

Each night: `theboard backup --to <To> --keep <Keep>`, then `theboard verify-backup` on the new
backup. Output goes to <Root>\logs\backup.log. The task runs as SYSTEM.
For a network share, run it as an account that can write there, or use a local disk.

STATUS: not yet verified on a clean Windows machine (see docs\INSTALL-WINDOWS.md).
#>
param(
    [Parameter(Mandatory = $true)][string]$To,
    [string]$Root = 'C:\TheBoard',
    [int]$Keep = 30,
    [string]$At = '00:30'
)
$ErrorActionPreference = 'Stop'
$theboard = Join-Path $Root 'app\.venv\Scripts\theboard.exe'
$data = Join-Path $Root 'data'
$log = Join-Path $Root 'logs\backup.log'
if (-not (Test-Path $theboard)) { throw "theboard.exe not found at $theboard; run install.ps1 first" }
New-Item -ItemType Directory -Force $To | Out-Null

# Outside app\, which install.ps1 mirrors and would remove.
$runner = Join-Path $Root 'run-backup.ps1'
@"
`$ErrorActionPreference = 'Stop'
`$out = & '$theboard' backup --data '$data' --to '$To' --keep $Keep | Out-String
Add-Content '$log' "`$(Get-Date -Format s) backup: `$out"
`$path = (`$out | ConvertFrom-Json).backup
`$check = & '$theboard' verify-backup `$path 2>&1 | Out-String
Add-Content '$log' "`$(Get-Date -Format s) verify: `$check"
if (`$LASTEXITCODE -ne 0) { exit 1 }
"@ | Set-Content -Encoding UTF8 $runner

$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$runner`""
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName 'TheBoard Backup' -Action $action -Trigger $trigger -Settings $settings `
    -User 'SYSTEM' -RunLevel Highest -Force | Out-Null
Write-Host "Registered 'TheBoard Backup': daily at $At to $To (keep $Keep). Log: $log" -ForegroundColor Green
Write-Host "Run it once now: Start-ScheduledTask -TaskName 'TheBoard Backup'"
