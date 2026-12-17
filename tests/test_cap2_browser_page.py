"""10bg CAP2 C3b: an answer built from a browser read names the page's address (openfist-service/browser_page.py)."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "openfist-service"))

import browser_page as bp  # noqa: E402


def tool(name, inner, ok=True):
    """A trace entry shaped like the service's (runner result wrapping the host's)."""
    return {"step": 1, "action": "run_tool", "tool": name, "args": {},
            "tool_result": {"ok": ok, "tool": name, "result": {"ok": ok, "tool": name, "result": inner}}}


# Run 1075 (bench browser.click_link), trimmed: the click names url_after, the extract names no address.
CLICK = tool("browser_click", {"ok": True, "selector": "text='7'", "url_after": "https://httpbin.org/links/10/7",
                               "title_after": "Links"})
NAV = tool("browser_navigate", {"ok": True, "url": "https://httpbin.org/links/10/3", "status_code": 200})
EXTRACT_PAYLOAD = {"ok": True, "mode": "summary", "value": "Title: Links\n- 0\nTop links:\n- 0 -> https://httpbin.org/links/10/0",
                   "document": {"title": "Links"}}
EXTRACT = tool("browser_extract", EXTRACT_PAYLOAD)


def test_run_1075_the_answer_names_the_address_the_click_reported():
    trace = [NAV, {"action": "plan_step"}, CLICK, EXTRACT]
    answer = bp.extract_answer(EXTRACT_PAYLOAD, trace, "fallback")
    assert answer.startswith("Page address: https://httpbin.org/links/10/7")
    assert "Page title: Links" in answer and "Top links:" in answer


def test_the_newest_browser_step_wins_and_non_browser_steps_are_skipped():
    other = tool("file_read", {"ok": True, "url": "https://example.com/not-a-page"})
    assert bp.page_address([CLICK, NAV, other]) == "https://httpbin.org/links/10/3"
    assert bp.page_address([NAV, CLICK, other]) == "https://httpbin.org/links/10/7"


def test_a_failed_step_names_no_address_and_a_closed_session_ends_it():
    failed = tool("browser_click", {"ok": False, "url_after": "https://wrong.example/"}, ok=False)
    assert bp.page_address([NAV, failed]) == "https://httpbin.org/links/10/3"
    assert bp.page_address([NAV, tool("browser_close", {"ok": True})]) == ""
    assert bp.page_address([]) == ""


def test_an_extract_that_names_its_own_url_is_believed_first():
    payload = dict(EXTRACT_PAYLOAD, url="https://httpbin.org/links/10/9")
    assert bp.extract_answer(payload, [CLICK], "x").startswith("Page address: https://httpbin.org/links/10/9")


def test_nothing_read_and_no_address_keeps_the_fallback():
    assert bp.extract_answer({}, [], "Successfully completed") == "Successfully completed"
    assert bp.extract_answer({"value": ["a"]}, [], "f") == '["a"]'


def test_structural_the_service_builds_a_browser_read_answer_only_through_the_module():
    main = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "Page title:" not in main, "a browser-read answer is built outside browser_page.extract_answer"
    assert "browser_page.extract_answer(" in main
    docker = (ROOT / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY browser_page.py /app/browser_page.py" in docker
