<#
Started by TheBoardSetup.exe in a visible window (the board password is typed here, never passed
on a command line). Runs the tested install.ps1, then optionally backup-task.ps1, then Funnel.
The backup comes before Funnel, and a failure of one does not skip the other.
The window stays open until Enter, so an error can be read.
Exit code: 0 success; 1 the server was not installed; 2 the server is installed, but the backup
task or Funnel is not (the window shows the commands that finish it).
#>
param(
    [Parameter(Mandatory = $true)][string]$Source,
    [Parameter(Mandatory = $true)][string]$ToolsDir,
    [string]$PublicUrl = '',
    [switch]$Tailscale,
    [string]$BackupTo = '',
    [string]$Root = 'C:\TheBoard'
)
$ErrorActionPreference = 'Stop'
$Host.UI.RawUI.WindowTitle = 'The Board Server setup'
# Commands for later must use the installed copy: $Source is a temporary folder.
$later = "powershell -ExecutionPolicy Bypass -File $Root\app\windows"
$code = 0
$missing = @()   # what failed after the server itself was installed
try {
    if ($Tailscale) {
        Write-Host "`n== Free address with Tailscale" -ForegroundColor Cyan
        $PublicUrl = "$(@(& (Join-Path $Source 'windows\tailscale.ps1') -Step Address)[-1])"
    }
    if (-not $PublicUrl) { throw 'no public address' }
    & (Join-Path $Source 'windows\install.ps1') -PublicUrl $PublicUrl -ToolsDir $ToolsDir -Root $Root
    if ($BackupTo) {
        Write-Host "`n== Nightly backup to $BackupTo" -ForegroundColor Cyan
        try { & (Join-Path $Source 'windows\backup-task.ps1') -To $BackupTo -Root $Root }
        catch {
            $missing += "The nightly backup was NOT set up: $($_.Exception.Message)`n  To finish: $later\backup-task.ps1 -To `"$BackupTo`""
        }
    }
    if ($Tailscale) {
        Write-Host "`n== Tailscale Funnel" -ForegroundColor Cyan
        try { & (Join-Path $Source 'windows\tailscale.ps1') -Step Funnel }
        catch {
            $missing += "The address is NOT open to the internet: $($_.Exception.Message)`n  To finish: $later\tailscale.ps1 -Step Funnel"
        }
    }
    if ($missing) {
        $code = 2
        Write-Host "`nSETUP IS NOT COMPLETE. The server is installed and running, but:" -ForegroundColor Red
        foreach ($m in $missing) { Write-Host "- $m" -ForegroundColor Red }
        Write-Host 'Run these commands in PowerShell as Administrator. They work after this window is closed.'
        Write-Host "Board address for the AI apps: $PublicUrl/mcp"
    } else {
        Write-Host "`nSetup finished. Board address for the AI apps: $PublicUrl/mcp" -ForegroundColor Green
    }
    if (-not $BackupTo) {
        $task = Get-ScheduledTask -TaskName 'TheBoard Backup' -ErrorAction SilentlyContinue
        if (-not $task) {
            Write-Host "`nWARNING: this board has NO nightly backups, because no backup folder was given." -ForegroundColor Yellow
            Write-Host 'To set them up later, run this in PowerShell as Administrator (use your own folder):' -ForegroundColor Yellow
            Write-Host "  $later\backup-task.ps1 -To D:\BoardBackup" -ForegroundColor Yellow
        } elseif ("$($task.State)" -eq 'Disabled') {
            Write-Host "`nWARNING: the backup task 'TheBoard Backup' stays, but it is turned off: there are NO nightly backups until you enable it in Task Scheduler." -ForegroundColor Yellow
        } else {
            Write-Host "`nNightly backups: the existing task 'TheBoard Backup' stays as it is."
        }
    }
} catch {
    $code = 1
    Write-Host "`nSETUP FAILED: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "Nothing in $Root\data was deleted. Fix the cause and run the setup again."
}
Read-Host "`nPress Enter to close this window" | Out-Null
exit $code
