#!/usr/bin/env bash
set -euo pipefail

# --- Rancher Desktop + Docker daemon bring-up -------------------------------
# 2026-09-10: this is the Mac/Linux mirror of start-stack.ps1's Windows path. The old
# version only checked that `docker` and Rancher Desktop were *installed*, then ran
# `docker compose up` and failed with a raw "Cannot connect to the Docker daemon" socket
# error when Rancher was simply closed. The owner runs Rancher Desktop (moby/dockerd engine,
# docker as the client): the script must START it if it is closed, WAIT for the daemon,
# and be idempotent (a no-op when the daemon is already up). Knobs mirror the .ps1:
OPENFIST_DAEMON_TIMEOUT_SECONDS="${OPENFIST_DAEMON_TIMEOUT_SECONDS:-120}"
OPENFIST_INITIAL_CHECK_SECONDS="${OPENFIST_INITIAL_CHECK_SECONDS:-5}"
OPENFIST_NO_AUTO_START="${OPENFIST_NO_AUTO_START:-false}"
# 11bq: the same switches as start-stack.ps1, spelled the shell way (env knobs work too):
#   --native              start the native shape without consulting Docker   (-Native)
#   --no-native-fallback  refuse the native shape when Docker is down         (-NoNativeFallback)
#   --restart             force the native service + runner to restart       (-Restart)
OPENFIST_NATIVE="${OPENFIST_NATIVE:-false}"
OPENFIST_NO_NATIVE_FALLBACK="${OPENFIST_NO_NATIVE_FALLBACK:-false}"
OPENFIST_RESTART="${OPENFIST_RESTART:-false}"
for arg in "$@"; do
  case "${arg}" in
    --native) OPENFIST_NATIVE=true ;;
    --no-native-fallback) OPENFIST_NO_NATIVE_FALLBACK=true ;;
    --restart) OPENFIST_RESTART=true ;;
    -h|--help)
      echo "usage: scripts/start-stack.sh [--native] [--no-native-fallback] [--restart]"
      echo "  Docker up -> rebuild + containers. Docker down -> the native shape (unless --no-native-fallback)."
      exit 0 ;;
    *) echo "[error] unknown option: ${arg}"; exit 2 ;;
  esac
done

os_kind() { uname -s 2>/dev/null || echo "unknown"; }

is_truthy_flag() {
  local v
  v="$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')"
  [[ "${v}" == "1" || "${v}" == "true" || "${v}" == "yes" || "${v}" == "on" ]]
}

# rdctl is the Rancher Desktop CLI. It is on PATH after a normal install; fall back to the
# bundled locations so a fresh install that has not re-sourced the shell still works.
find_rdctl() {
  if command -v rdctl >/dev/null 2>&1; then command -v rdctl; return 0; fi
  local candidates=(
    "${HOME}/.rd/bin/rdctl"
    "/Applications/Rancher Desktop.app/Contents/Resources/resources/darwin/bin/rdctl"
    "${HOME}/.local/bin/rdctl"
    "/opt/rancher-desktop/resources/resources/linux/bin/rdctl"
  )
  local c
  for c in "${candidates[@]}"; do
    [[ -x "${c}" ]] && { printf '%s' "${c}"; return 0; }
  done
  return 1
}

rancher_desktop_installed() {
  find_rdctl >/dev/null 2>&1 && return 0
  [[ -d "/Applications/Rancher Desktop.app" ]] && return 0
  command -v rancher-desktop >/dev/null 2>&1 && return 0
  return 1
}

# Rancher Desktop ships its own docker client; add its bin dir to PATH if `docker` is not
# found, so we never send the owner to install Docker Desktop (a different engine).
ensure_docker_cli_on_path() {
  if command -v docker >/dev/null 2>&1; then return 0; fi
  local bindirs=(
    "${HOME}/.rd/bin"
    "/Applications/Rancher Desktop.app/Contents/Resources/resources/darwin/bin"
    "/opt/rancher-desktop/resources/resources/linux/bin"
  )
  local d
  for d in "${bindirs[@]}"; do
    if [[ -x "${d}/docker" ]]; then
      PATH="${d}:${PATH}"; export PATH
      return 0
    fi
  done
  return 1
}

# A stray DOCKER_HOST/DOCKER_CONTEXT in the shell points the client at a daemon that is not
# Rancher's, producing the same "cannot connect" error even when Rancher is up. Same as the .ps1.
reset_conflicting_docker_env() {
  local v
  for v in DOCKER_HOST DOCKER_CONTEXT DOCKER_TLS_VERIFY DOCKER_CERT_PATH; do
    if [[ -n "${!v:-}" ]]; then
      echo "[warn] Ignoring ${v} from the current shell for this run."
      unset "${v}"
    fi
  done
}

use_rancher_desktop_context() {
  command -v docker >/dev/null 2>&1 || return 0
  local names
  names="$(docker context ls --format '{{.Name}}' 2>/dev/null || true)"
  printf '%s\n' "${names}" | grep -qx "rancher-desktop" || return 0
  local current
  current="$(docker context show 2>/dev/null || true)"
  [[ "${current}" == "rancher-desktop" ]] && return 0
  if docker context use rancher-desktop >/dev/null 2>&1; then
    echo "[info] Using Docker context: rancher-desktop"
  fi
}

# Readiness probe: `docker version` querying the SERVER version. `docker info` can emit benign
# warnings that read as failure; asking for Server.Version only succeeds once the daemon answers.
docker_daemon_ready() {
  docker version --format '{{.Server.Version}}' >/dev/null 2>&1
}

wait_for_docker_daemon() {
  local timeout="${1:-180}" label="${2:-wait}"
  local start now elapsed next=0
  start="$(date +%s)"
  while :; do
    if docker_daemon_ready; then return 0; fi
    now="$(date +%s)"; elapsed=$(( now - start ))
    if (( elapsed >= timeout )); then return 1; fi
    if (( elapsed >= next )); then
      echo "[${label}] Docker daemon not ready yet (${elapsed}s/${timeout}s)..."
      next=$(( elapsed + 10 ))
    fi
    sleep 2
  done
}

start_rancher_desktop() {
  local rdctl
  if rdctl="$(find_rdctl)"; then
    echo "[step] Starting Rancher Desktop via rdctl (moby engine, Kubernetes off)..."
    # --application.start-in-background returns without holding the terminal; we then wait on
    # the daemon ourselves. Non-zero here is not fatal -- fall through to launching the app.
    if "${rdctl}" start \
        --container-engine.name=moby \
        --kubernetes.enabled=false \
        --application.start-in-background \
        --no-modal-dialogs >/dev/null 2>&1; then
      return 0
    fi
    echo "[warn] 'rdctl start' did not succeed; launching the Rancher Desktop app instead."
  fi
  case "$(os_kind)" in
    Darwin)
      if open -a "Rancher Desktop" >/dev/null 2>&1; then return 0; fi
      ;;
    Linux)
      if command -v rancher-desktop >/dev/null 2>&1; then
        nohup rancher-desktop >/dev/null 2>&1 &
        return 0
      fi
      ;;
  esac
  return 1
}

install_rancher_desktop() {
  case "$(os_kind)" in
    Darwin)
      if command -v brew >/dev/null 2>&1; then
        echo "[step] Installing Rancher Desktop via Homebrew (cask: rancher)..."
        if brew install --cask rancher; then
          echo "[info] Rancher Desktop installed."
          return 0
        fi
        echo "[error] 'brew install --cask rancher' failed."
        return 1
      fi
      echo "[error] Rancher Desktop is not installed and Homebrew was not found."
      echo "[info]  Install it from https://rancherdesktop.io/ (or install Homebrew first), then re-run this script."
      return 1
      ;;
    *)
      echo "[error] Rancher Desktop is not installed."
      echo "[info]  Install it from https://rancherdesktop.io/ and re-run this script."
      return 1
      ;;
  esac
}

# The one entry point: guarantee a reachable Docker daemon, starting/installing Rancher as needed.
ensure_docker_daemon() {
  reset_conflicting_docker_env
  ensure_docker_cli_on_path || true
  use_rancher_desktop_context

  echo "[step] Validating Docker daemon availability..."
  if wait_for_docker_daemon "${OPENFIST_INITIAL_CHECK_SECONDS}" "check"; then
    echo "[info] Docker daemon is already running."
    return 0
  fi

  # Return 2 = fatal (refused, not installed, cannot launch): the native fallback still applies,
  # because "Docker is not here" is the very case it exists for. Return 1 = launched but not ready.
  if is_truthy_flag "${OPENFIST_NO_AUTO_START}"; then
    echo "[error] Docker daemon is unavailable and OPENFIST_NO_AUTO_START is set."
    return 2
  fi

  if ! rancher_desktop_installed; then
    echo "[warn] Rancher Desktop does not appear to be installed."
    install_rancher_desktop || return 2
  fi

  echo "[warn] Docker daemon is not reachable. Starting Rancher Desktop..."
  if ! start_rancher_desktop; then
    echo "[error] Could not start Rancher Desktop automatically."
    return 2
  fi

  # The client CLI and context only exist after Rancher has provisioned them on first launch.
  ensure_docker_cli_on_path || true
  use_rancher_desktop_context

  echo "[step] Waiting for Rancher Desktop's Docker daemon to become ready (up to ${OPENFIST_DAEMON_TIMEOUT_SECONDS}s)..."
  if ! wait_for_docker_daemon "${OPENFIST_DAEMON_TIMEOUT_SECONDS}" "startup"; then
    echo "[error] Docker daemon is still unavailable after ${OPENFIST_DAEMON_TIMEOUT_SECONDS}s."
    return 1
  fi
  echo "[info] Docker daemon is ready."
}

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
HOST_CONTROL_SCRIPT="${SCRIPT_DIR}/start-host-control.sh"
HOST_CONTROL_LOG="${ROOT_DIR}/.openfist-host-control.log"

cd "${ROOT_DIR}"

if [[ ! -f .env && -f .env.example ]]; then
  cp .env.example .env
  echo "[info] Created .env from .env.example"
fi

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

host_control_is_healthy() {
  if curl --fail --silent --show-error --max-time 3 "http://localhost:8091/health" >/dev/null 2>&1; then
    return 0
  fi
  return 1
}

ensure_stack_secrets() {
  # 11cw: a secret the stack needs and the installer would have generated (REQUIREMENTS.md 11cw). An
  # install that predates the key (an upgrade) gets it here, once, so there is never a manual step.
  # The value is never printed.
  local env_path="${ROOT_DIR}/.env" key value
  [[ -f "${env_path}" ]] || return 0
  for key in OPENFIST_MATRIX_REGISTRATION_TOKEN; do
    if grep -Eq "^[[:space:]]*${key}[[:space:]]*=[[:space:]]*[^[:space:]]" "${env_path}"; then continue; fi
    value="$(head -c 24 /dev/urandom | base64 | tr -d '=\n' | tr '+/' '-_')"
    if grep -Eq "^[[:space:]]*${key}[[:space:]]*=[[:space:]]*$" "${env_path}"; then
      sed -i.bak -E "s|^[[:space:]]*${key}[[:space:]]*=[[:space:]]*$|${key}=${value}|" "${env_path}" && rm -f "${env_path}.bak"
    else
      printf '%s=%s\n' "${key}" "${value}" >> "${env_path}"
    fi
    echo "[env] generated ${key} in .env"
  done
}

ensure_env_settings() {
  # 11ft: settings a newer build added reach this .env on every start, not only at install. install.py --env-only
  # appends what is missing (defaults only: never a secret, never a changed value, never a launcher's own key) and
  # prints "[env] added N settings: ..." when it added any. It never fails the start.
  local env_path="${ROOT_DIR}/.env" py
  [[ -f "${env_path}" ]] || return 0
  py="$(find_base_python)" || return 0
  "${py}" "${ROOT_DIR}/scripts/install.py" --env-only 2>&1 || echo "[env] settings backfill skipped"
  return 0
}

ensure_host_control_agent() {
  local enabled_raw
  enabled_raw="$(get_env_value "OPENFIST_HOST_CONTROL_ENABLED" "true")"

  if ! is_truthy "${enabled_raw}"; then
    return
  fi

  # 11dr: on a Mac the agent is a launchd job (scripts/install-services.sh): it starts at login and
  # restarts itself. Never start a second, unsupervised copy beside it -- register it if it is not yet
  # (a LaunchAgent needs no admin rights), or kick it if it is registered but not answering. An
  # unsupervised copy still holding the port from an older start is handed over by the registration.
  if [[ "$(uname)" == "Darwin" ]]; then
    local job="gui/$(id -u)/com.openfist.host-control"
    if ! launchctl print "${job}" >/dev/null 2>&1; then
      echo "[step] Registering the host control agent with launchd (starts at login, restarts itself)..."
      bash "${SCRIPT_DIR}/install-services.sh" || echo "[warn] launchd registration failed; see above"
    elif ! host_control_is_healthy; then
      echo "[step] Host control agent registered with launchd but not answering; restarting it..."
      launchctl kickstart -k "${job}" >/dev/null 2>&1 || true
    fi
    local waited=0
    while (( waited < 40 )); do
      if host_control_is_healthy; then
        echo "[info] Host control agent is reachable at http://localhost:8091 (supervised by launchd)"
        return
      fi
      waited=$((waited + 1)); sleep 1
    done
    echo "[warn] Host control agent is not answering yet: bash scripts/install-services.sh --status"
    return
  fi

  if host_control_is_healthy; then
    echo "[info] Host control agent already reachable at http://localhost:8091"
    return
  fi

  if [[ ! -x "${HOST_CONTROL_SCRIPT}" ]]; then
    echo "[warn] Host control start script not found or not executable: ${HOST_CONTROL_SCRIPT}"
    return
  fi

  echo "[step] Host control is enabled; starting host-control-agent in background..."
  nohup "${HOST_CONTROL_SCRIPT}" >"${HOST_CONTROL_LOG}" 2>&1 &

  local attempts=0
  while [[ ${attempts} -lt 20 ]]; do
    if host_control_is_healthy; then
      echo "[info] Host control agent is reachable at http://localhost:8091"
      return
    fi
    attempts=$((attempts + 1))
    sleep 1
  done

  echo "[warn] Host control agent is not reachable yet. UI desktop-control buttons may fail until http://localhost:8091/health is up."
}

# =============================================================================== native shape
# 11bn/11bq (Mac/Linux mirror of start-stack.ps1's native section). Docker is an optimisation
# (the runner's sandbox), not a dependency. When the daemon cannot be brought up -- or --native
# asks for it -- the service and runner run from their own venvs (.venv-service / .venv-runner,
# built by install.py or right here) against a native Ollama, on the same ports the containers
# use, and every line says NATIVE so the degraded shape is never mistaken for the normal one.
#   * the runner executes on this machine, not in a sandbox. run_command is left to the host agent.
#   * memory lives in data/native/openfist.db, not the container volume (PLAN.md 10r).
#   * the LLM is the native Ollama on :11434. If it is not installed there is no model; the
#     service still starts and /health says so.
# What this starts it records (data/native/<name>.pid: "<pid> <exe>") so it can stop exactly
# those and nothing else -- never by process name. A running native service whose build is not
# this checkout is restarted on its own (which-build.py decides); --restart forces it. Before
# compose brings the containers back, stop_native_stack hands the ports over.
NATIVE_SERVICE_PORT=8080
NATIVE_RUNNER_PORT=8090
NATIVE_OLLAMA_PORT=11434
NATIVE_LOG_DIR="${ROOT_DIR}/evaluation"
NATIVE_PID_DIR="${ROOT_DIR}/data/native"
SERVICE_VENV_PY="${ROOT_DIR}/.venv-service/bin/python"
RUNNER_VENV_PY="${ROOT_DIR}/.venv-runner/bin/python"

http_ok() {
  curl --fail --silent --max-time "${2:-3}" "$1" >/dev/null 2>&1
}

wait_http() {
  local url="$1" secs="$2" label="$3" deadline
  deadline=$(( $(date +%s) + secs ))
  while (( $(date +%s) < deadline )); do
    if http_ok "${url}"; then return 0; fi
    sleep 2
  done
  echo "[warn] ${label} did not answer at ${url} within ${secs}s"
  return 1
}

find_native_ollama() {
  if command -v ollama >/dev/null 2>&1; then command -v ollama; return 0; fi
  local c
  for c in /usr/local/bin/ollama /opt/homebrew/bin/ollama "/Applications/Ollama.app/Contents/Resources/ollama" /usr/bin/ollama; do
    [[ -x "${c}" ]] && { printf '%s' "${c}"; return 0; }
  done
  return 1
}

find_base_python() {
  local n named own chosen
  # 10bc PU3 part 2b (install.py's new_venv_base, PU1c): OpenFist's own interpreter first -- the base of the environment
  # the agent pointer names -- so a venv built here is on the minor the host lock is for; then the PC's Python.
  # PU5 part 3: between the two, the rest of the one ladder (scripts/pyruntime.py choose --no-heal: runtime.json's
  # previous, any environment under envs/ that starts, newest first; the PC's python only at or above the floor), the
  # base of the environment it names; it builds nothing. Keep start-stack.ps1's Find-BasePython identical.
  if [[ -f "${ROOT_DIR}/.openfist-python/agent-python.txt" ]]; then
    named="$(head -n 1 "${ROOT_DIR}/.openfist-python/agent-python.txt" | tr -d '\r')"
    if [[ -n "${named}" && -x "${named}" ]]; then
      own="$("${named}" -c 'import sys; print(sys._base_executable)' 2>/dev/null || true)"
      if [[ -n "${own}" && -x "${own}" ]]; then printf '%s\n' "${own}"; return 0; fi
    fi
  fi
  for n in python3 python; do
    command -v "${n}" >/dev/null 2>&1 || continue
    chosen="$("${n}" -B "${ROOT_DIR}/scripts/pyruntime.py" choose --no-heal 2>/dev/null | sed -n 's/^=== openfist python chosen: //p' | tail -n 1 | tr -d '\r' || true)"
    if [[ -n "${chosen}" && -x "${chosen}" ]]; then
      own="$("${chosen}" -c 'import sys; print(sys._base_executable)' 2>/dev/null || true)"
      if [[ -n "${own}" && -x "${own}" ]]; then printf '%s\n' "${own}"; return 0; fi
    fi
    if [[ -n "${chosen}" ]]; then break; fi
  done
  for n in python3 python; do
    if command -v "${n}" >/dev/null 2>&1 && [[ "$("${n}" -c 'import sys; print(sys.version_info[0])' 2>/dev/null)" == "3" ]]; then
      command -v "${n}"; return 0
    fi
  done
  return 1
}

lock_for() {
  # 10bc PU3 part 2b: prints locks/host-py<minor>.txt for this Python's minor when that lock exists (it covers the
  # service's and the runner's requirements: scripts/pylocks.py's "host"); nothing for another minor (as written).
  # Keep start-stack.ps1's Get-LockArgs identical.
  local minor
  minor="$("$1" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || true)"
  if [[ -n "${minor}" && -f "${ROOT_DIR}/locks/host-py${minor}.txt" ]]; then printf '%s' "${ROOT_DIR}/locks/host-py${minor}.txt"; fi
  return 0
}

# PU5 part 4b: the oldest Python the service's and the runner's code may run on (tests/test_py39_compat.py's FLOORS, their
# images' Python). start-stack.ps1's $nativeFloor and install.py's NATIVE_FLOOR are the same (tests/test_pu5_native_floor.py).
NATIVE_FLOOR="3.11"

python_minor() {
  # Prints "M.N" as the Python given says it; nothing when it does not answer (a venv whose base is gone).
  "$1" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null | tr -d '\r' | head -n 1 || true
}

at_native_floor() {
  # at_native_floor M.N: true when at or above NATIVE_FLOOR. Keep start-stack.ps1's Test-NativeFloor identical.
  local maj min
  [[ "$1" =~ ^([0-9]+)\.([0-9]+)$ ]] || return 1
  maj="${BASH_REMATCH[1]}"; min="${BASH_REMATCH[2]}"
  (( maj > ${NATIVE_FLOOR%%.*} || (maj == ${NATIVE_FLOOR%%.*} && min >= ${NATIVE_FLOOR#*.}) ))
}

ensure_native_venv() {
  # Prints the venv's python. 11bo: install.py builds these ahead of time, but "you pulled and did
  # not re-run the installer" is exactly the day the fallback is needed -- build them here too.
  # PU5 part 4b: a venv below its code's floor (or whose Python does not answer) is never started: where OpenFist's own
  # Python is installed the door's scripts/pyvenvs.py makes it again on it (the old one kept a week in
  # .openfist-python/kept/, put back on red); elsewhere it is set aside there and made new from a base at or above the
  # floor, or refused with why (the old one stays). Keep start-stack.ps1's Ensure-NativeVenv and install.py's
  # new_venv_base(floor=) the same.
  local venv="$1" req="$2" label="$3" py="$1/bin/python" base lock_c have n aside
  if [[ -x "${py}" ]]; then
    have="$(python_minor "${py}")"
    if at_native_floor "${have}"; then printf '%s' "${py}"; return 0; fi
    echo "[step] ${label} venv is on Python ${have:-that does not answer}, below its code's ${NATIVE_FLOOR}: making it again" >&2
    if [[ -f "${ROOT_DIR}/.openfist-python/runtime.json" ]]; then
      for n in python3 python; do
        command -v "${n}" >/dev/null 2>&1 || continue
        "${n}" -B "${ROOT_DIR}/scripts/pyruntime.py" run "${ROOT_DIR}/scripts/pyvenvs.py" move --venv "$(basename "${venv}")" >&2 || true
        break
      done
      have="$(python_minor "${py}")"
      if [[ -x "${py}" ]] && at_native_floor "${have}"; then printf '%s' "${py}"; return 0; fi
      echo "[FAIL] ${label} venv was not made again (python scripts/pyruntime.py run scripts/pyvenvs.py status says why)" >&2
      return 1
    fi
  fi
  if ! base="$(find_base_python)"; then
    echo "[FAIL] ${label} venv is missing and no Python 3 was found to build it" >&2
    return 1
  fi
  if ! at_native_floor "$(python_minor "${base}")"; then
    echo "[FAIL] ${label} venv needs Python ${NATIVE_FLOOR} or newer; the one found (${base}) is not: run the installer (python scripts/install.py), which installs OpenFist's own Python" >&2
    return 1
  fi
  if [[ -x "${py}" ]]; then
    aside="${ROOT_DIR}/.openfist-python/kept/$(basename "${venv}" | sed 's/^\.//')-${have:-unknown}-$(date -u +%Y%m%dT%H%M%SZ)"
    if ! mkdir -p "$(dirname "${aside}")" || ! mv "${venv}" "${aside}"; then
      echo "[FAIL] ${label} venv could not be set aside (a program may run from it): ${venv}" >&2
      return 1
    fi
    echo "[step] the old ${label} venv is kept in ${aside}" >&2
  fi
  echo "[step] building ${label} venv (first time only; ~1-2 min): ${venv}" >&2
  "${base}" -m venv "${venv}" >&2 || return 1
  if [[ -f "${req}" ]]; then
    "${py}" -m pip install --quiet --upgrade pip >/dev/null 2>&1 || true
    lock_c="$(lock_for "${py}")"
    if ! "${py}" -m pip install --quiet -r "${req}" ${lock_c:+-c "${lock_c}"} >&2; then
      echo "[FAIL] pip install failed for ${label} -- see the output above" >&2
      return 1
    fi
  fi
  printf '%s' "${py}"
}

read_dotenv_pairs() {
  # Compose hands the container every KEY=VALUE from .env; natively nothing does, so this does.
  [[ -f "${ROOT_DIR}/.env" ]] || return 0
  local line key val
  while IFS= read -r line || [[ -n "${line}" ]]; do
    line="${line%$'\r'}"
    [[ -z "${line}" || "${line}" == \#* || "${line}" != *=* ]] && continue
    key="${line%%=*}"; val="${line#*=}"
    val="${val%\"}"; val="${val#\"}"
    [[ -n "${key}" ]] && printf '%s=%s\n' "${key}" "${val}"
  done < "${ROOT_DIR}/.env"
}

record_native_pid() {
  mkdir -p "${NATIVE_PID_DIR}"
  printf '%s %s\n' "$2" "$3" > "${NATIVE_PID_DIR}/$1.pid"
}

start_hidden() {
  # start_hidden <exe> <name> <workdir> <envfile> [args...]: detached, logged, recorded.
  local exe="$1" name="$2" workdir="$3" envfile="$4" pid
  shift 4
  mkdir -p "${NATIVE_LOG_DIR}" "${NATIVE_PID_DIR}"
  # macOS ships bash 3.2: no mapfile, and an empty array under set -u needs the ${a[@]+...} idiom.
  local -a pairs=()
  local line
  if [[ -s "${envfile}" ]]; then
    while IFS= read -r line || [[ -n "${line}" ]]; do [[ -n "${line}" ]] && pairs+=("${line}"); done < "${envfile}"
  fi
  # exec in the subshell so $! IS the child's pid (a command substitution would hang on the pipe).
  ( cd "${workdir}" && exec env ${pairs[@]+"${pairs[@]}"} nohup "${exe}" "$@" \
      >"${NATIVE_LOG_DIR}/${name}.log" 2>"${NATIVE_LOG_DIR}/${name}.err.log" ) &
  pid=$!
  record_native_pid "${name}" "${pid}" "${exe}"
}

pid_args() {
  ps -o args= -p "$1" 2>/dev/null || true
}

port_listener_pid() {
  # Always exits 0: a missing listener is "no pid", not a failure (set -e + pipefail would exit).
  if command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"$1" -sTCP:LISTEN -t 2>/dev/null | head -n 1 || true
  elif command -v ss >/dev/null 2>&1; then
    ss -ltnp "sport = :$1" 2>/dev/null | sed -n 's/.*pid=\([0-9]*\).*/\1/p' | head -n 1 || true
  fi
  return 0
}

stop_native_child() {
  # stop_native_child <name> <url> <port> <exe> [loud]. Stops the recorded child -- only if its
  # pid still runs the exe that was recorded (pids get reused). With no record, the listener on
  # the port is the process, stopped only if it IS our venv's python; anything else is left alone.
  local name="$1" url="$2" port="$3" exe="$4" loud="${5:-}" pidfile pid rec_exe args
  pidfile="${NATIVE_PID_DIR}/${name}.pid"
  if [[ -f "${pidfile}" ]]; then
    read -r pid rec_exe < "${pidfile}" || true
  else
    pid="$(port_listener_pid "${port}")"
    [[ -n "${pid}" ]] || return 1
    args="$(pid_args "${pid}")"
    if [[ "${args}" == "${exe}"* ]]; then
      rec_exe="${exe}"
      echo "[info] ${name} has no recorded pid; :${port} is held by our venv python (pid ${pid})"
    else
      [[ -n "${loud}" ]] && echo "[warn] :${port} is held by '${args%% *}' (pid ${pid}), not ${exe} -- leaving it"
      return 1
    fi
  fi
  if kill -0 "${pid}" 2>/dev/null; then
    args="$(pid_args "${pid}")"
    if [[ -n "${args}" && "${args}" != "${rec_exe}"* ]]; then
      echo "[warn] pid ${pid} is now '${args%% *}', not ${rec_exe} -- not stopping it"
      return 1
    fi
    echo "[step] stopping ${name} (pid ${pid})"
    kill "${pid}" 2>/dev/null || true
    local waited=0
    while kill -0 "${pid}" 2>/dev/null && (( waited < 10 )); do sleep 1; waited=$(( waited + 1 )); done
    kill -0 "${pid}" 2>/dev/null && kill -9 "${pid}" 2>/dev/null || true
  else
    echo "[info] ${name} (pid ${pid}) is already gone"
  fi
  rm -f "${pidfile}"
  local deadline=$(( $(date +%s) + 15 ))
  while (( $(date +%s) < deadline )) && http_ok "${url}" 2; do sleep 1; done
  return 0
}

report_build_verdict() {
  # 11bq: "is what is answering the code I just started?" is answered HERE, at the end of the one
  # command, so nobody has to remember a second one. Waits briefly for the service to answer.
  local py="${SERVICE_VENV_PY}" deadline
  [[ -x "${py}" ]] || py="python3"
  # 11fe: a first start on a CPU-only machine can take minutes to answer (the model loads on the CPU), so wait up to
  # 3 minutes with a patient probe; "not answering yet" (exit 2) is said as that, not as a mismatch.
  local rc=0
  deadline=$(( $(date +%s) + 180 ))
  while (( $(date +%s) < deadline )) && ! http_ok "http://127.0.0.1:${NATIVE_SERVICE_PORT}/health" 10; do sleep 3; done
  echo ""
  "${py}" "${SCRIPT_DIR}/which-build.py" --url "http://127.0.0.1:${NATIVE_SERVICE_PORT}" || rc=$?
  if [[ ${rc} -eq 2 ]]; then
    echo "[warn] the service is not answering /health yet (still starting?) -- check again in a minute: python3 scripts/which-build.py"
  elif [[ ${rc} -ne 0 ]]; then
    echo "[warn] the running build does not match this checkout -- see above"
  fi
  return 0
}

report_open_address() {
  # 11fi: the address printed is the one a browser opens, checked the way a browser opens it. A browser tries every
  # address "localhost" has (::1 first on a Mac) and stops at the first that accepts the connection; Rancher Desktop on
  # a Mac publishes container ports on IPv4 only, so 127.0.0.1 answering (which-build's check) does not mean
  # http://localhost opens. browser-address.py says which address does.
  local url="http://localhost:${1}" py="${SERVICE_VENV_PY}" out="" use="" rc=0
  [[ -x "${py}" ]] || py="python3"
  if command -v "${py}" >/dev/null 2>&1; then
    out="$("${py}" "${SCRIPT_DIR}/browser-address.py" --url "${url}" 2>&1)" || rc=$?
    use="$(printf '%s\n' "${out}" | sed -n 's/^USE //p' | tail -n 1)" || true
  fi
  if [[ ${rc} -eq 3 && -n "${use}" ]]; then
    printf '%s\n' "${out}" | grep -v '^USE ' | sed 's/^/[warn] /' || true
    url="${use}"
  fi
  echo "[info] Open Fist: ${url}"
  return 0
}

stop_native_stack() {
  # Hands the ports back. Ollama stays -- not this repo's code, and reloading models costs a minute.
  local rc=1
  stop_native_child "native-service" "http://127.0.0.1:${NATIVE_SERVICE_PORT}/health" "${NATIVE_SERVICE_PORT}" "${SERVICE_VENV_PY}" "${1:-}" && rc=0
  stop_native_child "native-runner" "http://127.0.0.1:${NATIVE_RUNNER_PORT}/health" "${NATIVE_RUNNER_PORT}" "${RUNNER_VENV_PY}" "${1:-}" && rc=0
  return ${rc}
}

native_service_stale() {
  # which-build.py exit 1 = answering, but not this checkout. 0 = current, 2 = down.
  local rc=0
  "${SERVICE_VENV_PY}" "${SCRIPT_DIR}/which-build.py" --url "$1" >/dev/null 2>&1 || rc=$?
  [[ ${rc} -eq 1 ]]
}

start_native_stack() {
  local because="$1" restart="${2:-false}" service_py runner_py ollama ollama_url service_url why envfile
  mkdir -p "${NATIVE_LOG_DIR}" "${NATIVE_PID_DIR}" "${ROOT_DIR}/workspace"
  echo ""
  echo "[fallback] ${because}"
  echo "[fallback] Starting OpenFist in NATIVE mode (no containers)."
  service_py="$(ensure_native_venv "${ROOT_DIR}/.venv-service" "${ROOT_DIR}/openfist-service/requirements.txt" "service")" || return 1
  runner_py="$(ensure_native_venv "${ROOT_DIR}/.venv-runner" "${ROOT_DIR}/openfist-runner/requirements.txt" "runner")" || return 1

  echo ""
  echo "==== OpenFist NATIVE mode (no Docker) ===="
  echo "  runner executes on this machine, not in a sandbox"
  echo "  memory: data/native/openfist.db (separate from the container volume)"

  # ---- ollama
  ollama_url="http://127.0.0.1:${NATIVE_OLLAMA_PORT}"
  if http_ok "${ollama_url}/api/tags"; then
    echo "[ ok ] native ollama already answering on :${NATIVE_OLLAMA_PORT}"
  elif ollama="$(find_native_ollama)"; then
    echo "[step] starting native ollama (${ollama})"
    envfile="$(mktemp)"; printf 'OLLAMA_HOST=127.0.0.1:%s\n' "${NATIVE_OLLAMA_PORT}" > "${envfile}"
    start_hidden "${ollama}" "native-ollama" "${ROOT_DIR}" "${envfile}" serve
    rm -f "${envfile}"
    wait_http "${ollama_url}/api/tags" 60 "native ollama" || true
  else
    echo "[warn] no native Ollama found. The service will start with no model behind it;"
    echo "       install Ollama (https://ollama.com) to make the LLM survive Docker being down."
  fi

  # ---- restart? A native service that is up but running yesterday's code must be replaceable.
  service_url="http://127.0.0.1:${NATIVE_SERVICE_PORT}"
  if http_ok "${service_url}/health"; then
    why=""
    if [[ "${restart}" == "true" ]]; then why="--restart was requested"
    elif native_service_stale "${service_url}"; then why="the running service is not the code in this checkout"
    fi
    if [[ -n "${why}" ]]; then
      echo "[step] restarting the native service and runner: ${why}"
      stop_native_stack loud || true
    fi
  fi

  # ---- runner
  if http_ok "http://127.0.0.1:${NATIVE_RUNNER_PORT}/health"; then
    echo "[ ok ] runner already answering on :${NATIVE_RUNNER_PORT}"
  else
    echo "[step] starting the native runner on :${NATIVE_RUNNER_PORT}"
    envfile="$(mktemp)"
    { read_dotenv_pairs
      printf '%s\n' "RUNNER_HOST=127.0.0.1" "RUNNER_PORT=${NATIVE_RUNNER_PORT}" \
        "WORKSPACE_ROOT=${ROOT_DIR}/workspace" "OPENFIST_HOST_CONTROL_URL=http://127.0.0.1:8091" \
        "OPENFIST_RUNTIME_MODE=native" "PYTHONUNBUFFERED=1"; } > "${envfile}"
    start_hidden "${runner_py}" "native-runner" "${ROOT_DIR}/openfist-runner" "${envfile}" runner_main.py
    rm -f "${envfile}"
    wait_http "http://127.0.0.1:${NATIVE_RUNNER_PORT}/health" 45 "native runner" || true
  fi

  # ---- service
  if http_ok "${service_url}/health"; then
    echo "[ ok ] service already answering on :${NATIVE_SERVICE_PORT}"
  else
    echo "[step] starting the native service on :${NATIVE_SERVICE_PORT}"
    envfile="$(mktemp)"
    # What compose bind-mounts under /app, given by its repo path instead. Without these the
    # native service would start with no skills, no capability manifests and no model catalog.
    { read_dotenv_pairs
      printf '%s\n' "OPENFIST_HOST=127.0.0.1" "OPENFIST_PORT=${NATIVE_SERVICE_PORT}" \
        "OPENFIST_LLM_API=${ollama_url}" "OPENFIST_LLM_API_FALLBACKS=" \
        "OPENFIST_TOOL_RUNNER_URL=http://127.0.0.1:${NATIVE_RUNNER_PORT}" \
        "OPENFIST_HOST_CONTROL_URL=http://127.0.0.1:8091" "OPENFIST_ENV_FILE=${ROOT_DIR}/.env" \
        "OPENFIST_MEMORY_DB=${ROOT_DIR}/data/native/openfist.db" "OPENFIST_RUNTIME_MODE=native" \
        "OPENFIST_CAPABILITY_DIR=${ROOT_DIR}/capabilities" "OPENFIST_CAPABILITY_REPO_ROOT=${ROOT_DIR}" \
        "OPENFIST_SKILL_PACK_DIR=${ROOT_DIR}/skill-packs" "OPENFIST_MODEL_CATALOG=${ROOT_DIR}/model-catalog.json" \
        "OPENFIST_TLS_CA_FILE=${ROOT_DIR}/tls/data/caddy/pki/authorities/local/root.crt" "PYTHONUNBUFFERED=1"; } > "${envfile}"
    start_hidden "${service_py}" "native-service" "${ROOT_DIR}/openfist-service" "${envfile}" openfist_main.py
    rm -f "${envfile}"
    if ! wait_http "${service_url}/health" 90 "native service"; then
      echo "[FAIL] see evaluation/native-service.err.log"
      return 1
    fi
  fi

  echo ""
  echo "[ ok ] OpenFist is up in NATIVE mode."
  echo "       /health reports runtime_mode=native. When Docker is back, start-stack.sh returns to containers."
  report_build_verdict
  report_open_address "${NATIVE_SERVICE_PORT}"
  return 0
}
# =============================================================================== end native shape

# 11ft/11cw: .env first, in both shapes: settings a newer build added, then the secrets an upgrade lacks.
ensure_env_settings
ensure_stack_secrets

if is_truthy_flag "${OPENFIST_NATIVE}"; then
  # 11bn: chosen deliberately. Docker is not consulted at all.
  ensure_host_control_agent
  start_native_stack "--native was requested" "${OPENFIST_RESTART}" || exit 1
  exit 0
fi

# Guarantee a reachable Docker daemon (start/await Rancher Desktop) BEFORE anything that talks to
# Docker -- GPU detection (`docker info`) and `docker compose up` both assume it is up.
# 11bo/11bq: when it cannot be, the native shape is the answer, not a hint to click on things.
daemon_rc=0
ensure_docker_daemon || daemon_rc=$?
if [[ ${daemon_rc} -ne 0 ]]; then
  if is_truthy_flag "${OPENFIST_NO_NATIVE_FALLBACK}"; then
    echo "[next]  Open the Rancher Desktop app once and complete any first-run/permission dialogs."
    echo "[next]  Confirm Container Engine is set to 'dockerd (moby)' and shows as running, then re-run:"
    echo "[next]    bash scripts/start-stack.sh"
    exit 1
  fi
  ensure_host_control_agent
  if start_native_stack "Docker daemon is not available (rc=${daemon_rc})" "${OPENFIST_RESTART}"; then
    echo "[next] OpenFist is up natively. Fix Docker when convenient; re-run this script to return to containers."
    exit 0
  fi
  echo "[error] the native fallback did not start either -- see evaluation/native-*.log"
  exit 1
fi

echo "[step] Starting Open Fist agentic stack (Open Fist + Runner + LLM)..."

ensure_host_control_agent

get_gpu_passthrough_mode() {
  # Returns: "nvidia-runtime", "wsl2", "rocm", or "none"

  # 1. Docker daemon has the nvidia container runtime (bare-metal Linux)
  if docker info --format '{{.Runtimes}}' 2>/dev/null | grep -qi nvidia; then
    echo "[gpu] NVIDIA container runtime detected in Docker daemon" >&2
    if command -v nvidia-smi >/dev/null 2>&1; then
      local gpu_name
      gpu_name="$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -n1)" || true
      [[ -n "${gpu_name}" ]] && echo "[gpu] Host GPU: ${gpu_name}" >&2
    fi
    echo "nvidia-runtime"
    return 0
  fi

  # 2. WSL2 GPU passthrough via /dev/dxg (Rancher Desktop / Docker Desktop on Windows)
  if [[ -e /dev/dxg && -e /usr/lib/wsl/lib/libcuda.so ]]; then
    echo "[gpu] WSL2 GPU passthrough available (/dev/dxg + /usr/lib/wsl/lib)" >&2
    echo "wsl2"
    return 0
  fi

  # 3. 11fh: an AMD card on Linux through ROCm (the amdgpu driver's /dev/kfd)
  if [[ "$(os_kind)" == "Linux" && -e /dev/kfd ]]; then
    echo "[gpu] AMD ROCm device found (/dev/kfd)" >&2
    echo "rocm"
    return 0
  fi

  # 4. No GPU available
  if command -v nvidia-smi >/dev/null 2>&1; then
    local gpu_name
    gpu_name="$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -n1)" || true
    if [[ -n "${gpu_name}" ]]; then
      echo "[gpu] Host has NVIDIA GPU (${gpu_name}) but no supported GPU passthrough method found." >&2
      echo "[gpu] Install nvidia-container-toolkit for bare-metal Linux, or use WSL2 with /dev/dxg." >&2
    fi
  fi
  echo "none"
  return 0
}

COMPOSE_FILE_ARGS=(-f docker-compose.yml)
GPU_STACK_ENABLED="$(get_env_value "OPENFIST_ENABLE_GPU_STACK" "auto")"

GPU_MODE="none"
if [[ "$(printf '%s' "${GPU_STACK_ENABLED}" | tr '[:upper:]' '[:lower:]')" == "auto" ]]; then
  GPU_MODE="$(get_gpu_passthrough_mode)"
  if [[ "${GPU_MODE}" != "none" ]]; then
    echo "[gpu] OPENFIST_ENABLE_GPU_STACK=auto -> GPU detected (mode: ${GPU_MODE}), enabling GPU stack"
  else
    echo "[gpu] OPENFIST_ENABLE_GPU_STACK=auto -> no GPU detected, using CPU-only stack"
  fi
elif is_truthy "${GPU_STACK_ENABLED}"; then
  GPU_MODE="$(get_gpu_passthrough_mode)"
  [[ "${GPU_MODE}" == "none" ]] && echo "[warn] GPU forced on but no passthrough method detected; will attempt anyway"
fi

if [[ "${GPU_MODE}" == "nvidia-runtime" ]]; then
  if [[ -f "${ROOT_DIR}/docker-compose.gpu.yml" ]]; then
    echo "[gpu] Including docker-compose.gpu.yml for nvidia-runtime GPU passthrough"
    COMPOSE_FILE_ARGS+=(-f docker-compose.gpu.yml)
  else
    echo "[warn] nvidia-runtime detected but docker-compose.gpu.yml not found"
  fi
elif [[ "${GPU_MODE}" == "rocm" ]]; then
  if [[ -f "${ROOT_DIR}/docker-compose.rocm.yml" ]]; then
    echo "[gpu] Including docker-compose.rocm.yml for AMD ROCm"
    COMPOSE_FILE_ARGS+=(-f docker-compose.rocm.yml)
  fi
elif [[ "${GPU_MODE}" == "wsl2" ]]; then
  if [[ -f "${ROOT_DIR}/docker-compose.wsl2-gpu.yml" ]]; then
    echo "[gpu] Including docker-compose.wsl2-gpu.yml for WSL2 GPU passthrough"
    COMPOSE_FILE_ARGS+=(-f docker-compose.wsl2-gpu.yml)
  else
    echo "[warn] WSL2 GPU detected but docker-compose.wsl2-gpu.yml not found"
  fi
fi

# 11fh (REQUIREMENTS 11fj.13): this machine's own Ollama when the container cannot reach its GPU -- Apple's GPU through
# Metal on a Mac, an AMD or Intel card elsewhere. OPENFIST_LLM_RUNTIME: auto (a Mac, or no GPU passthrough, with Ollama
# installed) | native | container. The service talks to the native one; the container's stays as the fallback, moved to
# OPENFIST_CONTAINER_OLLAMA_PORT so the two never hold 11434 together.
NATIVE_LLM=""
LLM_RUNTIME="$(get_env_value "OPENFIST_LLM_RUNTIME" "auto" | tr '[:upper:]' '[:lower:]')"
native_llm_wanted() {
  case "${LLM_RUNTIME}" in
    native) return 0 ;;
    container) return 1 ;;
  esac
  find_native_ollama >/dev/null 2>&1 || return 1
  [[ "$(os_kind)" == "Darwin" ]] && return 0
  [[ "${GPU_MODE}" == "none" ]] && return 0
  return 1
}
if native_llm_wanted; then
  if NATIVE_LLM="$(find_native_ollama)"; then
    export OLLAMA_PORT="$(get_env_value "OPENFIST_CONTAINER_OLLAMA_PORT" "11435")"
    export OPENFIST_LLM_API="http://host.docker.internal:${NATIVE_OLLAMA_PORT}"
    export OPENFIST_LLM_API_FALLBACKS="http://llm:11434"
    [[ -f "${ROOT_DIR}/docker-compose.native-llm.yml" ]] && COMPOSE_FILE_ARGS+=(-f docker-compose.native-llm.yml)
    echo "[llm] using this machine's own Ollama (${NATIVE_LLM}) for the model; the container's moves to :${OLLAMA_PORT} as the fallback"
  else
    echo "[warn] OPENFIST_LLM_RUNTIME=native but no Ollama is installed here (https://ollama.com); the container runs the model"
  fi
elif [[ "$(os_kind)" == "Darwin" ]]; then
  echo "[llm] the container runs the model on the CPU (Docker can't reach a Mac's GPU). Install Ollama (https://ollama.com)"
  echo "      and start again to use this Mac's GPU through Metal."
fi

ensure_native_llm() {
  # After compose has moved the container's Ollama off 11434: the native one answers there, and has the model.
  [[ -n "${NATIVE_LLM}" ]] || return 0
  local url="http://127.0.0.1:${NATIVE_OLLAMA_PORT}" envfile model
  if ! http_ok "${url}/api/version" 3; then
    if [[ "$(os_kind)" == "Darwin" && -d "/Applications/Ollama.app" ]]; then
      open -g -a Ollama >/dev/null 2>&1 || true
    else
      envfile="$(mktemp)"; printf 'OLLAMA_HOST=127.0.0.1:%s\n' "${NATIVE_OLLAMA_PORT}" > "${envfile}"
      start_hidden "${NATIVE_LLM}" "native-ollama" "${ROOT_DIR}" "${envfile}" serve
      rm -f "${envfile}"
    fi
    wait_http "${url}/api/version" 60 "native ollama" || { echo "[warn] the native Ollama did not answer; the container's is the fallback"; return 0; }
  fi
  model="$(get_env_value "OLLAMA_MODEL" "gemma4")"
  if ! "${NATIVE_LLM}" list 2>/dev/null | awk 'NR>1 {print $1}' | grep -qx "${model}\(:latest\)\{0,1\}"; then
    mkdir -p "${ROOT_DIR}/evaluation"
    echo "[llm] pulling ${model} into this machine's Ollama in the background (log: evaluation/native-ollama-pull.log)"
    nohup "${NATIVE_LLM}" pull "${model}" > "${ROOT_DIR}/evaluation/native-ollama-pull.log" 2>&1 &
  fi
  return 0
}

# 11dn: the owner's metasearch (openfist-search) runs only while its switch is on: OPENFIST_SEARCH_BACKEND=searxng.
SEARCH_PROFILE_ARGS=()
if [[ "$(get_env_value "OPENFIST_SEARCH_BACKEND" "" | tr '[:upper:]' '[:lower:]')" == "searxng" ]]; then
  echo "[search] OPENFIST_SEARCH_BACKEND=searxng -> starting the metasearch container (openfist-search)"
  SEARCH_PROFILE_ARGS=(--profile search)
fi
# macOS bash 3.2 + set -u: an empty array must be expanded with the ${a[@]+...} idiom (11fb: this line stopped the Mac)
COMPOSE_FILE_ARGS+=(${SEARCH_PROFILE_ARGS[@]+"${SEARCH_PROFILE_ARGS[@]}"})

GPU_COMPOSE_INCLUDED=false
for arg in "${COMPOSE_FILE_ARGS[@]}"; do
  [[ "${arg}" == *"gpu"* ]] && GPU_COMPOSE_INCLUDED=true
done

COMPOSE_UP_ARGS=(up -d --build --force-recreate --remove-orphans)

run_compose_up() {
  local file_args=("$@")
  if docker compose version >/dev/null 2>&1; then
    if docker compose "${file_args[@]}" "${COMPOSE_UP_ARGS[@]}"; then
      return 0
    fi
    if command -v docker-compose >/dev/null 2>&1; then
      echo "[warn] 'docker compose' failed; retrying with 'docker-compose'..."
      if docker-compose "${file_args[@]}" "${COMPOSE_UP_ARGS[@]}"; then
        return 0
      fi
    fi
    return 1
  elif command -v docker-compose >/dev/null 2>&1; then
    docker-compose "${file_args[@]}" "${COMPOSE_UP_ARGS[@]}"
    return $?
  else
    echo "[error] Neither 'docker compose' nor 'docker-compose' is available."
    return 1
  fi
}

# 11bq: if a native fallback is still holding :8080/:8090 from an earlier run, compose would come
# up under it and fail to bind. Stop what this script recorded (or our venv python on the port).
if stop_native_stack; then
  echo "[step] a native stack was running; stopped it before the containers take the ports"
fi

if ! run_compose_up "${COMPOSE_FILE_ARGS[@]}"; then
  if [[ "${GPU_COMPOSE_INCLUDED}" == "true" ]]; then
    echo "[warn] GPU compose failed (nvidia driver may be unavailable in Docker). Retrying without GPU overlay..."
    if ! run_compose_up -f docker-compose.yml ${SEARCH_PROFILE_ARGS[@]+"${SEARCH_PROFILE_ARGS[@]}"}; then
      echo "[error] 'docker compose up' failed even without GPU overlay."
      exit 1
    fi
  else
    echo "[error] 'docker compose up' failed."
    exit 1
  fi
fi

# 11cf.2: every container "healthy" (each health check talks to itself) while the service could not reach
# the runner at all -- seen twice on 2026-09-27 after compose recreated the containers. A stack whose
# containers cannot see each other is not started: probe the mesh from inside the service container and
# climb the rungs -- restart the containers, then the engine.
test_container_mesh() {
  local timeout="${1:-90}" deadline bad
  deadline=$(( $(date +%s) + timeout ))
  while [[ $(date +%s) -lt ${deadline} ]]; do
    bad="$(printf '%s\n' "import socket" "bad=[]" "for h,p in (('openfist-runner',8090),('llm',11434)):" "    try:" "        s=socket.create_connection((h,p),4); s.close()" "    except Exception:" "        bad.append(h)" "print(','.join(bad) or 'ok')" | docker exec -i openfist python - 2>/dev/null | tail -n 1)" || bad=""
    if [[ "${bad}" == "ok" ]]; then echo ""; return 0; fi
    sleep 5
  done
  echo "${bad:-no answer from the service container}"
  return 1
}

ensure_container_mesh() {
  local unreachable
  unreachable="$(test_container_mesh 90)" && return 0
  echo "[warn] the service container cannot reach: ${unreachable} (every container reports healthy; this is the post-recreate mesh fault). Restarting the containers..."
  docker compose "${COMPOSE_FILE_ARGS[@]}" restart >/dev/null 2>&1 || true
  sleep 15
  unreachable="$(test_container_mesh 60)" && { echo "[info] container mesh restored by a container restart."; return 0; }
  echo "[warn] still unreachable after a container restart: ${unreachable}. Restarting the Docker engine..."
  local rdctl
  if rdctl="$(find_rdctl)"; then "${rdctl}" shutdown >/dev/null 2>&1 || true; sleep 5; fi
  start_rancher_desktop || true
  if ! wait_for_docker_daemon "${OPENFIST_DAEMON_TIMEOUT_SECONDS}" "mesh"; then
    echo "[error] the Docker engine did not come back after the mesh restart."; exit 1
  fi
  run_compose_up "${COMPOSE_FILE_ARGS[@]}" || { echo "[error] 'docker compose up' failed after the engine restart."; exit 1; }
  unreachable="$(test_container_mesh 90)" && { echo "[info] container mesh restored by an engine restart."; return 0; }
  echo "[error] the service still cannot reach ${unreachable} after an engine restart; the stack is up but not working."
  exit 1
}

ensure_container_mesh
ensure_native_llm

echo "[done] Stack started."
if [[ -n "${NATIVE_LLM}" ]]; then
  echo "[info] Ollama API (this machine's own): http://localhost:${NATIVE_OLLAMA_PORT}; the container's: http://localhost:${OLLAMA_PORT}"
else
  echo "[info] Ollama API: http://localhost:${OLLAMA_PORT:-11434}"
fi
echo "[info] Tool runner (host): http://localhost:${OPENFIST_RUNNER_PORT:-8090}"
echo "[info] Tool runner (internal Docker DNS): http://openfist-runner:8090"
report_build_verdict
report_open_address "${OPENFIST_PORT:-8080}"
