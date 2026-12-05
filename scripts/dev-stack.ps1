# Dev inner loop (REQUIREMENTS 11af): run the service from the source tree with hot reload.
# A Python or UI edit is live in ~2 s. No rebuild. Prod (start-stack.ps1) is untouched.
$ErrorActionPreference = "Stop"
$rootDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $rootDir
$files = @("-f", "docker-compose.yml")
if (Test-Path "docker-compose.wsl2-gpu.yml") { $files += @("-f", "docker-compose.wsl2-gpu.yml") }
$files += @("-f", "docker-compose.dev.yml")
Write-Host "[dev] starting openfist from source with --reload (compose: $($files -join ' '))"
docker compose @files up -d --no-build openfist
Write-Host "[dev] edit openfist-service/*.py or static/* and the service reloads itself."
Write-Host "[dev] skill packs: drop a JSON in skill-packs/ then POST /api/skill-packs/reload (or just restart)."
Write-Host "[dev] back to prod: .\scripts\start-stack.ps1"
