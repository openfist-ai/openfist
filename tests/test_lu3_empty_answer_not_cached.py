"""LU3 (d2): an empty model answer is a failed call, never replayed from the LLM cache (found on the bench 2026-12-20:
info.conversational's empty answer came back twice more in 0.2 s, 0 tokens, from the cache)."""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as mod  # noqa: E402


def test_an_empty_answer_is_not_cached_and_a_real_one_is(monkeypatch):
    monkeypatch.setenv("OPENFIST_LLM_CACHE_SECONDS", "45")
    for key, payload in (("lu3-empty-chat", {"message": {"role": "assistant", "content": "  "}}),
                         ("lu3-empty-gen", {"response": ""})):
        mod.llm_cache_set(key, payload)
        assert mod.llm_cache_get(key) is None
    mod.llm_cache_set("lu3-real", {"message": {"role": "assistant", "content": "hello"}})
    assert (mod.llm_cache_get("lu3-real") or {}).get("message", {}).get("content") == "hello"
