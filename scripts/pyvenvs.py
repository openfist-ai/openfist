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
OpenFist's own Python was never installed (no runtime.json) nothing is moved. .venv-image is reported, not moved here
(torch on the card, in use by the image backend: it is made beside the running one, with its own smoke, PU5 part 3's
own step); .venv-host is read by nothing since PU1 and is left alone.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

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
# reported by `status`, never moved here: why
REPORTED: Dict[str, str] = {
    ".venv-image": ("torch on the card, in use by the image backend: made beside the running one with its own smoke "
                    "(PU5 part 3)"),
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


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="the launcher's native venvs on OpenFist's own Python (PLAN 10bc PU5 part 3)")
    ap.add_argument("command", choices=["status", "move", "prune"])
    ap.add_argument("--venv", default=None, help="move: only this one (.venv-service or .venv-runner)")
    ap.add_argument("--dry-run", action="store_true", help="say what it would do; move or remove nothing")
    a = ap.parse_args(argv)
    if a.command == "move":
        out = move(a.venv, dry_run=a.dry_run)
    elif a.command == "prune":
        out = {"command": "prune", "state": "dry_run" if a.dry_run else "pruned", **prune(dry_run=a.dry_run)}
    else:
        out = status()
    print(RESULT_MARK + json.dumps(out), flush=True)
    return 0 if out.get("state") in ("status", "moved", "current", "dry_run", "pruned", "skipped") else 1


if __name__ == "__main__":
    sys.exit(main())
