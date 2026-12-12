r"""The images' base Python (REQUIREMENTS 11ga, PLAN 10bc PU4).

The service and runner images start FROM an exact Python patch (`FROM python:3.11.18-slim`), as a lock pins a package.
Before PU4 they said `python:3.11-slim`, a tag Docker Hub moves under the same name, so the Python an image ran was
whatever its build day pulled, never proven. The night moves the base the way it moves the packages (scripts/pylocks.py),
on a night nothing else moves (one change a night, in this order: the interpreter, the host lock, the images' own pins,
their base):

    night_base  the target minor is OpenFist's own (pyruntime.MINOR: what the suite proves the service and the runner
                on), never older than an image runs; its newest patch is asked of the registry through docker (`buildx
                imagetools inspect`, metadata only, no pull). When that candidate waits (its red within the week, a held
                HEAD) the images' own minor's newest patch is tried instead. The moved Dockerfiles and, for a new minor,
                the image locks recompiled for it (against the committed host lock: every shared pin stays the host's)
                go to .openfist-python/locks-candidate/, never into the repo; `base-<digest>` names the candidate.

scripts/selfimprove/loop.py commits the Dockerfiles and the locks together, rebuilds the images from them, benches them
and keeps them only when nothing that passed fails (si.gate_upkeep), then pushes through the pre-push suite; red puts the
recorded HEAD and its images back and the candidate waits a week; "undo the last self change" reverts the commit and
rebuilds the images.

The registry is asked through docker: the egress lines go to .openfist-python/egress.jsonl first (opt-in
python:runtime, the owner's words of 2026-12-09; no credentials: the official images are read anonymously).

    python scripts/pybase.py check       # offline: each image's base, and whether the night moves it
    python scripts/pybase.py dry-run     # asks the registry: what the night would move (builds nothing)

tests/test_pu4_base.py holds every tracked Dockerfile that starts FROM python to an exact patch, moved by the night or
named in PINNED_ONLY.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import pylocks  # noqa: E402  -- the locks, compiled for the new minor; the candidate folder; red and held HEAD

pyruntime = pylocks.pyruntime
REPO = pylocks.REPO
Run = pylocks.Run
RESULT_MARK = "=== openfist base: "
PREFIX = "base-"   # a base candidate's name, never a host or an image-only candidate's
REASON = pyruntime.REASON + ": the images' base Python (PU4)"
REGISTRY_HOSTS = ("registry-1.docker.io", "auth.docker.io", "production.cloudflare.docker.com")
PLATFORM = "linux/amd64"   # the platform whose config is read; every platform of an official tag has the same Python
FROM_LINE = re.compile(r"^(?P<lead>[ \t]*FROM[ \t]+python:)(?P<version>\d+\.\d+(?:\.\d+)?)(?P<variant>-[A-Za-z0-9._-]+)?"
                       r"(?=[ \t\r\n]|$)", re.M | re.I)
# Dockerfiles that start FROM python, pinned to an exact patch, that the night does not move, and why
# (tests/test_pu4_base.py fails on any other that it neither moves nor names).
PINNED_ONLY = {
    "openfist-voice/Dockerfile": "torch and torchaudio come from torch's own CUDA index, with no wheels past 3.12; its "
                                 "base moves with that lock, later",
}


def images() -> List[Dict[str, Any]]:
    """The image locks whose base the night moves: a Dockerfile's Python and a compose service to rebuild and bench it in
    (read from pylocks.LOCKS each time)."""
    return [e for e in pylocks.LOCKS if str(e.get("python") or "").endswith("Dockerfile") and e.get("compose")]


def read(text: str) -> Optional[Dict[str, Any]]:
    """The one `FROM python:` line: version, minor, variant, whether it is an exact patch (None: none, or more than one)."""
    found = list(FROM_LINE.finditer(text))
    if len(found) != 1:
        return None
    m = found[0]
    version, variant = m.group("version"), m.group("variant") or ""
    return {"version": version, "minor": ".".join(version.split(".")[:2]), "variant": variant,
            "image": f"python:{version}{variant}", "exact": bool(pyruntime._parts(version))}


def with_version(text: str, version: str) -> str:
    """The same Dockerfile with only its `FROM python:` version changed (everything else, line endings too, kept)."""
    return FROM_LINE.sub(lambda m: m.group("lead") + version + (m.group("variant") or ""), text, count=1)


def _key(minor: str) -> Tuple[int, ...]:
    try:
        return tuple(int(x) for x in str(minor).split("."))
    except ValueError:
        return ()


def minors(own: Sequence[str], target: str = "") -> List[str]:
    """The minors a night tries, in order: OpenFist's own (what the suite proves) when no image runs a newer one, then
    the images' own, newest first. Never down."""
    target = target or pyruntime.MINOR
    mine = sorted({m for m in own if _key(m)}, key=_key, reverse=True)
    first = [target] if mine and _key(target) >= _key(mine[0]) else []
    return first + [m for m in mine if m not in first]


def newest(minor: str, variant: str, run: Run = pyruntime.quiet_run, root: Path = pyruntime.ROOT) -> Tuple[str, str]:
    """The patch `python:<minor><variant>` is today, read from the registry through docker without pulling: (version,
    '') or ('', why). The egress lines are written before docker is asked."""
    for host in REGISTRY_HOSTS:
        pyruntime.egress(root, host, REASON)
    ref = f"python:{minor}{variant}"
    res = run(["docker", "buildx", "imagetools", "inspect", ref, "--format", "{{json .Image}}"],
              capture_output=True, text=True, timeout=180)
    if getattr(res, "returncode", 1) != 0:
        return "", f"docker could not read {ref} from the registry ({pyruntime._tail(res)})"
    try:
        data = json.loads(getattr(res, "stdout", "") or "")
    except ValueError:
        return "", f"docker's answer for {ref} was not JSON"
    img = data if isinstance(data, dict) and "config" in data else (data.get(PLATFORM) if isinstance(data, dict) else None)
    env = ((img or {}).get("config") or {}).get("Env") or []
    version = next((str(v).split("=", 1)[1] for v in env if str(v).startswith("PYTHON_VERSION=")), "")
    if not pyruntime._parts(version) or not version.startswith(minor + "."):
        return "", f"{ref} names no Python {minor} patch (PYTHON_VERSION={version or '?'})"
    return version, ""


def digest(items: List[Dict[str, Any]]) -> str:
    """A base candidate's name: each moved image's new base and, for a new minor, its lock's pins."""
    parts = []
    for i in sorted(items, key=lambda i: (str(i["name"]), str(i["file"]))):
        if i.get("to"):
            parts.append(f"{i['name']}:{i['to']}")
        else:
            parts.append(f"{i['name']}:lock:{pylocks.digest(Path(str(i['candidate'])).read_text(encoding='utf-8'))}")
    return PREFIX + hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:8]


def current_bases(repo: Path = REPO) -> Tuple[List[Tuple[Dict[str, Any], str, str, Dict[str, Any]]], str]:
    """Each moved image's (lock entry, Dockerfile path, text, base), or ([], why) when one is not an exact patch."""
    out = []
    for e in images():
        rel = str(e["python"])
        text = (repo / rel).read_bytes().decode("utf-8")
        got = read(text)
        if not got or not got["exact"]:
            return [], f"{rel} does not start FROM one exact Python patch (`FROM python:X.Y.Z-slim`)"
        out.append((e, rel, text, got))
    return out, ""


def _candidate(root: Path, run: Run, repo: Path, moved: List[Tuple[Dict[str, Any], str, str, Dict[str, Any], str]],
               minor: str) -> Tuple[List[Dict[str, Any]], List[str], str]:
    """The candidate files for one minor: each moved Dockerfile, and for an image that changes minor its lock compiled for
    it against the committed host lock (the lock always goes with it then: its first line names the minor). (items,
    what moved, why it could not be made)."""
    folder = root / pylocks.CANDIDATE_DIR
    shutil.rmtree(str(folder), ignore_errors=True)
    folder.mkdir(parents=True, exist_ok=True)
    lead = pylocks.lock_path(pylocks.entry("host"), repo)
    items: List[Dict[str, Any]] = []
    changed: List[str] = []
    for e, rel, text, got, version in moved:
        target = folder / (str(e["name"]) + ".Dockerfile")
        target.write_bytes(with_version(text, version).encode("utf-8"))
        to = f"python:{version}{got['variant']}"
        what = f"{got['image']} -> {to}"
        items.append({"name": e["name"], "file": rel, "candidate": str(target), "changed": [what], "from": got["image"],
                      "to": to})
        changed.append(f"{e['name']}: {what}")
        if got["minor"] == minor:
            continue
        out = folder / (str(e["name"]) + ".txt")
        res = pylocks.compile_lock(str(e["name"]), run=run, root=root, repo=repo, out=out, lead=lead, minor=minor)
        if res.get("state") == "failed":
            why = str(res.get("why") or "; ".join(res.get("problems") or []))
            return [], [], f"{e['name']}'s lock could not be compiled for Python {minor} ({why})"[:300]
        moves = list(res.get("changed") or [])
        items.append({"name": e["name"], "file": res["file"], "candidate": str(out),
                      "changed": moves[:40] or [f"made for Python {minor}"]})
        changed += [f"{e['name']}: {c}" for c in moves[:40]] or [f"{e['name']}: its lock made for Python {minor}"]
    return items, changed, ""


def night_base(root: Path, run: Run, dry_run: bool, repo: Path, out: Dict[str, Any], said: str) -> Dict[str, Any]:
    """The night's package step's last word, on a night the host lock and the images' own pins are current (pylocks
    asks it). `current` = every image runs the newest patch of the minor it would move to; `waiting` = every candidate
    lost within the week or waits for the code to change; `dry_run` = what would move; `base` = a candidate for loop.py
    to prove in the images; `failed` = the registry or a compile could not answer (tried again the next night, nothing
    blamed)."""
    pyruntime.writable(root)
    folder = root / pylocks.CANDIDATE_DIR
    now, why = current_bases(repo)
    if why:
        return {**out, "state": "failed", "summary": f"{said}; the images' base Python: {why}"[:400]}
    if not now:
        return {**out, "state": "current", "summary": said}
    seen: Dict[Tuple[str, str], str] = {}
    waited: List[str] = []
    for minor in minors([got["minor"] for _e, _rel, _text, got in now]):
        moved = []
        for e, rel, text, got in now:
            if _key(got["minor"]) > _key(minor):
                continue
            ask = (minor, got["variant"])
            if ask not in seen:
                version, why = newest(minor, got["variant"], run, root)
                if not version:
                    shutil.rmtree(str(folder), ignore_errors=True)
                    return {**out, "state": "failed", "summary": (f"{said}; the images' base Python could not be read "
                                                                  f"({why}); tried again the next night")[:400]}
                seen[ask] = version
            version = seen[ask]
            if pyruntime._parts(version) > pyruntime._parts(got["version"]):
                moved.append((e, rel, text, got, version))
        if not moved:
            continue
        items, changed, why = _candidate(root, run, repo, moved, minor)
        if why:
            shutil.rmtree(str(folder), ignore_errors=True)
            return {**out, "state": "failed", "summary": f"{said}; {why}; tried again the next night"[:400]}
        d = digest(items)
        what = f"the images' base Python would move ({', '.join(changed[:6])}{', ...' if len(changed) > 6 else ''})"
        wait = pylocks._waits(root, d, run, what)
        if wait:
            waited.append(wait)
            shutil.rmtree(str(folder), ignore_errors=True)
            continue
        got_out = {**out, "kind": "base", "digest": d, "minor": minor, "changed": changed[:60], "images": items}
        if dry_run:
            shutil.rmtree(str(folder), ignore_errors=True)
            return {**got_out, "state": "dry_run", "summary": (f"{said}; {what}: would rebuild the image(s) from it, bench "
                                                               f"them and keep it only when nothing that passed fails")[:400]}
        return {**got_out, "state": "base", "summary": f"{what}: proven in the images (rebuilt and benched) before the push"[:400]}
    shutil.rmtree(str(folder), ignore_errors=True)
    if waited:
        return {**out, "state": "waiting", "summary": waited[0]}
    bases = ", ".join(sorted({got["image"] for _e, _rel, _text, got in now}))
    return {**out, "state": "current", "summary": f"{said}; so is the images' base Python ({bases})"[:400]}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="the images' base Python (PU4)")
    ap.add_argument("command", choices=["check", "dry-run"])
    a = ap.parse_args(list(sys.argv[1:] if argv is None else argv))
    if a.command == "check":
        now, why = current_bases()
        res: Dict[str, Any] = {"command": "check", "state": "failed" if why else "ok", "why": why,
                               "moved_by_the_night": {str(e["python"]): got["image"] for e, _rel, _text, got in now},
                               "pinned_only": PINNED_ONLY}
    else:
        mark = pyruntime.egress_mark(pyruntime.ROOT)
        res = night_base(pyruntime.ROOT, pyruntime.quiet_run, True, REPO, {"command": "base", "dry_run": True},
                         "asked directly")
        res["egress"] = pyruntime.egress_since(pyruntime.ROOT, mark)
    print(RESULT_MARK + json.dumps(res), flush=True)
    return 0 if res.get("state") in ("ok", "current", "dry_run", "waiting") else 1


if __name__ == "__main__":
    sys.exit(main())
