#!/usr/bin/env bash
set -euo pipefail

INSTALL_DEPS="false"
STAGING="false"
for arg in "$@"; do
  case "$arg" in
    --install-deps) INSTALL_DEPS="true" ;;
    --staging) STAGING="true" ;;   # W2.0: the twin of start-host-control.ps1 -Staging
  esac
done

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
AGENT_DIR="${ROOT_DIR}/host-control-agent"

if [[ ! -d "${AGENT_DIR}" ]]; then
  echo "[error] Host control agent directory not found: ${AGENT_DIR}"
  exit 1
fi

cd "${AGENT_DIR}"

# 11ga PU1: the agent runs on OpenFist's own Python (scripts/pyruntime.py) once one is built and active: the pointer file
# names its interpreter, and --staging runs the newest one built, so it is tried before production runs it.
# PU5 part 2: a pointer that is missing, or whose interpreter cannot import the agent's packages, no longer means the PC's
# python: scripts/pyruntime.py `choose` walks the rest of the one ladder the door walks too (runtime.json's previous, any
# environment under envs/ that passes the same check, newest first; the PC's python only at or above the oldest Python
# the agent loads; else it builds OpenFist's Python again, the heal, where it was installed before; --staging never heals)
# and names the choice on its "=== openfist python chosen: " line. It is asked by the PC's python, or by the pointer's
# own interpreter when the PC has none; when no Python answers, the PC's python, as before. Keep start-host-control.ps1's
# choice identical.
PY="python"
RUNTIME_DIR="${ROOT_DIR}/.openfist-python"
POINTER="${RUNTIME_DIR}/agent-python.txt"
if [[ "${STAGING}" == "true" && -f "${RUNTIME_DIR}/staging-python.txt" ]]; then POINTER="${RUNTIME_DIR}/staging-python.txt"; fi
NAMED=""
if [[ -f "${POINTER}" ]]; then NAMED="$(head -n 1 "${POINTER}" | tr -d '\r')"; fi
if [[ -n "${NAMED}" && -x "${NAMED}" ]] && "${NAMED}" -c "import fastapi, uvicorn, pydantic" >/dev/null 2>&1; then
  PY="${NAMED}"
else
  if [[ -n "${NAMED}" ]]; then
    echo "[warn] OpenFist's Python (${NAMED}) is not there or cannot import the agent's packages; asking pyruntime.py choose"
  fi
  CHOSEN=""
  CHOOSE_STAGING=""
  if [[ "${STAGING}" == "true" ]]; then CHOOSE_STAGING="--staging"; fi
  for LAUNCHER in python python3 "${NAMED}"; do
    [[ -n "${LAUNCHER}" ]] || continue
    command -v "${LAUNCHER}" >/dev/null 2>&1 || continue
    SAID="$("${LAUNCHER}" -B "${SCRIPT_DIR}/pyruntime.py" choose ${CHOOSE_STAGING} 2>&1 || true)"
    CHOSEN="$(printf '%s\n' "${SAID}" | sed -n 's/^=== openfist python chosen: //p' | tail -n 1 | tr -d '\r')"
    printf '%s\n' "${SAID}" | grep -v '^=== openfist python' | grep . || true
    if [[ -n "${CHOSEN}" ]]; then break; fi
  done
  if [[ -n "${CHOSEN}" ]]; then PY="${CHOSEN}"; else echo "[warn] no Python answered pyruntime.py choose; starting on the PC's python"; fi
fi
echo "[info] Python: ${PY}"
# 10bc PU3 part 2b: every install of the agent's requirements here is constrained by the lock of this Python's minor
# (locks/host-py<minor>.txt, scripts/pylocks.py): the versions the suite proved. No lock for that minor = as written.
# Keep start-host-control.ps1's $lockArgs identical. (${LOCK_C:+...} is empty when unset, under set -u and bash 3.2.)
LOCK_C=""
PY_MINOR="$("${PY}" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true)"
if [[ -n "${PY_MINOR}" && -f "${ROOT_DIR}/locks/host-py${PY_MINOR}.txt" ]]; then
  LOCK_C="${ROOT_DIR}/locks/host-py${PY_MINOR}.txt"
  echo "[info] package lock: ${LOCK_C}"
fi

# W2.0: --staging runs a SECOND agent from this tree on 8092 (own jobs folder and log under evaluation/staging, no LAN
# beacon, no address note) so new agent code can be tried without restarting the production agent on 8091.
PORT="8091"
if [[ "${STAGING}" == "true" ]]; then
  PORT="8092"
  STAGING_DIR="${ROOT_DIR}/evaluation/staging"
  mkdir -p "${STAGING_DIR}"
  export OPENFIST_HOST_CONTROL_PORT="${PORT}"
  export OPENFIST_HOST_JOBS_DIR="${STAGING_DIR}/detached"
  export OPENFIST_HOST_SYNC_DIR="${STAGING_DIR}/sync"
  export OPENFIST_HOST_ADDRESS_NOTE="off"
  export OPENFIST_FLEET_ADVERTISE="off"
fi
# 10bc PU2b part 2: the restart door lets only the agent its supervisor runs restart itself. launchd's plist sets
# OPENFIST_SUPERVISED_BY=launchd (scripts/macos_services.py); a staging agent is never the supervised one. Keep
# start-host-control.ps1's rule identical (it sets task:<pid> only when Task Scheduler runs it).
if [[ "${STAGING}" == "true" ]]; then
  unset OPENFIST_SUPERVISED_BY
fi

# ---------- host-side keys from .env (parity with start-host-control.ps1; a key missing here never reaches the agent) ----------
HOST_KEYS="OPENFIST_HOST_CONTROL_API_KEY OPENFIST_HOST_FILE_ROOT OPENFIST_HOST_ALLOWED_PATHS OPENFIST_HOST_TYPING_GUARD \
OPENFIST_CDP_URL OPENFIST_BROWSER_PREFER_ATTACHED OPENFIST_BROWSER_ENGINE OPENFIST_BROWSER_PROFILE_DIR \
OPENFIST_BROWSER_CHANNEL OPENFIST_BROWSER_PROFILE OPENFIST_BROWSER_PROFILE_DIRECTORY \
OPENFIST_HOST_CONTROL_TRUST_PROFILE OPENFIST_HOST_CONTROL_ALLOWED_TOOLS OPENFIST_SCREENSHOT_DIR OPENFIST_HOST_READABLE_ROOTS OPENFIST_NET_PROBE_RESOLVERS OPENFIST_NET_PROBE_NAMES \
OPENFIST_FLEET_NAME OPENFIST_FLEET_STACK OPENFIST_FLEET_ADVERTISE OPENFIST_TLS_DOMAIN OPENFIST_TLS_PORT"
if [[ -f "${ROOT_DIR}/.env" ]]; then
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ "$line" =~ ^[[:space:]]*([A-Z0-9_]+)[[:space:]]*=[[:space:]]*(.*)$ ]] || continue
    k="${BASH_REMATCH[1]}"; v="${BASH_REMATCH[2]}"; v="${v%\"}"; v="${v#\"}"
    for hk in ${HOST_KEYS}; do
      if [[ "$k" == "$hk" && -n "$v" && -z "${!k:-}" ]]; then
        export "$k=$v"
        echo "[info] $k loaded from .env"
      fi
    done
  done < "${ROOT_DIR}/.env"
fi

if [[ "${INSTALL_DEPS}" == "true" ]]; then
  echo "[step] Installing host-control-agent dependencies..."
  "${PY}" -m pip install -r requirements.txt ${LOCK_C:+-c "${LOCK_C}"}
fi

# ---------- auto-defaults for OPENFIST_HOST_ALLOWED_PATHS ----------
if [[ -z "${OPENFIST_HOST_ALLOWED_PATHS:-}" ]]; then
  _home="${HOME:-/root}"
  if [[ "$(uname)" == "Darwin" ]]; then
    # macOS typical user-writable paths
    OPENFIST_HOST_ALLOWED_PATHS="${_home}/Documents:${_home}/Desktop:${_home}/Downloads:/tmp"
  else
    # Linux / WSL typical user-writable paths
    OPENFIST_HOST_ALLOWED_PATHS="${_home}/Documents:${_home}/Desktop:${_home}/Downloads:/tmp:/home"
  fi
  export OPENFIST_HOST_ALLOWED_PATHS
  echo "[info] Auto-set OPENFIST_HOST_ALLOWED_PATHS=${OPENFIST_HOST_ALLOWED_PATHS}"
fi

# ---------- auto-defaults for OPENFIST_BROWSER_PROFILE_DIR ----------
if [[ -z "${OPENFIST_BROWSER_PROFILE_DIR:-}" ]]; then
  OPENFIST_BROWSER_PROFILE_DIR="auto"
  export OPENFIST_BROWSER_PROFILE_DIR
  echo "[info] OPENFIST_BROWSER_PROFILE_DIR=auto (persistent profile at ~/.openfist/browser_profile)"
fi

# ---------- auto-defaults for OPENFIST_BROWSER_ENGINE ----------
# firefox is the cross-platform default. Supported: firefox, chromium, webkit
if [[ -z "${OPENFIST_BROWSER_ENGINE:-}" ]]; then
  OPENFIST_BROWSER_ENGINE="firefox"
  export OPENFIST_BROWSER_ENGINE
  echo "[info] OPENFIST_BROWSER_ENGINE=firefox (cross-platform default)"
fi

# 11da / 11fk.6: every dependency added after the install (zeroconf, pypdf ...) installs itself on the next start -- no manual
# step. deps_check.py prints what this Python lacks; only those are installed (pinned packages are never moved).
missing_deps="$("${PY}" deps_check.py requirements.txt 2>/dev/null || true)"
if [[ -n "${missing_deps}" ]]; then
  echo "[step] Installing new host-control-agent dependencies: $(echo ${missing_deps})"
  # shellcheck disable=SC2086 -- one requirement per word, as deps_check.py prints them
  "${PY}" -m pip install -q ${missing_deps} ${LOCK_C:+-c "${LOCK_C}"} >/dev/null 2>&1 || echo "[warn] could not install: $(echo ${missing_deps}); the agent starts without them"
fi

# Ensure the selected Playwright browser binary is installed
echo "[step] Ensuring Playwright ${OPENFIST_BROWSER_ENGINE} browser is installed..."
"${PY}" -m playwright install "${OPENFIST_BROWSER_ENGINE}" 2>/dev/null || true

echo "[info] Starting Open Fist host-control-agent on http://localhost:${PORT}$([[ "${STAGING}" == "true" ]] && echo ' (staging)')"
echo "[info] Press Ctrl+C to stop."

"${PY}" host_control_main.py
