# start-music-backend.ps1 - stand up ACE-Step 1.5 as OpenFist's music capability.
#
#   powershell -ExecutionPolicy Bypass -File scripts\start-music-backend.ps1              # check + start
#   powershell -ExecutionPolicy Bypass -File scripts\start-music-backend.ps1 -Background  # detach and return
#   powershell -ExecutionPolicy Bypass -File scripts\start-music-backend.ps1 -InstallDeps # (re)build the venv
#   powershell -ExecutionPolicy Bypass -File scripts\start-music-backend.ps1 -Weights     # fetch model weights
#
# Everything below was learned by doing it on the 3090 box on 2026-09-05, not from the docs:
#
#  * ACE-Step 1.5 needs Python 3.11-3.12. This machine's pyenv-win has 3.9.6 and a 3.10 beta.
#  * `pyenv install 3.12.10` STALLS. It downloads the python.org bundle installer and then sits
#    on "[Installing]" indefinitely with two installer processes alive and no visible window --
#    25 minutes with no progress before it was killed. Do not use it here.
#  * `uv python install 3.12` fetches a standalone build and finished in **2.84 seconds**. That
#    is the provisioning route, and it needs no elevation and no MSI.
#  * ACE-Step is vendored under vendor\ (gitignored), not submoduled: the installer pins it and
#    nothing in there is ours to commit.
#  * Its own server has NO endpoint that frees VRAM, so capabilities/music.json declares
#    unload_style "process" -- the broker unloads it by stopping it. That is why this script
#    tags the process with OPENFIST_CAPABILITY=music in its command line.
param(
    [switch]$InstallDeps,
    [switch]$Weights,
    [switch]$Background,
    [int]$Port = 8001
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$rootDir = Split-Path -Parent $scriptDir
$vendor = Join-Path $rootDir "vendor"
$src = Join-Path $vendor "ACE-Step-1.5"
$venvPy = Join-Path $src ".venv\Scripts\python.exe"
$apiExe = Join-Path $src ".venv\Scripts\acestep-api.exe"
$dlExe = Join-Path $src ".venv\Scripts\acestep-download.exe"
$repoUrl = "https://github.com/ace-step/ACE-Step-1.5.git"

if ($Background) {
    $self = $MyInvocation.MyCommand.Path
    $childArgs = @("-ExecutionPolicy", "Bypass", "-File", $self, "-Port", "$Port")
    if ($InstallDeps) { $childArgs += "-InstallDeps" }
    if ($Weights) { $childArgs += "-Weights" }
    Write-Host "[step] starting the music daemon in the background..."
    Start-Process -FilePath "powershell" -ArgumentList $childArgs -WindowStyle Minimized | Out-Null
    # First run loads ~10 GB of weights; do not call it dead too early.
    $deadline = (Get-Date).AddSeconds(600)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 5
        try {
            Invoke-RestMethod -TimeoutSec 4 "http://127.0.0.1:$Port/health" | Out-Null
            Write-Host "[ok]   music daemon answering on $Port" -ForegroundColor Green
            exit 0
        } catch { }
    }
    Write-Host "[fail] music daemon did not answer on $Port within 600s" -ForegroundColor Red
    exit 1
}

# --- port hygiene: never start next to a survivor ------------------------------------------------
try {
    $existing = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
                  Select-Object -ExpandProperty OwningProcess -Unique)
    foreach ($procId in $existing) {
        if (-not $procId -or $procId -eq 0) { continue }
        Write-Host "[step] stopping whatever holds $Port (pid $procId)"
        Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
    }
} catch { }

# --- uv, and a Python new enough to run ACE-Step -------------------------------------------------
function Ensure-Uv {
    try {
        $v = & python -m uv --version 2>&1
        if ($LASTEXITCODE -eq 0) { Write-Host "[info] $v"; return }
    } catch { }
    Write-Host "[step] installing uv"
    & python -m pip install --quiet --upgrade uv
    if ($LASTEXITCODE -ne 0) { throw "could not install uv" }
}

if ($InstallDeps -or -not (Test-Path $venvPy)) {
    Ensure-Uv
    # NOT `pyenv install`: it stalls on this machine (see the header).
    Write-Host "[step] ensuring Python 3.12 via uv (standalone build, no MSI, no elevation)"
    & python -m uv python install 3.12
    if ($LASTEXITCODE -ne 0) { throw "uv could not provide Python 3.12" }

    if (-not (Test-Path $src)) {
        New-Item -ItemType Directory -Force -Path $vendor | Out-Null
        Write-Host "[step] cloning ACE-Step 1.5 into vendor\ (shallow)"
        & git clone --depth 1 $repoUrl $src
        if ($LASTEXITCODE -ne 0) { throw "clone failed" }
    }

    Write-Host "[step] uv sync (pulls torch cu128; several GB, once)..."
    Push-Location $src
    try {
        & python -m uv sync --python 3.12
        if ($LASTEXITCODE -ne 0) { throw "uv sync failed" }
    } finally { Pop-Location }
}

if (-not (Test-Path $venvPy)) { throw "no venv at $venvPy after install" }

# --- is the GPU actually going to be used? -------------------------------------------------------
$cuda = & $venvPy -c "import torch; print(torch.cuda.is_available())" 2>&1
Write-Host "[info] torch CUDA: $($cuda -join ' ')"
if ($cuda -match "False") {
    Write-Host "[warn] torch cannot see the GPU. ACE-Step on CPU is minutes per song, which reads" -ForegroundColor Yellow
    Write-Host "       as a hang. Re-run with -InstallDeps." -ForegroundColor Yellow
}

# --- weights --------------------------------------------------------------------------------------
# Downloaded here rather than left as an instruction: a backend with no weights is not a backend.
if ($Weights) {
    if (-not (Test-Path $dlExe)) { throw "acestep-download is missing; re-run with -InstallDeps" }
    Write-Host "[step] fetching model weights (~10 GB, resumable via the HF cache)..."
    Push-Location $src
    try { & $dlExe } finally { Pop-Location }
}

# --- serve ------------------------------------------------------------------------------------------
if (-not (Test-Path $apiExe)) { throw "acestep-api is missing; re-run with -InstallDeps" }
# OPENFIST_CAPABILITY is what capabilities/music.json's process_match keys on. Without a marker
# in the command line the broker cannot tell this process from any other python on the box.
$env:OPENFIST_CAPABILITY = "music"
Write-Host "[info] serving ACE-Step on http://127.0.0.1:$Port  (Ctrl+C to stop)"
Push-Location $src
try { & $apiExe --port $Port } finally { Pop-Location }
