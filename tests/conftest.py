"""tests/conftest.py -- P4-E5 (REQUIREMENTS 11ej): a push does not pay for a suite this clone has already seen pass.

A full run (`pytest tests/`, nothing deselected, no -k/-m/--lf) that passes, on a tree that did not change while it
ran, records the tree's hash in `.git/openfist-green.json` (per clone; never pushed). The pre-push hook sets
OPENFIST_PREPUSH=1, and a pre-push run whose tree is a recorded green tree -- run by the same python, within 24 hours --
ends at once with exit 0 and says which run it trusts.

"The tree" is the working tree's content: tracked files as they are on disk plus untracked files that are not ignored,
hashed through a temporary index (`git add -A`, `git write-tree`). That is exactly what the hook tests anyway (it runs
pytest on the working tree), so the cache changes when the suite runs, never what a pass means. Every failure to hash
means "no record, no skip". OPENFIST_GREEN_TREES=off turns both halves off.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
from quiet_spawn import quiet_run  # noqa: E402

GREEN_FILE = "openfist-green.json"
KEEP = 20
MAX_AGE_SECONDS = 24 * 3600
_STATE: Dict[str, Any] = {}


def _git(repo: Path, *args: str, env: Optional[Dict[str, str]] = None) -> str:
    r = quiet_run(["git", *args], cwd=str(repo), env=env, capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:200]}")
    return r.stdout.strip()


def working_tree_hash(repo: Path) -> str:
    """The tree object of what is on disk: tracked files as they are now, plus untracked files that are not ignored.
    Built in an EMPTY temporary index, so the real index (and the owner's staging) is untouched and every file's
    content is read. 11ew.2: a COPY of the index carried git's stat cache, so a same-size edit made in the same second
    as the last index write hashed as unchanged -- and the push cache could skip the suite for a tree it never ran
    (seen in a full suite on 2026-11-29; the same lesson as the checkpoint fix in 11em.1)."""
    tmp = Path(tempfile.mkdtemp(prefix="openfist-green-"))
    try:
        index = tmp / "index"
        env = dict(os.environ, GIT_INDEX_FILE=str(index), GIT_OPTIONAL_LOCKS="0")
        _git(repo, "add", "-A", env=env)
        return _git(repo, "write-tree", env=env)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def green_path(repo: Path) -> Path:
    return Path(_git(repo, "rev-parse", "--absolute-git-dir")) / GREEN_FILE


def python_id() -> str:
    return f"{sys.implementation.name}-{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"


def read_green(path: Path) -> List[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [r for r in data if isinstance(r, dict) and r.get("tree")] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def record_green(path: Path, tree: str, tests: int, now: Optional[float] = None) -> None:
    rows = [r for r in read_green(path) if r.get("tree") != tree or r.get("python") != python_id()]
    rows.append({"tree": tree, "python": python_id(), "at": now or time.time(), "tests": tests})
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows[-KEEP:], indent=1), encoding="utf-8")
    os.replace(tmp, path)


def trusted_run(path: Path, tree: str, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """The green run this tree can stand on: same tree, same python, recent enough."""
    now = now or time.time()
    for r in reversed(read_green(path)):
        if r.get("tree") == tree and r.get("python") == python_id() and now - float(r.get("at", 0)) <= MAX_AGE_SECONDS:
            return r
    return None


def is_full_run(config: Any, tests_dir: Path) -> bool:
    """`pytest tests/` (or bare `pytest`, testpaths = tests) with nothing that narrows it."""
    opt = config.option
    if getattr(opt, "keyword", "") or getattr(opt, "markexpr", "") or getattr(opt, "deselect", None):
        return False
    if getattr(opt, "lf", False) or getattr(opt, "failedfirst", False) or getattr(opt, "stepwise", False):
        return False
    raw = [str(a) for a in (config.args or [])]
    if any("::" in a for a in raw):                              # a node id; on Windows resolve() even raises on it
        return False
    root = Path(str(config.rootpath)) if hasattr(config, "rootpath") else Path(str(config.rootdir))
    try:
        here = Path(str(config.invocation_params.dir))
        resolved = {(Path(a) if Path(a).is_absolute() else here / a).resolve() for a in raw}
        return not raw or resolved in ({tests_dir.resolve()}, {root.resolve()})
    except (OSError, ValueError):
        return False


def _enabled() -> bool:
    return str(os.getenv("OPENFIST_GREEN_TREES", "")).strip().lower() not in {"off", "0", "false", "no"}


def pytest_sessionstart(session: Any) -> None:
    try:
        full = _enabled() and is_full_run(session.config, Path(__file__).resolve().parent)
    except Exception:  # noqa: BLE001 - this hook must never be why a test run fails
        full = False
    if not full:
        return
    try:
        tree = working_tree_hash(REPO)
        path = green_path(REPO)
    except Exception as exc:  # noqa: BLE001 - no hash, no record, no skip
        _STATE["why_not"] = str(exc)
        return
    _STATE.update(tree=tree, path=path)
    if os.getenv("OPENFIST_PREPUSH"):
        run = trusted_run(path, tree)
        if run:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(run["at"])))
            pytest.exit(f"pre-push: tree {tree[:12]} passed the full suite at {when} ({run.get('tests')} tests, "
                        f"{run['python']}); not running it again (OPENFIST_GREEN_TREES=off to force)", returncode=0)


def pytest_deselected(items: Any) -> None:
    _STATE["deselected"] = _STATE.get("deselected", 0) + len(items)


def pytest_sessionfinish(session: Any, exitstatus: int) -> None:
    tree, path = _STATE.get("tree"), _STATE.get("path")
    if not tree or int(exitstatus) != 0 or session.testsfailed or _STATE.get("deselected"):
        return
    if session.config.option.collectonly or not session.testscollected:
        return
    try:
        if working_tree_hash(REPO) != tree:                      # edited while it ran: this pass proves nothing
            return
        record_green(path, tree, int(session.testscollected))
    except Exception:  # noqa: BLE001 - a missed record only costs a re-run
        return
