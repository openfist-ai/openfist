"""§11at — the web interface is an app, not a page.

Stated 2026-09-12, with a phone screenshot: a browser URL bar, a card headed TERMINAL CHAT, a chat
box scrolling INSIDE a page that also scrolled, and the composer most of a screen further down.

    "I'd like the web interface to be more like an app, with room to view the main chat and make it
     less like a website. I'd like the UI to be pinned and responsive where it needs to be. I want
     to move the application to be more like a chat app."

A chat app has exactly ONE scrolling region and two pinned edges. These tests pin that shape in the
stylesheet, because the thing that broke it before was a later rule quietly winning.

Measured headless (Chromium, seeded with a long conversation) after the change:

    1440x900 : page scrolls False | header 0-52 | chat 588px | composer 680-856
     390x844 : page scrolls False | header 0-55 | chat 678px | composer 756-843

Before, the phone chat was pinned to `height: 42vh` (~354px) with the composer below the fold.
"""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HTML = (REPO / "openfist-service" / "static" / "index.html").read_text(encoding="utf-8")
JS = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
SHELL = HTML[HTML.index("§11at — APP SHELL"):]


# --------------------------------------------------------------------------- one scroller, two pinned edges

def test_the_page_itself_never_scrolls():
    assert "overflow: hidden;" in SHELL
    assert "flex-direction: column;" in SHELL


def test_the_shell_is_a_full_height_column_that_survives_the_ios_url_bar():
    # 100vh on iOS Safari is the height with the URL bar COLLAPSED, so a vh-sized composer sits
    # below the fold until you scroll. dvh follows the bar; the vh line is the older-engine
    # fallback and must come first or it would overwrite dvh.
    assert SHELL.index("height: 100vh;") < SHELL.index("height: 100dvh;")


def test_the_message_list_is_the_only_thing_that_moves():
    block = SHELL[SHELL.index(".chat-history {"):]
    block = block[:block.index("}")]
    assert "flex: 1 1 auto;" in block
    assert "overflow-y: auto;" in block
    # 420px, 42vh and the drag handle's inline px all have to lose to the shell.
    assert "height: auto !important;" in block
    # A rubber-band at the top of the list must not drag the page behind it.
    assert "overscroll-behavior: contain;" in block


def test_a_flex_child_that_refuses_to_shrink_is_what_pushes_a_composer_off_screen():
    # min-height:0 on every column in the chain. Without it the chat's content height wins and
    # the composer leaves the viewport -- the exact bug in the screenshot.
    for selector in (".main-layout {", ".panel-left {", ".chat-shell {", ".chat-history {"):
        block = SHELL[SHELL.index(selector):]
        block = block[:block.index("}")]
        assert "min-height: 0;" in block, selector


def test_the_composer_is_pinned_and_clears_the_home_indicator():
    block = SHELL[SHELL.index(".goal-entry {"):]
    block = block[:block.index("}")]
    assert "flex: 0 0 auto;" in block
    assert "env(safe-area-inset-bottom)" in SHELL


def test_nothing_below_the_composer_can_push_it_around():
    # Latest Result / Agent Context / the native panel are all inside one collapsed disclosure.
    assert '<details class="panel-extras">' in HTML
    block = SHELL[SHELL.index(".panel-extras {"):]
    block = block[:block.index("}")]
    assert "flex: 0 0 auto;" in block and "overflow-y: auto;" in block


# --------------------------------------------------------------------------- the chrome that was in the way

def test_the_website_furniture_is_gone():
    assert ".panel-left > h3 { display: none; }" in SHELL      # "Terminal Chat"
    assert ".goal-entry > label { display: none; }" in SHELL   # "Goal: (steering request) — Enter to send…"
    assert 'placeholder="Message Open Fist' in HTML            # the hint lives here now
    assert ".chat-resize-handle { display: none !important; }" in SHELL


def test_the_drag_handle_stands_down_instead_of_fighting_the_layout():
    block = JS[JS.index("function initChatResize()"):]
    block = block[:block.index("document.addEventListener('mousemove'")]
    assert "getComputedStyle(handle).display === 'none'" in block


# --------------------------------------------------------------------------- the phone composer

def test_the_phone_composer_is_one_row():
    # An earlier phone rule gave the textarea `flex: 1 1 100%`, which put the send button on a line
    # of its own and cost ~55px of conversation.
    assert "flex-wrap: nowrap !important;" in SHELL


def test_four_controls_and_an_input_do_not_fit_on_a_phone():
    # With attach + Voice + "+" + send the box measured 158px -- about twenty characters -- and a
    # one-line message wrapped to five lines. Both move behind "+".
    assert ".goal-input-row #fileUploadBtn," in SHELL
    assert ".goal-input-row .voice-mode-btn { display: none !important; }" in SHELL
    assert ".goal-entry.actions-open .goal-input-row #fileUploadBtn," in SHELL


def test_the_send_button_is_always_a_send_button():
    """11fv (2026-12-08): the Send button no longer turns into the Voice-mode mic on an empty box; it is a Send button,
    disabled while there is nothing to send. Dictation has its own button."""
    assert "is-mic" not in SHELL and "is-mic" not in JS
    block = JS[JS.index("var syncSend = function ()"):]
    block = block[:block.index("if (goal) goal.addEventListener('input', syncSend);")]
    assert "sendBtn.setAttribute('aria-label', 'Send');" in block
    assert "sendBtn.disabled = runBtn.disabled || !hasText;" in block
    assert 'id="dictateBtn"' in SHELL and ".goal-input-row .composer-send, .goal-input-row .composer-dictate { display: flex; }" in SHELL


def test_send_drives_the_existing_run_button_rather_than_a_second_code_path():
    block = JS[JS.index("initAppShell"):]
    assert "runBtn.click();" in block


def test_the_two_action_rows_live_behind_a_disclosure_on_a_phone():
    assert ".goal-entry .action-row { display: none; }" in SHELL
    assert ".goal-entry.actions-open .action-row" in SHELL
    assert 'id="moreActionsBtn"' in HTML


# --------------------------------------------------------------------------- behaving like a chat

def test_the_view_follows_the_conversation_only_when_the_reader_is_at_the_bottom():
    # It used to jam scrollTop to the bottom on every render, so reading back through the
    # history while a run streamed was impossible.
    assert "window.__ofStickToBottom !== false" in JS
    assert "chat.scrollHeight - chat.scrollTop - chat.clientHeight" in JS
    assert 'id="jumpLatestBtn"' in HTML


def test_the_composer_grows_with_the_message_and_then_stops():
    block = JS[JS.index("var autoGrow = function ()"):]
    block = block[:block.index("goal.addEventListener('input', autoGrow);")]
    assert "goal.scrollHeight" in block and "0.35" in block
    assert "max-height: 35vh;" in SHELL


def test_the_on_screen_keyboard_does_not_bury_the_composer():
    # The visual viewport shrinks for the keyboard; the layout viewport does not, so 100dvh still
    # reaches below it and the composer ends up underneath.
    assert "window.visualViewport" in JS
    assert "window.innerHeight - vv.height - vv.offsetTop" in JS


def test_an_ultrawide_does_not_get_1400px_lines_of_chat():
    block = SHELL[SHELL.index(".panel-left {"):]
    block = block[:block.index("}")]
    assert "max-width: 1100px;" in block


def test_installed_to_the_home_screen_the_bar_hugs_the_status_bar():
    assert "@media (display-mode: standalone)" in SHELL


# ---------------------------------------------------------------------------
# §11au — tapping the box must not magnify the app
# ---------------------------------------------------------------------------
# 2026-09-12, with three screenshots: "When I click on the text field, it zooms in. Then if I send
# something or click off the control, it stays zoomed in. So I have to constantly zoom out to see
# the full app."
#
# iOS Safari zooms the page whenever a focused form control is under 16px, and it does not zoom
# back out on blur. The fix was ALREADY in this file, twice, one copy commented "iOS zooms anything
# smaller" -- and had never once worked, because `#goal { font-size: 0.8125rem }` (1-0-0) outranks
# `.goal-entry textarea { font-size: 16px }` (0-1-1) regardless of order. Specificity was the bug.

def test_the_composer_carries_id_specificity_so_it_cannot_be_outranked_again():
    block = SHELL[SHELL.index("@media (pointer: coarse)"):]
    block = block[:block.index("}\n    }")]
    assert "#goal," in block, "listing #goal is what carries the 1-0-0 specificity"
    assert "font-size: 16px;" in block


def test_it_keys_on_touch_not_on_width():
    # An iPad at 1024px auto-zooms; a desktop window dragged to 500px does not. Width is the
    # wrong question.
    assert "@media (pointer: coarse)" in SHELL
    coarse = SHELL[SHELL.index("@media (pointer: coarse)"):]
    coarse = coarse[:coarse.index("}\n    }")]
    assert "max-width" not in coarse


def test_controls_are_excluded_by_type_rather_than_enumerated():
    # Nine inputs in Settings are written `<input id="..." placeholder="...">` with NO type
    # attribute, so `input[type="text"]` never matched them and they stayed at 13.3px. Excluding
    # the handful of types that should not grow means a control added tomorrow is covered
    # without anyone remembering to add it.
    block = SHELL[SHELL.index("@media (pointer: coarse)"):]
    block = block[:block.index("}\n    }")]
    selectors = re.sub(r"/\*.*?\*/", "", block, flags=re.S)   # the comment explains the trap; don't match on it
    assert 'input:not([type="checkbox"])' in selectors
    assert 'input[type="text"]' not in selectors, "an enumeration is an audit; the next input escapes it"


def test_safe_area_insets_actually_resolve():
    # Every env(safe-area-inset-*) in the shell silently resolved to 0 without this, so the
    # composer sat under the home indicator the whole time.
    assert 'content="width=device-width, initial-scale=1, viewport-fit=cover"' in HTML


def test_pinch_zoom_is_not_disabled_to_get_this():
    # user-scalable=no / maximum-scale=1 would also stop the auto-zoom, by taking zoom away from
    # anyone who needs it. Not a trade this makes.
    meta = HTML[HTML.index('name="viewport"'):]
    meta = meta[:meta.index(">")]
    assert "user-scalable" not in meta and "maximum-scale" not in meta


def test_there_is_one_microphone_in_the_composer_not_two():
    # Turning voice mode on runs `voiceMicBtn.style.display = 'inline-flex'`, which put a second
    # mic beside the send button that is already a mic while the box is empty.
    assert ".goal-input-row #voiceMicBtn { display: none !important; }" in SHELL
    assert ".goal-entry.actions-open .goal-input-row #voiceMicBtn" in SHELL
    assert "voiceMicBtn.style.display = on ? 'inline-flex' : 'none'" in JS, \
        "if this line goes away the rule above is dead weight and should go with it"
