"""The pre-push suite, the host agent and the scripts run on the owner's Windows Python 3.9.

2026-12-08 (11fr): `Path.write_text(..., newline="")` passed every test on the 3.10 VM and errored in the Windows pre-push
suite (the `newline` argument arrived in 3.10), which blocked a push. A 3.10-only SYNTAX fails collection on 3.9 by
itself; a 3.10-only KEYWORD passes collection and fails only where it runs. So every file the 3.9 interpreter can load
is scanned for the runtime-only ones, here, on any Python: file N+1 is in by being in one of these folders.

2026-12-10 (11ga PU1b): the suite itself runs on OpenFist's own Python (3.13) now, while the PC's 3.9 is still the
fallback when that one is missing or broken. So what only 3.9 rejects is scanned for here too, where a 3.13 run would
never see it: syntax newer than 3.9, `X | Y` in an annotation Python evaluates, and standard modules 3.9 does not have.
The floor is lifted (PLAN 10bc PU5) once nothing loads on 3.9 any more.

2026-12-12 (PU5 part 1): each top-level tree has its own floor in FLOORS, the oldest Python that still loads it, with
the reason; a tracked .py file in a tree without a floor fails here, and the bootstrap set (what a new machine's own
Python starts: the door, the installer, the client Claude Code's hooks run, and everything they import) keeps 3.9 for
good. Part 1 lifts nothing: it also brought in the trees the old list missed (the image backend runs on the PC's 3.9.6).
"""
import ast
from pathlib import Path
from typing import Dict, Iterator, List, Set, Tuple

import repo_git

REPO = Path(__file__).resolve().parent.parent
TREES = ("tests", "scripts", "host-control-agent", "openfist-service")
Floor = Tuple[int, int]
# top-level tree (or root file) -> (the oldest Python that loads it, why). Lift one only when its reason is gone (PLAN 10bc PU5).
FLOORS: Dict[str, Tuple[Floor, str]] = {
    "host-control-agent": ((3, 9), "the ladder's PC rung (pyruntime.choose) starts the agent on the PC's Python at or above "
                                   "pyruntime.HOST_FLOOR: lift the two together (PU5 part 4)"),
    "scripts": ((3, 9), "the door runs the night's scripts on the ladder's choice, the PC's Python at or above HOST_FLOOR (PU5 part 4)"),
    "openfist-service": ((3, 9), "the launcher's native .venv-service, made from the PC's Python on an older install, until scripts/pyvenvs.py moves it (the night, PU5 part 3); part 4 lifts it"),
    "openfist-runner": ((3, 9), "the launcher's native .venv-runner, made from the PC's Python on an older install, until scripts/pyvenvs.py moves it (the night, PU5 part 3); part 4 lifts it"),
    "image-backend": ((3, 9), "imaged.py runs on .venv-image, made from the PC's Python on an older install, until "
                              "scripts/pyvenvs.py image moves it beside the running one (PU5 part 3b); part 4 lifts it"),
    "openfist-voice": ((3, 9), "the suite imports it, and the door runs the suite on the PC's Python at or above HOST_FLOOR (PU5 part 4)"),
    "openfist_import_stubs.py": ((3, 9), "the suite loads it, at or above HOST_FLOOR (PU5 part 4)"),
    "tests": ((3, 9), "the door runs the suite on the ladder's choice, the PC's Python at or above HOST_FLOOR (PU5 part 4)"),
}
BOOTSTRAP_FLOOR: Floor = (3, 9)
# what a new machine's own Python starts; their local imports join them by themselves
BOOTSTRAP_ENTRIES = ("scripts/pyruntime.py", "scripts/install.py", "host-control-agent/openfist_client.py")
_IMPORT_DIRS = ("scripts", "host-control-agent", "openfist-service")
# call name -> keywords that need Python 3.10 or later
NEWER_KEYWORDS = {"write_text": {"newline"}, "read_text": {"newline"}, "zip": {"strict"}}


def newer_than_39(source: str):
    """(line, what) for each use the 3.9 interpreter would reject at run time (or a match statement, at parse time)."""
    out = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
            bad = NEWER_KEYWORDS.get(name, set()) & {k.arg for k in node.keywords}
            if bad:
                out.append((node.lineno, f"{name}({', '.join(sorted(bad))}=...)"))
        if type(node).__name__ == "Match":
            out.append((node.lineno, "a match statement"))
    return out


NEWER_MODULES = {"tomllib": "3.11"}


def _future_annotations(tree):
    return any(isinstance(n, ast.ImportFrom) and n.module == "__future__" and any(a.name == "annotations" for a in n.names)
               for n in tree.body)


def _evaluated_annotations(tree):
    """Annotations Python evaluates when the def or class runs: every signature, and module- and class-level variables."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = node.args
            for arg in a.posonlyargs + a.args + a.kwonlyargs + [a.vararg, a.kwarg]:
                if arg is not None and arg.annotation is not None:
                    yield arg.annotation
            if node.returns is not None:
                yield node.returns
        if isinstance(node, (ast.Module, ast.ClassDef)):
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign):
                    yield stmt.annotation


def rejected_by_39(source: str):
    """(line, what) for each thing 3.9 itself rejects that a newer interpreter would load without a word."""
    try:
        ast.parse(source, feature_version=(3, 9))
    except SyntaxError as exc:
        return [(exc.lineno or 0, f"syntax newer than 3.9 ({exc.msg})")]
    tree = ast.parse(source)
    out = []
    if not _future_annotations(tree):
        for ann in _evaluated_annotations(tree):
            if any(isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitOr) for n in ast.walk(ann)):
                out.append((ann.lineno, "X | Y in an evaluated annotation (add `from __future__ import annotations` or use Optional/Union)"))
    for node in ast.walk(tree):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else (
            [node.module] if isinstance(node, ast.ImportFrom) and node.module and not node.level else [])
        for name in names:
            if name.split(".")[0] in NEWER_MODULES:
                out.append((node.lineno, f"import {name} (Python {NEWER_MODULES[name.split('.')[0]]})"))
    return out


def _local_imports(source: str) -> Iterator[str]:
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            yield node.module.split(".")[0]


def bootstrap_set(root: Path = REPO) -> Set[str]:
    """The bootstrap entries and every OpenFist module they import, anywhere in them (a module is found by name in the
    folders the entries put on sys.path)."""
    seen: Set[str] = set()
    todo = list(BOOTSTRAP_ENTRIES)
    while todo:
        rel = todo.pop()
        if rel in seen or not (root / rel).is_file():
            continue
        seen.add(rel)
        for name in _local_imports((root / rel).read_text(encoding="utf-8-sig", errors="replace")):
            for folder in _IMPORT_DIRS:
                cand = f"{folder}/{name}.py"
                if (root / cand).is_file():
                    todo.append(cand)
                    break
    return seen


def floor_of(rel: str, boot: Set[str]) -> Floor:
    """The floor a file is held to: its tree's (3.9 for a tree without one, which its own test names), lower in the
    bootstrap set."""
    tree = FLOORS.get(rel.split("/")[0], ((3, 9), ""))[0]
    return min(BOOTSTRAP_FLOOR, tree) if rel in boot else tree


def _loaded_files() -> List[str]:
    return [rel for rel in repo_git.tracked("*.py")
            if "host-files/" not in rel and not rel.startswith(("vendor/", "_to_delete/"))]


def test_every_tree_has_a_floor_with_its_reason():
    missing = sorted({rel.split("/")[0] for rel in _loaded_files()} - set(FLOORS))
    assert not missing, f"a tree without a Python floor (add it to FLOORS with the reason): {missing}"
    assert all(floor >= (3, 9) and why.strip() for floor, why in FLOORS.values())
    assert set(TREES) <= set(FLOORS)


def test_the_bootstrap_set_is_what_a_new_machines_python_starts_and_keeps_39():
    boot = bootstrap_set()
    assert set(BOOTSTRAP_ENTRIES) <= boot, "an entry moved: fix BOOTSTRAP_ENTRIES"
    assert "host-control-agent/quiet_spawn.py" in boot          # pulled in by an import, not listed
    assert BOOTSTRAP_FLOOR == (3, 9)
    assert all(floor_of(rel, boot) == (3, 9) for rel in boot)


def test_the_bootstrap_closure_follows_imports(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "host-control-agent").mkdir()
    (tmp_path / "scripts" / "pyruntime.py").write_text("import helper_a\n", encoding="utf-8")
    (tmp_path / "scripts" / "helper_a.py").write_text("def f():\n    from helper_b import x\n", encoding="utf-8")
    (tmp_path / "host-control-agent" / "helper_b.py").write_text("import os\n", encoding="utf-8")
    (tmp_path / "scripts" / "unrelated.py").write_text("", encoding="utf-8")
    assert bootstrap_set(tmp_path) == {"scripts/pyruntime.py", "scripts/helper_a.py", "host-control-agent/helper_b.py"}


def test_nothing_the_hosts_python_39_loads_uses_a_310_only_keyword():
    """Every tracked file at its tree's floor; at 3.9 that is what 3.9 rejects and the 3.10-only keywords."""
    hits = []
    boot = bootstrap_set()
    for rel in _loaded_files():
        path = REPO / rel
        if not path.is_file():
            continue
        if floor_of(rel, boot) > (3, 9):
            continue   # PU5 part 4 adds the scans for a higher floor when the first tree is lifted
        source = path.read_text(encoding="utf-8-sig", errors="replace")
        for line, what in newer_than_39(source) + rejected_by_39(source):
            hits.append(f"{rel}:{line} {what}")
    assert not hits, "Python 3.10+ only, and the host runs 3.9 (use open(path, 'w', newline='') instead): " + "; ".join(hits)


def test_the_scan_sees_what_it_is_for():
    assert newer_than_39('from pathlib import Path\nPath("x").write_text("a", encoding="utf-8", newline="")\n')
    assert newer_than_39("list(zip([1], [2], strict=True))\n")
    assert not newer_than_39('open("x", "w", newline="").write("a")\n')


def test_the_scan_sees_what_only_39_rejects():
    assert rejected_by_39("match x:\n    case 1:\n        pass\n")
    assert rejected_by_39("def f(x: int | None) -> None:\n    pass\n")
    assert rejected_by_39("class A:\n    x: int | None = None\n")
    assert rejected_by_39("import tomllib\n")
    assert not rejected_by_39("from __future__ import annotations\ndef f(x: int | None) -> None:\n    pass\n")
    assert not rejected_by_39("def f():\n    y: int | None = None\n    return y\n")   # a local's annotation is never evaluated
    assert not rejected_by_39("def f(x: 'int | None'):\n    pass\n")
