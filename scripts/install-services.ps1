# install-services.ps1 - make OpenFist's native Windows services ALWAYS run.
#
#   powershell -ExecutionPolicy Bypass -File scripts\install-services.ps1            # register + start
#   powershell -ExecutionPolicy Bypass -File scripts\install-services.ps1 -Status    # show state
#   powershell -ExecutionPolicy Bypass -File scripts\install-services.ps1 -Uninstall # remove the tasks
#
# Why this exists (2026-09-06): the host control agent, the image daemon and ACE-Step were all
# started from a terminal window. At 05:45 UTC that window's process tree ended and all three died
# together, with no crash and no traceback -- the containers stayed up because Docker supervises
# them, and nothing supervised the native side. The owner's question was "does this always run?" and
# the honest answer was no: nothing was keeping it alive.
#
# Task Scheduler is the supervisor here. Each service is its own task, so none of them is a child
# of another (the image daemon and ACE-Step used to descend from the agent's process tree and die
# with it). They run in the INTERACTIVE session at logon -- the host agent drives the real desktop
# (screenshots, typing, windows), which SYSTEM cannot see -- hidden, with no time limit, and they
# restart on failure.
param(
    [switch]$Uninstall,
    [switch]$Status,
    [switch]$NoStart,
    [switch]$AgentOnly   # 11da: a fleet member runs only the host agent
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$rootDir = Split-Path -Parent $scriptDir
$taskPath = "\OpenFist\"

# name, script, health URL, required (missing script = skip, not fail)
$services = @(
    # Host Control runs ELEVATED. Not by preference -- least privilege was tried first on
    # 2026-09-06 and the non-elevated copy got "permission denied while trying to connect to
    # the docker API at npipe:////./pipe/docker_engine": Rancher Desktop's pipe needs
    # elevation on this box (the account is not in docker-users), and the agent's
    # stack_control is how the app rebuilds itself. This is the level it always ran at from
    # The owner's Administrator terminals; nothing new is granted. Image and Music stay Limited.
    @{ Name = "OpenFist Host Control";  Script = "scripts\start-host-control.ps1";  Health = "http://127.0.0.1:8091/health"; Required = $true;  Elevated = $true  },
    @{ Name = "OpenFist Image Backend"; Script = "scripts\start-image-backend.ps1"; Health = "http://127.0.0.1:7860/health"; Required = $false; Elevated = $false },
    @{ Name = "OpenFist Music Backend"; Script = "scripts\start-music-backend.ps1"; Health = "http://127.0.0.1:8001/health"; Required = $false; Elevated = $false },
    # The native TLS front (REQUIREMENTS.md 11n): sees real client addresses, which Docker hides.
    @{ Name = "OpenFist TLS Front";     Script = "scripts\start-tls-front.ps1";     Health = "http://127.0.0.1:8442/health"; Required = $false; Elevated = $false }
)

if ($AgentOnly) { $services = @($services | Where-Object { $_.Name -eq "OpenFist Host Control" }) }

function Probe($url) {
    try { $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 4 $url; return $r.StatusCode -eq 200 } catch { return $false }
}

if ($Status) {
    foreach ($s in $services) {
        $t = Get-ScheduledTask -TaskPath $taskPath -TaskName $s.Name -ErrorAction SilentlyContinue
        $state = if ($t) { $t.State } else { "NOT REGISTERED" }
        $up = if (Probe $s.Health) { "answering" } else { "not answering" }
        Write-Host ("{0,-28} task={1,-16} service={2}" -f $s.Name, $state, $up)
    }
    exit 0
}

if ($Uninstall) {
    foreach ($s in $services) {
        if (Get-ScheduledTask -TaskPath $taskPath -TaskName $s.Name -ErrorAction SilentlyContinue) {
            Stop-ScheduledTask -TaskPath $taskPath -TaskName $s.Name -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskPath $taskPath -TaskName $s.Name -Confirm:$false
            Write-Host "[ok]   removed $($s.Name)"
        }
    }
    # 10bc PU2b part 2: the on-demand task the agent's restart door registers (host-control-agent\agent_restart.py)
    if (Get-ScheduledTask -TaskPath $taskPath -TaskName "OpenFist Host Control Restart" -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskPath $taskPath -TaskName "OpenFist Host Control Restart" -Confirm:$false
        Write-Host "[ok]   removed OpenFist Host Control Restart"
    }
    exit 0
}

$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
foreach ($s in $services) {
    $script = Join-Path $rootDir $s.Script
    if (-not (Test-Path $script)) {
        if ($s.Required) { throw "missing $script" }
        Write-Host "[skip] $($s.Name): $($s.Script) is not present (capability not installed)" -ForegroundColor Yellow
        continue
    }

    # Foreground mode on purpose: the TASK is the supervisor. A -Background child would be a
    # process the task cannot see, and "restart on failure" would restart the wrong thing.
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`"" `
        -WorkingDirectory $rootDir
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $settings = New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -DontStopOnIdleEnd -StartWhenAvailable `
        -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -MultipleInstances IgnoreNew -Hidden
    # Interactive token, not a stored password and not SYSTEM: the host agent must see the desktop.
    $level = if ($s.Elevated) { "Highest" } else { "Limited" }
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel $level

    if (Get-ScheduledTask -TaskPath $taskPath -TaskName $s.Name -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskPath $taskPath -TaskName $s.Name -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskPath $taskPath -TaskName $s.Name -Confirm:$false
    }
    Register-ScheduledTask -TaskPath $taskPath -TaskName $s.Name -Action $action -Trigger $trigger `
        -Settings $settings -Principal $principal -Description "OpenFist native service, supervised by Task Scheduler. Registered by scripts\install-services.ps1." | Out-Null
    Write-Host "[ok]   registered $($s.Name) (at logon, hidden, restart on failure, run level $level)"

    if (-not $NoStart) {
        if (Probe $s.Health) {
            # Already answering from a terminal-started copy. Hand over: the start scripts kill
            # whatever holds the port before binding, so starting the task replaces it cleanly.
            Write-Host "[step] $($s.Name) is running outside the task; replacing it with the supervised copy"
        }
        Start-ScheduledTask -TaskPath $taskPath -TaskName $s.Name
        $deadline = (Get-Date).AddSeconds(240)
        $ok = $false
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Seconds 3
            if (Probe $s.Health) { $ok = $true; break }
        }
        if ($ok) { Write-Host "[ok]   $($s.Name) answering on $($s.Health)" -ForegroundColor Green }
        else { Write-Host "[warn] $($s.Name) not answering yet (model loads can take minutes); check with -Status" -ForegroundColor Yellow }
    }
}
Write-Host ""
Write-Host "These now start at logon and restart if they die. No terminal window keeps them alive."
