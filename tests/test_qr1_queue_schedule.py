"""10bf QR1 part 3 (REQUIREMENTS 11gd.4): OpenFist starts its own queue runs.

Done means for this part: off unless OPENFIST_QUEUE_EVERY_HOURS is set; when set, a run starts once the period since
the last run's start has passed, and only through `queue_runs.start` (every guard of a start by hand applies, and a
start that would wait starts nothing); ended runs get their outcome read; two red runs in a row pause it until a run
ends green; the run records that the schedule started it; only the production agent runs the clock; and nothing but
the schedule and the typed tool calls `queue_runs.start`. All on fakes.
"""
from __future__ import annotations

import io
import re
import sys
import threading
from pathlib import Path

import pytest

pytest.importorskip("pydantic")

REPO = Path(__file__).resolve().parent.parent
AGENT_DIR = REPO / "host-control-agent"
sys.path.insert(0, str(AGENT_DIR))
sys.path.insert(0, str(REPO / "tests"))

import queue_runs as Q  # noqa: E402
import queue_schedule as S  # noqa: E402
from test_qr1_queue_runs import NIGHT, NOON, STREAM, Fake  # noqa: E402

PREPUSH_SCANS = ("host-control-agent/*.py", ".env.example")

HOST_MAIN = io.open(AGENT_DIR / "host_control_main.py", encoding="utf-8").read()
HOUR = 3600.0


@pytest.fixture
def fake(tmp_path):
    f = Fake(tmp_path)
    f.settings[S.EVERY_SETTING] = "3"
    return f


def _end(fake, run, green=True):
    fake.states[run["job"]] = {"running": False, "log_text": f"QUEUE_EXIT {0 if green else 1}\n" + Q.DONE + "\n"}
    stream = STREAM if green else STREAM.replace('"is_error": false', '"is_error": true')
    Q._out_path(run["id"]).write_text(stream, encoding="utf-8")


def test_it_is_off_unless_the_setting_names_hours(fake):
    for raw in ("", "0", "-2", "soon"):
        fake.settings[S.EVERY_SETTING] = raw
        out = S.Schedule().tick()
        assert out["state"] == "off" and not out["acted"] and not fake.started
    fake.settings[S.EVERY_SETTING] = "0.1"
    assert S.every_hours() == S.EVERY_MIN
    fake.settings[S.EVERY_SETTING] = "500"
    assert S.every_hours() == S.EVERY_MAX


def test_a_first_tick_starts_a_run_through_the_door_and_records_who_started_it(fake):
    out = S.Schedule().tick()
    assert out["acted"] and out["state"] == "started" and len(fake.started) == 1
    spec = fake.started[0]
    assert spec["cloud_env"] == "anthropic" and "bypassPermissions" in spec["script"]
    runs = Q.read_runs()
    assert runs[0]["by"] == "schedule" and runs[0]["id"] == out["id"]
    assert Q.start(dry_run=True)["argv"]                  # a start by hand is still "hand"


def test_it_is_not_due_until_the_period_since_the_last_start_has_passed(fake):
    sched = S.Schedule()
    first = sched.tick()
    _end(fake, first)
    fake.now = NOON + 2.5 * HOUR
    out = sched.tick()
    assert out["state"] == "waiting" and not out["acted"] and out["next_due"] == pytest.approx(NOON + 3 * HOUR)
    assert len(fake.started) == 1
    assert Q.runs_by_id(Q.read_runs())[first["id"]]["ended"]      # its outcome was read on the way
    fake.now = NOON + 3.1 * HOUR
    assert sched.tick()["acted"] and len(fake.started) == 2


@pytest.mark.parametrize("setup,needle", [
    (lambda f: f.lock("running", 30), "another queue run holds the lock"),
    (lambda f: setattr(f, "now", NIGHT), "quiet hours"),
    (lambda f: f.running.append({"id": "j1", "label": "another session's ship"}), "a host job is running"),
    (lambda f: f.sessions.append("s1"), "Claude Code session is open"),
    (lambda f: setattr(f, "game", "in use: a game"), "the graphics card"),
    (lambda f: f.settings.update(OPENFIST_QUEUE_MONTHLY_BUDGET_USD="1.5"), "this cycle's queue spend"),   # QR3: under $2 left
])
def test_every_guard_of_a_start_by_hand_holds_a_scheduled_start(fake, setup, needle):
    setup(fake)
    out = S.Schedule().tick()
    assert out["state"] == "due" and not out["acted"] and needle in out["why"]
    assert not fake.started and Q.read_runs() == []


def test_two_red_runs_in_a_row_pause_it_until_one_ends_green(fake):
    sched = S.Schedule()
    for i in range(2):
        fake.now = NOON + i * 4 * HOUR
        run = sched.tick()
        assert run["acted"]
        _end(fake, run, green=False)
    fake.now = NOON + 8 * HOUR
    out = sched.tick()
    assert out["state"] == "paused" and len(fake.started) == 2
    by_hand = Q.start()                                    # the owner, or a worker, starts one by hand
    _end(fake, by_hand, green=True)
    fake.now = NOON + 12 * HOUR
    assert sched.tick()["acted"] and len(fake.started) == 4


def test_a_tick_that_cannot_decide_starts_nothing_and_does_not_raise(fake, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("the runs file is unreadable")
    monkeypatch.setattr(Q, "read_runs", boom)
    out = S.Schedule().tick()
    assert out["state"] == "error" and not out["acted"] and not fake.started


def test_the_clock_waits_before_its_first_tick_and_stops_when_told(fake):
    waits, sched = [], S.Schedule()

    def sleep(seconds):
        waits.append(seconds)
        return len(waits) > 2
    sched.run_forever(threading.Event(), sleep=sleep)
    assert waits == [S.FIRST_SECONDS, S.TICK_SECONDS, S.TICK_SECONDS] and len(fake.started) == 1


def test_status_shows_the_schedule(fake):
    S.SCHEDULE.last = {}
    st = Q.status()
    assert st["schedule"]["every_hours"] == 3.0 and st["schedule"]["red_pause"] == S.RED_PAUSE


def test_only_the_production_agent_runs_the_clock_and_the_setting_is_declared():
    assert "import queue_schedule" in HOST_MAIN
    m = re.search(r"\n(\s*)if JOBS_DIR == DEFAULT_JOBS_DIR:\n\s*"
                  r"queue_schedule\.SCHEDULE\.start_in_background\(", HOST_MAIN)
    assert 'DEFAULT_JOBS_DIR = (_INSTALL_ROOT / "evaluation" / "detached").resolve()' in HOST_MAIN
    assert m, "the schedule must start only in the agent that uses the install's own jobs folder (not staging)"
    assert HOST_MAIN.count("queue_schedule.SCHEDULE.start_in_background(") == 1
    assert f"#{S.EVERY_SETTING}=\n" in (REPO / ".env.example").read_text(encoding="utf-8")


def test_nothing_else_starts_a_queue_run():
    """The door has two callers: the typed tool (by hand) and this schedule. Anything else is unattended Claude work
    outside the exception his words named (10au D3R)."""
    pattern = re.compile(r"queue_runs\.start\(|\bQ\.start\(")
    offenders = []
    for folder in ("host-control-agent", "openfist-service", "openfist-runner", "scripts"):
        for path in (REPO / folder).rglob("*.py"):
            if "__pycache__" in path.parts or path.name in {"queue_runs.py", "queue_schedule.py"}:
                continue
            if pattern.search(path.read_text(encoding="utf-8", errors="replace")):
                offenders.append(str(path.relative_to(REPO)))
    assert offenders == []
