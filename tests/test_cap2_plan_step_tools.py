"""10bg CAP2 C3: a plan step names a tool that exists, or it never takes a step (openfist-service/plan_step_tools.py)."""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "openfist-service"))

import plan_step_tools as pst  # noqa: E402

TOOLS = {"app_launch", "window_focus", "keyboard_type", "mouse_click", "ui_tree", "ui_find", "ui_click",
         "browser_navigate", "browser_click", "file_read"}


def run(tool, args=None):
    return {"action": "run_tool", "tool": tool, "args": args or {}, "reason": "Speculative semantic plan step"}


def test_a_known_tool_goes_on_unchanged():
    d = run("app_launch", {"app_id": "notepad"})
    assert pst.admit_plan_step(d, TOOLS) == (d, "")


def test_the_names_from_the_run_records_that_no_table_maps_are_dropped_with_the_name():
    # runs 1008, 970, 950, 969: each of these cost a whole step of "does not exist"
    for name, args in (("computer_control", {"action": "open_application", "application_name": "Notepad"}),
                       ("browser_action", {"action": "get_url"}),
                       ("click_element", {"element_id": "Notepad_Editor_Area"}),
                       ("get_text", {"element_id": "total_cell_id"})):
        out, why = pst.admit_plan_step(run(name, args), TOOLS)
        assert out is None and f"'{name}'" in why and "not a tool" in why


def test_a_name_the_table_maps_goes_on_for_the_loop_to_coerce():
    for name in ("get_ui_tree", "observe_ui_tree", "type_text", "launch_app"):
        d = run(name, {"text": "x"} if name == "type_text" else {})
        assert pst.admit_plan_step(d, TOOLS) == (d, ""), name
    d = run("browser", {"action": "click", "selector": "a"})
    assert pst.admit_plan_step(d, TOOLS)[0] is d


def test_a_click_at_the_placeholder_point_never_runs():
    # run 970: click {"point": [0, 0]} was coerced to mouse_click and clicked the screen's corner
    for d in (run("click", {"point": [0, 0]}), run("mouse_click", {"x": 0, "y": 0}),
              run("mouse_click", {"position": {"x": 0, "y": 0}})):
        out, why = pst.admit_plan_step(d, TOOLS)
        assert out is None and "placeholder point" in why
    assert pst.admit_plan_step(run("mouse_click", {"x": 640, "y": 0}), TOOLS)[0] is not None
    assert pst.admit_plan_step(run("mouse_click", {"point": [12, 30]}), TOOLS)[0] is not None
    assert not pst.placeholder_point("keyboard_type", {"x": 0, "y": 0})


def test_other_decisions_pass_untouched():
    for d in (None, {"action": "respond", "response": "done"}, {"action": "run_command", "command": "dir"}):
        assert pst.admit_plan_step(d, TOOLS) == (d, "")


def test_the_replanner_is_told_the_tool_names():
    text = pst.replan_system_prompt("app_launch, ui_tree")
    assert "app_launch, ui_tree" in text and "plan_steps" in text and "[0, 0]" in text


def test_every_popped_plan_step_and_every_replan_go_through_the_module():
    """The structural half: the pop loop asks admit_plan_step, and no replanner prompt is written without the tools."""
    src = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    pops = [m.start() for m in re.finditer(r"plan_steps_remaining\.pop\(0\)", src)]
    assert pops, "the speculative pop loop moved: point this test at it"
    for at in pops:
        assert "admit_plan_step(" in src[at:at + 1200], "a plan step is popped into an action without admit_plan_step"
    assert "You are Open Fist replanner" not in src, "the replanner's prompt is written in plan_step_tools only"
    assert "replan_system_prompt(host_tools_text)" in src
