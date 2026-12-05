"""shells.py -- wishlist W3.5 (A3): shells that persist between calls (REQUIREMENTS 11er).

Half of real technical work is interactive -- a REPL, an installer's question, a debugger, a database shell -- and a
fresh process per call drives none of it. A shell here is one long-lived process the agent keeps between calls:

- `shell_open {shell, cwd}` starts `powershell`, `pwsh`, `cmd`, `python`, `node` or `bash` and returns its id and its
  first output (a banner, a prompt).
- `shell_send {id, text}` writes a line (or raw text with `newline: false`) and returns what the shell printed after
  it: until `wait_for` (a regex) matches, or the output has been quiet for `quiet_ms`, or `timeout` (≤ 110 s).
- `shell_read {id, since}` reads on from a byte offset with the same waiting rules; `shell_close {id}` ends the shell
  and everything it started; `shell_list` shows the caller's shells.
- **Pipes, not a console** -- decided by a spike on desk-pc (2026-11-28): over plain pipes a Python REPL kept a
  function between sends, PowerShell kept `$x`, cmd kept its directory, and `Read-Host` and `choice` took a piped
  answer. ConPTY would add console semantics for the few programs that insist on one, at the price of parsing a
  repainting screen; it waits for such a program to turn up.
- Each shell is its own Job Object tree, ended with the shell, when it has been idle for 30 minutes (the agent's
  pump loop), or when the agent stops. Shells live in the agent's memory: an agent restart ends them.
- Scrollback is the last 1 MB per shell, addressed by absolute byte offsets (`next_offset`). At most 8 shells.
- A shell runs with the agent's own rights, so a scoped key may open one only if it may elevate (and its globs name
  `shell_*`); a scoped key sees only its own shells.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional

from pydantic import Field, model_validator

import proc_tree
import tool_specs
from job_tools import ToolError
from quiet_spawn import quiet_popen

SCROLLBACK = 1024 * 1024
MAX_SHELLS = 8
IDLE_SECONDS = float(os.getenv("OPENFIST_SHELL_IDLE_SECONDS", "") or 30 * 60)
SHELL_ID = r"^sh-[0-9a-f]{8}$"
Kind = Literal["powershell", "pwsh", "cmd", "python", "node", "bash"]


def argv_for(kind: str) -> List[str]:
    if kind == "powershell":
        return ["powershell", "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "-"]
    if kind == "pwsh":
        return ["pwsh", "-NoLogo", "-NoProfile", "-Command", "-"]
    if kind == "cmd":
        return ["cmd", "/q", "/k"]
    if kind == "python":
        return [shutil.which("python") or shutil.which("python3") or sys.executable, "-i", "-u", "-q"]
    if kind == "node":
        return [shutil.which("node") or "node", "-i"]
    return [shutil.which("bash") or "bash", "--noprofile", "--norc"]


class Context:
    def __init__(self, caller: Callable[[], str] = lambda: "owner", may_open: Callable[[], bool] = lambda: True,
                 resolve_cwd: Callable[[str], Path] = lambda p: Path(p or os.getcwd()), log: Callable[[str], None] = print) -> None:
        self.caller, self.may_open, self.resolve_cwd, self.log = caller, may_open, resolve_cwd, log


CTX = Context()


def bind(context: Context) -> None:
    global CTX
    CTX = context


class Shell:
    def __init__(self, kind: str, cwd: Path, key: str) -> None:
        self.id = "sh-" + secrets.token_hex(4)
        self.kind, self.cwd, self.key = kind, cwd, key
        self.buf = bytearray()
        self.base = 0                                           # absolute offset of buf[0]
        self.lock = threading.Lock()
        self.last_output = self.last_used = self.started = time.time()
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1", TERM="dumb")
        self.tree = proc_tree.Tree(None, kill_on_close=True)
        try:
            self.proc = quiet_popen(argv_for(kind), cwd=str(cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, env=env, **proc_tree.spawn_flags())
        except (OSError, ValueError) as exc:
            self.tree.release()
            raise ToolError(501, f"{kind} could not be started here ({exc})") from None
        self.tree.attach(self.proc.pid)
        proc_tree.resume(self.proc.pid)
        threading.Thread(target=self._pump, name=f"shell-{self.id}", daemon=True).start()

    def _pump(self) -> None:
        out = self.proc.stdout
        while True:
            try:
                chunk = out.read1(65536) if hasattr(out, "read1") else out.read(1)
            except (OSError, ValueError):
                break
            if not chunk:
                break
            with self.lock:
                self.buf += chunk
                if len(self.buf) > SCROLLBACK:
                    cut = len(self.buf) - SCROLLBACK
                    del self.buf[:cut]
                    self.base += cut
                self.last_output = time.time()

    @property
    def end(self) -> int:
        with self.lock:
            return self.base + len(self.buf)

    def read_from(self, since: int) -> Dict[str, Any]:
        with self.lock:
            start = max(since, self.base)
            data = bytes(self.buf[start - self.base:])
            end = self.base + len(self.buf)
        return {"text": data.decode("utf-8", "replace").replace("\r\n", "\n"), "from": start, "next_offset": end,
                "lost": max(0, self.base - since)}

    def alive(self) -> bool:
        return self.proc.poll() is None

    def send(self, data: bytes) -> None:
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise ToolError(409, f"shell {self.id} is not taking input ({exc}); it ended with {self.proc.poll()}") from None

    def close(self) -> int:
        n = self.tree.kill() if self.alive() else 0
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.tree.release()
        return n


SHELLS: Dict[str, Shell] = {}
_LOCK = threading.Lock()


def _get(sid: str) -> Shell:
    sh = SHELLS.get(sid)
    who = CTX.caller()
    if sh is None or (who != "owner" and sh.key != who):
        raise ToolError(404, f"no shell {sid}")
    sh.last_used = time.time()
    return sh


def collect(sh: Shell, since: int, wait_for: str, timeout: float, quiet_ms: int, began: Optional[float] = None) -> Dict[str, Any]:
    """Output from `since` until wait_for matches, the output has been quiet for quiet_ms (counted from the later of
    `began` and the last output), the shell ends, or timeout."""
    pat = re.compile(wait_for, re.M) if wait_for else None
    began = began or time.time()
    deadline = began + timeout
    reason = "timeout"
    while True:
        got = sh.read_from(since)
        now = time.time()
        if pat is not None and pat.search(got["text"]):
            reason = "match"
            break
        if pat is None and (now - max(began, sh.last_output)) * 1000 >= quiet_ms:
            reason = "quiet"
            break
        if not sh.alive():
            time.sleep(0.1)                                     # what it printed as it ended
            got = sh.read_from(since)
            reason = "ended"
            break
        if now >= deadline:
            break
        time.sleep(0.05)
    m = pat.search(got["text"]) if pat is not None else None
    return {"ok": True, "id": sh.id, "text": got["text"][-200000:], "next_offset": got["next_offset"], "reason": reason,
            "matched": m.group(0)[:500] if m else None, "alive": sh.alive(), "exit_code": sh.proc.poll(),
            "lost_bytes": got["lost"]}


class ShellOpenArgs(tool_specs.ToolArgs):
    shell: Kind = "powershell" if os.name == "nt" else "bash"
    cwd: str = ""
    quiet_ms: int = Field(500, ge=50, le=10000)


class ShellSendArgs(tool_specs.ToolArgs):
    id: str = Field(..., pattern=SHELL_ID)
    text: str = Field("", max_length=1_000_000)
    newline: bool = True
    wait_for: str = Field("", description="a regex in the output that ends the wait")
    timeout: float = Field(10.0, ge=0, le=110)
    quiet_ms: int = Field(500, ge=50, le=60000, description="without wait_for: return once nothing new came for this long")

    @model_validator(mode="after")
    def _regex(self) -> "ShellSendArgs":
        if self.wait_for:
            try:
                re.compile(self.wait_for)
            except re.error as exc:
                raise ValueError(f"wait_for is not a valid regular expression: {exc}") from None
        return self


class ShellReadArgs(tool_specs.ToolArgs):
    id: str = Field(..., pattern=SHELL_ID)
    since: int = Field(0, ge=0)
    wait_for: str = ""
    timeout: float = Field(0.0, ge=0, le=110)
    quiet_ms: int = Field(200, ge=0, le=60000)


class ShellIdArgs(tool_specs.ToolArgs):
    id: str = Field(..., pattern=SHELL_ID)


@tool_specs.register("shell_open", ShellOpenArgs, "Start a shell or REPL that persists between calls (powershell, pwsh, cmd, "
                     "python, node, bash); returns its id and first output.", group="shells")
def shell_open(a: ShellOpenArgs) -> Dict[str, Any]:
    if not CTX.may_open():
        raise ToolError(403, "a shell runs with the agent's own rights: this key may not elevate, so it may not open one")
    cwd = CTX.resolve_cwd(a.cwd)
    if not cwd.is_dir():
        raise ToolError(404, f"no folder {cwd}")
    with _LOCK:
        live = [s for s in SHELLS.values() if s.alive()]
        if len(live) >= MAX_SHELLS:
            raise ToolError(429, f"{len(live)} shells are open already (at most {MAX_SHELLS}); close one first")
        sh = Shell(a.shell, cwd, CTX.caller())
        SHELLS[sh.id] = sh
    CTX.log(f"SHELL {sh.id} opened: {a.shell} in {cwd}")
    out = collect(sh, 0, "", 10.0, a.quiet_ms)
    out.update({"shell": a.shell, "cwd": str(cwd)})
    return out


@tool_specs.register("shell_send", ShellSendArgs, "Type into a shell and read what it printed after: until wait_for, until "
                     "it goes quiet, or the timeout.", group="shells")
def shell_send(a: ShellSendArgs) -> Dict[str, Any]:
    sh = _get(a.id)
    since = sh.end
    began = time.time()
    sh.send((a.text + ("\n" if a.newline else "")).encode("utf-8"))
    return collect(sh, since, a.wait_for, a.timeout, a.quiet_ms, began=began)


@tool_specs.register("shell_read", ShellReadArgs, "A shell's output from a byte offset (next_offset of the last call), "
                     "optionally waiting for a regex.", group="shells", read_only=True)
def shell_read(a: ShellReadArgs) -> Dict[str, Any]:
    sh = _get(a.id)
    if not a.wait_for and a.timeout == 0:
        got = sh.read_from(a.since)
        return {"ok": True, "id": sh.id, "text": got["text"][-200000:], "next_offset": got["next_offset"], "reason": "now",
                "alive": sh.alive(), "exit_code": sh.proc.poll(), "lost_bytes": got["lost"]}
    return collect(sh, a.since, a.wait_for, a.timeout, a.quiet_ms)


@tool_specs.register("shell_close", ShellIdArgs, "End a shell and everything it started.", group="shells")
def shell_close(a: ShellIdArgs) -> Dict[str, Any]:
    sh = _get(a.id)
    with _LOCK:
        SHELLS.pop(sh.id, None)
    n = sh.close()
    CTX.log(f"SHELL {sh.id} closed ({n} process(es))")
    return {"ok": True, "id": sh.id, "processes_ended": n, "exit_code": sh.proc.poll()}


@tool_specs.register("shell_list", tool_specs.ToolArgs, "The caller's shells: kind, folder, alive, idle minutes.",
                     group="shells", read_only=True)
def shell_list(_a: Any) -> Dict[str, Any]:
    who = CTX.caller()
    now = time.time()
    return {"ok": True, "shells": [{"id": s.id, "shell": s.kind, "cwd": str(s.cwd), "alive": s.alive(), "exit_code": s.proc.poll(),
                                    "idle_minutes": round((now - s.last_used) / 60, 1), "bytes": s.end}
                                   for s in list(SHELLS.values()) if who == "owner" or s.key == who]}


def expire_idle(now: Optional[float] = None) -> List[str]:
    """The pump loop's chore: close shells nobody has used for IDLE_SECONDS, and forget ones that ended long ago."""
    now = time.time() if now is None else now
    gone = []
    for sid, sh in list(SHELLS.items()):
        if now - sh.last_used >= IDLE_SECONDS:
            with _LOCK:
                SHELLS.pop(sid, None)
            sh.close()
            CTX.log(f"SHELL {sid} closed after {IDLE_SECONDS / 60:g} idle minutes")
            gone.append(sid)
    return gone


def close_all() -> None:
    for sid, sh in list(SHELLS.items()):
        SHELLS.pop(sid, None)
        try:
            sh.close()
        except Exception:  # noqa: BLE001 - shutting down
            pass
