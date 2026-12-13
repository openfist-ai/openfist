"""PLAN 10bc PU5 part 4c (REQUIREMENTS 11ga): the image backend's code is held to Python 3.12, and .venv-image is made
only on OpenFist's own Python of that minor.

Until part 4c start-image-backend.ps1 made a missing .venv-image from the first Python 3.9-3.12 it found (OpenFist's own
first since PU1c, then the PC's PATH, pyenv-win and the py launcher), and the installer fell back to the PC's Python when
OpenFist's 3.12 could not be had, so imaged.py was held to 3.9. Now both make it only on OpenFist's own Python of
install.IMAGE_MINOR (the start script through the door, `scripts/pyruntime.py interpreter --minor`, where OpenFist's
Python is installed), or say why and make nothing. One that is there on another minor is started (and repaired) as it
is, with a warning naming `scripts/pyvenvs.py image`: moving it needs the card, so neither script moves it. The floor in
tests/test_py39_compat.py's FLOORS, install.IMAGE_MINOR and the start script's $imageMinor are one number. Every test
runs on fakes in tmp_path: no venv is made, nothing in the checkout moves; the PowerShell ones run only on Windows.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from test_py39_compat import FLOORS

REPO = Path(__file__).resolve().parent.parent
PS1 = (REPO / "scripts" / "start-image-backend.ps1").read_text(encoding="utf-8-sig")
SRC = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")
SPEC = importlib.util.spec_from_file_location("openfist_install_pu5_image_floor", REPO / "scripts" / "install.py")
assert SPEC and SPEC.loader
install = importlib.util.module_from_spec(SPEC)
sys.modules["openfist_install_pu5_image_floor"] = install
SPEC.loader.exec_module(install)


# --------------------------------------------------------------------------- one number, three places

def test_the_floor_the_installers_minor_and_the_start_scripts_minor_are_one():
    found = re.search(r'^\$imageMinor = "(\d+)\.(\d+)"', PS1, re.M)
    assert found, "start-image-backend.ps1's $imageMinor"
    want = FLOORS["image-backend"][0]
    assert (int(found.group(1)), int(found.group(2))) == want
    assert tuple(int(x) for x in install.IMAGE_MINOR.split(".")) == want
    assert want == (3, 12)


# --------------------------------------------------------------------------- the start script, read

def test_the_start_script_makes_its_venv_only_from_openfist_python():
    """The structural guarantee: one venv is made, from the one function, which asks only the door, and only where
    OpenFist's own Python is installed; nothing looks for the PC's Python any more."""
    assert re.findall(r"&\s+(\S+)\s+-m\s+venv\b", PS1) == ["$base"], "one venv, made from $base"
    assert re.findall(r"\$base\s*=\s*([^\r\n]+)", PS1) == ["Find-ImagePython"], "$base comes only from Find-ImagePython"
    body = PS1[PS1.index("function Find-ImagePython"):PS1.index("if (Test-Path $py) {")]
    assert body.index(".openfist-python\\runtime.json") < body.index('scripts\\pyruntime.py") interpreter --minor $imageMinor')
    for gone in ("pyenv", "& py ", "version_info < (3,13)", "Find-Python {"):
        assert gone not in PS1, f"the start script still looks for the PC's Python: {gone!r}"


def test_an_existing_venv_on_another_minor_is_started_with_a_warning_and_never_moved():
    block = PS1[PS1.index("if (Test-Path $py) {"):PS1.index("if ($InstallDeps -or")]
    assert "Get-PythonMinor -Python $py" in block and "$have -ne $imageMinor" in block
    assert "scripts\\pyvenvs.py image" in block and "does not answer" in block
    assert "exit" not in block, "a venv on another minor is still started"
    moves = re.findall(r"(?:Move|Remove|Rename|Copy)-Item[^\r\n]*(?:\$venv|\$py|venv-image)", PS1)
    assert moves == [], f"the start script never moves .venv-image (that is pyvenvs.py image's): {moves}"


# --------------------------------------------------------------------------- the installer, on fakes

class Runtime:
    def __init__(self, tmp_path: Path, ok: bool = True):
        self.tmp, self.ok, self.calls = tmp_path, ok, []

    def interpreter(self, minor="3.13"):
        self.calls.append(("interpreter", minor))
        if not self.ok:
            return {"state": "failed", "why": "uv python install " + minor + ": no route"}
        py = self.tmp / ("cpython-" + minor) / "python.exe"
        py.parent.mkdir(parents=True, exist_ok=True)
        py.write_text("")
        return {"state": "ready", "interpreter": py.as_posix(), "version": minor + ".16"}


def _venv(tmp_path: Path) -> Path:
    venv = tmp_path / ".venv-image"
    py = install.venv_python(venv)
    py.parent.mkdir(parents=True)
    py.write_text("")
    return venv


def _warnings(report):
    return [(c, msg) for c, st, msg in report.rows if st == install.Report.WARN]


def test_install_an_existing_venv_on_another_minor_is_kept_with_a_warning(tmp_path, monkeypatch):
    venv, rt, report = _venv(tmp_path), Runtime(tmp_path), install.Report()
    monkeypatch.setattr(install, "python_minor", lambda python: (3, 9))
    assert install.new_venv_base(venv, "pc-python", report, minor=install.IMAGE_MINOR, runtime=rt) == "pc-python"
    assert rt.calls == [] and install.venv_python(venv).is_file(), "kept where it is; nothing asked"
    (who, msg), = _warnings(report)
    assert who == ".venv-image" and "on Python 3.9" in msg and "pyvenvs.py image" in msg
    assert report.failed == []


def test_install_an_existing_venv_that_does_not_answer_is_said(tmp_path, monkeypatch):
    venv, report = _venv(tmp_path), install.Report()
    monkeypatch.setattr(install, "python_minor", lambda python: None)
    assert install.new_venv_base(venv, "pc-python", report, minor=install.IMAGE_MINOR, runtime=Runtime(tmp_path)) == "pc-python"
    (_who, msg), = _warnings(report)
    assert "does not answer" in msg and report.failed == []


def test_install_an_existing_venv_on_its_minor_says_nothing(tmp_path, monkeypatch):
    venv, report = _venv(tmp_path), install.Report()
    monkeypatch.setattr(install, "python_minor", lambda python: (3, 12))
    assert install.new_venv_base(venv, "pc-python", report, minor=install.IMAGE_MINOR, runtime=Runtime(tmp_path)) == "pc-python"
    assert report.rows == []


def test_install_a_new_venv_comes_from_openfist_python_or_is_not_made(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "python_minor", lambda python: (3, 12))   # even a PC Python of the right minor
    rt = Runtime(tmp_path)
    got = install.new_venv_base(tmp_path / ".venv-image", "pc-python", install.Report(), minor=install.IMAGE_MINOR, runtime=rt)
    assert rt.calls == [("interpreter", "3.12")] and got.endswith("cpython-3.12/python.exe")
    report = install.Report()
    got = install.new_venv_base(tmp_path / ".venv-image", "pc-python", report, minor=install.IMAGE_MINOR,
                                runtime=Runtime(tmp_path, ok=False))
    assert got == "", "never the PC's Python"
    (who, msg), = _warnings(report)
    assert who == ".venv-image" and "only on OpenFist's own Python 3.12" in msg and "no route" in msg
    assert install.ensure_venv(tmp_path / ".venv-image", got, report, "image venv") is None, "nothing is made"
    assert not (tmp_path / ".venv-image").exists()


def test_install_the_image_venv_goes_through_the_minor():
    body = SRC[SRC.index("def install_image_backend("):]
    call = re.search(r"ensure_venv\(([^\n]*)\)", body)
    assert call and "new_venv_base(venv, base_python, report, minor=IMAGE_MINOR)" in call.group(1)


# --------------------------------------------------------------------------- the start script, run (Windows)

DOOR = '''import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "door.json"), encoding="utf-8") as f:
    out = json.load(f)
with open(os.path.join(here, "door-args.txt"), "w", encoding="utf-8") as f:
    f.write(" ".join(sys.argv[1:]))
print("[python] a line of the door's own")
print("=== openfist python: " + json.dumps(out))
'''


def _harness(root: Path, venv_answer: str = "") -> str:
    """The start script's venv functions and its existing-venv check, as written, on a fake root: $py is a .cmd that
    answers `venv_answer` as its minor (or nothing, exit 1); then Find-ImagePython's answer and why."""
    section = PS1[PS1.index('$imageMinor = "'):PS1.index("if ($InstallDeps -or")]
    py = root / ".venv-image" / "Scripts" / "python.cmd"
    if venv_answer is not None:
        py.parent.mkdir(parents=True, exist_ok=True)
        py.write_text("@echo off\r\n" + (f"echo {venv_answer}\r\nexit /b 0\r\n" if venv_answer else "exit /b 1\r\n"),
                      encoding="ascii")
    head = ("Set-StrictMode -Version Latest\n$ErrorActionPreference = 'Stop'\n"
            f"$rootDir = '{root}'\n$venv = Join-Path $rootDir '.venv-image'\n$py = '{py}'\n")
    tail = "\nWrite-Output ('RESULT=' + (Find-ImagePython))\nWrite-Output ('WHY=' + $script:imageWhy)\n"
    script = root / "harness.ps1"
    script.write_text(head + section + tail, encoding="utf-8-sig")
    done = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                          capture_output=True, text=True, timeout=120, creationflags=0x08000000)
    return (done.stdout or "") + (done.stderr or "")


def _door(root: Path, out: dict) -> None:
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "pyruntime.py").write_text(DOOR, encoding="utf-8")
    (root / "scripts" / "door.json").write_text(json.dumps(out), encoding="utf-8")


WINDOWS = pytest.mark.skipif(os.name != "nt" or not shutil.which("powershell.exe") or not shutil.which("python"),
                             reason="runs the start script's PowerShell with a fake door on the PC's python")


@WINDOWS
def test_ps_without_openfist_python_nothing_is_made_and_the_installer_is_named(tmp_path):
    out = _harness(tmp_path, venv_answer=None)
    assert "RESULT=\n" in out.replace("\r\n", "\n") and "the installer" in out
    assert not (tmp_path / "scripts" / "door-args.txt").exists(), "the door is not asked where OpenFist's Python is not"


@WINDOWS
def test_ps_with_openfist_python_the_door_gives_the_minors_interpreter(tmp_path):
    (tmp_path / ".openfist-python").mkdir()
    (tmp_path / ".openfist-python" / "runtime.json").write_text("{}", encoding="utf-8")
    interp = tmp_path / ".openfist-python" / "python" / "cpython-3.12" / "python.exe"
    interp.parent.mkdir(parents=True)
    interp.write_text("")
    _door(tmp_path, {"command": "interpreter", "state": "ready", "interpreter": interp.as_posix(), "version": "3.12.16"})
    out = _harness(tmp_path, venv_answer=None)
    assert "RESULT=" + interp.as_posix() in out, out[-600:]
    assert (tmp_path / "scripts" / "door-args.txt").read_text(encoding="utf-8") == "interpreter --minor 3.12"
    assert "a line of the door's own" in out


@WINDOWS
def test_ps_a_door_that_cannot_get_it_says_why(tmp_path):
    (tmp_path / ".openfist-python").mkdir()
    (tmp_path / ".openfist-python" / "runtime.json").write_text("{}", encoding="utf-8")
    _door(tmp_path, {"command": "interpreter", "state": "failed", "why": "uv python install 3.12: no route"})
    out = _harness(tmp_path, venv_answer=None)
    assert "RESULT=\n" in out.replace("\r\n", "\n") and "no route" in out, out[-600:]


@WINDOWS
@pytest.mark.parametrize("answer,said", [("3.9", "pyvenvs.py image"), ("", "does not answer"), ("3.12", None)])
def test_ps_an_existing_venv_is_started_as_it_is_with_a_warning_when_off_its_minor(tmp_path, answer, said):
    out = _harness(tmp_path, venv_answer=answer)
    if said:
        assert "[warn]" in out and said in out, out[-600:]
    else:
        assert "[warn]" not in out, out[-600:]
    assert (tmp_path / ".venv-image" / "Scripts" / "python.cmd").is_file(), "never moved"
