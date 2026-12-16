"""§11ag live finding (2026-09-10): the open_app skill launched Notepad, then `window_wait
(process="notepad")` handed back the Notepad++ window that was already open -- the process filter
is a substring match and Notepad++ came first. The exact process must win when it is present."""
from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
AGENT_PATH = REPO / "host-control-agent" / "host_control_main.py"


def _load_prefer_exact_process():
    src = AGENT_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_prefer_exact_process")
    ns = {"List": list, "Dict": dict, "Any": object}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(AGENT_PATH), "exec"), ns)
    return ns["_prefer_exact_process"]


def test_the_exact_process_wins_over_a_substring_match():
    pick = _prefer_exact_process = _load_prefer_exact_process()
    rows = [{"process": "notepad++", "title": "*new 1 - Notepad++", "pid": 1},
            {"process": "notepad", "title": "Untitled - Notepad", "pid": 2}]
    assert pick(rows, "notepad")["pid"] == 2
    assert pick(rows, "Notepad.exe")["pid"] == 2
    assert pick(rows, "notepad++")["pid"] == 1


def test_without_an_exact_match_the_first_row_still_wins():
    pick = _load_prefer_exact_process()
    rows = [{"process": "notepad++", "pid": 1}, {"process": "notepad2", "pid": 2}]
    assert pick(rows, "notepad")["pid"] == 1
    assert pick(rows, "")["pid"] == 1


def test_window_wait_uses_the_preference():
    src = AGENT_PATH.read_text(encoding="utf-8")
    fn = src[src.index("def handle_window_wait("):]
    fn = fn[:fn.index("\ndef ", 10)]
    # 10bg CAP2 C1: the pick that also never takes a lookalike for an app OpenFist launched (its own tests:
    # tests/test_cap2_launched_window.py) falls back to this preference for an app it did not launch
    assert "_launched_window_pick(rows, process_name)" in fn
    assert "matched = rows[0]" not in fn
    pick = src[src.index("def _launched_window_pick("):src.index("def handle_window_focus(")]
    assert "return _prefer_exact_process(rows, process_name)" in pick
