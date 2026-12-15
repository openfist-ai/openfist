"""11fd -- wishlist S13: one kill switch.

"Always" (11fa) is only safe to give an agent that can be stopped at once. "stop everything" (a button, the phone,
the words) stops every open task, kills the host jobs OpenFist's own runner started (as trees, job_kill), leaves the
owner's and outside agents' jobs alone and lists them, pauses schedules and watchers, and says what it stopped --
in under 5 s (the wishlist's drill). "resume schedules" turns them back on; "lock everything down" also revokes
every scoped key.
"""
import asyncio
import sqlite_conn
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

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("openfist-service/*.py",)

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
UI = io.open(REPO / "openfist-service" / "static" / "main-ui.js", encoding="utf-8").read()
HTML = io.open(REPO / "openfist-service" / "static" / "index.html", encoding="utf-8").read()


class Ports:
    """owner_ports, faked: `execute_tool` is the ordinary door, `execute_owner_tool` the owner's lane (KS1: the keys go
    only through the latter; the ordinary door refuses them, as the service's chokepoint does)."""
    def __init__(self, db, jobs, keys=(), revoke_fails=()):
        self.db_path, self.jobs, self.keys, self.calls, self.owner_calls = db, list(jobs), list(keys), [], []
        self.revoke_fails = set(revoke_fails)

    async def execute_tool(self, tool, args, timeout_seconds=60):
        self.calls.append((tool, dict(args)))
        if tool == "jobs_list":
            return {"ok": True, "result": {"ok": True, "jobs": self.jobs}}
        if tool == "job_kill":
            return {"ok": True, "result": {"ok": True, "id": args["id"]}}
        if tool in ("key_list", "key_revoke"):
            return {"ok": False, "refused": "owner_lane", "error": "the owner's lane only"}
        return {"ok": False, "error": "unexpected"}

    async def execute_owner_tool(self, tool, args, timeout_seconds=60):
        self.calls.append((tool, dict(args)))
        self.owner_calls.append(tool)
        if tool == "key_list":
            return {"ok": True, "result": {"ok": True, "keys": self.keys}}
        if tool == "key_revoke":
            hit = args["id"] not in self.revoke_fails
            return {"ok": hit, "result": {"ok": hit, "id": args["id"], "revoked": hit}}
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
    assert ("return credential_gate.compile_remote_restart(_og, host_tools_set) or kill_switch.compile_kill_switch(_og, host_tools_set, "
            "bool(get_observability_context().get(\"via_channel\"))) or ") in MAIN and '"__kill_switch__": kill_switch.run_step' in MAIN
    assert 'host_jobs.annotate(base, stamp, via="runner")' in HOST
    assert 'id="stopEverythingBtn"' in HTML and "goalInput.value = 'stop everything';" in UI
    sched = io.open(REPO / "openfist-service" / "scheduler.py", encoding="utf-8").read()
    assert "if paused(db_path):" in sched and "triggers.list_triggers(db_path) and not paused(db_path)" in sched


# ----------------------------------------------------------------------------- 10ba KS1: the keys, after the safety review
RUNNER = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()
KS = io.open(REPO / "openfist-service" / "kill_switch.py", encoding="utf-8").read()


def test_ks1_revoke_goes_only_through_the_owners_lane_and_each_is_a_ledger_line(tmp_path):
    import ledger
    db = str(tmp_path / "m.db")
    ports = Ports(db, [], keys=[{"id": "a1b2c3", "name": "Claude - repo", "tools": ["job_*"]}, {"id": "d4e5f6", "name": "old agent"},
                               {"id": "master"}, {"id": "0a0b0c", "revoked": True}], revoke_fails={"d4e5f6"})
    out = asyncio.run(K.run_step({"args": {"op": "lockdown"}}, {}, run_id="41", ports=ports))
    assert ports.owner_calls == ["key_list", "key_revoke", "key_revoke"]                  # both through the owner's door
    assert not any(t.startswith("key_") for t, _ in ports.calls if t not in ports.owner_calls)
    rows = [r for r in ledger.recent(db, hours=1) if r["action"] == "kill_switch.key_revoke"]
    assert len(rows) == 2 and {r["ok"] for r in rows} == {0, 1} or {bool(r["ok"]) for r in rows} == {True, False}
    assert all(r["source"] == "owner" and r["run_id"] == "41" for r in rows)
    assert "Outside keys revoked: Claude - repo" in out["summary"] and "Could not stop: key old agent" in out["summary"] and not out["ok"]


def test_ks1_key_list_keeps_names_and_scopes_never_a_secret(tmp_path):
    db = str(tmp_path / "m.db")
    leaky = {"id": "a1b2c3", "name": "agent", "tools": ["file_*"], "revoked": False, "salt": "s4lt", "hash": "h" * 64, "sign": "z" * 64,
             "secret": "ofk_a1b2c3_SECRETSECRET", "key": "ofk_a1b2c3_SECRETSECRET"}
    assert K.public_key(leaky) == {"id": "a1b2c3", "name": "agent", "tools": ["file_*"], "revoked": False}
    ports = Ports(db, [], keys=[leaky])
    out = asyncio.run(K.run_step({"args": {"op": "lockdown"}}, {}, run_id="42", ports=ports))
    import ledger, sqlite3
    with sqlite_conn.connect(db) as conn:
        blob = "\n".join(str(r) for r in conn.execute("SELECT summary, detail_json FROM ledger").fetchall())
    for secret in ("SECRETSECRET", "s4lt", "h" * 64, "z" * 64):
        assert secret not in blob and secret not in out["summary"] and secret not in str(out["public"])


def test_ks1_not_from_the_phone(tmp_path):
    db = str(tmp_path / "m.db")
    wf = K.compile_kill_switch("lock everything down", set(), via_channel=True)
    assert wf["inputs"] == {"op": "lockdown", "via_channel": True}
    assert K.compile_kill_switch("stop everything", set())["inputs"] == {"op": "stop"}
    ports = Ports(db, [{"id": "j1", "label": "x", "via": "runner"}], keys=[{"id": "a1b2c3", "name": "agent"}])
    out = asyncio.run(K.run_step(wf["steps"][0], wf, run_id="43", ports=ports))
    assert ports.owner_calls == [] and ("job_kill", {"id": "j1"}) in ports.calls        # the phone still stops everything
    assert "not revoked from the phone" in out["summary"] and "lock everything down" in out["summary"] and scheduler.paused(db)


def test_ks1_without_the_owners_lane_nothing_is_revoked(tmp_path):
    class NoOwner:
        def __init__(self, db):
            self.db_path, self.calls = db, []

        async def execute_tool(self, tool, args, timeout_seconds=60):
            self.calls.append(tool)
            return {"ok": True, "result": {"ok": True, "jobs": [], "keys": [{"id": "a1b2c3"}]}}
    ports = NoOwner(str(tmp_path / "m.db"))
    out = asyncio.run(K.run_step({"args": {"op": "lockdown"}}, {}, run_id="44", ports=ports))
    assert "key_list" not in ports.calls and "key_revoke" not in ports.calls and "owner's lane is not available" in out["summary"]


def test_ks1_revoke_only_owner_lane_only_wired():
    # the service: both tools in the owner's lane set (refused at the chokepoint off the owner's path), never plannable
    lane = MAIN[MAIN.index("_OWNER_LANE_TOOLS = {"):MAIN.index("\n", MAIN.index("_OWNER_LANE_TOOLS = {"))]
    assert '"key_list", "key_revoke"' in lane and "key_create" not in lane
    plannable = MAIN[MAIN.index("DEFAULT_AGENT_HOST_TOOLS = os.getenv("):MAIN.index("DEFAULT_AGENT_HOST_TOOLS = os.getenv(") + 4000]
    assert "key_" not in plannable.split("\n\n")[0]
    always = MAIN[MAIN.index("ALWAYS_AVAILABLE_HOST_TOOLS = ("):MAIN.index(")", MAIN.index("ALWAYS_AVAILABLE_HOST_TOOLS = ("))]
    assert "key_" not in always
    # the switch reaches the keys only through the owner's door, and never mints one
    import re as _re
    assert 'ports.execute_owner_tool(tool="key_list"' in KS and 'ports.execute_owner_tool(tool="key_revoke"' in KS
    assert not _re.search(r"[^_]execute_tool\(tool=\"key_", KS) and not _re.search(r"[\"']key_create[\"']", KS)
    # the runner: list + revoke forwarded on the owner's lane; key_create never, whatever an opt-in list says (subtracted last)
    assert 'OWNER_LANE_HOST_TOOLS |= {"key_list", "key_revoke"}' in RUNNER and 'NEVER_FORWARDED_HOST_TOOLS = {"key_create"}' in RUNNER
    after = RUNNER[RUNNER.index("ALLOWED_HOST_TOOLS = parse_allowed_host_tools()"):]
    assert after.split("\n")[1].startswith("ALLOWED_HOST_TOOLS -= NEVER_FORWARDED_HOST_TOOLS")
    assert "ALLOWED_HOST_TOOLS |=" not in after and "ALLOWED_HOST_TOOLS.add(" not in after
    svc = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in (REPO / "openfist-service").glob("*.py"))
    assert not _re.search(r"[\"']key_create[\"']", svc), "nothing in the service may mint a key"


def test_ks1_the_runner_refuses_key_create_even_when_an_opt_in_list_names_it(monkeypatch):
    import importlib
    sys.path.insert(0, str(REPO / "openfist-runner"))
    monkeypatch.setenv("OPENFIST_ALLOWED_HOST_TOOLS", "key_create,key_list,file_search")
    sys.modules.pop("runner_main", None)
    R = importlib.import_module("runner_main")
    try:
        assert "key_create" not in R.ALLOWED_HOST_TOOLS and {"key_list", "key_revoke"} <= R.ALLOWED_HOST_TOOLS
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as err:
            R.execute_tool(R.ToolRequest(tool="key_create", args={"name": "x", "tools": ["*"]}))
        assert err.value.status_code == 403
    finally:
        sys.modules.pop("runner_main", None)
