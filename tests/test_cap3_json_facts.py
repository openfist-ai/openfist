"""CAP3 B2 (PLAN 10bg): a value of a JSON page told by its key, with no model call.

The class: bench browser.extract_fact, 4-6 s and about five model calls to read one value. All on fakes."""
import asyncio
import html
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))
sys.path.insert(0, str(ROOT / "tests"))

import browser_clauses as bc  # noqa: E402
import json_facts as jf  # noqa: E402
from test_cap3_browser_clauses import TOOLS, Browser, plan  # noqa: E402

GOAL = "Visit https://httpbin.org/json and tell me the title of the slideshow in the JSON"
DOC = {"slideshow": {"author": "Yours Truly", "date": "date of publication", "slides": [
    {"title": "Wake up to WonderWidgets!", "type": "all"},
    {"items": ["Why <em>WonderWidgets</em> are great"], "title": "Overview", "type": "all"}], "title": "Sample Slide Show"},
    "api_version": 1.10, "isLive": True, "nothing": None, "seats": 12345678901234567890}


def shown(doc, extra=""):
    """What Chromium makes of a JSON answer."""
    text = doc if isinstance(doc, str) else json.dumps(doc, indent=2)
    return ('<html><head><meta name="color-scheme" content="light dark"><meta charset="utf-8"></head><body><pre>'
            + html.escape(text, quote=False) + '</pre>' + extra + '<div class="json-formatter-container"></div></body></html>')


@pytest.mark.parametrize("items,want", [
    ("the title of the slideshow in the JSON", [["title", "slideshow"]]),
    ("the title and the author of the slideshow in the JSON", [["title", "slideshow"], ["author", "slideshow"]]),
    ("the api version from the JSON response?", [["api version", ""]]),
    ("the value of \"api_version\" in the JSON", [["api_version", ""]]),
    ("the author, date and title of the slideshow in that json", [["author", "slideshow"], ["date", "slideshow"], ["title", "slideshow"]]),
])
def test_a_question_for_a_key_is_read(items, want):
    assert jf.asked(items) == want


@pytest.mark.parametrize("items", [
    "the title", "the title of the slideshow", "the title of the JSON page", "the first title in the JSON", "the number of slides in the JSON",
    "all titles in the JSON", "which slide is longest in the JSON", "what you think of the long and winding story told in the JSON", "",
])
def test_a_count_a_choice_or_a_question_without_the_json_is_not(items):
    assert jf.asked(items) is None


def test_the_page_title_is_never_taken_for_a_json_title():
    assert plan("Open https://example.com/a.json and tell me the title and the version in the JSON") == [
        ("open", "https://example.com/a.json"), ("json", (["title", ""], ["version", ""]))]
    assert plan("Open https://example.com/a.json and tell me the page title") == [("open", "https://example.com/a.json"), ("report", ("title",))]


@pytest.mark.parametrize("facts,want", [
    ([["title", "slideshow"]], "Sample Slide Show"),
    ([["api version", ""]], "“1.1”"),
    ([["is live", ""]], "“true”"),
    ([["seats", ""]], "12345678901234567890"),
])
def test_the_value_is_the_pages_own(facts, want):
    why, said = jf.answer(shown(DOC), facts)
    assert not why and want in said[0]
    assert jf.answer(json.dumps(DOC), facts) == (why, said), "the text without the browser's page around it reads the same"


@pytest.mark.parametrize("facts", [
    [["title", ""]],                     # three of them
    [["type", "slides"]],                # two
    [["price", ""]], [["title", "book"]],
    [["slides", "slideshow"]], [["nothing", ""]],
    [["author", "slideshow"], ["price", ""]],
])
def test_what_is_not_one_value_is_not_told(facts):
    why, said = jf.answer(shown(DOC), facts)
    assert why and said == []


@pytest.mark.parametrize("page", [
    "", None, "<html><body><h1>title</h1></body></html>", shown("{\"a\": "), shown("{\"a\": 1, \"a\": 2}"), shown("\"a\""),
    shown({"a": "1"}, "<p>an article about JSON</p>"), shown({"a": "1"}, "<pre>{}</pre>"), shown({"a": "x" * 600}),
])
def test_a_page_that_is_not_plain_json_is_not_read(page):
    assert jf.answer(page, [["a", ""]])[0]


def test_text_that_looks_like_markup_stays_text():
    assert jf.answer(shown({"a": "x < y & <b>z</b>"}), [["a", ""]]) == ("", ["The a in the JSON is “x < y & <b>z</b>”."])


class JsonBrowser(Browser):
    page = shown(DOC)

    def browser_extract(self, args):
        assert args["mode"] == "html"
        return {"mode": "html", "value": self.page}


def run(browser):
    wf = bc.compile_goal(GOAL, TOOLS)
    return asyncio.run(bc.run_step(wf["steps"][0], wf, run_id="1", ports=browser))


def test_the_bench_goal_is_answered_with_two_page_calls():
    b = JsonBrowser(url="https://httpbin.org/json", titles={"https://httpbin.org/json": ""})
    out = run(b)
    assert out["ok"] and "“Sample Slide Show”" in out["summary"] and "https://httpbin.org/json" in out["summary"]
    assert b.tools() == ["browser_session_open", "browser_navigate", "browser_extract", "browser_session_tabs"]


def test_a_page_that_is_not_json_goes_to_the_planner_with_its_tab_closed():
    b = JsonBrowser(url="https://httpbin.org/json")
    b.page = "<html><body><h1>503 Service Temporarily Unavailable</h1></body></html>"
    out = run(b)
    assert not out["ok"] and "not JSON" in out["summary"] and b.tools()[-1] == "browser_close"


def test_it_compiles_with_the_shipped_tools_and_is_in_the_image():
    line = next(x for x in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines() if x.startswith("OPENFIST_AGENT_HOST_TOOLS="))
    tools = set(line.split("=", 1)[1].strip().split(","))
    assert bc.compile_goal(GOAL, tools) and bc.compile_goal(GOAL, tools - {"browser_extract"}) is None
    assert "COPY json_facts.py /app/json_facts.py" in (ROOT / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")
