"""11fj.2 -- G1/P4-E7: how much of each task step's prompt is the previous step's, measured.

Measured 2026-11-30 (Ollama 0.40.6, gemma4:26b, a 3.8k-token prompt): the runtime reuses a prompt's cached start
(the same prompt again: 86 ms of prefill instead of 1,073; the next step with one more turn: 275 ms; a side call in
between did not lose it), yet task steps averaged 881 ms on 11-29 -- what a prompt with nothing reused costs. The
service now records, for every step, how much it shares with the step before and in which section it first differs.
"""
import asyncio
import sqlite_conn
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import prompt_reuse as PR  # noqa: E402
import task_engine  # noqa: E402

ENGINE = io.open(REPO / "openfist-service" / "task_engine.py", encoding="utf-8").read()
MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()


def test_common_prefix_and_the_section_it_ends_in():
    a = "TASK: x\n\nYOUR NOTES SO FAR:\nfirst\n\nEARLIER STEPS:\n1. a"
    b = "TASK: x\n\nYOUR NOTES SO FAR:\nfirst\nsecond\n\nEARLIER STEPS:\n1. a"
    n = PR.common_prefix(a, b)
    assert a[:n] == b[:n] and a[n] != b[n]
    assert PR.section_at(b, n) == "YOUR NOTES SO FAR"
    assert PR.common_prefix("abc", "abc") == 3 and PR.common_prefix("", "x") == 0


def _task(steps, notes="", hist=()):
    return {"id": 7, "goal": "tidy the downloads folder", "steps": steps, "max_steps": 30, "max_minutes": 60, "active_seconds": 60 * steps,
            "state": {"notes": notes, "history": list(hist), "recent": [], "todo": []}}


def test_each_step_records_what_it_shares_with_the_one_before(tmp_path):
    db = str(tmp_path / "m.db")
    PR._LAST.clear()
    PR.observe(db, "task:7", task_engine.build_messages(_task(0)), 1)
    PR.observe(db, "task:7", task_engine.build_messages(_task(1, notes="downloads holds 40 zips")), 2)
    s = PR.summary(db)
    assert s["steps"] == 1 and 0.3 < s["shared"] < 1.0
    assert s["first_change"][0][0] == "YOUR NOTES SO FAR"            # the first step had no notes: the change starts there
    assert PR.render(s).startswith("Task steps reuse ") and "YOUR NOTES SO FAR (1)" in PR.render(s)


def test_a_measurement_never_costs_a_step(tmp_path):
    msgs = [{"role": "user", "content": "x"}]
    assert PR.observe(str(tmp_path / "no" / "such" / "dir" / "m.db"), "k", msgs, 1) is msgs
    assert PR.observe(str(tmp_path / "no" / "such" / "dir" / "m.db"), "k", msgs, 2) is msgs


def test_the_words_and_the_answer(tmp_path):
    assert PR.compile_reuse("how much of each step is reused?", set())["steps"][0]["tool"] == "__prompt_reuse__"
    assert PR.compile_reuse("prompt reuse", set()) and not PR.compile_reuse("reuse my old prompts", set())

    class Ports:
        db_path = str(tmp_path / "m.db")
    out = asyncio.run(PR.run_step({}, {}, run_id="1", ports=Ports()))
    assert out["summary"].startswith("No task steps measured yet")


def test_wired_into_the_engine_and_the_service():
    assert 'messages = prompt_reuse.observe(ports.db_path, f"task:{t[\'id\']}", build_messages(t, ports.budget_chars()), int(t.get("steps") or 0) + 1)' in ENGINE
    assert '"__prompt_reuse__": prompt_reuse.run_step' in MAIN and "prompt_reuse.compile_reuse(_og, host_tools_set)" in MAIN


def test_the_probe_script_measures_the_three_shapes():
    src = io.open(REPO / "scripts" / "bench" / "prefill_probe.py", encoding="utf-8").read()
    assert 'for name in ("repeat", "grow", "interleaved")' in src and "--concurrent" in src


def test_the_notes_come_after_the_steps_and_results():
    """11fj.2.1 (measured on tasks 18-20): the notes were the first section to change in 17 of 32 steps, so everything
    after them -- the earlier steps and the results -- was prefilled again. They now come after both."""
    import task_engine as E
    t = {"id": 1, "goal": "work on x", "steps": 5, "max_steps": 200, "max_minutes": 240, "active_seconds": 60,
         "state": dict(E.new_state(), notes="a note", history=[{"step": i, "line": f"did {i}"} for i in range(1, 4)],
                       recent=[{"step": 4, "action": "web_search", "args": {}, "ok": True, "result": "r4"}])}
    user = E.build_messages(t)[1]["content"]
    assert user.index("EARLIER STEPS:") < user.index("LATEST RESULTS") < user.index("YOUR NOTES SO FAR:") < user.index("CHECKLIST:")


def test_the_row_keeps_what_changed_not_only_where(tmp_path):
    """11fj.2.2: task 21 showed EARLIER STEPS first-changed in 14 of 19 steps; the row now says what changed there."""
    import sqlite3
    import prompt_reuse as PR
    db = str(tmp_path / "m.db")
    a = [{"role": "user", "content": "TASK: x\n\nEARLIER STEPS:\n1. read a page -> ok\n2. search -> ok"}]
    b = [{"role": "user", "content": "TASK: x\n\nEARLIER STEPS:\n1. read a page -> ok (3 links)\n2. search -> ok"}]
    PR.observe(db, "task:9", a, 1)
    PR.observe(db, "task:9", b, 2)
    with sqlite_conn.connect(db) as c:
        section, diff = c.execute("SELECT section, diff FROM prompt_reuse").fetchone()
    assert section == "EARLIER STEPS" and "old: '\\n2. search" in diff and "new: ' (3 links)" in diff
