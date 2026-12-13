# start-image-backend.ps1 - stand up the OpenFist image daemon on the 3090.
#
#   powershell -ExecutionPolicy Bypass -File scripts\start-image-backend.ps1              # check + start
#   powershell -ExecutionPolicy Bypass -File scripts\start-image-backend.ps1 -Background  # detach and return
#   powershell -ExecutionPolicy Bypass -File scripts\start-image-backend.ps1 -InstallDeps # (re)build the venv
#
# Builds its own .venv-image (on OpenFist's own Python 3.12, never the PC's: PU5 part 4c) so the stack venv is never
# touched, installs the CUDA build of torch,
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
# PU5 part 4c: imaged.py is held to Python $imageMinor (tests\test_py39_compat.py's FLOORS["image-backend"]; install.py's
# IMAGE_MINOR, the newest minor torch's CUDA index has wheels for; tests\test_pu5_image_floor.py holds the three equal).
# .venv-image is made only from OpenFist's own Python of that minor, which the door gets (scripts\pyruntime.py
# interpreter: uv's build inside .openfist-python, installed there when missing) where OpenFist's Python is installed;
# never from the PC's Python. One that is there on another minor is started as it is, with a warning: moving it is
# scripts\pyvenvs.py image's (made beside, smoked on the card, switched through this task), never this script's. Keep
# install.py's new_venv_base(minor=IMAGE_MINOR) the same.
$imageMinor = "3.12"
$script:imageWhy = ""

function Get-PythonMinor {
    # "M.N" as the Python given says it; "" when it does not answer (a venv whose base is gone). start-stack.ps1's own.
    param([string]$Python)
    $m = ""
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"   # a Python's stderr is not a failure here
    try { $m = ("" + (& $Python -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null)).Trim() } catch { $m = "" }
    finally { $ErrorActionPreference = $previous }
    return $m
}

function Find-ImagePython {
    # OpenFist's own Python $imageMinor, from the door; "" when it cannot be had here, and why in $script:imageWhy.
    if (-not (Test-Path -LiteralPath (Join-Path $rootDir ".openfist-python\runtime.json"))) {
        $script:imageWhy = "OpenFist's own Python is not installed here; the installer (python scripts\install.py) installs it and makes .venv-image on its Python $imageMinor"
        return ""
    }
    $mark = "=== openfist python: "
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"   # a Python's stderr is not a failure here
    try {
        foreach ($launcher in @("python", "python3")) {
            $cmd = Get-Command $launcher -ErrorAction SilentlyContinue
            if (-not $cmd) { continue }
            $result = ""
            try {
                foreach ($ln in @(& $cmd.Source -B (Join-Path $rootDir "scripts\pyruntime.py") interpreter --minor $imageMinor 2>&1 | ForEach-Object { "$_" })) {
                    if ($ln.StartsWith($mark)) { $result = $ln.Substring($mark.Length) } elseif ($ln.Trim()) { Write-Host $ln }
                }
            } catch { $result = "" }
            if (-not $result) { continue }   # a launcher that runs nothing (the Store's alias): the next one
            $got = $null
            try { $got = $result | ConvertFrom-Json } catch { $got = $null }
            $state = if ($got -and $got.PSObject.Properties["state"]) { "$($got.state)" } else { "" }
            $path = if ($got -and $got.PSObject.Properties["interpreter"]) { "$($got.interpreter)" } else { "" }
            if ($state -eq "ready" -and $path -and (Test-Path -LiteralPath $path)) { return $path }
            $why = if ($got -and $got.PSObject.Properties["why"]) { "$($got.why)" } else { "it said: $result" }
            $script:imageWhy = "OpenFist's own Python $imageMinor could not be had ($why)"
            return ""
        }
    } finally {
        $ErrorActionPreference = $previous
    }
    $script:imageWhy = "no Python on PATH ran the door (scripts\pyruntime.py interpreter --minor $imageMinor)"
    return ""
}

if (Test-Path $py) {
    $have = Get-PythonMinor -Python $py
    if (-not $have) {
        Write-Host "[warn] $venv does not answer (the Python it was made from may be gone): move it aside and run this script again, which makes it on OpenFist's own Python $imageMinor" -ForegroundColor Yellow
    } elseif ($have -ne $imageMinor) {
        Write-Host "[warn] $venv is on Python $have, not the image backend's ${imageMinor}: started as it is. To move it (made again beside it on OpenFist's own Python $imageMinor, smoked on the card, then switched; run it when no game is running): python -B scripts\pyruntime.py run scripts\pyvenvs.py image" -ForegroundColor Yellow
    }
}

if ($InstallDeps -or -not (Test-Path $py)) {
    if (-not (Test-Path $py)) {
        $base = Find-ImagePython
        if (-not $base) {
            Write-Host "[FAIL] $venv is not made: it is made only on OpenFist's own Python $imageMinor, never the PC's. $script:imageWhy" -ForegroundColor Red
            exit 1
        }
        Write-Host "[step] creating $venv on OpenFist's own Python $imageMinor ($base)"
        & $base -m venv $venv
        if (-not (Test-Path $py)) {
            Write-Host "[FAIL] could not create $venv with $base" -ForegroundColor Red
            exit 1
        }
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
