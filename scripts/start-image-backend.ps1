# start-image-backend.ps1 - stand up the OpenFist image daemon on the 3090.
#
#   powershell -ExecutionPolicy Bypass -File scripts\start-image-backend.ps1              # check + start
#   powershell -ExecutionPolicy Bypass -File scripts\start-image-backend.ps1 -Background  # detach and return
#   powershell -ExecutionPolicy Bypass -File scripts\start-image-backend.ps1 -InstallDeps # (re)build the venv
#
# Builds its own .venv-image so the stack venv is never touched, installs the CUDA build of torch,
# and serves image-backend\imaged.py on :7860 with the two endpoints OpenFist already calls.
#
# The one thing that silently ruins this: `pip install torch` gives a CPU-only wheel, and an SDXL
# image on CPU takes minutes instead of a second. The index-url below is what makes it use the GPU.
param(
    [switch]$InstallDeps,
    [switch]$Background,
    [int]$Port = 7860
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$rootDir = Split-Path -Parent $scriptDir
$backendDir = Join-Path $rootDir "image-backend"
$venv = Join-Path $rootDir ".venv-image"
$py = Join-Path $venv "Scripts\python.exe"

if ($Background) {
    $self = $MyInvocation.MyCommand.Path
    $childArgs = @("-ExecutionPolicy", "Bypass", "-File", $self, "-Port", "$Port")
    if ($InstallDeps) { $childArgs += "-InstallDeps" }
    Write-Host "[step] starting the image daemon in the background..."
    Start-Process -FilePath "powershell" -ArgumentList $childArgs -WindowStyle Minimized | Out-Null
    # First run loads a 6 GB model into VRAM; do not call it dead too early.
    $deadline = (Get-Date).AddSeconds(240)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 3
        try {
            $h = Invoke-RestMethod -TimeoutSec 4 "http://127.0.0.1:$Port/health"
            Write-Host "[ok]   image daemon up - model present: $($h.model_present), turbo: $($h.turbo)" -ForegroundColor Green
            exit 0
        } catch { }
    }
    Write-Host "[fail] image daemon did not answer on $Port within 240s" -ForegroundColor Red
    exit 1
}

# --- port hygiene: never start next to a survivor (same lesson as the host agent) ---------------
$existing = @()
try {
    $existing = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
                  Select-Object -ExpandProperty OwningProcess -Unique)
} catch { }
foreach ($procId in $existing) {
    if (-not $procId -or $procId -eq 0) { continue }
    try {
        Write-Host "[step] stopping whatever holds $Port (pid $procId)"
        Stop-Process -Id $procId -Force -ErrorAction Stop
        Start-Sleep -Seconds 2
    } catch { Write-Host "[warn] could not stop pid ${procId}: $_" }
}

# --- venv ----------------------------------------------------------------------------------------
function Find-Python {
    # The py launcher is present on this machine but has NO registered interpreters ("No Installed
    # Pythons Found!"), because Python came from pyenv-win. Look where the interpreters actually are
    # before trusting the launcher, and skip 2.x and beta builds.
    $candidates = @()

    # 11ga PU1c: OpenFist's own interpreters first (uv's CPython builds in .openfist-python\python, which install.py
    # makes .venv-image from); the version check below still keeps only the minors torch's CUDA index has wheels for.
    $managed = Join-Path $rootDir ".openfist-python\python"
    if (Test-Path $managed) {
        Get-ChildItem $managed -Directory -Filter "cpython-3.*" -ErrorAction SilentlyContinue |
            Sort-Object { try { [version](($_.Name -split '-')[1]) } catch { [version]"0.0" } } -Descending |
            ForEach-Object { $candidates += (Join-Path $_.FullName "python.exe") }
    }

    $onPath = (Get-Command python -ErrorAction SilentlyContinue).Source
    if ($onPath) { $candidates += $onPath }

    $pyenv = Join-Path $env:USERPROFILE ".pyenv\pyenv-win\versions"
    if (Test-Path $pyenv) {
        Get-ChildItem $pyenv -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '^3\.(9|1[0-9])' -and $_.Name -notmatch '[ab]\d' } |
            Sort-Object Name -Descending |
            ForEach-Object { $candidates += (Join-Path $_.FullName "python.exe") }
    }

    foreach ($v in @("3.12", "3.11", "3.10", "3.9")) {
        try {
            $out = & py "-$v" -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) { $candidates += $out.Trim() }
        } catch { }
    }

    foreach ($c in $candidates) {
        if (-not $c -or -not (Test-Path $c)) { continue }
        try {
            $ok = & $c -c "import sys; raise SystemExit(0 if (3,9) <= sys.version_info < (3,13) else 1)" 2>$null
            if ($LASTEXITCODE -eq 0) { return $c }
        } catch { }
    }
    return $null
}

if ($InstallDeps -or -not (Test-Path $py)) {
    $base = Find-Python
    if (-not $base) { throw "No Python 3.9-3.12 found (checked PATH, pyenv-win, and the py launcher)." }
    if (-not (Test-Path $py)) {
        Write-Host "[step] creating $venv with $base"
        & $base -m venv $venv
    }
    & $py -m pip install --quiet --upgrade pip
    Write-Host "[step] installing the CUDA build of torch (a few GB, once)..."
    & $py -m pip install --quiet torch --index-url https://download.pytorch.org/whl/cu121
    Write-Host "[step] installing diffusers, transformers, fastapi..."
    & $py -m pip install --quiet diffusers transformers accelerate safetensors sentencepiece fastapi uvicorn pillow
}

# --- is the GPU actually going to be used? -------------------------------------------------------
$cuda = & $py -c "import torch; print(torch.cuda.is_available()); print(torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'none')" 2>&1
Write-Host "[info] torch CUDA: $($cuda -join ' | ')"
if ($cuda -match "False") {
    Write-Host "[warn] torch cannot see the GPU. Re-run with -InstallDeps; a plain pip install of" -ForegroundColor Yellow
    Write-Host "       torch is CPU-only and SDXL on CPU is minutes per image." -ForegroundColor Yellow
}

# --- the model ------------------------------------------------------------------------------------
# Downloaded here rather than left as an instruction: a backend with no weights is not a backend.
# curl.exe ships with Windows 10+; -C - resumes, so an interrupted pull costs nothing.
$model = Join-Path $backendDir "models"
New-Item -ItemType Directory -Force -Path $model | Out-Null
$modelFile = Join-Path $model "sd_xl_turbo_1.0_fp16.safetensors"
$modelUrl = "https://huggingface.co/stabilityai/sdxl-turbo/resolve/main/sd_xl_turbo_1.0_fp16.safetensors"
$expectedBytes = 6934734568

$found = @(Get-ChildItem $model -Filter *.safetensors -ErrorAction SilentlyContinue)
$needDownload = $true
foreach ($f in $found) {
    if ($f.Length -gt 1GB) { $needDownload = $false; Write-Host "[info] model: $($f.Name) ($([math]::Round($f.Length/1GB,2)) GB)" }
}

if ($needDownload) {
    $part = "$modelFile.part"
    $have = 0
    if (Test-Path $part) { $have = (Get-Item $part).Length }
    Write-Host "[step] fetching SDXL-Turbo (~6.5 GB, resumable; $([math]::Round($have/1GB,2)) GB already here)..."
    Write-Host "       This is a one-time download. Ctrl+C is safe - it picks up where it stopped."
    & curl.exe -L --retry 8 --retry-delay 5 -C - --progress-bar -o $part $modelUrl
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[fail] download did not finish (exit $LASTEXITCODE). Re-run; it resumes." -ForegroundColor Red
        exit 1
    }
    $got = (Get-Item $part).Length
    if ($got -lt ($expectedBytes * 0.98)) {
        Write-Host "[fail] the file is short ($got bytes) - re-run to resume rather than loading a truncated model." -ForegroundColor Red
        exit 1
    }
    Move-Item -Force $part $modelFile
    Write-Host "[ok]   model in place: $([math]::Round((Get-Item $modelFile).Length/1GB,2)) GB" -ForegroundColor Green
}

$env:OPENFIST_IMAGE_PORT = "$Port"
Set-Location $backendDir
Write-Host "[info] serving on http://127.0.0.1:$Port  (Ctrl+C to stop)"
& $py imaged.py
