Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$rootDir = Split-Path -Parent $scriptDir

Set-Location $rootDir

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

function Get-ComposeFileArgs {
    $args = @("-f", "docker-compose.yml")
    $gpuStackRaw = Get-EnvValueFromFile -Key "OPENFIST_ENABLE_GPU_STACK" -Default "false"

    if (-not (Test-TruthyValue -Value $gpuStackRaw)) {
        return $args
    }

    $gpuComposePath = Join-Path $rootDir "docker-compose.gpu.yml"
    if (Test-Path $gpuComposePath) {
        $args += @("-f", "docker-compose.gpu.yml")
    }

    return $args
}

# --------------------------------------------------------------------------- native shape first
# 11bq. The stack has two shapes (start-stack.ps1 -Native, or the automatic fallback when Docker
# is down). "Stop" has to mean both, and the native one is stopped FIRST because on the day it is
# running, Docker is usually the thing that is broken -- compose down failing must not leave the
# native service up. Only what start-stack recorded (data\native\pids.json) or, failing a record,
# the listener on our port when it is our venv's own python. Never by image name.
$pidFile = Join-Path $rootDir "data\native\pids.json"

function Test-HttpQuiet {
    param([string]$Url)
    try { $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2; return ($r.StatusCode -ge 200 -and $r.StatusCode -lt 300) }
    catch { return $false }
}

function Stop-NativeChild {
    param([string]$Name, [int]$Port, [string]$Exe)
    $table = @{}
    if (Test-Path $pidFile) {
        try {
            $obj = Get-Content $pidFile -Raw | ConvertFrom-Json
            foreach ($prop in $obj.PSObject.Properties) { $table[$prop.Name] = $prop.Value }
        } catch { $table = @{} }
    }
    $entry = $null
    if ($table.ContainsKey($Name)) {
        $entry = $table[$Name]
    } else {
        $listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($listener) {
            $owner = Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue
            if ($owner -and $owner.Path -eq $Exe) { $entry = @{ pid = $owner.Id; exe = $Exe } }
            elseif ($owner) { Write-Host "[warn] :$Port is held by $($owner.Path) (pid $($owner.Id)), not $Exe -- leaving it" }
        }
    }
    if (-not $entry) { return $false }
    $proc = Get-Process -Id $entry.pid -ErrorAction SilentlyContinue
    if ($proc -and $proc.Path -and ($proc.Path -ne $entry.exe)) {
        Write-Host "[warn] pid $($entry.pid) is now $($proc.Path), not $($entry.exe) -- not stopping it"
        return $false
    }
    if ($proc) {
        Write-Host "[step] stopping $Name (pid $($entry.pid))"
        Stop-Process -Id $entry.pid -Force -ErrorAction SilentlyContinue
        $proc.WaitForExit(15000) | Out-Null
    }
    if ($table.ContainsKey($Name)) {
        $table.Remove($Name)
        ($table | ConvertTo-Json) | Set-Content -Path $pidFile -Encoding UTF8
    }
    $deadline = (Get-Date).AddSeconds(15)
    while ((Get-Date) -lt $deadline -and (Test-HttpQuiet -Url "http://127.0.0.1:$Port/health")) { Start-Sleep -Milliseconds 500 }
    return $true
}

$stoppedNative = $false
if (Stop-NativeChild -Name "native-service" -Port 8080 -Exe (Join-Path $rootDir ".venv-service\Scripts\python.exe")) { $stoppedNative = $true }
if (Stop-NativeChild -Name "native-runner" -Port 8090 -Exe (Join-Path $rootDir ".venv-runner\Scripts\python.exe")) { $stoppedNative = $true }
if ($stoppedNative) { Write-Host "[done] native service + runner stopped (native Ollama left running)." }

# --------------------------------------------------------------------------- containers
Write-Host "[step] Stopping Open Fist agentic stack (Open Fist + Runner + LLM)..."

$composeFileArgs = Get-ComposeFileArgs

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
    if ($stoppedNative) {
        Write-Host "[info] no compose CLI (Docker is down); the native stack is what was running, and it is stopped."
        exit 0
    }
    throw "Neither 'docker compose' nor 'docker-compose' is available."
}

if ($composeMode -eq "plugin") {
    docker compose @composeFileArgs down
    if ($LASTEXITCODE -ne 0) {
        $dockerComposeCmd = Get-Command docker-compose -ErrorAction SilentlyContinue
        if (-not $dockerComposeCmd) {
            throw "'docker compose' failed and 'docker-compose' was not found."
        }

        Write-Host "[warn] 'docker compose' failed; retrying with 'docker-compose'..."
        docker-compose @composeFileArgs down
        if ($LASTEXITCODE -ne 0) {
            throw "'docker-compose down' also failed."
        }
    }
} else {
    docker-compose @composeFileArgs down
    if ($LASTEXITCODE -ne 0) {
        throw "'docker-compose down' failed."
    }
}

Write-Host "[done] Stack stopped."
