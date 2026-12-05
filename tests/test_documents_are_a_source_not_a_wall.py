"""11dd -- the documents are a source, not a wall. Live 2026-10-02 (Alex: "why can't openfist answer this simple
question"): "How much tax does Devin's take as the winner of Big Brother with $810,000?" shared a distinctive word
with an indexed passage, went to the documents lane, and the whole answer was "The owner's documents do not contain
the answer." -- scored 2/2 criteria met. When the documents say they have nothing, the question goes to the model's
own knowledge, labelled as such.
"""
import asyncio
import io
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import document_knowledge as DK  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()


@pytest.mark.parametrize("text,blank", [
    ("The owner's documents do not contain the answer.", True),
    ("The documents do not contain information about Big Brother winnings.", True),
    ("I cannot answer this from the provided documents.", True),
    ("This is not mentioned in the documents.", True),
    ("There is no information in your documents about tax on prize money.", True),
    ("The documents provided do not include any details on this; the answer is not present in the documents.", True),
    # real answers, even ones that mention documents, are not blanks
    ("Federal tax on an $810,000 prize is roughly 37% at the top bracket [Alex_Doe_SDM.pdf]; the documents also note state tax applies.", False),
    ("Your resume [Alex_Doe_SDM.pdf] says you led the NWA platform at Contoso from 2020.", False),
    ("", False),
    ("The documents do not contain the answer. " + "x" * 500, False),   # a long reply is an answer with a caveat, not a blank
])
def test_a_blank_documents_answer_is_recognised(text, blank):
    assert DK.answer_is_blank(text) is blank


def test_a_blank_answer_is_asked_again_of_general_knowledge_and_labelled():
    seen = []

    async def chat(messages):
        seen.append(messages)
        return {"message": {"role": "assistant", "content": "Roughly 37% federal plus state tax, so about $300k-$350k depending on the state."}}
    out = asyncio.run(DK.answer_from_general_knowledge("The owner's documents do not contain the answer.", "How much tax on $810,000?", chat, "LENGTH: short."))
    assert out == "Roughly 37% federal plus state tax, so about $300k-$350k depending on the state."   # 11df: just the answer
    user = seen[0][1]["content"]
    assert "The user asked: How much tax on $810,000?" in user and "LENGTH: short." in user and "general knowledge" in user
    # the model gives nothing, or fails: the honest blank stays
    async def empty(messages):
        return {"message": {"content": ""}}
    assert asyncio.run(DK.answer_from_general_knowledge("blank", "q", empty, "")) == "blank"

    async def boom(messages):
        raise RuntimeError("llm down")
    assert asyncio.run(DK.answer_from_general_knowledge("blank", "q", boom, "")) == "blank"
    assert asyncio.run(DK.answer_from_general_knowledge("blank", "", chat, "")) == "blank"


def test_the_fallback_sits_on_the_documents_lane_only():
    k = MAIN.index('if _wf_name == "llm.knowledge_synthesis" and (workflow.get("inputs") or {}).get("documents") and document_knowledge.answer_is_blank(generated_text):')
    assert "await document_knowledge.answer_from_general_knowledge(generated_text" in MAIN[k:k + 600]
    assert k < MAIN.index('gen_key = str(capture.get("generated_text") or "llm_content").strip()', k)   # before the capture, so the gates and the verifier see the real answer
    assert "import document_knowledge   # 11dd" in MAIN


def test_a_blank_that_survives_is_never_scored_satisfied():
    import response_gates as RG
    trace = []
    text, gaps = RG.apply_response_gates("The owner's documents do not contain the answer.", goal="How much tax on $810,000?", goal_type="knowledge", trace=trace,
                                         recent_turns=[], fast_path_used=True, step_for=lambda: 1, metric=lambda n, v: None, fast_path_is_pure_recall=False)
    assert gaps == ["the answer only says the documents have nothing; the question was not answered"]
    assert trace[-1]["action"] == "blank_gate"
    text, gaps = RG.apply_response_gates("Roughly 37% federal plus state tax.", goal="How much tax on $810,000?", goal_type="knowledge", trace=[],
                                         recent_turns=[], fast_path_used=True, step_for=lambda: 1, metric=lambda n, v: None, fast_path_is_pure_recall=True)
    assert gaps == []
