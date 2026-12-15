"""11fr SI5 part 3 (2026-12-09) -- the training supply: what a code check decided, and never the judge's tasks.

Logs first (PLAN 10au "SI5 supply"): 331 captured pairs but step 2 of 300, because the bench's passes are mostly fast
paths. The volume is in verdict calls (105, about one a run: PASS 74, FAIL 31), and on the night's failed bench runs the
main model said PASS five times where the code said FAIL. So the verdict specialist is taught the CODE's answer:
each code-decided run's last verdict call, PASS when its checks passed, FAIL when they failed. And the night had been
marking its held-out bench's passes verified (20 runs): the held-out set is the judge's (11fr req 3), never supply.
"""
import json
import re
import sqlite3
import sqlite_conn
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import distill as D  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("openfist-service/*.py", "scripts/*.py", "host-control-agent/*.py")


def _calls(db, run_id, *answers, profile="verdict", created_at=None):
    with sqlite_conn.connect(db) as c:
        c.execute("CREATE TABLE IF NOT EXISTS llm_transcripts (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, run_id TEXT, step INTEGER, "
                  "call_profile TEXT, model TEXT, messages TEXT NOT NULL, completion TEXT NOT NULL)")
        for i, a in enumerate(answers):
            c.execute("INSERT INTO llm_transcripts(created_at, run_id, step, call_profile, model, messages, completion) VALUES(?,?,?,?,?,?,?)",
                      (created_at, run_id, i, profile, "gemma4:26b",
                       json.dumps([{"role": "system", "content": "verifier"}, {"role": "user", "content": f"goal {run_id} call {i}"}]), a))


def test_a_held_out_report_is_never_supply_and_the_door_refuses_one_flagged_held_out(tmp_path):
    rows = [{"task": "gen.file_create.001", "passed": True, "run_id": 5}]
    assert D.bench_outcomes({"label": "si-heldout", "results": rows}) == []
    assert D.bench_outcomes({"label": "si-cand-heldout", "results": rows}) == []
    assert D.bench_outcomes({"heldout": True, "results": rows}) == []
    assert D.bench_outcomes({"label": "si-base", "results": rows}) == [{"run_id": "5", "task": "gen.file_create.001", "passed": True}]
    db = str(tmp_path / "m.db")
    got = D.record_outcomes(db, [{"run_id": "5", "passed": True, "heldout": True}, {"run_id": "6", "passed": False, "task": "a"}])
    assert got == {"recorded": 1, "passed": 0, "failed": 1, "refused": 1}
    assert D.verified_runs(db) == {} and D.outcomes(db) == {"6": False}, "a failure is a label, never a verified run"


def test_the_held_out_runs_the_night_marked_before_the_fix_are_set_aside_once_and_kept(tmp_path):
    db = str(tmp_path / "m.db")
    with sqlite_conn.connect(db) as c:
        c.execute("CREATE TABLE distill_verified (run_id TEXT PRIMARY KEY, source TEXT, at TEXT, note TEXT)")
        c.executemany("INSERT INTO distill_verified VALUES(?,?,?,?)", [
            ("1", "bench", "t", "night bench: gen.file_create.001"), ("2", "bench", "t", "night bench: files.create_with_content"),
            ("3", "bench", "t", "r.json: gen.file_append.002")])
    assert D.verified_runs(db) == {"2": "bench", "3": "bench"}, "the night's held-out passes are the judge's"
    with sqlite_conn.connect(db) as c:
        assert c.execute("SELECT source FROM distill_verified WHERE run_id='1'").fetchone() == (D.QUARANTINED,), "kept, not deleted"
    D.record_outcomes(db, [{"run_id": "9", "task": "gen.train.004", "passed": True}], "bench", note="night bench")
    assert "9" in D.verified_runs(db), "the set-aside runs once: a later generated task that is not held out still counts"


def test_the_verdict_label_is_the_codes_answer_from_the_runs_last_call(tmp_path):
    db = str(tmp_path / "m.db")
    D.record_outcomes(db, [{"run_id": "a", "task": "t", "passed": True}, {"run_id": "b", "task": "t", "passed": False}])
    _calls(db, "a", "FAIL", "PASS")          # retried, then passed: only the last call judged the end state
    _calls(db, "b", "PASS")                  # the model said PASS; the code said FAIL
    _calls(db, "c", "PASS")                  # no code outcome: not supply
    _calls(db, "a", '{"action":"respond"}', profile="step")
    rows = D.pairs(db, "verdict")
    assert [(r["run_id"], r["completion"], r["teacher_said"]) for r in rows] == [("a", "PASS", "PASS"), ("b", "FAIL", "PASS")]
    assert json.loads(rows[0]["messages"])[-1]["content"] == "goal a call 1", "the last call's prompt"
    assert [r["run_id"] for r in D.pairs(db, "step")] == ["a"] and D.pairs(db, "planner") == []
    st = D.status(db)["specialists"]["verdict"]
    assert st["classes"] == {"PASS": 1, "FAIL": 1} and st["teacher_disagreed"] == 1
    text = D.render(D.status(db))
    assert "- verdict: has 2 verified pair(s), needs 300 (1 PASS, 1 FAIL, labelled by the code's checks" in text
    assert "disagreed with the code on 1)" in text


def test_the_verdict_gate_needs_enough_of_each_answer_held_out(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_DISTILL_MIN_PAIRS", "40")
    db = str(tmp_path / "m.db")
    D.record_outcomes(db, [{"run_id": f"p{i}", "passed": True} for i in range(60)])
    for i in range(60):
        _calls(db, f"p{i}", "PASS")
    g = D.gate(D.pairs(db, "verdict"), "verdict")
    assert not g["ok"] and g["why"].startswith("has 0 held-out FAIL pair(s), needs 5 of each"), g
    assert D.gate(D.pairs(db, "verdict"))["ok"], "the per-answer rule is the labelled specialist's alone"
    fails = [f"f{i}" for i in range(80)]
    D.record_outcomes(db, [{"run_id": r, "passed": False} for r in fails])
    for r in fails:
        _calls(db, r, "PASS")
    g = D.gate(D.pairs(db, "verdict"), "verdict")
    assert g["ok"] and g["holdout_classes"]["FAIL"] >= 5 and g["teacher_disagreed"] == 80, g
    res = D.export(db, tmp_path / "out", "verdict")
    hold = [json.loads(x) for x in (tmp_path / "out" / "verdict" / "holdout.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {h["messages"][-1]["content"] for h in hold} == {"PASS", "FAIL"} and res["labels"] == "the code's answer"


def test_a_student_that_always_says_pass_is_never_promoted():
    hold = [{"messages": [{"role": "user", "content": "q"}, {"role": "assistant", "content": a}]} for a in ["PASS"] * 19 + ["FAIL"]]
    lazy = D.agreement(hold, lambda msgs: "PASS", "verdict")
    assert lazy["agreement"] == 0.95 and lazy["per_class"] == {"FAIL": 0.0, "PASS": 1.0} and not lazy["promote"]
    answers = iter(["PASS"] * 19 + ["FAIL"])
    exact = D.agreement(hold, lambda msgs: next(answers), "verdict")
    assert exact["promote"] and exact["per_class"] == {"FAIL": 1.0, "PASS": 1.0}
    only_pass = D.agreement(hold[:19], lambda msgs: "PASS", "verdict")
    assert not only_pass["promote"], "with no FAIL held out there is nothing to show it can say FAIL"
    assert D.label_of("**FAIL** - no file") == "FAIL" and D.label_of("pass") == "PASS" and D.label_of("passed it") == ""


def test_old_transcripts_of_a_failed_run_with_a_code_outcome_are_kept(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENFIST_LLM_TRANSCRIPT_KEEP_DAYS", raising=False)
    db = str(tmp_path / "m.db")
    old = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - 40 * 86400))
    D.record_outcomes(db, [{"run_id": "f", "passed": False}, {"run_id": "p", "passed": True}])
    for rid in ("f", "p", "x"):
        _calls(db, rid, "PASS", created_at=old)
    assert D.prune_transcripts(db) == 1
    with sqlite_conn.connect(db) as c:
        assert sorted(r[0] for r in c.execute("SELECT run_id FROM llm_transcripts")) == ["f", "p"]


def test_only_distill_writes_the_supply():
    """One door: no other source marks a run verified or writes the supply's tables (a test passes; code may not)."""
    door = re.compile(r"mark_verified\(|(?:INSERT|UPDATE|DELETE)[^\n\"']*distill_(?:verified|outcomes)", re.I)
    offenders = []
    for folder in ("openfist-service", "scripts", "host-control-agent"):
        for path in (REPO / folder).rglob("*.py"):
            if path.name == "distill.py" and path.parent.name == "openfist-service":
                continue
            if "__pycache__" in path.parts or "node_modules" in path.parts:
                continue
            if door.search(path.read_text(encoding="utf-8", errors="replace")):
                offenders.append(str(path.relative_to(REPO)))
    assert offenders == [], offenders
