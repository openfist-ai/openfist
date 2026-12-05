"""Tests for memory_manager.py — taught processes and user knowledge."""

import json
import os
import sqlite3
import tempfile
from pathlib import Path

import pytest


# Point the memory DB to a temp location before importing
_TMP_DIR = tempfile.mkdtemp()
_TMP_DB = str(Path(_TMP_DIR) / "test_memory.db")
os.environ["OPENFIST_MEMORY_DB"] = _TMP_DB

# Now import the module under test
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "openfist-service"))

from memory_manager import (
    ensure_longterm_tables,
    create_process,
    update_process,
    delete_process,
    get_process,
    get_process_by_name,
    list_processes,
    create_knowledge,
    update_knowledge,
    delete_knowledge,
    get_knowledge,
    list_knowledge,
    match_process,
    fetch_relevant_knowledge,
    detect_teach_intent,
    parse_process_from_natural_language,
    build_knowledge_prompt_block,
    build_process_prompt_block,
    process_to_semantic_plan_steps,
)


@pytest.fixture(autouse=True)
def fresh_db():
    """Reset the test database before each test."""
    if Path(_TMP_DB).exists():
        Path(_TMP_DB).unlink()
    ensure_longterm_tables()
    yield
    if Path(_TMP_DB).exists():
        Path(_TMP_DB).unlink()


# -----------------------------------------------------------------------
# Taught Process CRUD
# -----------------------------------------------------------------------

class TestProcessCRUD:
    def test_create_process(self):
        proc = create_process(
            name="morning routine",
            trigger_phrases=["do my morning routine", "morning routine"],
            steps=[
                {"instruction": "Open Chrome"},
                {"instruction": "Go to gmail.com"},
                {"instruction": "Open Slack"},
            ],
            description="My morning startup routine",
        )
        assert proc["name"] == "morning routine"
        assert len(proc["steps"]) == 3
        assert proc["steps"][0]["order"] == 1
        assert proc["steps"][2]["order"] == 3
        assert proc["enabled"] is True
        assert proc["version"] == 1

    def test_create_process_duplicate_name_raises(self):
        create_process(name="test", trigger_phrases=["test"], steps=[{"instruction": "do something"}])
        with pytest.raises(ValueError, match="already exists"):
            create_process(name="test", trigger_phrases=["test2"], steps=[{"instruction": "other"}])

    def test_create_process_no_name_raises(self):
        with pytest.raises(ValueError, match="name is required"):
            create_process(name="", trigger_phrases=["x"], steps=[{"instruction": "x"}])

    def test_create_process_no_steps_raises(self):
        with pytest.raises(ValueError, match="step"):
            create_process(name="x", trigger_phrases=["x"], steps=[])

    def test_get_process_by_id(self):
        proc = create_process(name="fetch-test", trigger_phrases=["ft"], steps=[{"instruction": "s1"}])
        fetched = get_process(proc["id"])
        assert fetched is not None
        assert fetched["name"] == "fetch-test"

    def test_get_process_by_name(self):
        create_process(name="named-proc", trigger_phrases=["np"], steps=[{"instruction": "s1"}])
        fetched = get_process_by_name("named-proc")
        assert fetched is not None
        assert fetched["name"] == "named-proc"

    def test_get_process_not_found(self):
        assert get_process(99999) is None

    def test_list_processes(self):
        create_process(name="a", trigger_phrases=["a"], steps=[{"instruction": "s"}])
        create_process(name="b", trigger_phrases=["b"], steps=[{"instruction": "s"}])
        procs = list_processes(enabled_only=False)
        assert len(procs) >= 2

    def test_update_process(self):
        proc = create_process(name="upd", trigger_phrases=["u"], steps=[{"instruction": "s1"}])
        updated = update_process(proc["id"], description="new desc", tags=["tag1", "tag2"])
        assert updated["description"] == "new desc"
        assert "tag1" in updated["tags"]
        assert updated["version"] == 2

    def test_update_process_not_found(self):
        with pytest.raises(ValueError, match="not found"):
            update_process(99999, description="x")

    def test_delete_process(self):
        proc = create_process(name="del", trigger_phrases=["d"], steps=[{"instruction": "s"}])
        assert delete_process(proc["id"]) is True
        assert get_process(proc["id"]) is None

    def test_delete_process_not_found(self):
        assert delete_process(99999) is False

    def test_default_triggers_use_name(self):
        proc = create_process(name="my-thing", trigger_phrases=[], steps=[{"instruction": "s"}])
        assert "my-thing" in proc["trigger_phrases"]


# -----------------------------------------------------------------------
# User Knowledge CRUD
# -----------------------------------------------------------------------

class TestKnowledgeCRUD:
    def test_create_knowledge(self):
        entry = create_knowledge(content="My name is Alex", category="identity", priority=9)
        assert entry["content"] == "My name is Alex"
        assert entry["category"] == "identity"
        assert entry["priority"] == 9
        assert entry["enabled"] is True

    def test_create_knowledge_empty_raises(self):
        with pytest.raises(ValueError, match="Content is required"):
            create_knowledge(content="")

    def test_get_knowledge(self):
        entry = create_knowledge(content="test fact")
        fetched = get_knowledge(entry["id"])
        assert fetched is not None
        assert fetched["content"] == "test fact"

    def test_get_knowledge_not_found(self):
        assert get_knowledge(99999) is None

    def test_list_knowledge(self):
        create_knowledge(content="fact 1")
        create_knowledge(content="fact 2")
        entries = list_knowledge(enabled_only=False)
        assert len(entries) >= 2

    def test_list_knowledge_by_category(self):
        create_knowledge(content="pref 1", category="preference")
        create_knowledge(content="rule 1", category="rule")
        prefs = list_knowledge(category="preference")
        assert all(e["category"] == "preference" for e in prefs)

    def test_update_knowledge(self):
        entry = create_knowledge(content="old content")
        updated = update_knowledge(entry["id"], content="new content", priority=8)
        assert updated["content"] == "new content"
        assert updated["priority"] == 8

    def test_update_knowledge_not_found(self):
        with pytest.raises(ValueError, match="not found"):
            update_knowledge(99999, content="x")

    def test_delete_knowledge(self):
        entry = create_knowledge(content="to delete")
        assert delete_knowledge(entry["id"]) is True
        assert get_knowledge(entry["id"]) is None

    def test_delete_knowledge_not_found(self):
        assert delete_knowledge(99999) is False

    def test_priority_clamped(self):
        entry = create_knowledge(content="min test", priority=0)
        assert entry["priority"] == 1
        entry2 = create_knowledge(content="max test", priority=999)
        assert entry2["priority"] == 10


# -----------------------------------------------------------------------
# Process Matching
# -----------------------------------------------------------------------

class TestProcessMatching:
    def test_exact_trigger_match(self):
        create_process(
            name="deploy",
            trigger_phrases=["deploy to staging", "push to staging"],
            steps=[{"instruction": "run deploy script"}],
        )
        result = match_process("deploy to staging")
        assert result is not None
        assert result["name"] == "deploy"
        assert result["match_confidence"] >= 0.9

    def test_name_in_goal_matches(self):
        create_process(name="morning routine", trigger_phrases=["morning"], steps=[{"instruction": "s"}])
        result = match_process("do my morning routine please")
        assert result is not None
        assert result["name"] == "morning routine"

    def test_no_match(self):
        create_process(name="deploy", trigger_phrases=["deploy staging"], steps=[{"instruction": "s"}])
        result = match_process("open notepad")
        assert result is None

    def test_token_overlap_match(self):
        create_process(
            name="email-check",
            trigger_phrases=["check my email", "look at email"],
            steps=[{"instruction": "open gmail"}],
        )
        result = match_process("check the email please")
        assert result is not None
        assert result["name"] == "email-check"

    def test_empty_goal_returns_none(self):
        assert match_process("") is None

    def test_disabled_process_not_matched(self):
        proc = create_process(name="disabled-proc", trigger_phrases=["nope"], steps=[{"instruction": "s"}])
        update_process(proc["id"], enabled=False)
        assert match_process("nope") is None


# -----------------------------------------------------------------------
# Knowledge Retrieval
# -----------------------------------------------------------------------

class TestKnowledgeRetrieval:
    def test_relevant_knowledge(self):
        create_knowledge(content="I prefer dark mode in all apps", category="preference", priority=8)
        create_knowledge(content="The server is at 192.168.1.100", category="fact")
        results = fetch_relevant_knowledge(goal="open the settings app", limit=10)
        assert len(results) >= 1

    def test_high_priority_always_included(self):
        create_knowledge(content="Always be polite", category="rule", priority=10)
        results = fetch_relevant_knowledge(goal="random unrelated query", limit=10)
        assert any("polite" in r["content"] for r in results)

    def test_empty_goal_returns_top(self):
        create_knowledge(content="fact A", priority=3)
        create_knowledge(content="fact B", priority=9)
        results = fetch_relevant_knowledge(goal="", limit=2)
        assert len(results) <= 2
        # Higher priority should come first
        if len(results) == 2:
            assert results[0]["priority"] >= results[1]["priority"]


# -----------------------------------------------------------------------
# Teach Intent Detection
# -----------------------------------------------------------------------

class TestTeachIntentDetection:
    def test_teach_process(self):
        result = detect_teach_intent("teach you to open Chrome, then go to gmail, then check email")
        assert result is not None
        assert result["intent"] == "teach_process"

    def test_when_i_say_pattern(self):
        result = detect_teach_intent("when I say 'morning routine', open Chrome and go to gmail")
        assert result is not None
        assert result["intent"] == "teach_process"
        assert result["payload"]["trigger_phrase"] == "morning routine"

    def test_remember_knowledge(self):
        result = detect_teach_intent("remember that my name is Alex")
        assert result is not None
        assert result["intent"] == "remember_knowledge"
        assert "Alex" in result["payload"]["content"]

    def test_note_fact(self):
        result = detect_teach_intent("note that the database server is db.example.com")
        assert result is not None
        assert result["intent"] == "remember_knowledge"

    def test_forget_process(self):
        result = detect_teach_intent("forget the process called morning routine")
        assert result is not None
        assert result["intent"] == "forget_process"
        assert result["payload"]["name"] == "morning routine"

    def test_list_processes(self):
        result = detect_teach_intent("list all my taught processes")
        assert result is not None
        assert result["intent"] == "list_processes"

    def test_no_teach_intent(self):
        result = detect_teach_intent("open notepad and type hello")
        assert result is None

    def test_create_process_pattern(self):
        result = detect_teach_intent("create a process called deploy: push code, then run tests, then restart server")
        assert result is not None
        assert result["intent"] == "teach_process"

    def test_my_name_is(self):
        result = detect_teach_intent("my name is Alex")
        assert result is not None
        assert result["intent"] == "remember_knowledge"

    def test_always_pattern(self):
        result = detect_teach_intent("always use dark mode when opening settings")
        assert result is not None
        # Could be knowledge or process depending on step detection


# -----------------------------------------------------------------------
# Natural Language Process Parsing
# -----------------------------------------------------------------------

class TestProcessParsing:
    def test_comma_separated_steps(self):
        result = parse_process_from_natural_language("open Chrome, go to gmail, check inbox")
        assert len(result["steps"]) == 3
        assert result["steps"][0]["instruction"] == "open Chrome"

    def test_then_separated_steps(self):
        result = parse_process_from_natural_language("open notepad then type hello then save the file")
        assert len(result["steps"]) == 3

    def test_single_step(self):
        result = parse_process_from_natural_language("open Chrome")
        assert len(result["steps"]) >= 1

    def test_trigger_phrase_sets_name(self):
        result = parse_process_from_natural_language("open gmail and check email", trigger_phrase="morning email")
        assert result["name"] == "morning-email"
        assert "morning email" in result["trigger_phrases"]

    def test_steps_have_order(self):
        result = parse_process_from_natural_language("a, b, c")
        for i, step in enumerate(result["steps"]):
            assert step["order"] == i + 1


# -----------------------------------------------------------------------
# Prompt Building
# -----------------------------------------------------------------------

class TestPromptBuilding:
    def test_knowledge_prompt_block(self):
        create_knowledge(content="User prefers Firefox", category="preference", priority=8)
        block = build_knowledge_prompt_block(goal="open a browser", limit=5)
        assert "Firefox" in block
        assert "preference" in block

    def test_empty_knowledge_returns_empty(self):
        block = build_knowledge_prompt_block(goal="anything")
        assert block == ""

    def test_process_prompt_block(self):
        proc = create_process(
            name="test-proc",
            trigger_phrases=["test"],
            steps=[{"instruction": "step one"}, {"instruction": "step two"}],
        )
        proc["match_confidence"] = 0.88
        block = build_process_prompt_block(proc)
        assert "test-proc" in block
        assert "step one" in block
        assert "0.88" in block

    def test_process_to_plan_steps(self):
        proc = {
            "steps": [
                {"instruction": "open Chrome", "order": 1},
                {"action": "browser_navigate", "args": {"url": "gmail.com"}, "order": 2},
            ]
        }
        plan_steps = process_to_semantic_plan_steps(proc)
        assert len(plan_steps) == 2
        assert plan_steps[0]["kind"] == "instruction"
        assert plan_steps[1]["kind"] == "run_tool"
        assert plan_steps[1]["tool"] == "browser_navigate"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
