"""10bg CAP2 C5: after a browser page step, the service's check reads the page, not the desktop."""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "openfist-service"))

import browser_page as bp  # noqa: E402

HOST = {"observe_state", "ui_tree", "screenshot", "browser_extract", "browser_navigate"}
SID = "browsersess-72ea48c5a1ee"


def test_navigate_on_a_session_is_checked_by_reading_its_page():
    # Run 956: browser_navigate ok, then observe_state read only window titles and the JSON never reached the evidence.
    step = bp.after_action_check("browser_navigate", {"session_id": SID, "url": "https://httpbin.org/json"}, HOST)
    assert step["tool"] == "browser_extract"
    assert step["args"] == {"session_id": SID, "mode": "readable"}
    assert step["kind"] == "run_tool"


def test_every_browser_page_step_reads_the_page_even_with_vision():
    for name in bp.BROWSER_PAGE_STEPS:
        step = bp.after_action_check(name, {"session_id": SID}, HOST, vision=True)
        assert step["tool"] == "browser_extract", name


def test_no_session_or_no_extract_tool_keeps_the_desktop_check():
    assert bp.after_action_check("browser_navigate", {"url": "x"}, HOST)["tool"] == "observe_state"
    assert bp.after_action_check("browser_click", {"session_id": SID}, HOST - {"browser_extract"})["tool"] == "observe_state"


def test_other_tools_keep_todays_choice():
    assert bp.after_action_check("app_launch", {"app": "notepad"}, HOST)["tool"] == "ui_tree"
    assert bp.after_action_check("app_launch", {}, {"observe_state"})["tool"] == "observe_state"
    shot = bp.after_action_check("text_insert", {}, HOST, vision=True, vision_max_width=900)
    assert shot["tool"] == "screenshot" and shot["args"]["max_width"] == 900


def test_the_check_is_recognised_and_a_planned_read_is_not():
    step = bp.after_action_check("browser_click", {"session_id": SID}, HOST)
    assert bp.is_after_action_check(step["tool"], step["objective"])
    # A read the plan chose can still end a desktop goal early.
    assert not bp.is_after_action_check("browser_extract", "Read the page to answer the question")
    assert not bp.is_after_action_check("browser_extract", None)
    # The prefix on an acting tool is not a check.
    assert not bp.is_after_action_check("browser_click", step["objective"])


def test_the_service_chooses_its_check_only_through_the_chooser():
    """Structural: no hand-built check step in the service; the early end on browser_extract skips the check."""
    src = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "browser_page.after_action_check(" in src
    assert not re.search(r'"objective":\s*f"Verify that \{tool_name\}', src)
    end = src[src.index('elif tool_name == "browser_extract":'):][:200]
    assert "browser_page.is_after_action_check(" in end
