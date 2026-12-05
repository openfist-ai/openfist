# nightly.ps1 - the self-improvement loop. Runs unattended; you read the report in the morning.
#
#   powershell -ExecutionPolicy Bypass -File scripts\nightly.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\nightly.ps1 -Generate 30 -Repeats 2
#   powershell -ExecutionPolicy Bypass -File scripts\nightly.ps1 -SkipGenerated      # regression suite only
#
# What one night does:
#   1. the fixed suite (scripts\bench\tasks.json) - the numbers you compare across sessions
#   2. the frozen regression suite - generated tasks that previously found a real defect, kept until they pass
#   3. a fresh batch of generated tasks, seeded from the date, looking for defects nobody has hit yet
#   4. triage: every failure classified from recorded evidence, worst-first
#   5. freeze: today's generated failures join the regression suite
#   6. self-improvement: propose bounded knob changes, re-run, keep only if nothing that used to
#      pass now fails (-SkipSelfImprove to stop at the report)
#   7. one markdown report in evaluation\nightly-<ts>.md
#
# The agent under test never writes its own assertions - see scripts\bench\task_gen.py for why.
param(
    [int]$Repeats = 2,
    [int]$Generate = 24,
    [switch]$SkipGenerated,
    [switch]$SkipFixed,
    [switch]$SkipSelfImprove,
    [double]$AgentTimeout = 420
)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$ts = Get-Date -Format "yyyyMMdd-HHmmss"
$stamp = Get-Date -Format "MMdd"
$evaluation = Join-Path $root "evaluation"
$benchDir = Join-Path $root "scripts\bench"
$resultsDir = Join-Path $benchDir "results"
New-Item -ItemType Directory -Force -Path $evaluation, $resultsDir | Out-Null
$report = Join-Path $evaluation "nightly-$ts.md"
$log = Join-Path $evaluation "nightly-$ts.log"
Start-Transcript -Path $log -Force | Out-Null

function Step($msg) { Write-Host ""; Write-Host "==== $msg ====" -ForegroundColor Cyan }
function Py { param([string[]]$Arguments) & python @Arguments; return $LASTEXITCODE }

$sections = @("# OpenFist nightly - $ts", "")

# --- health gate: a bench against a half-up stack produces noise, not evidence -----------------
Step "0/6 Health"
$healthy = $true
foreach ($u in @("http://127.0.0.1:8080/health", "http://127.0.0.1:8091/health")) {
    try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 8 $u | Out-Null; Write-Host "  OK   $u" }
    catch { Write-Host "  DOWN $u" -ForegroundColor Red; $healthy = $false }
}
if (-not $healthy) {
    $sections += "**Aborted: the stack was not healthy.** Nothing was measured."
    $sections -join "`n" | Set-Content -Path $report -Encoding UTF8
    Write-Host "stack not healthy - stopping" -ForegroundColor Red
    Stop-Transcript | Out-Null
    exit 1
}

$fixedResults = $null
$genResults = $null
$regResults = $null

# --- 1. the fixed suite: the number you compare session to session ----------------------------
if (-not $SkipFixed) {
    Step "1/6 Fixed suite"
    $label = "nightly-fixed-$stamp"
    Py @("scripts\bench\run_bench.py", "--repeats", "$Repeats", "--label", $label, "--agent-timeout", "$AgentTimeout") | Out-Null
    $fixedResults = Get-ChildItem $resultsDir -Filter "*$label*.json" | Sort-Object LastWriteTime | Select-Object -Last 1
}

# --- 2. the regression suite: tasks that already caught a defect once --------------------------
$regressionTasks = Join-Path $benchDir "tasks.regression.json"
if (Test-Path $regressionTasks) {
    Step "2/6 Regression suite (previously-failing generated tasks)"
    $label = "nightly-regression-$stamp"
    Py @("scripts\bench\run_bench.py", "--tasks", $regressionTasks, "--repeats", "1", "--label", $label, "--agent-timeout", "$AgentTimeout") | Out-Null
    $regResults = Get-ChildItem $resultsDir -Filter "*$label*.json" | Sort-Object LastWriteTime | Select-Object -Last 1
} else {
    Write-Host "no regression suite yet (it fills itself as generated tasks find defects)"
}

# --- 3. fresh generated tasks: looking for defects nobody has hit yet --------------------------
if (-not $SkipGenerated) {
    Step "3/6 Generated tasks"
    $seed = [int](Get-Date -Format "MMdd")
    $genTasks = Join-Path $benchDir "tasks.generated.json"
    Py @("scripts\bench\task_gen.py", "--count", "$Generate", "--seed", "$seed", "-o", $genTasks) | Out-Null
    $label = "nightly-generated-$stamp"
    Py @("scripts\bench\run_bench.py", "--tasks", $genTasks, "--repeats", "1", "--label", $label, "--agent-timeout", "$AgentTimeout") | Out-Null
    $genResults = Get-ChildItem $resultsDir -Filter "*$label*.json" | Sort-Object LastWriteTime | Select-Object -Last 1
}

# --- 4. triage ---------------------------------------------------------------------------------
Step "4/6 Triage"
foreach ($pair in @(@("Fixed suite", $fixedResults), @("Regression suite", $regResults), @("Generated tasks", $genResults))) {
    $name = $pair[0]; $file = $pair[1]
    if (-not $file) { continue }
    $sections += "## $name"
    $sections += ""
    $sections += (& python "scripts\bench\triage.py" $file.FullName) -join "`n"
    $sections += ""
}

# --- 5. freeze today's generated failures into the permanent suite -----------------------------
Step "5/6 Freeze new regressions"
if ($genResults) {
    $genTasks = Join-Path $benchDir "tasks.generated.json"
    $frozen = Join-Path $benchDir "tasks.regression.new.json"
    Py @("scripts\bench\task_gen.py", "--freeze", $genResults.FullName, "--from", $genTasks, "-o", $frozen) | Out-Null
    if (Test-Path $frozen) {
        # merged by hand, deliberately: a defect entering the permanent suite is worth one look
        $sections += "## New regression candidates"
        $sections += ""
        $sections += "Generated tasks that failed tonight are in ``scripts\bench\tasks.regression.new.json``."
        $sections += "Merge them into ``tasks.regression.json`` to keep them in the suite until they pass."
        $sections += ""
    }
}

# --- 6. self-improvement: one bounded cycle, kept only if it costs nothing that already worked --
if (-not $SkipSelfImprove -and $fixedResults) {
    Step "6/6 Self-improvement cycle"
    $triageJson = Join-Path $evaluation "triage-$ts.json"
    & python "scripts\bench\triage.py" $fixedResults.FullName --json --out $triageJson | Out-Null
    $proposals = Join-Path $evaluation "self-improve-proposals.json"
    $envOut = Join-Path $root ".env.selfimprove"
    $proposeOut = & python "scripts\selfimprove\loop.py" "propose" "--triage" $triageJson "--proposals-out" $proposals "--env-out" $envOut
    Write-Host ($proposeOut -join "`n")

    $hasProposals = $false
    if (Test-Path $proposals) {
        try { $hasProposals = (((Get-Content $proposals -Raw | ConvertFrom-Json).proposals) | Measure-Object).Count -gt 0 } catch {}
    }

    if ($hasProposals) {
        # The stack has to come back up with the candidate settings or the change means nothing.
        Write-Host "restarting openfist with the candidate settings ..."
        docker compose --env-file .env --env-file .env.selfimprove up -d --no-deps openfist | Out-Null
        Start-Sleep -Seconds 20
        $label = "nightly-candidate-$stamp"
        Py @("scripts\bench\run_bench.py", "--repeats", "$Repeats", "--label", $label, "--agent-timeout", "$AgentTimeout") | Out-Null
        $candidate = Get-ChildItem $resultsDir -Filter "*$label*.json" | Sort-Object LastWriteTime | Select-Object -Last 1
        if ($candidate) {
            $gateOut = & python "scripts\selfimprove\loop.py" "gate" "--before" $fixedResults.FullName "--after" $candidate.FullName "--proposals" $proposals "--env-out" $envOut
            $kept = ($LASTEXITCODE -eq 0)
            Write-Host ($gateOut -join "`n")
            $sections += "## Self-improvement"
            $sections += ""
            $sections += '```'
            $sections += ($proposeOut -join "`n")
            $sections += ($gateOut -join "`n")
            $sections += '```'
            $sections += ""
            if (-not $kept) {
                Write-Host "reverting: restarting openfist on the committed settings" -ForegroundColor Yellow
                docker compose --env-file .env up -d --no-deps openfist | Out-Null
            }
        }
    } else {
        $sections += "## Self-improvement"
        $sections += ""
        $sections += "No bounded change to try: nothing failed every repeat in a way a declared knob addresses."
        $sections += ""
    }
}

$sections -join "`n" | Set-Content -Path $report -Encoding UTF8
Write-Host ""
Write-Host "report: $report" -ForegroundColor Green
Write-Host "surface: python scripts\selfimprove\loop.py status" -ForegroundColor Green
Stop-Transcript | Out-Null
