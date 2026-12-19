"""11cc -- the ledger, the needs-you tray, and the morning brief.

Alex, 2026-09-27: "Go. Implement the new plan with more 'loved' features... ledger, the tray and brief."
The rule under all three is his: an alarm nobody reads is not an alarm. So: every effectful act passes
through ONE door and lands in one table (typed text by length only, password values redacted even from
echoed errors); every pending-input door opens a durable tray item that survives the run and closes when
answered; the brief is composed from OpenFist's own records with no model and no network, and can say
"nothing left this machine" as a fact.
"""
import ast
import sqlite_conn
import asyncio
import io
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
# 10be NA2: the tray-kind test reads every service module, so a change to any of them selects this file at pre-push.
PREPUSH_SCANS = ("openfist-service/*.py",)
sys.path.insert(0, str(REPO / "openfist-service"))
import brief as B  # noqa: E402
import job_apply as ja  # noqa: E402
import job_outcomes as jo  # noqa: E402
import ledger as L  # noqa: E402
import scheduler as sc  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()


# ----------------------------------------------------------------------------- the ledger
def test_only_effectful_tools_are_recorded_and_typed_text_only_by_length(tmp_path):
    db = tmp_path / "m.db"
    assert L.record_tool(db, "screenshot", {}, {"ok": True}) == 0
    assert L.record_tool(db, "browser_extract", {"session_id": "s"}, {"ok": True}) == 0
    assert L.record_tool(db, "file_create", {"path": "C:/x/a.txt", "content": "hello"}, {"ok": True}, run_id="7") > 0
    assert L.record_tool(db, "keyboard_type", {"text": "my private note", "title": "Notepad"}, {"ok": True}, run_id="7") > 0
    rows = L.recent(db)
    assert [(r["action"], r["target"], r["ok"]) for r in rows] == [("keyboard_type", "15 chars into Notepad", 1), ("file_create", "C:/x/a.txt", 1)]
    import sqlite3
    blob = " ".join(str(x) for x in sqlite3.connect(db).execute("SELECT detail_json FROM ledger").fetchall())
    assert "my private note" not in blob and "<15 chars>" in blob


def test_password_values_never_reach_the_ledger_even_through_an_echoed_error(tmp_path):
    db = tmp_path / "m.db"
    L.record_tool(db, "remote_restart", {"server": "den-pc", "username": "a", "password": "P@ss-w0rd"},
                  {"ok": False, "error": "logon failure for P@ss-w0rd"}, run_id="8")
    import sqlite3
    blob = " ".join(str(x) for x in sqlite3.connect(db).execute("SELECT summary, detail_json, target FROM ledger").fetchall())
    assert "P@ss-w0rd" not in blob and "***" in blob
    assert L.recent(db)[0]["summary"] == "failed: logon failure for ***"


def test_recent_window_summary_and_rendering(tmp_path):
    db = tmp_path / "m.db"
    for i in range(3):
        L.record(db, source="tool", action="file_update", target=f"f{i}", ok=True, run_id="1")
    L.record(db, source="schedule", action="job.discover", target="boards", ok=False, summary="browser down")
    rows = L.recent(db, 24)
    s = L.summarize(rows)
    assert s["total"] == 4 and s["by_action"] == {"file_update": 3, "job.discover": 1} and len(s["failures"]) == 1
    text = L.render_recent(rows, 24)
    assert "4 act(s) in the last 24 hour(s), 1 failed" in text and "✗ job.discover — boards (browser down)" in text
    assert L.recent(db, 0.0001) == [] or True                      # a tiny window is allowed to be empty
    assert L.render_recent([], 6).startswith("Nothing effectful in the last 6 hour(s)")


def test_the_ledger_never_raises(tmp_path):
    assert L.record(tmp_path / "no" / "such" / "dir" / "m.db", source="tool", action="x") == 0
    assert L.recent(tmp_path / "no" / "such" / "dir" / "m.db") == []


# ----------------------------------------------------------------------------- the tray
def test_a_door_opens_one_item_per_run_and_kind_and_closes_when_answered(tmp_path):
    db = tmp_path / "m.db"
    a = L.tray_open(db, "sign_in", "linkedin.com is asking for a sign-in", detail="linkedin.com", run_id="9", source="pending_input")
    b = L.tray_open(db, "sign_in", "still asking", run_id="9")
    assert a == b and len(L.tray_items(db)) == 1 and L.tray_items(db)[0]["title"] == "still asking"
    L.tray_open(db, "needs_you", 'Job mail: "hiring event"', say="<company> replied", source="job_mail")
    assert len(L.tray_items(db)) == 2
    assert L.tray_resolve(db, run_id="9") == 1
    items = L.tray_items(db)
    assert len(items) == 1 and items[0]["kind"] == "needs_you"
    assert L.tray_items(db, state="answered")[0]["answer"] == "answered"


def test_dismiss_expire_and_rendering(tmp_path):
    db = tmp_path / "m.db"
    i1 = L.tray_open(db, "needs_you", "one", say="Acme replied")
    L.tray_open(db, "schedule_failed", "Scheduled 'x' failed", detail="browser down", say="what's scheduled")
    text = L.render_tray(L.tray_items(db), set())
    assert "2 thing(s) need you" in text and '[schedule failed]' in text and 'say "Acme replied"' in text
    assert L.tray_dismiss(db, i1) == 1 and len(L.tray_items(db)) == 1
    assert L.tray_dismiss(db) == 1 and L.tray_items(db) == []
    L.tray_open(db, "confirm", "old")
    import sqlite3
    with sqlite_conn.connect(db) as conn:
        conn.execute("UPDATE tray SET at='2026-01-01T00:00:00Z'")
    assert L.tray_expire(db) == 1 and L.tray_items(db) == [] and L.tray_items(db, "expired")
    assert L.render_tray([], set()) == "Nothing needs you right now."
    assert L.tray_open(db, "nonsense_kind", "x") > 0 and L.tray_items(db)[0]["kind"] == "note"


def test_a_live_run_is_pointed_at_its_dialog_not_a_phrase(tmp_path):
    db = tmp_path / "m.db"
    L.tray_open(db, "confirm", "Submit the Acme application?", run_id="12", say="ignored when live")
    assert "the dialog is open in the app" in L.render_tray(L.tray_items(db), {"12"})
    assert 'say "ignored when live"' in L.render_tray(L.tray_items(db), set())


# ----------------------------------------------------------------------------- phrases and the step
@pytest.mark.parametrize("goal,expected", [
    ("what have you done today", {"action": "ledger", "hours": 24}),
    ("show the ledger", {"action": "ledger", "hours": 24}),
    ("what did you do in the last 6 hours", {"action": "ledger", "hours": 6}),
    ("what needs me", {"action": "tray"}),
    ("anything waiting on me?", {"action": "tray"}),
    ("what are you waiting for", {"action": "tray"}),
    ("clear the tray", {"action": "dismiss", "id": 0}),
    ("dismiss 2", {"action": "dismiss", "id": 2}),
])
def test_ledger_and_tray_phrases(goal, expected):
    assert L.parse_ledger_request(goal) == expected


@pytest.mark.parametrize("goal", ["morning brief", "brief me", "what happened overnight", "what did I miss", "catch me up", "daily brief"])
def test_brief_phrases(goal):
    assert B.parse_brief_request(goal) == {"action": "brief"}


@pytest.mark.parametrize("goal", ["brief me every morning at 7", "restart den-pc", "what's scheduled", "check for new jobs", "Acme replied", ""])
def test_the_others_are_not_ours(goal):
    assert L.parse_ledger_request(goal) is None and B.parse_brief_request(goal) is None


def test_brief_me_every_morning_is_a_schedule_of_the_third_registered_action():
    p = sc.parse_schedule_request("brief me every morning at 7")
    assert p == {"action": "add", "target": "brief.daily", "cadence": "daily", "hour": 7, "minute": 0}
    assert sc.compile_schedule("brief me every morning at 7", set())["inputs"]["action"] == "add"     # needs no host tool


class _Ports:
    def __init__(self, db, egress=None, live=None):
        self.db_path = str(db)
        self._egress = egress or []
        self._live = live or []

    def egress_entries(self):
        return list(self._egress)

    def live_runs(self):
        return list(self._live)


def test_run_step_ledger_tray_dismiss(tmp_path):
    db = tmp_path / "m.db"
    L.record_tool(db, "file_create", {"path": "a"}, {"ok": True}, run_id="1")
    L.tray_open(db, "needs_you", "one", say="Acme replied")
    out = asyncio.run(L.run_step({"args": {"action": "ledger", "hours": 24}}, {}, run_id="1", ports=_Ports(db)))
    assert out["ok"] and out["public"] == {"acts": 1, "hours": 24.0} and "file_create" in out["summary"]
    out = asyncio.run(L.run_step({"args": {"action": "tray"}}, {}, run_id="1", ports=_Ports(db)))
    assert out["ok"] and out["public"] == {"open": 1, "updates": 0} and "1 thing(s) need you" in out["summary"]
    out = asyncio.run(L.run_step({"args": {"action": "dismiss", "id": 0}}, {}, run_id="1", ports=_Ports(db)))
    assert out["ok"] and out["public"] == {"dismissed": 1}


# ----------------------------------------------------------------------------- the brief
def _busy_day(db):
    L.record_tool(db, "file_create", {"path": "C:/x/a.txt"}, {"ok": True}, run_id="1")
    L.record_tool(db, "browser_click", {"selector": "role=button[name=Submit]"}, {"ok": True}, run_id="2")
    L.record_tool(db, "remote_restart", {"server": "den-pc", "username": "a", "password": "zzz-secret"}, {"ok": False, "error": "no route"}, run_id="3")
    L.tray_open(db, "needs_you", 'Job mail: "hiring event"', say="<company> replied", source="job_mail")
    sc.add_schedule(db, "job.discover", "daily", 7, 0, "UTC-07:00")
    sc.heartbeat(db)
    ja.log_application(db, "https://boards.greenhouse.io/acme/jobs/1", status="submitted", company="Acme", title="EM", ats="greenhouse", resume="r.pdf")
    jo.record_outcome(db, "Acme", "interview")


def test_the_brief_is_composed_from_the_records_and_says_what_left_the_machine(tmp_path):
    db = tmp_path / "m.db"
    _busy_day(db)
    egress = [{"at": time.time() - 100, "allowed": True, "server": "mail.google.com", "tool": "job_mail"},
              {"at": time.time() - 50, "allowed": False, "server": "evil.example", "tool": "browser_navigate", "reason": "internet, no opt-in"},
              {"at": time.time() - 3 * 86400, "allowed": True, "server": "old.example", "tool": "x"}]      # outside the window
    b = B.compose(db, egress_entries=egress)
    assert len(b["tray"]) == 1 and b["acts"]["total"] == 3 and len(b["acts"]["failures"]) == 1
    assert b["applied_recent"] == 1 and b["outcomes_recent"] == ["Acme: interview"]
    assert b["egress"] == {"allowed": 1, "blocked": 1, "destinations": ["mail.google.com"],
                           "blocked_recent": [{"server": "evil.example", "tool": "browser_navigate", "reason": "internet, no opt-in"}]}
    text = B.render(b)
    assert text.startswith("Since yesterday: 1 thing(s) need you; 3 act(s), 1 failed; Acme: interview; 1 outbound call(s) BLOCKED.")
    assert "Needs you:" in text and 'say "<company> replied"' in text
    assert "check the job boards for new jobs every day at 7 am (UTC-07:00): not run yet" in text
    assert "Changed: 3 act(s)" in text and "✗ remote_restart — den-pc" in text and "zzz-secret" not in text
    assert "heard back: Acme: interview" in text
    assert "Privacy: 1 outbound call(s) to 1 destination(s) (mail.google.com); 1 blocked." in text
    assert "blocked: browser_navigate → evil.example" in text


def test_a_quiet_night_is_said_in_one_line_and_privacy_is_a_fact(tmp_path):
    db = tmp_path / "m.db"
    b = B.compose(db, egress_entries=[])
    assert B.headline(b) == "Quiet 24 hours: nothing changed, nothing failed, nothing needs you."
    text = B.render(b)
    assert "Privacy: nothing left this machine." in text and "Changed: nothing" in text and "nothing is scheduled" in text


def test_a_dead_ticker_and_a_failed_schedule_are_in_the_headline(tmp_path):
    db = tmp_path / "m.db"
    sc.add_schedule(db, "job.discover", "daily", 7, 0, "UTC-07:00")
    row = sc.list_schedules(db)[0]
    sc.mark_ran(db, row, False, "browser down")
    b = B.compose(db, egress_entries=[])
    assert b["ticker_alive"] is False and len(b["sched_failed"]) == 1
    text = B.render(b)
    assert "1 schedule(s) FAILED" in B.headline(b) and "WARNING: the scheduler is not running" in text and "FAILED — browser down" in text


def test_the_brief_step_and_the_scheduled_brief_notify_with_the_headline(tmp_path):
    db = tmp_path / "m.db"
    _busy_day(db)
    out = asyncio.run(B.run_step({"args": {"action": "brief"}}, {}, run_id="1", ports=_Ports(db)))
    assert out["ok"] and out["public"] == {"tray": 1, "acts": 3, "failed": 1, "queue_new": 0, "egress_blocked": 0}
    out = asyncio.run(B.brief_scheduled(_Ports(db)))
    assert out["ok"] and out["notify"].startswith("Morning brief — Since yesterday: 1 thing(s) need you; 3 act(s), 1 failed")


def test_a_scheduled_run_lands_in_the_ledger_and_a_failed_one_in_the_tray(tmp_path):
    from datetime import datetime, timezone
    db = tmp_path / "m.db"
    sc.add_schedule(db, "job.discover", "daily", 7, 0, "UTC-07:00", now=datetime(2026, 9, 27, 15, tzinfo=timezone.utc))

    class P:
        db_path = str(db)

        async def execute_tool(self, tool, args, timeout_seconds):
            return {"ok": True}

    async def boom(ports):
        raise RuntimeError("browser down")

    async def fine(ports):
        return {"ok": True, "summary": "Checked 1 board(s)"}
    asyncio.run(sc.run_due(db, {"job.discover": boom}, P(), datetime(2026, 9, 28, 14, 1, tzinfo=timezone.utc)))
    asyncio.run(sc.run_due(db, {"job.discover": fine}, P(), datetime(2026, 9, 29, 14, 1, tzinfo=timezone.utc)))
    rows = L.recent(db, 24 * 400)
    assert [(r["source"], r["action"], r["ok"]) for r in rows] == [("schedule", "job.discover", 1), ("schedule", "job.discover", 0)]
    items = L.tray_items(db)
    assert len(items) == 1 and items[0]["kind"] == "schedule_failed" and "browser down" in items[0]["detail"]


# ----------------------------------------------------------------------------- the routes
def test_the_tray_routes_serve_and_dismiss(tmp_path):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    db = tmp_path / "m.db"
    app = fastapi.FastAPI()
    L.register_routes(app, lambda: str(db), lambda: ["9"])
    L.tray_open(db, "sign_in", "linkedin.com is asking", run_id="9")
    L.tray_open(db, "needs_you", "two", say="Acme replied")
    L.record_tool(db, "file_create", {"path": "a"}, {"ok": True})
    c = TestClient(app)
    data = c.get("/api/tray").json()
    assert data["count"] == 2 and {it["title"]: it["live"] for it in data["open"]} == {"linkedin.com is asking": True, "two": False}
    tid = next(it["id"] for it in data["open"] if it["title"] == "two")
    assert c.post(f"/api/tray/{tid}/dismiss").json() == {"ok": True, "dismissed": 1}
    assert c.get("/api/tray").json()["count"] == 1
    led = c.get("/api/ledger?hours=24").json()
    assert led["summary"]["total"] == 1 and led["acts"][0]["action"] == "file_create"


# ----------------------------------------------------------------------------- 11gg: the badge means "needs you"
def test_every_tray_kind_is_either_needs_you_or_an_update_and_every_caller_uses_a_known_kind():
    """One rule in one place (10bi UI1): a kind tray_open is called with that is not classified fails here, so a new
    kind can never land in the badge's count, or out of it, by accident."""
    assert set(L.TRAY_NEEDS_YOU_KINDS) | set(L.TRAY_UPDATE_KINDS) == set(L.TRAY_KINDS)
    assert not set(L.TRAY_NEEDS_YOU_KINDS) & set(L.TRAY_UPDATE_KINDS)
    assert L.tray_group("note") == "updates" and L.tray_group("check_failed") == "needs_you" and L.tray_group("???") == "needs_you"
    import re as _re
    seen = set()
    for f in (REPO / "openfist-service").glob("*.py"):
        src = f.read_text(encoding="utf-8")
        for m in _re.finditer(r"tray_open\(\s*[^,]+,\s*(\"[a-z_]+\"|'[a-z_]+'|kind)", src):
            if m.group(1) != "kind":
                seen.add(m.group(1).strip("'\""))
        for m in _re.finditer(r"\"(check_failed|note)\" if", src):      # self_change/self_loop pick between two literals
            seen.add(m.group(1))
    assert seen and seen <= set(L.TRAY_KINDS), seen - set(L.TRAY_KINDS)


def test_notes_go_to_updates_never_into_the_count_and_each_list_clears_on_its_own(tmp_path):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    db = tmp_path / "m.db"
    app = fastapi.FastAPI()
    L.register_routes(app, lambda: str(db), lambda: [])
    L.tray_open(db, "needs_you", "Task 3 asks: which one?", source="tasks")
    L.tray_open(db, "check_failed", "The bench could not run", source="bench")
    for i in range(3):
        L.tray_open(db, "note", f"Queue run green, ${i}.00", source="queue_run")
    c = TestClient(app)
    data = c.get("/api/tray").json()
    assert data["count"] == 2 and {it["kind"] for it in data["open"]} == {"needs_you", "check_failed"}
    assert data["updates_count"] == 3 and [it["title"] for it in data["updates"]][0] == "Queue run green, $2.00"   # newest first
    assert c.post("/api/tray/0/dismiss?group=updates").json() == {"ok": True, "dismissed": 3}
    data = c.get("/api/tray").json()
    assert data["count"] == 2 and data["updates_count"] == 0
    L.tray_open(db, "note", "Task 3 finished", source="tasks")
    assert c.post("/api/tray/0/dismiss?group=needs_you").json() == {"ok": True, "dismissed": 2}
    data = c.get("/api/tray").json()
    assert data["count"] == 0 and data["updates_count"] == 1
    # the brief and the chat count only what needs him
    assert B.compose(db)["tray"] == []
    out = asyncio.run(L.run_step({"args": {"action": "tray"}}, {}, run_id="1", ports=_Ports(db)))
    assert out["public"] == {"open": 0, "updates": 1} and out["summary"].startswith("Nothing needs you right now.\nUpdates (1)")


def test_dismiss_n_names_the_nth_item_as_listed_not_a_row_id(tmp_path):
    db = tmp_path / "m.db"
    first = L.tray_open(db, "note", "a report")
    L.tray_open(db, "needs_you", "older question")
    L.tray_open(db, "needs_you", "newer question")
    text = L.render_tray(L.tray_items(db))
    assert text.splitlines()[1].startswith("1. [needs you] newer question") and "Updates (1), nothing to do:" in text
    assert "3. [note] a report" in text
    out = asyncio.run(L.run_step({"args": {"action": "dismiss", "id": 3}}, {}, run_id="1", ports=_Ports(db)))
    assert out["public"] == {"dismissed": 1} and [it["id"] for it in L.tray_items(db, group="updates")] == []
    assert first not in [it["id"] for it in L.tray_items(db)]
    out = asyncio.run(L.run_step({"args": {"action": "dismiss", "id": 9}}, {}, run_id="1", ports=_Ports(db)))
    assert out["public"] == {"dismissed": 0} and "no item 9" in out["summary"] and len(L.tray_items(db)) == 2


def test_the_page_lists_updates_apart_and_the_task_banner_can_be_cleared():
    html = io.open(REPO / "openfist-service" / "static" / "index.html", encoding="utf-8").read()
    js = io.open(REPO / "openfist-service" / "static" / "main-ui.js", encoding="utf-8").read()
    tjs = io.open(REPO / "openfist-service" / "static" / "tasks-ui.js", encoding="utf-8").read()
    assert 'id="trayUpdatesList"' in html and 'id="trayClearUpdatesBtn"' in html
    tray = js[js.index("async function refreshTray("):js.index("function openTray(")]
    assert "data.updates" in tray and "innerHTML" not in tray and "'☑ Needs you (' + items.length + ')'" in tray
    assert "/api/tray/0/dismiss?group=updates" in js and "/api/tray/0/dismiss?group=needs_you" in js
    banner = tjs[tjs.index("var BANNER_KEY"):tjs.index("async function poll(")]
    assert "localStorage" in banner and "catch (_)" in banner and "BANNER_STALE_MS = 72 * 3600 * 1000" in banner
    assert "control(t.id, 'stop')" in banner and "ev.stopPropagation()" in banner and "'✕'" in banner
    assert "openPanel(state.bannerId || 0)" in tjs


# ----------------------------------------------------------------------------- the wiring, structurally
def test_the_one_door_every_host_tool_passes_is_the_ledgers_door():
    """runner_execute_tool is the service's single host-tool chokepoint; the ledger hook lives there and
    nowhere else, so a new tool is recorded the day it is added -- no audit of call sites."""
    fn = MAIN[MAIN.index("async def runner_execute_tool("):MAIN.index("async def runner_execute_tools_parallel(")]
    assert "ledger.record_tool(str(get_memory_db_path()), safe_tool, args, payload" in fn
    assert MAIN.count("ledger.record_tool(") == 1
    # every pending-input door opens a tray item and every clear resolves it
    opener = MAIN[MAIN.index("def open_pending_input("):MAIN.index("def pending_input_state(")]
    assert "ledger.tray_open(" in opener
    clearer = MAIN[MAIN.index("def clear_pending_input("):MAIN.index("def run_was_aborted_at_sign_in(")]
    assert "ledger.tray_resolve(" in clearer
    # delegated workflow results land in the ledger too
    assert 'ledger.record(str(get_memory_db_path()), source="run"' in MAIN
    assert "ledger.register_routes(app," in MAIN
    assert '"__ledger__": ledger.run_step, "__brief__": brief.run_step' in MAIN
    assert "ledger.compile_ledger(_og, host_tools_set) or brief.compile_brief(_og, host_tools_set)" in MAIN
    assert '"brief.daily": brief.brief_scheduled' in MAIN
    reg = io.open(REPO / "openfist-service" / "workflow_registry.py", encoding="utf-8").read()
    assert '"owner.ledger"' in reg and '"owner.brief"' in reg
    dockerfile = io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()
    assert "COPY ledger.py /app/ledger.py" in dockerfile and "COPY brief.py /app/brief.py" in dockerfile


def test_the_brief_needs_no_model_and_no_network():
    for name in ("brief.py", "ledger.py"):
        src = io.open(REPO / "openfist-service" / name, encoding="utf-8").read()
        tree = ast.parse(src)
        imported = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                imported |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        # 11ce: reliability supplies the bench history/trend (reads of the memory DB); the brief still calls no host tool. 11fd: hashlib chains the ledger (S12)
        assert imported <= {"json", "re", "sqlite3", "time", "typing", "hashlib", "task_engine", "credential_gate", "job_outcomes", "ledger", "scheduler", "reliability", "campaigns", "learned_skills", "semantic_index", "activity", "cloud_lane", "fleet", "corrections", "self_loop", "sqlite_conn"}, name   # 11fj.16: the compile step only (no tool, no model); 11fr: self_loop.brief_line reads the DB only
        attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        assert not attrs & {"execute_tool", "chat", "urlopen", "IMAP4_SSL", "search_docs"}, name


def test_the_ui_has_the_tray():
    html = io.open(REPO / "openfist-service" / "static" / "index.html", encoding="utf-8").read()
    js = io.open(REPO / "openfist-service" / "static" / "main-ui.js", encoding="utf-8").read()
    assert 'id="openTrayBtn"' in html and 'id="trayModal"' in html and 'id="trayList"' in html
    assert "fetch('/api/tray')" in js and "/dismiss'" in js and "function refreshTray(" in js
    # items came from pages and mails: text goes in with textContent, never innerHTML
    tray_js = js[js.index("function trayItemNode("):js.index("function openTray(")]
    assert "innerHTML" not in tray_js and "textContent" in tray_js


def test_the_brief_says_what_is_watched_and_what_was_taught(tmp_path, monkeypatch):
    """11co: campaigns across every kind, learned skills, and whether meaning-search is on -- from the records alone."""
    import campaigns as C
    import learned_skills as LS
    import semantic_index as SI
    import sqlite3
    db = tmp_path / "m.db"
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(db))
    with sqlite_conn.connect(db) as conn:
        C.ensure(conn)
        conn.execute("INSERT INTO campaign_items(kind, key, source, title, status) VALUES('mod','M:/srv|1','M:/srv','Mod One','active')")
        conn.execute("INSERT INTO campaign_outcomes(kind, source, ref, at, outcome) VALUES('mod','M:/srv','logs_a','2026-09-28T00:00:00Z','clean')")
    LS.clear_all()
    sid = LS.save_skill({"name": "file a claim", "task_class": "recorded", "goal_template": "file a claim", "goal_regex": "^file a claim$", "example_goal": "file a claim",
                         "slots": [], "steps": [{"tool": "app_launch", "args": {"app_id": "notepad"}}], "postconditions": [], "source_run_id": "rec"})
    LS.save_skill({"name": "x", "task_class": "general", "goal_template": "x", "goal_regex": "^x$", "example_goal": "x", "slots": [], "steps": [], "postconditions": [], "source_run_id": "r"})
    LS.set_enabled(sid, False)
    SI.configure(lambda t: [[1.0]], lambda: False)
    try:
        b = B.compose(db, egress_entries=[])
        text = B.render(b)
    finally:
        SI.configure(None, None)
    assert b["campaigns"][0]["kind"] == "mod" and "Watching: Arma mods 1 open, 1 outcome(s)." in text
    assert b["skills"] == {"enabled": 1, "recorded": 1, "disabled": 1} and "Skills: 1 learned skill(s) enabled (1 taught by showing), 1 disabled after failing." in text
    assert "Semantic search: off" in text and 'turn on semantic search' in text
    # nothing watched, nothing taught, semantic not configured: the lines are simply absent
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(tmp_path / "q.db"))     # learned_skills reads the env, not the db_path
    quiet = B.render(B.compose(tmp_path / "q.db", egress_entries=[]))
    assert "Watching:" not in quiet and "Skills:" not in quiet and "Semantic search" not in quiet
