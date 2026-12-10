"""REQUIREMENTS 11fu / PLAN 10aw -- the wrong answers in the owner's own runs (2026-12-07), one test per class.

a  the request's frame leaked into the query: "find the cheapest version of this available on the internet: MacBook Pro
   M4 Max ..." searched the frame and came back with flights (runs 575, 576); "find and print out the .env file from
   openfist" searched for a file NAMED "print out env openfist" (runs 572-574);
b  a correction did not carry the request it corrects: "I'm looking for a macbook, not a flight" (run 577);
c  the planner fetched google.com/search and read the script-only page as "the landing page" (run 578), and "Search the
   internet for this: ..." was not recognised as a search at all;
d  "print out the full openfist /app/.env" looked for /app/.env on Windows (runs 570, 571); asked for his .env, the
   owner gets the whole file as written (his decision, 2026-12-08), and its lines go nowhere else.
"""
from __future__ import annotations

import json
import sqlite3
import sqlite_conn
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as mod  # noqa: E402
import conversation_context  # noqa: E402
import corrections  # noqa: E402
import env_settings  # noqa: E402
import fresh_facts  # noqa: E402
import local_files  # noqa: E402
import query_frame  # noqa: E402

RUN_575 = "find the cheapest version of this available on the internet: MacBook Pro M4 Max 64TB 1TB SSD 40-Core GPU 16 in"
RUN_577 = "I'm looking for a macbook, not a flight"
RUN_578 = "Search the internet for this: MacBook Pro M4 Max 64GB 1TB"
WEB = {"browser_session_open", "browser_navigate", "browser_extract", "browser_close"}


def _compile(goal, tools=WEB, recent=None):
    return mod.compile_host_fast_path_workflow(goal, host_tools_set=set(tools) | {"file_search", "file_fetch"},
                                               capability_preflight={}, host_platform="windows", recent_turns=recent)


# ------------------------------------------------------------------------------------------------ a
@pytest.mark.parametrize("text, want", [
    ("cheapest version of this available on the internet: MacBook Pro M4 Max 64GB 1TB", "cheapest MacBook Pro M4 Max 64GB 1TB"),
    ("this: MacBook Pro M4 Max 64GB 1TB", "MacBook Pro M4 Max 64GB 1TB"),
    ("the lowest price for these: RTX 5090 founders edition", "lowest price RTX 5090 founders edition"),
    ("cheapest MacBook Pro available on the internet", "cheapest MacBook Pro"),
    # not frames: left alone
    ("Note: buy milk", "Note: buy milk"), ("meeting at 3:00 pm", "meeting at 3:00 pm"),
    ("latest news on the Iran war", "latest news on the Iran war"), ("Jaxon Smith-Njigba picture", "Jaxon Smith-Njigba picture"),
])
def test_the_frame_is_not_the_query(text, want):
    assert query_frame.strip_request_frame(text) == want


def test_every_web_road_searches_the_subject_not_the_frame():
    assert mod.clean_web_search_query(RUN_575[len("find "):]) == "cheapest MacBook Pro M4 Max 64TB 1TB SSD 40-Core GPU 16 in"
    wf = _compile(RUN_575)
    assert wf and wf["workflow"] == "research.web", wf and wf.get("workflow")      # a price request reads the stores' pages
    assert wf["inputs"]["prices"] is True
    for q in wf["inputs"]["queries"]:
        assert "internet" not in q.lower() and "this" not in q.lower().split() and "MacBook Pro M4 Max" in q


def test_a_price_request_said_as_a_command_is_a_price_question():
    assert fresh_facts.is_price_request(RUN_575)
    assert fresh_facts.is_price_request("find me the lowest price on a PS5")
    assert not fresh_facts.is_price_request("find the latest news on the Iran war")      # a lookup, not a price
    assert not fresh_facts.is_price_request("buy the cheapest MacBook on Amazon")        # an act, left to the browser


@pytest.mark.parametrize("goal, want", [
    ("find and print out the .env file from openfist", ".env"),
    ("find the .gitignore in my projects folder", ".gitignore"),
    ("find and display the contents of the budget spreadsheet", "budget"),
    ("find the Alex Doe resume pdf in my documents and send me a copy", "Alex Doe"),
])
def test_what_to_do_with_a_file_is_not_its_name(goal, want):
    assert local_files.parse_file_search_request(goal)["query"] == want


# ------------------------------------------------------------------------------------------------ b
def _turns(*texts):
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": t} for i, t in enumerate(texts)]


def test_a_correction_carries_the_request_it_corrects():
    recent = _turns(RUN_575, "Top results: Compare Cheap Flights ...", RUN_577)
    assert corrections.fold(RUN_577, recent) == RUN_575                    # the subject was right; the road was wrong
    assert corrections.fold("I'm looking for a hotel, not a flight", _turns("find a cheap flight to Denver")) == "find a cheap hotel to Denver"
    assert corrections.fold("notepad, not wordpad", _turns("open wordpad")) == "open notepad"


@pytest.mark.parametrize("goal, recent", [
    (RUN_577, []),                                                         # nothing to correct
    ("open notepad, not wordpad", _turns("what time is it")),             # shares nothing with the turn before
    ("I'm looking for a new job in Seattle", _turns("what is a hash table?")),
    ("find the cheapest flight to Denver", _turns(RUN_575)),               # a new request is a new request
])
def test_anything_else_is_left_as_said(goal, recent):
    assert corrections.fold(goal, recent) == goal


def test_the_folded_correction_is_filed_in_his_words(tmp_path):
    db = tmp_path / "c.db"
    corrections._LAST.clear()
    corrections.fold("what time is it", [])                                # the run before starts the way every run does
    corrections.observe(db, 576, RUN_575, "completed", [{"action": "host_fast_path", "workflow": {"workflow": "browser.search_and_extract"}}], "flights")
    folded = corrections.fold(RUN_577, _turns(RUN_575, "flights"))
    case = corrections.observe(db, 577, folded, "completed", [], "a MacBook answer")
    assert case is not None
    rows = corrections.cases(db)
    assert rows[-1]["correction"] == RUN_577 and rows[-1]["route"] == "browser.search_and_extract"


# ------------------------------------------------------------------------------------------------ c
def test_a_google_results_url_is_read_on_bing():
    url = "https://www.google.com/search?q=cheapest+MacBook+Pro+M4+Max+64GB+RAM+1TB"
    assert query_frame.readable_search_url(url) == "https://www.bing.com/search?q=cheapest+MacBook+Pro+M4+Max+64GB+RAM+1TB"
    assert mod.normalize_host_tool_args("browser_navigate", {"session_id": "s", "url": url})["url"].startswith("https://www.bing.com/search?q=")
    for other in ("https://www.google.com/maps?q=x", "https://example.com/search?q=y", "https://www.bing.com/search?q=z"):
        assert query_frame.readable_search_url(other) == other


def test_search_the_internet_for_this_is_a_search_for_the_subject():
    assert mod.extract_generic_web_search_query(RUN_578)
    wf = _compile(RUN_578)
    assert wf and wf["workflow"] == "browser.search_and_extract", wf and wf.get("workflow")
    assert wf["inputs"]["query"] == "MacBook Pro M4 Max 64GB 1TB"


# ------------------------------------------------------------------------------------------------ d
@pytest.mark.parametrize("goal", [
    "print out the full openfist /app/.env", "print out the full openfist d:/openfist/app/.env",
    "find and print out the .env file from openfist", "what's in my .env?", "show me the env file",
    "Look how easy that way:\n\nD:\\openfist>dir /s .env\n Volume in drive D is NVMeData\n Directory of D:\\openfist",
])
def test_his_env_is_his_env(goal):
    assert env_settings.asks_for_env_file(goal)
    wf = _compile(goal)
    assert wf and wf["workflow"] == "settings.show_env"
    assert "steps" in wf and "=" not in json.dumps(wf["steps"])              # the file's text is never in the workflow


@pytest.mark.parametrize("goal", [
    "add OPENFIST_FOO=1 to the .env", "print the .env in my game-server project", "show C:\\src\\game\\.env",
    "show me .env.example", "what environment variables are set",
])
def test_anything_else_is_not_the_env_road(goal):
    assert not env_settings.asks_for_env_file(goal)


def test_the_whole_file_as_written_and_its_lines_go_nowhere_else(tmp_path):
    env = tmp_path / ".env"
    body = "# the owner's keys\nOPENFIST_FAKE_TOKEN=tok-1234567890\nOPENFIST_FAKE_PASSWORD=\"has spaces\"\n\nX=```odd```\n"
    env.write_bytes(body.encode("utf-8"))
    answer = env_settings.show_env_answer(env)
    assert env_settings.show_env_answer(env) == answer
    crlf = tmp_path / "crlf.env"
    crlf.write_bytes(body.encode("utf-8").replace(b"\n", b"\r\n"))     # a Windows file shows the same lines
    assert body.rstrip("\n") in env_settings.show_env_answer(crlf)
    assert body.rstrip("\n") in answer                                     # every value, exactly as written
    scrubbed = env_settings.scrub_env_display(answer)
    assert "tok-1234567890" not in scrubbed and "exactly as written" in scrubbed
    as_json = json.dumps({"final_response": answer}, ensure_ascii=False)
    clean = env_settings.scrub_env_display(as_json)
    assert "tok-1234567890" not in clean and json.loads(clean)["final_response"].startswith("**Your OpenFist settings file**")
    cut = answer[:answer.index("tok-") + 6]                                 # a preview cut mid-file
    assert "tok-1" not in env_settings.scrub_env_display(cut)
    assert "tok-1234567890" not in env_settings.show_env_answer(env, via_channel=True)   # never over the phone channel


def test_the_next_prompt_never_carries_the_env(tmp_path):
    env = tmp_path / ".env"
    env.write_bytes(b"OPENFIST_FAKE_TOKEN=tok-1234567890\n")
    db = tmp_path / "m.db"
    with sqlite_conn.connect(db) as c:
        c.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id TEXT, role TEXT, content TEXT)")
        c.executemany("INSERT INTO messages (conversation_id, role, content) VALUES (?,?,?)",
                      [("c1", "user", "print my .env"), ("c1", "ai_result", env_settings.show_env_answer(env)), ("c1", "user", "thanks, now what?")])
    turns = conversation_context.recent_conversation_turns(db, "c1", "thanks, now what?")
    assert turns and "tok-1234567890" not in json.dumps(turns)


def test_every_store_of_run_text_goes_through_the_scrub():
    """The structural part: the places a finished run's words are written for later use -- the run record, the run
    state, memory, the training transcripts, the correction cases -- each pass through scrub_env_display."""
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "env_settings.scrub_env_display(json.dumps(entry" in src
    assert "env_settings.scrub_env_display(json.dumps(safe_payload" in src
    assert "env_settings.scrub_env_display(json.dumps(messages" in src
    assert "safe_content = env_settings.scrub_env_display(content)" in src
    assert "trace, env_settings.scrub_env_display(final_response))" in src
    for table in ("agent_run_history", "agent_run_state", "llm_transcripts", "memory_entries"):
        assert src.count(f"INSERT INTO {table}") + src.count(f"INSERT OR REPLACE INTO {table}") == 1, table
