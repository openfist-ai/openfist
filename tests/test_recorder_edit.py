"""11cq -- a taught skill is edited by phrase, never re-taught.

"show me the skill X" numbers the steps the way the save did; "in X, step 2 types <text>", "step 3 of X goes to
<url>", "step 4 of X presses ctrl+s" change one act; "drop step 2 from X" removes it with the find that aimed it;
rename / delete / enable / disable by name; "that skill" is the last one taught. The slots, the trigger phrase and
the postconditions are recompiled from the edited steps, so "X with <text>" keeps working after the edit. No host
call is made for any of it, and a replay of a taught skill has no confirm door (the owner's word, 11cg).
"""
import asyncio
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import learned_skills as LS  # noqa: E402
import recorder as R  # noqa: E402

from test_recorder import DEMO, _Host  # noqa: E402


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(tmp_path / "m.db"))
    LS.clear_all()
    return str(tmp_path / "m.db")


def _run(ports, goal):
    wf = R.compile_recorder(goal, set(R.RECORD_TOOLS))
    assert wf is not None, goal
    return asyncio.run(R.run_step(wf["steps"][0], wf, run_id="7", ports=ports))


def _teach(db, name="file a warranty claim", events=DEMO):
    ports = _Host(db, events)
    _run(ports, f"watch me {name}")
    out = _run(ports, "stop recording")
    assert out["ok"], out["summary"]
    return ports


# ----------------------------------------------------------------------------- the phrases
@pytest.mark.parametrize("goal,expected", [
    ("show me the skill warranty note", {"action": "show", "skill": "warranty note"}),
    ("What's in the skill warranty note?", {"action": "show", "skill": "warranty note"}),
    ("what does the skill warranty note do?", {"action": "show", "skill": "warranty note"}),
    ("walk me through the recording warranty note", {"action": "show", "skill": "warranty note"}),
    ("show me that skill", {"action": "show", "skill": "that skill"}),
    ("drop step 2 from warranty note", {"action": "drop", "skill": "warranty note", "step": 2}),
    ("in warranty note, remove step 3", {"action": "drop", "skill": "warranty note", "step": 3}),
    ("in the skill warranty note delete step 1", {"action": "drop", "skill": "warranty note", "step": 1}),
    ("remove step 2", {"action": "drop", "skill": "", "step": 2}),
    ("in warranty note, step 2 types Shark", {"action": "edit", "skill": "warranty note", "step": 2, "kind": "type", "value": "Shark"}),
    ("step 2 of warranty note should type \"Shark V15 -- lost suction\"", {"action": "edit", "skill": "warranty note", "step": 2, "kind": "type", "value": "Shark V15 -- lost suction"}),
    ("change step 2 of the skill warranty note to say hello.", {"action": "edit", "skill": "warranty note", "step": 2, "kind": "type", "value": "hello"}),
    ("step 5 of warranty note sets the field to shark.txt", {"action": "edit", "skill": "warranty note", "step": 5, "kind": "type", "value": "shark.txt"}),
    ("step 2 of check the board goes to https://example.com/board", {"action": "edit", "skill": "check the board", "step": 2, "kind": "url", "value": "https://example.com/board"}),
    ("in warranty note, step 3 presses ctrl+shift+s", {"action": "edit", "skill": "warranty note", "step": 3, "kind": "keys", "value": "ctrl+shift+s"}),
    ("rename the skill warranty note to file a claim", {"action": "rename_skill", "skill": "warranty note", "name": "file a claim"}),
    ("rename skill warranty note as claims", {"action": "rename_skill", "skill": "warranty note", "name": "claims"}),
    ("delete the skill warranty note", {"action": "delete_skill", "skill": "warranty note"}),
    ("forget the recording warranty note", {"action": "delete_skill", "skill": "warranty note"}),
    ("disable the skill warranty note", {"action": "toggle", "skill": "warranty note", "enabled": False}),
    ("turn on the skill warranty note", {"action": "toggle", "skill": "warranty note", "enabled": True}),
    # still the older phrases, and not the recorder's at all
    ("discard that recording", {"action": "discard"}),
    ("call that skill warranty claim", {"action": "rename", "name": "warranty claim"}),
    ("rename warranty.txt to claim.txt", None),                       # a file, not a skill
    ("delete the recording", {"action": "discard"}),
    ("forget that my desk is by the window", None),                    # owner memory, not a skill
    ("show me the downloads folder", None),
    ("step on it", None),
    ("call KITCHEN-PC kitchen", None),                               # an alias (11ck)
])
def test_the_editing_phrases(goal, expected):
    assert R.parse_request(goal) == expected


def test_editing_needs_no_host_tool():
    wf = R.compile_recorder("drop step 2 from warranty note", set())
    assert wf["inputs"]["action"] == "drop" and wf["terminal"] is True
    assert R.compile_recorder("show me the skill warranty note", set())["inputs"]["action"] == "show"


# ----------------------------------------------------------------------------- the step numbers
def test_the_owner_sees_one_number_per_act_and_a_find_belongs_to_the_act_it_aims():
    built = R.steps_from_events(DEMO)
    groups = R.visible_steps(built["steps"])
    lines = R.describe_steps(built["steps"], [])
    assert len(groups) == len(lines) == 6
    assert groups[3] == [3, 4] and built["steps"][3]["tool"] == "ui_find" and built["steps"][4]["tool"] == "ui_click"
    # a step describe_steps has no wording for still gets a line, so the numbers never drift
    odd = [{"tool": "app_launch", "args": {"app_id": "notepad"}}, {"tool": "some_new_tool", "args": {"x": 1}}]
    assert len(R.describe_steps(odd, [])) == 2 and R.describe_steps(odd, [])[1].startswith("some_new_tool")


# ----------------------------------------------------------------------------- the edits, end to end
def test_show_numbers_the_steps_the_way_the_save_did_and_says_how_to_change_it(db):
    ports = _teach(db)
    out = _run(ports, "show me the skill file a warranty claim")
    assert out["ok"] and out["public"]["steps"] == 6
    assert '"file a warranty claim" (6 step(s), taught by showing):' in out["summary"]
    assert "  1. open notepad" in out["summary"] and "  6. click 'Save' (Button)" in out["summary"]
    assert 'Change it: "in file a warranty claim, step 2 types <text>"' in out["summary"]
    assert ports.calls[-1][0] == "record_stop"                          # nothing asked of the host
    # "that skill" is the last one taught; a unique part of the name is enough; a miss lists what exists
    assert _run(ports, "show me that skill")["ok"]
    assert _run(ports, "what's in the skill warranty")["ok"]
    miss = _run(ports, "show me the skill parking permit")
    assert not miss["ok"] and 'I don\'t have a skill called "parking permit"' in miss["summary"] and '"file a warranty claim"' in miss["summary"]


def test_changing_what_a_step_types_recompiles_the_slots_and_the_trigger(db):
    ports = _teach(db)
    out = _run(ports, "in file a warranty claim, step 2 types Shark V15 -- lost suction")
    assert out["ok"], out["summary"]
    assert 'step 2 is now: type "Shark V15 -- lost suction"' in out["summary"]
    skill = LS.list_skills()[0]
    assert skill["slots"][0]["example"] == "Shark V15 -- lost suction" and skill["slots"][1]["example"] == "warranty.txt"
    assert skill["example_goal"] == "file a warranty claim with Shark V15 -- lost suction, warranty.txt"
    # the default changed, the override still works, the postcondition follows the slot
    assert LS.match_skill("file a warranty claim")["slot_values"]["text_1"] == "Shark V15 -- lost suction"
    assert LS.match_skill("file a warranty claim with Dyson, d.txt")["slot_values"] == {"text_1": "Dyson", "text_2": "d.txt"}
    assert {"type": "window_text_contains", "text": "{{text_1}}"} in skill["postconditions"]
    # a set field is a typing step too
    out = _run(ports, "step 5 of file a warranty claim sets the field to shark.txt")
    assert out["ok"] and LS.list_skills()[0]["slots"][1]["example"] == "shark.txt"
    # a click is not
    out = _run(ports, "step 6 of file a warranty claim types nope")
    assert not out["ok"] and "Step 6 is \"click 'Save' (Button)\" -- it doesn't type anything" in out["summary"]
    assert LS.list_skills()[0]["slots"][1]["example"] == "shark.txt"       # unchanged
    out = _run(ports, "step 9 of file a warranty claim types nope")
    assert not out["ok"] and "no step 9; it has 6 step(s)" in out["summary"]


def test_dropping_a_step_takes_its_find_with_it_and_a_slot_can_disappear(db):
    ports = _teach(db)
    before = LS.list_skills()[0]
    assert len(before["steps"]) == 9 and len(before["slots"]) == 2
    out = _run(ports, "drop step 5 from file a warranty claim")            # set 'File name:' to "warranty.txt"
    assert out["ok"] and "dropped step 5 (set 'File name:' (Edit) to \"warranty.txt\")" in out["summary"]
    after = LS.list_skills()[0]
    assert len(after["steps"]) == 7 and [s["tool"] for s in after["steps"]] == ["app_launch", "keyboard_type", "keyboard_hotkey", "ui_find", "ui_click", "ui_find", "ui_click"]
    assert [s["name"] for s in after["slots"]] == ["text_1"] and after["goal_template"] == "file a warranty claim with {{text_1}}"
    assert LS.match_skill("file a warranty claim with Shark")["slot_values"] == {"text_1": "Shark"}
    assert "5 step(s)" in out["summary"] and "  5. click 'Save' (Button)" in out["summary"]
    # the recording's summary follows the skill
    with R._conn(db) as conn:
        assert "warranty.txt" not in conn.execute("SELECT summary FROM recordings WHERE skill_id=?", (after["id"],)).fetchone()[0]


def test_keys_and_urls_change_too_and_the_last_step_cannot_be_dropped(db):
    ports = _teach(db)
    out = _run(ports, "in file a warranty claim, step 3 presses ctrl+shift+s")
    assert out["ok"] and "step 3 is now: press ctrl+shift+s" in out["summary"]
    assert [s for s in LS.list_skills()[0]["steps"] if s["tool"] == "keyboard_hotkey"][0]["args"]["keys"] == ["ctrl", "shift", "s"]
    out = _run(ports, "step 1 of file a warranty claim goes to https://example.com")
    assert not out["ok"] and "doesn't go to a page" in out["summary"]
    # the browser compile is covered in test_recorder; build the skill directly
    sid = LS.save_skill({"name": "check the board", "task_class": "recorded", "goal_template": "check the board", "goal_regex": "^check the board[.!]?$",
                         "example_goal": "check the board", "slots": [], "postconditions": [], "source_run_id": "",
                         "steps": [{"tool": "browser_session_open", "args": {}}, {"tool": "browser_navigate", "args": {"url": "https://example.com/a"}}]})
    assert sid
    out = _run(ports, "step 2 of check the board goes to https://example.com/board")
    assert out["ok"] and LS.get_skill(sid)["steps"][1]["args"]["url"] == "https://example.com/board"
    out = _run(ports, "drop step 1 from check the board")
    assert out["ok"] and len(LS.get_skill(sid)["steps"]) == 1
    out = _run(ports, "drop step 1 from check the board")
    assert not out["ok"] and 'That is the only step of "check the board"; say "delete the skill check the board"' in out["summary"]
    assert LS.get_skill(sid) is not None


def test_rename_delete_and_toggle_by_name(db):
    ports = _teach(db)
    _teach(db, "renew the permit", DEMO[:4])
    out = _run(ports, "rename the skill file a warranty claim to warranty note")
    assert out["ok"] and 'Done: "file a warranty claim" is now "warranty note"' in out["summary"]
    assert LS.match_skill("warranty note with Shark, s.txt")["slot_values"]["text_1"] == "Shark" and LS.match_skill("file a warranty claim") is None
    assert R.list_recordings(db)[1]["name"] == "warranty note"
    # a taken name is refused, nothing changes
    out = _run(ports, "rename the skill warranty note to renew the permit")
    assert not out["ok"] and "another skill already answers to that name" in out["summary"] and LS.match_skill("warranty note")
    # off and on
    out = _run(ports, "disable the skill warranty note")
    assert out["ok"] and LS.match_skill("warranty note") is None and not LS.get_skill(R.list_recordings(db)[1]["skill_id"])["enabled"]
    assert R.list_recordings(db)[1]["status"] == "saved_disabled"
    out = _run(ports, "enable the skill warranty note")
    assert out["ok"] and LS.match_skill("warranty note") and R.list_recordings(db)[1]["status"] == "saved"
    # ambiguity asks, the exact name wins, deletion is by name
    assert "Which one" in _run(ports, "show me the skill t")["summary"]
    out = _run(ports, "delete the skill renew the permit")
    assert out["ok"] and 'Deleted the skill "renew the permit"' in out["summary"]
    assert len(LS.list_skills()) == 1 and R.list_recordings(db)[0]["status"] == "discarded" and R.list_recordings(db)[0]["skill_id"] is None


def test_a_skill_learned_from_a_run_keeps_its_trigger_when_a_step_changes(db):
    ports = _Host(db, DEMO)
    sid = LS.save_skill({"name": "open notes", "task_class": "general", "goal_template": "open notes and type {{text}}", "goal_regex": r"^open notes and type (?P<text>.+?)[.!]?$",
                         "example_goal": "open notes and type hi", "slots": [{"name": "text", "arg_key": "text", "example": "hi"}], "postconditions": [{"type": "process_running", "name": "notepad"}],
                         "source_run_id": "r1", "steps": [{"tool": "app_launch", "args": {"app_id": "notepad"}}, {"tool": "keyboard_hotkey", "args": {"keys": ["ctrl", "n"]}}, {"tool": "keyboard_type", "args": {"text": "{{text}}"}}]})
    out = _run(ports, "drop step 2 from open notes")
    assert out["ok"] and "learned from a run" in out["summary"]
    skill = LS.get_skill(sid)
    assert [s["tool"] for s in skill["steps"]] == ["app_launch", "keyboard_type"]
    assert skill["goal_regex"] == r"^open notes and type (?P<text>.+?)[.!]?$" and skill["postconditions"] == [{"type": "process_running", "name": "notepad"}]
    assert LS.match_skill("open notes and type hello")["slot_values"] == {"text": "hello"}


def test_update_skill_keeps_the_reliability_record_and_refuses_a_taken_trigger(db):
    a = LS.save_skill({"name": "a", "task_class": "recorded", "goal_template": "a", "goal_regex": "^a$", "example_goal": "a", "slots": [], "postconditions": [], "steps": [{"tool": "app_launch", "args": {"app_id": "x"}}]})
    b = LS.save_skill({"name": "b", "task_class": "recorded", "goal_template": "b", "goal_regex": "^b$", "example_goal": "b", "slots": [], "postconditions": [], "steps": [{"tool": "app_launch", "args": {"app_id": "y"}}]})
    LS.record_outcome(a, True)
    LS.record_outcome(a, True)
    updated = LS.update_skill(a, steps=[{"tool": "app_launch", "args": {"app_id": "z"}}])
    assert updated["steps"][0]["args"]["app_id"] == "z" and updated["uses"] == 2 and updated["successes"] == 2
    with pytest.raises(ValueError):
        LS.update_skill(a, goal_regex="^b$")
    assert LS.get_skill(a)["goal_regex"] == "^a$" and LS.get_skill(b)["goal_regex"] == "^b$"
    with pytest.raises(KeyError):
        LS.update_skill(a, uses=99)


def test_a_delegated_answer_carries_its_verdict_into_the_trace():
    """11cq.1: live, every owner-facing answer ("what did I teach you", "what are you watching") rendered as
    "0/2 criteria met -- Blocked" with the step marked failed: the executor filed the module's `public` dict as
    the trace's tool_result and the trace reader looks for `ok` there. The module's verdict now rides along."""
    import io
    main = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
    assert '"tool_result": {"ok": bool(_dg["ok"]), **_dg_public}' in main
    assert 'execution_trace.append({"step": index, "action": "run_tool", "tool": _dg["key"], "reason": f"fast_path:{workflow.get(\'workflow\')}", "tool_result": _dg["public"]})' not in main
