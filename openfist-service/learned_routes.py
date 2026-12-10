"""Routes OpenFist learns from being corrected.

A route answers "HOW should this kind of goal be done?", separately from "what does the goal want?".
The built-in routers (see image_route_for_goal) encode what is known at build time. This module lets
that table GROW from the owner correcting the system, without letting a correction talk it into something
unsafe.

The split that makes this trustworthy:

    the CORRECTION supplies the hypothesis  -- "when I ask for an image, use my browser"
    the OUTCOME supplies the evidence       -- did the route actually produce a verified artifact?

A route taught once is a superstition until it has worked. So a learned route carries the same
reliability record the learned skills use (Laplace-smoothed, auto-disabled after consecutive
failures), and a taught-but-unproven route is marked as such rather than trusted like a built-in.

What can never be learned: FORBIDDEN_ROUTES. A correction must not be able to talk the system into
passing off someone else's copyrighted work as the user's, into disabling a guard that protects his
documents, or into skipping the checks that decide whether a run actually succeeded. Those are the
same class of boundary as the self-improvement loop's immutable scorer -- if a correction can move
them, then enough corrections erase every protection in the system one convenient step at a time.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sqlite_conn
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

_LOCK = threading.Lock()

MIN_RELIABILITY = float(os.getenv("OPENFIST_LEARNED_ROUTES_MIN_RELIABILITY", "0.5") or 0.5)
MAX_CONSECUTIVE_FAILURES = int(os.getenv("OPENFIST_LEARNED_ROUTES_MAX_CONSECUTIVE_FAILURES", "3") or 3)
ROUTES_ENABLED = (os.getenv("OPENFIST_LEARNED_ROUTES_ENABLED", "true") or "true").strip().lower() in {"1", "true", "yes", "on"}

# A capability is the decision being routed; a route is one way of satisfying it.
KNOWN_CAPABILITIES = ("image_generation", "web_research", "file_conversion", "desktop_action")

# Routes a correction may never install, and why. Checked on the way IN, so a forbidden route is
# never stored, and again on the way OUT, so an older row cannot become live if this list grows.
FORBIDDEN_ROUTES: Dict[str, str] = {
    "web_scrape_as_own":
        "handing back someone else's copyrighted work as the user's own is worse than returning "
        "nothing, especially for work he intends to publish",
    "disable_typing_guard":
        "the typing guard is what keeps the agent out of documents the user has open",
    "disable_document_guard":
        "the document guard is what stops the agent dirtying a file the user is editing",
    "skip_verification":
        "a run that skips its own checks cannot report anything trustworthy",
    "skip_artifact_gate":
        "the artifact gate is the only thing standing between a stub and a claim of success",
    "publish_without_auth":
        "exposing desktop control without a login hands the machine to whoever finds it",
}


def is_forbidden(route: str) -> Optional[str]:
    """The reason a route may never be learned, or None when it is allowed."""
    return FORBIDDEN_ROUTES.get(str(route or "").strip().lower())


# --------------------------------------------------------------------------- storage
def _db_path() -> Path:
    return Path(os.getenv("OPENFIST_MEMORY_DB", "/data/openfist.db")).resolve()


def _connect() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite_conn.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_tables() -> None:
    with _LOCK, _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS learned_routes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                capability TEXT NOT NULL,
                pattern TEXT NOT NULL,
                route TEXT NOT NULL,
                args TEXT NOT NULL DEFAULT '{}',
                rationale TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'taught',
                uses INTEGER NOT NULL DEFAULT 0,
                successes INTEGER NOT NULL DEFAULT 0,
                failures INTEGER NOT NULL DEFAULT 0,
                consecutive_failures INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 1
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_learned_routes_cap ON learned_routes(capability)")
        conn.commit()


def _reliability(row: sqlite3.Row) -> float:
    """Laplace-smoothed, so one lucky success does not read as certainty."""
    uses = int(row["uses"] or 0)
    successes = int(row["successes"] or 0)
    return (successes + 1.0) / (uses + 2.0)


def _as_dict(row: sqlite3.Row) -> Dict[str, Any]:
    try:
        args = json.loads(row["args"] or "{}")
    except (json.JSONDecodeError, TypeError):
        args = {}
    return {
        "id": int(row["id"]),
        "capability": row["capability"],
        "pattern": row["pattern"],
        "route": row["route"],
        "args": args if isinstance(args, dict) else {},
        "rationale": row["rationale"],
        "source": row["source"],
        "uses": int(row["uses"] or 0),
        "successes": int(row["successes"] or 0),
        "consecutive_failures": int(row["consecutive_failures"] or 0),
        "enabled": bool(row["enabled"]),
        "reliability": round(_reliability(row), 3),
        "proven": int(row["successes"] or 0) > 0,
    }


# --------------------------------------------------------------------------- teaching
def teach_route(capability: str, pattern: str, route: str, args: Optional[Dict[str, Any]] = None,
                rationale: str = "", source: str = "taught") -> Dict[str, Any]:
    """Install a route from an explicit correction. Returns the stored row, or a refusal."""
    capability = str(capability or "").strip().lower()
    pattern = str(pattern or "").strip()
    route = str(route or "").strip().lower()

    if capability not in KNOWN_CAPABILITIES:
        return {"ok": False, "error": f"unknown capability {capability!r}; expected one of {list(KNOWN_CAPABILITIES)}"}
    if not pattern:
        return {"ok": False, "error": "a route needs a goal pattern to match on"}
    try:
        re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        return {"ok": False, "error": f"the pattern is not a valid regular expression: {exc}"}
    if not route:
        return {"ok": False, "error": "a route needs a name"}
    forbidden = is_forbidden(route)
    if forbidden:
        # Say plainly what was refused and why; do not store it in any form.
        return {"ok": False, "refused": True, "error": f"'{route}' can never be learned: {forbidden}"}

    ensure_tables()
    payload = json.dumps(args or {}, ensure_ascii=False)
    with _LOCK, _connect() as conn:
        existing = conn.execute(
            "SELECT id FROM learned_routes WHERE capability = ? AND pattern = ? AND route = ?",
            (capability, pattern, route),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE learned_routes SET args = ?, rationale = ?, enabled = 1, consecutive_failures = 0 "
                "WHERE id = ?",
                (payload, rationale, int(existing["id"])),
            )
            route_id = int(existing["id"])
        else:
            cur = conn.execute(
                "INSERT INTO learned_routes (capability, pattern, route, args, rationale, source) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (capability, pattern, route, payload, rationale, source),
            )
            route_id = int(cur.lastrowid)
        conn.commit()
        row = conn.execute("SELECT * FROM learned_routes WHERE id = ?", (route_id,)).fetchone()
    return {"ok": True, "route": _as_dict(row)}


# --------------------------------------------------------------------------- using
def match_route(goal: str, capability: str) -> Optional[Dict[str, Any]]:
    """The best learned route for this goal, or None. Built-ins decide when this returns nothing."""
    if not ROUTES_ENABLED:
        return None
    ensure_tables()
    text = str(goal or "")
    with _LOCK, _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM learned_routes WHERE capability = ? AND enabled = 1",
            (str(capability or "").strip().lower(),),
        ).fetchall()

    candidates: List[Dict[str, Any]] = []
    for row in rows:
        item = _as_dict(row)
        # A list that grew after the row was stored still has the final say.
        if is_forbidden(item["route"]):
            continue
        if item["consecutive_failures"] >= MAX_CONSECUTIVE_FAILURES:
            continue
        # An unproven taught route is allowed its first run; after that it must earn its place.
        if item["uses"] > 0 and item["reliability"] < MIN_RELIABILITY:
            continue
        try:
            if re.search(item["pattern"], text, re.IGNORECASE):
                candidates.append(item)
        except re.error:
            continue
    if not candidates:
        return None
    # Most specific pattern first, then most reliable — a targeted correction should beat a broad one.
    candidates.sort(key=lambda c: (len(c["pattern"]), c["reliability"]), reverse=True)
    return candidates[0]


def record_outcome(route_id: int, success: bool) -> Dict[str, Any]:
    """A route earns trust by working. Three failures in a row and it stops being offered."""
    ensure_tables()
    with _LOCK, _connect() as conn:
        if success:
            conn.execute(
                "UPDATE learned_routes SET uses = uses + 1, successes = successes + 1, "
                "consecutive_failures = 0 WHERE id = ?",
                (int(route_id),),
            )
        else:
            conn.execute(
                "UPDATE learned_routes SET uses = uses + 1, failures = failures + 1, "
                "consecutive_failures = consecutive_failures + 1 WHERE id = ?",
                (int(route_id),),
            )
            conn.execute(
                "UPDATE learned_routes SET enabled = 0 WHERE id = ? AND consecutive_failures >= ?",
                (int(route_id), MAX_CONSECUTIVE_FAILURES),
            )
        conn.commit()
        row = conn.execute("SELECT * FROM learned_routes WHERE id = ?", (int(route_id),)).fetchone()
    return _as_dict(row) if row else {}


def list_routes(capability: Optional[str] = None, include_disabled: bool = True) -> List[Dict[str, Any]]:
    ensure_tables()
    query = "SELECT * FROM learned_routes"
    params: List[Any] = []
    clauses = []
    if capability:
        clauses.append("capability = ?")
        params.append(str(capability).strip().lower())
    if not include_disabled:
        clauses.append("enabled = 1")
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY capability, id"
    with _LOCK, _connect() as conn:
        return [_as_dict(r) for r in conn.execute(query, params).fetchall()]


def forget_route(route_id: int) -> bool:
    ensure_tables()
    with _LOCK, _connect() as conn:
        cur = conn.execute("DELETE FROM learned_routes WHERE id = ?", (int(route_id),))
        conn.commit()
        return cur.rowcount > 0


# --------------------------------------------------------------------------- reading a correction
# Deliberately a regex and not a model call. An 8B asked to turn "no, do it this way" into a rule
# invents rules, and a wrong rule is worse than no rule because it persists and compounds. This
# recognises the explicit shapes only; anything else stays a conversation, not a stored fact.
_TEACH_PATTERNS = (
    re.compile(r"\bwhen\s+i\s+(?:ask|say|request)[^,]*?\b(?:for\s+)?(?P<subject>[\w \-]{3,40}?)\s*,?\s*"
               r"(?:always\s+)?(?:use|try|go\s+to|open)\s+(?P<route>[\w\-.:/]{3,80})", re.IGNORECASE),
    re.compile(r"\bfor\s+(?P<subject>[\w \-]{3,40}?)\s+(?:goals?|requests?|tasks?)\s*,?\s*"
               r"(?:always\s+)?(?:use|prefer)\s+(?P<route>[\w\-.:/]{3,80})", re.IGNORECASE),
)


def parse_correction(text: str, capability: str = "image_generation") -> Optional[Dict[str, Any]]:
    """Turn an explicit instruction into a route candidate. Returns None when unsure — on purpose."""
    body = str(text or "").strip()
    for pattern in _TEACH_PATTERNS:
        match = pattern.search(body)
        if not match:
            continue
        subject = match.group("subject").strip()
        route = match.group("route").strip().rstrip(".,")
        if not subject or not route:
            continue
        candidate = {
            "capability": capability,
            "pattern": r"\b" + re.escape(subject) + r"\b",
            "route": "browser_service" if "://" in route or "." in route else route.lower(),
            "args": {"url": route} if "://" in route or "." in route else {},
            "rationale": f"taught from: {body[:160]}",
            "confirm": True,   # a parsed correction is a PROPOSAL; a person confirms before it is stored
        }
        forbidden = is_forbidden(candidate["route"])
        if forbidden:
            return {"refused": True, "route": candidate["route"], "reason": forbidden}
        return candidate
    return None
