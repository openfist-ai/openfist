"""The request body OpenFist sends Ollama, and what happens when the answer is a 400.

2026-09-05: `OPENFIST_LLM_KEEP_ALIVE=-1` — set to stop gemma4 unloading on a dedicated box — was
sent as the STRING "-1". Ollama parses a string keep_alive as a Go duration, and "-1" is not one
("-1m" is). Every chat call, for every model, answered 400 Bad Request. The agent read that as "LLM
unreachable", burned its entire escalation ladder against a malformed request body, and then
reported "2/2 criteria met · Goal satisfied".

Three separate defects in one run: a wrong value, an error message that hid the reason, and a
verifier that treated "could not check" as "passed".
"""
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))

import openfist_main as m  # noqa: E402


# --------------------------------------------------------------------------- the value
def test_a_bare_number_is_sent_as_a_number_not_a_duration_string():
    """This is the whole bug: "-1" is not a valid Go duration, -1 is a valid number of seconds."""
    assert m.parse_keep_alive("-1") == -1
    assert isinstance(m.parse_keep_alive("-1"), int)
    assert m.parse_keep_alive("300") == 300


def test_real_duration_strings_are_passed_through_untouched():
    for value in ("30m", "1h", "5m30s"):
        assert m.parse_keep_alive(value) == value


def test_an_empty_or_missing_value_falls_back_to_a_valid_duration():
    for value in ("", "   ", None):
        assert m.parse_keep_alive(value) == "30m"


def test_both_chat_and_generate_use_the_coercion():
    """Both paths still coerce -- through one helper now, not two copies.

    This used to assert the literal string appeared exactly twice, which broke the moment
    the two copies were replaced by `llm_keep_alive_marking_use()` (2026-09-05) even though
    the property it cares about got STRONGER: there is now exactly one place that reads the
    env var, and both call sites go through it. Assert the property, not the spelling.
    """
    source = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    assert source.count('parse_keep_alive(os.getenv("OPENFIST_LLM_KEEP_ALIVE"') == 1, (
        "the env var should be read in exactly one place")
    # Two on 2026-09-05 (chat, generate); a third on 2026-09-07 (ensure_model_warm's empty generate,
    # 11v). "At least the two, and every body" is the property; the exact count is the spelling again.
    import re as _re
    helper_calls = len(_re.findall(r'"keep_alive": llm_keep_alive_marking_use\((?:[a-z_]+)?\)', source))   # 11db: the model is named so the main one is pinned
    assert helper_calls >= 2, "both /api/chat and /api/generate bodies must get keep_alive from the helper"
    assert source.count('"keep_alive":') == helper_calls + source.count('"keep_alive": 0'), (
        "every keep_alive in a request body comes from the helper (or is the broker's explicit 0)")
    assert '"keep_alive": os.getenv(' not in source


# --------------------------------------------------------------------------- the message
def test_a_rejected_request_reports_what_was_rejected():
    """The bare exception text says only that a 400 happened, which sends you looking at the
    network. Ollama's body names the field it disliked."""
    request = httpx.Request("POST", "http://llm:11434/api/chat")
    response = httpx.Response(400, json={"error": "invalid keep_alive duration"}, request=request)
    exc = httpx.HTTPStatusError("bad", request=request, response=response)
    message = m.describe_upstream_error("the model service", exc)
    assert "invalid keep_alive duration" in message
    assert "HTTP 400" in message
    assert "internal container address" in message      # llm:11434 is not the user's problem


def test_the_chat_path_keeps_the_upstream_body_in_its_error_list():
    source = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    assert "errors.append(f\"{candidate_model}: {describe_upstream_error(" in source
    assert 'errors.append(f"{candidate_model}: {exc}")' not in source


# --------------------------------------------------------------------------- the verdict
def test_a_verifier_that_could_not_run_never_reports_success():
    """"Could not verify" is not "succeeded". Returning a keyword heuristic here is how a run whose
    every model call 400'd still announced "Goal satisfied"."""
    source = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    assert '"source": "unavailable",' in source
    assert "COULD NOT VERIFY IS NOT THE SAME AS SUCCEEDED" in source
    # the old behaviour, gone
    assert '"accepted": estimated_confidence >= min_confidence,' not in source


def test_the_criteria_mapping_is_told_the_run_was_unverified_rather_than_guessing():
    source = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    assert 'else (False if str(verifier_result.get("source") or "") == "unavailable" else None)' in source
