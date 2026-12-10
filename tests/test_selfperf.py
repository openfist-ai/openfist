"""11dz -- OpenFist times every request, finds what costs the time, and tracks whether its fixes worked.

Alex, 2026-10-30: "I want openfist to be able to analyze request inputs for performance where it learns how to self
improve." The 11db finding (model LOADING was 95 % of a run's model time) and the 4.2 k-token task step were found by a
person reading the telemetry. What these tests hold:
  * one row per finished run: the request's shape without its specifics, the route that answered, and where the time
    went (loads, reading, writing, tools), from the run's own spans;
  * the rules find loads, long prompts, slow yes/no checks, requests that keep going through the planner, and routes
    that fail -- from the numbers, not a model's opinion of itself;
  * a finding keeps its first number and its latest, and a fixed one is reported as fixed; nothing changes on its own.
"""
import asyncio
import sqlite3
import sqlite_conn
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import selfperf as P  # noqa: E402

NOW = datetime(2026, 10, 30, 12, 0, tzinfo=timezone.utc)


def span(name, at, ms, **meta):
    return {"name": name, "timestamp": at.isoformat(), "duration_ms": ms, "metadata": meta, "run_id": "7"}


def test_shapes_group_the_same_kind_of_request():
    assert P.shape_of('copy "a.txt" to D:\\x\\y') == P.shape_of('Copy "b.txt" to D:\\other') == "copy <text> to <path>"
    assert P.shape_of("open https://example.com and tell me the title") == "open <url> and tell me the title"
    assert P.shape_of("how many files are in my Downloads folder?") == "how many files are in my downloads folder"


def test_routes():
    assert P.route_of([{"action": "run_tool", "reason": "fast_path:netdiag.manage"}], []) == "netdiag.manage"
    assert P.route_of([], [span("ollama_chat", NOW, 900, call_profile="planner")]) == "planner"
    assert P.route_of([], [span("ollama_chat", NOW, 900, call_profile="conversational")]) == "chat"
    assert P.route_of([], []) == "direct"


def test_a_run_row_says_where_the_time_went(tmp_path):
    db = tmp_path / "m.db"
    t0 = NOW
    spans = [span("ollama_chat", t0 + timedelta(seconds=8), 8000, call_profile="planner", load_ms=5000, prefill_ms=1500, decode_ms=1400, prompt_tokens=3000),
             span("runner_execute_tool", t0 + timedelta(seconds=10), 2000),
             span("ollama_chat", t0 + timedelta(seconds=12), 2000, call_profile="verdict", load_ms=0, prefill_ms=300, decode_ms=50, prompt_tokens=800)]
    trace = [{"action": "run_tool", "tool": "file_search", "tool_result": {"ok": True}}]
    P.record_run(db, 7, 'find "report.pdf" in my documents', "completed", trace, spans, now=NOW)
    with sqlite_conn.connect(db) as c:
        row = c.execute("SELECT shape, route, ok, wall_ms, llm_ms, load_ms, prefill_ms, decode_ms, tool_ms, calls, tools FROM perf_runs").fetchone()
    assert row == ("find <text> in my documents", "planner", 1, 12000.0, 10000.0, 5000.0, 1800.0, 1450.0, 2000.0, 2, 1)


def test_recording_never_raises(tmp_path):
    P.record_run(tmp_path / "nope" / "m.db", 1, "x", "completed", [None], [{"timestamp": "garbage"}])


def _calls(db, rows):
    with sqlite_conn.connect(db) as c:
        c.execute("CREATE TABLE IF NOT EXISTS llm_calls (id INTEGER PRIMARY KEY, created_at TEXT, run_id TEXT, step INTEGER, phase TEXT, name TEXT, status TEXT, "
                  "model TEXT, prompt_tokens INTEGER, completion_tokens INTEGER, prefill_ms INTEGER, decode_ms INTEGER, load_ms INTEGER, duration_ms REAL)")
        c.executemany("INSERT INTO llm_calls(created_at, phase, name, status, model, prompt_tokens, prefill_ms, decode_ms, load_ms, duration_ms) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?)", rows)


def test_the_rules_find_the_2026_10_02_and_10_29_problems(tmp_path):
    db = tmp_path / "m.db"
    at = (NOW - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    # 11db's evening: verdict calls that paid a load each time; 10-29: task steps reading 4.2 k tokens
    _calls(db, [(at, "verdict", "ollama_chat", "ok", "qwen3:4b", 870, 210, 50, 1600, 2400)] * 40
               + [(at, "task_step", "ollama_chat", "ok", "gemma4:26b", 4200, 2400, 2500, 0, 5700)] * 30)
    keys = {f["key"]: f for f in P.findings(db, now=NOW)}
    assert "loads" in keys and keys["loads"]["metric"] > 10
    assert "prefill:task_step" in keys and "4200 tokens" in keys["prefill:task_step"]["title"]
    assert "verdict" in keys and "2.4 s" in keys["verdict"]["title"]


def test_a_request_that_keeps_going_through_the_planner(tmp_path):
    db = tmp_path / "m.db"
    for i in range(4):
        P.record_run(db, i, f'copy "file{i}.txt" to D:\\backup', "completed", [],
                     [span("ollama_chat", NOW, 30000, call_profile="planner")], now=NOW - timedelta(hours=i))
    f = next(f for f in P.findings(db, now=NOW) if f["key"].startswith("repeat:"))
    assert f["title"] == "\"copy <text> to <path>\" went through the planner 4 times (~30 s each)"


def test_a_route_that_keeps_failing(tmp_path):
    db = tmp_path / "m.db"
    for i in range(5):
        P.record_run(db, i, "open notepad", "failed" if i < 3 else "completed", [{"reason": "fast_path:desktop.type", "tool_result": {"ok": True}}], [], now=NOW)
    assert any(f["key"] == "fail:desktop.type" for f in P.findings(db, now=NOW))


def test_a_finding_keeps_its_first_number_and_a_fixed_one_is_reported_fixed(tmp_path):
    db = tmp_path / "m.db"
    at = (NOW - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    _calls(db, [(at, "verdict", "ollama_chat", "ok", "qwen3:4b", 870, 210, 50, 1600, 2400)] * 40)
    P.review(db, now=NOW)
    with sqlite_conn.connect(db) as c:
        c.execute("DELETE FROM llm_calls")
    later = (NOW + timedelta(days=20)).strftime("%Y-%m-%d %H:%M:%S")
    _calls(db, [(later, "verdict", "ollama_chat", "ok", "gemma4:26b", 870, 150, 40, 0, 210)] * 40)
    text = P.report(db, now=NOW + timedelta(days=20, hours=1))
    assert "- Fixed: Model loads take" in text
    assert "- Fixed: A yes/no check costs 2.4 s on average" in text


def test_the_report_by_route(tmp_path):
    db = tmp_path / "m.db"
    P.record_run(db, 1, "is my internet working", "completed", [{"reason": "fast_path:netdiag.manage", "tool_result": {"ok": True}}],
                 [span("runner_execute_tool", NOW, 4900)], now=NOW)
    text = P.report(db, now=NOW + timedelta(minutes=1))
    assert text.startswith("The last 7 days: 1 requests, 1 answered well.")
    assert "- netdiag.manage: 1 requests, median 4.9 s, 1 answered well" in text


def test_phrases_and_dismiss(tmp_path):
    for goal in ("how fast are you?", "what slows you down", "performance report", "how have you improved this month"):
        assert (P.parse_request(goal) or {}).get("action") == "report", goal
    assert P.parse_request("review your performance every night") is None          # the scheduler's
    db = tmp_path / "m.db"
    at = (NOW - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    _calls(db, [(at, "verdict", "ollama_chat", "ok", "qwen3:4b", 870, 210, 50, 1600, 2400)] * 40)
    P.review(db, now=NOW)
    wf = P.compile_selfperf("dismiss that finding about yes/no check", set())
    out = asyncio.run(P.run_step(wf["steps"][0], wf, run_id="1", ports=type("X", (), {"db_path": str(db)})()))
    assert out["result"]["dismissed"] == 1


def test_wired():
    main = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "selfperf.record_run(get_memory_db_path(), run_id, goal, normalized_status, trace," in main
    assert '"__selfperf__": selfperf.run_step' in main and '"perf.review": selfperf.review_scheduled' in main
