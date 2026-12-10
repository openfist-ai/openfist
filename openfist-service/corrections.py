"""corrections.py -- wishlist T2 (REQUIREMENTS 11fg): every correction becomes a check that would have caught it.

When the owner corrects an answer ("that's not what I wanted", "no, I meant ...", "that's wrong", "sure you can, use my
browser"), the request he corrected, the way OpenFist routed it and what it answered are kept as a regression case.
The case's judge is the route: the same words must no longer take the road he corrected (the MacBook question of
2026-11-28 went to his notes; asked again, it must not). "check my corrections" replays every case through the
compile step -- no tool runs, nothing on the PC is touched -- and says which are fixed and which still go the old way.
"""
import re
import sqlite3
import sqlite_conn
import time
from typing import Any, Callable, Dict, List, Optional

_SCHEMA = """CREATE TABLE IF NOT EXISTS corrections (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, run_before TEXT, goal_before TEXT,
             route_before TEXT, answer_before TEXT, correction TEXT, last_check TEXT, last_route TEXT, state TEXT)"""
_CORRECTION_RE = re.compile(
    r"^\s*(?:no[,.!]?\s+|nope[,.!]?\s+)?(?:that'?s|that\s+is|this\s+is|it'?s)\s+(?:not\s+(?:what\s+I|right|it|correct|true)|wrong|incorrect)\b|"
    r"^\s*(?:no|nope)[,.!]\s+(?:I\s+(?:meant|wanted|asked)|that)\b|^\s*(?:you'?re|you\s+are)\s+wrong\b|"
    r"\bnot\s+what\s+I\s+(?:wanted|meant|asked(?:\s+for)?)\b|^\s*sure\s+you\s+can\b|^\s*(?:yes|yeah)\s+you\s+can\b|"
    r"^\s*(?:wrong|incorrect)[.!]?\s*$|^\s*you\s+(?:didn'?t|did\s+not)\s+(?:answer|do|look|use|read)\b", re.I)
# 11fu b (run 577): "I'm looking for a macbook, not a flight" corrects the request before it -- it is not a new request.
_REDIRECT_RE = re.compile(
    r"^\s*(?:no[,.!]?\s+|nope[,.!]?\s+)?(?:i'?m|i\s+am|i\s+was|we'?re)\s+(?:looking\s+for|asking\s+(?:about|for)|after|"
    r"searching\s+for|interested\s+in|talking\s+about)\s+(?P<want>.+?)(?:\s*[,;]?\s*(?:and\s+|but\s+)?not\s+(?P<not>.+?))?\s*[.!]*\s*$|"
    r"^\s*(?:no[,.!]?\s+|nope[,.!]?\s+)?i\s+(?:meant|mean|wanted|asked\s+(?:for|about))\s+(?P<want2>.+?)"
    r"(?:\s*[,;]?\s*(?:and\s+|but\s+)?not\s+(?P<not2>.+?))?\s*[.!]*\s*$", re.I)
# "<this>, not <that>" is a redirect only when <that> is in the request before it
_SWAP_RE = re.compile(r"^\s*(?:no[,.!]?\s+)?(?P<want>[^,.;:!?]{2,60}?)\s*,\s*not\s+(?P<not>[^,.;:!?]{2,40}?)\s*[.!]*\s*$", re.I)
_ARTICLE_RE = re.compile(r"^(?:a|an|the|some|one|any)\s+", re.I)
FOLD_MAX_WORDS = 16
MAX_BACK = 4
_FOLDED: Dict[str, str] = {}
_LAST: Dict[str, Any] = {}
_PORTS: Dict[str, Any] = {"compile_route": None}


def configure(compile_route: Callable[[str], str]) -> None:
    _PORTS["compile_route"] = compile_route


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=10)
    conn.execute(_SCHEMA)
    return conn


def is_correction(text: Any) -> bool:
    t = str(text or "")
    return bool(_CORRECTION_RE.search(t) or (_REDIRECT_RE.match(t) and len(t.split()) <= FOLD_MAX_WORDS))


def _bare(phrase: str) -> str:
    return _ARTICLE_RE.sub("", " ".join(str(phrase or "").split())).strip(" ,.;!?")


def _stem_in(word: str, text: str) -> bool:
    w = re.escape(word.lower().rstrip("s"))
    return bool(re.search(r"(?<![a-z0-9])" + w + r"(?:e?s)?(?![a-z0-9])", text.lower()))


def fold(goal: str, recent_turns: Any) -> str:
    """11fu b (run 577): a short redirect folded into the request it corrects. "I'm looking for a macbook, not a flight"
    after "find the cheapest ... MacBook Pro M4 Max" is that request again (its subject was right; its road was wrong);
    "I'm looking for a hotel, not a flight" after "find a cheap flight to Denver" is "find a cheap hotel to Denver".
    Anything else -- no request before it, or a redirect that shares nothing with it -- comes back unchanged."""
    _FOLDED.clear()                           # every run asks once, first: only this run's fold is remembered
    text = " ".join(str(goal or "").split())
    if not text or len(text.split()) > FOLD_MAX_WORDS:
        return goal
    m = _REDIRECT_RE.match(text)
    want = _bare((m.group("want") or m.group("want2") or "") if m else "")
    no = _bare((m.group("not") or m.group("not2") or "") if m else "")
    swap = None if m else _SWAP_RE.match(text)
    if swap:
        want, no = _bare(swap.group("want")), _bare(swap.group("not"))
    if not want:
        return goal
    prior = ""
    users = [str(t.get("content") or "").strip() for t in (recent_turns or []) if isinstance(t, dict) and t.get("role") == "user"]
    if users and " ".join(users[-1].split()) == text:
        users = users[:-1]
    for earlier in reversed(users[-MAX_BACK:]):
        if earlier and not is_correction(earlier) and not _SWAP_RE.match(earlier):
            prior = earlier
            break
    if not prior:
        return goal
    folded = ""
    if no and _stem_in(no.split()[-1], prior):
        last = no.split()[-1]
        folded = re.sub(r"(?<![A-Za-z0-9])" + re.escape(last.rstrip("sS")) + r"(?:e?s)?(?![A-Za-z0-9])", want, prior, count=1, flags=re.I)
    elif not swap and any(_stem_in(w, prior) for w in want.split() if len(w) >= 3):
        folded = prior
    if not folded:
        return goal
    _FOLDED[folded] = text
    return folded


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
    text = _FOLDED.pop(text, text)            # 11fu b: a folded redirect is filed in his words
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
