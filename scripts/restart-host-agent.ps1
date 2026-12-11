# restart-host-agent.ps1 -- 10bc PU2b part 2: restart the host agent under its task, from outside the agent.
#
# The agent cannot do this itself: a child of the agent ends when the agent's task ends, so nothing would start it again.
# The agent's restart door (host-control-agent\agent_restart.py, the agent_restart tool) waits for a quiet minute, then
# registers the on-demand task "\OpenFist\OpenFist Host Control Restart" (no trigger) and starts it; that task runs this
# script. It ends the host task, waits until it has stopped, starts it, and waits for a new boot id on /health (once more
# if none came). The outcome goes into evaluation\agent-restart.json, which the new agent adds its boot and Python to.
# The start script's own checks stay: it stops whatever still holds the port, and falls back to the PC's python when
# OpenFist's own cannot import the agent's packages. Keep restart-host-agent.sh (the Mac's launchd twin) in step.
param(
    [int]$Port = 8091,
    [int]$WaitSeconds = 180
)

$ErrorActionPreference = "Continue"
$rootDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$stateFile = Join-Path (Join-Path $rootDir "evaluation") "agent-restart.json"
$taskPath = "\OpenFist\"
$taskName = "OpenFist Host Control"

function Stamp { (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ") }
function Boot {
    try { return "$((Invoke-RestMethod -UseBasicParsing -TimeoutSec 4 "http://127.0.0.1:$Port/health").agent_boot.id)" } catch { return "" }
}
function Record($fields) {
    $st = [ordered]@{}
    if (Test-Path -LiteralPath $stateFile) {
        try {
            $old = Get-Content -Raw -LiteralPath $stateFile | ConvertFrom-Json
            foreach ($p in $old.PSObject.Properties) { $st[$p.Name] = $p.Value }
        } catch { }
    }
    foreach ($k in $fields.Keys) { $st[$k] = $fields[$k] }
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $stateFile) | Out-Null
    [IO.File]::WriteAllText($stateFile, ($st | ConvertTo-Json -Depth 6), (New-Object Text.UTF8Encoding $false))
}

$before = Boot
Record @{ state = "restarting"; restart_started = (Stamp); script_boot_before = $before }
Stop-ScheduledTask -TaskPath $taskPath -TaskName $taskName -ErrorAction SilentlyContinue
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline) {
    $t = Get-ScheduledTask -TaskPath $taskPath -TaskName $taskName -ErrorAction SilentlyContinue
    if (-not $t -or $t.State -ne "Running") { break }
    Start-Sleep -Seconds 1
}
$after = ""
foreach ($attempt in 1, 2) {
    Start-ScheduledTask -TaskPath $taskPath -TaskName $taskName -ErrorAction SilentlyContinue
    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 3
        $b = Boot
        if ($b -and $b -ne $before) { $after = $b; break }
    }
    if ($after) { break }
}
if ($after) {
    Record @{ state = "done"; finished = (Stamp); boot_after_seen = $after; error = $null }
    exit 0
}
Record @{ state = "failed"; finished = (Stamp); error = "no new boot on :$Port within $WaitSeconds s, started twice" }
exit 1
