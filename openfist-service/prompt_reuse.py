"""prompt_reuse.py -- G1/P4-E7 (REQUIREMENTS 11fj.2): how much of each task step's prompt is the previous step's.

The runtime reuses the cached start of a prompt it has just seen (measured on the owner's PC 2026-11-30, Ollama 0.40.6,
gemma4:26b, 3.8k tokens: the same prompt again took 86 ms of prefill instead of 1,073; the next step's prompt with one
more turn 275 ms; a side call in between did not throw the cache away). Yet task steps averaged 881 ms of prefill on
11-29 -- about what a prompt with NOTHING reused costs. So something near the top of the step prompt changes from one
step to the next. This module measures it instead of guessing: each step's prompt is compared with the previous step's
of the same task, and the row says how many characters were shared and in which section the first difference fell.
"how much of each step is reused" / the self-review read it back.
"""
import re
import sqlite3
import sqlite_conn
import time
from typing import Any, Dict, List, Optional

_SCHEMA = """CREATE TABLE IF NOT EXISTS prompt_reuse (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, task TEXT, step INTEGER,
             chars INTEGER, shared INTEGER, section TEXT)"""
_LAST: Dict[str, str] = {}
_MAX_KEYS = 64
_SECTION = re.compile(r"(?m)^([A-Z][A-Z' ()/,:-]{3,80}?):")


def common_prefix(a: str, b: str) -> int:
    n = min(len(a), len(b))
    lo, hi = 0, n
    while lo < hi:                     # binary search on equal prefixes: a 20k-character prompt in ~15 slice compares
        mid = (lo + hi + 1) // 2
        if a[:mid] == b[:mid]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def section_at(text: str, pos: int) -> str:
    """The prompt section (its ALL-CAPS label) in which position `pos` falls; "system" before the first label."""
    found = "system"
    for m in _SECTION.finditer(text):
        if m.start() > pos:
            break
        found = m.group(1).strip()
    return found[:60]


def diff_at(prev: str, text: str, pos: int, width: int = 60) -> str:
    """11fj.2.2: the first difference itself -- a little before it, then what the old and the new prompt say there -- so
    the section that breaks the prefix can be fixed from its evidence ("EARLIER STEPS changed" is not enough)."""
    if pos >= len(text):
        return ""
    before = text[max(0, pos - 24):pos].replace("\n", "\\n")
    return (f"…{before}[old: {prev[pos:pos + width]!r} | new: {text[pos:pos + width]!r}]")[:300]


def joined(messages: List[Dict[str, Any]]) -> str:
    return "\n\x00\n".join(f"{m.get('role')}:{m.get('content') or ''}" for m in messages or [])


def observe(db_path: Any, key: str, messages: List[Dict[str, Any]], step: int) -> List[Dict[str, Any]]:
    """Record how much of this prompt the previous one for `key` shares; returns the messages unchanged. Never raises."""
    try:
        text = joined(messages)
        prev = _LAST.get(key)
        if prev is not None:
            shared = common_prefix(prev, text)
            row = (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), key, int(step), len(text), shared,
                   "unchanged" if shared >= len(text) else section_at(text, shared), diff_at(prev, text, shared))
            with sqlite_conn.connect(str(db_path), timeout=5) as conn:
                conn.execute(_SCHEMA)
                if "diff" not in {r[1] for r in conn.execute("PRAGMA table_info(prompt_reuse)")}:
                    conn.execute("ALTER TABLE prompt_reuse ADD COLUMN diff TEXT DEFAULT ''")   # 11fj.2.2: what changed, not only where
                conn.execute("INSERT INTO prompt_reuse(at, task, step, chars, shared, section, diff) VALUES(?,?,?,?,?,?,?)", row)
        if len(_LAST) >= _MAX_KEYS and key not in _LAST:
            _LAST.pop(next(iter(_LAST)))
        _LAST[key] = text
    except Exception:  # noqa: BLE001 -- a measurement must never cost a step
        pass
    return messages


def summary(db_path: Any, since: str = "") -> Dict[str, Any]:
    """Shared fraction per step (average) and the sections where the prompt most often first changed."""
    try:
        with sqlite_conn.connect(str(db_path), timeout=5) as conn:
            conn.execute(_SCHEMA)
            rows = conn.execute("SELECT chars, shared, section FROM prompt_reuse WHERE at >= ? ORDER BY id", (since or "",)).fetchall()
    except (sqlite3.Error, OSError):
        return {"steps": 0}
    if not rows:
        return {"steps": 0}
    where: Dict[str, int] = {}
    for _c, _s, sec in rows:
        where[sec] = where.get(sec, 0) + 1
    return {"steps": len(rows), "shared": round(sum(s / max(1, c) for c, s, _ in rows) / len(rows), 3),
            "first_change": sorted(where.items(), key=lambda kv: -kv[1])[:5]}


def render(s: Dict[str, Any]) -> str:
    if not s.get("steps"):
        return "No task steps measured yet: the next task records how much of each step's prompt it reuses."
    places = ", ".join(f"{name} ({n})" for name, n in s.get("first_change") or [])
    return (f"Task steps reuse {round(100 * s['shared'])}% of the previous step's prompt on average ({s['steps']} steps measured). "
            f"Where the prompt first changes: {places}.")


_WORDS_RE = re.compile(r"^\s*(?:how\s+much\s+of\s+(?:each|a|every)\s+(?:task\s+)?step(?:'s\s+prompt)?\s+is\s+reused|"
                       r"(?:show|check)\s+(?:the\s+)?prompt\s+reuse|prompt\s+reuse)\s*[?.!]*\s*$", re.I)


def compile_reuse(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    if not _WORDS_RE.match(str(goal or "")):
        return None
    return {"workflow": "owner.prompt_reuse", "evidence": "captured", "terminal": True, "inputs": {},
            "steps": [{"tool": "__prompt_reuse__", "args": {}}]}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    s = summary(getattr(ports, "db_path", ""))
    return {"key": "prompt_reuse", "ok": True, "result": s, "public": s, "summary": render(s)}
