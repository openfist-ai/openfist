"""queue_notes.py -- 10bf QR1 part 4 (REQUIREMENTS 11gd, PLAN 10bf): each queue run's cost shown, once.

The host agent starts the queue's runs (headless Claude Code on the owner's API key, `queue_runs.py`) and reads each
outcome once (its schedule calls `queue_result`). This module is the service's half: on the scheduler's tick, at most
every CHECK_SECONDS, it reads the host's `queue_status` (a read: nothing here starts or reaches Claude) and, for every
ended run not noted yet, writes one tray note (green or red, the cost, which key paid -- the variable's name, never a
value), one ledger line, and the cost in the Anthropic provider's totals.

The cost is NOT added to the day's `cloud_spend`: that day's total is his chat's cloud allowance
(OPENFIST_CLOUD_DAILY_BUDGET_USD) and the queue has its own caps (per run and per month, on the host). A queue run of a
few dollars would otherwise use up the allowance his own "use the cloud for this" requests spend from. Recorded
default (PLAN 10bf part 4), his to change.
"""
from __future__ import annotations

import logging
import sqlite3
import time
from typing import Any, Dict, List, Optional

import cloud_lane
import ledger
import sqlite_conn

LOGGER = logging.getLogger("openfist.queue_notes")
CHECK_SECONDS = 900          # how often the tick asks the host (a cheap read; runs last minutes to hours)
NOTE_DAYS = 7                # a run that ended longer ago than this is marked noted without a tray note
PROVIDER = "anthropic"
SOURCE = "queue_run"
_STATE: Dict[str, float] = {"last": 0.0}

_SCHEMA = "CREATE TABLE IF NOT EXISTS queue_run_notes (id TEXT PRIMARY KEY, noted_at REAL, green INTEGER, cost_usd REAL, summary TEXT)"


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=30)
    conn.execute(_SCHEMA)
    return conn


def _noted(db_path: Any) -> set:
    with _conn(db_path) as conn:
        return {r[0] for r in conn.execute("SELECT id FROM queue_run_notes")}


def _inner(res: Any) -> Dict[str, Any]:
    """The reply arrives wrapped by each hop (the runner, the host's tool envelope): unwrap until `runs` is in sight.
    One level was not enough live (2026-12-16: the host answered 200, the tick saw no runs)."""
    node = res if isinstance(res, dict) else {}
    for _ in range(4):
        nested = node.get("result")
        if "runs" in node or not isinstance(nested, dict):
            break
        node = nested
    return node


def summary(run: Dict[str, Any]) -> str:
    """'green, $5.79 on ANTHROPIC_API_KEY, 88 turns, OpenFist's MCP connected'"""
    green = bool(run.get("green"))
    cost = float(run.get("cost_usd") or 0.0)
    key = str(run.get("api_key_source") or "unknown key")
    mcp = str(((run.get("mcp") or {}).get("openfist")) or "not reported")
    turns = run.get("num_turns")
    return (("green" if green else "red") + f", ${cost:.2f} on {key}" + (f", {turns} turns" if turns else "")
            + f", OpenFist's MCP {mcp}")


def note_runs(db_path: Any, runs: List[Dict[str, Any]], now: Optional[float] = None) -> int:
    """Note every ended run not noted yet. Returns how many tray notes were written."""
    now = now or time.time()
    seen = _noted(db_path)
    written = 0
    for run in runs or []:
        rid = str(run.get("id") or "")
        if not rid or rid in seen or not run.get("done"):
            continue
        green = bool(run.get("green"))
        cost = float(run.get("cost_usd") or 0.0)
        text = summary(run)
        with _conn(db_path) as conn:
            conn.execute("INSERT OR IGNORE INTO queue_run_notes(id, noted_at, green, cost_usd, summary) VALUES(?,?,?,?,?)",
                         (rid, now, int(green), cost, text))
        seen.add(rid)
        if now - float(run.get("ended") or now) > NOTE_DAYS * 86400:
            continue
        cloud_lane._count(db_path, PROVIDER, 0, 0, "" if green else f"queue run {rid} red", usd=cost,   # pylint: disable=protected-access
                          daily=False)
        ledger.record(db_path, source="cloud", action="cloud.queue_run", target=rid, ok=green, summary=f"ended {text}")
        detail = (f"Run {rid} ({run.get('by') or 'started by hand'}), model {run.get('model') or 'default'}: {text}. "
                  "Its report and commits are in PLAN's hand-over and the git log. The queue's caps (per run, per month) "
                  "are on the host: \"queue status\" shows the month's spend.")
        ledger.tray_open(db_path, "note", f"Queue run {'green' if green else 'red'}: ${cost:.2f}", detail=detail,
                         run_id=rid, source=SOURCE)
        written += 1
    return written


async def tick(db_path: Any, ports: Any, now: Optional[float] = None) -> int:
    """One scheduler tick: at most every CHECK_SECONDS, read the host's queue_status and note ended runs."""
    now = now or time.time()
    if now - _STATE["last"] < CHECK_SECONDS:
        return 0
    _STATE["last"] = now
    try:
        res = _inner(await cloud_lane._owner_tool(ports)(tool="queue_status", args={}, timeout_seconds=30))   # pylint: disable=protected-access
    except Exception as exc:  # noqa: BLE001 -- the host may be down or older; the next check tries again
        LOGGER.info("queue_status not read: %s", str(exc)[:200])
        return 0
    runs = res.get("runs") if isinstance(res, dict) else None
    if not isinstance(runs, list):
        LOGGER.warning("queue_status answered without runs: %s", str(sorted(res))[:200] if isinstance(res, dict) else type(res).__name__)
        return 0
    return note_runs(db_path, runs, now)
