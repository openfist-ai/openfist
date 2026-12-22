"""LU6 (c) (PLAN 10bh, REQUIREMENTS 11gi.3): the gate -- may what the night trained judge anything? Code decides.

One night's before-and-after score cannot answer that. Found 2026-12-21, before the first run: 34 of the 35 held-out
prompts came from tests that also trained, only one of them was a FAIL, and the test's kind gave the answer away (every
scored `skills.*` run failed, nearly every `files.*` run passed), so a model that had only memorised the tests would
have looked like a gain. So:

  split by test      rewards.py holds out whole TESTS, never runs of a test that also trains; a different fifth each
                     night (`fold_order`), so in about five nights every scored prompt is judged by an adapter that
                     never saw its test. The evidence is pooled here; what is judged is the recipe the nights share.
  no give-aways      a verdict counts only from a kind of test (`desktop`, `files`, ...) where the code has said both
                     PASS and FAIL: elsewhere knowing the kind is knowing the answer (`left_out`)
  enough of both     MIN_EACH prompts of each answer, from MIN_TASKS different tests each
  the live model     judged on the same prompts by its own recorded answer: beating the untrained small model is
                     worth nothing if the main model already judges better
  the bar            on PASS and on FAIL no worse than the live model or the untrained one, and better than the live
                     model by more than luck (a one-sided sign test on the prompts where the two differ)

Only verdicts are judged: a step's rewarded action IS the main model's own answer, so nothing there can show better.
`passed` still puts nothing in use: serving it and the night's bench (nothing that passed may fail) come after.
Prompts of one test resemble each other, so the sign test flatters a little; the bench behind it is the harder judge.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List

FOLDS = 5
MIN_EACH = 10
MIN_TASKS = 3
LUCK = 0.05
KEEP_ROWS = 2000
ANSWERS = ("PASS", "FAIL")
WHO = ("live", "base", "adapter")


def fresh(evidence: Any, recipe: str) -> Dict[str, Any]:
    """The evidence of this recipe: another model, reward or training setting starts again from nothing."""
    if isinstance(evidence, dict) and evidence.get("recipe") == recipe:
        return {"recipe": recipe, "rows": dict(evidence.get("rows") or {}), "folds": dict(evidence.get("folds") or {})}
    return {"recipe": recipe, "rows": {}, "folds": {}}


def fold_order(evidence: Any) -> List[int]:
    """Which fifth to hold out tonight, best first: never held out, then the one held out longest ago."""
    folds = (evidence or {}).get("folds") or {}
    return sorted(range(FOLDS), key=lambda k: (str((folds.get(str(k)) or {}).get("run") or ""), k))


def record(evidence: Any, recipe: str, fold: int, supply: str, run: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """One run's held-out verdicts into the evidence; a prompt judged before is judged by the newer adapter."""
    out = fresh(evidence, recipe)
    for r in rows:
        if r.get("kind") == "label" and r.get("key") and all(isinstance(r.get(w), (int, float)) for w in WHO):
            out["rows"].pop(r["key"], None)
            out["rows"][r["key"]] = {"task": str(r.get("task") or ""), "reference": r.get("reference"), "run": run,
                                     **{w: float(r[w]) for w in WHO}}
    out["rows"] = dict(list(out["rows"].items())[-KEEP_ROWS:])
    out["folds"][str(fold)] = {"supply": supply, "run": run}
    return out


def kind_of(task: str) -> str:
    return str(task or "").split(".", 1)[0]


def by_luck(wins: int, losses: int) -> float:
    """The chance of at least this many wins if the two were equally good (one-sided sign test)."""
    n = wins + losses
    return sum(math.comb(n, k) for k in range(wins, n + 1)) / 2 ** n


def judge(evidence: Any) -> Dict[str, Any]:
    """{"state": "collecting" | "failed" | "passed", "why", the counts and each model's score per answer}."""
    rows = [r for r in ((evidence or {}).get("rows") or {}).values() if r.get("reference") in ANSWERS]
    said: Dict[str, set] = {}
    for r in rows:
        said.setdefault(kind_of(r["task"]), set()).add(r["reference"])
    fair = [r for r in rows if r["task"] and len(said[kind_of(r["task"])]) == len(ANSWERS)]
    mine = {a: [r for r in fair if r["reference"] == a] for a in ANSWERS}
    counts = {a: len(mine[a]) for a in ANSWERS}
    tasks = {a: len({r["task"] for r in mine[a]}) for a in ANSWERS}
    out: Dict[str, Any] = {"judged": len(rows), "left_out": len(rows) - len(fair), "counts": counts, "tasks": tasks,
                           "nights": len({r["run"] for r in rows})}
    short = [f"{counts[a]} {a} from {tasks[a]} test(s)" for a in ANSWERS if counts[a] < MIN_EACH or tasks[a] < MIN_TASKS]
    if short:
        return {**out, "state": "collecting", "why": f"has {' and '.join(short)} that count; needs {MIN_EACH} of each from {MIN_TASKS} tests"
                + (f" ({out['left_out']} left out: the kind of test gives the answer away)" if out["left_out"] else "")}
    score = {w: {a: round(sum(r[w] for r in mine[a]) / counts[a], 4) for a in ANSWERS} for w in WHO}
    wins = sum(1 for r in fair if r["adapter"] > r["live"])
    losses = sum(1 for r in fair if r["adapter"] < r["live"])
    out.update(score=score, wins=wins, losses=losses, luck=round(by_luck(wins, losses), 4))
    for other, name in (("live", "the main model"), ("base", "its untrained self")):
        worse = [a for a in ANSWERS if score["adapter"][a] < score[other][a]]
        if worse:
            a = worse[0]
            return {**out, "state": "failed", "why": f"worse than {name} on {a}: {score['adapter'][a]} against {score[other][a]}"}
    if out["luck"] > LUCK:
        return {**out, "state": "failed", "why": f"right where the main model is wrong {wins} time(s), wrong where it is right {losses}: that could be luck"}
    return {**out, "state": "passed", "why": f"right where the main model is wrong {wins} time(s), wrong where it is right {losses}"}


def render(verdict: Dict[str, Any]) -> str:
    words = {"collecting": "not judged yet", "failed": "not good enough to use", "passed": "good enough to try on the bench"}
    return f"the gate: {words[verdict['state']]}, {verdict['why']}"
