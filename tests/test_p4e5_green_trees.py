"""P4-E5 (REQUIREMENTS 11ej): the pre-push hook skips a suite this clone has already seen pass on the same tree.

The cache lives in tests/conftest.py. These tests drive it in throwaway git repos (never this one): the hash follows
the working tree's content and nothing else, a full green run records it, a pre-push run of a recorded tree ends at
once, and anything that changes the tree -- or a narrowed run, a failure, another python, an old record -- does not.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
from quiet_spawn import quiet_run  # noqa: E402

_spec = importlib.util.spec_from_file_location("openfist_green_trees", REPO / "tests" / "conftest.py")
G = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(G)                                                          # its own copy, not pytest's plugin

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
CLEAN_ENV = {k: v for k, v in os.environ.items() if k not in {"OPENFIST_PREPUSH", "OPENFIST_GREEN_TREES", "GIT_DIR",
                                                               "GIT_INDEX_FILE", "GIT_WORK_TREE"}}


def _git(repo: Path, *args: str) -> str:
    r = quiet_run(["git", *args], cwd=str(repo), env=CLEAN_ENV, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "w"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    # as on Windows: no ctime, coarse stat -- the conditions under which a stat cache misses a same-size edit (11ew.2)
    _git(repo, "config", "core.trustctime", "false")
    _git(repo, "config", "core.checkStat", "minimal")
    (repo / ".gitignore").write_bytes(b"ignored/\n")
    (repo / "a.txt").write_bytes(b"one\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "first")
    old = time.time() - 30                       # a settled entry (not "racy"): the index trusts its stat from here on
    os.utime(repo / "a.txt", (old, old))
    _git(repo, "update-index", "--refresh")
    return repo


@needs_git
def test_the_hash_follows_the_content_on_disk_and_leaves_the_real_index_alone(tmp_path):
    repo = _repo(tmp_path)
    first = G.working_tree_hash(repo)
    assert first == _git(repo, "rev-parse", "HEAD^{tree}")                         # clean: the commit's own tree
    index_before = (repo / ".git" / "index").read_bytes()
    (repo / "ignored").mkdir()
    (repo / "ignored" / "x.log").write_bytes(b"noise\n")
    assert G.working_tree_hash(repo) == first                                        # ignored files do not count
    st = (repo / "a.txt").stat()
    (repo / "a.txt").write_bytes(b"two\n")
    os.utime(repo / "a.txt", ns=(st.st_atime_ns, st.st_mtime_ns))                   # same size, same time: a stat cache sees nothing
    edited = G.working_tree_hash(repo)
    assert edited != first                                                           # an unstaged edit counts, by its content
    (repo / "new_test.py").write_bytes(b"def test_x(): pass\n")
    assert G.working_tree_hash(repo) not in {first, edited}                          # an untracked file counts
    assert (repo / ".git" / "index").read_bytes() == index_before                   # his staging is untouched
    assert _git(repo, "diff", "--cached", "--name-only") == ""


def test_a_record_is_trusted_only_for_its_tree_its_python_and_a_day(tmp_path):
    green = tmp_path / "openfist-green.json"
    now = 1_800_000_000.0
    G.record_green(green, "t1", 3847, now=now)
    assert G.trusted_run(green, "t1", now=now + 60)["tests"] == 3847
    assert G.trusted_run(green, "t2", now=now + 60) is None                          # another tree
    assert G.trusted_run(green, "t1", now=now + G.MAX_AGE_SECONDS + 1) is None       # too old
    rows = json.loads(green.read_text())
    rows[0]["python"] = "cpython-3.10.0"
    green.write_text(json.dumps(rows))
    assert G.trusted_run(green, "t1", now=now + 60) is None                          # another python
    for i in range(G.KEEP + 5):
        G.record_green(green, f"x{i}", 1, now=now)
    assert len(json.loads(green.read_text())) == G.KEEP                              # bounded
    green.write_text("not json")
    assert G.read_green(green) == [] and G.trusted_run(green, "t1") is None          # a broken file trusts nothing


class _Opt:
    keyword = markexpr = ""
    deselect = None
    lf = failedfirst = stepwise = collectonly = False


class _Config:
    def __init__(self, args, root, **opt):
        self.args, self.rootpath = args, root
        self.option = _Opt()
        for k, v in opt.items():
            setattr(self.option, k, v)
        self.invocation_params = type("P", (), {"dir": root})()


def test_only_an_unnarrowed_run_of_the_whole_suite_counts(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    assert G.is_full_run(_Config(["tests"], tmp_path), tests)
    assert G.is_full_run(_Config([str(tests)], tmp_path), tests)
    assert G.is_full_run(_Config([], tmp_path), tests)
    assert not G.is_full_run(_Config(["tests/test_x.py"], tmp_path), tests)
    assert not G.is_full_run(_Config(["tests/test_x.py::test_y"], tmp_path), tests)
    assert not G.is_full_run(_Config(["tests"], tmp_path, keyword="files"), tests)
    assert not G.is_full_run(_Config(["tests"], tmp_path, markexpr="slow"), tests)
    assert not G.is_full_run(_Config(["tests"], tmp_path, deselect=["tests/test_x.py"]), tests)
    assert not G.is_full_run(_Config(["tests"], tmp_path, lf=True), tests)
    assert not G.is_full_run(_Config(["tests", "bad\0path"], tmp_path), tests)                # unresolvable: not full


@needs_git
def test_a_targeted_run_by_node_id_runs_normally_on_every_platform(tmp_path):
    """2026-11-28 on desk-pc: Path.resolve() raised WinError 123 on 'tests/x.py::test_y', inside pytest_sessionstart --
    every targeted run on Windows would have died before collecting a test."""
    repo = _project(tmp_path)
    code, out, ran = _pytest(repo, "tests/test_mark.py::test_mark", OPENFIST_PREPUSH="1")
    assert code == 0 and ran and "1 passed" in out, out


# --------------------------------------------------------------------------- end to end: pytest itself, twice
def _project(tmp_path: Path) -> Path:
    """A repo with this conftest, the spawn helper it imports, and one test that leaves a mark when it runs."""
    repo = _repo(tmp_path)
    (repo / "tests").mkdir()
    (repo / "host-control-agent").mkdir()
    shutil.copyfile(REPO / "tests" / "conftest.py", repo / "tests" / "conftest.py")
    shutil.copyfile(REPO / "host-control-agent" / "quiet_spawn.py", repo / "host-control-agent" / "quiet_spawn.py")
    (repo / ".gitignore").write_bytes(b"ignored/\n__pycache__/\n.pytest_cache/\n")
    (repo / "tests" / "test_mark.py").write_bytes(
        b"import os, pathlib\n"
        b"def test_mark():\n"
        b"    d = pathlib.Path(__file__).resolve().parent.parent / 'ignored'\n"
        b"    d.mkdir(exist_ok=True)\n"
        b"    (d / 'ran').write_text('x')\n"
        b"    assert os.environ.get('FAIL_IT') != '1'\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "project")
    return repo


def _pytest(repo: Path, *args: str, **env: str):
    mark = repo / "ignored" / "ran"
    if mark.exists():
        mark.unlink()
    r = quiet_run([sys.executable, "-B", "-m", "pytest", *args, "-q", "-p", "no:cacheprovider"], cwd=str(repo),
                  env={**CLEAN_ENV, **env}, capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout + r.stderr, mark.exists()


@needs_git
def test_a_green_full_run_is_recorded_and_a_prepush_run_of_that_tree_skips_the_suite(tmp_path):
    repo = _project(tmp_path)
    green = repo / ".git" / G.GREEN_FILE
    code, out, ran = _pytest(repo, "tests/")
    assert code == 0 and ran, out
    tree = G.working_tree_hash(repo)
    assert [r["tree"] for r in json.loads(green.read_text())] == [tree]
    t0 = time.time()
    code, out, ran = _pytest(repo, "tests/", OPENFIST_PREPUSH="1")
    assert code == 0 and not ran and f"pre-push: tree {tree[:12]} passed the full suite" in out, out
    assert time.time() - t0 < 60
    code, out, ran = _pytest(repo, "tests/", OPENFIST_PREPUSH="1", OPENFIST_GREEN_TREES="off")
    assert code == 0 and ran, out                                                    # forced: it runs


@needs_git
def test_a_changed_tree_a_failure_or_a_narrowed_run_never_earns_a_skip(tmp_path):
    repo = _project(tmp_path)
    green = repo / ".git" / G.GREEN_FILE
    code, out, ran = _pytest(repo, "tests/", FAIL_IT="1")
    assert code == 1 and ran and not green.exists(), out                             # a failure records nothing
    code, out, ran = _pytest(repo, "tests/test_mark.py")
    assert code == 0 and ran and not green.exists(), out                             # a narrowed run records nothing
    code, out, ran = _pytest(repo, "tests/", "-k", "mark")
    assert code == 0 and ran and not green.exists(), out
    assert _pytest(repo, "tests/")[0] == 0 and green.exists()
    (repo / "a.txt").write_bytes(b"changed after the green run\n")
    code, out, ran = _pytest(repo, "tests/", OPENFIST_PREPUSH="1")
    assert code == 0 and ran and "pre-push: tree" not in out, out                    # a changed tree runs the suite



def test_the_hook_asks_for_the_cache_and_still_runs_the_whole_suite():
    hook = (REPO / "scripts" / "git-hooks" / "pre-push").read_text(encoding="utf-8")
    assert "OPENFIST_PREPUSH=1 python -B $own -B -m pytest tests/ -x" in hook and "exit 1" in hook   # 11ga PU1b: own Python
    installed = REPO / ".git" / "hooks" / "pre-push"
    if installed.exists() and "OPENFIST_PREPUSH" not in installed.read_text(encoding="utf-8", errors="replace"):
        pytest.skip("this clone's installed hook predates P4-E5 (copy scripts/git-hooks/pre-push into .git/hooks)")
