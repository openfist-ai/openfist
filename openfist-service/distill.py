"""distill.py -- wishlist T3 (REQUIREMENTS 11fj.22): specialists distilled at night -- the capture, the gate, the pipeline.

A specialist is a small model taught one kind of call (a task's step, the planner, a slot fill) from the big model's
own answers -- but ONLY answers whose outcome was proven by code, never by a model's say-so (training on the verifier's
"looks done" would teach it to repeat its confident mistakes):

  verified runs   a project task that COMMITTED (code_commit is gated on its own tests going green) -> run "task-<id>";
                  a bench run whose programmatic checks passed, imported by scripts/train/distill.py import-bench
  the pairs       llm_transcripts rows of those runs (captured by default, REQUIREMENTS 11fr.1; a transcript holds
                  whatever was on the screen and in his files and stays on this machine; =false turns it off)
  the gate        per specialist, at least OPENFIST_DISTILL_MIN_PAIRS (300) verified pairs, with a held-out fifth (by
                  test: every run of one bench test is on one side, `group_of`) and at least 3 held-out runs.
                  Below it, nothing trains -- the gate says how many it has and how many it needs.
  promotion       a trained student is used only when it chooses the same action as the verified answer on the held-out
                  pairs at least OPENFIST_DISTILL_MIN_AGREEMENT (0.9) of the time (scripts/train/distill.py evaluate).

The verdict specialist (11fr SI5, 2026-12-09) is taught the CODE's answer, not the model's: each code-decided run's last
verdict call (it judged the end state the code then checked), labelled PASS when the run's checks passed and FAIL when
they failed -- so a run where the main model said PASS and the code said FAIL teaches the correction. Failed runs count
here, and only here (`record_outcomes` keeps every outcome; only passes become policy supply). Its gate also needs both
answers on the held-out side, and promotion needs the agreement on EACH answer: a student that always says PASS fails.

The held-out bench is the judge's (11fr req 3): no run of a held-out report is ever supply (`bench_outcomes` gives none,
`record_outcomes` refuses one flagged held out). The one door from a bench run to the supply is `record_outcomes`.

"how many training pairs do you have" / "distillation status" / "can you train a specialist" answers from here.
"""
import hashlib
import json
import math
import os
import re
import sqlite3
import sqlite_conn
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

SPECIALISTS = ("task_step", "planner", "step", "slot_fill", "verdict")
LABELLED = ("verdict",)          # taught the code's answer, not the teacher's completion
LABELS = ("PASS", "FAIL")
QUARANTINED = "bench-heldout"   # a held-out bench run marked before 2026-12-09's fix: kept, never supply
_SCHEMA = "CREATE TABLE IF NOT EXISTS distill_verified (run_id TEXT PRIMARY KEY, source TEXT, at TEXT, note TEXT)"
_OUTCOMES = ("CREATE TABLE IF NOT EXISTS distill_outcomes (run_id TEXT PRIMARY KEY, passed INTEGER NOT NULL, task TEXT, "
             "source TEXT, at TEXT)")
_META = "CREATE TABLE IF NOT EXISTS distill_meta (key TEXT PRIMARY KEY, value TEXT)"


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


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _conn(db: Any) -> sqlite3.Connection:
    c = sqlite_conn.connect(str(db), timeout=10)
    c.execute(_SCHEMA)
    c.execute(_OUTCOMES)
    c.execute(_META)
    if not c.execute("SELECT 1 FROM distill_meta WHERE key='heldout_quarantine_v1'").fetchone():
        # Once: until 2026-12-09 the night marked its held-out bench's passes verified. Those were the only generated
        # ("gen.") tasks it ran, so their notes name them; they stay recorded, as the judge's, and are never supply.
        c.execute("UPDATE distill_verified SET source=? WHERE source='bench' AND note LIKE 'night bench: gen.%'", (QUARANTINED,))
        c.execute("INSERT OR REPLACE INTO distill_meta(key, value) VALUES('heldout_quarantine_v1', ?)", (_now(),))
        c.commit()
    return c


def _has(c: sqlite3.Connection, table: str) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def meta_get(db: Any, key: str) -> Optional[Dict[str, Any]]:
    """A small record kept beside the supply (the trainer's install, trainer_setup.py)."""
    with _conn(db) as c:
        row = c.execute("SELECT value FROM distill_meta WHERE key=?", (key,)).fetchone()
    try:
        val = json.loads(row[0]) if row and row[0] else None
    except ValueError:
        return None
    return val if isinstance(val, dict) else None


def meta_set(db: Any, key: str, value: Dict[str, Any]) -> None:
    with _conn(db) as c:
        c.execute("INSERT OR REPLACE INTO distill_meta(key, value) VALUES(?, ?)", (key, json.dumps(value)[:20000]))


def mark_verified(db: Any, run_id: str, source: str, note: str = "") -> None:
    with _conn(db) as c:
        c.execute("INSERT OR REPLACE INTO distill_verified(run_id, source, at, note) VALUES(?,?,?,?)",
                  (str(run_id), source, _now(), note[:300]))


def heldout_report(report: Dict[str, Any]) -> bool:
    """A held-out bench report (the night's labels end in "heldout"): the judge's tasks, never training material."""
    return bool(report.get("heldout")) or "heldout" in str(report.get("label") or "").lower()


def bench_outcomes(report: Dict[str, Any], limit: int = 400) -> List[Dict[str, Any]]:
    """Every run of one bench report with what its code checks said. A held-out report gives none (11fr req 3)."""
    if not isinstance(report, dict) or heldout_report(report):
        return []
    out: List[Dict[str, Any]] = []
    for row in report.get("results") or []:
        if isinstance(row, dict) and row.get("run_id") and len(out) < limit:
            out.append({"run_id": str(row["run_id"]), "task": str(row.get("task") or ""), "passed": bool(row.get("passed"))})
    return out


def record_outcomes(db: Any, found: List[Dict[str, Any]], source: str = "bench", note: str = "") -> Dict[str, int]:
    """The one door from a code-checked run to the training supply: every outcome is kept (the verdict specialist's
    labels, failures included); a pass also becomes a verified run (policy supply). One flagged held out is refused."""
    took = refused = passes = 0
    with _conn(db) as c:
        for o in found or []:
            if not isinstance(o, dict) or not o.get("run_id"):
                continue
            if o.get("heldout") or source == QUARANTINED:
                refused += 1
                continue
            rid, passed, task = str(o["run_id"]), bool(o.get("passed", True)), str(o.get("task") or "")[:120]
            c.execute("INSERT OR REPLACE INTO distill_outcomes(run_id, passed, task, source, at) VALUES(?,?,?,?,?)",
                      (rid, 1 if passed else 0, task, source, _now()))
            if passed:
                c.execute("INSERT OR REPLACE INTO distill_verified(run_id, source, at, note) VALUES(?,?,?,?)",
                          (rid, source, _now(), (f"{note}: {task}" if note else task)[:300]))
                passes += 1
            took += 1
    return {"recorded": took, "passed": passes, "failed": took - passes, "refused": refused}


def verified_runs(db: Any) -> Dict[str, str]:
    """run id -> why it counts as verified."""
    out: Dict[str, str] = {}
    with _conn(db) as c:
        for rid, src in c.execute("SELECT run_id, source FROM distill_verified WHERE source != ?", (QUARANTINED,)):
            out[str(rid)] = str(src)
        if _has(c, "task_events"):
            for (tid,) in c.execute("SELECT DISTINCT task_id FROM task_events WHERE kind='result' AND text LIKE 'Committed %'"):
                out.setdefault(f"task-{tid}", "committed after green tests")
    return out


def outcomes(db: Any) -> Dict[str, bool]:
    """run id -> what a code check said (True = passed): verified runs and every recorded bench outcome."""
    out: Dict[str, bool] = {}
    with _conn(db) as c:
        for rid, passed in c.execute("SELECT run_id, passed FROM distill_outcomes"):
            out[str(rid)] = bool(passed)
    out.update({rid: True for rid in verified_runs(db)})
    return out


def groups(db: Any) -> Dict[str, str]:
    """run id -> the bench test it ran. The night runs the same tests again and again, so two runs of one test hold
    nearly the same prompts: split by run, 34 of 35 held-out prompts had a twin that trained (2026-12-21, 10bh LU6 (c))."""
    with _conn(db) as c:
        return {str(rid): str(task) for rid, task in c.execute("SELECT run_id, task FROM distill_outcomes") if task}


def group_of(row: Dict[str, Any]) -> str:
    """What a pair is held out by: its test, or its run when it was no test (a project task)."""
    return str(row.get("task") or row["run_id"])


def keep_days() -> int:
    """How long a transcript from a run nobody verified is kept (10at row G, 11fr.1): capture is on by default now."""
    try:
        return max(1, int(os.getenv("OPENFIST_LLM_TRANSCRIPT_KEEP_DAYS", "30") or 30))
    except ValueError:
        return 30


def prune_transcripts(db: Any, days: int = 0) -> int:
    """Drop transcripts older than `days` (default keep_days()) unless a code check decided their run -- verified runs'
    pairs and failed runs' verdict labels are the training material and are kept. Returns rows removed."""
    days = days or keep_days()
    keep = set(outcomes(db))
    with _conn(db) as c:
        if not _has(c, "llm_transcripts"):
            return 0
        cutoff = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - days * 86400))
        old = [(i, r) for i, r in c.execute("SELECT id, run_id FROM llm_transcripts WHERE created_at < ?", (cutoff,))]
        drop = [i for i, r in old if r is None or str(r) not in keep]
        for at in range(0, len(drop), 500):   # chunks: an old SQLite allows 999 variables a statement
            chunk = drop[at:at + 500]
            c.execute(f"DELETE FROM llm_transcripts WHERE id IN ({','.join('?' for _ in chunk)})", chunk)
        c.commit()
        return len(drop)


def _rows_for_runs(c: sqlite3.Connection, runs: List[str], profile: str) -> List[Any]:
    """Transcript rows of these runs (and of one call profile, when named), in id order; in chunks, for an old SQLite."""
    rows: List[Any] = []
    for at in range(0, len(runs), 500):
        chunk = runs[at:at + 500]
        q = (f"SELECT id, run_id, step, call_profile, model, messages, completion FROM llm_transcripts "
             f"WHERE run_id IN ({','.join('?' for _ in chunk)})")
        args: List[Any] = list(chunk)
        if profile:
            q, args = q + " AND call_profile=?", args + [profile]
        rows.extend(c.execute(q, args).fetchall())
    return sorted(rows, key=lambda r: r[0])


def pairs(db: Any, specialist: str = "") -> List[Dict[str, Any]]:
    if specialist in LABELLED:
        return verdict_pairs(db)
    runs = verified_runs(db)
    with _conn(db) as c:
        if not runs or not _has(c, "llm_transcripts"):
            return []
        rows = _rows_for_runs(c, list(runs), specialist)
    tests = groups(db)
    return [{"id": r[0], "run_id": str(r[1]), "task": tests.get(str(r[1]), ""), "step": r[2], "specialist": str(r[3] or ""), "model": r[4], "messages": r[5],
             "completion": r[6], "verified_by": runs.get(str(r[1]), "")} for r in rows]


def label_of(text: Any) -> str:
    """A verdict's answer: PASS or FAIL as its first word, '' otherwise."""
    m = re.match(r"\s*[*_`\"']*\s*(PASS|FAIL)\b", str(text or ""), re.I)
    return m.group(1).upper() if m else ""


def verdict_pairs(db: Any) -> List[Dict[str, Any]]:
    """The verdict specialist's pairs: each code-decided run's LAST verdict call (the end state the code then checked),
    labelled with the code's answer. Earlier calls of a run judged a state the agent went on to change: left out."""
    known = outcomes(db)
    with _conn(db) as c:
        if not known or not _has(c, "llm_transcripts"):
            return []
        rows = _rows_for_runs(c, list(known), "verdict")
    last: Dict[str, Any] = {}
    for r in rows:
        last[str(r[1])] = r
    out, tests = [], groups(db)
    for rid, r in sorted(last.items(), key=lambda kv: kv[1][0]):
        label = "PASS" if known[rid] else "FAIL"
        out.append({"id": r[0], "run_id": rid, "task": tests.get(rid, ""), "step": r[2], "specialist": "verdict", "model": r[4], "messages": r[5],
                    "completion": label, "teacher_said": label_of(r[6]) or "(other)",
                    "verified_by": "code checks " + ("passed" if known[rid] else "failed")})
    return out


def held_out(group: str) -> bool:
    """A fifth of the groups (`group_of`), by a stable hash: a test's runs are all on one side."""
    return int(hashlib.sha256(str(group).encode("utf-8")).hexdigest()[:8], 16) % 5 == 0


def gate(rows: List[Dict[str, Any]], specialist: str = "") -> Dict[str, Any]:
    need = min_pairs()
    hold = [r for r in rows if held_out(group_of(r))]
    hold_runs = sorted({r["run_id"] for r in hold})
    need_hold = max(1, math.ceil(need * 0.2))
    ok = len(rows) >= need and len(hold) >= need_hold and len(hold_runs) >= 3
    why = "" if ok else (f"has {len(rows)} verified pair(s), needs {need}" if len(rows) < need else
                         f"has {len(hold)} held-out pair(s) from {len(hold_runs)} run(s), needs {need_hold} from 3 runs")
    out = {"ok": ok, "pairs": len(rows), "need": need, "holdout_pairs": len(hold), "holdout_runs": len(hold_runs), "why": why}
    if specialist in LABELLED:   # agreement is measured per answer, so each answer needs enough held-out pairs
        need_each = max(5, math.ceil(need_hold / 4))
        each = {lab: sum(1 for r in hold if r["completion"] == lab) for lab in LABELS}
        short = [f"{each[lab]} held-out {lab}" for lab in LABELS if each[lab] < need_each]
        if ok and short:
            out["ok"], out["why"] = False, f"has {' and '.join(short)} pair(s), needs {need_each} of each (agreement is measured per answer)"
        out.update(classes={lab: sum(1 for r in rows if r["completion"] == lab) for lab in LABELS}, holdout_classes=each,
                   need_each=need_each, teacher_disagreed=sum(1 for r in rows if r.get("teacher_said") != r["completion"]))
    return out


def status(db: Any) -> Dict[str, Any]:
    runs = verified_runs(db)
    with _conn(db) as c:
        captured = c.execute("SELECT COUNT(*) FROM llm_transcripts").fetchone()[0] if _has(c, "llm_transcripts") else 0
    per = {}
    every = pairs(db)
    for s in SPECIALISTS:
        per[s] = gate(pairs(db, s), s) if s in LABELLED else gate([r for r in every if r["specialist"] == s])
    return {"capture": capture_on(), "transcripts": int(captured), "verified_runs": len(runs), "specialists": per,
            "trainer": meta_get(db, "trainer") or {"state": "not_installed"}}


def export(db: Any, out_dir: Path, specialist: str) -> Dict[str, Any]:
    """train.jsonl / holdout.jsonl / manifest.json for one specialist -- only when its gate is open."""
    rows = pairs(db, specialist)
    g = gate(rows, specialist)
    if not g["ok"]:
        return {"ok": False, "gate": g}
    out_dir = Path(out_dir) / specialist
    out_dir.mkdir(parents=True, exist_ok=True)
    sides = {"train": [r for r in rows if not held_out(group_of(r))], "holdout": [r for r in rows if held_out(group_of(r))]}
    digest = hashlib.sha256()
    for side, items in sides.items():
        with open(out_dir / f"{side}.jsonl", "w", encoding="utf-8") as f:
            for r in items:
                line = json.dumps({"messages": json.loads(r["messages"]) + [{"role": "assistant", "content": r["completion"]}],
                                   "run_id": r["run_id"], "verified_by": r["verified_by"], "teacher": r["model"]}, ensure_ascii=False)
                digest.update(line.encode("utf-8"))
                f.write(line + "\n")
    manifest = {"specialist": specialist, "gate": g, "train": len(sides["train"]), "holdout": len(sides["holdout"]),
                "sha256": digest.hexdigest(), "teachers": sorted({str(r["model"]) for r in rows}), "min_agreement": min_agreement(),
                "labels": "the code's answer" if specialist in LABELLED else "the teacher's verified answer"}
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
        # the planner's own key is plan_steps (llm_client); without it every planner answer read as "no decision"
        steps = data.get("plan_steps") or data.get("steps") or data.get("plan") or []
        if isinstance(steps, list) and steps and isinstance(steps[0], dict):
            return str(steps[0].get("tool") or steps[0].get("action") or "").strip().lower()
    return ""


def agreement(holdout: List[Dict[str, Any]], predict: Callable[[List[Dict[str, Any]]], str], specialist: str = "") -> Dict[str, Any]:
    """How often the student picks the verified answer's action (a verdict: its PASS/FAIL) on held-out prompts. For a
    labelled specialist the bar holds on EACH answer: one that always says PASS fails on the FAILs."""
    key = label_of if specialist in LABELLED else action_of
    same = scored = 0
    misses = []
    by: Dict[str, List[int]] = {}
    for ex in holdout:
        msgs = ex["messages"]
        want = key(msgs[-1]["content"]) if msgs and msgs[-1].get("role") == "assistant" else ""
        if not want:
            continue
        got = key(predict(msgs[:-1]))
        scored += 1
        tally = by.setdefault(want, [0, 0])
        tally[1] += 1
        if got == want:
            same += 1
            tally[0] += 1
        elif len(misses) < 5:
            misses.append({"want": want, "got": got or "(none)"})
    rate = (same / scored) if scored else 0.0
    per_class = {k: round(s / n, 4) for k, (s, n) in sorted(by.items())}
    promote = scored > 0 and rate >= min_agreement()
    if specialist in LABELLED:
        promote = promote and set(by) >= set(LABELS) and all(v >= min_agreement() for v in per_class.values())
    return {"scored": scored, "same": same, "agreement": round(rate, 4), "per_class": per_class, "promote": promote, "misses": misses}


# ------------------------------------------------------------------------------------------------ the owner's words
_WORDS_RE = re.compile(r"^\s*(?:how\s+many\s+(?:verified\s+)?training\s+pairs\s+(?:do\s+you\s+have|are\s+there)|"
                       r"(?:what(?:'s|\s+is)\s+the\s+)?(?:distillation|distill|training)\s+status|"
                       r"can\s+you\s+(?:train|distill)\s+(?:a\s+)?specialists?(?:\s+yet)?|specialists?\s+status)\s*[?.!]*\s*$", re.I)


# 11fr SI5: capture is on by default (11fr.1); his words switch it, in .env and in the running service at once
_CAPTURE_RE = re.compile(r"^\s*(?:please\s+)?(?P<verb>turn|switch|stop|start|resume|pause|disable|enable)\s+(?:(?P<pos>on|off)\s+)?"
                         r"(?:the\s+)?(?:llm\s+)?(?:training\s+(?:data\s+)?capture|capturing\s+training\s+data|training\s+capture)"
                         r"(?:\s+(?P<pos2>on|off))?\s*(?:please)?\s*[?.!]*\s*$", re.I)


def parse_capture(goal: str) -> Optional[bool]:
    """True = turn capture on, False = off, None = not this request."""
    m = _CAPTURE_RE.match(str(goal or ""))
    if not m:
        return None
    verb, pos = m.group("verb").lower(), (m.group("pos") or m.group("pos2") or "").lower()
    if verb in ("turn", "switch"):
        return None if not pos else pos == "on"
    return verb in ("start", "resume", "enable")


def set_capture(on: bool) -> Dict[str, Any]:
    """Write the setting into .env (the settings editor's writer) and into this process, so it holds now and after a restart."""
    import env_settings   # lazy: it brings the web framework, which the host-side scripts importing this module do not have
    os.environ["OPENFIST_LLM_TRAINING_CAPTURE"] = "true" if on else "false"
    try:
        out = env_settings.write_env_changes({"OPENFIST_LLM_TRAINING_CAPTURE": "true" if on else "false"})
        return {"ok": True, "saved": True, "applied": out.get("applied") or []}
    except Exception as exc:  # noqa: BLE001 -- no .env visible: it still holds until the next restart
        return {"ok": True, "saved": False, "error": str(getattr(exc, "detail", exc))[:200]}


def compile_distill(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    import trainer_setup   # 11fr SI5: "install the trainer" / "trainer status"
    what = trainer_setup.parse(goal)
    if what:
        return {"workflow": "owner.distill", "evidence": "captured", "terminal": True, "inputs": {"trainer": what},
                "steps": [{"tool": "__distill__", "args": {"trainer": what}}]}
    on = parse_capture(goal)
    if on is not None:
        return {"workflow": "owner.distill", "evidence": "captured", "terminal": True, "inputs": {"capture": on},
                "steps": [{"tool": "__distill__", "args": {"capture": on}}]}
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
        if g["pairs"] or name in ("task_step", "verdict"):
            line = f"- {name}: " + ("READY to train (" + f"{g['pairs']} pairs, {g['holdout_pairs']} held out)" if g["ok"] else g["why"])
            if name in LABELLED:
                cls = g.get("classes") or {}
                line += (f" ({cls.get('PASS', 0)} PASS, {cls.get('FAIL', 0)} FAIL, labelled by the code's checks; the main model's own "
                         f"verdict disagreed with the code on {g.get('teacher_disagreed', 0)})")
            lines.append(line)
    lines.append(f"Nothing trains below the gate; a trained specialist is used only if it agrees with the verified answers "
                 f"{int(min_agreement() * 100)}% of the time on the held-out pairs.")
    if st.get("trainer"):
        import trainer_setup
        lines.append(trainer_setup.line(st["trainer"]))
    return "\n".join(lines)


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or {})
    if args.get("trainer") in ("install", "status"):
        import trainer_setup
        return await trainer_setup.run_step(str(args["trainer"]), getattr(ports, "db_path", ""), ports)
    if isinstance(args.get("capture"), bool):
        on = bool(args["capture"])
        out = set_capture(on)
        where = "saved in .env" if out.get("saved") else f"until the next restart (.env could not be written: {out.get('error')})"
        text = (("Training capture is ON: prompt and answer pairs stay on this machine for distilling small local models; "
                 "unverified ones are dropped after " + str(keep_days()) + " days. Say \"turn off training capture\" to stop.") if on else
                "Training capture is OFF: no new prompt and answer pairs are kept. What is already kept stays until it ages out "
                "(verified pairs stay). Say \"turn on training capture\" to start again.")
        public = {"capture": on, "saved": bool(out.get("saved"))}
        return {"key": "distill", "ok": True, "result": public, "public": public, "summary": f"{text} ({where})"}
    if (meta_get(getattr(ports, "db_path", ""), "trainer") or {}).get("state") == "installing":
        import trainer_setup
        await trainer_setup.refresh(getattr(ports, "db_path", ""), ports)
    st = status(getattr(ports, "db_path", ""))
    public = {"capture": st["capture"], "verified_runs": st["verified_runs"],
              "ready": [n for n, g in st["specialists"].items() if g["ok"]]}
    return {"key": "distill", "ok": True, "result": public, "public": public, "summary": render(st)}
