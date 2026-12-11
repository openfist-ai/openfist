"""agent_restart.py -- 10bc PU2b part 2: the host agent restarts itself under its supervisor, at a quiet minute.

Every restart of the production agent used to be hand-made: a separate scheduled task running a git-ignored script
(end the host task, start it), because a child of the agent ends with the agent. This is the shipped door, one owner-only
typed tool, `agent_restart`:

  * Only the agent its supervisor runs may restart itself. The launcher says so: `start-host-control.ps1` sets
    `OPENFIST_SUPERVISED_BY=task:<its pid>` only when its pid is the engine Task Scheduler reports for the running
    `\\OpenFist\\OpenFist Host Control` instance, and the Mac's launchd plist sets `launchd`; both start scripts clear it
    for a staging agent. The door checks the word again (Windows: the task still runs with that engine), so a staging
    agent, one started by hand or one whose launcher predates the marker is refused, and the answer says why.
  * A request waits for a quiet minute: no job of this agent running and no uncommitted agent code for `quiet_seconds`
    (60 by default); it gives up after `give_up_minutes`. One request at a time; `cancel` drops it.
  * Then the restart is handed to something outside the agent's process tree: on Windows an on-demand task,
    `\\OpenFist\\OpenFist Host Control Restart` (no trigger), registered by the door and running the shipped
    `scripts/restart-host-agent.ps1`; on the Mac `scripts/restart-host-agent.sh` in a session of its own (`launchctl
    kickstart -k`). The script waits for a new boot id on `/health` and writes the outcome in `agent-restart.json` beside
    the agent's jobs folder; the new agent adds its boot and interpreter there when it starts.
  * The agent follows OpenFist's Python by itself (`OPENFIST_AGENT_FOLLOW_PYTHON`, on by default): when
    `.openfist-python/agent-python.txt` names an interpreter other than the one it runs on (a night's switch, an
    `activate`, a `rollback`), a supervised agent asks the door once for that pointer. A start that fell back to the PC's
    Python (the start scripts' import check) does not ask again for the same pointer.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional

from pydantic import Field

import tool_specs
from quiet_spawn import quiet_popen, quiet_run

TASK_PATH = "\\OpenFist\\"
HOST_TASK = "OpenFist Host Control"
RESTART_TASK = "OpenFist Host Control Restart"
MAC_LABEL = "com.openfist.host-control"
MARKER = "OPENFIST_SUPERVISED_BY"
FOLLOW_SETTING = "OPENFIST_AGENT_FOLLOW_PYTHON"
OFF = {"0", "off", "false", "no"}
POLL_SECONDS = 5.0
FOLLOW_FIRST_SECONDS = 120.0       # a fresh boot settles first
FOLLOW_EVERY_SECONDS = 300.0
# What "uncommitted agent code" means: the agent, its launchers and this door's scripts.
AGENT_PATHS = ("host-control-agent", "scripts/start-host-control.ps1", "scripts/start-host-control.sh",
               "scripts/restart-host-agent.ps1", "scripts/restart-host-agent.sh")


def _utc(t: Optional[float] = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if t is None else t))


def same_path(a: Any, b: Any) -> bool:
    """Two spellings of one file (D:/x/python.exe and d:\\x\\python.exe on Windows)."""
    def norm(p: Any) -> str:
        text = str(p or "").strip()
        if os.name == "nt" or "\\" in text or (len(text) > 1 and text[1] == ":"):
            text = text.replace("/", "\\").lower()
        return os.path.normpath(text) if text else ""
    return bool(str(a or "").strip()) and norm(a) == norm(b)


def marker(env: Any) -> Dict[str, Any]:
    """The launcher's word: {"by": "task", "pid": 1234}, {"by": "launchd"} or {"by": ""}."""
    raw = str(env.get(MARKER, "") or "").strip()
    if raw.startswith("task:"):
        try:
            return {"by": "task", "pid": int(raw[5:])}
        except ValueError:
            return {"by": "", "raw": raw}
    if raw == "launchd":
        return {"by": "launchd"}
    return {"by": "", "raw": raw} if raw else {"by": ""}


ENGINE_PS = ("$s=New-Object -ComObject Schedule.Service;$s.Connect();"
             "foreach($r in $s.GetRunningTasks(1)){if($r.Path -eq '" + TASK_PATH + HOST_TASK + "'){$r.EnginePID}}")


def task_engine_pid(run: Callable[..., Any] = quiet_run) -> Optional[int]:
    """The pid of the PowerShell running the host task now (hidden tasks included), or None."""
    try:
        cp = run(["powershell", "-NoProfile", "-Command", ENGINE_PS], capture_output=True, text=True, timeout=30, check=False)
    except Exception:  # pylint: disable=broad-except
        return None
    for line in (getattr(cp, "stdout", "") or "").splitlines():
        if line.strip().isdigit():
            return int(line.strip())
    return None


def restart_task_script(root: Path) -> str:
    """Register (or refresh) the on-demand restart task and start it. Paths come from this install, never literals."""
    def q(text: str) -> str:
        return text.replace("'", "''")
    script = str(Path(root) / "scripts" / "restart-host-agent.ps1")
    return (
        "$ErrorActionPreference='Stop';"
        f"$a=New-ScheduledTaskAction -Execute 'powershell.exe' -Argument '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden "
        f"-File \"{q(script)}\"' -WorkingDirectory '{q(str(root))}';"
        "$u=[Security.Principal.WindowsIdentity]::GetCurrent().Name;"
        "$p=New-ScheduledTaskPrincipal -UserId $u -LogonType Interactive -RunLevel Highest;"
        "$s=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew "
        "-ExecutionTimeLimit (New-TimeSpan -Minutes 15) -Hidden;"
        f"Register-ScheduledTask -TaskPath '{TASK_PATH}' -TaskName '{RESTART_TASK}' -Action $a -Principal $p -Settings $s -Force "
        "-Description 'OpenFist: restarts the host agent under its task when the agent asks (agent_restart). Registered by the agent.' | Out-Null;"
        f"Start-ScheduledTask -TaskPath '{TASK_PATH}' -TaskName '{RESTART_TASK}';'started'"
    )


class Restarter:
    def __init__(self) -> None:
        self.root: Optional[Path] = None
        self.state_path: Optional[Path] = None
        self.running_jobs: Callable[[], List[Dict[str, Any]]] = lambda: []
        self.boot: Callable[[], Dict[str, Any]] = lambda: {}
        self.env: Any = os.environ         # the launcher's marker: this process's own environment, never .env
        self.setting: Callable[[str, str], str] = lambda name, default: os.getenv(name, default)
        self.platform = sys.platform
        self.python = sys.executable
        self.run: Callable[..., Any] = quiet_run
        self.popen: Callable[..., Any] = quiet_popen
        self.engine: Callable[[], Optional[int]] = lambda: task_engine_pid(self.run)
        self.now: Callable[[], float] = time.time
        self.sleep: Callable[[float], None] = time.sleep
        self.spawn: Callable[..., None] = lambda target, args: threading.Thread(
            target=target, args=args, name="openfist-agent-restart", daemon=True).start()
        self.lock = threading.Lock()
        self.pending: Optional[Dict[str, Any]] = None
        self._cancel = threading.Event()

    def bind(self, root: Path, state_path: Path, *, running_jobs: Callable[[], List[Dict[str, Any]]],
             boot: Callable[[], Dict[str, Any]], setting: Optional[Callable[[str, str], str]] = None) -> None:
        self.root, self.state_path, self.running_jobs, self.boot = Path(root), Path(state_path), running_jobs, boot
        if setting is not None:
            self.setting = setting

    # ------------------------------------------------------------------ the record
    def load(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8-sig")) if self.state_path else {}
            return data if isinstance(data, dict) else {}
        except Exception:  # pylint: disable=broad-except
            return {}

    def save(self, **fields: Any) -> Dict[str, Any]:
        st = self.load()
        st.update(fields)
        if self.state_path is not None:
            try:
                self.state_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.state_path.with_name(self.state_path.name + ".tmp")
                tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
                os.replace(str(tmp), str(self.state_path))
            except OSError:
                pass
        return st

    # ------------------------------------------------------------------ who may restart
    def supervision(self) -> Dict[str, Any]:
        m = marker(self.env)
        if m["by"] == "task":
            if not self.platform.startswith("win"):
                return {"supervised": False, "by": "task", "why": "the task marker on a machine that is not Windows"}
            engine = self.engine()
            if engine is None:
                return {"supervised": False, "by": "task", "why": f"the '{HOST_TASK}' task is not running"}
            if engine != m["pid"]:
                return {"supervised": False, "by": "task",
                        "why": f"the '{HOST_TASK}' task runs launcher {engine}, this agent's launcher is {m['pid']}"}
            return {"supervised": True, "by": "task", "why": f"started by the '{HOST_TASK}' task (launcher {engine})"}
        if m["by"] == "launchd":
            if self.platform != "darwin":
                return {"supervised": False, "by": "launchd", "why": "the launchd marker on a machine that is not a Mac"}
            return {"supervised": True, "by": "launchd", "why": f"started by launchd ({MAC_LABEL})"}
        return {"supervised": False, "by": "",
                "why": (f"not started by its supervisor ({MARKER} is not set: a staging agent, one started by hand, or a "
                        "launcher older than this door); restart it the way it was started")}

    # ------------------------------------------------------------------ a quiet minute
    def uncommitted(self) -> Optional[List[str]]:
        """Uncommitted agent code ([] = none), or None when git could not tell. No git, or no repo: nothing to protect."""
        if self.root is None:
            return []
        try:
            cp = self.run(["git", "-C", str(self.root), "status", "--porcelain", "--", *AGENT_PATHS],
                          capture_output=True, text=True, timeout=60, check=False,
                          env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
        except FileNotFoundError:
            return []
        except Exception:  # pylint: disable=broad-except
            return None
        if cp.returncode != 0:
            return [] if "not a git repository" in (cp.stderr or "").lower() else None
        return [ln for ln in (cp.stdout or "").splitlines() if ln.strip()]

    def busy(self) -> Optional[str]:
        """Why now is not a quiet moment, or None."""
        try:
            running = [j for j in (self.running_jobs() or []) if j.get("running", True)]
        except Exception:  # pylint: disable=broad-except
            return "could not list this agent's jobs"
        if running:
            names = ", ".join(str(j.get("label") or j.get("id") or "?")[:60] for j in running[:3])
            return f"{len(running)} job(s) running: {names}"
        code = self.uncommitted()
        if code is None:
            return "could not read git status"
        if code:
            return "uncommitted agent code: " + "; ".join(c.strip() for c in code[:3])
        return None

    # ------------------------------------------------------------------ the door
    def request(self, reason: str = "", quiet_seconds: int = 60, give_up_minutes: int = 360, source: str = "tool") -> Dict[str, Any]:
        sup = self.supervision()
        if not sup["supervised"]:
            return {"ok": False, "refused": sup["why"], "supervision": sup}
        with self.lock:
            if self.pending is not None:
                return {"ok": True, "already_pending": dict(self.pending)}
            now = self.now()
            self._cancel = threading.Event()
            self.pending = {"requested": _utc(now), "reason": (reason or "asked")[:200], "source": source,
                            "quiet_seconds": int(quiet_seconds), "give_up_at": _utc(now + give_up_minutes * 60.0),
                            "waiting_for": None}
            pending, cancel = self.pending, self._cancel
        boot = self.boot() or {}
        self.save(state="waiting", requested=pending["requested"], reason=pending["reason"], source=source,
                  boot_before=boot.get("id"), python_before=self.python, handed_off=None, finished=None, error=None,
                  boot_after=None, python_after=None)
        self.spawn(self.wait_then_hand_off, (pending, cancel, now + give_up_minutes * 60.0))
        return {"ok": True, "pending": dict(pending), "supervision": sup,
                "note": (f"This agent restarts under its supervisor after {int(quiet_seconds)} s with no job running and no "
                         "uncommitted agent code. Watch /health's agent_boot.id change; agent_restart status says what it waits for.")}

    def cancel(self) -> Dict[str, Any]:
        with self.lock:
            pending, self.pending = self.pending, None
            self._cancel.set()
        if pending is None:
            return {"ok": True, "cancelled": False, "note": "nothing was waiting"}
        self.save(state="cancelled", finished=_utc(self.now()))
        return {"ok": True, "cancelled": True, "was": pending}

    def wait_then_hand_off(self, pending: Dict[str, Any], cancel: threading.Event, give_up_at: float) -> Dict[str, Any]:
        quiet_since: Optional[float] = None
        while True:
            if cancel.is_set():
                return {"state": "cancelled"}
            now = self.now()
            if now >= give_up_at:
                return self._finish(pending, cancel, state="gave_up", error=f"no quiet minute by {pending['give_up_at']} "
                                    f"(last: {pending.get('waiting_for') or 'quiet'})")
            why = self.busy()
            pending["waiting_for"] = why
            if why:
                quiet_since = None
            else:
                quiet_since = now if quiet_since is None else quiet_since
                if now - quiet_since >= pending["quiet_seconds"]:
                    break
            self.sleep(POLL_SECONDS)
        sup = self.supervision()
        if not sup["supervised"]:
            return self._finish(pending, cancel, state="refused", error=sup["why"])
        result = self.hand_off(sup)
        if not result.get("ok"):
            return self._finish(pending, cancel, state="failed", error=result.get("error") or "the hand-off failed")
        return self._finish(pending, cancel, state="handed_off", how=result.get("how"))

    def _finish(self, pending: Dict[str, Any], cancel: threading.Event, **fields: Any) -> Dict[str, Any]:
        with self.lock:
            if cancel.is_set():
                return {"state": "cancelled"}
            if self.pending is pending:
                self.pending = None
        stamp = _utc(self.now())
        extra: Dict[str, Any] = {"handed_off": stamp} if fields.get("state") == "handed_off" else {"finished": stamp}
        if pending.get("source") == "pointer" and fields.get("state") in ("gave_up", "failed"):
            extra["followed"] = None          # the follow loop may ask again later for the same pointer
        self.save(**fields, **extra)
        return dict(fields)

    def hand_off(self, sup: Dict[str, Any]) -> Dict[str, Any]:
        root = self.root or Path.cwd()
        if sup.get("by") == "task":
            try:
                cp = self.run(["powershell", "-NoProfile", "-Command", restart_task_script(root)],
                              capture_output=True, text=True, timeout=60, check=False)
            except Exception as exc:  # pylint: disable=broad-except
                return {"ok": False, "error": f"could not start the restart task: {exc}"}
            if cp.returncode != 0 or "started" not in (cp.stdout or ""):
                return {"ok": False, "error": ((cp.stderr or cp.stdout or "").strip()[:300] or f"exit {cp.returncode}")}
            return {"ok": True, "how": f"task '{TASK_PATH}{RESTART_TASK}'"}
        if sup.get("by") == "launchd":
            script = root / "scripts" / "restart-host-agent.sh"
            try:
                self.popen(["bash", str(script)], cwd=str(root), start_new_session=True, close_fds=True)
            except Exception as exc:  # pylint: disable=broad-except
                return {"ok": False, "error": f"could not start {script.name}: {exc}"}
            return {"ok": True, "how": f"{script.name} (launchctl kickstart -k)"}
        return {"ok": False, "error": "no supervisor to hand the restart to"}

    # ------------------------------------------------------------------ at boot, and following OpenFist's Python
    def note_boot(self) -> None:
        """The new agent writes its boot and interpreter into a restart in flight; a wait that died with its agent is said."""
        st = self.load()
        boot = self.boot() or {}
        if st.get("state") in ("handed_off", "restarting", "done") and st.get("boot_before") != boot.get("id") and not st.get("boot_after"):
            self.save(boot_after=boot.get("id"), python_after=self.python, started_after=_utc(self.now()))
        elif st.get("state") == "waiting":
            self.save(state="interrupted", finished=_utc(self.now()), error="the agent stopped while the request waited")

    def pointer(self) -> str:
        if self.root is None:
            return ""
        try:
            return (self.root / ".openfist-python" / "agent-python.txt").read_text(encoding="utf-8-sig").splitlines()[0].strip()
        except (OSError, IndexError):
            return ""

    def follow_enabled(self) -> bool:
        return str(self.setting(FOLLOW_SETTING, "on") or "on").strip().lower() not in OFF

    def follow_once(self) -> Optional[Dict[str, Any]]:
        if not self.follow_enabled() or not marker(self.env)["by"]:
            return None
        named = self.pointer()
        if not named or not Path(named).exists() or same_path(named, self.python):
            return None
        if same_path(self.load().get("followed"), named):
            return None
        out = self.request(reason=f"OpenFist's Python moved to {named}", source="pointer")
        if out.get("ok") and "pending" in out:
            self.save(followed=named)
        return out

    def status(self) -> Dict[str, Any]:
        with self.lock:
            pending = dict(self.pending) if self.pending else None
        named = self.pointer()
        return {"ok": True, "supervision": self.supervision(), "pending": pending, "last": self.load(),
                "python": self.python, "pointer": named or None,
                "follow": {"enabled": self.follow_enabled(),
                           "differs": bool(named) and not same_path(named, self.python)}}

    def run_forever(self, stop: threading.Event) -> None:
        if stop.wait(FOLLOW_FIRST_SECONDS):
            return
        while True:
            try:
                self.follow_once()
            except Exception:  # pylint: disable=broad-except
                pass
            if stop.wait(FOLLOW_EVERY_SECONDS):
                return

    def start_in_background(self, stop: threading.Event) -> None:
        threading.Thread(target=self.run_forever, args=(stop,), name="openfist-follow-python", daemon=True).start()


RESTARTER = Restarter()


class AgentRestartArgs(tool_specs.ToolArgs):
    action: Literal["status", "request", "cancel"] = "status"
    reason: str = Field("", max_length=200)
    quiet_seconds: int = Field(60, ge=10, le=600, description="how long nothing may run before the restart")
    give_up_minutes: int = Field(360, ge=1, le=1440)


@tool_specs.register("agent_restart", AgentRestartArgs,
                     "Restart this host agent under its supervisor at a quiet minute (master key only): status, request, cancel.",
                     group="agent", owner_only=True)
def agent_restart(a: AgentRestartArgs) -> Dict[str, Any]:
    if a.action == "request":
        return RESTARTER.request(a.reason, a.quiet_seconds, a.give_up_minutes)
    if a.action == "cancel":
        return RESTARTER.cancel()
    return RESTARTER.status()
