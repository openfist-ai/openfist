r"""LU6 (a) (PLAN 10bh, REQUIREMENTS 11gf, 11gi.3): learning from rewards -- GRPO's prompts and the reward, from code only.

GRPO trains a model by sampling several answers to one prompt and moving it toward the ones a reward scores higher. The
reward here is never a model's opinion; it comes from what the code checked (the same outcomes T3 uses, `distill.py`):

  action prompts   the planner's, the step's and a task's step calls (`llm_transcripts`) of runs whose code checks
                   PASSED: the action that run took is rewarded 1.0, any other well-formed action FORMAT_REWARD (it
                   still made a decision the parser reads), anything unparseable 0. A failing run's step prompts have
                   no known right action: counted (`unrewarded`, the supply LU6 (d)'s online practice needs), never used.
  label prompts    each code-decided run's LAST verdict call (what the code then checked): the code's PASS/FAIL is 1.0.

The held-out side is a fifth of the TESTS (`folds`; --fold 0-4 says which fifth, another each night): no run of a
held-out test trains. grpo_gate.py pools what the nights measure on them and judges it, against the live model too
(`live`: a label prompt's score for the answer the main model gave). A held-out bench report never reaches the outcomes.

Run where the service's database is (inside its container, or pass --db):

    docker exec openfist python scripts/train/rewards.py status
    docker exec openfist python scripts/train/rewards.py export --out training/
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

sys.path.append(str(Path(__file__).resolve().parent))   # service_db.py, beside this file
import grpo_gate  # noqa: E402
import service_db  # noqa: E402
service_db.add_service_path()
import distill  # noqa: E402

ACTION_PROFILES = ("task_step", "planner", "step")
LABEL_PROFILE = "verdict"
FORMAT_REWARD = 0.1
MIN_PROMPTS = 100          # below it an export is refused: too few to move a model and to measure it
MIN_HOLDOUT_RUNS = 3
FOLDS = grpo_gate.FOLDS


def reward(completion: Any, row: Dict[str, Any]) -> float:
    """The score of one sampled answer to `row`'s prompt. A program, never a model."""
    if row.get("kind") == "label":
        return 1.0 if distill.label_of(completion) == row.get("reference") else 0.0
    got = distill.action_of(completion)
    if not got:
        return 0.0
    return 1.0 if got == row.get("reference") else FORMAT_REWARD


def _key(profile: str, messages: str) -> str:
    return hashlib.sha256((profile + "\0" + messages).encode("utf-8")).hexdigest()


def _prompt(messages: Any) -> Optional[List[Dict[str, Any]]]:
    try:
        data = json.loads(messages) if isinstance(messages, str) else messages
    except ValueError:
        return None
    return data if isinstance(data, list) and data else None


def folds(rows: List[Dict[str, Any]]) -> Dict[str, int]:
    """test -> its fifth. The tests with failures are dealt out first, so each fifth has some of the scarce FAILs."""
    size: Counter = Counter(distill.group_of(r) for r in rows)
    fails: Counter = Counter(distill.group_of(r) for r in rows if r["reference"] == "FAIL")
    held, bad, out = [0] * FOLDS, [0] * FOLDS, {}
    for g in sorted(size, key=lambda g: (-fails[g], -size[g], g)):
        k = min(range(FOLDS), key=lambda i: (bad[i] if fails[g] else 0, held[i], i))
        out[g] = k
        held[k] += size[g]
        bad[k] += fails[g]
    return out


def prompts(db: Any, fold: int = 0) -> Dict[str, Any]:
    """{"rows": the rewarded prompts (one per distinct prompt), "unrewarded": failing runs' action prompts per profile}."""
    known, tests = distill.outcomes(db), distill.groups(db)
    rows: List[Dict[str, Any]] = []
    unrewarded: Counter = Counter()
    seen = set()

    def add(profile: str, kind: str, run_id: str, rid: Any, messages: Any, reference: str, **more: Any) -> None:
        prompt = _prompt(messages)
        if prompt is None or not reference:
            return
        k = _key(profile, json.dumps(prompt, sort_keys=True))
        if k in seen:
            return
        seen.add(k)
        rows.append({"id": rid, "key": k[:16], "run_id": run_id, "task": tests.get(run_id, ""), "profile": profile,
                     "kind": kind, "prompt": prompt, "reference": reference, **more})

    if known:
        with distill._conn(db) as c:
            raw = distill._rows_for_runs(c, list(known), "") if distill._has(c, "llm_transcripts") else []
        for r in raw:
            run_id, profile = str(r[1]), str(r[3] or "")
            if profile not in ACTION_PROFILES:
                continue
            if not known.get(run_id):
                unrewarded[profile] += 1
                continue
            add(profile, "action", run_id, r[0], r[5], distill.action_of(r[6]))
    for v in distill.verdict_pairs(db):
        add(LABEL_PROFILE, "label", v["run_id"], v["id"], v["messages"], v["completion"],
            live=1.0 if v["teacher_said"] == v["completion"] else 0.0)
    side = folds(rows)
    for r in rows:
        r["heldout"] = side[distill.group_of(r)] == fold
    return {"rows": rows, "unrewarded": dict(unrewarded)}


def gate(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    hold = [r for r in rows if r["heldout"]]
    hold_runs = {r["run_id"] for r in hold}
    why = ""
    if len(rows) < MIN_PROMPTS:
        why = f"has {len(rows)} rewarded prompt(s), needs {MIN_PROMPTS}"
    elif len(hold_runs) < MIN_HOLDOUT_RUNS:
        why = f"has {len(hold_runs)} held-out run(s), needs {MIN_HOLDOUT_RUNS}"
    elif len(rows) - len(hold) < MIN_PROMPTS // 2:     # too few tests: holding one out leaves nothing to learn from
        why = f"has {len(rows) - len(hold)} prompt(s) left to train on, needs {MIN_PROMPTS // 2}"
    ok = not why
    return {"ok": ok, "prompts": len(rows), "holdout": len(hold), "holdout_runs": len(hold_runs), "need": MIN_PROMPTS, "why": why}


def status(db: Any) -> Dict[str, Any]:
    got = prompts(db)
    rows = got["rows"]
    per: Dict[str, Any] = {}
    for profile in ACTION_PROFILES + (LABEL_PROFILE,):
        mine = [r for r in rows if r["profile"] == profile]
        refs = Counter(r["reference"] for r in mine)
        per[profile] = {"prompts": len(mine), "holdout": sum(1 for r in mine if r["heldout"]),
                        "runs": len({r["run_id"] for r in mine}), "answers": dict(refs.most_common(5)),
                        # one answer for nearly every prompt teaches "always say X": the reward would not tell apart
                        "top_share": round(refs.most_common(1)[0][1] / len(mine), 2) if mine else 0.0,
                        "unrewarded": got["unrewarded"].get(profile, 0)}
    return {"gate": gate(rows), "profiles": per}


def render(st: Dict[str, Any]) -> str:
    g = st["gate"]
    lines = [f"{g['prompts']} rewarded prompt(s) ({g['holdout']} held out, from {g['holdout_runs']} run(s)); "
             + ("the gate is open." if g["ok"] else "the gate is closed: " + g["why"] + ".")]
    for profile, p in st["profiles"].items():
        top = ", ".join(f"{k} {v}" for k, v in p["answers"].items())
        extra = f"; {p['unrewarded']} from failing runs, no known right answer (LU6 (d)'s supply)" if p["unrewarded"] else ""
        lines.append(f"- {profile}: {p['prompts']} prompt(s) from {p['runs']} run(s), {p['holdout']} held out"
                     + (f"; answers {top} (top {int(p['top_share'] * 100)}%)" if top else "") + extra)
    lines.append("Rewards come from code checks only: a passing run's action, a decided run's PASS/FAIL.")
    return "\n".join(lines)


def export(db: Any, out_dir: Path, fold: int = 0) -> Dict[str, Any]:
    """grpo/train.jsonl, grpo/holdout.jsonl, grpo/manifest.json -- only when the gate is open."""
    rows = prompts(db, fold)["rows"]
    g = gate(rows)
    if not g["ok"]:
        return {"ok": False, "gate": g}
    out = Path(out_dir) / "grpo"
    out.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    sides = {"train": [r for r in rows if not r["heldout"]], "holdout": [r for r in rows if r["heldout"]]}
    for side, items in sides.items():
        with open(out / f"{side}.jsonl", "w", encoding="utf-8") as f:
            for r in items:
                line = json.dumps({"prompt": r["prompt"], "reference": r["reference"], "kind": r["kind"],
                                   "profile": r["profile"], "run_id": r["run_id"], "task": r["task"], "key": r["key"],
                                   "live": r.get("live")}, ensure_ascii=False)
                digest.update(line.encode("utf-8"))
                f.write(line + "\n")
    manifest = {"gate": g, "fold": fold, "train": len(sides["train"]), "holdout": len(sides["holdout"]), "sha256": digest.hexdigest(),
                "format_reward": FORMAT_REWARD, "reward": "scripts/train/rewards.py reward(): code checks only"}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return {"ok": True, "dir": str(out), **manifest}


def mean_reward(rows: List[Dict[str, Any]], predict: Callable[[List[Dict[str, Any]]], str],
                each: Optional[List[float]] = None) -> Dict[str, Any]:
    """A model's mean reward on held-out rows, overall and per profile; `each` collects every row's own score, in order."""
    per: Dict[str, List[float]] = {}
    answers: Dict[str, List[float]] = {}    # label prompts per code answer: one that always says PASS scores 0 on FAIL
    for r in rows:
        got = reward(predict(r["prompt"]), r)
        per.setdefault(r["profile"], []).append(got)
        if each is not None:
            each.append(got)
        if r.get("kind") == "label":
            answers.setdefault(str(r["reference"]), []).append(got)
    every = [x for xs in per.values() for x in xs]
    avg = lambda xs: round(sum(xs) / len(xs), 4)   # noqa: E731
    return {"n": len(every), "mean": avg(every) if every else 0.0, "profiles": {p: avg(xs) for p, xs in per.items()},
            "answers": {a: avg(xs) for a, xs in sorted(answers.items())}}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="LU6: GRPO prompts and rewards from code checks")
    ap.add_argument("command", choices=["status", "export"])
    ap.add_argument("--db", default="")
    ap.add_argument("--out", default=str(service_db.REPO / "training"))
    ap.add_argument("--fold", type=int, default=0, choices=range(FOLDS), help="which fifth of the tests is held out")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    db = service_db.find_db(a.db)
    if db is None:
        print(service_db.no_db("rewards.py " + a.command))
        return 2
    if a.command == "status":
        st = status(db)
        print(json.dumps(st, indent=1) if a.json else render(st))
        return 0
    res = export(db, Path(a.out), a.fold)
    print(json.dumps(res, indent=1))
    return 0 if res["ok"] else 3


if __name__ == "__main__":
    sys.exit(main())
