# start-tls-front.ps1 - the native TLS front (REQUIREMENTS.md 11n).
#
# Runs Caddy natively on Windows, in the foreground (Task Scheduler is the supervisor -- see
# scripts\install-services.ps1), serving https on :8443 and proxying to the service on
# 127.0.0.1:8080. Native, not in Docker, because Docker/Rancher masquerade every client address
# and a login system that cannot tell visitors apart cannot ban anyone.
#
#   powershell -ExecutionPolicy Bypass -File scripts\start-tls-front.ps1
#
# The Caddyfile is native\Caddyfile, written by scripts\install.py. The binary is native\caddy.exe,
# downloaded once from caddyserver.com with the DNS-challenge modules (outbound, at install).
param([switch]$NoDownload)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root
$exe = Join-Path $root "native\caddy.exe"
$conf = Join-Path $root "native\Caddyfile"

if (-not (Test-Path $exe)) {
    if ($NoDownload) { throw "native\caddy.exe is missing" }
    $url = "https://caddyserver.com/api/download?os=windows&arch=amd64&p=github.com/caddy-dns/cloudflare&p=github.com/caddy-dns/porkbun&p=github.com/caddy-dns/acmedns"
    Write-Host "[step] outbound: downloading Caddy with the DNS modules from caddyserver.com"
    New-Item -ItemType Directory -Force -Path (Split-Path $exe) | Out-Null
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile "$exe.part"
    Move-Item -Force "$exe.part" $exe
}
if (-not (Test-Path $conf)) { throw "native\Caddyfile is missing -- run the installer (scripts\install.py)" }

# .env -> process environment: the Caddyfile reads {$OPENFIST_*} placeholders.
Get-Content (Join-Path $root ".env") | ForEach-Object {
    if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') {
        $v = $matches[2].Trim(); if ($v -match '^"(.*)"$') { $v = $matches[1] }
        [Environment]::SetEnvironmentVariable($matches[1], $v, "Process")
    }
}
# Same CA and certificate store as the container front used: tls\data\caddy\...
[Environment]::SetEnvironmentVariable("XDG_DATA_HOME", (Join-Path $root "tls\data"), "Process")
[Environment]::SetEnvironmentVariable("XDG_CONFIG_HOME", (Join-Path $root "tls\config"), "Process")

# A copy started from an ELEVATED shell (the host agent's, 2026-09-07) cannot be stopped by
# this Limited task and keeps serving a stale configuration while the task's copy dies on the
# bound port. Refuse to start elevated: the supervised, Limited task is the only right way.
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if ($isAdmin -and -not $env:OPENFIST_ALLOW_ELEVATED_FRONT) {
    throw "start-tls-front.ps1 must not run elevated; start the 'OpenFist TLS Front' scheduled task instead"
}

# Whatever holds :8443 (a leftover copy) gives way; the supervised task is the one that runs.
$port = [int]([Environment]::GetEnvironmentVariable("OPENFIST_TLS_PORT", "Process")); if (-not $port) { $port = 8443 }
Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
    $p = Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue
    if ($p -and $p.ProcessName -eq "caddy" -and $p.Id -ne $PID) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
}
& $exe validate --config $conf --adapter caddyfile | Out-Null
& $exe run --config $conf --adapter caddyfile
