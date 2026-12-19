"""queue_notes.py -- 10bf QR1 part 4 (REQUIREMENTS 11gd, PLAN 10bf): each queue run's cost shown, once.

The host agent starts the queue's runs (headless Claude Code on the owner's API key, `queue_runs.py`) and reads each
outcome once (its schedule calls `queue_result`). This module is the service's half: on the scheduler's tick, at most
every CHECK_SECONDS, it reads the host's `queue_status` (a read: nothing here starts or reaches Claude) and, for every
ended run not noted yet, writes one tray note (green or red, the cost, which key paid -- the variable's name, never a
value), one ledger line, and the cost in the Anthropic provider's totals.

10bf QR2 (REQUIREMENTS 11gf.1): each run's report (the host keeps it, masked, with its first line as a headline) is
kept here too, the tray note's title carries the headline and its detail the report, and "what did the queue build" /
"what are you working on" answer from the last runs' reports with no model call (`answer`).

The cost is NOT added to the day's `cloud_spend`: that day's total is his chat's cloud allowance
(OPENFIST_CLOUD_DAILY_BUDGET_USD) and the queue has its own caps (per run and per month, on the host). A queue run of a
few dollars would otherwise use up the allowance his own "use the cloud for this" requests spend from. Recorded
default (PLAN 10bf part 4), his to change.

10bf QR3 (the owner 2026-12-19: "Stay within $200"): the queue's cap counts the API credit's cycle, the service's own
cloud spend included. The tick's `queue_status` read sends this database's `cloud_spend` days (SPEND_DAYS of them; a
host before QR3 refuses the argument, and the read is asked again without it), and each run's tray note says where
the cycle stands.
"""
from __future__ import annotations

import logging
import re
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
_REPORTS = ("CREATE TABLE IF NOT EXISTS queue_run_reports (id TEXT PRIMARY KEY, ended REAL, green INTEGER, cost_usd REAL, "
            "headline TEXT, report TEXT)")
NO_REPORT = "the run left no report"
SAY = "what did the queue build"
SPEND_DAYS = 40              # QR3: the cloud_spend days sent to the host (a cycle is at most 31)


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=30)
    conn.execute(_SCHEMA)
    conn.execute(_REPORTS)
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


def headline(run: Dict[str, Any]) -> str:
    return str(run.get("headline") or "").strip() or NO_REPORT


def keep_reports(db_path: Any, runs: List[Dict[str, Any]]) -> int:
    """QR2: every ended run's report, kept (a later read with a report replaces one without)."""
    kept = 0
    with _conn(db_path) as conn:
        for run in runs or []:
            rid = str(run.get("id") or "")
            if not rid or not run.get("done") or "report" not in run:
                continue
            conn.execute("INSERT OR REPLACE INTO queue_run_reports(id, ended, green, cost_usd, headline, report) VALUES(?,?,?,?,?,?)",
                         (rid, float(run.get("ended") or 0.0), int(bool(run.get("green"))), float(run.get("cost_usd") or 0.0),
                          headline(run), str(run.get("report") or "")[:2000]))
            kept += 1
    return kept


def last_reports(db_path: Any, limit: int = 3) -> List[Dict[str, Any]]:
    with _conn(db_path) as conn:
        rows = conn.execute("SELECT id, ended, green, cost_usd, headline, report FROM queue_run_reports ORDER BY ended DESC LIMIT ?",
                            (int(limit),)).fetchall()
    return [dict(zip(("id", "ended", "green", "cost_usd", "headline", "report"), r)) for r in rows]


def _next_line(report: str) -> str:
    for line in str(report or "").splitlines():
        m = re.match(r"^\W*next\W*:?\**\s*(.+)$", line.strip(), re.I)
        if m:
            return m.group(1).strip()[:300]
    return ""


def answer(db_path: Any, limit: int = 3) -> str:
    """What the queue (headless Claude Code building OpenFist on the owner's API key) built lately, and what is next:
    from the runs' own reports, no model call. Empty when no run has reported yet."""
    try:
        rows = last_reports(db_path, limit)
    except sqlite3.Error:
        return ""
    if not rows:
        return ""
    lines = ["What the queue built lately (each run is Claude Code building OpenFist on your API key):"]
    for r in rows:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(r["ended"] or 0))) if r["ended"] else "?"
        lines.append(f"- {when}, {'green' if r['green'] else 'red'}, ${float(r['cost_usd'] or 0):.2f}: {r['headline'] or NO_REPORT}")
    nxt = _next_line(rows[0]["report"])
    lines.append("Next, as the last run left it: " + (nxt or "see PLAN's hand-over (the last run named nothing)") + ".")
    return "\n".join(lines)


def cloud_days(db_path: Any) -> Dict[str, float]:
    """QR3: the service's own cloud spend per day, newest SPEND_DAYS days ({} when there is none yet)."""
    try:
        with sqlite_conn.connect(str(db_path), timeout=30) as conn:
            rows = conn.execute("SELECT day, usd FROM cloud_spend ORDER BY day DESC LIMIT ?", (SPEND_DAYS,)).fetchall()
    except sqlite3.Error:
        return {}
    return {str(d): round(float(u or 0.0), 4) for d, u in rows if d}


def cycle_line(cycle: Any) -> str:
    """'This cycle (since 2026-12-25): $12.40 of $195.00 spent, $13.00 by today at an even $6.29 a day.'"""
    if not isinstance(cycle, dict) or "spent_usd" not in cycle:
        return ""
    try:
        return (f"This cycle (since {cycle.get('start')}): ${float(cycle['spent_usd']):.2f} of ${float(cycle.get('cap_usd') or 0):.2f} "
                f"spent, ${float(cycle.get('share_by_today_usd') or 0):.2f} by today at an even "
                f"${float(cycle.get('daily_share_usd') or 0):.2f} a day.")
    except (TypeError, ValueError):
        return ""


def note_runs(db_path: Any, runs: List[Dict[str, Any]], now: Optional[float] = None, cycle: Any = None) -> int:
    """Note every ended run not noted yet. Returns how many tray notes were written. `cycle`: the host's (QR3)."""
    now = now or time.time()
    keep_reports(db_path, runs)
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
        report = str(run.get("report") or "").strip()
        detail = (f"Run {rid} ({run.get('by') or 'started by hand'}), model {run.get('model') or 'default'}: {text}.\n"
                  + (report[:800] if report else "Its report: ask \"what did the queue build\"; its commits are in the git log.")
                  + ("\n" + cycle_line(cycle) if cycle_line(cycle) else ""))
        title = f"Queue run {'green' if green else 'red'}, ${cost:.2f}" + (f": {headline(run)}" if "report" in run else "")   # a host before QR2 sends none
        ledger.tray_open(db_path, "note", title, detail=detail,
                         say=SAY, run_id=rid, source=SOURCE)
        written += 1
    return written


async def tick(db_path: Any, ports: Any, now: Optional[float] = None) -> int:
    """One scheduler tick: at most every CHECK_SECONDS, read the host's queue_status and note ended runs."""
    now = now or time.time()
    if now - _STATE["last"] < CHECK_SECONDS:
        return 0
    _STATE["last"] = now
    ask = cloud_lane._owner_tool(ports)   # pylint: disable=protected-access
    try:
        try:
            res = _inner(await ask(tool="queue_status", args={"service_spend": cloud_days(db_path)}, timeout_seconds=30))
        except Exception as exc:  # noqa: BLE001 -- a host before QR3 refuses the argument: ask again without it
            LOGGER.info("queue_status with the service's spend not read (%s); asking without it", str(exc)[:120])
            res = _inner(await ask(tool="queue_status", args={}, timeout_seconds=30))
    except Exception as exc:  # noqa: BLE001 -- the host may be down or older; the next check tries again
        LOGGER.info("queue_status not read: %s", str(exc)[:200])
        return 0
    runs = res.get("runs") if isinstance(res, dict) else None
    if not isinstance(runs, list):
        LOGGER.warning("queue_status answered without runs: %s", str(sorted(res))[:200] if isinstance(res, dict) else type(res).__name__)
        return 0
    return note_runs(db_path, runs, now, res.get("cycle"))
