"""11fs D3 and the two D2 leftovers (PLAN 10at row D): Claude Code in a worktree; tasks and Claude.

Done means (REQUIREMENTS 11fs): a code change request runs Claude Code headless in a worktree and comes back through
the suite -- red is reported, never merged; a missing Claude Code is an offer to install it; the stored key reaches
only that process's environment (never the script, the spec or a file); every run is an egress line and a ledger line
and counts against the budget. And: a task's own step calls may use Claude under "always" when an offer fires; a task
made from his own Claude words carries that yes.
"""
from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import claude_code_lane as CC  # noqa: E402
import claude_offer as CO  # noqa: E402
import cloud_lane  # noqa: E402
import ledger  # noqa: E402
import permissions as P  # noqa: E402
import projects  # noqa: E402
import task_engine  # noqa: E402

_spec = importlib.util.spec_from_file_location("claude_code_host_d3", REPO / "host-control-agent" / "claude_code.py")
H = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(H)

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
HOST_MAIN = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
FAKE_KEY = "sk-ant-" + "x" * 40


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def db(tmp_path):
    d = str(tmp_path / "m.db")
    cloud_lane.set_connected(d, "anthropic")
    CO._OFFERED.clear()
    CO._GRANTS.clear()
    CO._WORDS.clear()
    P._ONCE.clear()
    return d


# --------------------------------------------------------------------------- the host's half
@pytest.fixture()
def host(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "find_claude", lambda which=None: "claude")     # whether this machine has it installed or not
    started = []
    repo = tmp_path / "proj"
    (repo / ".git").mkdir(parents=True)
    H.bind(lambda spec: started.append(spec) or {"job": "20261208-120000-001"}, tmp_path / "jobs", tmp_path / "wt",
           lambda provider: FAKE_KEY if provider == "anthropic" else None)
    return {"started": started, "repo": repo, "jobs": tmp_path / "jobs"}


def test_the_shell_is_only_his_test_command_and_read_only_git():
    tools = H.allowed_tools("python -m pytest -q").split(",")
    assert "Bash" not in tools and "Bash(python -m pytest -q *)" in tools and "Bash(git diff *)" in tools
    assert not any(t.startswith("Bash(git push") or t.startswith("Bash(git commit") for t in tools)
    assert all(not t.startswith("Bash(") or "git " in t for t in H.allowed_tools("").split(","))


@pytest.mark.parametrize("powershell", [True, False])
def test_the_script_works_in_a_new_worktree_and_never_merges_or_pushes(powershell):
    s = H.script_for(repo="D:/src/proj", worktree="D:/wt/proj-cc", branch="openfist/claude-x", prompt_file="p.txt", out_file="o.json",
                     claude="claude", budget_usd=2.5, model="claude-sonnet-4-5", test_command="python -m pytest -q", label="fix it",
                     powershell=powershell)
    assert "worktree add -b" in s and "openfist/claude-x" in s and "--bare" in s and "--max-budget-usd" in s and "2.50" in s
    assert "--permission-prompts" in s and "p.txt" in s and "CLAUDE_CODE_TESTS" in s and H.DONE in s
    for banned in ("git push", "git merge", "git rebase", "ANTHROPIC_API_KEY", "--dangerously"):
        assert banned not in s
    assert "commit -q -m" in s


def test_a_run_carries_the_key_by_name_only(host):
    out = H.run({"repo": str(host["repo"]), "prompt": "fix the parser", "test_command": "pytest -q", "budget_usd": 2, "label": "fix"})
    spec = host["started"][0]
    assert out["ok"] and out["branch"].startswith("openfist/claude-") and spec["cloud_env"] == "anthropic"
    on_disk = "".join(p.read_text(encoding="utf-8") for p in host["jobs"].glob("*"))
    assert FAKE_KEY not in json.dumps(spec) and FAKE_KEY not in on_disk and "fix the parser" in on_disk
    assert H.key_env("anthropic") == {"ANTHROPIC_API_KEY": FAKE_KEY}


def test_a_run_refuses_what_it_cannot_do(host, tmp_path, monkeypatch):
    with pytest.raises(H.ClaudeCodeError) as e:
        H.run({"repo": str(tmp_path), "prompt": "x"})
    assert e.value.status == 400
    monkeypatch.setattr(H, "find_claude", lambda which=None: "")
    with pytest.raises(H.ClaudeCodeError) as e:
        H.run({"repo": str(host["repo"]), "prompt": "x"})
    assert e.value.status == 404 and "claude_code_install" in e.value.detail
    monkeypatch.setattr(H, "find_claude", lambda which=None: "claude")
    H._CTX["read_key"] = lambda provider: None
    with pytest.raises(H.ClaudeCodeError) as e:
        H.run({"repo": str(host["repo"]), "prompt": "x"})
    assert e.value.status == 409
    with pytest.raises(H.ClaudeCodeError):
        H.key_env("anthropic")


def test_a_missing_claude_code_is_an_install_offer(monkeypatch):
    # 11fw: status asks the one lookup (locate); faked here so the test never depends on this PC's install
    monkeypatch.setattr(H, "locate", lambda which=None, **k: {"path": "", "kind": "", "how": "", "version": "", "skipped": []})
    st = H.status(lambda tool: "/usr/bin/npm" if tool == "npm" else None)
    assert st["installed"] is False and st["install"]["how"] == "npm" and "@anthropic-ai/claude-code" in st["install"]["command"]
    assert H.status(lambda tool: None)["install"] is None


def _finished(host, log, claude_json, test_command="pytest -q"):
    out = H.run({"repo": str(host["repo"]), "prompt": "fix", "test_command": test_command, "budget_usd": 1})
    (host["jobs"] / f"{out['id']}.claude.json").write_text(json.dumps(claude_json), encoding="utf-8")
    return H.result({"id": out["id"]}, lambda job: {"running": False, "exit_code": 0, "log_text": log})


def test_green_is_the_suites_word(host, monkeypatch):
    monkeypatch.setattr(H, "find_claude", lambda which=None: "claude")
    ok = {"result": "Changed parser.py", "total_cost_usd": 0.42, "is_error": False, "num_turns": 7}
    green = _finished(host, "CLAUDE_CODE_EXIT 0\nCLAUDE_CODE_TESTS 0\n parser.py | 4 ++--\n 1 file changed\n" + H.DONE, ok)
    assert green["green"] and green["cost_usd"] == 0.42 and "parser.py" in green["diff_stat"]
    red = _finished(host, "CLAUDE_CODE_EXIT 0\nCLAUDE_CODE_TESTS 1\n" + H.DONE, ok)
    assert red["green"] is False and red["tests_exit"] == 1
    broken = _finished(host, "CLAUDE_CODE_STAGE worktree failed\n", ok)
    assert broken["green"] is False
    running = H.result({"id": red["id"]}, lambda job: {"running": True})
    assert running["running"] and "green" not in running


def test_the_host_wires_the_key_at_process_start_and_masks_the_prompt():
    assert '"cloud_env": spec.get("cloud_env")' in HOST_MAIN and "claude_code.key_env(" in HOST_MAIN
    assert 'secret_vault.mask(str(args.get("prompt")' in HOST_MAIN
    for tool in H.TOOLS:
        assert HOST_MAIN.count(f'"{tool}"') >= 2, tool      # the allow-list and the desktop_assist profile


# --------------------------------------------------------------------------- the service's half
class Ports:
    def __init__(self, db, installed=True, run_ok=True):
        self.db_path = db
        self.calls = []
        self.egress = []
        self.installed = installed
        self.run_ok = run_ok

    def record_egress(self, **fields):
        self.egress.append(fields)

    async def execute_owner_tool(self, tool, args, timeout_seconds=60):
        self.calls.append((tool, args))
        if tool == "claude_code_status":
            return {"ok": True, "result": {"ok": True, "installed": self.installed, "path": "claude" if self.installed else "",
                                           "install": None if self.installed else {"how": "winget", "command": "winget install --id Anthropic.ClaudeCode"}}}
        if tool == "claude_code_run":
            if not self.run_ok:
                return {"ok": False, "detail": "not a git repository"}
            return {"ok": True, "result": {"ok": True, "id": "cc-20261208-120000-abcd", "job": "j1", "branch": "openfist/claude-20261208-120000-abcd",
                                           "worktree": "W"}}
        if tool == "claude_code_install":
            return {"ok": True, "result": {"ok": True, "job": "j2"}}
        raise AssertionError(tool)


@pytest.fixture()
def proj(db):
    projects.register(db, "lamp", "D:\\src\\lamp")
    p = projects.find(db, "lamp")
    projects.set_command(db, int(p["id"]), "test", "python -m pytest -q")
    return db


def test_claude_code_is_wanted_only_for_a_code_change_on_claude():
    assert CC.wanted({"cloud": "anthropic"}, "fix the bug in my lamp repo")
    assert not CC.wanted({"cloud": "anthropic"}, "what does the lamp project do?")
    assert not CC.wanted({}, "fix the bug in my lamp repo")


def test_the_project_is_named_as_a_whole_word(proj):
    assert CC.project_for(proj, "fix the bug in lamp's parser")["name"] == "lamp"
    assert CC.project_for(proj, "fix the bug in my lamplighter code") is None


def test_no_project_means_the_api_lane_answers(db):
    assert _run(CC.answer(Ports(db), db, run_id="1", goal="fix the bug in my script", ctx={"cloud": "anthropic"})) == ""


def test_not_installed_is_an_offer_and_unattended_files_it(proj, monkeypatch):
    monkeypatch.setattr(CC, "watch_later", lambda *a, **k: None)
    ports = Ports(proj, installed=False)
    said = _run(CC.answer(ports, proj, run_id="2", goal="fix the bug in lamp", ctx={"cloud": "anthropic"}))
    assert "install claude code" in said and "winget" in said and not any(c[0] == "claude_code_run" for c in ports.calls)
    assert not ledger.tray_items(proj)
    _run(CC.answer(ports, proj, run_id="3", goal="fix the bug in lamp", ctx={"cloud": "anthropic", "task_owner_request": "x"}))
    tray = ledger.tray_items(proj)
    assert tray and tray[0]["say"] == "install claude code"


def test_a_run_starts_in_a_worktree_with_egress_and_ledger_lines(proj, monkeypatch):
    monkeypatch.setattr(CC, "watch_later", lambda *a, **k: None)
    ports = Ports(proj)
    said = _run(CC.answer(ports, proj, run_id="4", goal="fix the bug in lamp", ctx={"cloud": "anthropic", "cloud_why": "offer: code"}))
    run = [a for t, a in ports.calls if t == "claude_code_run"][0]
    assert run["repo"] == "D:\\src\\lamp" and run["test_command"] == "python -m pytest -q" and "fix the bug in lamp" in run["prompt"]
    assert 0 < run["budget_usd"] <= CC.run_budget_usd()
    assert ports.egress and ports.egress[0]["tool"] == "claude_code_run" and ports.egress[0]["opt_in"] == "cloud:anthropic"
    assert "never merges" in said and "openfist/claude-" in said
    assert [r for r in ledger.recent(proj, hours=1) if r.get("action") == "cloud.claude_code" and r.get("ok")]
    assert CC.runs(proj)[0]["status"] == "running"


def test_always_is_capped_by_what_the_day_has_left(proj, monkeypatch):
    monkeypatch.setattr(CC, "watch_later", lambda *a, **k: None)
    monkeypatch.setenv("OPENFIST_CLOUD_DAILY_BUDGET_USD", "1")
    CO._GRANTS["5"] = "always"
    ports = Ports(proj)
    _run(CC.answer(ports, proj, run_id="5", goal="fix the bug in lamp", ctx={"cloud": "anthropic", "cloud_why": "offer: code"}))
    assert [a for t, a in ports.calls if t == "claude_code_run"][0]["budget_usd"] <= 1.0


def test_green_and_red_come_back_counted_and_reported_never_merged(proj, monkeypatch):
    monkeypatch.setattr(CC, "watch_later", lambda *a, **k: None)
    _run(CC.answer(Ports(proj), proj, run_id="6", goal="fix the bug in lamp", ctx={"cloud": "anthropic"}))
    before = cloud_lane.spent_today_usd(proj)
    out = CC.finish(None, proj, "cc-20261208-120000-abcd", {"ok": True, "running": False, "green": False, "tested": True, "tests_exit": 1,
                                                            "cost_usd": 0.8, "claude": {"result": "tried"}, "diff_stat": " a.py | 2 +-"})
    assert out["green"] is False and abs(cloud_lane.spent_today_usd(proj) - before - 0.8) < 1e-6
    assert CC.runs(proj)[0]["status"] == "red"
    tray = [t for t in ledger.tray_items(proj) if "Claude Code finished" in t["title"]][0]
    assert "red" in tray["title"] and "did not merge" in tray["detail"]
    assert CC.finish(None, proj, "cc-20261208-120000-abcd", {"green": True}) .get("status") == "red"   # recorded once


def test_his_phrases_reach_claude_code():
    assert cloud_lane.parse_request("install claude code") == {"action": "claude_code_install"}
    assert cloud_lane.parse_request("claude code status") == {"action": "claude_code_status"}
    assert cloud_lane.parse_request("is claude code installed?") == {"action": "claude_code_status"}


def test_the_phrases_are_registered_by_the_module_that_owns_them():
    assert cloud_lane.ACTIONS["claude_code_install"] is CC.manage and cloud_lane.ACTIONS["claude_code_status"] is CC.manage


def test_install_on_his_words(proj):
    ports = Ports(proj, installed=False)
    ok, public, said = _run(CC.manage("claude_code_install", ports, proj, run_id="7"))
    assert ok and public["job"] == "j2" and "Installing Claude Code with winget" in said
    assert ports.egress and ports.egress[0]["tool"] == "claude_code_install"


def test_the_agent_hands_a_code_change_to_claude_code_before_planning():
    hook = MAIN.index("claude_code_lane.wanted(get_observability_context(), goal)")
    assert MAIN.index("pasted_material(goal)") > hook > MAIN.index("claude_offer.at_start(")
    assert "current=_cloud)" in MAIN and 'schema=(options_override or {}).get("_format")' in MAIN


# --------------------------------------------------------------------------- the leftovers: tasks and Claude
def test_a_step_call_asks_claude_for_json_in_words():
    msgs = cloud_lane.with_schema([{"role": "user", "content": "x"}], {"type": "object"})
    assert msgs[-1]["role"] == "system" and '"type": "object"' in msgs[-1]["content"]
    assert cloud_lane.with_schema([{"role": "user", "content": "x"}], None) == [{"role": "user", "content": "x"}]


def test_his_claude_words_are_remembered_for_a_task_made_in_that_run(db):
    assert _run(CO.at_start(db, run_id="20", goal="work on the GPU list", ctx={}, set_lane=lambda **k: None, current="anthropic")) == "anthropic"
    assert CO.words_for("20") == "anthropic" and CO.words_for("21") == ""
    task_engine.ensure_tables(db)
    t = task_engine.create(db, "work on the GPU list", cloud=CO.words_for("20"))
    assert t["state"]["cloud"]["provider"] == "anthropic"
    assert "cloud" not in task_engine.create(db, "another")["state"]


def test_a_tasks_sub_run_carries_his_yes_unless_never(db):
    box = {}
    assert _run(CO.at_start(db, run_id="22", goal="read the page", ctx={"task_cloud": "anthropic", "task_owner_request": "x"},
                            set_lane=lambda **k: box.update(k))) == "anthropic"
    assert box["cloud_why"] == CO.TASK_WORDS
    P.set_decision(db, "cloud", "never", "never let OpenFist use Claude")
    assert _run(CO.at_start(db, run_id="23", goal="read the page", ctx={"task_cloud": "anthropic"}, set_lane=lambda **k: None)) == ""


def test_a_tasks_step_calls_stay_local_even_under_always_when_it_failed_twice(db, monkeypatch):
    """10au D3R (amends 11fs item 4): background work never reaches Claude on OpenFist's own say; the offer waits in the
    tray, and only his own words for a task take that task to Claude (the next test)."""
    t = {"id": 5, "goal": "research GPUs", "state": {"fails": 2}}
    assert _run(CO.task_lane(db, {"id": 4, "goal": "g", "state": {"fails": 1}})) == {}
    monkeypatch.setattr(P, "ask", None)
    assert _run(CO.task_lane(db, t)) == {}                                # no "always": the tray, and the step stays local
    assert any("Claude could help" in i["title"] for i in ledger.tray_items(db))
    CO._OFFERED.clear()
    P.set_decision(db, "cloud", "always", "always allow using Claude")
    assert _run(CO.task_lane(db, {"id": 6, "goal": "research GPUs", "state": {"bad_steps": 2}})) == {}
    assert sum("Claude could help: research GPUs" in i["title"] for i in ledger.tray_items(db)) >= 1


def test_a_task_made_with_his_words_runs_its_steps_on_claude(db):
    got = _run(CO.task_lane(db, {"id": 7, "goal": "g", "state": {"cloud": {"provider": "anthropic"}}}))
    assert got == {"cloud": "anthropic", "cloud_why": CO.TASK_WORDS}


def test_a_lane_that_cannot_be_worked_out_is_local(db, monkeypatch):
    def boom(*a, **k):
        raise sqlite3.OperationalError("locked")
    monkeypatch.setattr(CO, "carried_ok", boom)
    assert _run(CO.task_lane(db, {"id": 8, "goal": "g", "state": {"cloud": {"provider": "anthropic"}}})) == {}


def test_the_engine_reads_the_task_lane_in_its_step_scope():
    eng = io.open(REPO / "openfist-service" / "task_engine.py", encoding="utf-8").read()
    assert "await claude_offer.task_lane(ports.db_path, t)" in eng
    tt = io.open(REPO / "openfist-service" / "task_tools.py", encoding="utf-8").read()
    assert "task_cloud=" in tt
    tk = io.open(REPO / "openfist-service" / "tasks.py", encoding="utf-8").read()
    assert tk.count("cloud=claude_offer.words_for(run_id)") == 3
