r"""Package locks (REQUIREMENTS 11ga, PLAN 10bc PU3).

Every environment OpenFist builds installs exact versions from a lock, never "whatever is newest today": before PU3 the
service image, the runner image and OpenFist's own host environment had drifted apart (read on the PC 2026-12-11: pypdf
7.2.0 in the image, 7.3.1 on the host; pydantic 2.14.4 in the runner, 2.11.7 in the service), and a new Python patch
would have brought new packages with it, two changes judged as one. One table, `LOCKS`:

    host            the agent's, the service's, the runner's and the tests' requirements, for OpenFist's own Python
                    (pyruntime.MINOR): locks/host-py<minor>.txt, what `pyruntime build` installs
    service-image   openfist-service/requirements.txt for its Dockerfile's Python: openfist-service/requirements.lock.txt
    runner-image    the same for the runner: openfist-runner/requirements.lock.txt

Each lock is uv's universal resolution (one file for Windows, the Mac and Linux; markers say which line is whose), with
no hashes (the release gate reads long hex as secret-shaped). Its first line says which lock it is and for which Python.

    python scripts/pylocks.py check            # offline: what does not hold (a requirement no pin satisfies, a line that
                                               # is not ==, an index or URL line, a lock made for another Python)
    python scripts/pylocks.py compile <name> [--prefer FREEZE] [--upgrade]
                                               # OpenFist's own uv; the lock's pins are kept as preferences (a pin moves
                                               # only when a requirement demands it, or with --upgrade); --prefer seeds a
                                               # lock that does not exist yet from a `pip freeze` (what runs today)

`compile` talks to the Python package index (pypi.org, files.pythonhosted.org): the egress lines go to
.openfist-python/egress.jsonl first (opt-in python:runtime, the owner's words of 2026-12-09; no credentials). One result
line, RESULT_MARK + JSON. tests/test_pu3_locks.py runs `check` on every lock, so a requirement added without a recompile
fails the suite and names the command, and fails on a Dockerfile or a host build that installs a requirements file
where a lock exists.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import pyruntime  # noqa: E402  -- OpenFist's own Python and uv, the host lock's path, the egress log

REPO = pyruntime.REPO
RESULT_MARK = "=== openfist locks: "
MARK = "# openfist lock: "
REASON = pyruntime.REASON + ": the package locks (PU3)"
Run = Callable[..., Any]

LOCKS: Tuple[Dict[str, Any], ...] = (
    {"name": "host", "python": "host", "inputs": tuple(p.relative_to(REPO).as_posix() for p in
                                                     (pyruntime.AGENT_DIR / "requirements.txt",) + tuple(pyruntime.SUITE))},
    {"name": "service-image", "python": "openfist-service/Dockerfile", "inputs": ("openfist-service/requirements.txt",),
     "lock": "openfist-service/requirements.lock.txt"},
    {"name": "runner-image", "python": "openfist-runner/Dockerfile", "inputs": ("openfist-runner/requirements.txt",),
     "lock": "openfist-runner/requirements.lock.txt"},
)
# Images that install a requirements file with no lock yet, and why (tests/test_pu3_locks.py fails on any other).
UNLOCKED_IMAGES = {
    "openfist-voice": "torch and torchaudio come from torch's own CUDA index and the image's own base; locked in a later part",
}

PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?==([^\s;]+)\s*(;.*)?$")
FROM_PYTHON = re.compile(r"^\s*FROM\s+python:(\d+\.\d+)", re.I | re.M)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def entry(name: str) -> Dict[str, Any]:
    for e in LOCKS:
        if e["name"] == name:
            return e
    raise KeyError(name)


def minor_of(e: Dict[str, Any], repo: Path = REPO) -> str:
    """The Python the lock is for: OpenFist's own minor, or the one its image's Dockerfile starts FROM."""
    if e["python"] == "host":
        return pyruntime.MINOR
    m = FROM_PYTHON.search((repo / e["python"]).read_text(encoding="utf-8"))
    return m.group(1) if m else ""


def lock_path(e: Dict[str, Any], repo: Path = REPO) -> Path:
    if e["python"] == "host":
        return repo / pyruntime.lock_file(pyruntime.MINOR).relative_to(pyruntime.REPO)
    return repo / e["lock"]


def pins(text: str) -> Tuple[Dict[str, List[Tuple[str, str]]], List[str]]:
    """{canonical name: [(version, marker)]} and the lines that are not pins."""
    out: Dict[str, List[Tuple[str, str]]] = {}
    bad: List[str] = []
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].strip() if not raw.lstrip().startswith("#") else ""
        if not line:
            continue
        m = PIN.match(line)
        if not m or "@" in line.split(";", 1)[0]:
            bad.append(line[:120])
            continue
        out.setdefault(canonical(m.group(1)), []).append((m.group(3), (m.group(4) or "").lstrip(";").strip()))
    return out, bad


def requirements(text: str) -> List[Tuple[str, str, str]]:
    """(canonical name, specifier, marker) of each requirement line as written."""
    out = []
    for line in text.splitlines():
        body = line.split("#", 1)[0].strip()
        if not body or body.startswith("-"):
            continue
        req, _, marker = body.partition(";")
        name = re.split(r"[\s<>=!~\[]", req.strip(), maxsplit=1)[0]
        spec = re.sub(r"\s+", "", req.strip()[len(name):])
        spec = re.sub(r"^\[[^\]]*\]", "", spec)
        out.append((canonical(name), spec, marker.strip()))
    return out


def _specifier(spec: str) -> Optional[Any]:
    try:
        from packaging.specifiers import SpecifierSet   # tests/requirements.txt (it comes with pytest as well)
    except ImportError:  # pragma: no cover -- then only the names are checked
        return None
    try:
        return SpecifierSet(spec)
    except Exception:  # noqa: BLE001 -- an unreadable specifier is reported by name, not crashed on
        return None


def header(e: Dict[str, Any], minor: str) -> str:
    return f"{MARK}{e['name']}; python {minor}; from {', '.join(e['inputs'])}; made by python scripts/pylocks.py compile {e['name']}"


def check_one(e: Dict[str, Any], repo: Path = REPO) -> List[str]:
    """What does not hold for one lock, in words that name the fix (empty: it holds)."""
    fix = f"run `python scripts/pylocks.py compile {e['name']}`"
    lp = lock_path(e, repo)
    rel = lp.relative_to(repo).as_posix()
    if not lp.is_file():
        return [f"{rel} is missing: {fix}"]
    text = lp.read_text(encoding="utf-8")
    problems: List[str] = []
    minor = minor_of(e, repo)
    first = text.splitlines()[0] if text.strip() else ""
    m = re.match(re.escape(MARK) + r"([\w-]+); python (\d+\.\d+);", first)
    if not m or m.group(1) != e["name"]:
        problems.append(f"{rel} does not start with its `{MARK.strip()} {e['name']}; python {minor}; ...` line: {fix}")
    elif m.group(2) != minor:
        problems.append(f"{rel} was made for Python {m.group(2)}, its environment runs {minor}: {fix}")
    got, bad = pins(text)
    problems += [f"{rel}: not an exact pin (only name==version lines): {line}" for line in bad]
    for inp in e["inputs"]:
        path = repo / inp
        if not path.is_file():
            continue
        for name, spec, _marker in requirements(path.read_text(encoding="utf-8")):
            have = got.get(name)
            if not have:
                problems.append(f"{inp} asks for {name}{spec} and {rel} has no pin for it: {fix}")
                continue
            ss = _specifier(spec) if spec else None
            if ss is None:
                continue
            wrong = [v for v, _mk in have if v not in ss]
            if wrong:
                problems.append(f"{inp} asks for {name}{spec} and {rel} pins {', '.join(wrong)}: {fix}")
    return problems


def check(repo: Path = REPO) -> Dict[str, List[str]]:
    return {e["name"]: check_one(e, repo) for e in LOCKS}


def _changes(before: str, after: str) -> List[str]:
    a, _ = pins(before)
    b, _ = pins(after)
    out = []
    for name in sorted(set(a) | set(b)):
        va = sorted({v for v, _ in a.get(name, [])})
        vb = sorted({v for v, _ in b.get(name, [])})
        if va != vb:
            out.append(f"{name} {'/'.join(va) or '-'} -> {'/'.join(vb) or '-'}")
    return out


def _seed(prefer: Path) -> str:
    """A `pip freeze` (PowerShell writes UTF-16) as name==version lines, for uv's preferences."""
    raw = prefer.read_bytes()
    text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig")
    keep = [ln.strip().lstrip("\ufeff") for ln in text.splitlines() if PIN.match(ln.strip().lstrip("\ufeff"))]
    return "\n".join(keep) + "\n"


def compile_lock(name: str, prefer: Optional[Path] = None, upgrade: bool = False, run: Run = pyruntime.quiet_run,
                 root: Path = pyruntime.ROOT, repo: Path = REPO) -> Dict[str, Any]:
    """uv's universal resolution of the lock's inputs for its Python, the lock's own pins (or `prefer`, for a lock that
    does not exist yet) as preferences. Writes the egress lines first; the lock is replaced only when uv succeeded."""
    e = entry(name)
    minor = minor_of(e, repo)
    lp = lock_path(e, repo)
    rel = lp.relative_to(repo).as_posix()
    base: Dict[str, Any] = {"command": "compile", "lock": name, "file": rel, "python": minor, "upgrade": bool(upgrade)}
    if not minor:
        return {**base, "state": "failed", "why": f"no `FROM python:X.Y` in {e['python']}"}
    uv, why = pyruntime.get_uv(root, run)
    if not uv:
        return {**base, "state": "failed", "why": why}
    for host in pyruntime.PACKAGE_HOSTS:   # before anything is asked of the index: where, and on whose word
        pyruntime.egress(root, host, REASON)
    before = lp.read_text(encoding="utf-8") if lp.is_file() else ""
    work = root / "locks-work"
    work.mkdir(parents=True, exist_ok=True)
    out_file = work / (name + ".txt")
    out_file.write_text(before or (_seed(prefer) if prefer else ""), encoding="utf-8")
    env = pyruntime.uv_env(root)
    env["UV_PYTHON_DOWNLOADS"] = "never"   # resolving for 3.11 needs no 3.11: uv builds metadata on the Python it has
    cmd = [uv, "pip", "compile", "--universal", "--python-version", minor, "--python", sys.executable,
           *e["inputs"], "-o", str(out_file), "--custom-compile-command", f"python scripts/pylocks.py compile {name}"]
    if upgrade:
        cmd.append("--upgrade")
    res = run(cmd, capture_output=True, text=True, timeout=1800, env=env, cwd=str(repo))
    made = out_file.read_text(encoding="utf-8") if out_file.is_file() else ""
    if getattr(res, "returncode", 1) != 0 or not pins(made)[0]:
        return {**base, "state": "failed", "why": "uv pip compile: " + pyruntime._tail(res)}
    body = "\n".join(ln for ln in made.splitlines() if not ln.startswith(MARK))
    text = header(e, minor) + "\n" + body.strip("\n") + "\n"
    changed = _changes(before, text)
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text(text, encoding="utf-8")
    shutil.rmtree(str(work), ignore_errors=True)
    problems = check_one(e, repo)
    return {**base, "state": "failed" if problems else ("compiled" if changed or not before else "current"),
            "changed": changed if before else [], "pins": len(pins(text)[0]), "problems": problems, "at": _now()}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="OpenFist's package locks (PU3)")
    ap.add_argument("command", choices=["check", "compile"])
    ap.add_argument("name", nargs="?", default=None, help="compile: " + ", ".join(e["name"] for e in LOCKS) + " (default: all)")
    ap.add_argument("--prefer", default=None, help="compile: a `pip freeze` to seed a lock that does not exist yet")
    ap.add_argument("--upgrade", action="store_true", help="compile: let every pin move to the newest the requirements allow")
    a = ap.parse_args(list(sys.argv[1:] if argv is None else argv))
    if a.command == "check":
        problems = check()
        out: Dict[str, Any] = {"command": "check", "state": "ok" if not any(problems.values()) else "stale", "problems": problems}
    elif a.prefer and not a.name:
        print("--prefer seeds one lock: name it", file=sys.stderr)
        return 2
    else:
        names = [a.name] if a.name else [e["name"] for e in LOCKS]
        results = [compile_lock(n, Path(a.prefer) if a.prefer else None, a.upgrade) for n in names]
        bad = [r for r in results if r.get("state") == "failed"]
        out = {"command": "compile", "state": "failed" if bad else "compiled", "results": results}
    print(RESULT_MARK + json.dumps(out), flush=True)
    return 0 if out["state"] in ("ok", "compiled") else 1


if __name__ == "__main__":
    sys.exit(main())
