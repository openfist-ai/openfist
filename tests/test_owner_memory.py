"""11ck -- owner memory as a first-class store (roadmap item 7).

The store existed (memory_manager.user_knowledge, "remember that ..."). What was missing: statements kept
whole ("I prefer dark mode", not "dark mode"), facts about the owner's world ("my Arma servers are on
game-server-1 and game-server-2"), aliases ("call KITCHEN-PC kitchen" -> "restart kitchen" reaches the real
machine), forgetting from the chat, and the facts reaching EVERY prompt the owner's words can matter to.
"""
import io
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import memory_manager as M  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()


@pytest.fixture(autouse=True)
def _own_db(tmp_path, monkeypatch):
    """memory_manager reads OPENFIST_MEMORY_DB on every call: each test gets its own empty database, and no other
    test file's database is touched (the env is restored after)."""
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(tmp_path / "owner-memory.db"))
    M.ensure_longterm_tables()


# ----------------------------------------------------------------------------- what is recognised, and kept whole
def test_statements_are_kept_whole_and_classified():
    cases = {
        "I prefer dark mode": ("I prefer dark mode", "preference"),
        "I usually work from the den": ("I usually work from the den", "preference"),
        "my name is Alex": ("my name is Alex", "identity"),
        "I am a platform engineer": ("I am a platform engineer", "identity"),
        "my Arma servers are on game-server-1 and game-server-2": ("my Arma servers are on game-server-1 and game-server-2", "fact"),
        "our router is at 192.168.1.1": ("our router is at 192.168.1.1", "fact"),
        "remember that the server reboots, then updates": ("the server reboots, then updates", "fact"),   # "then" in a fact is not a process
        "note that the arma server restarts at 4am": ("the arma server restarts at 4am", "fact"),
        "always open notepad when I say hi": ("open notepad when I say hi", "rule"),
    }
    for goal, (content, category) in cases.items():
        got = M.detect_teach_intent(goal)
        assert got and got["intent"] == "remember_knowledge", goal
        assert got["payload"]["content"] == content and got["payload"]["category"] == category, goal


def test_ordinary_requests_and_loose_likes_are_not_facts():
    for goal in ("tidy my downloads", "I like this plan, do it", "I prefer dark mode, so switch it", "open notepad and type I prefer tea",
                 "what is my ip address", "my downloads folder is a mess, tidy it up please then tell me"):
        got = M.detect_teach_intent(goal)
        assert got is None or got["intent"] not in ("remember_knowledge",), (goal, got)


def test_an_alias_is_a_fact_with_a_target():
    for goal in ("call KITCHEN-PC kitchen", "call my wife's PC KITCHEN-PC 'kitchen'", "kitchen means the PC named KITCHEN-PC",
                 "\"kitchen\" is the computer called KITCHEN-PC", "kitchen refers to the machine named KITCHEN-PC"):
        got = M.detect_teach_intent(goal)
        assert got and got["intent"] == "remember_knowledge" and got["payload"]["category"] == "alias", goal
        assert got["payload"]["meta"] == {"alias": "kitchen", "target": "KITCHEN-PC"} and got["payload"]["content"] == "kitchen = KITCHEN-PC", goal
    assert M.detect_teach_intent("call it a day") is None
    assert M.detect_teach_intent("call me maybe") is None or M.detect_teach_intent("call me maybe")["payload"].get("category") != "alias"


def test_aliases_expand_as_whole_words_for_the_owner_compilers_only():
    M.create_knowledge(content="kitchen = KITCHEN-PC", category="alias", meta={"alias": "kitchen", "target": "KITCHEN-PC"})
    M.create_knowledge(content="den = DEN-PC", category="alias", meta={"alias": "den", "target": "DEN-PC"})
    assert M.aliases() == {"kitchen": "KITCHEN-PC", "den": "DEN-PC"}
    assert M.expand_aliases("restart kitchen") == ("restart KITCHEN-PC", [("kitchen", "KITCHEN-PC")])
    assert M.expand_aliases("Restart Kitchen and the den")[0] == "Restart KITCHEN-PC and the DEN-PC"
    assert M.expand_aliases("tidy the kitchen-photos folder") == ("tidy the kitchen-photos folder", [])     # not inside a longer word
    assert M.expand_aliases("hidden garden") == ("hidden garden", [])
    # the chain of owner compilers sees the expanded goal; everything else sees what the owner typed
    assert "_og = _mm_expand_aliases(goal)[0]" in MAIN
    chain = MAIN[MAIN.index("return credential_gate.compile_remote_restart(_og"):]
    chain = chain[:chain.index("\n")]
    assert "(goal, host_tools_set)" not in chain and chain.count("(_og, host_tools_set)") >= 13


# ----------------------------------------------------------------------------- forgetting works from the chat
def test_forget_that_removes_matching_facts_or_the_latest_one():
    M.create_knowledge(content="my router is at 192.168.1.1", category="fact")
    M.create_knowledge(content="I prefer dark mode", category="preference")
    M.create_knowledge(content="my Arma servers are on game-server-1 and game-server-2", category="fact")
    assert M.detect_teach_intent("forget that my router is at 192.168.1.1") == {"intent": "forget_knowledge", "payload": {"content_hint": "my router is at 192.168.1.1"}}
    removed = M.forget_knowledge_matching("my router is at 192.168.1.1")
    assert [r["content"] for r in removed] == ["my router is at 192.168.1.1"]
    assert [r["content"] for r in M.forget_knowledge_matching("the arma servers")] == ["my Arma servers are on game-server-1 and game-server-2"]   # by words
    assert M.forget_knowledge_matching("something never said") == []
    assert M.detect_teach_intent("forget that") == {"intent": "forget_knowledge", "payload": {"content_hint": ""}}
    assert [r["content"] for r in M.forget_knowledge_matching("")] == ["I prefer dark mode"]                                         # the latest one
    assert M.list_knowledge(enabled_only=False) == []
    # the chat path calls it, and the API-only stub is gone
    assert "_removed = _mm_forget_knowledge_matching(_hint)" in MAIN and "please use the knowledge management API" not in MAIN


def test_the_alias_reply_and_the_category_reach_the_store():
    assert '_mm_create_knowledge(content=_content, category=str(_teach_payload.get("category") or "general"), priority=7, meta=_teach_payload.get("meta"))' in MAIN
    assert 'means {_teach_payload[\'meta\'][\'target\']} from now on' in MAIN


# ----------------------------------------------------------------------------- the facts reach every prompt
def test_the_block_names_the_owner_and_reaches_the_planner_the_step_loop_the_document_answer_the_synthesis_and_small_talk():
    M.create_knowledge(content="my Arma servers are on game-server-1 and game-server-2", category="fact", priority=7)
    block = M.build_knowledge_prompt_block(goal="what changed on my arma servers", limit=6)
    assert block.startswith("Owner facts (stated by the owner earlier; apply them, do not question them):") and "game-server-1" in block
    # planner (stage 1) -- already there
    assert "_knowledge_block = _mm_build_knowledge_prompt_block(goal=goal, limit=8)" in MAIN
    # the per-step loop: in the stable prefix, right after the tool catalogue
    i = MAIN.index('f"Available tools: {host_tools_text}\\n"')
    assert '+ (f"{_owner_block}\\n" if _owner_block else "")' in MAIN[i:i + 300]
    assert "_owner_block = _mm_build_knowledge_prompt_block(goal=goal, limit=6)" in MAIN[MAIN.rindex("\n", 0, i) - 400:i]
    # the document answer and the knowledge synthesis, once per compile
    k = MAIN.index("def compile_host_fast_path_workflow(")
    body = MAIN[k:MAIN.index("\ndef ", k + 10)]
    assert body.count("_owner_block = _mm_build_knowledge_prompt_block(goal=goal, limit=6)") == 1
    assert body.count('+ (f"{_owner_block}\\n\\n" if _owner_block else "")') == 2
    assert body.index("_owner_block = _mm_build") < body.index('f"DOCUMENTS:\\n{_doc_context}') and body.index("_owner_block = _mm_build") < body.index('f"The user asked: {_kq_stripped}')
    # small talk
    assert '_conv_owner = _mm_build_knowledge_prompt_block(goal=goal, limit=6)' in MAIN and '(("\\n\\n" + _conv_owner) if _conv_owner else "")' in MAIN
