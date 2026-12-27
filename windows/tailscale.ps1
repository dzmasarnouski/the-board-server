<#
Free public HTTPS address for The Board Server with Tailscale Funnel, no own domain needed.
Run in PowerShell as Administrator, either before install.ps1 to learn the address:

    powershell -ExecutionPolicy Bypass -File windows\tailscale.ps1 -Step Address

or after install.ps1 to open the address to the internet:

    powershell -ExecutionPolicy Bypass -File windows\tailscale.ps1 -Step Funnel

Address: installs Tailscale if missing (pinned MSI, SHA256 checked), signs this computer in
(a browser link: sign in with Google, Microsoft, GitHub or Apple), keeps it connected with no
user logged on (--unattended) and prints the address https://<computer>.<tailnet>.ts.net.
Funnel: `tailscale funnel --bg 127.0.0.1:<Port>`; on first use Tailscale asks in the browser to
allow Funnel for the tailnet. It survives reboots. Then the address is checked from here.
STATUS: written 2026-12-27, not yet run on Windows.
#>
param(
    [Parameter(Mandatory = $true)][ValidateSet('Address', 'Funnel')][string]$Step,
    [int]$Port = 8780
)
$ErrorActionPreference = 'Stop'
$TsVersion = '1.106.6'
$TsSha256 = '9b7bef47bc3b6eb717118fc591413321eb0737c59b801c5347ec71dd25cab38b'  # pkgs.tailscale.com .sha256
$ts = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'

function Get-TsStatus {
    $ErrorActionPreference = 'Continue'
    $raw = & $ts status --json 2>$null | Out-String
    try { return $raw | ConvertFrom-Json } catch { return $null }
}
function Get-TsUrl {
    $s = Get-TsStatus
    $name = if ($s -and $s.Self) { "$($s.Self.DNSName)".TrimEnd('.') } else { '' }
    if (-not $name) { throw 'Tailscale gave no DNS name for this computer: turn on MagicDNS (admin console > DNS), then run this again.' }
    return "https://$name"
}

if ($Step -eq 'Address') {
    if (-not (Test-Path $ts)) {
        Write-Host "Installing Tailscale $TsVersion ..."
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        $ProgressPreference = 'SilentlyContinue'
        $msi = Join-Path ([IO.Path]::GetTempPath()) "tailscale-setup-$TsVersion-amd64.msi"
        Invoke-WebRequest -UseBasicParsing -OutFile $msi -Uri "https://pkgs.tailscale.com/stable/tailscale-setup-$TsVersion-amd64.msi"
        $got = (Get-FileHash -Algorithm SHA256 $msi).Hash.ToLower()
        if ($got -ne $TsSha256) { Remove-Item -Force $msi; throw "Tailscale download has the wrong SHA256 ($got); not installing it" }
        $p = Start-Process msiexec.exe -Wait -PassThru -ArgumentList @('/i', "`"$msi`"", '/qn', 'TS_NOLAUNCH=1')
        Remove-Item -Force $msi -ErrorAction SilentlyContinue
        if ($p.ExitCode -ne 0) { throw "Tailscale setup failed (msiexec exit $($p.ExitCode))" }
        for ($i = 0; $i -lt 30 -and -not (Get-TsStatus); $i++) { Start-Sleep 1 }
    }
    $s = Get-TsStatus
    if ("$($s.BackendState)" -ne 'Running') {
        Write-Host "`nSign this computer in to Tailscale: open the link below in a browser, sign in, then come back." -ForegroundColor Yellow
        & $ts up --unattended | Out-Host   # Out-Host: the sign-in link must reach the screen, not the caller
        if ($LASTEXITCODE -ne 0) { throw "tailscale up failed ($LASTEXITCODE)" }
    } else {
        # Already signed in: keep it connected after the user logs off (a service must stay reachable).
        & $ts set --unattended=true 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { Write-Warning 'Could not set unattended mode; in the Tailscale menu turn on "Run unattended".' }
    }
    for ($i = 0; $i -lt 60 -and "$((Get-TsStatus).BackendState)" -ne 'Running'; $i++) { Start-Sleep 1 }
    if ("$((Get-TsStatus).BackendState)" -ne 'Running') { throw 'Tailscale is not connected.' }
    $url = Get-TsUrl
    Write-Host "Tailscale address: $url" -ForegroundColor Green
    return $url
}

# Funnel
if (-not (Test-Path $ts)) { throw 'Tailscale is not installed: run this script with -Step Address first.' }
$url = Get-TsUrl
Write-Host "`nOpening $url to the internet (Tailscale Funnel). If a browser link appears, open it and allow Funnel." -ForegroundColor Yellow
for ($try = 1; $true; $try++) {
    & $ts funnel --bg "127.0.0.1:$Port" | Out-Host
    if ($LASTEXITCODE -eq 0) { break }
    if ($try -ge 3) { throw "tailscale funnel failed ($LASTEXITCODE)" }
    Read-Host 'If Tailscale showed a link, open it and allow Funnel, then press Enter to try again' | Out-Null
}
# The first certificate and DNS can take a few minutes: a warning, not a failure.
$ok = $false
for ($i = 0; $i -lt 36 -and -not $ok; $i++) {
    try {
        $r = Invoke-WebRequest -UseBasicParsing "$url/.well-known/oauth-authorization-server" -TimeoutSec 10
        $ok = ($r.StatusCode -eq 200)
    } catch { Start-Sleep 5 }
}
if ($ok) { Write-Host "Reachable: $url" -ForegroundColor Green }
else { Write-Warning "$url does not answer yet. Certificates and DNS can take up to 10 minutes; open $url/.well-known/oauth-authorization-server in a browser later." }
