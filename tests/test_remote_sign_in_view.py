"""REQUIREMENTS.md section 11z-B: the interactive remote sign-in VIEW.

Stated 2026-09-07: "Do both A and B. Do A first, followed by B... I need remote, fully functional
ability through the openfist app." B is completing the one-time sign-in from the phone: OpenFist
streams the page into the pop-up and forwards the OWNER's own taps and keystrokes. The owner types;
OpenFist is the transport; the AI never types a credential (11v). The AI's own path to the owner
relay is hard-refused, and the relay only works while a run is actually waiting on the owner.
"""
from __future__ import annotations

import asyncio
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
AGENT = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
HTML = (REPO / "openfist-service" / "static" / "index.html").read_text(encoding="utf-8")
JS = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")

sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as mod  # noqa: E402
SERVICE = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- the host agent: owner view + input

def test_the_host_agent_has_owner_view_and_input_handlers():
    assert "def handle_browser_owner_view(" in AGENT
    assert "def handle_browser_owner_input(" in AGENT
    assert 'if tool == "browser_owner_view":' in AGENT
    assert 'if tool == "browser_owner_input":' in AGENT


def test_owner_view_returns_a_frame_and_the_viewport_for_coordinate_mapping():
    fn = AGENT[AGENT.index("def handle_browser_owner_view("):AGENT.index("def handle_browser_owner_input(")]
    assert "page.screenshot(full_page=False)" in fn
    assert "page.viewport_size" in fn
    assert '"image_base64"' in fn and '"viewport"' in fn


def test_owner_input_forwards_the_owners_click_type_key_and_scroll():
    fn = AGENT[AGENT.index("def handle_browser_owner_input("):AGENT.index("def handle_run_script(")]
    assert 'action == "click"' in fn and "page.mouse.click(" in fn
    assert 'action == "type"' in fn and "page.keyboard.type(" in fn
    assert 'action == "key"' in fn and "page.keyboard.press(" in fn
    assert 'action == "scroll"' in fn and "page.mouse.wheel(" in fn


def test_the_owner_tools_are_released_and_in_the_desktop_assist_profile():
    released = AGENT[AGENT.index("RELEASED_HOST_CONTROL_TOOLS"):AGENT.index("def parse_bool(")]
    assert '"browser_owner_view"' in released and '"browser_owner_input"' in released
    da = AGENT[AGENT.index('"desktop_assist": {'):AGENT.index('"browser_operator": {')]
    assert '"browser_owner_view"' in da and '"browser_owner_input"' in da


# --------------------------------------------------------------------------- the AI can never drive the owner relay

def test_the_ai_planner_path_is_hard_refused_for_owner_tools():
    # runner_execute_tool is the planner's path. It must refuse the owner relay before any network.
    for tool in ("browser_owner_input", "browser_owner_view"):
        result = asyncio.run(mod.runner_execute_tool(tool, {"action": "type", "text": "hunter2"}, 5))
        assert result.get("ok") is False, tool
        assert result.get("refused") == "owner_only", tool


def test_owner_execute_tool_only_serves_the_two_owner_tools():
    # the owner relay helper must refuse to proxy anything but the two owner tools
    with pytest.raises(mod.HTTPException):
        asyncio.run(mod.owner_execute_tool("browser_screenshot", {}, 5))


# --------------------------------------------------------------------------- the relay only works during a sign-in

def test_the_view_only_resolves_a_session_while_a_sign_in_is_waiting():
    # nothing waiting -> refuse
    with pytest.raises(mod.HTTPException):
        mod._pending_sign_in_session("", "")
    # a waiting sign-in -> its session resolves, by run_id or by matching session_id
    mod.open_pending_input("run-B", kind="sign_in", prompt="x", session_id="sess-B", site="example.com")
    try:
        assert mod._pending_sign_in_session("", "run-B") == "sess-B"
        assert mod._pending_sign_in_session("sess-B", "") == "sess-B"
        with pytest.raises(mod.HTTPException):
            mod._pending_sign_in_session("a-different-session", "run-B")
    finally:
        mod.clear_pending_input("run-B")
    # answered, not waiting -> refuse again
    mod.open_pending_input("run-C", kind="sign_in", prompt="x", session_id="sess-C")
    mod.resolve_pending_input("run-C", "continue")
    try:
        with pytest.raises(mod.HTTPException):
            mod._pending_sign_in_session("", "run-C")
    finally:
        mod.clear_pending_input("run-C")


def test_the_service_exposes_the_sign_in_view_and_input_endpoints():
    assert '@app.get("/api/agent/sign-in-view")' in SERVICE
    assert '@app.post("/api/agent/sign-in-input")' in SERVICE
    assert "_OWNER_ONLY_TOOLS" in SERVICE
    post = SERVICE[SERVICE.index('@app.post("/api/agent/sign-in-input")'):]
    for act in ("click", "type", "key", "scroll"):
        assert act in post[:900], act


# --------------------------------------------------------------------------- the pop-up shows the page and forwards input

def test_the_popup_has_the_live_view_and_type_controls():
    assert 'id="signInLive"' in HTML and 'id="signInView"' in HTML
    assert 'id="signInHere"' in HTML and 'id="signInTypeField"' in HTML and 'id="signInSend"' in HTML
    assert 'class="btn-ghost signin-key" data-key="Enter"' in HTML
    assert 'data-key="Backspace"' in HTML


def test_the_view_polls_and_maps_a_tap_to_page_coordinates():
    assert "async function refreshSignInView(" in JS
    assert "/api/agent/sign-in-view" in JS
    fn = JS[JS.index("function wireSignInLiveOnce("):]
    # a tap on the streamed image maps to viewport pixels and forwards a click
    assert "getBoundingClientRect()" in fn
    assert "signInViewMeta.viewport" in fn
    assert "action: 'click'" in fn


def test_typing_forwards_the_owners_keystrokes_not_the_ais():
    assert "async function sendSignInInput(" in JS
    assert "/api/agent/sign-in-input" in JS
    assert "action: 'type'" in JS and "action: 'key'" in JS
    # closing or minimising the pop-up stops the background stream
    assert JS.count("stopSignInLiveView()") >= 2


# --------------------------------------------------------------------------- which field am I typing into?
# Asked 2026-09-07 on first use: "There's a spot for a password. Where does my username go?" The one
# box types into whatever field the owner tapped -- so the UI has to SAY which field that is.

def test_the_view_reports_which_field_the_owners_tap_landed_in():
    fn = AGENT[AGENT.index("def handle_browser_owner_view("):AGENT.index("def handle_browser_owner_input(")]
    assert "document.activeElement" in fn
    assert "getBoundingClientRect()" in fn
    assert "'password'" in fn or '"password"' in fn        # a secret field is flagged as one
    assert '"focused"' in fn
    # the service hands it to the UI
    view = SERVICE[SERVICE.index('@app.get("/api/agent/sign-in-view")'):SERVICE.index('@app.post("/api/agent/sign-in-input")')]
    assert '"focused"' in view


def test_the_popup_names_the_focused_field_and_outlines_it_on_the_page():
    assert 'id="signInFocus"' in HTML and 'id="signInFocusBox"' in HTML
    assert "function renderSignInFocus(" in JS
    fn = JS[JS.index("function renderSignInFocus("):JS.index("function startSignInLiveView(")]
    assert "Typing into: " in fn                    # the caption answers "where does this go?"
    assert "el.focusBox.style.left" in fn           # and the page shows the box it will land in
    assert "signInViewMeta.viewport" in fn          # scaled from page pixels to the displayed image


def test_the_steps_are_spelled_out_and_the_box_is_not_labelled_password_only():
    steps = HTML[HTML.index('class="signin-steps"'):HTML.index('id="signInFocus"')]
    assert "username" in steps and "password" in steps      # both, in order, as numbered steps
    # the generic relay must not advertise itself as a password box
    assert 'placeholder="Type here (your password too)"' not in HTML
    assert 'placeholder="Tap a field above first"' in HTML


def test_a_password_field_masks_what_the_owner_types_and_the_eye_toggles_it():
    fn = JS[JS.index("function renderSignInFocus("):JS.index("function startSignInLiveView(")]
    assert "f.secret ? 'password' : 'text'" in fn           # auto-mask on a real password field
    assert 'id="signInMask"' in HTML
    assert "signInMaskManual" in JS                          # the eye wins until the field changes


# --------------------------------------------------------------------------- every hop must allow the tool
# 2026-09-07, first live use: the view showed "Could not load the page: HTTP 502". The tool was
# registered on the host agent and refused by the RUNNER, which has its own allow-list -- a third
# layer nobody updated. A call crosses service -> runner -> host agent, and EVERY hop gates the name.

def _service_owner_tools() -> set:
    line = SERVICE[SERVICE.index("_OWNER_ONLY_TOOLS = {"):]
    return set(re.findall(r'"([a-z0-9_]+)"', line[:line.index("}") + 1]))


def test_every_owner_tool_is_allowed_at_every_hop_it_crosses():
    tools = _service_owner_tools()
    assert tools, "the service must define _OWNER_ONLY_TOOLS"
    runner = (REPO / "openfist-runner" / "runner_main.py").read_text(encoding="utf-8")
    i = runner.index("RELEASED_HOST_TOOLS")
    runner_allowed = set(re.findall(r'"([a-z0-9_]+)"', runner[i:runner.index("}", runner.index("{", i))]))
    released = set(re.findall(r'"([a-z0-9_]+)"', AGENT[AGENT.index("RELEASED_HOST_CONTROL_TOOLS"):AGENT.index("def parse_bool(")]))
    profile = set(re.findall(r'"([a-z0-9_]+)"', AGENT[AGENT.index('"desktop_assist": {'):AGENT.index('"browser_operator": {')]))
    for tool in sorted(tools):
        assert tool in runner_allowed, f"{tool} missing from the runner's RELEASED_HOST_TOOLS (503/502 at the runner)"
        assert tool in released, f"{tool} missing from the host agent's RELEASED_HOST_CONTROL_TOOLS"
        assert tool in profile, f"{tool} missing from the host agent's desktop_assist trust profile"


def test_the_runner_never_allows_a_tool_the_host_agent_has_not_released():
    """The runner is a transport gate and must not be wider than the agent it proxies to."""
    runner = (REPO / "openfist-runner" / "runner_main.py").read_text(encoding="utf-8")
    i = runner.index("RELEASED_HOST_TOOLS")
    runner_allowed = set(re.findall(r'"([a-z0-9_]+)"', runner[i:runner.index("}", runner.index("{", i))]))
    released = set(re.findall(r'"([a-z0-9_]+)"', AGENT[AGENT.index("RELEASED_HOST_CONTROL_TOOLS"):AGENT.index("def parse_bool(")]))
    assert not (runner_allowed - released), f"runner allows tools the agent has not released: {sorted(runner_allowed - released)}"


def test_the_owner_tools_are_in_every_copy_of_the_allow_list():
    """The runner allow-list is duplicated in four tracked places and pinned again in each user's
    .env. A value in .env wins over the compose default, so a list written earlier silently disables
    every tool added since -- the 2026-09-05 gpu_status incident, and the 2026-09-07 HTTP 502 here."""
    tools = _service_owner_tools()
    example = (REPO / ".env.example").read_text(encoding="utf-8")
    compose = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    ex_line = next(l for l in example.splitlines() if l.startswith("OPENFIST_ALLOWED_HOST_TOOLS="))
    co_line = next(l for l in compose.splitlines() if "OPENFIST_ALLOWED_HOST_TOOLS:" in l)
    for tool in sorted(tools):
        assert tool in ex_line, f"{tool} missing from .env.example OPENFIST_ALLOWED_HOST_TOOLS"
        assert tool in co_line, f"{tool} missing from the docker-compose.yml default"


def test_an_existing_install_self_heals_because_the_installer_reconciles_from_the_runner():
    """A user whose .env pins an older list must not stay broken after an update. install.py reads
    the runner's RELEASED_HOST_TOOLS and adds anything newly released into their .env."""
    install = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")
    assert "def reconcile_host_tool_allowlists(" in install
    assert "reconcile_host_tool_allowlists(current, report)" in install   # actually called
    assert "RELEASED_HOST_TOOLS" in install                               # sourced from the runner


# --------------------------------------------------------------------------- the run must not fight the owner
# 2026-09-07, second live run: username and password went through, the verification code came back
# "Input failed", and ~2 minutes later the code typed ITSELF into the box on the PC. The run's
# sign-in wait loop was scraping the same page ~5x/sec with a 15s browser_wait; Playwright is
# single-threaded per page, so the owner's keystroke queued behind it and applied late.

def test_the_page_has_one_lock_and_the_long_poller_yields_it_between_polls():
    assert "BROWSER_PAGE_LOCK = threading.RLock()" in AGENT
    wait = AGENT[AGENT.index("def handle_browser_wait("):AGENT.index("def handle_browser_extract(")]
    assert "with BROWSER_PAGE_LOCK:" in wait, "browser_wait must take the lock per poll"
    assert "refresh_playwright_document(session)" in wait
    # released before the sleep, so the owner gets a slot within one poll interval
    assert wait.index("with BROWSER_PAGE_LOCK:") < wait.index("time.sleep(poll_ms")


def test_owner_view_and_input_take_the_same_lock():
    view = AGENT[AGENT.index("def handle_browser_owner_view("):AGENT.index("def handle_browser_owner_input(")]
    inp = AGENT[AGENT.index("def handle_browser_owner_input("):AGENT.index("def handle_run_script(")]
    assert "BROWSER_PAGE_LOCK.acquire(" in view and "BROWSER_PAGE_LOCK.release()" in view
    assert "BROWSER_PAGE_LOCK.acquire(" in inp and "BROWSER_PAGE_LOCK.release()" in inp


def test_a_keystroke_that_waited_too_long_is_dropped_not_typed_late():
    """The code typing itself into the box two minutes later is the bug. A stale keystroke must never
    reach the page -- by then the owner has retyped, and a second one-time code is garbage."""
    inp = AGENT[AGENT.index("def handle_browser_owner_input("):AGENT.index("def handle_run_script(")]
    assert "deadline_ms" in inp
    assert '"stale": True' in inp
    # the drop happens BEFORE any page action
    assert inp.index("deadline_ms") < inp.index('action == "click"')
    # and the service stamps the deadline + tells the owner to retype
    assert 'args["deadline_ms"]' in SERVICE
    post = SERVICE[SERVICE.index('@app.post("/api/agent/sign-in-input")'):]
    assert "Retype it." in post[:2000]


def test_the_run_yields_the_page_while_the_owner_is_typing_into_it():
    assert "def owner_is_driving(" in SERVICE and "def note_owner_is_driving(" in SERVICE
    wait = SERVICE[SERVICE.index("async def wait_for_owner_sign_in("):]
    wait = wait[:wait.index("def detect_sign_in_challenge(")]
    assert "owner_is_driving(session_id)" in wait, "the loop must check before touching the page"
    assert '"timeout_ms": 2500' in wait, "short slices: a 15s hold starved the owner's keystroke"
    assert '"timeout_ms": 15000' not in wait
    # both relay endpoints mark the owner as driving (input additionally marks that they typed)
    assert SERVICE.count("note_owner_is_driving(sid") >= 2


def test_a_busy_browser_is_reported_as_busy_not_unreachable():
    """"The host control agent could not be reached" was wrong -- it was reached and busy."""
    post = SERVICE[SERVICE.index('@app.post("/api/agent/sign-in-input")'):]
    assert "busy" in post[:2000].lower()
    assert "httpx.TimeoutException" in SERVICE
    # an input error shows next to the box, not over the page being read
    assert "function signInStatus(" in JS
    assert 'id="signInStatus"' in HTML


# --------------------------------------------------------------------------- do not give up mid-sign-in
# 2026-09-07: he was actively typing the verification code when the run ended with "no sign-in
# arrived within 3 minute(s)" -- and the message told him to go sign in at the PC, which is the whole
# thing feature B removed.

def test_the_wait_extends_while_he_is_actually_typing():
    assert "SIGN_IN_MAX_SECONDS" in SERVICE
    wait = SERVICE[SERVICE.index("async def wait_for_owner_sign_in("):]
    wait = wait[:wait.index("def detect_sign_in_challenge(")]
    assert "hard_deadline" in wait, "an extending wait still needs a cap"
    assert "owner_recently_typed(session_id)" in wait
    assert "deadline = min(hard_deadline, max(deadline, time.time() + SIGN_IN_WAIT_SECONDS))" in wait


def test_watching_alone_does_not_hold_the_run_open():
    """Only real input extends the wait. A pop-up left open on a forgotten phone polls the view every
    1.3s; that must not keep a run alive for half an hour."""
    assert "def owner_recently_typed(" in SERVICE
    assert "OWNER_LAST_INPUT_SEEN" in SERVICE
    # the view marks 'driving' (so the run yields the page) but NOT 'typed'
    view = SERVICE[SERVICE.index('@app.get("/api/agent/sign-in-view")'):SERVICE.index('@app.post("/api/agent/sign-in-input")')]
    assert "note_owner_is_driving(sid)" in view and "typed=True" not in view
    post = SERVICE[SERVICE.index('@app.post("/api/agent/sign-in-input")'):]
    assert "note_owner_is_driving(sid, typed=True)" in post[:800]


def test_the_messages_offer_the_phone_not_only_the_pc():
    """Feature B exists; a message that says 'go sign in on your PC' is now wrong."""
    wait = SERVICE[SERVICE.index("async def wait_for_owner_sign_in("):]
    ask = wait[:wait.index("open_pending_input(")]
    assert "Sign in right here from the pop-up" in ask
    # and the terminal message when it does stop
    stage = (Path(__file__).resolve().parents[1] / "openfist-service" / "fast_path_stage.py").read_text(encoding="utf-8")
    idx = stage.index("asked for a sign-in and none arrived")
    tail = stage[idx:idx + 700]
    assert "on your phone" in tail
    assert "window OpenFist opened on your PC" in tail   # still offered, as the second option


# --------------------------------------------------------------------------- passkey nudges: wait, never click
# 2026-09-07: after the verification code, Amazon showed "Create a passkey" (/ax/claim/webauthn/nudge)
# in front of the orders page. [stated] "I'd like to probably avoid handling passkey via OpenFist for
# now if we don't need to do it" -- and we don't: it times out by itself. Enrolling a passkey would be
# an account change the AI must never make.

def test_a_passkey_nudge_is_not_a_sign_in_wall():
    import openfist_main as m
    url = ("https://www.amazon.com/ax/claim/webauthn/nudge?openid.assoc_handle=amzn_retail_yourorders_us"
           "&openid.return_to=https%3A%2F%2Fwww.amazon.com%2Fgp%2Fyour-account%2Forder-history")
    assert m.detect_sign_in_challenge(title="Passkey setup", url=url, status=200) is False
    assert m.is_post_sign_in_interstitial(url=url, title="Passkey setup") is True
    # an ordinary destination is not mistaken for one
    assert m.is_post_sign_in_interstitial(url="https://www.amazon.com/gp/your-account/order-history",
                                          title="Your Orders") is False


def test_openfist_never_clicks_a_passkey_or_enrolment_control():
    """The whole handling is: wait. No click, no browser_type, nothing that enrols anything."""
    fn = SERVICE[SERVICE.index("async def settle_post_sign_in_interstitial("):SERVICE.index("def detect_sign_in_challenge(")]
    assert "browser_click" not in fn
    assert "browser_type" not in fn
    assert "Not now" not in fn and "Create" not in fn
    assert 'tool="browser_extract"' in fn      # it only looks
    assert "never clicks a passkey control" in fn


def test_the_nudge_is_not_reported_as_the_landing_page():
    wait = SERVICE[SERVICE.index("async def wait_for_owner_sign_in("):]
    wait = wait[:wait.index("# Signed in, but the site puts an upsell")]
    assert "settle_post_sign_in_interstitial(" in wait
    assert wait.index("settle_post_sign_in_interstitial(") < wait.index('"action": "owner_signed_in"')


# --------------------------------------------------------------------------- a click that opens a new tab
# 2026-09-07: he tapped "Sign in" on the Gmail page; the PC opened the Google sign-in in a NEW TAB,
# but the phone kept showing the old marketing page -- so he tapped again, and again. Three tabs.

def test_the_owner_view_follows_the_newest_tab():
    assert "def _owner_active_page(" in AGENT
    fn = AGENT[AGENT.index("def _owner_active_page("):AGENT.index("def _live_tab_count(")]
    assert "context.pages" in fn and "is_closed()" in fn
    assert 'session["pw_page"] = newest' in fn, "adopt it, so the run continues on the same tab he does"
    # both owner paths use it, not the stored page
    view = AGENT[AGENT.index("def handle_browser_owner_view("):AGENT.index("def handle_browser_owner_input(")]
    inp = AGENT[AGENT.index("def handle_browser_owner_input("):AGENT.index("def handle_run_script(")]
    assert "_owner_active_page(session)" in view
    assert "_owner_active_page(session)" in inp


def test_the_popup_names_the_page_it_is_streaming():
    """The picture not changing was indistinguishable from the click not working."""
    assert '"tab_count"' in AGENT
    assert '"tab_count": int(d.get("tab_count") or 1)' in SERVICE
    assert 'id="signInPageLabel"' in HTML
    assert "Showing: " in JS and "newest of " in JS


# --------------------------------------------------------------------------- an open pop-up must not stall the run
# 2026-09-07: the pop-up kept asking him to sign in while its own stream showed him ALREADY signed in.
# The view poll counted as "driving" and the run yields while driving -- so with the pop-up open the
# run never looked at the page, never noticed, never closed the pop-up. A deadlock of my own making.

def test_merely_watching_never_stalls_the_run():
    wait = SERVICE[SERVICE.index("async def wait_for_owner_sign_in("):]
    wait = wait[:wait.index("# Signed in, but the site puts an upsell")]
    # the yield is gated on TYPING, not on having the view open
    assert "owner_recently_typed(session_id) and answer" in wait
    # and it is bounded: the run looks again regardless
    assert "OWNER_YIELD_MAX_SECONDS" in wait and "last_page_check" in wait
    assert "OWNER_YIELD_MAX_SECONDS = 20.0" in SERVICE
    assert "OWNER_TYPING_YIELD_SECONDS = 6.0" in SERVICE


def test_every_page_driving_tool_goes_through_one_lock():
    """Hand-picking three call sites was not enough -- a browser_extract of a huge inbox starved the
    owner's view into a 504. The gate is at dispatch so call site N+1 cannot reintroduce it."""
    assert "BROWSER_PAGE_LOCK = threading.RLock()" in AGENT, "reentrant: a nested page call must not self-deadlock"
    assert "_PAGE_TOOLS = {" in AGENT
    block = AGENT[AGENT.index("_PAGE_TOOLS = {"):AGENT.index("def _dispatch_tool_unlocked(")]
    for tool in ("browser_extract", "browser_screenshot", "browser_click", "browser_type", "browser_navigate"):
        assert tool in block, tool
    # bounded acquire, not a bare `with` -- an unbounded wait stalled whole runs
    assert "BROWSER_PAGE_LOCK.acquire(timeout=" in block and "_dispatch_tool_unlocked(tool, args)" in block


def test_a_paused_picture_does_not_cover_the_page():
    fn = JS[JS.index("async function refreshSignInView("):JS.index("function renderSignInFocus(")]
    assert "signInStatus(" in fn
    assert "It will catch up." in fn


# --------------------------------------------------------------------------- the run must see every tab
# 2026-09-07: he signed in on a NEW tab (by hand at the PC). The run kept inspecting the tab it was
# pinned to -- Google's signed-out marketing page -- and ended with "no sign-in arrived".

def test_the_wait_checks_every_tab_before_giving_up():
    assert "def handle_browser_session_tabs(" in AGENT
    assert 'if tool == "browser_session_tabs":' in AGENT
    fn = AGENT[AGENT.index("def handle_browser_session_tabs("):AGENT.index("def handle_browser_owner_view(")]
    assert "context.pages" in fn and '"activate"' in fn.replace("'", '"') or "activate" in fn
    assert 'session["pw_page"] = live[wanted]' in fn      # adopting the tab he signed in on
    assert "def signed_in_tab_index(" in SERVICE
    wait = SERVICE[SERVICE.index("async def wait_for_owner_sign_in("):]
    wait = wait[:wait.index("# Signed in, but the site puts an upsell")]
    assert "signed_in_tab_index(session_id, host_tools)" in wait
    assert '"action": "signed_in_on_another_tab"' in wait


def test_every_tool_the_service_calls_is_allowed_at_every_hop():
    """The generic version of the HTTP 502: a call crosses service -> runner -> host agent and each
    hop gates the name. Scan for every tool the service actually invokes and check all of them."""
    called = set(re.findall(r'tool="([a-z0-9_]+)"', SERVICE))
    assert "browser_session_tabs" in called and len(called) > 5, sorted(called)
    runner = (REPO / "openfist-runner" / "runner_main.py").read_text(encoding="utf-8")
    i = runner.index("RELEASED_HOST_TOOLS")
    runner_allowed = set(re.findall(r'"([a-z0-9_]+)"', runner[i:runner.index("}", runner.index("{", i))]))
    released = set(re.findall(r'"([a-z0-9_]+)"', AGENT[AGENT.index("RELEASED_HOST_CONTROL_TOOLS"):AGENT.index("def parse_bool(")]))
    profile = set(re.findall(r'"([a-z0-9_]+)"', AGENT[AGENT.index('"desktop_assist": {'):AGENT.index('"browser_operator": {')]))
    compose = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    example = (REPO / ".env.example").read_text(encoding="utf-8")
    co_line = next(l for l in compose.splitlines() if "OPENFIST_ALLOWED_HOST_TOOLS:" in l)
    ex_line = next(l for l in example.splitlines() if l.startswith("OPENFIST_ALLOWED_HOST_TOOLS="))
    for tool in sorted(called):
        assert tool in released, f"{tool}: not in the agent's RELEASED_HOST_CONTROL_TOOLS"
        assert tool in profile, f"{tool}: blocked by the desktop_assist trust profile"
        assert tool in runner_allowed, f"{tool}: not in the runner's RELEASED_HOST_TOOLS (502 at the runner)"
        assert tool in co_line, f"{tool}: missing from the docker-compose default allow-list"
        assert tool in ex_line, f"{tool}: missing from .env.example"


# --------------------------------------------------------------------------- a busy page must not kill a run
# 2026-09-07: three runs ended "finished (failed) without a final response". A page tool timed out and
# the ReadTimeout walked out of execute_host_fast_path_workflow and out of run_agent. Serialising the
# page tools was right; letting the wait be unbounded, and letting the timeout escape, was not.

def test_the_page_lock_is_bounded_and_says_so():
    assert "PAGE_LOCK_WAIT_SECONDS" in AGENT
    fn = AGENT[AGENT.index("def dispatch_tool("):AGENT.index("def _dispatch_tool_unlocked(")]
    assert "BROWSER_PAGE_LOCK.acquire(timeout=PAGE_LOCK_WAIT_SECONDS)" in fn
    assert "status_code=503" in fn and "retry" in fn
    assert "finally:" in fn and "BROWSER_PAGE_LOCK.release()" in fn


def test_a_timed_out_step_still_ends_the_run_with_an_answer():
    fn = SERVICE[SERVICE.index("async def execute_host_fast_path_workflow("):]
    fn = fn[:fn.index('\ndef ')]
    assert "except (httpx.TimeoutException, asyncio.TimeoutError):" in fn
    assert "fast_path_error" in fn
    assert '"ok": not fast_path_error' in fn
    # the call that used to be bare
    assert fn.index("try:\n            result = await runner_execute_tool(") > 0
