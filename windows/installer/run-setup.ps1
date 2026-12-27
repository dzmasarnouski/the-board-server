<#
Started by TheBoardSetup.exe in a visible window (the board password is typed here, never passed
on a command line). Runs the tested install.ps1, then optionally backup-task.ps1.
The window stays open until Enter, so an error can be read. Exit code 0 only on success.
#>
param(
    [Parameter(Mandatory = $true)][string]$Source,
    [Parameter(Mandatory = $true)][string]$ToolsDir,
    [string]$PublicUrl = '',
    [switch]$Tailscale,
    [string]$BackupTo = ''
)
$ErrorActionPreference = 'Stop'
$Host.UI.RawUI.WindowTitle = 'The Board Server setup'
$code = 0
try {
    if ($Tailscale) {
        Write-Host "`n== Free address with Tailscale" -ForegroundColor Cyan
        $PublicUrl = "$(@(& (Join-Path $Source 'windows\tailscale.ps1') -Step Address)[-1])"
    }
    if (-not $PublicUrl) { throw 'no public address' }
    & (Join-Path $Source 'windows\install.ps1') -PublicUrl $PublicUrl -ToolsDir $ToolsDir
    if ($Tailscale) {
        Write-Host "`n== Tailscale Funnel" -ForegroundColor Cyan
        & (Join-Path $Source 'windows\tailscale.ps1') -Step Funnel
    }
    if ($BackupTo) {
        Write-Host "`n== Nightly backup to $BackupTo" -ForegroundColor Cyan
        & (Join-Path $Source 'windows\backup-task.ps1') -To $BackupTo
    }
    Write-Host "`nSetup finished. Board address for the AI apps: $PublicUrl/mcp" -ForegroundColor Green
} catch {
    $code = 1
    Write-Host "`nSETUP FAILED: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'Nothing in C:\TheBoard\data was deleted. Fix the cause and run the setup again.'
}
Read-Host "`nPress Enter to close this window" | Out-Null
exit $code
