"""self_loop.py -- 11fr (PLAN 10au SI0 + SI1): OpenFist shows whether it is improving, and tunes itself every night.

The owner, 2026-12-06: "the ability for openfist to recursively optimize and self improve." The parts existed (Phase 8b's
tuning cycle, the bench, the timing of every request) and the loop had never run: no ledger, no .env.selfimprove, and
scripts/nightly.ps1 scheduled by nothing. This module closes it.

SI0, the scoreboard. Per week: the bench's pass rate (the fixed hands-off set, and the held-out set the loop never tunes
on), and per task class the steps, model calls and seconds of his real requests, the share answered with no model call,
and the corrections he made. Read from the records the service already keeps (bench_runs, perf_runs, agent_run_state,
corrections); nothing here asks a model. "how are you improving", the brief, and the Capabilities panel show it.

SI1, the night. A schedule row `improve.nightly` (seeded once at 02:30 his time; "stop the self-improvement schedule"
removes it for good) arms the night. Each scheduler tick then launches scripts/selfimprove/loop.py `cycle` on the host,
detached and windowless, once: the card is not lent to his programs, no bench is running, and the host says he is away.
Not ready by four hours after the arming: the night is skipped and the brief says why. The cycle's last log line is its
result; the tick reads it back, stores it, puts the baseline bench into bench_runs (so the scoreboard and the brief's
reliability line move), and a kept change opens a tray note. Before a new night, a change kept earlier is judged
against his real runs since (self_improve.real_runs_verdict): worse, and that night rolls it back instead.
"undo the last self change" undoes the newest kept change now.

SI4's ship gate rides the same rows (mode `ship`): after the night's cycle, a green self-change branch (self_change.
ship_target) arms one ship row that night; the ticker starts loop.py `ship-change` detached when the card is free and he
is away, under the night's hold and the repo's, and reads its result back the same way (self_change.after_ship).

The judge (self_improve.gate_cycle, the bench, the held-out set) is not the model and is not editable by the loop:
this file and scripts/selfimprove/ are in self_improve.PROTECTED_PATHS.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import sqlite_conn
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import busy_guard
import distill
import gpu_courtesy
import ledger
import model_residency
import model_trial
import night_presence
import reliability
import self_change
import self_improve
import skill_gate
import skill_packs
import prompt_versions

ACTION = "improve.nightly"
WORKFLOW = "self.improve"
DEFAULT_AT = (2, 30)          # his clock; the hands-off bench's "night" is 2 (11ce)
ARMED_HOURS = 4.0             # an armed night that never found the card free and him away is skipped after this
RUN_MAX_MINUTES = 240
ASK_EVERY_S = 300             # presence is asked at most this often while a night waits
LOOP_SCRIPT = "scripts/selfimprove/loop.py"
RESULT_MARK = "=== self-improve result: "
PROBATION_DAYS = 7
_STATE: Dict[str, Any] = {"asked": 0.0, "seeded": False}
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS self_improve_nights (id INTEGER PRIMARY KEY AUTOINCREMENT, armed_at TEXT, started_at TEXT,
       finished_at TEXT, status TEXT, mode TEXT, pid INTEGER, log TEXT, kept INTEGER DEFAULT 0, summary TEXT, note TEXT,
       result_json TEXT)""",
)
_COLS = ("id", "armed_at", "started_at", "finished_at", "status", "mode", "pid", "log", "kept", "summary", "note", "result_json")
GATE_STATES = ("kept", "reverted", "nothing_to_try", "measured")   # the cycle ran to its end while he was away
DONE_STATES = ("kept", "reverted", "nothing_to_try", "measured", "yielded", "failed", "lost", "skipped", "rolled_back", "undone",
               "nothing_to_undo", "refused", "waiting", "dry_run",   # the last three: the ship gate (SI4)
               "current", "switched", "red", "red_head")               # 10bc PU2: the night's Python step
SHIP_AFTER_NIGHT_H = 8.0      # a ship row arms only within this long after the night's cycle finished, one a night
PYTHON_EVERY_H = 20.0         # 10bc PU2: the Python step arms at most once in this long, after the cycle and its ship gate
_PY_NOTES = {"switched": ("note", "OpenFist moved to a newer Python after its tests passed on it"),
             "red": ("note", "A newer Python failed OpenFist's tests and was removed; OpenFist stays where it was"),
             # the proof (pyruntime.prove) found the same tests red on the Python OpenFist runs now: the code's, not the patch's
             "red_head": ("check_failed", "OpenFist's own tests failed on the Python it runs now; the newer Python waits for a fix"),
             "failed": ("check_failed", "OpenFist's Python update could not run")}
# 10bc PU3 part 2: the same step's package update (result["packages"]), its own notes in its own words
_PKG_NOTES = {"updated": ("note", "OpenFist moved its Python packages to newer versions after its tests passed on them"),
              "red": ("note", "Newer Python packages failed OpenFist's tests; OpenFist keeps the ones it has"),
              "red_head": ("check_failed", "OpenFist's own tests failed on the packages it runs now; newer ones wait for a fix"),
              "push_refused": ("check_failed", "A proven package update was not pushed: the pre-push suite refused it"),
              "failed": ("check_failed", "OpenFist's package update could not run")}
# 10bh LU6 (b): the training pass the step ends with (result["training"])
_TRAIN_NOTES = {"trained": ("note", "OpenFist practised on its own results last night"),
                "failed": ("check_failed", "OpenFist's training pass could not run")}


def enabled() -> bool:
    """On by default (11fr.1: autonomous by default); OPENFIST_SELF_IMPROVE=false turns the night off."""
    return os.getenv("OPENFIST_SELF_IMPROVE", "true").strip().lower() not in ("0", "off", "false", "no")


def python_enabled() -> bool:
    """10bc PU2: on by default (11ga: autonomous by default); OPENFIST_PYTHON_UPDATE=false keeps OpenFist's Python as it is."""
    return os.getenv("OPENFIST_PYTHON_UPDATE", "true").strip().lower() not in ("0", "off", "false", "no")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(iso: Any) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(str(iso or "").replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _conn(db: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db), timeout=10)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    return conn


def _table(conn: sqlite3.Connection, name: str) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


# ============================================================================================ SI0: the scoreboard
def week_start(dt: datetime) -> datetime:
    """Monday 00:00 UTC of dt's week."""
    d = dt.astimezone(timezone.utc)
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc) - timedelta(days=d.weekday())


def _median(values: List[float]) -> float:
    v = sorted(values)
    if not v:
        return 0.0
    mid = len(v) // 2
    return v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2.0


def _bench_week(conn: sqlite3.Connection, lo: str, hi: str, heldout: bool) -> Optional[Dict[str, Any]]:
    if not _table(conn, "bench_runs"):
        return None
    op = "=" if heldout else "!="
    row = conn.execute(f"SELECT passed, total, finished_at FROM bench_runs WHERE status='done' AND label {op} 'heldout' "
                       "AND finished_at >= ? AND finished_at < ? ORDER BY id DESC LIMIT 1", (lo, hi)).fetchone()
    return {"passed": int(row[0] or 0), "total": int(row[1] or 0), "at": str(row[2] or "")} if row and row[1] else None


def _runs_week(conn: sqlite3.Connection, lo: str, hi: str) -> List[Dict[str, Any]]:
    if not _table(conn, "perf_runs"):
        return []
    rows = conn.execute("SELECT run_id, route, ok, wall_ms, calls, steps FROM perf_runs WHERE at >= ? AND at < ?", (lo, hi)).fetchall()
    classes: Dict[str, str] = {}
    if rows and _table(conn, "agent_run_state"):
        ids = [str(r[0]) for r in rows]
        try:
            for i in range(0, len(ids), 400):
                chunk = ids[i:i + 400]
                q = ("SELECT CAST(run_id AS TEXT), json_extract(payload, '$.task_class') FROM agent_run_state WHERE CAST(run_id AS TEXT) IN ("
                     + ",".join("?" * len(chunk)) + ")")
                for rid, cls in conn.execute(q, chunk).fetchall():
                    if cls:
                        classes[str(rid)] = str(cls)
        except sqlite3.Error:      # no JSON1 in this SQLite: the route stands in for the class
            classes = {}
    return [{"run_id": str(r[0]), "class": classes.get(str(r[0])) or str(r[1] or "?"), "ok": int(r[2] or 0),
             "seconds": float(r[3] or 0.0) / 1000.0, "calls": int(r[4] or 0), "steps": int(r[5] or 0)} for r in rows]


def scoreboard(db: Any, weeks: int = 4, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Newest week first. Each: {"week", "bench", "heldout", "requests", "answered_well", "no_model_share", "corrections",
    "by_class": {class: {"n", "steps", "calls", "seconds"}}}. Averages are per request; seconds is the median."""
    now = now or _now()
    out: List[Dict[str, Any]] = []
    try:
        conn = _conn(db)
    except sqlite3.Error:
        return out
    with conn:
        for k in range(max(1, int(weeks))):
            start = week_start(now) - timedelta(days=7 * k)
            lo, hi = _iso(start), _iso(start + timedelta(days=7))
            runs = _runs_week(conn, lo, hi)
            by: Dict[str, List[Dict[str, Any]]] = {}
            for r in runs:
                by.setdefault(r["class"], []).append(r)
            corr = (conn.execute("SELECT COUNT(*) FROM corrections WHERE at >= ? AND at < ?", (lo, hi)).fetchone()[0]
                    if _table(conn, "corrections") else 0)
            out.append({
                "week": start.strftime("%Y-%m-%d"),
                "nights": night_week(conn, lo, hi),
                "bench": _bench_week(conn, lo, hi, heldout=False),
                "heldout": _bench_week(conn, lo, hi, heldout=True),
                "requests": len(runs),
                "answered_well": sum(r["ok"] for r in runs),
                "no_model_share": round(sum(1 for r in runs if r["calls"] == 0) / len(runs), 3) if runs else None,
                "corrections": int(corr or 0),
                "by_class": {c: {"n": len(rs), "steps": round(sum(r["steps"] for r in rs) / len(rs), 1),
                                 "calls": round(sum(r["calls"] for r in rs) / len(rs), 1),
                                 "seconds": round(_median([r["seconds"] for r in rs]), 1)}
                             for c, rs in sorted(by.items(), key=lambda kv: -len(kv[1]))},
            })
    return out


def _hard_rate(baseline: Any) -> Optional[Dict[str, int]]:
    """10bk NT1 (5): the hard set's tasks in a night's baseline, both sets, as the night counted them
    (`loop.bench_summary`'s `hard`, by task id: `self_improve.is_hard_task`). A night before NT1 has none."""
    passed = total = 0
    for part in ((baseline or {}).get("fixed"), (baseline or {}).get("heldout")):
        pt = (part or {}).get("hard")
        if isinstance(pt, (list, tuple)) and len(pt) == 2:
            passed, total = passed + int(pt[0] or 0), total + int(pt[1] or 0)
    return {"passed": passed, "total": total} if total else None


def _night_result(row: Dict[str, Any]) -> Dict[str, Any]:
    try:
        res = json.loads(row.get("result_json") or "{}")
    except (TypeError, ValueError):
        res = {}
    return res if isinstance(res, dict) else {}


def night_week(conn: sqlite3.Connection, lo: str, hi: str) -> Dict[str, Any]:
    """10bk NT1 (5), 11gi.2: the week's nights -- how many ran, how many had failures to work on, how many tried a
    change, how many kept one, and the hard set's pass rate on the newest night that ran it. A week that kept nothing
    says so."""
    out: Dict[str, Any] = {"nights": 0, "with_failures": 0, "tried": 0, "kept": 0, "hard": None}
    if not _table(conn, "self_improve_nights"):
        return out
    rows = conn.execute("SELECT status, result_json FROM self_improve_nights WHERE mode='night' AND armed_at >= ? AND armed_at < ? "
                        "ORDER BY id", (lo, hi)).fetchall()
    for status, rj in rows:
        res = _night_result({"result_json": rj})
        base = res.get("baseline") or {}
        out["nights"] += 1
        if any(((base.get(k) or {}).get("failed")) for k in ("fixed", "heldout")):
            out["with_failures"] += 1
        if res.get("proposals") or status in ("kept", "reverted"):
            out["tried"] += 1
        out["kept"] += 1 if status == "kept" else 0
        out["hard"] = _hard_rate(base) or out["hard"]
    return out


def night_line(result: Dict[str, Any]) -> str:
    """10bk NT1 (4), 11gi.4: one line a night in Updates -- what failed, what it tried, what it kept. The bench's runs
    never reach his chat; this line is all of it he sees."""
    state = str(result.get("state") or "")
    if state in ("yielded", "skipped", "failed", "lost"):
        return f"Last night's self-improvement: {state} ({str(result.get('summary') or '')[:140]})"
    base = result.get("baseline") or {}
    failed = [t for k in ("fixed", "heldout") for t in ((base.get(k) or {}).get("failed") or [])]
    total = sum(int((base.get(k) or {}).get("total") or 0) for k in ("fixed", "heldout"))
    hard = _hard_rate(base)
    what = (f"{len(failed)} of {total} tests failed" + (f" ({', '.join(failed[:3])}{', ...' if len(failed) > 3 else ''})" if failed else "")
            if total else "nothing measured")
    what += f"; the hard set {hard['passed']}/{hard['total']}" if hard else ""
    tried = ", ".join(f"{p.get('knob')} {p.get('from')}->{p.get('to')}" for p in (result.get("proposals") or []) if isinstance(p, dict))
    kept = "kept it" if state == "kept" else ("kept nothing" if tried else "")
    return (f"Last night's self-improvement: {what}; " + (f"tried {tried[:160]}, {kept}" if tried else "nothing to try, kept nothing"))[:400]


def _rate(b: Optional[Dict[str, Any]]) -> str:
    return f"{b['passed']}/{b['total']}" if b else "not run"


def training_line(db: Any) -> str:
    """11fr SI5: where distillation stands -- captured pairs, verified runs, and each specialist's gate."""
    try:
        st = distill.status(db)
    except Exception:  # noqa: BLE001 -- no transcripts table yet
        return ""
    gates = st.get("specialists") or {}
    tg = gates.get("task_step") or {}
    ready = [n for n, g in gates.items() if g.get("ok")]
    vg = gates.get("verdict") or {}
    fails = (vg.get("classes") or {}).get("FAIL", 0)
    return (f"Training: capture {'on' if st.get('capture') else 'OFF'}; {st.get('transcripts', 0)} captured pair(s), "
            f"{st.get('verified_runs', 0)} verified run(s); " + (f"ready to train: {', '.join(ready)}." if ready else
            f"task_step {tg.get('pairs', 0)} of {tg.get('need', distill.min_pairs())} verified pairs, verdict {vg.get('pairs', 0)} "
            f"labelled by code ({fails} FAIL) (nothing trains below that)."))


def render_scoreboard(rows: List[Dict[str, Any]], nights: Optional[List[Dict[str, Any]]] = None) -> str:
    """The weekly numbers, oldest week last so the trend reads down the page as it happened."""
    if not rows:
        return "I have no records to score yet."
    lines = ["How I'm improving, week by week (Monday to Sunday, UTC). If these numbers do not move, nothing improved."]
    for w in rows:
        share = "-" if w["no_model_share"] is None else f"{w['no_model_share']:.0%}"
        lines.append(f"- Week of {w['week']}: bench {_rate(w['bench'])}, held-out {_rate(w['heldout'])}; {w['requests']} request(s), "
                     f"{w['answered_well']} answered well, {share} with no model call; {w['corrections']} correction(s).")
        n = w.get("nights") or {}
        if n.get("nights"):
            hard = f"; the hard set {_rate(n['hard'])}" if n.get("hard") else ""
            lines.append(f"    Nights: {n['nights']} ran, {n['with_failures']} had failures to work on, {n['tried']} tried a change, "
                         f"{n['kept']} kept{' (nothing improved on its own this week)' if not n['kept'] else ''}{hard}.")
        for cls, v in list(w["by_class"].items())[:5]:
            lines.append(f"    {cls}: {v['n']} request(s), {v['steps']:g} steps, {v['calls']:g} model calls, {v['seconds']:g} s (median)")
    if nights:
        lines += ["", "Self-tuning nights (newest first):"]
        for n in nights[:5]:
            when = str(n.get("finished_at") or n.get("armed_at") or "")[:16].replace("T", " ")
            lines.append(f"- {when} UTC {n.get('status')}: {str(n.get('summary') or n.get('note') or '')[:220]}")
    lines += ["", "Say \"undo the last self change\" to take back the newest change the loop kept."]
    return "\n".join(lines)


def brief_line(db: Any, now: Optional[datetime] = None) -> str:
    """One line for the brief: this week against last, and the latest night."""
    rows = scoreboard(db, weeks=2, now=now)
    nights = history(db, limit=1)
    if not rows or (not rows[0]["requests"] and not (len(rows) > 1 and rows[1]["requests"]) and not nights):
        return ""
    this, last = rows[0], rows[1] if len(rows) > 1 else None
    parts = []
    if this["no_model_share"] is not None:
        prev = f" (last week {last['no_model_share']:.0%})" if last and last["no_model_share"] is not None else ""
        parts.append(f"{this['no_model_share']:.0%} of this week's {this['requests']} request(s) needed no model call{prev}")
    parts.append(f"{this['corrections']} correction(s) this week")
    line = "Improving: " + "; ".join(parts)
    if nights:
        n = nights[0]
        when = "last night" if (_parse(n.get("finished_at") or n.get("armed_at")) or datetime.min.replace(tzinfo=timezone.utc)) >= (now or _now()) - timedelta(hours=20) else str(n.get("finished_at") or n.get("armed_at") or "")[:10]
        line += f". Self-tuning {when}: {n.get('status')}" + (f" ({str(n.get('summary') or n.get('note') or '')[:160]})" if (n.get("summary") or n.get("note")) else "")
        try:
            skills = skill_gate.brief_part((json.loads(n.get("result_json") or "{}") or {}).get("skills"))   # 11fr SI2
        except (TypeError, ValueError):
            skills = ""
        line += f". {skills}" if skills else ""
    return line + ". (\"how are you improving\")"


# ============================================================================================ SI1: the night
def _rows(db: Any, where: str, params: tuple, limit: int) -> List[Dict[str, Any]]:
    try:
        with _conn(db) as conn:
            rows = conn.execute(f"SELECT {', '.join(_COLS)} FROM self_improve_nights {where} ORDER BY id DESC LIMIT ?", params + (int(limit),)).fetchall()
    except sqlite3.Error:
        return []
    return [dict(zip(_COLS, r)) for r in rows]


def history(db: Any, limit: int = 7) -> List[Dict[str, Any]]:
    return _rows(db, "WHERE status != 'armed' AND status != 'running'", (), limit)


def current(db: Any) -> Optional[Dict[str, Any]]:
    rows = _rows(db, "WHERE status IN ('armed','running')", (), 1)
    return rows[0] if rows else None


def active(db: Any) -> bool:
    try:
        return current(db) is not None
    except Exception:  # noqa: BLE001
        return False


def arm(db: Any, mode: str = "night", now: Optional[datetime] = None) -> Dict[str, Any]:
    """Arm one night (or an asked-for run). An armed or running one already there is returned instead."""
    row = current(db)
    if row:
        return row
    with _conn(db) as conn:
        cur = conn.execute("INSERT INTO self_improve_nights(armed_at, status, mode) VALUES(?, 'armed', ?)", (_iso(now or _now()), mode))
        rid = int(cur.lastrowid)
    return _rows(db, "WHERE id=?", (rid,), 1)[0]


def ship_due(db: Any, now: Optional[datetime] = None) -> bool:
    """11fr SI4: arm the ship gate? Only when nothing is armed or running, a green self-change branch waits (at night on
    his clock), tonight's cycle has finished, and no ship row was armed in the last 12 hours (one attempt a night: a
    yield or a busy repo waits for the next night, so a refusal can never loop)."""
    now = now or _now()
    try:
        if not enabled() or current(db) is not None or self_change.ship_target(db, now) is None or not _night_done(db, now):
            return False
        recent = _rows(db, "WHERE mode='ship' AND armed_at >= ?", (_iso(now - timedelta(hours=self_change.ONE_A_NIGHT_HOURS)),), 1)
        return not recent
    except Exception:  # noqa: BLE001 -- a ship that cannot be judged is not started
        return False


def _night_done(db: Any, now: datetime) -> bool:
    """Tonight's cycle has finished: the newest night row ended within SHIP_AFTER_NIGHT_H."""
    night = _rows(db, "WHERE mode='night' AND finished_at IS NOT NULL AND finished_at != ''", (), 1)
    finished = _parse(night[0]["finished_at"]) if night else None
    return finished is not None and (now - finished).total_seconds() <= SHIP_AFTER_NIGHT_H * 3600


def python_due(db: Any, now: Optional[datetime] = None) -> bool:
    """10bc PU2: arm the night's Python step (scripts/selfimprove/loop.py python)? The night and the step on, nothing
    armed or running, at night on his clock (a self change's hours), tonight's cycle finished, and none armed in the last
    PYTHON_EVERY_H hours (one a night: a yield waits for the next night). The ship gate goes first (tick)."""
    now = now or _now()
    try:
        if not enabled() or not python_enabled() or current(db) is not None:
            return False
        if not self_change.NIGHT_HOURS[0] <= self_change._local_hour(now) < self_change.NIGHT_HOURS[1] or not _night_done(db, now):
            return False
        return not _rows(db, "WHERE mode='python' AND armed_at >= ?", (_iso(now - timedelta(hours=PYTHON_EVERY_H)),), 1)
    except Exception:  # noqa: BLE001 -- a step that cannot be judged is not started
        return False


def python_note(db: Any, state: str, summary: str, notes: Optional[Dict[str, Any]] = None) -> bool:
    """10bc PU2: a switch, a red patch and a step that could not run each get one tray note; current, waiting and a
    yield get none (the history says them). PU3 part 2: the package update's states with `_PKG_NOTES`."""
    said = (_PY_NOTES if notes is None else notes).get(state)
    if not said:
        return False
    ledger.tray_open(db, said[0], said[1], detail=summary, say="how are you improving", source="self")
    return True


def _set(db: Any, rid: int, **fields: Any) -> None:
    if not fields:
        return
    with _conn(db) as conn:
        conn.execute(f"UPDATE self_improve_nights SET {', '.join(k + '=?' for k in fields)} WHERE id=?", tuple(fields.values()) + (int(rid),))


def ensure_schedule(db: Any) -> bool:
    """Seed the nightly row once per database. A row that exists, even one he turned off, is never touched again."""
    if _STATE["seeded"] or not enabled():
        return False
    _STATE["seeded"] = True
    import scheduler   # lazy: scheduler imports this module
    try:
        with sqlite_conn.connect(str(db), timeout=10) as conn:
            if _table(conn, "schedules") and conn.execute("SELECT 1 FROM schedules WHERE action=?", (ACTION,)).fetchone():
                return False
        scheduler.add_schedule(db, ACTION, "daily", DEFAULT_AT[0], DEFAULT_AT[1], scheduler.configured_timezone()[1])
        return True
    except Exception:  # noqa: BLE001 -- a seed that fails is tried again at the next start
        _STATE["seeded"] = False
        return False


def _inner(res: Any) -> Dict[str, Any]:
    return reliability._inner(res)


def probation(db: Any, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """The newest kept change still in effect, judged against his real runs before and since (self_improve's rule)."""
    latest = _rows(db, "WHERE status IN ('kept','rolled_back','undone')", (), 1)
    if not latest or latest[0]["status"] != "kept":
        return None
    kept_at = _parse(latest[0]["finished_at"])
    if kept_at is None:
        return None
    now = now or _now()
    try:
        with sqlite_conn.connect(str(db), timeout=10) as conn:
            if not _table(conn, "perf_runs"):
                return None
            before = [{"ok": r[0]} for r in conn.execute("SELECT ok FROM perf_runs WHERE at >= ? AND at < ?",
                                                         (_iso(kept_at - timedelta(days=PROBATION_DAYS)), _iso(kept_at))).fetchall()]
            after = [{"ok": r[0]} for r in conn.execute("SELECT ok FROM perf_runs WHERE at >= ? AND at < ?", (_iso(kept_at), _iso(now))).fetchall()]
    except sqlite3.Error:
        return None
    verdict = self_improve.real_runs_verdict(before, after)
    verdict["night"] = latest[0]["id"]
    return verdict


def _safe_reason(text: str) -> str:
    """A reason on a command line: letters, digits, spaces and a little punctuation, never a quote or a path."""
    return re.sub(r"[^A-Za-z0-9 .,:%()-]", "", str(text or ""))[:160].strip()


def loop_command(mode: str, rollback_reason: str = "", dry_run: bool = False) -> str:
    """One line that is the same in PowerShell and bash (reliability.bench_command's rule)."""
    cmd = self_improve.host_python(f"{LOOP_SCRIPT} " + {"undo": "undo", "python": "python"}.get(mode, "cycle"))   # PU2: python
    if mode == "undo":
        cmd += " --reason 'the owner asked'"
    elif rollback_reason:
        cmd += f" --rollback-reason '{_safe_reason(rollback_reason)}'"
    if mode in ("asked", "dry"):          # started on request, never by the night: he asked for it, so it does not yield
        cmd += " --no-yield"
    if dry_run:
        cmd += " --dry-run"
    return cmd


async def _not_ready(db: Any, ports: Any, mode: str, now: datetime) -> str:
    """'' when the night may start; else why not, in his words."""
    lent = model_residency.lent_to()
    if lent:
        return f"the card is lent to {lent}"
    if reliability.running_run(db):
        return "a bench is running"
    try:   # 11fz NG1: his other sessions' jobs (and the `$t = 0` chains waiting on them) come first
        listing = _inner(await ports.execute_tool(tool="job_list", args={"running_only": True, "limit": 200}, timeout_seconds=20))
    except Exception:  # noqa: BLE001
        return "the host could not list its jobs"
    busy = busy_guard.why_busy(listing)
    if busy:
        return busy
    game = await gpu_courtesy.why_playing_now(db, ports)   # 10bd GW3: his games come first, in every mode
    if game:
        return game
    if mode not in ("night", "ship", "python"):   # the ship gate restarts the service too; the Python step (PU2) runs
        return ""                                 # the whole suite: only while he is away
    if now.timestamp() - float(_STATE["asked"]) < ASK_EVERY_S:
        return "waiting to ask whether you are away"
    _STATE["asked"] = now.timestamp()
    try:
        presence = await ports.execute_tool(tool="owner_presence", args={}, timeout_seconds=20)
    except Exception:  # noqa: BLE001
        return "the host could not say whether you are away"
    if not night_presence.is_away(presence):
        return "you are at the PC (or playing)"
    return ""


_START_FAILED = {"night": "The self-improvement night could not start", "python": "The night's Python step could not start",
                 "ship": "The night's ship gate could not start"}


async def launch(db: Any, ports: Any, row: Dict[str, Any], *, rollback_reason: str = "", dry_run: bool = False,
                 now: Optional[datetime] = None) -> Dict[str, Any]:
    mode = str(row.get("mode") or "night")
    label, holds = busy_guard.NIGHT_LABEL, [busy_guard.NIGHT_HOLD]
    if mode == "ship":                    # 11fr SI4: the ship gate for the oldest green self-change branch
        req = self_change.ship_target(db, now or _now())
        if req is None:
            _set(db, row["id"], status="skipped", finished_at=_iso(now or _now()), summary="nothing to ship (no green self-change branch at night)")
            return {"ok": True, "state": "skipped", "summary": "Nothing to ship."}
        cmd, label, holds = self_change.ship_command(req), self_change.SHIP_LABEL, holds + self_change.ship_holds(db)
    else:
        cmd = loop_command(mode, rollback_reason, dry_run)
    try:
        res = await ports.execute_tool(tool="job_start", args={"script": cmd, "language": "auto", "label": label,
                                                               "holds": holds, "on_busy": "refuse"},
                                       timeout_seconds=60)   # 11fz NG1: its own named hold, so other sessions see the night
    except Exception as exc:  # noqa: BLE001
        res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
    r = _inner(res)
    if not bool(r.get("ok", False)) or not r.get("detached"):
        err = str(r.get("error") or r.get("detail") or "the host did not start it")[:200]
        _set(db, row["id"], status="failed", finished_at=_iso(now or _now()), summary=f"could not start: {err}")
        ledger.record(db, source="self", action="self.cycle", target=mode, ok=False, summary=f"could not start: {err}")
        if mode in _START_FAILED:   # 10be NA1: two nights failed to start and nobody heard (asked runs answer in his chat)
            ledger.tray_open(db, "check_failed", _START_FAILED[mode], detail=f"could not start: {err}", say="how are you improving", source="self")
        return {"ok": False, "state": "failed", "summary": f"Could not start the self-improvement cycle: {err}"}
    _set(db, row["id"], status="running", started_at=_iso(now or _now()), pid=int(reliability._int(r.get("pid")) or 0),
         log=str(r.get("log") or ""), note=("rolling back: " + rollback_reason[:200]) if rollback_reason else "")
    ledger.record(db, source="self", action="self.cycle", target=mode, ok=True, summary=f"started: {cmd}", detail={"log": r.get("log")})
    return {"ok": True, "state": "running", "summary": "Started the self-improvement cycle on the host (windowless)."}


def parse_result(text: str) -> Optional[Dict[str, Any]]:
    for line in reversed(str(text or "").splitlines()):
        if line.startswith(RESULT_MARK):
            try:
                return json.loads(line[len(RESULT_MARK):])
            except ValueError:
                return None
    return None


def _store_bench(db: Any, label: str, summary: Optional[Dict[str, Any]], at: str) -> None:
    if not summary or not summary.get("total"):
        return
    with reliability._conn(db) as conn:
        conn.execute("INSERT INTO bench_runs(started_at, finished_at, status, label, full, pid, log, passed, total, per_class_json, failed_json, "
                     "wall_s, note) VALUES(?,?,'done',?,0,0,'',?,?,?,?,?,?)",
                     (at, at, label, int(summary.get("passed") or 0), int(summary.get("total") or 0), json.dumps(summary.get("per_class") or {}),
                      json.dumps(summary.get("failed") or []), float(summary.get("wall_s") or 0.0), "self-improvement night"))


async def collect(db: Any, ports: Any, row: Dict[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or _now()
    text = ""
    if row.get("log"):
        try:
            res = await ports.execute_tool(tool="file_fetch", args={"path": row["log"]}, timeout_seconds=30)
            b64 = _inner(res).get("content_base64")
            text = base64.b64decode(b64).decode("utf-8", "replace") if b64 else ""
        except Exception:  # noqa: BLE001 -- unreadable is "still running" until the deadline
            text = ""
    result = parse_result(text)
    started = _parse(row.get("started_at")) or now
    if result is None:
        if (now - started).total_seconds() / 60.0 <= RUN_MAX_MINUTES:
            return {"ok": True, "state": "running"}
        note = f"no result after {int((now - started).total_seconds() // 60)} min"
        _set(db, row["id"], status="lost", finished_at=_iso(now), summary=note)
        ledger.tray_open(db, "check_failed", "The self-improvement night never reported back", detail=note, say="how are you improving", source="self")
        return {"ok": False, "state": "lost"}
    state = str(result.get("state") or "failed")
    state = state if state in DONE_STATES else "failed"
    summary = str(result.get("summary") or "")[:400]
    mode = str(row.get("mode") or "night")
    if state in GATE_STATES and mode in ("night", "asked", "dry"):   # 11fr SI2: a night that ran to its end checks the skill drafts
        try:
            result["skills"] = await skill_gate.gate(db, dry_run=mode == "dry", now=now)
        except Exception as exc:  # noqa: BLE001 -- the gate never costs the night its result
            result["skills"] = {"on": [], "off": [], "error": str(exc)[:200]}
    if state in GATE_STATES and mode in ("night", "asked"):   # 11fr SI4: failures no setting answers become change requests
        try:
            result["self_change"] = await self_change.after_night(db, ports, result.get("unanswered") or [], build=mode == "night", now=now)
        except Exception as exc:  # noqa: BLE001 -- never costs the night its result
            result["self_change"] = {"error": str(exc)[:200]}
    try:   # 11fr SI4: the ship gate's result moves its request; an undone code change is reverted
        if mode == "ship":
            result["self_change"] = self_change.after_ship(db, result, now=now)
        elif state in ("undone", "rolled_back"):
            self_change.after_undo(db, result)
    except Exception as exc:  # noqa: BLE001 -- never costs the run its result
        result["self_change"] = {"error": str(exc)[:200]}
    host_egress(ports, result)   # 10bc PU2b: what the step downloaded on the host, in the service's egress log too
    _set(db, row["id"], status=state, finished_at=_iso(now), kept=1 if state == "kept" else 0, summary=summary,
         result_json=json.dumps(result)[:20000])
    base = result.get("baseline") or {}
    _store_bench(db, "nightly", base.get("fixed"), _iso(now))
    _store_bench(db, "heldout", base.get("heldout"), _iso(now))
    distill.record_outcomes(db, (result.get("outcomes") or [])[:400], "bench", note="night bench")   # 11fr SI5: the supply
    ledger.record(db, source="self", action="self.cycle", target=str(row.get("mode") or "night"), ok=state != "failed",
                  summary=f"{state}: {summary}"[:300], detail={"cycle": result.get("cycle")})
    if mode == "night":
        model_note(db, result.get("model"))   # 11fr SI5: a newer model the night could not bench without his download
        housekeeping_note(db, result.get("housekeeping"))   # 10bl HK1/HK2: what it cleaned, whatever the night's outcome
    switched = bool((result.get("model") or {}).get("try"))
    held = model_trial.awaiting_text(result) if state == "reverted" else None   # 10bd GW4: a winner waits for his OK
    if mode == "ship":
        pass                              # after_ship opened its own note, in its own words
    elif mode == "python":                # 10bc PU2: its own notes, in its own words
        python_note(db, state, summary)
        pk = result.get("packages") if isinstance(result.get("packages"), dict) else {}
        if pk:                            # 10bc PU3 part 2: the package update the same step ran
            python_note(db, str(pk.get("state") or ""), str(pk.get("summary") or "")[:400], _PKG_NOTES)
        tr = result.get("training") if isinstance(result.get("training"), dict) else {}
        if tr:                            # 10bh LU6 (b): the training pass the same step ended with
            python_note(db, str(tr.get("state") or ""), str(tr.get("summary") or "")[:400], _TRAIN_NOTES)
    elif state == "kept":
        ledger.tray_open(db, "note", "I switched my main model after a bench night" if switched else "I tuned myself last night and kept the change",
                         detail=summary, say="how are you improving", source="self")
    elif state in ("rolled_back", "undone"):
        ledger.tray_open(db, "note", "I took back a self change", detail=summary, say="how are you improving", source="self")
    elif held:
        ledger.tray_open(db, "note", held[0], detail=held[1], say="how are you improving", source="self")
    elif state == "failed":
        ledger.tray_open(db, "check_failed", "The self-improvement night failed", detail=summary, say="how are you improving", source="self")
    elif mode == "night":                 # 10bk NT1 (4): every other night is one line in Updates, never his chat
        ledger.tray_open(db, "note", night_line(result)[:200], detail=night_line(result), say="how are you improving", source="self")
    return {"ok": state != "failed", "state": state, "summary": summary}


def housekeeping_note(db: Any, done: Any) -> bool:
    """10bl HK1/HK2 (11gj): one Updates line for what the night cleaned up; a pass with nothing to say gets none."""
    text = str(done.get("summary") or "").strip() if isinstance(done, dict) and not done.get("dry_run") else ""
    if not text:
        return False
    ledger.record(db, source="self", action="self.housekeeping", target="host", ok=True, summary=text[:300])
    ledger.tray_open(db, "note", ("I cleaned up after myself: " + text)[:200], detail=text, source="self")
    return True


def host_egress(ports: Any, result: Dict[str, Any]) -> int:
    """10bc PU2b: a night step that downloads on the host writes its own egress lines there (pyruntime's
    .openfist-python/egress.jsonl) and reports them in its result's `egress`; every one goes into the service's egress log
    too, whatever the mode, so one view (/api/mcp/egress, the brief) shows every outbound call. Never raises."""
    rec = getattr(ports, "record_egress", None)
    lines = result.get("egress") if isinstance(result, dict) else None
    if rec is None or not isinstance(lines, list):
        return 0
    n = 0
    for line in lines[:50]:
        if not isinstance(line, dict) or not str(line.get("host") or "").strip():
            continue
        host = str(line["host"]).strip()[:200]
        when = _parse(line.get("at"))
        try:
            rec(server=host, tool=str(line.get("tool") or "host")[:60], url=f"https://{host}/", allowed=True,
                classification="internet", bytes=0, received=0, reason=str(line.get("reason") or "")[:300],
                opt_in=str(line.get("opt_in") or "")[:60], source="host", **({"at": when.timestamp()} if when else {}))
            n += 1
        except Exception:  # noqa: BLE001 -- the log must not break the result it records
            pass
    return n


def model_note(db: Any, plan: Any) -> bool:
    """11fr SI5: once per model, a tray note that a newer model in the catalog waits for his download (the night never
    pulls one). The ledger line `self.model` is the once."""
    said = model_trial.tray_text(plan) if isinstance(plan, dict) else None
    if not said:
        return False
    tag, title, detail = said
    try:
        with _conn(db) as c:
            seen = _table(c, "ledger") and c.execute("SELECT 1 FROM ledger WHERE action='self.model' AND target=? LIMIT 1", (tag,)).fetchone()
    except sqlite3.Error:
        seen = False
    if seen:
        return False
    ledger.record(db, source="self", action="self.model", target=tag, ok=True, summary=detail[:300])
    ledger.tray_open(db, "note", title, detail=detail, source="self")
    return True


async def tick(db: Any, ports: Any, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """One scheduler tick: launch an armed night when it may start, or read back a running one."""
    now = now or _now()
    row = current(db)
    if not row:
        # 11fr SI4: a green self-change branch arms the ship gate after the night; 10bc PU2: then the Python step
        mode = "ship" if ship_due(db, now) else "python" if python_due(db, now) else ""
        if not mode:
            return None
        row = arm(db, mode=mode, now=now)
    if row["status"] == "running":
        return await collect(db, ports, row, now)
    armed = _parse(row.get("armed_at")) or now
    mode = str(row.get("mode") or "night")
    if (now - armed).total_seconds() > ARMED_HOURS * 3600:
        _set(db, row["id"], status="skipped", finished_at=_iso(now), summary=f"never started: {row.get('note') or 'not ready'}")
        return {"ok": True, "state": "skipped"}
    why = await _not_ready(db, ports, mode, now)
    if why:
        if why != str(row.get("note") or "") and not why.startswith("waiting to ask"):
            _set(db, row["id"], note=why)
        return {"ok": True, "state": "waiting", "why": why}
    rollback = ""
    if mode == "night":
        p = probation(db, now)
        if p and p.get("verdict") == "roll_back":
            rollback = str(p.get("reason") or "real runs got worse")
    return await launch(db, ports, row, rollback_reason=rollback, dry_run=(mode == "dry"), now=now)


async def improve_scheduled(ports: Any, event: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The registered action: arm tonight's cycle. The ticker starts it once the card is free and he is away."""
    db = getattr(ports, "db_path", "") or ""
    if not db:
        return {"ok": False, "summary": "No memory database is configured."}
    if not enabled():
        return {"ok": True, "summary": "Self-improvement is off (OPENFIST_SELF_IMPROVE=false)."}
    row = arm(db)
    out = await tick(db, ports) or {}
    if out.get("state") == "running" or row.get("status") == "running":
        return {"ok": True, "summary": "Self-improvement night started."}
    return {"ok": True, "summary": "Self-improvement night armed; it starts when the card is free and you are away"
                                   + (f" (now: {out.get('why')})" if out.get("why") else "") + "."}


# ============================================================================================ asking
_REPORT_RE = re.compile(r"\bhow are you improving\b|\bare you (?:getting better|improving)\b|\b(?:self[- ]?improvement|improvement) "
                        r"(?:scoreboard|report|numbers|status|ledger)\b|\bwhat have you (?:tuned|changed about yourself)\b|"
                        r"\b(?:your|the) scoreboard\b|\bself[- ]tuning (?:report|status|ledger)\b", re.I)
_UNDO_RE = re.compile(r"\b(?:undo|roll ?back|revert|take back) (?:the |your )?(?:last|latest|newest) self[- ](?:change|improvement|tuning change)\b", re.I)
_RUN_RE = re.compile(r"\b(?:run|start|do|kick off) (?:a |the |your )?self[- ]?improvement (?:cycle|night|loop|run)\b|\b(?:improve|tune) yourself now\b", re.I)
_SKILL_RE = skill_packs.SKILL_SWITCH_RE   # 11fr SI2: one pattern; the skill lanes step aside for it
_CHANGE_RE = re.compile(r"\b(?:run|start|do|try) (?:a |the |your )?self[- ]?change\b|\bself[- ]?change (?:dry[- ]?run|status|requests?)\b",
                        re.I)   # 11fr SI4
_OFF_RE = re.compile(r"\b(?:turn off|stop|disable|pause) (?:the )?(?:nightly )?self[- ]?improvement\b|\bstop improving yourself\b", re.I)
_QUEUE_RE = re.compile(r"\bwhat (?:did|has|have) (?:the queue|you) (?:build|built|ship|shipped|done)\b|\bqueue (?:report|runs?)\b|"
                       r"\bwhat(?: is|'s) the queue (?:doing|working on|building)\b", re.I)   # 10bf QR2


def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip().rstrip("?!.")
    if not text or len(text) > 200:
        return None
    m = skill_packs.about_a_skill(text)
    if m:   # 11fr SI2: his word on a skill the night switched on (or one he wants on)
        return {"action": "skill", "name": m.group("name").strip(), "on": m.group("verb").lower() in ("turn on", "switch on", "enable")}
    if _UNDO_RE.search(text):
        return {"action": "undo"}
    if _CHANGE_RE.search(text):   # 11fr SI4: the self change's dry run (a real one starts only at night, from the night)
        dry = bool(re.search(r"\bdry[- ]?run\b|\bchange nothing\b|\bwithout changing\b", text, re.I))
        return {"action": "change", "dry": dry or not re.search(r"\b(?:run|start|do|try)\b", text, re.I)}
    if _OFF_RE.search(text) and not re.search(r"\b(every|each|nightly at|at \d)\b", text, re.I):
        return {"action": "off"}
    if _RUN_RE.search(text):
        return {"action": "run", "dry": bool(re.search(r"\bdry[- ]?run\b|\bchange nothing\b|\bwithout changing\b", text, re.I))}
    if _REPORT_RE.search(text):
        return {"action": "report"}
    if _QUEUE_RE.search(text) and not re.search(r"\b(?:start|run|stop|kick off)\b", text, re.I):
        return {"action": "queue"}
    return None


def compile_self_loop(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    if parsed["action"] in ("undo", "run") and "run_script" not in {str(t).lower() for t in (host_tools_set or set())}:
        parsed = {"action": "unavailable", "wanted": parsed["action"]}
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed, "steps": [{"tool": "__self_loop__", "args": parsed}]}


def _out(ok: bool, result: Dict[str, Any], summary: str) -> Dict[str, Any]:
    return {"key": "self_loop", "ok": ok, "result": result, "public": result, "summary": summary}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    what = str(args.get("action") or "report")
    if not db:
        return _out(False, {}, "No memory database is configured.")
    if what == "unavailable":
        return _out(False, {"unavailable": "run_script"}, "I can't do that on this host: the 'run_script' tool isn't enabled for the service.")
    if what == "queue":   # 10bf QR2: from the runs' own reports, no model call
        import queue_notes   # noqa: PLC0415
        return _out(True, {}, queue_notes.answer(db) or "No queue run has reported yet: " + queue_notes.NO_REPORT + ".")
    if what == "skill":
        return _out(*skill_switch(db, str(args.get("name") or ""), bool(args.get("on"))))
    if what == "change":   # 11fr SI4: by his word too, every guard applies (a real build only at night)
        out = await self_change.start(db, ports, _now(), dry_run=bool(args.get("dry", True)))
        text = self_change.render_dry_run(out) if args.get("dry", True) else f"Self change: {out.get('summary')}."
        return _out(out.get("state") != "failed", {"state": out.get("state")}, text + "\n\n" + self_change.report_line(db))
    if what == "off":
        import scheduler   # lazy: scheduler imports this module
        removed = scheduler.remove_schedule(db, ACTION)
        return _out(True, {"removed": removed}, ("OK, no more self-improvement nights. " if removed else "No self-improvement night was scheduled. ")
                    + "Say \"improve yourself every night at 2:30\" to bring it back.")
    if what in ("undo", "run"):
        if current(db):
            return _out(False, {"busy": True}, "A self-improvement run is already going; ask \"how are you improving\" for its result.")
        row = arm(db, mode="undo" if what == "undo" else ("dry" if args.get("dry") else "asked"))
        why = await _not_ready(db, ports, str(row["mode"]), _now())
        if why:
            _set(db, row["id"], status="skipped", finished_at=_iso(_now()), summary=f"not started: {why}")
            return _out(False, {"started": False, "why": why}, f"Not now: {why}. Ask again once the card is free.")
        out = await launch(db, ports, row, dry_run=bool(args.get("dry")))
        tail = (" It changes nothing (a dry run)." if args.get("dry") else
                " It undoes the newest change the loop kept and restarts the service on what is left." if what == "undo" else
                " The service restarts while it tries a change; the result lands in the brief.")
        return _out(bool(out.get("ok")), {"started": bool(out.get("ok"))}, str(out.get("summary") or "") + (tail if out.get("ok") else ""))
    text = render_scoreboard(scoreboard(db), history(db, limit=5))
    training = training_line(db)
    prompts = "Prompts in force: " + ", ".join(f"{role} v{v}" for role, v in prompt_versions.in_force().items()) + " (11fr SI3: 1 is the prompt as shipped)."
    changes = self_change.report_line(db)   # 11fr SI4
    return _out(True, {"weeks": 4}, text + ("\n\n" + training if training else "") + "\n\n" + prompts + ("\n" + changes if changes else ""))


def skill_switch(db: Any, said: str, on: bool) -> tuple:
    """11fr SI2: "turn off the skill <name>" -- his word, kept in the drafts' state file, outranks every later night."""
    p = skill_gate.ports() or {}
    directory = p.get("draft_dir") or ""
    name = skill_gate.name_for(directory, said) if directory else ""
    if not name:
        known = [r["name"] for r in skill_gate.list_drafts(directory) if r.get("enabled")] if directory else []
        listed = (" The skills I learned that are on: " + ", ".join(n.replace("_", " ") for n in known[:8]) + ".") if known else ""
        return False, {"found": False}, f"I have no learned skill called \"{said}\".{listed}"
    skill_gate.set_enabled(directory, name, on)
    if callable(p.get("reload")):
        p["reload"]()
    ledger.record(db, source="owner", action="skill.switch", target=name, ok=True, summary=("on" if on else "off") + " by his word")
    words = name.replace("_", " ")
    return True, {"name": name, "enabled": on}, (f"The skill {words} is on." if on else
                                                 f"The skill {words} is off, and stays off: no night turns it back on. Say \"turn on the skill {words}\" to bring it back.")


# ============================================================================================ the Capabilities panel
_DB_FN: Any = None


async def api_improvement() -> Dict[str, Any]:
    db = _DB_FN() if _DB_FN else ""
    return {"enabled": enabled(), "weeks": scoreboard(db) if db else [], "nights": history(db, limit=7) if db else [],
            "current": current(db) if db else None, "training": training_line(db) if db else ""}


def register_routes(app: Any, db_fn: Any) -> None:
    """One call from the service: GET /api/improvement (behind the login, as every /api route)."""
    global _DB_FN
    _DB_FN = db_fn
    app.add_api_route("/api/improvement", api_improvement, methods=["GET"])
