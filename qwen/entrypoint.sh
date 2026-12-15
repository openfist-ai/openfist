#!/usr/bin/env bash
set -euo pipefail

MODEL="${OLLAMA_MODEL:-gemma4}"
export OLLAMA_HOST="${OLLAMA_HOST:-0.0.0.0:11434}"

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

echo "[llm] Ready."
wait "$OLLAMA_PID"
