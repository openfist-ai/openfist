"""11fj.3 -- P6 / G2: one verdict call that reads P(PASS) from the runtime's log-probabilities.

Measured 2026-11-30: Ollama 0.40.6 returned `logprobs` with `top_logprobs` for gemma4:26b ("PASS" at logprob 0, "pass"
at -17.9), and `prompt_eval_cached_count` -- the second runtime the wishlist proposed for log-probabilities is not
needed. The one call is the default since its agreement with three votes was measured (11fj.3.2); votes by name.
"""
import asyncio
import io
import math
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import verdict_logprob as V  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
SEEN = [{"token": "PASS", "logprob": 0, "top_logprobs": [{"token": "PASS", "logprob": 0}, {"token": "pass", "logprob": -17.886817932128906},
                                                         {"token": "Pass", "logprob": -22.97}]}]


def test_the_answer_brawndo_gave_reads_as_a_sure_pass():
    assert V.pass_probability(SEEN) > 0.9999


def test_the_verdict_word_is_found_behind_the_json_and_split_between_pass_and_fail():
    lp = [{"token": '{"', "logprob": 0, "top_logprobs": []}, {"token": "verdict", "logprob": 0, "top_logprobs": []},
          {"token": '":"', "logprob": 0, "top_logprobs": []},
          {"token": "FAIL", "logprob": math.log(0.7), "top_logprobs": [{"token": "FAIL", "logprob": math.log(0.7)}, {"token": "PASS", "logprob": math.log(0.3)}]}]
    assert abs(V.pass_probability(lp) - 0.3) < 1e-6
    assert V.pass_probability([{"token": "UNCLEAR", "logprob": 0}]) is None and V.pass_probability([]) is None


def test_one_call_at_temperature_zero_with_the_top_alternatives(monkeypatch):
    seen = {}

    async def chat(messages, model, options_override=None):
        seen.update(options_override)
        return {"message": {"content": '{"verdict":"PASS"}'}, "logprobs": SEEN}
    out = asyncio.run(V.one_call(chat, [{"role": "user", "content": "x"}], "gemma4:26b", {"temperature": 0.7, "seed": 5, "_format": {}}))
    assert out == {"vote": "PASS", "p_pass": 1.0} and seen["temperature"] == 0.0 and seen["_logprobs"] == V.TOP and "seed" not in seen
    assert "_format" not in seen, "one plain word: a JSON grammar hides the verdict's probabilities"

    async def broken(messages, model, options_override=None):
        raise RuntimeError("runtime down")
    assert asyncio.run(V.one_call(broken, [], "m", {})) is None, "the three votes are the fallback"


def test_on_since_measured_and_votes_still_chosen_by_name(monkeypatch):
    """11fj.3.2: 40 of 40 recorded runs agreed with the three votes' majority -> the one call is the default."""
    monkeypatch.delenv("OPENFIST_AGENT_VERDICT_MODE", raising=False)
    assert V.enabled()
    monkeypatch.setenv("OPENFIST_AGENT_VERDICT_MODE", "votes")
    assert not V.enabled()
    monkeypatch.setenv("OPENFIST_AGENT_VERDICT_MODE", "logprob")
    assert V.enabled()


def test_the_service_sends_the_fields_and_keeps_them_in_the_cache_key():
    import openfist_main as m  # noqa: PLC0415
    opts, top = m._split_llm_options({"temperature": 0, "_logprobs": 5, "_format": "json", "_profile": "verdict"})
    assert top == {"format": "json", "logprobs": True, "top_logprobs": 5} and opts == {"temperature": 0}
    assert '"top": ollama_top_fields,' in MAIN
    assert "_one = await verdict_logprob.one_call(provider_chat" in MAIN and "range(0 if _one else samples)" in MAIN
    assert m._ollama_usage_metadata({"prompt_eval_count": 3767, "prompt_eval_cached_count": 3700})["cached_tokens"] == 3700


def test_what_ollama_reports_under_a_json_grammar_still_reads():
    """Measured 2026-11-30, the verdict schema on: ONE entry, "{" chosen (forced), the model's own word among the alternatives."""
    seen = [{"token": "{", "logprob": -24.39, "top_logprobs": [{"token": "PASS", "logprob": 0}, {"token": "**", "logprob": -18.1},
                                                               {"token": "pass", "logprob": -18.99}, {"token": "FAIL", "logprob": -20.55}]}]
    assert V.pass_probability(seen) > 0.9999
