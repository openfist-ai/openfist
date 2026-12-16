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
- **Desktop and browser tasks (OC1 part 2) go through its gateway:** OpenClaw's `computer` tool is hosted only by a
  gateway (`cua-computer` drives the gateway's own desktop), so `Gateway` starts one from its folder for the run
  (loopback, a fresh token held in memory only, its own state in `gw/`), each such task is one `agent` turn in a fresh
  session against it, and the run stops it. A refused or missing desktop path is OpenClaw's result, not worked around.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import uuid
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO = Path(__file__).resolve().parents[2]
DEFAULT_DIR = REPO / "evaluation" / "openclaw"
DEFAULT_MODEL = "ollama/gemma4:26b"
OLLAMA_PLACEHOLDER = "ollama-local"   # Ollama's documented placeholder for a local host; not a credential
GATEWAY_PORT = 18799                  # loopback only; not OpenClaw's default, so an installed one is never reached
# The bench classes whose tasks act on the desktop or a browser: OpenClaw runs those through its gateway.
GATEWAY_CLASSES = frozenset({"desktop", "browser", "uwp", "multi_app", "explorer", "office"})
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


def needs_gateway(task: Dict[str, Any]) -> bool:
    """A desktop or browser task: OpenClaw's computer tool exists only in a gateway-hosted turn."""
    tid = str(task.get("id") or "")
    return str(task.get("class") or "") in GATEWAY_CLASSES or tid.startswith(("desktop.", "browser."))


def gateway_config(model: str = DEFAULT_MODEL, port: int = GATEWAY_PORT) -> Dict[str, Any]:
    """The gateway's whole config (written to its own folder each start): local, loopback, the computer plugin on,
    the full tool profile (the coding profile leaves `computer` out), the local model as primary."""
    return {"gateway": {"mode": "local", "bind": "loopback", "port": port},
            "plugins": {"entries": {"cua-computer": {"enabled": True}}},
            "tools": {"profile": "full"},
            "agents": {"defaults": {"model": {"primary": model}}}}


def gateway_paths(root: Path = DEFAULT_DIR) -> Dict[str, Path]:
    gw = root / "gw"
    return {"root": gw, "state": gw / "state", "config": gw / "state" / "openclaw.json", "tmp": gw / "tmp",
            "log": gw / "gateway.log"}


def gateway_env(token: str, root: Path = DEFAULT_DIR, base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """child_env with the gateway's own state and the run's token (added after the secret filter, never stored)."""
    g = gateway_paths(root)
    env = child_env(root, base)
    env.update({"OPENCLAW_STATE_DIR": str(g["state"]), "OPENCLAW_CONFIG_PATH": str(g["config"]),
                "TMP": str(g["tmp"]), "TEMP": str(g["tmp"]), "TMPDIR": str(g["tmp"]),
                "OPENCLAW_GATEWAY_TOKEN": token})
    return env


def gateway_turn_command(goal: str, model: str = DEFAULT_MODEL, timeout_s: float = 600.0, session_id: str = "",
                         root: Path = DEFAULT_DIR) -> List[str]:
    """One turn against the gateway, in a session of its own (no memory carries from task to task)."""
    if not model.startswith("ollama/"):
        raise ValueError(f"OC1 runs OpenClaw on the local models only, not {model!r}")
    p = paths(root)
    return [str(p["node"]), str(p["cli"]), "agent", "--session-id", session_id or f"bench-{uuid.uuid4().hex[:12]}",
            "--message", goal, "--model", model, "--json", "--timeout", str(int(timeout_s))]


class Gateway:
    """OpenClaw's gateway for one bench run: started from its folder, loopback only, stopped (its whole process tree)
    when the run ends. The token lives in this object and the children's environments, never on disk."""

    def __init__(self, model: str = DEFAULT_MODEL, root: Path = DEFAULT_DIR, port: int = GATEWAY_PORT):
        if not model.startswith("ollama/"):
            raise ValueError(f"OC1 runs OpenClaw on the local models only, not {model!r}")
        self.model, self.root, self.port = model, root, port
        self.token = secrets.token_urlsafe(24)
        self.proc: Optional[subprocess.Popen] = None
        self.error = ""

    def env(self) -> Dict[str, str]:
        return gateway_env(self.token, self.root)

    def command(self) -> List[str]:
        p = paths(self.root)
        return [str(p["node"]), str(p["cli"]), "gateway", "run", "--port", str(self.port), "--bind", "loopback",
                "--auth", "token"]

    def start(self, ready_s: float = 180.0) -> str:
        """'' when the gateway answers on its port, else why not (also kept in self.error)."""
        missing = available(self.root)
        if missing:
            self.error = missing
            return missing
        if _port_open(self.port):
            self.error = f"port {self.port} is already in use; not starting a second gateway"
            return self.error
        g = gateway_paths(self.root)
        for key in ("state", "tmp"):
            g[key].mkdir(parents=True, exist_ok=True)
        g["config"].write_text(json.dumps(gateway_config(self.model, self.port), indent=2), encoding="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            log = open(g["log"], "ab")
            self.proc = subprocess.Popen(self.command(), cwd=str(g["root"]), env=self.env(), stdout=log,
                                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags)
            log.close()
        except OSError as exc:
            self.error = f"could not start OpenClaw's gateway: {exc}"[:400]
            return self.error
        deadline = time.time() + ready_s
        while time.time() < deadline:
            if self.proc.poll() is not None:
                self.error = f"OpenClaw's gateway exited ({self.proc.returncode}); see {g['log'].name}"
                return self.error
            if _port_open(self.port):
                return ""
            time.sleep(1.0)
        self.error = f"OpenClaw's gateway did not answer on port {self.port} in {int(ready_s)} s"
        self.stop()
        return self.error

    def stop(self) -> None:
        """The gateway and every process it started (its desktop helper): it does not follow its parent's lifetime."""
        proc, self.proc = self.proc, None
        if proc is None or proc.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()

    def __enter__(self) -> "Gateway":
        self.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.stop()


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.0):
            return True
    except OSError:
        return False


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


def from_gateway(reply: Dict[str, Any]) -> Dict[str, Any]:
    """A gateway `agent --json` reply ({runId, status, result: {payloads, meta: {agentMeta, toolSummary}}}) in
    `agent exec`'s envelope shape, so one `to_response` reads both."""
    if not isinstance(reply, dict) or not reply:
        return {}
    result = reply.get("result") if isinstance(reply.get("result"), dict) else {}
    meta = result.get("meta") if isinstance(result.get("meta"), dict) else {}
    am = meta.get("agentMeta") if isinstance(meta.get("agentMeta"), dict) else {}
    texts = [str(p.get("text") or "") for p in (result.get("payloads") or []) if isinstance(p, dict)]
    final = "\n".join(t for t in texts if t) or meta.get("finalAssistantVisibleText")
    status = str(reply.get("status") or "error")
    if meta.get("aborted") and status == "ok":
        status = "error"
    err = reply.get("error")
    return {"status": status, "final": final, "toolSummary": meta.get("toolSummary") or {},
            "usage": am.get("usage") if isinstance(am.get("usage"), dict) else {},
            "assistantTurns": am.get("assistantTurns"), "model": am.get("model"), "provider": am.get("provider"),
            "sessionId": am.get("sessionId") or reply.get("runId"),
            "error": err if isinstance(err, dict) else ({"message": str(err)} if err else None)}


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
        root: Path = DEFAULT_DIR, gateway: Optional[Gateway] = None) -> Tuple[Dict[str, Any], float, bool]:
    """One task through OpenClaw: (response, wall seconds, timed out). Never raises. With `gateway`, the task is one
    gateway-hosted turn (the desktop and browser tasks); a gateway that did not start is the task's failed result."""
    t0 = time.perf_counter()
    missing = available(root)
    if missing:
        return {"final_response": "", "trace": [], "status": "error", "server_error": missing}, 0.0, False
    if gateway is not None and (gateway.error or gateway.proc is None):
        why = gateway.error or "OpenClaw's gateway is not running"
        return {"final_response": "", "trace": [], "status": "error", "server_error": why}, 0.0, False
    paths(root)["tmp"].mkdir(parents=True, exist_ok=True)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    if gateway is not None:
        cmd, env = gateway_turn_command(goal, model, timeout, root=root), gateway.env()
    else:
        cmd, env = command(goal, cwd, model, timeout, root), child_env(root)
    try:
        res = subprocess.run(cmd, cwd=str(cwd), env=env,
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
    if gateway is not None:
        env = from_gateway(env)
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
