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


def _load_sqlite_conn() -> None:
    """PLAN 10bc PU1b part 2: the service's one door for a short sqlite connection (`sqlite_conn.connect`), importable
    from every test by name, whatever the test put on sys.path, so a test's own connections close like the service's."""
    door = REPO / "openfist-service" / "sqlite_conn.py"
    if "sqlite_conn" in sys.modules or not door.is_file():      # a copy of this file in a test's scratch repo
        return
    import importlib.util
    spec = importlib.util.spec_from_file_location("sqlite_conn", str(door))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    sys.modules["sqlite_conn"] = module


_load_sqlite_conn()


def open_to_the_signed_in_user(folder: Path) -> None:
    """Python 3.12.4 and later make mkdir(mode=0o700) private on Windows (SYSTEM, Administrators and the owner only),
    and pytest makes its temp folders that way; a standard-user child (the agent's de-elevated token, a scoped key's
    job) is none of the three, so it could not enter the folder it was handed. Found 2026-12-10 when the suite moved to
    OpenFist's own Python 3.13 (PLAN 10bc PU1b); 3.9 ignored the mode. Folders made under this one inherit the grant.
    Elsewhere a no-op."""
    if os.name != "nt":
        return
    who = (os.environ.get("USERDOMAIN", "") + "\\" + os.environ.get("USERNAME", "")).lstrip("\\")
    done = quiet_run(["icacls", str(folder), "/grant", who + ":(OI)(CI)F", "/Q"], capture_output=True, text=True,
                     timeout=60)
    assert done.returncode == 0, (done.stdout or "") + (done.stderr or "")


@pytest.fixture(scope="session")
def open_folder() -> Any:
    """`open_to_the_signed_in_user`, for a fixture of a wider scope (the live agent's root)."""
    return open_to_the_signed_in_user


@pytest.fixture
def open_tmp_path(tmp_path: Path) -> Path:
    """`tmp_path`, opened to the signed-in user: for a test that hands its folder to a standard-user child.
    `tests/test_newer_python.py` fails on a test that runs the standard-user runner on `tmp_path` without it."""
    open_to_the_signed_in_user(tmp_path)
    return tmp_path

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


# ---------------------------------------------------------------------------------------------- 11fp: scoped pre-push
# The owner, 2026-12-05: "The tests are causing an extreme amount of token burn somehow." A 20-line fix waited on the
# whole suite (4,800 tests, 13 minutes) twice. A pre-push now runs only the tests the change can reach: the changed test
# files, every test file that names a changed module or file, and a short always-run set. A change to a hub (the big
# mains, the fakes, this file, pytest.ini, requirements) still runs everything, and the release sync runs the whole
# suite on every snapshot before it publishes. OPENFIST_PREPUSH_SCOPE=full forces the whole suite.
# 10be NA2 (2026-12-15): a whole-tree scanner (a test that reads every file of a folder, e.g. every service module)
# names none of them, so a change it would catch did not select it (c918e6a, 8aafa4b: red only in the release sync).
# Such a module declares what it scans, `PREPUSH_SCANS = ("openfist-service/*.py", ...)`, and is selected whenever a
# changed path matches one of those patterns; `tests/test_prepush_scope.py` finds every scanner by its AST and fails
# on one that declares nothing.
PREPUSH_HUBS = ("openfist-service/openfist_main.py", "host-control-agent/host_control_main.py", "openfist-runner/runner_main.py",
                "tests/conftest.py", "tests/integration/fakes.py", "tests/integration/test_agent_loop.py",
                "tests/openfist_import_stubs.py", "pytest.ini")
PREPUSH_ALWAYS = ("tests/test_module_split.py", "tests/test_release_gate.py", "tests/test_nothing_built_is_tracked.py",
                  "tests/test_no_owner_lan_in_code.py", "tests/test_script_inventory.py")


def prepush_changed(repo: Path) -> Optional[List[str]]:
    """Files changed since the remote branch, or None when that cannot be told (then everything runs)."""
    try:
        out = _git(repo, "diff", "--name-only", "origin/master...HEAD")
    except Exception:  # noqa: BLE001
        return None
    return [ln.strip().replace("\\", "/") for ln in out.splitlines() if ln.strip()]


def prepush_scans(text: str) -> Optional[tuple]:
    """A test module's `PREPUSH_SCANS` (10be NA2): fnmatch patterns over repo paths with forward slashes (`*` crosses
    folders), as a literal tuple or list of strings, or the name of one assigned at module level. None when absent."""
    import ast as _ast
    if "PREPUSH_SCANS" not in text:
        return None
    try:
        tree = _ast.parse(text.lstrip("\ufeff"))
    except SyntaxError:
        return None
    consts = {node.targets[0].id: node.value for node in tree.body
              if isinstance(node, _ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], _ast.Name)}
    value = consts.get("PREPUSH_SCANS")
    if isinstance(value, _ast.Name):
        value = consts.get(value.id)
    try:
        got = _ast.literal_eval(value) if value is not None else None
    except ValueError:
        return None
    if isinstance(got, (tuple, list)) and got and all(isinstance(p, str) and p for p in got):
        return tuple(got)
    return None


def prepush_scope(changed: Optional[List[str]], repo: Path) -> Optional[set]:
    """The test files (repo-relative, forward slashes) a change can reach; None = run everything."""
    import re as _re
    if not changed:
        return None
    if any(p in PREPUSH_HUBS or "requirements" in p.rsplit("/", 1)[-1] for p in changed):
        return None
    keep = set(PREPUSH_ALWAYS)
    names = set()
    for p in changed:
        base = p.rsplit("/", 1)[-1]
        if p.startswith("tests/") and base.startswith("test_") and base.endswith(".py"):
            keep.add(p)
        else:
            names.add(base[:-3] if base.endswith(".py") else base)
    pattern = _re.compile(r"(?<!\w)(?:" + "|".join(_re.escape(n) for n in sorted(names)) + r")(?!\w)") if names else None
    import fnmatch as _fn
    for f in sorted((repo / "tests").rglob("test_*.py")):
        text = f.read_text(encoding="utf-8", errors="ignore")
        if pattern is not None and pattern.search(text):
            keep.add(f.relative_to(repo).as_posix())
            continue
        scans = prepush_scans(text)
        if scans and any(_fn.fnmatchcase(p, s) for p in changed for s in scans):
            keep.add(f.relative_to(repo).as_posix())
    return keep


def pytest_collection_modifyitems(session: Any, config: Any, items: Any) -> None:
    if not os.getenv("OPENFIST_PREPUSH") or str(os.getenv("OPENFIST_PREPUSH_SCOPE", "")).strip().lower() == "full":
        return
    repo = Path(__file__).resolve().parent.parent
    scope = prepush_scope(prepush_changed(repo), repo)
    if scope is None:
        return
    chosen, dropped = [], []
    for item in items:
        rel = Path(str(item.fspath)).resolve().relative_to(repo).as_posix()
        (chosen if rel in scope else dropped).append(item)
    if dropped:
        items[:] = chosen
        config.hook.pytest_deselected(items=dropped)
        print(f"\n=== pre-push: {len(chosen)} tests in {len(scope)} files this change can reach "
              f"({len(dropped)} others left to the release sync's full run; OPENFIST_PREPUSH_SCOPE=full runs all) ===")



@pytest.fixture(autouse=True)
def _night_runs_hands_off(monkeypatch):
    """10bk NT1: the night's set is decided once per process from this PC's desktop (scripts/selfimprove/loop.py's
    night_selection). A test never reads the real desktop or bench history: it starts from the hands-off set, and a
    test of the choice itself passes `now` (and fakes) explicitly."""
    mod = sys.modules.get("loop")
    if mod is not None and hasattr(mod, "NightSelection"):
        monkeypatch.setattr(mod, "_SELECTION", mod.NightSelection(False, why="tests"))
        monkeypatch.setattr(mod, "_QUIET", {"since": None})
    yield


@pytest.fixture(autouse=True)
def _night_never_trains(monkeypatch):
    """10bh LU6: the night's Python step ends with a real training run. Found 12-22: the suite the night runs on a new
    package set called that step with everything faked but this, inside the night window, so the tests emptied the card
    and trained on it. No test reaches it through loop.py; the pass's own tests call train_night with their fakes."""
    mod = sys.modules.get("loop")
    if mod is not None and hasattr(mod, "training_step"):
        monkeypatch.setattr(mod, "training_step", lambda log, dry_run, yield_to_owner=True: {
            "command": "training", "state": "skipped", "summary": "tests never train"})
    yield


@pytest.fixture(autouse=True)
def _bench_leftovers_on_fakes(monkeypatch, tmp_path_factory):
    """10bk NT2: the bench's teardown and sweep (scripts/bench/leftovers.py) kill processes and delete Notepad's saved
    tabs. No test reaches the real ones: every test gets an empty Notepad folder, its own ledger, no processes and a
    kill that does nothing; a test of the sweep itself passes its own fake machine."""
    if str(REPO / "scripts" / "bench") not in sys.path:
        sys.path.insert(0, str(REPO / "scripts" / "bench"))
    try:
        import leftovers
    except ImportError:         # a checkout without the bench (a test's own throwaway repo): nothing to fake
        yield
        return
    root = tmp_path_factory.mktemp("leftovers")
    monkeypatch.setattr(leftovers, "LEDGER", root / "bench-leftovers.json")
    monkeypatch.setattr(leftovers, "notepad_state_dir", lambda: root / "notepad")
    monkeypatch.setattr(leftovers, "_ps_processes", lambda: [])
    monkeypatch.setattr(leftovers, "_kill", lambda pid: True)
    monkeypatch.setattr(leftovers, "_host_kill", lambda pid: False)
    yield
