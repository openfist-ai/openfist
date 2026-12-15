"""11fr SI4 (PLAN 10au) -- the `self` kind, part one: change requests, the night's one-off build, and its dry run.

The owner, 2026-12-06 (11fr.1): code changes the loop makes ship on a green bench. 2026-12-08 (11fy item 2): OpenFist's
own use of Claude Code stays a one-off -- each SI4 build is for one specific failure the tests found. What these hold:
  * only the fixed set's always-failing findings that no setting answered become change requests; never another lane's
    run (D3R), an unread trace, or a server error with no evidence;
  * a cluster (category, task class) must fail two completed nights in a row; a night it passes starts it over;
  * a build starts only at night on his clock, one a night, under "always" with budget left, for OpenFist's own
    registered project, with Claude Code installed and no other host job running; without "always" the tray asks;
  * the build passes the service's chokepoint only inside the self-change scope, with quiet_only, and never the cloud;
  * where a self change may write: openfist-service/ outside the protected paths, and only NEW tests;
  * the dry run changes nothing: no Claude Code, no request row touched, only reads of the host.
Fakes only: nothing here reaches a host, Claude Code or git.
"""
import asyncio
import base64
import json
import sqlite3
import sqlite_conn
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "scripts" / "selfimprove"))
sys.path.insert(0, str(REPO / "scripts" / "bench"))

import claude_code_lane  # noqa: E402
import ledger  # noqa: E402
import permissions  # noqa: E402
import projects  # noqa: E402
import run_marker  # noqa: E402
import self_change as SC  # noqa: E402
import self_improve as si  # noqa: E402
import self_loop as S  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("openfist-service/*.py", "host-control-agent/*.py")

NIGHT = datetime(2026, 12, 9, 11, 0, tzinfo=timezone.utc)    # 03:00 in Los Angeles
DAY = datetime(2026, 12, 9, 20, 0, tzinfo=timezone.utc)      # 12:00 in Los Angeles


def run(coro):
    return asyncio.run(coro)


def finding(task, category="wrong_content", determinism="always", cls=None, evidence=("expected 'x', got 'y'",)):
    return {"task": task, "class": cls or task.split(".")[0], "category": category, "determinism": determinism,
            "evidence": list(evidence), "run_ids": ["101", "102"]}


class Ports:
    """The service's ports as the ticker has them: execute_tool, and execute_owner_tool, which passes the same net as
    runner_execute_tool (run_marker.refusal on the call's context)."""

    def __init__(self, db, installed=True, jobs=None):
        self.db_path = str(db)
        self.calls = []
        self.installed = installed
        self.jobs = jobs or []
        self.egress = []

    def record_egress(self, *a, **k):
        self.egress.append((a, k))

    async def execute_tool(self, tool, args, timeout_seconds=None):
        self.calls.append(("tool", tool, dict(args)))
        if tool == "job_list":
            return {"ok": True, "result": {"ok": True, "jobs": list(self.jobs), "queue": []}}
        if tool == "file_fetch":
            return {"ok": True, "result": {"ok": True, "content_base64": base64.b64encode(getattr(self, "log_text", "").encode()).decode()}}
        if tool == "gpu_users":   # 10bd GW3: a quiet card unless a test says otherwise
            return {"ok": True, "result": {"ok": True, "quick": True, "gpu": {"util": 3.0}, "running": []}}
        raise AssertionError(f"unexpected host tool {tool}")

    async def execute_owner_tool(self, tool, args, timeout_seconds=None):
        refused = run_marker.refusal({}, tool)      # the chokepoint's net, on whatever scope the caller is in
        self.calls.append(("owner", tool, dict(args), refused))
        if refused:
            return {"ok": False, "error": refused, "refused": "unattended"}
        if tool == "claude_code_status":
            return {"ok": True, "result": {"ok": True, "installed": self.installed, "where": "version 2 (test)"}}
        if tool == "claude_code_run":
            return {"ok": True, "result": {"ok": True, "id": "cc-test-0001", "job": "j1", "branch": "openfist/claude-test-0001",
                                           "worktree": "W", "budget_usd": args.get("budget_usd")}}
        if tool == "claude_code_result":
            return {"ok": True, "result": {"ok": True, "running": True}}
        raise AssertionError(f"unexpected owner tool {tool}")

    def owner_calls(self, tool):
        return [c for c in self.calls if c[0] == "owner" and c[1] == tool]


@pytest.fixture()
def db(tmp_path, monkeypatch):
    path = tmp_path / "of.db"
    monkeypatch.setenv("OPENFIST_TIMEZONE", "America/Los_Angeles")
    monkeypatch.setenv("OPENFIST_CLOUD_DAILY_BUDGET_USD", "10")
    monkeypatch.delenv("OPENFIST_SELF_CHANGE", raising=False)
    monkeypatch.delenv("OPENFIST_SELF_CHANGE_PROJECT", raising=False)
    monkeypatch.setattr(claude_code_lane, "watch_later", lambda *a, **k: None)   # no background watcher in a unit test
    p = projects.register(path, "openfist", "R:\\repo")
    projects.set_command(path, p["id"], "test", "python -m pytest tests/ -q")
    return path


def always(db):
    permissions.set_decision(db, "cloud", "always", "test")


def two_nights(db, items, first=NIGHT - timedelta(days=1), second=NIGHT):
    SC.record_night(db, items, first)
    return SC.record_night(db, items, second)


# --------------------------------------------------------------------------- which failures become change requests
def test_only_always_failing_findings_no_setting_answered_become_requests():
    findings = [finding("files.append_line"), finding("info.math", determinism="flaky"),
                finding("artifact.python_script", category="other_lane"), finding("skills.x", category="unknown"),
                finding("files.crash", category="server_error", evidence=()), finding("files.boom", category="server_error"),
                finding("skills.disk_space", category="no_action_taken")]
    proposals = [{"knob": "OPENFIST_PROMPT_STEP_VERSION", "task": "skills.disk_space"}]
    got = {u["task"]: u for u in si.unanswered(findings, proposals)}
    assert set(got) == {"files.append_line", "files.boom"}
    assert got["files.append_line"]["class"] == "files" and got["files.append_line"]["evidence"]


def test_the_night_reports_what_no_setting_answered():
    src = (REPO / "scripts" / "selfimprove" / "loop.py").read_text(encoding="utf-8")
    body = src.split("def cmd_cycle", 1)[1].split("\ndef ", 1)[0]
    # 11fr SI5: against the settings' own proposals, so a model night (whose one change is the model) reports the same
    assert 'tuned = si.propose(' in body and 'state["unanswered"] = si.unanswered(findings, tuned)' in body
    assert body.index('state["unanswered"]') < body.index("if not proposals:"), "nothing_to_try nights must report them too"


def test_a_cluster_must_fail_two_nights_in_a_row(db):
    items = si.unanswered([finding("files.append_line"), finding("files.create_utf8")], [])
    first = SC.record_night(db, items, NIGHT - timedelta(days=1))
    assert first["new"] == 1 and first["ready"] == [], "one request per (category, class), not ready after one night"
    assert SC.record_night(db, items, NIGHT)["ready"] == ["wrong_content:files"]
    row = SC._rows(db)[0]
    assert row["nights_seen"] == 2 and sorted(json.loads(row["tasks_json"])) == ["files.append_line", "files.create_utf8"]


def test_a_night_it_passes_starts_it_over(db):
    items = si.unanswered([finding("files.append_line")], [])
    SC.record_night(db, items, NIGHT - timedelta(days=2))
    SC.record_night(db, [], NIGHT - timedelta(days=1))
    assert SC.record_night(db, items, NIGHT)["ready"] == []
    assert SC._rows(db)[0]["streak"] == 1


# --------------------------------------------------------------------------- the build's guards
def test_no_build_in_the_day_and_no_claude_code_call(db):
    always(db)
    two_nights(db, si.unanswered([finding("files.append_line")], []), NIGHT - timedelta(days=1), DAY - timedelta(hours=1))
    ports = Ports(db)
    out = run(SC.start(db, ports, DAY))
    assert out["state"] == "waiting" and "night" in out["summary"]
    assert not ports.owner_calls("claude_code_run") and not ports.owner_calls("claude_code_status")
    assert SC._rows(db)[0]["status"] == "open"


def test_without_always_the_tray_asks_and_nothing_is_built(db):
    permissions.set_decision(db, "cloud", "ask", "test")
    two_nights(db, si.unanswered([finding("files.append_line")], []))
    ports = Ports(db)
    out = run(SC.start(db, ports, NIGHT))
    assert out["state"] == "waiting" and "permission" in out["summary"]
    assert not ports.owner_calls("claude_code_run")
    items = ledger.tray_items(db)
    assert any("always allow using Claude" == i.get("say") for i in items)
    run(SC.start(db, ports, NIGHT + timedelta(minutes=5)))
    assert len([i for i in ledger.tray_items(db) if i.get("source") == "self"]) == 1, "asked once, not every tick"


def test_never_another_project_and_never_without_a_test_command(db, monkeypatch):
    always(db)
    two_nights(db, si.unanswered([finding("files.append_line")], []))
    monkeypatch.setenv("OPENFIST_SELF_CHANGE_PROJECT", "openfis")   # a prefix of a real project is not that project
    ports = Ports(db)
    out = run(SC.start(db, ports, NIGHT))
    assert out["state"] == "waiting" and "project" in out["summary"] and not ports.owner_calls("claude_code_run")


def test_no_build_while_another_host_job_runs(db):
    always(db)
    two_nights(db, si.unanswered([finding("files.append_line")], []))
    ports = Ports(db, jobs=[{"id": "j", "label": ".\\build\\cloud\\v1881\\phase1.ps1", "running": True}])
    out = run(SC.start(db, ports, NIGHT))
    assert out["state"] == "waiting" and "another job" in out["summary"] and not ports.owner_calls("claude_code_run")


def test_claude_code_not_installed_waits(db):
    always(db)
    two_nights(db, si.unanswered([finding("files.append_line")], []))
    ports = Ports(db, installed=False)
    assert run(SC.start(db, ports, NIGHT))["state"] == "waiting" and not ports.owner_calls("claude_code_run")


def test_off_means_off(db, monkeypatch):
    always(db)
    two_nights(db, si.unanswered([finding("files.append_line")], []))
    monkeypatch.setenv("OPENFIST_SELF_CHANGE", "false")
    ports = Ports(db)
    assert run(SC.start(db, ports, NIGHT))["state"] == "waiting" and not ports.calls


# --------------------------------------------------------------------------- the build
def test_the_build_passes_the_net_only_in_the_self_change_scope_with_quiet_only(db):
    always(db)
    two_nights(db, si.unanswered([finding("files.append_line")], []))
    ports = Ports(db)
    with run_marker.marked("schedule"):      # the ticker's scope: every other Claude Code call is refused here
        out = run(SC.start(db, ports, NIGHT))
    assert out["state"] == "building", out
    call = ports.owner_calls("claude_code_run")[0]
    assert call[3] == "", "the chokepoint let the one self change through"
    args = call[2]
    assert args["quiet_only"] is True and args["repo"] == "R:\\repo" and args["test_command"] == "python -m pytest tests/ -q"
    assert 0.05 <= args["budget_usd"] <= claude_code_lane.run_budget_usd()
    assert "files.append_line" in args["prompt"] and "NEW test files under tests/" in args["prompt"]
    row = SC._rows(db)[0]
    assert row["status"] == "building" and row["cc_id"] == "cc-test-0001" and row["branch"] == "openfist/claude-test-0001"
    assert claude_code_lane.runs(db)[0]["run_id"] == f"self-change-{row['id']}"
    assert ports.egress, "the build is an egress line like every Claude Code run"


def test_the_scope_is_claude_code_only_and_ends_with_the_call():
    with run_marker.marked("schedule"):
        assert run_marker.refusal({}, "claude_code_run")
        with run_marker.self_change_scope():
            assert run_marker.refusal({}, "claude_code_run") == ""
            assert run_marker.refusal({}, "cloud_complete"), "a self change never reaches the cloud lane"
        assert run_marker.refusal({}, "claude_code_run"), "the scope closes with the call"


def test_only_self_change_start_opens_the_scope():
    hits = []
    for path in list((REPO / "openfist-service").glob("*.py")) + list((REPO / "host-control-agent").glob("*.py")):
        if path.name in ("run_marker.py",):
            continue
        if "self_change_scope(" in path.read_text(encoding="utf-8", errors="replace"):
            hits.append(path.name)
    assert hits == ["self_change.py"], hits


def test_one_a_night(db):
    always(db)
    SC.record_night(db, si.unanswered([finding("files.a"), finding("info.b", category="planner_loop")], []), NIGHT - timedelta(days=1))
    SC.record_night(db, si.unanswered([finding("files.a"), finding("info.b", category="planner_loop")], []), NIGHT)
    ports = Ports(db)
    assert run(SC.start(db, ports, NIGHT))["state"] == "building"
    out = run(SC.start(db, ports, NIGHT + timedelta(minutes=30)))
    assert out["state"] == "waiting" and "one a night" in out["summary"]
    assert len(ports.owner_calls("claude_code_run")) == 1


def test_a_busy_repo_waits_for_the_next_night(db):
    always(db)
    two_nights(db, si.unanswered([finding("files.append_line")], []))

    class Busy(Ports):
        async def execute_owner_tool(self, tool, args, timeout_seconds=None):
            if tool == "claude_code_run":
                self.calls.append(("owner", tool, dict(args), ""))
                return {"ok": False, "detail": "the repo is busy: a Claude Code session is open; this waits for the next night"}
            return await super().execute_owner_tool(tool, args, timeout_seconds)

    out = run(SC.start(db, Busy(db), NIGHT))
    assert out["state"] == "waiting" and "busy" in out["summary"]
    row = SC._rows(db)[0]
    assert row["status"] == "open" and row["started_at"] == "", "not counted as tonight's build"


def test_the_request_follows_its_run_green_built_red_failed(db):
    always(db)
    two_nights(db, si.unanswered([finding("files.append_line")], []))
    run(SC.start(db, Ports(db), NIGHT))
    with sqlite_conn.connect(str(db)) as conn:
        conn.execute("UPDATE claude_code_runs SET status='green', green=1")
    SC.refresh(db)
    assert SC._rows(db)[0]["status"] == "built"
    with sqlite_conn.connect(str(db)) as conn:
        conn.execute("UPDATE self_change_requests SET status='building'")
        conn.execute("UPDATE claude_code_runs SET status='red', green=0, summary='tests exit 1'")
    SC.refresh(db)
    row = SC._rows(db)[0]
    assert row["status"] == "failed" and "red" in row["note"]
    assert SC.record_night(db, si.unanswered([finding("files.append_line")], []), NIGHT + timedelta(days=1))["ready"] == [], \
        "one build per request (11fy): a red one is not retried"


# --------------------------------------------------------------------------- where a self change may write
def test_where_a_self_change_may_write():
    assert SC.diff_refusal([("M", "openfist-service/file_requests.py"), ("A", "tests/test_file_requests_more.py")]) == ""
    assert "may not write" in SC.diff_refusal([("M", "openfist-service/x.py"), ("M", "tests/test_x.py"), ("A", "tests/test_y.py")])
    for bad in ("scripts/bench/triage.py", "openfist-service/self_improve.py", "openfist-service/run_marker.py",
                "openfist-service/claude_code_lane.py", "openfist-service/self_change.py", "openfist-service/permissions.py",
                "host-control-agent/claude_code.py", "docker-compose.yml", ".env.example", "scripts/selfimprove/loop.py",
                "openfist-service/../host-control-agent/x.py"):
        assert SC.diff_refusal([("M", bad), ("A", "tests/test_new.py")]), bad
    assert SC.diff_refusal([("M", "openfist-service/x.py")]) == "the change adds no test"
    assert SC.diff_refusal([]) == "the branch changes nothing"


def test_the_prompt_names_every_protected_path():
    prompt = SC.prompt_for({"category": "wrong_content", "tasks_json": '["files.a"]', "evidence_json": '["files.a: got y"]', "streak": 2},
                           {"name": "openfist"}, "pytest")
    for p in si.PROTECTED_PATHS:
        if p != "tests/":
            assert p in prompt, p


def test_the_guards_are_protected_paths():
    for p in ("openfist-service/run_marker.py", "openfist-service/busy_guard.py", "openfist-service/claude_code_lane.py",
              "openfist-service/claude_offer.py", "openfist-service/permissions.py", "openfist-service/self_change.py",
              "openfist-service/skill_gate.py", "openfist-service/credential_gate.py"):
        assert si.is_protected(p), p


# --------------------------------------------------------------------------- the dry run
def test_the_dry_run_changes_nothing(db):
    always(db)
    two_nights(db, si.unanswered([finding("files.append_line")], []))
    before = SC._rows(db)
    ports = Ports(db)
    out = run(SC.start(db, ports, DAY, dry_run=True))
    assert out["state"] == "dry_run" and out["request"]["signature"] == "wrong_content:files"
    names = [c["guard"] for c in out["guards"]]
    assert names == ["on", "night", "one a night", "his permission", "project", "Claude Code", "quiet host", "his games"], "every guard answers"
    assert not [c for c in out["guards"] if c["guard"] == "night"][0]["ok"]
    assert "would wait" in out["summary"] and "Ship gate" in out["ship_plan"] and "files.append_line" in out["prompt"]
    assert not ports.owner_calls("claude_code_run"), "no Claude Code"
    assert {c[1] for c in ports.calls} <= {"claude_code_status", "job_list", "gpu_users"}, "reads only"
    assert SC._rows(db) == before, "no request row touched"
    assert not claude_code_lane.runs(db)
    text = SC.render_dry_run(out)
    assert "Nothing was started" in text and "no  night" in text


def test_the_dry_run_with_no_requests_says_so_and_still_shows_the_guards(db):
    ports = Ports(db)
    out = run(SC.start(db, ports, DAY, dry_run=True))
    assert out["state"] == "none" and "no change requests" in out["summary"]
    assert [c["guard"] for c in out["guards"]][-1] == "his games", "every guard answers, so the dry run proves them live"
    assert {c[1] for c in ports.calls} <= {"claude_code_status", "job_list", "gpu_users"} and SC._rows(db) == []
    text = SC.render_dry_run(out)
    assert "What a build would face now:" in text and "Nothing was started." in text
    assert run(SC.start(db, Ports(db), NIGHT))["guards"] == [], "a real night with nothing ready asks the host nothing"


# --------------------------------------------------------------------------- the night and his words
def _night(db, ports, result, at):
    S.arm(db, now=at)
    rid = S.current(db)["id"]
    S._set(db, rid, status="running", started_at=S._iso(at), log="L")
    ports.log_text = S.RESULT_MARK + json.dumps(result) + "\n"
    return run(S.collect(db, ports, S.current(db), now=at + timedelta(minutes=50)))


def test_the_night_records_requests_and_starts_one_build_on_the_second_night(db, monkeypatch):
    always(db)
    monkeypatch.setattr(S.skill_gate, "gate", lambda *a, **k: asyncio.sleep(0, result={"on": [], "off": []}))
    unanswered = si.unanswered([finding("files.append_line")], [])
    result = {"state": "nothing_to_try", "summary": "bench 14/15", "unanswered": unanswered,
              "baseline": {"fixed": {"passed": 14, "total": 15}, "heldout": {"passed": 8, "total": 8}}}
    ports = Ports(db)
    assert _night(db, ports, result, NIGHT - timedelta(days=1))["state"] == "nothing_to_try"
    assert not ports.owner_calls("claude_code_run") and SC._rows(db)[0]["streak"] == 1
    assert _night(db, ports, result, NIGHT - timedelta(minutes=50))["state"] == "nothing_to_try"
    assert len(ports.owner_calls("claude_code_run")) == 1 and SC._rows(db)[0]["status"] == "building"


def test_a_dry_or_failed_night_records_nothing(db, monkeypatch):
    monkeypatch.setattr(S.skill_gate, "gate", lambda *a, **k: asyncio.sleep(0, result={"on": [], "off": []}))
    unanswered = si.unanswered([finding("files.append_line")], [])
    ports = Ports(db)
    S.arm(db, mode="dry", now=NIGHT)
    rid = S.current(db)["id"]
    S._set(db, rid, status="running", started_at=S._iso(NIGHT), log="L")
    ports.log_text = S.RESULT_MARK + json.dumps({"state": "measured", "summary": "x", "unanswered": unanswered}) + "\n"
    run(S.collect(db, ports, S.current(db), now=NIGHT + timedelta(minutes=10)))
    assert SC._rows(db) == []
    assert _night(db, ports, {"state": "failed", "summary": "x", "unanswered": unanswered}, NIGHT)["state"] == "failed"
    assert SC._rows(db) == []


def test_his_words(db):
    assert S.parse_request("run a self change as a dry run") == {"action": "change", "dry": True}
    assert S.parse_request("self change status") == {"action": "change", "dry": True}
    assert S.parse_request("undo the last self change") == {"action": "undo"}
    assert S.parse_request("what change requests are open in jira") is None
    out = run(S.run_step({"args": {"action": "change", "dry": True}}, {}, run_id="r", ports=Ports(db)))
    assert "Code changes (SI4)" in out["summary"]


def test_the_scoreboard_says_where_code_changes_stand(db):
    SC.record_night(db, si.unanswered([finding("files.append_line")], []), NIGHT)
    assert "1 change request(s) (1 open)" in SC.report_line(db)
