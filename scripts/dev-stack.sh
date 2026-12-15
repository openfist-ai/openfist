#!/usr/bin/env bash
# Dev inner loop (REQUIREMENTS 11af): run the service from the source tree with hot reload.
# A Python or UI edit is live in ~2 s. No rebuild. Prod (start-stack.sh) is untouched.
set -euo pipefail
ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT_DIR}"
FILES=(-f docker-compose.yml)
if docker info --format '{{.Runtimes}}' 2>/dev/null | grep -qi nvidia && [[ -f docker-compose.gpu.yml ]]; then
  FILES+=(-f docker-compose.gpu.yml)
fi
FILES+=(-f docker-compose.dev.yml)
echo "[dev] starting openfist from source with --reload (compose: ${FILES[*]})"
docker compose "${FILES[@]}" up -d --no-build openfist
echo "[dev] edit openfist-service/*.py or static/* and the service reloads itself."
echo "[dev] skill packs: drop a JSON in skill-packs/ then POST /api/skill-packs/reload (or just restart)."
echo "[dev] back to prod: bash scripts/start-stack.sh"
