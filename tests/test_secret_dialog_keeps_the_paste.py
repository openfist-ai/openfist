"""REQUIREMENTS 11fm.2 (2026-12-05): the owner pasted the Discord bot token and "the openfist form or something kept
removing it. I had to press enter fast". The pending-input poll reopens the dialog every 2.5 s and the secret dialog
cleared its field each time; it now clears only for a new request. Also: the bot's poll stays out of the agent log
unless it fails.
"""
import io
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import agent_log  # noqa: E402

UI = io.open(REPO / "openfist-service" / "static" / "main-ui.js", encoding="utf-8").read()


def _body(name):
    start = UI.index(f"function {name}(")
    return UI[start:UI.index("\n}\n", start)]


def test_the_secret_field_is_cleared_only_when_a_new_request_opens_it():
    body = _body("openSecretDialog")
    assert "input.dataset.runId !== String(runId || '')" in body
    assert not re.search(r"if \(input\) \{ input\.value = ''", body), "an unconditional clear erases a pasted key on the next poll"


def test_a_closed_or_answered_dialog_keeps_no_key():
    assert "sv.value = ''; sv.dataset.runId = '';" in _body("closeSignInModal")
    assert "valueEl.value = ''; valueEl.dataset.runId = '';" in _body("answerSecret")


def test_the_bot_poll_is_logged_only_when_it_fails():
    assert agent_log.should_log_call("POST", "/control", "discord_poll", 200) is False
    assert agent_log.should_log_call("POST", "/control", "discord_poll", 500) is True
    assert agent_log.should_log_call("POST", "/control", "discord_reply", 200) is True
    assert agent_log.should_log_call("GET", "/health", "", 200) is False
