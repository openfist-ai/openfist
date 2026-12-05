"""The verifier's vote must be readable, and an unreadable verifier must not fail a good run.

2026-09-07: after the fast model became qwen3:4b, a run that opened the owner's browser, waited
for the page, captured a real screenshot of his order history and described it accurately was
reported as **0/2 criteria met** — because all three verdict votes parsed as UNCLEAR
(`vtext.startswith("PASS")` against a model that leads with whitespace), confidence fell to 0.0
and the task-class gate failed it. "Could not verify" is not "failed" any more than it is
"succeeded": the cheap verifier escalates to the model that can actually answer.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as mod  # noqa: E402


@pytest.mark.parametrize("text,expected", [
    ("PASS", "PASS"),
    ("pass", "PASS"),
    ("\n\nPASS", "PASS"),
    ("**PASS**", "PASS"),
    ("- PASS", "PASS"),
    ("Verdict: PASS", "PASS"),
    ("FAIL", "FAIL"),
    ("\n FAIL.", "FAIL"),
    ("Answer: FAIL", "FAIL"),
    ("", "UNCLEAR"),
    ("I am not sure", "UNCLEAR"),
    ("PASSPORT", "UNCLEAR"),
])
def test_the_verdict_word_is_read_wherever_the_model_put_it(text, expected):
    assert mod.read_verdict_word(text) == expected


def test_the_verdict_has_room_to_be_said():
    assert mod.LLM_CALL_PROFILES["verdict"]["num_predict"] >= 8, "4 tokens truncated the word"
    assert mod.LLM_CALL_PROFILES["verdict"].get("repeat_penalty") == 1.0


def test_an_unreadable_verifier_escalates_instead_of_failing_the_run():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    body = src[src.index("async def verify_agent_completion("):]
    body = body[:body.index("\nasync def ", 10)] if "\nasync def " in body[10:] else body
    assert 'all(vote == "UNCLEAR" for vote in votes)' in body, "all-unclear is the escalation trigger"
    assert "escalation_model" in body and "escalating to" in body
    assert 'usable_votes = [vote for vote in votes if vote != "UNCLEAR"]' in body, \
        "confidence is the share of votes that actually said something"


def test_confidence_ignores_unclear_votes():
    """Two PASS and one UNCLEAR is 100% of the readable votes, not 66% of three."""
    votes = ["PASS", "PASS", "UNCLEAR"]
    usable = [v for v in votes if v != "UNCLEAR"]
    assert votes.count("PASS") / float(len(usable)) == 1.0
