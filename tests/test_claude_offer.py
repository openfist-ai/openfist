"""11fs D2 (PLAN 10at row D): OpenFist sees when Claude would help and offers it through the permission door.

Done means (REQUIREMENTS 11fs): a step that fails twice opens the door with its reason and cost; "always" lets the next
one run without asking and writes the ledger line (the egress line carries the reason); "never" refuses; an unattended
"once" waits in the tray; past the budget the door asks again. Plus: no Claude key, no offer; one ask per reason per
run; the bench answers a permission door with deny (nobody is there).
"""
from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import claude_offer as CO  # noqa: E402
import cloud_lane  # noqa: E402
import ledger  # noqa: E402
import permissions as P  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
FAIL = {"action": "run_tool", "tool": "file_read", "tool_result": {"ok": False, "error": "HTTP 404"}}
OK = {"action": "run_tool", "tool": "file_read", "tool_result": {"ok": True}}


@pytest.fixture()
def db(tmp_path):
    d = str(tmp_path / "m.db")
    cloud_lane.set_connected(d, "anthropic")
    CO._OFFERED.clear()
    CO._GRANTS.clear()
    P._ONCE.clear()
    return d


def _run(coro):
    return asyncio.run(coro)


def _lane_setter(box):
    def set_lane(**fields):
        box.update(fields)
    return set_lane


def _ledger(d):
    return [r for r in ledger.recent(d, hours=1) if r.get("action") == "cloud.offer"]


@pytest.mark.parametrize("goal", ["implement the retry in the uploader", "refactor host_paths.py", "fix the bug in my script",
                                  "write a python script that renames my photos", "add a feature to my repo: dark mode",
                                  "open a pull request for the change"])
def test_a_code_change_is_seen(goal):
    assert CO.code_change(goal)


@pytest.mark.parametrize("goal", ["what is a python decorator", "find the cheapest MacBook Pro", "open notepad",
                                  "summarize this script's output", "how much is the code for the alarm"])
def test_a_question_is_not_a_code_change(goal):
    assert not CO.code_change(goal)


def test_too_long_for_the_local_context():
    assert CO.too_long("x" * 40000, num_ctx=8192) and not CO.too_long("x" * 4000, num_ctx=8192)


def test_failed_twice_reads_the_trace():
    assert "failed twice in a row (file_read)" in CO.failed_twice([OK, FAIL, FAIL])
    assert CO.failed_twice([FAIL, OK]) == "" and CO.failed_twice([FAIL]) == ""


def test_a_weak_class_comes_from_the_latest_bench(db):
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE bench_runs (id INTEGER PRIMARY KEY, status TEXT, per_class_json TEXT)")
    con.execute("INSERT INTO bench_runs(status, per_class_json) VALUES('done', ?)", (json.dumps({"file_crud": [1, 4], "skills": [6, 6]}),))
    con.commit()
    con.close()
    assert "file crud requests do poorly here (1 of 4 passed)" in CO.weak_class(db, "file_crud")
    assert CO.weak_class(db, "skills") == "" and CO.weak_class(db, "unknown") == ""


def test_two_failures_open_the_door_with_the_reason_and_the_cost(db, monkeypatch):
    asked = {}

    async def ask(run_id, category, what, stored, owner_request=""):
        asked.update(category=category, what=what)
        return "once"
    monkeypatch.setattr(P, "ask", ask)
    box = {}
    got = _run(CO.on_failures(db, run_id="7", goal="read my notes", trace=[FAIL, FAIL], streak=2, goal_type="file_crud",
                              ctx={"run_id": "7"}, set_lane=_lane_setter(box)))
    assert got == "anthropic" and box["cloud"] == "anthropic" and box["cloud_why"].startswith("offer: the local model failed twice")
    assert asked["category"] == "cloud"
    assert "to Claude (" in asked["what"] and "about $" in asked["what"] and "KB" in asked["what"] and "because the local model failed twice" in asked["what"]
    rows = _ledger(db)
    assert rows and rows[0]["ok"] and "once at the door" in rows[0]["summary"]


def test_one_ask_per_reason_per_run(db, monkeypatch):
    calls = []

    async def ask(*a, **k):
        calls.append(1)
        return "deny"
    monkeypatch.setattr(P, "ask", ask)
    for _ in range(3):
        assert _run(CO.on_failures(db, run_id="8", goal="g", trace=[FAIL, FAIL], streak=2, goal_type="", ctx={}, set_lane=_lane_setter({}))) == ""
    assert len(calls) == 1


def test_always_goes_without_asking_and_writes_the_ledger_line(db, monkeypatch):
    P.set_decision(db, "cloud", "always", "always allow using Claude")

    async def ask(*a, **k):
        raise AssertionError("always must not ask")
    monkeypatch.setattr(P, "ask", ask)
    box = {}
    assert _run(CO.on_failures(db, run_id="9", goal="g", trace=[FAIL, FAIL], streak=2, goal_type="", ctx={},
                               set_lane=_lane_setter(box))) == "anthropic"
    assert "allowed (always)" in _ledger(db)[0]["summary"]
    CO._OFFERED.clear()                       # 10au D3R: a task (or the bench) stays local even under "always"
    assert _run(CO.on_failures(db, run_id="9b", goal="g", trace=[FAIL, FAIL], streak=2, goal_type="", ctx={"task_owner_request": "x"},
                               set_lane=_lane_setter({}))) == ""
    assert "not offered: unattended task work stays local" in _ledger(db)[0]["summary"]


def test_never_holds(db, monkeypatch):
    P.set_decision(db, "cloud", "never", "never let OpenFist use Claude")
    monkeypatch.setattr(P, "ask", None)
    assert _run(CO.on_failures(db, run_id="10", goal="g", trace=[FAIL, FAIL], streak=2, goal_type="", ctx={}, set_lane=_lane_setter({}))) == ""
    assert "set to never" in _ledger(db)[0]["summary"]


def test_unattended_work_waits_in_the_tray_and_goes_on_locally(db, monkeypatch):
    monkeypatch.setattr(P, "ask", None)
    got = _run(CO.on_failures(db, run_id="11", goal="g", trace=[FAIL, FAIL], streak=2, goal_type="",
                              ctx={"task_owner_request": "research GPUs for me"}, set_lane=_lane_setter({})))
    assert got == ""
    tray = ledger.tray_items(db)
    assert tray and tray[0]["kind"] == "permission" and "Claude could help: research GPUs" in tray[0]["title"]
    assert tray[0]["say"] == "using Claude, research GPUs for me" and "about $" in tray[0]["detail"]   # 10au D3R: his own words take it


def test_past_the_budget_always_asks_again_and_the_lane_stops(db, monkeypatch):
    P.set_decision(db, "cloud", "always", "always allow using Claude")
    monkeypatch.setenv("OPENFIST_CLOUD_DAILY_BUDGET_USD", "1")
    cloud_lane._count(db, "anthropic", 4_000_000, 0)                    # about $3 today: past the $1 budget
    asked = []

    async def ask(*a, **k):
        asked.append(1)
        return "deny"
    monkeypatch.setattr(P, "ask", ask)
    assert _run(CO.on_failures(db, run_id="12", goal="g", trace=[FAIL, FAIL], streak=2, goal_type="", ctx={}, set_lane=_lane_setter({}))) == ""
    assert asked == [1]
    CO._GRANTS["13"] = "always"
    assert CO.lane({"cloud": "anthropic", "cloud_why": "offer: x", "run_id": "13"}, db) == ""          # an "always" grant stops
    assert CO.lane({"cloud": "anthropic", "run_id": "13"}, db) == "anthropic"                          # his own words do not


def test_no_claude_key_no_offer(tmp_path, monkeypatch):
    d = str(tmp_path / "none.db")
    CO._OFFERED.clear()
    monkeypatch.setattr(P, "ask", None)
    assert _run(CO.at_start(d, run_id="14", goal="implement dark mode in my repo", ctx={}, set_lane=_lane_setter({}))) == ""


def test_a_code_change_is_offered_before_planning(db, monkeypatch):
    async def ask(run_id, category, what, stored, owner_request=""):
        assert "because this is a code change" in what
        return "always"
    monkeypatch.setattr(P, "ask", ask)
    box = {}
    assert _run(CO.at_start(db, run_id="15", goal="implement dark mode in my repo", ctx={}, set_lane=_lane_setter(box))) == "anthropic"
    assert P.get(db, "cloud")["decision"] == "always"


def test_not_from_the_phone(db, monkeypatch):
    monkeypatch.setattr(P, "ask", None)
    assert _run(CO.at_start(db, run_id="16", goal="implement x in my repo", ctx={}, channel=True, set_lane=_lane_setter({}))) == ""


def test_the_agent_loop_offers_at_both_points_and_the_model_door_reads_the_lane():
    assert "claude_offer.at_start(" in MAIN and "claude_offer.on_failures(" in MAIN
    i = MAIN.index("claude_offer.on_failures(")
    assert MAIN.index("if dead_end_streak >= dead_end_streak_limit:", i) - i < 600     # right before the dead-end ladder
    for fn in ("async def provider_chat(", "async def provider_generate("):
        body = MAIN[MAIN.index(fn):MAIN.index(fn) + 900]
        assert "claude_offer.lane(" in body and "why=" in body


def test_the_egress_line_carries_the_offers_reason():
    src = io.open(REPO / "openfist-service" / "cloud_lane.py", encoding="utf-8").read()
    assert 'f"{why}: {model}"' in src


def test_the_bench_denies_a_permission_door():
    src = io.open(REPO / "scripts" / "bench" / "run_bench.py", encoding="utf-8").read()
    assert 'item.get("kind") not in ("confirm", "permission")' in src and '"deny"' in src
