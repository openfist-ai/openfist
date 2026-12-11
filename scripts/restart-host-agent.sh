#!/usr/bin/env bash
# restart-host-agent.sh -- the Mac's twin of restart-host-agent.ps1 (10bc PU2b part 2): restart the host agent under
# launchd, from outside the agent. The agent's restart door (host-control-agent/agent_restart.py) starts this script in a
# session of its own after a quiet minute; it asks launchd to restart the agent's job (launchctl kickstart -k), waits for
# a new boot id on /health (once more if none came) and writes the outcome to evaluation/agent-restart.json, which the
# new agent adds its boot and Python to. Keep restart-host-agent.ps1 in step.
set -uo pipefail

PORT="${1:-8091}"
WAIT_SECONDS="${2:-180}"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
STATE_FILE="${ROOT_DIR}/evaluation/agent-restart.json"
LABEL="com.openfist.host-control"
PYTHON="$(command -v python3 || command -v python || true)"

stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
boot() {
  curl -s -m 4 "http://127.0.0.1:${PORT}/health" 2>/dev/null \
    | "${PYTHON}" -c 'import json,sys; print((json.load(sys.stdin).get("agent_boot") or {}).get("id") or "")' 2>/dev/null || true
}
record() {   # record key=value ...: merged into the state file
  [[ -n "${PYTHON}" ]] || return 0
  "${PYTHON}" - "${STATE_FILE}" "$@" <<'PY'
import json, os, sys
path, pairs = sys.argv[1], sys.argv[2:]
try:
    with open(path, encoding="utf-8-sig") as f:
        st = json.load(f)
except Exception:
    st = {}
for pair in pairs:
    key, _, value = pair.partition("=")
    st[key] = value or None
os.makedirs(os.path.dirname(path), exist_ok=True)
with open(path + ".tmp", "w", encoding="utf-8") as f:
    json.dump(st, f, indent=1)
os.replace(path + ".tmp", path)
PY
}

BEFORE="$(boot)"
record state=restarting "restart_started=$(stamp)" "script_boot_before=${BEFORE}"
AFTER=""
for attempt in 1 2; do
  if [[ "${attempt}" == "1" ]]; then
    launchctl kickstart -k "gui/$(id -u)/${LABEL}" >/dev/null 2>&1 || true
  else
    launchctl kickstart "gui/$(id -u)/${LABEL}" >/dev/null 2>&1 || true
  fi
  end=$((SECONDS + WAIT_SECONDS))
  while (( SECONDS < end )); do
    sleep 3
    b="$(boot)"
    if [[ -n "${b}" && "${b}" != "${BEFORE}" ]]; then AFTER="${b}"; break; fi
  done
  [[ -n "${AFTER}" ]] && break
done
if [[ -n "${AFTER}" ]]; then
  record state=done "finished=$(stamp)" "boot_after_seen=${AFTER}" error=
  exit 0
fi
record state=failed "finished=$(stamp)" "error=no new boot on :${PORT} within ${WAIT_SECONDS} s, started twice"
exit 1
