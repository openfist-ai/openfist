"""tests/test_newer_python.py -- what moving the suite to OpenFist's own Python 3.13 found (PLAN 10bc PU1b part 2).

* A short sqlite connection is closed by its block, never left to the garbage collector: `with sqlite3.connect(p) as
  conn:` commits but does not close, and from Python 3.11 the connection lives in a reference cycle until the collector
  runs (the database stays open; Windows will not delete or replace it). The one door is `sqlite_conn.connect`; a
  `with sqlite3.connect(` anywhere in a tracked file fails here.
* A test that hands its `tmp_path` to a standard-user child asks for `open_tmp_path`: Python 3.12.4 and later make
  pytest's folders private on Windows, and the de-elevated child is not allowed in.
"""
from __future__ import annotations

import ast
import gc
import os
import sqlite3
from pathlib import Path
from typing import List, Set

import pytest

import sqlite_conn
from quiet_spawn import quiet_run

REPO = Path(__file__).resolve().parent.parent


def _tracked_py() -> List[Path]:
    done = quiet_run(["git", "ls-files", "-z", "--", "*.py"], cwd=str(REPO), capture_output=True, timeout=120)
    if done.returncode != 0:
        pytest.skip("not a git checkout: the tracked-file scan needs git")
    names = [n for n in done.stdout.decode("utf-8", "replace").split("\0") if n]
    return [REPO / n for n in names if (REPO / n).is_file()]


def _is_sqlite3_connect(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "connect"
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "sqlite3")


def test_the_door_commits_closes_and_lets_the_file_go_without_the_collector(tmp_path):
    db = tmp_path / "t.db"
    gc.disable()                                       # nothing here may depend on the collector
    try:
        with sqlite_conn.connect(str(db), timeout=5) as conn:
            conn.execute("CREATE TABLE t (v INTEGER)")
            conn.execute("INSERT INTO t VALUES (1)")
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")                       # closed by the block
        with pytest.raises(ZeroDivisionError):
            with sqlite_conn.connect(str(db)) as conn:
                conn.execute("INSERT INTO t VALUES (2)")
                1 / 0
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")                       # closed on the way out of an error too
        with sqlite_conn.connect(str(db)) as conn:
            assert conn.execute("SELECT v FROM t").fetchall() == [(1,)]     # the first committed, the second rolled back
        os.replace(str(db), str(tmp_path / "moved.db"))    # Windows refuses this while any handle is open
        os.remove(str(tmp_path / "moved.db"))
    finally:
        gc.enable()


def _connect_helpers(tree: ast.AST) -> Set[str]:
    """Functions in this file that hand back a raw `sqlite3.connect(...)` (directly or through a local name)."""
    out = set()
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        made = {t.id for n in ast.walk(fn) if isinstance(n, ast.Assign) and _is_sqlite3_connect(n.value)
                for t in n.targets if isinstance(t, ast.Name)}
        for n in ast.walk(fn):
            if isinstance(n, ast.Return) and n.value is not None and (
                    _is_sqlite3_connect(n.value) or (isinstance(n.value, ast.Name) and n.value.id in made)):
                out.add(fn.name)
    return out


def test_no_short_connection_is_left_to_the_collector():
    found = []
    for path in _tracked_py():
        rel = path.relative_to(REPO).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig", errors="replace"))
        except SyntaxError:
            continue
        helpers = _connect_helpers(tree)
        in_service = rel.startswith("openfist-service/") and rel != "openfist-service/sqlite_conn.py"
        for node in ast.walk(tree):
            if in_service and _is_sqlite3_connect(node):
                found.append(f"{rel}:{node.lineno} (the service makes every connection with sqlite_conn.connect)")
            if isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    e = item.context_expr
                    if _is_sqlite3_connect(e):
                        found.append(f"{rel}:{node.lineno}")
                    elif isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and e.func.id in helpers:
                        found.append(f"{rel}:{node.lineno} (`with {e.func.id}()`: it returns a raw sqlite3 connection)")
    assert not found, ("`with sqlite3.connect(...)` commits but never closes; from Python 3.11 the connection waits for "
                       "the garbage collector and Windows keeps the file locked. Use `sqlite_conn.connect(...)` (the "
                       "same arguments; its `with` block closes), or close it yourself: " + ", ".join(found[:20]))


def test_the_door_is_in_the_image():
    dockerfile = (REPO / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY sqlite_conn.py /app/sqlite_conn.py" in dockerfile


def _runner_aliases(tree: ast.AST) -> Set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.asname or a.name for a in node.names if a.name == "restricted_runner"}
    return names


def test_a_test_that_hands_tmp_path_to_a_standard_user_child_opens_it_first():
    """`restricted_runner.run / run_to_files / start_detached` run as the standard user; pytest's `tmp_path` is private
    on Python 3.12.4+ (Windows), so such a test asks for `open_tmp_path` instead."""
    found = []
    for path in sorted((REPO / "tests").rglob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8-sig", errors="replace"))
        aliases = _runner_aliases(tree)
        if not aliases:
            continue
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if "tmp_path" not in {a.arg for a in fn.args.args}:
                continue
            for call in ast.walk(fn):
                if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                        and call.func.attr in ("run", "run_to_files", "start_detached")
                        and isinstance(call.func.value, ast.Name) and call.func.value.id in aliases):
                    found.append(f"{path.relative_to(REPO).as_posix()}::{fn.name}")
                    break
    assert not found, "ask for `open_tmp_path` (tests/conftest.py), not `tmp_path`: " + ", ".join(found)


def test_the_opened_folder_is_still_the_tests_own(open_tmp_path, tmp_path):
    assert open_tmp_path == tmp_path and open_tmp_path.is_dir()          # opened (icacls on Windows), not replaced
    (open_tmp_path / "x.txt").write_text("x", encoding="utf-8")
    assert (tmp_path / "x.txt").read_text(encoding="utf-8") == "x"
