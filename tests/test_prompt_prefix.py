"""11dx -- a task step's prompt keeps its stable parts first, so the runtime reuses the previous step's prompt cache.

Measured 2026-10-29: task steps of 4.2 k prompt tokens spent 2.4 s in prefill -- 42 % of a step -- because the line that
changes every step (the budget) sat near the top and everything after it was read again. The test runs a simulated
20-step task and measures how much of each step's prompt is the same as the step before's, character for character,
from the start (what a prompt cache can reuse).
"""
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import task_engine as E  # noqa: E402


def _shared(a: str, b: str) -> int:
    return len(os.path.commonprefix([a, b]))


def _simulate(steps: int = 24):
    t = {"goal": "work on finding good engineering manager job matches for me in Seattle", "steps": 0, "max_steps": 40,
         "max_minutes": 60, "active_seconds": 0, "_messages": [],
         "state": {"owner_facts": "Alex: engineering manager, Seattle, remote ok. " * 6, "recipe": "1. search boards\n2. read postings\n" * 8,
                   "notes": "", "history": [], "recent": [], "todo": [{"text": f"item {i}", "done": False} for i in range(6)]}}
    prompts = []
    for n in range(1, steps + 1):
        prompts.append(E.build_messages(t, 30000)[1]["content"])
        st = t["state"]
        st["history"].append({"step": n, "line": f"search_web query {n} -> ok: found {n * 3} results about engineering manager roles"})
        st["recent"] = (st["recent"] + [{"step": n, "action": "read_page", "args": {"url": f"https://jobs.example/{n}"}, "ok": True,
                                         "result": f"posting {n} " + "lorem ipsum " * 120}])[-E.RECENT_RESULTS:]
        if n % 3 == 0:
            st["notes"] = (st["notes"] + f"\n[{n}] found a match at company {n}").strip()
        if n % 5 == 0:
            st["todo"][min(5, n // 5)]["done"] = True
        t["steps"], t["active_seconds"] = n, n * 50
    return prompts


def test_the_stable_parts_come_before_what_changes_every_step():
    p = _simulate(9)[-1]
    # 11fj.2.1: the notes moved after the results -- measured on tasks 18-20 they changed first in 17 of 32 steps
    order = [p.index(h) for h in ("TASK (the owner's words)", "WHAT YOU KNOW ABOUT THE OWNER", "A SIMILAR TASK", "EARLIER STEPS",
                                   "LATEST RESULTS", "YOUR NOTES SO FAR", "CHECKLIST", "BUDGET")]
    assert order == sorted(order)


def test_most_of_each_step_is_reused_from_the_step_before():
    prompts = _simulate(24)
    shares = [_shared(a, b) / len(b) for a, b in zip(prompts[4:], prompts[5:])]
    # the reusable head grows with the task: notes and earlier steps are append-only
    assert sum(shares) / len(shares) >= 0.45, shares                # the layout before 11dx: 0.11; 11dx: 0.38; 11fj.2.1: 0.49
    assert sum(1 for x in shares if x >= 0.7) >= len(shares) // 3      # every other step only appends
    heads = [_shared(a, b) for a, b in zip(prompts[4:], prompts[5:])]
    assert heads[-1] > heads[0]


def test_the_earlier_steps_window_moves_ten_lines_at_a_time():
    prompts = _simulate(45)
    firsts = []
    for p in prompts:
        if "EARLIER STEPS:\n" in p:
            firsts.append(int(p.split("EARLIER STEPS:\n", 1)[1].split(".", 1)[0]))
    changes = [b for a, b in zip(firsts, firsts[1:]) if a != b]
    assert changes and all((c - 1) % E.HISTORY_CHUNK == 0 for c in changes), firsts
