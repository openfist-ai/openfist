"""11bz -- the schedule: things OpenFist does on its own clock, without anyone at the keyboard.

The owner, 2026-09-27: "Let's go with phase 2b" -- a scheduled daily "find new jobs". The service had
no scheduler at all, so this is a small general one rather than a jobs-only timer:

  * only REGISTERED actions can be scheduled -- a fixed table the service hands in at start-up
    (`job.discover` today). An action qualifies only if it needs no confirmation dialog, no
    credential, and no egress beyond what the owner already opted in to. Nothing else is
    reachable from a schedule: the goal text is never re-run through the planner, so a schedule
    can never grow into "do whatever this sentence says at 7 am";
  * the OWNER's clock: hours are in OPENFIST_TIMEZONE (IANA name, or UTC+HH:MM). The container
    runs on UTC; if the timezone is not set, the schedule still works and says so;
  * one ticker (a task on the service's event loop, once a minute) runs whatever is due, one at a
    time, records the result on the row, and hands the action's `notify` text to the host's
    notification tool -- an alarm nobody reads is not an alarm, so a run that failed notifies too;
  * a missed slot (the box was off) runs once at the next tick, not once per missed slot.

Memory-only apart from the actions it runs. No lambdas with parameters, no nested defs (the
module-split checker), stdlib only.

11dm (2026-10-21, PLAN 10ai "tasks on a schedule"): one registered action carries words -- `task.start`. Its rows
(`task.start:<key>`, one per scheduled goal) store the OWNER's own sentence, captured when he said it ("every Monday at
8, work on new EM job matches"), and at the slot start a background task with exactly those words. That is not a sentence handed
back to be improvised from: the words are his, fixed at scheduling time, the task carries them as its access level,
and every act still goes through the doors -- a confirm door nobody answers declines. Cadences gain "weekly" (a day).
"""
import asyncio
import hashlib
import logging
import os
import re
import sqlite3
import sqlite_conn
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import ledger
import model_residency  # 11dv: background model work waits while the card is lent to the owner's program
import semantic_index   # 11cl: the embedding backfill rides the same tick
import reliability
import run_marker  # 10au D3R: the ticker's work is unattended
import activity
import triggers
import night_presence  # 11fj.15: a night shift starts early when the owner is away
import self_loop  # 11fr: the self-improvement night (armed by its schedule row, started by the tick when the card is free)
import queue_notes  # 10bf QR1 part 4: each queue run's cost shown once (a read of the host's queue_status)
import everyday   # 11fj.1: Windows' Task Scheduler listed beside OpenFist's own schedules (everyday's tool and table)

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

LOGGER = logging.getLogger("openfist.scheduler")
TICK_SECONDS = 60
CADENCES = ("daily", "weekdays", "hourly", "weekly", "once")   # 11dw: "once" -- one date and time, then the row retires
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
GOAL_ACTIONS = ("task.start", "remind")   # 11dm: the actions whose rows carry the owner's words (one row per goal: "task.start:<key>"); 11dw: reminders

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS schedules (id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT UNIQUE, label TEXT,
       cadence TEXT, at_hour INTEGER, at_minute INTEGER, tz TEXT, enabled INTEGER, next_run TEXT, last_run TEXT,
       last_ok INTEGER, last_summary TEXT, runs INTEGER DEFAULT 0, failures INTEGER DEFAULT 0, created_at TEXT,
       goal TEXT DEFAULT '', weekday INTEGER DEFAULT -1, on_date TEXT DEFAULT '')""",
    "CREATE TABLE IF NOT EXISTS schedules_meta (key TEXT PRIMARY KEY, value TEXT)",
]
STALE_TICKS = 3     # heartbeat older than this many ticks -> the ticker is not running, and the listing says so

# action -> (label, how the owner refers to it, the host tool it needs or ""). Order matters: the first
# phrase that matches wins, and "check my inbox for new jobs" is the inbox, not the boards.
ACTION_PHRASES: Dict[str, Tuple[str, "re.Pattern", str]] = {
    "brief.daily": ("send the morning brief", re.compile(r"\b(brief|briefing)\b", re.I), ""),
    "job.mail_sync": ("check the inbox for job mail",
                      re.compile(r"\bjob (e-?)?mail\b|\b(inbox|e-?mail|mail)\b.{0,40}\b(jobs?|recruiters?|applications?|alerts?|replies)\b|"
                                 r"\b(job|recruiter|application) (alerts?|replies|responses)\b", re.I), "browser_navigate"),
    "job.discover": ("check the job boards for new jobs",
                     re.compile(r"\b(new jobs?|job boards?|job (check|search|queue|discovery)|jobs? (check|search)|find jobs|"
                                r"check for jobs|look for jobs|watch(ed)? boards)\b", re.I), ""),
    # 11dz: OpenFist's look at its own numbers (selfperf.review_scheduled); before the bench, whose words overlap
    "perf.review": ("review my own performance", re.compile(r"\b(?:review|check|look at) (?:your|its|my) own (?:performance|speed|numbers)\b"
                                                          r"|\b(?:review|check) your (?:performance|speed)\b|\bself[- ]review\b", re.I), ""),
    # 11fr: the self-improvement night (self_loop.improve_scheduled); before the bench, so "self-improvement" is never the bench
    "improve.nightly": ("improve myself (the self-improvement night)", re.compile(r"\bself[- ]?improv\w*|\bimprove yourself\b|\btune yourself\b", re.I), "run_script"),
    # 11ce: the hands-off bench on the owner's clock; "night" means 2 am here, not 7 pm
    "bench.nightly": ("run the reliability bench", re.compile(r"\b(bench(mark)?|reliability (check|test|run)|self[- ]?test)\b", re.I), "run_script"),
    # 11cf: the Arma servers' mod updates and boots, read from their own folders
    "mod.watch": ("check the Arma servers for mod updates", re.compile(r"\b(arma|reforger)\b.{0,40}\b(servers?|mods?|updates?)\b|\bmod updates?\b", re.I), "folder_scan"),
    # 11cy: the feeds the owner added, fetched through the host's plain-HTTP session
    "feed.poll": ("check the feeds for new items", re.compile(r"\b(feeds?|rss|subscriptions?)\b", re.I), "browser_navigate"),
}


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=10)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    have = {r[1] for r in conn.execute("PRAGMA table_info(schedules)").fetchall()}
    for col, decl in (("goal", "TEXT DEFAULT ''"), ("weekday", "INTEGER DEFAULT -1"), ("on_date", "TEXT DEFAULT ''")):   # 11dm/11dw: rows from before
        if col not in have:
            conn.execute(f"ALTER TABLE schedules ADD COLUMN {col} {decl}")
    conn.commit()
    return conn


def goal_action(goal: str, base: str = "task.start") -> str:
    """One row per scheduled sentence: the same words scheduled again move their slot instead of adding a second row."""
    key = hashlib.sha1(re.sub(r"\s+", " ", str(goal or "")).strip().lower().encode("utf-8")).hexdigest()[:10]
    return f"{base}:{key}"


def is_goal_action(action: str) -> bool:
    return str(action or "").split(":", 1)[0] in GOAL_ACTIONS and ":" in str(action or "")


# ------------------------------------------------------------------------- the owner's clock
def resolve_timezone(name: str) -> Tuple[tzinfo, str]:
    """IANA name or UTC+HH:MM -> tzinfo and the name to show. Unknown or empty -> UTC, flagged by name."""
    text = str(name or "").strip()
    if not text:
        return timezone.utc, ""
    m = re.fullmatch(r"(?:UTC|GMT)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?", text, re.I)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        delta = timedelta(hours=int(m.group(2)), minutes=int(m.group(3) or 0))
        return timezone(sign * delta), f"UTC{m.group(1)}{int(m.group(2)):02d}:{int(m.group(3) or 0):02d}"
    if text.upper() in ("UTC", "GMT", "Z"):
        return timezone.utc, "UTC"
    if ZoneInfo is not None:
        try:
            return ZoneInfo(text), text
        except Exception:  # noqa: BLE001 -- ZoneInfoNotFoundError or a bad key; both mean "not a zone"
            pass
    return timezone.utc, ""


def configured_timezone() -> Tuple[tzinfo, str]:
    return resolve_timezone(os.getenv("OPENFIST_TIMEZONE", ""))


def next_due(cadence: str, hour: int, minute: int, tz: tzinfo, after: datetime, weekday: int = -1, on_date: str = "") -> datetime:
    """The first slot strictly after `after` (UTC), in the owner's clock. A one-time row has one slot: its date."""
    local = after.astimezone(tz)
    if cadence == "once":
        y, mo, d = (int(x) for x in str(on_date).split("-"))
        return datetime(y, mo, d, int(hour), int(minute), tzinfo=tz).astimezone(timezone.utc)
    if cadence == "weekly":
        slot = local.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
        while slot <= local or slot.weekday() != (int(weekday) % 7):
            slot += timedelta(days=1)
            slot = slot.replace(hour=int(hour), minute=int(minute))
        return slot.astimezone(timezone.utc)
    if cadence == "hourly":
        slot = local.replace(minute=int(minute), second=0, microsecond=0)
        while slot <= local:
            slot += timedelta(hours=1)
        return slot.astimezone(timezone.utc)
    slot = local.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
    while slot <= local or (cadence == "weekdays" and slot.weekday() >= 5):
        slot += timedelta(days=1)
        slot = slot.replace(hour=int(hour), minute=int(minute))   # DST: keep the wall-clock hour
    return slot.astimezone(timezone.utc)


# ------------------------------------------------------------------------- the rows
def add_schedule(db_path: Any, action: str, cadence: str, hour: int, minute: int, tz_name: str, *,
                 now: Optional[datetime] = None, label: str = "", goal: str = "", weekday: int = -1, on_date: str = "") -> Dict[str, Any]:
    if action not in ACTION_PHRASES and not (is_goal_action(action) and str(goal or "").strip()):
        raise ValueError(f"not a schedulable action: {action}")
    if cadence not in CADENCES:
        raise ValueError(f"unknown cadence: {cadence}")
    if cadence == "weekly" and not 0 <= int(weekday) <= 6:
        raise ValueError("a weekly schedule needs a day")
    if cadence == "once" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(on_date or "")):
        raise ValueError("a one-time schedule needs a date")
    tz, shown = resolve_timezone(tz_name)
    nxt = next_due(cadence, hour, minute, tz, now or _now_utc(), int(weekday), str(on_date or ""))
    if cadence == "once" and nxt <= (now or _now_utc()):
        raise ValueError("that time has already passed")
    label = str(label or "").strip()[:160] or ACTION_PHRASES.get(action, ("",))[0]
    with _conn(db_path) as conn:
        conn.execute("INSERT INTO schedules(action, label, cadence, at_hour, at_minute, tz, enabled, next_run, created_at, goal, weekday, on_date) "
                     "VALUES(?,?,?,?,?,?,1,?,?,?,?,?) ON CONFLICT(action) DO UPDATE SET cadence=excluded.cadence, at_hour=excluded.at_hour, "
                     "at_minute=excluded.at_minute, tz=excluded.tz, enabled=1, next_run=excluded.next_run, label=excluded.label, "
                     "goal=excluded.goal, weekday=excluded.weekday, on_date=excluded.on_date",
                     (action, label, cadence, int(hour), int(minute), shown, _iso(nxt), _iso(_now_utc()), str(goal or "")[:2000], int(weekday),
                      str(on_date or "")))
        sid = conn.execute("SELECT id FROM schedules WHERE action=?", (action,)).fetchone()[0]
    return {"id": int(sid), "action": action, "cadence": cadence, "hour": int(hour), "minute": int(minute), "tz": shown,
            "next_run": _iso(nxt), "weekday": int(weekday), "on_date": str(on_date or "")}


def set_moment(db_path: Any, schedule_id: int, at: datetime, local: datetime) -> None:
    """10bg CAP4 N3: a timer ends at a moment, not at a clock's minute: the row's next run to the second."""
    with _conn(db_path) as conn:
        conn.execute("UPDATE schedules SET next_run=?, at_hour=?, at_minute=?, on_date=? WHERE id=?",
                     (_iso(at), local.hour, local.minute, local.strftime("%Y-%m-%d"), int(schedule_id)))


def wait_seconds(db_path: Any, tick_seconds: float, now: Optional[datetime] = None) -> float:
    """How long the ticker sleeps: a whole tick, or less when a row falls due before it ends (a three-minute timer is not four)."""
    now = now or _now_utc()
    ahead = [r["next_run"] for r in list_schedules(db_path) if r["next_run"] and r["next_run"] > _iso(now)]
    if not ahead:
        return tick_seconds
    first = datetime.strptime(min(ahead), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return max(1.0, min(float(tick_seconds), (first - now).total_seconds() + 0.2))


def remove_schedule(db_path: Any, action: str) -> bool:
    with _conn(db_path) as conn:
        cur = conn.execute("UPDATE schedules SET enabled=0 WHERE action=? AND enabled=1", (action,))
    return cur.rowcount > 0


def remove_schedule_id(db_path: Any, schedule_id: int) -> Optional[Dict[str, Any]]:
    """11dm: a goal-carrying schedule is named by its number ("unschedule 3"); the row it was, or None."""
    row = next((r for r in list_schedules(db_path) if int(r["id"]) == int(schedule_id)), None)
    if row is None:
        return None
    with _conn(db_path) as conn:
        conn.execute("UPDATE schedules SET enabled=0 WHERE id=?", (int(schedule_id),))
    return row


def list_schedules(db_path: Any, include_disabled: bool = False) -> List[Dict[str, Any]]:
    cols = ("id", "action", "label", "cadence", "at_hour", "at_minute", "tz", "enabled", "next_run", "last_run",
            "last_ok", "last_summary", "runs", "failures", "goal", "weekday", "on_date")
    with _conn(db_path) as conn:
        rows = conn.execute(f"SELECT {', '.join(cols)} FROM schedules" + ("" if include_disabled else " WHERE enabled=1") +
                            " ORDER BY id").fetchall()
    return [dict(zip(cols, r)) for r in rows]


def due(db_path: Any, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    if paused(db_path):                                   # S13 (11fd): "stop everything" pauses every schedule until "resume schedules"
        return []
    stamp = _iso(now or _now_utc())
    return [r for r in list_schedules(db_path) if r["next_run"] and r["next_run"] <= stamp]


def paused(db_path: Any) -> str:
    """'' when schedules run; else when and why they were paused."""
    with _conn(db_path) as conn:
        row = conn.execute("SELECT value FROM schedules_meta WHERE key='paused'").fetchone()
    return str(row[0]) if row and row[0] else ""


def set_paused(db_path: Any, on: bool, why: str = "") -> None:
    with _conn(db_path) as conn:
        if on:
            conn.execute("INSERT INTO schedules_meta(key, value) VALUES('paused', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (f"{_iso(_now_utc())} {why}".strip(),))
        else:
            conn.execute("DELETE FROM schedules_meta WHERE key='paused'")


def mark_ran(db_path: Any, row: Dict[str, Any], ok: bool, summary: str, now: Optional[datetime] = None) -> str:
    now = now or _now_utc()
    if row["cadence"] == "once":                       # 11dw: done once, then retired (kept, disabled, for the record)
        with _conn(db_path) as conn:
            conn.execute("UPDATE schedules SET last_run=?, last_ok=?, last_summary=?, next_run='', runs=runs+1, enabled=0, "
                         "failures=CASE WHEN ? THEN 0 ELSE failures+1 END WHERE id=?",
                         (_iso(now), 1 if ok else 0, str(summary or "")[:2000], 1 if ok else 0, row["id"]))
        return ""
    tz, _ = resolve_timezone(row.get("tz") or "")
    nxt = next_due(row["cadence"], row["at_hour"], row["at_minute"], tz, now, int(row.get("weekday") if row.get("weekday") is not None else -1))
    with _conn(db_path) as conn:
        conn.execute("UPDATE schedules SET last_run=?, last_ok=?, last_summary=?, next_run=?, runs=runs+1, "
                     "failures=CASE WHEN ? THEN 0 ELSE failures+1 END WHERE id=?",
                     (_iso(now), 1 if ok else 0, str(summary or "")[:2000], _iso(nxt), 1 if ok else 0, row["id"]))
    return _iso(nxt)


def _clock(hour: int, minute: int) -> str:
    h = int(hour) % 24
    suffix = "am" if h < 12 else "pm"
    h12 = h % 12 or 12
    return f"{h12}:{int(minute):02d} {suffix}" if int(minute) else f"{h12} {suffix}"


def describe(row: Dict[str, Any], now: Optional[datetime] = None) -> str:
    wd = int(row.get("weekday") if row.get("weekday") is not None else -1)
    if row["cadence"] == "once":
        try:
            on = datetime.strptime(str(row.get("on_date") or ""), "%Y-%m-%d")
            day = on.strftime("%a %b %d").replace(" 0", " ") + ("" if on.year == (now or _now_utc()).year else f", {on.year}")
        except ValueError:
            day = str(row.get("on_date") or "")
        tz = f" ({row['tz']})" if row.get("tz") else " (UTC)"
        return f"{row['label']} once, {day} at {_clock(row['at_hour'], row['at_minute'])}{tz}"
    when = {"daily": "every day", "weekdays": "every weekday", "hourly": "every hour",
            "weekly": "every " + (DAYS[wd].capitalize() if 0 <= wd <= 6 else "week")}[row["cadence"]]
    at = f" at :{int(row['at_minute']):02d}" if row["cadence"] == "hourly" else f" at {_clock(row['at_hour'], row['at_minute'])}"
    tz = f" ({row['tz']})" if row.get("tz") else " (UTC — set OPENFIST_TIMEZONE in .env for your local time)"
    return f"{row['label']} {when}{at}{tz}"


def heartbeat(db_path: Any, now: Optional[datetime] = None) -> None:
    with _conn(db_path) as conn:
        conn.execute("INSERT INTO schedules_meta(key, value) VALUES('last_tick', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (_iso(now or _now_utc()),))


def last_tick(db_path: Any) -> str:
    with _conn(db_path) as conn:
        row = conn.execute("SELECT value FROM schedules_meta WHERE key='last_tick'").fetchone()
    return str(row[0]) if row else ""


def ticker_alive(db_path: Any, now: Optional[datetime] = None) -> bool:
    tick = last_tick(db_path)
    if not tick:
        return False
    stamp = _iso((now or _now_utc()) - timedelta(seconds=STALE_TICKS * TICK_SECONDS))
    return tick >= stamp


def render_schedules(rows: List[Dict[str, Any]], alive: Optional[bool] = None) -> str:
    if not rows:
        return ("Nothing is on a schedule. Say \"check for new jobs every morning at 7\" and I'll run the job boards "
                "on my own and tell you when something new turns up.")
    lines = [f"{len(rows)} thing(s) on a schedule:"]
    if alive is False:
        lines.append("WARNING: the scheduler is not running right now (no heartbeat), so none of these will fire until "
                     "the service restarts. OPENFIST_SCHEDULER=off in .env also stops it.")
    for r in rows:
        line = f"- {describe(r)}." + (f" (schedule {r['id']}; \"unschedule {r['id']}\" stops it)" if is_goal_action(r["action"]) else "")
        if r.get("last_run"):
            line += f" Last run {str(r['last_run'])[:16].replace('T', ' ')} UTC: " + ("ok" if r.get("last_ok") else "FAILED")
            if r.get("last_summary"):
                line += f" — {str(r['last_summary'])[:160]}"
        else:
            line += " Not run yet."
        if int(r.get("failures") or 0) >= 3:
            line += f" ({r['failures']} failures in a row.)"
        lines.append(line)
    return "\n".join(lines)


# ------------------------------------------------------------------------- the ticker
Action = Callable[[Any], Awaitable[Dict[str, Any]]]


async def run_due(db_path: Any, actions: Dict[str, Action], ports: Any, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Run every due row once, one at a time. Never raises: a failing action is recorded and reported."""
    results = []
    for row in due(db_path, now):
        action = actions.get(row["action"]) or (actions.get(row["action"].split(":", 1)[0]) if is_goal_action(row["action"]) else None)
        if action is None:
            mark_ran(db_path, row, False, "no such action registered in this build", now)
            results.append({"action": row["action"], "ok": False, "summary": "unregistered"})
            continue
        try:
            out = await run_marker.apart(action(ports, {"goal": row["goal"], "schedule_id": row["id"]}) if is_goal_action(row["action"]) else action(ports))   # 10be NA1: each action in a context of its own
            ok = bool(out.get("ok", True))
            summary = str(out.get("summary") or out.get("message") or "")
            notify = str(out.get("notify") or "")
        except Exception as exc:  # noqa: BLE001 -- the ticker must survive any action
            ok, summary, notify = False, f"{type(exc).__name__}: {exc}"[:300], ""
            LOGGER.exception("scheduled action %s failed", row["action"])
        if not ok and not notify:
            notify = f"Scheduled '{row['label']}' failed: {summary[:160]}"
        nxt = mark_ran(db_path, row, ok, summary, now)
        ledger.record(db_path, source="schedule", action=row["action"], target=row["label"], ok=ok, summary=summary[:300])
        if not ok:
            ledger.tray_open(db_path, "schedule_failed", f"Scheduled '{row['label']}' failed", detail=summary[:300],
                             say="what's scheduled", source="scheduler")
        if notify:
            await _notify(ports, notify)
        results.append({"action": row["action"], "ok": ok, "summary": summary, "notified": bool(notify), "next_run": nxt})
    return results


async def _notify(ports: Any, body: str) -> None:
    try:
        await ports.execute_tool(tool="notification_send", args={"title": "OpenFist", "body": body[:400]}, timeout_seconds=20)
    except Exception:  # noqa: BLE001 -- a notification that cannot be delivered must not break the schedule
        LOGGER.warning("scheduler: notification could not be sent")


async def run_forever(db_path: Any, actions: Dict[str, Action], ports_factory: Callable[[], Any],
                      stop: asyncio.Event, tick_seconds: float = TICK_SECONDS) -> None:
    """The one loop. Started once at service start-up; stops when `stop` is set. Everything it starts is unattended
    (10au D3R: `run_marker`), so nothing a schedule or a trigger runs reaches Claude Code or the cloud by itself."""
    with run_marker.marked("schedule"):
        await _run_forever(db_path, actions, ports_factory, stop, tick_seconds)


async def _run_forever(db_path: Any, actions: Dict[str, Action], ports_factory: Callable[[], Any],
                       stop: asyncio.Event, tick_seconds: float) -> None:
    while not stop.is_set():
        try:
            heartbeat(db_path)
            if not paused(db_path) and night_presence.waiting(db_path, _now_utc(), configured_timezone()[0]):   # 11fj.15: away early
                await run_marker.apart(night_presence.maybe_start_early(db_path, ports_factory(), configured_timezone()[0]))
            if due(db_path):   # 10be NA1: every unit below runs apart -- what one reads (a log, a page) never judges the next's acts
                await run_marker.apart(run_due(db_path, actions, ports_factory()))
            if triggers.list_triggers(db_path) and not paused(db_path):   # 11cd: the machine's own events, same fence, same tick; S13: paused too
                await run_marker.apart(triggers.poll(db_path, actions, ports_factory()))
            if reliability.running_run(db_path):           # 11ce: a detached bench is collected from its log, same tick
                await run_marker.apart(reliability.collect(db_path, ports_factory()))
            if self_loop.enabled():                        # 11fr: the nightly row is seeded once; an armed night starts when ready
                self_loop.ensure_schedule(db_path)
            if self_loop.active(db_path) or self_loop.ship_due(db_path) or self_loop.python_due(db_path):   # 11fr SI4: the ship gate; 10bc PU2: the Python step
                await run_marker.apart(self_loop.tick(db_path, ports_factory()))
            if semantic_index.available() and not model_residency.lent_to():   # 11cl; 11dv: not while the card is lent: one batch of embeddings per tick, in a thread, until nothing is pending
                await asyncio.to_thread(semantic_index.tick, db_path)
            await run_marker.apart(queue_notes.tick(db_path, ports_factory()))   # 10bf QR1 part 4: at most every 15 minutes
            if activity.enabled(db_path):                  # 11cs: one look at the active window per tick while the owner tracks his time
                await run_marker.apart(activity.tick(db_path, ports_factory()))
        except Exception:  # noqa: BLE001
            LOGGER.exception("scheduler tick failed")
        try:
            pause = wait_seconds(db_path, tick_seconds)
        except Exception:  # noqa: BLE001 -- a database that is busy costs a whole tick, never the loop
            pause = tick_seconds
        try:
            await asyncio.wait_for(stop.wait(), timeout=pause)
        except asyncio.TimeoutError:
            pass


def enabled_by_env() -> bool:
    return os.getenv("OPENFIST_SCHEDULER", "on").strip().lower() not in ("0", "off", "false", "no")


# ------------------------------------------------------------------------- recognising the request
_CADENCE_RE = re.compile(r"\b(every (morning|day|weekday|hour|night|evening)|daily|weekdays|hourly|each (morning|day|weekday)|"
                         r"(?:every|each) (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
                         r"(?:mon|tues|wednes|thurs|fri|satur|sun)days|weekly|every week|once a week)\b", re.I)
_TIME_RE = re.compile(r"\bat\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?\b|\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", re.I)
_STOP_RE = re.compile(r"\b(stop|cancel|remove|delete|turn off|disable|unschedule)\b", re.I)
_LIST_RE = re.compile(r"\b(what('s| is) (on the |on my )?schedule[d]?|what do you run on a schedule|show (me )?(my |the )?schedules?|"
                      r"list (my |the )?schedules?|scheduled (tasks|jobs|checks)|my schedule)\b", re.I)
_SCHEDULE_WORD_RE = re.compile(r"\b(schedule[d]?|on a schedule|automatically|on your own|every|daily|weekdays|hourly|each (day|morning))\b", re.I)


def _action_for(text: str) -> str:
    for action, (_label, rx, _tool) in ACTION_PHRASES.items():
        if rx.search(text):
            return action
    return ""


def parse_time(text: str, default_hour: int = 7) -> Tuple[int, int]:
    m = _TIME_RE.search(text)
    if not m:
        return default_hour, 0
    hour = int(m.group(1) or m.group(4))
    minute = int(m.group(2) or m.group(5) or 0)
    ampm = (m.group(3) or m.group(6) or "").lower().replace(".", "")
    if ampm == "pm" and hour < 12:
        hour += 12
    if ampm == "am" and hour == 12:
        hour = 0
    return hour % 24, minute % 60


def parse_schedule_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 240:
        return None
    if _LIST_RE.search(text):
        # 11fj.1 (run 514): "show my scheduled tasks" on Windows means Task Scheduler too; both are shown
        return {"action": "list", "windows": True} if re.search(r"\bscheduled\s+tasks?\b", text, re.I) else {"action": "list"}
    rem = parse_reminder(text)
    if rem:
        return rem
    target = _action_for(text)
    if _STOP_RE.search(text) and target and (_SCHEDULE_WORD_RE.search(text) or re.search(r"\bcheck(ing|s)?\b", text, re.I)):
        return {"action": "remove", "target": target}
    cad = _CADENCE_RE.search(text)
    if not (cad and target):
        return None
    cadence, weekday, default_hour = cadence_of(cad.group(0))
    if target in ("bench.nightly", "perf.review", "improve.nightly") and "night" in cad.group(0).lower():
        default_hour = 2
    hour, minute = parse_time(text, default_hour)
    out = {"action": "add", "target": target, "cadence": cadence, "hour": hour, "minute": minute}
    if cadence == "weekly":
        out["weekday"] = weekday
    return out


# 11dw: one time -- "on Friday at 9", "tomorrow morning", "tonight at 11", "in 3 days", "in 2 hours", "on Oct 31", "on 11/2"
_ONCE_RE = re.compile(r"\b(?:(?:on|this|next|coming) (?P<wd>monday|tuesday|wednesday|thursday|friday|saturday|sunday)(?!s)"
                      r"|(?P<tom>tomorrow)(?: (?P<tompart>morning|afternoon|evening|night))?|(?P<tonight>tonight|this evening|this afternoon|later today)"
                      r"|in (?P<n>\d{1,3}|a|an|one|two|three|four|five|six|seven|ten) (?P<unit>minutes?|mins?|hours?|days?|weeks?)"
                      r"|on (?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? (?P<dom>\d{1,2})(?:st|nd|rd|th)?(?:,? (?P<yr>20\d{2}))?"
                      r"|on (?:the )?(?P<dom3>\d{1,2})(?:st|nd|rd|th)?(?: of)? (?P<mon3>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?(?:,? (?P<yr3>20\d{2}))?"
                      r"|on (?P<iso>20\d{2}-\d{2}-\d{2})"
                      r"|on (?P<m2>\d{1,2})/(?P<d2>\d{1,2}))\b", re.I)
_WORD_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "ten": 10}
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def once_of(text: str, now: Optional[datetime] = None, tz: Optional[tzinfo] = None) -> Optional[Dict[str, Any]]:
    """The one date and time the words name, in the owner's clock: {on_date, hour, minute, span: (start, end)} or None.
    No time said = 9 am (morning 7, afternoon 13, evening/tonight 19, night 21); "in 2 hours" is exactly then."""
    m = _ONCE_RE.search(str(text or ""))
    if not m:
        return None
    tz = tz or configured_timezone()[0]
    local = (now or _now_utc()).astimezone(tz)
    part = (m.group("tompart") or m.group("tonight") or "").lower()
    default = {"morning": 7, "afternoon": 13, "this afternoon": 13, "evening": 19, "this evening": 19, "tonight": 19, "night": 21,
               "later today": 17}.get(part, 9)
    if m.group("unit"):
        n = int(m.group("n")) if m.group("n").isdigit() else _WORD_NUM.get(m.group("n").lower(), 1)
        unit = m.group("unit").lower()
        if unit.startswith(("min", "hour")):
            at = local + timedelta(minutes=n * (60 if unit.startswith("hour") else 1))
            return {"on_date": at.strftime("%Y-%m-%d"), "hour": at.hour, "minute": at.minute, "span": m.span()}
        day = local.date() + timedelta(days=n * (7 if unit.startswith("week") else 1))
    elif m.group("wd"):
        target = DAYS.index(m.group("wd").lower())
        ahead = (target - local.weekday()) % 7
        day = local.date() + timedelta(days=ahead or (7 if m.group(0).lower().startswith("next") else 0))
    elif m.group("tom"):
        day = local.date() + timedelta(days=1)
    elif m.group("tonight"):
        day = local.date()
    else:
        mon, year = m.group("mon") or m.group("mon3"), m.group("yr") or m.group("yr3")   # CAP4 N3: "on 3 March 2027", "on the 5th of May"
        try:
            if m.group("iso"):
                day = datetime.strptime(m.group("iso"), "%Y-%m-%d").date()
                year = str(day.year)
            else:
                day = local.date().replace(year=int(year or local.year), month=_MONTHS.index(mon.lower()[:3]) + 1 if mon else int(m.group("m2")),
                                           day=int(m.group("dom") or m.group("dom3") or m.group("d2")))
        except ValueError:
            return None
        if day < local.date() and not year:
            if (local.date() - day).days <= 60:
                return None                      # "what happened on Oct 29" is a day that was, not one to wait for
            day = day.replace(year=day.year + 1)
    hour, minute = parse_time(text, default)
    if (m.group("tonight") or part in ("evening", "night")) and hour < 12 and not re.search(r"\b(am|a\.m\.)\b", text, re.I):
        hour += 12
    if day == local.date() and (hour, minute) <= (local.hour, local.minute) and m.group("wd") and not m.group(0).lower().startswith("next"):
        day += timedelta(days=7)                 # "on Friday at 9" said Friday at 10: next Friday
    if (m.group("tonight") and not _TIME_RE.search(text) and day == local.date() and (hour, minute) <= (local.hour, local.minute)):
        soon = local + timedelta(minutes=1)      # 11fm.5: "tonight" said at 19:31 is still tonight -- a minute from now, not "already passed"
        if soon.date() == local.date():
            hour, minute = soon.hour, soon.minute
    return {"on_date": day.strftime("%Y-%m-%d"), "hour": hour, "minute": minute, "span": m.span()}


# "remind me how my last interview went" is a question about the past, not a reminder: the words after "remind me" must
# say what or when ("to", "about", "that", a day, a time, a cadence)
_REMIND_RE = re.compile(r"^(?:please )?remind me\s+(?P<rest>(?:to|about|that|on|in|at|tomorrow|tonight|this|next|every|each|later|daily|weekly)\b.+)$", re.I)


def parse_reminder(goal: str, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """11dw: "remind me on Friday at 9 to call the ISP" / "remind me to check the server logs in 3 days" / "remind me every
    Monday at 8 to back up" -> the words to say, and when."""
    text = re.sub(r"\s+", " ", str(goal or "")).strip().rstrip(".!")
    m = _REMIND_RE.match(text)
    if not m:
        return None
    rest = m.group("rest")
    cad = _CADENCE_RE.search(rest)
    once = None if cad else once_of(rest, now)
    if not cad and not once:
        return {"action": "remind_when"}
    span = cad.span() if cad else once["span"]
    what = (rest[:span[0]] + " " + rest[span[1]:])
    what = _TIME_RE.sub(" ", what)
    what = re.sub(r"^\s*(?:to|about|that)\b\s*", "", re.sub(r"\s+", " ", what).strip(" ,;:"), flags=re.I)
    what = re.sub(r"^(?:at|on)\s+|\s+(?:at|on)$", "", what, flags=re.I).strip(" ,;:")
    what = re.sub(r"^(?:to|about|that)\s+", "", what, flags=re.I).strip()
    if len(what) < 2:
        return {"action": "remind_when"}
    out: Dict[str, Any] = {"action": "remind", "what": what[:300]}
    if cad:
        cadence, weekday, default_hour = cadence_of(cad.group(0))
        hour, minute = parse_time(rest, default_hour)
        out.update(cadence=cadence, weekday=weekday, hour=hour, minute=minute, on_date="")
    else:
        out.update(cadence="once", weekday=-1, hour=once["hour"], minute=once["minute"], on_date=once["on_date"])
    return out


async def remind_scheduled(ports: Any, event: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The registered action for a reminder row: say the owner's own words back at the time he asked."""
    words = str((event or {}).get("goal") or "").strip()
    return {"ok": True, "summary": f"Reminded: {words}"[:300], "notify": f"Reminder: {words}"[:400]}


def cadence_of(word: str) -> Tuple[str, int, int]:
    """(cadence, weekday or -1, default hour) for the words that said when. 11dm: a named day is weekly on it;
    "weekly" alone is Monday."""
    w = str(word or "").lower()
    default = 19 if ("night" in w or "evening" in w) else 7
    for i, day in enumerate(DAYS):
        if day in w:
            return "weekly", i, default
    if "week" in w and "weekday" not in w:
        return "weekly", 0, default
    if "hour" in w:
        return "hourly", -1, 7
    if "weekday" in w:
        return "weekdays", -1, default
    return "daily", -1, default


def compile_schedule(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_schedule_request(goal)
    if not parsed:
        return None
    needed = ACTION_PHRASES.get(str(parsed.get("target") or ""), ("", None, ""))[2]
    if parsed["action"] == "add" and needed and needed not in {str(t).lower() for t in (host_tools_set or set())}:
        parsed = {"action": "unavailable", "target": parsed["target"], "tool": needed}
    return {"workflow": "schedule.manage", "evidence": "captured", "terminal": True, "inputs": parsed,
            "steps": [{"tool": "__schedule__", "args": parsed}]}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    if not db:
        return {"key": "schedule", "ok": False, "result": {}, "public": {}, "summary": "No memory database is configured."}
    what = args.get("action")
    if what == "unavailable":
        label = ACTION_PHRASES.get(str(args.get("target") or ""), ("that",))[0]
        msg = (f"I can't {label} on this host yet: the '{args.get('tool')}' tool isn't enabled. "
               "Enable it in .env (see REQUIREMENTS 11ca) and ask again.")
        return {"key": "schedule", "ok": False, "result": {"unavailable": args.get("tool")}, "public": {"unavailable": args.get("tool")}, "summary": msg}
    if what == "remind_when":
        return {"key": "schedule", "ok": False, "result": {}, "public": {},
                "summary": "When? Say, for example, \"remind me tomorrow at 9 to call the ISP\" or \"remind me every Monday at 8 to back up\"."}
    if what == "remind":
        _tz, tz_name = configured_timezone()
        words = str(args.get("what") or "")
        try:
            added = add_schedule(db, goal_action(words + "|" + str(args.get("on_date") or args.get("cadence")), "remind"), str(args.get("cadence") or "once"),
                                 int(args.get("hour") or 0), int(args.get("minute") or 0), tz_name, label=f"remind you: {words}"[:160],
                                 goal=words, weekday=int(args.get("weekday", -1)), on_date=str(args.get("on_date") or ""))
        except ValueError as exc:
            return {"key": "schedule", "ok": False, "result": {}, "public": {}, "summary": f"I couldn't set that reminder: {exc}."}
        row = next(r for r in list_schedules(db) if int(r["id"]) == int(added["id"]))
        msg = f"OK (schedule {added['id']}): I'll {describe(row)}. Say \"unschedule {added['id']}\" to cancel it."
        if not ticker_alive(db):
            msg += " Note: the scheduler is not running right now, so this will not fire until the service restarts."
        public = {k: added[k] for k in ("action", "cadence", "hour", "minute", "tz", "next_run", "on_date")}
        return {"key": "schedule", "ok": True, "result": public, "public": public, "summary": msg}
    if what == "list":
        rows = list_schedules(db)
        alive = ticker_alive(db)
        public = {"count": len(rows), "ticker_alive": alive}
        summary = render_schedules(rows, alive)
        if args.get("windows") and callable(getattr(ports, "execute_tool", None)):
            parsed = {"tool": "scheduled_task", "args": {"action": "list", "filter": ""}}
            try:
                reply = await ports.execute_tool(tool="scheduled_task", args=parsed["args"], timeout_seconds=120)
                ok, table = everyday.render(parsed, reply)
            except Exception as exc:  # noqa: BLE001 -- OpenFist's own schedules are still the answer
                ok, table = False, f"I couldn't read Windows' Task Scheduler: {type(exc).__name__}"
            summary = "OpenFist's own schedules: " + summary + "\n\nWindows' Task Scheduler: " + table
            public["windows_tasks"] = bool(ok)
        return {"key": "schedule", "ok": True, "result": public, "public": public, "summary": summary}
    if what == "remove":
        removed = remove_schedule(db, str(args.get("target") or ""))
        label = ACTION_PHRASES.get(str(args.get("target") or ""), ("that",))[0]
        msg = f"Done — I'll no longer {label} on a schedule." if removed else f"There was no schedule to {label}."
        public = {"removed": removed}
        return {"key": "schedule", "ok": True, "result": public, "public": public, "summary": msg}
    _tz, tz_name = configured_timezone()
    added = add_schedule(db, str(args.get("target") or ""), str(args.get("cadence") or "daily"),
                         int(args.get("hour") or 0), int(args.get("minute") or 0), tz_name, weekday=int(args.get("weekday", -1)))
    row = next(r for r in list_schedules(db) if r["action"] == added["action"])
    msg = f"Scheduled: {describe(row)}. I'll tell you when something new turns up, and if a check fails."
    if not ticker_alive(db):
        msg += " WARNING: the scheduler is not running right now (no heartbeat); this will not fire until the service restarts."
    public = {k: added[k] for k in ("action", "cadence", "hour", "minute", "tz", "next_run")}   # (id, weekday: 11dm)
    return {"key": "schedule", "ok": True, "result": public, "public": public, "summary": msg}
