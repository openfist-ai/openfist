"""holds.py -- holds that mean something: counted locks, a queue, priorities, and the owner (wishlist W2.3: A2, F4).

F4 (wishlist, 2026-11-12): 0 of 1,928 jobs declared `holds`, because nothing refused or queued on them; a `nic-diag`
job ran beside an outside agent's builds. Now a hold is a lock:

  * the shared holds are COUNTED (gpu 1, desktop 1, stack 1, network 2, disk 2 -- `OPENFIST_HOLD_CAPACITY` changes
    them); a named hold (`repo:<path>`, `name:<x>`) is held by one job at a time;
  * a hold is held exactly while a running job declares it -- the running jobs ARE the lock table, so a lock can never
    be left behind by a crash or a restart;
  * a job that wants a held lock is queued (or refused, or run anyway: `on_busy`), in priority order
    owner > interactive > background > night, first come first served within a class;
  * `yield_to_owner`: wait while the owner is `playing`, run at below-normal priority while he is `present`.

The queue is a table in jobs.sqlite, so a queued job survives an agent restart. Pure decisions (`blockers`,
`decide`) are separate from the store and the pump, which the agent drives once a second.
"""
from __future__ import annotations

import json
import os
import sqlite3
import statistics
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import host_jobs
except ImportError:  # pragma: no cover
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parent))
    import host_jobs  # noqa: E402

DEFAULT_CAPACITY = {"gpu": 1, "desktop": 1, "stack": 1, "network": 2, "disk": 2}
PRIORITIES = {"owner": 0, "interactive": 1, "background": 2, "night": 3}


def capacity(env_value: Optional[str] = None) -> Dict[str, int]:
    cap = dict(DEFAULT_CAPACITY)
    raw = os.getenv("OPENFIST_HOLD_CAPACITY", "") if env_value is None else env_value
    for part in str(raw or "").replace(";", ",").split(","):
        name, _, n = part.partition("=")
        if name.strip().lower() in cap and n.strip().isdigit():
            cap[name.strip().lower()] = max(1, int(n.strip()))
    return cap


def in_use(running: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    """hold -> the running jobs holding it."""
    out: Dict[str, List[str]] = {}
    for j in running:
        for h in host_jobs.holds_of(j.get("holds") or []):
            out.setdefault(h, []).append(str(j.get("id")))
    return out


def blockers(want: List[str], used: Dict[str, List[str]], cap: Dict[str, int]) -> Dict[str, List[str]]:
    """The wanted holds that are full, with who holds them. {} = free to start."""
    out = {}
    for h in host_jobs.holds_of(want):
        limit = cap.get(h, 1)
        if len(used.get(h, [])) >= limit:
            out[h] = list(used.get(h, []))
    return out


def decide(want: List[str], used: Dict[str, List[str]], cap: Dict[str, int], yield_to_owner: bool,
           presence: Optional[Dict[str, Any]]) -> Tuple[str, Dict[str, Any]]:
    """('start', {below_normal}) or ('wait', {why}) for one job, now."""
    blocked = blockers(want, used, cap)
    if blocked:
        return "wait", {"holds": blocked}
    level = (presence or {}).get("level", "away")
    if yield_to_owner and level == "playing":
        return "wait", {"owner": "playing: " + "; ".join((presence or {}).get("reasons") or [])}
    return "start", {"below_normal": bool(yield_to_owner and level == "present")}


# --------------------------------------------------------------------------- the queue (jobs.sqlite)
def _db(base: Path) -> sqlite3.Connection:
    con = host_jobs._db(base)
    con.execute("CREATE TABLE IF NOT EXISTS queue (id TEXT PRIMARY KEY, priority INTEGER, enqueued REAL, holds TEXT, "
                "yield_to_owner INTEGER, label TEXT, spec TEXT, status TEXT, note TEXT, decided REAL)")
    return con


def enqueue(base: Path, stamp: str, *, spec: Dict[str, Any], holds: List[str], priority: str, yield_to_owner: bool,
            label: str, why: Dict[str, Any]) -> Dict[str, Any]:
    with host_jobs._LOCK:
        con = _db(base)
        try:
            con.execute("INSERT INTO queue (id, priority, enqueued, holds, yield_to_owner, label, spec, status, note) VALUES (?,?,?,?,?,?,?,?,?)",
                        (stamp, PRIORITIES.get(priority, 1), time.time(), json.dumps(holds), 1 if yield_to_owner else 0,
                         label, json.dumps(spec), "queued", json.dumps(why)))
            con.commit()
        finally:
            con.close()
    return entry(base, stamp) or {}


def _rows(base: Path, where: str = "status='queued'", params: Tuple[Any, ...] = ()) -> List[Dict[str, Any]]:
    try:
        with host_jobs._LOCK:
            con = _db(base)
            try:
                rows = con.execute("SELECT id, priority, enqueued, holds, yield_to_owner, label, spec, status, note, decided FROM queue WHERE "
                                   + where + " ORDER BY priority, enqueued", params).fetchall()
            finally:
                con.close()
    except sqlite3.Error:
        return []
    out = []
    for r in rows:
        out.append({"id": r[0], "priority": next((k for k, v in PRIORITIES.items() if v == r[1]), "interactive"), "enqueued": r[2],
                    "holds": json.loads(r[3] or "[]"), "yield_to_owner": bool(r[4]), "label": r[5], "spec": json.loads(r[6] or "{}"),
                    "status": r[7], "waiting_for": json.loads(r[8] or "{}"), "decided": r[9]})
    return out


def queued(base: Path) -> List[Dict[str, Any]]:
    rows = _rows(base)
    for i, r in enumerate(rows, 1):
        r["position"] = i
    return rows


def entry(base: Path, stamp: str) -> Optional[Dict[str, Any]]:
    rows = _rows(base, "id=?", (stamp,))
    if not rows:
        return None
    row = rows[0]
    if row["status"] == "queued":
        row["position"] = next((q["position"] for q in queued(base) if q["id"] == stamp), None)
    return row


def mark(base: Path, stamp: str, status: str, note: Optional[Dict[str, Any]] = None) -> bool:
    try:
        with host_jobs._LOCK:
            con = _db(base)
            try:
                cur = con.execute("UPDATE queue SET status=?, note=COALESCE(?, note), decided=? WHERE id=? AND status='queued'",
                                  (status, json.dumps(note) if note is not None else None, time.time(), stamp))
                con.commit()
                return cur.rowcount > 0
            finally:
                con.close()
    except sqlite3.Error:
        return False


def note(base: Path, stamp: str, why: Dict[str, Any]) -> None:
    try:
        with host_jobs._LOCK:
            con = _db(base)
            try:
                con.execute("UPDATE queue SET note=? WHERE id=? AND status='queued'", (json.dumps(why), stamp))
                con.commit()
            finally:
                con.close()
    except sqlite3.Error:
        pass


def typical_minutes(base: Path, label: str, sample: int = 10) -> Optional[float]:
    """How long a job with this label usually takes: the median of the last ten that ended."""
    if not label:
        return None
    done = [j for j in host_jobs.jobs(base, limit=200, with_tail=False) if not j.get("running") and j.get("label") == label]
    mins = [float(j["minutes"]) for j in done[:sample] if j.get("minutes") is not None]
    return round(statistics.median(mins), 1) if mins else None


def pump(base: Path, *, running: List[Dict[str, Any]], presence: Optional[Dict[str, Any]],
         start: Callable[[Dict[str, Any], bool], Any], cap: Optional[Dict[str, int]] = None) -> List[str]:
    """Start every queued job that can start now, in priority order; returns the ids started. A later job whose
    holds are free may start ahead of an earlier one that is still blocked."""
    cap = cap or capacity()
    used = in_use(running)
    started = []
    for q in queued(base):
        verdict, why = decide(q["holds"], used, cap, q["yield_to_owner"], presence)
        if verdict != "start":
            if why != q["waiting_for"]:
                note(base, q["id"], why)
            continue
        if not mark(base, q["id"], "started"):
            continue                                       # someone else took it (a cancel, another pump)
        try:
            start(q, bool(why.get("below_normal")))
        except Exception as exc:  # noqa: BLE001 - a job that cannot start is reported on its queue row, never retried blindly
            mark_failed(base, q["id"], f"{type(exc).__name__}: {exc}"[:300])
            continue
        for h in host_jobs.holds_of(q["holds"]):
            used.setdefault(h, []).append(q["id"])
        started.append(q["id"])
    return started


def mark_failed(base: Path, stamp: str, error: str) -> None:
    try:
        with host_jobs._LOCK:
            con = _db(base)
            try:
                con.execute("UPDATE queue SET status='failed', note=? WHERE id=?", (json.dumps({"error": error}), stamp))
                con.commit()
            finally:
                con.close()
    except sqlite3.Error:
        pass
