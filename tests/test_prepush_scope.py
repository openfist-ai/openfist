"""11fp -- a pre-push runs the tests a change can reach (the owner, 2026-12-05: "The tests are causing an extreme amount
of token burn somehow"). A hub change, or not knowing what changed, still runs everything."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conftest as C  # noqa: E402


def _tree(tmp_path):
    t = tmp_path / "tests"
    (t / "integration").mkdir(parents=True)
    (t / "test_deliverable.py").write_text("import deliverable as D\n")
    (t / "integration" / "test_workflow_coverage.py").write_text("MOD.deliverable.TEXT_RUN_TOOLS\n")
    (t / "test_other.py").write_text("import scheduler\n# deliverables are not the module\n")
    (t / "test_module_split.py").write_text("")
    return tmp_path


def test_a_module_change_runs_the_tests_that_name_it(tmp_path):
    repo = _tree(tmp_path)
    scope = C.prepush_scope(["openfist-service/deliverable.py", "PLAN.md"], repo)
    assert "tests/test_deliverable.py" in scope and "tests/integration/test_workflow_coverage.py" in scope
    assert "tests/test_other.py" not in scope and "tests/test_module_split.py" in scope


def test_a_hub_or_an_unknown_change_runs_everything(tmp_path):
    repo = _tree(tmp_path)
    assert C.prepush_scope(["openfist-service/openfist_main.py"], repo) is None
    assert C.prepush_scope(["host-control-agent/requirements.txt"], repo) is None
    assert C.prepush_scope(None, repo) is None and C.prepush_scope([], repo) is None


def test_a_changed_test_file_runs_itself(tmp_path):
    repo = _tree(tmp_path)
    assert "tests/test_other.py" in C.prepush_scope(["tests/test_other.py"], repo)


# ------------------------------------------------------------------- 10be NA2: whole-tree scanners declare their tree
# A scanner reads every file of a folder (every service module, every tracked .py) and names none of them, so the name
# match above never selects it: c918e6a's new test broke `test_newer_python` (it scans every test file) and 8aafa4b's
# bootstrap entry broke `test_py39_compat` (it scans every tracked .py), each red only in the release sync's full run.
# A scanner is found by its AST: a directory listing (`glob`, `rglob`, `iglob`, `iterdir`, `os.walk`, `os.listdir`,
# `os.scandir`) of a path built from `__file__` (or from a name built from one), or `repo_git.tracked(...)` /
# `git ls-files`. Every scanner declares `PREPUSH_SCANS`; the scope runs it when a changed path matches.
import ast  # noqa: E402

import pytest  # noqa: E402

import repo_git  # noqa: E402

PREPUSH_SCANS = ("*",)   # this guard reads every test module's declaration and checks it against every tracked path

REPO = Path(__file__).resolve().parent.parent
_LISTING = {"glob", "rglob", "iglob", "iterdir", "walk", "listdir", "scandir"}
_ROOT_NAMES = {"REPO", "ROOT", "REPO_ROOT"}


def _names(node):
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def scanner_calls(source: str):
    """(line, call) for each listing of the repo in a test module's source; empty when it scans nothing of the repo."""
    tree = ast.parse(source.lstrip("﻿"))
    repo_names = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                  for a in n.names if a.name in _ROOT_NAMES}
    funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def from_repo(expr):
        ns = _names(expr)
        return "__file__" in ns or bool(ns & repo_names)

    grew = True
    while grew:                                   # names built from the repo's path, in any scope, to a fixed point
        before = len(repo_names)
        for n in ast.walk(tree):
            pairs = []
            if isinstance(n, ast.Assign):
                pairs = [(t, n.value) for t in n.targets]
            elif isinstance(n, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) and n.value is not None:
                pairs = [(n.target, n.value)]
            elif isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
                pairs = [(n.target, n.iter)]
            elif isinstance(n, ast.withitem) and n.optional_vars is not None:
                pairs = [(n.optional_vars, n.context_expr)]
            elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in funcs:
                params = [a.arg for a in funcs[n.func.id].args.posonlyargs + funcs[n.func.id].args.args]
                repo_names |= {params[i] for i, a in enumerate(n.args) if i < len(params) and from_repo(a)}
                repo_names |= {k.arg for k in n.keywords if k.arg and from_repo(k.value)}
            for target, value in pairs:
                if from_repo(value):
                    repo_names |= _names(target)
        grew = len(repo_names) != before

    found = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        fn = n.func
        attr = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
        owner = fn.value.id if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) else ""
        ls_files = any(isinstance(a, ast.Constant) and a.value == "ls-files" for a in n.args) or any(
            isinstance(a, (ast.List, ast.Tuple)) and any(isinstance(e, ast.Constant) and e.value == "ls-files"
                                                       for e in a.elts) for a in n.args)
        if attr == "walk" and owner != "os":      # ast.walk and friends list no folder
            continue
        listing = attr in _LISTING and (
            (isinstance(fn, ast.Attribute) and from_repo(fn.value)) or any(from_repo(a) for a in n.args))
        if listing or ls_files or (attr == "tracked" and owner == "repo_git"):
            found.append((n.lineno, ast.unparse(n)[:100]))
    return found


def _test_modules():
    return sorted(p for p in (REPO / "tests").rglob("test_*.py") if "__pycache__" not in p.parts)


def test_the_finder_sees_a_scan_of_the_repo_and_nothing_else():
    assert scanner_calls('from pathlib import Path\nR = Path(__file__).parent\nfor p in (R / "x").glob("*.py"): pass\n')
    assert scanner_calls('import repo_git\nfiles = repo_git.tracked("*.py")\n')
    assert scanner_calls('import os\nfrom pathlib import Path\nR = Path(__file__).parent\nfor a, b, c in os.walk(R): pass\n')
    assert scanner_calls('from pathlib import Path\nREPO = Path(__file__).parent\n'
                         'def files(root):\n    return list(root.rglob("*"))\nfiles(REPO / "scripts")\n')
    assert scanner_calls('import subprocess\nsubprocess.run(["git", "ls-files"])\n')
    assert not scanner_calls('def test_x(tmp_path):\n    assert not list(tmp_path.glob("*.tmp"))\n')
    assert not scanner_calls('import ast\nfrom pathlib import Path\nT = ast.parse(Path(__file__).read_text())\n'
                             'for n in ast.walk(T): pass\n')
    assert not scanner_calls('S = "subprocess.run([\'git\', \'ls-files\'])"\n')   # a script written for a fake


def test_every_scanner_declares_what_it_scans():
    missing = []
    for path in _test_modules():
        text = path.read_text(encoding="utf-8-sig")
        calls = scanner_calls(text)
        if calls and not C.prepush_scans(text):
            missing.append(f"{path.relative_to(REPO).as_posix()}:{calls[0][0]} {calls[0][1]}")
    assert not missing, ("these tests list a folder of the repo but declare no PREPUSH_SCANS, so a pre-push never "
                         "selects them for a change in that folder (10be NA2):\n  " + "\n  ".join(missing))


def _folder(pattern: str) -> str:
    """The literal folder a pattern starts in ("" for none): `openfist-service/static/*.html` -> `openfist-service/static/`."""
    head = pattern[:min([pattern.find(c) for c in "*?[" if c in pattern] or [len(pattern)])]
    return head[:head.rfind("/") + 1]


def test_every_declared_folder_is_a_folder_of_the_repo():
    """A suffix pattern may name a kind of file not there yet (`*.bat`: the next one is caught); a folder must exist,
    else a typo (`openfist_service/*.py`) would never select its test."""
    try:
        tracked = repo_git.tracked()
    except RuntimeError:
        pytest.skip("not a git checkout")
    bad = []
    for path in _test_modules():
        for pat in C.prepush_scans(path.read_text(encoding="utf-8-sig")) or ():
            folder = _folder(pat)
            if "\\" in pat or pat.startswith("/") or ".." in pat or (folder and not any(t.startswith(folder) for t in tracked)):
                bad.append(f"{path.relative_to(REPO).as_posix()}: {pat!r}")
    assert not bad, "a pattern whose folder is not in the repo never selects its test (a typo?):\n  " + "\n  ".join(bad)
    assert _folder("openfist-service/static/*.html") == "openfist-service/static/" and _folder("*.bat") == ""
    assert _folder("install.sh") == "" and _folder("*/Dockerfile") == ""


def test_a_change_in_a_scanned_tree_selects_the_scanner(tmp_path):
    repo = _tree(tmp_path)
    (repo / "tests" / "test_scans.py").write_text('PREPUSH_SCANS = ("openfist-service/*.py",)\n')
    (repo / "tests" / "test_any.py").write_text('GLOBS = ("*",)\nPREPUSH_SCANS = GLOBS\n')
    scope = C.prepush_scope(["openfist-service/brand_new.py"], repo)
    assert "tests/test_scans.py" in scope and "tests/test_any.py" in scope
    scope = C.prepush_scope(["scripts/brand_new.py"], repo)
    assert "tests/test_scans.py" not in scope and "tests/test_any.py" in scope
    assert C.prepush_scans("X = 1\n") is None and C.prepush_scans("PREPUSH_SCANS = ()\n") is None


def test_the_two_reds_only_the_release_sync_saw_are_selected_now():
    """c918e6a: a new test file broke the scan of every test file; 8aafa4b: a bootstrap entry broke the scan of every
    tracked .py. Both pushes' scopes now hold the scanner that failed."""
    assert "tests/test_newer_python.py" in C.prepush_scope(["tests/test_loop_units_apart.py"], REPO)
    assert "tests/test_py39_compat.py" in C.prepush_scope(["scripts/brand_new_tool.py"], REPO)
