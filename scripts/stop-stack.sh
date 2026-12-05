#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"

cd "${ROOT_DIR}"

get_env_value() {
  local key="$1"
  local default_value="${2:-}"

  if [[ ! -f .env ]]; then
    printf '%s' "${default_value}"
    return
  fi

  local line
  line="$(grep -E "^${key}=" .env | tail -n 1 || true)"
  if [[ -z "${line}" ]]; then
    printf '%s' "${default_value}"
    return
  fi

  local value="${line#*=}"
  value="${value%\"}"
  value="${value#\"}"
  value="${value%\'}"
  value="${value#\'}"
  printf '%s' "${value}"
}

is_truthy() {
  local value
  value="$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')"
  [[ "${value}" == "1" || "${value}" == "true" || "${value}" == "yes" || "${value}" == "on" ]]
}

COMPOSE_FILE_ARGS=(-f docker-compose.yml)
GPU_STACK_ENABLED="$(get_env_value "OPENFIST_ENABLE_GPU_STACK" "false")"
if is_truthy "${GPU_STACK_ENABLED}" && [[ -f "${ROOT_DIR}/docker-compose.gpu.yml" ]]; then
  COMPOSE_FILE_ARGS+=(-f docker-compose.gpu.yml)
fi

# --------------------------------------------------------------------------- native shape first
# 11bq. The stack has two shapes (start-stack.sh --native, or the automatic fallback when Docker
# is down). "Stop" has to mean both, and the native one is stopped FIRST because on the day it is
# running, Docker is usually the thing that is broken -- compose down failing must not leave the
# native service up. Only what start-stack recorded (data/native/<name>.pid) or, failing a
# record, the listener on our port when it is our venv's own python. Never by process name.
NATIVE_PID_DIR="${ROOT_DIR}/data/native"

http_ok() { curl --fail --silent --max-time 2 "$1" >/dev/null 2>&1; }
pid_args() { ps -o args= -p "$1" 2>/dev/null || true; }
port_listener_pid() {
  if command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"$1" -sTCP:LISTEN -t 2>/dev/null | head -n 1 || true
  elif command -v ss >/dev/null 2>&1; then
    ss -ltnp "sport = :$1" 2>/dev/null | sed -n 's/.*pid=\([0-9]*\).*/\1/p' | head -n 1 || true
  fi
  return 0
}

stop_native_child() {
  local name="$1" port="$2" exe="$3" pidfile pid rec_exe args
  pidfile="${NATIVE_PID_DIR}/${name}.pid"
  if [[ -f "${pidfile}" ]]; then
    read -r pid rec_exe < "${pidfile}" || true
  else
    pid="$(port_listener_pid "${port}")"
    [[ -n "${pid}" ]] || return 1
    args="$(pid_args "${pid}")"
    if [[ "${args}" == "${exe}"* ]]; then rec_exe="${exe}"
    else echo "[warn] :${port} is held by '${args%% *}' (pid ${pid}), not ${exe} -- leaving it"; return 1
    fi
  fi
  if kill -0 "${pid}" 2>/dev/null; then
    args="$(pid_args "${pid}")"
    if [[ -n "${args}" && "${args}" != "${rec_exe}"* ]]; then
      echo "[warn] pid ${pid} is now '${args%% *}', not ${rec_exe} -- not stopping it"; return 1
    fi
    echo "[step] stopping ${name} (pid ${pid})"
    kill "${pid}" 2>/dev/null || true
    local waited=0
    while kill -0 "${pid}" 2>/dev/null && (( waited < 10 )); do sleep 1; waited=$(( waited + 1 )); done
    kill -0 "${pid}" 2>/dev/null && kill -9 "${pid}" 2>/dev/null || true
  fi
  rm -f "${pidfile}"
  local deadline=$(( $(date +%s) + 15 ))
  while (( $(date +%s) < deadline )) && http_ok "http://127.0.0.1:${port}/health"; do sleep 1; done
  return 0
}

STOPPED_NATIVE=false
stop_native_child "native-service" 8080 "${ROOT_DIR}/.venv-service/bin/python" && STOPPED_NATIVE=true
stop_native_child "native-runner" 8090 "${ROOT_DIR}/.venv-runner/bin/python" && STOPPED_NATIVE=true
[[ "${STOPPED_NATIVE}" == "true" ]] && echo "[done] native service + runner stopped (native Ollama left running)."

# --------------------------------------------------------------------------- containers
echo "[step] Stopping Open Fist agentic stack (Open Fist + Runner + LLM)..."

if ! docker version --format '{{.Server.Version}}' >/dev/null 2>&1; then
  if [[ "${STOPPED_NATIVE}" == "true" ]]; then
    echo "[info] Docker daemon is down; the native stack is what was running, and it is stopped."
    exit 0
  fi
  echo "[warn] Docker daemon is not reachable; nothing to stop there."
  exit 0
fi

if docker compose version >/dev/null 2>&1; then
  if ! docker compose "${COMPOSE_FILE_ARGS[@]}" down; then
    if command -v docker-compose >/dev/null 2>&1; then
      echo "[warn] 'docker compose' failed; retrying with 'docker-compose'..."
      docker-compose "${COMPOSE_FILE_ARGS[@]}" down
    else
      echo "[error] 'docker compose' failed and 'docker-compose' is not available."
      exit 1
    fi
  fi
elif command -v docker-compose >/dev/null 2>&1; then
  docker-compose "${COMPOSE_FILE_ARGS[@]}" down
else
  echo "[error] Neither 'docker compose' nor 'docker-compose' is available."
  exit 1
fi

echo "[done] Stack stopped."
