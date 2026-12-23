"""10bg CAP1 (REQUIREMENTS 11ge.4): a bench that can fail.

The night's bench passed every task on every night since 12-10 and none of its tasks drives an app, a window or the
browser. CAP1 adds desktop tasks with postconditions read by code from the machine (a UIA element's text, a window's
title, the words inside an Office file), and a guard that keeps the bench off the PC while the owner is at it.
Everything here runs on fakes: no host agent, no desktop.
"""
from __future__ import annotations

import fnmatch
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts" / "bench"))
sys.path.insert(0, str(REPO / "openfist-service"))

import run_bench as RB  # noqa: E402
import task_gen  # noqa: E402

TASKS = json.loads((REPO / "scripts" / "bench" / "tasks.json").read_text(encoding="utf-8"))["tasks"]
CAP1 = {"desktop.save_as_dialog", "desktop.calculator_compute", "desktop.two_apps_handoff", "desktop.explorer_open_folder",
        "desktop.word_document", "desktop.excel_total", "desktop.open_sheet_total", "desktop.open_sheet_add_row", "desktop.open_deck_add_slide",
        "browser.click_link"}


# ----------------------------------------------------------------------------- the tasks
def test_the_capability_tasks_are_in_the_suite_and_cover_what_11ge_names():
    by_id = {t["id"]: t for t in TASKS}
    assert CAP1 <= set(by_id)
    classes = {by_id[i]["class"] for i in CAP1}
    # several apps in one task, the browser, Explorer, Office files, a UWP app (11ge.4)
    assert {"multi_app", "browser", "explorer", "office", "uwp", "desktop_control"} <= classes
    for i in CAP1:
        assert task_gen.validate_task(by_id[i]) == [], (i, task_gen.validate_task(by_id[i]))
        assert task_gen.harmless_problems(by_id[i]) == [], i


def test_the_night_never_runs_them_and_the_owners_full_bench_does():
    """D3R and the night's rules unchanged: the hands-off sets pick none of them; the full bench he starts picks all."""
    import reliability as R
    for i in CAP1:
        assert not any(fnmatch.fnmatch(i, g) for g in R.BENCH_HANDS_OFF), i
        assert any(fnmatch.fnmatch(i, g) for g in R.BENCH_FULL), i


def test_every_capability_check_is_read_by_code_never_by_a_model():
    for t in TASKS:
        if t["id"] in CAP1:
            for c in t["checks"]:
                assert c["type"] in task_gen.CHECK_VOCAB
                assert c["type"] not in ("final_response_min_length",), t["id"]     # a long reply proves nothing


def test_a_window_rule_must_name_a_process_and_a_title():
    t = {"id": "t", "class": "explorer", "goal": "Show me the folder {bench_dir}\\x in File Explorer",
         "checks": [{"type": "window_title_contains", "process": "explorer", "text": "x"}]}
    assert any("close_windows" in p for p in task_gen.validate_task(t))                  # opened, never closed
    t["teardown"] = {"close_windows": [{"process": "explorer", "title_contains": ""}]}
    assert any("needs a process and a title_contains" in p for p in task_gen.validate_task(t))
    t["teardown"] = {"close_windows": [{"process": "explorer", "title_contains": "x"}]}
    assert task_gen.validate_task(t) == []


def test_a_spreadsheet_written_before_a_task_stays_in_the_bench_folder():
    t = {"id": "t", "class": "office", "goal": "Read {bench_dir}\\b.xlsx", "checks": [{"type": "final_response_matches", "pattern": "1"}],
         "pre": [{"type": "write_xlsx", "path": "C:\\Users\\someone\\b.xlsx", "rows": [[1]]}]}
    assert any("pre.write_xlsx path is not under" in p for p in task_gen.harmless_problems(t))


# ----------------------------------------------------------------------------- Office files
def _docx(paragraphs_runs):
    body = "".join("<w:p>" + "".join(f"<w:r><w:t xml:space=\"preserve\">{r}</w:t></w:r>" for r in runs) + "</w:p>"
                   for runs in paragraphs_runs)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", '<w:document xmlns:w="w"><w:body>' + body + "</w:body></w:document>")
    return buf.getvalue()


def test_office_text_joins_a_words_runs_and_keeps_paragraphs_apart(tmp_path):
    p = tmp_path / "m.docx"
    p.write_bytes(_docx([["Team ", "min", "utes"], ["budget approved", " for March &amp; April"]]))
    text = RB.office_text(p)
    assert "Team minutes" in text and "budget approved for March & April" in text
    assert "minutesbudget" not in text                                   # two paragraphs are not one word
    assert RB.office_text(tmp_path / "missing.docx") == ""
    (tmp_path / "bad.docx").write_text("not a zip")
    assert RB.office_text(tmp_path / "bad.docx") == ""


def test_the_benchs_spreadsheet_is_one_openfists_own_reader_reads(tmp_path):
    """The excel task is fair only if the file the bench writes is a real .xlsx: OpenFist's office_read reads it."""
    p = tmp_path / "budget.xlsx"
    p.write_bytes(RB.xlsx_minimal([["Item", "Amount"], ["Paint", 120.5], ["Brushes & co", 79.25], ["Ladder", 300]]))
    assert "120.5" in RB.office_text(p) and "Brushes & co" in RB.office_text(p)
    assert "120.579.25" not in RB.office_text(p)                         # cells stay apart
    sys.path.insert(0, str(REPO / "host-control-agent"))
    import office_files
    text = office_files.read_office(p)["text"]
    assert "Amount" in text and "120.5" in text and "300" in text and "Brushes & co" in text


def test_office_check_and_xlsx_pre_step(tmp_path, monkeypatch):
    RB.run_pre({"type": "write_xlsx", "path": "{bench_dir}\\b.xlsx".replace("\\", "/"), "rows": [["A", 1]]}, tmp_path)
    assert (tmp_path / "b.xlsx").exists()
    with pytest.raises(SystemExit):
        RB.run_pre({"type": "write_xlsx", "path": str(tmp_path.parent / "elsewhere.xlsx"), "rows": []}, tmp_path)
    (tmp_path / "m.docx").write_bytes(_docx([["Team minutes"]]))
    ok, detail = RB.run_check({"type": "office_text_contains", "path": "{bench_dir}/m.docx", "text": "team  MINUTES"}, tmp_path, {})
    assert ok, detail
    ok, detail = RB.run_check({"type": "office_text_contains", "path": "{bench_dir}/none.docx", "text": "x"}, tmp_path, {})
    assert not ok and "missing" in detail


# ----------------------------------------------------------------------------- windows and UIA
WINDOWS = [{"pid": 1, "process": "explorer", "title": "Documents - File Explorer", "window_handle": 10},
           {"pid": 1, "process": "explorer", "title": "cap-reports - File Explorer", "window_handle": 11},
           {"pid": 2, "process": "ApplicationFrameHost", "title": "Calculator", "window_handle": 12},
           {"pid": 3, "process": "chrome", "title": "Graphing Calculator - Chrome", "window_handle": 13}]


def _fake_host(calls, ui_matches):
    def host_tool(tool, args=None, timeout=30.0):
        calls.append((tool, dict(args or {})))
        if tool == "window_list":
            return {"ok": True, "result": {"ok": True, "windows": WINDOWS}}
        if tool == "ui_find":
            n = ui_matches.get((args.get("window_handle"), args.get("name")), 0)
            return {"ok": True, "result": {"ok": True, "matches": [{}] * n, "match_count": n}}
        if tool == "owner_presence":
            return {"ok": True, "result": {"ok": True, "level": "away", "idle_seconds": 900}}
        return {"ok": True, "result": {}}
    return host_tool


def test_ui_text_reads_the_exact_window_first(monkeypatch):
    calls = []
    monkeypatch.setattr(RB, "host_tool", _fake_host(calls, {(12, "7,006,652"): 1}))
    ok, detail = RB.run_check({"type": "ui_text_contains", "window_title": "Calculator", "any": ["7006652", "7,006,652"]}, Path("."), {})
    assert ok, detail
    assert all(a.get("window_handle") == 12 for t, a in calls if t == "ui_find")        # not the browser tab named Calculator
    calls.clear()
    monkeypatch.setattr(RB, "host_tool", _fake_host(calls, {}))
    ok, detail = RB.run_check({"type": "ui_text_contains", "window_title": "Calculator", "text": "1"}, Path("."), {})
    assert not ok and "none of" in detail
    ok, detail = RB.run_check({"type": "ui_text_contains", "window_title": "Paint", "text": "1"}, Path("."), {})
    assert not ok and "no window titled" in detail


def test_window_title_check_by_process(monkeypatch):
    monkeypatch.setattr(RB, "host_tool", _fake_host([], {}))
    assert RB.run_check({"type": "window_title_contains", "process": "explorer", "text": "cap-reports"}, Path("."), {})[0]
    assert not RB.run_check({"type": "window_title_contains", "process": "explorer", "text": "Calculator"}, Path("."), {})[0]


def test_only_new_windows_that_match_are_closed_and_never_by_a_kill():
    closed = []
    done = RB.close_new_windows({10, 12, 13}, [{"process": "explorer", "title_contains": "cap-reports"}], rows=WINDOWS,
                                close=lambda h: closed.append(h) or True)
    assert closed == [11] and done == ["explorer:cap-reports - File Explorer"]
    closed.clear()
    RB.close_new_windows({10, 11, 12, 13}, [{"process": "explorer", "title_contains": "cap-reports"}], rows=WINDOWS,
                         close=lambda h: closed.append(h) or True)
    assert closed == []                                                   # his own window of that name was there before
    assert "explorer" not in RB.BENCH_APPS                                # his shell is never on the kill list


# ----------------------------------------------------------------------------- never at the PC while he is
@pytest.mark.parametrize("presence,quiet,stop", [
    ({"level": "away", "idle_seconds": 600}, None, False),
    ({"level": "present", "idle_seconds": 4}, None, True),                # first task: he must be away
    ({"level": "playing", "idle_seconds": 9000}, None, True),
    ({"level": "playing", "idle_seconds": 9000}, 30.0, True),
    ({}, None, True),                                                     # unknown is not away
    ({}, 30.0, True),
    ({"level": "present", "idle_seconds": 31}, 30.0, False),              # the input was the bench's own task
    ({"level": "present", "idle_seconds": 5}, 30.0, True),                # input after the bench went quiet: his
    ({"level": "present"}, 30.0, True),                                   # no idle figure: go by the level
    ({"level": "away"}, 30.0, False),
])
def test_owner_back(presence, quiet, stop):
    assert bool(RB.owner_back(presence, quiet)) is stop


def test_away_only_stops_the_suite_before_the_agent_is_asked(monkeypatch):
    asked = []
    monkeypatch.setattr(RB, "owner_presence", lambda: {"level": "present", "idle_seconds": 2})
    monkeypatch.setattr(RB, "run_agent", lambda *a, **k: asked.append(a) or ({}, 0.0, False))
    monkeypatch.setattr(RB, "_tasklist", lambda: {})
    monkeypatch.setattr(RB, "BENCH_DIR", Path("unused"))
    report = RB.run_suite([{"id": "desktop.x", "class": "desktop_control", "goal": "Open Notepad", "checks": []}], 2, 10, "t", away_only=True)
    assert asked == [] and report["results"] == [] and "at the PC" in report["stopped"]
    assert "Stopped early" in RB.summarize(report)


def test_the_harness_takes_the_flag_and_refuses_to_start_without_him_away():
    src = (REPO / "scripts" / "bench" / "run_bench.py").read_text(encoding="utf-8")
    assert 'ap.add_argument("--away-only"' in src
    main = src[src.index("def main()"):]
    assert main.index("owner_here(owner_presence(), args.quiet_since") < main.index("report = run_suite(")


# ----------------------------------------------------------------------------- the stdlib shim takes what its callers pass
def test_every_httpx_call_in_the_harness_uses_arguments_the_shim_accepts():
    """Found by the CAP1 baseline: typing_guard_active() passed headers= to a shim .get() that had none; the TypeError
    was swallowed and the typing guard read as off, so the bench refused every desktop run while an editor was open.
    The class: a keyword the shim does not take. Every call site is checked against the shim's own signature."""
    import ast
    import inspect
    tree = ast.parse((REPO / "scripts" / "bench" / "run_bench.py").read_text(encoding="utf-8"))
    accepted = {name: set(inspect.signature(getattr(RB._http, name)).parameters) for name in ("get", "post")}
    seen = 0
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "httpx" and node.func.attr in accepted):
            seen += 1
            kws = {k.arg for k in node.keywords if k.arg}
            assert kws <= accepted[node.func.attr], (node.lineno, kws - accepted[node.func.attr])
    assert seen >= 6


def test_the_typing_guard_is_read_with_the_key(monkeypatch):
    got = {}

    def fake_do(method, url, payload=None, headers=None, timeout=30.0):
        got["headers"] = headers
        return RB._Resp(200, b'{"capability_status": {"typing_guard": "launched"}}')
    monkeypatch.setattr(RB._http, "_do", staticmethod(fake_do))
    monkeypatch.setattr(RB, "HOST_KEY", "k")
    assert RB.typing_guard_active() is True and got["headers"] == {"X-Openfist-Api-Key": "k"}


def test_a_delegated_steps_own_host_calls_count_only_when_the_host_did_them():
    """Runs 1637 and 1638 made the new document inside `__clauses__` and were marked as never having done it."""
    def scored(inner, action="run_tool"):
        trace = [{"action": action, "tool": "clauses", "tool_result": {"ok": True, "steps": inner}}]
        return RB.run_check({"type": "trace_contains_tool", "tool": "editor_new_document"}, Path("."), {"trace": trace})[0]
    assert scored([{"tool": "app_launch", "ok": True}, {"tool": "editor_new_document", "ok": True}])
    assert not scored([{"tool": "editor_new_document", "ok": False, "error": "HTTP 409"}]), "refused is not done"
    assert not scored([{"tool": "editor_new_document"}]) and not scored(None) and not scored(["editor_new_document"])
    assert not scored([{"tool": "editor_new_document", "ok": True}], action="host_fast_path"), "a plan is not a call"
    assert RB.trace_tools([{"tool": "app_launch", "action": "run_tool"}, "x", {"action": "verify"}]) == ["app_launch", ""]


@pytest.mark.parametrize("before,looks,want,slept", [
    ({5: "excel"}, [{5: "excel"}], ["excel"], 0),                       # his since before the bench: never waited for
    ({}, [{9: "excel"}, {9: "excel"}, {}], [], 2),                      # the test before, closing
    ({}, [{9: "excel"}], ["excel"], 3),                                 # still open after the wait: treated as his
    ({7: "notepad"}, [{7: "notepad"}], [], 0),
])
def test_a_program_the_test_before_is_closing_is_waited_for_his_is_not(monkeypatch, before, looks, want, slept):
    """2026-12-22: desktop.open_sheet_add_row was skipped twice because Excel had not finished closing."""
    looks, clock = list(looks), [0.0]
    monkeypatch.setattr(RB, "_tasklist", lambda: looks.pop(0) if len(looks) > 1 else looks[0])
    monkeypatch.setattr(RB.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(RB.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    assert RB.still_open(["excel"], before, wait_s=3.0) == want and clock[0] == slept


# ----------------------------------------------------------------------------- one fault never ends the suite (2026-12-23)
class _Ledger:
    def begin(self, *a, **k):
        return {}

    def end(self, *a, **k):
        return []


def _suite(monkeypatch, tmp_path, tasks):
    asked = []
    monkeypatch.setattr(RB, "run_agent", lambda goal, *a, **k: asked.append(goal) or ({"final_response": "42", "trace": []}, 0.1, False))
    monkeypatch.setattr(RB, "fetch_usage", lambda run_id: {})
    monkeypatch.setattr(RB, "_tasklist", lambda: {})
    monkeypatch.setattr(RB, "window_rows", lambda: [])
    monkeypatch.setattr(RB, "BENCH_DIR", tmp_path)
    monkeypatch.setattr(RB.leftovers, "Ledger", _Ledger)
    monkeypatch.setattr(RB.leftovers, "sweep", lambda: [])
    monkeypatch.setattr(RB.time, "sleep", lambda s: None)
    return RB.run_suite(tasks, 1, 10, "t"), asked


def _refuse(*a, **k):
    raise RuntimeError("HTTP 409: Excel is busy")


def test_a_check_or_a_setup_the_host_refuses_fails_its_row_and_the_next_task_runs(monkeypatch, tmp_path):
    monkeypatch.setattr(RB, "host_tool", _refuse)
    answer = [{"type": "final_response_matches", "pattern": "42"}]
    report, asked = _suite(monkeypatch, tmp_path, [
        {"id": "a.check", "class": "office", "goal": "one", "checks": [{"type": "open_document_contains", "document": "b.pptx", "text": "x"}]},
        {"id": "b.setup", "class": "office", "goal": "two", "checks": answer, "pre": [{"type": "write_pptx", "path": "{bench_dir}\\d.pptx"}]},
        {"id": "c.fine", "class": "office", "goal": "three", "checks": answer}])
    assert [(r["task"], r["passed"]) for r in report["results"]] == [("a.check", False), ("b.setup", False), ("c.fine", True)]
    assert asked == ["one", "three"], "a goal whose setup failed is not asked"
    assert "Excel is busy" in report["results"][0]["checks"][0]["detail"] and report["results"][1]["status"] == "setup_failed"


def test_the_suite_reaches_checks_and_setup_only_through_the_doors_that_catch():
    src = (REPO / "scripts" / "bench" / "run_bench.py").read_text(encoding="utf-8")
    suite = src[src.index("def run_suite("):src.index("def summarize(")]
    assert "run_check(" not in suite and "run_pre(" not in suite and "close_new_windows(" not in suite


def test_a_window_that_drops_the_close_message_is_asked_again_and_one_that_stays_is_said(monkeypatch):
    monkeypatch.setattr(RB.time, "sleep", lambda s: None)
    row, sent = {"window_handle": 7, "process": "excel.exe", "title": "benchopen.xlsx - Excel"}, []
    rules = [{"process": "excel", "title_contains": "benchopen"}]
    monkeypatch.setattr(RB, "_post_close", lambda hwnd: sent.append(hwnd) or True)
    monkeypatch.setattr(RB, "window_rows", lambda: [row] if len(sent) < 3 else [])
    assert RB.close_until_gone(set(), rules, wait_s=30) == (["excel:benchopen.xlsx - Excel"], []) and sent == [7, 7, 7]
    monkeypatch.setattr(RB, "window_rows", lambda: [row])
    assert RB.close_until_gone(set(), rules, wait_s=0)[1] == ["excel:benchopen.xlsx - Excel"]
    assert RB.close_until_gone({7}, rules, wait_s=0) == ([], []), "a window that was there before is his"
