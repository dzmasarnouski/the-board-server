<#
Started by TheBoardSetup.exe in a visible window (the board password is typed here, never passed
on a command line). Runs the tested install.ps1, then optionally backup-task.ps1, then Funnel.
The backup comes before Funnel, and a failure of one does not skip the other.
At the end the address for the AI apps goes to the clipboard and into a file on the desktop, so
nobody has to type it. The window stays open until Enter, so an error can be read.
Exit code: 0 success; 1 the server was not installed; 2 the server is installed, but the backup
task or Funnel is not (the window shows the commands that finish it).
#>
param(
    [Parameter(Mandatory = $true)][string]$Source,
    [Parameter(Mandatory = $true)][string]$ToolsDir,
    [string]$PublicUrl = '',
    [switch]$Tailscale,
    [string]$BackupTo = '',
    [string]$Root = 'C:\TheBoard',
    # The desktop all users see: setup may run under another administrator account.
    [string]$Desktop = [Environment]::GetFolderPath('CommonDesktopDirectory')
)
$ErrorActionPreference = 'Stop'
$Host.UI.RawUI.WindowTitle = 'The Board Server setup'
# Commands for later must use the installed copy: $Source is a temporary folder.
$later = "powershell -ExecutionPolicy Bypass -File $Root\app\windows"
$code = 0
$missing = @()   # what failed after the server itself was installed

# Convenience only: a failure here is a warning, never a failed setup.
function Save-Address($Address) {
    $name = 'The Board'
    try { $name = (Get-Content -Raw -Encoding UTF8 (Join-Path $Root 'data\config.json') | ConvertFrom-Json).board_name } catch { }
    try {
        # The uninstaller removes this file by the same name.
        $file = Join-Path $Desktop 'The Board address.txt'
        @"
The Board Server: how to connect an AI app

Address (copy it, do not type it):
$Address

Name for the connector, if the app asks for one (any name works):
$name

Where to add it (menus change; look for "custom connector" or "custom MCP server"):
- ChatGPT, in a browser on a computer: Plugins
- Claude: Settings, Plugins
- Grok: Connectors
If the app asks for the authentication type, choose OAuth.

On the sign-in page confirm the agent name and type the board password.
The password is not in this file. Do not write it here: setup replaces this file on every run.
"@ | Set-Content -Encoding UTF8 $file
        Write-Host "The address is also in the file 'The Board address.txt' on the desktop."
    } catch { Write-Warning "Could not write the address file: $($_.Exception.Message)" }
    try {
        Set-Clipboard -Value $Address
        Write-Host 'The address is copied: press Ctrl+V in the AI app.' -ForegroundColor Green
    } catch { Write-Warning 'Could not copy the address; copy it from this window.' }
}

# A NEW board must not share a backup folder with another board: `theboard backup --keep` prunes
# every theboard-backup-* folder in it, whichever board made them (journal 2523). So a folder that
# already holds backups gets a numbered sibling: D:\BoardBackup -> D:\BoardBackup-2, -3 ...
# .NET calls, because Test-Path throws for a drive that does not exist.
function Test-HasBackups($Folder) {
    try { return [IO.Directory]::Exists($Folder) -and [IO.Directory]::GetDirectories($Folder, 'theboard-backup-*').Count -gt 0 }
    catch { return $false }
}
function Get-FreeBackupFolder($To) {
    $try = $To; $n = 1
    while (Test-HasBackups $try) { $n++; $try = "$To-$n" }
    return $try
}
try {
    if ($Tailscale) {
        Write-Host "`n== Free address with Tailscale" -ForegroundColor Cyan
        $PublicUrl = "$(@(& (Join-Path $Source 'windows\tailscale.ps1') -Step Address)[-1])"
    }
    if (-not $PublicUrl) { throw 'no public address' }
    # Before install.ps1, which creates config.json for a new board.
    $newBoard = -not [IO.File]::Exists([IO.Path]::Combine($Root, 'data', 'config.json'))   # not Join-Path: it throws for a missing drive
    & (Join-Path $Source 'windows\install.ps1') -PublicUrl $PublicUrl -ToolsDir $ToolsDir -Root $Root
    if ($BackupTo -and $newBoard) {
        $free = Get-FreeBackupFolder $BackupTo
        if ($free -ne $BackupTo) {
            Write-Host "`n$BackupTo already holds backups of another board. They stay as they are; this board's backups go to $free." -ForegroundColor Yellow
            $BackupTo = $free
        }
    }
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
    Save-Address "$PublicUrl/mcp"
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
