"""Wishlist W3.8 (E2, E3; REQUIREMENTS 11ew, PLAN 10am.7): sleeping until something happens, and the interrupt budget.

Done means: a task sleeps on a job without holding the worker (another task runs meanwhile, no model call while
asleep) and wakes when the job ends; a long test run sleeps on its job and the parsed result arrives as if it had
waited; a question with a default is not a dead end -- unanswered in time, or over the day's budget, the default is
taken and written in STATUS.md for the owner to overrule.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "tests"))
import projects as PJ  # noqa: E402
import test_tasks as TTT  # noqa: E402
import test_w37_code_worker as W37  # noqa: E402
import task_engine as E  # noqa: E402
import task_wait as TT  # noqa: E402

T = TTT.T
FOLDER = W37.FOLDER


class Host(W37.FakeHost):
    """W3.7's fake host, plus jobs that keep running until the test lets them end."""

    def __init__(self):
        super().__init__()
        self.running = set()

    def handle(self, name, a):
        if name == "job_start":
            r = super().handle(name, a)
            self.running.add(r["job"])
            return r
        if name == "job_wait" and a["id"] in self.running:
            return {"ok": True, "id": a["id"], "running": True, "exit_code": None, "reason": "timeout", "more": False,
                    "next_offset": 0, "text": ""}
        if name == "job_result":
            if a["id"] not in self.jobs and a["id"] not in self.running:
                return {"ok": False, "error": "404 no such job"}
            done = a["id"] not in self.running
            return {"ok": True, "job": {"id": a["id"], "running": not done, "exit_code": self.jobs.get(a["id"], (0, 0, ""))[1] if done else None}}
        if name == "file_get" and a.get("length") == 1:
            return {"ok": a["path"] in self.files, "error": "" if a["path"] in self.files else "404"}
        if name == "service_status":
            return {"ok": True, "name": a["name"], "running": True, "ready": a["name"] in self.files.get("ready", "")}
        return super().handle(name, a)

    def end(self, jid):
        self.running.discard(jid)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    T._STATE.update({"sessions": {}, "current": 0, "yield_noted": 0, "wake": None, "subrun": 0, "cancel_subrun": None,
                     "last_wake_check": 0})
    monkeypatch.setattr(TT, "WAKE_CHECK_SECONDS", 0.0)


def _ports(tmp_path, replies):
    db = tmp_path / "of.db"
    T.ensure_tables(db)
    host = Host()
    ports = TTT.Ports(db, replies, tool=host)
    host.ports = ports
    return db, host, ports


def run(c):
    return asyncio.run(c)


def test_parse_until_reads_a_clock_time_and_an_iso_time():
    base = time.mktime((2026, 11, 29, 10, 0, 0, 0, 0, -1))
    assert TT.parse_until("14:00", base) == base + 4 * 3600
    assert TT.parse_until("09:30", base) == base - 1800 + 86400              # passed today: tomorrow
    assert TT.parse_until("2026-11-29T12:15", base) == base + 2 * 3600 + 900
    assert TT.parse_until("soon", base) == 0.0


def test_a_task_sleeps_on_a_job_while_another_task_runs_and_wakes_when_it_ends(tmp_path):
    s = TTT.step_json
    db, host, ports = _ports(tmp_path, [])
    host.running.add("20261129-120000-001")
    a = T.create(db, "wait for the nightly build, then tell me")
    b = T.create(db, "something else")
    ports.replies = [s("Waiting for the build.", "wait_until", {"job": "20261129-120000-001"}),   # task a, step 1
                     s("Other work.", "finish", {"summary": "B done."})]                          # task b
    run(TTT.drive(ports, limit=6))
    assert T.get(db, a["id"])["status"] == "sleeping" and T.get(db, b["id"])["status"] == "done"
    calls_while_asleep = len(ports.prompts)
    run(TTT.drive(ports, limit=4))
    assert len(ports.prompts) == calls_while_asleep                           # asleep: no model call at all
    host.end("20261129-120000-001")
    host.jobs["20261129-120000-001"] = ({}, 0, "")
    ports.replies = [s("The build ended.", "finish", {"summary": "The build ended fine."})]
    run(TTT.drive(ports, limit=6))
    t = T.get(db, a["id"])
    assert t["status"] == "done"
    woke_prompt = [m[1]["content"] for m in ports.prompts if "wait for the nightly build" in m[1]["content"]][-1]
    assert "Woke up: job 20261129-120000-001 ended" in woke_prompt


def test_a_long_test_run_sleeps_on_its_job_and_the_result_arrives_parsed(tmp_path, monkeypatch):
    import code_worker as CW
    monkeypatch.setattr(CW, "BLOCK_SECONDS", 0.0)
    s = TTT.step_json
    db, host, ports = _ports(tmp_path, [])
    p = PJ.register(db, "Lamp", FOLDER)
    PJ.set_command(db, p["id"], "test", W37.TEST_CMD)
    t = T.create(db, "make the lamp test pass")
    PJ.set_task_project(db, t["id"], p["id"])
    ports.replies = [s("Run the tests.", "code_test", {})]
    run(TTT.drive(ports, limit=3))
    row = T.get(db, t["id"])
    assert row["status"] == "sleeping" and row["state"]["code"]["pending"]["kind"] == "test"
    jid = row["state"]["code"]["pending"]["job"]
    host.end(jid)
    ports.replies = [s("Red: read it.", "finish", {"summary": "The lamp test fails: assert 2 == 3."})]
    run(TTT.drive(ports, limit=6))
    row = T.get(db, t["id"])
    assert row["state"]["code"]["last_test"]["green"] is False
    prompt = [m[1]["content"] for m in ports.prompts if "make the lamp test pass" in m[1]["content"]][-1]
    assert "Tests RED" in prompt and "assert 2 == 3" in prompt


def test_telling_a_sleeping_task_wakes_it(tmp_path):
    db, host, ports = _ports(tmp_path, [TTT.step_json("Sleep.", "wait_until", {"minutes": 600})])
    t = T.create(db, "wait ten hours")
    run(TTT.drive(ports, limit=3))
    assert T.get(db, t["id"])["status"] == "sleeping"
    ok, msg = T.tell(db, t["id"], "stop waiting and check now")
    assert ok and T.get(db, t["id"])["status"] == "queued"


def _project_task(db, goal="improve the lamp"):
    p = PJ.register(db, "Lamp", FOLDER)
    t = T.create(db, goal)
    PJ.set_task_project(db, t["id"], p["id"])
    return p, t


def test_an_unanswered_question_with_a_default_is_taken_and_written_down(tmp_path, monkeypatch):
    s = TTT.step_json
    db, host, ports = _ports(tmp_path, [s("Ask.", "ask_owner", {"question": "Brass or steel?", "default": "brass"})])
    host.files[FOLDER + r"\STATUS.md"] = "# Lamp -- status\n"
    p, t = _project_task(db)
    run(TTT.drive(ports, limit=3))
    row = T.get(db, t["id"])
    assert row["status"] == "waiting" and "I'll go with: brass" in row["question"]
    row["state"]["ask"]["deadline"] = time.time() - 1                       # his answer time ran out
    T.save(db, row)
    ports.replies = [s("Going with brass.", "finish", {"summary": "Brass."})]
    run(TTT.drive(ports, limit=5))
    status = host.files[FOLDER + r"\STATUS.md"]
    assert "decided (task 1)" in status and "Brass or steel?" in status and "-> brass" in status
    assert "Decided without you (you had not answered by then)" in T.get(db, t["id"])["state"]["notes"]


def test_the_fourth_question_in_a_day_becomes_a_written_default(tmp_path, monkeypatch):
    s = TTT.step_json
    db, host, ports = _ports(tmp_path, [])
    host.files[FOLDER + r"\STATUS.md"] = "# Lamp -- status\n"
    p, t = _project_task(db)
    for i in range(3):                                                        # three questions asked (and answered) today
        T.event(db, t["id"], "ask", f"question {i}")
    ports.replies = [s("Ask again.", "ask_owner", {"question": "Round or square shade?", "default": "round"}),
                     s("Round it is.", "finish", {"summary": "Round shade."})]
    run(TTT.drive(ports, limit=5))
    row = T.get(db, t["id"])
    assert row["status"] == "done" and not row.get("question")
    assert "Round or square shade?" in host.files[FOLDER + r"\STATUS.md"] and "today's questions are used up" in host.files[FOLDER + r"\STATUS.md"]


def test_over_the_budget_a_question_without_a_default_is_sent_back(tmp_path):
    s = TTT.step_json
    db, host, ports = _ports(tmp_path, [])
    p, t = _project_task(db)
    for i in range(3):
        T.event(db, t["id"], "ask", f"question {i}")
    ports.replies = [s("Ask.", "ask_owner", {"question": "Which colour?"}), s("Decide myself.", "finish", {"summary": "Picked white."})]
    run(TTT.drive(ports, limit=5))
    hist = " ".join(h["line"] for h in T.get(db, t["id"])["state"]["history"])
    assert "ask_owner -> not asked" in hist


def test_an_ordinary_task_has_no_question_budget(tmp_path):
    db, host, ports = _ports(tmp_path, [])
    t = T.create(db, "plain task")
    for i in range(5):
        T.event(db, t["id"], "ask", f"q{i}")
    assert TT.questions_left(db, T.get(db, t["id"])) is None
