"""Unit tests for learned_skills: compilation of a verified trace into a parameterised, replayable skill."""
import os
import re
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "openfist-service"))
import learned_skills as L  # noqa: E402


@pytest.fixture(autouse=True)
def temp_db(monkeypatch):
    d = tempfile.mkdtemp()
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(Path(d) / "skills.db"))
    L.ensure_tables()
    yield


def _ok(tool, args, result=None):
    return {"action": "run_tool", "tool": tool, "args": args, "tool_result": {"ok": True, "result": result or {"ok": True}}}


NOTEPAD_TRACE = [
    {"action": "semantic_plan"},
    _ok("app_launch", {"app_id": "notepad"}),
    _ok("ui_tree", {}),
    _ok("ui_set_value", {"id": 2, "text": "hello world"}, {"ok": True, "element": {"id": 2, "type": "Document", "name": "Text Editor"}}),
    _ok("ui_tree", {}),
]


def test_compile_slots_text_but_not_app():
    sk = L.compile_skill("open notepad and type exactly: hello world", NOTEPAD_TRACE, "desktop_control", "r1")
    assert sk["goal_template"] == "open notepad and type exactly: {{text_1}}"
    assert [s["tool"] for s in sk["steps"]] == ["app_launch", "ui_find", "ui_set_value"]
    assert sk["steps"][2]["args"] == {"id": "{{ui_target_id}}", "text": "{{text_1}}"}
    assert sk["steps"][1]["capture"] == {"fields": {"ui_target_id": "matches.0.id"}}
    assert {pc["type"] for pc in sk["postconditions"]} == {"process_running", "window_text_contains"}


def test_regex_matches_same_shape_only():
    sk = L.compile_skill("open notepad and type exactly: hello world", NOTEPAD_TRACE)
    rx = re.compile(sk["goal_regex"], re.IGNORECASE)
    assert rx.match("Open Notepad and type exactly: something else.").group("text_1") == "something else"
    assert rx.match("open   notepad and type exactly: a b") is not None
    assert rx.match("open notepad and type: x") is None
    assert rx.match("open paint and type exactly: x") is None


def test_no_slot_when_value_is_a_substring_of_a_word():
    trace = [_ok("app_launch", {"app_id": "notepad"}), _ok("text_insert", {"text": "ban", "target_process": "notepad"})]
    sk = L.compile_skill("open notepad and write banana", trace)
    assert sk["slots"] == []              # "ban" must not be carved out of "banana"
    assert sk["steps"][1]["args"]["text"] == "ban"


def test_append_newline_kept_outside_slot():
    trace = [_ok("file_update", {"path": "C:\\b\\log.txt", "content": "line3\n", "mode": "append"})]
    sk = L.compile_skill("Append the line 'line3' to C:\\b\\log.txt without removing the existing lines", trace, "file_crud")
    assert sk["steps"][0]["args"]["content"] == "{{content_1}}\n"
    assert sk["steps"][0]["args"]["path"] == "{{path_1}}"
    m = re.compile(sk["goal_regex"], re.I).match("Append the line 'line9' to D:\\x\\y.txt without removing the existing lines")
    assert m.group("content_1") == "line9" and m.group("path_1") == "D:\\x\\y.txt"


def test_observation_only_runs_are_not_skills():
    assert L.compile_skill("look at the screen", [_ok("ui_tree", {}), _ok("screenshot", {})]) is None


def test_browser_session_is_captured_not_persisted():
    trace = [
        _ok("browser_session_open", {"browser": "http-fetch"}, {"ok": True, "session_id": "sess-9"}),
        _ok("browser_navigate", {"session_id": "sess-9", "url": "https://example.com"}),
        _ok("browser_extract", {"session_id": "sess-9"}),
    ]
    sk = L.compile_skill("Open https://example.com in a browser session and tell me the exact page title", trace, "information_lookup")
    assert sk["steps"][0]["capture"] == {"session_id": "browser_session_id"}
    assert sk["steps"][1]["args"] == {"session_id": "{{browser_session_id}}", "url": "{{url_1}}"}
    assert "sess-9" not in str(sk)


def test_save_match_render_and_reliability():
    sk = L.learn_from_run("open notepad and type exactly: hello world", NOTEPAD_TRACE, "desktop_control", "r1")
    m = L.match_skill("open notepad and type exactly: replayed text")
    assert m and m["slot_values"] == {"text_1": "replayed text"}
    wf = L.render_workflow(m)
    assert wf["workflow"] == f"learned.{sk['id']}"
    assert wf["steps"][2]["args"]["text"] == "replayed text"
    assert wf["postconditions"][1] == {"type": "window_text_contains", "text": "replayed text"}
    probes = [s["tool"] for s in wf["steps"][3:]]
    assert probes == ["process_list", "ui_tree", "active_window_read"]
    # reliability gates reuse; three straight failures disable; re-enable forgives
    for _ in range(3):
        L.record_outcome(sk["id"], False, "x")
    assert L.get_skill(sk["id"])["enabled"] == 0
    assert L.match_skill("open notepad and type exactly: again") is None
    L.set_enabled(sk["id"], True)
    assert L.match_skill("open notepad and type exactly: again") is not None


def test_relearning_same_shape_updates_in_place():
    def trace_for(text):
        return [_ok("app_launch", {"app_id": "notepad"}), _ok("text_insert", {"text": text, "target_process": "notepad"})]
    a = L.learn_from_run("open notepad and type exactly: one", trace_for("one"))
    b = L.learn_from_run("open notepad and type exactly: two", trace_for("two"))
    assert a["id"] == b["id"] and len(L.list_skills()) == 1


def test_evaluate_postconditions():
    pcs = [{"type": "process_running", "name": "paint"}, {"type": "window_text_contains", "text": "Hi There"},
           {"type": "file_contains", "path": "x", "text": "abc"}]
    ctx = {"pc_0": {"processes": [{"name": "mspaint.exe"}]},
           "pc_ui_tree": {"nodes": [{"name": "Text Editor", "value": "well hi there friend"}]},
           "pc_2": {"content": "xxabcxx"}}
    res = L.evaluate_postconditions(pcs, ctx)
    assert [r["ok"] for r in res] == [True, True, True]
    res = L.evaluate_postconditions(pcs, {"pc_0": {"processes": []}, "pc_2": {}})
    assert [r["ok"] for r in res] == [False, False, False]


# --------------------------------------------------------------------------- persisted tool reliability
def test_tool_stats_survive_a_restart(tmp_path, monkeypatch):
    """Phase 3 leftover: reliability/duration are written to SQLite and reloaded into the counters."""
    import importlib.util
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(tmp_path / "stats.db"))
    monkeypatch.setenv("OPENFIST_TOOL_STATS_FLUSH_EVERY", "1")
    spec = importlib.util.spec_from_file_location("of_stats_a", Path(__file__).resolve().parent.parent / "openfist-service" / "openfist_main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.ensure_memory_db()
    for _ in range(3):
        mod.record_tool_outcome("app_launch", True, 120.0)
    mod.record_tool_outcome("app_launch", False, 900.0)
    mod.record_tool_outcome("ui_tree", True, 40.0)

    stats = mod.load_tool_stats()
    assert stats["app_launch"]["successes"] == 3 and stats["app_launch"]["failures"] == 1
    assert stats["app_launch"]["reliability"] == 0.75
    assert stats["ui_tree"]["reliability"] == 1.0

    # a "restart": a fresh module instance sees the same numbers after warming from the DB
    spec2 = importlib.util.spec_from_file_location("of_stats_b", Path(__file__).resolve().parent.parent / "openfist-service" / "openfist_main.py")
    mod2 = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(mod2)
    assert mod2.get_tool_reliability("app_launch") == 1.0        # blind before warming
    assert mod2.warm_tool_stats_from_db() == 2
    assert mod2.get_tool_reliability("app_launch") == 0.75


# --------------------------------------------------------------------------- 11ce.4: a run that skipped part of the goal teaches nothing
TWO_FILES_GOAL = "Create a folder D:\\x\\project with two files inside it: a.txt containing 'alpha' and b.txt containing 'beta'"


def test_goal_artifacts_are_the_file_names_and_quoted_literals():
    assert L.goal_artifacts(TWO_FILES_GOAL) == ["a.txt", "b.txt", "alpha", "beta"]
    assert L.goal_artifacts("Append the line 'line3' to C:\\b\\log.txt") == ["line3"]      # a path is one argument, not an artifact
    assert L.goal_artifacts("Visit https://example.com/x.html and tell me the title") == []
    assert L.goal_artifacts("open notepad and type exactly: hello world") == []


def test_the_incident_run_is_not_learned():
    """Skill #3 on desk-pc: one file_create(path=<folder>, content='beta') for a two-file goal, learned because its own
    postcondition held. The goal named a.txt, b.txt, 'alpha' and 'beta'; the step never mentioned 'alpha'."""
    bad = [_ok("file_create", {"path": "D:\\x\\project", "file1": "a.txt", "content": "beta", "file2": "b.txt"}, {"ok": True, "path": "D:\\x\\project", "bytes": 4})]
    assert L.missing_goal_artifacts(TWO_FILES_GOAL, [{"tool": "file_create", "args": bad[0]["args"]}]) == ["alpha"]
    assert L.compile_skill(TWO_FILES_GOAL, bad, "file_crud", "r1") is None
    good = [_ok("folder_create", {"path": "D:\\x\\project"}, {"ok": True, "path": "D:\\x\\project"}),
            _ok("file_create", {"path": "D:\\x\\project\\a.txt", "content": "alpha"}, {"ok": True, "path": "D:\\x\\project\\a.txt", "bytes": 5}),
            _ok("file_create", {"path": "D:\\x\\project\\b.txt", "content": "beta"}, {"ok": True, "path": "D:\\x\\project\\b.txt", "bytes": 4})]
    sk = L.compile_skill(TWO_FILES_GOAL, good, "file_crud", "r2")
    assert sk is not None and [s["tool"] for s in sk["steps"]] == ["folder_create", "file_create", "file_create"]


# --------------------------------------------------------------------------- 11dm.2: a skill that would not be learned today is not used
def _stored(goal, steps):
    return L.save_skill({"name": "old", "task_class": "general", "goal_template": goal, "goal_regex": "^" + re.escape(goal) + "$",
                         "example_goal": goal, "slots": [], "steps": steps, "postconditions": [], "source_run_id": "2-sept"})


def test_the_bench_hijackers_are_retired_not_replayed():
    """desk-pc, 21 Oct: four skills learned on 2 Sept under older rules answered the bench's goals with part of the work."""
    paint = _stored("Open Paint, then close it again", [{"tool": "app_launch", "args": {"app_id": "mspaint", "args": []}}])
    banana = _stored("Open a text editor and write the word banana. Actually, use Notepad specifically, not WordPad.",
                     [{"tool": "app_launch", "args": {"app_id": "notepad", "args": []}}])
    title = _stored("Open https://example.com in a browser session and tell me the exact page title",
                    [{"tool": "browser_open", "args": {"url": "https://example.com", "session_id": "{{browser_session_id}}"}},
                     {"tool": "browser_session_open", "args": {"url": "https://example.com"}, "capture": {"session_id": "browser_session_id"}},
                     {"tool": "browser_extract", "args": {"selector": "title", "session_id": "{{browser_session_id}}"}}])
    fonts = _stored("how many fonts are installed on this pc",
                    [{"tool": "run_script", "args": {"language": "powershell", "script": "Get-ChildItem C:\\Windows\\Fonts | Measure-Object"}}])
    assert L.match_skill("Open Paint, then close it again") is None
    assert L.match_skill("Open a text editor and write the word banana. Actually, use Notepad specifically, not WordPad.") is None
    assert L.match_skill("Open https://example.com in a browser session and tell me the exact page title") is None
    assert L.match_skill("how many fonts are installed on this pc")["skill"]["id"] == fonts
    rows = {s["id"]: s for s in L.list_skills()}
    assert not rows[paint]["enabled"] and rows[paint]["last_error"] == "retired: the goal closes something and the steps never do"
    assert not rows[banana]["enabled"] and rows[banana]["last_error"] == "retired: the goal writes text and the steps never do"
    assert not rows[title]["enabled"] and rows[title]["last_error"] == "retired: a step that is no longer learned: browser_open"
    assert rows[fonts]["enabled"]
    assert L.fuzzy_candidates("open paint then close it again please") == []


def test_a_good_skill_with_slots_is_judged_on_its_own_demonstration():
    """The stored steps say {{content_1}}; the gap check fills the slots with their examples before looking for 'line3'."""
    trace = [_ok("file_update", {"path": "C:\\b\\log.txt", "content": "line3\n", "mode": "append"})]
    sk = L.learn_from_run("Append the line 'line3' to C:\\b\\log.txt without removing the existing lines", trace, "file_crud")
    assert sk and L.skill_gap(L.get_skill(sk["id"])) == ""
    m = L.match_skill("Append the line 'line9' to D:\\x\\y.txt without removing the existing lines")
    assert m and m["slot_values"] == {"content_1": "line9", "path_1": "D:\\x\\y.txt"}


def test_a_run_that_writes_nothing_does_not_teach_a_writing_goal():
    assert L.compile_skill("open notepad and write banana", [_ok("app_launch", {"app_id": "notepad"})]) is None
    assert L.uncovered_goal_part("open notepad and write banana", [{"tool": "app_launch"}, {"tool": "text_insert"}]) == ""
