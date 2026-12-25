param(
    [int]$DaemonTimeoutSeconds = 120,
    [int]$InitialCheckSeconds = 8,
    [switch]$NoAutoStart,
    [switch]$InstallHostControlDeps,
    # 11bn: the stack has two shapes now. -Native starts the service and runner from their own
    # venvs against a native Ollama without touching Docker; -NoNativeFallback refuses to do that
    # automatically when Docker cannot be brought up (default: fall back, and say so loudly).
    [switch]$Native,
    [switch]$NoNativeFallback,
    # 11bq: force the native service + runner to restart even when their build is current
    # (a stale build restarts on its own). Compose re-creates at any other hour; inside the night
    # window (OPENFIST_QUEUE_QUIET_HOURS) it only starts what is down, unless this asks for it all.
    [switch]$Restart
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$rootDir = Split-Path -Parent $scriptDir
$scriptPath = $MyInvocation.MyCommand.Path
$rerunCommand = "powershell -NoProfile -ExecutionPolicy Bypass -File `"$scriptPath`" -NoAutoStart"
$rerunAsAdminCommand = "Start-Process PowerShell -Verb RunAs -ArgumentList '-NoProfile -ExecutionPolicy Bypass -File ""$scriptPath"" -NoAutoStart'"

Set-Location $rootDir

if (-not (Test-Path ".env") -and (Test-Path ".env.example")) {
    Copy-Item ".env.example" ".env"
    Write-Host "[info] Created .env from .env.example"
}

function Get-EnvValueFromFile {
    param(
        [string]$Key,
        [string]$Default = ""
    )

    $envPath = Join-Path $rootDir ".env"
    if (-not (Test-Path $envPath)) {
        return $Default
    }

    foreach ($line in Get-Content $envPath) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#")) {
            continue
        }

        $idx = $trimmed.IndexOf("=")
        if ($idx -lt 1) {
            continue
        }

        $name = $trimmed.Substring(0, $idx).Trim()
        if ($name -ne $Key) {
            continue
        }

        return $trimmed.Substring($idx + 1).Trim().Trim('"').Trim("'")
    }

    return $Default
}

function Test-TruthyValue {
    param(
        [string]$Value
    )

    if ($null -eq $Value) {
        return $false
    }

    $normalized = $Value.Trim().ToLowerInvariant()
    return $normalized -in @("1", "true", "yes", "on")
}

function Test-HostControlHealth {
    try {
        $response = Invoke-WebRequest -Uri "http://localhost:8091/health" -TimeoutSec 3 -UseBasicParsing
        return $response.StatusCode -eq 200
    } catch {
        return $false
    }
}

function Wait-ForHostControlHealth {
    param(
        [int]$TimeoutSeconds = 25
    )

    $start = Get-Date
    while (((Get-Date) - $start).TotalSeconds -lt $TimeoutSeconds) {
        if (Test-HostControlHealth) {
            return $true
        }
        Start-Sleep -Seconds 1
    }

    return $false
}

function Start-HostControlAgentInBackground {
    param(
        [switch]$InstallDeps
    )

    $hostControlScriptPath = Join-Path $scriptDir "start-host-control.ps1"
    if (-not (Test-Path $hostControlScriptPath)) {
        Write-Host "[warn] Host control start script not found: $hostControlScriptPath"
        return $false
    }

    # Prefer the supervisor. Since 2026-09-06 scripts\install-services.ps1 registers the native
    # services as Task Scheduler jobs (at logon, hidden, restart on failure). Starting a hidden
    # child here instead would FIGHT it: this child's port hygiene kills the supervised agent,
    # the task restarts a minute later and kills the child back. If the task exists, use it.
    # Self-heal (2026-09-07): if the supervised tasks are not registered, register them now
    # rather than falling back to a fragile hidden child. install-services.ps1 needs elevation
    # (the host agent runs RunLevel Highest); when this shell is not elevated, say so and fall
    # back. This is why the whole stack has one entry point: start-stack.ps1.
    $task = Get-ScheduledTask -TaskPath "\OpenFist\" -TaskName "OpenFist Host Control" -ErrorAction SilentlyContinue
    if (-not $task) {
        $installServices = Join-Path $scriptDir "install-services.ps1"
        $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
        if ((Test-Path $installServices) -and $isAdmin) {
            Write-Host "[step] OpenFist services are not registered; registering them now (scripts\install-services.ps1)"
            & powershell -NoProfile -ExecutionPolicy Bypass -File $installServices
            $task = Get-ScheduledTask -TaskPath "\OpenFist\" -TaskName "OpenFist Host Control" -ErrorAction SilentlyContinue
        } elseif (Test-Path $installServices) {
            Write-Host "[warn] OpenFist services are not registered and this shell is not elevated." -ForegroundColor Yellow
            Write-Host "       Run once, elevated:  powershell -ExecutionPolicy Bypass -File scripts\install-services.ps1" -ForegroundColor Yellow
        }
    }
    if ($task) {
        if ($task.State -ne "Running") {
            Write-Host "[step] starting the supervised host agent (Task Scheduler)"
            Start-ScheduledTask -TaskPath "\OpenFist\" -TaskName "OpenFist Host Control"
        } else {
            Write-Host "[info] host agent already running under Task Scheduler"
        }
        # The other native services are the supervisor's job too, when they are registered.
        foreach ($name in "OpenFist Image Backend", "OpenFist Music Backend") {
            $t = Get-ScheduledTask -TaskPath "\OpenFist\" -TaskName $name -ErrorAction SilentlyContinue
            if ($t -and $t.State -ne "Running") { Start-ScheduledTask -TaskPath "\OpenFist\" -TaskName $name }
        }
        return $true
    }

    Write-Host "[warn] no OpenFist Task Scheduler jobs are registered, so the host agent will be a hidden" -ForegroundColor Yellow
    Write-Host "       child of this window and will die with it. Run scripts\install-services.ps1 once" -ForegroundColor Yellow
    Write-Host "       from an Administrator PowerShell to make it always run." -ForegroundColor Yellow
    $args = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", $hostControlScriptPath
    )

    if ($InstallDeps) {
        $args += "-InstallDeps"
    }

    Start-Process -FilePath "powershell" -ArgumentList $args -WindowStyle Hidden | Out-Null
    return $true
}

function Ensure-StackSecrets {
    # 11cw: a secret the stack needs and the installer would have generated (REQUIREMENTS.md 11cw). An
    # install that predates the key (an upgrade) gets it here, once, so there is never a manual step.
    # The value is never printed.
    $envPath = Join-Path $rootDir ".env"
    if (-not (Test-Path $envPath)) { return }
    $text = [IO.File]::ReadAllText($envPath)
    foreach ($key in @("OPENFIST_MATRIX_REGISTRATION_TOKEN")) {
        if ($text -match "(?m)^\s*$key\s*=\s*\S") { continue }
        $bytes = New-Object byte[] 24
        [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
        $value = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
        if ($text -match "(?m)^\s*$key\s*=\s*$") {
            $text = [regex]::Replace($text, "(?m)^\s*$key\s*=\s*$", "$key=$value")
        } else {
            if ($text.Length -gt 0 -and -not $text.EndsWith("`n")) { $text += "`n" }
            $text += "$key=$value`n"
        }
        [IO.File]::WriteAllText($envPath, $text, (New-Object Text.UTF8Encoding $false))
        Write-Host "[env] generated $key in .env"
    }
}

function Ensure-EnvSettings {
    # 11ft: settings a newer build added reach this .env on every start, not only at install. install.py --env-only
    # appends what is missing (defaults only: never a secret, never a changed value, never a launcher's own key) and
    # prints "[env] added N settings: ..." when it added any. It never fails the start.
    $envPath = Join-Path $rootDir ".env"
    if (-not (Test-Path $envPath)) { return }
    try {
        $py = Find-BasePython
        if (-not $py) { return }
        $out = & $py (Join-Path $rootDir "scripts\install.py") --env-only 2>&1
        foreach ($line in @($out)) { if ("$line".Trim()) { Write-Host "$line" } }
    } catch {
        Write-Host "[env] settings backfill skipped: $($_.Exception.Message)"
    }
}

function Ensure-HostControlAgent {
    $enabledRaw = Get-EnvValueFromFile -Key "OPENFIST_HOST_CONTROL_ENABLED" -Default "true"
    if (-not (Test-TruthyValue -Value $enabledRaw)) {
        return
    }

    if (Test-HostControlHealth) {
        Write-Host "[info] Host control agent already reachable at http://localhost:8091"
        return
    }

    Write-Host "[step] Host control is enabled; starting host-control-agent in background..."
    $started = Start-HostControlAgentInBackground
    if ($started -and (Wait-ForHostControlHealth -TimeoutSeconds 12)) {
        Write-Host "[info] Host control agent is reachable at http://localhost:8091"
        return
    }

    if ($InstallHostControlDeps) {
        Write-Host "[warn] Host control agent still unavailable; retrying once with dependency install..."
        $startedWithDeps = Start-HostControlAgentInBackground -InstallDeps
        if ($startedWithDeps -and (Wait-ForHostControlHealth -TimeoutSeconds 60)) {
            Write-Host "[info] Host control agent is reachable at http://localhost:8091"
            return
        }
    }

    Write-Host "[warn] Host control agent is not reachable yet. UI desktop-control buttons may fail until http://localhost:8091/health is up."
}

function Get-GpuPassthroughMode {
    <#
    .SYNOPSIS
    Returns "nvidia-runtime", "wsl2", or "none".
    nvidia-runtime = Docker has the nvidia runtime (bare-metal Linux or Docker Desktop GPU).
    wsl2           = WSL2 with /dev/dxg + NVIDIA libs (Rancher Desktop on Windows).
    none           = No GPU device available in Docker.
    #>

    # 1. Check if Docker daemon has NVIDIA container runtime
    try {
        $dockerInfo = docker info --format "{{.Runtimes}}" 2>$null
        if ($LASTEXITCODE -eq 0 -and $dockerInfo -match "nvidia") {
            Write-Host "[gpu] NVIDIA container runtime detected in Docker daemon"
            try {
                $nvsmi = & nvidia-smi --query-gpu=name --format=csv,noheader 2>$null
                if ($LASTEXITCODE -eq 0 -and $nvsmi) {
                    Write-Host "[gpu] Host GPU: $($nvsmi.Trim())"
                }
            } catch {}
            return "nvidia-runtime"
        }
    } catch {}

    # 2. Check for WSL2 GPU passthrough (/dev/dxg + NVIDIA libs)
    try {
        # Use separate test commands to avoid PowerShell mangling && in quoted strings
        $dxgExists = $false
        $cudaExists = $false
        try {
            wsl -d rancher-desktop -- test -e /dev/dxg 2>$null
            if ($LASTEXITCODE -eq 0) { $dxgExists = $true }
        } catch {}
        if ($dxgExists) {
            try {
                wsl -d rancher-desktop -- test -e /usr/lib/wsl/lib/libcuda.so 2>$null
                if ($LASTEXITCODE -eq 0) { $cudaExists = $true }
            } catch {}
        }
        if ($dxgExists -and $cudaExists) {
            Write-Host "[gpu] WSL2 GPU passthrough available (/dev/dxg + libcuda.so)"
            try {
                $nvsmi = & nvidia-smi --query-gpu=name --format=csv,noheader 2>$null
                if ($LASTEXITCODE -eq 0 -and $nvsmi) {
                    Write-Host "[gpu] Host GPU: $($nvsmi.Trim())"
                }
            } catch {}
            return "wsl2"
        }
    } catch {}

    # 3. Log helpful guidance if host has GPU but Docker can't use it
    try {
        $nvsmi = & nvidia-smi --query-gpu=name --format=csv,noheader 2>$null
        if ($LASTEXITCODE -eq 0 -and $nvsmi) {
            Write-Host "[gpu] Host has NVIDIA GPU ($($nvsmi.Trim())) but neither Docker nvidia runtime nor WSL2 /dev/dxg was detected."
            Write-Host "[gpu] Ensure Rancher Desktop WSL2 distro exposes /dev/dxg (Windows GPU driver must support WSL2)."
        }
    } catch {}

    return "none"
}

function Get-ComposeFileArgs {
    $args = @("-f", "docker-compose.yml")
    $gpuStackRaw = Get-EnvValueFromFile -Key "OPENFIST_ENABLE_GPU_STACK" -Default "auto"

    $gpuMode = "none"
    if ($gpuStackRaw.Trim().ToLowerInvariant() -eq "auto") {
        $gpuMode = Get-GpuPassthroughMode
        if ($gpuMode -ne "none") {
            Write-Host "[gpu] OPENFIST_ENABLE_GPU_STACK=auto -> $gpuMode GPU detected"
        } else {
            Write-Host "[gpu] OPENFIST_ENABLE_GPU_STACK=auto -> no GPU detected, using CPU-only stack"
        }
    } elseif (Test-TruthyValue -Value $gpuStackRaw) {
        # Explicit true: detect which override to use
        $gpuMode = Get-GpuPassthroughMode
        if ($gpuMode -eq "none") {
            $gpuMode = "wsl2"  # Best-effort: try WSL2 overlay (compose-up fallback will handle failure)
            Write-Host "[gpu] OPENFIST_ENABLE_GPU_STACK=true but no GPU runtime detected, attempting WSL2 overlay"
        }
    }

    # 11fh (REQUIREMENTS 11fj.13): no NVIDIA passthrough here (an AMD or Intel card): this PC's own Ollama runs the
    # model when one is installed (OPENFIST_LLM_RUNTIME auto|native|container); the container's is the fallback,
    # moved aside so the two never hold 11434 together.
    $script:nativeLlm = $null
    $llmRuntime = (Get-EnvValueFromFile -Key "OPENFIST_LLM_RUNTIME" -Default "auto").Trim().ToLowerInvariant()
    if (($llmRuntime -eq "native") -or ($llmRuntime -eq "auto" -and $gpuMode -eq "none")) {
        $found = Get-NativeOllama
        if ($found) {
            $script:nativeLlm = $found
            $env:OLLAMA_PORT = (Get-EnvValueFromFile -Key "OPENFIST_CONTAINER_OLLAMA_PORT" -Default "11435")
            $env:OPENFIST_LLM_API = "http://host.docker.internal:11434"
            $env:OPENFIST_LLM_API_FALLBACKS = "http://llm:11434"
            $args += @("-f", "docker-compose.native-llm.yml")
            Write-Host "[llm] using this PC's own Ollama ($found) for the model; the container's moves to :$($env:OLLAMA_PORT) as the fallback"
        } elseif ($llmRuntime -eq "native") {
            Write-Host "[warn] OPENFIST_LLM_RUNTIME=native but no Ollama is installed here (https://ollama.com); the container runs the model" -ForegroundColor Yellow
        }
    }

    if ($gpuMode -eq "none") {
        return $args + @(Get-SearchProfileArgs)
    }

    if ($gpuMode -eq "nvidia-runtime") {
        $gpuComposePath = Join-Path $rootDir "docker-compose.gpu.yml"
        if (Test-Path $gpuComposePath) {
            Write-Host "[gpu] Including docker-compose.gpu.yml (nvidia container runtime)"
            $args += @("-f", "docker-compose.gpu.yml")
        } else {
            Write-Host "[warn] docker-compose.gpu.yml not found; continuing without GPU compose override."
        }
    } elseif ($gpuMode -eq "wsl2") {
        $wsl2GpuComposePath = Join-Path $rootDir "docker-compose.wsl2-gpu.yml"
        if (Test-Path $wsl2GpuComposePath) {
            Write-Host "[gpu] Including docker-compose.wsl2-gpu.yml (WSL2 /dev/dxg passthrough)"
            $args += @("-f", "docker-compose.wsl2-gpu.yml")
        } else {
            Write-Host "[warn] docker-compose.wsl2-gpu.yml not found; continuing without GPU compose override."
        }
    }

    return $args + @(Get-SearchProfileArgs)
}

function Get-SearchProfileArgs {
    # 11dn: the owner's metasearch (openfist-search) runs only while its switch is on: OPENFIST_SEARCH_BACKEND=searxng.
    if ((Get-EnvValueFromFile -Key "OPENFIST_SEARCH_BACKEND" -Default "").Trim().ToLowerInvariant() -eq "searxng") {
        Write-Host "[search] OPENFIST_SEARCH_BACKEND=searxng -> starting the metasearch container (openfist-search)"
        return @("--profile", "search")
    }
    return @()
}

function Get-RdctlPath {
    $rdctl = Get-Command rdctl -ErrorAction SilentlyContinue
    if ($rdctl) {
        return $rdctl.Source
    }

    $candidates = @(
        (Join-Path $env:ProgramFiles "Rancher Desktop\resources\resources\win32\bin\rdctl.exe"),
        "$env:LOCALAPPDATA\Programs\Rancher Desktop\resources\resources\win32\bin\rdctl.exe"
    )

    foreach ($candidate in $candidates) {
        if (Test-Path $candidate) {
            return $candidate
        }
    }

    return $null
}

function Get-RancherDesktopExePath {
    $rdExeCandidates = @(
        (Join-Path $env:ProgramFiles "Rancher Desktop\Rancher Desktop.exe"),
        "$env:LOCALAPPDATA\Programs\Rancher Desktop\Rancher Desktop.exe"
    )

    return ($rdExeCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1)
}

function Ensure-DockerCliAvailable {
    $dockerBinCandidates = @(
        "$env:LOCALAPPDATA\rancher-desktop\bin",
        (Join-Path $env:ProgramFiles "Rancher Desktop\resources\resources\win32\bin"),
        "$env:LOCALAPPDATA\Programs\Rancher Desktop\resources\resources\win32\bin"
    )

    foreach ($binPath in $dockerBinCandidates) {
        if (-not (Test-Path $binPath)) {
            continue
        }

        if ($env:Path -notlike "*$binPath*") {
            $env:Path = "$binPath;$env:Path"
        }
    }

    $dockerCmd = Get-Command docker -ErrorAction SilentlyContinue
    if (-not $dockerCmd) {
        throw "Docker CLI not found in PATH. Start Rancher Desktop (or run .\\Install-RancherDesktop.ps1), then retry."
    }
}

function Reset-PotentiallyConflictingDockerEnv {
    $varsToClear = @(
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_TLS_VERIFY",
        "DOCKER_CERT_PATH"
    )

    foreach ($varName in $varsToClear) {
        $item = Get-Item -Path "Env:$varName" -ErrorAction SilentlyContinue
        if (-not $item) {
            continue
        }

        if ([string]::IsNullOrWhiteSpace($item.Value)) {
            continue
        }

        Write-Host "[warn] Ignoring $varName from current shell for this run."
        Remove-Item -Path "Env:$varName" -ErrorAction SilentlyContinue
    }
}

function Try-UseRancherDesktopContext {
    try {
        $contextsRaw = docker context ls --format "{{.Name}}" 2>$null
        if ($LASTEXITCODE -ne 0) {
            return
        }

        $contexts = @($contextsRaw | ForEach-Object { $_.Trim() } | Where-Object { $_ })
        if ($contexts -notcontains "rancher-desktop") {
            return
        }

        $currentContext = ""
        try {
            $currentContext = (docker context show 2>$null | Out-String).Trim()
        } catch {
            $currentContext = ""
        }

        if ($currentContext -eq "rancher-desktop") {
            return
        }

        docker context use rancher-desktop *> $null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "[info] Using Docker context: rancher-desktop"
        }
    } catch {
        # best effort only
    }
}

function Assert-Wsl2Prerequisites {
    $statusRaw = wsl.exe --status 2>&1
    $statusText = ($statusRaw | Out-String)
    $normalizedStatus = ($statusText -replace "\s+", " ").Trim()

    $hasWsl2Unsupported = $normalizedStatus -match "WSL2 is not supported with your current machine configuration"
    $hasMissingVmPlatform = $normalizedStatus -match 'Virtual Machine Platform" optional component'
    $hasVirtualizationDisabledHint = $normalizedStatus -match "ensure virtualization is enabled in the BIOS" -or
        $normalizedStatus -match "aka\.ms/enablevirtualization"

    if ($hasWsl2Unsupported -or $hasMissingVmPlatform -or $hasVirtualizationDisabledHint) {
        Write-Host "[diag] WSL status indicates missing Windows prerequisites for WSL2/Rancher Desktop:" -ForegroundColor Yellow
        Write-Host $statusText
        throw @"
WSL2 prerequisites are not fully enabled, so Rancher Desktop's Docker daemon cannot start.

Fix (run in an elevated Administrator PowerShell), then reboot:
  dism.exe /online /enable-feature /featurename:Microsoft-Windows-Subsystem-Linux /all /norestart
  dism.exe /online /enable-feature /featurename:VirtualMachinePlatform /all /norestart
  wsl.exe --install --no-distribution
  wsl.exe --update

Or run this existing admin helper in this repo:
  .\Install-RancherDesktop.ps1
"@
    }
}

function Test-IsAdministrator {
    $currentIdentity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($currentIdentity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# =============================================================================== native shape
# 11bn/11bq. Docker is an optimisation (the runner's sandbox), not a dependency. When the daemon
# cannot be brought up -- or -Native asks for it -- the service and runner run from their own venvs
# (.venv-service / .venv-runner, built by install.py or right here) against a native Ollama, on the
# same ports the containers use, and every line says NATIVE so the degraded shape is never
# mistaken for the normal one. What is different in native mode, said plainly on start:
#   * the runner executes on this machine, not in a sandbox. run_command is left to the host agent.
#   * memory lives in data\native\openfist.db, not the container volume (PLAN.md 10r).
#   * the LLM is the native Ollama on :11434. If it is not installed there is no model; the
#     service still starts and /health says so.
# What this starts it records (data\native\pids.json) so it can stop exactly those and nothing
# else -- never by image name. A running native service whose build is not this checkout is
# restarted on its own (which-build.py decides); -Restart forces it. Before compose brings the
# containers back, Stop-NativeStack hands the ports over, so the two shapes never fight for :8080.
$nativeServicePort = 8080
$nativeRunnerPort = 8090
$nativeOllamaPort = 11434
$nativeLogDir = Join-Path $rootDir "evaluation"
$pidFile = Join-Path $rootDir "data\native\pids.json"

function Read-DotEnv {
    # Compose hands the container every KEY=VALUE from .env; natively nothing does, so this does.
    $values = @{}
    $envPath = Join-Path $rootDir ".env"
    if (-not (Test-Path $envPath)) { return $values }
    foreach ($line in Get-Content $envPath) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#") -or -not $trimmed.Contains("=")) { continue }
        $idx = $trimmed.IndexOf("=")
        $key = $trimmed.Substring(0, $idx).Trim()
        $val = $trimmed.Substring($idx + 1).Trim().Trim('"')
        if ($key) { $values[$key] = $val }
    }
    return $values
}

function Test-Http {
    param([string]$Url, [int]$TimeoutSec = 5)
    try {
        $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec $TimeoutSec
        return ($r.StatusCode -ge 200 -and $r.StatusCode -lt 300)
    } catch { return $false }
}

function Wait-Http {
    param([string]$Url, [int]$Seconds, [string]$Label)
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-Http -Url $Url) { return $true }
        Start-Sleep -Seconds 2
    }
    Write-Host "[warn] $Label did not answer at $Url within ${Seconds}s"
    return $false
}

function Get-NativeOllama {
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($p in @(
        (Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"),
        (Join-Path $env:ProgramFiles "Ollama\ollama.exe"))) {
        if (Test-Path $p) { return $p }
    }
    return $null
}

function Ensure-NativeLlm {
    # 11fh: after compose has moved the container's Ollama off 11434, this PC's own answers there, with the model.
    if (-not $script:nativeLlm) { return }
    if (-not (Test-Http -Url "http://127.0.0.1:11434/api/version" -TimeoutSec 3)) {
        Start-Hidden -Exe $script:nativeLlm -Arguments @("serve") -Environment @{ "OLLAMA_HOST" = "127.0.0.1:11434" } -LogName "native-ollama" -WorkDir $rootDir
        if (-not (Wait-Http -Url "http://127.0.0.1:11434/api/version" -Seconds 60 -Label "native ollama")) { return }
    }
    $model = Get-EnvValueFromFile -Key "OLLAMA_MODEL" -Default "gemma4"
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"      # a line on ollama's stderr is not a failure here
    try {
        $listed = @(& $script:nativeLlm list 2>$null | Select-Object -Skip 1 | ForEach-Object { ($_ -split '\s+')[0] })
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    if (-not ($listed -contains $model -or $listed -contains "$($model):latest")) {
        Write-Host "[llm] pulling $model into this PC's Ollama in the background (log: evaluation\native-ollama-pull.log)"
        Start-Hidden -Exe $script:nativeLlm -Arguments @("pull", $model) -Environment @{} -LogName "native-ollama-pull" -WorkDir $rootDir
    }
}

function Start-Hidden {
    param([string]$Exe, [string[]]$Arguments, [hashtable]$Environment, [string]$LogName, [string]$WorkDir)
    $out = Join-Path $nativeLogDir "$LogName.log"
    $err = Join-Path $nativeLogDir "$LogName.err.log"
    # The child inherits this process's environment; set the overrides on it first.
    $saved = @{}
    foreach ($k in $Environment.Keys) {
        $saved[$k] = [Environment]::GetEnvironmentVariable($k, "Process")
        [Environment]::SetEnvironmentVariable($k, [string]$Environment[$k], "Process")
    }
    try {
        $proc = Start-Process -FilePath $Exe -ArgumentList $Arguments -WorkingDirectory $WorkDir `
            -WindowStyle Hidden -RedirectStandardOutput $out -RedirectStandardError $err -PassThru
    } finally {
        foreach ($k in $saved.Keys) {
            [Environment]::SetEnvironmentVariable($k, $saved[$k], "Process")
        }
    }
    Record-NativePid -Name $LogName -Process $proc -Exe $Exe
}

function Read-NativePids {
    if (-not (Test-Path $pidFile)) { return @{} }
    try {
        $table = @{}
        $obj = Get-Content $pidFile -Raw | ConvertFrom-Json
        foreach ($prop in $obj.PSObject.Properties) { $table[$prop.Name] = $prop.Value }
        return $table
    } catch { return @{} }
}

function Record-NativePid {
    param([string]$Name, $Process, [string]$Exe)
    if (-not $Process) { return }
    $table = Read-NativePids
    $table[$Name] = @{ pid = $Process.Id; exe = $Exe; started = (Get-Date).ToString("o") }
    ($table | ConvertTo-Json) | Set-Content -Path $pidFile -Encoding UTF8
}

function Stop-NativeChild {
    # Stops the child recorded under $Name -- and only if the pid still belongs to the exe that
    # was recorded, so a pid Windows has since handed to something else is left alone.
    param([string]$Name, [string]$Url, [int]$Port, [string]$Exe, [switch]$Quiet)
    $table = Read-NativePids
    if ($table.ContainsKey($Name)) {
        $entry = $table[$Name]
    } else {
        # No record (started by a launcher older than 11bq, or the file was lost). The listener on
        # the port is the process to stop -- but only when it IS our venv's python; anything else
        # holding the port is somebody else's and is left alone with a warning.
        $entry = $null
        $listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($listener) {
            $owner = Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue
            if ($owner -and $owner.Path -eq $Exe) {
                $entry = @{ pid = $owner.Id; exe = $Exe }
                Write-Host "[info] $Name has no recorded pid; :$Port is held by our venv python (pid $($owner.Id))"
            } elseif ($owner -and -not $Quiet) {
                Write-Host "[warn] :$Port is held by $($owner.Path) (pid $($owner.Id)), not $Exe -- leaving it"
            }
        }
        if (-not $entry) { return $false }
    }
    $proc = Get-Process -Id $entry.pid -ErrorAction SilentlyContinue
    if (-not $proc) {
        Write-Host "[info] $Name (pid $($entry.pid)) is already gone"
    } elseif ($proc.Path -and ($proc.Path -ne $entry.exe)) {
        Write-Host "[warn] pid $($entry.pid) is now $($proc.Path), not $($entry.exe) -- not stopping it"
        return $false
    } else {
        Write-Host "[step] stopping $Name (pid $($entry.pid))"
        Stop-Process -Id $entry.pid -Force -ErrorAction SilentlyContinue
        $proc.WaitForExit(15000) | Out-Null
    }
    if ($table.ContainsKey($Name)) {
        $table.Remove($Name)
        ($table | ConvertTo-Json) | Set-Content -Path $pidFile -Encoding UTF8
    }
    # The port has to be free before a replacement can bind it.
    $deadline = (Get-Date).AddSeconds(15)
    while ((Get-Date) -lt $deadline -and (Test-Http -Url $Url -TimeoutSec 2)) { Start-Sleep -Milliseconds 500 }
    return $true
}

function Test-NativeServiceStale {
    # Exit 1 from which-build.py means "answering, but not this checkout". 0 = current, 2 = down.
    param([string]$Python, [string]$Url)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Python (Join-Path $scriptDir "which-build.py") --url $Url | Out-Null
        return ($LASTEXITCODE -eq 1)
    } finally {
        $ErrorActionPreference = $previous
    }
}

# --------------------------------------------------------------------------- preflight
function Find-BasePython {
    # 10bc PU3 part 2b (install.py's new_venv_base, PU1c): OpenFist's own interpreter first -- the base of the environment
    # the agent pointer names -- so a venv built here is on the minor the host lock is for; then the PC's Python.
    # PU5 part 3: between the two, the rest of the one ladder (scripts\pyruntime.py choose --no-heal: runtime.json's
    # previous, any environment under envs\ that starts, newest first; the PC's python only at or above the floor), the
    # base of the environment it names; it builds nothing. Keep start-stack.sh's find_base_python identical.
    $pointer = Join-Path $rootDir ".openfist-python\agent-python.txt"
    if (Test-Path -LiteralPath $pointer) {
        $named = "$(Get-Content -LiteralPath $pointer -TotalCount 1)".Trim()
        if ($named -and (Test-Path -LiteralPath $named)) {
            $own = ""
            try { $own = ("" + (& $named -c "import sys; print(sys._base_executable)" 2>$null)).Trim() } catch { $own = "" }
            if ($own -and (Test-Path -LiteralPath $own)) { return $own }
        }
    }
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"   # a Python's stderr is not a failure here
    try {
        $chosenMark = "=== openfist python chosen: "
        foreach ($launcher in @("python", "python3")) {
            $cmd = Get-Command $launcher -ErrorAction SilentlyContinue
            if (-not $cmd) { continue }
            $chosen = ""
            try {
                foreach ($ln in @(& $cmd.Source -B (Join-Path $rootDir "scripts\pyruntime.py") choose --no-heal 2>$null | ForEach-Object { "$_" })) {
                    if ($ln.StartsWith($chosenMark)) { $chosen = $ln.Substring($chosenMark.Length).Trim() }
                }
            } catch { $chosen = "" }
            if ($chosen -and (Test-Path -LiteralPath $chosen)) {
                $own = ""
                try { $own = ("" + (& $chosen -c "import sys; print(sys._base_executable)" 2>$null)).Trim() } catch { $own = "" }
                if ($own -and (Test-Path -LiteralPath $own)) { return $own }
            }
            if ($chosen) { break }
        }
    } finally {
        $ErrorActionPreference = $previous
    }
    foreach ($name in @("python", "python3")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) {
            # The Microsoft Store alias answers to "python" and runs nothing; a real one prints a version.
            $v = & $cmd.Source -c "import sys; print(sys.version_info[0])" 2>$null
            if ($v -eq "3") { return $cmd.Source }
        }
    }
    $pyenv = Join-Path $env:USERPROFILE ".pyenv\pyenv-win\versions"
    if (Test-Path $pyenv) {
        $latest = Get-ChildItem $pyenv -Directory | Sort-Object Name -Descending | Select-Object -First 1
        if ($latest) {
            $candidate = Join-Path $latest.FullName "python.exe"
            if (Test-Path $candidate) { return $candidate }
        }
    }
    return $null
}

function Get-LockArgs {
    # 10bc PU3 part 2b: `-c locks\host-py<minor>.txt` for this Python's minor when that lock exists (it covers the service's
    # and the runner's requirements: scripts\pylocks.py's "host"), so a venv built here gets the versions the suite proved;
    # none for another minor (as written). Keep start-stack.sh's lock_for identical.
    param([string]$Python)
    $minor = ""
    try { $minor = ("" + (& $Python -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null)).Trim() } catch { $minor = "" }
    $lock = Join-Path $rootDir "locks\host-py$minor.txt"
    if ($minor -and (Test-Path -LiteralPath $lock)) { return @("-c", $lock) }
    return @()
}

# PU5 part 4b: the oldest Python the service's and the runner's code may run on (tests\test_py39_compat.py's FLOORS, their
# images' Python). start-stack.sh's NATIVE_FLOOR and install.py's NATIVE_FLOOR are the same (tests\test_pu5_native_floor.py).
$nativeFloor = "3.11"

function Get-PythonMinor {
    # "M.N" as the Python given says it; "" when it does not answer (a venv whose base is gone). Keep start-stack.sh's
    # python_minor identical.
    param([string]$Python)
    $m = ""
    try { $m = ("" + (& $Python -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null)).Trim() } catch { $m = "" }
    return $m
}

function Test-NativeFloor {
    # True when "M.N" is at or above $nativeFloor. Keep start-stack.sh's at_native_floor identical.
    param([string]$Minor)
    if ($Minor -notmatch '^\d+\.\d+$') { return $false }
    return ([version]$Minor -ge [version]$nativeFloor)
}

function Ensure-NativeVenv {
    param([string]$VenvDir, [string]$Requirements, [string]$Label)
    # PU5 part 4b: a venv below its code's floor (or whose Python does not answer) is never started: where OpenFist's own
    # Python is installed the door's scripts\pyvenvs.py makes it again on it (the old one kept a week in
    # .openfist-python\kept\, put back on red); elsewhere it is set aside there and made new from a base at or above the
    # floor, or refused with why (the old one stays). Keep start-stack.sh's ensure_native_venv and install.py's
    # new_venv_base(floor=) the same.
    $py = Join-Path $VenvDir "Scripts\python.exe"
    $have = ""
    if (Test-Path $py) {
        $have = Get-PythonMinor -Python $py
        if (Test-NativeFloor -Minor $have) { return $py }
        $said = if ($have) { $have } else { "that does not answer" }
        Write-Host "[step] $Label venv is on Python $said, below its code's ${nativeFloor}: making it again"
        if (Test-Path -LiteralPath (Join-Path $rootDir ".openfist-python\runtime.json")) {
            foreach ($launcher in @("python", "python3")) {
                $cmd = Get-Command $launcher -ErrorAction SilentlyContinue
                if (-not $cmd) { continue }
                & $cmd.Source -B (Join-Path $rootDir "scripts\pyruntime.py") run (Join-Path $rootDir "scripts\pyvenvs.py") move --venv (Split-Path -Leaf $VenvDir) 2>&1 | ForEach-Object { Write-Host "$_" }
                break
            }
            if ((Test-Path $py) -and (Test-NativeFloor -Minor (Get-PythonMinor -Python $py))) { return $py }
            Write-Host "[FAIL] $Label venv was not made again (python scripts\pyruntime.py run scripts\pyvenvs.py status says why)" -ForegroundColor Red
            return $null
        }
    }
    # 11bo: install.py builds these ahead of time so the fallback is ready before it is needed.
    # But "you pulled and did not re-run the installer" is exactly the day the fallback is
    # needed, so build them here too -- once, out loud -- rather than refuse.
    $base = Find-BasePython
    if (-not $base) {
        Write-Host "[FAIL] $Label venv is missing and no Python 3 was found to build it" -ForegroundColor Red
        return $null
    }
    if (-not (Test-NativeFloor -Minor (Get-PythonMinor -Python $base))) {
        Write-Host "[FAIL] $Label venv needs Python $nativeFloor or newer; the one found ($base) is not: run the installer (python scripts\install.py), which installs OpenFist's own Python" -ForegroundColor Red
        return $null
    }
    if (Test-Path $py) {
        $tag = if ($have) { $have } else { "unknown" }
        $aside = Join-Path $rootDir (".openfist-python\kept\" + (Split-Path -Leaf $VenvDir).TrimStart('.') + "-$tag-" + (Get-Date).ToUniversalTime().ToString("yyyyMMdd'T'HHmmss'Z'"))
        try {
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $aside) | Out-Null
            Move-Item -LiteralPath $VenvDir -Destination $aside -ErrorAction Stop
        } catch {
            Write-Host "[FAIL] $Label venv could not be set aside (a program may run from it): $VenvDir" -ForegroundColor Red
            return $null
        }
        Write-Host "[step] the old $Label venv is kept in $aside"
    }
    Write-Host "[step] building $Label venv (first time only; ~1-2 min): $VenvDir"
    & $base -m venv $VenvDir
    if (-not (Test-Path $py)) {
        Write-Host "[FAIL] could not create $VenvDir" -ForegroundColor Red
        return $null
    }
    if (Test-Path $Requirements) {
        & $py -m pip install --quiet --upgrade pip 2>$null | Out-Null
        $lockArgs = @(Get-LockArgs -Python $py)
        & $py -m pip install --quiet -r $Requirements @lockArgs
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[FAIL] pip install failed for $Label -- see the output above" -ForegroundColor Red
            return $null
        }
    }
    return $py
}

function Report-OpenAddress {
    # 11fi: the address printed is the one a browser opens, checked the way a browser opens it. A browser tries every
    # address "localhost" has (::1 first) and stops at the first that accepts the connection, so 127.0.0.1 answering
    # (which-build's check) does not mean http://localhost opens. browser-address.py says which address does.
    param([int]$Port = 8080)
    $url = "http://localhost:$Port"
    $py = Join-Path $rootDir ".venv-service\Scripts\python.exe"
    if (-not (Test-Path $py)) { $py = "python" }
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = @(& $py (Join-Path $scriptDir "browser-address.py") --url $url 2>&1 | ForEach-Object { "$_" })
        $rc = $LASTEXITCODE
        $use = $out | Where-Object { $_ -like "USE *" } | Select-Object -Last 1
        if ($rc -eq 3 -and $use) {
            $out | Where-Object { $_ -notlike "USE *" } | ForEach-Object { Write-Host "[warn] $_" -ForegroundColor Yellow }
            $url = $use.Substring(4)
        }
    } catch {
        # no python, or it failed: the plain address, as before
    } finally {
        $ErrorActionPreference = $previous
    }
    Write-Host "[info] Open Fist: $url"
}

function Report-BuildVerdict {
    # 11bq: "is what is answering the code I just started?" is answered HERE, at the end of the
    # one command, so nobody has to remember a second one. which-build.py compares the running
    # /health fingerprint with this checkout; waits briefly for the service to answer.
    $py = Join-Path $rootDir ".venv-service\Scripts\python.exe"
    if (-not (Test-Path $py)) { $py = "python" }
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        # 11fe: a first start on a CPU-only machine can take minutes to answer, so wait up to 3 minutes with a patient
        # probe; "not answering yet" (exit 2) is said as that, not as a mismatch.
        $deadline = (Get-Date).AddSeconds(180)
        while ((Get-Date) -lt $deadline -and -not (Test-Http -Url "http://127.0.0.1:$nativeServicePort/health" -TimeoutSec 10)) { Start-Sleep -Seconds 3 }
        Write-Host ""
        & $py (Join-Path $scriptDir "which-build.py") --url "http://127.0.0.1:$nativeServicePort"
        if ($LASTEXITCODE -eq 2) { Write-Host "[warn] the service is not answering /health yet (still starting?) -- check again in a minute: python scripts\which-build.py" -ForegroundColor Yellow }
        elseif ($LASTEXITCODE -ne 0) { Write-Host "[warn] the running build does not match this checkout -- see above" -ForegroundColor Yellow }
    } catch {
        Write-Host "[warn] could not run which-build.py: $($_.Exception.Message)" -ForegroundColor Yellow
    } finally {
        $ErrorActionPreference = $previous
    }
}

function Stop-NativeStack {
    # Hands the ports back. Ollama stays -- the container llm binds its own port and a native
    # Ollama with models loaded is worth keeping warm for the next fallback. -Quiet: a port held
    # by something that is not ours (docker-proxy, on a normal day) is not worth a warning.
    param([switch]$Quiet)
    $svcExe = Join-Path $rootDir ".venv-service\Scripts\python.exe"
    $runExe = Join-Path $rootDir ".venv-runner\Scripts\python.exe"
    $stoppedService = Stop-NativeChild -Name "native-service" -Url "http://127.0.0.1:$nativeServicePort/health" -Port $nativeServicePort -Exe $svcExe -Quiet:$Quiet
    $stoppedRunner = Stop-NativeChild -Name "native-runner" -Url "http://127.0.0.1:$nativeRunnerPort/health" -Port $nativeRunnerPort -Exe $runExe -Quiet:$Quiet
    return ($stoppedService -or $stoppedRunner)
}

function Start-NativeStack {
    param([string]$Because, [switch]$Restart)
    $ServicePort = $nativeServicePort
    $RunnerPort = $nativeRunnerPort
    $OllamaPort = $nativeOllamaPort
    $HealthTimeoutSeconds = 90
    $logDir = $nativeLogDir
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $rootDir "data\native") | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $rootDir "workspace") | Out-Null
    Write-Host ""
    Write-Host "[fallback] $Because" -ForegroundColor Yellow
    Write-Host "[fallback] Starting OpenFist in NATIVE mode (no containers)." -ForegroundColor Yellow

    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"      # native commands (pip, python) write progress to stderr
    try {
        $servicePy = Ensure-NativeVenv -VenvDir (Join-Path $rootDir ".venv-service") -Requirements (Join-Path $rootDir "openfist-service\requirements.txt") -Label "service"
        $runnerPy = Ensure-NativeVenv -VenvDir (Join-Path $rootDir ".venv-runner") -Requirements (Join-Path $rootDir "openfist-runner\requirements.txt") -Label "runner"
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    if (-not $servicePy -or -not $runnerPy) {
        Write-Host "[FAIL] native fallback is not installed" -ForegroundColor Red
        return $false
    }

    $dotenv = Read-DotEnv
    $baseEnv = @{}
    foreach ($k in $dotenv.Keys) { $baseEnv[$k] = $dotenv[$k] }

    Write-Host ""
    Write-Host "==== OpenFist NATIVE mode (no Docker) ====" -ForegroundColor Yellow
    Write-Host "  runner executes on this machine, not in a sandbox" -ForegroundColor Yellow
    Write-Host "  memory: data\native\openfist.db (separate from the container volume)" -ForegroundColor Yellow

    # --------------------------------------------------------------------------- ollama
    $ollamaUrl = "http://127.0.0.1:$OllamaPort"
    if (Test-Http -Url "$ollamaUrl/api/tags") {
        Write-Host "[ ok ] native ollama already answering on :$OllamaPort"
    } else {
        $ollama = Get-NativeOllama
        if ($ollama) {
            Write-Host "[step] starting native ollama ($ollama)"
            Start-Hidden -Exe $ollama -Arguments @("serve") -Environment @{ "OLLAMA_HOST" = "127.0.0.1:$OllamaPort" } -LogName "native-ollama" -WorkDir $rootDir
            Wait-Http -Url "$ollamaUrl/api/tags" -Seconds 60 -Label "native ollama" | Out-Null
        } else {
            Write-Host "[warn] no native Ollama found. The service will start with no model behind it;" -ForegroundColor Yellow
            Write-Host "       install Ollama for Windows to make the LLM survive Docker being down." -ForegroundColor Yellow
        }
    }

    # --------------------------------------------------------------------------- restart?
    # 11bq. A native service that is up but running yesterday's code must be replaceable without a
    # reboot and without anyone counting processes: -Restart says so; otherwise which-build.py is
    # asked and a stale build is restarted on its own. Ollama is never restarted
    # here -- it is not this repo's code and re-loading models costs a minute for nothing.
    $serviceUrl = "http://127.0.0.1:$ServicePort"
    if (Test-Http -Url "$serviceUrl/health") {
        $why = $null
        if ($Restart) { $why = "-Restart was requested" }
        elseif (Test-NativeServiceStale -Python $servicePy -Url $serviceUrl) {
            $why = "the running service is not the code in this checkout"
        }
        if ($why) {
            Write-Host "[step] restarting the native service and runner: $why"
            Stop-NativeChild -Name "native-service" -Url "$serviceUrl/health" -Port $ServicePort -Exe $servicePy | Out-Null
            Stop-NativeChild -Name "native-runner" -Url "http://127.0.0.1:$RunnerPort/health" -Port $RunnerPort -Exe $runnerPy | Out-Null
        }
    }

    # --------------------------------------------------------------------------- runner
    if (Test-Http -Url "http://127.0.0.1:$RunnerPort/health") {
        Write-Host "[ ok ] runner already answering on :$RunnerPort"
    } else {
        Write-Host "[step] starting the native runner on :$RunnerPort"
        $runnerEnv = $baseEnv.Clone()
        $runnerEnv["RUNNER_HOST"] = "127.0.0.1"
        $runnerEnv["RUNNER_PORT"] = "$RunnerPort"
        $runnerEnv["WORKSPACE_ROOT"] = (Join-Path $rootDir "workspace")
        $runnerEnv["OPENFIST_HOST_CONTROL_URL"] = "http://127.0.0.1:8091"
        $runnerEnv["OPENFIST_RUNTIME_MODE"] = "native"
        $runnerEnv["PYTHONUNBUFFERED"] = "1"
        Start-Hidden -Exe $runnerPy -Arguments @("runner_main.py") -Environment $runnerEnv -LogName "native-runner" -WorkDir (Join-Path $rootDir "openfist-runner")
        Wait-Http -Url "http://127.0.0.1:$RunnerPort/health" -Seconds 45 -Label "native runner" | Out-Null
    }

    # --------------------------------------------------------------------------- service
    if (Test-Http -Url "http://127.0.0.1:$ServicePort/health") {
        Write-Host "[ ok ] service already answering on :$ServicePort"
    } else {
        Write-Host "[step] starting the native service on :$ServicePort"
        $serviceEnv = $baseEnv.Clone()
        $serviceEnv["OPENFIST_HOST"] = "127.0.0.1"
        $serviceEnv["OPENFIST_PORT"] = "$ServicePort"
        $serviceEnv["OPENFIST_LLM_API"] = $ollamaUrl
        $serviceEnv["OPENFIST_LLM_API_FALLBACKS"] = ""
        $serviceEnv["OPENFIST_TOOL_RUNNER_URL"] = "http://127.0.0.1:$RunnerPort"
        $serviceEnv["OPENFIST_HOST_CONTROL_URL"] = "http://127.0.0.1:8091"
        $serviceEnv["OPENFIST_ENV_FILE"] = (Join-Path $rootDir ".env")
        $serviceEnv["OPENFIST_MEMORY_DB"] = (Join-Path $rootDir "data\native\openfist.db")
        $serviceEnv["OPENFIST_RUNTIME_MODE"] = "native"
        # What compose bind-mounts under /app, given by its repo path instead. Without these the
        # native service would start with no skills, no capability manifests and no model catalog --
        # up, and quietly missing most of what it knows how to do.
        $serviceEnv["OPENFIST_CAPABILITY_DIR"] = (Join-Path $rootDir "capabilities")
        $serviceEnv["OPENFIST_CAPABILITY_REPO_ROOT"] = $rootDir
        $serviceEnv["OPENFIST_SKILL_PACK_DIR"] = (Join-Path $rootDir "skill-packs")
        $serviceEnv["OPENFIST_MODEL_CATALOG"] = (Join-Path $rootDir "model-catalog.json")
        $serviceEnv["OPENFIST_TLS_CA_FILE"] = (Join-Path $rootDir "tls\data\caddy\pki\authorities\local\root.crt")
        $serviceEnv["PYTHONUNBUFFERED"] = "1"
        Start-Hidden -Exe $servicePy -Arguments @("openfist_main.py") -Environment $serviceEnv -LogName "native-service" -WorkDir (Join-Path $rootDir "openfist-service")
        if (-not (Wait-Http -Url "http://127.0.0.1:$ServicePort/health" -Seconds $HealthTimeoutSeconds -Label "native service")) {
            Write-Host "[FAIL] see evaluation\native-service.err.log" -ForegroundColor Red
            return $false
        }
    }

    Write-Host ""
    Write-Host "[ ok ] OpenFist is up in NATIVE mode." -ForegroundColor Green
    Write-Host "       /health reports runtime_mode=native. When Docker is back, start-stack.ps1 returns to containers." -ForegroundColor Green
    Report-BuildVerdict
    Report-OpenAddress -Port $ServicePort
    return $true
}
# =============================================================================== end native shape

function Collect-RancherDiagnostics {
    # 11bm: when this script gives up on Docker, it leaves the EVIDENCE where it can be read instead
    # of a hint to go and click on things. The Rancher Desktop logs live under %LOCALAPPDATA%, which
    # nothing outside this machine can see; copying them into the repo's gitignored _diag\ folder
    # is what lets the next step be "read the log" rather than "guess again".
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $diagDir = Join-Path $rootDir "_diag\rancher-$stamp"
    # 11bo: native commands here write to stderr on perfectly good days (wsl prints status there).
    # Under Stop that would throw into the catch below and leave EMPTY diagnostics -- the one
    # outcome worse than none, because it looks like evidence.
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        New-Item -ItemType Directory -Force -Path $diagDir | Out-Null
        $rdLogs = Join-Path $env:LOCALAPPDATA "rancher-desktop\logs"
        if (Test-Path $rdLogs) {
            Copy-Item -Path (Join-Path $rdLogs "*.log") -Destination $diagDir -Force -ErrorAction SilentlyContinue
        }
        try { & wsl.exe -l -v 2>&1 | Out-File -FilePath (Join-Path $diagDir "wsl-list.txt") -Encoding utf8 } catch { }
        try { & wsl.exe --status 2>&1 | Out-File -FilePath (Join-Path $diagDir "wsl-status.txt") -Encoding utf8 } catch { }
        $rd = Get-RdctlPath
        if ($rd) {
            try { & $rd list-settings 2>&1 | Out-File -FilePath (Join-Path $diagDir "rdctl-settings.json") -Encoding utf8 } catch { }
        }
        Get-Process -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match "Rancher|docker|wsl|vmmem|vmcompute" } |
            Select-Object Id, Name, StartTime |
            Out-File -FilePath (Join-Path $diagDir "processes.txt") -Encoding utf8
        Write-Host "[diag] Rancher Desktop logs and WSL state copied to $diagDir" -ForegroundColor Yellow
        return $diagDir
    } catch {
        Write-Host "[warn] Could not collect diagnostics: $($_.Exception.Message)"
        return $null
    } finally {
        $ErrorActionPreference = $previousPreference
    }
}

# 2026-09-24: `& rdctl start` handed rdctl OUR stdout, and rdctl launches Rancher Desktop, which lives
# on holding it. Anything piping start-stack (the detached deploy log, Tee-Object) then waited forever
# for a pipe Rancher never closes -- and `& rdctl start | Out-Null` could hang this script itself.
# rdctl now writes to files and we wait for rdctl alone (proven: 11.3 s blocked vs 0.4 s).
# start-stack.sh already sends rdctl to /dev/null; this is the .ps1 catching up.
$script:RdctlStartArgs = @("start", "--kubernetes.enabled=false", "--container-engine.name=moby",
                           "--application.start-in-background", "--no-modal-dialogs")

function Invoke-RdctlDetached {
    param([string]$RdctlPath, [string[]]$Arguments, [int]$TimeoutSeconds = 120)
    $out = Join-Path $env:TEMP "openfist-rdctl.out.log"
    $err = Join-Path $env:TEMP "openfist-rdctl.err.log"
    try {
        $proc = Start-Process -FilePath $RdctlPath -ArgumentList $Arguments -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput $out -RedirectStandardError $err
    } catch {
        Write-Host "[warn] rdctl could not be started: $($_.Exception.Message)"
        return 1
    }
    $null = $proc.Handle   # Windows PowerShell reports ExitCode only if the handle was taken while it ran
    if (-not $proc.WaitForExit($TimeoutSeconds * 1000)) {
        Write-Host "[warn] rdctl did not return within ${TimeoutSeconds}s; waiting on the engine instead."
        return 1
    }
    return [int]$proc.ExitCode
}

function Restart-RancherEngine {
    param([string]$RdctlPath, [switch]$ResetWsl)
    # 11bm: `rdctl start` answering "no changes necessary" while \\.\pipe\docker_engine never
    # appears means Rancher Desktop BELIEVES it is up and is not: its GUI processes are alive and
    # its moby engine is not serving. A wedged Rancher needs a hard restart.
    #
    # 11bo: rdctl writes its "About to launch ..." INFO line to STDERR. Merging streams (2>&1)
    # under $ErrorActionPreference = "Stop" turns that into a thrown NativeCommandError, so the
    # first version of this reported "[warn] rdctl start failed" on every SUCCESSFUL launch. The
    # streams are not merged now, and success is the exit code, exactly as the first start does.
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if ($ResetWsl) {
            Write-Host "[warn] Still no engine after a Rancher restart; resetting WSL (wsl --shutdown) and starting Rancher again..."
            & wsl.exe --shutdown 2>$null | Out-Null
            Start-Sleep -Seconds 8
        } else {
            Write-Host "[warn] Rancher Desktop reports started but its engine never answered; restarting it (rdctl shutdown / start)..."
            & $RdctlPath shutdown 2>$null | Out-Null
            Start-Sleep -Seconds 5
        }
        $code = Invoke-RdctlDetached -RdctlPath $RdctlPath -Arguments $script:RdctlStartArgs
        if ($code -ne 0) {
            Write-Host "[warn] rdctl start exited with code $code."
        }
    } finally {
        $ErrorActionPreference = $previousPreference
    }
}

function Wait-ForDockerDaemon {
    param(
        [int]$TimeoutSeconds = 180,
        [int]$StatusEverySeconds = 10,
        [string]$Label = "wait"
    )

    $stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
    $nextStatusAt = 0
    $lastErrorText = ""

    while ($stopwatch.Elapsed.TotalSeconds -lt $TimeoutSeconds) {
        $probeOutput = ""
        $probeExitCode = $null

        try {
            $originalErrorActionPreference = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
                # Use `docker version` as the readiness probe. `docker info` can emit
                # benign warnings (for example "No swap limit support") that should not
                # be treated as a daemon-not-ready failure.
                $probeItems = @(docker version --format "{{.Server.Version}}" 2>&1)
                $probeExitCode = $LASTEXITCODE
                $probeOutput = ($probeItems | ForEach-Object { "$_" } | Out-String).Trim()
            } finally {
                $ErrorActionPreference = $originalErrorActionPreference
            }
        } catch {
            $probeOutput = $_.Exception.Message
        }

        if (-not [string]::IsNullOrWhiteSpace($probeOutput)) {
            $lastErrorText = $probeOutput
        }

        $normalizedProbe = ($probeOutput -replace "\s+", " ").Trim()
        if ($normalizedProbe -match "permission denied while trying to connect to the docker API at npipe:/{0,}./pipe/docker_engine" -or
            $normalizedProbe -match "Access is denied") {
            return @{
                Ready = $false
                Fatal = $true
                Reason = "permission-denied-pipe"
                LastError = $probeOutput
            }
        }

        if ($probeExitCode -eq 0) {
            return @{
                Ready = $true
                Fatal = $false
                Reason = "ready"
                LastError = ""
            }
        }

        $elapsed = [int][Math]::Floor($stopwatch.Elapsed.TotalSeconds)
        if ($elapsed -ge $nextStatusAt) {
            Write-Host "[$Label] Docker daemon not ready yet (${elapsed}s/${TimeoutSeconds}s)..."
            $nextStatusAt = $elapsed + $StatusEverySeconds
        }

        Start-Sleep -Seconds 2
    }

    return @{
        Ready = $false
        Fatal = $false
        Reason = "timeout"
        LastError = $lastErrorText
    }
}

function Write-DockerNpipePermissionGuidance {
    param(
        [string]$ProbeMessage
    )

    Write-Host "[diag] Docker daemon appears to be running, but this shell is blocked from \\.\pipe\docker_engine (permission denied)." -ForegroundColor Yellow
    if (-not [string]::IsNullOrWhiteSpace($ProbeMessage)) {
        Write-Host "[diag] docker probe error: $ProbeMessage"
    }

    Write-Host "[next] Quit Rancher Desktop from the tray, then relaunch it as your normal (non-admin) user."
    Write-Host "[next] If Rancher Desktop always opens elevated, disable 'Run this program as administrator' in Rancher Desktop.exe compatibility settings."
    if (-not (Test-IsAdministrator)) {
        Write-Host "[next] To retry elevated from this shell, run:"
        Write-Host "       $rerunAsAdminCommand"
    } else {
        Write-Host "[next] This shell is already elevated; ensure Rancher Desktop is relaunched and fully initialized."
    }
    Write-Host "[next] Then run: $rerunCommand"
}

$rdctlPath = Get-RdctlPath

Ensure-EnvSettings
Ensure-StackSecrets
Ensure-DockerCliAvailable
Reset-PotentiallyConflictingDockerEnv
Try-UseRancherDesktopContext
Assert-Wsl2Prerequisites

if ($Native) {
    # 11bn: chosen deliberately. Docker is not consulted at all.
    Ensure-HostControlAgent
    if (-not (Start-NativeStack -Because "-Native was requested" -Restart:$Restart)) { throw "native stack did not start" }
    exit 0
}

Write-Host "[step] Validating Docker daemon availability..."

$initialCheck = Wait-ForDockerDaemon -TimeoutSeconds $InitialCheckSeconds -Label "check"
if (-not $initialCheck.Ready) {
    if ($initialCheck.Fatal -and $initialCheck.Reason -eq "permission-denied-pipe") {
        Write-DockerNpipePermissionGuidance -ProbeMessage $initialCheck.LastError
        throw "Docker daemon is reachable, but access to \\.\pipe\docker_engine is denied for this shell."
    }

    if ($NoAutoStart) {
        throw "Docker daemon is unavailable and -NoAutoStart was specified. Start Rancher Desktop manually, then re-run with -NoAutoStart, or run this script without -NoAutoStart to auto-start Rancher Desktop."
    }

    Write-Host "[warn] Docker daemon is not reachable. Attempting to start Rancher Desktop..."

    if ($rdctlPath) {
        $rdctlStartSucceeded = $false

        try {
            $code = Invoke-RdctlDetached -RdctlPath $rdctlPath -Arguments $script:RdctlStartArgs
            if ($code -eq 0) {
                $rdctlStartSucceeded = $true
            } else {
                Write-Host "[warn] rdctl start exited with code $code."
            }
        } catch {
            Write-Host "[warn] rdctl start failed: $($_.Exception.Message)"
        }

        if (-not $rdctlStartSucceeded) {
            $rdExe = Get-RancherDesktopExePath
            if ($rdExe) {
                Write-Host "[warn] Falling back to launching Rancher Desktop GUI directly..."
                Start-Process -FilePath $rdExe | Out-Null
            }
        }
    } else {
        $rdExe = Get-RancherDesktopExePath
        if ($rdExe) {
            Start-Process -FilePath $rdExe | Out-Null
        } else {
            throw "Docker daemon is unavailable, and Rancher Desktop executables were not found. Start Rancher Desktop manually, then retry."
        }
    }

    Try-UseRancherDesktopContext

    Write-Host "[step] Waiting for Rancher Desktop Docker daemon to become ready..."
    $startupCheck = Wait-ForDockerDaemon -TimeoutSeconds $DaemonTimeoutSeconds -Label "startup"

    # 11bo: fail over FIRST, recover Docker after. The first version of this ran the whole Rancher
    # restart ladder -- three full daemon waits, nine minutes -- before it would consider the
    # native stack. That is backwards: the native stack takes ~30 s to come up and IS OpenFist
    # working. So when the first wait fails, native starts now, this run stops touching Docker
    # (compose coming up under a native :8080 would only collide), the Rancher logs are copied
    # for reading, and the next start-stack.ps1 returns to containers when they are healthy.
    if (-not $startupCheck.Ready -and -not $startupCheck.Fatal -and -not $NoNativeFallback) {
        $diagDir = Collect-RancherDiagnostics
        Ensure-HostControlAgent
        if (Start-NativeStack -Because "Docker daemon did not answer within ${DaemonTimeoutSeconds}s" -Restart:$Restart) {
            if ($diagDir) { Write-Host "[next] Rancher Desktop's logs from this failure are in: $diagDir" -ForegroundColor Yellow }
            Write-Host "[next] OpenFist is up natively. Fix Docker when convenient; re-run this script to return to containers." -ForegroundColor Yellow
            exit 0
        }
        Write-Host "[warn] the native fallback did not start -- see evaluation\native-*.log; trying to recover Docker instead." -ForegroundColor Yellow
    }

    # 11bm: two rungs before giving up, SHORT ones -- a restarted engine that is coming back
    # appears within a minute; one that has not is not coming. A permission-denied pipe is a
    # different problem (handled below) and must not be restarted through.
    $rungTimeout = [Math]::Min(60, $DaemonTimeoutSeconds)
    if (-not $startupCheck.Ready -and -not $startupCheck.Fatal -and $rdctlPath) {
        Restart-RancherEngine -RdctlPath $rdctlPath
        Try-UseRancherDesktopContext
        $startupCheck = Wait-ForDockerDaemon -TimeoutSeconds $rungTimeout -Label "restart"
    }
    if (-not $startupCheck.Ready -and -not $startupCheck.Fatal -and $rdctlPath) {
        Restart-RancherEngine -RdctlPath $rdctlPath -ResetWsl
        Try-UseRancherDesktopContext
        $startupCheck = Wait-ForDockerDaemon -TimeoutSeconds $rungTimeout -Label "wsl-reset"
    }

    if (-not $startupCheck.Ready) {
        if ($startupCheck.Fatal -and $startupCheck.Reason -eq "permission-denied-pipe") {
            Write-DockerNpipePermissionGuidance -ProbeMessage $startupCheck.LastError
            throw "Docker daemon is reachable, but access to \\.\pipe\docker_engine is denied for this shell."
        }

        $rdProcess = Get-Process -Name "Rancher Desktop" -ErrorAction SilentlyContinue
        if ($rdProcess) {
            Write-Host "[diag] Rancher Desktop process is running (PID: $($rdProcess.Id -join ', '))."
        } else {
            Write-Host "[diag] Rancher Desktop process was not detected."
        }

        if (-not [string]::IsNullOrWhiteSpace($startupCheck.LastError)) {
            Write-Host "[diag] Last docker probe output: $($startupCheck.LastError -replace "\s+", " ")"
        }

        if (-not (Get-Variable -Name diagDir -ErrorAction SilentlyContinue) -or -not $diagDir) { $diagDir = Collect-RancherDiagnostics }
        Write-Host "[next] Rancher Desktop was restarted twice (rdctl, then wsl --shutdown) and its engine never came up."
        Write-Host "[next] Open the Rancher Desktop window once: a dialog it could not show in the background (an update, or a WSL prompt) is the usual cause."
        if ($diagDir) { Write-Host "[next] The logs that say why are in: $diagDir" }
        Write-Host "[next] Then run: $rerunCommand"
        throw "Docker daemon is still unavailable after three attempts (start, restart, WSL reset)."
    }
}

Write-Host "[step] Starting Open Fist agentic stack (Open Fist + Runner + LLM)..."

Ensure-HostControlAgent

# Detect WSL virtual adapter IP so Docker containers can reach the Windows host-control agent.
# host.docker.internal maps to the Docker bridge (172.17.0.1) which may not route to Windows;
# the WSL vEthernet adapter IP (172.x.x.1) is the correct route from WSL2 Docker to Windows.
$wslAdapterIp = $null
try {
    $wslAdapter = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.InterfaceAlias -like "*vEthernet*WSL*" -and $_.PrefixOrigin -ne "WellKnown" } |
        Select-Object -First 1
    if ($wslAdapter) {
        $wslAdapterIp = $wslAdapter.IPAddress
    }
} catch { }

if ($wslAdapterIp) {
    $fallbackUrls = "http://${wslAdapterIp}:8091,http://host.rancher-desktop.internal:8091"
    $env:OPENFIST_HOST_CONTROL_FALLBACK_URLS = $fallbackUrls
    Write-Host "[info] Detected WSL adapter IP $wslAdapterIp - set OPENFIST_HOST_CONTROL_FALLBACK_URLS for container routing."

    # Ensure Windows Firewall allows inbound TCP 8091 from WSL2/Docker networks
    $ruleName = "OpenFist Host Control (WSL2)"
    $existingRule = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
    if (-not $existingRule) {
        try {
            New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Protocol TCP -LocalPort 8091 -Action Allow -Profile Private,Domain -Description "Allow Docker/WSL2 containers to reach host-control-agent on port 8091" | Out-Null
            Write-Host "[info] Created Windows Firewall rule '$ruleName' for port 8091."
        } catch {
            Write-Host "[warn] Could not create firewall rule for port 8091 (run as admin if needed): $_"
        }
    }
}

$composeFileArgs = Get-ComposeFileArgs
$composeBuildArgs = @("build", "--progress=plain")
$composeUpArgs = @("up", "-d", "--force-recreate", "--remove-orphans")

$composeMode = $null
try {
    docker compose version *> $null
    if ($LASTEXITCODE -eq 0) {
        $composeMode = "plugin"
    }
} catch {
    $composeMode = $null
}

if (-not $composeMode) {
    $dockerComposeCmd = Get-Command docker-compose -ErrorAction SilentlyContinue
    if ($dockerComposeCmd) {
        $composeMode = "standalone"
    }
}

if (-not $composeMode) {
    throw "Neither 'docker compose' nor 'docker-compose' is available. In Rancher Desktop, enable Docker-compatible CLI and ensure Compose is installed."
}

$gpuComposeIncluded = ($composeFileArgs -contains "docker-compose.gpu.yml") -or ($composeFileArgs -contains "docker-compose.wsl2-gpu.yml")

function Invoke-Compose {
    # Docker writes its normal progress to stderr. With this script's output sent to a file (the daily task's `*>`),
    # Windows PowerShell turns each stderr line into an error record, and "Stop" ended the start at the first one:
    # "[build] Building images", exit 1, every night (found 2026-12-24). So compose runs under "Continue", both streams
    # are written as plain lines, and the exit code alone says how it went. Nothing but that code is returned: compose's
    # own stdout in the caller's return value would make a failed build count as a success.
    param([string]$Exe, [string[]]$Arguments)
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Exe @Arguments 2>&1 | ForEach-Object {
            if ($_ -is [System.Management.Automation.ErrorRecord]) { Write-Host "$($_.TargetObject)" } else { Write-Host "$_" }
        }
        return [int]$LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousPreference
    }
}

function Test-NightWindow {
    # The hours OpenFist's own night works in: the same setting, default and rules as host-control-agent/queue_runs.py.
    param([datetime]$Now = (Get-Date))
    $pattern = '^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$'
    $spec = "$(Get-EnvValueFromFile -Key "OPENFIST_QUEUE_QUIET_HOURS" -Default "01:30-06:30")".Trim()
    if ($spec -eq "off") { return $false }
    if ($spec -notmatch $pattern) { $spec = "01:30-06:30" }
    $null = $spec -match $pattern
    $from = [int]$Matches[1] * 60 + [int]$Matches[2]
    $to = [int]$Matches[3] * 60 + [int]$Matches[4]
    $at = $Now.Hour * 60 + $Now.Minute
    if ($from -le $to) { return ($at -ge $from -and $at -lt $to) }
    return ($at -ge $from -or $at -lt $to)
}

function Invoke-ComposeBuild {
    param(
        [string[]]$FileArgs,
        [string[]]$BuildArgs
    )

    Write-Host "[build] Building images (streaming progress)..."
    $buildStopwatch = [System.Diagnostics.Stopwatch]::StartNew()

    if ($composeMode -eq "plugin") {
        if ((Invoke-Compose -Exe "docker" -Arguments (@("compose") + $FileArgs + $BuildArgs)) -eq 0) {
            Write-Host "[build] All images built in $([int]$buildStopwatch.Elapsed.TotalSeconds)s."
            return $true
        }

        $dockerComposeCmd = Get-Command docker-compose -ErrorAction SilentlyContinue
        if ($dockerComposeCmd) {
            Write-Host "[warn] 'docker compose' build failed; retrying with 'docker-compose'..."
            if ((Invoke-Compose -Exe "docker-compose" -Arguments ($FileArgs + $BuildArgs)) -eq 0) {
                Write-Host "[build] All images built in $([int]$buildStopwatch.Elapsed.TotalSeconds)s."
                return $true
            }
        }
        return $false
    } else {
        if ((Invoke-Compose -Exe "docker-compose" -Arguments ($FileArgs + $BuildArgs)) -eq 0) {
            Write-Host "[build] All images built in $([int]$buildStopwatch.Elapsed.TotalSeconds)s."
            return $true
        }
        return $false
    }
}

function Invoke-ComposeUp {
    param(
        [string[]]$FileArgs,
        [string[]]$UpArgs
    )

    if ($composeMode -eq "plugin") {
        if ((Invoke-Compose -Exe "docker" -Arguments (@("compose") + $FileArgs + $UpArgs)) -eq 0) { return $true }

        $dockerComposeCmd = Get-Command docker-compose -ErrorAction SilentlyContinue
        if ($dockerComposeCmd) {
            Write-Host "[warn] 'docker compose' failed; retrying with 'docker-compose'..."
            if ((Invoke-Compose -Exe "docker-compose" -Arguments ($FileArgs + $UpArgs)) -eq 0) { return $true }
        }
        return $false
    } else {
        return ((Invoke-Compose -Exe "docker-compose" -Arguments ($FileArgs + $UpArgs)) -eq 0)
    }
}

# A start inside the night window (the daily 2:00 task) brings up what is down and leaves what runs alone: a rebuild
# there would recreate the containers under OpenFist's own night. -Restart asks for the full start at any hour.
$nightStart = (Test-NightWindow) -and -not $Restart
if ($nightStart) {
    Write-Host "[info] the night window: no rebuild, and running containers are left alone (-Restart does the full start)"
    $composeUpArgs = @("up", "-d", "--no-recreate")
    $buildSuccess = $true
} else {
    # Build images first with streaming progress, then start containers
    $buildSuccess = Invoke-ComposeBuild -FileArgs $composeFileArgs -BuildArgs $composeBuildArgs
}

if (-not $buildSuccess -and $gpuComposeIncluded) {
    Write-Host "[warn] GPU compose build failed. Retrying without GPU overlay..."
    $cpuOnlyArgs = @("-f", "docker-compose.yml") + @(Get-SearchProfileArgs)
    $buildSuccess = Invoke-ComposeBuild -FileArgs $cpuOnlyArgs -BuildArgs $composeBuildArgs
    if ($buildSuccess) {
        $composeFileArgs = $cpuOnlyArgs
        $gpuComposeIncluded = $false
    }
}

if (-not $buildSuccess) {
    throw "'docker compose build' failed. Check Docker daemon and Dockerfile logs above for details."
}

# 11bq: if a native fallback is still holding :8080/:8090 from an earlier run, compose would come
# up under it and fail to bind. Stop what was recorded -- or, with no record (started before
# recording existed), our venv python if it is the listener. Anything else on the port is not ours.
if (Stop-NativeStack -Quiet) {
    Write-Host "[step] a native stack was running; stopped it before the containers take the ports"
}

Write-Host "[step] Starting containers..."
$success = Invoke-ComposeUp -FileArgs $composeFileArgs -UpArgs $composeUpArgs

if (-not $success -and $gpuComposeIncluded) {
    Write-Host "[warn] GPU compose up failed. Retrying without GPU overlay..."
    $cpuOnlyArgs = @("-f", "docker-compose.yml") + @(Get-SearchProfileArgs)
    $success = Invoke-ComposeUp -FileArgs $cpuOnlyArgs -UpArgs $composeUpArgs
}

if (-not $success) {
    throw "'docker compose up' failed. Check Docker daemon and container logs for details."
}

# 11dn: switched off, a metasearch container left from when it was on does not keep running.
if (-not (@(Get-SearchProfileArgs) -contains "search")) {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"      # a warning on docker's stderr is not a failure here
    try {
        if (docker ps -a --filter "name=^openfist-search$" --format "{{.Names}}" 2>$null) {
            Write-Host "[search] OPENFIST_SEARCH_BACKEND is off -> removing the metasearch container"
            docker rm -f openfist-search 2>&1 | Out-Null
        }
    } finally {
        $ErrorActionPreference = $previousPreference
    }
}

# 11cf.2 (2026-09-27, twice in one evening): after `compose up` recreated the containers, every container
# reported healthy (each health check talks to itself) while the service could not reach the runner at all
# -- frames to the runner's veth never arrived, /health took 20 s, the bench and every tool call timed out.
# `compose restart` fixed it once; the second time only an engine restart did. A stack whose containers
# cannot see each other is not started, so the one command checks the mesh from inside the service
# container and climbs the same rungs the daemon wait uses: containers restarted, then the engine.
function Test-ContainerMesh {
    param([int]$TimeoutSeconds = 90)
    $probe = "import socket,sys`nbad=[]`nfor h,p in (('openfist-runner',8090),('llm',11434)):`n    try:`n        s=socket.create_connection((h,p),4); s.close()`n    except Exception as e:`n        bad.append(h)`nprint(','.join(bad) or 'ok')"
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $bad = "?"
    while ((Get-Date) -lt $deadline) {
        $previousPreference = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $bad = ($probe | docker exec -i openfist python - 2>$null | Select-Object -Last 1)
        } finally {
            $ErrorActionPreference = $previousPreference
        }
        if ("$bad".Trim() -eq "ok") { return "" }
        Start-Sleep -Seconds 5
    }
    if ("$bad".Trim() -eq "") { return "no answer from the service container" }
    return "$bad".Trim()
}

function Ensure-ContainerMesh {
    $unreachable = Test-ContainerMesh
    if ($unreachable -eq "") { return }
    Write-Host "[warn] the service container cannot reach: $unreachable (every container reports healthy; this is the post-recreate mesh fault). Restarting the containers..."
    Invoke-ComposeRestart -FileArgs $composeFileArgs
    $unreachable = Test-ContainerMesh -TimeoutSeconds 60
    if ($unreachable -eq "") { Write-Host "[info] container mesh restored by a container restart."; return }
    Write-Host "[warn] still unreachable after a container restart: $unreachable. Restarting the Docker engine (rdctl shutdown / start)..."
    Restart-RancherEngine -RdctlPath $rdctlPath
    $engine = Wait-ForDockerDaemon -TimeoutSeconds $DaemonTimeoutSeconds -Label "mesh"
    if (-not $engine) { throw "the Docker engine did not come back after the mesh restart." }
    if (-not (Invoke-ComposeUp -FileArgs $composeFileArgs -UpArgs $composeUpArgs)) { throw "'docker compose up' failed after the engine restart." }
    $unreachable = Test-ContainerMesh
    if ($unreachable -ne "") { throw "the service still cannot reach $unreachable after an engine restart; the stack is up but not working." }
    Write-Host "[info] container mesh restored by an engine restart."
}

function Invoke-ComposeRestart {
    param([string[]]$FileArgs)
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if ($composeMode -eq "plugin") { docker compose @FileArgs restart 2>&1 | Out-Null } else { docker-compose @FileArgs restart 2>&1 | Out-Null }
    } finally {
        $ErrorActionPreference = $previousPreference
    }
    Start-Sleep -Seconds 15
}

Ensure-ContainerMesh
Ensure-NativeLlm

Write-Host "[done] Stack started."
Write-Host "[info] Ollama API: http://localhost:11434"
Write-Host "[info] Tool runner (host): http://localhost:8090"
Write-Host "[info] Tool runner (internal Docker DNS): http://openfist-runner:8090"
Report-BuildVerdict
Report-OpenAddress -Port 8080
