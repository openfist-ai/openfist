"""11ff -- wishlist E1: night shifts.

"work on X tonight" already scheduled a one-time task at 19:00 (11dw). A night shift is the hours the owner is away:
"work on X overnight", "while I sleep", "while I'm away", "as a night shift" schedule the task for his night
(OPENFIST_NIGHT_START, his clock, default 23:00), and the morning brief says what finished while he was away.
"""
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import brief  # noqa: E402
import task_engine  # noqa: E402
import tasks  # noqa: E402


@pytest.mark.parametrize("goal,want", [
    ("work on comparing lawn mowers overnight", "work on comparing lawn mowers"),
    ("while I sleep, work on the move plan", "work on the move plan"),
    ("work on the trip budget as a night shift", "work on the trip budget"),
    ("deep dive into solar panels while I'm away", "deep dive into solar panels"),
])
def test_night_words_schedule_the_task_for_his_night(goal, want, monkeypatch):
    monkeypatch.setenv("OPENFIST_NIGHT_START", "23:30")
    monkeypatch.setenv("OPENFIST_TIMEZONE", "UTC")
    monkeypatch.setattr(tasks.scheduler, "_now_utc", lambda: datetime(2026, 11, 29, 14, 0, tzinfo=timezone.utc))   # the afternoon before
    p = tasks.parse_request(goal)
    assert p["action"] == "schedule" and p["goal"] == want and p["cadence"] == "once" and (p["hour"], p["minute"]) == (23, 30) and p["night"]


def test_tonight_alone_keeps_its_evening_meaning(monkeypatch):
    # 11fm.5: a morning clock, pinned. Said after 19:00 a bare "tonight" is a minute from now, and the snapshot's own
    # suite (UTC, run at 20:00 UTC on 2026-12-05) failed here on the real clock.
    monkeypatch.setattr(tasks.scheduler, "_now_utc", lambda: datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc))
    p = tasks.parse_request("work on the move plan tonight")
    assert p["action"] == "schedule" and p["hour"] == 19 and not p.get("night")


def test_the_next_night_start(monkeypatch):
    monkeypatch.setenv("OPENFIST_NIGHT_START", "23:00")
    monkeypatch.setenv("OPENFIST_TIMEZONE", "UTC")
    assert tasks.night_start(datetime(2026, 11, 29, 14, 0, tzinfo=timezone.utc)) == ("2026-11-29", 23, 0)
    assert tasks.night_start(datetime(2026, 11, 30, 2, 0, tzinfo=timezone.utc)) == ("2026-11-29", 23, 0), "02:00 is still last night"
    assert tasks.night_start(datetime(2026, 11, 30, 7, 30, tzinfo=timezone.utc)) == ("2026-11-30", 23, 0), "after the 8-hour night: tonight"


def test_the_morning_brief_says_what_finished(tmp_path):
    db = str(tmp_path / "m.db")
    t = task_engine.create(db, "work on comparing lawn mowers", title="Lawn mowers")
    task_engine._set(db, t["id"], status="done", finished_at="2026-11-30T06:00:00Z", report="The Honda HRN216 is the best value at $499.")
    line = brief.work_line(db, "2026-11-29T22:00:00Z")
    assert line.startswith(f"Work finished while you were away: task {t['id']} (Lawn mowers) done — The Honda HRN216")
    assert brief.work_line(db, "2026-11-30T07:00:00Z") == ""
