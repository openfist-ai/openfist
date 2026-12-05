# move-install.ps1 - move a whole OpenFist install to another directory, in one command (§11q).
#
#   powershell -ExecutionPolicy Bypass -File scripts\move-install.ps1 -To D:\openfist
#   powershell -ExecutionPolicy Bypass -File scripts\move-install.ps1 -To D:\openfist -DryRun
#
# What it does, in order, and stops at the first failure:
#   1. checks: the target's parent exists, the target is empty or absent, the target is named
#      "openfist" (Docker volumes -- Ollama models, the workspace, data -- belong to the compose
#      project, and the project is named after the directory; a different name would start over
#      with empty volumes), and the drive has room for everything
#   2. stops the container stack (compose down WITHOUT -v: volumes stay) and the four native
#      tasks (host agent, image, music, TLS front) so nothing writes during the copy
#   3. copies everything with robocopy -- .git, model weights, the venvs, the local CA, logs
#   4. re-runs the installer FROM THE NEW DIRECTORY: it re-registers the Task Scheduler tasks
#      there (scripts/install-services.ps1), renders the native Caddyfile for the new paths,
#      brings the stack up from the new compose files, and verifies every service
#   5. renames the old directory to <name>.moved-<date> and leaves MOVED.txt beside it.
#      It never deletes: the owner deletes when satisfied.
#
# Run it ELEVATED (the tasks are registered at RunLevel Highest) and detached from anything the
# old install supervises, because step 2 stops the old host agent. Progress goes to the log.
param(
    [Parameter(Mandatory = $true)][string]$To,
    [switch]$DryRun,
    [switch]$KeepOld   # skip the rename of the old directory
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$from = (Resolve-Path (Split-Path -Parent $scriptDir)).Path.TrimEnd('\')
$to = [System.IO.Path]::GetFullPath($To).TrimEnd('\')
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$log = Join-Path $from "evaluation\move-install-$stamp.log"
New-Item -ItemType Directory -Force -Path (Split-Path $log) | Out-Null

function Say($msg) {
    $line = "[{0}] {1}" -f (Get-Date -Format "HH:mm:ss"), $msg
    Write-Host $line
    Add-Content -Path $log -Value $line
}
function Fail($msg) { Say "FAIL: $msg"; exit 1 }
# Native commands write progress to stderr ("Container openfist Stopping"); under
# $ErrorActionPreference = Stop that is a terminating NativeCommandError. Run them through cmd
# with stderr merged so the script sees an exit code, not an exception.
function Native($commandLine, $logFile) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & cmd.exe /d /c "$commandLine 2>&1" | ForEach-Object { Add-Content -Path $logFile -Value $_ }
    $code = $LASTEXITCODE
    $ErrorActionPreference = $prev
    return $code
}
function Probe($url) {
    try { $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 4 $url; return $r.StatusCode -eq 200 } catch { return $false }
}

Say "move $from -> $to"

# ---- 1. checks -------------------------------------------------------------------------------
$isElevated = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isElevated) { Fail "run elevated: the supervised tasks are registered at RunLevel Highest" }
if ($from -ieq $to) { Fail "source and target are the same directory" }
if ($to.ToLower().StartsWith($from.ToLower() + "\")) { Fail "the target is inside the source" }
if ((Split-Path -Leaf $to) -ne (Split-Path -Leaf $from)) {
    Fail ("the target must keep the directory name '{0}' -- Docker volumes (Ollama models, workspace, data) belong to the compose project, which is named after the directory; a different name starts over with empty volumes" -f (Split-Path -Leaf $from))
}
$parent = Split-Path -Parent $to
if (-not (Test-Path $parent)) { Fail "the target's parent $parent does not exist" }
if ((Test-Path $to) -and @(Get-ChildItem -Force $to).Count -gt 0) { Fail "$to exists and is not empty" }
$size = (Get-ChildItem $from -Recurse -Force -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
$free = (Get-PSDrive ($to.Substring(0, 1))).Free
Say ("source {0:N1} GB, free on target drive {1:N1} GB" -f ($size / 1GB), ($free / 1GB))
if ($free -lt ($size * 1.1)) { Fail "not enough free space on the target drive" }
$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) { Fail "python is not on PATH (the installer needs it)" }
if ($DryRun) { Say "dry run: checks passed, nothing changed"; exit 0 }

# ---- 2. stop everything that writes into the old directory -----------------------------------
Say "stopping the container stack (volumes are kept)"
Push-Location $from
$composeArgs = @("-f", "docker-compose.yml")
if (Test-Path "docker-compose.wsl2-gpu.yml") { $composeArgs += @("-f", "docker-compose.wsl2-gpu.yml") }
$downCode = Native ("docker compose " + ($composeArgs -join " ") + " --profile tls-container down") $log
Pop-Location
if ($downCode -ne 0) { Fail "docker compose down exited $downCode -- see $log" }

$taskPath = "\OpenFist\"
foreach ($name in @("OpenFist TLS Front", "OpenFist Music Backend", "OpenFist Image Backend", "OpenFist Host Control")) {
    if (Get-ScheduledTask -TaskPath $taskPath -TaskName $name -ErrorAction SilentlyContinue) {
        Say "stopping task $name"
        Stop-ScheduledTask -TaskPath $taskPath -TaskName $name -ErrorAction SilentlyContinue
        Disable-ScheduledTask -TaskPath $taskPath -TaskName $name -ErrorAction SilentlyContinue | Out-Null
    }
}
# Whatever still holds the native ports (a terminal-started copy, an elevated leftover) goes too.
foreach ($port in @(8091, 7860, 8001, 8442, 8443)) {
    Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty OwningProcess -Unique |
        ForEach-Object { Say "killing pid $_ on :$port"; Stop-Process -Id $_ -Force -ErrorAction SilentlyContinue }
}
Start-Sleep -Seconds 3

# ---- 3. copy ---------------------------------------------------------------------------------
Say "copying (robocopy, everything including .git and weights)"
New-Item -ItemType Directory -Force -Path $to | Out-Null
$rc = Start-Process -FilePath robocopy.exe -ArgumentList @("`"$from`"", "`"$to`"", "/E", "/COPY:DAT", "/DCOPY:DAT", "/R:2", "/W:2", "/MT:16", "/NFL", "/NDL", "/NP", "/XD", "`"$from\.tmp`"", "/LOG+:`"$log`"") -Wait -PassThru -NoNewWindow
if ($rc.ExitCode -ge 8) { Fail "robocopy exit $($rc.ExitCode) -- see $log" }
$srcCount = @(Get-ChildItem $from -Recurse -Force -File -ErrorAction SilentlyContinue | Where-Object { $_.FullName -notlike "$from\.tmp\*" }).Count
$dstCount = @(Get-ChildItem $to -Recurse -Force -File -ErrorAction SilentlyContinue).Count
Say "copied: $dstCount files at target, $srcCount at source"
if ($dstCount -lt $srcCount) { Fail "the target has fewer files than the source" }
$newLog = Join-Path $to "evaluation\move-install-$stamp.log"

# ---- 4. install from the new directory ------------------------------------------------------
Say "re-registering the supervised tasks and installing from $to"
foreach ($name in @("OpenFist TLS Front", "OpenFist Music Backend", "OpenFist Image Backend", "OpenFist Host Control")) {
    Enable-ScheduledTask -TaskPath $taskPath -TaskName $name -ErrorAction SilentlyContinue | Out-Null
}
Push-Location $to
# ACE-Step's venv was made by uv and its launchers (acestep-api.exe) embed the old absolute
# path; a sync rebuilds them in seconds. Only when the music capability is installed.
if (Test-Path "vendor\ACE-Step-1.5\.venv") {
    Say "re-syncing the music venv for the new path"
    Push-Location "vendor\ACE-Step-1.5"
    $syncCode = Native "python -m uv sync --python 3.12" $newLog
    Pop-Location
    if ($syncCode -ne 0) { Say "warn: uv sync exited $syncCode; start-music-backend.ps1 -InstallDeps rebuilds it" }
}
Say "running the installer (this is the step that takes minutes)"
$installExit = Native "`"$python`" scripts\install.py --no-rebuild" $newLog
Pop-Location
if ($installExit -ne 0) { Fail "the installer reported problems from the new directory (exit $installExit) -- the old directory is untouched; see $newLog" }

# ---- 5. prove it, then retire the old directory ---------------------------------------------
$checks = @(
    @{ Name = "service";    Url = "http://127.0.0.1:8080/health" },
    @{ Name = "host agent"; Url = "http://127.0.0.1:8091/health" }
)
foreach ($c in $checks) {
    if (Probe $c.Url) { Say "ok   $($c.Name) answers at $($c.Url)" }
    else { Fail "$($c.Name) does not answer at $($c.Url) after the move -- old directory untouched" }
}
# W1 (S4): the agent's full report (repo_root among it) needs its key; it is in the moved .env
$agentKey = ""
$movedEnv = Join-Path $to ".env"
if (Test-Path $movedEnv) {
    $keyLine = Get-Content $movedEnv | Where-Object { $_ -match '^\s*OPENFIST_HOST_CONTROL_API_KEY\s*=' } | Select-Object -First 1
    if ($keyLine) { $agentKey = ($keyLine -split '=', 2)[1].Trim().Trim('"') }
}
$agentHeaders = @{}
if ($agentKey) { $agentHeaders["X-Openfist-Api-Key"] = $agentKey }
$agent = (Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 -Headers $agentHeaders "http://127.0.0.1:8091/health").Content | ConvertFrom-Json
if ($agent.repo_root -and ($agent.repo_root.TrimEnd('\') -ine $to)) { Fail "the host agent answering on :8091 runs from $($agent.repo_root), not $to" }
Say "the host agent runs from $($agent.repo_root)"

if (-not $KeepOld) {
    $retired = "$from.moved-$stamp"
    Say "renaming $from -> $retired (nothing is deleted)"
    try {
        Rename-Item -Path $from -NewName (Split-Path -Leaf $retired) -ErrorAction Stop
        Set-Content -Path (Join-Path (Split-Path -Parent $from) "openfist-MOVED.txt") -Value "OpenFist moved to $to on $stamp. The old copy is $retired; delete it when you are satisfied."
    } catch {
        Say "could not rename the old directory (something still has a file open there): $($_.Exception.Message) -- the move is complete anyway; rename or delete it later"
    }
}
Say "DONE: OpenFist now runs from $to"
exit 0
