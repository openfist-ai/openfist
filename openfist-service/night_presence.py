"""night_presence.py -- wishlist E1's other half (REQUIREMENTS 11fj.15): a night shift starts when the owner is away.

11ff scheduled "work on X overnight" for OPENFIST_NIGHT_START (23:00 by default). The wishlist's E1 says the hours the
owner is away -- A2 (owner presence, on the host) knows them. So a night shift that is still waiting starts EARLY when,
after OPENFIST_NIGHT_EARLIEST (21:00, his clock, on that shift's night), the host says he is away and has been for
OPENFIST_NIGHT_AWAY_MINUTES (45): no keyboard or mouse input that long, and nothing playing. An unknown idle time is not
"away". It never starts earlier than that hour, and the clock is still the latest it starts. Presence is asked at most
every 5 minutes, only while a night shift is waiting inside its early window.
"""
import os
import re
import sqlite3
import sqlite_conn
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

LABEL = "night shift: "
ASK_EVERY_S = 300
_STATE: Dict[str, Any] = {"asked": 0.0}


def earliest() -> tuple:
    m = re.match(r"^(\d{1,2}):(\d{2})$", os.getenv("OPENFIST_NIGHT_EARLIEST", "21:00").strip())
    return (int(m.group(1)) % 24, int(m.group(2)) % 60) if m else (21, 0)


def away_minutes() -> float:
    try:
        return max(5.0, float(os.getenv("OPENFIST_NIGHT_AWAY_MINUTES", "45")))
    except ValueError:
        return 45.0


def iso(dt: datetime) -> str:
    """The scheduler's own stamp format (it compares next_run as text)."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def window_opens(when: datetime, tz: Any) -> datetime:
    """The earliest the shift due at `when` may start: OPENFIST_NIGHT_EARLIEST on its own night (the evening before a
    shift that starts after midnight)."""
    h, m = earliest()
    local = when.astimezone(tz)
    opens = local.replace(hour=h, minute=m, second=0, microsecond=0)
    if opens > local:
        opens -= timedelta(days=1)
    return opens


def waiting(db_path: Any, now: datetime, tz: Any = timezone.utc) -> List[Dict[str, Any]]:
    """Night shifts not yet started whose time is still ahead and whose early window is open now."""
    try:
        with sqlite_conn.connect(str(db_path), timeout=10) as c:
            rows = c.execute("SELECT id, label, next_run FROM schedules WHERE enabled=1 AND cadence='once' AND label LIKE ?",
                             (LABEL + "%",)).fetchall()
    except sqlite3.Error:
        return []
    out = []
    for rid, label, nxt in rows:
        try:
            when = datetime.fromisoformat(str(nxt).replace("Z", "+00:00"))
        except ValueError:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if now < when and window_opens(when, tz) <= now:
            out.append({"id": rid, "label": label, "next_run": when})
    return out


def presence_reply(presence: Any) -> Dict[str, Any]:
    """The host's owner_presence answer out of whatever envelope carried it. Through the runner it arrives three deep
    (runner {result: host {result: presence}}); asked straight it is one or two deep. Unwrapping only one level made
    every runner-carried answer look "not away", so the self-improvement night and early night shifts never started
    (found 2026-12-09: the first real night sat armed while the host said away for hours)."""
    node = presence
    for _ in range(4):
        if not isinstance(node, dict):
            return {}
        if "level" in node or "idle_seconds" in node:
            return node
        node = node.get("result")
    return {}


def is_away(presence: Dict[str, Any]) -> bool:
    p = presence_reply(presence)
    if not p or p.get("playing") or str(p.get("level") or "") != "away":
        return False
    try:
        return p.get("idle_seconds") is not None and float(p["idle_seconds"]) >= away_minutes() * 60
    except (TypeError, ValueError):
        return False


async def maybe_start_early(db_path: Any, ports: Any, tz: Any, now: Optional[datetime] = None) -> List[int]:
    """Bring waiting night shifts forward to now when he is away inside their window. Returns the schedule ids moved."""
    now = now or datetime.now(timezone.utc)
    rows = waiting(db_path, now, tz)
    if not rows or (now.timestamp() - float(_STATE["asked"])) < ASK_EVERY_S:
        return []
    _STATE["asked"] = now.timestamp()
    try:
        presence = await ports.execute_tool(tool="owner_presence", args={}, timeout_seconds=20)
    except Exception:  # noqa: BLE001 -- no presence, the clock decides as before
        return []
    if not is_away(presence):
        return []
    moved = []
    with sqlite_conn.connect(str(db_path), timeout=10) as c:
        for r in rows:
            c.execute("UPDATE schedules SET next_run=? WHERE id=? AND enabled=1", (iso(now), r["id"]))
            moved.append(int(r["id"]))
    return moved
