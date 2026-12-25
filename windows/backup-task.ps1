<#
Register a daily backup task for The Board Server. Run in PowerShell as Administrator:

    powershell -ExecutionPolicy Bypass -File C:\TheBoard\app\windows\backup-task.ps1 -To D:\BoardBackup

Each night: `theboard backup --to <To> --keep <Keep>`, then `theboard verify-backup` on the new
backup. Output goes to <Root>\logs\backup.log. The task runs as SYSTEM.
For a network share, run it as an account that can write there, or use a local disk.

A backup holds the journal and the password hash: a folder this script creates is limited to
Administrators and SYSTEM; for an existing folder it warns when ordinary users can read it.
STATUS: verified on a clean Windows 11 machine 2026-12-25 at fda703f, folder permissions
included (backup, verify-backup, restore). Not yet seen: the run by its own nightly schedule.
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
if (-not (Test-Path $To)) {
    New-Item -ItemType Directory -Force $To | Out-Null
    if ($To -like '\\*') {
        Write-Warning "$To is a network share: set its permissions on the server so only you can read it."
    } else {
        icacls $To /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "icacls on $To failed" }
    }
} else {
    # Users, Authenticated Users, Everyone
    $open = @('S-1-5-32-545', 'S-1-5-11', 'S-1-1-0')
    $wide = (Get-Acl $To).Access | Where-Object {
        $_.AccessControlType -eq 'Allow' -and
        $(try { $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value } catch { '' }) -in $open
    }
    if ($wide) {
        Write-Warning "$To can be read by ordinary users ($(($wide.IdentityReference | Select-Object -Unique) -join ', ')). A backup holds the journal and the password hash; limit the folder to Administrators and SYSTEM."
    }
}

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
