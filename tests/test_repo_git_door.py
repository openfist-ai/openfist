"""PLAN 10bc PU2d (2026-12-12): the tests read git on OpenFist's own checkout through one door, `tests/repo_git.py`.

The night of 2026-12-12 ran the suite as the standard user and stopped at a test that ran `git ls-files` with an
environment of its own (PATH alone): git found no global config, so no `safe.directory`, and refused a checkout whose
`.git` belongs to the Administrators group ("dubious ownership", exit 128). The night read that as OpenFist's own tests
being red and held Python 3.13.18 back. The door keeps the caller's environment and names the checkout safe on git's
command line; this file proves it reads the checkout without the user's config, as the standard user too, and fails on
a test that runs git on the checkout, or git with an environment of its own, any other way.
"""
from __future__ import annotations

import ast
import os
import sys
from pathlib import Path
from typing import List

import pytest

import repo_git

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("tests/*.py",)

REPO = Path(__file__).resolve().parent.parent
CHECKOUT_NAMES = {"REPO", "ROOT", "REPO_ROOT"}
DOOR = "tests/repo_git.py"
_NO_USER_CONFIG = ("HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "XDG_CONFIG_HOME")


def _git_argv(node: ast.Call) -> bool:
    """A call whose first argument is a literal argv starting with "git"."""
    if not node.args or not isinstance(node.args[0], (ast.List, ast.Tuple)) or not node.args[0].elts:
        return False
    first = node.args[0].elts[0]
    return isinstance(first, ast.Constant) and first.value == "git"


def _names(node: ast.AST) -> set:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _bypasses(text: str, rel: str) -> List[str]:
    found = []
    for node in ast.walk(ast.parse(text)):
        if not isinstance(node, ast.Call) or not _git_argv(node):
            continue
        for kw in node.keywords:
            if kw.arg == "cwd" and _names(kw.value) & CHECKOUT_NAMES:
                found.append(f"{rel}:{node.lineno}: git on the checkout outside {DOOR}")
            if kw.arg == "env" and isinstance(kw.value, ast.Dict) and None not in kw.value.keys:
                found.append(f"{rel}:{node.lineno}: git with an environment of its own (it loses the user's git config)")
    return found


def test_no_test_runs_git_on_the_checkout_but_through_the_door():
    bad: List[str] = []
    for rel in repo_git.tracked("tests"):
        if not rel.endswith(".py") or rel == DOOR or not (REPO / rel).is_file():
            continue
        bad += _bypasses((REPO / rel).read_text(encoding="utf-8-sig"), rel)
    assert not bad, "use tests/repo_git.py (run / tracked / ignored):\n" + "\n".join(bad)


def test_the_scan_catches_both_shapes():
    src = ('import subprocess\n'
           'subprocess.run(["git", "ls-files"], cwd=str(REPO))\n'
           'quiet_run(["git", "status"], cwd=tmp, env={"PATH": "x"})\n'
           'quiet_run(["git", "status"], cwd=tmp, env={**os.environ, "A": "1"})\n'
           'quiet_run(["git", "status"], cwd=tmp)\n')
    found = _bypasses(src, "t.py")
    assert len(found) == 2 and "t.py:2:" in found[0] and "t.py:3:" in found[1]


def test_the_door_names_the_checkout_safe_and_keeps_the_callers_environment(monkeypatch):
    argv = repo_git.argv("status")
    assert argv[:3] == ["git", "-c", "safe.directory=" + str(REPO).replace("\\", "/")] and argv[-1] == "status"
    monkeypatch.setenv("GIT_INDEX_FILE", "elsewhere")
    monkeypatch.setenv("OPENFIST_DOOR_PROBE", "kept")
    env = repo_git.env()
    assert env["GIT_OPTIONAL_LOCKS"] == "0" and env["OPENFIST_DOOR_PROBE"] == "kept" and "GIT_INDEX_FILE" not in env


def test_the_door_reads_the_checkout_without_the_users_git_config(monkeypatch):
    for name in _NO_USER_CONFIG:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    files = repo_git.tracked()
    assert "tests/conftest.py" in files and "pytest.ini" in files
    assert not repo_git.ignored("tests/conftest.py") and repo_git.ignored("_diag/probe.log")


@pytest.mark.skipif(os.name != "nt", reason="the standard user's token is a Windows thing")
def test_the_door_reads_the_checkout_as_the_standard_user_without_the_users_git_config():
    sys.path.insert(0, str(REPO / "host-control-agent"))
    import restricted_runner
    if not restricted_runner.available():
        pytest.skip("this run is already the standard user: the test above is the proof")
    code = ("import os, sys\n"
            "for k in %r: os.environ.pop(k, None)\n"
            "os.environ['GIT_CONFIG_NOSYSTEM'] = '1'\n"
            "sys.path.insert(0, %r)\n"
            "import repo_git\n"
            "print('tracked', len(repo_git.tracked()))\n") % (_NO_USER_CONFIG, str(REPO / "tests"))
    done = restricted_runner.run([sys.executable, "-B", "-c", code], cwd=str(REPO), timeout_seconds=120)
    assert done.returncode == 0 and "tracked " in done.stdout, done.stdout[-800:]
    assert int(done.stdout.split("tracked ")[-1].split()[0]) > 0
