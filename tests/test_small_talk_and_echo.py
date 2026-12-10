"""11br (agent side) -- what the voice feedback loop exposed, once the storm itself was stopped.

From the 2026-09-17 22:01 PT chat (run ids 193-205 in agent_run_history):
  * "Show me a binary search tree in python" -> browser.search_and_extract -> five links. Code
    to look at is knowledge, whatever verb introduces it.
  * "What's the difference between a red tree and a black tree?" right after the BST answer ->
    llm.knowledge_synthesis with the question ALONE -> a table about autumn foliage. The last
    turns of the chat travel with the goal now.
  * "Thank you." -> the refusal-recovery guard fired on a pleasantry and its re-prompt ("the owner
    is asking ... call a tool now") was quoted back to the owner. The guard never fires for
    conversation.
  * "So that's how it goes." -> the model echoed the goal and the verifier scored 1/1. An echo
    is not an answer; the gate is ground truth like the artifact gate.
  * "You", "Thank you very much.", "Thank you. Thank you." -> full agent runs (one of them a
    clarification menu). A short utterance with no question and no action word is conversation.
"""
import io
import sqlite3
import sqlite_conn
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as mod  # noqa: E402

SOURCE = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
UI = io.open(REPO / "openfist-service" / "static" / "main-ui.js", encoding="utf-8").read()
SEARCH_TOOLS = {"browser_session_open", "browser_navigate", "browser_extract", "browser_close"}


def route(goal, **kw):
    wf = mod.compile_host_fast_path_workflow(goal, host_tools_set=set(SEARCH_TOOLS),
                                             capability_preflight={"blocked": False}, **kw)
    return wf or {}


# --------------------------------------------------------------------------- small talk

@pytest.mark.parametrize("goal", [
    "Thank you.", "Thank you very much.", "Thank you. Thank you.", "Thanks so much!", "You",
    "So that's how it goes.", "fine then", "never mind", "ok great", "i see", "alright then", "good job",
])
def test_the_utterances_from_the_incident_are_conversation(goal):
    assert mod.detect_conversational_goal(goal), goal


@pytest.mark.parametrize("goal", [
    "open calculator", "show me a binary search tree in python", "what time is it", "how do I open notepad",
    "is it raining", "list my files", "remember my name is Alex", "screenshot", "email John the report",
])
def test_requests_are_not_mistaken_for_conversation(goal):
    assert not mod.detect_conversational_goal(goal), goal


def test_an_interrogative_only_counts_when_it_asks():
    assert mod.detect_conversational_goal("that is how it is")
    assert not mod.detect_conversational_goal("how is it done")


# --------------------------------------------------------------------------- the recovery guard

def test_the_refusal_guard_never_fires_for_conversation():
    idx = SOURCE.index('_goal_is_conversation = detect_conversational_goal(goal)')
    guard = SOURCE.index("if not _goal_is_conversation and ((_is_refusal or _is_narration)", idx)
    assert guard - idx < 600, "the gate must be the guard's own condition, not a later check"


# --------------------------------------------------------------------------- the echo gate

def test_an_echo_of_the_goal_is_detected():
    assert mod.response_echoes_goal("So that's how it goes.", "So that's how it goes.")
    assert mod.response_echoes_goal("Sure! So that's how it goes.", "so that's how it goes")
    assert not mod.response_echoes_goal("A red-black tree is a self-balancing binary search tree.", "red tree")
    assert not mod.response_echoes_goal("", "anything") and not mod.response_echoes_goal("x", "")


def test_the_echo_gate_is_ground_truth_like_the_artifact_gate():
    # 11bt.1: the gates live in response_gates.apply_response_gates; run_agent folds their gaps
    # into _artifact_gaps before the landing gate and the verdict write-back.
    gates = io.open(REPO / "openfist-service" / "response_gates.py", encoding="utf-8").read()
    assert "if response_echoes_goal(final_response, goal):" in gates and '"action": "echo_gate"' in gates
    idx = SOURCE.index("final_response, _gate_gaps = apply_response_gates(")
    assert "_artifact_gaps = list(_artifact_gaps) + _gate_gaps" in SOURCE[idx:idx + 700]
    assert idx < SOURCE.index("_contradiction = final_claim_contradicts_landing(final_response, trace)")
    assert idx < SOURCE.index("if _artifact_gaps:\n            # 11bt")


# --------------------------------------------------------------------------- code is knowledge

def test_show_me_code_in_a_language_is_answered_not_searched():
    wf = route("Show me a binary search tree in python")
    assert wf.get("workflow") == "llm.knowledge_synthesis", wf.get("workflow")
    prompt = wf["steps"][0]["args"]["prompt"]
    assert "fenced code block" in prompt and "No links, no search results" in prompt


@pytest.mark.parametrize("goal", [
    "give me a regex that matches an email address",
    "how do I implement a linked list in rust",
    "a python snippet that reverses a string",
])
def test_other_code_requests_are_knowledge_too(goal):
    assert mod.is_code_example_request(goal), goal
    assert route(goal).get("workflow") == "llm.knowledge_synthesis", goal


@pytest.mark.parametrize("goal", [
    "write a python script to rename my files and save it as rename.py",
    "create a file hello.py in the workspace",
    "run this python code",
])
def test_code_that_must_land_somewhere_is_still_an_artifact(goal):
    assert not mod.is_code_example_request(goal), goal


def test_web_lookups_still_search():
    assert route("Find the most recent post on the Iran war").get("workflow") == "browser.search_and_extract"


# --------------------------------------------------------------------------- the chat travels with the goal

def _conversation_db(tmp_path, monkeypatch):
    db = tmp_path / "openfist.db"
    with sqlite_conn.connect(db) as conn:
        conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT, role TEXT, "
                     "content TEXT, created_at TEXT, metadata_json TEXT)")
        rows = [
            ("c1", "user", "Show me a binary search tree in python"),
            ("c1", "system", "Agent stream started..."),
            ("c1", "ai_reasoning", "• [speed_path] noise"),
            ("c1", "ai_result", "class Node: ...\n\n---\n**Results: 2/2 criteria met**\n- ✅ x\n<details>trace</details>"),
            ("c1", "user", "What's the difference between a red tree and a black tree?"),
            ("c2", "user", "unrelated chat"),
        ]
        conn.executemany("INSERT INTO messages (conversation_id, role, content, created_at, metadata_json) VALUES (?,?,?,?,?)",
                         [(c, r, t, "2026-09-18T05:00:00", None) for c, r, t in rows])
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(db))
    return db


def test_recent_turns_are_the_chat_minus_noise_minus_the_current_goal(tmp_path, monkeypatch):
    _conversation_db(tmp_path, monkeypatch)
    turns = mod.recent_conversation_turns("c1", "What's the difference between a red tree and a black tree?")
    assert [t["role"] for t in turns] == ["user", "assistant"]
    assert turns[0]["content"] == "Show me a binary search tree in python"
    assert turns[1]["content"] == "class Node: ...", "the scoreboard and trace are not context"
    assert mod.recent_conversation_turns("", "x") == [] and mod.recent_conversation_turns("nope", "x") == []


def test_the_knowledge_fast_path_sees_the_conversation():
    turns = [{"role": "user", "content": "Show me a binary search tree in python"},
             {"role": "assistant", "content": "class Node: ..."}]
    wf = route("What's the difference between a red tree and a black tree?", recent_turns=turns)
    assert wf.get("workflow") == "llm.knowledge_synthesis"
    prompt = wf["steps"][0]["args"]["prompt"]
    assert "Recent conversation" in prompt and "binary search tree" in prompt
    assert prompt.index("Recent conversation") < prompt.index("The user asked:")
    assert "Recent conversation" not in route("What's the difference between a red tree and a black tree?")["steps"][0]["args"]["prompt"]


def test_the_step_prompt_and_the_conversational_path_see_it_too():
    assert "Recent conversation (the goal continues it):" in SOURCE
    assert '*[{"role": t["role"], "content": t["content"]} for t in recent_turns],' in SOURCE
    assert "recent_turns=recent_turns," in SOURCE


def test_the_ui_says_which_chat_the_goal_continues():
    assert "conversation_id: Optional[str]" in SOURCE
    idx = UI.index("async function streamAgentRun")
    assert "requestPayload.conversation_id = _currentConversationId" in UI[idx:idx + 900]


# --------------------------------------------------------------------------- 11ce.3: a greeting is a prefix
@pytest.mark.parametrize("goal", [
    "hi there, how are you today?", "Hey Alex, how are we doing?", "hello there!", "Good morning, how are things?", "hi there",
])
def test_a_greeting_followed_by_a_pleasantry_is_conversation(goal, monkeypatch):
    monkeypatch.setenv("OPENFIST_OWNER_NAME", "Alex, Alex Doe")   # 11eu: the owner's name comes from .env
    """The first nightly bench: 'hi there, how are you today?' became a search of his documents (11ce.3)."""
    assert mod.detect_conversational_goal(goal), goal


@pytest.mark.parametrize("goal", ["hi, open notepad", "hello, what time is it", "hey, which programs are running right now", "hi there, delete the file"])
def test_a_greeting_in_front_of_a_request_is_still_a_request(goal):
    assert not mod.detect_conversational_goal(goal), goal


def test_the_owner_s_name_in_a_greeting_comes_from_env_not_the_code(monkeypatch):
    """11eu: no person's name is built into the greeting; OPENFIST_OWNER_NAME supplies it."""
    monkeypatch.delenv("OPENFIST_OWNER_NAME", raising=False)
    assert not mod.detect_conversational_goal("Hey Alex, how are we doing?")
    monkeypatch.setenv("OPENFIST_OWNER_NAME", "Alex, Alex Doe")
    assert mod.detect_conversational_goal("Hey Alex, how are we doing?")
    assert mod.detect_conversational_goal("hello Alex Doe!")
    assert not mod.detect_conversational_goal("hey Alex, open notepad and type hello")
