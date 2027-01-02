"""The page lock must never be waited on by the Playwright thread (2026-09-10, live run 135).

"find a new picture of Jackson Smith Njigba": every page tool -- browser_navigate, browser_type,
browser_screenshot -- failed with "Runner unavailable: " (an httpx timeout whose str() is empty),
while browser_session_open worked fine. That split is the tell: session_open is not in _PAGE_TOOLS.

The shape was a deadlock. dispatch_tool (HTTP thread) took BROWSER_PAGE_LOCK, then
_dispatch_tool_unlocked handed the work to the single Playwright thread and BLOCKED on the result
while still holding the lock; that thread re-entered dispatch_tool and tried to take the same lock.
threading.RLock is reentrant per THREAD, and this was a different one, so both sides waited out
PAGE_LOCK_WAIT_SECONDS. Web search had been dead for every page operation.

These tests exec the REAL dispatch_tool out of the agent source against the real primitives (an
RLock and a one-worker executor), so the deadlock is reproduced rather than described.
"""
from __future__ import annotations

import ast
import contextvars
import threading
import types
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
AGENT_PATH = REPO / "host-control-agent" / "host_control_main.py"
AGENT_SRC = AGENT_PATH.read_text(encoding="utf-8")
PW_PREFIX = "openfist-playwright"


class FakeHTTPException(Exception):
    def __init__(self, status_code=0, detail=""):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _real_session_gate():
    """The agent's own `_session_has_no_playwright_page`, compiled out of the real source.

    Stubbing it would let dispatch_tool's lock decision drift away from the function that makes
    it. Compiled here against an empty BROWSER_SESSIONS, it answers False for every call these
    tests make, which is the locked path they exist to protect.
    """
    fn = next(n for n in ast.walk(ast.parse(AGENT_SRC))
              if isinstance(n, ast.FunctionDef) and n.name == "_session_has_no_playwright_page")
    ns = {"Dict": dict, "Any": object, "BROWSER_SESSIONS": {}}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(AGENT_PATH), "exec"), ns)  # noqa: S102
    return ns["_session_has_no_playwright_page"]


def build_dispatch(*, page_lock_wait=1.0, redispatch=True, work=None):
    """The real `dispatch_tool`, wired to stand-ins that mirror the agent's own threading model."""
    fn = next(n for n in ast.walk(ast.parse(AGENT_SRC))
              if isinstance(n, ast.FunctionDef) and n.name == "dispatch_tool")
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=PW_PREFIX)
    ns = {
        "Dict": dict, "Any": object,
        "_PAGE_TOOLS": {"browser_navigate", "browser_type", "browser_screenshot"},
        "BROWSER_PAGE_LOCK": threading.RLock(),
        "PAGE_LOCK_WAIT_SECONDS": page_lock_wait,
        "HTTPException": FakeHTTPException,
        "_on_playwright_thread": lambda: threading.current_thread().name.startswith(PW_PREFIX),
        # 11be: dispatch_tool now asks whether the session owns a Playwright page before taking
        # the lock. These tests are about a REAL page session, so the real helper runs against an
        # empty registry, where it answers False — take the lock — which is the path under test.
        "BROWSER_SESSIONS": {},
        "_session_has_no_playwright_page": _real_session_gate(),
        "OWNER_REQUEST": contextvars.ContextVar("test_owner_request", default=""), "OWNER_REQUEST_ARG": "_owner_request",   # 11cg
        "named_process": types.SimpleNamespace(refusal=lambda *_a, **_k: ""), "app_windows": types.SimpleNamespace(launched=None),   # 10bp TL0
        "list_processes": None, "LAUNCH_PROCESS_ALIASES": {},
    }

    def run_on_playwright_thread(f, *a, **kw):
        if ns["_on_playwright_thread"]():
            return f(*a, **kw)
        return executor.submit(f, *a, **kw).result(timeout=30)

    def _dispatch_tool_unlocked(tool, args):
        # Mirrors the real one: browser work is re-dispatched onto the single Playwright thread.
        if tool.startswith("browser_") and not ns["_on_playwright_thread"]():
            target = ns["dispatch_tool"] if redispatch else _dispatch_tool_unlocked
            return run_on_playwright_thread(target, tool, args)
        if work:
            work()
        return {"ok": True, "tool": tool, "thread": threading.current_thread().name}

    ns["run_on_playwright_thread"] = run_on_playwright_thread
    ns["_dispatch_tool_unlocked"] = _dispatch_tool_unlocked
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(AGENT_PATH), "exec"), ns)
    return ns["dispatch_tool"], ns, executor


# ---------------------------------------------------------------- the bug itself
def test_a_page_tool_completes_instead_of_deadlocking_on_its_own_lock():
    dispatch, ns, ex = build_dispatch(page_lock_wait=1.0)
    try:
        started = time.perf_counter()
        result = dispatch("browser_navigate", {"url": "https://example.com"})
        elapsed = time.perf_counter() - started
        assert result["ok"] is True
        assert result["thread"].startswith(PW_PREFIX), "the work must still run on the Playwright thread"
        assert elapsed < 0.5, f"took {elapsed:.2f}s -- it waited on the page lock (the 2026-09-10 deadlock)"
        # and the lock is not left held afterwards
        assert ns["BROWSER_PAGE_LOCK"].acquire(timeout=0.5)
        ns["BROWSER_PAGE_LOCK"].release()
    finally:
        ex.shutdown(wait=False)


def test_the_old_shape_really_did_deadlock():
    """Proven both ways: a harness never seen to fail is decoration. Here the guard is defeated by
    forcing the Playwright thread to take the lock path, which is what the old code did."""
    fn = next(n for n in ast.walk(ast.parse(AGENT_SRC))
              if isinstance(n, ast.FunctionDef) and n.name == "dispatch_tool")
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=PW_PREFIX)
    ns = {
        "Dict": dict, "Any": object,
        "_PAGE_TOOLS": {"browser_navigate"},
        "BROWSER_PAGE_LOCK": threading.RLock(),
        "PAGE_LOCK_WAIT_SECONDS": 0.6,
        "HTTPException": FakeHTTPException,
        "_on_playwright_thread": lambda: False,   # the pre-fix behaviour: the guard never fires
        "BROWSER_SESSIONS": {},
        "_session_has_no_playwright_page": _real_session_gate(),   # empty registry -> takes the lock
        "OWNER_REQUEST": contextvars.ContextVar("test_owner_request", default=""), "OWNER_REQUEST_ARG": "_owner_request",   # 11cg
        "named_process": types.SimpleNamespace(refusal=lambda *_a, **_k: ""), "app_windows": types.SimpleNamespace(launched=None),   # 10bp TL0
        "list_processes": None, "LAUNCH_PROCESS_ALIASES": {},
    }

    def _dispatch_tool_unlocked(tool, args):
        if threading.current_thread().name.startswith(PW_PREFIX):
            return {"ok": True}
        return executor.submit(ns["dispatch_tool"], tool, args).result(timeout=30)

    ns["_dispatch_tool_unlocked"] = _dispatch_tool_unlocked
    ns["run_on_playwright_thread"] = lambda f, *a, **kw: executor.submit(f, *a, **kw).result(timeout=30)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(AGENT_PATH), "exec"), ns)
    try:
        with pytest.raises(FakeHTTPException) as caught:
            ns["dispatch_tool"]("browser_navigate", {})
        assert caught.value.status_code == 503 and "busy" in caught.value.detail
    finally:
        executor.shutdown(wait=False)


def test_page_tools_are_still_serialised_one_at_a_time():
    """The lock exists for a reason -- Playwright is single-threaded per page. Fixing the deadlock
    must not let two page operations overlap."""
    overlap = []
    live = {"n": 0}
    guard = threading.Lock()

    def work():
        with guard:
            live["n"] += 1
            if live["n"] > 1:
                overlap.append(True)
        time.sleep(0.05)
        with guard:
            live["n"] -= 1

    dispatch, _ns, ex = build_dispatch(page_lock_wait=5.0, work=work)
    try:
        threads = [threading.Thread(target=dispatch, args=("browser_navigate", {})) for _ in range(4)]
        for t in threads: t.start()
        for t in threads: t.join(timeout=20)
        assert not any(t.is_alive() for t in threads), "a page tool hung"
        assert not overlap, "two page operations ran at once"
    finally:
        ex.shutdown(wait=False)


def test_a_tool_that_does_not_touch_the_page_never_waits_for_the_lock():
    dispatch, ns, ex = build_dispatch(page_lock_wait=5.0)
    try:
        ns["BROWSER_PAGE_LOCK"].acquire()          # someone else is mid-navigation
        done = []
        t = threading.Thread(target=lambda: done.append(dispatch("browser_session_open", {})))
        t.start(); t.join(timeout=3)
        assert done and done[0]["ok"], "browser_session_open must not queue behind a page tool"
    finally:
        try: ns["BROWSER_PAGE_LOCK"].release()
        except RuntimeError: pass
        ex.shutdown(wait=False)


# ---------------------------------------------------------------- the guard, structurally
def test_dispatch_tool_keeps_the_playwright_thread_out_of_the_lock():
    fn = AGENT_SRC[AGENT_SRC.index("def dispatch_tool("):]
    fn = fn[:fn.index("\ndef ", 10)]
    assert "_on_playwright_thread()" in fn, "without this guard the Playwright thread waits on its own caller"
    guard = fn.index("_on_playwright_thread()")
    acquire = fn.index("BROWSER_PAGE_LOCK.acquire(")
    assert guard < acquire, "the guard must come before the acquire"
    unlocked = AGENT_SRC[AGENT_SRC.index("def _dispatch_tool_unlocked("):][:800]
    assert "run_on_playwright_thread(" in unlocked, "the premise of these tests: browser work is re-dispatched"


# ---------------------------------------------------------------- what the run reports when it breaks
def test_a_timeout_no_longer_reports_an_empty_reason():
    """'Runner unavailable: ' -- httpx timeouts stringify to '', so the message named no cause at all."""
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert 'f"Runner unavailable: {exc}"' not in src
    assert src.count('describe_upstream_error("The host control agent", exc)') >= 5


def test_a_broken_fast_path_names_the_step_the_tool_and_the_reason():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    fn = src[src.index("async def execute_host_fast_path_workflow("):]
    fn = fn[:fn.index("\ndef ", 10)]
    assert fn.count("fast_path_failure_step, fast_path_failure_tool = index, tool_name") == 2, \
        "both the timeout and the exception branch must record where it broke"
    tail = fn[fn.rindex("return {"):]
    for key in ('"failure_step": fast_path_failure_step', '"failure_tool": fast_path_failure_tool',
                '"failure_result"'):
        assert key in tail, f"the final return drops {key} -- that is the 'tool None (step=None)' report"
    stage = (REPO / "openfist-service" / "fast_path_stage.py").read_text(encoding="utf-8")
    note = stage[stage.index("note = ("):]
    note = note[:note.index("return StageOutcome")]
    assert "reason" in note, "the recovery line must carry the reason, not just the tool name"


# ---------------------------------------------------------------- a throttled search is not an empty one
def test_a_throttled_fetch_is_retried_and_then_named_as_a_refusal():
    """Run 136: html.duckduckgo.com answered HTTP 202 with a challenge page. raise_for_status() only
    raises on 4xx/5xx, so the run reported "returned no results" for a query that had ten -- the same
    query succeeded seconds later. 202/429/503 are 'come back in a moment', not an answer."""
    fn = AGENT_SRC[AGENT_SRC.index("def handle_browser_navigate("):]
    fn = fn[:fn.index("\ndef ", 10)]
    assert "FETCH_THROTTLE_STATUSES" in fn and "FETCH_RETRY_ATTEMPTS" in fn
    assert "time.sleep(FETCH_RETRY_BACKOFF_SECONDS" in fn, "a retry with no backoff is just a faster burst"
    assert '"throttled": throttled' in fn, "the caller cannot tell refusal from emptiness without this"
    assert AGENT_SRC.index("FETCH_THROTTLE_STATUSES = frozenset({202, 429, 503})") > 0


def test_zero_results_after_a_refusal_does_not_claim_the_search_happened():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    block = src[src.index('if workflow_name == "browser.search_and_extract":'):]
    block = block[:block.index("**Top results for")]
    assert 'context.get("browser_page")' in block, "the navigate payload must reach the synthesis"
    refused = block.index("turned the request away")
    empty = block.index("returned no results")
    assert refused < empty, "check for a refusal before concluding there was nothing to find"
    # and the workflow has to capture the page for any of that to be readable
    compile_block = src[src.index('"workflow": "browser.search_and_extract"'):]
    compile_block = compile_block[:compile_block.index("browser_close")]
    assert '"read_back_key": "browser_page"' in compile_block


def test_every_search_workflow_captures_the_page_not_just_the_one_i_looked_at():
    """"I fixed the compile site" is worth nothing at site N+1. There are two places that build
    browser.search_and_extract and the live run used the OTHER one (2026-09-10), so the refusal
    message never fired. Assert it of every site."""
    import ast as _ast
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    sites = 0
    for node in _ast.walk(_ast.parse(src)):
        if not isinstance(node, _ast.Dict):
            continue
        keys = [k.value for k in node.keys if isinstance(k, _ast.Constant)]
        if "workflow" not in keys or "steps" not in keys:
            continue
        wf = node.values[keys.index("workflow")]
        if not (isinstance(wf, _ast.Constant) and wf.value == "browser.search_and_extract"):
            continue
        sites += 1
        steps_src = _ast.get_source_segment(src, node.values[keys.index("steps")]) or ""
        nav = steps_src[steps_src.index("browser_navigate"):]
        nav = nav[:nav.index("browser_extract")]
        assert '"read_back_key": "browser_page"' in nav, (
            f"a browser.search_and_extract site (#{sites}) navigates without capturing the page, so a "
            f"refusal there is still reported as 'no results'")
    assert sites >= 2, f"expected every search compile site to be checked, found {sites}"


# ---------------------------------------------------------------- the fallback engine
def test_a_skipped_step_is_skipped_only_when_the_context_is_already_filled():
    import importlib.util, sys as _sys
    spec = importlib.util.spec_from_file_location("_ctx_probe", REPO / "openfist-service" / "openfist_main.py")
    # Importing the whole service is heavy; exec just the helper out of the source instead.
    import ast as _ast
    # 11bs: the helper moved to workflow_context.py (seventh seam); openfist_main re-exports it.
    src = (REPO / "openfist-service" / "workflow_context.py").read_text(encoding="utf-8")
    fn = next(n for n in _ast.walk(_ast.parse(src))
              if isinstance(n, _ast.FunctionDef) and n.name == "context_path_is_empty")
    ns = {"Mapping": dict, "Any": object}
    exec(compile(_ast.Module(body=[fn], type_ignores=[]), "workflow_context.py", "exec"), ns)
    empty = ns["context_path_is_empty"]
    assert empty({}, "browser_extract.value") is True
    assert empty({"browser_extract": {"value": []}}, "browser_extract.value") is True
    assert empty({"browser_extract": {"value": None}}, "browser_extract.value") is True
    assert empty({"browser_extract": {"value": [{"title": "x"}]}}, "browser_extract.value") is False
    assert empty({"browser_extract": {"count": 0}}, "browser_extract.value") is True


def test_a_search_falls_back_to_a_second_engine_only_when_the_first_answered_nothing():
    """DuckDuckGo turned four attempts away while Bing was answering. One refused engine must not be
    the end of a web search -- and the fallback must cost nothing when the first engine works."""
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert src.count("bing.com/search") >= 2, "both search compile sites need the fallback"
    for site in src.split('"workflow": "browser.search_and_extract"')[1:]:
        steps = site[:site.index("browser_close")]
        assert "bing.com/search" in steps, "a search site with no fallback engine"
        bing = steps[steps.index("bing.com/search"):]
        assert '"when": {"context_empty": "browser_extract.value"}' in bing, \
            "the fallback must be conditional, or every search pays for two engines"
    ex = src[src.index("async def execute_host_fast_path_workflow("):]
    ex = ex[:ex.index("\ndef ", 10)]
    assert 'context_path_is_empty(context, empty_path)' in ex and '"action": "skipped"' in ex


# ---------------------------------------------------------------- the fallback engine's results must be results
def _load_extractor():
    """Exec the real parser (and its helper) out of the agent source."""
    import re as _re
    from html import unescape
    from urllib.parse import urlparse as _urlparse
    tree = _ast_parse()
    import base64 as _b64
    from urllib.parse import urljoin as _urljoin
    ns = {"re": _re, "List": list, "Dict": dict, "urlparse": _urlparse, "unescape": unescape,
          "base64": _b64, "urljoin": _urljoin,
          "parse_qs": __import__("urllib.parse", fromlist=["parse_qs"]).parse_qs,
          "unquote": __import__("urllib.parse", fromlist=["unquote"]).unquote,
          "normalize_result_url": lambda u: u}
    import ast as _ast
    # module-level constants the functions close over, taken from the real source so the test tracks it
    for node in _ast.walk(tree):
        if isinstance(node, _ast.Assign) and any(
                isinstance(t, _ast.Name) and t.id == "_ENGINE_HOSTS" for t in node.targets):
            exec(compile(_ast.Module(body=[node], type_ignores=[]), str(AGENT_PATH), "exec"), ns)
    assert "_ENGINE_HOSTS" in ns, "the engine-host list moved; the parser test needs it"
    for name in ("is_search_engine_chrome", "resolve_engine_redirect", "extract_search_results_from_html"):
        fn = next(n for n in _ast.walk(tree) if isinstance(n, _ast.FunctionDef) and n.name == name)
        exec(compile(_ast.Module(body=[fn], type_ignores=[]), str(AGENT_PATH), "exec"), ns)
    return ns


def _ast_parse():
    import ast as _ast
    return _ast.parse(AGENT_SRC)


BING_HTML = """
<html><body>
<a href="#main">Skip to content</a>
<a href="https://www.bing.com/images/search?q=x">Images</a>
<a href="https://www.bing.com/maps?q=x">Maps</a>
<ol id="b_results">
  <li class="b_algo" data-id iid=SERP.1><h2 class=""><a target="_blank" href="https://www.bing.com/ck/a?!&amp;&amp;p=1&amp;u=a1aHR0cHM6Ly93d3cuc2VhaGF3a3MuY29tL3RlYW0vcGxheWVycy9qYXhvbi1zbWl0aC1uamlnYmE&amp;ntb=1">Jaxon Smith-Njigba | Seattle Seahawks</a></h2>
      <div class="b_caption"><p>Official team profile with photos and stats.</p></div></li>
  <li class="b_algo"><h2><a href="https://en.wikipedia.org/wiki/Jaxon_Smith-Njigba">Jaxon Smith-Njigba - Wikipedia</a></h2>
      <div class="b_caption"><p>American football wide receiver.</p></div></li>
</ol></body></html>
"""


def test_bing_results_are_parsed_and_its_own_navigation_is_not():
    ns = _load_extractor()
    rows = ns["extract_search_results_from_html"](BING_HTML)
    assert [r["title"] for r in rows] == ["Jaxon Smith-Njigba | Seattle Seahawks", "Jaxon Smith-Njigba - Wikipedia"]
    assert rows[0]["url"].startswith("https://www.seahawks.com/")
    assert "Official team profile" in rows[0]["snippet"]
    for junk in ("Skip to content", "Images", "Maps"):
        assert junk not in [r["title"] for r in rows], f"{junk!r} is Bing's chrome, not a result"


# 11dn: Yahoo, the third engine a long task takes turns with (2026-10-21, from desk-pc: Brave answered 429, Mojeek a captcha)
YAHOO_HTML = """
<div id="web" class="web-res"><ol class="reg searchCenterMiddle"><li class="first">
<div class="dd fst algo algo-sr relsrch Sr" data-b98="1"><div class="compTitle options-toggle"><a class="d-ib va-top" target="_blank"
 href="https://r.search.yahoo.com/_ylt=A2RQ;_ylu=Y29sbw/RV=2/RE=1793834441/RO=10/RU=https%3a%2f%2fwww.linkedin.com%2fjobs%2fengineering-manager-jobs-seattle-wa/RK=2/RS=07lF-">
<div class="d-ib p-abs"><span class="d-ib va-mid"><span class="fc-141414 d-b">LinkedIn</span>https://www.linkedin.com &gt; jobs</span></div>
<h3 class="title"><span class="d-b fz-20">2,000+ Engineering Manager jobs in Seattle - LinkedIn</span></h3></a></div>
<div class="compText aAbs"><p class="fc-dustygray"> Today&rsquo;s top<b> 2,000+</b> Engineering Manager jobs in Seattle. </p></div></div></li>
<li><div class="dd lst algo algo-sr relsrch Sr"><div class="compTitle"><a href="https://r.search.yahoo.com/_ylt=x/RV=2/RU=https%3a%2f%2fwww.indeed.com%2fq-Engineering-Manager-l-Seattle%2c-WA-jobs.html/RK=2/RS=iU-">
<h3 class="title"><span>Engineering Manager jobs in Seattle, WA</span></h3></a></div>
<div class="compText aAbs"><p> Browse<b> 1,232</b> Engineering Manager jobs in Seattle, WA. </p></div></div></li>
<li><div class="dd AlsoTry_M"><a href="https://scout.yahoo.com/chat?p=x">Explore AI results with Yahoo Scout</a></div></li></ol></div>
"""


def test_yahoo_results_are_parsed_through_its_redirect_and_its_own_links_are_not():
    ns = _load_extractor()
    rows = ns["extract_search_results_from_html"](YAHOO_HTML)
    assert [r["url"] for r in rows] == ["https://www.linkedin.com/jobs/engineering-manager-jobs-seattle-wa",
                                        "https://www.indeed.com/q-Engineering-Manager-l-Seattle,-WA-jobs.html"]
    assert rows[0]["title"] == "2,000+ Engineering Manager jobs in Seattle - LinkedIn"
    assert rows[0]["snippet"] == "Today\u2019s top 2,000+ Engineering Manager jobs in Seattle."


def test_the_engines_own_links_are_never_results():
    ns = _load_extractor()
    chrome = ns["is_search_engine_chrome"]
    for url in ("https://www.bing.com/ck/a?!&&p=abc", "https://duckduckgo.com/y.js?ad=1",
                "https://www.google.com/search?q=x", "#main", "javascript:void(0)"):
        assert chrome(url) is True, url
    for url in ("https://www.seahawks.com/players", "https://en.wikipedia.org/wiki/X"):
        assert chrome(url) is False, url


def test_duckduckgo_still_parses_and_wins_when_both_could_match():
    ns = _load_extractor()
    ddg = '<a class="result__a" href="https://example.com/a">Example A</a><a class="result__snippet">About A</a>'
    rows = ns["extract_search_results_from_html"](ddg + BING_HTML)
    assert rows[0]["title"] == "Example A", "the primary engine's own markup takes precedence"


def test_bings_tracking_redirect_is_decoded_or_every_result_looks_like_bing():
    """Bing wraps EVERY result in bing.com/ck/a?...u=a1<base64>. Filtering "engine chrome" by host
    before decoding threw away all ten real results and left only the nav links (2026-09-10)."""
    ns = _load_extractor()
    resolve = ns["resolve_engine_redirect"]
    wrapped = ("https://www.bing.com/ck/a?!&&p=1&u=a1aHR0cHM6Ly93d3cuc2VhaGF3a3MuY29tL3RlYW0v"
               "cGxheWVycy9qYXhvbi1zbWl0aC1uamlnYmE&ntb=1")
    assert resolve(wrapped) == "https://www.seahawks.com/team/players/jaxon-smith-njigba"
    assert ns["is_search_engine_chrome"](resolve(wrapped)) is False
    # a wrapped link to Bing's OWN pages decodes to a relative path and stays filtered
    images = "https://www.bing.com/ck/a?!&&u=a1L2ltYWdlcy9zZWFyY2g_cT14&ntb=1"
    assert ns["is_search_engine_chrome"](resolve(images)) is True
    # untouched when it is not a redirect, and never throws on junk
    assert resolve("https://example.com/x") == "https://example.com/x"
    assert resolve("https://www.bing.com/ck/a?u=a1!!!notbase64!!!").startswith("http")


# ---------------------------------------------------------------- a search box is not a chat box
def _load_query_cleaner():
    import ast as _ast, re as _re, sys
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    tree = _ast.parse(src)
    sys.path.insert(0, str(REPO / "openfist-service"))
    import query_frame   # 11fu a: the frame is stripped before the filler words
    ns = {"re": _re, "query_frame": query_frame}
    for node in _ast.walk(tree):
        if isinstance(node, _ast.Assign) and any(
                isinstance(t, _ast.Name) and t.id.startswith("_SEARCH_") for t in node.targets):
            exec(compile(_ast.Module(body=[node], type_ignores=[]), "openfist_main.py", "exec"), ns)
    fn = next(n for n in _ast.walk(tree) if isinstance(n, _ast.FunctionDef) and n.name == "clean_web_search_query")
    exec(compile(_ast.Module(body=[fn], type_ignores=[]), "openfist_main.py", "exec"), ns)
    return ns["clean_web_search_query"]


def test_the_request_sentence_is_turned_into_a_search_query():
    """Measured on Bing, 2026-09-10: "a new picture of Jaxon Smith-Njigba" returns CNN, Fox News and
    the NYT; "Jaxon Smith-Njigba picture" returns him. The goal sentence was being sent verbatim."""
    clean = _load_query_cleaner()
    assert clean("find a new picture of Jaxon Smith-Njigba") == "Jaxon Smith-Njigba picture"
    assert clean("show me photos of mount rainier") == "mount rainier photo"
    assert clean("search for the latest news on AI") == "news on AI"
    assert clean("look up Seattle weather") == "Seattle weather"
    assert clean("please get me the current bitcoin price") == "bitcoin price"


def test_a_real_question_is_not_mangled_into_keywords():
    clean = _load_query_cleaner()
    for asked in ("what is the capital of France", "how do I replace a bike chain",
                  "Jaxon Smith-Njigba", "why is the sky blue"):
        assert clean(asked) == asked, asked
    assert clean("") == ""
    assert clean("   find   ") .strip() != "", "never return an empty query from a non-empty request"


def test_both_search_sites_clean_the_query_before_building_the_url():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert src.count("clean_web_search_query(") >= 3, "helper plus both call sites"
    for site in src.split('"workflow": "browser.search_and_extract"')[1:]:
        pass
    # the URL for each site must be built from a cleaned query, not the raw goal
    for var in ("encoded_q = quote_plus(query)", "encoded_query = quote_plus(generic_search_query)"):
        at = src.index(var)
        preceding = src[max(0, at - 400):at]
        assert "clean_web_search_query(" in preceding, f"{var} is built from an uncleaned query"


def test_a_primary_engine_that_refuses_outright_still_reaches_the_fallback():
    """2026-09-11: DuckDuckGo stopped answering (HTTP 502 after 20 s) rather than throttling, the
    failed step aborted the whole workflow, and the Bing fallback never ran -- so the planner took
    over and the run cost 101 s. A refused primary must not end the search."""
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    sites = src.split('"workflow": "browser.search_and_extract",')[1:]
    assert len(sites) == 2
    for i, site in enumerate(sites, 1):
        steps = site[:site.index("browser_close")]
        primary = steps[:steps.index("bing.com/search")]
        assert primary.count('"optional": True') >= 2, (
            f"site #{i}: the primary navigate and extract must be optional, or a refusal aborts "
            f"the workflow before the fallback engine is tried")
        fallback = steps[steps.index("bing.com/search"):]
        assert '"optional": True' not in fallback, "the fallback is the last resort; its failure is the answer"
