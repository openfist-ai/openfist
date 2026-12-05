"""corrections.py -- wishlist T2 (REQUIREMENTS 11fg): every correction becomes a check that would have caught it.

When the owner corrects an answer ("that's not what I wanted", "no, I meant ...", "that's wrong", "sure you can, use my
browser"), the request he corrected, the way OpenFist routed it and what it answered are kept as a regression case.
The case's judge is the route: the same words must no longer take the road he corrected (the MacBook question of
2026-11-28 went to his notes; asked again, it must not). "check my corrections" replays every case through the
compile step -- no tool runs, nothing on the PC is touched -- and says which are fixed and which still go the old way.
"""
import re
import sqlite3
import time
from typing import Any, Callable, Dict, List, Optional

_SCHEMA = """CREATE TABLE IF NOT EXISTS corrections (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, run_before TEXT, goal_before TEXT,
             route_before TEXT, answer_before TEXT, correction TEXT, last_check TEXT, last_route TEXT, state TEXT)"""
_CORRECTION_RE = re.compile(
    r"^\s*(?:no[,.!]?\s+|nope[,.!]?\s+)?(?:that'?s|that\s+is|this\s+is|it'?s)\s+(?:not\s+(?:what\s+I|right|it|correct|true)|wrong|incorrect)\b|"
    r"^\s*(?:no|nope)[,.!]\s+(?:I\s+(?:meant|wanted|asked)|that)\b|^\s*(?:you'?re|you\s+are)\s+wrong\b|"
    r"\bnot\s+what\s+I\s+(?:wanted|meant|asked(?:\s+for)?)\b|^\s*sure\s+you\s+can\b|^\s*(?:yes|yeah)\s+you\s+can\b|"
    r"^\s*(?:wrong|incorrect)[.!]?\s*$|^\s*you\s+(?:didn'?t|did\s+not)\s+(?:answer|do|look|use|read)\b", re.I)
_LAST: Dict[str, Any] = {}
_PORTS: Dict[str, Any] = {"compile_route": None}


def configure(compile_route: Callable[[str], str]) -> None:
    _PORTS["compile_route"] = compile_route


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.execute(_SCHEMA)
    return conn


def is_correction(text: Any) -> bool:
    return bool(_CORRECTION_RE.search(str(text or "")))


def route_of(trace: Any) -> str:
    """The road a run took: its compiled workflow's name, else 'planner' (it planned tools), else 'answer'."""
    steps = [t for t in (trace or []) if isinstance(t, dict)]
    for t in steps:
        wf = t.get("workflow")
        if t.get("action") == "host_fast_path" and isinstance(wf, dict) and wf.get("workflow"):
            return str(wf["workflow"])
    return "planner" if any(t.get("action") == "run_tool" for t in steps) else "answer"


def observe(db_path: Any, run_id: Any, goal: Any, status: Any, trace: Any, final_response: Any) -> Optional[int]:
    """Called once per finished run. A run whose words correct the run before it files that run as a case."""
    rid, text = str(run_id or ""), str(goal or "").strip()
    last = dict(_LAST)
    new_id = None
    if last and last.get("run_id") != rid and is_correction(text) and not last.get("filed"):
        try:
            with _conn(db_path) as conn:
                cur = conn.execute("INSERT INTO corrections(at, run_before, goal_before, route_before, answer_before, correction, state) "
                                   "VALUES(?,?,?,?,?,?,?)", (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), last["run_id"], last["goal"][:600],
                                                             last["route"], last["answer"][:600], text[:600], "new"))
                new_id = int(cur.lastrowid)
            _LAST["filed"] = True                   # one case per corrected answer, however many times he says so
        except (sqlite3.Error, OSError):
            new_id = None
    if not is_correction(text):
        _LAST.clear()
        _LAST.update(run_id=rid, goal=text, route=route_of(trace), answer=str(final_response or ""), status=str(status or ""))
    return new_id


def cases(db_path: Any) -> List[Dict[str, Any]]:
    try:
        with _conn(db_path) as conn:
            rows = conn.execute("SELECT id, at, goal_before, route_before, answer_before, correction, last_route, state FROM corrections ORDER BY id").fetchall()
    except (sqlite3.Error, OSError):
        return []
    return [dict(zip(("id", "at", "goal", "route", "answer", "correction", "last_route", "state"), r)) for r in rows]


def check(db_path: Any, compile_route: Optional[Callable[[str], str]] = None) -> List[Dict[str, Any]]:
    """Each case through the compile step: 'fixed' when the words no longer take the corrected road."""
    fn = compile_route or _PORTS.get("compile_route")
    out = []
    for c in cases(db_path):
        try:
            now = str(fn(c["goal"])) if fn else ""
        except Exception as exc:  # noqa: BLE001 -- a case that cannot be compiled is reported, not fatal
            now = f"error: {type(exc).__name__}"
        state = "unknown" if not now or now.startswith("error") else ("still" if now == c["route"] else "fixed")
        try:
            with _conn(db_path) as conn:
                conn.execute("UPDATE corrections SET last_check=?, last_route=?, state=? WHERE id=?",
                             (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), now, state, c["id"]))
        except (sqlite3.Error, OSError):
            pass
        out.append(dict(c, last_route=now, state=state))
    return out


_WORDS_RE = re.compile(r"^\s*(?:what\s+(?:did|have)\s+I\s+correct(?:ed)?|(?:show|list)\s+(?:me\s+)?my\s+corrections|check\s+my\s+corrections|"
                       r"(?:turn|make)\s+my\s+corrections\s+into\s+(?:tests|bench\s+tasks|checks)|my\s+corrections)\s*[?.!]*\s*$", re.I)


def compile_corrections(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    if not _WORDS_RE.match(str(goal or "")):
        return None
    return {"workflow": "owner.corrections", "evidence": "captured", "terminal": True, "inputs": {"op": "check"},
            "steps": [{"tool": "__corrections__", "args": {"op": "check"}}]}


def render(results: List[Dict[str, Any]]) -> str:
    if not results:
        return ("No corrections on file yet. When you tell me an answer was wrong (“that's not what I wanted”), the request "
                "you corrected is kept here and checked, so the same words don't take the same wrong road again.")
    fixed = [r for r in results if r["state"] == "fixed"]
    still = [r for r in results if r["state"] == "still"]
    lines = [f"{len(results)} correction(s) on file: {len(fixed)} fixed, {len(still)} still go the old way."]
    for r in results[-12:]:
        mark = {"fixed": "✓", "still": "✗"}.get(r["state"], "?")
        lines.append(f"- {mark} “{r['goal'][:90]}” went to {r['route']}; now {r['last_route'] or '?'} (you said: “{r['correction'][:60]}”)")
    return "\n".join(lines)


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    results = check(getattr(ports, "db_path", ""))
    public = {"cases": len(results), "still": sum(1 for r in results if r["state"] == "still")}
    return {"key": "corrections", "ok": True, "result": public, "public": public, "summary": render(results)}
