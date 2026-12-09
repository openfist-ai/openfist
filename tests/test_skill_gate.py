"""11fr SI2 (PLAN 10au): any verified multi-step run proposes a skill draft; the night checks it and switches it on.

Done means (11fr): a verified multi-step run produces a draft; a read-only one is switched on after one run of it
succeeds; one that acts is switched on unrun and keeps asking first (11fr.1); a trigger that would take a bench goal
stays off; a failed run stays off with the reason. And: his word outranks the night; the night never edits a draft
file (so it never dirties his tree); a bench run never proposes one; a dry run changes nothing.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))

import learned_skills as LS  # noqa: E402
import ledger  # noqa: E402
import self_loop as S  # noqa: E402
import skill_gate as G  # noqa: E402
import skill_packs as SP  # noqa: E402

NOW = datetime(2026, 12, 9, 11, 0, tzinfo=timezone.utc)


def _ok(tool, args, result=None):
    return {"action": "run_tool", "tool": tool, "args": args, "tool_result": {"ok": True, "result": result or {"ok": True}}}


READ_GOAL = "Open https://example.org in a browser session and tell me what the page heading says"
READ_TRACE = [
    _ok("browser_session_open", {"browser": "http-fetch"}, {"ok": True, "session_id": "sess-9"}),
    _ok("browser_navigate", {"session_id": "sess-9", "url": "https://example.org"}),
    _ok("browser_extract", {"session_id": "sess-9"}),
]
ACT_GOAL = "open wordpad and type exactly: hello world"
ACT_TRACE = [
    {"action": "semantic_plan"},
    _ok("app_launch", {"app_id": "wordpad"}),
    _ok("ui_tree", {}),
    _ok("ui_set_value", {"id": 2, "text": "hello world"}, {"ok": True, "element": {"id": 2, "type": "Document", "name": "Text Editor"}}),
]
TOOLS = {"browser_session_open", "browser_navigate", "browser_extract", "app_launch", "ui_find", "ui_set_value", "run_script"}


@pytest.fixture(autouse=True)
def temp_db(monkeypatch):
    d = tempfile.mkdtemp()
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(Path(d) / "skills.db"))
    LS.ensure_tables()
    monkeypatch.setitem(G._PORTS, "fn", None)


def learned(goal, trace):
    sk = LS.compile_skill(goal, trace, "general", "r1")
    assert sk, "the learner keeps this verified run"
    sk["id"] = 1
    return sk


def run(coro):
    return asyncio.run(coro)


class Runner:
    """The service's fast-path executor, faked: records each workflow and answers with `reply`."""
    def __init__(self, reply=None):
        self.calls = []
        self.reply = reply if reply is not None else {"ok": True, "context": {}}

    async def __call__(self, workflow):
        self.calls.append(workflow)
        if callable(self.reply):
            return self.reply(workflow)
        return self.reply


def configure(monkeypatch, drafts, runner, shipped=None, tools=TOOLS, reloads=None):
    reloads = reloads if reloads is not None else []
    monkeypatch.setitem(G._PORTS, "fn", lambda: {"draft_dir": str(drafts), "shipped": shipped or {}, "tools": sorted(tools),
                                                 "platform": "windows", "run": runner, "reload": lambda: reloads.append(1)})
    return reloads


def write(drafts, data):
    return SP.write_draft(drafts, data)


def page_reply(workflow):
    key = [s["capture"]["read_back_key"] for s in workflow["steps"] if (s.get("capture") or {}).get("read_back_key")][0]
    return {"ok": True, "context": {key: {"title": "Example Domain", "text": "Example Domain"}}}


# --------------------------------------------------------------------------- proposing
def test_a_verified_multi_step_run_proposes_a_draft_that_routes_what_the_learner_routes():
    sk = learned(READ_GOAL, READ_TRACE)
    d = G.draft_from_learned(sk, "windows")
    assert d and d["enabled"] is False and d["read_only"] is True and not d.get("confirm")
    assert d["triggers"] == [sk["goal_regex"]] and d["draft"]["source"] == "learned"
    skill = SP.validate_skill({**d, "enabled": True})
    hit = SP.match_skill("Open https://openfist.example in a browser session and tell me what the page heading says", {skill.name: skill})
    assert hit and hit["slots"] == {"url_1": "https://openfist.example"}
    wf = SP.compile_skill_workflow(skill, "windows", hit["slots"], goal="x")
    assert [s["tool"] for s in wf["steps"]] == ["browser_session_open", "browser_navigate", "browser_extract"]
    assert wf["steps"][1]["args"]["url"] == "https://openfist.example" and wf["steps"][1]["args"]["session_id"] == "{{browser_session_id}}"


def test_a_procedure_that_acts_asks_first_and_one_step_is_not_a_procedure():
    d = G.draft_from_learned(learned(ACT_GOAL, ACT_TRACE), "windows")
    assert d and d["read_only"] is False and d["confirm"] is True and "changes this machine" in d["confirm_prompt"]
    one = learned("open notepad", [_ok("app_launch", {"app_id": "notepad"}), _ok("ui_tree", {})])
    assert G.draft_from_learned(one, "windows") is None


def test_a_bench_run_never_proposes_and_one_procedure_is_drafted_once(tmp_path):
    sk = learned(READ_GOAL, READ_TRACE)
    assert G.propose(READ_GOAL, READ_TRACE, sk, "windows", directory=tmp_path, shipped={}, marker="bench") is None
    first = G.propose(READ_GOAL, READ_TRACE, sk, "windows", directory=tmp_path, shipped={}, marker="")
    assert first is not None
    write(tmp_path, first)
    assert G.propose(READ_GOAL, READ_TRACE, sk, "windows", directory=tmp_path, shipped={}, marker="") is None, "no _2, _3 pile-up"


def test_the_service_proposes_through_the_one_place_and_loads_drafts_with_the_state():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    hook = src.index("skill_gate.propose(")
    assert "marker=run_marker.kind(get_observability_context())" in src[hook: hook + 400]
    assert "skill_gate.load_drafts(Path(SKILL_DRAFT_DIR))" in src
    assert "skill_gate.set_enabled, Path(SKILL_DRAFT_DIR)" in src and "skill_gate.list_drafts, Path(SKILL_DRAFT_DIR)" in src
    assert "skill_gate.configure(" in src
    assert "COPY skill_gate.py /app/skill_gate.py" in (REPO / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")
    assert "skill-packs/drafts/.gate" in (REPO / ".gitignore").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- the night's check
def test_a_read_only_draft_is_switched_on_after_one_run_that_printed_something(tmp_path, monkeypatch):
    d = G.draft_from_learned(learned(READ_GOAL, READ_TRACE), "windows")
    path = write(tmp_path, d)
    before = path.read_bytes()
    runner = Runner(page_reply)
    reloads = configure(monkeypatch, tmp_path, runner)
    db = tmp_path / "of.db"
    out = run(G.gate(db, now=NOW))
    assert out["on"] == [d["name"]] and len(runner.calls) == 1 and reloads == [1]
    assert path.read_bytes() == before, "the night never edits a draft file (a tracked one would leave his tree dirty)"
    skills, _ = G.load_drafts(tmp_path)
    assert skills[d["name"]].enabled is True
    assert any(r["action"] == "skill.gate" and r["ok"] for r in ledger.recent(str(db), limit=10))
    assert any("switched on 1 skill" in t["title"] for t in ledger.tray_items(str(db)))
    assert run(G.gate(db, now=NOW))["on"] == [], "a draft that is on is not checked again"


def test_a_draft_that_acts_is_switched_on_unrun_and_keeps_asking_first(tmp_path, monkeypatch):
    d = G.draft_from_learned(learned(ACT_GOAL, ACT_TRACE), "windows")
    write(tmp_path, dict(d, confirm=False, confirm_prompt=""))   # even a hand-edited file that dropped confirm
    runner = Runner()
    configure(monkeypatch, tmp_path, runner)
    out = run(G.gate(tmp_path / "of.db", now=NOW))
    assert out["on"] == [d["name"]] and runner.calls == [], "never run unattended"
    skill = G.load_drafts(tmp_path)[0][d["name"]]
    assert skill.enabled and skill.confirm, "the permission door asks when it runs"
    wf = SP.compile_skill_workflow(skill, "windows", {"text_1": "x"})
    assert wf.get("requires_confirmation")


def test_a_trigger_that_would_take_a_bench_goal_stays_off(tmp_path, monkeypatch):
    goal = json.loads((REPO / "scripts" / "bench" / "tasks.json").read_text(encoding="utf-8"))["tasks"][0]["goal"]
    script_trace = [_ok("run_script", {"script": "Get-Date", "language": "powershell"}, {"ok": True, "result": {"stdout": "today"}})]
    d = SP.draft_from_run(goal, script_trace, "windows", run_id="9")
    write(tmp_path, d)
    runner = Runner({"ok": True, "context": {"skill_output": {"stdout": "x"}}})
    configure(monkeypatch, tmp_path, runner)
    out = run(G.gate(tmp_path / "of.db", now=NOW))
    assert out["on"] == [] and "bench task" in out["off"][0]["reason"] and runner.calls == []


def test_this_months_held_out_goals_are_the_judges_too():
    import self_improve
    goals = G.bench_goals(NOW)
    sys.path.insert(0, str(REPO / "scripts" / "bench"))
    import task_gen
    held = [t["goal"] for t in task_gen.generate(self_improve.HELDOUT_COUNT, self_improve.heldout_seed(2026, 12), self_improve.HELDOUT_TEMPLATES)]
    nxt = [t["goal"] for t in task_gen.generate(self_improve.HELDOUT_COUNT, self_improve.heldout_seed(2027, 1), self_improve.HELDOUT_TEMPLATES)]
    assert held and set(held) <= set(goals) and set(nxt) <= set(goals)


def test_a_trigger_that_would_take_another_skills_example_stays_off(tmp_path, monkeypatch):
    shipped, _ = SP.load_skill_packs(REPO / "skill-packs")
    example = shipped["disk_space"].examples[0]
    script_trace = [_ok("run_script", {"script": "Get-PSDrive", "language": "powershell"}, {"ok": True, "result": {"stdout": "C: 10 GB"}})]
    d = SP.draft_from_run(example, script_trace, "windows", run_id="9")
    write(tmp_path, d)
    configure(monkeypatch, tmp_path, Runner(), shipped=shipped)
    monkeypatch.setattr(G, "bench_goals", lambda now=None: [])
    out = run(G.gate(tmp_path / "of.db", now=NOW))
    assert out["on"] == [] and "from the skill disk_space" in out["off"][0]["reason"]


def test_a_failed_or_silent_run_stays_off_with_the_reason_and_is_tried_a_bounded_number_of_nights(tmp_path, monkeypatch):
    d = G.draft_from_learned(learned(READ_GOAL, READ_TRACE), "windows")
    write(tmp_path, d)
    runner = Runner({"ok": False, "failure_tool": "browser_navigate", "failure_result": {"ok": False, "error": "no network"}})
    configure(monkeypatch, tmp_path, runner)
    db = tmp_path / "of.db"
    out = run(G.gate(db, now=NOW))
    assert out["on"] == [] and "failed at browser_navigate: no network" in out["off"][0]["reason"]
    assert G.list_drafts(tmp_path)[0]["gate"]["reason"].startswith("its run failed") and G.list_drafts(tmp_path)[0]["enabled"] is False
    runner.reply = {"ok": True, "context": {}}
    assert "printed nothing" in run(G.gate(db, now=NOW))["off"][0]["reason"]
    run(G.gate(db, now=NOW))
    assert len(runner.calls) == G.MAX_ATTEMPTS
    assert run(G.gate(db, now=NOW)) == {"on": [], "off": [], "dry_run": False}, "past the attempts it is left alone"


def test_a_tool_the_service_may_not_use_keeps_it_off(tmp_path, monkeypatch):
    d = G.draft_from_learned(learned(READ_GOAL, READ_TRACE), "windows")
    write(tmp_path, d)
    configure(monkeypatch, tmp_path, Runner(page_reply), tools=TOOLS - {"browser_extract"})
    out = run(G.gate(tmp_path / "of.db", now=NOW))
    assert out["on"] == [] and "may not use: browser_extract" in out["off"][0]["reason"]


def test_a_dry_run_changes_nothing(tmp_path, monkeypatch):
    d = G.draft_from_learned(learned(ACT_GOAL, ACT_TRACE), "windows")
    write(tmp_path, d)
    configure(monkeypatch, tmp_path, Runner())
    out = run(G.gate(tmp_path / "of.db", dry_run=True, now=NOW))
    assert out["on"] == [d["name"]] and out["dry_run"] is True
    assert not (tmp_path / G.STATE_FILE).exists() and G.load_drafts(tmp_path)[0][d["name"]].enabled is False


# --------------------------------------------------------------------------- his word
def test_his_turn_off_outranks_every_later_night_and_his_turn_on_works(tmp_path, monkeypatch):
    d = G.draft_from_learned(learned(READ_GOAL, READ_TRACE), "windows")
    write(tmp_path, d)
    reloads = configure(monkeypatch, tmp_path, Runner(page_reply))
    db = tmp_path / "of.db"
    run(G.gate(db, now=NOW))
    words = d["name"].replace("_", " ")
    out = run(S.run_step({"tool": "__self_loop__", "args": S.parse_request(f"turn off the skill {words}")}, {}, run_id="1", ports=type("P", (), {"db_path": str(db)})()))
    assert out["ok"] and "stays off" in out["summary"] and len(reloads) == 2
    assert G.load_drafts(tmp_path)[0][d["name"]].enabled is False
    assert run(G.gate(db, now=NOW))["on"] == [], "no night turns it back on"
    out = run(S.run_step({"tool": "__self_loop__", "args": S.parse_request(f"turn on the skill {words}")}, {}, run_id="2", ports=type("P", (), {"db_path": str(db)})()))
    assert out["ok"] and G.load_drafts(tmp_path)[0][d["name"]].enabled is True
    out = run(S.run_step({"tool": "__self_loop__", "args": S.parse_request("turn off the skill no such thing")}, {}, run_id="3", ports=type("P", (), {"db_path": str(db)})()))
    assert not out["ok"] and "no learned skill called" in out["summary"] and words in out["summary"]


def test_a_new_draft_with_an_old_name_does_not_inherit_the_old_verdict(tmp_path, monkeypatch):
    d = G.draft_from_learned(learned(READ_GOAL, READ_TRACE), "windows")
    write(tmp_path, d)
    configure(monkeypatch, tmp_path, Runner(page_reply))
    run(G.gate(tmp_path / "of.db", now=NOW))
    other = dict(d, triggers=[r"^\s*something\s+else\s+at\s+(?P<url_1>.+?)\s*$"], examples=["something else at a.example", "something else at b.example"])
    write(tmp_path, other)
    assert G.load_drafts(tmp_path)[0][d["name"]].enabled is False


def test_a_sentence_about_a_skill_never_runs_the_skill_its_name_triggers():
    shipped, _ = SP.load_skill_packs(REPO / "skill-packs")
    for said in ("disable skill disk space system", "turn off the skill disk space", "Turn on the skill \"disk space\""):
        assert SP.match_skill(said, shipped) is None and SP.semantic_candidates(said, shipped) == []
        assert S.parse_request(said)["action"] == "skill"
    assert SP.match_skill("how much disk space is left", shipped) is not None


# --------------------------------------------------------------------------- the night calls it, the brief says it
class Ports:
    def __init__(self, db, log_text):
        self.db_path = str(db)
        self.log_text = log_text

    async def execute_tool(self, tool, args, timeout_seconds=None):
        import base64
        assert tool == "file_fetch", tool
        return {"ok": True, "result": {"ok": True, "content_base64": base64.b64encode(self.log_text.encode()).decode()}}


@pytest.mark.parametrize("state,mode,gated", [("reverted", "night", True), ("nothing_to_try", "night", True), ("yielded", "night", False),
                                              ("failed", "night", False), ("undone", "undo", False)])
def test_a_night_that_ran_to_its_end_checks_the_drafts_and_the_brief_says_what_went_on(tmp_path, monkeypatch, state, mode, gated):
    d = G.draft_from_learned(learned(READ_GOAL, READ_TRACE), "windows")
    write(tmp_path, d)
    configure(monkeypatch, tmp_path, Runner(page_reply))
    db = tmp_path / "of.db"
    row = S.arm(db, mode=mode, now=NOW)
    S._set(db, row["id"], status="running", started_at=S._iso(NOW), log="x.log")
    result = {"state": state, "summary": "s", "cycle": 1, "baseline": {}}
    out = run(S.collect(db, Ports(db, S.RESULT_MARK + json.dumps(result) + "\n"), dict(S.current(db)), now=NOW))
    assert out["state"] == state
    stored = json.loads(S.history(db, limit=1)[0]["result_json"])
    line = S.brief_line(db, now=NOW)
    if gated:
        assert stored["skills"]["on"] == [d["name"]] and "Skills switched on: " + d["name"].replace("_", " ") in line
    else:
        assert "skills" not in stored and "Skills switched on" not in line
