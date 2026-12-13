# test-all.ps1 - run the whole automated test suite on the PC without touching the running stack.
#
#   powershell -ExecutionPolicy Bypass -File scripts\test-all.ps1              # unit + integration (offline, ~5 s)
#   powershell -ExecutionPolicy Bypass -File scripts\test-all.ps1 -Live        # ...plus a live smoke against the running stack
#   powershell -ExecutionPolicy Bypass -File scripts\test-all.ps1 -Only tests\integration
#
# The offline suite needs no Docker, no Ollama and no host agent: tests\integration fakes all of them
# (see tests\integration\fakes.py) and drives run_agent end to end against a simulated desktop.
# 10bc PU5 part 4: the suite runs through the door (scripts\pyruntime.py run), on the Python the pre-push hook and the
# night run it on: OpenFist's own, whose environment has what the suite imports (the host lock). The tests are held to
# that Python (tests\test_py39_compat.py's FLOORS), so no other Python runs them; nothing is installed and the stack's own
# venvs are never touched. (-Recreate is still accepted and does nothing: there is no .venv-test to make any more.)
param(
    [switch]$Live,
    [string]$Only = "tests",
    [switch]$Recreate
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

Write-Host ""
Write-Host "==== offline tests: $Only ====" -ForegroundColor Cyan
$ErrorActionPreference = "Continue"   # the door says on stderr which Python it runs on; that is not a failure
& python -B "scripts\pyruntime.py" run -B -m pytest $Only -q --tb=short -p no:cacheprovider
$unit = $LASTEXITCODE
$ErrorActionPreference = "Stop"

$liveFail = 0   # not $live: PowerShell names are case-blind, and that one is the [switch] -Live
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
            $liveFail = 1
        }
    }
    if ($liveFail -eq 0) {
        Write-Host "  running one real agent goal (open Notepad, type a line, close it) ..."
        $body = '{"goal":"open notepad and type exactly: test-all smoke","max_steps":8,"unattended":"bench"}'
        try {
            $t0 = Get-Date
            $r = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8080/api/agent -Body $body -ContentType "application/json" -TimeoutSec 600
            $dt = ((Get-Date) - $t0).TotalSeconds
            $accepted = $false
            try { $accepted = [bool]$r.verifier.accepted } catch {}
            Write-Host ("  status={0} verifier_accepted={1} elapsed={2:N1}s" -f $r.status, $accepted, $dt)
            if (-not $accepted) { $liveFail = 1 }
        } catch {
            Write-Host "  agent call failed: $_" -ForegroundColor Red
            $liveFail = 1
        }
    }
}

Write-Host ""
if ($unit -eq 0 -and $liveFail -eq 0) { Write-Host "ALL GREEN" -ForegroundColor Green } else { Write-Host "FAILURES (offline=$unit live=$liveFail)" -ForegroundColor Red }
exit ([int]($unit -ne 0) + [int]($liveFail -ne 0))
