"""Playwright's sync API is thread-bound; FastAPI's sync endpoints are not.

Regression test for the crash in evaluation/host-control.log (2026-09-04):

    greenlet.error: cannot switch to a different thread (which happens to have exited)
      ... _launch_persistent_context -> launch_persistent_context -> _dispatcher_fiber.switch()

The first browser_session_open ran on an anyio worker thread and succeeded; that thread was later
recycled, and every subsequent browser call died because the cached Playwright objects belonged to a
thread that no longer existed. The service saw an opaque HTTP 500 and the agent spent 20 steps
re-trying a tool that could never work again.
"""
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host-control-agent"))
import host_control_main as h  # noqa: E402


class ThreadBoundResource:
    """Stands in for a Playwright object: usable only from the thread that created it."""

    def __init__(self):
        # the Thread OBJECT, not get_ident(): CPython recycles thread ids once a thread exits, so ids
        # compare equal across different threads and the test would silently pass
        self.owner = threading.current_thread()
        self.uses = 0

    def use(self):
        if threading.current_thread() is not self.owner:
            raise RuntimeError("cannot switch to a different thread (which happens to have exited)")
        self.uses += 1
        return "ok"


def test_the_bug_is_real_without_the_fix():
    """Sanity: a thread-bound object really does break when each call gets a fresh worker thread."""
    holder = {}

    def create_then_use():
        holder.setdefault("res", ThreadBoundResource())
        return holder["res"].use()

    with ThreadPoolExecutor(max_workers=1) as pool_a:
        assert pool_a.submit(create_then_use).result() == "ok"
    with ThreadPoolExecutor(max_workers=1) as pool_b:      # the first worker thread has now exited
        with pytest.raises(RuntimeError, match="different thread"):
            pool_b.submit(create_then_use).result()


def test_playwright_thread_keeps_one_owner_across_calls():
    """The fix: every call is funnelled onto the same long-lived thread, so the object stays usable."""
    holder = {}

    def create_then_use():
        holder.setdefault("res", ThreadBoundResource())
        return holder["res"].use()

    seen_threads = set()

    def caller():
        seen_threads.add(threading.current_thread())
        return h.run_on_playwright_thread(create_then_use)

    # simulate FastAPI: a different (short-lived) worker thread per request
    for _ in range(5):
        with ThreadPoolExecutor(max_workers=1) as request_thread:
            assert request_thread.submit(caller).result() == "ok"

    assert len(seen_threads) == 5, "the test itself must use a fresh calling thread each time"
    assert holder["res"].uses == 5
    assert holder["res"].owner not in seen_threads, "work must not run on the calling thread"


def test_nested_calls_run_inline_and_do_not_deadlock():
    """browser_session_open calls browser_navigate internally; a one-worker executor would deadlock if the
    nested call were submitted instead of run inline."""

    def inner():
        return threading.current_thread()

    def outer():
        assert h._on_playwright_thread()
        return (threading.current_thread(), h.run_on_playwright_thread(inner))

    outer_tid, inner_tid = h.run_on_playwright_thread(outer)
    assert outer_tid == inner_tid


def test_browser_tools_are_dispatched_onto_the_playwright_thread(monkeypatch):
    recorded = {}

    def fake_open(args):
        recorded["thread"] = threading.current_thread().name
        recorded["on_pw"] = h._on_playwright_thread()
        return {"ok": True}

    monkeypatch.setattr(h, "handle_browser_session_open", fake_open)
    with ThreadPoolExecutor(max_workers=1) as request_thread:
        out = request_thread.submit(h.dispatch_tool, "browser_session_open", {}).result()
    assert out == {"ok": True}
    assert recorded["on_pw"] is True
    assert recorded["thread"].startswith("openfist-playwright")


def test_non_browser_tools_stay_on_the_calling_thread(monkeypatch):
    recorded = {}

    def fake_process_list(args):
        recorded["on_pw"] = h._on_playwright_thread()
        return {"ok": True, "processes": []}

    monkeypatch.setattr(h, "handle_process_list", fake_process_list)
    h.dispatch_tool("process_list", {})
    assert recorded["on_pw"] is False


def test_a_wedged_playwright_call_times_out_instead_of_hanging(monkeypatch):
    monkeypatch.setattr(h, "PLAYWRIGHT_CALL_TIMEOUT_SECONDS", 1)
    done = threading.Event()

    def slow():
        done.wait(30)

    with pytest.raises(h.HTTPException) as exc:
        h.run_on_playwright_thread(slow)
    assert exc.value.status_code == 504
    assert "timed out" in exc.value.detail
    done.set()
