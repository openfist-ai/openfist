r"""The launcher's native venvs on OpenFist's own Python (REQUIREMENTS 11ga, PLAN 10bc PU5 part 3).

.venv-service and .venv-runner let the service and the runner run without Docker (11bn/11bo: start-stack's native
fallback). On a PC installed before OpenFist had its own Python they were made from the PC's Python, which kept the
service's and the runner's code loadable on that Python (tests/test_py39_compat.py's FLOORS). `move` makes such a venv
again on the interpreter of the environment the host agent runs on (runtime.json's active), from the host lock of its
minor:

    1. the old one is moved aside into .openfist-python/kept/ (Windows refuses that while a program runs from it, so a
       running fallback is never touched; the running programs are read first as well);
    2. the new one is made where the old one was (a venv's own scripts name its path), its requirements installed from
       the lock, then `pip check` and its imports;
    3. anything red: the half-made one goes and the old one is put back where it was. Green: the old one is kept
       KEEP_DAYS, then `prune` removes it (never while a program runs from it).

A venv is behind when it is not on OpenFist's own interpreter (made from the PC's Python) or not on its minor. The
night's Python step moves the ones behind (scripts/selfimprove/loop.py python, after the interpreter and the packages);
by hand:

    python scripts/pyvenvs.py status
    python scripts/pyvenvs.py move [--venv .venv-service] [--dry-run]
    python scripts/pyvenvs.py prune [--dry-run]

Every download's egress line is written before pip starts (the package index; no credentials go anywhere). Where
OpenFist's own Python was never installed (no runtime.json) nothing is moved. .venv-host is read by nothing since PU1 and
is left alone.

.venv-image (torch on the card; the image backend serves from it) is never moved by `move` or the night. `image` makes it
again BESIDE the running one (PU5 part 3b), on OpenFist's own Python of install.IMAGE_MINOR (torch's CUDA index has no
wheels past it), with the running one's own versions as pins (one variable per change: only the interpreter moves):

    1. the game check (loop.py playing): never while a program of the owner's has the card;
    2. .venv-image.new: torch from its index as install.py gives it to a new machine, then the image packages; pip check;
       torch must see the same device the running one sees;
    3. the smoke: the running backend lets go of the card (/unload; it loads again on its next picture), imaged.py from
       the new venv on a spare port of 127.0.0.1, its /health and one small picture;
    4. the switch, only when the image backend can be stopped and started again (its Windows task) or nothing runs from
       it: stopped, the old one moved aside into kept/ (a week, then `prune`), the new one renamed into place, started,
       its /health; anything red puts the old one back and starts it again.

    python scripts/pyvenvs.py image [--dry-run]

The queue runs it by hand, never in the night window.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import pyruntime as pr  # noqa: E402  -- OpenFist's own Python: its record, its egress lines, its guards

Run = Callable[..., Any]
ROOT = pr.ROOT
RESULT_MARK = "=== openfist venvs: "
KEPT = "kept"            # .openfist-python/kept/<venv>-<version>-<when>: the one before, for KEEP_DAYS
KEEP_DAYS = 7
REASON = pr.REASON + " (the launcher's native venvs, PLAN 10bc PU5 part 3)"
# venv -> its requirements and what it must import (the service's and the runner's own requirements files)
NATIVE: Dict[str, Dict[str, str]] = {
    ".venv-service": {"requirements": "openfist-service/requirements.txt",
                      "check": "import fastapi, uvicorn, httpx, pydantic, websockets, multipart, qrcode, pypdf, docx, "
                               "tzdata"},
    ".venv-runner": {"requirements": "openfist-runner/requirements.txt", "check": "import fastapi, uvicorn, httpx"},
}
# reported by `status`, never moved by `move` or the night: why
REPORTED: Dict[str, str] = {
    ".venv-image": ("torch on the card, in use by the image backend: made beside the running one with its own smoke, "
                    "by `pyvenvs.py image` (PU5 part 3b), never by the night"),
    ".venv-host": "read by nothing since PU1 (the agent runs on OpenFist's own Python): left alone",
}
_STAMP = re.compile(r"-(\d{8}T\d{6}Z)$")
INSTALL_TIMEOUT_S = 1800


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _stamp() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def venv_python(venv: Path, windows: bool = os.name == "nt") -> Path:
    return venv / ("Scripts/python.exe" if windows else "bin/python")


def writable(repo: Path) -> None:
    """Tests are non-destructive: while pytest runs a test, the checkout's own venvs are never moved (a test gives its own
    folder, tmp_path), the same rule pyruntime.writable keeps for .openfist-python."""
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        return
    try:
        same = Path(repo).resolve() == REPO.resolve()
    except OSError:
        same = False
    if same:
        raise RuntimeError("a test reached the checkout's own venvs; give it a folder of its own (tmp_path)")


def cfg(venv: Path) -> Dict[str, str]:
    """pyvenv.cfg as key -> value ({} when there is none)."""
    out: Dict[str, str] = {}
    try:
        text = (venv / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip().lower()] = value.strip()
    return out


def version_of(venv: Path) -> str:
    c = cfg(venv)
    return c.get("version") or c.get("version_info") or ""


def minor_of(version: str) -> str:
    parts = str(version or "").split(".")
    return ".".join(parts[:2]) if len(parts) >= 2 and all(p.isdigit() for p in parts[:2]) else ""


def target(root: Path = ROOT) -> Dict[str, Any]:
    """The interpreter a native venv is made from: the active environment's (the one the agent, the night and the suite
    run on, so the native service runs on the Python its code is proven on). {'why': ...} when there is none."""
    rec = pr.load(root)
    if not (root / pr.RECORD).is_file():
        return {"why": "OpenFist's own Python was never installed here (scripts/install.py makes it)"}
    entry = rec["envs"].get(rec.get("active") or "") or {}
    interp, version = str(entry.get("interpreter") or ""), str(entry.get("version") or "")
    if not interp or not Path(interp).is_file() or not minor_of(version):
        return {"why": "no active environment with an interpreter in runtime.json"}
    return {"env": rec.get("active"), "interpreter": interp, "version": version, "minor": minor_of(version)}


def behind(venv: Path, tgt: Dict[str, Any], root: Path = ROOT) -> str:
    """'' when the venv is on OpenFist's own interpreter of the target's minor; else why it is behind."""
    version, home = version_of(venv), cfg(venv).get("home", "")
    if not tgt.get("minor"):
        return ""
    if not home or not pr._inside(home, root):
        return f"made from the PC's Python ({version or 'version unknown'}), not OpenFist's own"
    if minor_of(version) != tgt["minor"]:
        return f"on Python {version or '?'}, OpenFist's is {tgt['minor']}"
    return ""


def running(venv: Path, run: Run = pr.quiet_run, windows: bool = os.name == "nt") -> Optional[bool]:
    """Does a program run from inside `venv`? None when the running programs cannot be read (then nothing is moved)."""
    text = pr.running_paths(run, windows)
    if text is None:
        return None
    want = pr._norm(Path(os.path.abspath(str(venv))).as_posix()).rstrip("/") + "/"
    return want in pr._norm(text)


def kept(root: Path = ROOT) -> List[Dict[str, Any]]:
    """The venvs kept after a move, oldest first: name, when, age in days."""
    out = []
    try:
        dirs = sorted(d for d in (root / KEPT).iterdir() if d.is_dir() and not d.name.startswith("."))
    except OSError:
        return out
    for d in dirs:
        m = _STAMP.search(d.name)
        when = ""
        if m:
            s = m.group(1)
            when = f"{s[0:4]}-{s[4:6]}-{s[6:8]}T{s[9:11]}:{s[11:13]}:{s[13:15]}Z"
        out.append({"name": d.name, "at": when, "days": round(pr._age_days(when), 1) if when else None})
    return out


def status(repo: Path = REPO, root: Path = ROOT) -> Dict[str, Any]:
    tgt = target(root)
    venvs: Dict[str, Any] = {}
    for name in list(NATIVE) + list(REPORTED):
        venv = repo / name
        if not (venv / "pyvenv.cfg").is_file():
            venvs[name] = {"there": False}
            continue
        item: Dict[str, Any] = {"there": True, "version": version_of(venv), "own": pr._inside(cfg(venv).get("home", ""), root)}
        if name in NATIVE:
            item["behind"] = behind(venv, tgt, root)
        else:
            item["not_moved_here"] = REPORTED[name]
            if name == IMAGE:
                item["behind"] = behind(venv, {"minor": _install().IMAGE_MINOR}, root)
        venvs[name] = item
    return {"command": "status", "state": "status", "target": tgt, "venvs": venvs, "kept": kept(root)}


def _ok(res: Any) -> bool:
    return getattr(res, "returncode", 1) == 0


def _build(venv: Path, base: str, req: Path, lock: Path, check: str, run: Run, windows: bool) -> str:
    """Make `venv` from `base` and install `req` from `lock`; '' when green, else why not."""
    res = run([base, "-m", "venv", str(venv)], capture_output=True, text=True, timeout=600)
    py = venv_python(venv, windows)
    if not _ok(res) or not py.is_file():
        return "could not make the venv: " + pr._tail(res)
    res = run([str(py), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", str(req), "-c", str(lock)],
              capture_output=True, text=True, timeout=INSTALL_TIMEOUT_S)
    if not _ok(res):
        return "pip install from the lock failed: " + pr._tail(res)
    res = run([str(py), "-m", "pip", "check", "--disable-pip-version-check"], capture_output=True, text=True, timeout=300)
    if not _ok(res):
        return "pip check: " + pr._tail(res)
    res = run([str(py), "-c", check], capture_output=True, text=True, timeout=300)
    if not _ok(res):
        return "cannot import its packages: " + pr._tail(res)
    return ""


def _discard(path: Path, root: Path) -> bool:
    """A half-made venv goes: renamed into kept/ first (out of the checkout at once), then removed."""
    if not path.exists():
        return True
    gone = root / KEPT / f".removing-{path.name.lstrip('.')}-{_stamp()}"
    try:
        os.replace(str(path), str(gone))
    except OSError:
        gone = path
    shutil.rmtree(str(gone), ignore_errors=True)
    return not path.exists()


def _record(root: Path, name: str, entry: Dict[str, Any]) -> None:
    rec = pr.load(root)
    native = rec.setdefault("native", {})
    native[name] = {**(native.get(name) or {}), **entry}
    pr.save(root, rec)


def move_one(name: str, repo: Path = REPO, root: Path = ROOT, run: Run = pr.quiet_run, windows: bool = os.name == "nt",
             dry_run: bool = False, tgt: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if name not in NATIVE:
        return {"state": "refused", "why": REPORTED.get(name) or f"{name} is not one of the launcher's native venvs"}
    tgt = tgt if tgt is not None else target(root)
    if not tgt.get("interpreter"):
        return {"state": "skipped", "why": tgt.get("why") or "no target"}
    venv = repo / name
    if not venv_python(venv, windows).is_file():
        return {"state": "absent", "why": "not there (the installer or start-stack makes it, on OpenFist's Python)"}
    version = version_of(venv)
    why = behind(venv, tgt, root)
    if not why:
        return {"state": "current", "version": version}
    lock = repo / "locks" / f"host-py{tgt['minor']}.txt"
    req = repo / NATIVE[name]["requirements"]
    if not lock.is_file():
        return {"state": "skipped", "why": f"no lock for Python {tgt['minor']} ({lock.name})", "behind": why}
    if not req.is_file():
        return {"state": "skipped", "why": f"{NATIVE[name]['requirements']} is not in this checkout", "behind": why}
    base = {"from": version, "to": tgt["version"], "behind": why}
    if dry_run:
        return {"state": "dry_run", **base}
    busy = running(venv, run, windows)
    if busy is not False:
        return {"state": "waiting", **base,
                "why": "a program runs from it (the native fallback)" if busy else "could not read the running programs"}
    writable(repo)
    pr.writable(root)
    aside = root / KEPT / f"{name.lstrip('.')}-{version or 'unknown'}-{_stamp()}"
    aside.parent.mkdir(parents=True, exist_ok=True)
    for host in pr.PACKAGE_HOSTS:   # before anything comes down
        pr.egress(root, host, REASON)
    try:
        os.replace(str(venv), str(aside))
    except OSError as exc:
        return {"state": "waiting", **base, "why": f"could not move it aside ({type(exc).__name__}): a program may run from it"}
    failed = _build(venv, tgt["interpreter"], req, lock, NATIVE[name]["check"], run, windows)
    if failed:
        _discard(venv, root)
        try:
            os.replace(str(aside), str(venv))
            back = True
        except OSError:
            back = False
        _record(root, name, {"failed": {"at": _now(), "why": failed[:300], "to": tgt["version"]}})
        return {"state": "failed", **base, "why": failed[:400], "put_back": back,
                **({} if back else {"kept": aside.name})}
    _record(root, name, {"moved": _now(), "from": version, "to": tgt["version"], "env": tgt.get("env"),
                         "kept": aside.name, "failed": None})
    return {"state": "moved", **base, "kept": aside.name}


def prune(repo: Path = REPO, root: Path = ROOT, run: Run = pr.quiet_run, windows: bool = os.name == "nt",
          dry_run: bool = False, days: float = KEEP_DAYS) -> Dict[str, Any]:
    """The venvs kept after a move go after `days`, never while a program runs from one (or when that cannot be read)."""
    out: Dict[str, Any] = {"removed": [], "kept": {}}
    old = [k for k in kept(root) if k["days"] is not None and k["days"] >= days]
    if not old:
        return out
    text = pr.running_paths(run, windows)
    for k in old:
        path = root / KEPT / k["name"]
        if text is None:
            out["kept"][k["name"]] = "could not read the running programs"
            continue
        want = pr._norm(Path(os.path.abspath(str(path))).as_posix()).rstrip("/") + "/"
        if want in pr._norm(text):
            out["kept"][k["name"]] = "a program runs from it"
            continue
        if dry_run:
            out["removed"].append(k["name"])
            continue
        pr.writable(root)
        if _discard(path, root):
            out["removed"].append(k["name"])
        else:
            out["kept"][k["name"]] = "could not remove it"
    return out


def move(name: Optional[str] = None, repo: Path = REPO, root: Path = ROOT, run: Run = pr.quiet_run,
         windows: bool = os.name == "nt", dry_run: bool = False) -> Dict[str, Any]:
    """Each native venv that is behind, moved (or only `name`). The state is the worst one's: failed > waiting > moved
    > dry_run > current; skipped when OpenFist's Python is not here."""
    tgt = target(root)
    if not tgt.get("interpreter"):
        return {"command": "move", "state": "skipped", "summary": f"nothing moved: {tgt.get('why')}", "venvs": {}}
    mark = pr.egress_mark(root)
    venvs = {n: move_one(n, repo, root, run, windows, dry_run, tgt) for n in ([name] if name else list(NATIVE))}
    states = [v["state"] for v in venvs.values()]
    state = next((s for s in ("refused", "failed", "waiting", "moved", "dry_run") if s in states), "current")
    said = "; ".join(f"{n}: {v['state']}" + (f" ({v.get('from')} -> {v.get('to')})" if v.get("from") else "") +
                     (f": {v['why']}" if v.get("why") and v["state"] != "current" else "") for n, v in venvs.items())
    out = {"command": "move", "state": state, "target": tgt.get("version"), "venvs": venvs, "summary": said[:600]}
    if not dry_run:
        out["egress"] = pr.egress_since(root, mark)
    return out


def night_step(repo: Path = REPO, root: Path = ROOT, run: Run = pr.quiet_run, windows: bool = os.name == "nt",
               dry_run: bool = False) -> Dict[str, Any]:
    """The night's: every native venv behind OpenFist's Python moved, then the kept ones older than a week removed."""
    out = move(None, repo, root, run, windows, dry_run)
    out["command"] = "native"
    if out["state"] != "skipped":
        out["pruned"] = prune(repo, root, run, windows, dry_run)
    return out


# --------------------------------------------------------------------------- PU5 part 3b: .venv-image, beside the running one
IMAGE = ".venv-image"
IMAGE_NEW = ".venv-image.new"      # made beside the running one; renamed into place only on green
IMAGE_TASK = "\\OpenFist\\OpenFist Image Backend"   # scripts/install-services.ps1's: start-image-backend.ps1 serves from .venv-image
TORCH_HOST = "download.pytorch.org"
IMAGE_REASON = pr.REASON + " (the image backend's venv on OpenFist's own Python, PLAN 10bc PU5 part 3b)"
IMAGE_CHECK = ("import torch, diffusers, transformers, accelerate, safetensors, sentencepiece, fastapi, uvicorn, PIL; "
               "mps = getattr(torch.backends, 'mps', None); "
               "print('cuda' if torch.cuda.is_available() else 'mps' if mps is not None and mps.is_available() else 'cpu')")
PINS_FILE = "openfist-pins.txt"     # inside the new venv: the running one's versions it was made with
SKIP_PINS = {"pip", "setuptools", "wheel", "distribute"}
SMOKE_PROMPT = "a small red cube on a white table"
SMOKE_LOG = "image-backend-smoke.log"
HEALTH_WAIT_S = 240
STOP_WAIT_S = 60
PICTURE_TIMEOUT_S = 300
Http = Callable[..., Optional[Dict[str, Any]]]


def _install() -> Any:
    """scripts/install.py: the image venv's minor, torch's index and the image packages -- one source for a new machine
    (install_image_backend) and a move. Standard library only; nothing runs at import."""
    import install  # noqa: WPS433
    return install


def http_json(url: str, body: Optional[Dict[str, Any]] = None, timeout: float = 10) -> Optional[Dict[str, Any]]:
    """GET (or POST `body`) on this machine: the answer's JSON, or None when it does not answer 200."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET",
                                 headers={"Content-Type": "application/json"} if data is not None else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:  # nosec B310 -- 127.0.0.1 only
            if getattr(res, "status", 200) != 200:
                return None
            got = json.loads(res.read().decode("utf-8", "replace") or "{}")
            return got if isinstance(got, dict) else {"value": got}
    except (OSError, ValueError):
        return None


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def image_port() -> int:
    """The image backend's port (OPENFIST_IMAGE_PORT, as start-image-backend.ps1 and the installer serve it)."""
    try:
        return int(os.environ.get("OPENFIST_IMAGE_PORT") or 7860)
    except ValueError:
        return 7860


def game_check(run: Run = pr.quiet_run) -> str:
    """'' when no program of the owner's has the graphics card (loop.py playing, 10bd GW3); else why not -- including
    when it could not tell."""
    res = run([sys.executable, "-B", str(REPO / "scripts" / "selfimprove" / "loop.py"), "playing"],
              capture_output=True, text=True, timeout=180)
    rc = getattr(res, "returncode", 2)
    if rc == 0:
        return ""
    lines = [ln.strip() for ln in (getattr(res, "stdout", "") or "").splitlines() if ln.strip()]
    return (lines[-1] if lines else "") or ("in use" if rc == 1 else "unknown: the game check said nothing")


def task(action: str, run: Run, windows: bool) -> bool:
    """The image backend's Windows task: 'query' (is it there), 'end', 'run'. False off Windows (nothing restarts it here)."""
    if not windows:
        return False
    flag = {"query": "/query", "end": "/end", "run": "/run"}[action]
    return _ok(run(["schtasks", flag, "/tn", IMAGE_TASK], capture_output=True, text=True, timeout=60))


def pins(py: Path, run: Run) -> Optional[List[str]]:
    """The venv's installed versions as pins (pip freeze, less pip's own tools and anything not `name==version`)."""
    res = run([str(py), "-m", "pip", "freeze", "--disable-pip-version-check"], capture_output=True, text=True, timeout=300)
    if not _ok(res):
        return None
    out = []
    for line in (getattr(res, "stdout", "") or "").splitlines():
        line = line.strip()
        name = re.split(r"[=<>!~ @;\[]", line, maxsplit=1)[0].strip().lower()
        if line and not line.startswith(("#", "-")) and "==" in line and " @ " not in line and name not in SKIP_PINS:
            out.append(line)
    return out


def device_of(py: Path, run: Run) -> str:
    """'cuda', 'mps' or 'cpu' as the venv's torch sees the machine; '' when it cannot import the image packages."""
    res = run([str(py), "-c", IMAGE_CHECK], capture_output=True, text=True, timeout=600)
    lines = [ln.strip() for ln in (getattr(res, "stdout", "") or "").splitlines() if ln.strip()]
    return lines[-1] if _ok(res) and lines and lines[-1] in ("cuda", "mps", "cpu") else ""


def _beside(venv: Path, new: Path, tgt: Dict[str, Any], root: Path, run: Run, windows: bool) -> Tuple[str, Dict[str, Any]]:
    """.venv-image.new made from OpenFist's interpreter with the running one's pins; ('', what) when green, else (why, what).
    A .new left by a try that stopped before its switch is used again when it is on the target and imports."""
    inst = _install()
    old_device = device_of(venv_python(venv, windows), run)
    info = inst.detect_platform()
    want = old_device or ("cuda" if info.get("accelerator") == "cuda" else str(info.get("accelerator") or "cpu"))
    new_py = venv_python(new, windows)
    if new_py.is_file():
        if not behind(new, tgt, root) and device_of(new_py, run) == want:
            return "", {"device": want, "reused": True}
        _discard(new, root)
    got = pins(venv_python(venv, windows), run)
    if got is None:
        return "could not read the running venv's versions (pip freeze)", {}
    res = run([tgt["interpreter"], "-m", "venv", str(new)], capture_output=True, text=True, timeout=600)
    if not _ok(res) or not new_py.is_file():
        return "could not make the venv: " + pr._tail(res), {}
    pin_file = new / PINS_FILE
    pin_file.write_text("\n".join(got) + "\n", encoding="utf-8")
    for host in (TORCH_HOST,) + tuple(pr.PACKAGE_HOSTS):   # before anything comes down
        pr.egress(root, host, IMAGE_REASON)
    pip = [str(new_py), "-m", "pip", "install", "--quiet", "--disable-pip-version-check"]
    torch_args = inst.torch_install_args(info)
    # torch (and torchvision) from torch's own index, without their dependencies: that index carries only some of them;
    # then everything from the package index, where the torch already there satisfies its pin
    res = run(pip + ["--no-deps"] + torch_args + ["-c", str(pin_file)], capture_output=True, text=True,
              timeout=INSTALL_TIMEOUT_S)
    if not _ok(res):
        return "torch from its index failed: " + pr._tail(res), {}
    wanted = [a for a in torch_args if not a.startswith("-") and "://" not in a]
    res = run(pip + wanted + list(inst.IMAGE_PACKAGES) + ["-c", str(pin_file)], capture_output=True, text=True,
              timeout=INSTALL_TIMEOUT_S)
    if not _ok(res):
        return "the image packages failed: " + pr._tail(res), {}
    res = run([str(new_py), "-m", "pip", "check", "--disable-pip-version-check"], capture_output=True, text=True, timeout=300)
    if not _ok(res):
        return "pip check: " + pr._tail(res), {}
    device = device_of(new_py, run)
    if device != want:
        return (f"torch in the new venv sees {device or 'nothing (it cannot import the image packages)'}; "
                f"the running one sees {want}"), {}
    return "", {"device": device, "pins": len(got)}


def _wait(check: Callable[[], bool], seconds: float, sleep: Callable[[float], None], step: float = 2.0) -> bool:
    for _ in range(max(1, int(seconds / step))):
        if check():
            return True
        sleep(step)
    return check()


def _log_tail(path: Path, chars: int = 400) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-chars:].strip()
    except OSError:
        return ""


def smoke(repo: Path, new: Path, popen: Run, windows: bool, http: Http, sleep: Callable[[float], None],
          port: Optional[int] = None) -> Dict[str, Any]:
    """imaged.py from `new` on a spare port of 127.0.0.1: its /health, then one small picture. Stopped after, either way."""
    port = port or free_port()
    url = f"http://127.0.0.1:{port}"
    log_path = repo / "evaluation" / SMOKE_LOG
    log_path.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "OPENFIST_IMAGE_HOST": "127.0.0.1", "OPENFIST_IMAGE_PORT": str(port), "PYTHONUNBUFFERED": "1"}
    with open(log_path, "w", encoding="utf-8") as log:
        proc = popen([str(venv_python(new, windows)), "-B", "imaged.py"], cwd=str(repo / "image-backend"), env=env,
                     stdout=log, stderr=subprocess.STDOUT)
        try:
            gone = lambda: proc.poll() is not None  # noqa: E731
            if not _wait(lambda: gone() or bool(http(url + "/health", timeout=4)), HEALTH_WAIT_S, sleep) or gone():
                return {"ok": False, "why": "imaged.py from the new venv did not answer /health: " + _log_tail(log_path)}
            started = time.time()
            pic = http(url + "/sdapi/v1/txt2img", {"prompt": SMOKE_PROMPT, "width": 256, "height": 256, "steps": 1,
                                                   "seed": 1}, timeout=PICTURE_TIMEOUT_S) or {}
            took = round(time.time() - started, 1)
            images = pic.get("images") or []
            try:
                png = base64.b64decode(images[0]) if images else b""
            except (ValueError, TypeError):
                png = b""
            if not png.startswith(b"\x89PNG"):
                return {"ok": False, "why": "no picture from the new venv: " + _log_tail(log_path)}
            health = http(url + "/health", timeout=4) or {}
            return {"ok": True, "port": port, "seconds": took, "bytes": len(png), "device": health.get("device")}
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    proc.kill()


def _switch(venv: Path, new: Path, version: str, root: Path, run: Run, windows: bool, http: Http,
            sleep: Callable[[float], None]) -> Dict[str, Any]:
    """The new venv into place, only when the image backend can be stopped and started again (or nothing runs from it);
    the old one aside into kept/. Red: the old one back where it was, started again."""
    busy = running(venv, run, windows)
    if busy is None:
        return {"state": "waiting", "why": "could not read the running programs"}
    if busy and not task("query", run, windows):
        return {"state": "waiting", "why": f"the image backend runs from {IMAGE} and its task ({IMAGE_TASK}) is not "
                                           "there to stop and start it"}
    url = f"http://127.0.0.1:{image_port()}/health"
    stopped = lambda: running(venv, run, windows) is False  # noqa: E731
    if busy:
        task("end", run, windows)
        if not _wait(stopped, STOP_WAIT_S, sleep):
            task("run", run, windows)
            return {"state": "waiting", "why": "the image backend did not stop; started again, nothing moved"}
    aside = root / KEPT / f"{IMAGE.lstrip('.')}-{version or 'unknown'}-{_stamp()}"
    aside.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(str(venv), str(aside))
    except OSError as exc:
        if busy:
            task("run", run, windows)
        return {"state": "waiting", "why": f"could not move it aside ({type(exc).__name__}); nothing moved"}
    try:
        os.replace(str(new), str(venv))
    except OSError as exc:
        os.replace(str(aside), str(venv))
        if busy:
            task("run", run, windows)
        return {"state": "failed", "why": f"could not move the new one into place ({type(exc).__name__}); the old one is back"}
    if not busy:
        return {"state": "moved", "kept": aside.name, "restarted": False}
    task("run", run, windows)
    if _wait(lambda: running(venv, run, windows) is True and bool(http(url, timeout=4)), HEALTH_WAIT_S, sleep):
        return {"state": "moved", "kept": aside.name, "restarted": True}
    task("end", run, windows)
    _wait(stopped, STOP_WAIT_S, sleep)
    back = False
    try:
        os.replace(str(venv), str(new))
        os.replace(str(aside), str(venv))
        back = True
    except OSError:
        pass
    task("run", run, windows)
    _discard(new, root)
    return {"state": "failed", "why": "the image backend did not answer /health from the new venv; "
                                      + ("the old one is back and started again" if back else f"the old one is in {aside.name}"),
            "put_back": back}


def move_image(repo: Path = REPO, root: Path = ROOT, run: Run = pr.quiet_run, popen: Run = pr.quiet_popen,
               windows: bool = os.name == "nt", dry_run: bool = False, game: Optional[Callable[[], str]] = None,
               http: Http = http_json, sleep: Callable[[float], None] = time.sleep,
               smoke_port: Optional[int] = None) -> Dict[str, Any]:
    """PU5 part 3b: .venv-image onto OpenFist's own Python, made beside the running one, smoked, then switched."""
    game = game or (lambda: game_check(run))
    venv, new = repo / IMAGE, repo / IMAGE_NEW
    minor = _install().IMAGE_MINOR
    out: Dict[str, Any] = {"command": "image", "venv": IMAGE, "minor": minor}
    if not (root / pr.RECORD).is_file():
        return {**out, "state": "skipped", "why": "OpenFist's own Python was never installed here (scripts/install.py makes it)"}
    if not venv_python(venv, windows).is_file():
        return {**out, "state": "absent", "why": "not there (the installer makes it, on OpenFist's Python, where there is a GPU)"}
    version = version_of(venv)
    why = behind(venv, {"minor": minor}, root)
    if not why:
        return {**out, "state": "current", "version": version}
    out.update({"from": version, "behind": why})
    if dry_run:
        return {**out, "state": "dry_run", "summary": f"would make {IMAGE_NEW} on OpenFist's Python {minor} with the running "
                "one's versions, smoke it on a spare port (one small picture) and switch only on green"}
    busy = game()
    if busy:
        return {**out, "state": "waiting", "why": f"the game check: {busy}"}
    writable(repo)
    pr.writable(root)
    mark = pr.egress_mark(root)
    got = pr.interpreter(root, run, minor=minor)
    if got.get("state") != "ready":
        return {**out, "state": "failed", "why": f"no Python {minor} of OpenFist's own: {got.get('why')}"}
    tgt = {"minor": minor, "interpreter": got["interpreter"], "version": got["version"]}
    out["to"] = got["version"]

    def done(state: str, **kw: Any) -> Dict[str, Any]:
        entry = {"failed": {"at": _now(), "why": str(kw.get("why"))[:300], "to": out["to"]}} if state == "failed" else {}
        if state == "moved":
            entry = {"moved": _now(), "from": version, "to": out["to"], "kept": kw.get("kept"), "failed": None,
                     "smoke": kw.get("smoke")}
        if entry:
            _record(root, IMAGE, entry)
        return {**out, "state": state, **kw, "egress": pr.egress_since(root, mark)}

    failed, built = _beside(venv, new, tgt, root, run, windows)
    if failed:
        _discard(new, root)
        return done("failed", why=failed[:400])
    out["built"] = built
    busy = game()
    if busy:
        return done("waiting", why=f"the game check: {busy} ({IMAGE_NEW} kept for the next try)")
    http(f"http://127.0.0.1:{image_port()}/unload", {}, timeout=60)   # the card's room for the smoke; it loads again when asked
    tried = smoke(repo, new, popen, windows, http, sleep, smoke_port)
    if not tried.get("ok"):
        _discard(new, root)
        return done("failed", why=str(tried.get("why"))[:400])
    busy = game()
    if busy:
        return done("waiting", why=f"the game check: {busy} ({IMAGE_NEW} kept for the next try)", smoke=tried)
    sw = _switch(venv, new, version, root, run, windows, http, sleep)
    state = sw.pop("state")
    return done(state, smoke=tried, **sw)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="the launcher's native venvs on OpenFist's own Python (PLAN 10bc PU5 part 3)")
    ap.add_argument("command", choices=["status", "move", "prune", "image"])
    ap.add_argument("--venv", default=None, help="move: only this one (.venv-service or .venv-runner)")
    ap.add_argument("--dry-run", action="store_true", help="say what it would do; move or remove nothing")
    a = ap.parse_args(argv)
    if a.command == "move":
        out = move(a.venv, dry_run=a.dry_run)
    elif a.command == "image":
        out = move_image(dry_run=a.dry_run)
    elif a.command == "prune":
        out = {"command": "prune", "state": "dry_run" if a.dry_run else "pruned", **prune(dry_run=a.dry_run)}
    else:
        out = status()
    print(RESULT_MARK + json.dumps(out), flush=True)
    return 0 if out.get("state") in ("status", "moved", "current", "dry_run", "pruned", "skipped", "absent") else 1


if __name__ == "__main__":
    sys.exit(main())
