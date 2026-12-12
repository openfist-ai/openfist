param(
    [switch]$InstallDeps,
    [switch]$Background,
    [switch]$Staging
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$rootDir = Split-Path -Parent $scriptDir
$agentDir = Join-Path $rootDir "host-control-agent"

# W2.0 (wishlist, 2026-11-28): -Staging runs a SECOND agent from this same tree on 8092 so new agent code can be tried
# and tested without restarting the one the owner's other sessions are using on 8091. It keeps its own jobs folder and
# log under evaluation\staging, does not advertise itself on the LAN and does not write the address note (that note
# tells callers where production is). Production on 8091 is never touched by a -Staging start.
$port = 8091
$evalDir = Join-Path $rootDir "evaluation"
if ($Staging) {
    $port = 8092
    $evalDir = Join-Path (Join-Path $rootDir "evaluation") "staging"
    New-Item -ItemType Directory -Force -Path $evalDir | Out-Null
    $env:OPENFIST_HOST_CONTROL_PORT = "$port"
    $env:OPENFIST_HOST_JOBS_DIR = (Join-Path $evalDir "detached")
    $env:OPENFIST_HOST_SYNC_DIR = (Join-Path $evalDir "sync")
    $env:OPENFIST_HOST_ADDRESS_NOTE = "off"
    $env:OPENFIST_FLEET_ADVERTISE = "off"
}

# 10bc PU2b part 2: the restart door (host-control-agent\agent_restart.py) lets only the agent its supervisor runs restart
# itself. The word is OPENFIST_SUPERVISED_BY=task:<this PowerShell's pid>, set only when this pid is the engine Task
# Scheduler reports for the running \OpenFist\OpenFist Host Control instance (hidden tasks included); cleared for
# staging and for a start by hand. The Mac's launchd plist sets "launchd"; start-host-control.sh clears it for staging.
$env:OPENFIST_SUPERVISED_BY = ""
if (-not $Staging -and -not $Background) {
    try {
        $sched = New-Object -ComObject Schedule.Service
        $sched.Connect()
        foreach ($r in $sched.GetRunningTasks(1)) {
            if ($r.Path -eq "\OpenFist\OpenFist Host Control" -and $r.EnginePID -eq $PID) { $env:OPENFIST_SUPERVISED_BY = "task:$PID" }
        }
    } catch { }
}
if ($env:OPENFIST_SUPERVISED_BY) { Write-Host "[info] supervised: $($env:OPENFIST_SUPERVISED_BY)" }

# -Background: start the agent detached and RETURN, so this can be chained with post-audit.ps1.
# Without it the script runs uvicorn in the foreground and never exits ("Press Ctrl+C to stop"), so a
# second command typed after it simply never runs -- which looks like a failure and is not one.
if ($Background) {
    $self = $MyInvocation.MyCommand.Path
    $childArgs = @("-ExecutionPolicy", "Bypass", "-File", $self)
    if ($InstallDeps) { $childArgs += "-InstallDeps" }
    if ($Staging) { $childArgs += "-Staging" }
    Write-Host "[step] Starting the host agent in the background..."
    Start-Process -FilePath "powershell" -ArgumentList $childArgs -WindowStyle Minimized | Out-Null

    # Do not report success until it actually answers. A detached process that died on startup
    # would otherwise look identical to one that came up.
    $deadline = (Get-Date).AddSeconds(90)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 2
        try {
            $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 4 "http://127.0.0.1:$port/health"
            if ($r.StatusCode -eq 200) {
                $health = $r.Content | ConvertFrom-Json
                Write-Host "[ok]   host agent is up (api key required: $($health.api_key_required))" -ForegroundColor Green
                if (-not $health.api_key_required) {
                    Write-Host "[warn] no API key is set, so stack_control / run_script stay disabled." -ForegroundColor Yellow
                }
                exit 0
            }
        } catch { }
    }
    Write-Host "[fail] the host agent did not answer on $port within 90s - see $evalDir\host-control.log" -ForegroundColor Red
    exit 1
}

if (-not (Test-Path $agentDir)) {
    throw "Host control agent directory not found: $agentDir"
}

Set-Location $agentDir

# 11ga PU1: the agent runs on OpenFist's own Python (scripts\pyruntime.py) once one is built and active: the pointer file
# names its interpreter, and -Staging runs the newest one built, so it is tried before production runs it.
# PU5 part 2: a pointer that is missing, or whose interpreter cannot import the agent's packages, no longer means the PC's
# python: scripts\pyruntime.py `choose` walks the rest of the one ladder the door walks too (runtime.json's previous, any
# environment under envs\ that passes the same check, newest first; the PC's python only at or above the oldest Python
# the agent loads; else it builds OpenFist's Python again, the heal, where it was installed before; -Staging never heals)
# and names the choice on its "=== openfist python chosen: " line. It is asked by the PC's python, or by the pointer's
# own interpreter when the PC has none; when no Python answers, the PC's python, as before. Keep start-host-control.sh's
# choice identical.
$py = "python"
$runtimeDir = Join-Path $rootDir ".openfist-python"
$pointer = Join-Path $runtimeDir "agent-python.txt"
if ($Staging -and (Test-Path (Join-Path $runtimeDir "staging-python.txt"))) { $pointer = Join-Path $runtimeDir "staging-python.txt" }
$named = ""
if (Test-Path $pointer) { $named = "$(Get-Content -LiteralPath $pointer -TotalCount 1)".Trim() }
$chooseSaid = @()
$eapBefore = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$importsOk = $false
if ($named -and (Test-Path -LiteralPath $named)) {
    try { & $named -c "import fastapi, uvicorn, pydantic" 2>&1 | Out-Null; $importsOk = ($LASTEXITCODE -eq 0) } catch { $importsOk = $false }
}
if ($importsOk) { $py = $named } else {
    if ($named) { Write-Host "[warn] OpenFist's Python ($named) is not there or cannot import the agent's packages; asking pyruntime.py choose" }
    $chosenMark = "=== openfist python chosen: "
    $chooseArgs = @("-B", (Join-Path $scriptDir "pyruntime.py"), "choose")
    if ($Staging) { $chooseArgs += "--staging" }
    $chosen = ""
    foreach ($launcher in @("python", $named)) {
        if (-not $launcher) { continue }
        try {
            foreach ($ln in @(& $launcher @chooseArgs 2>&1 | ForEach-Object { "$_" })) {
                if ($ln.StartsWith($chosenMark)) { $chosen = $ln.Substring($chosenMark.Length).Trim() }
                elseif ($ln -and -not $ln.StartsWith("=== openfist python")) { Write-Host $ln; $chooseSaid += $ln }
            }
        } catch { }
        if ($chosen) { break }
    }
    if ($chosen) { $py = $chosen } else { Write-Host "[warn] no Python answered pyruntime.py choose; starting on the PC's python" }
}
$ErrorActionPreference = $eapBefore
Write-Host "[info] Python: $py"
# 10bc PU3 part 2b: every install of the agent's requirements here is constrained by the lock of this Python's minor
# (locks\host-py<minor>.txt, scripts\pylocks.py): the versions the suite proved. No lock for that minor = as written.
# Keep start-host-control.sh's LOCK_C identical.
$lockArgs = @()
$pyMinor = ""
try { $pyMinor = ("" + (& $py -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null)).Trim() } catch { $pyMinor = "" }
$lockFile = Join-Path $rootDir "locks\host-py$pyMinor.txt"
if ($pyMinor -and (Test-Path -LiteralPath $lockFile)) { $lockArgs = @("-c", $lockFile); Write-Host "[info] package lock: $lockFile" }

if ($InstallDeps) {
    Write-Host "[step] Installing host-control-agent dependencies..."
    & $py -m pip install -r requirements.txt @lockArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Failed installing host-control-agent dependencies."
    }
}

# Stop whatever is already holding the port (8091, or 8092 for -Staging) before starting. Without this the new process prints its
# banner, fails to bind ("only one usage of each socket address"), dies, and the OLD agent keeps
# serving - so every restart silently no-ops and the machine goes on running stale code. That is
# exactly what happened on 2026-09-04: a Playwright fix delivered hours earlier was never loaded,
# and the same greenlet crash kept appearing in the log.
$existing = @()
try {
    $existing = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
                  Select-Object -ExpandProperty OwningProcess -Unique)
} catch {
    # PowerShell 5.1 on some builds has no Get-NetTCPConnection; fall back to netstat.
    $existing = @(netstat -ano | Select-String ":$port\s.*LISTENING" | ForEach-Object {
        ($_ -split '\s+')[-1] } | Sort-Object -Unique)
}
foreach ($procId in $existing) {
    if (-not $procId -or $procId -eq 0) { continue }
    try {
        $p = Get-Process -Id $procId -ErrorAction Stop
        Write-Host "[step] Stopping the host agent already on $port (pid $procId, $($p.ProcessName))"
        Stop-Process -Id $procId -Force -ErrorAction Stop
    } catch {
        Write-Host "[warn] could not stop pid ${procId}: $_"
    }
}
if ($existing.Count -gt 0) {
    Start-Sleep -Seconds 2
    $still = @()
    try { $still = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) } catch {}
    if ($still.Count -gt 0) {
        throw "Port $port is still held after stopping the previous agent. Starting now would leave the OLD code running - refusing."
    }
}

Write-Host "[info] Starting Open Fist host-control-agent on http://localhost:$port$(if ($Staging) { ' (staging)' })"
Write-Host "[info] Press Ctrl+C to stop."

# Load the host-side keys from the repo .env so the agent and the stack agree (API key, file root, CDP url,
# browser engine, typing guard). Container-oriented keys are deliberately not imported.
$dotenv = Join-Path $rootDir ".env"
if (Test-Path $dotenv) {
    $hostKeys = @("OPENFIST_HOST_CONTROL_API_KEY", "OPENFIST_HOST_FILE_ROOT", "OPENFIST_HOST_ALLOWED_PATHS", "OPENFIST_HOST_TYPING_GUARD",
                  "OPENFIST_CDP_URL", "OPENFIST_BROWSER_PREFER_ATTACHED", "OPENFIST_BROWSER_ENGINE", "OPENFIST_BROWSER_PROFILE_DIR",
                  "OPENFIST_BROWSER_CHANNEL", "OPENFIST_BROWSER_PROFILE", "OPENFIST_BROWSER_PROFILE_DIRECTORY",
                  "OPENFIST_HOST_CONTROL_TRUST_PROFILE", "OPENFIST_HOST_CONTROL_ALLOWED_TOOLS", "OPENFIST_SCREENSHOT_DIR",
                  "OPENFIST_HOST_READABLE_ROOTS", "OPENFIST_NET_PROBE_RESOLVERS", "OPENFIST_NET_PROBE_NAMES",
                  "OPENFIST_FLEET_NAME", "OPENFIST_FLEET_STACK", "OPENFIST_FLEET_ADVERTISE", "OPENFIST_TLS_DOMAIN", "OPENFIST_TLS_PORT")   # 11da: the fleet beacon; 11cf: extra read-only roots; 11ds: the network checks' public targets (the mapped Arma server drives); keep start-host-control.sh's list identical
    foreach ($line in Get-Content $dotenv) {
        if ($line -match '^\s*([A-Z0-9_]+)\s*=\s*(.*)$') {
            $k = $matches[1]; $v = $matches[2].Trim().Trim('"')
            if (($hostKeys -contains $k) -and $v -and -not [Environment]::GetEnvironmentVariable($k)) {
                [Environment]::SetEnvironmentVariable($k, $v)
                Write-Host "[info] $k loaded from .env"
            }
        }
    }
}

# Default OPENFIST_HOST_ALLOWED_PATHS to common writable directories if not set
if (-not $env:OPENFIST_HOST_ALLOWED_PATHS) {
    $defaultPaths = @(
        $rootDir,   # the install itself, wherever it lives (§11q) — never a literal drive path
        [System.IO.Path]::Combine($env:USERPROFILE, "Documents"),
        [System.IO.Path]::Combine($env:USERPROFILE, "Desktop"),
        $env:TEMP
    ) | Where-Object { $_ -and (Test-Path $_ -ErrorAction SilentlyContinue) }
    $env:OPENFIST_HOST_ALLOWED_PATHS = ($defaultPaths -join ";")
    Write-Host "[info] OPENFIST_HOST_ALLOWED_PATHS defaulted to: $($env:OPENFIST_HOST_ALLOWED_PATHS)"
}

# Default OPENFIST_BROWSER_PROFILE_DIR to "auto" - persist login sessions
# (Gmail, Amazon, etc.) across restarts.  Set to "none" to disable.
if (-not $env:OPENFIST_BROWSER_PROFILE_DIR) {
    $env:OPENFIST_BROWSER_PROFILE_DIR = "auto"
    Write-Host "[info] OPENFIST_BROWSER_PROFILE_DIR=auto (persistent profile at ~/.openfist/browser_profile)"
}

# Default browser engine: chromium. Playwright's Firefox is a PATCHED build with a fresh profile (no
# extensions, no logins), which is why it looks like a stranger's browser. Chromium matches what most
# users' default browser actually is, and it is the only engine that speaks CDP - so the same engine
# covers both headless scraping and browser_attach into the user's own Chrome/Edge.
# Supported values: chromium, firefox, webkit
if (-not $env:OPENFIST_BROWSER_ENGINE) {
    $env:OPENFIST_BROWSER_ENGINE = "chromium"
    Write-Host "[info] OPENFIST_BROWSER_ENGINE=chromium (matches CDP / browser_attach; set the env var to override)"
}

# Ensure the selected Playwright browser is installed. Native stderr must not become a terminating
# error here (PowerShell 5.1 + $ErrorActionPreference=Stop turns "2>$null" output into one).
$ErrorActionPreference = "Continue"
# 11da / 11fk.6: every dependency added after the install (zeroconf for the fleet beacon, pypdf for PDFs in a content
# search ...) installs itself on the next start -- no manual step. deps_check.py prints what this Python lacks, and only
# those are installed (pinned packages the agent runs on are never moved). Keep start-host-control.sh's check identical.
$missingDeps = @()
try { $missingDeps = @(& $py deps_check.py requirements.txt 2>$null | Where-Object { $_ -and $_.Trim() }) } catch { }
if ($missingDeps.Count -gt 0) {
    Write-Host "[step] Installing new host-control-agent dependencies: $($missingDeps -join ', ')"
    try { & $py -m pip install -q @missingDeps @lockArgs 2>&1 | Out-Null } catch { Write-Host "[warn] pip install: $_" }
    if ($LASTEXITCODE -ne 0) { Write-Host "[warn] could not install $($missingDeps -join ', ') (pip exit $LASTEXITCODE); the agent starts without them" }
}
Write-Host "[step] Ensuring Playwright $($env:OPENFIST_BROWSER_ENGINE) browser is installed..."
try { & $py -m playwright install $env:OPENFIST_BROWSER_ENGINE 2>&1 | Out-Null } catch { Write-Host "[warn] playwright install: $_" }

# Everything the agent prints goes to evaluation\host-control.log as well, so a crash at start-up
# (import error, port in use) can be read after the fact even when the window was hidden.
$logDir = $evalDir
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir "host-control.log"
Write-Host "[info] log: $logFile"
# W1 (F2): ROTATE, never delete -- the restart after a crash used to erase the crash. host-control.log becomes .1, .1
# becomes .2, ... and the tenth is the one that goes. The agent stamps every line with its time itself.
for ($i = 8; $i -ge 1; $i--) {
    $older = "$logFile.$i"
    if (Test-Path $older) { Move-Item -Force -LiteralPath $older -Destination "$logFile.$($i + 1)" -ErrorAction SilentlyContinue }
}
if (Test-Path $logFile) { Move-Item -Force -LiteralPath $logFile -Destination "$logFile.1" -ErrorAction SilentlyContinue }
"[start] python: $py" | Out-File -FilePath $logFile -Append -Encoding utf8   # 11ga PU1: which Python this boot runs on
foreach ($ln in $chooseSaid) { "[start] $ln" | Out-File -FilePath $logFile -Append -Encoding utf8 }   # PU5 part 2: why not the pointer
# W1 (F13): PowerShell 5.1 wraps each line a native program writes to stderr as an ErrorRecord ("NativeCommandError"),
# which made every start look like a crash. The agent sends its stderr lines down stdout; anything that still arrives
# as a record is written as its plain text.
& $py host_control_main.py 2>&1 | ForEach-Object {
    $line = if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.Exception.Message } else { "$_" }
    $line | Out-File -FilePath $logFile -Append -Encoding utf8
    $line
}