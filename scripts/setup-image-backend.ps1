# setup-image-backend.ps1 - give OpenFist a real image generator on the 3090.
#
#   powershell -ExecutionPolicy Bypass -File scripts\setup-image-backend.ps1          # check
#   powershell -ExecutionPolicy Bypass -File scripts\setup-image-backend.ps1 -Apply   # write .env
#
# Why this exists: OpenFist could refuse an image request politely, but it could not make one. Ollama
# does not serve diffusion models, so no amount of prompting the local 8B produces a picture. A
# Stable Diffusion WebUI (AUTOMATIC1111, Forge, or SD.Next) exposes /sdapi/v1/txt2img, which returns
# base64 PNGs directly - that is the whole integration, no shim needed.
param(
    [switch]$Apply,
    [string]$Url = "http://127.0.0.1:7860"
)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Ok($m)   { Write-Host "  OK    $m" -ForegroundColor Green }
function Warn($m) { Write-Host "  WARN  $m" -ForegroundColor Yellow }
function Bad($m)  { Write-Host "  MISS  $m" -ForegroundColor Red }

Write-Host ""
Write-Host "==== OpenFist image backend ====" -ForegroundColor Cyan

$reachable = $false
$models = @()
try {
    $r = Invoke-RestMethod -TimeoutSec 8 "$Url/sdapi/v1/sd-models"
    $models = @($r | ForEach-Object { $_.model_name })
    $reachable = $true
    Ok "$Url answered with $($models.Count) model(s): $($models -join ', ')"
} catch {
    Bad "nothing answering /sdapi/v1/sd-models at $Url"
}

if (-not $reachable) {
    Write-Host ""
    Write-Host "Install one of these, then re-run. All three speak the same API:" -ForegroundColor Cyan
    Write-Host "  * Stable Diffusion WebUI Forge  - fastest on a single card, easiest install"
    Write-Host "      https://github.com/lllyasviel/stable-diffusion-webui-forge"
    Write-Host "  * AUTOMATIC1111 WebUI           - the original, most documented"
    Write-Host "      https://github.com/AUTOMATIC1111/stable-diffusion-webui"
    Write-Host "  * SD.Next                       - actively maintained fork"
    Write-Host ""
    Write-Host "Two things that matter:" -ForegroundColor Cyan
    Write-Host "  1. Launch it with the API on:   webui-user.bat  ->  set COMMANDLINE_ARGS=--api"
    Write-Host "  2. Put ONE model in models\Stable-diffusion\ (SDXL base is a good first choice;"
    Write-Host "     ~6 GB, and a 3090 runs it comfortably)."
    Write-Host ""
    Write-Host "Downloads have to come from your machine - Cowork cannot fetch model weights for you."
    exit 1
}

if ($models.Count -eq 0) {
    Warn "the API is up but no model is loaded - put a checkpoint in models\Stable-diffusion\"
}

# The service runs in Docker, so 127.0.0.1 there is the container. Use the host gateway.
$containerUrl = $Url -replace "127\.0\.0\.1|localhost", "host.docker.internal"
Write-Host ""
Write-Host "The service is in a container, so it must reach the backend as:" -ForegroundColor Cyan
Write-Host "    OPENFIST_IMAGE_API_URL=$containerUrl" -ForegroundColor Green

if (-not $Apply) {
    Write-Host ""
    Write-Host "Dry run. Re-run with -Apply to write that into .env. Nothing was changed." -ForegroundColor Cyan
    exit 0
}

$envPath = Join-Path $root ".env"
$lines = Get-Content $envPath
if ($lines -match "^OPENFIST_IMAGE_API_URL=") {
    $lines = $lines -replace "^OPENFIST_IMAGE_API_URL=.*", "OPENFIST_IMAGE_API_URL=$containerUrl"
} else {
    $lines += ""
    $lines += "# Local Stable Diffusion WebUI (--api). Written by scripts\setup-image-backend.ps1."
    $lines += "OPENFIST_IMAGE_API_URL=$containerUrl"
    $lines += "OPENFIST_IMAGE_STEPS=28"
}
Set-Content -Path $envPath -Value $lines -Encoding Ascii
Ok "wrote OPENFIST_IMAGE_API_URL to .env"
Write-Host ""
Write-Host "Now: Restart app in the Status menu (settings change, no rebuild needed)." -ForegroundColor Cyan
Write-Host "Check it took:  curl http://127.0.0.1:8080/api/diagnostics/reachability" -ForegroundColor Cyan
