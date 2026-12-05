# remote-access.ps1 - reach OpenFist from your phone, from anywhere, over real HTTPS.
#
#   powershell -ExecutionPolicy Bypass -File scripts\remote-access.ps1            # check what is missing
#   powershell -ExecutionPolicy Bypass -File scripts\remote-access.ps1 -Apply     # set up Tailscale Serve
#   powershell -ExecutionPolicy Bypass -File scripts\remote-access.ps1 -Off       # stop serving
#
# Why Tailscale rather than a port forward:
#   * it gives you a real certificate on a <machine>.<tailnet>.ts.net name, so the browser treats the
#     page as a SECURE CONTEXT - which is what clipboard, the microphone and Add to Home Screen need
#   * nothing is exposed to the public internet; only devices signed into your tailnet can connect
#   * no router config, no dynamic DNS, and it follows you off the house network
#
# What it does NOT do: make OpenFist safe to leave open. Reaching this UI is equivalent to sitting at
# the keyboard - it launches apps, types, and reads files. Turn on the login first. The script checks.
param(
    [switch]$Apply,
    [switch]$Off,
    [int]$Port = 8080
)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Ok($m)   { Write-Host "  OK    $m" -ForegroundColor Green }
function Warn($m) { Write-Host "  WARN  $m" -ForegroundColor Yellow }
function Bad($m)  { Write-Host "  BLOCK $m" -ForegroundColor Red }

Write-Host ""
Write-Host "==== OpenFist remote access ====" -ForegroundColor Cyan

# --- 1. is the app up locally -----------------------------------------------------------------
$appUp = $false
try {
    Invoke-WebRequest -UseBasicParsing -TimeoutSec 6 "http://127.0.0.1:$Port/health" | Out-Null
    $appUp = $true; Ok "OpenFist answers on 127.0.0.1:$Port"
} catch { Bad "OpenFist is not answering on 127.0.0.1:$Port - start the stack first" }

# --- 2. login: the one that actually matters --------------------------------------------------
$authOn = $false
if (Test-Path ".env") {
    $authLine = Select-String -Path ".env" -Pattern "^\s*OPENFIST_AUTH_ENABLED\s*=\s*(.+)$" | Select-Object -Last 1
    if ($authLine -and $authLine.Matches[0].Groups[1].Value.Trim() -match "^(1|true|yes|on)$") { $authOn = $true }
}
if ($authOn) {
    Ok "OPENFIST_AUTH_ENABLED is on"
} else {
    Bad "OPENFIST_AUTH_ENABLED is off. Anyone who reaches this page can drive your desktop."
    Write-Host "        Add OPENFIST_AUTH_ENABLED=true to .env, restart openfist, then register an account." -ForegroundColor Yellow
}

# --- 3. internal services must stay internal ---------------------------------------------------
$exposed = @()
foreach ($pair in @(@("OPENFIST_RUNNER_BIND", "the tool runner (/run and /tool have no auth)"),
                    @("OLLAMA_BIND", "Ollama"))) {
    $line = Select-String -Path ".env" -Pattern ("^\s*" + $pair[0] + "\s*=\s*(.+)$") -ErrorAction SilentlyContinue | Select-Object -Last 1
    $value = if ($line) { $line.Matches[0].Groups[1].Value.Trim() } else { "127.0.0.1" }
    if ($value -ne "127.0.0.1" -and $value -ne "localhost") { $exposed += ($pair[1] + " is bound to " + $value) }
}
if ($exposed.Count -eq 0) { Ok "the tool runner and Ollama stay on loopback" }
else { foreach ($e in $exposed) { Bad $e } }

# --- 4. tailscale -------------------------------------------------------------------------------
$ts = Get-Command tailscale -ErrorAction SilentlyContinue
if (-not $ts) {
    Warn "tailscale is not installed. Get it from https://tailscale.com/download/windows, sign in,"
    Write-Host "        install the app on your phone with the same account, then re-run this script." -ForegroundColor Yellow
    Write-Host ""
    Write-Host "Alternatives if you would rather not use Tailscale:" -ForegroundColor Cyan
    Write-Host "  * mkcert - a locally trusted CA, real https on the LAN, but the CA must be installed on every device"
    Write-Host "  * a reverse proxy (Caddy) with a cert for a name you own, if you already run one"
    Write-Host "  * neither gets you access from outside the house without opening a port, which this does not recommend"
    exit 1
}
Ok "tailscale is installed"

$dnsName = ""
try {
    $status = & tailscale status --json 2>$null | ConvertFrom-Json
    $dnsName = ($status.Self.DNSName).TrimEnd(".")
    if ($dnsName) { Ok "this machine is on your tailnet as $dnsName" }
} catch { Warn "tailscale is installed but not signed in - run 'tailscale up' first" }

if ($Off) {
    Write-Host ""
    & tailscale serve --https=443 off
    Write-Host "stopped serving OpenFist over Tailscale." -ForegroundColor Green
    exit 0
}

if (-not $Apply) {
    Write-Host ""
    Write-Host "Dry run. Re-run with -Apply to serve OpenFist at:" -ForegroundColor Cyan
    if ($dnsName) { Write-Host "    https://$dnsName" -ForegroundColor Green }
    Write-Host "Nothing was changed." -ForegroundColor Cyan
    exit 0
}

if (-not $authOn) {
    Write-Host ""
    Bad "Refusing to publish an unauthenticated desktop-control UI to your tailnet."
    Write-Host "      Turn the login on first (see above), then re-run with -Apply." -ForegroundColor Yellow
    exit 2
}

Write-Host ""
Write-Host "==== serving ====" -ForegroundColor Cyan
# Terminates TLS on the tailnet and forwards to the local app. Every request the UI makes is
# same-origin and relative, so nothing inside the page needs to know it is behind a proxy.
& tailscale serve --bg --https=443 "http://127.0.0.1:$Port"
Start-Sleep -Seconds 2
& tailscale serve status

Write-Host ""
if ($dnsName) {
    Write-Host "Open this on your phone (signed into the same tailnet):" -ForegroundColor Green
    Write-Host "    https://$dnsName" -ForegroundColor Green
    Write-Host "Then use the browser's Share -> Add to Home Screen to install it as an app." -ForegroundColor Green
}
Write-Host ""
Write-Host "Check readiness any time:  curl http://127.0.0.1:$Port/api/diagnostics/reachability" -ForegroundColor Cyan
