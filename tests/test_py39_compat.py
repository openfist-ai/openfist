"""The pre-push suite, the host agent and the scripts run on the owner's Windows Python 3.9.

2026-12-08 (11fr): `Path.write_text(..., newline="")` passed every test on the 3.10 VM and errored in the Windows pre-push
suite (the `newline` argument arrived in 3.10), which blocked a push. A 3.10-only SYNTAX fails collection on 3.9 by
itself; a 3.10-only KEYWORD passes collection and fails only where it runs. So every file the 3.9 interpreter can load
is scanned for the runtime-only ones, here, on any Python: file N+1 is in by being in one of these folders.

2026-12-10 (11ga PU1b): the suite itself runs on OpenFist's own Python (3.13) now, while the PC's 3.9 is still the
fallback when that one is missing or broken. So what only 3.9 rejects is scanned for here too, where a 3.13 run would
never see it: syntax newer than 3.9, `X | Y` in an annotation Python evaluates, and standard modules 3.9 does not have.
The floor is lifted (PLAN 10bc PU5) once nothing loads on 3.9 any more.
"""
import ast
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TREES = ("tests", "scripts", "host-control-agent", "openfist-service")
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


def test_nothing_the_hosts_python_39_loads_uses_a_310_only_keyword():
    hits = []
    for top in TREES:
        for path in sorted((REPO / top).rglob("*.py")):
            if "__pycache__" in path.parts or "node_modules" in path.parts:
                continue
            if "host-files" in path.parts:   # the agent's file sandbox (git-ignored): bench output, his files, not code it loads
                continue
            source = path.read_text(encoding="utf-8-sig", errors="replace")
            for line, what in newer_than_39(source) + rejected_by_39(source):
                hits.append(f"{path.relative_to(REPO)}:{line} {what}")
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
