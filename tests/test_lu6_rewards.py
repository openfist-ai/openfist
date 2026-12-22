"""PLAN 10bh LU6 (a), REQUIREMENTS 11gi.3 -- GRPO's prompts and rewards come from code checks only.

A passing run's action is the rewarded answer; a failing run's step prompts have no known right answer and are only
counted; a verdict prompt is rewarded for the code's PASS/FAIL; held-out runs never train; below the gate nothing is
exported. Also the two path faults of scripts/train found on the way (a CLI importing itself inside the container; a
database opened at the drive's root on Windows, answering "0 pairs").
"""
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import distill as D  # noqa: E402
import sqlite_conn  # noqa: E402

sys.path.append(str(REPO / "scripts" / "train"))
import rewards as R  # noqa: E402
import service_db  # noqa: E402


def _row(db, run_id, profile, completion, prompt):
    with sqlite_conn.connect(db) as c:
        c.execute("CREATE TABLE IF NOT EXISTS llm_transcripts (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, run_id TEXT, "
                  "step INTEGER, call_profile TEXT, model TEXT, messages TEXT NOT NULL, completion TEXT NOT NULL)")
        c.execute("INSERT INTO llm_transcripts(run_id, step, call_profile, model, messages, completion) VALUES(?,?,?,?,?,?)",
                  (run_id, 0, profile, "gemma4:26b", json.dumps([{"role": "user", "content": prompt}]), completion))


def _outcome(db, run_id, passed, task=""):
    D.record_outcomes(db, [{"run_id": run_id, "passed": passed, "task": task}], "bench", note="test")


def _step(action):
    return json.dumps({"thought": "x", "action": action, "args": {}})


def test_reward_is_a_program():
    act = {"kind": "action", "reference": "file_create"}
    assert R.reward(_step("file_create"), act) == 1.0
    assert R.reward(_step("respond"), act) == R.FORMAT_REWARD
    assert R.reward("I would create the file", act) == 0.0
    lab = {"kind": "label", "reference": "FAIL"}
    assert R.reward("FAIL: the file is empty", lab) == 1.0
    assert R.reward("PASS", lab) == 0.0
    assert R.reward("looks done", lab) == 0.0


def test_the_planners_own_shape_is_read():
    plan = json.dumps({"intent": "x", "plan_steps": [{"id": 1, "tool": "run_command", "args": {}}]})
    assert D.action_of(plan) == "run_command"


def test_prompts_reward_only_what_code_proved(tmp_path):
    db = tmp_path / "o.db"
    _row(db, "good", "step", _step("file_create"), "make the file")
    _row(db, "good", "step", _step("file_create"), "make the file")          # the same prompt twice: once
    _row(db, "bad", "step", _step("respond"), "make the other file")
    _row(db, "good", "verdict", "PASS", "judge good")
    _row(db, "bad", "verdict", "PASS", "judge bad")                           # the model said PASS; the code said FAIL
    _row(db, "unknown", "step", _step("respond"), "never checked")
    _outcome(db, "good", True)
    _outcome(db, "bad", False)
    got = R.prompts(db)
    acts = [r for r in got["rows"] if r["kind"] == "action"]
    assert [(r["run_id"], r["reference"]) for r in acts] == [("good", "file_create")]
    assert got["unrewarded"] == {"step": 1}
    labels = {r["run_id"]: r["reference"] for r in got["rows"] if r["kind"] == "label"}
    assert labels == {"good": "PASS", "bad": "FAIL"}
    assert {r["run_id"]: r["live"] for r in got["rows"] if r["kind"] == "label"} == {"good": 1.0, "bad": 0.0}   # the main model's own answer


def _many(db, n):
    for i in range(n):
        rid = f"run{i}"
        _row(db, rid, "step", _step("file_create" if i % 2 else "run_script"), f"prompt {i}")
        _outcome(db, rid, True)


def test_export_refused_below_the_gate(tmp_path):
    db = tmp_path / "o.db"
    _many(db, 10)
    res = R.export(db, tmp_path / "out")
    assert not res["ok"] and "needs" in res["gate"]["why"]
    assert not (tmp_path / "out" / "grpo").exists()


def test_a_supply_of_one_test_trains_nothing(tmp_path):
    db = tmp_path / "o.db"
    for i in range(R.MIN_PROMPTS + 20):
        _row(db, f"run{i}", "step", _step("file_create"), f"prompt {i}")
        _outcome(db, f"run{i}", True, "files.one")
    res = R.export(db, tmp_path / "out")
    assert not res["ok"] and "left to train on" in res["gate"]["why"]


def test_export_keeps_held_out_runs_out_of_training(tmp_path):
    db = tmp_path / "o.db"
    _many(db, R.MIN_PROMPTS + 20)
    res = R.export(db, tmp_path / "out")
    assert res["ok"], res
    folder = tmp_path / "out" / "grpo"
    train = [json.loads(x) for x in (folder / "train.jsonl").read_text(encoding="utf-8").splitlines()]
    hold = [json.loads(x) for x in (folder / "holdout.jsonl").read_text(encoding="utf-8").splitlines()]
    assert train and hold
    assert {r["run_id"] for r in train}.isdisjoint({r["run_id"] for r in hold})


def test_a_held_out_test_never_trains_and_five_nights_hold_out_all(tmp_path):
    """Found 2026-12-21: split by run, 34 of 35 held-out prompts came from tests that also trained."""
    db = tmp_path / "o.db"
    for i in range(120):
        rid, failed = f"run{i}", i % 12 in (0, 1, 2, 3, 4)
        _row(db, rid, "verdict", "PASS", f"judge {i}")
        D.record_outcomes(db, [{"run_id": rid, "passed": not failed, "task": f"desktop.t{i % 12}"}], "bench")
    held = []
    for fold in range(R.FOLDS):
        assert R.export(db, tmp_path / str(fold), fold)["ok"]
        side = {s: [json.loads(x) for x in (tmp_path / str(fold) / "grpo" / f"{s}.jsonl").read_text(encoding="utf-8").splitlines()]
                for s in ("train", "holdout")}
        assert {r["task"] for r in side["train"]}.isdisjoint({r["task"] for r in side["holdout"]})
        assert any(r["reference"] == "FAIL" for r in side["holdout"])      # the scarce answer is in every fifth
        held += [r["key"] for r in side["holdout"]]
    assert len(held) == len(set(held)) == 120
    assert not {D.group_of(r) for r in D.pairs(db, "verdict") if D.held_out(D.group_of(r))} & {
        D.group_of(r) for r in D.pairs(db, "verdict") if not D.held_out(D.group_of(r))}


def test_mean_reward_shows_an_always_pass_model_up():
    rows = [{"profile": "verdict", "kind": "label", "reference": "PASS", "prompt": []} for _ in range(9)]
    rows.append({"profile": "verdict", "kind": "label", "reference": "FAIL", "prompt": []})
    res = R.mean_reward(rows, lambda prompt: "PASS")
    assert res["mean"] == 0.9 and res["answers"] == {"FAIL": 0.0, "PASS": 1.0}


def test_service_modules_found_where_the_container_keeps_them(tmp_path):
    (tmp_path / "distill.py").write_text("", encoding="utf-8")
    assert service_db.service_dir(tmp_path) == tmp_path                      # the image: modules at its root
    (tmp_path / "openfist-service").mkdir()
    (tmp_path / "openfist-service" / "distill.py").write_text("", encoding="utf-8")
    assert service_db.service_dir(tmp_path) == tmp_path / "openfist-service"


def test_no_database_is_said_never_counted_as_zero(tmp_path):
    assert service_db.find_db("", candidates=[tmp_path / "nothing.db"]) is None
    assert not (tmp_path / "nothing.db").exists()
    if os.name == "nt":
        assert Path("/data/openfist.db") not in service_db.default_candidates()


def test_the_distill_cli_says_where_the_database_is(tmp_path, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("distill_cli_lu6", REPO / "scripts" / "train" / "distill.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    assert cli.distill is D or cli.distill.__file__ == D.__file__        # the service's module, never the CLI itself
    monkeypatch.setattr(cli.service_db, "default_candidates", lambda: [tmp_path / "nothing.db"])
    assert cli.main(["status"]) == 2
    assert "docker exec openfist" in capsys.readouterr().out
    assert not (tmp_path / "nothing.db").exists()
