"""11fj.15 -- wishlist E1's other half: a night shift starts when the owner is away.

11ff put "work on X overnight" at OPENFIST_NIGHT_START (23:00). A waiting night shift now starts EARLY when, after
OPENFIST_NIGHT_EARLIEST (21:00) on its own night, owner presence says away for OPENFIST_NIGHT_AWAY_MINUTES (45). Never
earlier than that hour, never on "present", "playing" or an unknown idle time, and presence is asked at most every
5 minutes, only while a shift is waiting in its window.
"""
import asyncio
import sqlite_conn
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import night_presence as NP  # noqa: E402
import scheduler as SC  # noqa: E402
import tasks  # noqa: E402

UTC = timezone.utc


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("OPENFIST_TIMEZONE", "UTC")
    monkeypatch.setenv("OPENFIST_NIGHT_START", "23:00")
    monkeypatch.delenv("OPENFIST_NIGHT_EARLIEST", raising=False)
    monkeypatch.delenv("OPENFIST_NIGHT_AWAY_MINUTES", raising=False)
    NP._STATE["asked"] = 0.0


class Presence:
    def __init__(self, answer):
        self.answer, self.calls = answer, 0

    async def execute_tool(self, *, tool, args, timeout_seconds):
        assert tool == "owner_presence"
        self.calls += 1
        return self.answer


def _night_shift(db, label="night shift: Lawn mowers", on_date="2026-11-30", hour=23):
    made = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    return SC.add_schedule(db, SC.goal_action("work on comparing lawn mowers"), "once", hour, 0, "UTC", now=made,
                           label=label, goal="work on comparing lawn mowers", on_date=on_date)


def _next_run(db, sid):
    return next(r for r in SC.list_schedules(db) if int(r["id"]) == int(sid))["next_run"]


AWAY = {"ok": True, "level": "away", "playing": False, "idle_seconds": 3000.0}


def test_away_after_the_earliest_hour_starts_the_shift_now(tmp_path):
    db = str(tmp_path / "m.db")
    sid = _night_shift(db)["id"]
    assert _next_run(db, sid) == "2026-11-30T23:00:00Z"
    now = datetime(2026, 11, 30, 21, 30, tzinfo=UTC)
    ports = Presence(AWAY)
    assert run(NP.maybe_start_early(db, ports, UTC, now)) == [int(sid)]
    assert _next_run(db, sid) == "2026-11-30T21:30:00Z"
    assert [r["id"] for r in SC.due(db, now)] == [sid], "the scheduler's own due() picks it up on this tick"


def _runner(answer):
    """What ports.execute_tool really returns: the runner's envelope around the host's around the presence answer."""
    return {"ok": True, "tool": "owner_presence", "args": {}, "duration_seconds": 0.1, "host_control_url": "http://h",
            "result": {"ok": True, "tool": "owner_presence", "result": answer, "agent_boot": {"id": "b"}}}


@pytest.mark.parametrize("wrap", [lambda a: a, lambda a: {"result": a}, _runner])
def test_away_is_seen_through_any_envelope_the_answer_arrives_in(wrap):
    # 2026-12-09: is_away unwrapped one level, the runner sends three, so the night never saw "away" in production
    assert NP.is_away(wrap(AWAY))
    assert not NP.is_away(wrap({"ok": True, "level": "present", "playing": False, "idle_seconds": 30.0}))
    assert not NP.is_away(wrap({"ok": True, "level": "away", "playing": True, "idle_seconds": 4000.0}))


def test_the_runner_envelope_moves_a_waiting_shift(tmp_path):
    db = str(tmp_path / "m.db")
    sid = _night_shift(db)["id"]
    now = datetime(2026, 11, 30, 21, 30, tzinfo=UTC)
    assert run(NP.maybe_start_early(db, Presence(_runner(AWAY)), UTC, now)) == [int(sid)]


def test_before_the_earliest_hour_presence_is_not_even_asked(tmp_path):
    db = str(tmp_path / "m.db")
    sid = _night_shift(db)["id"]
    ports = Presence(AWAY)
    assert run(NP.maybe_start_early(db, ports, UTC, datetime(2026, 11, 30, 20, 59, tzinfo=UTC))) == []
    assert ports.calls == 0 and _next_run(db, sid) == "2026-11-30T23:00:00Z"
    # away all morning is not the night: a shift due at 23:00 never starts at 11:00
    assert run(NP.maybe_start_early(db, ports, UTC, datetime(2026, 11, 30, 11, 0, tzinfo=UTC))) == []
    assert ports.calls == 0


@pytest.mark.parametrize("answer", [
    {"ok": True, "level": "present", "playing": False, "idle_seconds": 30.0},
    {"ok": True, "level": "playing", "playing": True, "idle_seconds": 4000.0},
    {"ok": True, "level": "away", "playing": False, "idle_seconds": None},          # idle time unknown is not away
    {"ok": True, "level": "away", "playing": False, "idle_seconds": 1200.0},        # away, but not 45 minutes yet
    {"ok": False, "error": "agent down"},
])
def test_only_a_real_absence_moves_it(tmp_path, answer):
    db = str(tmp_path / "m.db")
    sid = _night_shift(db)["id"]
    assert run(NP.maybe_start_early(db, Presence(answer), UTC, datetime(2026, 11, 30, 22, 0, tzinfo=UTC))) == []
    assert _next_run(db, sid) == "2026-11-30T23:00:00Z"


def test_a_presence_failure_leaves_the_clock_in_charge(tmp_path):
    db = str(tmp_path / "m.db")
    sid = _night_shift(db)["id"]

    class Down:
        async def execute_tool(self, **_k):
            raise RuntimeError("no host agent")
    assert run(NP.maybe_start_early(db, Down(), UTC, datetime(2026, 11, 30, 22, 0, tzinfo=UTC))) == []
    assert _next_run(db, sid) == "2026-11-30T23:00:00Z"


def test_presence_is_asked_at_most_every_five_minutes(tmp_path):
    db = str(tmp_path / "m.db")
    _night_shift(db)
    ports = Presence({"ok": True, "level": "present", "playing": False, "idle_seconds": 5.0})
    t0 = datetime(2026, 11, 30, 21, 10, tzinfo=UTC).timestamp()
    for s in (0, 60, 120, 299):
        run(NP.maybe_start_early(db, ports, UTC, datetime.fromtimestamp(t0 + s, UTC)))
    assert ports.calls == 1
    run(NP.maybe_start_early(db, ports, UTC, datetime.fromtimestamp(t0 + 300, UTC)))
    assert ports.calls == 2


def test_other_schedules_never_move(tmp_path):
    db = str(tmp_path / "m.db")
    sid = _night_shift(db, label="work on: Lawn mowers")["id"]
    ports = Presence(AWAY)
    assert run(NP.maybe_start_early(db, ports, UTC, datetime(2026, 11, 30, 22, 0, tzinfo=UTC))) == []
    assert ports.calls == 0 and _next_run(db, sid) == "2026-11-30T23:00:00Z"


def test_a_shift_after_midnight_opens_the_evening_before(tmp_path, monkeypatch):
    db = str(tmp_path / "m.db")
    sid = _night_shift(db, on_date="2026-12-01", hour=1)["id"]
    assert NP.window_opens(datetime(2026, 12, 1, 1, 0, tzinfo=UTC), UTC) == datetime(2026, 11, 30, 21, 0, tzinfo=UTC)
    assert run(NP.maybe_start_early(db, Presence(AWAY), UTC, datetime(2026, 11, 30, 23, 0, tzinfo=UTC))) == [int(sid)]
    monkeypatch.setenv("OPENFIST_NIGHT_EARLIEST", "22:15")
    assert NP.window_opens(datetime(2026, 12, 1, 23, 0, tzinfo=UTC), UTC) == datetime(2026, 12, 1, 22, 15, tzinfo=UTC)


def test_a_night_shift_request_is_labelled_so(tmp_path, monkeypatch):
    db = str(tmp_path / "m.db")
    # 11fm.5: the clock is pinned to a morning. Unpinned, "tonight" (19:00 in the test's UTC clock) had passed for every run
    # between 19:00 and midnight UTC, and the push was blocked (2026-12-05, 19:2x UTC).
    monkeypatch.setattr(SC, "_now_utc", lambda: datetime(2026, 12, 5, 10, 0, tzinfo=UTC))
    tomorrow = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%d")
    monkeypatch.setattr(tasks, "night_start", lambda now=None: (tomorrow, 23, 0))
    args = tasks.parse_request("work on comparing lawn mowers overnight")
    out = run(tasks.run_step({"args": args}, {}, run_id="1", ports=SimpleNamespace(db_path=db)))
    assert out["ok"]
    row = SC.list_schedules(db)[0]
    assert row["label"].startswith(NP.LABEL) and row["cadence"] == "once"
    plain = run(tasks.run_step({"args": tasks.parse_request("work on the move plan tonight")}, {}, run_id="2", ports=SimpleNamespace(db_path=db)))
    assert plain["ok"] and SC.list_schedules(db)[1]["label"].startswith("work on: ")


def test_asked_inside_his_night_it_starts_now_instead_of_failing(monkeypatch):
    """11ff refused "work on X while I sleep" at 01:00: night_start() gave last night's 23:00, a time already passed."""
    monkeypatch.setattr(SC, "_now_utc", lambda: datetime(2026, 11, 30, 1, 0, tzinfo=UTC))     # 01:00, inside last night's shift
    p = tasks.parse_request("while I sleep, work on the move plan")
    assert p["action"] == "start" and p["goal"] == "work on the move plan" and p["night_now"]
    src = (REPO / "openfist-service" / "tasks.py").read_text(encoding="utf-8")
    assert "It's already your night, so it starts now." in src


def test_the_scheduler_tick_asks_only_while_a_shift_waits():
    src = (REPO / "openfist-service" / "scheduler.py").read_text(encoding="utf-8")
    loop = src[src.index("async def run_forever"):src.index("def enabled_by_env")]
    assert "night_presence.waiting(" in loop and "night_presence.maybe_start_early(" in loop
    assert loop.index("night_presence.maybe_start_early(") < loop.index("if due(db_path):"), "moved first, run on the same tick"


def test_the_brief_says_each_project_on_its_own_line(tmp_path):
    import sqlite3
    import brief
    import projects
    import task_engine
    db = str(tmp_path / "m.db")
    a = task_engine.create(db, "work on the rider app", title="Rider")
    b = task_engine.create(db, "work on comparing lawn mowers", title="Lawn mowers")
    projects.ensure_tables(db)
    with sqlite_conn.connect(db) as c:
        c.execute("INSERT INTO projects(name, folder, created, updated) VALUES('Rider', 'C:/code/rider', 'x', 'x')")
        c.execute("UPDATE tasks SET project_id=1 WHERE id=?", (a["id"],))
    for t in (a, b):
        task_engine._set(db, t["id"], status="done", finished_at="2026-11-30T06:00:00Z", report="Finished.")
    line = brief.work_line(db, "2026-11-29T22:00:00Z")
    assert line.splitlines()[0] == "Work finished while you were away:"
    assert f"- Rider: task {a['id']} (Rider) done — Finished." in line and f"- other: task {b['id']} (Lawn mowers) done" in line


def test_tonight_said_after_the_evening_slot_is_still_tonight():
    """11fm.5: "work on X tonight" at 19:31 used to answer "that time has already passed"; it is a minute from now."""
    late = datetime(2026, 12, 5, 19, 31, tzinfo=UTC)
    got = SC.once_of("work on the move plan tonight", now=late, tz=UTC)
    assert (got["on_date"], got["hour"], got["minute"]) == ("2026-12-05", 19, 32)
    early = SC.once_of("work on the move plan tonight", now=datetime(2026, 12, 5, 10, 0, tzinfo=UTC), tz=UTC)
    assert (early["hour"], early["minute"]) == (19, 0)
    named = SC.once_of("work on the move plan tonight at 7", now=late, tz=UTC)
    assert (named["hour"], named["minute"]) == (19, 0)          # a time he named is kept; scheduling it says it has passed
