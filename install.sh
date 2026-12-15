#!/usr/bin/env bash
# OpenFist installer -- one command, no manual steps. macOS and Linux.
#
# This wrapper has exactly one job: find or install a Python, then hand off to
# scripts/install.py, which does the real work and is shared with Windows. Keeping the
# logic in one place is deliberate -- two shells implementing the same install is two
# installs that drift apart.
#
# Safe to run repeatedly: the installer is idempotent and is also the repair tool.
#
#   ./install.sh                 install or repair everything
#   ./install.sh --skip-image    leave the image backend out
#   ./install.sh --verify-only   health-check what is already installed
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

python_ok() {
  [ -x "$1" ] || command -v "$1" >/dev/null 2>&1 || return 1
  "$1" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3, 9) else 1)' >/dev/null 2>&1
}

find_python() {
  for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 && python_ok "$candidate"; then
      command -v "$candidate"; return 0
    fi
  done
  for base in /opt/homebrew/bin /usr/local/bin /usr/bin; do
    for minor in 13 12 11 10 9; do
      if [ -x "$base/python3.$minor" ] && python_ok "$base/python3.$minor"; then
        echo "$base/python3.$minor"; return 0
      fi
    done
  done
  return 1
}

install_python() {
  echo "[step] no suitable Python found; installing one..." >&2
  if [ "$(uname -s)" = "Darwin" ]; then
    if ! command -v brew >/dev/null 2>&1; then
      echo "[step] installing Homebrew (it is how macOS gets a Python without a GUI installer)" >&2
      NONINTERACTIVE=1 /bin/bash -c \
        "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" >&2
      for prefix in /opt/homebrew /usr/local; do
        [ -x "$prefix/bin/brew" ] && eval "$("$prefix/bin/brew" shellenv)"
      done
    fi
    brew install python@3.12 >&2 || true
  elif command -v apt-get >/dev/null 2>&1; then
    sudo apt-get update -qq >&2 && sudo apt-get install -y python3 python3-venv python3-pip >&2
  elif command -v dnf >/dev/null 2>&1; then
    sudo dnf install -y python3 python3-pip >&2
  elif command -v pacman >/dev/null 2>&1; then
    sudo pacman -Sy --noconfirm python python-pip >&2
  fi
  find_python
}

echo
echo "OpenFist installer ($(uname -s))"
echo

PYTHON="$(find_python || true)"
if [ -z "${PYTHON:-}" ]; then
  PYTHON="$(install_python || true)"
fi
if [ -z "${PYTHON:-}" ]; then
  echo "[FAIL] Could not find or install Python 3.9+."
  echo "       Install Python 3.9 or newer and re-run this script."
  exit 2
fi
echo "[ ok ] python                 $PYTHON"

exec "$PYTHON" "$ROOT/scripts/install.py" "$@"
