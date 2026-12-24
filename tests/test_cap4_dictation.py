"""10bg CAP4 N3b: the words he dictates choose nothing (the night of 12-24, runs 2032-2033: "type exactly: nothing in the
ledger balances before June" was answered with the activity ledger)."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))

import desktop_clauses as dc  # noqa: E402
import dictation  # noqa: E402
import ledger  # noqa: E402
import openfist_main as m  # noqa: E402

P = dictation.PLACEHOLDER
TOOLS = {"app_launch", "window_wait", "window_focus", "text_insert", "active_window_read", "editor_new_document", "window_list",
         "file_read", "file_search", "file_fetch", "run_script", "ui_find", "ui_click", "ui_set_value", "ui_menu_select",
         "keyboard_hotkey", "file_list", "office_read"}


def blank(goal):
    return dictation.blank(goal, m.resolve_app_alias)


def route(goal):
    """What run_agent's ports do with the goal: the regex routes, then the clauses, on the blanked goal."""
    said = blank(goal)
    asked = said.goal if said else goal
    wf = m.compile_host_fast_path_workflow(asked, host_tools_set=set(TOOLS), capability_preflight={"blocked": False}, host_platform="windows")
    if wf is None or dc.uncovered(wf, asked, m.resolve_app_alias):
        wf = dc.compile_goal(asked, set(TOOLS), m.resolve_app_alias, "windows")
    return said.fill(wf) if said else wf


HIS_WORDS = [
    "nothing in the accounts ledger adds up", "what needs me today", "stop everything", "remind me to call Ann tomorrow at 9",
    "my shopping list is too long", "restart kitchen", "http://a.example/x is down again", "close notepad", "first this, then that; and so on.",
    "the sql course starts Monday", "which programs are running right now?", "brief me", "C:\\notes\\a.txt is the old one",
]


@pytest.mark.parametrize("words", HIS_WORDS)
@pytest.mark.parametrize("ask", ["Open notepad and type exactly: {}", "Launch Notepad, then type the following text exactly as written: {}",
                                 "open notepad and type \"{}\"",
                                 "In Notepad, write this line word for word: {}"])
def test_whatever_he_dictates_is_what_is_typed(ask, words):
    wf = route(ask.format(words))
    assert wf and wf["workflow"] in ("desktop.open_and_type", dc.WORKFLOW), wf and wf["workflow"]
    blob = [st["args"].get("text") for st in wf["steps"] if st["tool"] == "text_insert"]
    if not blob:
        blob = [op.get("words") for st in wf["steps"] for op in (st["args"].get("plan") or st["args"].get("clauses") or []) if op.get("kind") == "type"]
    assert blob == [words] and P not in str(wf)


@pytest.mark.parametrize("goal,text,asked", [
    ("In notepad, write this line word for word: a small key", "a small key", f'Open notepad and type "{P}"'),
    ("There is a document open in Notepad. Write this line, exactly as given: hi", "hi", f'There is a document open in Notepad. Write "{P}"'),
    ("type into Notepad: the ledger", "the ledger", f'Open Notepad and type "{P}"'),
    ("Open Notepad, type the line: a, b, then save it with Save As to C:\\x\\d.txt", "a, b", f'Open Notepad, type "{P}", then save it with Save As to C:\\x\\d.txt'),
    ("write 'the tray' in notepad", "the tray", f'Open notepad and type "{P}"'),
    ("In Notepad, type: a b, then save it to C:\\x\\d.txt", "a b", f'Open Notepad and type "{P}", then save it to C:\\x\\d.txt'),
    ("open notepad and type 'don't panic' then close it", "don't panic", f'open notepad and type "{P}" then close it'),
])
def test_the_command_is_kept_and_only_his_words_are_blanked(goal, text, asked):
    got = blank(goal)
    assert got and (got.text, got.goal) == (text, asked)


@pytest.mark.parametrize("goal", [
    "write this to notes.txt: hello", "Save this line to C:\\b\\n.txt, exactly as written: hello", "add to my shopping list: milk, eggs",
    "Write an announcement: we moved", "type hello into notepad", "open notepad and write a poem about the sea", "what needs me",
    "Open a text editor and type: banana. Actually, use Notepad", "put these two files together", "insert a row in the sheet: Lamp, 23.75",
    "Remind me at 9: call Ann", "",
])
def test_what_is_not_dictated_to_a_window_is_read_as_before(goal):
    assert blank(goal) is None


def test_the_routes_are_built_on_the_blanked_goal_and_filled_after():
    src = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    ports = src[src.index("_route_ports = _fast_path_stage.RoutePorts("):src.index("_route = await _fast_path_stage.route_workflow(")]
    import re
    raw = [ln.strip()[:60] for ln in ports.splitlines() if re.search(r"(?<!_)\bgoal\b(?! shape| shares)", ln.split("#")[0]) and "learned" not in ln]
    assert raw == [], "a lane that reads his dictated words as a command"
    assert "_dictated.fill(_route.workflow)" in src


@pytest.mark.parametrize("ask", ["show me the ledger", "ledger", "what's in your ledger today?", "what have you done today", "read me the ledger"])
def test_the_ledger_is_still_shown_when_asked_for(ask):
    assert ledger.parse_ledger_request(ask)["action"] == "ledger"


@pytest.mark.parametrize("ask", ["open notepad and write a poem about the ledger", "what is in C:\\books\\ledger.txt", "how many rows has ledger.csv",
                                 "add the ledger total to my notes"])
def test_a_sentence_with_the_word_in_it_is_not_a_request_for_the_ledger(ask):
    assert ledger.parse_ledger_request(ask) is None
