"""PLAN 10bc PU1c (REQUIREMENTS 11ga): the installer gives a new machine OpenFist's own Python.

The host agent's environment comes from scripts/pyruntime.py (build, then activate when none is active yet), made
before the tasks start the agent so its first start reads the pointer and nothing is pip-installed into the PC's Python.
The service's, the runner's and the image's new venvs are made from OpenFist's own interpreters (the image's on the
minor torch's CUDA index has wheels for). The PC's Python only starts the installer, and is the fallback when OpenFist's
own cannot be had. Every test runs on fakes: no download, no venv, nothing outside tmp_path.
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("openfist_install_pu1c", REPO / "scripts" / "install.py")
assert SPEC and SPEC.loader
install = importlib.util.module_from_spec(SPEC)
sys.modules["openfist_install_pu1c"] = install
SPEC.loader.exec_module(install)
SRC = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")


class FakeRuntime:
    """pyruntime's build / load / activate / interpreter, recorded."""

    def __init__(self, tmp_path, built="host-3.13.9", active=None, build_ok=True, interp_ok=True):
        self.tmp, self.calls = tmp_path, []
        self.rec = {"envs": {}, "active": None}
        for name in [n for n in (active, built) if n]:
            py = tmp_path / name / "python.exe"
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text("")
            base = tmp_path / ("base-" + name) / "python.exe"
            base.parent.mkdir(parents=True, exist_ok=True)
            base.write_text("")
            self.rec["envs"][name] = {"python": py.as_posix(), "version": name.split("-", 1)[1], "interpreter": base.as_posix()}
        self.rec["active"] = active
        self.built, self.build_ok, self.interp_ok = built, build_ok, interp_ok

    def build(self):
        self.calls.append("build")
        if not self.build_ok:
            return {"state": "failed", "why": "uv python install 3.13: no route to github.com"}
        return {"state": "built", "env": self.built}

    def load(self):
        self.calls.append("load")
        return self.rec

    def activate(self, name=None):
        self.calls.append(("activate", name))
        self.rec["active"] = name
        return {"state": "active", "env": name}

    def interpreter(self, minor="3.13"):
        self.calls.append(("interpreter", minor))
        if not self.interp_ok:
            return {"state": "failed", "why": "uv python install " + minor + ": boom"}
        py = self.tmp / ("cpython-" + minor) / "python.exe"
        py.parent.mkdir(parents=True, exist_ok=True)
        py.write_text("")
        return {"state": "ready", "interpreter": py.as_posix(), "version": minor + ".11"}


def test_a_new_machine_gets_openfist_python_built_and_made_the_agents(tmp_path):
    rt, report = FakeRuntime(tmp_path), install.Report()
    got = install.own_python_environment(report, rt)
    assert ("activate", "host-3.13.9") in rt.calls
    assert got == Path(rt.rec["envs"]["host-3.13.9"]["python"])
    assert ("openfist python", install.Report.OK) in [(c, st) for c, st, _ in report.rows]


def test_a_working_active_environment_is_kept_and_a_newer_build_waits_for_its_proof(tmp_path):
    rt = FakeRuntime(tmp_path, built="host-3.13.10", active="host-3.13.9")
    got = install.own_python_environment(install.Report(), rt)
    assert not any(isinstance(c, tuple) and c[0] == "activate" for c in rt.calls), "the installer never switches a working agent"
    assert got == Path(rt.rec["envs"]["host-3.13.9"]["python"])


def test_an_active_environment_that_is_gone_is_replaced_by_the_new_build(tmp_path):
    rt = FakeRuntime(tmp_path, built="host-3.13.10", active="host-3.13.9")
    Path(rt.rec["envs"]["host-3.13.9"]["python"]).unlink()
    got = install.own_python_environment(install.Report(), rt)
    assert ("activate", "host-3.13.10") in rt.calls and got == Path(rt.rec["envs"]["host-3.13.10"]["python"])


def test_no_openfist_python_falls_back_to_the_pcs_venv_as_before(tmp_path, monkeypatch):
    made = []
    monkeypatch.setattr(install, "ensure_venv", lambda d, base, report, label: made.append((Path(d).name, base)) or tmp_path / "py")
    report = install.Report()
    got = install.agent_environment("pc-python", report, FakeRuntime(tmp_path, build_ok=False))
    assert made == [(".venv-host", "pc-python")] and got == tmp_path / "py"
    assert report.failed == [], "a fallback is a warning: the agent still gets an environment"


def test_an_existing_venv_is_repaired_on_what_made_it_and_asks_for_nothing(tmp_path, monkeypatch):
    venv = tmp_path / ".venv-image"
    py = install.venv_python(venv)
    py.parent.mkdir(parents=True)
    py.write_text("")
    monkeypatch.setattr(install, "python_minor", lambda python: (3, 12))
    rt, report = FakeRuntime(tmp_path), install.Report()
    assert install.new_venv_base(venv, "pc-python", report, minor="3.12", runtime=rt) == "pc-python"
    assert rt.calls == [], "no download for a venv that is already there"
    assert report.rows == [], "on its code's minor: nothing to say"


def test_a_new_native_venv_is_made_from_the_active_environments_interpreter(tmp_path):
    rt = FakeRuntime(tmp_path, active="host-3.13.9", built="host-3.13.9")
    base = install.new_venv_base(tmp_path / ".venv-service", "pc-python", install.Report(), runtime=rt)
    assert base == rt.rec["envs"]["host-3.13.9"]["interpreter"]


def test_a_new_image_venv_is_made_from_the_minor_torch_has_wheels_for(tmp_path):
    rt = FakeRuntime(tmp_path)
    base = install.new_venv_base(tmp_path / ".venv-image", "pc-python", install.Report(), minor=install.IMAGE_MINOR, runtime=rt)
    assert ("interpreter", "3.12") in rt.calls and base.endswith("cpython-3.12/python.exe")
    ps1 = (REPO / "scripts" / "start-image-backend.ps1").read_text(encoding="utf-8")
    assert '$imageMinor = "%s"' % install.IMAGE_MINOR in ps1, "the image start script's minor and IMAGE_MINOR agree"


def test_without_openfist_python_a_new_venv_comes_from_the_pc_with_a_warning(tmp_path):
    report = install.Report()
    base = install.new_venv_base(tmp_path / ".venv-image", "pc-python", report, minor="3.12",
                                 runtime=FakeRuntime(tmp_path, interp_ok=False))
    assert base == "" and report.failed == [], "PU5 part 4c: the image's venv is made only on OpenFist's own 3.12"
    assert [c for c, st, _ in report.rows if st == install.Report.WARN] == [".venv-image"]
    base = install.new_venv_base(tmp_path / ".venv-service", "pc-python", install.Report(), runtime=FakeRuntime(tmp_path))
    assert base == "pc-python", "no active environment: the PC's Python, as before"


def test_every_venv_the_installer_makes_gets_its_base_from_the_one_door():
    """The structural guarantee: a new ensure_venv call that passes the PC's Python straight in is caught here."""
    calls = re.findall(r"ensure_venv\(([^\n]*)\)", SRC)
    assert calls, "the scan found the installer's venvs"
    for args in calls:
        if args.startswith("venv_dir") or "venv_dir: Path" in args:
            continue   # the definition
        if args.startswith('REPO / ".venv-host"'):
            assert "base_python" in args
            continue   # the fallback when OpenFist's own cannot be had: agent_environment, nowhere else
        assert "new_venv_base(" in args, f"ensure_venv({args}) does not take its base from new_venv_base"
    assert len([a for a in calls if a.startswith('REPO / ".venv-host"')]) == 1, ".venv-host is made in one place"
    host = SRC[SRC.index("def agent_environment("):SRC.index("def new_venv_base(")]
    assert 'ensure_venv(REPO / ".venv-host"' in host and host.index("own_python_environment(") < host.index("ensure_venv(")


def test_the_agents_environment_is_made_before_the_tasks_start_the_agent():
    main = SRC[SRC.index("def main("):]
    assert main.index("agent_environment(") < main.index("supervise_native_services(")
    assert "python=agent_python" in main
    join = SRC[SRC.index("def join_fleet("):SRC.index("def claude_code_switch(")]
    assert "agent_environment(" in join and join.count("python=venv_python") == 2


def test_the_image_start_script_makes_its_venv_only_from_openfist_python():
    """PU5 part 4c (it tried OpenFist's interpreters first since PU1c; now only them): tests/test_pu5_image_floor.py."""
    ps1 = (REPO / "scripts" / "start-image-backend.ps1").read_text(encoding="utf-8")
    body = ps1[ps1.index("function Find-ImagePython"):ps1.index("if ($InstallDeps -or")]
    assert "interpreter --minor $imageMinor" in body and "pyenv" not in ps1 and "& py " not in ps1
