"""A clarification is a question for a person, and only asked when there is nothing to act on.

2026-09-06, first voice conversation from the phone. He asked "What's the weather like today?"
The transcription was exact. The reply, read aloud, was:

    I can continue, but I need one clarification: What exact target should I focus on first?
    What I already inferred: goal_type=general | source_scope=not_applicable | required_outputs=...

Two bugs. The "too short to act on" check used the MEMORY KEYWORD tokenizer, which strips
stop-words, so a complete six-word question became ['weather', 'today'] and was judged an
incomplete request ("how are you" and "what time is it" failed the same way). And the
clarification builder pasted planner internals into the user's reply.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "openfist-service"))
import openfist_main as mod  # noqa: E402


# --------------------------------------------------------------------------- too short?

def test_a_complete_question_is_never_too_short():
    for goal in ("What's the weather like today?", "how are you", "what time is it",
                 "What's the weather gonna be like tomorrow?", "Is the stack healthy",
                 "tell me a joke"):
        assert not mod.goal_is_too_short_to_act_on(goal), goal
        contract = mod.build_request_intake_contract(goal, "general")
        assert mod.detect_missing_intake_field(contract, goal) is None, goal


def test_genuinely_empty_requests_still_ask():
    for goal in ("", "   ", "hi", "ok"):
        assert mod.goal_is_too_short_to_act_on(goal), repr(goal)


def test_two_word_desktop_commands_the_parsers_understand_still_pass():
    """'open notepad' is two words and a complete instruction; the parser recognises it."""
    goal = "open notepad"
    contract = mod.build_request_intake_contract(goal, "desktop_control")
    contract["goal_type"] = "desktop_control"
    assert mod.detect_missing_intake_field(contract, goal) is None


# --------------------------------------------------------------------------- the words used

def test_the_clarification_is_plain_language_with_no_planner_internals():
    contract = mod.build_request_intake_contract("hi", "general")
    for field in ("primary_objective", "required_outputs", "success_test"):
        text = mod.build_single_intake_clarification_prompt(contract, field)
        assert "=" not in text, text
        assert "inferred" not in text.lower()
        assert text.endswith(("web", "file", "acceptable", "evidence", "result", "summary")) or "\n- " in text


def test_planner_internals_never_reach_the_user_even_from_a_future_builder():
    """The net under the fix: whatever writes the final response, a line of internals is dropped."""
    leaked = ("I can continue, but I need one clarification: what first?\n"
              "What I already inferred: goal_type=general | source_scope=not_applicable\n"
              "Quick options:\n- Use local files only")
    cleaned = mod.strip_internal_lines_from_user_text(leaked, run_id="t")
    assert "goal_type" not in cleaned and "inferred" not in cleaned
    assert "one clarification" in cleaned and "- Use local files only" in cleaned


def test_ordinary_prose_with_an_equals_sign_is_left_alone():
    text = "Set OPENFIST_TLS_PORT=8443 in .env, then run the installer.\nE = mc^2 is Einstein's."
    assert mod.strip_internal_lines_from_user_text(text) == text


def test_the_response_builder_routes_through_the_net():
    src = (Path(__file__).resolve().parents[1] / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    body = src[src.index("    def build_response() -> Dict[str, Any]:"):]
    body = body[:body.index('            "mode": "agent",')]
    assert "strip_internal_lines_from_user_text(final_response" in body


def test_inline_internals_in_a_verifier_note_are_dropped_but_the_sentence_stays():
    """Live on 2026-09-06 after the first fix: the reply ended with
    '…not verifiable from the trace evidence.; task-class confidence gate not met: class=general,
    required=0.5, got=0.3' -- internals inside prose, which the voice would read aloud."""
    text = ("Verifier note: The response does not answer the question.; "
            "task-class confidence gate not met: class=general, required=0.5, got=0.3")
    cleaned = mod.strip_internal_lines_from_user_text(text)
    assert "class=general" not in cleaned and "gate not met" not in cleaned
    assert cleaned.startswith("Verifier note: The response does not answer the question")
