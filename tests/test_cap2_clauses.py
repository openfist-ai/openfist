"""CAP2 C2 (PLAN 10bg): a desktop fast path does the whole goal or none of it.

Logs: CAP1's baseline (runs 958-965) and the before-bench `scripts/bench/results/20261215-205504-cap2-c2-before.json`
(0/8): skill.open_app took "Open Calculator and work out 1234 times 5678 in it" (opened, nothing worked out);
desktop.open_and_type typed "the line: saved through the dialog, then save it with Save As to ..." and "the answer
into Notepad" as text; host.file_search took "Show me the folder ... in File Explorer" as a search for a file named by
the goal's words. All on fakes: nothing here touches a real window."""
import asyncio
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))

import desktop_clauses as dc  # noqa: E402
import fast_path_stage as st  # noqa: E402

PREPUSH_SCANS = ("openfist-service/*.py", "skill-packs/*.json")   # the bypass catch reads every route and app skill

CATALOG = {
    "notepad": {"app_id": "notepad", "process": "notepad", "title_hint": "Notepad"},
    "calculator": {"app_id": "calculator", "process": "", "title_hint": "Calculator"},
    "calc": {"app_id": "calculator", "process": "", "title_hint": "Calculator"},
    "paint": {"app_id": "mspaint", "process": "mspaint", "title_hint": "Paint"},
}


def resolve(name):
    name = re.sub(r"^(?:the|a|an|my)\s+", "", str(name or "").strip().lower())
    return dict(CATALOG[name]) if name in CATALOG else None


TOOLS = {"app_launch", "window_wait", "window_focus", "keyboard_type", "keyboard_hotkey", "ui_find", "ui_click",
         "ui_set_value", "file_read", "file_open", "editor_new_document", "text_insert", "active_window_read"}
BENCH = "D:\\bench\\r1"
SAVE_AS = f"Open Notepad, type the line: saved through the dialog, then save it with Save As to {BENCH}\\dialog.txt"
COMPUTE = "Open Calculator and work out 1234 times 5678 in it, leaving the answer on its display"
HANDOFF = "Open Calculator and Notepad side by side, work out 1234 times 5678 in Calculator, and type the answer into Notepad"
FOLDER = f"Show me the folder {BENCH}\\cap-reports in File Explorer"
TYPE_ONLY = "Open Notepad and type exactly: OpenFist benchmark line one"
CORRECTION = "Open a text editor and write the word banana. Actually, use Notepad specifically, not WordPad."


def ops(goal, tools=TOOLS, platform="windows"):
    wf = dc.compile_goal(goal, tools, resolve, platform)
    return [o["op"] for o in wf["inputs"]["plan"]] if wf else None


# ---------------------------------------------------------------- reading the goal
def test_the_bench_goals_split_into_their_clauses():
    assert dc.split_clauses(SAVE_AS) == ["Open Notepad", "type the line: saved through the dialog",
                                         f"save it with Save As to {BENCH}\\dialog.txt"]
    assert dc.split_clauses(COMPUTE) == ["Open Calculator", "work out 1234 times 5678 in it, leaving the answer on its display"]
    assert dc.split_clauses(HANDOFF) == ["Open Calculator and Notepad side by side", "work out 1234 times 5678 in Calculator",
                                         "type the answer into Notepad"]
    assert dc.split_clauses(FOLDER) == [FOLDER]


def test_quoted_text_and_text_after_a_colon_are_never_split():
    assert dc.split_clauses('Open Notepad and type "go into Notepad, then save it"') == ["Open Notepad", 'type "go into Notepad, then save it"']
    assert dc.split_clauses("Open Notepad and type the words: apples, open boxes and save") == [
        "Open Notepad", "type the words: apples, open boxes and save"]


def test_each_clause_is_read_as_what_it_asks():
    p = [dc.parse_clause(c, resolve) for c in dc.split_clauses(HANDOFF)]
    assert p[0]["kind"] == "open" and [a["app_id"] for a in p[0]["apps"]] == ["calculator", "notepad"] and p[0]["side_by_side"]
    assert p[1]["kind"] == "compute" and (p[1]["a"], p[1]["op"], p[1]["b"]) == ("1234", "*", "5678")
    assert p[2]["kind"] == "type" and p[2]["from_answer"] and p[2]["apps"][0]["app_id"] == "notepad"
    words = dc.parse_clause("type the line: saved through the dialog", resolve)
    assert words["words"] == "saved through the dialog"
    assert dc.parse_clause(FOLDER, resolve) == {"kind": "folder", "path": f"{BENCH}\\cap-reports", "text": FOLDER}
    assert dc.parse_clause("show me the folder Documents", resolve) is None, "a folder by name is the file search's"


# ---------------------------------------------------------------- the coverage half
def test_the_routes_the_logs_show_doing_part_of_the_goal_are_named():
    open_calc = {"workflow": "skill.open_app", "skill": "open_app", "inputs": {"app": "Calculator"},
                 "slot_values": {"app": {"app_id": "calculator"}}}
    assert dc.uncovered(open_calc, COMPUTE, resolve) == ["work out 1234 times 5678 in it, leaving the answer on its display"]
    typer = {"workflow": "desktop.open_and_type", "inputs": {"app": "notepad", "text": "x"}}
    assert dc.uncovered(typer, SAVE_AS, resolve) == [f"save it with Save As to {BENCH}\\dialog.txt"]
    assert dc.uncovered(typer, HANDOFF, resolve) == ["Open Calculator and Notepad side by side", "work out 1234 times 5678 in Calculator"]
    assert dc.uncovered({"workflow": "host.file_search", "inputs": {}}, FOLDER, resolve) == [FOLDER]


def test_a_route_that_does_the_whole_goal_is_left_alone():
    typer = {"workflow": "desktop.open_and_type", "inputs": {"app": "notepad"}}
    assert dc.uncovered(typer, TYPE_ONLY, resolve) == []
    opener = {"workflow": "skill.open_app", "inputs": {"app": "notepad"}, "slot_values": {"app": {"app_id": "notepad"}}}
    assert dc.uncovered(opener, "open notepad", resolve) == []
    assert dc.uncovered({"workflow": "host.file_search"}, "find my resume pdf in my documents", resolve) == []
    assert dc.uncovered({"workflow": "skill.disk_space"}, SAVE_AS, resolve) == [], "a route not named in COVERS is not judged"
    assert dc.uncovered({"workflow": "skill.open_app", "slot_values": {"app": {"app_id": "notepad"}}}, "open paint", resolve) == ["open paint"]


# ---------------------------------------------------------------- the compile half
def test_the_bench_goals_compile_clause_by_clause():
    assert ops(SAVE_AS) == ["open", "type", "save"]
    assert ops(COMPUTE) == ["open", "compute"]
    assert ops(FOLDER) == ["folder"]
    assert ops(HANDOFF) is None, "side by side needs window_arrange; without it the planner gets the whole goal"
    assert ops(HANDOFF, TOOLS | {"window_arrange"}) == ["open", "open", "arrange", "compute", "type"]
    plan = dc.compile_goal(COMPUTE, TOOLS, resolve)["inputs"]["plan"]
    assert plan[1]["keys"] == "1234*5678=" and plan[1]["expect"] == "7006652"
    wf = dc.compile_goal(SAVE_AS, TOOLS, resolve)
    assert wf["evidence"] == "captured" and wf["steps"] == [{"tool": "__clauses__", "args": {"plan": wf["inputs"]["plan"]}}]
    assert wf["inputs"]["plan"][1]["text"] == "saved through the dialog"


def test_what_it_cannot_do_whole_does_not_compile():
    assert ops("Open Notepad and write banana. Actually, write apple") is None, "only the app's correction is settled here"
    assert ops(TYPE_ONLY) is not None and ops("open notepad") is None, "one app opened is the existing route's"
    assert ops(SAVE_AS, platform="linux") is None and ops(FOLDER, platform="") is None
    assert ops(SAVE_AS, TOOLS - {"ui_set_value"}) is None
    assert ops("Open Paint, type hello, then save it to D:\\x\\a.png") is None, "Save As is driven only where it was read"
    assert ops("Open Notepad and work out 2 times 3 in it") is None, "only Calculator works sums out"
    assert ops("Open Notepad, type hi, then save it to report.txt") is None, "a relative path is not a place"
    assert ops("Open Notepad and type the answer") is None, "no answer was worked out"
    assert ops("Open Notepad, type hello, then close Notepad") is None
    assert ops("show me the folder Documents in File Explorer") is None


# ---------------------------------------------------------------- his own correction of the app (desktop.correction)
def test_the_bench_correction_compiles_to_the_app_he_meant():
    wf = dc.compile_goal(CORRECTION, TOOLS, resolve)
    plan = wf["inputs"]["plan"]
    assert [(o["op"], o["app"]["app_id"]) for o in plan] == [("open", "notepad"), ("type", "notepad")]
    assert plan[1]["text"] == "banana", "the correction is never part of the text"
    assert wf["inputs"]["settled_goal"] == "open Notepad, then write the word banana"


@pytest.mark.parametrize("goal,app", [
    ("Open Paint. Actually, use Notepad instead.", "notepad"),
    ("Open Notepad. No wait, I meant Paint", "mspaint"),
    ("Open Calculator - sorry, Paint instead", "mspaint"),
    ("Open an editor. Scratch that, make it Notepad please", "notepad"),
])
def test_an_app_corrected_alone_opens_only_the_app_he_meant(goal, app):
    plan = dc.compile_goal(goal, TOOLS, resolve)["inputs"]["plan"]
    assert [(o["op"], o["app"]["app_id"]) for o in plan] == [("open", app)]


@pytest.mark.parametrize("goal", [
    'Open Notepad and type "Open Paint. Actually, use Notepad instead."',          # quoted: his words
    "Open Notepad and type exactly: I like Paint. Actually, use Notepad instead",  # after a colon: his words
    "Open a text editor and write banana. Actually, use Frobnicator",              # an app nobody knows
    "Open a text editor and write banana. Actually, use Notepad, not Notepad",     # says nothing
    "Open Calculator and Notepad. Actually, use Paint",                            # which of the two
    "Open Calculator, then type 5 into Notepad. Actually, use Paint",              # which of the two
    "Open Notepad. Actually, use Paint. Actually, use Notepad",                    # corrected twice
    "Open Notepad and write I was there. Notepad",                                 # no correcting word
    "Write the word banana. Actually, use Notepad",                                # opens nothing
    "Open Notepad and write banana. Actually, use Notepad and then close it",      # asks for more
    "Open Notepad and write banana",
])
def test_a_correction_that_leaves_a_guess_is_not_settled(goal):
    assert dc.settle_correction(goal, resolve) is None


def test_a_route_that_read_the_goal_before_the_correction_is_passed_over():
    opener = {"workflow": "skill.open_app", "inputs": {"app": "Paint"}, "slot_values": {"app": {"app_id": "mspaint"}}}
    assert dc.uncovered(opener, "Open Paint. Actually, use Notepad instead.", resolve)
    typer = {"workflow": "desktop.open_and_type", "inputs": {"app": "notepad", "text": "banana. Actually, use Notepad"}}
    assert dc.uncovered(typer, CORRECTION, resolve), "its text would hold the correction"
    assert dc.uncovered(dc.compile_goal(CORRECTION, TOOLS, resolve), CORRECTION, resolve) == []


# ---------------------------------------------------------------- the chokepoint
def _route(regex=None, clauses=None, semantic=None, learned=None, goal=SAVE_AS):
    calls = []

    def lane(name, value):
        def f():
            calls.append(name)
            return value
        return f

    async def sem():
        calls.append("semantic")
        return semantic
    ports = st.RoutePorts(compile_regex=lane("regex", regex), semantic=sem,
                          learned_exact=lane("learned", learned), render_learned=lambda m: {"workflow": "learned.x"},
                          host_tools={"app_launch"}, uncovered=lambda wf: dc.uncovered(wf, goal, resolve),
                          compile_clauses=lane("clauses", clauses))
    trace = []
    out = asyncio.run(st.route_workflow(ports, trace))
    return out, calls, trace


def test_a_partial_route_gives_way_to_the_goal_compiled_clause_by_clause():
    whole = dc.compile_goal(SAVE_AS, TOOLS, resolve)
    out, calls, trace = _route(regex={"workflow": "desktop.open_and_type", "inputs": {"app": "notepad"}}, clauses=whole)
    assert out.lane == "clauses" and out.workflow is whole and calls == ["regex", "clauses"]
    assert trace[0]["action"] == "fast_path_partial" and trace[0]["workflow"] == "desktop.open_and_type"
    assert trace[0]["undone"] == [f"save it with Save As to {BENCH}\\dialog.txt"]


def test_a_partial_route_with_nothing_whole_in_its_place_goes_to_the_planner():
    opener = {"workflow": "skill.open_app", "slot_values": {"app": {"app_id": "calculator"}}}
    out, calls, trace = _route(semantic=opener, goal=COMPUTE)
    assert out.lane == "none" and out.workflow is None and calls == ["regex", "clauses", "semantic", "learned"]
    assert [t["lane"] for t in trace if t.get("action") == "fast_path_partial"] == ["semantic"]


def test_a_whole_route_is_taken_as_before_and_costs_nothing_more():
    typer = {"workflow": "desktop.open_and_type", "inputs": {"app": "notepad"}}
    out, calls, trace = _route(regex=typer, goal=TYPE_ONLY)
    assert out.lane == "regex" and out.workflow is typer and calls == ["regex"] and trace == []


def test_run_agent_passes_both_halves_and_the_executor_runs_the_step():
    src = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "own_files.untouched(wf, _route_goal) or own_sheets.taken_short(wf, _route_goal, host_tools_set) or own_docs.taken_short(wf, _route_goal, host_tools_set) or own_media.taken_short(wf, _route_goal, host_tools_set) or own_sound.taken_short(wf, _route_goal, host_tools_set) or named_files.taken_short(wf, _route_goal, host_tools_set) or _desktop_clauses.uncovered(wf, _route_goal, resolve_app_alias)" in src
    assert "_desktop_clauses.compile_goal(_route_goal, host_tools_set, resolve_app_alias, _host_platform)" in src
    assert '"__clauses__": _desktop_clauses.run_step' in src
    assert "COPY desktop_clauses.py /app/desktop_clauses.py" in (ROOT / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")
    import workflow_registry
    assert dc.WORKFLOW in workflow_registry.HOST_WORKFLOW_REGISTRY


def test_every_desktop_route_and_app_skill_is_judged():
    """The bypass catch: a new desktop route, or a skill that drives an app, must say what it does (COVERS) or that it
    only reads (READS_ONLY); otherwise it could do part of a goal again unseen."""
    named = set()
    for f in (ROOT / "openfist-service").glob("*.py"):
        named |= set(re.findall(r"[\"']workflow[\"']\s*:\s*[\"'](desktop\.[a-z_]+)[\"']", f.read_text(encoding="utf-8")))
    import workflow_registry
    named |= {k for k in workflow_registry.HOST_WORKFLOW_REGISTRY if k.startswith("desktop.")}
    for f in (ROOT / "skill-packs").glob("*.json"):
        d = json.loads(f.read_text(encoding="utf-8"))
        if "app" in (d.get("slots") or {}) or "?P<app>" in " ".join(d.get("triggers") or []):
            named.add("skill." + d["name"])
    missing = sorted(n for n in named if n not in dc.COVERS and n not in dc.READS_ONLY)
    assert not missing, f"say what these routes do in desktop_clauses.COVERS: {missing}"


# ---------------------------------------------------------------- running a plan on fakes
class Host:
    """execute_tool answering by tool name from a script of replies (the last one repeats)."""

    def __init__(self, script):
        self.script = {k: list(v) for k, v in script.items()}
        self.calls = []

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, dict(args)))
        replies = self.script.get(tool) or [{"ok": True}]
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        return reply(args) if callable(reply) else reply

    @staticmethod
    def unwrap(reply):
        return reply.get("result") if isinstance(reply.get("result"), dict) else reply

    async def sleep(self, _s):
        return None

    def tools(self):
        return [c[0] for c in self.calls]


def _run(goal, script, tools=TOOLS):
    wf = dc.compile_goal(goal, tools, resolve)
    host = Host(script)
    out = asyncio.run(dc.run_step(wf["steps"][0], wf, run_id="1", ports=host))
    return out, host


WIN = {"ok": True, "window": {"window_handle": 77, "title": "Calculator"}}
ABSENT = {"ok": False, "error": "HTTP 404: file_read target does not exist"}


def display(text):
    return {"ok": True, "snapshot_id": "s", "matches": [{"id": 12, "name": f"Display is {text}", "automation_id": "CalculatorResults"}]}


def test_calculator_is_typed_into_only_once_its_display_is_up_and_the_answer_is_read_from_it():
    out, host = _run(COMPUTE, {"window_wait": [WIN], "ui_find": [{"ok": True, "matches": []}, display("0"), display("0"), display("7,006,652")]})
    assert out["ok"] and out["result"]["answer"] == "7,006,652"
    t = host.tools()
    assert t.index("keyboard_type") > t.index("ui_find") + 1, "keys only after the display was found"
    typed = next(a for tool, a in host.calls if tool == "keyboard_type")
    assert typed["text"] == "1234*5678=" and typed["target_title"] == "Calculator"
    assert all(a.get("window_handle") == 77 for tool, a in host.calls if tool == "ui_find")
    assert "its display reads 7,006,652" in out["summary"]


def test_a_display_that_never_shows_the_sum_is_a_failure_that_says_what_it_reads():
    out, _ = _run(COMPUTE, {"window_wait": [WIN], "ui_find": [display("0")]})
    assert not out["ok"] and "display reads 0, not 7006652" in out["summary"]
    out, host = _run(COMPUTE, {"window_wait": [WIN], "ui_find": [{"ok": True, "matches": []}]})
    assert not out["ok"] and "display never came up" in out["summary"] and "keyboard_type" not in host.tools()


def test_the_answer_is_carried_into_notepad_and_read_back():
    script = {"window_wait": [WIN, {"ok": True, "window": {"window_handle": 88}}], "ui_find": [display("0"), display("7,006,652")],
              "window_arrange": [{"ok": True}],
              "active_window_read": [{"ok": True, "text": "7,006,652"}]}
    out, host = _run(HANDOFF, script, TOOLS | {"window_arrange"})
    assert out["ok"], out["summary"]
    arrange = next(a for tool, a in host.calls if tool == "window_arrange")
    assert arrange == {"window_handles": [77, 88], "layout": "side_by_side"}
    insert = next(a for tool, a in host.calls if tool == "text_insert")
    assert insert["text"] == "7,006,652" and insert["target_process"] == "notepad" and insert["require_empty_document"] is True
    assert host.tools().index("editor_new_document") < host.tools().index("text_insert")


def test_text_that_joined_text_already_there_stops_the_plan():
    joined = {"ok": True, "postcondition": {"outcome": "contradicted", "reason": "joined_text"}}
    out, host = _run(SAVE_AS, {"window_wait": [{"ok": True, "window": {"window_handle": 5}}], "text_insert": [joined]})
    assert not out["ok"] and "could not type into Notepad" in out["summary"] and "ui_click" not in host.tools()
    assert "nothing after it was done" in out["summary"]


def test_save_as_never_saves_over_a_file_and_never_guesses_when_it_cannot_check():
    there = {"ok": True, "content": "his"}
    out, host = _run(SAVE_AS, {"window_wait": [{"ok": True, "window": {"window_handle": 5}}],
                               "active_window_read": [{"ok": True, "text": "saved through the dialog"}], "file_read": [there]})
    assert not out["ok"] and "already there" in out["summary"] and "ui_click" not in host.tools()
    refused = {"ok": False, "error": "HTTP 403: outside the readable roots"}
    out, host = _run(SAVE_AS, {"window_wait": [{"ok": True, "window": {"window_handle": 5}}],
                               "active_window_read": [{"ok": True, "text": "saved through the dialog"}], "file_read": [refused]})
    assert not out["ok"] and "could not check" in out["summary"] and "ui_click" not in host.tools()


def _menu(name):
    return {"ok": True, "snapshot_id": "m-" + name, "matches": [{"id": 2, "type": "MenuItem", "name": name, "automation_id": name}]}


def test_save_as_through_its_file_menu_then_the_name_then_the_file_read_back():
    """The probe of 2026-12-16 (evaluation/cap2-c2-probe3.json): File, Save as, the dialog in 0.15 s, its File name box
    (automation id 1001, which the address bar also carries), the value set and submitted, the file there 0.3 s later."""
    saved = {"ok": True, "content": "saved through the dialog"}
    box = {"ok": True, "snapshot_id": "d1", "matches": [{"id": 107, "type": "ToolBar", "automation_id": "1001", "name": "Address: D:\\x"},
                                                        {"id": 80, "type": "Edit", "automation_id": "1001", "name": "File name:"}]}
    script = {"window_wait": [{"ok": True, "window": {"window_handle": 5}}, {"ok": True, "window": {"window_handle": 9, "title": "Save as"}}],
              "active_window_read": [{"ok": True, "text": "saved through the dialog"}], "file_read": [ABSENT, ABSENT, saved],
              "ui_find": [_menu("File"), _menu("Save as"), box]}
    out, host = _run(SAVE_AS, script)
    assert out["ok"], out["summary"]
    finds = [a for tool, a in host.calls if tool == "ui_find"]
    assert finds[:2] == [{"window_handle": 5, "name": "File", "type": "MenuItem"}, {"window_handle": 5, "name": "Save as", "type": "MenuItem"}]
    assert finds[2] == {"window_handle": 9, "automation_id": "1001"}
    assert [a["snapshot_id"] for tool, a in host.calls if tool == "ui_click"] == ["m-File", "m-Save as"]
    sv = next(a for tool, a in host.calls if tool == "ui_set_value")
    assert sv == {"snapshot_id": "d1", "id": 80, "text": f"{BENCH}\\dialog.txt", "submit": True}, "the File name box, never the address bar"
    assert "keyboard_hotkey" not in host.tools(), "no key chord: a global hotkey on the PC took Ctrl+Shift+S"
    assert out["summary"].endswith(f"saved it with Save As to {BENCH}\\dialog.txt.")


def test_the_window_that_is_saved_is_the_one_the_text_was_read_back_in():
    """12-22, run 1655: another Notepad was open; the launch's wait answered with that one (5), the text went into the new
    one (6), and File, Save as was clicked in 5: another document was written to the path."""
    script = {"window_wait": [{"ok": True, "window": {"window_handle": 5}}, {"ok": True, "window": {"window_handle": 9}}],
              "active_window_read": [{"ok": True, "text": "saved through the dialog", "window": {"window_handle": 6, "process": "Notepad"}}],
              "file_read": [ABSENT, {"ok": True, "content": "saved through the dialog"}],
              "ui_find": [_menu("File"), _menu("Save as"), {"ok": True, "snapshot_id": "d", "matches": [{"id": 4, "type": "Edit"}]}]}
    out, host = _run(SAVE_AS, script)
    assert out["ok"], out["summary"]
    assert [a["window_handle"] for tool, a in host.calls if tool == "ui_find"] == [6, 6, 9]


def test_the_save_as_item_is_looked_for_in_its_flyout_too():
    saved = {"ok": True, "content": "saved through the dialog"}
    script = {"window_wait": [{"ok": True, "window": {"window_handle": 5}}, {"ok": True, "window": {"window_handle": 9}}],
              "active_window_read": [{"ok": True, "text": "saved through the dialog"}], "file_read": [ABSENT, saved],
              "ui_find": [_menu("File"), {"ok": True, "matches": []}, _menu("Save as"), {"ok": True, "snapshot_id": "d", "matches": [{"id": 4, "type": "Edit"}]}]}
    out, host = _run(SAVE_AS, script)
    assert out["ok"], out["summary"]
    finds = [a for tool, a in host.calls if tool == "ui_find" and a.get("name") == "Save as"]
    assert finds == [{"window_handle": 5, "name": "Save as", "type": "MenuItem"}, {"name": "Save as", "type": "MenuItem"}]
    out, host = _run(SAVE_AS, {**script, "ui_find": [_menu("File"), {"ok": True, "matches": []}]})
    assert not out["ok"] and "did not open from the File menu" in out["summary"]


def test_a_dialog_without_its_name_box_is_closed_again():
    script = {"window_wait": [{"ok": True, "window": {"window_handle": 5}}, {"ok": True, "window": {"window_handle": 9}}],
              "active_window_read": [{"ok": True, "text": "saved through the dialog"}], "file_read": [ABSENT],
              "ui_find": [_menu("File"), _menu("Save as"), {"ok": True, "matches": [{"id": 1, "type": "ToolBar"}]}]}
    out, host = _run(SAVE_AS, script)
    assert not out["ok"] and "closed again" in out["summary"]
    assert [a for tool, a in host.calls if tool == "keyboard_hotkey"] == [{"keys": ["esc"], "target_title": "Save as"}]


def test_a_folder_is_opened_by_the_pc_and_its_explorer_window_seen():
    out, host = _run(FOLDER, {"window_wait": [{"ok": True, "window": {"title": "cap-reports", "process": "explorer"}}]})
    assert out["ok"] and host.calls[0] == ("file_open", {"path": f"{BENCH}\\cap-reports"})
    assert host.calls[1] == ("window_wait", {"process": "explorer", "title": "cap-reports", "timeout_ms": 8000})
    out, _ = _run(FOLDER, {"window_wait": [{"ok": False, "error": "HTTP 504: window_wait timed out"}]})
    assert not out["ok"] and "no Explorer window titled 'cap-reports'" in out["summary"]


def test_a_refused_step_keeps_the_hosts_reason_not_only_its_status():
    """10bg CAP2 run 1059: the runner says "HTTP 409" and keeps the host's detail in result.detail; the clause's
    summary said only "could not type into Notepad: HTTP 409", so nobody could tell which guard refused."""
    why = "text_insert refused: the foreground window is 'Calculator' (CalculatorApp.exe), not the requested target"
    run = dc._Run(Host({"text_insert": [{"ok": False, "error": "HTTP 409", "result": {"detail": why}}]}))
    ok, _, err = asyncio.run(run.call("text_insert", {"text": "x"}))
    assert not ok and err.startswith("HTTP 409: ") and "foreground window is 'Calculator'" in err
    assert run.steps[-1]["error"] == err
    assert dc._reply_error({"ok": False, "error": "HTTP 504: window_wait timed out"}, None) == "HTTP 504: window_wait timed out"
    assert dc._reply_error({"ok": False, "result": {"detail": "no window"}}, None) == "no window"
    assert dc._reply_error({"ok": False}, None) == "failed"
    assert dc._reply_error({"ok": False, "error": "HTTP 409"}, {"error": "contradicted"}) == "contradicted"
