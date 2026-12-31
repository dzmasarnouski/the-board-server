<#
The Board Server: install on Windows 10/11 as a service. Run in PowerShell as Administrator:

    powershell -ExecutionPolicy Bypass -File windows\install.ps1 -PublicUrl https://board.example.com

TheBoardSetup.exe runs this same script with -ToolsDir: nssm.exe comes from the installer and uv is
downloaded at a pinned version with a SHA256 check, so winget is not needed.

STATUS: verified on a clean Windows 11 machine 2026-12-25 at fda703f: fresh install, update
over an older version, start after a reboot. Added after that test: the clock check (run OK at
76792a9) and the slow-start handling (a slow disk gave a false START_PENDING failure).
The script stops at the first error. It never deletes an existing board: if
<Root>\data already holds a board, it is kept and only the app is updated.
#>
param(
    [Parameter(Mandatory = $true)][string]$PublicUrl,
    [string]$Root = 'C:\TheBoard',
    [int]$Port = 8780,
    [string]$ServiceName = 'TheBoard',
    # Folder with nssm.exe (win64). When given, winget is not used and uv is the pinned download.
    [string]$ToolsDir = '',
    # Name of a NEW board; asked for when not given. An existing board keeps its name.
    [string]$BoardName = ''
)
# uv pinned for -ToolsDir installs: official release zip and its published SHA256.
$UvVersion = '0.14.0'
$UvSha256 = '4599e5fcab7f4eb1c1524c2ead0a95f825971b5d32015cdc22477193b4b7e27f'
$ErrorActionPreference = 'Stop'

function Step($text) { Write-Host "`n== $text" -ForegroundColor Cyan }
# Wait until the service reaches a state; $true if it did within $Seconds.
function Wait-ServiceStatus($Name, $Status, $Seconds) {
    for ($i = 0; $i -lt $Seconds; $i++) {
        if ("$((Get-Service -Name $Name -ErrorAction SilentlyContinue).Status)" -eq $Status) { return $true }
        Start-Sleep -Seconds 1
    }
    return $false
}

# Every nssm call must succeed; stop at once with nssm's own message. Not named "Nssm": PowerShell
# names ignore case and a function hides a program, so Get-Command nssm would find the function.
function Invoke-Nssm {
    # Local 'Continue': in Windows PowerShell 5.1 a native command's stderr under 'Stop' throws
    # before the exit code can be read.
    $ErrorActionPreference = 'Continue'
    $out = & $script:nssm @args 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) { throw "nssm $($args -join ' ') failed (exit $LASTEXITCODE): $($out.Trim())" }
}

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this script in PowerShell as Administrator.'
}
if ($PublicUrl -notmatch '^https://[A-Za-z0-9.-]+$') { throw 'PublicUrl must look like https://board.example.com' }

$Source = Split-Path -Parent $PSScriptRoot
$App = Join-Path $Root 'app'
$Data = Join-Path $Root 'data'
$Logs = Join-Path $Root 'logs'
$Bin = Join-Path $Root 'bin'

Step 'Clock'
# Warning only: sign-in tokens and event times depend on the clock (a test PC was 8 h fast).
try {
    $resp = Invoke-WebRequest -UseBasicParsing -Method Head -Uri 'https://www.microsoft.com' -TimeoutSec 10
    $netTime = [DateTime]::Parse(@($resp.Headers['Date'])[0], [Globalization.CultureInfo]::InvariantCulture).ToUniversalTime()
    $offMin = ((Get-Date).ToUniversalTime() - $netTime).TotalMinutes
    if ([Math]::Abs($offMin) -gt 5) {
        Write-Warning ("This computer's clock is {0:N0} minutes off. Fix it (Settings > Time & language > Sync now), then run this script again." -f $offMin)
    } else { Write-Host 'Clock OK.' }
} catch { Write-Warning "Could not check the clock: $($_.Exception.Message)" }

if ($ToolsDir) {
    Step "Tools: NSSM from $ToolsDir, uv $UvVersion (pinned download)"
    $wingetNssm = Join-Path $ToolsDir 'nssm.exe'
    if (-not (Test-Path $wingetNssm)) { throw "nssm.exe not found in $ToolsDir" }
    $uv = $null
} else {
    Step 'Tools: uv and NSSM (winget, machine scope)'
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        winget install --id astral-sh.uv --scope machine --silent --accept-package-agreements --accept-source-agreements
    }
    if (-not (Get-Command nssm -CommandType Application -ErrorAction SilentlyContinue)) {
        winget install --id NSSM.NSSM --scope machine --silent --accept-package-agreements --accept-source-agreements
    }
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
    $uv = (Get-Command uv).Source
    $wingetNssm = @(Get-Command nssm -CommandType Application)[0].Source
}
$nssm = $wingetNssm

Step "Folders under $Root (outside C:\Users: the service account cannot read user profiles)"
foreach ($d in @($Root, $App, $Bin, $Data, $Logs, (Join-Path $Root 'python'))) { New-Item -ItemType Directory -Force $d | Out-Null }

if (-not $uv) {
    Step "uv $UvVersion into $Bin"
    $uv = Join-Path $Bin 'uv.exe'
    $have = if (Test-Path $uv) { "$(& $uv --version 2>$null)" } else { '' }
    if ($have -notmatch "^uv $([regex]::Escape($UvVersion))(\s|$)") {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        $ProgressPreference = 'SilentlyContinue'  # the progress bar makes downloads in PowerShell 5.1 very slow
        $tmp = Join-Path ([IO.Path]::GetTempPath()) ("theboard-uv-" + [guid]::NewGuid())
        New-Item -ItemType Directory -Force $tmp | Out-Null
        try {
            $zip = Join-Path $tmp 'uv.zip'
            Invoke-WebRequest -UseBasicParsing -OutFile $zip -Uri "https://github.com/astral-sh/uv/releases/download/$UvVersion/uv-x86_64-pc-windows-msvc.zip"
            $got = (Get-FileHash -Algorithm SHA256 $zip).Hash.ToLower()
            if ($got -ne $UvSha256) { throw "uv download has the wrong SHA256 ($got); not using it" }
            Expand-Archive -Path $zip -DestinationPath (Join-Path $tmp 'x') -Force
            $exe = Get-ChildItem -Recurse -Filter uv.exe (Join-Path $tmp 'x') | Select-Object -First 1
            if (-not $exe) { throw 'uv.exe not found in the download' }
            Copy-Item -Force $exe.FullName $uv
        } finally { Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue }
    }
    Write-Host "$(& $uv --version)"
}

Step 'Copy the app'
$existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($existing -and $existing.Status -ne 'Stopped') {
    # On a slow disk nssm may answer STOP_PENDING: that is fine, wait for Stopped.
    try { Invoke-Nssm stop $ServiceName } catch {
        if ("$((Get-Service -Name $ServiceName).Status)" -notin @('StopPending', 'Stopped')) { throw }
    }
    if (-not (Wait-ServiceStatus $ServiceName 'Stopped' 60)) { throw "$ServiceName did not stop within 60 s" }
}

Step "NSSM copy in $Bin"
# The winget package folder is readable only by Administrators and SYSTEM, so the service account
# cannot start nssm.exe from there ("START: Access is denied", test 2026-12-25). A copy under
# $Root gets the folder's ACL below, and a winget upgrade cannot break the service.
$localNssm = Join-Path $Bin 'nssm.exe'
# winget may expose nssm.exe as a symlink in its Links folder: copy the real file.
$nssmItem = Get-Item $wingetNssm
$nssmReal = if ($nssmItem.LinkType -and $nssmItem.Target) { @($nssmItem.Target)[0] } else { $nssmItem.FullName }
Copy-Item -Force $nssmReal $localNssm
if (-not (Test-Path $localNssm)) { throw "could not copy nssm.exe to $localNssm" }
$nssm = $localNssm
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
if (-not (Test-Path (Join-Path $Data 'config.json'))) {
    if (-not $BoardName) {
        $BoardName = Read-Host 'Name of this board, so the AI apps can tell it from others (Enter = The Board)'
    }
    # In the environment, not as an argument: PowerShell 5.1 breaks quotes in arguments.
    $env:THEBOARD_BOARD_NAME = "$BoardName".Trim()
}
& $theboard init --data $Data --public-url $PublicUrl --port $Port --no-password-hint
$initExit = $LASTEXITCODE
Remove-Item Env:\THEBOARD_BOARD_NAME -ErrorAction SilentlyContinue
if ($initExit -ne 0) { throw "theboard init failed ($initExit)" }
if (-not (Test-Path (Join-Path $Data 'oauth\owner-password.json'))) {
    Write-Host 'Choose the board password (at least 12 characters). Every app signs in with it once.'
    & $theboard set-password --data $Data
    if ($LASTEXITCODE -ne 0) { throw 'password not set' }
}

Step "Service $ServiceName (NT SERVICE\$ServiceName)"
if (-not $existing) {
    Invoke-Nssm install $ServiceName $theboard serve --data $Data
} else {
    # An older install may point the service at the winget nssm.exe: move it to the copy.
    sc.exe config $ServiceName binPath= "`"$localNssm`"" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "sc.exe config $ServiceName binPath failed ($LASTEXITCODE)" }
    Invoke-Nssm set $ServiceName Application $theboard
    Invoke-Nssm set $ServiceName AppParameters "serve --data `"$Data`""
}
Invoke-Nssm set $ServiceName AppDirectory $App
Invoke-Nssm set $ServiceName AppStdout (Join-Path $Logs 'service.log')
Invoke-Nssm set $ServiceName AppStderr (Join-Path $Logs 'service.log')
Invoke-Nssm set $ServiceName AppRotateFiles 1
Invoke-Nssm set $ServiceName AppRotateBytes 5000000
Invoke-Nssm set $ServiceName AppExit Default Restart
Invoke-Nssm set $ServiceName AppRestartDelay 20000
Invoke-Nssm set $ServiceName Start SERVICE_AUTO_START
Invoke-Nssm set $ServiceName ObjectName "NT SERVICE\$ServiceName"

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
$scmHint = 'see Event Viewer > Windows Logs > System, source Service Control Manager'
# On a slow disk nssm may answer "Unexpected status SERVICE_START_PENDING" (test 2026-12-25):
# the service is still starting, so let the HTTP check below decide.
try { Invoke-Nssm start $ServiceName } catch {
    $state = "$((Get-Service -Name $ServiceName).Status)"
    if ($state -notin @('StartPending', 'Running')) { throw "$($_.Exception.Message). If $Logs\service.log is missing, $scmHint" }
    Write-Host "The service is still starting ($state); waiting for it to answer..."
}
$okay = $false
for ($i = 0; $i -lt 90; $i++) {
    Start-Sleep -Seconds 1
    try {
        $r = Invoke-WebRequest -UseBasicParsing "http://127.0.0.1:$Port/.well-known/oauth-authorization-server" -TimeoutSec 5
        if ($r.StatusCode -eq 200) { $okay = $true; break }
    } catch { }
}
if (-not $okay) {
    $where = if (Test-Path (Join-Path $Logs 'service.log')) { "See $Logs\service.log" }
             else { "service.log was not written: $scmHint" }
    throw "The service did not answer on 127.0.0.1:$Port. $where"
}
Write-Host "`nThe Board Server is running on 127.0.0.1:$Port." -ForegroundColor Green
if ($PublicUrl -match '\.ts\.net$') {
    Write-Host "Next: Tailscale Funnel opens $PublicUrl to the internet (TheBoardSetup.exe does it now; by hand: windows\tailscale.ps1 -Step Funnel), then connect the agents (docs\CONNECT-AGENTS.md)."
} else {
    Write-Host "Next: the Cloudflare tunnel to http://127.0.0.1:$Port, then connect the agents (docs\CONNECT-AGENTS.md)."
}
Write-Host "Optional: secret filter -> $theboard config set secret_filter on --data $Data"
