"""activity.py -- 11cs: "where did my day go" (Tier 1 use case from the world-class analysis).

The owner's own desktop, sampled once a tick by the scheduler through the host's `active_window_read` (title,
process) plus the seconds since his last keystroke or mouse move (`idle_seconds`, 11cs adds it to that reply).
Nothing leaves the machine: the samples are coalesced into SPANS (process, title, first seen, last seen) in the
memory database, and the report is composed from those rows with no model. Off until the owner says "track my
time" -- watching the owner is observation of the owner, by his word -- and "stop tracking my time" ends it and
"forget my activity" empties it. A private window (incognito / InPrivate / a password manager) keeps its process
and loses its title. Idle (no input for IDLE_AFTER seconds, or the lock screen) is a span of its own, so the
answer is "6 h 10 m at the keyboard", not "9 h since you sat down".

Phrases: "where did my day go", "what did I do today / yesterday", "how did I spend my time today", "how long
was I in chrome today", "track my time" / "stop tracking my time", "are you tracking my time", "forget my
activity". The brief carries one line per day ("Yesterday: 6 h 10 m active -- chrome 2 h 40 m, code 1 h 55 m...").
"""
import os
import re
import sqlite3
import sqlite_conn
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

WORKFLOW = "owner.activity"
TOOL = "active_window_read"
IDLE_AFTER = 300                     # seconds without input = idle
GAP_CLOSES_SPAN = 180                # a sample more than this after the last one starts a new span (the ticker stalled, the PC slept)
TICK_SECONDS = 60
MAX_TITLE = 120
PRIVATE_RE = re.compile(r"\b(incognito|inprivate|private browsing|private window|1password|keepass|bitwarden|lastpass|dashlane|password manager)\b", re.I)
LOCK_PROCESSES = {"lockapp", "lockapp.exe", "logonui", "logonui.exe", "loginwindow"}
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS activity_spans (id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, process TEXT NOT NULL, title TEXT NOT NULL, "
    "started REAL NOT NULL, ended REAL NOT NULL, samples INTEGER NOT NULL DEFAULT 1)",
    "CREATE INDEX IF NOT EXISTS activity_day ON activity_spans(day)",
    "CREATE TABLE IF NOT EXISTS activity_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
)

_START_RE = re.compile(r"^(?:please )?(?:start )?(?:track|tracking|log|watch|record) (?:my )?(?:time|activity|day|screen time|where my (?:day|time) goes)[.!]?$", re.I)
_STOP_RE = re.compile(r"^(?:please )?(?:stop|quit|end|pause) (?:tracking|logging|watching|recording) (?:my )?(?:time|activity|day|screen time)[.!]?$", re.I)
_STATUS_RE = re.compile(r"^(?:are you (?:tracking|logging|watching|recording) (?:my )?(?:time|activity|day)|is (?:time|activity) tracking on)\??$", re.I)
_FORGET_RE = re.compile(r"^(?:forget|delete|clear|erase) (?:my )?(?:activity|time tracking|screen time|day log)(?: history| log)?[.!]?$", re.I)
_REPORT_RE = re.compile(r"^(?:where did (?:my|the) (?:day|time|morning|afternoon|evening) go|what did i do|what have i (?:done|been doing)|how did i spend (?:my )?(?:time|day)|how much time did i spend|how long (?:was|have) i (?:been )?(?:in|on|using) (?P<app>[\w .-]+?)|what was i doing|show (?:me )?my (?:day|activity|screen time))"
                        r"(?: (?:today|yesterday|this morning|this afternoon|this evening|so far|on (?P<dow>monday|tuesday|wednesday|thursday|friday|saturday|sunday)))?\??$", re.I)
_YESTERDAY_RE = re.compile(r"\byesterday\b", re.I)
_OFFSET_RE = re.compile(r"^(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?$", re.I)     # the same "UTC-07:00" shape scheduler accepts
_DOW = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=30)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    return conn


def _state(db_path: Any) -> Dict[str, str]:
    with _conn(db_path) as conn:
        return {str(k): str(v) for k, v in conn.execute("SELECT key, value FROM activity_state").fetchall()}


def _set(db_path: Any, **values: Any) -> None:
    with _conn(db_path) as conn:
        for k, v in values.items():
            if v is None:
                conn.execute("DELETE FROM activity_state WHERE key=?", (k,))
            else:
                conn.execute("INSERT OR REPLACE INTO activity_state(key, value) VALUES(?,?)", (k, str(v)))


def enabled(db_path: Any) -> bool:
    try:
        return _state(db_path).get("enabled") == "1"
    except sqlite3.Error:
        return False


def owner_tz() -> Any:
    """The owner's clock (11bz: OPENFIST_TIMEZONE), so "today" is his day, not the container's UTC day. Resolved here
    rather than through scheduler (which imports this module for the tick)."""
    name = os.getenv("OPENFIST_TIMEZONE", "").strip()
    m = _OFFSET_RE.match(name)
    if m:
        sign = -1 if m.group(1) == "-" else 1
        return timezone(sign * timedelta(hours=int(m.group(2)), minutes=int(m.group(3) or 0)))
    if name and ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:  # noqa: BLE001
            return timezone.utc
    return timezone.utc


def day_of(ts: float, tz: Optional[Any] = None) -> str:
    return datetime.fromtimestamp(ts, tz or owner_tz()).strftime("%Y-%m-%d")


# ------------------------------------------------------------------------- one sample -> the spans
def normalise(window: Dict[str, Any], idle_seconds: Any) -> Tuple[str, str]:
    """(process, title) for the span table: idle and the lock screen are one kind, a private window keeps its process only."""
    proc = str(window.get("process") or "").strip().lower()
    proc = proc[:-4] if proc.endswith(".exe") else proc
    title = re.sub(r"\s+", " ", str(window.get("title") or "")).strip()[:MAX_TITLE]
    try:
        idle = float(idle_seconds) if idle_seconds is not None else 0.0
    except (TypeError, ValueError):
        idle = 0.0
    if idle >= IDLE_AFTER or proc in LOCK_PROCESSES:
        return "idle", ""
    if not proc:
        proc = "unknown"
    if PRIVATE_RE.search(title):
        title = "(private)"
    return proc, title


def record_sample(db_path: Any, process: str, title: str, at: Optional[float] = None, tz: Optional[Any] = None) -> int:
    """Extend the open span when the same window is still up, else open a new one. Returns the span id."""
    now = float(at if at is not None else time.time())
    day = day_of(now, tz)
    with _conn(db_path) as conn:
        row = conn.execute("SELECT id, process, title, ended, day FROM activity_spans ORDER BY id DESC LIMIT 1").fetchone()
        if row and row[1] == process and row[2] == title and row[4] == day and now - float(row[3]) <= GAP_CLOSES_SPAN:
            conn.execute("UPDATE activity_spans SET ended=?, samples=samples+1 WHERE id=?", (now, row[0]))
            return int(row[0])
        cur = conn.execute("INSERT INTO activity_spans(day, process, title, started, ended, samples) VALUES(?,?,?,?,?,1)",
                           (day, process, title, now, now))
        return int(cur.lastrowid)


async def tick(db_path: Any, ports: Any, tz: Optional[Any] = None) -> Optional[Tuple[str, str]]:
    """One sample per scheduler tick while tracking is on. A host that cannot answer is skipped silently (an
    idle-spell of unknown length is not a fact worth inventing)."""
    if not enabled(db_path):
        return None
    try:
        raw = await ports.execute_tool(tool=TOOL, args={"capture_text": False}, timeout_seconds=20)
    except Exception:  # pylint: disable=broad-except
        return None
    node = raw if isinstance(raw, dict) else {}
    for _ in range(2):
        nested = node.get("result")
        if isinstance(nested, dict) and ("window" in nested or "ok" in nested):
            node = nested
        else:
            break
    if not node.get("ok", True) or not isinstance(node.get("window"), dict):
        return None
    process, title = normalise(node["window"], node.get("idle_seconds"))
    record_sample(db_path, process, title, tz=tz)
    _set(db_path, last_sample_at=time.time())
    return process, title


# ------------------------------------------------------------------------- the report
def spans_for(db_path: Any, day: str) -> List[Dict[str, Any]]:
    with _conn(db_path) as conn:
        rows = conn.execute("SELECT process, title, started, ended, samples FROM activity_spans WHERE day=? ORDER BY started", (day,)).fetchall()
    out = []
    for p, t, s, e, n in rows:
        # a span of one sample still stands for one tick of attention
        out.append({"process": p, "title": t, "started": float(s), "ended": float(e), "seconds": max(float(e) - float(s), float(TICK_SECONDS)) if int(n) else 0.0, "samples": int(n)})
    return out


def summarise(spans: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_app: Dict[str, float] = {}
    titles: Dict[str, Dict[str, float]] = {}
    idle = active = 0.0
    first = last = None
    for sp in spans:
        if sp["process"] == "idle":
            idle += sp["seconds"]
            continue
        active += sp["seconds"]
        by_app[sp["process"]] = by_app.get(sp["process"], 0.0) + sp["seconds"]
        titles.setdefault(sp["process"], {})
        titles[sp["process"]][sp["title"]] = titles[sp["process"]].get(sp["title"], 0.0) + sp["seconds"]
        first = sp["started"] if first is None else min(first, sp["started"])
        last = sp["ended"] if last is None else max(last, sp["ended"])
    apps = sorted(by_app.items(), key=_by_seconds, reverse=True)
    return {"active": active, "idle": idle, "apps": apps, "titles": titles, "first": first, "last": last, "spans": len(spans)}


def _by_seconds(item: Tuple[str, float]) -> float:
    return float(item[1])


def hm(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    h, m = int(seconds // 3600), int((seconds % 3600) // 60)
    if h and m:
        return f"{h} h {m} m"
    if h:
        return f"{h} h"
    return f"{m} m" if m else "under a minute"


def _clock(ts: Optional[float], tz: Optional[Any]) -> str:
    return datetime.fromtimestamp(ts, tz or owner_tz()).strftime("%H:%M") if ts else "?"


def report(db_path: Any, day: str, label: str, app: str = "", tz: Optional[Any] = None) -> str:
    s = summarise(spans_for(db_path, day))
    if not s["spans"]:
        return f"Nothing tracked {label}." + ("" if enabled(db_path) else " Time tracking is off -- say \"track my time\" to turn it on.")
    if app:
        want = app.strip().lower().rstrip(".?")
        hits = [(p, sec) for p, sec in s["apps"] if want in p or p in want]
        if not hits:
            return f"No time in {app} {label}. " + f"{label.capitalize()}: {hm(s['active'])} active -- " + ", ".join(f"{p} {hm(sec)}" for p, sec in s["apps"][:5]) + "."
        p, sec = hits[0]
        top = sorted(s["titles"].get(p, {}).items(), key=_by_seconds, reverse=True)[:3]
        return f"{p}: {hm(sec)} {label}" + (" -- " + "; ".join(f"{t or '(no title)'} {hm(x)}" for t, x in top) if top else "") + "."
    clock = f" ({_clock(s['first'], tz)}-{_clock(s['last'], tz)})" if s.get("first") and s.get("last") else ""     # no active span: no clock
    lines = [f"{label.capitalize()}: {hm(s['active'])} at the keyboard{clock}, {hm(s['idle'])} idle."]
    for p, sec in s["apps"][:8]:
        top = sorted(s["titles"].get(p, {}).items(), key=_by_seconds, reverse=True)[:2]
        detail = "; ".join(t for t, _ in top if t)
        lines.append(f"  {p}: {hm(sec)}" + (f" -- {detail}" if detail else ""))
    return "\n".join(lines)


def brief_line(db_path: Any, tz: Optional[Any] = None, now: Optional[float] = None) -> str:
    """One line for the morning brief: yesterday, from the rows alone. Empty when tracking is off and nothing was kept."""
    try:
        if not enabled(db_path):
            return ""
        day = day_of((now or time.time()) - 86400, tz)
        s = summarise(spans_for(db_path, day))
    except sqlite3.Error:
        return ""
    if not s["spans"]:
        return "Yesterday: nothing tracked."
    return f"Yesterday: {hm(s['active'])} active -- " + ", ".join(f"{p} {hm(sec)}" for p, sec in s["apps"][:4]) + "."


# ------------------------------------------------------------------------- phrases and the delegated step
def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 120:
        return None
    if _START_RE.match(text):
        return {"action": "start"}
    if _STOP_RE.match(text):
        return {"action": "stop"}
    if _STATUS_RE.match(text):
        return {"action": "status"}
    if _FORGET_RE.match(text):
        return {"action": "forget"}
    m = _REPORT_RE.match(text)
    if m:
        when = "yesterday" if _YESTERDAY_RE.search(text) else "today"
        if m.group("dow"):
            when = m.group("dow").lower()
        return {"action": "report", "when": when, "app": (m.group("app") or "").strip()}
    return None


def compile_activity(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    if parsed["action"] == "start" and TOOL not in set(host_tools_set or ()):
        parsed = {"action": "unavailable"}
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed,
            "steps": [{"tool": "__activity__", "args": parsed}]}


def _day_for(when: str, tz: Optional[Any], now: Optional[float] = None) -> Tuple[str, str]:
    base = datetime.fromtimestamp(now or time.time(), tz or owner_tz())
    if when == "yesterday":
        return (base - timedelta(days=1)).strftime("%Y-%m-%d"), "yesterday"
    if when in _DOW:
        back = (base.weekday() - _DOW.index(when)) % 7 or 7
        return (base - timedelta(days=back)).strftime("%Y-%m-%d"), f"on {when.capitalize()}"
    return base.strftime("%Y-%m-%d"), "today"


def _out(ok: bool, public: Dict[str, Any], summary: str) -> Dict[str, Any]:
    return {"key": "activity", "ok": ok, "result": public, "public": public, "summary": summary}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    if not db:
        return _out(False, {}, "No memory database is configured.")
    tz = getattr(ports, "tz", None) or owner_tz()
    what = args.get("action")
    if what == "unavailable":
        return _out(False, {}, f"I can't see the active window on this host ({TOOL} is not available), so there is nothing to track.")
    if what == "start":
        already = enabled(db)
        _set(db, enabled="1", enabled_at=time.time())
        return _out(True, {"enabled": True}, "Already tracking your time." if already else
                    f"Tracking your time: one look at the active window every {TICK_SECONDS} s, kept on this machine only (a private window keeps its process and loses its title; "
                    f"{IDLE_AFTER // 60} minutes without input counts as idle). Ask \"where did my day go\" any time; \"stop tracking my time\" ends it.")
    if what == "stop":
        _set(db, enabled=None)
        return _out(True, {"enabled": False}, "Stopped tracking your time. What was kept stays until you say \"forget my activity\".")
    if what == "forget":
        with _conn(db) as conn:
            n = conn.execute("DELETE FROM activity_spans").rowcount
        return _out(True, {"forgotten": int(n)}, f"Forgot {int(n)} span(s) of activity." if n else "There was no activity kept.")
    if what == "status":
        st = _state(db)
        if st.get("enabled") != "1":
            return _out(True, {"enabled": False}, "Not tracking your time. Say \"track my time\" to start.")
        last = float(st.get("last_sample_at") or 0)
        ago = f"{int((time.time() - last) // 60)} min ago" if last else "not yet"
        return _out(True, {"enabled": True}, f"Tracking your time; last look {ago}. Ask \"where did my day go\".")
    if what == "report":
        day, label = _day_for(str(args.get("when") or "today"), tz)
        text = report(db, day, label, app=str(args.get("app") or ""), tz=tz)
        return _out(True, {"day": day}, text)
    return _out(False, {}, "I didn't understand that activity request.")
