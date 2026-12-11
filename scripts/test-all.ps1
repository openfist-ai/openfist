# test-all.ps1 - run the whole automated test suite on the PC without touching the running stack.
#
#   powershell -ExecutionPolicy Bypass -File scripts\test-all.ps1              # unit + integration (offline, ~5 s)
#   powershell -ExecutionPolicy Bypass -File scripts\test-all.ps1 -Live        # ...plus a live smoke against the running stack
#   powershell -ExecutionPolicy Bypass -File scripts\test-all.ps1 -Only tests\integration
#
# The offline suite needs no Docker, no Ollama and no host agent: tests\integration fakes all of them
# (see tests\integration\fakes.py) and drives run_agent end to end against a simulated desktop.
# Python 3.10+ is required (the service uses 3.10 typing); the script looks for one via the py launcher
# and builds an isolated .venv-test the first time (about a minute), so the stack's own venv is never touched.
param(
    [switch]$Live,
    [string]$Only = "tests",
    [switch]$Recreate
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Find-Python {
    foreach ($v in @("3.12", "3.11", "3.10")) {
        try {
            $out = & py "-$v" -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) { return $out.Trim() }
        } catch {}
    }
    foreach ($cmd in @("python", "python3")) {
        try {
            $ok = & $cmd -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) { return $cmd }
        } catch {}
    }
    return $null
}

$venv = Join-Path $root ".venv-test"
$py = Join-Path $venv "Scripts\python.exe"
if ($Recreate -and (Test-Path $venv)) { Remove-Item -Recurse -Force $venv }
if (-not (Test-Path $py)) {
    $base = Find-Python
    if (-not $base) {
        Write-Host "No Python 3.10+ found. Install one from python.org (3.11 or 3.12) and re-run." -ForegroundColor Red
        exit 2
    }
    Write-Host "creating $venv with $base ..."
    & $base -m venv $venv
    & $py -m pip install --quiet --upgrade pip
    # 10bc PU3 part 2b: the lock of this Python's minor constrains the install (the versions the suite proved), when one exists
    $lockArgs = @(); $pyMinor = ""
    try { $pyMinor = ("" + (& $py -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null)).Trim() } catch { $pyMinor = "" }
    if ($pyMinor -and (Test-Path (Join-Path $root "locks\host-py$pyMinor.txt"))) { $lockArgs = @("-c", (Join-Path $root "locks\host-py$pyMinor.txt")) }
    & $py -m pip install --quiet -r openfist-service\requirements.txt pytest @lockArgs
}

Write-Host ""
Write-Host "==== offline tests: $Only ====" -ForegroundColor Cyan
& $py -B -m pytest $Only -q --tb=short -p no:cacheprovider
$unit = $LASTEXITCODE

$live = 0
if ($Live) {
    Write-Host ""
    Write-Host "==== live smoke against the running stack ====" -ForegroundColor Cyan
    $checks = @(
        @{ name = "openfist /health";      url = "http://127.0.0.1:8080/health" },
        @{ name = "runner /capabilities";  url = "http://127.0.0.1:8080/api/capabilities" },
        @{ name = "host agent /health";    url = "http://127.0.0.1:8091/health" },
        @{ name = "ollama /api/tags";      url = "http://127.0.0.1:11434/api/tags" }
    )
    foreach ($c in $checks) {
        try {
            $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 $c.url
            Write-Host ("  OK   {0} ({1})" -f $c.name, $r.StatusCode)
        } catch {
            Write-Host ("  FAIL {0}: {1}" -f $c.name, $_.Exception.Message) -ForegroundColor Red
            $live = 1
        }
    }
    if ($live -eq 0) {
        Write-Host "  running one real agent goal (open Notepad, type a line, close it) ..."
        $body = '{"goal":"open notepad and type exactly: test-all smoke","max_steps":8,"unattended":"bench"}'
        try {
            $t0 = Get-Date
            $r = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8080/api/agent -Body $body -ContentType "application/json" -TimeoutSec 600
            $dt = ((Get-Date) - $t0).TotalSeconds
            $accepted = $false
            try { $accepted = [bool]$r.verifier.accepted } catch {}
            Write-Host ("  status={0} verifier_accepted={1} elapsed={2:N1}s" -f $r.status, $accepted, $dt)
            if (-not $accepted) { $live = 1 }
        } catch {
            Write-Host "  agent call failed: $_" -ForegroundColor Red
            $live = 1
        }
    }
}

Write-Host ""
if ($unit -eq 0 -and $live -eq 0) { Write-Host "ALL GREEN" -ForegroundColor Green } else { Write-Host "FAILURES (offline=$unit live=$live)" -ForegroundColor Red }
exit ([int]($unit -ne 0) + [int]($live -ne 0))
