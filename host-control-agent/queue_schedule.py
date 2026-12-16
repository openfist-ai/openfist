"""queue_schedule.py -- 10bf QR1 part 3 (REQUIREMENTS 11gd.4, PLAN 10bf): OpenFist starts its own queue runs.

The owner, 2026-12-16: "What I want is openfist to self improve with Claude's API key most of all." Parts 1-2 gave the
host a door (`queue_runs.start`: headless Claude Code in the repo on the stored Anthropic key, behind the guard); this
is the clock that knocks on it, so the queue no longer needs a claude.ai worker (or the owner) to start a run.

One tick, about every five minutes, in the production agent only (a staging agent never schedules):
  1. off unless OPENFIST_QUEUE_EVERY_HOURS is a number of hours (0 or empty = off, the default: a run spends the
     install owner's API money, so it is opt-in; on the owner's PC it is set in `.env` at his words, 11gd.4);
  2. a run that has ended but whose outcome was never read gets it read (`queue_runs.result`): its real cost replaces
     its whole budget in the month's spend, and the red streak below sees it;
  3. paused while the last RED_PAUSE ended runs were all red (a run that cannot finish must not spend the month away
     one run every few hours); a run started by hand (`queue_start`) that ends green ends the pause;
  4. not due until EVERY hours after the last run's start (any run: by hand, by the schedule);
  5. then `queue_runs.start(by="schedule")`, which is the only door: the lock, the quiet hours, other host jobs, an
     open Claude Code session, the monthly cap and the game check all apply as they do to a start by hand, and a
     start that would wait starts nothing (the next tick asks again).
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Optional

import queue_runs

EVERY_SETTING = "OPENFIST_QUEUE_EVERY_HOURS"
EVERY_MIN, EVERY_MAX = 1.0, 48.0
RED_PAUSE = 2                  # this many red runs in a row pause the schedule
FIRST_SECONDS = 600            # after the agent starts, wait before the first tick (a restart is often a run's last act)
TICK_SECONDS = 300


def every_hours() -> float:
    """The schedule's period in hours, or 0.0 when it is off (unset, 0, not a number, or out of range)."""
    raw = queue_runs._setting(EVERY_SETTING, "")
    try:
        hours = float(raw) if raw else 0.0
    except ValueError:
        return 0.0
    if hours <= 0:
        return 0.0
    return min(max(hours, EVERY_MIN), EVERY_MAX)


def _ordered(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(queue_runs.runs_by_id(records).values(), key=lambda r: float(r.get("started") or 0))


def red_streak(runs: List[Dict[str, Any]]) -> int:
    """How many of the newest ended runs, in a row, were red (a run not yet ended neither breaks nor adds to it)."""
    streak = 0
    for run in reversed(runs):
        if not run.get("ended"):
            continue
        if run.get("green"):
            break
        streak += 1
    return streak


class Schedule:
    def __init__(self) -> None:
        self.last: Dict[str, Any] = {}
        self._lock = threading.Lock()

    def read_outcomes(self, runs: List[Dict[str, Any]]) -> int:
        """Read the outcome of every run whose job has ended and whose outcome was never read; how many were read."""
        read = 0
        for run in runs:
            if run.get("ended"):
                continue
            try:
                out = queue_runs.result(str(run.get("id") or ""))
            except Exception:  # noqa: BLE001 - one unreadable run does not stop the schedule
                continue
            if not out.get("running"):
                read += 1
        return read

    def tick(self, now: Optional[float] = None) -> Dict[str, Any]:
        """One decision; never raises. 'acted' is True only when a run was started."""
        with self._lock:
            now = float(now if now is not None else queue_runs._CTX["now"]())
            decision = self._decide(now)
            decision["at"] = now
            self.last = decision
            return dict(decision)

    def _decide(self, now: float) -> Dict[str, Any]:
        every = every_hours()
        if not every:
            return {"acted": False, "state": "off", "why": f"{EVERY_SETTING} is not set"}
        try:
            runs = _ordered(queue_runs.read_runs())
            if self.read_outcomes(runs):
                runs = _ordered(queue_runs.read_runs())
            streak = red_streak(runs)
            if streak >= RED_PAUSE:
                return {"acted": False, "state": "paused", "every_hours": every,
                        "why": f"the last {streak} queue runs were red; a run started by hand that ends green resumes it"}
            last_start = max((float(r.get("started") or 0) for r in runs), default=0.0)
            due = last_start + every * 3600.0
            if now < due:
                return {"acted": False, "state": "waiting", "every_hours": every, "next_due": due,
                        "why": f"not due: the last run started {(now - last_start) / 3600.0:.1f} hours ago"}
            out = queue_runs.start(by="schedule")
        except Exception as exc:  # noqa: BLE001 - a tick that cannot decide starts nothing; the next one asks again
            return {"acted": False, "state": "error", "every_hours": every, "why": str(exc)[:200]}
        if out.get("started"):
            return {"acted": True, "state": "started", "every_hours": every, "id": out.get("id"), "job": out.get("job")}
        return {"acted": False, "state": "due", "every_hours": every, "why": str(out.get("waits") or "")[:200]}

    def status(self) -> Dict[str, Any]:
        return {"every_hours": every_hours(), "red_pause": RED_PAUSE, "last_tick": dict(self.last)}

    def run_forever(self, stop: threading.Event, sleep: Optional[Callable[[float], bool]] = None) -> None:
        wait = sleep or stop.wait
        if wait(FIRST_SECONDS):
            return
        while True:
            self.tick()
            if wait(TICK_SECONDS):
                return

    def start_in_background(self, stop: threading.Event) -> None:
        threading.Thread(target=self.run_forever, args=(stop,), name="openfist-queue-schedule", daemon=True).start()


SCHEDULE = Schedule()
