"""REQUIREMENTS.md section 11x: the sign-in request is a pop-up threaded to the chat session,
and it reaches a remote phone even when the live stream has dropped.

Stated 2026-09-07: "Can you thread the login request as a pop up to the chat session? I need
remote, fully functional ability through the openfist app." The relay used to append an amber box
to the bottom of the transcript -- on a phone it scrolled away, and if the SSE stream dropped (the
known iOS "Load failed") it never came back without a manual reload.
"""
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HTML = (REPO / "openfist-service" / "static" / "index.html").read_text(encoding="utf-8")
JS = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- the pop-up exists

def test_the_popup_and_its_minimised_chip_are_in_the_page():
    assert 'id="signInModal"' in HTML and 'class="signin-modal"' in HTML
    assert 'id="signInChip"' in HTML
    assert 'id="signInContinue"' in HTML and 'id="signInAbort"' in HTML
    assert 'id="signInMinimize"' in HTML          # a pop-up must never trap the whole UI
    assert 'role="alertdialog"' in HTML            # it is an interrupting prompt, not a passive dialog


def test_the_popup_sits_above_everything_and_is_phone_first():
    css = HTML[HTML.index(".signin-modal {"):HTML.index(".signin-modal {") + 1200]
    assert "position: fixed" in css and "z-index: 9000" in css
    # a centred card, and full-width buttons on a phone
    assert ".signin-actions button { flex-basis: 100%; }" in HTML


# --------------------------------------------------------------------------- it opens as a pop-up, not an inline row

def test_action_needed_opens_the_popup_and_still_threads_a_marker_into_the_chat():
    handler = JS[JS.index("eventType === 'action_needed'"):JS.index("eventType === 'action_needed'") + 700]
    assert "openSignInModal(payload)" in handler, "the actionable choice is the pop-up"
    assert "addChatMessage('ai_result', '\\u{1F514} ' + eventText" in handler or "'🔔 ' + eventText" in handler, \
        "a threaded record stays in the transcript"
    assert "VoiceSystem.onAgentFinalResponse" in handler   # still spoken


def test_openSignInModal_is_defined_and_names_the_site_and_browser():
    assert "function openSignInModal(payload)" in JS
    body = JS[JS.index("function openSignInModal(payload)"):JS.index("function openSignInModal(payload)") + 2600]
    assert "payload.browser_label" in body and "payload.site" in body
    assert "el.modal.classList.add('open')" in body


# --------------------------------------------------------------------------- it reaches a remote phone even when the stream is dead

def test_the_status_poll_also_polls_pending_input():
    poll = JS[JS.index("function startAgentStatusPolling"):JS.index("function startAgentStatusPolling") + 400]
    assert "pollPendingInput()" in poll
    assert "setInterval(function () { loadAgents(); pollPendingInput(); }, 2500)" in poll, \
        "the 2.5s status timer carries the sign-in request, so a dropped SSE stream is not the only path"


def test_the_poll_is_the_server_truth_and_closes_the_popup_when_the_run_moves_on():
    poll = JS[JS.index("async function pollPendingInput"):JS.index("async function pollPendingInput") + 900]
    assert "/api/agent/pending-input" in poll
    assert "openSignInModal(first)" in poll
    assert "closeSignInModal()" in poll            # the run answered/finished -> the pop-up clears itself
    assert "if (signInAnswering) return;" in poll  # never clobber a click in flight


def test_a_minimised_request_is_not_yanked_back_open_on_every_poll():
    body = JS[JS.index("function openSignInModal(payload)"):JS.index("function openSignInModal(payload)") + 2600]
    assert "wasChip" in body and "classList.contains('show')" in body


def test_the_answer_still_posts_continue_or_abort_with_the_run_id():
    ans = JS[JS.index("async function answerSignIn"):JS.index("async function answerSignIn") + 900]
    assert "method: 'POST'" in ans and "'/api/agent/pending-input'" in ans
    assert "run_id: signInCurrentRunId" in ans
    assert "closeSignInModal()" in ans
