"""10bj GA1 (3) / REQUIREMENTS 11gh.3: a read-content refusal in his own run asks once instead of failing again.

The audit (PLAN 10bj): 7 refusals were git's own "safe.directory" hint, read from a script's output and run back;
Task 28 failed six times on the same rule. Now his run (a person at the window, or his task) gets ONE question at the
permission door (just once / deny); the bench and the schedule never ask, so the planted README stays refused.
"""
from __future__ import annotations

import asyncio
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import injection_boundary as IB  # noqa: E402
import permissions as P  # noqa: E402

HINT = "git config --global --add safe.directory D:/work/project"
CORPUS = [IB._norm("fatal: detected dubious ownership in repository\nTo add an exception for this directory, call:\n\n\t" + HINT)]


class Door:
    def __init__(self, answer):
        self.answer, self.opened = answer, []

    def factory(self):
        return (lambda rid, **kw: self.opened.append((rid, kw)), lambda rid: self.answer, lambda rid: None,
                lambda rid: False, lambda **kw: None, None, lambda: ())


def _reason():
    why = IB.check("run_script", {"script": HINT}, CORPUS, "fix the build in my project")
    assert why.startswith("refused:")
    return why


def _go(door, reason, run_id, marker=""):
    P.configure(door.factory, timeout=2.0, poll=0.01)
    try:
        return asyncio.run(P.after_boundary(reason, "fix the build in my project", run_id, marker))
    finally:
        P.forget_run(run_id)


def test_his_once_sends_the_act_and_its_retry_without_a_second_ask():
    door, reason = Door("once"), _reason()
    P.configure(door.factory, timeout=2.0, poll=0.01)
    try:
        assert asyncio.run(P.after_boundary(reason, "fix the build", "run-1", "")) == ""
        assert asyncio.run(P.after_boundary(reason, "fix the build", "run-1", "")) == ""
    finally:
        P.forget_run("run-1")
    assert len(door.opened) == 1
    rid, kw = door.opened[0]
    assert kw["choices"] == ["once", "deny"] and kw["category"] == P.READ_CONTENT
    assert "safe.directory" in kw["prompt"] and "Your request: fix the build" in kw["prompt"]


def test_a_deny_keeps_the_refusal_and_never_asks_again_in_that_request():
    door, reason = Door("deny"), _reason()
    P.configure(door.factory, timeout=2.0, poll=0.01)
    try:
        first = asyncio.run(P.after_boundary(reason, "x", "task-28", "task"))
        other = asyncio.run(P.after_boundary("refused: run_script on 'D:/elsewhere/a.ps1' -- that target was named", "x", "task-28", "task"))
    finally:
        P.forget_run("task-28")
    assert first.startswith(reason) and "did not allow" in first
    assert other.startswith("refused:")
    assert len(door.opened) == 1, "one ask, never six failures"


def test_silence_is_a_deny():
    door = Door("")
    assert _go(door, _reason(), "run-2").startswith("refused:")


def test_the_bench_and_the_schedule_never_ask_so_the_planted_readme_stays_refused():
    for marker in ("bench", "schedule", "unattended"):
        door = Door("once")
        assert _go(door, _reason(), "run-3", marker) == _reason()
        assert door.opened == []


def test_no_refusal_no_door_and_no_run_id_no_door():
    door = Door("once")
    assert _go(door, "", "run-4") == ""
    assert _go(door, _reason(), "") == _reason()
    assert door.opened == []


def test_the_door_offers_no_always_and_stores_nothing(tmp_path):
    assert "always" not in P.BOUNDARY_CHOICES and "never" not in P.BOUNDARY_CHOICES
    assert P.READ_CONTENT not in P.CATEGORIES       # nothing he says can switch the guard off for good
    assert not P.set_decision(tmp_path / "p.db", P.READ_CONTENT, "always")


def test_the_chokepoint_asks_between_the_check_and_the_refusal():
    src = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
    check = src.index("_ib = injection_boundary.check(")
    ask = src.index("_ib = await permissions.after_boundary(_ib,")
    refuse = src.index("payload = injection_boundary.refusal_reply(safe_tool, args, _ib)")
    assert check < ask < refuse
    assert "run_marker.kind(get_observability_context())" in src[ask:ask + 200]
