<#
Run by the uninstaller of TheBoardSetup.exe (as Administrator). Removes the service, the backup
task and the program files. The board itself (<Root>\data: journal, files, password hash) is
deleted only with -DeleteData. Backup folders chosen at setup are never touched.
#>
param(
    [string]$Root = 'C:\TheBoard',
    [string]$ServiceName = 'TheBoard',
    [switch]$DeleteData
)
$ErrorActionPreference = 'Continue'
# Never act on an empty path or a drive root.
if (-not $Root -or $Root.TrimEnd('\') -match '^[A-Za-z]:$') { throw "refusing to uninstall from '$Root'" }
$nssm = Join-Path $Root 'bin\nssm.exe'
if (Get-Service -Name $ServiceName -ErrorAction SilentlyContinue) {
    if (Test-Path $nssm) {
        & $nssm stop $ServiceName 2>&1 | Out-Null
        & $nssm remove $ServiceName confirm 2>&1 | Out-Null
    } else {
        Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
        sc.exe delete $ServiceName | Out-Null
    }
    for ($i = 0; $i -lt 30 -and (Get-Service -Name $ServiceName -ErrorAction SilentlyContinue); $i++) { Start-Sleep 1 }
}
# Close the Tailscale Funnel to this server, if the setup opened one (Tailscale itself stays).
$ts = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'
if (Test-Path $ts) {
    $f = & $ts funnel status 2>&1 | Out-String
    if ($f -match '127\.0\.0\.1:8780') { & $ts funnel --https=443 off 2>&1 | Out-Null }
}
if (Get-ScheduledTask -TaskName 'TheBoard Backup' -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName 'TheBoard Backup' -Confirm:$false
}
foreach ($n in @('app', 'bin', 'python', 'logs', 'run-backup.ps1')) {
    $p = Join-Path $Root $n
    if (Test-Path $p) { Remove-Item -Recurse -Force $p }
}
# Written by run-setup.ps1.
$note = Join-Path ([Environment]::GetFolderPath('CommonDesktopDirectory')) 'The Board address.txt'
if (Test-Path $note) { Remove-Item -Force $note }
if ($DeleteData) {
    $d = Join-Path $Root 'data'
    if (Test-Path $d) { Remove-Item -Recurse -Force $d }
}
