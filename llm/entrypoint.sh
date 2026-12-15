#!/usr/bin/env bash
set -euo pipefail

MODEL="${OLLAMA_MODEL:-gemma4}"
export OLLAMA_HOST="${OLLAMA_HOST:-0.0.0.0:11434}"

# Forward GPU layer count to Ollama server when set
if [[ -n "${OLLAMA_NUM_GPU:-}" ]]; then
  export OLLAMA_NUM_GPU
  echo "[llm] GPU layers requested: OLLAMA_NUM_GPU=${OLLAMA_NUM_GPU}"
fi

# WSL2 GPU support: detect /dev/dxg and mounted WSL2 NVIDIA libs
if [[ -e /dev/dxg && -d /usr/lib/wsl/lib ]]; then
  echo "[llm] WSL2 GPU detected (/dev/dxg + /usr/lib/wsl/lib)"
  # Ensure WSL2 libs are on the library search path
  if [[ -z "${LD_LIBRARY_PATH:-}" ]]; then
    export LD_LIBRARY_PATH="/usr/lib/wsl/lib"
  elif [[ ":${LD_LIBRARY_PATH}:" != *":/usr/lib/wsl/lib:"* ]]; then
    export LD_LIBRARY_PATH="/usr/lib/wsl/lib:${LD_LIBRARY_PATH}"
  fi
  # Register WSL2 libs with ldconfig so dlopen() finds them (Ollama uses dlopen for NVML/CUDA)
  echo "/usr/lib/wsl/lib" > /etc/ld.so.conf.d/wsl2-gpu.conf 2>/dev/null || true
  ldconfig 2>/dev/null || true
  echo "[llm] LD_LIBRARY_PATH=${LD_LIBRARY_PATH}"
fi

# Quick GPU probe â€” informational only
if command -v nvidia-smi >/dev/null 2>&1; then
  echo "[llm] nvidia-smi detected:"
  nvidia-smi --query-gpu=name,memory.total --format=csv,noheader 2>/dev/null || echo "[llm]   (nvidia-smi query failed â€” GPU may be unavailable inside this container)"
elif [[ -e /dev/dxg ]]; then
  echo "[llm] WSL2 GPU mode â€” nvidia-smi not available but /dev/dxg present"
else
  echo "[llm] nvidia-smi not found â€” running in CPU-only mode"
fi

echo "[llm] Starting Ollama on ${OLLAMA_HOST}"
ollama serve &
OLLAMA_PID=$!

cleanup() {
  if kill -0 "$OLLAMA_PID" 2>/dev/null; then
    kill "$OLLAMA_PID" || true
    wait "$OLLAMA_PID" || true
  fi
}
trap cleanup EXIT INT TERM

echo "[llm] Waiting for Ollama API readiness..."
for _ in $(seq 1 120); do
  if curl -fsS "http://127.0.0.1:11434/api/tags" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

if ! curl -fsS "http://127.0.0.1:11434/api/tags" >/dev/null 2>&1; then
  echo "[llm] Ollama API did not become ready in time."
  exit 1
fi

echo "[llm] Ensuring model is available: ${MODEL}"
if ! ollama show "${MODEL}" >/dev/null 2>&1; then
  ollama pull "${MODEL}"
else
  echo "[llm] Model already present: ${MODEL}"
fi

# No custom Modelfile: the planner, verifier and skills rely on honest behaviour, not a persona.
echo "[llm] Using base model '${MODEL}' as-is (the custom Modelfile persona was removed: it baked a never-refuse persona into the planner)."

echo "[llm] Ready."
wait "$OLLAMA_PID"
