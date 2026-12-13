"""PLAN 10bc PU5 part 4b (REQUIREMENTS 11ga): the service's and the runner's native venvs are never kept or made below
their code's floor.

The service and the runner run in their images on Python 3.11, and natively from .venv-service / .venv-runner. Until part
4b an older install's native venvs could stay on the PC's Python 3.9 (only the night moved them, where OpenFist's own
Python is installed), and start-stack started an existing venv whatever its Python, so their code was held to 3.9. Now the
launcher (start-stack.sh's ensure_native_venv, start-stack.ps1's Ensure-NativeVenv) and the installer
(install.py's new_venv_base(floor=NATIVE_FLOOR)) read the venv's Python first: below the floor, or not answering, it is
made again (through the door's scripts/pyvenvs.py where OpenFist's own Python is installed; elsewhere set aside into
.openfist-python/kept/ and made new from a base at or above the floor), and a base below the floor makes nothing. Every
test runs on fakes in tmp_path: no venv is made, nothing in the checkout moves.
"""
from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_py39_compat import FLOORS

REPO = Path(__file__).resolve().parent.parent
SH = (REPO / "scripts" / "start-stack.sh").read_text(encoding="utf-8")
PS1 = (REPO / "scripts" / "start-stack.ps1").read_text(encoding="utf-8")
SPEC = importlib.util.spec_from_file_location("openfist_install_pu5_floor", REPO / "scripts" / "install.py")
assert SPEC and SPEC.loader
install = importlib.util.module_from_spec(SPEC)
sys.modules["openfist_install_pu5_floor"] = install
SPEC.loader.exec_module(install)


# --------------------------------------------------------------------------- one floor, four places

def test_the_launchers_and_the_installers_floor_is_the_service_and_runner_floor():
    sh = re.search(r'^NATIVE_FLOOR="(\d+)\.(\d+)"$', SH, re.M)
    ps1 = re.search(r'^\$nativeFloor = "(\d+)\.(\d+)"', PS1, re.M)
    assert sh and ps1, "start-stack.sh's NATIVE_FLOOR and start-stack.ps1's $nativeFloor"
    want = FLOORS["openfist-service"][0]
    assert FLOORS["openfist-runner"][0] == want
    assert (int(sh.group(1)), int(sh.group(2))) == want
    assert (int(ps1.group(1)), int(ps1.group(2))) == want
    assert install.NATIVE_FLOOR == want


def test_both_native_venvs_are_made_through_the_floor():
    """The structural guarantee: the installer's .venv-service and .venv-runner pass the floor to the one door, and the
    launcher's Ensure-NativeVenv checks it before it returns an existing venv and before it builds from a base."""
    src = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")
    body = src[src.index("def install_native_fallback_venvs("):src.index("def native_ollama_path(")]
    calls = re.findall(r"ensure_venv\(([^\n]*)\)", body)
    assert len(calls) == 2 and all("floor=NATIVE_FLOOR" in c for c in calls), calls
    ps = PS1[PS1.index("function Ensure-NativeVenv"):PS1.index("function Report-OpenAddress")]
    assert ps.index("Test-NativeFloor -Minor $have") < ps.index("Find-BasePython")
    assert ps.index("Find-BasePython") < ps.index("Get-PythonMinor -Python $base") < ps.index("Move-Item -LiteralPath $VenvDir")
    assert "scripts\\pyvenvs.py\") move --venv" in ps and ".openfist-python\\runtime.json" in ps
    sh = SH[SH.index("ensure_native_venv() {"):SH.index("read_dotenv_pairs() {")]
    assert sh.index('at_native_floor "${have}"') < sh.index("find_base_python)")
    assert sh.index("find_base_python)") < sh.index('python_minor "${base}"') < sh.index('mv "${venv}"')


# --------------------------------------------------------------------------- start-stack.sh, run on fakes

FAKE = r'''#!/bin/sh
echo "$*" >> "{calls}"
case "$1 $3" in
  "-B run") if [ -f "{door}" ]; then sh "{door}"; exit $?; fi; exit 1;;
  "-B choose") exit 0;;
esac
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then mkdir -p "$3/bin"; cp "{newfake}" "$3/bin/python"; chmod +x "$3/bin/python"; exit 0; fi
case "$2" in *_base_executable*) echo "$0";; *'version_info[0]'*) echo 3;; *version_info*) {answer};; esac
exit 0
'''


def _fake(path: Path, minor: str, calls: Path, door: Path, newfake: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    answer = 'echo "%s"' % minor if minor else "exit 1"
    path.write_text(FAKE.format(calls=calls, door=door, newfake=newfake, answer=answer), encoding="utf-8")
    path.chmod(0o755)
    return path


class Box:
    """A checkout in tmp_path: a fake base python3 on PATH, an existing venv (or none), runtime.json (or none)."""

    def __init__(self, tmp: Path, venv_minor, base_minor: str, own: bool, door_makes: str = ""):
        self.tmp, self.root, self.calls = tmp, tmp / "root", tmp / "calls.txt"
        self.venv = self.root / ".venv-service"
        self.door = tmp / "door.sh"
        newfake = _fake(tmp / "made" / "python", "3.13", self.calls, self.door, tmp / "made" / "python")
        self.bin = tmp / "bin"
        _fake(self.bin / "python3", base_minor, self.calls, self.door, newfake)
        if venv_minor is not None:
            _fake(self.venv / "bin" / "python", venv_minor, self.calls, self.door, newfake)
        if own:
            (self.root / ".openfist-python").mkdir(parents=True, exist_ok=True)
            (self.root / ".openfist-python" / "runtime.json").write_text("{}", encoding="utf-8")
        if door_makes:   # what the door's pyvenvs.py move leaves behind: the venv on that minor
            self.door.write_text('cat > "%s" <<\'EOF\'\n#!/bin/sh\necho "$*" >> "%s"\ncase "$2" in *version_info*) echo "%s";; esac\n'
                                 'exit 0\nEOF\nchmod +x "%s"\n' % (self.venv / "bin" / "python", self.calls, door_makes,
                                                                  self.venv / "bin" / "python"), encoding="utf-8")
        self.req = self.root / "req.txt"
        self.req.parent.mkdir(parents=True, exist_ok=True)
        self.req.write_text("fastapi\n", encoding="utf-8")

    def run(self) -> subprocess.CompletedProcess:
        funcs = SH[SH.index("find_base_python() {"):SH.index("read_dotenv_pairs() {")]
        script = self.tmp / "t.sh"
        script.write_text("set -euo pipefail\nROOT_DIR=%s\n%s\nensure_native_venv %s %s service\n"
                          % (self.root, funcs, self.venv, self.req), encoding="utf-8")
        return subprocess.run(["/bin/bash", str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              env={"PATH": "%s:/usr/bin:/bin" % self.bin})

    def lines(self):
        return self.calls.read_text().splitlines() if self.calls.is_file() else []

    def kept(self):
        k = self.root / ".openfist-python" / "kept"
        return sorted(p.name for p in k.iterdir()) if k.is_dir() else []


_needs_bash = pytest.mark.skipif(sys.platform == "win32" or not Path("/bin/bash").exists(),
                                 reason="runs start-stack.sh's functions with fake pythons")


@_needs_bash
def test_sh_a_venv_at_the_floor_is_started_as_it_is(tmp_path):
    box = Box(tmp_path, "3.13", "3.13", own=True)
    r = box.run()
    assert r.returncode == 0 and r.stdout == str(box.venv / "bin" / "python"), r.stderr
    assert not any(ln.startswith("-m venv") or " run " in ln for ln in box.lines()), box.lines()


@_needs_bash
def test_sh_below_the_floor_with_openfists_python_the_door_makes_it_again(tmp_path):
    box = Box(tmp_path, "3.9", "3.13", own=True, door_makes="3.13")
    r = box.run()
    assert r.returncode == 0 and r.stdout == str(box.venv / "bin" / "python"), r.stderr
    door = [ln for ln in box.lines() if ln.startswith("-B ") and " run " in ln]
    assert door == ["-B %s/scripts/pyruntime.py run %s/scripts/pyvenvs.py move --venv .venv-service" % (box.root, box.root)]
    assert "below its code's 3.11" in r.stderr and box.kept() == [], "the door keeps the old one, not the launcher"


@_needs_bash
def test_sh_below_the_floor_and_the_door_could_not_is_refused_and_nothing_else_moves(tmp_path):
    box = Box(tmp_path, "3.9", "3.13", own=True)   # no door script: the door exits 1, the venv stays on 3.9
    r = box.run()
    assert r.returncode == 1 and r.stdout == "" and "pyvenvs.py status says why" in r.stderr
    assert (box.venv / "bin" / "python").is_file() and box.kept() == []
    assert not any(ln.startswith("-m venv") for ln in box.lines())


@_needs_bash
def test_sh_below_the_floor_without_openfists_python_is_set_aside_and_made_new(tmp_path):
    box = Box(tmp_path, "3.9", "3.12", own=False)
    r = box.run()
    assert r.returncode == 0 and r.stdout == str(box.venv / "bin" / "python"), r.stderr
    kept = box.kept()
    assert len(kept) == 1 and re.fullmatch(r"venv-service-3\.9-\d{8}T\d{6}Z", kept[0]), kept
    assert ("-m venv %s" % box.venv) in box.lines()
    assert not any(" run " in " %s " % ln for ln in box.lines()), "no door where OpenFist's Python is not installed"


@_needs_bash
@pytest.mark.parametrize("venv_minor", ["3.9", None])
def test_sh_a_base_below_the_floor_makes_nothing_and_the_old_one_stays(tmp_path, venv_minor):
    box = Box(tmp_path, venv_minor, "3.9", own=False)
    r = box.run()
    assert r.returncode == 1 and r.stdout == "" and "needs Python 3.11 or newer" in r.stderr
    assert not any(ln.startswith("-m venv") for ln in box.lines()) and box.kept() == []
    assert (box.venv / "bin" / "python").is_file() == (venv_minor is not None)


@_needs_bash
def test_sh_a_venv_whose_python_does_not_answer_is_made_again(tmp_path):
    box = Box(tmp_path, "", "3.13", own=False)   # "" = the venv's python exits 1 (its base is gone)
    r = box.run()
    assert r.returncode == 0 and "that does not answer" in r.stderr, r.stderr
    assert len(box.kept()) == 1 and box.kept()[0].startswith("venv-service-unknown-")


# --------------------------------------------------------------------------- install.py, on fakes

class Runtime:
    def __init__(self, root: Path, own: bool):
        self.ROOT, self.RECORD, self.writes = root, "runtime.json", []
        root.mkdir(parents=True, exist_ok=True)
        if own:
            (root / "runtime.json").write_text("{}", encoding="utf-8")

    def load(self):
        return {"envs": {}, "active": None}

    def writable(self, root):
        self.writes.append(root)


def _install_fakes(monkeypatch, tmp_path, venv_minor, base_minor, door_makes=None):
    """install.run on fakes: a Python answers its minor; the door's move records itself and (door_makes) leaves the venv
    on that minor."""
    venv = tmp_path / ".venv-service"
    py = install.venv_python(venv)
    state = {"venv": venv_minor, "calls": []}
    if venv_minor is not None:
        py.parent.mkdir(parents=True)
        py.write_text("")

    def run(cmd, timeout=0, **_):
        cmd = [str(c) for c in cmd]
        state["calls"].append(cmd)
        if any("pyvenvs.py" in c for c in cmd):
            if door_makes:
                state["venv"] = door_makes
            return SimpleNamespace(returncode=0 if door_makes else 1, stdout="=== openfist venvs: {}", stderr="")
        if cmd[1:2] == ["-c"]:
            minor = state["venv"] if cmd[0] == str(py) else base_minor
            return SimpleNamespace(returncode=0 if minor else 1, stdout=(minor or "") + "\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(install, "run", run)
    return venv, state


def test_install_a_venv_at_the_floor_is_repaired_where_it_is(tmp_path, monkeypatch):
    venv, state = _install_fakes(monkeypatch, tmp_path, "3.13", "3.9")
    rt = Runtime(tmp_path / ".openfist-python", own=True)
    assert install.new_venv_base(venv, "pc-python", install.Report(), runtime=rt, floor=(3, 11)) == "pc-python"
    assert not any("pyvenvs.py" in " ".join(c) for c in state["calls"])


def test_install_below_the_floor_with_openfists_python_goes_through_the_door(tmp_path, monkeypatch):
    venv, state = _install_fakes(monkeypatch, tmp_path, "3.9", "3.9", door_makes="3.13")
    report = install.Report()
    rt = Runtime(tmp_path / ".openfist-python", own=True)
    assert install.new_venv_base(venv, "pc-python", report, runtime=rt, floor=(3, 11)) == "pc-python"
    door = [c for c in state["calls"] if "pyvenvs.py" in " ".join(c)]
    assert len(door) == 1 and door[0][1:3] == ["-B", str(install.REPO / "scripts" / "pyruntime.py")]
    assert door[0][3:] == ["run", str(install.REPO / "scripts" / "pyvenvs.py"), "move", "--venv", ".venv-service"]
    assert report.failed == []


def test_install_below_the_floor_and_the_door_could_not_makes_nothing(tmp_path, monkeypatch):
    venv, state = _install_fakes(monkeypatch, tmp_path, "3.9", "3.13", door_makes=None)
    report = install.Report()
    rt = Runtime(tmp_path / ".openfist-python", own=True)
    assert install.new_venv_base(venv, "pc-python", report, runtime=rt, floor=(3, 11)) == ""
    assert install.ensure_venv(venv, "", report, "native service venv") is None
    assert install.venv_python(venv).is_file() and not (rt.ROOT / "kept").exists()


def test_install_below_the_floor_without_openfists_python_is_set_aside(tmp_path, monkeypatch):
    venv, _ = _install_fakes(monkeypatch, tmp_path, "3.9", "3.12")
    rt = Runtime(tmp_path / ".openfist-python", own=False)
    assert install.new_venv_base(venv, "pc-python", install.Report(), runtime=rt, floor=(3, 11)) == "pc-python"
    kept = sorted(p.name for p in (rt.ROOT / "kept").iterdir())
    assert len(kept) == 1 and re.fullmatch(r"venv-service-3\.9-\d{8}T\d{6}Z", kept[0]) and not venv.exists()
    assert rt.writes == [rt.ROOT], "the tests' guard on the real .openfist-python is asked first"


@pytest.mark.parametrize("venv_minor", ["3.9", None])
def test_install_a_base_below_the_floor_makes_nothing_and_the_old_one_stays(tmp_path, monkeypatch, venv_minor):
    venv, _ = _install_fakes(monkeypatch, tmp_path, venv_minor, "3.9")
    report = install.Report()
    rt = Runtime(tmp_path / ".openfist-python", own=False)
    assert install.new_venv_base(venv, "pc-python", report, runtime=rt, floor=(3, 11)) == ""
    assert install.venv_python(venv).is_file() == (venv_minor is not None) and not (rt.ROOT / "kept").exists()
    assert report.failed == [], "a warning: the rest of the install goes on"


def test_install_without_a_floor_nothing_changes(tmp_path, monkeypatch):
    venv, state = _install_fakes(monkeypatch, tmp_path, "3.9", "3.9")
    rt = Runtime(tmp_path / ".openfist-python", own=True)
    assert install.new_venv_base(venv, "pc-python", install.Report(), runtime=rt) == "pc-python"
    assert state["calls"] == [], "the image's and the agent's venvs ask nothing new"
