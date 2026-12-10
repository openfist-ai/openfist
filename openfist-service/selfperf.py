"""selfperf.py -- 11dz: OpenFist measures every request it answers, finds what costs the time, and tracks whether its
fixes worked (PLAN 10ak).

The owner, 2026-10-30: "I want openfist to be able to analyze request inputs for performance where it learns how to self
improve." Until now the numbers existed (2,577 model calls in llm_calls, the spans of every run) but nothing read them
except a person: the 11db finding that 95 % of a run's model time was LOADING was found by hand, and so was the
4.2 k-token task step that spent 42 % of its time reading its own prompt. So:
  * every finished run leaves one row in `perf_runs`: the request's shape (its words with the specifics taken out),
    the route that answered it (a compiled workflow / a skill / a learned replay / the planner / chat), wall time, and
    where the time went -- model loads, reading the prompt, writing the answer, tools, the rest;
  * a review (asked, or each night on "review your performance every night") applies fixed rules -- the cost is in
    the code, the model is not asked to judge itself -- and keeps each finding with the number it had when first seen
    and the number now, so a fix shows up as a trend ("model loads: 26 % -> 3 % of model time since Oct 02");
  * "how fast are you" / "what slows you down" / "how have you improved" read it.
It changes nothing on its own: a finding says what to do and what it would save; the owner's word applies it.
"""
from __future__ import annotations

import json
import re
import sqlite3
import sqlite_conn
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import ledger

WORKFLOW = "perf.report"
KEEP_DAYS = 120
LLM_NAMES = {"ollama_chat", "ollama_generate", "openai_chat", "anthropic_chat", "google_chat", "provider_chat", "provider_generate"}
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS perf_runs (run_id TEXT PRIMARY KEY, at TEXT NOT NULL, shape TEXT, route TEXT, status TEXT,
       ok INTEGER, wall_ms REAL, llm_ms REAL, load_ms REAL, prefill_ms REAL, decode_ms REAL, tool_ms REAL, calls INTEGER,
       prompt_tokens INTEGER, tools INTEGER, steps INTEGER)""",
    "CREATE INDEX IF NOT EXISTS perf_runs_at ON perf_runs(at)",
    """CREATE TABLE IF NOT EXISTS perf_findings (key TEXT PRIMARY KEY, title TEXT, first_seen TEXT, last_seen TEXT,
       metric_first REAL, metric_now REAL, unit TEXT, advice TEXT, status TEXT DEFAULT 'open')""",
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _conn(db: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db), timeout=10)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    return conn


# ============================================================================================ one run
def shape_of(goal: str) -> str:
    """The request with its specifics taken out, so the same kind of request groups together:
    'copy "a.txt" to D:\\x' and 'copy "b.txt" to D:\\y' are both 'copy <text> to <path>'."""
    t = str(goal or "").lower().strip()
    t = re.sub(r"https?://\S+", "<url>", t)
    t = re.sub(r"[a-z]:\\[^\s\"']*|(?<!\w)/[\w.\-/]{3,}", "<path>", t)
    t = re.sub(r"\"[^\"]*\"|'[^']*'|“[^”]*”", "<text>", t)
    t = re.sub(r"\b\d+(?:[.:]\d+)*\b", "<n>", t)
    t = re.sub(r"[^\w<>\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()[:120]


def route_of(trace: List[Dict[str, Any]], spans: List[Dict[str, Any]]) -> str:
    """Which rung answered: a compiled workflow or skill pack (fast_path:<name>), a learned replay, the planner, chat."""
    for item in trace or []:
        reason = str((item or {}).get("reason") or "")
        if reason.startswith("fast_path:"):
            return reason.split(":", 1)[1] or "fast_path"
        action = str((item or {}).get("action") or "")
        if action.startswith(("learned_skill", "replay")):
            return "learned"
    phases = {str(((s.get("metadata") or {}).get("call_profile")) or s.get("phase") or "") for s in spans if s.get("name") in LLM_NAMES}
    if phases & {"planner", "semantic_planning", "agent_step", "step"}:
        return "planner"
    if phases:
        return "chat"
    return "direct"


def _meta(s: Dict[str, Any], k: str) -> float:
    v = (s.get("metadata") or {}).get(k)
    return float(v) if isinstance(v, (int, float)) else 0.0


def _ts(s: Dict[str, Any]) -> Optional[float]:
    try:
        return datetime.fromisoformat(str(s.get("timestamp")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def summarize(goal: str, status: str, trace: List[Dict[str, Any]], spans: List[Dict[str, Any]]) -> Dict[str, Any]:
    llm = [s for s in spans if s.get("name") in LLM_NAMES]
    other = [s for s in spans if s.get("name") not in LLM_NAMES and "tool" in str(s.get("name") or "")]
    ends = [(_ts(s), float(s.get("duration_ms") or 0)) for s in spans]
    ends = [(t, d) for t, d in ends if t is not None]
    wall = (max(t for t, _ in ends) - min(t - d / 1000.0 for t, d in ends)) * 1000.0 if ends else 0.0
    failed = any(isinstance(i, dict) and isinstance(i.get("tool_result"), dict) and i["tool_result"].get("ok") is False for i in trace or [])
    return {"shape": shape_of(goal), "route": route_of(trace, spans), "status": str(status or ""),
            "ok": 1 if str(status) == "completed" and not failed else 0, "wall_ms": round(wall, 1),
            "llm_ms": round(sum(float(s.get("duration_ms") or 0) for s in llm), 1), "load_ms": round(sum(_meta(s, "load_ms") for s in llm), 1),
            "prefill_ms": round(sum(_meta(s, "prefill_ms") for s in llm), 1), "decode_ms": round(sum(_meta(s, "decode_ms") for s in llm), 1),
            "tool_ms": round(sum(float(s.get("duration_ms") or 0) for s in other), 1), "calls": len(llm),
            "prompt_tokens": int(sum(_meta(s, "prompt_tokens") for s in llm)),
            "tools": sum(1 for i in trace or [] if isinstance(i, dict) and i.get("action") == "run_tool"), "steps": len(trace or [])}


def record_run(db: Any, run_id: Any, goal: str, status: str, trace: List[Dict[str, Any]], spans: List[Dict[str, Any]],
               now: Optional[datetime] = None) -> None:
    """Called once when a run finishes. Never raises: the request path must not notice it."""
    try:
        row = summarize(goal, status, trace, spans)
        with _conn(db) as conn:
            conn.execute("INSERT OR REPLACE INTO perf_runs(run_id, at, shape, route, status, ok, wall_ms, llm_ms, load_ms, prefill_ms, "
                         "decode_ms, tool_ms, calls, prompt_tokens, tools, steps) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (str(run_id), _iso(now or _now()), row["shape"], row["route"], row["status"], row["ok"], row["wall_ms"],
                          row["llm_ms"], row["load_ms"], row["prefill_ms"], row["decode_ms"], row["tool_ms"], row["calls"],
                          row["prompt_tokens"], row["tools"], row["steps"]))
            conn.execute("DELETE FROM perf_runs WHERE at < ?", (_iso((now or _now()) - timedelta(days=KEEP_DAYS)),))
    except Exception:  # noqa: BLE001
        pass


# ============================================================================================ the review
def _pct(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    return v[min(len(v) - 1, int(round(p * (len(v) - 1))))]


def _rows(db: Any, since: str) -> List[Dict[str, Any]]:
    cols = ("run_id", "at", "shape", "route", "status", "ok", "wall_ms", "llm_ms", "load_ms", "prefill_ms", "decode_ms", "tool_ms",
            "calls", "prompt_tokens", "tools", "steps")
    with _conn(db) as conn:
        return [dict(zip(cols, r)) for r in conn.execute(f"SELECT {', '.join(cols)} FROM perf_runs WHERE at >= ? ORDER BY at", (since,)).fetchall()]


def _calls(db: Any, since_sql: str) -> List[Tuple[Any, ...]]:
    """The model-call telemetry (11db) by call kind: (phase, model, n, avg ms, avg load, avg prefill, avg decode, avg prompt tokens)."""
    try:
        with sqlite_conn.connect(str(db), timeout=10) as conn:
            return conn.execute("SELECT coalesce(phase, '?'), coalesce(model, '?'), count(*), avg(duration_ms), avg(coalesce(load_ms, 0)), "
                                "avg(coalesce(prefill_ms, 0)), avg(coalesce(decode_ms, 0)), avg(coalesce(prompt_tokens, 0)) FROM llm_calls "
                                "WHERE created_at >= ? GROUP BY 1, 2 ORDER BY count(*) DESC", (since_sql,)).fetchall()
    except sqlite3.Error:
        return []


def _total_wall(item: Tuple[str, List[Dict[str, Any]]]) -> float:
    return -sum(r["wall_ms"] for r in item[1])


def _count_desc(item: Tuple[str, List[Dict[str, Any]]]) -> int:
    return -len(item[1])


def findings(db: Any, days: int = 14, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """The fixed rules. Each finding: key, title, metric (a number to track), unit, advice."""
    now = now or _now()
    since = now - timedelta(days=days)
    rows = _rows(db, _iso(since))
    calls = _calls(db, since.strftime("%Y-%m-%d %H:%M:%S"))
    out: List[Dict[str, Any]] = []
    n_calls = sum(c[2] for c in calls)
    total = sum(c[2] * c[3] for c in calls)
    if n_calls >= 20 and total > 0:
        load = sum(c[2] * c[4] for c in calls)
        share = 100.0 * load / total
        if share >= 10:
            worst = max(calls, key=lambda c: c[2] * c[4])
            out.append({"key": "loads", "title": f"Model loads take {share:.0f}% of my model time ({load / 1000:.0f} s in {days} days)",
                        "metric": round(share, 1), "unit": "% of model time",
                        "advice": f"Most of it is {worst[1]} for {worst[0]} calls: keep one model resident (side models at a small context, "
                                  "no second large model), and check how often the card is lent to your programs."})
        prefill = sum(c[2] * c[5] for c in calls)
        pshare = 100.0 * prefill / total
        heavy = [c for c in calls if c[2] >= 5 and c[7] >= 2000 and c[5] >= 0.3 * max(1.0, c[3])]
        if pshare >= 25 and heavy:
            h = max(heavy, key=lambda c: c[2] * c[5])
            out.append({"key": f"prefill:{h[0]}", "title": f"Reading prompts takes {pshare:.0f}% of my model time; {h[0]} calls average "
                                                           f"{h[7]:.0f} tokens and {h[5] / 1000:.1f} s to read",
                        "metric": round(h[5], 0), "unit": f"ms to read a {h[0]} prompt",
                        "advice": "Shorter prompts, or the same opening on every call so the runtime reuses what it already read."})
        verdicts = [c for c in calls if c[0] == "verdict"]
        if verdicts and sum(c[2] for c in verdicts) >= 10:
            avg = sum(c[2] * c[3] for c in verdicts) / sum(c[2] for c in verdicts)
            if avg >= 800:
                out.append({"key": "verdict", "title": f"A yes/no check costs {avg / 1000:.1f} s on average",
                            "metric": round(avg, 0), "unit": "ms per check",
                            "advice": "One constrained call with the probability of PASS (pilot P6), or a small model on the CPU (pilot P10)."})
    planner = [r for r in rows if r["route"] == "planner"]
    by_shape: Dict[str, List[Dict[str, Any]]] = {}
    for r in planner:
        by_shape.setdefault(r["shape"], []).append(r)
    for shape, rs in sorted(by_shape.items(), key=_total_wall):
        good = [r for r in rs if r["ok"]]
        if len(rs) >= 3 and len(good) >= 2:
            p50 = _pct([r["wall_ms"] for r in good], 0.5)
            out.append({"key": f"repeat:{shape}", "title": f"\"{shape}\" went through the planner {len(rs)} times (~{p50 / 1000:.0f} s each)",
                        "metric": round(p50, 0), "unit": "ms per answer",
                        "advice": "A skill for it would answer in about a second: when a run is one script, I draft one (Settings → Skills); "
                                  "otherwise teach it once with \"watch me do this\"."})
            if len([f for f in out if f["key"].startswith("repeat:")]) >= 3:
                break
    routes: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        routes.setdefault(r["route"], []).append(r)
    for route, rs in routes.items():
        bad = [r for r in rs if not r["ok"]]
        if len(rs) >= 4 and len(bad) / len(rs) >= 0.3:
            out.append({"key": f"fail:{route}", "title": f"{route} failed {len(bad)} of its last {len(rs)} requests",
                        "metric": round(100.0 * len(bad) / len(rs), 0), "unit": "% failed",
                        "advice": "Ask me \"what failed\" for the runs; a route that fails this often needs a fix, not a retry."})
    return out


def review(db: Any, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Run the rules and keep the record: new findings opened, known ones updated, gone ones marked better."""
    now = now or _now()
    found = findings(db, now=now)
    keys = {f["key"] for f in found}
    with _conn(db) as conn:
        known = {r[0]: r for r in conn.execute("SELECT key, metric_first, status FROM perf_findings").fetchall()}
        for f in found:
            if f["key"] in known:
                conn.execute("UPDATE perf_findings SET title=?, last_seen=?, metric_now=?, advice=?, status=CASE WHEN status='dismissed' THEN status ELSE 'open' END WHERE key=?",
                             (f["title"], _iso(now), f["metric"], f["advice"], f["key"]))
            else:
                conn.execute("INSERT INTO perf_findings(key, title, first_seen, last_seen, metric_first, metric_now, unit, advice, status) "
                             "VALUES(?,?,?,?,?,?,?,?,'open')", (f["key"], f["title"], _iso(now), _iso(now), f["metric"], f["metric"], f["unit"], f["advice"]))
        for key, _first, status in known.values():
            if key not in keys and status == "open":
                conn.execute("UPDATE perf_findings SET status='better', last_seen=? WHERE key=?", (_iso(now), key))
    return found


def report(db: Any, days: int = 7, now: Optional[datetime] = None) -> str:
    now = now or _now()
    rows = _rows(db, _iso(now - timedelta(days=days)))
    review(db, now)
    lines: List[str] = []
    if rows:
        ok = sum(r["ok"] for r in rows)
        wall = sum(r["wall_ms"] for r in rows) or 1.0
        parts = [("loading models", sum(r["load_ms"] for r in rows)), ("reading prompts", sum(r["prefill_ms"] for r in rows)),
                 ("writing answers", sum(r["decode_ms"] for r in rows)), ("tools", sum(r["tool_ms"] for r in rows))]
        rest = max(0.0, wall - sum(v for _, v in parts))
        lines.append(f"The last {days} days: {len(rows)} requests, {ok} answered well. Median {_pct([r['wall_ms'] for r in rows], 0.5) / 1000:.1f} s, "
                     f"slowest tenth {_pct([r['wall_ms'] for r in rows], 0.9) / 1000:.1f} s.")
        lines.append("Where the time went: " + ", ".join(f"{name} {100 * v / wall:.0f}%" for name, v in parts + [("everything else", rest)] if v > 0) + ".")
        by: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            by.setdefault(r["route"], []).append(r)
        lines.append("By route:")
        for route, rs in sorted(by.items(), key=_count_desc)[:8]:
            lines.append(f"- {route}: {len(rs)} requests, median {_pct([r['wall_ms'] for r in rs], 0.5) / 1000:.1f} s, "
                         f"{sum(r['ok'] for r in rs)} answered well")
    else:
        lines.append(f"I have no timed requests from the last {days} days yet (I started timing every request on Oct 30).")
    with _conn(db) as conn:
        fs = conn.execute("SELECT key, title, first_seen, metric_first, metric_now, unit, advice, status FROM perf_findings "
                          "WHERE status != 'dismissed' ORDER BY status, last_seen DESC LIMIT 12").fetchall()
    if fs:
        lines += ["", "What slows me down, and what changed:"]
        for key, title, first, m0, m1, unit, advice, status in fs:
            since = datetime.strptime(first, "%Y-%m-%dT%H:%M:%SZ").strftime("%b %d")
            trend = f" ({m0:g} → {m1:g} {unit} since {since})" if m0 != m1 else ""
            if status == "better":
                lines.append(f"- Fixed: {title}{trend}.")
            else:
                lines.append(f"- {title}{trend}. {advice}")
    return "\n".join(lines)


async def review_scheduled(ports: Any, event: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The registered action: the nightly look at my own numbers; a new finding goes to the tray."""
    db = getattr(ports, "db_path", "") or ""
    with _conn(db) as conn:
        before = {r[0] for r in conn.execute("SELECT key FROM perf_findings").fetchall()}
    found = review(db)
    new = [f for f in found if f["key"] not in before]
    if new:
        try:
            ledger.tray_open(str(db), "note", f"I found {len(new)} new thing(s) slowing me down", detail="\n".join(f["title"] for f in new)[:900],
                             say="what slows you down", source="selfperf")
        except Exception:  # noqa: BLE001
            pass
    return {"ok": True, "summary": f"Reviewed my performance: {len(found)} finding(s), {len(new)} new."}


# ============================================================================================ asking
_REPORT_RE = re.compile(r"\bhow (?:fast|quick|slow) (?:are|have) you\b|\bwhat (?:slows|is slowing) you(?: down)?\b|\bperformance report\b"
                        r"|\bhow (?:have|did) you improved?\b|\bhow are you performing\b|\byour (?:own )?performance\b(?!.{0,20}\bevery\b)"
                        r"|\bwhere does your time go\b", re.I)
_DISMISS_RE = re.compile(r"\b(?:ignore|dismiss) (?:that|the) (?:performance )?finding (?:about )?(?P<what>.{2,60})$", re.I)


def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip().rstrip("?!.")
    if not text or len(text) > 160:
        return None
    m = _DISMISS_RE.search(text)
    if m:
        return {"action": "dismiss", "what": m.group("what").strip().lower()}
    if _REPORT_RE.search(text):
        days = 30 if re.search(r"\bmonth\b", text, re.I) else (1 if re.search(r"\btoday\b", text, re.I) else 7)
        return {"action": "report", "days": days}
    return None


def compile_selfperf(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed, "steps": [{"tool": "__selfperf__", "args": parsed}]}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    if args.get("action") == "dismiss":
        what = str(args.get("what") or "")
        with _conn(db) as conn:
            cur = conn.execute("UPDATE perf_findings SET status='dismissed' WHERE status != 'dismissed' AND (lower(key) LIKE ? OR lower(title) LIKE ?)",
                               (f"%{what}%", f"%{what}%"))
        n = cur.rowcount
        return {"key": "selfperf", "ok": True, "result": {"dismissed": n}, "public": {"dismissed": n},
                "summary": f"OK, I'll stop raising {n} finding(s) about that." if n else "I have no finding about that."}
    text = report(db, int(args.get("days") or 7))
    return {"key": "selfperf", "ok": True, "result": {"days": int(args.get("days") or 7)}, "public": {}, "summary": text}
