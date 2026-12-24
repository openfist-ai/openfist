"""CAP3 B1 (PLAN 10bg): a page opened, its links clicked and its title or address told, with no model call.

Logs: runs 1667, 1668, 1675, 1676 and the bench files since 2026-12-16: "open <url>, click <link>, tell me its address"
took the planner 3-16 model calls and 11-106 s for three or four browser calls. All on fakes: no browser is opened."""
import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))

import browser_clauses as bc  # noqa: E402

TOOLS = {"browser_session_open", "browser_navigate", "browser_close", "browser_find_element", "browser_click", "browser_extract"}
TITLE = "Open https://example.com in a browser session and tell me the exact page title"
CLICK = "Open https://httpbin.org/links/10/3 in a browser, click the link labelled 7, and tell me the full address of the page that opens"
START, SEVEN = "https://httpbin.org/links/10/3", "https://httpbin.org/links/10/7"


def plan(goal, tools=TOOLS):
    wf = bc.compile_goal(goal, tools)
    return [tuple(v if not isinstance(v, list) else tuple(v) for v in op.values()) for op in wf["inputs"]["plan"]] if wf else None


# ---------------------------------------------------------------- reading the goal
@pytest.mark.parametrize("goal,want", [
    (TITLE, [("open", "https://example.com"), ("report", ("title",))]),
    (CLICK, [("open", START), ("click", "7"), ("report", ("address",))]),
    ("Go to www.example.com, then follow the \"Learn more\" link and tell me the title and the address.",
     [("open", "https://www.example.com"), ("click", "Learn more"), ("report", ("title", "address"))]),
    ("Visit https://example.com/a,b. Click on the Terms and Conditions link, then tell me where it goes",
     [("open", "https://example.com/a,b"), ("click", "Terms and Conditions"), ("report", ("address",))]),
    ("Open https://example.com/what-is-new and give me the main heading of the page",
     [("open", "https://example.com/what-is-new"), ("report", ("heading",))]),
    ("open https://example.com, click 'Docs', click the link that says API, what's the title of that page?",
     [("open", "https://example.com"), ("click", "Docs"), ("click", "API"), ("report", ("title",))]),
])
def test_a_goal_of_page_link_and_fact_compiles_whole(goal, want):
    assert plan(goal) == want


@pytest.mark.parametrize("goal", [
    "Visit https://httpbin.org/json and tell me the title of the slideshow",                   # a fact in the page's text
    "Open https://example.com",                                                                 # nothing asked back
    "Open https://example.com and click the link labelled 7",
    "Open https://example.com and tell me the title and the price",
    "Open https://example.com, search for ropes and tell me the title",
    "Open https://example.com, click the Submit button and tell me the title",                  # a button may send or buy
    "Open https://example.com, click the first link and tell me the title",                     # which one is a judgment
    "Open https://example.com, click the \"Buy now\" link and tell me the title",               # asks him first
    "Open https://example.com and tell me the title. Actually, use https://example.org instead",
    "Open notes.txt and tell me the title",
    "Compare https://example.com and https://example.org and tell me the title",
    "Open https://example.com and https://example.org and tell me the title",
    "Open https://example.com and tell me the title, then email it to Bob",
    "What is the title of my document?",
    "",
])
def test_anything_else_is_the_planners_whole(goal):
    assert plan(goal) is None


def test_without_the_tools_it_needs_nothing_compiles():
    for tool in ("browser_close", "browser_navigate", "browser_click", "browser_find_element"):
        assert plan(CLICK, TOOLS - {tool}) is None
    assert plan(TITLE, TOOLS - {"browser_click", "browser_extract"}) is not None
    assert plan("Open https://example.com and tell me the heading", TOOLS - {"browser_extract"}) is None


# ---------------------------------------------------------------- doing it, on a fake browser
class Browser:
    """One session: `links` are (name, href) on the start page; a click moves it (after `lag` looks) or opens a tab."""

    def __init__(self, url=START, links=(("7", "/links/10/7"),), lands=None, lag=0, new_tab=False, titles=None, fail=(), dead=False):
        self.url, self.links, self.lands, self.lag, self.new_tab, self.dead = url, links, lands, lag, new_tab, dead
        self.titles, self.fail, self.calls = dict(titles or {}), set(fail), []
        self.tabs, self.at, self.pending, self.slept = [], 0, None, 0

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, dict(args)))
        if tool in self.fail:
            return {"ok": False, "error": "HTTP 500", "result": {"detail": f"{tool} failed"}}
        return {"ok": True, "result": {"ok": True, **(getattr(self, tool)(args) or {})}}

    def browser_session_open(self, args):
        self.tabs = ["about:blank"]
        return {"session_id": "s1"}

    def browser_navigate(self, args):
        self.tabs[0] = self.url
        return {"url": self.url, "status_code": 200, "title": self.titles.get(self.url, "T")}

    def browser_find_element(self, args):
        hits = [{"text": n, "href": h} for n, h in self.links if args["selector"] == f'role=link[name="{n}"i]']
        return {"total_found": len(hits), "elements": hits}

    def browser_click(self, args):
        self.pending = None if self.dead else (self.lands or SEVEN)
        return {"url_after": self.tabs[0]}

    def browser_session_tabs(self, args):
        if "activate" in args:
            self.at = args["activate"]
        if self.pending:
            if self.lag:
                self.lag -= 1
            elif self.new_tab:
                self.tabs.append(self.pending)
                self.pending = None
            else:
                self.tabs[0], self.pending = self.pending, None
        return {"tabs": [{"index": i, "url": u, "title": self.titles.get(u, "T"), "current": i == self.at} for i, u in enumerate(self.tabs)]}

    def browser_extract(self, args):
        return {"document": {"headings": ["Example Domain", "More"]}}

    def browser_close(self, args):
        return {}

    @staticmethod
    def unwrap(reply):
        return reply.get("result") if isinstance(reply.get("result"), dict) else reply

    async def sleep(self, _s):
        self.slept += 1

    @staticmethod
    def is_sign_in(title="", url="", status=None, body=""):
        return "signin" in url

    def tools(self):
        return [c[0] for c in self.calls]


def run(goal, browser):
    wf = bc.compile_goal(goal, TOOLS)
    return asyncio.run(bc.run_step(wf["steps"][0], wf, run_id="1", ports=browser))


def test_the_title_is_the_browsers_own():
    b = Browser(url="https://example.com/", titles={"https://example.com/": "Example Domain"})
    out = run(TITLE, b)
    assert out["ok"] and "“Example Domain”" in out["summary"] and "https://example.com/" in out["summary"]
    assert b.tools() == ["browser_session_open", "browser_navigate", "browser_session_tabs"]


@pytest.mark.parametrize("kw", [{}, {"lag": 5}, {"new_tab": True}])
def test_a_click_is_done_when_the_page_has_moved(kw):
    b = Browser(**kw)
    out = run(CLICK, b)
    assert out["ok"] and SEVEN in out["summary"], out
    assert "browser_click" in [s["tool"] for s in out["public"]["steps"] if s["ok"]], "the bench reads the calls made inside the step"


def test_a_redirect_is_told_as_the_page_it_ended_on():
    out = run(CLICK, Browser(lands="https://httpbin.org/elsewhere"))
    assert out["ok"] and "https://httpbin.org/elsewhere" in out["summary"] and SEVEN not in out["summary"]


@pytest.mark.parametrize("links", [
    (),                                                        # not there
    (("7", "/links/10/7"), ("7", "/other")),                   # two of that name, two places
    (("7", "/links/10/7"), ("7", "")),
    (("7", "javascript:remove()"),), (("7", "mailto:a@example.com"),), (("7", ""),),
])
def test_a_link_that_is_not_the_one_is_never_clicked(links):
    b = Browser(links=links)
    out = run(CLICK, b)
    assert not out["ok"] and "browser_click" not in b.tools() and b.tools()[-1] == "browser_close"


def test_the_same_link_twice_is_one_link():
    assert run(CLICK, Browser(links=(("7", "/links/10/7"), ("7", SEVEN))))["ok"]


def test_a_click_that_moves_nothing_is_a_failure_and_the_tab_is_closed():
    b = Browser(dead=True)
    out = run(CLICK, b)
    assert not out["ok"] and "did not change" in out["summary"] and b.slept == bc.MOVE_POLLS and b.tools()[-1] == "browser_close"


@pytest.mark.parametrize("b", [Browser(url="https://example.com/signin"), Browser(lands="https://example.com/signin")])
def test_a_sign_in_page_is_never_the_answer(b):
    out = run(CLICK, b)
    assert not out["ok"] and "sign-in" in out["summary"]


@pytest.mark.parametrize("tool", ["browser_session_open", "browser_navigate", "browser_find_element", "browser_click", "browser_session_tabs"])
def test_a_call_that_fails_stops_the_rest(tool):
    b = Browser(fail={tool})
    out = run(CLICK, b)
    assert not out["ok"] and out["public"]["error"] and "facts" not in out["public"]
    assert ("browser_close" in b.tools()) == (tool != "browser_session_open")


def test_a_page_without_a_title_says_so_instead_of_an_empty_answer():
    out = run(TITLE, Browser(titles={START: ""}))
    assert not out["ok"] and "shows no title" in out["summary"]


def test_the_heading_is_read_from_the_page():
    out = run("Open https://example.com and tell me the heading and the title", Browser())
    assert out["ok"] and "heading is “Example Domain”" in out["summary"] and "title is “T”" in out["summary"]


# ---------------------------------------------------------------- the wiring
def test_it_compiles_with_the_tools_the_service_really_plans_with():
    """Runs 1685, 1686: every test passed on a made-up tool list, and live nothing compiled. This is the shipped list; every
    call the step makes must be one the runner allows, on the list or not."""
    import re
    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    lists = {k: set(re.search(rf"^{k}=(.*)$", env, re.M).group(1).strip().split(","))
             for k in ("OPENFIST_AGENT_HOST_TOOLS", "OPENFIST_ALLOWED_HOST_TOOLS")}
    for goal in (TITLE, CLICK, "Open https://example.com and tell me the heading"):
        assert bc.compile_goal(goal, lists["OPENFIST_AGENT_HOST_TOOLS"]), goal
    src = (ROOT / "openfist-service" / "browser_clauses.py").read_text(encoding="utf-8")
    called = set(re.findall(r'\.call\("([a-z_]+)"', src))
    assert "browser_session_tabs" in called and called <= lists["OPENFIST_ALLOWED_HOST_TOOLS"], called


def test_the_service_routes_runs_and_ships_it():
    src = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "or browser_clauses.compile_goal(_route_goal, host_tools_set)" in src
    assert "browser_clauses.STEP: browser_clauses.run_step" in src and "is_sign_in=detect_sign_in_challenge" in src
    assert "COPY browser_clauses.py /app/browser_clauses.py" in (ROOT / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")
    import workflow_registry
    assert bc.WORKFLOW in workflow_registry.HOST_WORKFLOW_REGISTRY
    import credential_gate
    assert "is_sign_in" in credential_gate.Ports.__dataclass_fields__
