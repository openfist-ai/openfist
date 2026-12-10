"""PLAN 10at part 1 -- the 2026-12-05 evening bugs, from the run records (runs 560-570, task 28).

A  the /workspace file contract only when HIS request asks for a file (run 569, task 28, run 566);
B  "Done: <his own request>" + the run's report lines is an echo (run 567);
C  a long pasted note is material: ask what to do with it, act on nothing (runs 566, 567);
E  the planner's invented tool names map to the real tools (run_command x26, read_file x7, web_search ...);
G  training capture is on, so transcripts have a size limit: unverified ones go after KEEP_DAYS.
"""
from __future__ import annotations

import sqlite3
import sqlite_conn
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as mod  # noqa: E402
import deliverable  # noqa: E402
import distill  # noqa: E402
from conversation_context import material_question, pasted_material, response_echoes_goal  # noqa: E402

NOTE = ("The plan is in D:\\openfist:\n\n"
        "• PLAN.md, section 10as, \"What he asked to get back decides the road\", has the status table for this work.\n"
        "• REQUIREMENTS.md, section 11fo, has your words, what the run logs showed, the requirements, and the defaults.\n"
        "• The code is in openfist-service\\deliverable.py, with tests in tests\\test_deliverable.py.\n\n"
        "One gap: the timeout found in run 562 isn't written in either file yet, because I ran out of room before "
        "recording it. Write the report file when you can.\n\n"
        "• To confirm the fix, send the announcement sentence again. Then move the v1.0 tag the same way as before.")
FIX_REQUEST = ("In D:\\openfist, read PLAN.md section 10as and REQUIREMENTS.md section 11fo. Fix deliverable.py: raise "
               "WRITE_TIMEOUT to 600; catch asyncio.TimeoutError in run_step and return a plain reason. Don't commit.")
GENERAL = {"mappings": [{"criterion": "Provide a direct, verifiable response aligned to the user objective"}]}
NOTHING_MADE = [{"step": 1, "action": "respond", "response": "here is how"}]


# ------------------------------------------------------------------------------------------------ A
@pytest.mark.parametrize("goal", [
    "generate a song with minor notes", "make me a picture of a fox", "write a report on Q3",
    "produce a spreadsheet of the results", "compose a short melody", "render a diagram of the architecture",
    "Can you generate a song with minor notes and major resolve?", "make me a logo", "I need a spreadsheet of my expenses",
    "write a story and save it to a file", "No, I mean generate a picture of a lighthouse", "make a gif from clip.mp4",
])
def test_a_request_for_a_thing_asks_for_a_file(goal):
    assert deliverable.asks_for_file(goal), goal


@pytest.mark.parametrize("goal", [
    NOTE, FIX_REQUEST, "what is a picardy third?", "open notepad and type hello", "how do I write a song in a minor key?",
    "describe how you would build a report", "write a poem about rain", "write up an announcement for the channel",
    "Work on this by leveraging Claude: Resume implementation of the features. Listen in the plan.",
    "find the cheapest MacBook Pro", "do the thing",
])
def test_words_further_on_never_make_a_file_request(goal):
    assert not deliverable.asks_for_file(goal), goal


def test_the_workspace_contract_is_only_written_when_he_asked_for_a_file():
    for goal in (FIX_REQUEST, NOTE):
        outputs = mod.infer_required_outputs(goal, "artifact_generation")
        assert not any("/workspace" in o or "artifact" in o.lower() for o in outputs), (goal[:40], outputs)
        assert "/workspace" not in mod.infer_success_test(goal, "artifact_generation", [])
    assert any("/workspace" in o for o in mod.infer_required_outputs("generate a song", "artifact_generation"))


def test_a_pasted_note_or_a_fix_request_is_not_blocked_for_making_no_file():
    for goal in (NOTE, FIX_REQUEST):
        assert mod.check_required_artifacts(goal, [], NOTHING_MADE, GENERAL) == [], goal[:40]


def test_a_real_request_for_a_thing_is_still_blocked_without_one():
    assert mod.check_required_artifacts("make a chart of the results", [], NOTHING_MADE, GENERAL)


# ------------------------------------------------------------------------------------------------ B
def test_done_plus_the_request_plus_report_lines_is_an_echo():
    reply = "Done: " + NOTE + "\nActions: file_create (failed) → file_read (ok)\nEvidence: 6 successful tool result(s) recorded."
    assert response_echoes_goal(reply, NOTE)


def test_the_short_desktop_report_is_not_an_echo():
    reply = "Done: open notepad and type hi\nActions: app_launch (ok)\nObserved: opened: 'Untitled - Notepad'"
    assert not response_echoes_goal(reply, "open notepad and type hi")


def test_the_desktop_summary_never_restates_a_long_request():
    trace = [{"step": 1, "action": "run_tool", "tool": "app_launch", "tool_result": {"ok": True}}]
    long_goal = "open notepad then type the whole shopping list for the week and save it to my desktop as list.txt please"
    out = mod.render_desktop_summary(long_goal, trace, [{"ok": True}])
    assert long_goal not in out and out.startswith("Done.")
    assert not response_echoes_goal(out, long_goal)
    assert mod.render_desktop_summary("open notepad", trace, [{"ok": True}]).startswith("Done: open notepad")


# ------------------------------------------------------------------------------------------------ C
def test_a_long_paste_with_no_request_is_material():
    assert pasted_material(NOTE + "\n" + NOTE)
    assert "not acted on it" in material_question(NOTE)


@pytest.mark.parametrize("text", [
    "summarize this: " + NOTE + NOTE,
    "Can you turn this into a checklist? " + NOTE + NOTE,
    NOTE + NOTE + "\n\nsummarize it in three lines",
    NOTE + NOTE + "\n\nwhat should I do first?",
    NOTE[:300],
])
def test_a_paste_that_says_what_to_do_is_a_request(text):
    assert not pasted_material(text), text[:60]


# ------------------------------------------------------------------------------------------------ E
TOOLS = {"file_read", "file_create", "folder_list", "run_script", "browser_open"}


@pytest.mark.parametrize("name,args,real,expect", [
    ("read_file", {"file": "D:\\openfist\\PLAN.md"}, "file_read", {"path": "D:\\openfist\\PLAN.md"}),
    ("write_file", {"filename": "a.txt", "text": "hi"}, "file_create", {"path": "a.txt", "content": "hi"}),
    ("ls", {"directory": "D:\\openfist"}, "folder_list", {"path": "D:\\openfist"}),
    ("run_command", {"command": "dir D:\\openfist"}, "run_script", {"script": "dir D:\\openfist"}),
    ("git", {"command": "status"}, "run_script", {"script": "git status"}),
    ("python", {"code": "print(1)"}, "run_script", {"script": "print(1)", "language": "python"}),
])
def test_invented_tool_names_map_to_the_real_tool(name, args, real, expect):
    assert mod.resolve_pseudo_tool(name, args, TOOLS) == (real, expect)


def test_a_workspace_command_is_not_sent_to_the_host_shell():
    assert mod.resolve_pseudo_tool("run_command", {"command": "ls /workspace"}, TOOLS) is None


def test_real_names_are_left_alone():
    assert mod.resolve_pseudo_tool("file_read", {"path": "x"}, TOOLS) is None


def test_search_and_writing_inventions_are_recognised():
    assert mod.invented_search_query("web_search", {"query": "MacBook Pro M4 price"}) == "MacBook Pro M4 price"
    assert mod.invented_search_query("file_read", {"query": "x"}) == ""
    for name in ("generate_outline", "generate_announcement", "format_response", "text_analyze"):
        assert mod.invented_writing_tool(name), name
    assert not mod.invented_writing_tool("browser_open")


def test_the_loop_runs_the_web_lane_for_an_invented_search():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    at = src.index("_query = invented_search_query(tool_name, tool_args)")
    assert at < src.index("if tool_name.lower() not in host_tools_set:\n                        _closest"), \
        "the search mapping must run before the invalid-tool rejection"


# ------------------------------------------------------------------------------------------------ G
def _db(tmp_path):
    db = tmp_path / "t.db"
    with sqlite_conn.connect(db) as c:
        mod.ensure_llm_transcripts_table(c)
        c.execute("CREATE TABLE IF NOT EXISTS distill_verified(run_id TEXT PRIMARY KEY, source TEXT, at TEXT, note TEXT)")
        old = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - 40 * 86400))
        for rid, at in (("1", old), ("2", old), ("3", None)):
            if at:
                c.execute("INSERT INTO llm_transcripts(created_at, run_id, step, call_profile, model, messages, completion) "
                          "VALUES(?,?,0,'p','m','[]','x')", (at, rid))
            else:
                c.execute("INSERT INTO llm_transcripts(run_id, step, call_profile, model, messages, completion) "
                          "VALUES(?,0,'p','m','[]','x')", (rid,))
        c.execute("INSERT INTO distill_verified VALUES('2','test','now','')")
    return db


def test_old_unverified_transcripts_are_dropped_and_verified_ones_kept(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENFIST_LLM_TRANSCRIPT_KEEP_DAYS", raising=False)
    db = _db(tmp_path)
    assert distill.keep_days() == 30
    assert distill.prune_transcripts(db) == 1
    with sqlite_conn.connect(db) as c:
        assert sorted(r[0] for r in c.execute("SELECT run_id FROM llm_transcripts")) == ["2", "3"]
    assert distill.prune_transcripts(db) == 0
