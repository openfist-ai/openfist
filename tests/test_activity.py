"""11cs -- "where did my day go": the owner's own desktop sampled by the scheduler, kept as spans on this machine, reported
with no model. Off until "track my time"; a private window loses its title; idle and the lock screen are their own span;
"today" is the owner's day (OPENFIST_TIMEZONE); the brief carries yesterday in one line.
"""
import asyncio
import io
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import activity as A  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
SCHED = io.open(REPO / "openfist-service" / "scheduler.py", encoding="utf-8").read()
BRIEF = io.open(REPO / "openfist-service" / "brief.py", encoding="utf-8").read()

UTC = timezone.utc
T0 = datetime(2026, 9, 29, 9, 0, tzinfo=UTC).timestamp()      # 09:00 UTC on a Tuesday


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_TIMEZONE", "UTC")
    return str(tmp_path / "m.db")


# ----------------------------------------------------------------------------- phrases
@pytest.mark.parametrize("goal,expected", [
    ("track my time", {"action": "start"}),
    ("start tracking my activity", {"action": "start"}),
    ("stop tracking my time", {"action": "stop"}),
    ("are you tracking my time?", {"action": "status"}),
    ("forget my activity", {"action": "forget"}),
    ("where did my day go", {"action": "report", "when": "today", "app": ""}),
    ("Where did my day go?", {"action": "report", "when": "today", "app": ""}),
    ("what did I do yesterday", {"action": "report", "when": "yesterday", "app": ""}),
    ("how did I spend my time today", {"action": "report", "when": "today", "app": ""}),
    ("how long was I in chrome today", {"action": "report", "when": "today", "app": "chrome"}),
    ("what did I do on Monday", {"action": "report", "when": "monday", "app": ""}),
    # not the activity seam's
    ("what did I teach you", None),
    ("what have you done today", None),
    ("track jobs at https://boards.greenhouse.io/acme", None),
    ("watch my downloads folder and tidy it", None),
    ("record this", None),
])
def test_the_phrases(goal, expected):
    assert A.parse_request(goal) == expected


def test_starting_needs_the_window_reader_and_the_rest_is_memory_only():
    wf = A.compile_activity("track my time", {"active_window_read"})
    assert wf["workflow"] == "owner.activity" and wf["terminal"] is True and wf["inputs"] == {"action": "start"}
    assert A.compile_activity("track my time", set())["inputs"] == {"action": "unavailable"}
    assert A.compile_activity("where did my day go", set())["inputs"]["action"] == "report"
    assert A.compile_activity("tidy my downloads", {"active_window_read"}) is None


# ----------------------------------------------------------------------------- samples -> spans
def test_samples_coalesce_into_spans_and_idle_lock_and_private_windows_are_handled(db):
    assert A.normalise({"process": "chrome.exe", "title": "Docs - Google Chrome"}, 12) == ("chrome", "Docs - Google Chrome")
    assert A.normalise({"process": "chrome.exe", "title": "Bank - Google Chrome (Incognito)"}, 0) == ("chrome", "(private)")
    assert A.normalise({"process": "1Password.exe", "title": "1Password"}, 0) == ("1password", "(private)")
    assert A.normalise({"process": "Code", "title": "x"}, A.IDLE_AFTER) == ("idle", "")
    assert A.normalise({"process": "LockApp.exe", "title": ""}, 0) == ("idle", "")
    assert A.normalise({"process": "", "title": "?"}, None) == ("unknown", "?")
    ids = [A.record_sample(db, "chrome", "Docs", at=T0 + i * 60) for i in range(5)]            # five ticks, one span
    assert len(set(ids)) == 1
    A.record_sample(db, "code", "main.py", at=T0 + 300)
    A.record_sample(db, "code", "main.py", at=T0 + 360)
    A.record_sample(db, "idle", "", at=T0 + 420)
    A.record_sample(db, "chrome", "Docs", at=T0 + 480)
    A.record_sample(db, "chrome", "Docs", at=T0 + 480 + A.GAP_CLOSES_SPAN + 1)                  # the ticker stalled: a new span
    spans = A.spans_for(db, "2026-09-29")
    assert [(s["process"], s["samples"]) for s in spans] == [("chrome", 5), ("code", 2), ("idle", 1), ("chrome", 1), ("chrome", 1)]
    assert spans[0]["seconds"] == 240.0 and spans[3]["seconds"] == float(A.TICK_SECONDS)      # a lone sample is one tick


def test_the_report_and_the_brief_line_come_from_the_rows(db, monkeypatch):
    for i in range(10):
        A.record_sample(db, "chrome", "Docs - Google Chrome", at=T0 + i * 60)
    for i in range(10, 16):
        A.record_sample(db, "code", "activity.py - openfist", at=T0 + i * 60)
    for i in range(16, 22):
        A.record_sample(db, "idle", "", at=T0 + i * 60)
    A.record_sample(db, "arma", "Arma Reforger", at=T0 + 22 * 60)
    text = A.report(db, "2026-09-29", "today", tz=UTC)
    assert text.startswith("Today: 15 m at the keyboard (09:00-09:22), 5 m idle.")
    assert "  chrome: 9 m -- Docs - Google Chrome" in text and "  code: 5 m -- activity.py - openfist" in text and "  arma: 1 m" in text
    assert A.report(db, "2026-09-29", "today", app="Chrome", tz=UTC) == "chrome: 9 m today -- Docs - Google Chrome 9 m."
    assert A.report(db, "2026-09-29", "today", app="excel", tz=UTC).startswith("No time in excel today. Today: 15 m active -- chrome 9 m")
    assert A.report(db, "2026-09-28", "yesterday", tz=UTC) == 'Nothing tracked yesterday. Time tracking is off -- say "track my time" to turn it on.'
    # the brief: yesterday, only while tracking is on
    assert A.brief_line(db, tz=UTC, now=T0 + 86400) == ""
    A._set(db, enabled="1")
    assert A.brief_line(db, tz=UTC, now=T0 + 86400) == "Yesterday: 15 m active -- chrome 9 m, code 5 m, arma 1 m."
    assert A.brief_line(db, tz=UTC, now=T0 + 3 * 86400) == "Yesterday: nothing tracked."
    assert A.hm(3725) == "1 h 2 m" and A.hm(3600) == "1 h" and A.hm(30) == "under a minute"


def test_today_is_the_owners_day_not_the_containers(db, monkeypatch):
    monkeypatch.setenv("OPENFIST_TIMEZONE", "UTC-07:00")                 # Seattle in September; a fixed offset needs no tzdata
    late = datetime(2026, 9, 30, 5, 30, tzinfo=UTC).timestamp()           # 22:30 on the 29th in Seattle
    assert A.day_of(late) == "2026-09-29"
    assert A._day_for("today", None, now=late) == ("2026-09-29", "today")
    assert A._day_for("yesterday", None, now=late) == ("2026-09-28", "yesterday")
    assert A._day_for("monday", None, now=late) == ("2026-09-28", "on Monday")        # the 29th is a Tuesday
    assert A._day_for("tuesday", None, now=late) == ("2026-09-22", "on Tuesday")      # "on Tuesday" said on a Tuesday means last week's


# ----------------------------------------------------------------------------- the tick and the delegated step
class _Ports:
    def __init__(self, db, window=None, idle=0, fail=False):
        self.db_path = db
        self.window, self.idle, self.fail = window or {"title": "Docs - Google Chrome", "process": "chrome.exe", "pid": 4}, idle, fail
        self.calls = []

    async def execute_tool(self, tool, args, timeout_seconds=30):
        self.calls.append((tool, dict(args)))
        if self.fail:
            raise RuntimeError("host down")
        return {"ok": True, "tool": tool, "result": {"ok": True, "window": self.window, "idle_seconds": self.idle}}


def _run(ports, goal):
    wf = A.compile_activity(goal, {"active_window_read"})
    assert wf is not None, goal
    return asyncio.run(A.run_step(wf["steps"][0], wf, run_id="1", ports=ports))


def test_the_tick_samples_only_while_tracking_and_never_captures_text(db):
    ports = _Ports(db)
    assert asyncio.run(A.tick(db, ports)) is None and ports.calls == []                       # off: the host is not even asked
    out = _run(ports, "track my time")
    assert out["ok"] and "kept on this machine only" in out["summary"] and A.enabled(db)
    assert asyncio.run(A.tick(db, ports)) == ("chrome", "Docs - Google Chrome")
    assert ports.calls[-1] == ("active_window_read", {"capture_text": False})                 # never the window's text
    ports.idle = A.IDLE_AFTER + 1
    assert asyncio.run(A.tick(db, ports)) == ("idle", "")
    ports.fail = True
    assert asyncio.run(A.tick(db, ports)) is None                                             # a host that cannot answer is skipped
    st = _run(ports, "are you tracking my time")
    assert st["ok"] and "Tracking your time; last look 0 min ago" in st["summary"]
    rep = _run(ports, "where did my day go")
    assert rep["ok"] and "Today:" in rep["summary"] and "chrome" in rep["summary"]
    assert _run(ports, "stop tracking my time")["ok"] and not A.enabled(db)
    assert asyncio.run(A.tick(db, ports)) is None
    gone = _run(ports, "forget my activity")
    assert gone["ok"] and gone["public"]["forgotten"] >= 1 and A.spans_for(db, A.day_of(__import__("time").time())) == []
    assert _run(_Ports(db), "track my time")["ok"]
    missing = A.compile_activity("track my time", set())
    out = asyncio.run(A.run_step(missing["steps"][0], missing, run_id="2", ports=ports))
    assert not out["ok"] and "nothing to track" in out["summary"]


# ----------------------------------------------------------------------------- wired like every other owner seam
def test_the_service_side_is_wired_like_every_other_owner_seam():
    assert re.search(r"^import activity\b", MAIN, re.M) and 'COPY activity.py' in io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()
    assert '"__activity__": activity.run_step' in MAIN
    assert "activity.compile_activity(_og, host_tools_set)" in MAIN
    assert "await run_marker.apart(activity.tick(db_path, ports_factory()))" in SCHED and "if activity.enabled(db_path):" in SCHED
    assert "activity.brief_line(" in BRIEF
    # the host reply carries the seconds since the owner's last input, from the OS, and only there
    assert '"idle_seconds"' in HOST and "GetLastInputInfo" in HOST


def test_workflow_registry_knows_it():
    import workflow_registry
    assert "owner.activity" in workflow_registry.HOST_WORKFLOW_REGISTRY
