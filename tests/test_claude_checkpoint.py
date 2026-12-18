"""10at CC3b (REQUIREMENTS 11fq.3): the local model writes where a Claude Code session stands.

Done means: the Stop hook queues one background reading (never waiting on it), only when due (once per 10 minutes per
session, the transcript grown) and only when the card gate gives a model; an answer that is not the sections asked for
is dropped; PreCompact carries the newest fresh reading of that session, and the brief after compaction with it.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("pydantic")
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import claude_checkpoint as K  # noqa: E402
import claude_context as C  # noqa: E402
from test_claude_context import env, hook, ctx_text  # noqa: E402,F401 - the fixture and helpers

GOOD = "Goal:\n- make hooks fail open\nDone:\n- edited claude_context.py\nIn progress:\n- tests\nDecisions:\n- none\nNext:\n- push"


@pytest.fixture(autouse=True)
def clean():
    K._LAST.clear()
    K._CTX["ask"] = None
    yield
    K._LAST.clear()
    K._CTX["ask"] = None


def transcript(tmp_path: Path, n: int = 6) -> Path:
    rows = []
    for i in range(n):
        rows.append({"type": "user", "message": {"role": "user", "content": f"Please make hook number {i} fail open within its budget, always."}})
        rows.append({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "text", "text": f"Working on hook {i}; editing the context manager now."},
            {"type": "tool_use", "id": f"t{i}", "name": "Edit", "input": {"file_path": "D:/proj/claude_context.py"}}]}})
    rows.append({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "SECRET OUTPUT"}]}})
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return p


def test_transcript_text_keeps_his_words_prose_and_tool_targets_not_tool_output(tmp_path):
    text = K.transcript_text(C.transcript_rows(str(transcript(tmp_path))))
    assert "OWNER: Please make hook number 0 fail open" in text
    assert "CLAUDE: Working on hook 5" in text and "TOOL Edit: D:/proj/claude_context.py" in text
    assert "SECRET OUTPUT" not in text
    assert len(K.transcript_text(C.transcript_rows(str(transcript(tmp_path, 400))), cap=1000)) == 1000   # the newest part


def test_an_answer_is_kept_only_when_it_is_the_sections_asked_for():
    assert K.check_answer(GOOD) == GOOD
    assert K.check_answer("<think>hm</think>\n```\n" + GOOD + "\n```") == GOOD
    assert K.check_answer("Sure! The session is about hooks.") == ""
    assert K.check_answer("") == ""
    assert len(K.check_answer(GOOD + "\n" + "- more\n" * 400)) <= K.STATE_CAP


def test_a_reading_runs_only_when_due_and_only_with_a_model(tmp_path):
    tr = str(transcript(tmp_path))
    stored, asked = [], []
    K._CTX["ask"] = lambda p: (asked.append(p), GOOD)[1]
    assert K.refresh("s1", tr, C.transcript_rows, stored.append, now=1000.0) == ""
    assert stored == [GOOD] and "SESSION:" in asked[0] and "OWNER: Please make hook" in asked[0]
    assert K.refresh("s1", tr, C.transcript_rows, stored.append, now=1100.0) == "not due"          # too soon
    assert K.refresh("s1", tr, C.transcript_rows, stored.append, now=1000.0 + K.REFRESH_EVERY_S) == "not due"   # unchanged
    with open(tr, "a", encoding="utf-8") as f:
        f.write("\n" + json.dumps({"type": "user", "message": {"role": "user", "content": "One more thing to do here please."}}))
    assert K.refresh("s1", tr, C.transcript_rows, stored.append, now=1000.0 + K.REFRESH_EVERY_S) == ""
    assert len(stored) == 2
    # no model (the card is his, or nothing loaded): nothing stored, nothing claimed, so a later free card reads it
    K._CTX["ask"] = None
    K._LAST.clear()
    import digest_tools
    orig = digest_tools.local_ranker
    digest_tools.local_ranker = lambda rank, **kw: (None, "the owner is playing; the card is his")
    try:
        assert K.refresh("s2", tr, C.transcript_rows, stored.append) == "the owner is playing; the card is his"
    finally:
        digest_tools.local_ranker = orig
    assert "s2" not in K._LAST and len(stored) == 2
    # an odd answer or a failing model adds nothing
    K._CTX["ask"] = lambda p: "I cannot help with that."
    assert K.refresh("s3", tr, C.transcript_rows, stored.append) == "the answer was not the sections asked for"
    K._CTX["ask"] = lambda p: (_ for _ in ()).throw(TimeoutError())
    assert K.refresh("s4", tr, C.transcript_rows, stored.append) == "model: TimeoutError"
    assert len(stored) == 2


def test_stop_queues_the_reading_without_waiting_and_precompact_carries_it(env, tmp_path):
    repo = env["repo"]
    C.connect(str(repo))
    tr = transcript(tmp_path)
    gate = {"go": False}

    def slow(p):
        t0 = time.time()
        while not gate["go"] and time.time() - t0 < 10:
            time.sleep(0.02)
        return GOOD
    K._CTX["ask"] = slow
    t0 = time.time()
    out = hook("Stop", repo, transcript_path=str(tr), last_assistant_message="done")
    assert out["text"] == "" and time.time() - t0 < 2.0                    # the hook never waits on the model
    gate["go"] = True
    K._RUNNER.submit(lambda: None).result(timeout=10)                      # the one worker has finished the reading
    pre = hook("PreCompact", repo, transcript_path=str(tr), trigger="auto")
    assert K.HEADING in pre["text"] and "- edited claude_context.py" in pre["text"] and "local model" in pre["sources"]
    after = ctx_text(hook("SessionStart", repo, source="compact"))
    assert "- edited claude_context.py" in after                           # in the checkpoint, so in the brief after
    # another session's reading, or a stale one, is not this session's
    assert hook("PreCompact", repo, session="other", transcript_path=str(tr), trigger="auto")["text"].find(K.HEADING) < 0
    conn = C._db()
    try:
        assert K.latest_state(conn, str(C.norm_root(repo)), "s1", now=time.time() + K.STATE_MAX_AGE_S + 5) == ""
    finally:
        conn.close()
