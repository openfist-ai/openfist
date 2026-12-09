"""The pre-push suite, the host agent and the scripts run on the owner's Windows Python 3.9.

2026-12-08 (11fr): `Path.write_text(..., newline="")` passed every test on the 3.10 VM and errored in the Windows pre-push
suite (the `newline` argument arrived in 3.10), which blocked a push. A 3.10-only SYNTAX fails collection on 3.9 by
itself; a 3.10-only KEYWORD passes collection and fails only where it runs. So every file the 3.9 interpreter can load
is scanned for the runtime-only ones, here, on any Python: file N+1 is in by being in one of these folders.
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


def test_nothing_the_hosts_python_39_loads_uses_a_310_only_keyword():
    hits = []
    for top in TREES:
        for path in sorted((REPO / top).rglob("*.py")):
            if "__pycache__" in path.parts or "node_modules" in path.parts:
                continue
            if "host-files" in path.parts:   # the agent's file sandbox (git-ignored): bench output, his files, not code it loads
                continue
            for line, what in newer_than_39(path.read_text(encoding="utf-8-sig", errors="replace")):
                hits.append(f"{path.relative_to(REPO)}:{line} {what}")
    assert not hits, "Python 3.10+ only, and the host runs 3.9 (use open(path, 'w', newline='') instead): " + "; ".join(hits)


def test_the_scan_sees_what_it_is_for():
    assert newer_than_39('from pathlib import Path\nPath("x").write_text("a", encoding="utf-8", newline="")\n')
    assert newer_than_39("list(zip([1], [2], strict=True))\n")
    assert not newer_than_39('open("x", "w", newline="").write("a")\n')
