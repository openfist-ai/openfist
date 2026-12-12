r"""Package locks (REQUIREMENTS 11ga, PLAN 10bc PU3).

Every environment OpenFist builds installs exact versions from a lock, never "whatever is newest today": before PU3 the
service image, the runner image and OpenFist's own host environment had drifted apart (read on the PC 2026-12-11: pypdf
7.2.0 in the image, 7.3.1 on the host; pydantic 2.14.4 in the runner, 2.11.7 in the service), and a new Python patch
would have brought new packages with it, two changes judged as one. One table, `LOCKS`:

    host            the agent's, the service's, the runner's and the tests' requirements, for OpenFist's own Python
                    (pyruntime.MINOR): locks/host-py<minor>.txt, what `pyruntime build` installs
    service-image   openfist-service/requirements.txt for its Dockerfile's Python: openfist-service/requirements.lock.txt
    runner-image    the same for the runner: openfist-runner/requirements.lock.txt

The image locks FOLLOW the host lock (PU3 part 2c): a package both pin is pinned at the host's version, because the suite
loads the service and the runner on the host lock, so the host's pins are the ones the suite proves. `compile` of an
image passes the host lock to uv as constraints (`-c`), and `check` names any shared pin that differs (before
2026-12-11 the service image ran websockets 17.4 and the runner pydantic 2.14.4 while the suite tested 13.1 and 2.11.7).
Image-only pins (a backport its older Python needs) move on their own.

Each lock is uv's universal resolution (one file for Windows, the Mac and Linux; markers say which line is whose), with
no hashes (the release gate reads long hex as secret-shaped). Its first line says which lock it is and for which Python.

    python scripts/pylocks.py check            # offline: what does not hold (a requirement no pin satisfies, a line that
                                               # is not ==, an index or URL line, a lock made for another Python)
    python scripts/pylocks.py compile <name> [--prefer FREEZE] [--upgrade]
                                               # OpenFist's own uv; the lock's pins are kept as preferences (a pin moves
                                               # only when a requirement demands it, or with --upgrade); --prefer seeds a
                                               # lock that does not exist yet from a `pip freeze` (what runs today)

PU3 part 2, the night's package step (scripts/selfimprove/loop.py python runs it on a night the interpreter did not move):
`night_step` compiles the host lock with --upgrade into .openfist-python/locks-candidate/ (never the lock itself), builds a
candidate environment from it on the interpreter the active environment runs (host-<version>-<digest>), proves it with
pyruntime.prove, and hands a green one to loop.py, which commits the lock (with the image locks, recompiled against the
candidate by `follow` where they share a package), pushes it through the pre-push suite and activates the environment;
`env_back` is the environment half of "undo the last self change" on such an update. On a night the host lock is
`current`, `images_candidate` lets the pins only an image has move (`--upgrade` against the committed host lock as
constraints, so a shared pin stays the host's): state `images`, no environment, and loop.py proves them in the images
(rebuilt and benched) before the push; its own red and held HEAD, by `images-<digest>` (PU3 part 2c third step). When
those are current too, scripts/pybase.py may move the images' base Python (state `base`, PU4): the Dockerfiles and, for
a new minor, the image locks compiled for it (`compile_lock(..., minor=)`), proven by loop.py the same way.

`compile` talks to the Python package index (pypi.org, files.pythonhosted.org): the egress lines go to
.openfist-python/egress.jsonl first (opt-in python:runtime, the owner's words of 2026-12-09; no credentials). One result
line, RESULT_MARK + JSON. tests/test_pu3_locks.py runs `check` on every lock, so a requirement added without a recompile
fails the suite and names the command, and fails on a Dockerfile or a host build that installs a requirements file
where a lock exists.
"""
from __future__ import annotations

import argparse
import hashlib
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
     "lock": "openfist-service/requirements.lock.txt", "follows": "host", "compose": "openfist"},
    {"name": "runner-image", "python": "openfist-runner/Dockerfile", "inputs": ("openfist-runner/requirements.txt",),
     "lock": "openfist-runner/requirements.lock.txt", "follows": "host", "compose": "openfist-runner"},
)
# An image lock's `compose` is the docker-compose.yml service built from its Dockerfile's folder: the night rebuilds and
# benches that service before a moved image lock is kept (PU3 part 2c; tests/test_pu3_locks.py holds the pairing).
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


_PLATFORMS = (("win32", "Windows", "nt"), ("linux", "Linux", "posix"), ("darwin", "Darwin", "posix"))


def never_applies(marker: str, minor: str) -> bool:
    """PU4: a requirement whose marker holds on no platform of this Python (a backport an older one needs) needs no pin
    in its lock: uv's universal resolution for this minor leaves it out. Anything it cannot read applies."""
    if not marker:
        return False
    try:
        from packaging.markers import Marker   # tests/requirements.txt (it comes with pytest as well)
        m = Marker(marker)
        return not any(m.evaluate({"python_version": minor, "python_full_version": minor + ".0", "sys_platform": sp,
                                   "platform_system": ps, "os_name": on}) for sp, ps, on in _PLATFORMS)
    except Exception:  # noqa: BLE001 -- an unreadable marker is checked like any requirement
        return False


def header(e: Dict[str, Any], minor: str) -> str:
    return f"{MARK}{e['name']}; python {minor}; from {', '.join(e['inputs'])}; made by python scripts/pylocks.py compile {e['name']}"


def check_one(e: Dict[str, Any], repo: Path = REPO) -> List[str]:
    """What does not hold for one lock, in words that name the fix (empty: it holds)."""
    lp = lock_path(e, repo)
    rel = lp.relative_to(repo).as_posix()
    if not lp.is_file():
        return [f"{rel} is missing: run `python scripts/pylocks.py compile {e['name']}`"]
    return check_text(e, lp.read_text(encoding="utf-8"), rel, repo)


def lead_text(e: Dict[str, Any], repo: Path = REPO) -> Tuple[str, str]:
    """The committed lock an image lock follows, and its path in the repo ("" when it follows none, or it is missing:
    then the lead's own check names it)."""
    if not e.get("follows"):
        return "", ""
    lp = lock_path(entry(e["follows"]), repo)
    return (lp.read_text(encoding="utf-8") if lp.is_file() else ""), lp.relative_to(repo).as_posix()


def drift(e: Dict[str, Any], text: str, lead: str, rel: str, lead_rel: str) -> List[str]:
    """PU3 part 2c: a package the image lock and the lock it follows both pin, at another version than the lead's (the
    version the suite proves). Image-only packages are the image's own."""
    mine, _ = pins(text)
    theirs, _ = pins(lead)
    out = []
    for name in sorted(set(mine) & set(theirs)):
        want = sorted({v for v, _ in theirs[name]})
        off = sorted({v for v, _ in mine[name]} - set(want))
        if off:
            out.append(f"{rel} pins {name} {'/'.join(off)} where {lead_rel} (what the suite proves) pins {'/'.join(want)}: "
                       f"run `python scripts/pylocks.py compile {e['name']}`")
    return out


def check_text(e: Dict[str, Any], text: str, rel: str, repo: Path = REPO, lead: Optional[Tuple[str, str]] = None,
               minor: Optional[str] = None) -> List[str]:
    """What does not hold for a lock's text (the committed lock, or the night's candidate before it is used). `lead`:
    the text and path of the lock it follows (the night's candidate host lock); default the committed one. `minor`: the
    Python it is for (PU4: an image lock made for the base the night proposes); default its Dockerfile's."""
    fix = f"run `python scripts/pylocks.py compile {e['name']}`"
    problems: List[str] = []
    minor = minor or minor_of(e, repo)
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
        for name, spec, marker in requirements(path.read_text(encoding="utf-8")):
            if never_applies(marker, minor):
                continue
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
    ltext, lrel = lead if lead is not None else lead_text(e, repo)
    if ltext:
        problems += drift(e, text, ltext, rel, lrel)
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
                 root: Path = pyruntime.ROOT, repo: Path = REPO, out: Optional[Path] = None,
                 lead: Optional[Path] = None, minor: Optional[str] = None) -> Dict[str, Any]:
    """uv's universal resolution of the lock's inputs for its Python, the lock's own pins (or `prefer`, for a lock that
    does not exist yet) as preferences. Writes the egress lines first; the lock is replaced only when uv succeeded.
    `out` (PU3 part 2, the night's candidate): the result goes there and the lock is never touched; `changed` is still
    against the lock. An image lock is resolved with the lock it follows as uv's constraints (`lead`, the night's
    candidate host lock; default the committed one), so a package both pin lands on the lead's version. `minor` (PU4):
    resolve for that Python instead of the Dockerfile's (the base the night proposes; with `out` only)."""
    e = entry(name)
    minor = (minor if out else None) or minor_of(e, repo)
    lp = lock_path(e, repo)
    rel = lp.relative_to(repo).as_posix()
    target = out or lp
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
    lead_pair: Optional[Tuple[str, str]] = None
    if e.get("follows"):
        lead_file = lead or lock_path(entry(e["follows"]), repo)
        if not lead_file.is_file():
            return {**base, "state": "failed", "why": f"{lead_file.name} (the lock {name} follows) is missing: compile "
                                                      f"{e['follows']} first"}
        cmd += ["-c", str(lead_file)]
        lead_pair = (lead_file.read_text(encoding="utf-8"), lock_path(entry(e["follows"]), repo).relative_to(repo).as_posix())
    res = run(cmd, capture_output=True, text=True, timeout=1800, env=env, cwd=str(repo))
    made = out_file.read_text(encoding="utf-8") if out_file.is_file() else ""
    if getattr(res, "returncode", 1) != 0 or not pins(made)[0]:
        return {**base, "state": "failed", "why": "uv pip compile: " + pyruntime._tail(res)}
    body = "\n".join(ln for ln in made.splitlines() if not ln.startswith(MARK))
    if lead_pair:   # uv names the constraints file it was given; the lock names the lock it follows (never the night's scratch)
        body = "\n".join(re.sub(r"^(\s*#.*-c )\S+", lambda m: m.group(1) + lead_pair[1], ln) for ln in body.splitlines())
    text = header(e, minor) + "\n" + body.strip("\n") + "\n"
    changed = _changes(before, text)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    shutil.rmtree(str(work), ignore_errors=True)
    problems = check_text(e, text, rel, repo, lead_pair, minor)
    return {**base, "state": "failed" if problems else ("compiled" if changed or not before else "current"),
            "changed": changed if before else [], "pins": len(pins(text)[0]), "problems": problems, "at": _now(),
            **({"candidate": str(target), "digest": digest(text)} if out else {})}


# --------------------------------------------------------------------------- PU3 part 2: the night's package step
CANDIDATE_DIR = "locks-candidate"   # in .openfist-python: the night's upgraded host lock before it is proven
RED_WAIT_DAYS = pyruntime.RED_WAIT_DAYS


def digest(text: str) -> str:
    """Eight hex characters for a lock's pins (comments and order aside): the name of a candidate and of its environment."""
    got, _ = pins(text)
    body = "\n".join(f"{n}=={v};{m}" for n in sorted(got) for v, m in sorted(got[n]))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:8]


def candidate(name: str = "host", run: Run = pyruntime.quiet_run, root: Path = pyruntime.ROOT, repo: Path = REPO) -> Dict[str, Any]:
    """The night's proposal: `compile --upgrade` into root/locks-candidate/, never the lock itself. `current` = no pin can
    move (nothing is left behind); `moved` = the candidate's file, its digest and what moved."""
    pyruntime.writable(root)
    e = entry(name)
    target = root / CANDIDATE_DIR / lock_path(e, repo).name
    got = compile_lock(name, upgrade=True, run=run, root=root, repo=repo, out=target)
    if got.get("state") == "failed" or not got.get("changed"):
        shutil.rmtree(str(root / CANDIDATE_DIR), ignore_errors=True)
        if got.get("state") == "failed":
            return {**got, "command": "candidate"}
        return {**got, "command": "candidate", "state": "current"}
    return {**got, "command": "candidate", "state": "moved"}


def follow(lead: Path, run: Run = pyruntime.quiet_run, root: Path = pyruntime.ROOT, repo: Path = REPO,
           upgrade: bool = False) -> Dict[str, Any]:
    """PU3 part 2c: the image locks that follow the host lock, compiled against a candidate host lock (`lead`) into
    root/locks-candidate/<name>.txt, never the locks themselves, so the night commits them with the host lock and the
    suite's check of the shared pins holds after the commit. `moved` lists each lock that changed (its repo path, its
    candidate, what moved); `failed` = one could not be compiled (the night tries again the next night)."""
    pyruntime.writable(root)
    moved: List[Dict[str, Any]] = []
    for e in LOCKS:
        if e.get("follows") != "host":
            continue
        target = root / CANDIDATE_DIR / (e["name"] + ".txt")
        got = compile_lock(e["name"], upgrade=upgrade, run=run, root=root, repo=repo, out=target, lead=lead)
        if got.get("state") == "failed":
            return {"command": "follow", "state": "failed", "lock": e["name"],
                    "why": (e["name"] + ": " + str(got.get("why") or "; ".join(got.get("problems") or [])))[:300]}
        if got.get("changed"):
            moved.append({"name": e["name"], "file": got["file"], "candidate": str(target), "changed": got["changed"][:40]})
        elif target.is_file():
            target.unlink()
    return {"command": "follow", "state": "moved" if moved else "current", "locks": moved}


def _record(root: Path) -> Dict[str, Any]:
    rec = pyruntime.load(root)
    rec.setdefault("packages", {}).setdefault("red", {})
    return rec


def _waits(root: Path, d: str, run: Run, moved: str) -> Optional[str]:
    """Why a candidate waits (None: it may be tried): OpenFist's own tests were red at this very HEAD (a refused push, or
    red on the active environment too), or this very candidate lost within RED_WAIT_DAYS."""
    rec = _record(root)
    held = rec["packages"].get("head_red") or {}
    if held.get("digest") == d and held.get("head") and held.get("head") == pyruntime.head(run):
        return (f"{moved}: waits, OpenFist's own tests were red at {str(held['head'])[:7]}; tried again when the code "
                f"changes")[:400]
    red = rec["packages"]["red"].get(d) or {}
    if red and pyruntime._age_days(red.get("at")) < RED_WAIT_DAYS:
        return (f"{moved}: these failed on {str(red.get('at'))[:10]} ({red.get('why')}); tried again {RED_WAIT_DAYS} days "
                f"after")[:400]
    return None


IMAGES_PREFIX = "images-"   # PU3 part 2c third step: an image-only candidate's name, never a host candidate's


def images_digest(moved: List[Dict[str, Any]]) -> str:
    """The name of an image-only candidate: each moved image lock's digest, by its name."""
    body = "\n".join(f"{i['name']}:{digest(Path(str(i['candidate'])).read_text(encoding='utf-8'))}"
                     for i in sorted(moved, key=lambda i: str(i["name"])))
    return IMAGES_PREFIX + hashlib.sha256(body.encode("utf-8")).hexdigest()[:8]


def images_candidate(run: Run = pyruntime.quiet_run, root: Path = pyruntime.ROOT, repo: Path = REPO) -> Dict[str, Any]:
    """PU3 part 2c third step: the pins only an image has (a backport its older Python needs), moved with `--upgrade`
    against the COMMITTED host lock as uv's constraints, so every pin it shares with the host stays the host's (the
    suite's) and only the image's own can move. Candidates in root/locks-candidate/, never the locks; `follow`'s result."""
    lead = lock_path(entry("host"), repo)
    if not lead.is_file():
        return {"command": "follow", "state": "failed", "why": f"{lead.name} (the host lock) is missing"}
    return follow(lead, run=run, root=root, repo=repo, upgrade=True)


def _images_only(root: Path, run: Run, dry_run: bool, repo: Path, out: Dict[str, Any]) -> Dict[str, Any]:
    """The host lock is `current`: the image-only pins may move tonight (one change a night: a host move takes the night,
    and its images follow it without --upgrade, so a host candidate is never blamed for an image's own pin). `images` =
    moved, for loop.py to prove in the images (rebuilt and benched before the push); no environment is built."""
    host = "every pin in the host lock is the newest its requirements allow"
    imgs = images_candidate(run, root, repo)
    if imgs.get("state") == "failed":
        shutil.rmtree(str(root / CANDIDATE_DIR), ignore_errors=True)
        return {**out, "state": "failed", "summary": (f"{host}; the image locks' own pins could not be compiled "
                                                      f"({imgs.get('why')}); tried again the next night")[:400]}
    moved = [i for i in imgs.get("locks") or [] if i.get("changed")]
    if not moved:   # PU4: then the images' base Python may move (scripts/pybase.py; the last of the night's four)
        shutil.rmtree(str(root / CANDIDATE_DIR), ignore_errors=True)
        import pybase  # noqa: E402,WPS433 -- imports this module: asked here, never at load
        return pybase.night_base(root, run, dry_run, repo, out, host + "; so is every pin only an image has")
    d = images_digest(moved)
    changed = [f"{i['name']}: {c}" for i in moved for c in i["changed"]]
    what = (f"{len(changed)} image-only package(s) would move ({', '.join(changed[:6])}"
            f"{', ...' if len(changed) > 6 else ''})")
    out = {**out, "kind": "images", "digest": d, "changed": changed[:60], "images": moved}
    why = _waits(root, d, run, what)
    if why:
        shutil.rmtree(str(root / CANDIDATE_DIR), ignore_errors=True)
        return {**out, "state": "waiting", "summary": why}
    if dry_run:
        shutil.rmtree(str(root / CANDIDATE_DIR), ignore_errors=True)
        return {**out, "state": "dry_run", "summary": (f"{host}; {what}: would rebuild the image(s) from them, bench them "
                                                       f"and keep them only when nothing that passed fails")[:400]}
    return {**out, "state": "images", "summary": (f"{what}: proven in the images (rebuilt and benched) before the "
                                                  f"push")[:400]}


def night_step(root: Path = pyruntime.ROOT, run: Run = pyruntime.quiet_run, dry_run: bool = False,
               repo: Path = REPO) -> Dict[str, Any]:
    """The candidate side of the night's package step (scripts/selfimprove/loop.py commits, pushes and activates a
    `proven` one). Its result carries every egress line the run wrote, on every path, like the Python step's."""
    mark = pyruntime.egress_mark(root)
    try:
        out = _night_step(root, run, dry_run, repo)
    except Exception as exc:  # noqa: BLE001 -- a step cut short still reports what it asked of the index
        out = {"command": "packages", "dry_run": bool(dry_run), "state": "failed", "summary": f"{type(exc).__name__}: {exc}"[:400]}
    out["egress"] = pyruntime.egress_since(root, mark)
    return out


def _night_step(root: Path, run: Run, dry_run: bool, repo: Path = REPO) -> Dict[str, Any]:
    """Newer packages for the host lock, proven before anything uses them: one change at a time, so on the interpreter
    the active environment already runs (no download, the Python unchanged). `current` = nothing can move; `waiting` =
    this very candidate was red within RED_WAIT_DAYS, or the code's own tests were red at this HEAD; `red` = removed;
    `proven` = a checked environment from the candidate lock, green on the pre-push suite (pyruntime.prove, with its
    re-check of a red), waiting for loop.py to commit the lock and activate it; `images` = the host lock is current and
    pins only an image has moved (PU3 part 2c third step: loop.py proves them in the images). A dry run asks the index
    what would move (metadata only, the egress lines first) and builds nothing."""
    t0 = time.time()
    base: Dict[str, Any] = {"command": "packages", "dry_run": bool(dry_run)}
    rec = _record(root)
    active = rec.get("active")
    act = rec["envs"].get(active or "") or {}
    interp, version = str(act.get("interpreter") or ""), str(act.get("version") or "")
    if not active or not interp or not Path(interp).is_file():
        return {**base, "state": "skipped", "summary": "no environment of OpenFist's own is active (the installer makes one)"}
    if not version.startswith(pyruntime.MINOR + "."):
        return {**base, "state": "skipped", "summary": f"{active} runs Python {version}; the host lock is for {pyruntime.MINOR}"}
    cand = candidate("host", run=run, root=root, repo=repo)
    if cand.get("state") == "failed":
        return {**base, "state": "failed", "summary": ("could not compile a candidate lock: " + str(cand.get("why") or
                                                       "; ".join(cand.get("problems") or [])))[:400]}
    if cand.get("state") == "current":   # PU3 part 2c third step: then the pins only an image has may move
        return _images_only(root, run, dry_run, repo, {**base, "active": active})
    d, changed = str(cand["digest"]), list(cand.get("changed") or [])
    moved = f"{len(changed)} package(s) would move ({', '.join(changed[:6])}{', ...' if len(changed) > 6 else ''})"
    out: Dict[str, Any] = {**base, "active": active, "digest": d, "changed": changed[:60]}
    why = _waits(root, d, run, moved)
    if why:
        shutil.rmtree(str(root / CANDIDATE_DIR), ignore_errors=True)
        return {**out, "state": "waiting", "summary": why}
    imgs = follow(Path(cand["candidate"]), run=run, root=root, repo=repo)   # PU3 part 2c: the images' shared pins follow
    if imgs.get("state") == "failed":
        shutil.rmtree(str(root / CANDIDATE_DIR), ignore_errors=True)
        return {**out, "state": "failed", "summary": (f"{moved}: not used: the image locks could not follow them "
                                                      f"({imgs.get('why')}); tried again the next night")[:400]}
    out["images"] = imgs.get("locks") or []
    also = (" (the image locks follow: " + "; ".join(f"{i['name']} {', '.join(i['changed'][:3])}" for i in out["images"])
            + ")") if out["images"] else ""
    if dry_run:
        shutil.rmtree(str(root / CANDIDATE_DIR), ignore_errors=True)
        return {**out, "state": "dry_run", "summary": (f"{moved}{also}: would build them beside {active} on its Python, run "
                                                       f"the suite and use them only on green" +
                                                       (", the images rebuilt and benched first" if out["images"] else
                                                        ""))[:400]}
    name = f"host-{version}-{d}"
    built = pyruntime.build(root, run, pyruntime.MINOR, lock=Path(cand["candidate"]), name=name, interpreter_path=interp)
    if built.get("state") != "built":
        why = str(built.get("why") or "the build failed")
        real = why.startswith("the check failed")   # the packages do not work together: the candidate's fault
        pyruntime.discard(root, name, why, red=False)
        if real:
            mark_red(root, d, why, [])
        shutil.rmtree(str(root / CANDIDATE_DIR), ignore_errors=True)
        return {**out, "state": "red" if real else "failed", "env": name, "seconds": round(time.time() - t0),
                "summary": f"{moved}: not used: {why}; removed"[:400]}
    proved = pyruntime.prove(root, run, name)
    evidence = {k: proved[k] for k in ("log", "tail", "flaky", "on_active") if proved.get(k)}
    if proved.get("state") == "red_head":
        pyruntime.discard(root, name, "the code's tests were red", red=False)
        rec = _record(root)
        rec["packages"]["head_red"] = {"digest": d, "head": pyruntime.head(run), "at": pyruntime._now(),
                                       "failed": list(proved.get("failed") or [])[:5]}
        pyruntime.save(root, rec)
        shutil.rmtree(str(root / CANDIDATE_DIR), ignore_errors=True)
        return {**out, "state": "red_head", "env": name, "failed": proved.get("failed") or [], **evidence,
                "seconds": round(time.time() - t0),
                "summary": (f"{moved}: not used: the same tests fail on {active} too, OpenFist's own tests are red "
                            f"({proved.get('summary')}); tried again when the code changes")[:400]}
    if proved.get("state") != "green":
        why = "the suite was red: " + str(proved.get("summary") or proved.get("why") or "")
        pyruntime.discard(root, name, why, red=False)
        mark_red(root, d, why, list(proved.get("failed") or []))
        shutil.rmtree(str(root / CANDIDATE_DIR), ignore_errors=True)
        return {**out, "state": "red", "env": name, "failed": proved.get("failed") or [], **evidence,
                "seconds": round(time.time() - t0),
                "summary": f"{moved}: not used: {why}; removed, tried again in {RED_WAIT_DAYS} days"[:400]}
    return {**out, "state": "proven", "env": name, "lock": cand["candidate"], "suite": proved.get("summary"), **evidence,
            "seconds": round(time.time() - t0),
            "summary": f"{len(changed)} package(s) proven on {name} ({proved.get('summary')})"[:400]}


def mark_red(root: Path, d: str, why: str, failed: List[str]) -> None:
    """A candidate that lost (its suite here; its images' bench in loop.py, PU3 part 2c): it waits RED_WAIT_DAYS."""
    rec = _record(root)
    rec["packages"]["red"][d] = {"at": pyruntime._now(), "why": str(why)[:300], "failed": failed[:5]}
    pyruntime.save(root, rec)


def held_head(root: Path, d: str, head: str, why: str) -> None:
    """A candidate whose push the pre-push suite refused: it waits until HEAD changes (the suite ran on the code, on the
    Python in use, so the red is the code's or a flaky test's, never the packages' alone)."""
    rec = _record(root)
    rec["packages"]["head_red"] = {"digest": d, "head": head, "at": pyruntime._now(), "why": str(why)[:300]}
    pyruntime.save(root, rec)


def env_back(previous: str, root: Path = pyruntime.ROOT, run: Run = pyruntime.quiet_run, repo: Path = REPO) -> Dict[str, Any]:
    """"undo the last self change" on a package update, after its commit is reverted: the environment from before it is
    active again; when it is gone (pruned), one is built from the lock as it now is, on the active environment's
    interpreter, and activated. The agent follows by itself (PU2b part 2)."""
    rec = pyruntime.load(root)
    e = rec["envs"].get(previous or "") or {}
    if previous and (e.get("check") or {}).get("ok") and Path(str(e.get("python") or "")).is_file():
        return pyruntime.activate(root, previous)
    act = rec["envs"].get(rec.get("active") or "") or {}
    interp, version = str(act.get("interpreter") or ""), str(act.get("version") or "")
    lp = lock_path(entry("host"), repo)
    if not interp or not lp.is_file():
        return {"command": "activate", "state": "refused", "why": "no active interpreter or no host lock to build from"}
    name = f"host-{version}-{digest(lp.read_text(encoding='utf-8'))}"
    built = pyruntime.build(root, run, pyruntime.MINOR, lock=lp, name=name, interpreter_path=interp)
    if built.get("state") != "built":
        return {"command": "activate", "state": "refused", "why": str(built.get("why") or "the build failed")[:300]}
    return pyruntime.activate(root, name)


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
