"""11fv (REQUIREMENTS 11fv, PLAN 10ax) -- the chat box in a real browser: Enter makes a new line, only Send sends, and
dictation puts words in the box without sending anything.

The real index.html and its scripts are served to headless Chromium from disk (every /api call answered by a stub
here), with Chromium's fake microphone. The transcriber is a fake endpoint: what is tested is the page -- the audio
goes to /api/voice/transcribe, the words land at the cursor, and no message leaves.

Set OPENFIST_UI_SHOTS=<folder> to keep screenshots of the composer at 390 px and 1440 px.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
STATIC = REPO / "openfist-service" / "static"
sys.path.insert(0, str(REPO / "openfist-service"))
import static_assets  # noqa: E402  11fv.5: the browser gets what the service serves, nothing more

pytest.importorskip("playwright", reason="the browser checks need Playwright")
from playwright.sync_api import sync_playwright  # noqa: E402

BASE = "http://localhost:8765"          # never contacted: every request is answered by the route below
SPOKEN = "hello from dictation"
STUBS = {"/api/setup/status": {"setup_completed": True}}   # the first-run wizard would cover the page
SSE = ('event: final\ndata: {"ok": true, "run_id": 1, "final_response": "ok", "trace": []}\n\n'
       'event: done\ndata: {"ok": true}\n\n')


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(headless=True, args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        except Exception as exc:  # noqa: BLE001 -- no Chromium for Playwright on this machine
            pytest.skip(f"no Chromium for Playwright here: {exc}")
        yield b
        b.close()


def _open(browser, width, height, calls):
    ctx = browser.new_context(viewport={"width": width, "height": height})
    page = ctx.new_page()

    def handle(route):
        req = route.request
        path = req.url[len(BASE):].split("?")[0] if req.url.startswith(BASE) else ""
        if path in ("/", "/index.html"):
            html = (STATIC / "index.html").read_text(encoding="utf-8").replace("__UI_VERSION__", "test")
            return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
        if path.startswith("/static/"):
            # 11fv.5: the service's own rule, so a script the service would 404 is a 404 here too (dictation.js was)
            found = static_assets.asset(STATIC, path[len("/static/"):])
            if found is None:
                return route.fulfill(status=404, body="")
            return route.fulfill(status=200, content_type=found[1], body=found[0])
        if path.startswith("/api/"):
            calls.append((req.method, path))
            if path == "/api/voice/transcribe":
                return route.fulfill(status=200, content_type="application/json", body=json.dumps({"text": SPOKEN}))
            if path.startswith("/api/agent") and req.method == "POST":
                return route.fulfill(status=200, content_type="text/event-stream", body=SSE)
            body = STUBS.get(path, {})
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        return route.fulfill(status=204, body="")      # fonts, CDN scripts: nothing

    page.route("**/*", handle)
    page.goto(BASE + "/")
    page.wait_for_selector("#goal")
    page.wait_for_timeout(300)
    return ctx, page


def _sent(calls):
    return [c for c in calls if c[0] == "POST" and c[1].startswith("/api/agent") and c[1] != "/api/agent/stop"]


def _shot(page, name):
    folder = os.getenv("OPENFIST_UI_SHOTS", "").strip()
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(folder) / name), full_page=False)


@pytest.mark.parametrize("width, height", [(1440, 900), (390, 844)])
def test_enter_makes_a_new_line_and_only_send_sends(browser, width, height):
    calls = []
    ctx, page = _open(browser, width, height, calls)
    try:
        assert page.is_disabled("#sendBtn")                                    # nothing to send yet
        page.click("#goal")
        page.keyboard.type("line one")
        page.keyboard.press("Enter")
        page.keyboard.type("line two")
        page.keyboard.press("Shift+Enter")
        page.keyboard.type("line three")
        page.wait_for_timeout(300)
        assert page.input_value("#goal") == "line one\nline two\nline three"
        assert _sent(calls) == []                                              # Enter never sends
        assert page.get_attribute("#sendBtn", "aria-label") == "Send"          # always a Send button
        _shot(page, f"composer-{width}.png")
        page.click("#sendBtn")
        page.wait_for_function("() => document.getElementById('goal').value === ''", timeout=5000)
        page.wait_for_timeout(300)
        assert len(_sent(calls)) == 1, calls
        assert "line one" in page.inner_text("#chatHistory")
    finally:
        ctx.close()


def test_ctrl_enter_is_a_keyboard_way_to_send(browser):
    calls = []
    ctx, page = _open(browser, 1440, 900, calls)
    try:
        page.click("#goal")
        page.keyboard.type("send me")
        page.keyboard.press("Control+Enter")
        page.wait_for_function("() => document.getElementById('goal').value === ''", timeout=5000)
        page.wait_for_timeout(300)
        assert len(_sent(calls)) == 1, calls
    finally:
        ctx.close()


def test_the_composer_fits_a_phone_and_a_desktop(browser):
    for width, height in ((390, 844), (1440, 900)):
        ctx, page = _open(browser, width, height, [])
        try:
            boxes = {sel: page.locator(sel).bounding_box() for sel in ("#goal", "#dictateBtn", "#sendBtn")}
            assert all(boxes.values()), boxes                                   # all three are on screen
            for sel, b in boxes.items():
                assert b["x"] >= 0 and b["x"] + b["width"] <= width + 1, (width, sel, b)
            assert boxes["#goal"]["width"] >= (150 if width < 640 else 400), (width, boxes["#goal"])
            mid = boxes["#goal"]["y"] + boxes["#goal"]["height"] / 2
            for sel in ("#dictateBtn", "#sendBtn"):                            # one row: [input] [dictate] [send]
                b = boxes[sel]
                assert b["y"] <= mid <= b["y"] + b["height"] + 30, (width, sel, b, boxes["#goal"])
        finally:
            ctx.close()


def test_dictation_inserts_words_at_the_cursor_and_sends_nothing(browser):
    calls = []
    ctx, page = _open(browser, 390, 844, calls)
    try:
        page.click("#goal")
        page.keyboard.type("Please  thanks")
        page.evaluate("() => { const g = document.getElementById('goal'); g.setSelectionRange(7, 7); }")   # between the spaces
        page.click("#dictateBtn")
        page.wait_for_function("() => document.getElementById('dictateBtn').getAttribute('aria-pressed') === 'true'", timeout=5000)
        assert "Listening" in page.inner_text("#dictateNote")                  # it says it is listening
        page.wait_for_timeout(2500)                                             # the fake microphone beeps
        if page.get_attribute("#dictateBtn", "aria-pressed") == "true":
            page.click("#dictateBtn")                                            # tap again to finish
        page.wait_for_function(f"() => document.getElementById('goal').value.includes('{SPOKEN}')", timeout=8000)
        assert page.input_value("#goal") == f"Please {SPOKEN} thanks"
        assert ("POST", "/api/voice/transcribe") in calls                       # OpenFist's own Whisper
        assert _sent(calls) == []                                                # nothing was sent
        assert page.get_attribute("#dictateBtn", "aria-pressed") == "false"
        assert page.is_enabled("#sendBtn")                                       # his to send
    finally:
        ctx.close()


def test_dictation_says_why_when_there_is_no_microphone(browser):
    calls = []
    ctx, page = _open(browser, 1440, 900, calls)
    try:
        page.evaluate("() => { Object.defineProperty(navigator, 'mediaDevices', { value: undefined, configurable: true }); }")
        page.click("#dictateBtn")
        page.wait_for_timeout(200)
        assert "microphone" in page.inner_text("#dictateNote").lower()
        assert ("POST", "/api/voice/transcribe") not in calls
    finally:
        ctx.close()



@pytest.mark.parametrize("width,height", [(390, 844), (1440, 900)])
def test_voice_mode_turns_on_from_its_button_and_opens_the_voice_socket(browser, width, height):
    """11fv.5: Voice mode, a spoken conversation, is the Voice button (behind "+" on a phone); Dictate is the mic beside
    Send. On, it asks the voice service for its voices, opens the microphone and dials /ws/voice."""
    calls = []
    STUBS["/api/voice/voices"] = {"voices": [{"id": "v1", "name": "Voice", "language": "en-US", "gender": "female"}]}
    ctx, page = _open(browser, width, height, calls)
    try:
        if not page.is_visible("#voiceModeBtn"):
            page.click("#moreActionsBtn")                                        # the phone keeps it behind "+"
        # The page's own sockets, recorded in the page: Playwright 1.52 on Windows reports no "websocket" event for one
        # that cannot connect (nothing listens here), while 1.5x on Linux does.
        page.evaluate("""() => { const W = window.WebSocket; window.__sockets = [];
            function Rec(url, protocols) { window.__sockets.push(String(url));
                return protocols === undefined ? new W(url) : new W(url, protocols); }
            Rec.prototype = W.prototype; ['CONNECTING', 'OPEN', 'CLOSING', 'CLOSED'].forEach(k => { Rec[k] = W[k]; });
            window.WebSocket = Rec; }""")
        page.click("#voiceModeBtn")                                              # the microphone opens, then the socket
        try:
            page.wait_for_function("() => window.__sockets.some(u => u.split('?')[0].endsWith('/ws/voice'))", timeout=10000)
        except Exception as exc:  # noqa: BLE001 -- say what the page said instead of a bare timeout
            raise AssertionError(f"no /ws/voice socket: {exc}; chat: {page.inner_text('#chatHistory')[-300:]!r}")
        assert page.get_attribute("#voiceModeBtn", "aria-pressed") == "true"
        assert page.evaluate("() => VoiceSystem.isListening") is True
        assert ("GET", "/api/voice/voices") in calls
        assert _sent(calls) == []
        page.click("#voiceModeBtn")                                              # and off again
        page.wait_for_function("() => document.getElementById('voiceModeBtn').getAttribute('aria-pressed') === 'false'",
                               timeout=5000)
    finally:
        STUBS.pop("/api/voice/voices", None)
        ctx.close()

def test_the_task_boxes_make_a_new_line_on_enter(browser):
    calls = []
    ctx, page = _open(browser, 1440, 900, calls)
    try:
        assert page.evaluate("() => document.getElementById('tasksNewGoal').tagName") == "TEXTAREA"
        fire = ("(ctrl) => document.getElementById('tasksNewGoal').dispatchEvent(new KeyboardEvent('keydown', "
                "{key: 'Enter', ctrlKey: ctrl, bubbles: true, cancelable: true}))")
        page.evaluate("() => { document.getElementById('tasksNewGoal').value = 'find me a job'; }")
        page.evaluate(fire, False)
        page.wait_for_timeout(300)
        assert not [c for c in calls if c == ("POST", "/api/tasks")]
        page.evaluate(fire, True)
        page.wait_for_timeout(500)
        assert [c for c in calls if c == ("POST", "/api/tasks")]
    finally:
        ctx.close()
