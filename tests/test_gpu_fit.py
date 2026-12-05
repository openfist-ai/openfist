"""11dy -- will a model fit on this graphics card, alone and beside the owner's game?

Alex, 2026-10-30: "I want an evaluation done to figure out if llms like gemma4:26b are too big for the GPU footprint.
OpenFist to know what will work and what will cause issues." Measured on his 3090: gemma4:26b at 32 k held 18.5-19.9 GB
(the Docker VM's share in Windows' counters); the game got 2.8 GB and ran at 14 fps. What these tests hold:
  * the estimate is built from the model's own architecture -- gemma4:26b's context is cheap (5 of 30 layers keep the
    whole context, 2 KV heads; the rest a 1,024-token window), a small qwen3's is not -- and lands within a gigabyte
    of what was measured;
  * the verdicts: gemma4:26b fits alone and not beside a game; gemma4:12b fits beside one; nothing is called "fits"
    that leaves less than the desktop needs;
  * the main model plus a 32 k side model overfill the card -- and a side model now runs at 8 k unless its prompt
    needs more.
"""
import asyncio
import io
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import gpu_fit as F  # noqa: E402
import model_residency as MR  # noqa: E402

GB = 1024 ** 3
GEMMA26 = {"general.architecture": "gemma4", "gemma4.block_count": 30, "gemma4.attention.head_count": 16,
           "gemma4.attention.head_count_kv": [8, 8, 8, 8, 8, 2] * 5, "gemma4.attention.key_length": 512,
           "gemma4.attention.value_length": 512, "gemma4.attention.key_length_swa": 256, "gemma4.attention.value_length_swa": 256,
           "gemma4.attention.sliding_window": 1024, "gemma4.attention.sliding_window_pattern": ([True] * 5 + [False]) * 5,
           "gemma4.embedding_length": 2816}
QWEN17 = {"general.architecture": "qwen3", "qwen3.block_count": 28, "qwen3.attention.head_count": 16, "qwen3.attention.head_count_kv": 8,
          "qwen3.attention.key_length": 128, "qwen3.attention.value_length": 128, "qwen3.embedding_length": 2048}
TAGS = [{"name": "gemma4:26b", "size": 17.4 * GB, "details": {"parameter_size": "25.2B"}},
        {"name": "gemma4:12b", "size": 7.5 * GB, "details": {"parameter_size": "11.9B"}},
        {"name": "qwen3:1.7b", "size": 1.3 * GB, "details": {"parameter_size": "2.0B"}}]
INFOS = {"gemma4:26b": GEMMA26, "gemma4:12b": dict(GEMMA26, **{"gemma4.block_count": 48,
         "gemma4.attention.head_count_kv": [8, 8, 8, 8, 8, 2] * 8, "gemma4.attention.sliding_window_pattern": ([True] * 5 + [False]) * 8}),
         "qwen3:1.7b": QWEN17}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k in ("OPENFIST_GPU_GAME_RESERVE_GB", "OPENFIST_GPU_DESKTOP_RESERVE_GB", "OPENFIST_LLM_SIDE_MODEL_CTX"):
        monkeypatch.delenv(k, raising=False)


def test_gemma4_26b_at_32k_lands_within_a_gigabyte_of_what_was_measured():
    e = F.estimate(17.4 * GB, GEMMA26, 32768, "q8_0")
    assert 18.5 <= e["total"] <= 20.5, e
    assert e["kv"] < 0.6, "only 5 layers keep the whole context: context is cheap on this model"
    assert F.estimate(17.4 * GB, GEMMA26, 8192, "q8_0")["total"] > e["total"] - 1.0, "so a smaller context barely helps"


def test_a_small_qwen_at_32k_is_mostly_context():
    e = F.estimate(1.3 * GB, QWEN17, 32768, "q8_0")
    assert e["kv"] > e["weights"], e
    assert F.estimate(1.3 * GB, QWEN17, 8192, "q8_0")["total"] < e["total"] - 1.5


def test_full_precision_context_costs_twice_q8():
    a, b = F.estimate(1.3 * GB, QWEN17, 32768, "f16")["kv"], F.estimate(1.3 * GB, QWEN17, 32768, "q8_0")["kv"]
    assert 1.8 < a / b < 2.0


def test_verdicts_on_a_24_gb_card():
    rows = F.evaluate(TAGS, INFOS, ctx=32768, kv_type="q8_0", card_gib=24.0, other_gib=1.0, main="gemma4:26b", side_ctx=8192)
    by = {r["model"]: r for r in rows}
    assert rows[0]["model"] == "gemma4:26b" and rows[0]["main"]
    assert by["gemma4:26b"]["verdict"] == "fits_alone"
    assert by["gemma4:12b"]["verdict"] == "fits_with_game"
    assert by["qwen3:1.7b"]["ctx"] == 8192 and by["qwen3:1.7b"]["verdict"] == "fits_with_game"


def test_too_big_on_a_smaller_card():
    rows = F.evaluate(TAGS[:1], INFOS, ctx=32768, kv_type="q8_0", card_gib=16.0, other_gib=1.0, main="gemma4:26b", side_ctx=8192)
    assert rows[0]["verdict"] == "too_big"


def test_the_main_model_and_a_32k_side_model_overfill_the_card():
    rows = F.evaluate(TAGS, INFOS, ctx=32768, kv_type="q8_0", card_gib=24.0, other_gib=1.0, main="gemma4:26b", side_ctx=32768)
    assert "pushes gemma4:26b off the card" in F.pair_issue(rows, 24.0, "qwen3:1.7b")
    rows = F.evaluate(TAGS, INFOS, ctx=32768, kv_type="q8_0", card_gib=24.0, other_gib=1.0, main="gemma4:26b", side_ctx=8192)
    assert F.pair_issue(rows, 24.0, "qwen3:1.7b") is None


def test_the_reply_says_what_fits_and_what_to_do_while_gaming():
    rows = F.evaluate(TAGS, INFOS, ctx=32768, kv_type="q8_0", card_gib=24.0, other_gib=4.6, main="gemma4:26b", side_ctx=8192)
    text = F.render(rows, 24.0, 4.6, "q8_0", None)
    assert "- gemma4:26b (my main model), 25.2B at 32k context: ~" in text and "fits alone, not beside a game" in text
    assert "While you play, gemma4:26b can't share the card: GPU courtesy unloads it" in text
    assert "The biggest model here that fits beside a game is gemma4:12b" in text


def test_a_side_model_runs_at_the_side_context_unless_the_prompt_needs_more():
    o = {"num_ctx": 32768, "num_gpu": 999}
    assert MR.options_for("qwen3:1.7b", "gemma4:26b", o, 2000)["num_ctx"] == 8192
    assert MR.options_for("gemma4:26b", "gemma4:26b", o, 2000)["num_ctx"] == 32768
    assert MR.options_for("qwen3:1.7b", "gemma4:26b", o, 60000)["num_ctx"] == 32768, "a long prompt keeps its room"
    assert o["num_ctx"] == 32768, "the caller's options are not changed"


def test_the_runtime_phrases():
    for goal in ("will gemma4:26b fit on my GPU?", "which models fit my GPU", "is my model too big", "check model fit",
                 "can qwen3.6:27b run on my graphics card"):
        assert F.parse_request(goal) == {"action": "fit"}, goal
    for goal in ("what's using my GPU", "free the GPU", "what gpu do I have"):
        assert F.parse_request(goal) is None, goal


def test_run_step_reads_the_runtime_and_the_card():
    class C:
        async def get(self, url, timeout=None):
            data = {"models": TAGS} if url.endswith("/api/tags") else {"models": [{"name": "gemma4:26b", "size": 19.0 * GB}]}
            return type("R", (), {"json": lambda _s: data})()

        async def post(self, url, json=None, timeout=None):
            return type("R", (), {"json": lambda _s: {"model_info": INFOS[json["model"]]}})()

    async def get_client():
        return C()

    class Ports:
        async def execute_tool(self, tool, args, timeout_seconds):
            return {"ok": True, "result": {"ok": True, "gpu": {"util": 40, "mem_used_mb": 23 * 1024, "mem_total_mb": 24576}}}

        def unwrap(self, raw):
            return raw.get("result")
    F.configure(get_client, lambda: "http://llm:11434", lambda: "gemma4:26b", lambda: 32768, lambda: "qwen3:1.7b")
    out = asyncio.run(F.run_step({"args": {"action": "fit"}}, {}, run_id="1", ports=Ports()))
    assert out["ok"] and out["result"]["card_gib"] == 24.0
    assert "Windows and your apps hold about 4.0 GB right now" in out["summary"]


def test_wired():
    main = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
    assert "gpu_fit.compile_fit(_og, host_tools_set)" in main and '"__gpu_fit__": gpu_fit.run_step' in main and "gpu_fit.configure(" in main
    assert main.count("model_residency.options_for(") == 3
