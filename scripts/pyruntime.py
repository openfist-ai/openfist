r"""OpenFist's own Python (REQUIREMENTS 11ga, PLAN 10bc PU1).

The host agent runs on a Python OpenFist installs and manages, not on whatever Python the owner installed by hand. His
own Python is never changed or removed: nothing here installs into it (uv itself, when the PC has none, goes into this
folder). Everything lives in one git-ignored folder, .openfist-python:

    python/                  uv's CPython builds (only ever the managed ones)
    envs/host-<version>/     one environment per interpreter version: pip, the host agent's requirements, pytest
    cache/                   uv's download cache, emptied after a good build
    tools/                   uv, when the PC has none on PATH
    runtime.json             the record: each environment built and its checks, which one is active, the one before
    agent-python.txt         the active environment's interpreter, one line: what start-host-control.ps1/.sh run
    staging-python.txt       the newest built one: what the staging agent (-Staging / --staging) runs, to try it first
    egress.jsonl             one line per download host, written before anything comes down (no credentials go anywhere)

The start scripts read the two pointer files and fall back to the PC's python when the named interpreter is missing or
cannot import the agent's packages, so the agent always comes up. Deleting .openfist-python puts the agent back on the
PC's python at its next start. Commands (one result line, RESULT_MARK + JSON):

    python scripts/pyruntime.py build      # the interpreter and its environment, checked; staging runs it, production not yet
    python scripts/pyruntime.py activate   # the production agent runs on it from its next start (the one before is kept)
    python scripts/pyruntime.py rollback   # back to the one before, or to the PC's python when there is none
    python scripts/pyruntime.py prove      # the full test suite on it, recorded
    python scripts/pyruntime.py status
    python scripts/pyruntime.py interpreter --minor 3.12   # PU1c: uv's CPython of that minor in this folder, no environment
    python scripts/pyruntime.py run <args> # PU1b: <args> on OpenFist's own Python (the pre-push hook, the night's scripts)

`run` is the door everything else OpenFist runs on the host with "python" moves to, all in one step once the full suite
is green on OpenFist's own Python (PLAN 10bc PU1b): the pre-push suite, the night's scripts the service starts (loop.py,
the bench, ship-change), nightly.ps1 and the release sync. It runs <args> on the interpreter the production agent runs
on (agent-python.txt, checked the way the start scripts check it) or, when there is none, on the Python that started it,
so the suite runs on the Python the night's scripts run on.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

REPO = Path(__file__).resolve().parents[1]
AGENT_DIR = REPO / "host-control-agent"
sys.path.insert(0, str(AGENT_DIR))
from quiet_spawn import quiet_popen, quiet_run  # noqa: E402  -- 11r: nothing OpenFist runs flashes a window
import deps_check  # noqa: E402  -- the start scripts' own "what is missing" reading

ROOT = REPO / ".openfist-python"
RECORD = "runtime.json"
AGENT_POINTER = "agent-python.txt"
STAGING_POINTER = "staging-python.txt"
RESULT_MARK = "=== openfist python: "
# The newest minor every package the agent pins has wheels for (pydantic 2.11.7's core has none for 3.14 yet). PU2
# moves the patch on its own; a new minor waits for the package locks (PU3) to allow it.
MINOR = "3.13"
# PU1b: the suite (and the night's scripts) load the service's and the runner's modules too, so the environment has their
# packages and the tests' own (pytest). tests/test_pyruntime.py fails on an import in tests/, the service, the runner or
# scripts/ that none of these files (or the agent's) provides.
SUITE = (REPO / "openfist-service" / "requirements.txt", REPO / "openfist-runner" / "requirements.txt",
         REPO / "tests" / "requirements.txt")
# Where the downloads come from: uv's CPython builds (python-build-standalone, on GitHub) and the Python package index.
HOSTS = ("github.com", "pypi.org", "files.pythonhosted.org")
OPT_IN = "python:runtime"
REASON = "the owner's words 2026-12-09: a Python auto-updater built into OpenFist (REQUIREMENTS 11ga)"
IMPORT_CHECK = "import fastapi, uvicorn, pydantic, httpx, playwright, zeroconf, websockets, pypdf, PIL"
# What start-host-control.ps1/.sh ask of the pointer's interpreter before they run the agent on it; own_python() asks
# the same, so the agent, the suite and the night's scripts choose alike.
START_CHECK = "import fastapi, uvicorn, pydantic"

Run = Callable[..., Any]


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _say(text: str) -> None:
    print(f"[python] {text}", flush=True)


def _tail(res: Any) -> str:
    text = ((getattr(res, "stderr", "") or "") + "\n" + (getattr(res, "stdout", "") or "")).strip()
    return " | ".join(text.splitlines()[-3:])[:400]


def env_python(env_dir: Path) -> Path:
    return env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def find_uv(root: Path = ROOT) -> Optional[str]:
    here = Path(sys.executable).parent
    for cand in (shutil.which("uv"), here / "Scripts" / "uv.exe", here / "uv.exe", here / "uv",
                 root / "tools" / "bin" / "uv.exe", root / "tools" / "bin" / "uv"):
        if cand and Path(str(cand)).is_file():
            return str(cand)
    return None


def uv_env(root: Path = ROOT) -> Dict[str, str]:
    """uv keeps its Pythons and its cache in this folder and only ever uses a Python it installed."""
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}   # an activated venv is never "its own Python"
    env.update({"UV_PYTHON_INSTALL_DIR": str(root / "python"), "UV_CACHE_DIR": str(root / "cache"),
                "UV_PYTHON_PREFERENCE": "only-managed", "UV_NO_PROGRESS": "1"})
    return env


def _inside(path: str, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def load(root: Path = ROOT) -> Dict[str, Any]:
    try:
        rec = json.loads((root / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rec = {}
    rec.setdefault("envs", {})
    return rec


def save(root: Path, rec: Dict[str, Any]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / (RECORD + ".tmp")
    tmp.write_text(json.dumps(rec, indent=1), encoding="utf-8")
    os.replace(str(tmp), str(root / RECORD))


def _point(root: Path, name: str, python: Optional[str]) -> None:
    """One line, forward slashes (PowerShell and sh both read it); no interpreter = no file."""
    path = root / name
    if python:
        path.write_text(Path(python).as_posix() + "\n", encoding="utf-8")
    elif path.exists():
        path.unlink()


def egress(root: Path, host: str, reason: str = REASON) -> None:
    root.mkdir(parents=True, exist_ok=True)
    line = {"at": _now(), "host": host, "tool": "pyruntime", "opt_in": OPT_IN, "reason": reason, "credentials": False}
    with open(root / "egress.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")


def requirement_args(requirements: Path, windows: bool = os.name == "nt") -> List[str]:
    """The agent's requirements for this platform, as written (the Windows-only binding left out elsewhere)."""
    return [req for _name, req in deps_check.requirements(requirements.read_text(encoding="utf-8"), windows)]


def _version(run: Run, python: str) -> str:
    res = run([python, "-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])"], capture_output=True, text=True, timeout=60)
    out = (getattr(res, "stdout", "") or "").strip().splitlines()
    return out[-1].strip() if getattr(res, "returncode", 1) == 0 and out else ""


def _files(requirements: Optional[Path], suite: Optional[Sequence[Path]]) -> List[Path]:
    """The agent's requirements and the suite's, the ones that exist (a checkout without the service has none of its)."""
    first = requirements or (AGENT_DIR / "requirements.txt")
    return [first] + [f for f in (SUITE if suite is None else suite) if Path(f).is_file()]


def install_args(requirements: Optional[Path] = None, suite: Optional[Sequence[Path]] = None,
                 windows: bool = os.name == "nt") -> List[str]:
    """Every requirement for this platform, once each, in file order."""
    out: List[str] = []
    for f in _files(requirements, suite):
        for req in requirement_args(f, windows):
            if req not in out:
                out.append(req)
    return out


def check(env_dir: Path, run: Run = quiet_run, requirements: Optional[Path] = None,
          suite: Optional[Sequence[Path]] = None) -> Dict[str, Any]:
    """Nothing the agent or the suite lists is missing, and the agent's packages import."""
    py = str(env_python(env_dir))
    missing: List[str] = []
    for reqs in _files(requirements, suite):
        res = run([py, str(AGENT_DIR / "deps_check.py"), str(reqs)], capture_output=True, text=True, timeout=120)
        missing += [ln.strip() for ln in (getattr(res, "stdout", "") or "").splitlines() if ln.strip() and ln.strip() not in missing]
    imp = run([py, "-c", IMPORT_CHECK], capture_output=True, text=True, timeout=300)
    ok = not missing and getattr(imp, "returncode", 1) == 0
    out: Dict[str, Any] = {"ok": ok, "missing": missing}
    if getattr(imp, "returncode", 1) != 0:
        out["import_error"] = _tail(imp)
    return out


def get_uv(root: Path = ROOT, run: Run = quiet_run) -> Tuple[Optional[str], str]:
    """uv, and "" -- or None and why. When the PC has none, uv itself goes into this folder: the PC's Python gains nothing."""
    uv = find_uv(root)
    if uv:
        return uv, ""
    root.mkdir(parents=True, exist_ok=True)
    egress(root, "pypi.org", REASON + " (uv, the installer)")
    _say("getting uv (the installer) from the Python package index")
    res = run([sys.executable, "-m", "pip", "install", "--quiet", "--target", str(root / "tools"), "uv"],
              capture_output=True, text=True, timeout=900)
    uv = find_uv(root)
    if getattr(res, "returncode", 1) != 0 or not uv:
        return None, "could not get uv: " + _tail(res)
    return uv, ""


def interpreter(root: Path = ROOT, run: Run = quiet_run, minor: str = MINOR, uv: Optional[str] = None,
                logged: bool = False) -> Dict[str, Any]:
    """uv's CPython `minor` in this folder, installed when it is missing, and checked: it is inside this folder and says
    it is `minor`. The one way OpenFist gets an interpreter of its own: the host environments (`build`) and the venvs
    the installer makes beside them (PU1c: the service's and the runner's from the active environment's interpreter, the
    image's from the newest minor torch's index has wheels for). `logged`: the caller wrote the egress lines already."""
    base: Dict[str, Any] = {"command": "interpreter", "minor": minor}
    root.mkdir(parents=True, exist_ok=True)
    if not uv:
        uv, why = get_uv(root, run)
        if not uv:
            return {**base, "state": "failed", "why": why}
    if not logged:   # before anything comes down: where it comes from, and on whose word
        egress(root, "github.com")
    env = uv_env(root)
    _say(f"Python {minor} (uv's build, from github.com)")
    res = run([uv, "python", "install", minor], capture_output=True, text=True, timeout=1800, env=env, cwd=str(root))
    if getattr(res, "returncode", 1) != 0:
        return {**base, "state": "failed", "why": f"uv python install {minor}: " + _tail(res)}
    res = run([uv, "python", "find", minor], capture_output=True, text=True, timeout=120, env=env, cwd=str(root))
    found = [ln.strip() for ln in (getattr(res, "stdout", "") or "").splitlines() if ln.strip()]
    path = found[-1] if getattr(res, "returncode", 1) == 0 and found else ""
    if not path or not _inside(path, root):
        return {**base, "state": "failed", "why": f"uv did not find its own Python {minor} in {root.name} (got {path or 'nothing'})"}
    version = _version(run, path)
    if not version.startswith(minor + "."):
        return {**base, "state": "failed", "why": f"the Python uv installed says {version or 'nothing'}, not {minor}.x"}
    return {**base, "state": "ready", "interpreter": Path(path).as_posix(), "version": version}


def build(root: Path = ROOT, run: Run = quiet_run, minor: str = MINOR, requirements: Optional[Path] = None,
          suite: Optional[Sequence[Path]] = None) -> Dict[str, Any]:
    """Get the interpreter, build and check its environment. Never touches the active one or the PC's own Python."""
    t0 = time.time()
    reqs = requirements or (AGENT_DIR / "requirements.txt")
    base: Dict[str, Any] = {"command": "build", "minor": minor}
    root.mkdir(parents=True, exist_ok=True)
    uv, why = get_uv(root, run)
    if not uv:
        return {**base, "state": "failed", "why": why}
    env = uv_env(root)
    for host in HOSTS:   # before anything comes down: where it comes from, and on whose word
        egress(root, host)
    got = interpreter(root, run, minor, uv=uv, logged=True)
    if got.get("state") != "ready":
        return {**base, "state": "failed", "why": got.get("why")}
    interpreter_path, version = str(got["interpreter"]), str(got["version"])
    name = f"host-{version}"
    env_dir = root / "envs" / name
    rec = load(root)
    known = rec["envs"].get(name) or {}
    if not env_python(env_dir).is_file():
        if env_dir.is_dir():   # a half-made environment from a cut-off build: its own folder, never the active one
            if rec.get("active") == name:
                return {**base, "state": "failed", "why": f"{name} is active but broken; roll back first"}
            shutil.rmtree(str(env_dir), ignore_errors=True)
        _say(f"the environment {name}")
        res = run([uv, "venv", "--seed", "--python", interpreter_path, str(env_dir)], capture_output=True, text=True, timeout=600, env=env)
        if getattr(res, "returncode", 1) != 0 or not env_python(env_dir).is_file():
            return {**base, "state": "failed", "why": "uv venv: " + _tail(res)}
    # every build brings the environment up to the requirements as they are now (a package added since is installed;
    # uv leaves what already satisfies them alone)
    _say("the host agent's and the suite's packages (from pypi.org, files.pythonhosted.org)")
    res = run([uv, "pip", "install", "--python", str(env_python(env_dir)), *install_args(reqs, suite)],
              capture_output=True, text=True, timeout=3600, env=env)
    if getattr(res, "returncode", 1) != 0:
        return {**base, "state": "failed", "why": "the agent's packages: " + _tail(res), "seconds": round(time.time() - t0)}
    _say("checking it (nothing missing, the agent's packages import)")
    got = check(env_dir, run, reqs, suite)
    run([uv, "cache", "clean"], capture_output=True, text=True, timeout=600, env=env)
    entry = {"python": Path(env_python(env_dir)).as_posix(), "version": version, "interpreter": Path(interpreter_path).as_posix(),
             "built": known.get("built") or _now(), "checked": _now(), "check": got}
    rec = load(root)
    rec["envs"][name] = {**known, **entry}
    if got.get("ok"):
        rec["candidate"] = name
        _point(root, STAGING_POINTER, entry["python"])
    save(root, rec)
    state = "built" if got.get("ok") else "failed"
    out = {**base, "state": state, "env": name, "version": version, "python": entry["python"], "active": rec.get("active"),
           "seconds": round(time.time() - t0)}
    if not got.get("ok"):
        out["why"] = "the check failed: " + (", ".join(got.get("missing") or []) or str(got.get("import_error") or ""))[:300]
    return out


def activate(root: Path = ROOT, name: Optional[str] = None) -> Dict[str, Any]:
    rec = load(root)
    name = name or rec.get("candidate")
    entry = rec["envs"].get(name or "") or {}
    if not name or not (entry.get("check") or {}).get("ok") or not Path(str(entry.get("python") or "")).is_file():
        return {"command": "activate", "state": "refused", "why": f"no checked environment named {name or '(none built)'}; build first"}
    if rec.get("active") != name:
        rec["previous"] = rec.get("active")
        rec["active"] = name
        rec["activated"] = _now()
    save(root, rec)
    _point(root, AGENT_POINTER, entry["python"])
    return {"command": "activate", "state": "active", "env": name, "python": entry["python"], "previous": rec.get("previous"),
            "note": "the production agent runs on it from its next start"}


def rollback(root: Path = ROOT) -> Dict[str, Any]:
    rec = load(root)
    prev = rec.get("previous")
    entry = rec["envs"].get(prev or "") or {}
    back = prev if prev and Path(str(entry.get("python") or "")).is_file() else None
    was = rec.get("active")
    rec["active"], rec["previous"], rec["rolled_back"] = back, None, _now()
    save(root, rec)
    _point(root, AGENT_POINTER, entry.get("python") if back else None)
    return {"command": "rollback", "state": "rolled_back", "from": was, "to": back or "the PC's python",
            "note": "the production agent runs on it from its next start"}


def prove(root: Path = ROOT, run: Run = quiet_run, name: Optional[str] = None) -> Dict[str, Any]:
    """The pre-push hook's own command on this environment, recorded (the hook itself runs through `run`)."""
    rec = load(root)
    name = name or rec.get("candidate") or rec.get("active")
    entry = rec["envs"].get(name or "") or {}
    py = str(entry.get("python") or "")
    if not py or not Path(py).is_file():
        return {"command": "prove", "state": "refused", "why": f"no environment named {name or '(none built)'}"}
    t0 = time.time()
    env = dict(os.environ, OPENFIST_GREEN_TREES="off", PYTHONDONTWRITEBYTECODE="1")
    res = run([py, "-B", "-m", "pytest", "tests/", "-x", "--tb=short", "-q", "-p", "no:cacheprovider"], cwd=str(REPO),
              capture_output=True, text=True, timeout=3600, env=env)
    lines = [ln for ln in (getattr(res, "stdout", "") or "").splitlines() if ln.strip()]
    green = getattr(res, "returncode", 1) == 0
    failed = [ln for ln in lines if ln.startswith("FAILED") or ln.startswith("ERROR")][:5]
    suite = {"green": green, "at": _now(), "seconds": round(time.time() - t0), "summary": (lines[-1] if lines else "")[:200],
             "failed": failed}
    rec = load(root)
    rec["envs"].setdefault(name, entry)["suite"] = suite
    save(root, rec)
    return {"command": "prove", "state": "green" if green else "red", "env": name, **suite}


def own_python(root: Path = ROOT, run: Run = quiet_run) -> str:
    """The Python OpenFist's host scripts and the pre-push suite run on: the production agent's (the pointer), when it is
    there and passes the start scripts' own check; else the Python asking (the PC's, as before PU1)."""
    try:
        named = (root / AGENT_POINTER).read_text(encoding="utf-8").strip()
    except OSError:
        named = ""
    if named and Path(named).is_file():
        try:
            res = run([named, "-c", START_CHECK], capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            res = None
        if res is not None and getattr(res, "returncode", 1) == 0:
            return named
    return sys.executable


def run_on_own(args: Sequence[str], root: Path = ROOT, run: Run = quiet_run, popen: Run = quiet_popen,
               sink: Any = None) -> int:
    """`args` on own_python(); its output (stdout and stderr together) passes through as it comes, its exit code is
    returned. Streamed through a pipe, not inherited: a child started without a window cannot write to its parent's
    console, and the hook and the job logs must see every line."""
    py = own_python(root, run)
    out = sink if sink is not None else getattr(sys.stdout, "buffer", None)   # pythonw has no stdout: read and drop
    if out is not None:
        out.write(("[python] " + Path(py).as_posix() + "\n").encode("utf-8"))
        out.flush()
    proc = popen([py, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for chunk in iter(proc.stdout.readline, b""):
        if out is not None:
            out.write(chunk)
            out.flush()
    return proc.wait()


def status(root: Path = ROOT) -> Dict[str, Any]:
    rec = load(root)
    return {"command": "status", "state": "active" if rec.get("active") else "not_active", "active": rec.get("active"),
            "previous": rec.get("previous"), "candidate": rec.get("candidate"),
            "envs": {k: {"version": v.get("version"), "check": (v.get("check") or {}).get("ok"),
                         "suite": (v.get("suite") or {}).get("green")} for k, v in rec["envs"].items()}}


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["run"]:   # everything after "run" is the child's own command line, never parsed here
        if len(argv) < 2:
            print("usage: python scripts/pyruntime.py run <script or -m module> [args...]", file=sys.stderr)
            return 2
        return run_on_own(argv[1:])
    ap = argparse.ArgumentParser(description="OpenFist's own Python, in .openfist-python")
    ap.add_argument("command", choices=["build", "activate", "rollback", "prove", "status", "interpreter"])
    ap.add_argument("--minor", default=MINOR, help=f"the Python minor version to build (default {MINOR})")
    ap.add_argument("--env", default=None, help="an environment by name (host-<version>) for activate and prove")
    a = ap.parse_args(argv)
    if a.command == "build":
        out = build(minor=a.minor)
    elif a.command == "activate":
        out = activate(name=a.env)
    elif a.command == "rollback":
        out = rollback()
    elif a.command == "prove":
        out = prove(name=a.env)
    elif a.command == "interpreter":
        out = interpreter(minor=a.minor)
    else:
        out = status()
    print(RESULT_MARK + json.dumps(out), flush=True)
    return 0 if out.get("state") in ("built", "active", "rolled_back", "green", "not_active", "ready") else 1


if __name__ == "__main__":
    sys.exit(main())
