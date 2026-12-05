"""11be — the research reads run at the same time, and the lock stops serialising what shares nothing.

PLAN.md had "fan out the fetches in parallel (they are sequential today, ~0.5s each)" as the next
item. Doing it the obvious way would have made things WORSE, and the reason is worth keeping:

`BROWSER_PAGE_LOCK` is a single process-wide lock taken at dispatch for every tool in `_PAGE_TOOLS`
— browser_navigate and browser_extract included — regardless of which session the call names, and
`_dispatch_tool_unlocked` then hands every `browser_*` call to the ONE Playwright thread. So four
concurrent navigates would have queued on the same lock for zero speedup, while holding it four
times as long. That is precisely the starvation that turned an 87k-message Gmail extract into a 504
for the owner's own browser view on 2026-09-07.

The lock exists for exactly one reason: Playwright is single-threaded per page. An http-fetch
session has no page — `pw_page` is None, it is the httpx client — so two of them share nothing.
Narrowing the gate to sessions that actually own a page is the structural fix, and parallel
research falls out of it for free.
"""
import ast
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SERVICE = REPO / "openfist-service"
sys.path.insert(0, str(SERVICE))
import openfist_main as mod  # noqa: E402,F401

AGENT = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
SVC = io.open(SERVICE / "openfist_main.py", encoding="utf-8").read()


def _strip_docstrings(text: str) -> str:
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
            if (node.body and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Constant)
                    and isinstance(node.body[0].value.value, str)):
                node.body[0].value.value = ""
    return ast.unparse(tree)


# --------------------------------------------------------------------------- the lock narrows

def test_the_agent_can_tell_a_pageless_session_from_a_real_one():
    assert "def _session_has_no_playwright_page(" in AGENT


def test_the_page_lock_is_skipped_only_for_a_pageless_session():
    body = _strip_docstrings(AGENT)
    start = body.index("def dispatch_tool(")
    fn = body[start:body.index("def _dispatch_tool_unlocked(")]
    assert "_session_has_no_playwright_page(args)" in fn
    # The skip must come after the _PAGE_TOOLS check and before the acquire.
    assert fn.index("_session_has_no_playwright_page") < fn.index("BROWSER_PAGE_LOCK.acquire")


def test_a_real_page_session_still_takes_the_lock():
    body = _strip_docstrings(AGENT)
    fn = body[body.index("def dispatch_tool("):body.index("def _dispatch_tool_unlocked(")]
    assert "BROWSER_PAGE_LOCK.acquire" in fn
    assert "BROWSER_PAGE_LOCK.release" in fn


def test_a_pageless_session_also_skips_the_single_playwright_thread():
    body = _strip_docstrings(AGENT)
    start = body.index("def _dispatch_tool_unlocked(")
    fn = body[start:start + 1200]
    assert "run_on_playwright_thread" in fn
    assert "_session_has_no_playwright_page(args)" in fn


def test_the_lock_decision_fails_safe():
    # Every ambiguous case must answer False, which means "take the lock".
    namespace: dict = {"BROWSER_SESSIONS": {}, "Dict": dict, "Any": object}
    body = _strip_docstrings(AGENT)
    start = body.index("def _session_has_no_playwright_page(")
    end = body.index("def dispatch_tool(", start)
    exec(compile(body[start:end], "<gate>", "exec"), namespace)  # noqa: S102
    gate = namespace["_session_has_no_playwright_page"]

    assert gate({}) is False, "no session id at all"
    assert gate({"session_id": ""}) is False, "blank session id"
    assert gate({"session_id": "nope"}) is False, "unknown session"
    assert gate({"session_id": None}) is False

    namespace["BROWSER_SESSIONS"]["pw"] = {"pw_page": object()}
    assert gate({"session_id": "pw"}) is False, "a real Playwright page must keep the lock"

    namespace["BROWSER_SESSIONS"]["fetch"] = {"pw_page": None}
    assert gate({"session_id": "fetch"}) is True, "http-fetch owns no page"


def test_the_lock_decision_never_raises():
    namespace: dict = {"BROWSER_SESSIONS": {}, "Dict": dict, "Any": object}
    body = _strip_docstrings(AGENT)
    start = body.index("def _session_has_no_playwright_page(")
    exec(compile(body[start:body.index("def dispatch_tool(", start)], "<gate>", "exec"), namespace)  # noqa: S102
    gate = namespace["_session_has_no_playwright_page"]

    class Hostile(dict):
        def get(self, *_a, **_k):
            raise RuntimeError("boom")

    assert gate(Hostile()) is False


# --------------------------------------------------------------------------- the reads fan out
# 11et.5: the reader moved whole to research_read.py; these now drive it with a fake host instead of reading its source.
import asyncio  # noqa: E402
import logging  # noqa: E402

import research_read  # noqa: E402

LONG = "A real paragraph from a real page. " * 20


class Host:
    """Fake host: counts sessions, overlap and closes; a url in `boom` raises, one in `thin` is a script shell."""

    def __init__(self, boom=(), thin=(), close_fails=False):
        self.boom, self.thin, self.close_fails = set(boom), set(thin), close_fails
        self.at, self.opened, self.closed, self.live, self.peak, self.order = {}, [], [], 0, 0, []

    async def __call__(self, tool, args, timeout_seconds=0):
        if tool == "browser_session_open":
            sid = f"s{len(self.opened)}"
            self.opened.append(sid)
            return {"ok": True, "session_id": sid}
        if tool == "browser_close":
            self.closed.append(args["session_id"])
            if self.close_fails:
                raise RuntimeError("close failed")
            return {"ok": True}
        if tool == "browser_navigate":
            if args["url"] in self.boom:
                raise RuntimeError("navigate failed")
            self.live += 1
            self.peak = max(self.peak, self.live)
            await asyncio.sleep(0.01)
            self.live -= 1
            self.at[args["session_id"]] = args["url"]
            self.order.append(args["url"])
            return {"ok": True}
        if tool == "browser_extract":
            url = self.at.get(args["session_id"], "")
            return {"ok": True, "value": "tiny" if url in self.thin else f"{url}\n{LONG}"}
        return {"ok": True}


def _run(host, n=5, max_pages=4):
    ctx = {"research_1": {"value": [{"url": f"https://r{i}.example/", "title": f"R{i}", "snippet": ""} for i in range(n)]},
           "browser_session_id": "shared"}
    err, ok = asyncio.run(research_read.run({"args": {"count": 1, "max_pages": max_pages}}, ctx, host, lambda r: r, 25,
                                            logging.getLogger("t")))
    return err, ok, ctx


def test_the_research_reads_are_gathered():
    host = Host()
    _run(host)
    assert host.peak > 1, "the pages are read at the same time, not one after another"


def test_a_failed_page_cannot_take_the_others_down():
    host = Host(boom={"https://r1.example/"})
    err, ok, ctx = _run(host)
    assert not err and ok and ctx["research_pages_read"] == 3


def test_each_concurrent_read_gets_its_own_session():
    # One http-fetch session has a single current page; four concurrent navigates through one
    # session would race over that slot and extract each other's pages.
    host = Host()
    err, ok, ctx = _run(host)
    assert len(set(host.opened)) == 4
    for url in ("https://r0.example/", "https://r3.example/"):
        assert url + "\n" in ctx["research_digest"]                     # each page's own text, not another's


def test_every_borrowed_session_is_closed():
    host = Host(boom={"https://r2.example/"})
    _run(host)
    assert sorted(host.closed) == sorted(host.opened), "a session must be returned even when the fetch raises"


def test_a_close_failure_does_not_cost_the_answer():
    err, ok, ctx = _run(Host(close_fails=True))
    assert not err and ok and ctx["research_pages_read"] == 4


def test_the_thin_page_rule_survived_the_rewrite():
    # A cookie wall or JS shell is not a source; that check predates this change and must remain.
    err, ok, ctx = _run(Host(thin={"https://r0.example/"}))
    assert ctx["research_pages_read"] == 3 and "R0" not in ctx["research_digest"]
    assert research_read.MIN_PAGE_CHARS == 400


def test_no_more_than_max_pages_are_fetched():
    host = Host()
    _run(host, n=8, max_pages=4)
    assert len(host.order) == 4


def test_rank_order_is_preserved():
    # gather preserves input order; the digest reads best with the strongest result first.
    err, ok, ctx = _run(Host())
    d = ctx["research_digest"]
    assert d.index("R0") < d.index("R1") < d.index("R2") < d.index("R3")
