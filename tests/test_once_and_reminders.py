"""11dw -- one-time schedules and reminders.

From the 2026-10-29 outage write-up: "in a few days I'll compare the logs" had nowhere to live -- schedules repeated
(daily, weekdays, hourly, weekly) or did not exist. What these tests hold:
  * "on Friday at 9, work on …", "work on … in 3 days", "tomorrow morning, …", "in 2 hours …" start one task once, and
    the row retires after it runs (kept for the record, never run again);
  * the when has to open or close the sentence, and a day that was ("the report I wrote on Monday", "what happened on
    Oct 29") is not a day to wait for;
  * "remind me … to …" says the owner's own words back at the time, once or on a cadence; "remind me to X" with no
    when asks when;
  * a time already past is refused, and a one-time row missed while the service was down runs when it is back.
"""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import scheduler as S  # noqa: E402
import tasks as TK  # noqa: E402

PDT = timezone(timedelta(hours=-7))
NOW = datetime(2026, 10, 30, 0, 14, tzinfo=PDT).astimezone(timezone.utc)      # Friday 00:14 in Seattle


@pytest.fixture(autouse=True)
def _tz(monkeypatch):
    monkeypatch.setenv("OPENFIST_TIMEZONE", "UTC-07:00")


def once(text):
    r = S.once_of(text, NOW)
    return r and (r["on_date"], r["hour"], r["minute"])


@pytest.mark.parametrize("text,expect", [
    ("on Friday at 9", ("2026-10-30", 9, 0)),               # said early Friday: today
    ("next Friday at 9", ("2026-11-06", 9, 0)),
    ("on Thursday", ("2026-11-05", 9, 0)),
    ("tomorrow morning", ("2026-10-31", 7, 0)),
    ("tomorrow at 3pm", ("2026-10-31", 15, 0)),
    ("tonight at 11", ("2026-10-30", 23, 0)),
    ("this afternoon", ("2026-10-30", 13, 0)),
    ("in 3 days", ("2026-11-02", 9, 0)),
    ("in a week", ("2026-11-06", 9, 0)),
    ("in 2 hours", ("2026-10-30", 2, 14)),
    ("in 45 minutes", ("2026-10-30", 0, 59)),
    ("on Nov 2 at 8:30", ("2026-11-02", 8, 30)),
    ("on 11/2", ("2026-11-02", 9, 0)),
    ("on Jan 5", ("2027-01-05", 9, 0)),
    ("on Oct 29", None),                                     # yesterday is a day that was
    ("every Friday", None),
])
def test_when(text, expect):
    assert once(text) == expect


def test_a_task_once_on_friday_runs_once_and_retires(tmp_path):
    db = str(tmp_path / "m.db")
    parsed = TK.parse_request("on Friday at 9, work on comparing the server logs from this week")
    assert parsed["action"] == "schedule" and parsed["cadence"] == "once" and parsed["on_date"] and parsed["goal"] == "work on comparing the server logs from this week"
    added = S.add_schedule(db, S.goal_action(parsed["goal"]), "once", 9, 0, "UTC-07:00", now=NOW, label="work on: x", goal=parsed["goal"],
                           on_date="2026-10-30")
    row = S.list_schedules(db)[0]
    assert row["next_run"] == "2026-10-30T16:00:00Z"
    assert S.describe(row, NOW) == "work on: x once, Fri Oct 30 at 9 am (UTC-07:00)"
    assert S.describe(row, NOW + timedelta(days=90)) == "work on: x once, Fri Oct 30, 2026 at 9 am (UTC-07:00)"   # another year is said
    assert S.due(db, NOW) == []
    started = []

    async def start(ports, event):
        started.append(event["goal"])
        return {"ok": True, "summary": "started task 9"}
    later = datetime(2026, 10, 30, 16, 0, 30, tzinfo=timezone.utc)
    asyncio.run(S.run_due(db, {"task.start": start}, object(), later))
    asyncio.run(S.run_due(db, {"task.start": start}, object(), later + timedelta(days=7)))
    assert started == ["work on comparing the server logs from this week"]
    assert S.list_schedules(db) == []
    gone = S.list_schedules(db, include_disabled=True)[0]
    assert gone["runs"] == 1 and gone["last_ok"] == 1 and gone["next_run"] == "" and added["on_date"] == "2026-10-30"


def test_a_one_time_row_missed_while_down_runs_when_back(tmp_path):
    db = str(tmp_path / "m.db")
    S.add_schedule(db, S.goal_action("x"), "once", 9, 0, "UTC-07:00", now=NOW, goal="work on x", on_date="2026-10-30")
    assert len(S.due(db, NOW + timedelta(days=2))) == 1


def test_a_time_already_past_is_refused(tmp_path):
    with pytest.raises(ValueError, match="already passed"):
        S.add_schedule(str(tmp_path / "m.db"), S.goal_action("x"), "once", 9, 0, "UTC-07:00", now=NOW, goal="x", on_date="2026-10-29")
    with pytest.raises(ValueError, match="needs a date"):
        S.add_schedule(str(tmp_path / "m.db"), S.goal_action("x"), "once", 9, 0, "UTC-07:00", now=NOW, goal="x")


@pytest.mark.parametrize("goal,on_date", [
    ("work on comparing the server logs in 3 days", "2026-11-02"),
    ("tomorrow morning, work on a summary of the outage", "2026-10-31"),
    ("work on job matches on Friday at 3pm", "2026-10-30"),
])
def test_task_phrases(goal, on_date, monkeypatch):
    monkeypatch.setattr(S, "_now_utc", lambda: NOW)
    p = TK.parse_request(goal)
    assert p["action"] == "schedule" and p["cadence"] == "once" and p["on_date"] == on_date


@pytest.mark.parametrize("goal", ["work on the report I wrote on Monday", "work on what changed on Monday",
                                  "work on what happened on Oct 29", "work on Monday's notes about the server"])
def test_a_day_that_was_is_not_a_schedule(goal, monkeypatch):
    monkeypatch.setattr(S, "_now_utc", lambda: NOW)
    assert (TK.parse_request(goal) or {}).get("action") == "start"


# ============================================================================== reminders
@pytest.mark.parametrize("goal,what,cadence,when", [
    ("remind me on Friday at 9 to call the ISP", "call the ISP", "once", ("2026-10-30", 9, 0)),
    ("remind me to compare the server logs in 3 days", "compare the server logs", "once", ("2026-11-02", 9, 0)),
    ("remind me tonight at 11 to restart the server", "restart the server", "once", ("2026-10-30", 23, 0)),
    ("Remind me tomorrow about the dentist.", "the dentist", "once", ("2026-10-31", 9, 0)),
    ("remind me every Monday at 8 to back up the saves", "back up the saves", "weekly", ("", 8, 0)),
])
def test_reminder_phrases(goal, what, cadence, when):
    r = S.parse_reminder(goal, NOW)
    assert (r["action"], r["what"], r["cadence"], (r["on_date"], r["hour"], r["minute"])) == ("remind", what, cadence, when)


@pytest.mark.parametrize("goal", ["Remind me how my last interview with globex went", "remind me what the router password page said",
                                  "remind me of the steps", "remind me who I talked to at Globex"])
def test_a_question_about_the_past_is_not_a_reminder(goal):
    assert S.parse_reminder(goal, NOW) is None and S.parse_schedule_request(goal) is None


def test_a_reminder_without_a_when_asks(tmp_path):
    wf = S.compile_schedule("remind me to call mom", set())
    out = asyncio.run(S.run_step(wf["steps"][0], wf, run_id="1", ports=type("P", (), {"db_path": str(tmp_path / "m.db")})()))
    assert not out["ok"] and out["summary"].startswith("When?")


def test_a_reminder_says_his_words_back_once(tmp_path, monkeypatch):
    db = str(tmp_path / "m.db")
    monkeypatch.setattr(S, "_now_utc", lambda: NOW)
    wf = S.compile_schedule("remind me on Friday at 9 to call the ISP", set())
    out = asyncio.run(S.run_step(wf["steps"][0], wf, run_id="1", ports=type("P", (), {"db_path": db})()))
    assert out["ok"] and "I'll remind you: call the ISP once, Fri Oct 30 at 9 am (UTC-07:00)" in out["summary"]
    assert "unschedule" in out["summary"]
    notes = []

    class Ports:
        async def execute_tool(self, tool, args, timeout_seconds):
            notes.append(args["body"])
            return {"ok": True}
    later = datetime(2026, 10, 30, 16, 1, tzinfo=timezone.utc)
    asyncio.run(S.run_due(db, {"remind": S.remind_scheduled}, Ports(), later))
    asyncio.run(S.run_due(db, {"remind": S.remind_scheduled}, Ports(), later + timedelta(days=7)))
    assert notes == ["Reminder: call the ISP"]


def test_remind_is_registered_in_the_service():
    main = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert '"remind": scheduler.remind_scheduled' in main
