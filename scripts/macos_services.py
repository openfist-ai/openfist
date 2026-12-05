#!/usr/bin/env python3
"""macos_services.py -- 11dr: the Mac's host agent is supervised by launchd (2026-10-25).

    bash scripts/install-services.sh             # register with launchd and start (idempotent)
    bash scripts/install-services.sh --status    # what launchd and /health say
    bash scripts/install-services.sh --uninstall # remove the job

Why (the owner, 2026-10-25): "I want a way this agent to run always. if I restart the computer, make sure
Claude can always run commands just like this." On Windows the host agent is a Task Scheduler job
(scripts/install-services.ps1): it starts at logon, restarts on failure, and keeps running with the AI
stack shut down. On the Mac it was a `nohup` child of start-stack.sh: alive until the next restart or
logout, and nothing brought it back. It had also been started before the install generated its API key,
so it answered with no key at all.

launchd is the Mac's supervisor. A LaunchAgent in the user's GUI domain (~/Library/LaunchAgents) is the
counterpart of the Windows task: it runs as the logged-in user in the interactive session -- the agent
drives the real desktop and uses the owner's keys, which a root LaunchDaemon could not -- at login
(RunAtLoad), and launchd restarts it whenever it exits (KeepAlive), throttled so a broken build cannot
spin. After a restart it is back as soon as the owner logs in, as on the PC.

Rules this file keeps:
  * The plist holds no secret. The API key stays in .env; start-host-control.sh loads it at every start.
  * No install path is typed anywhere (11q): everything derives from this checkout's location.
  * launchd gives a job a bare PATH, so the plist pins the interpreter the agent runs today (the venv's
    if there is one, else whichever `python` the installing shell resolves), by its directory.
  * One supervisor per port. An unsupervised copy (start-stack.sh's old nohup child) is handed over:
    stopped once launchd owns the job, so the two never take turns killing each other (11ab on Windows).

Standard library only; runs on the Python that ships with the Xcode command line tools.
"""
from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Dict, List, Optional, Sequence

LABEL = "com.openfist.host-control"
ROOT = Path(__file__).resolve().parents[1]
PORT = int(os.environ.get("OPENFIST_HOST_CONTROL_PORT", "8091") or 8091)
HEALTH = f"http://127.0.0.1:{PORT}/health"
THROTTLE_SECONDS = 10


def plist_path(home: Path) -> Path:
    return home / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def log_path(root: Path) -> Path:
    # The log start-stack.sh has always written, so there is one place to look
    return root / ".openfist-host-control.log"


def job_path(python_dir: str, home: Path) -> str:
    """PATH for the job: the agent's interpreter first, then the usual tool places."""
    dirs = [python_dir, str(home / ".pyenv" / "shims"), str(home / ".pyenv" / "bin"),
            "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    seen: List[str] = []
    for d in dirs:
        if d and d not in seen:
            seen.append(d)
    return ":".join(seen)


def plist_for(root: Path, home: Path, python_dir: str) -> bytes:
    """The LaunchAgent for the host agent. Pure: everything comes from the arguments. launchd paths are POSIX paths
    whatever machine builds the plist (the suite also runs on the Windows stack's pre-push hook)."""
    root, home = PurePosixPath(Path(root).as_posix()), PurePosixPath(Path(home).as_posix())
    log = str(log_path(root))
    doc = {
        "Label": LABEL,
        "ProgramArguments": ["/bin/bash", str(root / "scripts" / "start-host-control.sh")],
        "WorkingDirectory": str(root / "host-control-agent"),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": THROTTLE_SECONDS,
        "ProcessType": "Interactive",
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "EnvironmentVariables": {
            "PATH": job_path(python_dir, home),
            "HOME": str(home),
            "PYENV_ROOT": str(home / ".pyenv"),
            "PYTHONUNBUFFERED": "1",
            "LANG": "en_US.UTF-8",
            "OPENFIST_SUPERVISED_BY": "launchd",
        },
    }
    return plistlib.dumps(doc, sort_keys=False)


def handover_pids(holders: Sequence[int], supervised_pid: Optional[int]) -> List[int]:
    """Which processes holding the agent's port to stop: every one launchd did not start."""
    return [p for p in holders if p and p != supervised_pid]


# ----------------------------------------------------------------------------- the machine

def _run(cmd: Sequence[str], timeout: int = 30) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(list(cmd), 127, "", str(exc))


def domain() -> str:
    return f"gui/{os.getuid()}"


def agent_python(root: Path) -> str:
    """The interpreter the agent should run on: the install's venv, else this shell's `python`."""
    for cand in (root / ".venv-host" / "bin" / "python", ):
        if cand.is_file():
            return str(cand)
    for name in ("python", "python3"):
        found = shutil.which(name)
        if found:
            r = _run([found, "-c", "import sys; print(sys.executable)"])
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
    return "/usr/bin/python3"


def job_state() -> Dict[str, str]:
    """{'loaded': 'yes'|'no', 'state': ..., 'pid': ..., 'last exit code': ...} from launchctl print."""
    r = _run(["launchctl", "print", f"{domain()}/{LABEL}"])
    out: Dict[str, str] = {"loaded": "yes" if r.returncode == 0 else "no"}
    for line in r.stdout.splitlines():
        line = line.strip()
        for key in ("state", "pid", "last exit code"):
            if line.startswith(key + " = "):
                out[key] = line.split(" = ", 1)[1].strip()
    return out


def port_holders() -> List[int]:
    r = _run(["lsof", "-nP", f"-iTCP:{PORT}", "-sTCP:LISTEN", "-t"])
    return [int(x) for x in r.stdout.split() if x.strip().isdigit()]


def healthy(wait_s: float) -> bool:
    deadline = time.time() + wait_s
    while True:
        try:
            with urllib.request.urlopen(HEALTH, timeout=3) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            pass
        if time.time() >= deadline:
            return False
        time.sleep(1)


def install(start: bool = True) -> int:
    home = Path.home()
    python = agent_python(ROOT)
    target = plist_path(home)
    target.parent.mkdir(parents=True, exist_ok=True)
    new = plist_for(ROOT, home, str(Path(python).parent))
    changed = not target.is_file() or target.read_bytes() != new
    if changed:
        target.write_bytes(new)
        os.chmod(target, 0o644)
    print(f"[launchd] {'wrote' if changed else 'unchanged'} {target} (python: {python})")
    st = job_state()
    if st["loaded"] == "yes" and changed:
        _run(["launchctl", "bootout", f"{domain()}/{LABEL}"])
        time.sleep(1)
        st = job_state()
    if st["loaded"] != "yes":
        r = _run(["launchctl", "bootstrap", domain(), str(target)])
        if r.returncode != 0 and job_state()["loaded"] != "yes":
            print(f"[launchd] bootstrap failed: {(r.stderr or r.stdout).strip()}")
            return 1
    _run(["launchctl", "enable", f"{domain()}/{LABEL}"])
    if not start:
        return 0
    # Hand the port over: whatever holds it that launchd did not start is stopped; launchd's own copy
    # (which could not bind while the old one held the port) comes up within ThrottleInterval.
    for _ in range(3):
        sup = job_state().get("pid")
        others = handover_pids(port_holders(), int(sup) if sup and sup.isdigit() else None)
        if not others:
            break
        for pid in others:
            print(f"[launchd] stopping the unsupervised agent on :{PORT} (pid {pid})")
            _run(["kill", str(pid)])
        time.sleep(2)
    _run(["launchctl", "kickstart", f"{domain()}/{LABEL}"])
    ok = healthy(THROTTLE_SECONDS * 4 + 30)
    st = job_state()
    print(f"[launchd] {LABEL}: state={st.get('state', '?')} pid={st.get('pid', '-')} "
          f"health={'ok' if ok else 'NOT ANSWERING'} log={log_path(ROOT)}")
    return 0 if ok else 1


def status() -> int:
    st = job_state()
    ok = healthy(2)
    print(f"[launchd] {LABEL}: loaded={st['loaded']} state={st.get('state', '-')} pid={st.get('pid', '-')} "
          f"last-exit={st.get('last exit code', '-')} health={'ok' if ok else 'not answering'}")
    print(f"[launchd] plist: {plist_path(Path.home())}  log: {log_path(ROOT)}")
    return 0 if st["loaded"] == "yes" and ok else 1


def uninstall() -> int:
    _run(["launchctl", "bootout", f"{domain()}/{LABEL}"])
    target = plist_path(Path.home())
    if target.is_file():
        target.unlink()
    print(f"[launchd] removed {LABEL}")
    return 0


def main(argv: Sequence[str]) -> int:
    if sys.platform != "darwin":
        print("macos_services.py is for macOS; Windows uses scripts/install-services.ps1")
        return 2
    if "--status" in argv:
        return status()
    if "--uninstall" in argv:
        return uninstall()
    return install(start="--no-start" not in argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
