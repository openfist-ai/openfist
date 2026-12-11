"""11ga PU1 (PLAN 10bc): OpenFist's own Python -- scripts/pyruntime.py and the start scripts that read its pointers.

Every test runs on fakes in a temporary folder: no download, no uv, the PC's own Python never touched.
"""
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import pyruntime  # noqa: E402

VERSION = "3.13.9"


class FakeRun:
    """Records each command; makes the files uv would make; can fail one step."""

    def __init__(self, root, fail=None, missing="", imports_ok=True, version=VERSION, interpreter=None):
        self.root, self.fail, self.missing, self.imports_ok, self.version = root, fail, missing, imports_ok, version
        self.interpreter = interpreter or str(root / "python" / "cpython-3.13" / ("python.exe" if os.name == "nt" else "bin/python3"))
        self.calls = []

    def __call__(self, cmd, **kw):
        cmd = [str(c) for c in cmd]
        self.calls.append((cmd, kw))
        joined = " ".join(cmd)
        ok = SimpleNamespace(returncode=0, stdout="", stderr="")
        if self.fail and self.fail in joined:
            return SimpleNamespace(returncode=1, stdout="", stderr="boom: " + self.fail)
        if cmd[1:3] == ["python", "install"]:
            Path(self.interpreter).parent.mkdir(parents=True, exist_ok=True)
            Path(self.interpreter).write_text("")
        if cmd[1:3] == ["python", "find"]:
            return SimpleNamespace(returncode=0, stdout=self.interpreter + "\n", stderr="")
        if "sys.version_info" in joined:
            return SimpleNamespace(returncode=0, stdout=self.version + "\n", stderr="")
        if cmd[1:2] == ["venv"]:
            py = pyruntime.env_python(Path(cmd[-1]))
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text("")
        if "deps_check.py" in joined:
            return SimpleNamespace(returncode=1 if self.missing else 0, stdout=self.missing, stderr="")
        if pyruntime.IMPORT_CHECK in cmd:
            return SimpleNamespace(returncode=0 if self.imports_ok else 1, stdout="", stderr="" if self.imports_ok else "No module named x")
        return ok


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(pyruntime, "find_uv", lambda r=None: "uv")
    return tmp_path / ".openfist-python"


def test_build_gets_the_interpreter_and_an_environment_and_names_it_for_staging_only(root, monkeypatch, tmp_path):
    monkeypatch.setattr(pyruntime, "LOCKS_DIR", tmp_path / "no-locks")   # the requirements as written: see test_pu3_locks
    run = FakeRun(root)
    out = pyruntime.build(root, run)
    assert out["packages"] == "the requirements as written (no lock for 3.13)"
    assert out["state"] == "built" and out["env"] == "host-" + VERSION, out
    steps = [c for c, _ in run.calls]
    assert steps[0][:4] == ["uv", "python", "list", "3.13"], "PU2: uv's own list first, for the egress line's host"
    assert steps[1] == ["uv", "python", "install", "3.13"]
    venv = next(c for c in steps if c[1:2] == ["venv"])
    assert "--seed" in venv, "pip in the environment: the start scripts install what a later requirement adds"
    pip = next(c for c in steps if c[1:3] == ["pip", "install"])
    assert pip[3:5] == ["--python", str(pyruntime.env_python(root / "envs" / ("host-" + VERSION)))]
    assert "fastapi==0.116.1" in pip and "pytest>=7.0" in pip
    # PU1b: the suite's packages too (the service's and the runner's), each requirement once
    assert "python-multipart>=0.0.9" in pip and "python-docx>=1.1" in pip and len(pip) == len(set(pip))
    assert ("uiautomation" in " ".join(pip)) == (os.name == "nt")
    for cmd, kw in run.calls:   # uv only ever uses its own Pythons and this folder, and puts nothing outside it (PU2)
        if cmd[0] == "uv":
            assert kw["env"]["UV_PYTHON_INSTALL_DIR"] == str(root / "python") and kw["env"]["UV_PYTHON_PREFERENCE"] == "only-managed"
            assert "VIRTUAL_ENV" not in kw["env"]
            assert kw["env"]["UV_PYTHON_INSTALL_BIN"] == "0" and kw["env"]["UV_PYTHON_INSTALL_REGISTRY"] == "0"
    assert not any(c[0] == sys.executable for c in steps), "the PC's own Python is never installed into"
    assert (root / "staging-python.txt").read_text().strip() == out["python"]
    assert not (root / "agent-python.txt").exists(), "production moves only on activate"
    rec = pyruntime.load(root)
    assert rec["candidate"] == out["env"] and rec.get("active") is None and rec["envs"][out["env"]]["check"]["ok"]


def test_every_download_host_is_in_the_egress_log_before_the_first_download(root):
    seen = []

    def run(cmd, **kw):
        hosts = [json.loads(x)["host"] for x in (root / "egress.jsonl").read_text().splitlines()] if (root / "egress.jsonl").exists() else []
        seen.append((hosts, [str(c) for c in cmd]))
        return FakeRun(root)(cmd, **kw)

    pyruntime.build(root, run)
    install = next(h for h, c in seen if c[1:3] == ["python", "install"])
    pip = next(h for h, c in seen if c[1:3] == ["pip", "install"])
    assert install == list(pyruntime.PACKAGE_HOSTS) + ["github.com"], "the build's host (uv's list names none here) first"
    assert set(pyruntime.PACKAGE_HOSTS) <= set(pip)
    lines = [json.loads(x) for x in (root / "egress.jsonl").read_text().splitlines()]
    assert all(x["opt_in"] == "python:runtime" and x["credentials"] is False and "11ga" in x["reason"] for x in lines)


def test_no_uv_on_the_pc_puts_uv_in_its_own_folder_after_an_egress_line(tmp_path, monkeypatch):
    root = tmp_path / ".openfist-python"
    found = iter([None, "uv"])
    monkeypatch.setattr(pyruntime, "find_uv", lambda r=None: next(found))
    run = FakeRun(root)
    assert pyruntime.build(root, run)["state"] == "built"
    first = run.calls[0][0]
    assert first[1:4] == ["-m", "pip", "install"] and first[first.index("--target") + 1] == str(root / "tools")
    assert json.loads((root / "egress.jsonl").read_text().splitlines()[0])["host"] == "pypi.org"


def test_interpreter_alone_gets_a_minor_in_its_folder_after_one_egress_line(root):
    """PU1c: the one way OpenFist gets an interpreter of its own; the installer makes the image venv from it."""
    seen = []
    fake = FakeRun(root, version="3.12.11")

    def run(cmd, **kw):
        seen.append(((root / "egress.jsonl").read_text().count("\n") if (root / "egress.jsonl").exists() else 0, list(cmd)))
        return fake(cmd, **kw)

    out = pyruntime.interpreter(root, run, minor="3.12")
    assert out["state"] == "ready" and out["version"] == "3.12.11" and out["interpreter"] == Path(fake.interpreter).as_posix()
    assert seen[0][0] == 0 and seen[0][1][:4] == ["uv", "python", "list", "3.12"], "uv's own list names the host, no download"
    assert seen[1] == (1, ["uv", "python", "install", "3.12"]), "the download host is written down before the download"
    line = json.loads((root / "egress.jsonl").read_text().splitlines()[0])
    assert line["host"] == "github.com" and line["opt_in"] == "python:runtime" and line["credentials"] is False
    assert not (root / "envs").exists() and not (root / "staging-python.txt").exists(), "no environment, no pointer"
    assert pyruntime.load(root).get("active") is None


def test_interpreter_refuses_one_outside_its_folder_or_of_another_minor(root, tmp_path):
    out = pyruntime.interpreter(root, FakeRun(root, interpreter=str(tmp_path / "elsewhere" / "python.exe")), minor="3.12")
    assert out["state"] == "failed" and "its own Python" in out["why"]
    out = pyruntime.interpreter(root, FakeRun(root, version="3.13.9"), minor="3.12")
    assert out["state"] == "failed" and "not 3.12.x" in out["why"]


def test_build_gets_its_interpreter_through_the_one_door():
    src = (REPO / "scripts" / "pyruntime.py").read_text(encoding="utf-8")
    body = src[src.index("def build("):src.index("def activate(")]
    assert "interpreter(root, run, minor" in body and '"python", "install"' not in body, \
        "build asks interpreter() for its Python; uv's install and find live in one place"


@pytest.mark.parametrize("fail", ["python install", "venv", "pip install"])
def test_a_failed_step_names_itself_and_moves_no_pointer(root, fail):
    out = pyruntime.build(root, FakeRun(root, fail=fail))
    assert out["state"] == "failed" and "boom" in out["why"]
    assert not (root / "staging-python.txt").exists() and not (root / "agent-python.txt").exists()


def test_a_python_outside_its_folder_is_refused(root, tmp_path):
    out = pyruntime.build(root, FakeRun(root, interpreter=str(tmp_path / "elsewhere" / "python.exe")))
    assert out["state"] == "failed" and "its own Python" in out["why"]


def test_a_check_that_finds_something_missing_is_not_a_candidate(root):
    out = pyruntime.build(root, FakeRun(root, missing="pypdf>=4.0\n"))
    assert out["state"] == "failed" and "pypdf" in out["why"]
    assert not (root / "staging-python.txt").exists()
    assert pyruntime.activate(root, out["env"])["state"] == "refused"


def test_a_built_environment_is_kept_and_brought_up_to_the_requirements(root):
    pyruntime.build(root, FakeRun(root))
    run = FakeRun(root)
    assert pyruntime.build(root, run)["state"] == "built"
    assert not any(c[1:2] == ["venv"] for c, _ in run.calls), "the environment is not made again"
    assert any(c[1:3] == ["pip", "install"] for c, _ in run.calls), "a requirement added since is installed"


def test_a_half_made_environment_is_removed_inside_envs_only(root):
    half = root / "envs" / ("host-" + VERSION)
    (half / "junk").mkdir(parents=True)
    keep = root.parent / "keep.txt"
    keep.write_text("his")
    assert pyruntime.build(root, FakeRun(root))["state"] == "built"
    assert not (half / "junk").exists() and keep.read_text() == "his"


def test_activate_points_production_and_keeps_the_one_before_and_rollback_goes_back(root):
    pyruntime.build(root, FakeRun(root, version="3.13.8"))
    first = pyruntime.activate(root)
    assert first["state"] == "active" and first["previous"] is None
    assert (root / "agent-python.txt").read_text().strip() == first["python"]
    pyruntime.build(root, FakeRun(root, version="3.13.9"))
    second = pyruntime.activate(root)
    assert second["env"] == "host-3.13.9" and second["previous"] == "host-3.13.8"
    back = pyruntime.rollback(root)
    assert back["to"] == "host-3.13.8" and (root / "agent-python.txt").read_text().strip() == first["python"]
    again = pyruntime.rollback(root)   # nothing before it: the PC's python
    assert again["to"] == "the PC's python" and not (root / "agent-python.txt").exists()
    assert pyruntime.status(root)["state"] == "not_active"


def test_activate_without_a_build_is_refused(root):
    assert pyruntime.activate(root)["state"] == "refused"
    assert not (root / "agent-python.txt").exists()


def test_prove_runs_the_hooks_command_on_it_and_records_the_result(root):
    pyruntime.build(root, FakeRun(root))
    calls = []

    def run(cmd, **kw):
        calls.append((cmd, kw))
        return SimpleNamespace(returncode=1, stdout="FAILED tests/test_x.py::test_y - boom\n1 failed, 9 passed\n", stderr="")

    out = pyruntime.prove(root, run)
    cmd, kw = calls[0]
    assert cmd[1:] == ["-B", "-m", "pytest", "tests/", "-x", "--tb=short", "-q", "-p", "no:cacheprovider"]
    assert kw["cwd"] == str(pyruntime.REPO) and kw["env"]["OPENFIST_GREEN_TREES"] == "off"
    assert out["state"] == "red" and out["failed"] == ["FAILED tests/test_x.py::test_y - boom"]
    assert pyruntime.load(root)["envs"]["host-" + VERSION]["suite"]["green"] is False


def test_pointer_files_use_forward_slashes(root):
    pyruntime.build(root, FakeRun(root))
    assert "\\" not in (root / "staging-python.txt").read_text()


# --------------------------------------------------------------------------- the start scripts read the pointers

PS1 = (REPO / "scripts" / "start-host-control.ps1").read_text(encoding="utf-8-sig")
SH = (REPO / "scripts" / "start-host-control.sh").read_text(encoding="utf-8")


def test_both_start_scripts_choose_the_same_way_and_run_the_agent_on_the_choice():
    for text, var in ((PS1, "& $py "), (SH, '"${PY}" ')):
        assert "agent-python.txt" in text and "staging-python.txt" in text and ".openfist-python" in text
        assert "import fastapi, uvicorn, pydantic" in text, "a broken interpreter falls back to the PC's python"
        assert var + "host_control_main.py" in text
        assert var + "deps_check.py requirements.txt" in text and var + "-m playwright install" in text
    for text in (PS1, SH):   # no other plain `python` call left that the agent's own Python should have made
        lines = [ln.strip() for ln in text.splitlines() if not ln.strip().startswith("#")]
        assert not [ln for ln in lines if ln.startswith("python ") or " python -m" in ln or "(python " in ln], text[:80]
    assert '"[start] python: $py"' in PS1


def _choose_block(sh):
    start = sh.index("# 11ga PU1")
    end = sh.index('echo "[info] Python: ${PY}"', start) + len('echo "[info] Python: ${PY}"')
    return sh[start:end]


@pytest.mark.skipif(os.name == "nt" or not Path("/bin/bash").exists(), reason="runs the shell script's choice with fake interpreters")
@pytest.mark.parametrize("case,expect", [("none", "python"), ("good", "good"), ("broken", "python"), ("gone", "python"),
                                         ("staging", "candidate")])
def test_the_shell_choice_falls_back_to_the_pcs_python(tmp_path, case, expect):
    runtime = tmp_path / ".openfist-python"
    runtime.mkdir()
    def fake(name, code):
        p = tmp_path / name
        p.write_text("#!/bin/sh\nexit %d\n" % code)
        p.chmod(0o755)
        return p
    good, broken, candidate = fake("good", 0), fake("broken", 1), fake("candidate", 0)
    target = {"good": good, "broken": broken, "gone": tmp_path / "gone", "staging": good}.get(case)
    if target is not None:
        (runtime / "agent-python.txt").write_text(str(target) + "\r\n")
    if case == "staging":
        (runtime / "staging-python.txt").write_text(str(candidate) + "\n")
    script = tmp_path / "choose.sh"
    script.write_text("set -euo pipefail\nROOT_DIR=%s\nSTAGING=%s\n%s\necho \"CHOSE=${PY}\"\n"
                      % (tmp_path, "true" if case == "staging" else "false", _choose_block(SH)))
    r = subprocess.run(["/bin/bash", str(script)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert r.returncode == 0, r.stdout
    chosen = r.stdout.strip().splitlines()[-1].split("=", 1)[1]
    assert chosen == ("python" if expect == "python" else str(tmp_path / expect)), r.stdout


def test_the_runtime_folder_is_git_ignored():
    assert ".openfist-python/" in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_pip_for_the_owner_goes_to_his_python_not_the_agents_own(monkeypatch):
    sys.path.insert(0, str(REPO / "host-control-agent"))
    import pc_admin
    monkeypatch.setattr(pc_admin.shutil, "which", lambda name: "/his/python" if name == "python" else None)
    monkeypatch.setattr(pc_admin.sys, "executable", "/openfist/own/python")
    assert pc_admin.package_argv("pip", "install", "requests")[:3] == ["/his/python", "-m", "pip"]


# --------------------------------------------------------------------------- the agent's requirements cover its imports

# import name -> the distribution that brings it, when the two differ or it comes with another requirement
PROVIDED_BY = {"PIL": "pillow", "comtypes": "uiautomation", "ifaddr": "zeroconf",
               "importlib_metadata": None}   # deps_check's fallback for a Python older than 3.8, never reached on 3.9+
PLATFORM_STDLIB = {"winreg", "msvcrt", "_winapi", "winsound", "_overlapped", "nt", "posix", "pwd", "grp", "termios", "fcntl",
                   "resource", "_posixsubprocess", "readline", "pty", "tty", "curses"}


def _is_stdlib(name):
    names = getattr(sys, "stdlib_module_names", None)   # 3.10 and later
    if names is not None:
        return name in names
    if name in sys.builtin_module_names or name in PLATFORM_STDLIB:
        return True
    import importlib.util
    import sysconfig
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError):
        return False
    if spec is None or not spec.origin:
        return False
    paths = sysconfig.get_paths()
    origin = os.path.normcase(os.path.realpath(spec.origin))
    std = os.path.normcase(os.path.realpath(paths["stdlib"]))
    site = {os.path.normcase(os.path.realpath(paths[k])) for k in ("purelib", "platlib")}
    return origin.startswith(std) and not any(origin.startswith(s) for s in site)


def test_every_package_the_agent_imports_is_in_its_requirements():
    """The agent once ran on whatever the owner's Python happened to have (Pillow, 11ga PU1): its own Python has only
    what requirements.txt lists, so a new import without a requirement is caught here, not at the first screenshot."""
    import ast
    agent = REPO / "host-control-agent"
    local = {p.stem for p in agent.rglob("*.py")} | {p.name for p in agent.iterdir() if p.is_dir()}
    reqs = {name.lower() for name, _ in pyruntime.deps_check.requirements((agent / "requirements.txt").read_text(encoding="utf-8"), True)}
    gaps = []
    for path in sorted(agent.rglob("*.py")):
        if "host-files" in path.parts or "__pycache__" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig", errors="replace"))):
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module.split(".")[0]]
            else:
                continue
            for name in names:
                if name in local or _is_stdlib(name):
                    continue
                dist = PROVIDED_BY.get(name, name.lower())
                if name in PROVIDED_BY and dist is None:
                    continue
                if dist not in reqs:
                    gaps.append(f"{path.name}:{node.lineno} imports {name}")
    assert not gaps, "add a requirement (or a PROVIDED_BY line naming the requirement that brings it): " + "; ".join(gaps)


# --------------------------------------------------------------------------- PU1b: one door to OpenFist's own Python

SCRIPT = REPO / "scripts" / "pyruntime.py"
SERVICE = REPO / "openfist-service"
HOOKS = REPO / "scripts" / "git-hooks"


def _pointer(root, target):
    root.mkdir(parents=True, exist_ok=True)
    (root / "agent-python.txt").write_text(str(target) + "\r\n")


@pytest.mark.parametrize("case", ["none", "gone", "broken", "good"])
def test_own_python_is_the_production_pointer_only_when_it_passes_the_start_scripts_check(tmp_path, case):
    root, named = tmp_path / ".openfist-python", tmp_path / "own" / "python.exe"
    named.parent.mkdir()
    if case != "gone":
        named.write_text("")
    if case != "none":
        _pointer(root, named)
    asked = []

    def run(cmd, **kw):
        asked.append(cmd)
        return SimpleNamespace(returncode=1 if case == "broken" else 0, stdout="", stderr="")

    got = pyruntime.own_python(root, run)
    assert got == (str(named) if case == "good" else sys.executable)
    if case in ("good", "broken"):
        assert asked == [[str(named), "-c", pyruntime.START_CHECK]]
    else:
        assert asked == [], "nothing to check: the Python asking runs it"


def test_the_start_scripts_check_the_pointer_the_same_way():
    for text in (PS1, SH):
        assert pyruntime.START_CHECK in text


def test_run_streams_the_childs_output_and_returns_its_exit_code(tmp_path):
    import io
    root = tmp_path / ".openfist-python"
    named = tmp_path / "own" / "python.exe"
    named.parent.mkdir()
    named.write_text("")
    _pointer(root, named)
    started = []

    def popen(cmd, **kw):
        started.append((cmd, kw))
        return SimpleNamespace(stdout=io.BytesIO(b"collected 3 items\n3 passed\n"), wait=lambda: 4)

    sink = io.BytesIO()
    code = pyruntime.run_on_own(["-B", "-m", "pytest", "tests/"], root, run=lambda cmd, **kw: SimpleNamespace(returncode=0),
                                popen=popen, sink=sink)
    assert code == 4
    cmd, kw = started[0]
    assert cmd == [str(named), "-B", "-m", "pytest", "tests/"]
    assert kw["stdout"] == subprocess.PIPE and kw["stderr"] == subprocess.STDOUT and kw["stdin"] == subprocess.DEVNULL
    assert sink.getvalue().decode() == "[python] " + named.as_posix() + "\ncollected 3 items\n3 passed\n"


def test_run_from_the_command_line_passes_every_argument_and_the_exit_code():
    r = subprocess.run([sys.executable, "-B", str(SCRIPT), "run", "-c", "import sys; print('seen', sys.argv[1:]); sys.exit(4)", "--x", "y"],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=str(REPO))
    out = r.stdout.decode("utf-8", "replace")
    assert r.returncode == 4 and "seen ['--x', 'y']" in out and out.startswith("[python] "), out
    assert pyruntime.main(["run"]) == 2


# what the suite imports that comes with another requirement, or by another name
SUITE_PROVIDED_BY = dict(PROVIDED_BY, docx="python-docx", starlette="fastapi", multipart="python-multipart", _pytest="pytest")
SUITE_TREES = ("tests", "openfist-service", "openfist-runner", "scripts")


def test_every_package_the_suite_and_the_nights_scripts_import_is_in_a_requirement():
    """The pre-push suite and the night's scripts once ran on whatever the owner's Python had (120 packages); OpenFist's
    own has only what the requirement files list. A new import without one is caught here, not in the night's log."""
    import ast
    local = {p.stem for p in REPO.glob("*.py")}   # openfist_import_stubs and the like, at the root
    for top in SUITE_TREES + ("host-control-agent", "openfist-voice", "names-service", "native", "plugins", "skill-packs"):
        base = REPO / top
        if base.is_dir():
            local |= {p.stem for p in base.rglob("*.py")} | {p.name for p in base.rglob("*") if p.is_dir()}
    reqs = {name.lower() for f in pyruntime._files(None, None)
            for name, _ in pyruntime.deps_check.requirements(f.read_text(encoding="utf-8"), True)}
    gaps = []
    for top in SUITE_TREES:
        for path in sorted((REPO / top).rglob("*.py")):
            if {"__pycache__", "host-files", "node_modules", "vendor"} & set(path.parts):
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8-sig", errors="replace"))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                    names = [node.module.split(".")[0]]
                else:
                    continue
                for name in names:
                    if name in local or _is_stdlib(name):
                        continue
                    dist = SUITE_PROVIDED_BY.get(name, name.lower())
                    if dist is None and name in SUITE_PROVIDED_BY:
                        continue
                    if dist not in reqs:
                        gaps.append(f"{path.relative_to(REPO).as_posix()}:{node.lineno} imports {name}")
    assert not gaps, "add it to tests/requirements.txt or its component's requirements.txt: " + "; ".join(gaps[:20])


def _host_commands():
    import importlib
    sys.path.insert(0, str(SERVICE))
    out = {}
    rel, loop, change, trainer = (importlib.import_module(m) for m in ("reliability", "self_loop", "self_change", "trainer_setup"))
    out["bench"] = rel.bench_command()
    out["full bench"] = rel.bench_command(full=True)
    for mode in ("night", "undo", "asked", "dry"):
        out["loop " + mode] = loop.loop_command(mode)
    out["ship"] = change.ship_command({"branch": "openfist/claude-ab12cd34", "id": 7})
    out["trainer"] = trainer.COMMAND
    return out


def test_every_script_the_service_starts_on_the_host_runs_on_openfists_own_python():
    """One door (self_improve.host_python); a host command written any other way is a bypass, caught here."""
    import re
    for name, cmd in _host_commands().items():
        assert cmd.startswith("python -B scripts/pyruntime.py run scripts/"), (name, cmd)
    bypass = re.compile(r"""f?["']python3?\s+(?:-\S+\s+)*(?:scripts[/\\]|\{)""")
    door = 'HOST_PYTHON = "python -B scripts/pyruntime.py run"'
    hits = []
    for path in sorted(SERVICE.glob("*.py")):
        for n, line in enumerate(path.read_text(encoding="utf-8-sig", errors="replace").splitlines(), 1):
            if bypass.search(line) and line.strip() != door:
                hits.append(f"{path.name}:{n}: {line.strip()[:100]}")
    assert not hits, "write it as self_improve.host_python(...): " + "; ".join(hits)


def test_the_git_hooks_and_nightly_run_python_through_the_door():
    import re
    for hook in sorted(HOOKS.iterdir()):
        text = hook.read_text(encoding="utf-8")
        calls = [ln.strip() for ln in text.splitlines()
                 if not ln.strip().startswith("#") and re.search(r'(^|[\s"])(python3?|"\$py")\s', ln) and "command -v" not in ln]
        for ln in calls:
            assert "$own" in ln, (hook.name, ln)
        if calls:
            assert 'own="scripts/pyruntime.py run"' in text, hook.name
    nightly = (REPO / "scripts" / "nightly.ps1").read_text(encoding="utf-8-sig")
    calls = [ln.strip() for ln in nightly.splitlines() if re.search(r"&\s*python\b", ln) and not ln.strip().startswith("#")]
    assert calls and all('"scripts\\pyruntime.py" run' in ln for ln in calls), calls


def test_the_suite_and_the_gate_are_out_of_the_nights_reach():
    sys.path.insert(0, str(SERVICE))
    import self_improve
    assert "scripts/pyruntime.py" in self_improve.PROTECTED_PATHS and "scripts/git-hooks/" in self_improve.PROTECTED_PATHS
