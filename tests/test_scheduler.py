"""11bz -- the schedule: OpenFist acting on its own clock, boxed to a registry of safe actions.

Alex, 2026-09-27: "Let's go with phase 2b" -- a scheduled daily "find new jobs". The service had no
scheduler; this one is small and fenced: only registered actions, the owner's timezone, one ticker,
results recorded on the row, failures notified (an alarm nobody reads is not an alarm), a missed
slot run once. These tests hold the fence and the clock arithmetic.
"""
import ast
import asyncio
import io
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import scheduler as sc  # noqa: E402

UTC = timezone.utc
# desk-pc's pre-push suite runs a Windows Python 3.9 with no zone data (tzdata is in the SERVICE's requirements,
# not the test interpreter's). Where the arithmetic is what matters, a fixed -07:00 is Pacific Daylight Time;
# the IANA-only behaviour (DST) is checked wherever zone data exists.
_HAS_ZONES = sc.resolve_timezone("America/Los_Angeles")[1] == "America/Los_Angeles"
PT = "America/Los_Angeles" if _HAS_ZONES else "UTC-07:00"
needs_zones = pytest.mark.skipif(not _HAS_ZONES, reason="no IANA zone data in this interpreter")


def _at(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=UTC)


# ----------------------------------------------------------------------------- recognising the request
@pytest.mark.parametrize("goal,expected", [
    ("check for new jobs every morning at 7", ("daily", 7, 0)),
    ("find new jobs daily at 6:30am", ("daily", 6, 30)),
    ("look for new jobs every weekday at 8am", ("weekdays", 8, 0)),
    ("check the job boards every hour", ("hourly", 7, 0)),
    ("check for new jobs every night", ("daily", 19, 0)),
    ("every day at 5pm check the job boards", ("daily", 17, 0)),
    ("run the job search each morning", ("daily", 7, 0)),
])
def test_a_cadence_plus_the_job_check_schedules_it(goal, expected):
    p = sc.parse_schedule_request(goal)
    assert p and p["action"] == "add" and p["target"] == "job.discover"
    assert (p["cadence"], p["hour"], p["minute"]) == expected


@pytest.mark.parametrize("goal", ["stop the daily job check", "stop checking for new jobs", "cancel the scheduled job search",
                                  "turn off the daily new jobs check"])
def test_stopping_is_recognised(goal):
    assert sc.parse_schedule_request(goal) == {"action": "remove", "target": "job.discover"}


@pytest.mark.parametrize("goal", ["what's scheduled", "show my schedules", "what do you run on a schedule"])
def test_listing_is_recognised(goal):
    assert sc.parse_schedule_request(goal) == {"action": "list"}


@pytest.mark.parametrize("goal", ["list my scheduled tasks", "show my scheduled tasks"])
def test_scheduled_tasks_lists_openfists_and_windows(goal):
    """11fj.1 (live check 2026-11-30, run 514): on Windows "my scheduled tasks" means Task Scheduler too."""
    assert sc.parse_schedule_request(goal) == {"action": "list", "windows": True}


@pytest.mark.parametrize("goal", [
    "find new jobs",                          # no cadence: Phase 2's one-off discovery, not a schedule
    "check for new jobs",
    "every day at 7 restart den-pc",        # a restart is not a schedulable action, whatever the cadence
    "every morning open my email",            # nor is anything else outside the registry
    "watch jobs at https://boards.greenhouse.io/acme",
    "stop watching acme jobs",                # the watchlist verb belongs to job_discovery
    "remove acme from my watchlist",
    "what is the capital of France",
    "",
])
def test_everything_else_is_left_alone(goal):
    assert sc.parse_schedule_request(goal) is None


def test_compile_needs_no_host_tool_and_is_terminal():
    wf = sc.compile_schedule("check for new jobs every morning at 7", set())
    assert wf and wf["workflow"] == "schedule.manage" and wf["terminal"] is True
    assert wf["steps"][0]["tool"] == "__schedule__"
    assert sc.compile_schedule("find new jobs", {"browser_navigate"}) is None


# ----------------------------------------------------------------------------- the owner's clock
@needs_zones
def test_an_iana_zone_resolves():
    tz, shown = sc.resolve_timezone("America/Los_Angeles")
    assert shown == "America/Los_Angeles" and tz is not None


def test_offsets_resolve_and_unknown_falls_back_to_utc_visibly():
    tz, shown = sc.resolve_timezone("UTC-7")
    assert shown == "UTC-07:00" and tz.utcoffset(None).total_seconds() == -7 * 3600
    assert sc.resolve_timezone("+05:30")[1] == "UTC+05:30"
    assert sc.resolve_timezone("Mars/Olympus") == (UTC, "")       # unknown: UTC, and the empty name says so
    assert sc.resolve_timezone("") == (UTC, "")


def test_next_due_is_the_first_slot_strictly_after_now_in_the_owners_clock():
    tz, _ = sc.resolve_timezone(PT)
    # 2026-09-27 08:00 PDT (15:00 UTC): 7 am has passed -> tomorrow 7 am PDT = 14:00 UTC
    assert sc.next_due("daily", 7, 0, tz, _at(2026, 9, 27, 15)) == _at(2026, 9, 28, 14)
    # 06:59 PDT -> today at 7
    assert sc.next_due("daily", 7, 0, tz, _at(2026, 9, 27, 13, 59)) == _at(2026, 9, 27, 14)
    # exactly on the slot -> the next one (strictly after)
    assert sc.next_due("daily", 7, 0, tz, _at(2026, 9, 27, 14)) == _at(2026, 9, 28, 14)
    # Saturday -> Monday for weekdays
    assert sc.next_due("weekdays", 7, 0, tz, _at(2026, 9, 26, 15)) == _at(2026, 9, 28, 14)
    # hourly at :30
    assert sc.next_due("hourly", 0, 30, tz, _at(2026, 9, 27, 15)) == _at(2026, 9, 27, 15, 30)


@needs_zones
def test_next_due_keeps_the_wall_clock_hour_across_a_dst_change():
    tz, _ = sc.resolve_timezone("America/Los_Angeles")
    # 2026-10-31 is the last PDT day (DST ends 2026-11-01). 7 am PST = 15:00 UTC, not 14:00.
    assert sc.next_due("daily", 7, 0, tz, _at(2026, 10, 31, 15)) == _at(2026, 11, 1, 15)


# ----------------------------------------------------------------------------- the rows
def test_add_list_replace_remove(tmp_path):
    db = tmp_path / "m.db"
    added = sc.add_schedule(db, "job.discover", "daily", 7, 0, PT, now=_at(2026, 9, 27, 15))
    assert added["next_run"] == "2026-09-28T14:00:00Z" and added["tz"] == PT
    rows = sc.list_schedules(db)
    assert len(rows) == 1 and rows[0]["label"] == "check the job boards for new jobs"
    assert f"every day at 7 am ({PT})" in sc.describe(rows[0])
    # the same action again REPLACES the schedule (one row per action) rather than adding a second
    sc.add_schedule(db, "job.discover", "weekdays", 8, 15, PT, now=_at(2026, 9, 27, 15))
    rows = sc.list_schedules(db)
    assert len(rows) == 1 and rows[0]["cadence"] == "weekdays" and "8:15 am" in sc.describe(rows[0])
    assert sc.remove_schedule(db, "job.discover") is True
    assert sc.list_schedules(db) == [] and len(sc.list_schedules(db, include_disabled=True)) == 1
    assert sc.remove_schedule(db, "job.discover") is False


def test_only_registered_actions_can_be_scheduled(tmp_path):
    with pytest.raises(ValueError):
        sc.add_schedule(tmp_path / "m.db", "host.remote_restart", "daily", 7, 0, PT)
    with pytest.raises(ValueError):
        sc.add_schedule(tmp_path / "m.db", "job.discover", "fortnightly", 7, 0, PT)


def test_without_a_timezone_the_schedule_says_it_runs_on_utc(tmp_path):
    db = tmp_path / "m.db"
    sc.add_schedule(db, "job.discover", "daily", 7, 0, "")
    assert "set OPENFIST_TIMEZONE" in sc.describe(sc.list_schedules(db)[0])


# ----------------------------------------------------------------------------- the ticker
class _Ports:
    def __init__(self, db):
        self.db_path = str(db)
        self.calls = []

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, dict(args)))
        return {"ok": True}


async def _finds_three(ports):
    return {"ok": True, "summary": "Checked 2 board(s)", "notify": "3 new job(s) in your queue"}


async def _quiet(ports):
    return {"ok": True, "summary": "Checked 2 board(s): nothing new"}


async def _boom(ports):
    raise RuntimeError("browser down")


def test_a_due_row_runs_once_records_the_result_and_notifies(tmp_path):
    db = tmp_path / "m.db"
    ports = _Ports(db)
    sc.add_schedule(db, "job.discover", "daily", 7, 0, PT, now=_at(2026, 9, 27, 15))
    assert sc.due(db, _at(2026, 9, 28, 13, 59)) == []                      # not yet
    out = asyncio.run(sc.run_due(db, {"job.discover": _finds_three}, ports, _at(2026, 9, 28, 14, 1)))
    assert out == [{"action": "job.discover", "ok": True, "summary": "Checked 2 board(s)", "notified": True,
                    "next_run": "2026-09-29T14:00:00Z"}]
    assert ports.calls == [("notification_send", {"title": "OpenFist", "body": "3 new job(s) in your queue"})]
    row = sc.list_schedules(db)[0]
    assert row["last_ok"] == 1 and row["runs"] == 1 and row["failures"] == 0 and row["next_run"] == "2026-09-29T14:00:00Z"
    # the same minute again: nothing is due -- a slot runs once
    assert asyncio.run(sc.run_due(db, {"job.discover": _finds_three}, ports, _at(2026, 9, 28, 14, 2))) == []


def test_nothing_new_means_no_notification(tmp_path):
    db = tmp_path / "m.db"
    ports = _Ports(db)
    sc.add_schedule(db, "job.discover", "daily", 7, 0, PT, now=_at(2026, 9, 27, 15))
    out = asyncio.run(sc.run_due(db, {"job.discover": _quiet}, ports, _at(2026, 9, 28, 14, 1)))
    assert out[0]["ok"] and out[0]["notified"] is False and ports.calls == []


def test_a_failing_action_is_recorded_notified_and_does_not_kill_the_ticker(tmp_path):
    db = tmp_path / "m.db"
    ports = _Ports(db)
    sc.add_schedule(db, "job.discover", "daily", 7, 0, PT, now=_at(2026, 9, 27, 15))
    out = asyncio.run(sc.run_due(db, {"job.discover": _boom}, ports, _at(2026, 9, 28, 14, 1)))
    assert out[0]["ok"] is False and "RuntimeError: browser down" in out[0]["summary"]
    assert ports.calls[0][0] == "notification_send" and "failed" in ports.calls[0][1]["body"]
    row = sc.list_schedules(db)[0]
    assert row["last_ok"] == 0 and row["failures"] == 1 and row["next_run"] == "2026-09-29T14:00:00Z"
    assert "FAILED" in sc.render_schedules([row])
    for day in (29, 30):
        asyncio.run(sc.run_due(db, {"job.discover": _boom}, ports, _at(2026, 9, day, 14, 1)))
    assert "3 failures in a row" in sc.render_schedules(sc.list_schedules(db))


def test_a_missed_slot_runs_once_not_once_per_missed_day(tmp_path):
    db = tmp_path / "m.db"
    ports = _Ports(db)
    sc.add_schedule(db, "job.discover", "daily", 7, 0, PT, now=_at(2026, 9, 27, 15))
    out = asyncio.run(sc.run_due(db, {"job.discover": _finds_three}, ports, _at(2026, 10, 3, 20)))   # box was off 5 days
    assert len(out) == 1 and out[0]["next_run"] == "2026-10-04T14:00:00Z"


def test_an_unregistered_action_on_a_row_never_runs_anything(tmp_path):
    db = tmp_path / "m.db"
    sc.add_schedule(db, "job.discover", "daily", 7, 0, PT, now=_at(2026, 9, 27, 15))
    out = asyncio.run(sc.run_due(db, {}, _Ports(db), _at(2026, 9, 28, 14, 1)))
    assert out == [{"action": "job.discover", "ok": False, "summary": "unregistered"}]


def test_the_loop_beats_while_it_runs_and_stops_when_told(tmp_path):
    db = tmp_path / "m.db"
    assert sc.ticker_alive(db) is False                       # never ticked

    async def go():
        stop = asyncio.Event()
        task = asyncio.create_task(sc.run_forever(db, {}, _Ports, stop, tick_seconds=0.01))
        await asyncio.sleep(0.05)
        stop.set()
        await asyncio.wait_for(task, 1)
    asyncio.run(go())
    assert sc.ticker_alive(db) is True
    from datetime import timedelta
    assert sc.ticker_alive(db, datetime.now(UTC) + timedelta(seconds=sc.STALE_TICKS * sc.TICK_SECONDS + 1)) is False


def test_the_listing_warns_when_the_ticker_is_dead(tmp_path):
    db = tmp_path / "m.db"
    sc.add_schedule(db, "job.discover", "daily", 7, 0, PT)
    text = asyncio.run(sc.run_step({"args": {"action": "list"}}, {}, run_id="1", ports=_Ports(db)))["summary"]
    assert "WARNING: the scheduler is not running" in text
    sc.heartbeat(db)
    out = asyncio.run(sc.run_step({"args": {"action": "list"}}, {}, run_id="1", ports=_Ports(db)))
    assert "WARNING" not in out["summary"] and out["public"]["ticker_alive"] is True


def test_env_switch(monkeypatch):
    monkeypatch.delenv("OPENFIST_SCHEDULER", raising=False)
    assert sc.enabled_by_env() is True
    monkeypatch.setenv("OPENFIST_SCHEDULER", "off")
    assert sc.enabled_by_env() is False


# ----------------------------------------------------------------------------- the step
def test_run_step_adds_lists_removes(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_TIMEZONE", PT)
    db = tmp_path / "m.db"
    ports = _Ports(db)
    out = asyncio.run(sc.run_step({"args": {"action": "add", "target": "job.discover", "cadence": "daily", "hour": 7, "minute": 0}}, {}, run_id="1", ports=ports))
    assert out["ok"] and f"Scheduled: check the job boards for new jobs every day at 7 am ({PT})" in out["summary"]
    assert out["public"]["tz"] == PT and set(out["public"]) == {"action", "cadence", "hour", "minute", "tz", "next_run"}
    sc.heartbeat(db)
    out = asyncio.run(sc.run_step({"args": {"action": "list"}}, {}, run_id="1", ports=ports))
    assert out["ok"] and "1 thing(s) on a schedule" in out["summary"] and "Not run yet" in out["summary"]
    out = asyncio.run(sc.run_step({"args": {"action": "remove", "target": "job.discover"}}, {}, run_id="1", ports=ports))
    assert out["ok"] and out["public"] == {"removed": True} and "no longer" in out["summary"]
    out = asyncio.run(sc.run_step({"args": {"action": "list"}}, {}, run_id="1", ports=ports))
    assert "Nothing is on a schedule" in out["summary"]


# ----------------------------------------------------------------------------- the fence, structurally
def test_the_module_is_stdlib_only_and_reaches_the_host_only_to_notify():
    src = io.open(REPO / "openfist-service" / "scheduler.py", encoding="utf-8").read()
    tree = ast.parse(src)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    # ledger 11cc, triggers 11cd: memory-only; reliability 11ce: the ticker collects a running bench from its log (file_fetch, read-only)
    assert imported <= {"asyncio", "hashlib", "logging", "os", "re", "sqlite3", "datetime", "typing", "zoneinfo", "ledger", "triggers", "reliability", "semantic_index", "activity", "model_residency", "everyday", "night_presence", "self_loop", "run_marker", "sqlite_conn", "queue_notes"}   # 10bf QR1 part 4: queue_notes reads the host's queue_status only (test_qr1_queue_notes pins it); 10au D3R: run_marker marks everything the ticker starts (pure, no I/O); 11fr: the self-improvement night (self_loop starts loop.py on the host through run_script, detached, and reads its log back; its own tests pin that); 11dv: the embedding backfill waits while the card is lent; 11fj.1: Windows' Task Scheduler listed beside its own (read-only); 11fj.15: owner presence (read-only) starts a waiting night shift early
    tools = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.endswith("_send")}
    assert tools == {"notification_send"}
    assert "compile_host_fast_path_workflow" not in src and "planner" not in src.lower().replace("the planner", "")


def test_the_service_wires_the_scheduler_with_exactly_the_registered_actions():
    src = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
    assert "\nimport scheduler" in src
    assert 'SCHEDULED_ACTIONS = {"job.discover": job_discovery.discover_scheduled, "job.mail_sync": job_mail.sync_scheduled, "brief.daily": brief.brief_scheduled, "janitor.plan": janitor.plan_action, "notify": triggers.notify_action, "bench.nightly": reliability.bench_scheduled, "mod.watch": mod_watch.watch_scheduled, "feed.poll": feeds.poll_scheduled, "task.start": tasks.start_scheduled, "remind": scheduler.remind_scheduled, "perf.review": selfperf.review_scheduled, "improve.nightly": self_loop.improve_scheduled}' in src
    assert "scheduler.run_forever(str(get_memory_db_path()), SCHEDULED_ACTIONS, owner_ports, _SCHEDULER[\"stop\"])" in src
    assert '_SCHEDULER["stop"].set()' in src
    # the Event is created at start-up, never at import: on Python 3.9 asyncio.Event() binds the current loop and
    # a module reload from a test (or a thread) has none -- the pre-push suite on desk-pc runs 3.9 (2026-09-27)
    assert '_SCHEDULER: Dict[str, Any] = {"stop": None, "task": None}' in src
    assert '_SCHEDULER["stop"] = asyncio.Event()' in src
    assert '"__schedule__": scheduler.run_step' in src
    assert "scheduler.compile_schedule(_og, host_tools_set)" in src
    # the schedule compiles BEFORE job_discovery, or "check for new jobs every morning" would run once and never again
    assert src.index("scheduler.compile_schedule(_og") < src.index("job_discovery.compile_job_queue(_og")
    reg = io.open(REPO / "openfist-service" / "workflow_registry.py", encoding="utf-8").read()
    assert '"schedule.manage"' in reg
    assert "COPY scheduler.py /app/scheduler.py" in io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()
    example = io.open(REPO / ".env.example", encoding="utf-8").read()
    assert "OPENFIST_TIMEZONE=" in example and "OPENFIST_SCHEDULER=" in example
    # zone data ships with the service: Windows (native mode) has no system zoneinfo at all
    assert "tzdata" in io.open(REPO / "openfist-service" / "requirements.txt", encoding="utf-8").read()


def test_discover_scheduled_notifies_on_new_jobs_and_on_a_dead_check():
    import job_discovery as jd

    async def fake_ok(ports):
        return {"ok": True, "boards": [{"company": "Acme", "count": 3, "new": 1}], "new_total": 1,
                "top": [{"company": "Acme", "title": "EM", "score": 80}], "message": "Checked 1 board(s)"}

    async def fake_quiet(ports):
        return {"ok": True, "boards": [{"company": "Acme", "count": 3, "new": 0}], "new_total": 0, "top": [], "message": "Checked 1 board(s)"}

    async def fake_dead(ports):
        return {"ok": True, "boards": [{"company": "Acme", "error": "timeout"}], "new_total": 0, "top": [], "message": "Checked 1 board(s): Acme: timeout"}

    async def fake_nowatch(ports):
        return {"ok": False, "boards": [], "message": "You are not watching any companies yet."}

    orig = jd.discover
    try:
        jd.discover = fake_ok
        out = asyncio.run(jd.discover_scheduled(None))
        assert out["ok"] and "1 new job(s) in your queue: Acme — EM (80)" in out["notify"]
        jd.discover = fake_quiet
        out = asyncio.run(jd.discover_scheduled(None))
        assert out["ok"] and out["notify"] == ""
        jd.discover = fake_dead
        out = asyncio.run(jd.discover_scheduled(None))
        assert out["ok"] is False and "every board failed" in out["notify"]
        jd.discover = fake_nowatch
        out = asyncio.run(jd.discover_scheduled(None))
        assert out["ok"] is False and "not watching" in out["notify"]
    finally:
        jd.discover = orig


# ----------------------------------------------------------------------------- 11ca: the second action
@pytest.mark.parametrize("goal", ["check my job email every morning at 7", "check my inbox for new jobs every weekday at 8",
                                  "sync my job mail daily at 6am", "check the inbox for recruiter replies every day"])
def test_the_inbox_check_is_the_second_schedulable_action(goal):
    p = sc.parse_schedule_request(goal)
    assert p and p["action"] == "add" and p["target"] == "job.mail_sync"


def test_the_inbox_check_needs_the_host_tool_and_says_so_when_missing():
    wf = sc.compile_schedule("check my job email every morning at 7", set())
    assert wf["inputs"] == {"action": "unavailable", "target": "job.mail_sync", "tool": "browser_navigate"}
    out = asyncio.run(sc.run_step({"args": wf["inputs"]}, {}, run_id="1", ports=_Ports(":memory:")))
    assert out["ok"] is False and "browser_navigate" in out["summary"] and "11ca" in out["summary"]
    wf = sc.compile_schedule("check my job email every morning at 7", {"browser_navigate"})
    assert wf["inputs"]["action"] == "add" and wf["inputs"]["target"] == "job.mail_sync"
    # the boards need no tool beyond what discovery already has
    assert sc.compile_schedule("check for new jobs every morning at 7", set())["inputs"]["action"] == "add"
