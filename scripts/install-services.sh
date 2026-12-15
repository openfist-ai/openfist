#!/usr/bin/env bash
# scripts/install-services.sh -- 11dr: the Mac counterpart of install-services.ps1.
#
#   bash scripts/install-services.sh              register the host agent with launchd and start it
#   bash scripts/install-services.sh --status     what launchd and /health say
#   bash scripts/install-services.sh --uninstall  remove the job
#
# The host agent becomes a LaunchAgent (com.openfist.host-control): it runs as you, in your desktop
# session, starts at login and restarts whenever it exits. Idempotent; re-running it is also the
# repair. Details and the reasons: scripts/macos_services.py.
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ "$(uname)" != "Darwin" ]]; then
  echo "[info] launchd supervision is for macOS (Windows: scripts/install-services.ps1)."
  exit 0
fi
PY="$(command -v python3 || echo /usr/bin/python3)"
exec "${PY}" "${HERE}/macos_services.py" "$@"
