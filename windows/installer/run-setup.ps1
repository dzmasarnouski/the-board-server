<#
Started by TheBoardSetup.exe in a visible window (the board password is typed here, never passed
on a command line). Runs the tested install.ps1, then optionally backup-task.ps1.
The window stays open until Enter, so an error can be read. Exit code 0 only on success.
#>
param(
    [Parameter(Mandatory = $true)][string]$Source,
    [Parameter(Mandatory = $true)][string]$ToolsDir,
    [Parameter(Mandatory = $true)][string]$PublicUrl,
    [string]$BackupTo = ''
)
$ErrorActionPreference = 'Stop'
$Host.UI.RawUI.WindowTitle = 'The Board Server setup'
$code = 0
try {
    & (Join-Path $Source 'windows\install.ps1') -PublicUrl $PublicUrl -ToolsDir $ToolsDir
    if ($BackupTo) {
        Write-Host "`n== Nightly backup to $BackupTo" -ForegroundColor Cyan
        & (Join-Path $Source 'windows\backup-task.ps1') -To $BackupTo
    }
    Write-Host "`nSetup finished." -ForegroundColor Green
} catch {
    $code = 1
    Write-Host "`nSETUP FAILED: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'Nothing in C:\TheBoard\data was deleted. Fix the cause and run the setup again.'
}
Read-Host "`nPress Enter to close this window" | Out-Null
exit $code
