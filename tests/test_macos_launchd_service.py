"""11dr: on a Mac the host agent is supervised by launchd, like the Task Scheduler job on Windows.

2026-10-25, [stated] "I want a way this agent to run always. if I restart the computer, make sure
Claude can always run commands just like this." The Mac's agent had been a nohup child of
start-stack.sh: gone after a restart or logout, nothing to bring it back, and started before the
install generated its key, so it answered with none.
"""
from __future__ import annotations

import importlib.util
import plistlib
import re
import sys
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("openfist_macos_services_11dr", REPO / "scripts" / "macos_services.py")
assert SPEC and SPEC.loader
svc = importlib.util.module_from_spec(SPEC)
sys.modules["openfist_macos_services_11dr"] = svc
SPEC.loader.exec_module(svc)

ISPEC = importlib.util.spec_from_file_location("openfist_install_11dr", REPO / "scripts" / "install.py")
assert ISPEC and ISPEC.loader
install = importlib.util.module_from_spec(ISPEC)
sys.modules["openfist_install_11dr"] = install
ISPEC.loader.exec_module(install)

SH = (REPO / "scripts" / "start-stack.sh").read_text(encoding="utf-8")
ROOT = PurePosixPath("/somewhere/openfist")   # launchd paths are POSIX; the suite also runs on Windows (11dr.1)
HOME = PurePosixPath("/Users/someone")


def _plist(python_dir="/Users/someone/.pyenv/versions/3.11.9/bin"):
    return plistlib.loads(svc.plist_for(ROOT, HOME, python_dir))


def test_the_job_starts_at_login_and_comes_back_whenever_it_exits():
    p = _plist()
    assert p["Label"] == "com.openfist.host-control"
    assert p["RunAtLoad"] is True, "starts at login (and when registered)"
    assert p["KeepAlive"] is True, "launchd restarts it whenever it exits"
    assert p["ThrottleInterval"] >= 5, "a broken build cannot spin"


def test_it_runs_the_same_start_script_with_the_agents_interpreter_first_on_path():
    p = _plist()
    assert p["ProgramArguments"] == ["/bin/bash", str(ROOT / "scripts" / "start-host-control.sh")]
    assert p["WorkingDirectory"] == str(ROOT / "host-control-agent")
    path = p["EnvironmentVariables"]["PATH"].split(":")
    assert path[0] == "/Users/someone/.pyenv/versions/3.11.9/bin", "launchd's bare PATH would not find the agent's python"
    assert "/usr/bin" in path and "/bin" in path
    assert p["StandardOutPath"] == p["StandardErrorPath"] == str(ROOT / ".openfist-host-control.log")


def test_the_plist_holds_no_secret():
    raw = svc.plist_for(ROOT, HOME, "/x/bin").decode()
    assert "API_KEY" not in raw and "TOKEN" not in raw, "the key stays in .env; the start script loads it"


def test_no_install_path_is_typed_anywhere():
    src = (REPO / "scripts" / "macos_services.py").read_text(encoding="utf-8")
    assert not re.search(r"/Users/[a-z]", src), "11q: every path derives from the checkout and $HOME"
    other = plistlib.loads(svc.plist_for(Path("/elsewhere/of"), HOME, "/x/bin"))
    assert other["ProgramArguments"][1] == "/elsewhere/of/scripts/start-host-control.sh"


def test_the_venv_wins_when_the_installer_built_one(tmp_path):
    py = tmp_path / ".venv-host" / "bin" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("")
    assert svc.agent_python(tmp_path) == str(py)


def test_an_unsupervised_copy_is_handed_over_and_launchds_own_is_kept():
    assert svc.handover_pids([57748], None) == [57748], "the old nohup agent is stopped"
    assert svc.handover_pids([57748, 61000], 61000) == [57748]
    assert svc.handover_pids([61000], 61000) == [], "never the supervised one"


def test_start_stack_never_starts_a_second_copy_beside_launchd():
    body = SH[SH.index("ensure_host_control_agent() {"):]
    body = body[:body.index("\n}\n")]
    mac = body.index('if [[ "$(uname)" == "Darwin" ]]')
    assert "com.openfist.host-control" in body[mac:]
    assert "install-services.sh" in body[mac:], "an unregistered Mac registers itself (self-heal)"
    assert "launchctl kickstart" in body[mac:], "a registered one that is down is restarted by launchd"
    assert mac < body.index("nohup"), "the Mac branch returns before the unsupervised start"


def test_the_installer_registers_launchd_after_the_venv_on_a_mac(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(install, "IS_MAC", True)
    monkeypatch.setattr(install, "IS_WINDOWS", False)
    monkeypatch.setattr(install, "own_python_environment", lambda *a, **k: None)   # PU1c: no real build in a test
    monkeypatch.setattr(install, "ensure_venv", lambda *a, **k: tmp_path / "python")
    monkeypatch.setattr(install, "pip_install", lambda *a, **k: install.subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(install, "run", lambda cmd, **k: calls.append(list(cmd)) or install.subprocess.CompletedProcess(cmd, 0, "", ""))
    monkeypatch.setattr(install, "start_detached", lambda *a, **k: calls.append(["DETACHED"]))
    report = install.Report()
    install.install_host_agent("python3", {}, report, start=True)
    assert any(c[:1] == ["bash"] and c[1].endswith("install-services.sh") for c in calls), calls
    assert ["DETACHED"] not in calls, "launchd starts it; the installer does not start a copy of its own"
