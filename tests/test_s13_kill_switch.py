"""11fd -- wishlist S13: one kill switch.

"Always" (11fa) is only safe to give an agent that can be stopped at once. "stop everything" (a button, the phone,
the words) stops every open task, kills the host jobs OpenFist's own runner started (as trees, job_kill), leaves the
owner's and outside agents' jobs alone and lists them, pauses schedules and watchers, and says what it stopped --
in under 5 s (the wishlist's drill). "resume schedules" turns them back on; "lock everything down" also revokes
every scoped key.
"""
import asyncio
import io
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import kill_switch as K  # noqa: E402
import scheduler  # noqa: E402
import task_engine  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
UI = io.open(REPO / "openfist-service" / "static" / "main-ui.js", encoding="utf-8").read()
HTML = io.open(REPO / "openfist-service" / "static" / "index.html", encoding="utf-8").read()


class Ports:
    def __init__(self, db, jobs, keys=()):
        self.db_path, self.jobs, self.keys, self.calls = db, list(jobs), list(keys), []

    async def execute_tool(self, tool, args, timeout_seconds=60):
        self.calls.append((tool, dict(args)))
        if tool == "jobs_list":
            return {"ok": True, "result": {"ok": True, "jobs": self.jobs}}
        if tool == "job_kill":
            return {"ok": True, "result": {"ok": True, "id": args["id"]}}
        if tool == "key_list":
            return {"ok": True, "result": {"ok": True, "keys": self.keys}}
        if tool == "key_revoke":
            return {"ok": True, "result": {"ok": True}}
        return {"ok": False, "error": "unexpected"}


@pytest.mark.parametrize("goal,op", [("stop everything", "stop"), ("Stop everything now!", "stop"), ("emergency stop", "stop"), ("kill switch", "stop"),
                                     ("stop all tasks and jobs", "stop"), ("lock everything down", "lockdown"), ("revoke all outside keys", "lockdown"),
                                     ("resume schedules", "resume"), ("resume everything", "resume")])
def test_the_words(goal, op):
    assert K.parse_request(goal) == {"op": op}


@pytest.mark.parametrize("goal", ["stop the spooler service", "stop task 3", "stop recording", "everything is fine", "stop everything and tell me a joke"])
def test_not_the_switch(goal):
    assert K.parse_request(goal) is None


def test_stop_everything_stops_tasks_openfists_jobs_and_schedules_in_under_five_seconds(tmp_path):
    db = str(tmp_path / "m.db")
    a = task_engine.create(db, "research lawn mowers")
    b = task_engine.create(db, "write the move plan")
    task_engine._set(db, b["id"], status="running", steps=3)
    done = task_engine.create(db, "old thing")
    task_engine._set(db, done["id"], status="done")
    scheduler.add_schedule(db, "brief.daily", "daily", 7, 0, "UTC")
    jobs = [{"id": "j1", "label": "code test (OpenFist)", "via": "runner"}, {"id": "j2", "label": "game capture"}, {"id": "j3", "label": "his backup"}]
    ports = Ports(db, jobs)
    out = asyncio.run(K.run_step({"args": {"op": "stop"}}, {}, run_id="1", ports=ports))
    assert out["ok"] and out["public"]["seconds"] < 5
    states = {t["id"]: t["status"] for t in task_engine.all_tasks(db)}
    assert states[a["id"]] == "stopped" and states[b["id"]] == "stopping" and states[done["id"]] == "done"
    assert ("job_kill", {"id": "j1"}) in ports.calls and not any(c == ("job_kill", {"id": "j2"}) or c == ("job_kill", {"id": "j3"}) for c in ports.calls)
    assert scheduler.paused(db) and scheduler.due(db, datetime.now(timezone.utc) + timedelta(days=2)) == []
    s = out["summary"]
    assert s.startswith("Stopped everything OpenFist was doing (") and f"task {a['id']} (research lawn mowers)" in s
    assert "code test (OpenFist)" in s and "Still running, not started by OpenFist (left alone): game capture, his backup" in s
    assert "resume schedules" in s and not any(t == "key_revoke" for t, _ in ports.calls), "stop is not a lockdown"


def test_resume_turns_schedules_back_on_and_leaves_tasks_stopped(tmp_path):
    db = str(tmp_path / "m.db")
    scheduler.add_schedule(db, "brief.daily", "daily", 7, 0, "UTC")
    scheduler.set_paused(db, True, "stop everything")
    out = asyncio.run(K.run_step({"args": {"op": "resume"}}, {}, run_id="1", ports=Ports(db, [])))
    assert not scheduler.paused(db) and scheduler.due(db, datetime.now(timezone.utc) + timedelta(days=2))
    assert out["summary"].startswith("Schedules and watchers are back on.")


def test_lockdown_also_revokes_every_scoped_key(tmp_path):
    db = str(tmp_path / "m.db")
    ports = Ports(db, [], keys=[{"id": "k_7f3a", "name": "Claude - GameProject"}, {"id": "master"}, {"id": "k_old", "revoked": True}])
    out = asyncio.run(K.run_step({"args": {"op": "lockdown"}}, {}, run_id="1", ports=ports))
    assert ("key_revoke", {"id": "k_7f3a"}) in ports.calls and len([c for c in ports.calls if c[0] == "key_revoke"]) == 1
    assert "Outside keys revoked: Claude - GameProject" in out["summary"]


def test_a_host_that_does_not_answer_does_not_stop_the_switch(tmp_path):
    db = str(tmp_path / "m.db")
    task_engine.create(db, "x")

    class Down(Ports):
        async def execute_tool(self, tool, args, timeout_seconds=60):
            raise ConnectionError("host agent unreachable")
    out = asyncio.run(K.run_step({"args": {"op": "stop"}}, {}, run_id="1", ports=Down(db, [])))
    assert not out["ok"] and "could not reach the host agent's jobs" in out["summary"]
    assert all(t["status"] == "stopped" for t in task_engine.all_tasks(db)) and scheduler.paused(db)


def test_it_is_wired_everywhere():
    assert "return credential_gate.compile_remote_restart(_og, host_tools_set) or kill_switch.compile_kill_switch(_og, host_tools_set) or " in MAIN and '"__kill_switch__": kill_switch.run_step' in MAIN
    assert 'host_jobs.annotate(base, stamp, via="runner")' in HOST
    assert 'id="stopEverythingBtn"' in HTML and "goalInput.value = 'stop everything';" in UI
    sched = io.open(REPO / "openfist-service" / "scheduler.py", encoding="utf-8").read()
    assert "if paused(db_path):" in sched and "triggers.list_triggers(db_path) and not paused(db_path)" in sched
