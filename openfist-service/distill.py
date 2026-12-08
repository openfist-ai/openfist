"""distill.py -- wishlist T3 (REQUIREMENTS 11fj.22): specialists distilled at night -- the capture, the gate, the pipeline.

A specialist is a small model taught one kind of call (a task's step, the planner, a slot fill) from the big model's
own answers -- but ONLY answers whose outcome was proven by code, never by a model's say-so (training on the verifier's
"looks done" would teach it to repeat its confident mistakes):

  verified runs   a project task that COMMITTED (code_commit is gated on its own tests going green) -> run "task-<id>";
                  a bench run whose programmatic checks passed, imported by scripts/train/distill.py import-bench
  the pairs       llm_transcripts rows of those runs (captured by default, REQUIREMENTS 11fr.1; a transcript holds
                  whatever was on the screen and in his files and stays on this machine; =false turns it off)
  the gate        per specialist, at least OPENFIST_DISTILL_MIN_PAIRS (300) verified pairs, with a held-out fifth (by
                  run: one run's pairs are never on both sides) and at least 3 held-out runs. Below it, nothing trains --
                  the gate says how many it has and how many it needs.
  promotion       a trained student is used only when it chooses the same action as the verified answer on the held-out
                  pairs at least OPENFIST_DISTILL_MIN_AGREEMENT (0.9) of the time (scripts/train/distill.py evaluate).

"how many training pairs do you have" / "distillation status" / "can you train a specialist" answers from here.
"""
import hashlib
import json
import math
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

SPECIALISTS = ("task_step", "planner", "step", "slot_fill")
_SCHEMA = "CREATE TABLE IF NOT EXISTS distill_verified (run_id TEXT PRIMARY KEY, source TEXT, at TEXT, note TEXT)"


def min_pairs() -> int:
    try:
        return max(20, int(os.getenv("OPENFIST_DISTILL_MIN_PAIRS", "300")))
    except ValueError:
        return 300


def min_agreement() -> float:
    try:
        return min(1.0, max(0.5, float(os.getenv("OPENFIST_DISTILL_MIN_AGREEMENT", "0.9"))))
    except ValueError:
        return 0.9


def capture_on() -> bool:
    return os.getenv("OPENFIST_LLM_TRAINING_CAPTURE", "true").strip().lower() in {"1", "true", "yes", "on"}


def _conn(db: Any) -> sqlite3.Connection:
    c = sqlite3.connect(str(db), timeout=10)
    c.execute(_SCHEMA)
    return c


def _has(c: sqlite3.Connection, table: str) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def mark_verified(db: Any, run_id: str, source: str, note: str = "") -> None:
    with _conn(db) as c:
        c.execute("INSERT OR REPLACE INTO distill_verified(run_id, source, at, note) VALUES(?,?,?,?)",
                  (str(run_id), source, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), note[:300]))


def verified_runs(db: Any) -> Dict[str, str]:
    """run id -> why it counts as verified."""
    out: Dict[str, str] = {}
    with _conn(db) as c:
        for rid, src in c.execute("SELECT run_id, source FROM distill_verified"):
            out[str(rid)] = str(src)
        if _has(c, "task_events"):
            for (tid,) in c.execute("SELECT DISTINCT task_id FROM task_events WHERE kind='result' AND text LIKE 'Committed %'"):
                out.setdefault(f"task-{tid}", "committed after green tests")
    return out


def keep_days() -> int:
    """How long a transcript from a run nobody verified is kept (10at row G, 11fr.1): capture is on by default now."""
    try:
        return max(1, int(os.getenv("OPENFIST_LLM_TRANSCRIPT_KEEP_DAYS", "30") or 30))
    except ValueError:
        return 30


def prune_transcripts(db: Any, days: int = 0) -> int:
    """Drop transcripts older than `days` (default keep_days()) unless their run is verified -- the verified pairs are
    the training material and are kept. Returns rows removed."""
    days = days or keep_days()
    runs = list(verified_runs(db))
    with _conn(db) as c:
        if not _has(c, "llm_transcripts"):
            return 0
        cutoff = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - days * 86400))
        keep = ",".join("?" for _ in runs)
        q = "DELETE FROM llm_transcripts WHERE created_at < ?" + (f" AND (run_id IS NULL OR run_id NOT IN ({keep}))" if runs else "")
        cur = c.execute(q, [cutoff] + runs)
        c.commit()
        return int(cur.rowcount or 0)


def pairs(db: Any, specialist: str = "") -> List[Dict[str, Any]]:
    runs = verified_runs(db)
    with _conn(db) as c:
        if not runs or not _has(c, "llm_transcripts"):
            return []
        marks = ",".join("?" for _ in runs)
        q = f"SELECT id, run_id, step, call_profile, model, messages, completion FROM llm_transcripts WHERE run_id IN ({marks})"
        args: List[Any] = list(runs)
        if specialist:
            q, args = q + " AND call_profile=?", args + [specialist]
        rows = c.execute(q + " ORDER BY id", args).fetchall()
    return [{"id": r[0], "run_id": str(r[1]), "step": r[2], "specialist": str(r[3] or ""), "model": r[4], "messages": r[5],
             "completion": r[6], "verified_by": runs.get(str(r[1]), "")} for r in rows]


def held_out(run_id: str) -> bool:
    """A fifth of the RUNS, by a stable hash: a run's pairs are all on one side."""
    return int(hashlib.sha256(str(run_id).encode("utf-8")).hexdigest()[:8], 16) % 5 == 0


def gate(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    need = min_pairs()
    hold_runs = sorted({r["run_id"] for r in rows if held_out(r["run_id"])})
    hold = [r for r in rows if held_out(r["run_id"])]
    need_hold = max(1, math.ceil(need * 0.2))
    ok = len(rows) >= need and len(hold) >= need_hold and len(hold_runs) >= 3
    why = "" if ok else (f"has {len(rows)} verified pair(s), needs {need}" if len(rows) < need else
                         f"has {len(hold)} held-out pair(s) from {len(hold_runs)} run(s), needs {need_hold} from 3 runs")
    return {"ok": ok, "pairs": len(rows), "need": need, "holdout_pairs": len(hold), "holdout_runs": len(hold_runs), "why": why}


def status(db: Any) -> Dict[str, Any]:
    runs = verified_runs(db)
    with _conn(db) as c:
        captured = c.execute("SELECT COUNT(*) FROM llm_transcripts").fetchone()[0] if _has(c, "llm_transcripts") else 0
    per = {}
    every = pairs(db)
    for s in SPECIALISTS:
        per[s] = gate([r for r in every if r["specialist"] == s])
    return {"capture": capture_on(), "transcripts": int(captured), "verified_runs": len(runs), "specialists": per}


def export(db: Any, out_dir: Path, specialist: str) -> Dict[str, Any]:
    """train.jsonl / holdout.jsonl / manifest.json for one specialist -- only when its gate is open."""
    rows = pairs(db, specialist)
    g = gate(rows)
    if not g["ok"]:
        return {"ok": False, "gate": g}
    out_dir = Path(out_dir) / specialist
    out_dir.mkdir(parents=True, exist_ok=True)
    sides = {"train": [r for r in rows if not held_out(r["run_id"])], "holdout": [r for r in rows if held_out(r["run_id"])]}
    digest = hashlib.sha256()
    for side, items in sides.items():
        with open(out_dir / f"{side}.jsonl", "w", encoding="utf-8") as f:
            for r in items:
                line = json.dumps({"messages": json.loads(r["messages"]) + [{"role": "assistant", "content": r["completion"]}],
                                   "run_id": r["run_id"], "verified_by": r["verified_by"], "teacher": r["model"]}, ensure_ascii=False)
                digest.update(line.encode("utf-8"))
                f.write(line + "\n")
    manifest = {"specialist": specialist, "gate": g, "train": len(sides["train"]), "holdout": len(sides["holdout"]),
                "sha256": digest.hexdigest(), "teachers": sorted({str(r["model"]) for r in rows}), "min_agreement": min_agreement()}
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return {"ok": True, "dir": str(out_dir), **manifest}


def action_of(text: Any) -> str:
    """The decision a completion made: a step's "action" (or a planner's first tool); '' when it made none."""
    raw = str(text or "")
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        data = {}
    if isinstance(data, dict):
        if data.get("action"):
            return str(data["action"]).strip().lower()
        steps = data.get("steps") or data.get("plan") or []
        if isinstance(steps, list) and steps and isinstance(steps[0], dict):
            return str(steps[0].get("tool") or steps[0].get("action") or "").strip().lower()
    return ""


def agreement(holdout: List[Dict[str, Any]], predict: Callable[[List[Dict[str, Any]]], str]) -> Dict[str, Any]:
    """How often the student picks the verified answer's action on held-out prompts."""
    same = scored = 0
    misses = []
    for ex in holdout:
        msgs = ex["messages"]
        want = action_of(msgs[-1]["content"]) if msgs and msgs[-1].get("role") == "assistant" else ""
        if not want:
            continue
        got = action_of(predict(msgs[:-1]))
        scored += 1
        if got == want:
            same += 1
        elif len(misses) < 5:
            misses.append({"want": want, "got": got or "(none)"})
    rate = (same / scored) if scored else 0.0
    return {"scored": scored, "same": same, "agreement": round(rate, 4), "promote": scored > 0 and rate >= min_agreement(), "misses": misses}


# ------------------------------------------------------------------------------------------------ the owner's words
_WORDS_RE = re.compile(r"^\s*(?:how\s+many\s+(?:verified\s+)?training\s+pairs\s+(?:do\s+you\s+have|are\s+there)|"
                       r"(?:what(?:'s|\s+is)\s+the\s+)?(?:distillation|distill|training)\s+status|"
                       r"can\s+you\s+(?:train|distill)\s+(?:a\s+)?specialists?(?:\s+yet)?|specialists?\s+status)\s*[?.!]*\s*$", re.I)


def compile_distill(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    if not _WORDS_RE.match(str(goal or "")):
        return None
    return {"workflow": "owner.distill", "evidence": "captured", "terminal": True, "inputs": {}, "steps": [{"tool": "__distill__", "args": {}}]}


def render(st: Dict[str, Any]) -> str:
    lines = []
    if not st["capture"]:
        lines.append("Capture is OFF: no prompt/answer pairs are being kept (OPENFIST_LLM_TRAINING_CAPTURE=false is set; "
                     "remove it or set it to true to turn capture back on).")
    lines.append(f"{st['transcripts']} captured pair(s); {st['verified_runs']} run(s) verified by code (committed after green tests, "
                 "or a bench run whose checks passed).")
    for name, g in st["specialists"].items():
        if g["pairs"] or name == "task_step":
            lines.append(f"- {name}: " + ("READY to train (" + f"{g['pairs']} pairs, {g['holdout_pairs']} held out)" if g["ok"] else g["why"]))
    lines.append(f"Nothing trains below the gate; a trained specialist is used only if it agrees with the verified answers "
                 f"{int(min_agreement() * 100)}% of the time on the held-out pairs.")
    return "\n".join(lines)


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    st = status(getattr(ports, "db_path", ""))
    public = {"capture": st["capture"], "verified_runs": st["verified_runs"],
              "ready": [n for n, g in st["specialists"].items() if g["ok"]]}
    return {"key": "distill", "ok": True, "result": public, "public": public, "summary": render(st)}
