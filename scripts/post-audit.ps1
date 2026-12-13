# post-audit.ps1 - one command to apply the audit batch to the running stack and collect a baseline.
#
#   powershell -ExecutionPolicy Bypass -File scripts\post-audit.ps1            # everything
#   powershell -ExecutionPolicy Bypass -File scripts\post-audit.ps1 -SkipBench # just rebuild + info
#
# Steps: (1) rebuild the openfist service image (code is baked in), recreate llm + openfist containers
#        so the new compose env / serving flags apply; (2) restart the host-control agent; (3) dump GPU +
#        model info; (4) run the benchmark baseline. Everything is tee'd to evaluation\post-audit-<ts>.log
#        so Claude can read it from the shared folder afterwards.
param(
    [switch]$SkipBench,
    [int]$Repeats = 3,
    [string]$Label = "",
    [switch]$AllowOpenEditors
)
# -Label names the results file (default: a timestamp-derived label). After the bench, the two newest
# result files are compared automatically, so one command gives rebuild -> restart -> measure -> delta.
if (-not $Label) { $Label = "run-" + (Get-Date -Format "MMdd-HHmm") }
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot

function Get-LockArgs {
    # 10bc PU3 part 2b: `-c locks\host-py<minor>.txt` for this Python's minor when that lock exists (the versions the
    # suite proved, scripts\pylocks.py); none for another minor (as written)
    param([string]$Python)
    $minor = ("" + (& $Python -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null)).Trim()
    $lock = Join-Path $root "locks\host-py$minor.txt"
    if ($minor -and (Test-Path -LiteralPath $lock)) { return @("-c", $lock) }
    return @()
}
Set-Location $root
New-Item -ItemType Directory -Force -Path (Join-Path $root "evaluation") | Out-Null
$ts = Get-Date -Format "yyyyMMdd-HHmmss"
$log = Join-Path $root "evaluation\post-audit-$ts.log"
Start-Transcript -Path $log -Force | Out-Null

function Step($msg) { Write-Host ""; Write-Host "==== $msg ====" -ForegroundColor Cyan }

# ---- compose file set (mirror start-stack.ps1's GPU detection) ----
$composeArgs = @("-f", "docker-compose.yml")
$hasNvidia = $false
try { & nvidia-smi --query-gpu=name --format=csv,noheader 2>$null | Out-Null; $hasNvidia = ($LASTEXITCODE -eq 0) } catch {}
if ($hasNvidia) {
    if (Test-Path "docker-compose.wsl2-gpu.yml") { $composeArgs += @("-f", "docker-compose.wsl2-gpu.yml") }
    elseif (Test-Path "docker-compose.gpu.yml") { $composeArgs += @("-f", "docker-compose.gpu.yml") }
}
Write-Host "compose args: $composeArgs"

Step "1/4 Rebuild service image and recreate llm + openfist"
docker compose @composeArgs build openfist
docker compose @composeArgs up -d --force-recreate llm openfist
Write-Host "waiting for /health ..."
$ok = $false
for ($i = 0; $i -lt 60; $i++) {
    try { $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 http://127.0.0.1:8080/health; if ($r.StatusCode -eq 200) { $ok = $true; break } } catch {}
    Start-Sleep -Seconds 5
}
Write-Host ("openfist health: " + $(if ($ok) { "OK" } else { "NOT READY after 5 min - check: docker compose logs openfist" }))

Step "2/4 Restart host-control agent"
Write-Host "installing host-control-agent requirements (adds uiautomation for the UI tree tools)..."
$lockArgs = @(Get-LockArgs "python")
python -m pip install --quiet -r host-control-agent\requirements.txt @lockArgs
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*host_control_main.py*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1
Start-Process -FilePath "powershell" -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$root\scripts\start-host-control.ps1`"" -WindowStyle Hidden | Out-Null
# First import of uiautomation generates COM wrappers and can take 20-40 s; poll instead of a fixed sleep.
$hostOk = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 3
    try { $h = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 http://127.0.0.1:8091/health; if ($h.StatusCode -eq 200) { $hostOk = $true; break } } catch {}
}
if ($hostOk) { Write-Host "host-control health: $($h.StatusCode) (after $(($i + 1) * 3)s)"; Write-Host $h.Content }
else {
    Write-Host "host-control not reachable on 8091 after 90s. Last lines of evaluation\host-control.log:"
    if (Test-Path (Join-Path $root "evaluation\host-control.log")) { Get-Content (Join-Path $root "evaluation\host-control.log") -Tail 40 } else { Write-Host "(no log file yet)" }
}

Step "3/4 GPU and model info"
try { nvidia-smi --query-gpu=name,memory.total,memory.used,driver_version --format=csv } catch { Write-Host "nvidia-smi not available" }
$fastModel = (Select-String -Path .env -Pattern '^OPENFIST_AGENT_FAST_MODEL=(.+)$' | ForEach-Object { $_.Matches[0].Groups[1].Value })
if ($fastModel) { Write-Host "pulling fast model $fastModel (verifier / drafts / summaries)..."; docker exec llm ollama pull $fastModel 2>&1 | Select-Object -Last 3 }
docker exec llm ollama list 2>&1
docker exec llm ollama show gemma4 2>&1
docker exec llm ollama ps 2>&1
docker exec llm sh -c 'env | grep -E "^OLLAMA_" | sort' 2>&1
Write-Host "--- one smoke request (measures cold vs warm) ---"
try {
    $body = '{"model":"gemma4","prompt":"Reply with the single word OK.","stream":false,"options":{"num_predict":4,"num_ctx":8192}}'
    $t0 = Get-Date; $r = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:11434/api/generate -Body $body -ContentType "application/json" -TimeoutSec 300; $t1 = Get-Date
    Write-Host ("first call: {0:N1}s  load_ms={1}  prompt_tokens={2}  eval_tokens={3}  eval_ms={4}" -f ($t1 - $t0).TotalSeconds, [int]($r.load_duration/1e6), $r.prompt_eval_count, $r.eval_count, [int]($r.eval_duration/1e6))
    $t0 = Get-Date; $r = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:11434/api/generate -Body $body -ContentType "application/json" -TimeoutSec 300; $t1 = Get-Date
    Write-Host ("second call: {0:N1}s  load_ms={1}  eval_ms={2}" -f ($t1 - $t0).TotalSeconds, [int]($r.load_duration/1e6), [int]($r.eval_duration/1e6))
} catch { Write-Host "smoke request failed: $_" }

if (-not $SkipBench) {
    Step "4/4 Benchmark baseline ($Repeats repeats) - this takes a while; leave the desktop alone"
    # 10bc PU5 part 4: the bench runs through the door (scripts\pyruntime.py run), on the Python the night's bench runs
    # on: OpenFist's own, whose environment has httpx from the host lock. Never on the PC's own Python, which may be
    # older than the bench's code (tests\test_py39_compat.py's FLOORS).
    function Bench { & python -B "scripts\pyruntime.py" run @args }
    $envRoot = (Select-String -Path .env -Pattern '^OPENFIST_HOST_FILE_ROOT=(.*)$' | ForEach-Object { $_.Matches[0].Groups[1].Value })
    if ($envRoot) { $env:OPENFIST_HOST_FILE_ROOT = $envRoot } else { $env:OPENFIST_HOST_FILE_ROOT = Join-Path $root "host-control-agent\host-files" }
    $envKey = (Select-String -Path .env -Pattern '^OPENFIST_HOST_CONTROL_API_KEY=(.*)$' | ForEach-Object { $_.Matches[0].Groups[1].Value })
    if ($envKey) { $env:OPENFIST_HOST_CONTROL_API_KEY = $envKey }
    $benchArgs = @("--repeats", "$Repeats", "--label", $Label)
    if ($AllowOpenEditors) { $benchArgs += "--allow-open-editors" }
    Bench scripts\bench\run_bench.py @benchArgs

    Step "Comparing with the previous run"
    $results = Get-ChildItem (Join-Path $root "scripts\bench\results\*.json") | Sort-Object LastWriteTime -Descending
    if ($results.Count -ge 2) {
        Bench scripts\bench\run_bench.py --compare $results[1].FullName $results[0].FullName
    } else {
        Write-Host "(only one results file so far; nothing to compare against)"
    }
} else {
    Write-Host "(benchmark skipped)"
}

Step "done"
Write-Host "Log: $log"
Stop-Transcript | Out-Null
