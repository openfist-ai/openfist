r"""OpenFist's own Python (REQUIREMENTS 11ga, PLAN 10bc PU1).

The host agent runs on a Python OpenFist installs and manages, not on whatever Python the owner installed by hand. His
own Python is never changed or removed: nothing here installs into it (uv itself, when the PC has none, goes into this
folder). Everything lives in one git-ignored folder, .openfist-python:

    python/                  uv's CPython builds (only ever the managed ones)
    python-<version>/        PU2: a patch the night installed, in a folder of its own (uv points an environment at the
                             minor's link, a junction to the newest patch in ITS folder: a patch installed beside the
                             running one in the same folder would move the running environment under it, unproven)
    envs/host-<version>/     one environment per interpreter version: pip, the host agent's requirements, pytest
                             (PU3: exactly the versions of locks/host-py<minor>.txt, scripts/pylocks.py)
    cache/                   uv's download cache, emptied after a good build
    tools/                   OpenFist's own uv: put here when the PC has none, brought up to date by `update` (uv's list
                             of Python builds is compiled into uv, so an old uv never sees a new patch)
    bin/                     where uv would link python3.x executables (it is told not to; never the owner's ~/.local/bin)
    runtime.json             the record: each environment built and its checks, which one is active, the one before
    agent-python.txt         the active environment's interpreter, one line: what start-host-control.ps1/.sh run
    staging-python.txt       the newest built one: what the staging agent (-Staging / --staging) runs, to try it first
    egress.jsonl             one line per download host, written before anything comes down (no credentials go anywhere)
    proofs/                  the whole output of each suite run `prove` made, the newest PROOFS_KEEP (the record names it)

The start scripts run the agent on the pointer's interpreter when it passes the start check; otherwise they ask `choose`,
the one ladder (PU5 part 2) the door (`run`) walks too: runtime.json's previous, any environment under envs/ that passes
the same check (newest first), the PC's python only at or above HOST_FLOOR (the oldest Python the agent, the door's
scripts and the suite load), and below that or when it cannot import the agent's packages, a heal (OpenFist's Python
built again with its own uv and the lock, egress lines first) where OpenFist's Python was installed before. The agent
always comes up: when nothing else will, on the PC's python, said. Deleting .openfist-python puts the agent back on the
PC's python at its next start when that one is at or above HOST_FLOOR; below it (PU5 part 4: OpenFist's own minor) the
heal builds OpenFist's Python again first, and only a heal that fails leaves the agent on the PC's python. Commands (one result line, RESULT_MARK + JSON):

    python scripts/pyruntime.py build      # the interpreter and its environment, checked; staging runs it, production not yet
    python scripts/pyruntime.py activate   # the production agent runs on it from its next start (the one before is kept)
    python scripts/pyruntime.py rollback   # back to the one before, or to the PC's python when there is none
    python scripts/pyruntime.py prove      # the full test suite on it, recorded (its whole output in proofs/; a red one
                                           # is checked before it is blamed: a flaky test, or tests red on the active one too)
    python scripts/pyruntime.py status
    python scripts/pyruntime.py interpreter --minor 3.12   # PU1c: uv's CPython of that minor in this folder, no environment
    python scripts/pyruntime.py run <args> # PU1b: <args> on OpenFist's own Python (the pre-push hook, the night's scripts)
    python scripts/pyruntime.py update [--dry-run]  # PU2, the night's step: the newest patch beside the running one,
                                           # the suite on it, switched to only on green (the one before kept), a red one removed;
                                           # then `prune` (PU2b); its result carries the egress lines it wrote
    python scripts/pyruntime.py prune [--dry-run]   # PU2b: environments older than the one before, after a green week,
                                           # removed only when nothing outside this folder names them and none runs
    python scripts/pyruntime.py choose [--staging] [--no-heal]   # PU5 part 2: which Python the agent starts on (the ladder
                                           # above); prints CHOSEN_MARK + its path before the result line
    python scripts/pyruntime.py heal       # PU5 part 2: build OpenFist's Python again and make it the agent's, now

`run` is the door everything else OpenFist runs on the host with "python" moves to, all in one step once the full suite
is green on OpenFist's own Python (PLAN 10bc PU1b): the pre-push suite, the night's scripts the service starts (loop.py,
the bench, ship-change), nightly.ps1 and the release sync. It runs <args> on the interpreter the production agent runs
on (agent-python.txt, checked the way the start scripts check it) or, when there is none, on the Python that started it,
so the suite runs on the Python the night's scripts run on.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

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
# Where the packages come from: the Python package index. The interpreter's host is the one uv's own list of builds names
# for it (download_host): uv 0.12 downloads python-build-standalone through releases.astral.sh, not github.com (read on
# the PC 2026-12-11; the lines written before PU2 said github.com).
PACKAGE_HOSTS = ("pypi.org", "files.pythonhosted.org")
OPT_IN = "python:runtime"
REASON = "the owner's words 2026-12-09: a Python auto-updater built into OpenFist (REQUIREMENTS 11ga)"
IMPORT_CHECK = "import fastapi, uvicorn, pydantic, httpx, playwright, zeroconf, websockets, pypdf, PIL"
# What start-host-control.ps1/.sh ask of the pointer's interpreter before they run the agent on it; own_python() asks
# the same, so the agent, the suite and the night's scripts choose alike.
START_CHECK = "import fastapi, uvicorn, pydantic"
RED_WAIT_DAYS = 7      # PU2: a patch whose suite went red is tried again after this long (a red HEAD must not re-download nightly)
SYNC_TASK = "OpenFist Release Sync"   # scripts/release/sync.py's TASK_NAME: its action names the active environment's pythonw
GREEN_WEEK_DAYS = 7    # PU2b: environments older than the one before go once the active one has run this long with no rollback
EGRESS_REPORT_MAX = 50   # PU2b: the egress lines one run reports to the service (a run writes a handful)
# PU3: the environment's packages, pinned for each minor (scripts/pylocks.py compiles and checks it). A build installs
# exactly these, so a new patch of the interpreter never brings new packages with it (two changes judged as one).
LOCKS_DIR = REPO / "locks"
# The proof (`prove`): each suite run's whole output is kept, and a red one is checked before the candidate is blamed.
PROOFS_KEEP = 20          # the newest suite outputs kept in proofs/
RERUN_TIMEOUT_S = 900     # the failed tests alone, again (on the candidate, then on the active environment)
TAIL_CHARS = 1500         # the first failure's short traceback, in the record
# PU5 part 2: the oldest Python the host agent, the door's scripts and the suite load (tests/test_py39_compat.py's FLOORS
# for those trees; a test holds the two equal). The PC's own Python is a rung of the ladder only at or above it; below it
# the ladder heals instead, so the way back never starts the agent on a Python it cannot load. Part 4 lifted both to
# OpenFist's own minor; this file and what it imports (the bootstrap set) still load on 3.9, which starts them.
HOST_FLOOR = (3, 13)
HOST_TREES = ("host-control-agent", "scripts", "tests", "openfist-voice", "openfist_import_stubs.py")
CHOSEN_MARK = "=== openfist python chosen: "   # the start scripts read this line of `choose`
HEAL_RETRY_MINUTES = 60   # a heal that failed (the network) is not tried again before this: each start would wait on it
HEAL_LOCK = "heal.lock"   # one heal at a time (the door and the agent's start may both find nothing that starts)
HEAL_LOCK_STALE_S = 7200  # a lock older than this was left by a heal that died
_FAILED_LINE = re.compile(r"^(?:FAILED|ERROR) (\S+)")
_SECTION = re.compile(r"^_{3,} .+ _{3,}$")


def lock_file(minor: str = MINOR) -> Path:
    """The host environment's lock for `minor` (it may not exist: a new minor's lock is compiled before it is used)."""
    return LOCKS_DIR / f"host-py{minor}.txt"


def _shown(path: Path) -> str:
    """A lock as the record names it: from the repo when it is in the repo (the committed one), else from this folder's
    parent (a candidate in .openfist-python)."""
    for top in (REPO, ROOT.parent):
        try:
            return Path(path).resolve().relative_to(top.resolve()).as_posix()
        except (ValueError, OSError):
            continue
    return Path(path).as_posix()

Run = Callable[..., Any]


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def writable(root: Path) -> None:
    """Tests are non-destructive: while pytest runs a test, nothing writes OpenFist's own folder (a test gives its own,
    tmp_path). Found 2026-12-11: a test that drove the night's step with a fake interpreter step reached the real
    package step, which asked the package index, built an environment in the real .openfist-python and started the whole
    suite on it. Every writer here asks first: save, egress (written before anything is downloaded), the pointers, a
    kept proof, discard and prune; scripts/pylocks.py's candidate too."""
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        return
    try:
        same = Path(root).resolve() == Path(ROOT).resolve()
    except OSError:
        same = False
    if same:
        raise RuntimeError("a test reached OpenFist's own .openfist-python; give it a folder of its own (tmp_path)")


def _say(text: str) -> None:
    print(f"[python] {text}", flush=True)


def _tail(res: Any) -> str:
    text = ((getattr(res, "stderr", "") or "") + "\n" + (getattr(res, "stdout", "") or "")).strip()
    return " | ".join(text.splitlines()[-3:])[:400]


def env_python(env_dir: Path) -> Path:
    return env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def find_uv(root: Path = ROOT) -> Optional[str]:
    """OpenFist's own uv first (tools/, kept current by `update`), then one the PC has."""
    here = Path(sys.executable).parent
    for cand in (root / "tools" / "bin" / "uv.exe", root / "tools" / "bin" / "uv", shutil.which("uv"),
                 here / "Scripts" / "uv.exe", here / "uv.exe", here / "uv"):
        if cand and Path(str(cand)).is_file():
            return str(cand)
    return None


def contained(root: Path = ROOT) -> Dict[str, str]:
    """PU2: what keeps a uv install inside its folder. By default uv also links python3.x.exe into the owner's
    ~/.local/bin and registers the build in the Windows registry: PU1's first build left both (read on the PC 2026-12-11).
    A uv that ignores the first still links into this folder. tests/test_pyruntime.py fails on a uv environment anywhere
    in the repo (one that sets UV_PYTHON_INSTALL_DIR) without these."""
    return {"UV_PYTHON_INSTALL_BIN": "0", "UV_PYTHON_INSTALL_REGISTRY": "0", "UV_PYTHON_BIN_DIR": str(root / "bin")}


def uv_env(root: Path = ROOT, install_dir: Optional[Path] = None) -> Dict[str, str]:
    """uv keeps its Pythons and its cache in this folder, only ever uses a Python it installed, and puts nothing outside."""
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}   # an activated venv is never "its own Python"
    env.update({"UV_PYTHON_INSTALL_DIR": str(install_dir or root / "python"), "UV_CACHE_DIR": str(root / "cache"),
                "UV_PYTHON_PREFERENCE": "only-managed", "UV_NO_PROGRESS": "1", **contained(root)})
    return env


def _parts(version: str) -> Tuple[int, ...]:
    """3.13.16 -> (3, 13, 16); a pre-release or anything else -> () (never chosen)."""
    return tuple(int(x) for x in version.split(".")) if re.fullmatch(r"\d+\.\d+\.\d+", str(version or "")) else ()


def downloads(root: Path, run: Run, uv: str, request: str, install_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """uv's own list of the CPython builds it can download for `request` (compiled into uv: read with no network), the
    default build only, newest first."""
    res = run([uv, "python", "list", request, "--only-downloads", "--output-format", "json"], capture_output=True, text=True,
              timeout=120, env=uv_env(root, install_dir), cwd=str(root))
    try:
        items = json.loads(getattr(res, "stdout", "") or "[]") if getattr(res, "returncode", 1) == 0 else []
    except ValueError:
        items = []
    keep = [i for i in (items if isinstance(items, list) else []) if isinstance(i, dict)
            and str(i.get("implementation") or "cpython") == "cpython" and str(i.get("variant") or "default") == "default"
            and _parts(str(i.get("version") or ""))]
    return sorted(keep, key=lambda i: _parts(str(i["version"])), reverse=True)


def download_host(items: List[Dict[str, Any]]) -> str:
    """The host uv's list names for the build (github.com, python-build-standalone's home, when it names none)."""
    for item in items:
        host = urlparse(str(item.get("url") or "")).hostname
        if host:
            return host
    return "github.com"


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
    writable(root)
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / (RECORD + ".tmp")
    tmp.write_text(json.dumps(rec, indent=1), encoding="utf-8")
    os.replace(str(tmp), str(root / RECORD))


def _point(root: Path, name: str, python: Optional[str]) -> None:
    """One line, forward slashes (PowerShell and sh both read it); no interpreter = no file."""
    writable(root)
    path = root / name
    if python:
        path.write_text(Path(python).as_posix() + "\n", encoding="utf-8")
    elif path.exists():
        path.unlink()


def egress(root: Path, host: str, reason: str = REASON) -> None:
    writable(root)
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
    writable(root)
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
                version: Optional[str] = None) -> Dict[str, Any]:
    """uv's CPython `minor` in this folder, installed when it is missing, and checked: it is inside this folder and says
    it is `minor`. The one way OpenFist gets an interpreter of its own: the host environments (`build`) and the venvs
    the installer makes beside them (PU1c: the service's and the runner's from the active environment's interpreter, the
    image's from the newest minor torch's index has wheels for). PU2: `version` (a patch) goes in a folder of its own,
    python-<version>/, so installing it never moves an environment made from another (see the module's note); the egress
    line names the host uv's own list says the download comes from, before anything comes down."""
    request = version or minor
    install_dir = root / f"python-{version}" if version else root / "python"
    base: Dict[str, Any] = {"command": "interpreter", "minor": minor}
    writable(root)
    root.mkdir(parents=True, exist_ok=True)
    if not uv:
        uv, why = get_uv(root, run)
        if not uv:
            return {**base, "state": "failed", "why": why}
    host = download_host(downloads(root, run, uv, request, install_dir))
    egress(root, host)
    env = uv_env(root, install_dir)
    _say(f"Python {request} (uv's build, from {host})")
    res = run([uv, "python", "install", request], capture_output=True, text=True, timeout=1800, env=env, cwd=str(root))
    if getattr(res, "returncode", 1) != 0:
        return {**base, "state": "failed", "why": f"uv python install {request}: " + _tail(res)}
    res = run([uv, "python", "find", request], capture_output=True, text=True, timeout=120, env=env, cwd=str(root))
    found = [ln.strip() for ln in (getattr(res, "stdout", "") or "").splitlines() if ln.strip()]
    path = found[-1] if getattr(res, "returncode", 1) == 0 and found else ""
    if not path or not _inside(path, install_dir):
        return {**base, "state": "failed", "why": f"uv did not find its own Python {request} in {install_dir.name} (got {path or 'nothing'})"}
    got = _version(run, path)
    if (got != version) if version else not got.startswith(minor + "."):
        return {**base, "state": "failed", "why": f"the Python uv installed says {got or 'nothing'}, not {version or minor + '.x'}"}
    return {**base, "state": "ready", "interpreter": Path(path).as_posix(), "version": got}


def build(root: Path = ROOT, run: Run = quiet_run, minor: str = MINOR, requirements: Optional[Path] = None,
          suite: Optional[Sequence[Path]] = None, version: Optional[str] = None, lock: Optional[Path] = None,
          name: Optional[str] = None, interpreter_path: Optional[str] = None) -> Dict[str, Any]:
    """Get the interpreter, build and check its environment. Never touches the active one or the PC's own Python.
    PU2: `version`, a patch, in its own folder (interpreter()). PU3 part 2: the night's package step builds a candidate
    from a candidate `lock` (never the committed one), under its own `name`, on an interpreter it already has
    (`interpreter_path`, the active environment's: nothing is downloaded, and only the packages change)."""
    t0 = time.time()
    reqs = requirements or (AGENT_DIR / "requirements.txt")
    base: Dict[str, Any] = {"command": "build", "minor": minor}
    writable(root)
    root.mkdir(parents=True, exist_ok=True)
    uv, why = get_uv(root, run)
    if not uv:
        return {**base, "state": "failed", "why": why}
    env = uv_env(root)
    for host in PACKAGE_HOSTS:   # before anything comes down: where it comes from, and on whose word
        egress(root, host)
    if interpreter_path:
        version = _version(run, interpreter_path)
        if not version.startswith(minor + "."):
            return {**base, "state": "failed", "why": f"the interpreter {interpreter_path} says {version or 'nothing'}, not {minor}.x"}
    else:
        got = interpreter(root, run, minor, uv=uv, version=version)
        if got.get("state") != "ready":
            return {**base, "state": "failed", "why": got.get("why")}
        interpreter_path, version = str(got["interpreter"]), str(got["version"])
    name = name or f"host-{version}"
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
    # every build brings the environment up to the lock as it is now (PU3: exactly its versions; a package added since
    # is installed, one that moved is moved). Only where no lock exists for this minor (a new minor, or a caller's own
    # requirement files) the requirements as written, and the result says so.
    lock = lock if lock is not None else lock_file(minor) if requirements is None and suite is None else None
    packages = ["-r", str(lock)] if lock is not None and lock.is_file() else install_args(reqs, suite)
    base["packages"] = (_shown(lock) if packages[:1] == ["-r"] and lock is not None
                        else f"the requirements as written (no lock for {minor})")
    _say("the host agent's and the suite's packages (from pypi.org, files.pythonhosted.org): " + base["packages"])
    res = run([uv, "pip", "install", "--python", str(env_python(env_dir)), *packages],
              capture_output=True, text=True, timeout=3600, env=env)
    if getattr(res, "returncode", 1) != 0:
        return {**base, "state": "failed", "why": "the agent's packages: " + _tail(res), "seconds": round(time.time() - t0)}
    _say("checking it (nothing missing, the agent's packages import)")
    got = check(env_dir, run, reqs, suite)
    run([uv, "cache", "clean"], capture_output=True, text=True, timeout=600, env=env)
    entry = {"python": Path(env_python(env_dir)).as_posix(), "version": version, "interpreter": Path(interpreter_path).as_posix(),
             "built": known.get("built") or _now(), "checked": _now(), "check": got, "packages": base["packages"]}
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
    rec["envs"][name]["was_active"] = True   # PU2: never removed by discard(), whatever comes after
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


def _pytest(run: Run, python: str, args: Sequence[str], timeout: int) -> Any:
    """The pre-push hook's own pytest command (no green-tree shortcut, no bytecode, no cache) on `python`."""
    env = dict(os.environ, OPENFIST_GREEN_TREES="off", PYTHONDONTWRITEBYTECODE="1")
    return run([python, "-B", "-m", "pytest", *args, "--tb=short", "-q", "-p", "no:cacheprovider"], cwd=str(REPO),
               capture_output=True, text=True, timeout=timeout, env=env)


def first_failure(text: str, limit: int = TAIL_CHARS) -> str:
    """The first failure's short traceback in pytest's `-q --tb=short` output ('' when there is none): its section from
    the `____ name ____` line to the next section or the summary. Its end is kept (the assertion is last)."""
    out: List[str] = []
    for ln in (text or "").splitlines():
        if _SECTION.match(ln.strip()):
            if out:
                break
            out.append(ln)
        elif out:
            if ln.startswith("====="):
                break
            out.append(ln)
    return "\n".join(out)[-limit:]


def keep_proof(root: Path, name: str, label: str, res: Any) -> str:
    """A suite run's whole output, kept in proofs/ (the newest PROOFS_KEEP); its path from `root`, '' when it could not be
    written. Before 2026-12-11 only the summary and the failing names were kept: the night's red of Python 3.13.18 named
    a live test whose traceback was gone with the environment, and the morning could not say why it failed."""
    writable(root)
    folder = root / "proofs"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{name}-{label}.txt"
        text = (getattr(res, "stdout", "") or "") + "\n" + (getattr(res, "stderr", "") or "")
        path.write_text(text, encoding="utf-8", errors="replace")
        for old in sorted(folder.glob("*.txt"))[:-PROOFS_KEEP]:
            old.unlink()
        return path.relative_to(root).as_posix()
    except OSError:
        return ""


def _suite(root: Path, run: Run, python: str, name: str, label: str) -> Dict[str, Any]:
    """The whole suite on `python` (stops at the first failure, as the hook does), recorded and kept."""
    t0 = time.time()
    res = _pytest(run, python, ["tests/", "-x"], 3600)
    text = getattr(res, "stdout", "") or ""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    green = getattr(res, "returncode", 1) == 0
    out = {"green": green, "at": _now(), "seconds": round(time.time() - t0), "summary": (lines[-1] if lines else "")[:200],
           "failed": [ln for ln in lines if ln.startswith("FAILED") or ln.startswith("ERROR")][:5],
           "log": keep_proof(root, name, label, res)}
    if not green:
        out["tail"] = first_failure(text)
    return out


def failed_tests(failed: Sequence[str]) -> List[str]:
    """The test ids in pytest's FAILED/ERROR summary lines."""
    return [m.group(1) for m in (_FAILED_LINE.match(str(f)) for f in failed) if m]


def prove(root: Path = ROOT, run: Run = quiet_run, name: Optional[str] = None, recheck: bool = True) -> Dict[str, Any]:
    """The pre-push hook's own command on this environment, recorded (the hook itself runs through `run`), its whole
    output kept (proofs/, `log`) and the first failure's traceback in the record (`tail`).

    One chokepoint for "is this candidate good": the night's Python step (PU2) and the package step (PU3) both ask it.
    A red run is checked before the candidate is blamed (`recheck`), because a red costs it a week. Found 2026-12-11: the
    night's Python 3.13.18 was red on a live host-agent test that passed 3 of 3 times on 3.13.18 the next morning, with
    the integration folder green on it (160 passed, as the same standard user the night runs as):
      * the failed tests run again on it; they pass = a flaky test, not the candidate: the whole suite once more, and
        that run's verdict stands; the flaky tests are named (`flaky`), the first run kept (`first`);
      * they fail again = the same tests on the active environment; they fail there too = the code's tests are red,
        not the candidate's (`red_head`: never blamed on it; the step tries again when the code changes)."""
    rec = load(root)
    name = name or rec.get("candidate") or rec.get("active")
    entry = rec["envs"].get(name or "") or {}
    py = str(entry.get("python") or "")
    if not py or not Path(py).is_file():
        return {"command": "prove", "state": "refused", "why": f"no environment named {name or '(none built)'}"}
    suite = _suite(root, run, py, str(name), "suite")
    state = "green" if suite["green"] else "red"
    tests = failed_tests(suite["failed"])
    if state == "red" and recheck and tests:
        again = _pytest(run, py, tests, RERUN_TIMEOUT_S)
        if getattr(again, "returncode", 1) == 0:
            first = {k: suite.get(k) for k in ("summary", "failed", "log", "tail")}
            suite = {**_suite(root, run, py, str(name), "suite-again"), "flaky": tests, "first": first}
            state = "green" if suite["green"] else "red"
        else:
            active = rec.get("active")
            apy = str((rec["envs"].get(active or "") or {}).get("python") or "")
            if active and active != name and apy and Path(apy).is_file():
                there = _pytest(run, apy, tests, RERUN_TIMEOUT_S)
                suite["on_active"] = {"env": active, "green": getattr(there, "returncode", 1) == 0}
                if not suite["on_active"]["green"]:
                    state = "red_head"
    rec = load(root)
    rec["envs"].setdefault(str(name), entry)["suite"] = suite
    save(root, rec)
    return {"command": "prove", "state": state, "env": name, **suite}


def head(run: Run = quiet_run) -> str:
    """The commit the suite ran at ('' when git cannot say): a red that is the code's waits for the code to change."""
    res = run(["git", "rev-parse", "HEAD"], cwd=str(REPO), capture_output=True, text=True, timeout=60,
              env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    out = (getattr(res, "stdout", "") or "").strip()
    return out if getattr(res, "returncode", 1) == 0 and re.fullmatch(r"[0-9a-f]{40}", out) else ""


# --------------------------------------------------------------------------- PU2: patch updates on their own, at night
def _age_days(at: Any) -> float:
    try:
        when = datetime.strptime(str(at), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return float("inf")
    return (datetime.now(timezone.utc) - when).total_seconds() / 86400.0


def own_uv(root: Path = ROOT, run: Run = quiet_run) -> Tuple[Optional[str], str]:
    """OpenFist's own uv in tools/, brought to its newest release first: uv's list of Python builds is compiled into uv,
    so an old uv never sees a new patch (uv 0.12.10 of 2026-09-04 names 3.13.15 the newest; read on the PC 2026-12-11).
    Into this folder only (pip --target; its cache in this folder too): the PC's Python gains nothing. When that fails,
    the uv found before is used and the note says so."""
    for host in PACKAGE_HOSTS:
        egress(root, host, REASON + " (uv, the installer: its newest release knows the newest Python builds)")
    env = {**os.environ, "PIP_CACHE_DIR": str(root / "pip-cache"), "PIP_DISABLE_PIP_VERSION_CHECK": "1"}
    res = run([sys.executable, "-m", "pip", "install", "--quiet", "--upgrade", "--target", str(root / "tools"), "uv"],
              capture_output=True, text=True, timeout=900, env=env)
    uv = find_uv(root)
    if getattr(res, "returncode", 1) == 0 and uv:
        return uv, ""
    return uv, "could not bring uv up to date (" + _tail(res) + ")" + ("; used the one found" if uv else "")


def interpreter_in_use(rec: Dict[str, Any], folder: Path) -> bool:
    """Does an environment still in the record run on an interpreter inside `folder`? One rule for every removal of an
    interpreter folder (discard, prune): PU3's package candidates run on the active environment's interpreter, so a
    candidate's version names a folder that is not its own (found 2026-12-11, before the package step was built: discard
    removed python-<version> without asking, and a package candidate on a patch would have taken the running interpreter)."""
    return any(_inside(str(e.get("interpreter") or ""), folder) for e in rec["envs"].values() if e.get("interpreter"))


def discard(root: Path, name: str, why: str, failed: Optional[List[str]] = None, red: bool = True) -> Dict[str, Any]:
    """A candidate that did not make it is removed: its environment and the interpreter folder made for it, never an
    environment that is or ever was active (activate marks it). `red` keeps the failure in the record, so the same patch
    waits RED_WAIT_DAYS before another try; a step that failed for another reason (the network) is tried the next night."""
    writable(root)
    rec = load(root)
    entry = rec["envs"].get(name) or {}
    if not name.startswith("host-") or name in (rec.get("active"), rec.get("previous")) or entry.get("was_active"):
        return {"removed": False, "why": f"{name} is or was active: kept"}
    version = str(entry.get("version") or name[len("host-"):])
    shutil.rmtree(str(root / "envs" / name), ignore_errors=True)
    rec = load(root)
    rec["envs"].pop(name, None)
    patch = root / f"python-{version}"
    if _parts(version) and not interpreter_in_use(rec, patch):
        shutil.rmtree(str(patch), ignore_errors=True)   # only ever its own folder, never python/, never one in use
    if red and name == f"host-{version}":   # an interpreter candidate: that patch waits (a package candidate keeps its own record)
        rec.setdefault("red", {})[version] = {"at": _now(), "why": str(why)[:300], "failed": list(failed or [])[:5]}
    if rec.get("candidate") == name:
        rec["candidate"] = rec.get("active")
    save(root, rec)
    _point(root, STAGING_POINTER, (rec["envs"].get(rec.get("active") or "") or {}).get("python"))
    return {"removed": True}


def release_sync(run: Run, python: Optional[str], windows: bool = os.name == "nt") -> str:
    """The Release Sync task's action names the active environment's pythonw (PU1b part 3), so a switch registers it
    again from the new one; only where the task already exists (a clone without the release setup never gets one). The
    old environment is kept, so the task works either way."""
    if not windows or not python:
        return "no task on this system"
    found = run(["schtasks", "/query", "/tn", SYNC_TASK], capture_output=True, text=True, timeout=60)
    if getattr(found, "returncode", 1) != 0:
        return "no task here"
    res = run([python, str(REPO / "scripts" / "release" / "sync.py"), "--install"], capture_output=True, text=True,
              timeout=120, cwd=str(REPO))
    said = (getattr(res, "stdout", "") or "") + (getattr(res, "stderr", "") or "")
    if getattr(res, "returncode", 1) != 0 or "not registered" in said:
        return "not registered again: " + _tail(res)
    return "registered again from the new environment"


# --------------------------------------------------------------------------- PU2b: one egress view; old environments go
def egress_mark(root: Path) -> int:
    """Where this run's egress lines will start in egress.jsonl (its size now)."""
    try:
        return (root / "egress.jsonl").stat().st_size
    except OSError:
        return 0


def egress_since(root: Path, mark: int) -> List[Dict[str, Any]]:
    """The egress lines written after `mark`: the step reports them, and the service puts them in its own egress log
    (self_loop.host_egress), so one view shows every outbound call. The file stays the record on the PC."""
    try:
        with open(root / "egress.jsonl", "rb") as f:
            f.seek(max(0, int(mark)))
            data = f.read()
    except OSError:
        return []
    out: List[Dict[str, Any]] = []
    for ln in data.decode("utf-8", "replace").splitlines():
        try:
            item = json.loads(ln)
        except ValueError:
            continue
        if isinstance(item, dict) and item.get("host"):
            out.append(item)
    return out[:EGRESS_REPORT_MAX]


def _norm(text: str) -> str:
    """A path as text in any file (JSON-escaped backslashes, either separator, any case) in one comparable form."""
    return str(text).replace("\\\\", "/").replace("\\", "/").lower()


def claude_context_db() -> Path:
    """The host agent's record of the repos connected to Claude Code (host_control_main: JOBS_DIR.parent/claude-context)."""
    jobs = Path(os.getenv("OPENFIST_HOST_JOBS_DIR", "") or (REPO / "evaluation" / "detached"))
    return jobs.parent / "claude-context" / "claude-context.sqlite"


def references(run: Run = quiet_run, windows: bool = os.name == "nt", install_root: Path = REPO,
               context_db: Optional[Path] = None) -> Optional[List[Tuple[str, str]]]:
    """(where, text) for every place outside .openfist-python that can name an environment's interpreter: each connected
    repo's Claude Code settings and MCP config (their hook and headers commands carry the agent's interpreter; the paths
    come from claude_context's record), the installer's venvs (pyvenv.cfg's home), and the Release Sync task's action.
    None when the record of connected repos cannot be read: then nothing is removed."""
    found: List[Tuple[str, str]] = []

    def add(where: str, path: str) -> None:
        try:
            found.append((where, Path(path).read_text(encoding="utf-8", errors="replace")))
        except (OSError, ValueError):
            pass
    db = context_db or claude_context_db()
    if db.is_file():
        try:
            with contextlib.closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
                rows = conn.execute("SELECT root, settings, mcp FROM repos").fetchall()
        except sqlite3.Error:
            return None
        for repo, settings, mcp in rows:
            add(f"{repo}'s Claude Code settings", str(settings or ""))
            add(f"{repo}'s MCP config", str(mcp or "").split(" (local scope")[0])
    for cfg in sorted(install_root.glob(".venv-*/pyvenv.cfg")):
        add(f"the installer's {cfg.parent.name}", str(cfg))
    if windows:
        res = run(["schtasks", "/query", "/tn", SYNC_TASK, "/xml"], capture_output=True, text=True, timeout=60)
        if getattr(res, "returncode", 1) == 0:
            found.append(("the Release Sync task", getattr(res, "stdout", "") or ""))
    return found


def running_paths(run: Run = quiet_run, windows: bool = os.name == "nt") -> Optional[str]:
    """Every running process's program (Windows) or command line (elsewhere), as one text; None when it cannot be read."""
    cmd = (["powershell", "-NoProfile", "-NonInteractive", "-Command",
            "Get-CimInstance Win32_Process | ForEach-Object { $_.ExecutablePath }"] if windows else ["ps", "-axo", "args="])
    try:
        res = run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    return getattr(res, "stdout", "") or "" if getattr(res, "returncode", 1) == 0 else None


def _named(path: Path, texts: List[Tuple[str, str]]) -> List[str]:
    want = _norm(Path(os.path.abspath(str(path))).as_posix()).rstrip("/") + "/"
    return [where for where, text in texts if want in _norm(text)]


def _remove_dir(path: Path, windows: bool) -> bool:
    """Gone, or False. On Windows the folder is renamed first: Windows refuses that while a program in it runs."""
    if not path.exists():
        return True
    target = path
    if windows:
        target = path.parent / f".removing-{path.name}"
        try:
            os.replace(str(path), str(target))
        except OSError:
            return False
    shutil.rmtree(str(target), ignore_errors=True)
    return not target.exists()


def prune(root: Path = ROOT, run: Run = quiet_run, dry_run: bool = False, windows: bool = os.name == "nt",
          install_root: Path = REPO, context_db: Optional[Path] = None) -> Dict[str, Any]:
    """PU2b: environments older than the one before (each kept since it was active) are removed, with the patch folder
    made for them, once the active one has run GREEN_WEEK_DAYS with a green suite and no rollback -- and only when
    nothing outside this folder names them (references()) and no running process runs from them. A named one is kept and
    said: connecting Claude Code again in that repo moves its hooks (the night does not: that rotates the repo's key and
    rewrites his .claude files). Never the active one, the one before, the candidate, or python/ (the first minor's
    link, which the installer's venvs may name). `dry_run`: says what would go."""
    if not dry_run:
        writable(root)
    rec = load(root)
    active, previous = rec.get("active"), rec.get("previous")
    olds = sorted(n for n in rec["envs"] if n.startswith("host-") and n not in (active, previous, rec.get("candidate")))
    out: Dict[str, Any] = {"removed": [], "kept": {}}
    if not active or not olds:
        return out
    entry = rec["envs"].get(active) or {}
    week = min(_age_days(rec.get("activated")), _age_days(rec.get("rolled_back")) if rec.get("rolled_back") else float("inf"))
    if week < GREEN_WEEK_DAYS or not (entry.get("suite") or {}).get("green"):
        out["kept"] = {n: f"waits for {active}'s green week" for n in olds}
        return out
    refs = references(run, windows, install_root, context_db)
    procs = running_paths(run, windows)
    if refs is None or procs is None:
        out["kept"] = {n: "could not read " + ("which repos are connected" if refs is None else "the running programs") for n in olds}
        return out
    texts = refs + [("a running program", procs)]
    for name in olds:
        env_dir = root / "envs" / name
        version = str((rec["envs"].get(name) or {}).get("version") or name[len("host-"):])
        patch = root / f"python-{version}"
        named = _named(env_dir, texts) + (_named(patch, texts) if _parts(version) else [])
        if named:
            out["kept"][name] = "named by " + ", ".join(sorted(set(named)))[:200]
            continue
        if dry_run:
            out.setdefault("would_remove", []).append(name)
            continue
        if not _remove_dir(env_dir, windows):
            out["kept"][name] = "in use: Windows refused to move its folder"
            continue
        rec = load(root)
        rec["envs"].pop(name, None)
        if _parts(version) and not interpreter_in_use(rec, patch):
            _remove_dir(patch, windows)
        rec.setdefault("removed", {})[name] = {"at": _now(), "why": f"older than the one before; {active} ran a green week"}
        save(root, rec)
        out["removed"].append(name)
    return out


def update(root: Path = ROOT, run: Run = quiet_run, minor: str = MINOR, dry_run: bool = False,
           windows: bool = os.name == "nt") -> Dict[str, Any]:
    """The night's step: `_update` (the newest patch), then `prune` (old environments); its result carries every egress
    line the run wrote, on every path (one wrapper, not one per return), for the service's egress log."""
    mark = egress_mark(root)
    try:
        out = _update(root, run, minor, dry_run)
    except Exception as exc:  # noqa: BLE001 -- a step cut short still reports what it downloaded from where
        out = {"command": "update", "minor": minor, "dry_run": bool(dry_run), "state": "failed",
               "summary": f"{type(exc).__name__}: {exc}"[:400]}
    if out.get("state") != "skipped":
        try:
            pruned = prune(root, run, dry_run=dry_run, windows=windows)
        except Exception as exc:  # noqa: BLE001 -- removing old environments never costs the step its result
            pruned = {"removed": [], "kept": {}, "error": f"{type(exc).__name__}: {exc}"[:200]}
        out["pruned"] = pruned
        gone = pruned.get("removed") or pruned.get("would_remove") or []
        if gone:
            verb = "would remove" if dry_run else "removed"
            out["summary"] = (str(out.get("summary") or "") + f"; {verb} {', '.join(gone)} (older than the one before)")[:400]
    out["egress"] = egress_since(root, mark)
    return out


def _update(root: Path = ROOT, run: Run = quiet_run, minor: str = MINOR, dry_run: bool = False) -> Dict[str, Any]:
    """The night's step (scripts/selfimprove/loop.py python): the newest patch of `minor` uv knows, built beside the
    running one, proven by the pre-push suite, switched to only when green (the one before kept); one that fails is
    removed and recorded. The host agent runs the new one from its next start; the night's scripts and the pre-push suite
    (`run`) at once. A new minor waits for the package locks (PU3). `dry_run`: says what it would do, downloads nothing."""
    t0 = time.time()
    base: Dict[str, Any] = {"command": "update", "minor": minor, "dry_run": bool(dry_run)}
    rec = load(root)
    active = rec.get("active")
    have = str((rec["envs"].get(active or "") or {}).get("version") or "")
    if not active or not _parts(have):
        return {**base, "state": "skipped", "summary": "no environment of OpenFist's own is active (the installer makes one)"}
    uv, note = (find_uv(root), "") if dry_run else own_uv(root, run)
    if not uv and dry_run:
        return {**base, "state": "dry_run", "active": active, "have": have,
                "summary": "no uv here yet: a real run first gets OpenFist's own (tools/), then asks it for the newest patch"}
    if not uv:
        return {**base, "state": "failed", "summary": "no uv here" + (": " + note if note else "")}
    items = downloads(root, run, uv, minor)
    newest = str(items[0]["version"]) if items else ""
    out: Dict[str, Any] = {**base, "active": active, "have": have, "newest": newest, **({"uv_note": note} if note else {})}
    if not newest:
        return {**out, "state": "failed", "summary": f"uv named no Python {minor} build"}
    if _parts(newest) <= _parts(have):
        return {**out, "state": "current", "summary": f"Python {have} is the newest {minor} patch uv knows"}
    held = rec.get("head_red") or {}
    if held.get("version") == newest and held.get("head") and held.get("head") == head(run):
        return {**out, "state": "waiting", "summary": (f"Python {newest} waits: OpenFist's own tests failed on {active} too "
                                                       f"at {str(held['head'])[:7]}; tried again when the code changes")[:400]}
    red = (rec.get("red") or {}).get(newest) or {}
    if red and _age_days(red.get("at")) < RED_WAIT_DAYS:
        return {**out, "state": "waiting", "summary": f"Python {newest} failed on {str(red.get('at'))[:10]} ({red.get('why')}); "
                                                      f"tried again {RED_WAIT_DAYS} days after"[:400]}
    if dry_run:
        return {**out, "state": "dry_run", "summary": f"would build Python {newest} beside {have}, run the suite on it and switch only on green"}
    name = f"host-{newest}"
    built = build(root, run, minor, version=newest)
    if built.get("state") != "built":
        why = str(built.get("why") or "the build failed")
        real = why.startswith("the check failed")    # the packages do not work on it: the patch's fault, not the network's
        discard(root, name, why, red=real)
        return {**out, "state": "red" if real else "failed", "env": name, "seconds": round(time.time() - t0),
                "summary": f"Python {newest} not switched to: {why}; removed"[:400]}
    proved = prove(root, run, name)
    evidence = {k: proved[k] for k in ("log", "tail", "flaky", "on_active") if proved.get(k)}
    if proved.get("state") == "red_head":
        why = f"the same tests fail on {active} too: OpenFist's own tests are red, not Python {newest}"
        discard(root, name, why, red=False)
        rec = load(root)
        rec["head_red"] = {"version": newest, "head": head(run), "at": _now(), "failed": list(proved.get("failed") or [])[:5]}
        save(root, rec)
        return {**out, "state": "red_head", "env": name, "failed": proved.get("failed") or [], **evidence,
                "seconds": round(time.time() - t0),
                "summary": f"Python {newest} not switched to: {why} ({proved.get('summary')}); tried again when the code changes"[:400]}
    if proved.get("state") != "green":
        why = "the suite was red: " + str(proved.get("summary") or proved.get("why") or "")
        discard(root, name, why, proved.get("failed"))
        return {**out, "state": "red", "env": name, "failed": proved.get("failed") or [], **evidence, "seconds": round(time.time() - t0),
                "summary": f"Python {newest} not switched to: {why}; removed, tried again in {RED_WAIT_DAYS} days"[:400]}
    act = activate(root, name)
    sync = release_sync(run, act.get("python"))
    flaky = ("; a flaky test passed on a re-run first (" + ", ".join(proved.get("flaky") or [])[:120] + ")"
             if proved.get("flaky") else "")
    return {**out, "state": "switched", "env": name, "previous": act.get("previous"), "suite": proved.get("summary"),
            "release_sync": sync, "seconds": round(time.time() - t0), **evidence,
            "summary": (f"Python {have} -> {newest}: the suite was green on it ({proved.get('summary')}){flaky}; the night's "
                        f"scripts and the pre-push suite run on it now, the host agent from its next start; "
                        f"`python scripts/pyruntime.py rollback` goes back")[:400]}


# --------------------------------------------------------------------------- PU5 part 2: the ladder, and the heal
def _pointer_text(root: Path, name: str) -> str:
    try:
        lines = (root / name).read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return ""
    return lines[0].strip() if lines else ""


def starts(python: str, run: Run = quiet_run) -> str:
    """'' when `python` is there and passes the start scripts' own check (START_CHECK); else why not."""
    if not Path(python).is_file():
        return "not there"
    try:
        res = run([python, "-c", START_CHECK], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"did not start ({type(exc).__name__})"
    return "" if getattr(res, "returncode", 1) == 0 else "cannot import the agent's packages"


def _env_rungs(root: Path, rec: Dict[str, Any]) -> List[Tuple[str, str]]:
    """Every environment under envs/ with an interpreter, newest Python first (the newest made first within one)."""
    found = []
    try:
        dirs = [d for d in (root / "envs").iterdir() if d.is_dir()]
    except OSError:
        dirs = []
    for d in dirs:
        py = env_python(d)
        if not py.is_file():
            continue
        named = re.match(r"host-(\d+\.\d+\.\d+)", d.name)
        version = str((rec["envs"].get(d.name) or {}).get("version") or (named.group(1) if named else ""))
        try:
            made = py.stat().st_mtime
        except OSError:
            made = 0.0
        found.append((_parts(version), made, d.name, str(py)))
    found.sort(reverse=True)
    return [("env:" + name, py) for _v, _m, name, py in found]


def _below_floor(version: str) -> bool:
    return _parts(version)[:2] < HOST_FLOOR


def choose(root: Path = ROOT, run: Run = quiet_run, staging: bool = False, heal_ok: bool = True,
           pc: Optional[str] = None) -> Dict[str, Any]:
    """The one ladder the start scripts (after their pointer) and the door walk: the pointer (staging's first, for
    --staging), runtime.json's previous, every other environment under envs/ (newest first), each when it passes
    START_CHECK; then the PC's python (`pc`, the Python asking) at or above HOST_FLOOR when it passes it too. Below the
    floor, or when it cannot import the agent's packages, OpenFist's Python is built again (`heal`) where it was
    installed before (a record here) or where the PC's cannot load the agent at all; staging never heals (it never
    changes what production runs). When nothing else will, the PC's python, said: the agent always comes up."""
    pc = pc or sys.executable
    rec = load(root)
    base: Dict[str, Any] = {"command": "choose", "staging": bool(staging)}
    skipped: List[Dict[str, str]] = []
    tried = set()

    def chosen(rung: str, python: str, **more: Any) -> Dict[str, Any]:
        return {**base, "state": more.pop("state", "chosen"), "rung": rung, "python": python, "skipped": skipped, **more}

    def ladder():
        if staging:
            yield "staging", _pointer_text(root, STAGING_POINTER)
        yield "pointer", _pointer_text(root, AGENT_POINTER)
        yield "previous", str((rec["envs"].get(rec.get("previous") or "") or {}).get("python") or "")
        for rung in _env_rungs(root, rec):
            yield rung

    for rung, python in ladder():
        if not python or _norm(python) in tried:
            continue
        tried.add(_norm(python))
        why = starts(python, run)
        if not why:
            return chosen(rung, python)
        skipped.append({"rung": rung, "python": Path(python).as_posix(), "why": why})
    below = False
    if _norm(pc) not in tried:   # the PC's python: only at or above the floor of what the agent loads
        try:
            version = _version(run, pc)
        except (OSError, subprocess.SubprocessError):
            version = ""
        below = bool(version) and _below_floor(version)
        why = ("did not say its version" if not version else
               f"Python {version} is below {'.'.join(str(x) for x in HOST_FLOOR)}, the oldest the agent loads" if below else
               starts(pc, run))
        if not why:
            return chosen("pc", pc)
        skipped.append({"rung": "pc", "python": Path(pc).as_posix(), "why": why})
    installed = (root / RECORD).is_file()
    if staging:
        note = "staging never heals"
    elif not heal_ok:
        note = "asked not to heal"
    elif not installed and not below:
        note = "OpenFist's Python was never installed here (scripts/install.py makes it)"
    else:
        try:
            healed = heal(root, run, why="; ".join(f"{s['rung']}: {s['why']}" for s in skipped)[:300])
        except Exception as exc:  # noqa: BLE001 -- the agent always comes up: a heal that could not even start is said
            healed = {"command": "heal", "state": "failed", "why": f"{type(exc).__name__}: {exc}"[:300]}
        if healed.get("state") == "healed":
            return chosen("healed", str(healed["python"]), state="healed", heal=healed)
        return chosen("pc", pc, state="last_resort", heal=healed, why="nothing else starts and the heal did not")
    return chosen("pc", pc, state="last_resort", why=f"nothing else starts; {note}")


@contextlib.contextmanager
def _one_heal(root: Path):
    """True while this process holds the heal lock (an exclusive file in this folder), False when another heal does."""
    path = root / HEAL_LOCK
    try:
        if time.time() - path.stat().st_mtime > HEAL_LOCK_STALE_S:
            path.unlink()
    except OSError:
        pass
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except OSError:
        yield False
        return
    try:
        os.write(fd, json.dumps({"pid": os.getpid(), "at": _now()}).encode("utf-8"))
        os.close(fd)
        yield True
    finally:
        try:
            path.unlink()
        except OSError:
            pass


def heal(root: Path = ROOT, run: Run = quiet_run, minor: str = MINOR, why: str = "", force: bool = False) -> Dict[str, Any]:
    """OpenFist's Python built again and made the agent's, when nothing on the ladder starts: uv (OpenFist's own in
    tools/, got with the asking Python's pip when there is none), its CPython `minor`, the environment from the lock, the
    check, activate; the Release Sync task follows, as after a switch. Every download's egress line is written before it.
    An environment of the same name that is there but does not start is never removed or reused: the healed one gets a
    name of its own. One heal at a time; one that failed waits HEAL_RETRY_MINUTES (`force`, the command: now)."""
    t0 = time.time()
    base: Dict[str, Any] = {"command": "heal", "minor": minor}
    writable(root)
    root.mkdir(parents=True, exist_ok=True)
    last = load(root).get("heal") or {}
    if not force and last.get("state") == "failed" and _age_days(last.get("at")) * 1440 < HEAL_RETRY_MINUTES:
        return {**base, "state": "waiting",
                "why": f"the heal at {last.get('at')} failed ({last.get('why')}); tried again {HEAL_RETRY_MINUTES} minutes after"[:400]}
    with _one_heal(root) as mine:
        if not mine:
            return {**base, "state": "busy", "why": "another heal is running"}
        _say("nothing on the ladder starts" + (f" ({why})" if why else "") + ": building OpenFist's Python again")
        try:
            out = _heal(root, run, minor)
        except Exception as exc:  # noqa: BLE001 -- a heal cut short is recorded and the ladder's last rung still answers
            out = {"state": "failed", "why": f"{type(exc).__name__}: {exc}"[:300]}
        out = {**base, **out, "seconds": round(time.time() - t0)}
        rec = load(root)
        rec["heal"] = {"at": _now(), "state": out["state"], "why": str(out.get("why") or why)[:300], "env": out.get("env"),
                       "seconds": out["seconds"]}
        save(root, rec)
    return out


def _heal(root: Path, run: Run, minor: str) -> Dict[str, Any]:
    uv, why = get_uv(root, run)
    if not uv:
        return {"state": "failed", "why": why}
    got = interpreter(root, run, minor, uv=uv)
    if got.get("state") != "ready":
        return {"state": "failed", "why": str(got.get("why"))}
    name = f"host-{got['version']}"
    there = env_python(root / "envs" / name)
    if there.is_file() and starts(str(there), run):
        name += "-healed"
    built = build(root, run, minor, name=name, interpreter_path=str(got["interpreter"]))
    if built.get("state") != "built":
        return {"state": "failed", "env": name, "why": str(built.get("why") or "the build failed")}
    act = activate(root, name)
    if act.get("state") != "active":
        return {"state": "failed", "env": name, "why": str(act.get("why"))}
    return {"state": "healed", "env": name, "python": act["python"], "version": got["version"],
            "previous": act.get("previous"), "release_sync": release_sync(run, act.get("python"))}


def own_python(root: Path = ROOT, run: Run = quiet_run, heal_ok: bool = True) -> str:
    """The Python OpenFist's host scripts and the pre-push suite run on: the ladder's choice (`choose`)."""
    return str(choose(root, run, heal_ok=heal_ok)["python"])


def said(out: Dict[str, Any]) -> List[str]:
    """`choose`'s result as the lines a person reads: each rung passed over and why, a heal, the last resort."""
    lines = [f"skipped {s['rung']} ({s['python']}): {s['why']}" for s in out.get("skipped") or []]
    healed = out.get("heal") or {}
    if healed:
        lines.append(f"heal: {healed.get('state')}" + (f", {healed.get('env')}" if healed.get("env") else "")
                     + (f" ({healed.get('why')})" if healed.get("why") else ""))
    if out.get("state") == "last_resort":
        lines.append(f"last resort, the PC's python: {out.get('why')}")
    return lines


def run_on_own(args: Sequence[str], root: Path = ROOT, run: Run = quiet_run, popen: Run = quiet_popen,
               sink: Any = None) -> int:
    """`args` on the ladder's choice (own_python); its output (stdout and stderr together) passes through as it comes, its exit code is
    returned. Streamed through a pipe, not inherited: a child started without a window cannot write to its parent's
    console, and the hook and the job logs must see every line."""
    picked = choose(root, run)
    py = str(picked["python"])
    out = sink if sink is not None else getattr(sys.stdout, "buffer", None)   # pythonw has no stdout: read and drop
    if out is not None:
        for line in said(picked) + [Path(py).as_posix()]:
            out.write(("[python] " + line + "\n").encode("utf-8"))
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
    ap.add_argument("command", choices=["build", "activate", "rollback", "prove", "status", "interpreter", "update", "prune",
                                        "choose", "heal"])
    ap.add_argument("--minor", default=MINOR, help=f"the Python minor version to build (default {MINOR})")
    ap.add_argument("--env", default=None, help="an environment by name (host-<version>) for activate and prove")
    ap.add_argument("--dry-run", action="store_true", help="update, prune: say what it would do; download or remove nothing")
    ap.add_argument("--staging", action="store_true", help="choose: the staging agent's (its pointer first; never heals)")
    ap.add_argument("--no-heal", action="store_true", help="choose: say what the ladder finds; build nothing")
    a = ap.parse_args(argv)
    if a.command == "choose":
        out = choose(staging=a.staging, heal_ok=not a.no_heal)
        for line in said(out):
            _say(line)
        print(CHOSEN_MARK + Path(str(out["python"])).as_posix(), flush=True)
        print(RESULT_MARK + json.dumps(out), flush=True)
        return 0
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
    elif a.command == "update":
        out = update(minor=a.minor, dry_run=a.dry_run)
    elif a.command == "heal":
        out = heal(minor=a.minor, why="asked by hand", force=True)
    elif a.command == "prune":
        out = {"command": "prune", "state": "dry_run" if a.dry_run else "pruned", **prune(dry_run=a.dry_run)}
    else:
        out = status()
    print(RESULT_MARK + json.dumps(out), flush=True)
    return 0 if out.get("state") in ("built", "active", "rolled_back", "green", "not_active", "ready", "current", "switched",
                                     "waiting", "dry_run", "skipped", "pruned", "healed") else 1


if __name__ == "__main__":
    sys.exit(main())
