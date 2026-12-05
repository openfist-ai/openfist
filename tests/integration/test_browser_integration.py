"""A real browser, driven the way a run drives it.

Every bug that reached Alex on 2026-09-07 lived somewhere the rest of the suite does not look: the
other tests read source and assert shapes, so a click that opened a new tab, a keystroke that queued
behind a page poll, and a step that timed out all passed 1355 tests and broke in his hands.

This file opens Chromium, serves a couple of pages, and exercises the actual handlers:
  * a click that opens a NEW TAB -- the view must follow it (he tapped Sign in three times)
  * the owner's typing must really land in the page's field
  * a stale keystroke must be DROPPED, not typed two minutes late into a form he already retyped
  * a busy page must report 503, not hang (an unbounded lock stalled whole runs)
  * a step that times out must still end the run with an answer (three runs died with none)
"""
from __future__ import annotations

import base64
import http.server
import socketserver
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(REPO / "openfist-service"))

pytest.importorskip("playwright", reason="the integration harness needs Playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

import host_control_main as agent  # noqa: E402

WALL = """<!doctype html><html><head><title>Sign in</title></head><body>
<h1>Sign in to continue</h1>
<input id="email" name="email" placeholder="Email or phone">
<input id="pw" name="password" type="password" placeholder="Password">
<a id="go" href="/app.html" target="_blank">Sign in</a>
</body></html>"""

APP = """<!doctype html><html><head><title>Your Orders</title></head><body>
<h1>Your Orders</h1><p>order 1</p></body></html>"""


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):                                    # noqa: N802
        body = APP if self.path.startswith("/app") else WALL
        raw = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_args):                       # keep the suite quiet
        return


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


@pytest.fixture(scope="module")
def site():
    srv = _Server(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture(scope="module")
def browser():
    try:
        pw = sync_playwright().start()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Playwright would not start: {exc}")
    try:
        b = pw.chromium.launch(headless=True)
    except Exception as exc:  # noqa: BLE001
        pw.stop()
        pytest.skip(f"no Chromium available: {exc}")
    yield b
    b.close()
    pw.stop()


@pytest.fixture
def session(browser, site):
    """A browser session shaped exactly like the one a run holds."""
    context = browser.new_context(viewport={"width": 1000, "height": 800})
    page = context.new_page()
    page.goto(site + "/wall.html", wait_until="load")
    sid = "itest-session"
    agent.BROWSER_SESSIONS[sid] = {"session_id": sid, "pw_page": page, "persistent": False}
    yield sid, page, site
    agent.BROWSER_SESSIONS.pop(sid, None)
    context.close()


def _click_element(sid, page, selector):
    """Click through the OWNER relay, using real page coordinates -- the same path his tap takes."""
    box = page.locator(selector).bounding_box()
    assert box, f"no box for {selector}"
    return agent.handle_browser_owner_input({
        "session_id": sid, "action": "click",
        "x": box["x"] + box["width"] / 2, "y": box["y"] + box["height"] / 2,
    })


# --------------------------------------------------------------------------- the view is real

def test_the_view_returns_a_real_png_and_names_the_focused_field(session):
    sid, page, _ = session
    _click_element(sid, page, "#email")
    view = agent.handle_browser_owner_view({"session_id": sid})
    raw = base64.b64decode(view["image_base64"])
    assert raw.startswith(b"\x89PNG"), "the frame must be a real image"
    assert view["viewport"]["width"] == 1000 and view["viewport"]["height"] == 800
    focused = view["focused"]
    assert focused and focused["secret"] is False
    assert "email" in (focused["label"] or "").lower()
    assert focused["width"] > 0 and focused["height"] > 0      # a real box to draw the outline on


def test_a_password_field_is_flagged_secret(session):
    sid, page, _ = session
    _click_element(sid, page, "#pw")
    focused = agent.handle_browser_owner_view({"session_id": sid})["focused"]
    assert focused and focused["secret"] is True
    assert "password" in (focused["label"] or "").lower()


# --------------------------------------------------------------------------- his typing really lands

def test_the_owners_typing_reaches_the_page(session):
    sid, page, _ = session
    _click_element(sid, page, "#email")
    agent.handle_browser_owner_input({"session_id": sid, "action": "type", "text": "adoe99@example.com"})
    assert page.locator("#email").input_value() == "adoe99@example.com"


def test_a_stale_keystroke_is_dropped_and_never_reaches_the_page(session):
    """The bug he watched happen: the code typed itself into the box two minutes late."""
    sid, page, _ = session
    _click_element(sid, page, "#email")
    out = agent.handle_browser_owner_input({
        "session_id": sid, "action": "type", "text": "TOO-LATE",
        "deadline_ms": (__import__("time").time() - 60) * 1000.0,
    })
    assert out["ok"] is False and out["stale"] is True
    assert page.locator("#email").input_value() == "", "a stale keystroke must never reach the field"


# --------------------------------------------------------------------------- a click that opens a new tab

def test_the_view_follows_a_click_that_opens_a_new_tab(session):
    """He tapped Sign in three times because the picture never changed."""
    sid, page, site_url = session
    before = agent.handle_browser_session_tabs({"session_id": sid})
    assert before["count"] == 1
    _click_element(sid, page, "#go")                       # target=_blank -> a NEW tab
    page.wait_for_timeout(700)
    after = agent.handle_browser_session_tabs({"session_id": sid})
    assert after["count"] == 2, "the new tab must be visible to the run"
    # the owner view follows it without being told
    view = agent.handle_browser_owner_view({"session_id": sid})
    assert view["url"].endswith("/app.html"), f"the view stayed on the old tab: {view['url']}"
    assert view["tab_count"] == 2


def test_activating_a_tab_adopts_it_as_the_sessions_page(session):
    """So the RUN continues on the same tab he signed in on."""
    sid, page, _ = session
    _click_element(sid, page, "#go")
    page.wait_for_timeout(700)
    tabs = agent.handle_browser_session_tabs({"session_id": sid})
    target = next(t for t in tabs["tabs"] if t["url"].endswith("/app.html"))
    agent.handle_browser_session_tabs({"session_id": sid, "activate": target["index"]})
    assert agent.BROWSER_SESSIONS[sid]["pw_page"].url.endswith("/app.html")


# --------------------------------------------------------------------------- a busy page must not hang

def test_a_busy_page_reports_503_quickly_instead_of_hanging(session, monkeypatch):
    """An unbounded wait turned one slow step into a stall that killed whole runs."""
    import time as _t
    from fastapi import HTTPException
    sid, _page, _ = session
    monkeypatch.setattr(agent, "PAGE_LOCK_WAIT_SECONDS", 1.0)
    holder_done = threading.Event()

    def _hold():
        with agent.BROWSER_PAGE_LOCK:
            holder_done.wait(timeout=5)

    t = threading.Thread(target=_hold, daemon=True)
    t.start()
    _t.sleep(0.2)
    # Run the call in its own thread: if the lock ever goes unbounded again this test must FAIL,
    # never hang -- a hung test wedges the pre-push hook forever, which is worse than a red one.
    outcome = {}

    def _call():
        try:
            outcome["result"] = agent.dispatch_tool("browser_screenshot", {"session_id": sid})
        except BaseException as exc:                       # noqa: BLE001
            outcome["error"] = exc

    started = _t.perf_counter()
    caller = threading.Thread(target=_call, daemon=True)
    caller.start()
    caller.join(timeout=6.0)
    elapsed = _t.perf_counter() - started
    holder_done.set()
    t.join(timeout=5)
    assert not caller.is_alive(), "a busy page hung instead of reporting -- an unbounded wait is back"
    err = outcome.get("error")
    assert isinstance(err, HTTPException), f"expected a 503, got {outcome!r}"
    assert err.status_code == 503 and "busy" in str(err.detail).lower()
    assert elapsed < 5.0, "it must fail fast, not hang until the client gives up"


# --------------------------------------------------------------------------- a timed-out step, end to end
# The crash he saw three times: "Run #3 finished (failed) without a final response." A page tool hit
# the read timeout and the exception walked out of run_agent. No browser needed -- the point is that
# the timeout is CAUGHT and turned into an answer.

def test_a_timed_out_tool_ends_the_fast_path_with_an_answer_not_an_exception():
    import asyncio
    import httpx
    import openfist_main as service

    calls = {"n": 0}

    async def _always_times_out(tool, args, timeout_seconds):        # noqa: ARG001
        calls["n"] += 1
        raise httpx.ReadTimeout("simulated: the browser was busy")

    workflow = {
        "workflow": "itest",
        "steps": [{"tool": "browser_navigate", "args": {"session_id": "s", "url": "https://example.com"}}],
    }
    # Playwright's sync API keeps an event loop on this thread, so the coroutine gets its own thread.
    box = {}

    def _run():
        loop = asyncio.new_event_loop()
        try:
            box["result"] = loop.run_until_complete(
                service.execute_host_fast_path_workflow(workflow, tool_timeout_seconds=5, llm_model=""))
        except BaseException as exc:                       # noqa: BLE001
            box["error"] = exc
        finally:
            loop.close()

    original = service.runner_execute_tool
    service.runner_execute_tool = _always_times_out
    try:
        worker = threading.Thread(target=_run, daemon=True)
        worker.start()
        worker.join(timeout=30)
    finally:
        service.runner_execute_tool = original
    assert not worker.is_alive(), "the fast path hung on a timing-out tool"
    assert "error" not in box, f"the timeout escaped instead of being handled: {box.get('error')!r}"
    result = box["result"]

    assert calls["n"] >= 1, "the step should have been attempted"
    assert result.get("ok") is False, "a timed-out step is a failed step"
    assert "did not finish" in str(result.get("error", "")), result.get("error")
    # and the reason is in the trace the owner's transcript is built from
    assert any(item.get("reason") == "fast_path_timeout" for item in result.get("trace", []))
