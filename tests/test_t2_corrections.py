"""11fg -- wishlist T2: every correction becomes a check that would have caught it.

Alex's MacBook exchange of 2026-11-28 is the fixture: the price question went to his notes (the documents lane), he
corrected it ("Sure you can. Use my web browser."), and the case is kept; "check my corrections" replays it through the
compile step only -- no tool runs -- and it must not take the corrected road again.
"""
import asyncio
import io
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import corrections as C  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
DOCS = [{"action": "host_fast_path", "workflow": {"workflow": "llm.knowledge_synthesis", "inputs": {"documents": True}}}]


@pytest.fixture(autouse=True)
def _fresh():
    C._LAST.clear()
    yield
    C._LAST.clear()


@pytest.mark.parametrize("text", ["That's not what I wanted.", "No, I meant the M4 Max", "Sure you can. Use my web browser.", "that's wrong",
                                  "You didn't answer the question", "not what I asked for", "Wrong."])
def test_corrections_are_recognised(text):
    assert C.is_correction(text)


@pytest.mark.parametrize("text", ["What about Amazon?", "thanks, that's great", "is it wrong to buy refurbished?", "no rush", "sure, why not"])
def test_ordinary_follow_ups_are_not(text):
    assert not C.is_correction(text)


def test_the_road_a_run_took():
    assert C.route_of(DOCS) == "llm.knowledge_synthesis"
    assert C.route_of([{"action": "run_tool", "tool": "app_launch"}]) == "planner"
    assert C.route_of([]) == "answer"


def test_his_exchange_becomes_a_case_and_the_check_judges_the_road(tmp_path):
    db = str(tmp_path / "m.db")
    q = "Can you look them up and send me links on the cheapest one?"
    assert C.observe(db, "461", q, "completed", DOCS, "I cannot look up real-time pricing ...") is None
    cid = C.observe(db, "462", "Sure you can. Use my web browser.", "completed", [{"action": "run_tool"}], "I did not finish this")
    assert cid
    case = C.cases(db)[0]
    assert case["goal"] == q and case["route"] == "llm.knowledge_synthesis" and case["correction"].startswith("Sure you can")
    still = C.check(db, lambda g: "llm.knowledge_synthesis")
    assert still[0]["state"] == "still"
    fixed = C.check(db, lambda g: "research.web")
    assert fixed[0]["state"] == "fixed" and C.cases(db)[0]["state"] == "fixed"
    text = C.render(fixed)
    assert text.startswith("1 correction(s) on file: 1 fixed, 0 still go the old way.") and "went to llm.knowledge_synthesis; now research.web" in text


def test_a_correction_of_a_correction_is_not_a_second_case(tmp_path):
    db = str(tmp_path / "m.db")
    C.observe(db, "1", "draw a cat", "completed", [], "here")
    C.observe(db, "2", "that's not what I wanted", "completed", [], "x")
    C.observe(db, "3", "no, I meant a dog", "completed", [], "y")
    assert len(C.cases(db)) == 1 and C.cases(db)[0]["goal"] == "draw a cat"


def test_the_words_and_the_answer(tmp_path):
    db = str(tmp_path / "m.db")
    assert C.compile_corrections("check my corrections", set())["steps"][0]["tool"] == "__corrections__"
    assert C.compile_corrections("what did I correct?", set()) and not C.compile_corrections("correct my spelling", set())

    class Ports:
        db_path = db
    C.configure(lambda g: "planner")
    out = asyncio.run(C.run_step({"args": {}}, {}, run_id="1", ports=Ports()))
    assert out["summary"].startswith("No corrections on file yet.")


def test_wired_in_the_service():
    assert "corrections.observe(get_memory_db_path(), run_id, goal, normalized_status, trace, env_settings.scrub_env_display(final_response))" in MAIN   # 11fu d
    assert "corrections.compile_corrections(_og, host_tools_set)" in MAIN and '"__corrections__": corrections.run_step' in MAIN
    assert "corrections.configure(lambda g: (compile_host_fast_path_workflow(g," in MAIN


def test_the_real_compile_step_no_longer_sends_his_question_to_his_notes():
    import openfist_main as m  # noqa: PLC0415
    route = m.compile_host_fast_path_workflow("What's the cheapest MacBook Pro M4 max 64gb 1tb ssd available on the market?",
                                              host_tools_set={t.lower() for t in m.agent_host_tools()}, capability_preflight={"blocked": False})
    assert (route or {}).get("workflow") != "llm.knowledge_synthesis" or not ((route or {}).get("inputs") or {}).get("documents")
