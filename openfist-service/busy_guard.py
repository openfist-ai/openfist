"""busy_guard.py -- 11fz (PLAN 10ba NG1): the self-improvement night waits for other work on the host.

The owner, 2026-12-08: "Will this interfere with long running Claude code instances already running on Claude code
overnight?" The answer is no, by rule: the night does not start, and the cycle does not restart the service, while
any host job that is not the night's own is running or queued -- his other sessions' long ship and capture jobs, and
the `$t = 0` chains that wait on them, are host jobs like any other. The night takes its own named hold
(`name:self-improve`) so the others can see it. Read by the service's start gate (self_loop) and by the cycle on the
host before each restart (scripts/selfimprove/loop.py); pure, no I/O.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List

NIGHT_HOLD = "name:self-improve"
NIGHT_LABEL = "self-improve night"
_OWN_RE = re.compile(r"selfimprove[\\/]+loop\.py|^self-improve\b", re.IGNORECASE)


def is_own(job: Dict[str, Any]) -> bool:
    """The night's own job: its label, or its hold."""
    holds = [str(h).lower() for h in (job.get("holds") or [])]
    return bool(_OWN_RE.search(str(job.get("label") or ""))) or NIGHT_HOLD in holds


def other_work(listing: Any) -> List[str]:
    """Labels of host jobs that are running or queued and are not the night's own."""
    node = listing if isinstance(listing, dict) else {}
    out: List[str] = []
    for job in list(node.get("jobs") or []) + list(node.get("queue") or []):
        if not isinstance(job, dict) or is_own(job):
            continue
        queued = str(job.get("state") or "").lower() in ("queued", "waiting") or "position" in job
        if job.get("running") or queued:
            out.append((str(job.get("label") or job.get("id") or "a job").strip() or "a job")[:80])
    return out


def why_busy(listing: Any) -> str:
    """'' when nothing else is going on; else why the night waits, in his words."""
    others = other_work(listing)
    if not others:
        return ""
    more = f" (and {len(others) - 1} more)" if len(others) > 1 else ""
    return f"another job is running on the host: {others[0]}{more}"
