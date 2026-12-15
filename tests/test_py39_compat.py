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

2026-12-12 (PU5 part 4, the lift): each floor is what loads the tree now. The agent, the door's scripts and the suite run
on the ladder's choice (OpenFist's own Python 3.13; the PC's only at or above pyruntime.HOST_FLOOR, held equal to
theirs by tests/test_pu5_ladder.py); the service, the runner and the voice on their images' Python (3.11; the native
venvs moved onto OpenFist's own, PU5 part 3a, and since part 4b the launcher and the installer never keep or make one
below it); the image backend stays 3.9 while its start script can still make its
venv from an old PC Python. What an image loads by path from a folder mounted into it (LOADED_BY_PATH) is held to the
image's floor too. So every file is scanned at its own floor for what only a newer Python has: syntax, keywords,
standard names and modules, and 3.12's f-strings (a 3.11 image is the case the suite on 3.13 would never see).
"""
import ast
import io
import re
import sys
import tokenize
from pathlib import Path
from typing import Dict, Iterator, List, Set, Tuple

import pytest

import repo_git

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("*.py", "*.ps1", "*.psm1", "*.sh", "*.bat", "*.cmd", "scripts/git-hooks/*")

REPO = Path(__file__).resolve().parent.parent
TREES = ("tests", "scripts", "host-control-agent", "openfist-service")
Floor = Tuple[int, int]
# top-level tree (or root file) -> (the oldest Python that loads it, why). A floor moves only with what loads the tree
# (PLAN 10bc PU5); test_no_floor_is_above_the_python_that_loads_its_tree holds each at or below its loader.
FLOORS: Dict[str, Tuple[Floor, str]] = {
    "host-control-agent": ((3, 13), "the agent starts on the ladder's choice (pyruntime.choose): OpenFist's own Python, the "
                                    "PC's only at or above pyruntime.HOST_FLOOR, lifted together; openfist_client.py and "
                                    "its imports are the bootstrap set (PU5 part 4)"),
    "scripts": ((3, 13), "the door runs the night's scripts on the ladder's choice; the bootstrap set keeps 3.9, and "
                         "LOADED_BY_PATH holds what an image loads from here (PU5 part 4)"),
    "openfist-service": ((3, 11), "the image's Python (its Dockerfile's FROM); the native .venv-service is never kept or "
                                  "made below it: start-stack's ensure_native_venv / Ensure-NativeVenv and install.py's "
                                  "new_venv_base(floor=NATIVE_FLOOR) make one below it again (PU5 part 4b; "
                                  "tests/test_pu5_native_floor.py holds the three equal to this)"),
    "openfist-runner": ((3, 11), "the image's Python; the native .venv-runner as the service's (PU5 part 4b)"),
    "image-backend": ((3, 12), "the installer and start-image-backend.ps1 make .venv-image only on OpenFist's own Python of "
                               "install.IMAGE_MINOR, never the PC's; one on another minor (an install older than PU5 part "
                               "3b) is started as it is with a warning naming `scripts/pyvenvs.py image`, which moves it "
                               "(it needs the card) (PU5 part 4c; tests/test_pu5_image_floor.py holds the three equal)"),
    "openfist-voice": ((3, 11), "the voice image's Python (its Dockerfile's FROM); the suite imports it too"),
    "openfist_import_stubs.py": ((3, 13), "the suite loads it, on the ladder's choice (PU5 part 4)"),
    "tests": ((3, 13), "the door runs the suite on the ladder's choice (OpenFist's own Python); the queue's VM runs it on "
                       "a matching Python from uv (PU5 part 4)"),
}
BOOTSTRAP_FLOOR: Floor = (3, 9)
# what a new machine's own Python starts; their local imports join them by themselves
# (PU5 part 4: and what a start script, a git hook or a task runs on a Python the ladder did not choose:
# test_what_a_shell_script_starts_outside_the_door_is_held_to_the_python_that_starts_it finds them)
BOOTSTRAP_ENTRIES = ("scripts/pyruntime.py", "scripts/install.py", "host-control-agent/openfist_client.py",
                     "scripts/which-build.py",       # start-stack's: .venv-service's Python, else the PC's
                     "scripts/browser-address.py",   # start-stack's: the same
                     "scripts/macos_services.py",    # install-services.sh: the Mac's python3 (3.9 on a new Mac)
                     "scripts/release/sync.py")      # `--install` by hand; the hourly task runs the Python that installed it
# The release export always drops this folder (scripts/release/export.py's SELF_DIR), so the clean repo's own suite (the
# release sync's --verify) has none of it: an entry under it is required only where the folder is (found 2026-12-13:
# 8aafa4b and ccafc68 were not published, this test red in the snapshot on scripts/release/sync.py).
EXPORT_DROPS = "scripts/release/"
_IMPORT_DIRS = ("scripts", "host-control-agent", "openfist-service")
IMAGE_TREES = ("openfist-service", "openfist-runner", "openfist-voice")
# PU5 part 4: an image's file -> what it loads by path from a folder docker-compose.yml mounts into it. Each is held to
# the image's floor as well as its own tree's; a new loader in an image fails test_what_an_image_loads_by_path_...
LOADED_BY_PATH: Dict[str, Tuple[str, ...]] = {
    "openfist-service/skill_gate.py": ("scripts/bench/task_gen.py",),   # bench_goals; ./scripts:/app/scripts:ro
}
_LOADS_BY_PATH = re.compile(r"spec_from_file_location|run_path\(|SourceFileLoader|sys\.path\.(?:insert|append)")
# PU5 part 4: a .py file a start script, a git hook or a task script runs outside the door (`scripts/pyruntime.py run`,
# which runs it on the ladder's choice, at or above pyruntime.HOST_FLOOR) runs on whatever Python that line names. It is
# in the bootstrap set (a PC's own Python starts it: 3.9 for good) or here, with the Python that starts it: "ladder" (the
# start script's own walk of pyruntime.choose) or the tree whose venv it is (that tree's floor is that venv's Python).
STARTED_ON: Dict[str, str] = {
    "host-control-agent/host_control_main.py": "ladder",      # start-host-control's $py / ${PY}: the ladder's choice
    "image-backend/imaged.py": "image-backend",               # start-image-backend.ps1's .venv-image
    "openfist-service/openfist_main.py": "openfist-service",  # start-stack's native .venv-service
    "openfist-runner/runner_main.py": "openfist-runner",      # start-stack's native .venv-runner
}
SHELL_SUFFIXES = (".ps1", ".psm1", ".sh", ".bat", ".cmd")
_DOOR = re.compile(r"pyruntime\.py[\"')]*\s+run\b")
_PY_NAMED = re.compile(r"((?:[A-Za-z0-9_.$-]+[\\/])*[A-Za-z0-9_-]+\.py)\b")

# What only a newer Python has, by the version it arrived in (best effort: the ones this code base has met or is
# likely to; the syntax itself is ast.parse's feature_version).
# call name -> keyword -> version
NEWER_KEYWORDS: Dict[str, Dict[str, Floor]] = {
    "write_text": {"newline": (3, 10)}, "read_text": {"newline": (3, 13)}, "zip": {"strict": (3, 10)},
    "dataclass": {"slots": (3, 10), "kw_only": (3, 10)},
    "rmtree": {"onexc": (3, 12)}, "glob": {"case_sensitive": (3, 12)}, "rglob": {"case_sensitive": (3, 12)},
    "TemporaryDirectory": {"delete": (3, 12)}, "NamedTemporaryFile": {"delete_on_close": (3, 12)},
}
NEWER_MODULES: Dict[str, Floor] = {"tomllib": (3, 11)}
# (module, name) used as `module.name` or `from module import name` -> version
NEWER_NAMES: Dict[Tuple[str, str], Floor] = {
    ("itertools", "pairwise"): (3, 10), ("typing", "TypeAlias"): (3, 10), ("typing", "ParamSpec"): (3, 10),
    ("typing", "TypeGuard"): (3, 10), ("typing", "Concatenate"): (3, 10),
    ("datetime", "UTC"): (3, 11), ("enum", "StrEnum"): (3, 11), ("typing", "Self"): (3, 11), ("typing", "Never"): (3, 11),
    ("typing", "LiteralString"): (3, 11), ("typing", "assert_never"): (3, 11), ("typing", "NotRequired"): (3, 11),
    ("typing", "Required"): (3, 11), ("asyncio", "TaskGroup"): (3, 11), ("asyncio", "timeout"): (3, 11),
    ("contextlib", "chdir"): (3, 11), ("hashlib", "file_digest"): (3, 11),
    ("itertools", "batched"): (3, 12), ("typing", "override"): (3, 12),
    ("copy", "replace"): (3, 13), ("warnings", "deprecated"): (3, 13), ("typing", "TypeIs"): (3, 13),
    ("typing", "ReadOnly"): (3, 13),
}


def _v(floor: Floor) -> str:
    return "%d.%d" % floor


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


def _quote(token: str) -> str:
    body = token.lstrip("rRbBuUfF")
    return body[:3] if body[:3] in ('"""', "\'\'\'") else body[:1]


def _fstrings_newer(source: str) -> List[Tuple[int, str]]:
    """3.12's f-strings (PEP 701): inside the braces, a string in a quote of an f-string around it, a backslash or a
    comment. Before 3.12 the tokenizer reads an f-string whole and such code does not parse (the syntax check says it);
    from 3.12 it parses, so the tokens are read here."""
    if not hasattr(tokenize, "FSTRING_START"):
        return []
    out: List[Tuple[int, str]] = []
    around: List[str] = []
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, SyntaxError):
        return []
    for tok in tokens:
        kind = tok.type
        if kind == tokenize.FSTRING_END and around:
            around.pop()
            continue
        if not around or kind not in (tokenize.STRING, tokenize.FSTRING_START, tokenize.COMMENT):
            if kind == tokenize.FSTRING_START:
                around.append(_quote(tok.string))
            continue
        if kind == tokenize.COMMENT:
            out.append((tok.start[0], "a comment inside an f-string's braces"))
        else:
            q = _quote(tok.string)
            if q in around or (len(q) == 1 and q in [a[:1] for a in around if len(a) == 1]):
                out.append((tok.start[0], "a quote of the f-string's own kind inside its braces"))
            elif kind == tokenize.STRING and "\\" in tok.string:
                out.append((tok.start[0], "a backslash inside an f-string's braces"))
        if kind == tokenize.FSTRING_START:
            around.append(_quote(tok.string))
    return out


def newer_than(source: str, floor: Floor) -> List[Tuple[int, str]]:
    """(line, what) for each thing in `source` that only a Python newer than `floor` has: `floor` refuses it at parse
    time or fails on it where it runs."""
    try:
        ast.parse(source, feature_version=floor)
    except SyntaxError as exc:
        return [(exc.lineno or 0, f"syntax newer than {_v(floor)} ({exc.msg})")]
    tree = ast.parse(source)
    out: List[Tuple[int, str]] = []

    def newer(line: int, what: str, since: Floor) -> None:
        if since > floor:
            out.append((line, f"{what} (Python {_v(since)})"))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
            for kw in node.keywords:
                since = NEWER_KEYWORDS.get(name, {}).get(kw.arg or "")
                if since:
                    newer(node.lineno, f"{name}({kw.arg}=...)", since)
        elif isinstance(node, ast.Import):
            for a in node.names:
                since = NEWER_MODULES.get(a.name.split(".")[0])
                if since:
                    newer(node.lineno, f"import {a.name}", since)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            since = NEWER_MODULES.get(node.module.split(".")[0])
            if since:
                newer(node.lineno, f"import {node.module}", since)
            for a in node.names:
                since = NEWER_NAMES.get((node.module, a.name))
                if since:
                    newer(node.lineno, f"from {node.module} import {a.name}", since)
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            since = NEWER_NAMES.get((node.value.id, node.attr))
            if since:
                newer(node.lineno, f"{node.value.id}.{node.attr}", since)
        elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Tuple) \
                and any(isinstance(e, ast.Starred) for e in node.slice.elts):
            newer(node.lineno, "a star inside an index", (3, 11))
    if floor < (3, 10) and not _future_annotations(tree):
        for ann in _evaluated_annotations(tree):
            if any(isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitOr) for n in ast.walk(ann)):
                out.append((ann.lineno, "X | Y in an evaluated annotation (Python 3.10; add `from __future__ import "
                                        "annotations` or use Optional/Union)"))
    if floor < (3, 12):
        for line, what in _fstrings_newer(source):
            newer(line, what, (3, 12))
    return sorted(set(out))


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
    """The floor a file is held to: its tree's (3.9 for a tree without one, which its own test names), the floor of an
    image that loads it by path when lower, and 3.9 in the bootstrap set."""
    floor = FLOORS.get(rel.split("/")[0], ((3, 9), ""))[0]
    for loader, targets in LOADED_BY_PATH.items():
        if rel in targets:
            floor = min(floor, FLOORS[loader.split("/")[0]][0])
    return min(BOOTSTRAP_FLOOR, floor) if rel in boot else floor


def _loaded_files() -> List[str]:
    return [rel for rel in repo_git.tracked("*.py")
            if "host-files/" not in rel and not rel.startswith(("vendor/", "_to_delete/"))]


def _source(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8-sig", errors="replace")


def _constant(rel: str, name: str):
    """A module-level constant of a file, read without importing it."""
    for node in ast.parse(_source(rel)).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{rel} has no {name}")


def _minor(text: str) -> Floor:
    major, minor = str(text).split(".")[:2]
    return int(major), int(minor)


def test_every_tree_has_a_floor_with_its_reason():
    missing = sorted({rel.split("/")[0] for rel in _loaded_files()} - set(FLOORS))
    assert not missing, f"a tree without a Python floor (add it to FLOORS with the reason): {missing}"
    assert all(floor >= (3, 9) and why.strip() for floor, why in FLOORS.values())
    assert set(TREES) <= set(FLOORS)


def test_no_floor_is_above_the_python_that_loads_its_tree():
    """PU5 part 4: the floor is the oldest Python that loads the tree, so never above it: the trees the ladder starts at
    OpenFist's own minor, an image's at its Dockerfile's, the image backend's at its venv's minor. Every tree is one of
    them (a tree nothing names here is a tree whose Python nobody checked)."""
    managed = _minor(_constant("scripts/pyruntime.py", "MINOR"))
    host_trees = set(_constant("scripts/pyruntime.py", "HOST_TREES"))
    for tree in host_trees:
        assert FLOORS[tree][0] <= managed, f"{tree}: above OpenFist's own Python ({_v(managed)})"
    for tree in IMAGE_TREES:
        found = re.search(r"^FROM python:(\d+\.\d+)", (REPO / tree / "Dockerfile").read_text(encoding="utf-8"), re.M)
        assert found, f"{tree}/Dockerfile: no python base"
        assert FLOORS[tree][0] <= _minor(found.group(1)), f"{tree}: above its image's Python ({found.group(1)})"
    assert FLOORS["image-backend"][0] <= _minor(_constant("scripts/install.py", "IMAGE_MINOR"))
    assert set(FLOORS) == host_trees | set(IMAGE_TREES) | {"image-backend"}


def test_the_bootstrap_set_is_what_a_new_machines_python_starts_and_keeps_39():
    boot = bootstrap_set()
    shipped = (REPO / EXPORT_DROPS).is_dir()
    want = {e for e in BOOTSTRAP_ENTRIES if shipped or not e.startswith(EXPORT_DROPS)}
    assert want <= boot, "an entry moved: fix BOOTSTRAP_ENTRIES"
    assert "host-control-agent/quiet_spawn.py" in boot          # pulled in by an import, not listed
    assert BOOTSTRAP_FLOOR == (3, 9)
    assert all(floor_of(rel, boot) == (3, 9) for rel in boot)


def test_the_folder_the_export_drops_is_the_export_tools_own():
    """EXPORT_DROPS is export.py's SELF_DIR, read where the export tool is (the private repo); the clean repo has neither."""
    tool = REPO / EXPORT_DROPS / "export.py"
    if not tool.is_file():
        pytest.skip("the clean repo: the export dropped its own folder")
    assert _constant(EXPORT_DROPS + "export.py", "SELF_DIR") == EXPORT_DROPS
    assert any(e.startswith(EXPORT_DROPS) for e in BOOTSTRAP_ENTRIES), "nothing under it is an entry any more: drop the rule"


def test_the_bootstrap_closure_follows_imports(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "host-control-agent").mkdir()
    (tmp_path / "scripts" / "pyruntime.py").write_text("import helper_a\n", encoding="utf-8")
    (tmp_path / "scripts" / "helper_a.py").write_text("def f():\n    from helper_b import x\n", encoding="utf-8")
    (tmp_path / "host-control-agent" / "helper_b.py").write_text("import os\n", encoding="utf-8")
    (tmp_path / "scripts" / "unrelated.py").write_text("", encoding="utf-8")
    assert bootstrap_set(tmp_path) == {"scripts/pyruntime.py", "scripts/helper_a.py", "host-control-agent/helper_b.py"}


def test_what_an_image_loads_by_path_is_named_and_held_to_the_images_floor():
    sites = {rel for rel in _loaded_files() if rel.split("/")[0] in IMAGE_TREES and (REPO / rel).is_file()
             and _LOADS_BY_PATH.search(_source(rel))}
    assert sites == set(LOADED_BY_PATH), \
        "an image's code loads a file by path: name what it loads in LOADED_BY_PATH, so it is held to the image's floor"
    boot = bootstrap_set()
    for loader, targets in LOADED_BY_PATH.items():
        for target in targets:
            assert (REPO / target).is_file(), target
            assert floor_of(target, boot) <= FLOORS[loader.split("/")[0]][0]
            local = {Path(r).stem for r in _loaded_files()} & set(_local_imports(_source(target)))
            assert not local, f"{target} imports {sorted(local)}: hold them to the image's floor too"


def _shell_files() -> List[str]:
    return [rel for rel in repo_git.tracked() if rel.endswith(SHELL_SUFFIXES) or rel.startswith("scripts/git-hooks/")]


def _door_holders(text: str) -> List[str]:
    """Names that hold the door in a script: `function Py { ... pyruntime.py run ... }`, `$own = "...pyruntime.py run"`,
    `own="scripts/pyruntime.py run"`. A line that uses one runs through the door."""
    names = re.findall(r"function\s+([\w-]+)\s*\{[^\n]*pyruntime\.py[\"']?\s+run", text)
    names += ["$" + n for n in re.findall(r"(?:^|[\s;&|])\$?(\w+)\s*=\s*[\"'][^\"'\n]*pyruntime\.py\s+run", text, re.M)]
    return names


def _uses(line: str, holder: str) -> bool:
    if holder.startswith("$"):
        return re.search(r"\$\{?%s\b" % re.escape(holder[1:]), line) is not None
    return re.search(r"(?<![\w$-])%s\s+[@(\"'$\w-]" % re.escape(holder), line) is not None


def started_outside_the_door(rel: str, text: str, py_files: List[str]) -> List[Tuple[int, str]]:
    """(line, file) for each tracked .py file a shell script names outside the door (comments and block comments
    skipped; a name is matched to the tracked file whose path ends with it). `-m pytest` names the suite."""
    holders = _door_holders(text)
    out: List[Tuple[int, str]] = []
    in_block = False
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if in_block or line.startswith("<#"):
            in_block = "#>" not in line
            continue
        if not line or line.startswith(("#", "::")) or line.upper().startswith("REM "):
            continue
        if _DOOR.search(line) or any(_uses(line, h) for h in holders):
            continue
        if re.search(r"-m\s+pytest\b", line):
            out.append((n, "tests"))
        for name in _PY_NAMED.findall(line):
            parts = name.replace("\\", "/").split("/")
            for k in range(len(parts)):
                tail = "/".join(parts[k:])
                hits = [p for p in py_files if p == tail or p.endswith("/" + tail)]
                if hits:
                    out.extend((n, h) for h in hits)
                    break
    return out


def test_what_a_shell_script_starts_outside_the_door_is_held_to_the_python_that_starts_it():
    """PU5 part 4: the floors lifted to 3.13 hold only where the door or the ladder starts the code. A start script that
    runs a file on the PC's own Python, or on a venv, names that file here (STARTED_ON) or keeps it in the bootstrap set,
    and the suite never runs outside the door (the pre-push hook, test-all.ps1)."""
    boot = bootstrap_set()
    py_files = _loaded_files()
    ladder = tuple(_constant("scripts/pyruntime.py", "HOST_FLOOR"))
    bad, seen = [], set()
    for rel in _shell_files():
        if not (REPO / rel).is_file():
            continue
        for line, target in started_outside_the_door(rel, _source(rel), py_files):
            seen.add(target)
            if target == "tests" or (target not in boot and target not in STARTED_ON):
                bad.append(f"{rel}:{line} {target}")
                continue
            if target in STARTED_ON:
                python = STARTED_ON[target]
                limit = ladder if python == "ladder" else FLOORS[python][0]
                if floor_of(target, boot) > limit:
                    bad.append(f"{rel}:{line} {target} (its floor {_v(floor_of(target, boot))}, started on {python} at {_v(limit)})")
    assert not bad, ("run outside the door (python -B scripts/pyruntime.py run ...), on a Python whose floor its code is "
                     "not held to: route it through the door, or name it in BOOTSTRAP_ENTRIES / STARTED_ON: " + "; ".join(bad))
    assert set(STARTED_ON) <= seen, "a STARTED_ON entry no script starts any more: drop it"
    assert {"scripts/which-build.py", "host-control-agent/host_control_main.py"} <= seen, "the scan sees the start scripts"


def test_the_shell_scan_sees_the_door_and_what_bypasses_it():
    files = ["scripts/a.py", "scripts/bench/run_bench.py", "host-control-agent/b.py"]
    sh = ('[ -f scripts/pyruntime.py ] && own="scripts/pyruntime.py run"\n"$py" -B $own scripts/a.py\npython -B scripts/a.py\n# python scripts/a.py\n'
          'python -m pytest tests\n')
    assert started_outside_the_door("x.sh", sh, files) == [(3, "scripts/a.py"), (5, "tests")]
    ps1 = ('function Py { param([string[]]$A) & python -B "scripts\\pyruntime.py" run @A }\n'
           'Py @("scripts\\bench\\run_bench.py", "--x")\n& $py scripts\\bench\\run_bench.py --compare\n'
           '<#\n& $py b.py\n#>\n& $py (Join-Path $here "b.py")\n'
           '& python -B "scripts\\pyruntime.py" run "scripts\\a.py"\n')
    assert started_outside_the_door("x.ps1", ps1, files) == [(3, "scripts/bench/run_bench.py"), (7, "host-control-agent/b.py")]


def test_every_file_uses_only_what_its_floor_has():
    """Every tracked file at its own floor: what that Python rejects at parse time or fails on where it runs."""
    hits = []
    boot = bootstrap_set()
    for rel in _loaded_files():
        if not (REPO / rel).is_file():
            continue
        floor = floor_of(rel, boot)
        for line, what in newer_than(_source(rel), floor):
            hits.append(f"{rel}:{line} {what}, its floor {_v(floor)}")
    assert not hits, ("newer than the oldest Python that loads the file (FLOORS; for write_text's newline use "
                      "open(path, 'w', newline='')): " + "; ".join(hits))


def test_the_scan_sees_what_it_is_for_at_39():
    nine = (3, 9)
    assert newer_than('from pathlib import Path\nPath("x").write_text("a", encoding="utf-8", newline="")\n', nine)
    assert newer_than("list(zip([1], [2], strict=True))\n", nine)
    assert not newer_than('open("x", "w", newline="").write("a")\n', nine)
    assert newer_than("match x:\n    case 1:\n        pass\n", nine)
    assert newer_than("def f(x: int | None) -> None:\n    pass\n", nine)
    assert newer_than("class A:\n    x: int | None = None\n", nine)
    assert newer_than("import tomllib\n", nine)
    assert not newer_than("from __future__ import annotations\ndef f(x: int | None) -> None:\n    pass\n", nine)
    assert not newer_than("def f():\n    y: int | None = None\n    return y\n", nine)   # a local's annotation is never evaluated
    assert not newer_than("def f(x: 'int | None'):\n    pass\n", nine)


def test_the_scan_sees_what_a_311_image_would_fail_on():
    """The service, the runner and the voice run on 3.11 in their images while the suite runs on 3.13."""
    img = (3, 11)
    assert newer_than("type X = int\n", img) and not newer_than("type X = int\n", (3, 12))
    assert newer_than("def f[T](x: T) -> T:\n    return x\n", img)
    assert newer_than("from itertools import batched\n", img) and not newer_than("from itertools import batched\n", (3, 12))
    assert newer_than("import itertools\nitertools.batched([1], 2)\n", img)
    assert newer_than("import typing\nmark = typing.override\n", img)
    assert newer_than('from pathlib import Path\nPath("x").read_text(newline="")\n', img)
    assert not newer_than('from pathlib import Path\nPath("x").read_text(newline="")\n', (3, 13))
    assert newer_than("import shutil\nshutil.rmtree('x', onexc=print)\n", img)
    assert not newer_than("import tomllib\nfrom datetime import UTC\nimport asyncio\nasyncio.timeout(1)\n", img)
    assert newer_than("try:\n    pass\nexcept* ValueError:\n    pass\n", (3, 10))
    assert not newer_than("def f(x: int | None) -> None:\n    pass\n", img)


@pytest.mark.skipif(sys.version_info < (3, 12), reason="3.12's f-strings parse only from 3.12; before it the syntax check says it")
def test_the_scan_sees_312_f_strings():
    img = (3, 11)
    same_quote = 'd = {}\nx = f"{d["a"]}"\n'
    backslash = "a = []\nx = f\"{'\\\\n'.join(a)}\"\n"
    comment = 'x = f"""{1 # one\n}"""\n'
    for src in (same_quote, backslash, comment):
        assert newer_than(src, img), src
        assert not newer_than(src, (3, 12)), src
    assert not newer_than("d = {}\nx = f\"{d['a']}\"\n", img)
    assert not newer_than('d = {}\nx = f"""{d["a"]}"""\n', img)   # a single quote inside a triple-quoted one is 3.6's
    assert not newer_than("x = f\"a\\n{1}\\t\"\n", img)              # a backslash outside the braces
    assert not newer_than("x = f\"{f'{1}'}\"\n", img)                # another kind of quote, nested
