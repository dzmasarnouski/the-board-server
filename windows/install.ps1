<#
The Board Server: install on Windows 10/11 as a service. Run in PowerShell as Administrator:

    powershell -ExecutionPolicy Bypass -File windows\install.ps1 -PublicUrl https://board.example.com

STATUS: not yet verified on a clean Windows machine (see docs\INSTALL-WINDOWS.md).
The script stops at the first error. It never deletes an existing board: if
<Root>\data already holds a board, it is kept and only the app is updated.
#>
param(
    [Parameter(Mandatory = $true)][string]$PublicUrl,
    [string]$Root = 'C:\TheBoard',
    [int]$Port = 8780,
    [string]$ServiceName = 'TheBoard'
)
$ErrorActionPreference = 'Stop'

function Step($text) { Write-Host "`n== $text" -ForegroundColor Cyan }

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this script in PowerShell as Administrator.'
}
if ($PublicUrl -notmatch '^https://[A-Za-z0-9.-]+$') { throw 'PublicUrl must look like https://board.example.com' }

$Source = Split-Path -Parent $PSScriptRoot
$App = Join-Path $Root 'app'
$Data = Join-Path $Root 'data'
$Logs = Join-Path $Root 'logs'

Step 'Tools: uv and NSSM (winget, machine scope)'
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    winget install --id astral-sh.uv --scope machine --silent --accept-package-agreements --accept-source-agreements
}
if (-not (Get-Command nssm -ErrorAction SilentlyContinue)) {
    winget install --id NSSM.NSSM --scope machine --silent --accept-package-agreements --accept-source-agreements
}
$env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
$uv = (Get-Command uv).Source
$nssm = (Get-Command nssm).Source

Step "Folders under $Root (outside C:\Users: the service account cannot read user profiles)"
foreach ($d in @($Root, $App, $Data, $Logs, (Join-Path $Root 'python'))) { New-Item -ItemType Directory -Force $d | Out-Null }

Step 'Copy the app'
$existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($existing -and $existing.Status -eq 'Running') { & $nssm stop $ServiceName | Out-Null }
robocopy $Source $App /MIR /XD .git .venv data __pycache__ /XF *.pyc /NFL /NDL /NJH /NJS | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy failed ($LASTEXITCODE)" }

Step 'Python and locked dependencies (uv sync --frozen)'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Root 'python'
$env:UV_PYTHON_PREFERENCE = 'only-managed'
$env:UV_LINK_MODE = 'copy'
Push-Location $App
& $uv sync --frozen --no-dev --python 3.12
if ($LASTEXITCODE -ne 0) { throw 'uv sync failed' }
Pop-Location
$theboard = Join-Path $App '.venv\Scripts\theboard.exe'

Step 'Board'
& $theboard init --data $Data --public-url $PublicUrl --port $Port
if (-not (Test-Path (Join-Path $Data 'oauth\owner-password.json'))) {
    Write-Host 'Choose the board password (at least 12 characters). Every app signs in with it once.'
    & $theboard set-password --data $Data
    if ($LASTEXITCODE -ne 0) { throw 'password not set' }
}

Step "Service $ServiceName (NT SERVICE\$ServiceName)"
if (-not $existing) {
    & $nssm install $ServiceName $theboard serve --data $Data | Out-Null
}
& $nssm set $ServiceName AppDirectory $App | Out-Null
& $nssm set $ServiceName AppStdout (Join-Path $Logs 'service.log') | Out-Null
& $nssm set $ServiceName AppStderr (Join-Path $Logs 'service.log') | Out-Null
& $nssm set $ServiceName AppRotateFiles 1 | Out-Null
& $nssm set $ServiceName AppRotateBytes 5000000 | Out-Null
& $nssm set $ServiceName AppExit Default Restart | Out-Null
& $nssm set $ServiceName AppRestartDelay 20000 | Out-Null
& $nssm set $ServiceName Start SERVICE_AUTO_START | Out-Null
& $nssm set $ServiceName ObjectName "NT SERVICE\$ServiceName" | Out-Null

Step 'Permissions: Administrators, SYSTEM and the service account only'
icacls $Root /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-18:(OI)(CI)F' "NT SERVICE\${ServiceName}:(OI)(CI)RX" | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'icacls on the root failed' }
# Lesson from production: without this reset the children keep empty ACLs and the service
# fails with "CreateProcess() failed: Access is denied".
icacls "$Root\*" /reset /T /C /Q | Out-Null
# The service may change only its data and its logs; the app stays read-only for it.
foreach ($d in @($Data, $Logs)) {
    icacls $d /grant "NT SERVICE\${ServiceName}:(OI)(CI)M" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls on $d failed" }
}

Step 'Start and check'
& $nssm start $ServiceName | Out-Null
$okay = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    try {
        $r = Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:$Port/.well-known/oauth-authorization-server"
        if ($r.StatusCode -eq 200) { $okay = $true; break }
    } catch { }
}
if (-not $okay) { throw "The service did not answer on 127.0.0.1:$Port. See $Logs\service.log" }
Write-Host "`nThe Board Server is running on 127.0.0.1:$Port." -ForegroundColor Green
Write-Host "Next: the Cloudflare tunnel to http://127.0.0.1:$Port, then connect the agents (docs\CONNECT-AGENTS.md)."
Write-Host "Optional: secret filter -> $theboard config set secret_filter on --data $Data"
