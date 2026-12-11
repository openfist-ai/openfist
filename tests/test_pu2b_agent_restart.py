"""10bc PU2b part 2: the host agent restarts itself under its supervisor at a quiet minute, and follows OpenFist's Python.

All on fakes: no task is registered, no agent is restarted, no git or PowerShell runs.
"""
from __future__ import annotations

import io
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("pydantic")

REPO = Path(__file__).resolve().parent.parent
AGENT_DIR = REPO / "host-control-agent"
sys.path.insert(0, str(AGENT_DIR))
import agent_restart as AR  # noqa: E402
import tool_specs as TS  # noqa: E402


def _read(rel: str) -> str:
    return io.open(REPO / rel, encoding="utf-8").read()


class Clock:
    def __init__(self) -> None:
        self.t = 1_800_000_000.0

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


def _cp(code=0, out="", err=""):
    return SimpleNamespace(returncode=code, stdout=out, stderr=err)


@pytest.fixture
def r(tmp_path):
    rs = AR.Restarter()
    clock = Clock()
    rs.now, rs.sleep = clock.now, clock.sleep
    rs.clock = clock
    rs.env = {"OPENFIST_SUPERVISED_BY": "task:4242"}
    rs.platform = "win32"
    rs.python = str(tmp_path / "envs" / "host-3.13.15" / "Scripts" / "python.exe")
    rs.engine = lambda: 4242
    rs.calls = []
    rs.jobs = []
    rs.git = _cp(0, "")

    def run(argv, **kw):
        rs.calls.append(argv)
        if argv[0] == "git":
            if isinstance(rs.git, Exception):
                raise rs.git
            return rs.git
        return _cp(0, "started\n")
    rs.run = run
    rs.popen = lambda argv, **kw: rs.calls.append(("popen", argv, kw))
    rs.spawned = []
    rs.spawn = lambda target, args: rs.spawned.append((target, args))
    rs.bind(tmp_path, tmp_path / "evaluation" / "agent-restart.json", running_jobs=lambda: list(rs.jobs),
            boot=lambda: {"id": "boot-old"}, setting=lambda n, d: rs.settings.get(n, d))
    rs.settings = {}
    return rs


def _run_waiter(rs):
    target, args = rs.spawned.pop()
    return target(*args)


# --------------------------------------------------------------------------- who may restart
def test_the_marker_names_the_supervisor():
    assert AR.marker({"OPENFIST_SUPERVISED_BY": "task:123"}) == {"by": "task", "pid": 123}
    assert AR.marker({"OPENFIST_SUPERVISED_BY": "launchd"}) == {"by": "launchd"}
    assert AR.marker({})["by"] == "" and AR.marker({"OPENFIST_SUPERVISED_BY": "task:x"})["by"] == ""


def test_only_the_task_s_own_launcher_is_supervised(r):
    assert r.supervision()["supervised"] is True
    r.engine = lambda: 999
    s = r.supervision()
    assert s["supervised"] is False and "999" in s["why"] and "4242" in s["why"]
    r.engine = lambda: None
    assert "not running" in r.supervision()["why"]
    r.platform = "linux"
    assert r.supervision()["supervised"] is False


def test_staging_or_a_start_by_hand_is_refused_and_says_why(r):
    r.env = {}
    out = r.request("try")
    assert out["ok"] is False and "staging" in out["refused"]
    assert r.spawned == [] and not r.state_path.exists()


def test_launchd_is_the_mac_s_supervisor(r):
    r.env, r.platform = {"OPENFIST_SUPERVISED_BY": "launchd"}, "darwin"
    assert r.supervision()["supervised"] is True
    r.platform = "linux"
    assert r.supervision()["supervised"] is False


# --------------------------------------------------------------------------- a quiet minute, then the hand-off
def test_a_request_waits_for_a_quiet_minute_then_hands_off_to_the_restart_task(r):
    r.jobs = [{"id": "j1", "label": "night", "running": True}]
    out = r.request("python switch", quiet_seconds=60)
    assert out["ok"] and out["pending"]["reason"] == "python switch"
    st = json.loads(r.state_path.read_text(encoding="utf-8"))
    assert st["state"] == "waiting" and st["boot_before"] == "boot-old" and st["python_before"] == r.python
    start = r.clock.t
    seen = {"n": 0}
    real_busy = r.busy

    def busy():
        seen["n"] += 1
        if seen["n"] == 3:
            r.jobs = []                        # the job ends; the quiet minute starts now
        return real_busy()
    r.busy = busy
    res = _run_waiter(r)
    assert res["state"] == "handed_off"
    assert r.clock.t - start >= 60 + 2 * AR.POLL_SECONDS
    ps = [c for c in r.calls if c[0] == "powershell"]
    assert len(ps) == 1 and AR.RESTART_TASK in ps[0][-1] and "restart-host-agent.ps1" in ps[0][-1]
    assert "Register-ScheduledTask" in ps[0][-1] and "Start-ScheduledTask" in ps[0][-1]
    st = json.loads(r.state_path.read_text(encoding="utf-8"))
    assert st["state"] == "handed_off" and st["handed_off"] and r.pending is None


def test_uncommitted_agent_code_holds_the_restart(r):
    r.git = _cp(0, " M host-control-agent/agent_restart.py\n")
    assert "uncommitted agent code" in r.busy()
    git = [c for c in r.calls if c[0] == "git"][0]
    assert "status" in git and "host-control-agent" in git and "scripts/start-host-control.ps1" in git
    r.git = _cp(128, "", "fatal: not a git repository")
    assert r.busy() is None                                   # an install without git history: nothing to protect
    r.git = FileNotFoundError("git")
    assert r.busy() is None
    r.git = _cp(1, "", "index locked")
    assert r.busy() == "could not read git status"           # could not tell = wait


def test_no_quiet_minute_gives_up_and_says_why(r):
    r.jobs = [{"id": "j1", "label": "forever", "running": True}]
    r.request("x", quiet_seconds=60, give_up_minutes=1)
    res = _run_waiter(r)
    assert res["state"] == "gave_up" and "forever" in res["error"]
    assert not [c for c in r.calls if c[0] == "powershell"]
    assert json.loads(r.state_path.read_text(encoding="utf-8"))["state"] == "gave_up"


def test_one_request_at_a_time_and_cancel_drops_it(r):
    r.request("a")
    assert "already_pending" in r.request("b")
    out = r.cancel()
    assert out["cancelled"] is True and r.pending is None
    assert _run_waiter(r) == {"state": "cancelled"}
    assert not [c for c in r.calls if c[0] == "powershell"]
    assert r.cancel()["cancelled"] is False


def test_supervision_is_checked_again_before_the_hand_off(r):
    r.request("x", quiet_seconds=10)
    r.engine = lambda: 7
    res = _run_waiter(r)
    assert res["state"] == "refused" and not [c for c in r.calls if c[0] == "powershell"]


def test_a_failed_hand_off_is_recorded(r):
    r.run = lambda argv, **kw: _cp(1, "", "access denied") if argv[0] == "powershell" else _cp(0, "")
    r.request("x", quiet_seconds=10)
    res = _run_waiter(r)
    assert res["state"] == "failed" and "access denied" in res["error"]


def test_the_mac_hands_off_to_its_script_in_a_session_of_its_own(r):
    r.env, r.platform = {"OPENFIST_SUPERVISED_BY": "launchd"}, "darwin"
    r.request("x", quiet_seconds=10)
    assert _run_waiter(r)["state"] == "handed_off"
    popen = [c for c in r.calls if c[0] == "popen"][0]
    assert popen[1][0] == "bash" and popen[1][1].endswith("restart-host-agent.sh") and popen[2]["start_new_session"] is True


def test_the_restart_task_s_paths_come_from_the_install_and_are_quoted():
    text = AR.restart_task_script(Path("C:/it's here/openfist"))
    assert "it''s here" in text and "-RunLevel Highest" in text and "-Force" in text
    assert "New-ScheduledTaskTrigger" not in text                  # on demand only


# --------------------------------------------------------------------------- following OpenFist's Python
def _pointer(r, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("", encoding="utf-8")
    p = r.root / ".openfist-python" / "agent-python.txt"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(str(target).replace("\\", "/") + "\n", encoding="utf-8")


def test_a_switch_is_followed_once_per_pointer(r, tmp_path):
    new = tmp_path / "envs" / "host-3.13.18" / "Scripts" / "python.exe"
    _pointer(r, new)
    out = r.follow_once()
    assert out["ok"] and out["pending"]["source"] == "pointer" and "3.13.18" in out["pending"]["reason"]
    assert AR.same_path(json.loads(r.state_path.read_text(encoding="utf-8"))["followed"], new)
    r.cancel()
    assert r.follow_once() is None                           # a fallback start on the PC's Python does not loop


def test_no_follow_when_the_pointer_is_the_running_python_off_or_unsupervised(r, tmp_path):
    _pointer(r, Path(r.python))
    assert r.follow_once() is None
    _pointer(r, tmp_path / "envs" / "host-3.13.18" / "Scripts" / "python.exe")
    r.settings = {"OPENFIST_AGENT_FOLLOW_PYTHON": "off"}
    assert r.follow_once() is None
    r.settings, r.env = {}, {}
    assert r.follow_once() is None and r.spawned == []


def test_a_pointer_follow_that_gave_up_may_ask_again(r, tmp_path):
    _pointer(r, tmp_path / "envs" / "host-3.13.18" / "Scripts" / "python.exe")
    r.jobs = [{"id": "j", "label": "long", "running": True}]
    out = r.follow_once()
    assert out["ok"]
    target, args = r.spawned.pop()
    pending, cancel, _ = args
    target(pending, cancel, r.clock.t + 30)
    assert json.loads(r.state_path.read_text(encoding="utf-8"))["followed"] is None


def test_same_path_reads_windows_spellings_as_one():
    assert AR.same_path("D:/x/Envs/python.exe", "d:\\x\\envs\\python.exe")
    assert not AR.same_path("", "") and not AR.same_path("D:/a/python.exe", "D:/b/python.exe")


def test_the_new_agent_writes_its_boot_into_a_restart_in_flight(r):
    r.save(state="restarting", boot_before="boot-old", boot_after=None)
    r.boot = lambda: {"id": "boot-new"}
    r.note_boot()
    st = r.load()
    assert st["boot_after"] == "boot-new" and st["python_after"] == r.python
    r.save(state="waiting")
    r.note_boot()
    assert r.load()["state"] == "interrupted"


# --------------------------------------------------------------------------- the tool, the launchers, the scripts
def test_the_tool_is_typed_and_owner_only():
    spec = TS.REGISTRY["agent_restart"]
    assert spec.owner_only and not spec.read_only
    assert TS.validate("agent_restart", {}).action == "status"
    with pytest.raises(TS.ToolArgsError):
        TS.validate("agent_restart", {"action": "now"})
    with pytest.raises(TS.ToolArgsError):
        TS.validate("agent_restart", {"action": "request", "quiet_seconds": 1})
    host = _read("host-control-agent/host_control_main.py")
    assert "import agent_restart" in host and "RESTARTER.bind(" in host and "RESTARTER.note_boot()" in host


def test_the_start_scripts_set_the_marker_only_for_the_supervised_agent():
    ps = _read("scripts/start-host-control.ps1")
    block = ps[ps.index('$env:OPENFIST_SUPERVISED_BY = ""'):ps.index("# -Background: start the agent detached")]
    assert "-not $Staging" in block and "GetRunningTasks(1)" in block and "$r.EnginePID -eq $PID" in block
    assert '"task:$PID"' in block and "\\OpenFist\\OpenFist Host Control" in block
    assert ps.index('$env:OPENFIST_SUPERVISED_BY = ""') < ps.index("& $py host_control_main.py")
    sh = _read("scripts/start-host-control.sh")
    i = sh.index("unset OPENFIST_SUPERVISED_BY")
    assert 'if [[ "${STAGING}" == "true" ]]; then' in sh[i - 200:i] and i < sh.index("host_control_main.py")
    assert '"OPENFIST_SUPERVISED_BY": "launchd"' in _read("scripts/macos_services.py")


def test_the_restart_scripts_are_twins_and_name_the_same_tasks():
    ps = _read("scripts/restart-host-agent.ps1")
    sh = _read("scripts/restart-host-agent.sh")
    assert f'$taskName = "{AR.HOST_TASK}"' in ps and '$taskPath = "\\OpenFist\\"' in ps
    assert "Stop-ScheduledTask" in ps and "Start-ScheduledTask" in ps and "agent_boot.id" in ps
    assert f'LABEL="{AR.MAC_LABEL}"' in sh and "launchctl kickstart -k" in sh
    for text in (ps, sh):
        assert "agent-restart.json" in text and "state = \"done\"" in text.replace("state=done", 'state = "done"')
        assert "8091" in text and "180" in text
    uninstall = _read("scripts/install-services.ps1")
    assert f'"{AR.RESTART_TASK}"' in uninstall


def test_no_restart_door_thread_keeps_a_test_process_alive():
    stop = threading.Event()
    stop.set()
    rs = AR.Restarter()
    rs.run_forever(stop)                                      # returns at once when told to stop
