"""Wishlist W3.2 (REQUIREMENTS 11eo): services -- started for a task, known to be ready, stopped by their lease.

"Done means" (PLAN 10am.4): a task starts a web server, waits for its port, fetches from it and stops it; an expired
lease leaves no process of the tree; a second start of a running name is a 409 naming it. The real processes are in
tests/integration/test_host_agent_live.py; here the job layer is the W2 Fake, so every rule is checked fast.
"""
from __future__ import annotations

import json
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("pydantic")
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(REPO / "tests"))
import host_jobs as J  # noqa: E402
import job_tools as JT  # noqa: E402
import services as SV  # noqa: E402
import tool_specs as TS  # noqa: E402
from test_w2_jobs import Fake  # noqa: E402


@pytest.fixture()
def fake(tmp_path, monkeypatch):
    f = Fake(tmp_path)
    JT.bind(JT.Context(tmp_path, "boot1", start_job=f.start, presence=lambda: f.presence_value))
    killed = []

    def kill(a):
        f.end(a.id, 137)
        killed.append(a.id)
        return {"ok": True, "processes_ended": 1, "how": "job object"}
    monkeypatch.setattr(JT, "job_kill", kill)
    monkeypatch.setattr(SV, "BLOCK_SECONDS", 1.5)
    f.killed = killed
    yield f
    JT.CTX = None


def call(_tool, **args):
    return TS.REGISTRY[_tool].handler(TS.validate(_tool, args))


def _log(f, stamp, text):
    with open(f.base / f"job-{stamp}.log", "ab") as fh:
        fh.write(text.encode())


def test_ready_needs_exactly_one_test_and_http_must_be_this_machine():
    for bad in ({}, {"log": "x", "port": 80}, {"http": "http://192.168.1.9:8080/"}, {"http": "file:///etc/passwd"}, {"log": "("}):
        with pytest.raises(TS.ToolArgsError):
            TS.validate("service_start", {"name": "api", "script": "x", "ready": bad})
    TS.validate("service_start", {"name": "api", "script": "x", "ready": {"http": "http://127.0.0.1:8000/health"}})
    with pytest.raises(TS.ToolArgsError):
        TS.validate("service_start", {"name": "../evil", "script": "x", "ready": {"port": 1}})


def test_a_service_is_ready_when_its_log_says_so_and_then_stopped(fake):
    def later():
        time.sleep(0.4)
        stamp = fake.started[0][0]
        _log(fake, stamp, "loading...\nSERVER_READY port=7777\n")
    threading.Thread(target=later, daemon=True).start()
    out = call("service_start", name="game-server", script="run", ready={"log": r"SERVER_READY port=\d+"})
    assert out["ready"] is True and out["ready_after_seconds"] >= 0.3
    st = call("service_status", name="game-server")
    assert st["running"] and st["ready"] and st["lease_minutes_left"] > 59
    logs = call("service_logs", name="game-server")
    assert "SERVER_READY" in logs["text"] and logs["next_offset"] > 0
    stop = call("service_stop", name="game-server")
    assert stop["ok"] and fake.killed == [out["job"]]
    assert call("service_status", name="game-server")["running"] is False


def test_a_second_start_of_a_running_name_is_a_409_naming_it(fake):
    threading.Timer(0.2, lambda: _log(fake, fake.started[0][0], "READY\n")).start()
    first = call("service_start", name="api", script="run", ready={"log": "READY"})
    with pytest.raises(JT.ToolError) as e:
        call("service_start", name="api", script="run", ready={"log": "READY"})
    assert e.value.status == 409 and e.value.extra["job"] == first["job"] and len(fake.started) == 1


def test_a_service_that_exits_before_it_is_ready_says_so_with_its_log(fake):
    def die():
        time.sleep(0.3)
        fake.end(fake.started[0][0], 2, "Error: port in use\n")
    threading.Thread(target=die, daemon=True).start()
    with pytest.raises(JT.ToolError) as e:
        call("service_start", name="api", script="run", ready={"log": "READY"})
    assert e.value.status == 409 and e.value.extra["exit_code"] == 2 and "port in use" in e.value.extra["log_tail"]


def test_not_ready_in_time_is_stopped_and_a_long_start_goes_on_with_service_wait(fake):
    with pytest.raises(JT.ToolError) as e:
        call("service_start", name="slow", script="run", ready={"log": "NEVER"}, ready_timeout=0.6)
    assert e.value.status == 504 and fake.killed == [fake.started[0][0]]
    out = call("service_start", name="slower", script="run", ready={"log": "READY"}, ready_timeout=30)
    assert out["ready"] is False and out["still_starting"] is True                    # the call waited 1.5 s, not 30
    _log(fake, out["job"], "READY\n")
    assert call("service_wait", name="slower", timeout=5)["ready"] is True


def test_a_port_already_open_is_refused_before_anything_starts(fake):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    port = s.getsockname()[1]
    try:
        with pytest.raises(JT.ToolError) as e:
            call("service_start", name="api", script="run", ready={"port": port})
        assert e.value.status == 409 and str(port) in e.value.detail and fake.started == []
    finally:
        s.close()


def test_the_lease_ends_a_forgotten_service_and_the_pump_keeps_the_ready_deadline(fake, monkeypatch):
    threading.Timer(0.2, lambda: _log(fake, fake.started[0][0], "READY\n")).start()
    out = call("service_start", name="forgotten", script="run", ready={"log": "READY"}, lease_minutes=1)
    starting = call("service_start", name="never-ready", script="run", ready={"log": "NEVER"}, ready_timeout=30)
    assert starting["still_starting"]
    later = time.time() + 120
    monkeypatch.setattr(SV.time, "time", lambda: later)                               # two minutes on
    SV._last_expire = 0.0
    ended = SV.expire_once(now=later)
    assert set(ended) == {out["job"], starting["job"]} and set(fake.killed) == set(ended)
    rec = J.get(fake.base, out["job"], boot="boot1")
    assert rec["service"]["ended_by"] == "lease ended"
    assert J.get(fake.base, starting["job"], boot="boot1")["service"]["ended_by"] == "not ready in time"


def test_a_scoped_key_sees_only_its_own_services(fake):
    threading.Timer(0.2, lambda: _log(fake, fake.started[0][0], "READY\n")).start()
    call("service_start", name="owners", script="run", ready={"log": "READY"})
    JT.CTX.caller = lambda: "k1a2b3"
    assert call("service_list")["services"] == []
    with pytest.raises(JT.ToolError) as e:
        call("service_stop", name="owners")
    assert e.value.status == 404


def test_settling_a_job_never_writes_back_a_stale_copy_over_an_annotation(tmp_path):
    """2026-11-28, the live harness: a reader settled a job from the copy it had loaded and wrote it back, losing the
    `service` annotation made meanwhile (ended_by: "lease ended" vanished). Settling applies only its own keys."""
    J.record_start(tmp_path, "20261128-000000-001", pid=0, label="svc", holds=[], cwd="", language="python", wrapped=True)
    stale = json.loads((tmp_path / "job-20261128-000000-001.json").read_text())        # a reader loads it...
    assert J.annotate(tmp_path, "20261128-000000-001", service={"name": "x", "ended_by": "lease ended"})   # ...meanwhile
    merged = J._save_settled(tmp_path, "20261128-000000-001", {**stale, "ended": 1.0, "exit_code": 137})
    on_disk = json.loads((tmp_path / "job-20261128-000000-001.json").read_text())
    for rec in (merged, on_disk):
        assert rec["service"]["ended_by"] == "lease ended" and rec["exit_code"] == 137 and rec["ended"] == 1.0
    assert J.pin(tmp_path, "20261128-000000-001") and json.loads((tmp_path / "job-20261128-000000-001.json").read_text())["service"]


def test_a_wrapper_that_writes_its_exit_file_between_the_two_looks_still_gets_its_exit_code(tmp_path, monkeypatch):
    """2026-11-28, the full suite: a standard-user push (no handle in the agent) was settled with no exit code; its exit
    file said 0. The exit file was read (absent), the wrapper wrote it and exited, then the pid was found dead."""
    stamp = "20261128-000000-002"
    J.record_start(tmp_path, stamp, pid=424242, label="git push", holds=[], cwd="", language="powershell", wrapped=True)
    real_read = J.read_exit
    calls = {"n": 0}

    def racing_read(base, s):
        calls["n"] += 1
        if calls["n"] == 1:
            (tmp_path / f"job-{s}.exit").write_text(json.dumps({"exit_code": 0, "ended": 2.0}))   # written just after the look
            return None
        return real_read(base, s)
    monkeypatch.setattr(J, "read_exit", racing_read)
    monkeypatch.setattr(J, "pid_state", lambda pid: (False, None))                      # and then it was gone
    rec = J.get(tmp_path, stamp)
    assert rec["exit_code"] == 0 and rec["exit_source"] == "exit_file", rec


def test_a_record_settled_before_its_exit_file_heals_when_read_again(tmp_path):
    stamp = "20261128-000000-003"
    J.record_start(tmp_path, stamp, pid=0, label="git push", holds=[], cwd="", language="powershell", wrapped=True)
    J._save_settled(tmp_path, stamp, {**json.loads((tmp_path / f"job-{stamp}.json").read_text()), "ended": 1.0, "exit_code": None,
                                       "exit_note": "ended without reporting an exit code (stopped from outside?)"})
    (tmp_path / f"job-{stamp}.exit").write_text(json.dumps({"exit_code": 0, "ended": 1.5}))
    rec = J.get(tmp_path, stamp)
    assert rec["exit_code"] == 0 and "after the job was first settled" in rec["exit_note"]
