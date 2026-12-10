"""11fj.22 -- wishlist T3: specialists distilled at night -- the capture, the gate, the pipeline.

Only pairs from runs proven by code count (a project task that committed after green tests; a bench run whose checks
passed). Below the gate nothing is exported or trained; the held-out side is a fifth of the RUNS; a student is promoted
only when it picks the verified answer's action often enough on the held-out pairs.
"""
import json
import re
import sqlite3
import sqlite_conn
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import distill as D  # noqa: E402
import task_engine  # noqa: E402


def _transcripts(db, run_id, n, profile="task_step", action="web_search"):
    with sqlite_conn.connect(db) as c:
        c.execute("CREATE TABLE IF NOT EXISTS llm_transcripts (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, run_id TEXT, step INTEGER, "
                  "call_profile TEXT, model TEXT, messages TEXT NOT NULL, completion TEXT NOT NULL)")
        for i in range(n):
            c.execute("INSERT INTO llm_transcripts(run_id, step, call_profile, model, messages, completion) VALUES(?,?,?,?,?,?)",
                      (run_id, i, profile, "gemma4:26b", json.dumps([{"role": "user", "content": f"step {i}"}]),
                       json.dumps({"thought": "x", "action": action, "args": {}})))


def _committed_task(db, goal="work on the lamp"):
    t = task_engine.create(db, goal)
    with sqlite_conn.connect(db) as c:
        c.execute("INSERT INTO task_events(task_id, at, kind, text, data_json) VALUES(?,?,?,?,?)",
                  (t["id"], "2026-11-30T01:00:00Z", "result", "Committed abc123def456 on openfist/task-1 (not pushed: the owner decides that).", "{}"))
    return t


def test_only_runs_proven_by_code_count(tmp_path):
    db = str(tmp_path / "m.db")
    t = _committed_task(db)
    other = task_engine.create(db, "work on something unproven")
    _transcripts(db, f"task-{t['id']}", 3)
    _transcripts(db, f"task-{other['id']}", 5)
    _transcripts(db, "run-77", 4, profile="planner")
    assert D.verified_runs(db) == {f"task-{t['id']}": "committed after green tests"}
    assert [r["run_id"] for r in D.pairs(db)] == [f"task-{t['id']}"] * 3
    D.mark_verified(db, "run-77", "bench", "x.json: notepad_write")
    assert len(D.pairs(db, "planner")) == 4 and D.pairs(db, "planner")[0]["verified_by"] == "bench"


def test_the_gate_refuses_too_few_and_says_how_many(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_DISTILL_MIN_PAIRS", "40")
    db = str(tmp_path / "m.db")
    D.mark_verified(db, "run-1", "bench")
    _transcripts(db, "run-1", 10)
    g = D.gate(D.pairs(db, "task_step"))
    assert not g["ok"] and g["why"] == "has 10 verified pair(s), needs 40"
    res = D.export(db, tmp_path / "out", "task_step")
    assert not res["ok"] and not (tmp_path / "out").exists(), "nothing is exported below the gate"


def test_the_held_out_side_is_whole_runs_and_export_opens_with_enough(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_DISTILL_MIN_PAIRS", "40")
    db = str(tmp_path / "m.db")
    runs = [f"run-{i}" for i in range(40)]
    for r in runs:
        D.mark_verified(db, r, "bench")
        _transcripts(db, r, 3)
    rows = D.pairs(db, "task_step")
    g = D.gate(rows)
    assert g["ok"], g
    res = D.export(db, tmp_path / "out", "task_step")
    assert res["ok"] and res["train"] + res["holdout"] == 120 and res["holdout"] == g["holdout_pairs"]
    train = [json.loads(x) for x in (tmp_path / "out" / "task_step" / "train.jsonl").read_text(encoding="utf-8").splitlines()]
    hold = [json.loads(x) for x in (tmp_path / "out" / "task_step" / "holdout.jsonl").read_text(encoding="utf-8").splitlines()]
    assert not {r["run_id"] for r in train} & {r["run_id"] for r in hold}, "a run's pairs are never on both sides"
    assert train[0]["messages"][-1]["role"] == "assistant" and train[0]["verified_by"] == "bench"
    manifest = json.loads((tmp_path / "out" / "task_step" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["sha256"] == res["sha256"] and manifest["min_agreement"] == 0.9


def test_promotion_needs_agreement_on_the_held_out_actions():
    hold = [{"messages": [{"role": "user", "content": "q"}, {"role": "assistant", "content": json.dumps({"action": a})}]}
            for a in ["web_search"] * 9 + ["finish"]]
    good = D.agreement(hold, lambda msgs: '{"action": "web_search"}')
    assert good["scored"] == 10 and good["agreement"] == 0.9 and good["promote"]
    bad = D.agreement(hold, lambda msgs: "I would search the web.")
    assert bad["agreement"] == 0.0 and not bad["promote"] and bad["misses"][0] == {"want": "web_search", "got": "(none)"}
    assert D.action_of('{"steps": [{"tool": "ui_click"}]}') == "ui_click" and D.action_of("no json") == ""


def test_capture_is_on_by_default_and_both_readers_agree(monkeypatch):
    # REQUIREMENTS 11fr.1 (the owner, 2026-12-06): "I want training capture on by default".
    monkeypatch.delenv("OPENFIST_LLM_TRAINING_CAPTURE", raising=False)
    assert D.capture_on() is True
    monkeypatch.setenv("OPENFIST_LLM_TRAINING_CAPTURE", "false")
    assert D.capture_on() is False
    # The service reads the same setting at start; one default for both readers, or capture and the gate disagree.
    pattern = re.compile(r'os\.getenv\("OPENFIST_LLM_TRAINING_CAPTURE",\s*"([^"]*)"\)')
    for rel in ("openfist-service/openfist_main.py", "openfist-service/distill.py"):
        defaults = pattern.findall((REPO / rel).read_text(encoding="utf-8"))
        assert defaults and set(defaults) == {"true"}, (rel, defaults)


def test_the_owners_words_and_the_answer(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_LLM_TRAINING_CAPTURE", "false")
    for words in ("how many training pairs do you have?", "distillation status", "can you train a specialist yet?"):
        assert D.compile_distill(words, set())["steps"][0]["tool"] == "__distill__"
    assert D.compile_distill("train my dog", set()) is None
    db = str(tmp_path / "m.db")
    text = D.render(D.status(db))
    assert text.startswith("Capture is OFF") and "- task_step: has 0 verified pair(s), needs 300" in text
    import asyncio
    from types import SimpleNamespace
    out = asyncio.run(D.run_step({"args": {}}, {}, run_id="1", ports=SimpleNamespace(db_path=db)))
    assert out["ok"] and out["public"] == {"capture": False, "verified_runs": 0, "ready": []}


def test_the_cli_refuses_to_train_below_the_gate(tmp_path, capsys):
    import importlib.util
    spec = importlib.util.spec_from_file_location("distill_cli", REPO / "scripts" / "train" / "distill.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    db = str(tmp_path / "m.db")
    assert cli.main(["train", "--db", db, "--out", str(tmp_path / "out")]) == 3
    assert "the gate is closed: has 0 verified pair(s), needs 300 -- nothing trains" in capsys.readouterr().out
    results = tmp_path / "r.json"
    results.write_text(json.dumps({"results": [{"run_id": "r1", "passed": True, "task": "a"}, {"run_id": "r2", "passed": False}]}))
    assert cli.main(["import-bench", str(results), "--db", db]) == 0
    assert D.verified_runs(db) == {"r1": "bench"} and D.outcomes(db) == {"r1": True, "r2": False}
    held = tmp_path / "h.json"
    held.write_text(json.dumps({"label": "si-heldout", "results": [{"run_id": "h1", "passed": True, "task": "gen.x.001"}]}))
    assert cli.main(["import-bench", str(held), "--db", db]) == 3 and "h1" not in D.outcomes(db)


# --------------------------------------------------------------------------- 11fr SI5: his words switch capture
@pytest.mark.parametrize("words,on", [
    ("turn off training capture", False), ("Turn training capture off.", False), ("stop capturing training data", False),
    ("disable the training data capture", False), ("turn on training capture", True), ("start training capture", True),
    ("resume training capture please", True), ("how many training pairs do you have?", None), ("turn off the lights", None),
])
def test_his_words_turn_training_capture_off_and_on(words, on):
    assert D.parse_capture(words) is on
    wf = D.compile_distill(words, set())
    if on is None:
        assert wf is None or "capture" not in wf["inputs"]
    else:
        assert wf["steps"][0] == {"tool": "__distill__", "args": {"capture": on}}


def test_turning_capture_off_holds_now_and_after_a_restart(tmp_path, monkeypatch):
    import asyncio
    import types
    import env_settings
    env = tmp_path / ".env"
    with open(env, "w", encoding="utf-8", newline="") as fh:
        fh.write("A=1\r\n#OPENFIST_LLM_TRAINING_CAPTURE=true\r\n")
    monkeypatch.setattr(env_settings, "ENV_FILE_PATH", env)
    monkeypatch.setenv("OPENFIST_LLM_TRAINING_CAPTURE", "true")
    out = asyncio.run(D.run_step({"args": {"capture": False}}, {}, run_id="1", ports=types.SimpleNamespace(db_path=str(tmp_path / "m.db"))))
    assert out["public"] == {"capture": False, "saved": True} and "OFF" in out["summary"]
    assert D.capture_on() is False, "the running service stops capturing at once"
    with open(env, encoding="utf-8", newline="") as fh:
        text = fh.read()
    assert "OPENFIST_LLM_TRAINING_CAPTURE=false" in text and text.startswith("A=1\r\n")
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    body = src.split("def record_llm_transcript", 1)[1].split("\ndef ", 1)[0]
    assert "distill.capture_on()" in body, "the capture write reads the live setting, not the start-time constant"
