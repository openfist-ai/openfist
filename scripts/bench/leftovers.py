"""10bk NT2: no test leaves a window or a tab behind, and OpenFist cleans up after itself (REQUIREMENTS 11gi.5).

Found 12-21: the bench killed the Notepad it started (taskkill /F), and Windows 11 Notepad keeps every unsaved tab of
its last session in its LocalState, so each killed test tab came back on his next Notepad launch (33 tab files from
test runs 12-15 to 12-20). A night cut off mid-task (a yield terminates the bench) left the window itself.

One rule, the bench's own marks, never his:
- each task opens a mark (`begin`): when it started and which processes and Notepad tabs already existed;
- the task's teardown (`end`) closes what the task started, discards the Notepad tabs and window states that appeared
  during it, and returns whatever is still there: a leak fails the task;
- `sweep` (the start and end of every bench, the start of each night, right after a yield ends a bench) disposes what a
  mark left open by a run that never reached its teardown, and the tabs an earlier teardown could not discard yet.

Only things that appeared after a mark opened and within its task's time (start + the agent's timeout + a margin) are
the bench's; anything older or later is his. Tab files are deleted only while no Notepad runs (a running Notepad keeps
its own copy and would write it back); until then they stay on the ledger for the next sweep.

The first hard night with this in place (12-22) left every test Notepad on his desktop: the night runs as a standard
user, the agent starts apps with its own rights, and Windows refused each taskkill without the bench noticing. So a
process is closed through one door (`_kill`): taskkill, and where Windows refuses, the host agent that started it.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "evaluation" / "bench-leftovers.json"
BENCH_APPS = ("notepad", "mspaint", "calculatorapp", "calc", "wordpad", "write")
MARGIN_S = 120.0
TASK_WINDOW_S = 600.0 + MARGIN_S     # the longest a task can run (the bench's default agent timeout) when a mark says nothing


def notepad_state_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", "")) / "Packages" / "Microsoft.WindowsNotepad_8wekyb3d8bbwe" / "LocalState"


# ----------------------------------------------------------------------------- the machine, each read replaceable in tests
def _ps_processes() -> List[Dict[str, Any]]:
    """The running bench-app processes: pid, name (lower, no .exe), started (epoch seconds). Windows only."""
    if os.name != "nt":
        return []
    names = ",".join(f"'{n}'" for n in BENCH_APPS)
    ps = (f"Get-Process -ErrorAction SilentlyContinue | Where-Object {{ @({names}) -contains $_.ProcessName.ToLower() }} | "
          "ForEach-Object { try { '{0} {1} {2}' -f $_.Id, $_.ProcessName.ToLower(), "
          "[DateTimeOffset]::new($_.StartTime).ToUnixTimeSeconds() } catch { '{0} {1} 0' -f $_.Id, $_.ProcessName.ToLower() } }")
    try:
        from quiet_spawn import quiet_run   # host-control-agent: nothing OpenFist runs flashes a window
    except Exception:  # noqa: BLE001
        quiet_run = subprocess.run
    try:
        out = quiet_run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=30).stdout
    except Exception:  # noqa: BLE001
        return []
    rows = []
    for line in (out or "").splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0].isdigit():
            rows.append({"pid": int(parts[0]), "name": parts[1], "started": float(parts[2] or 0)})
    return rows


def _host_key() -> str:
    key = os.getenv("OPENFIST_HOST_CONTROL_API_KEY", "")
    if key:
        return key
    try:
        for line in (ROOT / ".env").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("OPENFIST_HOST_CONTROL_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def _host_kill(pid: int) -> bool:
    """The host agent closes it: it started the app, with rights this process may not have. False when it could not."""
    url = os.getenv("OPENFIST_HOST_CONTROL_URL", "http://127.0.0.1:8091").rstrip("/").replace("host.docker.internal", "127.0.0.1")
    body = json.dumps({"tool": "process_kill", "args": {"pid": int(pid)}}).encode("utf-8")
    try:
        req = urllib.request.Request(url + "/control", data=body,
                                     headers={"Content-Type": "application/json", "X-Openfist-Api-Key": _host_key()})
        with urllib.request.urlopen(req, timeout=20) as r:
            return bool(json.loads(r.read().decode("utf-8", "replace")).get("ok"))
    except Exception:  # noqa: BLE001 -- it stays on the list of what was left behind, which fails the task
        return False


def _taskkill(pid: int) -> bool:
    try:
        return subprocess.run(["taskkill", "/PID", str(int(pid)), "/F"], capture_output=True, text=True, timeout=10).returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _kill(pid: int) -> bool:
    """The bench's one way to end a process it started: True only when something says it ended."""
    if os.name != "nt":
        return False
    return _taskkill(pid) or _host_kill(pid)


class Machine:
    """What the sweep reads and changes. Tests pass a fake."""

    def __init__(self, state_dir: Optional[Path] = None, processes: Optional[Callable[[], List[Dict[str, Any]]]] = None,
                 kill: Optional[Callable[[int], Any]] = None, now: Callable[[], float] = time.time):
        # the module's functions are looked up here, at call time, so the suite's conftest fakes them for every test
        self.state_dir = state_dir or notepad_state_dir()
        self.processes = processes or _ps_processes
        self.kill = kill or _kill
        self.now = now

    def items(self, kind: str) -> Dict[str, float]:
        """Notepad's saved-session items of one kind ("TabState" / "WindowState"): id -> when its first file was made."""
        folder = self.state_dir / kind
        found: Dict[str, float] = {}
        try:
            files = list(folder.iterdir())
        except OSError:
            return found
        for f in files:
            if not f.is_file():
                continue
            ident = f.name.split(".", 1)[0]
            try:
                st = f.stat()
            except OSError:
                continue
            made = float(getattr(st, "st_birthtime", st.st_ctime))
            found[ident] = min(made, found.get(ident, made))
        return found

    def discard(self, kind: str, ident: str) -> bool:
        """Delete every file of one saved-session item. True when none is left."""
        ok = True
        for f in (self.state_dir / kind).glob(f"{ident}*"):
            if f.name.split(".", 1)[0] != ident:
                continue
            try:
                f.unlink()
            except OSError:
                ok = False
        return ok


KINDS = ("TabState", "WindowState")


# ----------------------------------------------------------------------------- the ledger
def _load(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: Path, data: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


class Ledger:
    def __init__(self, path: Optional[Path] = None, machine: Optional[Machine] = None):
        self.path = path or LEDGER
        self.m = machine or Machine()

    # -- a task's mark
    def begin(self, task: str, window_s: float = TASK_WINDOW_S) -> Dict[str, Any]:
        mark = {"task": task, "started": self.m.now(), "window_s": float(window_s),
                "pids": sorted(p["pid"] for p in self.m.processes()),
                **{kind: sorted(self.m.items(kind)) for kind in KINDS}}
        data = _load(self.path)
        data["open"] = mark
        _save(self.path, data)
        return mark

    def end(self, mark: Dict[str, Any], close: bool = True) -> List[str]:
        """The task's teardown: close what it started, discard its Notepad tabs; returns what is still there."""
        left = self._dispose(mark, close=close, until=self.m.now() + 1.0)
        data = _load(self.path)
        if (data.get("open") or {}).get("started") == mark.get("started"):
            data.pop("open", None)
        _save(self.path, self._keep_pending(data, left))
        return [f"{k}:{i}" for k, i in left.get("items", [])] + [f"{p['name']}:{p['pid']}" for p in left.get("procs", [])]

    def sweep(self) -> List[str]:
        """What an earlier run left: an open mark (a run cut off before its teardown) and tabs not yet discarded.
        Returns what it disposed."""
        data = _load(self.path)
        if not data.get("open") and not data.get("pending"):
            return []           # nothing of the bench's is waiting: no process read, no write
        done: List[str] = []
        mark = data.pop("open", None)
        left: Dict[str, Any] = {"items": [], "procs": []}
        if isinstance(mark, dict) and mark.get("started"):
            until = float(mark["started"]) + float(mark.get("window_s") or TASK_WINDOW_S)
            left = self._dispose(mark, close=True, until=until)
            done += left["killed"] + left["discarded"]
        pending = [(str(k), str(i)) for k, i in data.get("pending") or []] + [tuple(x) for x in left["items"]]
        data["pending"] = []
        notepad_up = self._notepad_running()
        for kind, ident in dict.fromkeys(pending):
            if notepad_up or not self.m.discard(kind, ident):
                data["pending"].append([kind, ident])
            elif f"{kind}:{ident}" not in done:
                done.append(f"{kind}:{ident}")
        if done:
            data["last_sweep"] = {"at": self.m.now(), "disposed": done[:50]}
        _save(self.path, data)
        return done

    # -- internals
    def _notepad_running(self) -> bool:
        return any(p.get("name") == "notepad" for p in self.m.processes())

    def _new_procs(self, mark: Dict[str, Any], until: float) -> List[Dict[str, Any]]:
        known = set(mark.get("pids") or [])
        start = float(mark.get("started") or 0)
        return [p for p in self.m.processes()
                if p["pid"] not in known and p.get("name") in BENCH_APPS
                and (not p.get("started") or start - 2.0 <= float(p["started"]) <= until)]

    def _new_items(self, mark: Dict[str, Any], until: float) -> List[tuple]:
        start = float(mark.get("started") or 0)
        out = []
        for kind in KINDS:
            known = set(mark.get(kind) or [])
            for ident, made in self.m.items(kind).items():
                if ident not in known and start - 2.0 <= made <= until:
                    out.append((kind, ident))
        return out

    def _dispose(self, mark: Dict[str, Any], close: bool, until: float) -> Dict[str, Any]:
        killed: List[str] = []
        if close:
            for p in self._new_procs(mark, until):
                self.m.kill(p["pid"])
                killed.append(f"{p['name']}:{p['pid']}")
        procs = self._new_procs(mark, until)
        left_items, discarded = [], []
        notepad_up = self._notepad_running()
        for kind, ident in self._new_items(mark, until):
            if notepad_up or not self.m.discard(kind, ident):
                left_items.append((kind, ident))
            else:
                discarded.append(f"{kind}:{ident}")
        return {"procs": procs, "items": left_items, "killed": killed, "discarded": discarded}

    @staticmethod
    def _keep_pending(data: Dict[str, Any], left: Dict[str, Any]) -> Dict[str, Any]:
        pending = [list(x) for x in data.get("pending") or []]
        for kind, ident in left.get("items", []):
            if [kind, ident] not in pending:
                pending.append([kind, ident])
        data["pending"] = pending
        return data


def sweep(path: Optional[Path] = None, machine: Optional[Machine] = None) -> List[str]:
    """The one call every run makes: dispose what an earlier run left. Never raises."""
    try:
        return Ledger(path, machine).sweep()
    except Exception:  # noqa: BLE001
        return []


def main(argv: Optional[Iterable[str]] = None) -> int:
    done = sweep()
    print("swept: " + (", ".join(done) if done else "nothing left behind"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
