<#
.SYNOPSIS
    Installs OpenFist and everything it can do. One command, no manual steps.

.DESCRIPTION
    This wrapper has exactly one job: find or install a Python, then hand off to
    scripts\install.py, which does the real work and is shared with macOS and Linux.
    Keeping the logic in one place is deliberate -- two shells implementing the same
    install is two installs that drift apart.

    Safe to run repeatedly: the installer is idempotent and is also the repair tool.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\install.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\install.ps1 -SkipImage
#>
[CmdletBinding()]
param(
    [switch]$SkipDocker,
    [switch]$SkipHostAgent,
    [switch]$SkipImage,
    [switch]$NoStart,
    [switch]$NoRebuild,
    [switch]$VerifyOnly,
    [switch]$TrustedName,      # OPTIONAL: a publicly trusted https name via the OpenFist name service
    [switch]$NoTrustedName
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Definition

function Test-Python {
    param([string]$Exe)
    if (-not $Exe) { return $false }
    try {
        $v = & $Exe -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
    } catch { return $false }
    if ($LASTEXITCODE -ne 0 -or -not $v) { return $false }
    $parts = $v.Trim().Split('.')
    return ([int]$parts[0] -gt 3) -or ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 9)
}

function Find-Python {
    # PATH first.
    foreach ($name in @("python", "python3")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd -and (Test-Python $cmd.Source)) { return $cmd.Source }
    }
    # pyenv-win. On this machine the `py` launcher is installed but registers no interpreters
    # ("No Installed Pythons Found!"), so anything that trusts `py -3.x` alone finds nothing.
    $versions = Join-Path $env:USERPROFILE ".pyenv\pyenv-win\versions"
    if (Test-Path $versions) {
        Get-ChildItem $versions -Directory | Sort-Object Name -Descending | ForEach-Object {
            if ($_.Name -notmatch '[ab]|rc') {
                $exe = Join-Path $_.FullName "python.exe"
                if ((Test-Path $exe) -and (Test-Python $exe)) { return $exe }
            }
        } | Select-Object -First 1 | ForEach-Object { return $_ }
    }
    # The launcher, last, and only if it actually has something registered.
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) {
        foreach ($line in (& $py.Source -0p 2>$null)) {
            if ($line -match '([A-Za-z]:\\[^\r\n]*python\.exe)') {
                if (Test-Python $Matches[1]) { return $Matches[1] }
            }
        }
    }
    return $null
}

function Install-Python {
    Write-Host "[step] no suitable Python found; installing one..." -ForegroundColor Yellow
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        & $winget.Source install --id Python.Python.3.12 --exact --silent `
            --accept-package-agreements --accept-source-agreements | Out-Null
    } else {
        # No winget: fetch the official installer and run it unattended.
        $url = "https://www.python.org/ftp/python/3.12.7/python-3.12.7-amd64.exe"
        $dest = Join-Path $env:TEMP "python-3.12.7-amd64.exe"
        Write-Host "[step] downloading $url"
        Invoke-WebRequest -Uri $url -OutFile $dest -UseBasicParsing
        Start-Process -FilePath $dest -ArgumentList @(
            "/quiet", "InstallAllUsers=0", "PrependPath=1", "Include_pip=1", "Include_launcher=1"
        ) -Wait
    }
    # PrependPath only affects new shells; refresh this one so the handoff works immediately.
    $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" +
                [System.Environment]::GetEnvironmentVariable("Path", "User")
    return Find-Python
}

Write-Host ""
Write-Host "OpenFist installer (Windows)" -ForegroundColor Cyan
Write-Host ""

$python = Find-Python
if (-not $python) { $python = Install-Python }
if (-not $python) {
    Write-Host "[FAIL] Could not find or install Python 3.9+." -ForegroundColor Red
    Write-Host "       Install Python from https://www.python.org/downloads/ and re-run this script."
    exit 2
}
Write-Host "[ ok ] python                 $python"

$forward = @()
if ($SkipDocker)    { $forward += "--skip-docker" }
if ($SkipHostAgent) { $forward += "--skip-host-agent" }
if ($SkipImage)     { $forward += "--skip-image" }
if ($NoStart)       { $forward += "--no-start" }
if ($NoRebuild)     { $forward += "--no-rebuild" }
if ($VerifyOnly)    { $forward += "--verify-only" }
if ($TrustedName)   { $forward += "--trusted-name" }
if ($NoTrustedName) { $forward += "--no-trusted-name" }

& $python (Join-Path $Root "scripts\install.py") @forward
exit $LASTEXITCODE
