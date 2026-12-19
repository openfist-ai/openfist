"""10bf QR1 part 1 (REQUIREMENTS 11gd): the queue that builds OpenFist, run by OpenFist on the owner's Anthropic key.

Done means for this part: `queue_start` runs headless Claude Code in the repo as a job, with the key by name into that
process only, `--max-budget-usd`, permissions bypassed and stream-json out; nothing starts while the queue's lock is
fresh, in the quiet hours, while any host job runs, while a Claude Code session is open in the repo, while the card is
his, or past the monthly cap; a run's cost is recorded once, with which key paid and whether OpenFist's MCP server
connected; the tools are master key only; and no other code runs Claude Code with permissions bypassed. All on fakes.
"""
from __future__ import annotations

import io
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytest.importorskip("pydantic")

REPO = Path(__file__).resolve().parent.parent
AGENT_DIR = REPO / "host-control-agent"
sys.path.insert(0, str(AGENT_DIR))

import job_tools  # noqa: E402
import queue_runs as Q  # noqa: E402
import tool_specs  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("host-control-agent/*.py", "openfist-service/*.py", "openfist-runner/*.py", "scripts/*.py")

HOST_MAIN = io.open(AGENT_DIR / "host_control_main.py", encoding="utf-8").read()
NOON = datetime(2026, 12, 15, 12, 0).timestamp()
NIGHT = datetime(2026, 12, 16, 2, 0).timestamp()


class Fake:
    def __init__(self, tmp: Path, now: float = NOON) -> None:
        self.root = tmp / "repo"
        (self.root / "scripts" / "queue").mkdir(parents=True)
        (self.root / Q.PROMPT).write_text("Do one batch of the queue.\n", encoding="utf-8")
        self.jobs_dir = tmp / "jobs"
        self.started, self.running, self.sessions, self.game, self.key = [], [], [], "", "fake-key-value-for-tests"
        self.settings, self.states, self.now = {}, {}, now
        self.claude = r"C:\Claude\claude.exe"
        Q.bind(root=self.root, jobs_dir=self.jobs_dir, start_job=self.start_job, job_state=lambda j: self.states.get(j, {}),
               running_jobs=lambda: self.running, open_sessions=lambda root: self.sessions,
               read_key=lambda name: self.key if name == "anthropic" else None, find_claude=lambda: self.claude,
               game_check=lambda: self.game, setting=lambda n, d="": self.settings.get(n, d), now=lambda: self.now)

    def start_job(self, spec):
        self.started.append(spec)
        return {"job": f"job-{len(self.started)}"}

    def lock(self, state: str, minutes_ago: float) -> None:
        started = datetime.fromtimestamp(self.now - minutes_ago * 60, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        (self.root / Q.LOCK_FILE).write_text(json.dumps({"state": state, "started": started, "by": "scheduled run"}), encoding="utf-8")


@pytest.fixture
def fake(tmp_path):
    return Fake(tmp_path)


def test_a_start_runs_claude_code_in_the_repo_with_the_key_by_name_only(fake):
    out = Q.start()
    assert out["started"] and Q._ID_RE.match(out["id"]) and out["budget_usd"] == 15.0
    spec = fake.started[0]
    assert spec["cloud_env"] == "anthropic" and spec["cwd"] == str(fake.root) and spec["holds"] == [f"repo:{fake.root}"]
    script = spec["script"]
    assert fake.key not in script and "ANTHROPIC_API_KEY" not in script 
    for flag in ("-p", "stream-json", "--verbose", "bypassPermissions", "--max-budget-usd", "'15.00'"):
        assert flag in script
    assert "--bare" not in script          # the repo's own hooks and MCP server (the context manager) load
    assert str(fake.root / Q.PROMPT) in script and Q.DONE in script and "QUEUE_EXIT" in script
    rec = Q.read_runs()
    assert len(rec) == 1 and rec[0]["id"] == out["id"] and rec[0]["job"] == "job-1" and fake.key not in json.dumps(rec)


def test_a_dry_run_starts_nothing_and_says_what_it_would_run(fake):
    fake.settings["OPENFIST_QUEUE_MODEL"] = "claude-opus-5-5"
    out = Q.start(dry_run=True)
    assert not out["started"] and out["waits"] == "" and not fake.started and Q.read_runs() == []
    assert out["argv"][-2:] == ["--model", "claude-opus-5-5"]


@pytest.mark.parametrize("setup,needle", [
    (lambda f: f.lock("running", 30), "another queue run holds the lock"),
    (lambda f: setattr(f, "now", NIGHT), "quiet hours"),
    (lambda f: f.running.append({"id": "j1", "label": "a ship job of another session"}), "a host job is running"),
    (lambda f: f.sessions.append("s1"), "Claude Code session is open"),
    (lambda f: setattr(f, "game", "in use: Godot (48% of the 3D engine)"), "the graphics card"),
])
def test_each_guard_makes_a_start_wait_and_start_nothing(fake, setup, needle):
    setup(fake)
    out = Q.start()
    assert not out["started"] and needle in out["waits"]
    assert not fake.started and Q.read_runs() == []


def test_a_stale_or_finished_lock_does_not_hold_the_queue(fake):
    fake.lock("running", 4 * 60)
    assert Q.start(dry_run=True)["waits"] == ""
    fake.lock("done", 5)
    assert Q.start(dry_run=True)["waits"] == ""


def test_the_quiet_hours_cross_midnight_and_can_be_turned_off(fake):
    assert Q.in_quiet_hours("23:00-02:00", datetime(2026, 1, 1, 1, 0)) and Q.in_quiet_hours("23:00-02:00", datetime(2026, 1, 1, 23, 30))
    assert not Q.in_quiet_hours("23:00-02:00", datetime(2026, 1, 1, 12, 0))
    assert not Q.in_quiet_hours("off", datetime(2026, 1, 1, 2, 0))
    fake.now, fake.settings["OPENFIST_QUEUE_QUIET_HOURS"] = NIGHT, "off"
    assert Q.start(dry_run=True)["waits"] == ""
    fake.settings["OPENFIST_QUEUE_QUIET_HOURS"] = "nonsense"
    assert "01:30-06:30" in Q.start(dry_run=True)["waits"]


def test_the_monthly_cap_counts_ended_costs_and_whole_budgets_of_runs_not_ended(fake):
    fake.settings["OPENFIST_QUEUE_MONTHLY_BUDGET_USD"] = "40"
    Q._append({"id": "qr-20261201-100000-aaaa", "started": datetime(2026, 12, 1, 10).timestamp(), "budget_usd": 15.0})
    Q._append({"id": "qr-20261201-100000-aaaa", "ended": datetime(2026, 12, 1, 11).timestamp(), "cost_usd": 6.5})
    Q._append({"id": "qr-20261115-100000-bbbb", "started": datetime(2026, 11, 15, 10).timestamp(), "budget_usd": 15.0})
    Q._append({"id": "qr-20261214-100000-cccc", "started": datetime(2026, 12, 14, 10).timestamp(), "budget_usd": 15.0})
    assert Q.month_spend(Q.read_runs(), fake.now) == 21.5            # 6.50 spent + 15 reserved; November's is not this month
    assert Q.start(budget_usd=15.0, dry_run=True)["waits"] == ""       # 21.5 + 15 <= 40 (an explicit budget: the cap only, QR3)
    fake.settings["OPENFIST_QUEUE_MONTHLY_BUDGET_USD"] = "30"
    out = Q.start(budget_usd=15.0)
    assert not out["started"] and "this cycle's queue spend is $21.50 of $30.00" in out["waits"] and not fake.started


def test_refusals_that_are_not_waits(fake):
    fake.claude = ""
    with pytest.raises(job_tools.ToolError) as info:
        Q.start()
    assert info.value.status == 404
    fake.claude, fake.key = r"C:\Claude\claude.exe", None
    with pytest.raises(job_tools.ToolError) as info:
        Q.start()
    assert info.value.status == 409 and "Anthropic key" in info.value.detail
    fake.key = "k"
    for bad in ({"budget_usd": 500.0}, {"model": "x; rm -rf"}):
        with pytest.raises(job_tools.ToolError) as info:
            Q.start(**bad)
        assert info.value.status == 400
    (fake.root / Q.PROMPT).unlink()
    with pytest.raises(job_tools.ToolError) as info:
        Q.start()
    assert info.value.status == 409 and Q.PROMPT in info.value.detail
    assert not fake.started


STREAM = "\n".join([
    json.dumps({"type": "system", "subtype": "init", "apiKeySource": "ANTHROPIC_API_KEY", "model": "claude-opus-5-5",
                "mcp_servers": [{"name": "openfist", "status": "connected"}]}),
    json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "working"}]}}),
    "not json",
    json.dumps({"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 7.25, "num_turns": 88,
                "result": "Shipped 10bf QR1 part 2."}),
])


def test_the_stream_says_which_key_paid_whether_the_context_manager_connected_and_the_cost():
    p = Q.parse_stream("\ufeff" + STREAM)
    assert p["api_key_source"] == "ANTHROPIC_API_KEY" and p["mcp"] == {"openfist": "connected"}
    assert p["cost_usd"] == 7.25 and p["num_turns"] == 88 and not p["is_error"] and p["model"] == "claude-opus-5-5"
    assert Q.parse_stream("")["is_error"]


def test_a_result_is_recorded_once_and_counts_against_the_month(fake):
    out = Q.start()
    run_id, job = out["id"], out["job"]
    fake.states[job] = {"running": True}
    assert Q.result(run_id)["running"] and len(Q.read_runs()) == 1
    fake.states[job] = {"running": False, "exit_code": 0, "log_text": "QUEUE_STAGE claude\nQUEUE_EXIT 0\n" + Q.DONE + "\n"}
    Q._out_path(run_id).write_text(STREAM, encoding="utf-8")
    r = Q.result(run_id)
    assert r["green"] and r["cost_usd"] == 7.25 and r["api_key_source"] == "ANTHROPIC_API_KEY" and r["result"].startswith("Shipped")
    again = Q.result(run_id)
    assert again["cost_usd"] == 7.25 and len(Q.read_runs()) == 2       # the outcome is written once
    assert Q.month_spend(Q.read_runs(), fake.now) == 7.25
    st = Q.status()
    assert st["runs"][0]["id"] == run_id and st["month_spend_usd"] == 7.25 and st["prompt_present"]


def test_a_red_run_is_not_green(fake):
    out = Q.start()
    fake.states[out["job"]] = {"running": False, "log_text": "QUEUE_EXIT 1\n" + Q.DONE}
    Q._out_path(out["id"]).write_text(STREAM.replace('"is_error": false', '"is_error": true'), encoding="utf-8")
    assert not Q.result(out["id"])["green"]
    with pytest.raises(job_tools.ToolError):
        Q.result("qr-bad")


def test_the_tools_are_typed_master_key_only_and_in_a_trust_profile():
    for name in Q.TOOLS:
        spec = tool_specs.REGISTRY[name]
        assert spec.owner_only and spec.group == "queue"
        assert f'"{name}"' in HOST_MAIN
    assert "import queue_runs" in HOST_MAIN and "queue_runs.bind(" in HOST_MAIN and "game_check=_queue_game_check" in HOST_MAIN


def test_no_other_code_runs_claude_code_with_permissions_bypassed():
    """The one door (10au D3R's exception his words named): only queue_runs.py may bypass Claude Code's permissions."""
    pattern = re.compile(r"bypassPermissions|dangerously-skip-permissions")
    offenders = []
    for folder in ("host-control-agent", "openfist-service", "openfist-runner", "scripts"):
        for path in (REPO / folder).rglob("*.py"):
            if path.name == "queue_runs.py" or "__pycache__" in path.parts:
                continue
            if pattern.search(path.read_text(encoding="utf-8", errors="replace")):
                offenders.append(str(path.relative_to(REPO)))
    assert offenders == []
