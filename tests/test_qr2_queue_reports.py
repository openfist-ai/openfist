"""10bf QR2 (REQUIREMENTS 11gf.1): each queue run says what it built.

Done means: the host keeps each run's report (masked, at most 2,000 characters) and its first line as a headline in the
runs file, and fills it in once for runs that ended before; the service keeps the reports, puts the headline in the tray
note's title and the report in its detail; "what did the queue build" and "what are you working on" answer from the last
reports with no model call; a run without a report says so; the prompt asks for the shape. All on fakes.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("pydantic")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(REPO / "openfist-service"))

import queue_runs as Q  # noqa: E402
import queue_notes as N  # noqa: E402
import ledger  # noqa: E402
import self_loop  # noqa: E402

FAKE_KEY = "-".join(("sk", "ant", "api03", "ABCDEFGHIJKLMNOPQRSTUV"))   # built here: no key-shaped literal in the file
REPORT = ("**CAP2 C6 built: Word saves its document, two_apps_handoff 0/2 -> 2/2**\n"
          "Shipped: abc1234, pushed\nLive: the service redeployed\nLast run: $1.60 on ANTHROPIC_API_KEY\n"
          "Next: 10bh LU0, the tiered engine's plan\nNeeds the owner: none\n"
          "a key " + FAKE_KEY + " slipped in")
NOW = __import__("datetime").datetime(2026, 12, 15, 12, 0).timestamp()   # outside the quiet hours


def _stream(result):
    return "\n".join([json.dumps({"type": "system", "subtype": "init", "apiKeySource": "ANTHROPIC_API_KEY", "model": "m",
                                  "mcp_servers": [{"name": "openfist", "status": "connected"}]}),
                      json.dumps({"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 1.6,
                                  "num_turns": 9, "result": result})])


@pytest.fixture
def host(tmp_path):
    root, jobs = tmp_path / "repo", tmp_path / "jobs"
    (root / "scripts" / "queue").mkdir(parents=True)
    (root / Q.PROMPT).write_text("Do one batch.\n", encoding="utf-8")
    jobs.mkdir()
    states = {}
    started = []

    def start_job(spec):
        started.append(spec)
        return {"job": f"job-{len(started)}"}

    Q.bind(root=root, jobs_dir=jobs, start_job=start_job, job_state=lambda j: states.get(j, {}), running_jobs=lambda: [],
           open_sessions=lambda r: [], read_key=lambda n: "k" * 20, find_claude=lambda: "claude.exe", game_check=lambda: "",
           setting=lambda n, d="": d, now=lambda: NOW)
    return states


def _end(states, run_id, job, result):
    states[job] = {"running": False, "log_text": "QUEUE_EXIT 0\n" + Q.DONE}
    Q._out_path(run_id).write_text(_stream(result), encoding="utf-8")


def test_the_report_and_headline_are_kept_masked(host):
    out = Q.start()
    _end(host, out["id"], out["job"], REPORT)
    r = Q.result(out["id"])
    assert r["headline"] == "CAP2 C6 built: Word saves its document, two_apps_handoff 0/2 -> 2/2"
    assert FAKE_KEY not in r["report"] and "<masked>" in r["report"]
    kept = Q.runs_by_id(Q.read_runs())[out["id"]]
    assert kept["report"].startswith("**CAP2") and len(kept["headline"]) <= Q.HEADLINE_CHARS
    assert len(Q.report_fields("x" * 5000 + " y")["report"]) <= Q.REPORT_CHARS
    assert len(Q.report_fields("word " * 100)["headline"]) <= Q.HEADLINE_CHARS


def test_a_run_without_a_report_says_so(host):
    out = Q.start()
    _end(host, out["id"], out["job"], "")
    assert Q.result(out["id"])["headline"] == "the run left no report"


@pytest.mark.parametrize("opening", ["```\n", "```text\n", "~~~\n", "---\n\n", "\n***\n"])
def test_a_fence_or_a_rule_is_not_the_headline(opening):
    assert Q.report_fields(opening + "Word saves: 0/6 -> 2/2\nShipped: abc\n```")["headline"] == "Word saves: 0/6 -> 2/2"
    assert Q.report_fields(opening)["headline"] == Q.NO_REPORT


def test_a_headline_kept_wrong_is_read_again_once(host):
    out = Q.start()
    Q._append({"id": out["id"], "ended": NOW, "done": True, "green": True, "cost_usd": 4.1,
               "report": "```\nWord saves: 0/6 -> 2/2\n```", "headline": Q.NO_REPORT})
    assert Q.status()["runs"][0]["headline"] == "Word saves: 0/6 -> 2/2"
    n = len(Q.read_runs())
    Q.status()
    assert len(Q.read_runs()) == n


def test_runs_ended_before_qr2_are_filled_in_once(host):
    out = Q.start()
    Q._append({"id": out["id"], "ended": NOW, "done": True, "green": True, "cost_usd": 1.6})   # an old-style outcome line
    Q._out_path(out["id"]).write_text(_stream(REPORT), encoding="utf-8")
    runs = Q.status()["runs"]
    assert runs[0]["headline"].startswith("CAP2 C6 built")
    n = len(Q.read_runs())
    Q.status()
    assert len(Q.read_runs()) == n                                       # once


RUN = {"id": "qr-20261218-073000-abcd", "done": True, "green": True, "cost_usd": 1.6, "ended": NOW - 60,
       "api_key_source": "ANTHROPIC_API_KEY", "headline": "CAP2 C6 built: Word saves", "report": REPORT.replace(FAKE_KEY, "<masked>")}


def test_the_tray_note_carries_the_headline_and_the_report(tmp_path):
    db = str(tmp_path / "of.db")
    assert N.note_runs(db, [RUN], NOW) == 1
    item = [i for i in ledger.tray_items(db) if i.get("source") == N.SOURCE][0]
    assert item["title"] == "Queue run green, $1.60: CAP2 C6 built: Word saves"
    assert "Next: 10bh LU0" in item["detail"] and item.get("say") == N.SAY


def test_the_chat_answer_reads_the_reports_with_no_model_call(tmp_path):
    db = str(tmp_path / "of.db")
    assert N.answer(db) == ""
    N.note_runs(db, [RUN, dict(RUN, id="qr-20261218-010000-abcd", ended=NOW - 9000, headline="", report="")], NOW)
    text = N.answer(db)
    assert "CAP2 C6 built: Word saves" in text and "the run left no report" in text
    assert "Next, as the last run left it: 10bh LU0, the tiered engine's plan." in text
    assert text.index("CAP2 C6") < text.index("no report")              # newest first


@pytest.mark.parametrize("said", ["what did the queue build", "What did you build today?", "queue report",
                                  "what's the queue working on"])
def test_the_words_reach_the_answer(said):
    assert self_loop.parse_request(said) == {"action": "queue"}


def test_starting_words_are_not_the_answer():
    assert self_loop.parse_request("start a queue run") is None


def test_what_are_you_working_on_includes_the_queue():
    text = (REPO / "openfist-service" / "tasks.py").read_text(encoding="utf-8")
    assert "queue_notes.answer(db)" in text


def test_the_prompt_asks_for_the_shape():
    text = (REPO / Q.PROMPT).read_text(encoding="utf-8")
    for needle in ("at most 120 characters", "Shipped:", "Live:", "Last run:", "Next:", "Needs the owner:"):
        assert needle in text


def test_a_stream_not_found_writes_nothing(host):
    """Staging 2026-12-18: an agent reading another jobs folder wrote "no report" for runs whose streams exist."""
    out = Q.start()
    Q._append({"id": out["id"], "ended": NOW, "done": True, "green": True, "cost_usd": 1.6})
    n = len(Q.read_runs())
    assert "headline" not in Q.status()["runs"][0] and len(Q.read_runs()) == n


def test_a_run_that_reported_nothing_says_so_in_the_title(tmp_path):
    db = str(tmp_path / "of.db")
    N.note_runs(db, [dict(RUN, headline="", report="")], NOW)
    assert [i["title"] for i in ledger.tray_items(db) if i.get("source") == N.SOURCE] == ["Queue run green, $1.60: the run left no report"]
