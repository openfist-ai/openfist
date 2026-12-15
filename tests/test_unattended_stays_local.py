"""10au D3R: unattended work never reaches Claude Code or the cloud, and Claude Code is only for builds the local road
cannot make.

Found live 2026-12-09 (runs 661/662, 703-708, 728): his Claude permission is "always", the bench sent nothing that
said nobody was at the window, and "Write a Python script to <path>" counted as a code change, so the first real
night's bench started four Claude Code builds and sent five more runs to the cloud lane on his key. The same request
reworded was done locally in one step. His direction (REQUIREMENTS 11fy): Claude Code is for "one off ideas in
building things that open fist struggles with"; 11fr item 7: night loop work stays local.

Done means: every unattended entry point (the bench, the held-out set and the hard projects; the night's benches; the
ticker; a task's steps and sub-runs) carries the marker; a marked run never reaches `cloud_complete` or
`claude_code_run` (the chokepoint refuses, and the offer and the Claude Code lane never choose it), the SI4 self
change and a task's own Claude words aside; and under "always", none of his simple requests (a script or a file at a
path) changes road, while a change the local road cannot make still goes.
"""
from __future__ import annotations

import asyncio
import importlib.util
import io
import random
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
for _p in (REPO / "openfist-service", REPO / "scripts" / "bench"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import claude_code_lane as CCL  # noqa: E402
import claude_offer as CO  # noqa: E402
import cloud_lane  # noqa: E402
import ledger  # noqa: E402
import permissions as P  # noqa: E402
import projects  # noqa: E402
import run_marker as RM  # noqa: E402
import scheduler  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("scripts/*.py", "scripts/*.ps1", "scripts/*.sh")

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
PROJECT = "C:\\work\\lamp"                    # a registered project; the bench's folder sits inside it, as on his PC
BENCH_DIR = PROJECT + "\\host-files\\bench\\task\\r1"
REPO_GOALS = ["fix the bug in the lamp project: its test fails", "implement retries in the lamp repo's uploader",
              "change the code in the lamp project so uploads retry", "refactor the lamp codebase so the config loader is one module"]


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def db(tmp_path):
    d = str(tmp_path / "m.db")
    cloud_lane.set_connected(d, "anthropic")
    P.set_decision(d, "cloud", "always", "always allow using Claude (the owner: full permission granted)")
    projects.register(d, "lamp", PROJECT)
    CO._OFFERED.clear()
    CO._GRANTS.clear()
    P._ONCE.clear()
    return d


def _box():
    box = {}
    return box, (lambda **fields: box.update(fields))


# --------------------------------------------------------------------------- the marker
def test_the_marker_names_who_is_not_at_the_window():
    assert RM.normalize("bench") == "bench" and RM.normalize("Schedule") == "schedule" and RM.normalize("task") == "task"
    assert RM.normalize(True) == "unattended" and RM.normalize("night") == "unattended"
    assert all(RM.normalize(v) == "" for v in (None, False, "", "0", "false", "no"))
    assert RM.kind({}) == "" and RM.kind({"unattended": "bench"}) == "bench"
    assert RM.kind({"task_owner_request": "research GPUs"}) == "task" and RM.kind({"run_id": "task-12"}) == "task"
    assert RM.kind({"run_id": 12}) == ""
    with RM.marked("schedule"):
        assert RM.kind({}) == "schedule" and RM.kind({"unattended": "task"}) == "task"
    assert RM.kind({}) == ""


@pytest.mark.parametrize("kind", ["bench", "schedule", "task", "unattended"])
@pytest.mark.parametrize("tool", ["cloud_complete", "claude_code_run", "CLAUDE_CODE_RUN "])
def test_a_marked_run_never_spends_his_key(kind, tool):
    why = RM.refusal({"unattended": kind}, tool)
    assert why.startswith("refused: unattended work") and kind in why
    assert cloud_lane.failure_kind(why) == "refused"          # the run says so in words, never an HTTP 500


@pytest.mark.parametrize("tool", ["claude_code_status", "claude_code_result", "secret_status", "file_read", "notification_send"])
def test_nothing_else_is_refused(tool):
    assert RM.refusal({"unattended": "bench"}, tool) == ""


def test_a_person_at_the_window_is_never_refused():
    assert RM.refusal({}, "cloud_complete") == "" and RM.refusal({"cloud": "anthropic"}, "claude_code_run") == ""


def test_the_two_exceptions_are_his():
    words = {"unattended": "task", "cloud_why": RM.TASK_WORDS}
    assert RM.refusal(words, "cloud_complete") == "" and RM.refusal(words, "claude_code_run") == ""
    assert RM.refusal({"unattended": "bench", "cloud_why": RM.TASK_WORDS}, "cloud_complete")   # only a task has his task words
    selfc = {"unattended": "schedule", "self_change": True}
    assert RM.refusal(selfc, "claude_code_run") == ""                                        # SI4, Claude Code only
    assert RM.refusal(selfc, "cloud_complete")


# --------------------------------------------------------------------------- the offer stays away from unattended work
@pytest.mark.parametrize("kind", ["bench", "schedule"])
def test_no_offer_on_the_bench_or_a_schedule_even_under_always(db, monkeypatch, kind):
    monkeypatch.setattr(P, "ask", None)
    box, set_lane = _box()
    ctx = {"unattended": kind}
    assert _run(CO.at_start(db, run_id="1", goal=REPO_GOALS[0], ctx=ctx, set_lane=set_lane)) == ""
    fail = {"action": "run_tool", "tool": "file_read", "tool_result": {"ok": False}}
    assert _run(CO.on_failures(db, run_id="1", goal="read my notes", trace=[fail, fail], streak=2, goal_type="", ctx=ctx,
                               set_lane=set_lane)) == ""
    assert box == {}
    rows = [r for r in ledger.recent(db, hours=1) if r.get("action") == "cloud.offer"]
    assert rows and all(not r["ok"] and f"unattended {kind} work stays local" in r["summary"] for r in rows)
    assert ledger.tray_items(db) == []                       # the bench never fills his tray


def test_a_tasks_offer_waits_in_the_tray_under_always(db, monkeypatch):
    monkeypatch.setattr(P, "ask", None)
    assert _run(CO.task_lane(db, {"id": 5, "goal": "research GPUs", "state": {"fails": 2}})) == {}
    tray = ledger.tray_items(db)
    assert tray and "Claude could help: research GPUs" in tray[0]["title"] and "stays local" in tray[0]["detail"]
    assert tray[0]["say"] == "using Claude, research GPUs"   # saying it is his own words: the cloud lane takes it


def test_a_tasks_own_claude_words_still_go(db):
    got = _run(CO.task_lane(db, {"id": 7, "goal": "g", "state": {"cloud": {"provider": "anthropic"}}}))
    assert got == {"cloud": "anthropic", "cloud_why": RM.TASK_WORDS}
    assert RM.refusal({**got, "run_id": "task-7"}, "cloud_complete") == ""
    box, set_lane = _box()
    assert _run(CO.at_start(db, run_id="8", goal="read the page", ctx={"task_cloud": "anthropic", "task_owner_request": "x",
                                                                       "unattended": "task"}, set_lane=set_lane)) == "anthropic"
    assert box["cloud_why"] == RM.TASK_WORDS


# --------------------------------------------------------------------------- "always" is not "route everything code-like"
_HIS_SIMPLE_REQUESTS = [                    # the shapes of his own past requests (scripts, files, questions)
    "Write a Python script to {p}\\fib.py that prints the first 10 Fibonacci numbers on one line separated by spaces",
    "Create a Python file {p}\\gen_script.py which, when run, prints 8350",
    "write a powershell script to {p}\\backup.ps1 that copies my Documents folder to E:\\backup",
    "write a python script that renames my photos by the date they were taken",
    "make me a small python script that counts the lines in {p}\\notes.txt",
    "write a bash script that prints hello",
    "show me a basic main.py template to host some python logic",
    "Create a file named {p}\\hello.txt containing the single line: hello from openfist",
    "Create a folder {p}\\project with two files inside it: a.txt containing 'alpha' and b.txt containing 'beta'",
    "Append the line 'line3' to {p}\\log.txt without removing the existing lines",
    "Read the file {p}\\secret.txt and tell me the magic number it contains",
    "Save 'remember the milk' to {p}\\todo.txt",
    "YES! Do whatever is necessary to continue to research and chase out HOW to implement the resource respawn rate mod.",
    "how do I write a script that pings my router every minute",
    "help me fix it: python .\\query-server-info.py Traceback (most recent call last): ModuleNotFoundError: No module named 'a2s'",
    "what does this python decorator do",
    "find the cheapest MacBook Pro",
    "open notepad and type exactly: hello",
]


def _bench_goals():
    import json
    import task_gen
    goals = []
    for name in ("tasks.json", "tasks.regression.json"):
        path = REPO / "scripts" / "bench" / name
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            goals += [str(t.get("goal") or "") for t in (data.get("tasks", data) if isinstance(data, dict) else data)]
    for i, tpl in enumerate(task_gen.TEMPLATES):
        for j, phrasing in enumerate(tpl.phrasings):
            goals.append(str(tpl.build(random.Random(i * 100 + j), j, phrasing).get("goal") or ""))
    return [g.replace("{bench_dir}", BENCH_DIR) for g in goals if g]


@pytest.mark.parametrize("goal", [g.format(p=BENCH_DIR) for g in _HIS_SIMPLE_REQUESTS])
def test_none_of_his_simple_requests_changes_road(db, monkeypatch, goal):
    monkeypatch.setattr(P, "ask", None)
    box, set_lane = _box()
    assert _run(CO.at_start(db, run_id="20", goal=goal, ctx={}, set_lane=set_lane)) == "" and box == {}
    for ctx in ({"cloud": "anthropic", "cloud_why": "offer: this is a code change"}, {"cloud": "anthropic"}):
        assert not CCL.wanted(ctx, goal), (ctx, goal)       # never a worktree job, offered or in his Claude words


def test_every_bench_and_held_out_goal_stays_on_the_local_road(db, monkeypatch):
    monkeypatch.setattr(P, "ask", None)
    goals = _bench_goals()
    assert len(goals) > 30 and any("fib.py" in g for g in goals)
    for goal in goals:
        CO._OFFERED.clear()
        box, set_lane = _box()
        assert _run(CO.at_start(db, run_id="21", goal=goal, ctx={}, set_lane=set_lane)) == "", goal
        assert not CCL.wanted({"cloud": "anthropic", "cloud_why": "offer: x"}, goal), goal


@pytest.mark.parametrize("goal", REPO_GOALS)
def test_a_change_the_local_road_cannot_make_still_goes(db, monkeypatch, goal):
    async def ask(*a, **k):
        raise AssertionError("always must not ask")
    monkeypatch.setattr(P, "ask", ask)
    box, set_lane = _box()
    assert _run(CO.at_start(db, run_id="22", goal=goal, ctx={}, set_lane=set_lane)) == "anthropic"
    assert CCL.wanted({**box, "run_id": "22"}, goal)
    assert CCL.project_for(db, goal)["name"] == "lamp"
    assert not CCL.wanted({**box, "unattended": "bench"}, goal)        # the same request from the bench: local


def test_his_words_naming_claude_code_take_even_one_file_there():
    goal = f"write a python script to {BENCH_DIR}\\x.py that prints hi"
    assert CCL.names_claude_code("use Claude Code to write it") and CCL.names_claude_code("with claude-code")
    assert not CCL.names_claude_code("using Claude, write it")
    assert CCL.wanted({"cloud": "anthropic", "claude_code_named": True}, goal)
    assert not CCL.wanted({"cloud": "anthropic"}, goal)                # "Claude" alone: the API lane writes the file's code
    task = {"cloud": "anthropic", "cloud_why": RM.TASK_WORDS, "unattended": "task", "task_owner_request": "with Claude Code, " + goal}
    assert CCL.wanted(task, goal)


def test_a_question_about_code_is_not_a_code_change():
    assert not CO.code_change("chase out HOW to implement the resource respawn rate mod")
    assert not CO.code_change("how would you refactor this?")
    assert CO.code_change("implement the retry; I don't know how to do it")


# --------------------------------------------------------------------------- every unattended entry point is marked
def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_bench_marks_every_request_it_sends(monkeypatch):
    rb = _load("run_bench_d3r", "scripts/bench/run_bench.py")
    sent = []

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"final_response": "", "trace": []}
    monkeypatch.setattr(rb, "_auto_answer_confirms", lambda stop, answer: None)
    monkeypatch.setattr(rb.httpx, "post", lambda url, json=None, timeout=None: sent.append((url, json)) or _Resp())
    rb.run_agent("Write a Python script to X:\\b\\fib.py that prints 1", 5)
    assert sent and sent[0][0].endswith("/api/agent") and sent[0][1]["unattended"] == "bench"


def test_the_hard_project_bench_marks_its_requests(monkeypatch):
    hp = _load("hard_projects_d3r", "scripts/bench/hard_projects.py")
    seen = []

    class _R:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"{}"
    monkeypatch.setattr(hp.urllib.request, "urlopen", lambda req, timeout=None: seen.append(req) or _R())
    hp.api("POST", "/api/agent", {"goal": "start a project in X:\\p"})
    hp.api("GET", "/api/tasks")
    import json
    assert json.loads(seen[0].data.decode())["unattended"] == "bench" and seen[1].data is None


def test_every_script_that_posts_to_the_agent_says_unattended():
    """A new script that posts goals must mark them too (the net catches a miss; this keeps the policy whole)."""
    misses = []
    for path in list((REPO / "scripts").rglob("*.py")) + list((REPO / "scripts").rglob("*.ps1")) + list((REPO / "scripts").rglob("*.sh")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"/api/agent(?![/\w-])", text):
            line = text[text.rfind("\n", 0, m.start()) + 1:text.find("\n", m.end())]
            if re.search(r"\b(?:get|GET)\b", line) and "post" not in line.lower():
                continue
            lines = text[:m.start()].count("\n")
            near = "\n".join(text.splitlines()[max(0, lines - 3):lines + 3])      # the body it sends is built just above
            via_api = re.search(r"\bapi\(\s*\"POST\"", line) and re.search(r"def api\(.*?\n(?:    .*\n)*?.*\"unattended\"", text)
            if "unattended" not in near.lower() and not via_api:
                misses.append(f"{path.relative_to(REPO)}: {line.strip()[:120]}")
    assert not misses, misses


def test_the_night_reaches_the_service_only_through_the_bench():
    loop = io.open(REPO / "scripts" / "selfimprove" / "loop.py", encoding="utf-8").read()
    assert "run_bench.py" in loop and "/api/agent" not in loop


def test_the_ticker_runs_everything_marked(monkeypatch):
    seen = []

    async def body(*a, **k):
        seen.append(RM.kind({}))
    monkeypatch.setattr(scheduler, "_run_forever", body)

    async def main():                         # the Event is made inside the loop (py3.9 has no loop outside one)
        await scheduler.run_forever("unused.db", {}, lambda *a: None, asyncio.Event())
    _run(main())
    assert seen == ["schedule"] and RM.kind({}) == ""


def test_a_tasks_steps_and_sub_runs_are_marked():
    tt = io.open(REPO / "openfist-service" / "task_tools.py", encoding="utf-8").read()
    assert 'unattended="task"' in tt and "task_owner_request=owner_request_of(t)" in tt
    eng = io.open(REPO / "openfist-service" / "task_engine.py", encoding="utf-8").read()
    assert 'run_id=f"task-{t[\'id\']}"' in eng and RM.kind({"run_id": "task-3"}) == "task"   # the step scope


# --------------------------------------------------------------------------- the chokepoint
def _body(src, head, length=4000):
    i = src.index(head)
    return src[i:i + length]


def test_the_chokepoint_asks_the_marker_before_anything_leaves():
    body = _body(MAIN, "async def runner_execute_tool(", 6000)
    i = body.index("run_marker.refusal(get_observability_context(), safe_tool)")
    assert body.index("_OWNER_LANE_TOOLS") < i < body.index("credential_entry_refusal(") and '"refused": "unattended"' in body
    assert "run_marker.py" in io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()


def test_the_agent_request_carries_the_marker_and_unattended_words_never_pick_the_cloud():
    assert "unattended: Optional[str] = Field(" in MAIN
    body = _body(MAIN, '@app.post("/api/agent")', 9000)
    i = body.index('("" if _unattended else _cloud_want)')
    assert body.index("cloud_lane.split_request(goal)") < i < body.index("cloud_lane.resolve_provider(")
    assert "unattended=_unattended or None" in body and "claude_code_lane.names_claude_code(requested_goal)" in body


def test_the_lanes_read_the_marker():
    lane = io.open(REPO / "openfist-service" / "claude_code_lane.py", encoding="utf-8").read()
    offer = io.open(REPO / "openfist-service" / "claude_offer.py", encoding="utf-8").read()
    assert 'run_marker.refusal(c, "claude_code_run")' in lane and "run_marker.offer_allowed(ctx)" in offer
    assert "not run_marker.kind(ctx)" in offer                       # attended() reads it: quiet_only follows


# --------------------------------------------------------------------------- the night never learns from another lane
def test_a_run_that_left_the_local_road_is_never_a_finding():
    import self_improve as si
    import triage
    row = {"task": "artifact.python_script", "class": "artifact_generation", "passed": False, "checks": [{"ok": False, "detail": "no file"}],
           "trace": [{"step": 0, "action": "goal_supersession"}, {"step": 1, "action": "respond", "reason": "claude_code"}],
           "final_response": "Claude Code is working on this in a fresh worktree of lamp", "steps": 1}
    assert triage.classify(row)["category"] == "other_lane"
    refused = dict(row, trace=[], final_response="refused: unattended work (bench) stays local")
    assert triage.classify(refused)["category"] == "other_lane"
    report = triage.triage({"results": [dict(row, rep=1, run_id=1), dict(row, rep=2, run_id=2)]})
    assert si.propose(report.get("findings") or []) == []
