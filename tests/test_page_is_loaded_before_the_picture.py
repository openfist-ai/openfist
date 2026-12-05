"""REQUIREMENTS.md section 11t: never photograph a page that has not loaded.

Stated 2026-09-07, with the evidence attached: "I tested the open amazon and show me my orders
process and it send a screenshot of a blank page. It did not wait until the page was loaded."

The trace showed the whole failure: browser_open, a fixed 5-second sleep, a screenshot of a white
rectangle, `landing: "no page details"`, and then the vision model describing that blank frame as
"the Amazon.com homepage". Three rules come out of it, and each is tested here:
  1. wait on a FACT (the browser window title), not on a sleep;
  2. a blank frame is not evidence -- it is rejected, never delivered and never described;
  3. the window title is the landing signal for the owner's default browser, so the generic
     sign-in detector works there too.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as mod  # noqa: E402


# --------------------------------------------------------------------------- "is it loaded?"

@pytest.mark.parametrize("title", [
    "Loading...", "Loading…", "loading", "", "   ", "New Tab", "about:blank",
    "Loading... - DuckDuckGo", "Untitled", "Connecting…",
])
def test_a_loading_window_is_not_a_loaded_page(title):
    assert not mod.title_says_loaded(title), title


@pytest.mark.parametrize("title", [
    "Your Orders",
    "Amazon.com - Your Account",
    "Orders - Amazon.com - DuckDuckGo",
    "Contact · Breeding Stock - DuckDuckGo",
    "GitHub - notifications",
])
def test_a_real_page_title_counts_as_loaded(title):
    assert mod.title_says_loaded(title), title


def test_the_browser_window_is_picked_out_of_the_window_list():
    windows = {"ok": True, "result": {"ok": True, "windows": [
        {"pid": 1, "process": "Code", "title": "main.py - Visual Studio Code"},
        {"pid": 2, "process": "DuckDuckGo", "title": "Your Orders - DuckDuckGo"},
        {"pid": 3, "process": "Discord", "title": "#general"},
    ]}}
    assert mod.browser_window_title(windows) == "Your Orders - DuckDuckGo"
    assert mod.browser_window_title({"ok": True, "result": {"windows": []}}) == ""
    assert mod.browser_window_title({"nope": 1}) == ""


def test_the_wait_is_on_the_title_and_needs_two_agreeing_readings(monkeypatch):
    import asyncio
    titles = ["Loading...", "Loading...", "Your Orders", "Your Orders"]
    seen = {"n": 0}
    async def fake_tool(tool, args, timeout_seconds):
        assert tool == "window_list"
        i = min(seen["n"], len(titles) - 1); seen["n"] += 1
        return {"ok": True, "result": {"windows": [{"process": "chrome", "title": titles[i]}]}}
    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    async def no_sleep(_): return None
    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    trace: list = []
    title = asyncio.run(mod.wait_for_browser_page(["window_list"], run_id="r", step=0, trace=trace))
    assert title == "Your Orders"
    assert seen["n"] >= 4, "it kept polling while the window said Loading"
    assert trace[-1]["action"] == "browser_page_wait" and trace[-1]["loaded"] is True


def test_the_wait_gives_up_honestly_when_the_page_never_loads(monkeypatch):
    import asyncio
    monkeypatch.setattr(mod, "BROWSER_LOAD_WAIT_SECONDS", 1)
    async def fake_tool(tool, args, timeout_seconds):
        return {"ok": True, "result": {"windows": [{"process": "chrome", "title": "Loading..."}]}}
    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    async def no_sleep(_): return None
    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    trace: list = []
    assert asyncio.run(mod.wait_for_browser_page(["window_list"], run_id="r", step=0, trace=trace)) == ""
    assert trace[-1]["loaded"] is False


# --------------------------------------------------------------------------- a blank frame is not evidence

def test_a_blank_frame_is_recognised_from_what_the_agent_measured():
    assert mod.frame_is_blank({"ok": True, "result": {"result": {"blank": True, "uniform_fraction": 0.99}}})
    assert not mod.frame_is_blank({"ok": True, "result": {"result": {"blank": False, "uniform_fraction": 0.3}}})
    assert not mod.frame_is_blank({"ok": True})   # an agent that never measured is not "blank"


def test_a_blank_frame_is_retried_and_then_refused(monkeypatch):
    import asyncio
    shots = {"n": 0}
    async def fake_tool(tool, args, timeout_seconds):
        if tool == "window_list":
            return {"ok": True, "result": {"windows": [{"process": "chrome", "title": "Your Orders"}]}}
        shots["n"] += 1
        return {"ok": True, "result": {"result": {"blank": True, "image_base64": "A" * 1000}}}
    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    async def no_sleep(_): return None
    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    trace: list = []
    shot, note = asyncio.run(mod.capture_when_loaded(["window_list", "screenshot"], run_id="r", step=0,
                                                     trace=trace, reason="t"))
    assert shot == {}, "a blank frame is never handed back as the picture"
    assert "nothing to show" in note
    assert shots["n"] == 3, "it retried before giving up"
    assert sum(1 for t in trace if t.get("action") == "blank_frame_rejected") == 3


def test_a_painted_frame_is_kept(monkeypatch):
    import asyncio
    async def fake_tool(tool, args, timeout_seconds):
        if tool == "window_list":
            return {"ok": True, "result": {"windows": [{"process": "chrome", "title": "Your Orders"}]}}
        return {"ok": True, "result": {"result": {"blank": False, "image_base64": "A" * 1000}}}
    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    async def no_sleep(_): return None
    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    trace: list = []
    shot, note = asyncio.run(mod.capture_when_loaded(["window_list", "screenshot"], run_id="r", step=0,
                                                     trace=trace, reason="t"))
    assert shot.get("ok") and "captured" in note and "Your Orders" in note


# --------------------------------------------------------------------------- what the owner is told

def test_a_page_that_never_painted_is_reported_as_such_not_described():
    trace = [{"action": "browser_page_wait", "title": "Loading...", "loaded": False}]
    landing = mod.landing_after_fast_path(trace)
    assert landing.startswith("STILL LOADING")
    # ...and only when there is no picture to show; a painted frame outranks the title (below).
    text = mod.fast_path_response_text("https://www.amazon.com/your-orders/orders", landing, captured=False)
    assert "had not finished loading" in text and "nothing worth showing" in text


def test_the_window_title_is_the_landing_for_the_default_browser():
    trace = [{"action": "browser_page_wait", "title": "Your Orders", "loaded": True}]
    assert mod.landing_after_fast_path(trace) == "title: Your Orders"
    signin = [{"action": "browser_page_wait", "title": "Amazon Sign-In", "loaded": True}]
    assert mod.landing_after_fast_path(signin).startswith("SIGN-IN PAGE"), "11s works on the default browser too"


def test_the_agent_measures_blankness_at_capture():
    src = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    assert "def frame_uniformity(" in src and "BLANK_FRAME_FRACTION" in src
    assert "result.update(frame_uniformity(image))" in src, "every screenshot reports whether it is blank"


def test_the_fallback_waits_instead_of_sleeping():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    body = src[src.index("async def owner_browser_fallback("):src.index("async def agent_browser_page_screenshot(")]
    assert "capture_when_loaded(" in body
    assert "await asyncio.sleep(5.0)" not in body, "the fixed sleep is what produced the blank screenshot"


# --------------------------------------------------------------------------- the RIGHT window
# 2026-09-07, second attempt: the wait settled on the title of the tab that was already open
# ("Upload · Breeding Stock - DuckDuckGo") while photographing the Amazon page. A loaded title is
# not enough; it has to be the page we opened.

def test_the_site_naming_itself_settles_it():
    assert mod.title_mentions_site("Your Orders - Amazon.com", "https://www.amazon.com/your-orders/orders")
    assert mod.title_mentions_site("Amazon Sign-In", "https://amazon.com/ap/signin")
    assert not mod.title_mentions_site("Upload · Breeding Stock - DuckDuckGo", "https://www.amazon.com/your-orders")
    assert not mod.title_mentions_site("", "https://www.amazon.com")


def test_the_stale_tab_title_is_not_accepted_as_the_new_page(monkeypatch):
    import asyncio
    baseline = "Upload · Breeding Stock - DuckDuckGo"
    titles = [baseline, baseline, baseline, "Your Orders - Amazon.com - DuckDuckGo"]
    seen = {"n": 0}
    async def fake_tool(tool, args, timeout_seconds):
        i = min(seen["n"], len(titles) - 1); seen["n"] += 1
        return {"ok": True, "result": {"windows": [{"process": "DuckDuckGo", "title": titles[i]}]}}
    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    async def no_sleep(_): return None
    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    trace: list = []
    title = asyncio.run(mod.wait_for_browser_page(["window_list"], run_id="r", step=0, trace=trace,
                                                  baseline_title=baseline,
                                                  url="https://www.amazon.com/your-orders/orders"))
    assert title == "Your Orders - Amazon.com - DuckDuckGo"
    assert trace[-1]["loaded"] is True and trace[-1]["baseline"] == baseline


def test_a_page_that_does_not_name_the_site_still_settles_on_two_agreeing_reads(monkeypatch):
    import asyncio
    titles = ["Old Tab", "Order history", "Order history"]
    seen = {"n": 0}
    async def fake_tool(tool, args, timeout_seconds):
        i = min(seen["n"], len(titles) - 1); seen["n"] += 1
        return {"ok": True, "result": {"windows": [{"process": "chrome", "title": titles[i]}]}}
    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    async def no_sleep(_): return None
    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    trace: list = []
    title = asyncio.run(mod.wait_for_browser_page(["window_list"], run_id="r", step=0, trace=trace,
                                                  baseline_title="Old Tab", url="https://intranet.example.com/reports"))
    assert title == "Order history"


def test_the_baseline_is_read_before_the_browser_is_opened():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    body = src[src.index("async def owner_browser_fallback("):src.index("async def agent_browser_page_screenshot(")]
    assert body.index("baseline_title = await current_browser_title(") < body.index('tool="browser_open"'), \
        "the baseline must be read BEFORE the new page is opened, or it is the new page"
    assert "baseline_title=baseline_title, url=url" in body


def test_a_painted_frame_outranks_a_stale_title():
    """2026-09-07: the answer said 'it had not finished loading' while attaching a perfectly good
    screenshot of the orders page -- and the verifier rejected the run for contradicting itself.
    The picture is the evidence; the window title is only a hint about when to take it."""
    landing = "STILL LOADING -- the page had not finished loading; title: Loading..."
    with_picture = mod.fast_path_response_text("https://x/y", landing, captured=True)
    assert "not finished loading" not in with_picture and "screenshot is attached" in with_picture
    without = mod.fast_path_response_text("https://x/y", landing, captured=False)
    assert "had not finished loading" in without and "nothing worth showing" in without


def test_a_page_that_is_already_open_is_accepted_rather_than_waited_out(monkeypatch):
    """browser_open reuses an existing tab. If the same LOADED title persists, the page was
    already there -- accept it instead of burning the whole timeout (2026-09-07: 40 s wasted)."""
    import asyncio
    baseline = "Your Orders - DuckDuckGo"
    reads = {"n": 0}
    async def fake_tool(tool, args, timeout_seconds):
        reads["n"] += 1
        return {"ok": True, "result": {"windows": [{"process": "DuckDuckGo", "title": baseline}]}}
    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    async def no_sleep(_): return None
    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    trace: list = []
    title = asyncio.run(mod.wait_for_browser_page(["window_list"], run_id="r", step=0, trace=trace,
                                                  baseline_title=baseline,
                                                  url="https://www.amazon.com/your-orders/orders"))
    assert title == baseline and trace[-1]["loaded"] is True
    assert reads["n"] <= 6, "it settled quickly instead of polling for the full timeout"
