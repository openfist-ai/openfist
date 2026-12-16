"""10bg OC1: run one bench task through OpenClaw, the rival, so its numbers sit beside OpenFist's.

The owner, 2026-12-16 (REQUIREMENTS 11gd.6): OpenClaw on his PC is authorized for a head-to-head, in its own folder,
pointed at the local models, its downloads in the egress log. This module is the bench's one way to call it:
`run_bench.py --agent openclaw` swaps `run_agent` for `run` here and keeps everything else (the tasks, the checks,
the teardown, `--away-only`), so a results file compares with OpenFist's through `--compare`.

What it holds:
- OpenClaw runs from its own folder (default `evaluation/openclaw`: a portable Node in `node/`, the npm package in
  `app/`, its temp state in `tmp/`), never from the PC's global install or the owner's home.
- **No cloud model, structurally:** the child's environment drops every variable that looks like a key or a token
  (`*_API_KEY`, `*_TOKEN`, `*_SECRET`, ...) before adding the one placeholder Ollama wants, and the model is always
  `ollama/<name>`; `run` refuses any other provider.
- One task, one fresh `agent exec` (OpenClaw's ephemeral one-shot run): no memory carries from task to task.
- Its envelope becomes the bench's response shape: `final_response`, a `trace` of the tool names it reports,
  `status`, and its token counts.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO = Path(__file__).resolve().parents[2]
DEFAULT_DIR = REPO / "evaluation" / "openclaw"
DEFAULT_MODEL = "ollama/gemma4:26b"
OLLAMA_PLACEHOLDER = "ollama-local"   # Ollama's documented placeholder for a local host; not a credential
_SECRETISH = re.compile(r"(API_?KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|AUTH)", re.IGNORECASE)


def paths(root: Path = DEFAULT_DIR) -> Dict[str, Path]:
    node = root / "node" / ("node.exe" if os.name == "nt" else "bin/node")
    return {"root": root, "node": node, "cli": root / "app" / "node_modules" / "openclaw" / "openclaw.mjs",
            "tmp": root / "tmp", "state": root / "state"}


def available(root: Path = DEFAULT_DIR) -> str:
    """'' when OpenClaw can run from its folder, else what is missing."""
    p = paths(root)
    for key in ("node", "cli"):
        if not p[key].is_file():
            return f"OpenClaw's {key} is missing: {p[key]}"
    return ""


def child_env(root: Path = DEFAULT_DIR, base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The child's environment: nothing secret-shaped from ours, its state in its own folder, no self-update."""
    p = paths(root)
    env = {k: v for k, v in (os.environ if base is None else base).items() if not _SECRETISH.search(k)}
    env.update({
        "OPENCLAW_STATE_DIR": str(p["state"]),
        "OPENCLAW_CONFIG_PATH": str(p["state"] / "openclaw.json"),
        "OPENCLAW_NO_AUTO_UPDATE": "1",
        "TMP": str(p["tmp"]), "TEMP": str(p["tmp"]), "TMPDIR": str(p["tmp"]),
        "OLLAMA_API_KEY": OLLAMA_PLACEHOLDER,
        "PATH": str(p["node"].parent) + os.pathsep + env.get("PATH", ""),
    })
    return env


def command(goal: str, cwd: Path, model: str = DEFAULT_MODEL, timeout_s: float = 600.0,
            root: Path = DEFAULT_DIR) -> List[str]:
    """`--auth-env-only`: only the environment's keys (child_env leaves none but the Ollama placeholder), never
    stored or another CLI's credentials."""
    if not model.startswith("ollama/"):
        raise ValueError(f"OC1 runs OpenClaw on the local models only, not {model!r}")
    p = paths(root)
    return [str(p["node"]), str(p["cli"]), "agent", "exec", goal, "--model", model, "--json", "--auth-env-only",
            "--cwd", str(cwd), "--timeout", str(int(timeout_s))]


def parse_envelope(stdout: str) -> Dict[str, Any]:
    """The JSON envelope from stdout (the last top-level object; diagnostics go to stderr, but be lenient)."""
    text = (stdout or "").strip()
    start = text.find("{")
    while start != -1:
        try:
            return json.loads(text[start:])
        except ValueError:
            start = text.find("{", start + 1)
    return {}


def to_response(env: Dict[str, Any], stderr: str = "") -> Dict[str, Any]:
    """OpenClaw's envelope in the bench's response shape. A cleanup failure after a finished turn (Windows keeps the
    temp SQLite open: EBUSY) is the work done, so status follows the turn, not the exit code."""
    err = env.get("error") if isinstance(env.get("error"), dict) else {}
    status = str(env.get("status") or "error")
    if status == "error" and err.get("kind") == "cleanup" and env.get("final") is not None:
        status = "ok"
    tools = (env.get("toolSummary") or {}).get("tools") or []
    usage = env.get("usage") if isinstance(env.get("usage"), dict) else {}
    return {
        "final_response": str(env.get("final") or ""),
        "trace": [{"action": "run_tool", "tool": str(t)} for t in tools],
        "status": status,
        "run_id": env.get("sessionId"),
        "openclaw": {
            "tool_calls": (env.get("toolSummary") or {}).get("calls"),
            "assistant_turns": env.get("assistantTurns"),
            "prompt_tokens": usage.get("input"), "completion_tokens": usage.get("output"),
            "model": env.get("model"), "provider": env.get("provider"),
            "error": err.get("message", "")[:400] if err and err.get("kind") != "cleanup" else "",
        },
        "server_error": "" if env else (stderr or "")[-400:],
    }


def run(goal: str, timeout: float, cwd: Path, model: str = DEFAULT_MODEL,
        root: Path = DEFAULT_DIR) -> Tuple[Dict[str, Any], float, bool]:
    """One task through OpenClaw: (response, wall seconds, timed out). Never raises."""
    t0 = time.perf_counter()
    missing = available(root)
    if missing:
        return {"final_response": "", "trace": [], "status": "error", "server_error": missing}, 0.0, False
    paths(root)["tmp"].mkdir(parents=True, exist_ok=True)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        res = subprocess.run(command(goal, cwd, model, timeout, root), cwd=str(cwd), env=child_env(root),
                             capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=timeout + 60, creationflags=flags)
    except subprocess.TimeoutExpired:
        return {"final_response": "", "trace": [], "status": "timeout"}, time.perf_counter() - t0, True
    except (OSError, ValueError) as exc:
        return ({"final_response": "", "trace": [], "status": "error", "server_error": str(exc)[:400]},
                time.perf_counter() - t0, False)
    finally:
        sweep(root)
    env = parse_envelope(res.stdout)
    response = to_response(env, res.stderr)
    return response, time.perf_counter() - t0, response["status"] == "timeout"


def sweep(root: Path = DEFAULT_DIR) -> int:
    """Remove the one-shot runs' state OpenClaw left in its own tmp folder (on Windows its cleanup hits the SQLite file
    it still holds open: EBUSY). Only `openclaw-agent-exec-*` folders inside that folder; returns how many went."""
    gone = 0
    for d in paths(root)["tmp"].glob("openclaw-agent-exec-*"):
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
            gone += 0 if d.exists() else 1
    return gone


def usage(response: Dict[str, Any]) -> Dict[str, Any]:
    """The bench's usage row for an OpenClaw run: model round trips stand in for llm calls."""
    oc = response.get("openclaw") or {}
    return {"calls": oc.get("assistant_turns"), "prompt_tokens": oc.get("prompt_tokens"),
            "completion_tokens": oc.get("completion_tokens"), "per_phase": {}}
