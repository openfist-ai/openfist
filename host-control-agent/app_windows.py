"""10bg CAP4 N3b: the windows a launch opened, so that closing it closes those and nothing else.

What the records showed (the night of 12-24): "Start notepad and shut it down again" closed nothing, 8 runs of 8, and said
"then closed it". `notepad.exe` is only a starter on Windows 11: it hands over to another process and ends, so stopping
the pid `app_launch` gave stops nothing. Closing by the program's name would take his own Notepad with it (2026-09-10).

So a launch is noted with the windows that were there before it (`note`), and `close_launch` closes the ones that came
with it, asks politely, waits, and says so when a window stays. A window that was there before is never closed: a
program that opened its new document inside one of his windows is left open, and that is said.

`close_window` closes one window by its handle, for a caller Windows will not let close it itself: the night's bench is a
standard user, and a close message to a program this agent started is dropped.

The machine comes in through `Machine`, so every rule here is tested without a desktop."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Set

KEEP = 200                 # launches remembered; the oldest goes first
WAIT_S = 6.0               # a window's time to go after it was asked
EXIT_S = 4.0               # a program's time to end by itself once its last window is gone
_LOCK = threading.Lock()
_LAUNCHES: Dict[int, Dict[str, Any]] = {}


def launched(pid: int) -> bool:
    """Did this agent start that process itself?"""
    with _LOCK:
        return int(pid) in _LAUNCHES


class StillOpen(RuntimeError):
    """Nothing, or not everything, was closed; the text says what is still there."""


@dataclass
class Machine:
    windows: Callable[[], List[Dict[str, Any]]]                 # every visible window: pid, process, title, window_handle
    post_close: Callable[[int], bool]                           # WM_CLOSE to one window; False = Windows refused
    alive: Callable[[int], bool]
    stop: Callable[[int], Any]                                  # end one process
    dismiss: Callable[[int], Any] = lambda pid: None            # "Save changes?" on what OpenFist opened: Don't save
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep


def _handle(row: Dict[str, Any]) -> int:
    return int(row.get("window_handle") or 0)


def _name(value: Any) -> str:
    return str(value or "").strip().lower().removesuffix(".exe")


def handles(rows: List[Dict[str, Any]]) -> Set[int]:
    return {_handle(r) for r in rows}


def note(pid: int, names: List[str], before: Optional[Set[int]]) -> None:
    """*before* None = the windows could not be read: nothing is noted, and a close goes the old way."""
    if not pid or before is None:
        return
    with _LOCK:
        _LAUNCHES.pop(int(pid), None)
        _LAUNCHES[int(pid)] = {"names": {_name(n) for n in names}, "before": set(before)}
        while len(_LAUNCHES) > KEEP:
            _LAUNCHES.pop(next(iter(_LAUNCHES)))


def _wait_gone(m: Machine, wanted: Set[int], seconds: float) -> List[Dict[str, Any]]:
    until = m.clock() + seconds
    while True:
        left = [r for r in m.windows() if _handle(r) in wanted]
        if not left or m.clock() >= until:
            return left
        m.sleep(0.15)


def _titles(rows: List[Dict[str, Any]]) -> str:
    return ", ".join(repr(str(r.get("title") or "")[:60]) for r in rows[:4])


def _why_open(m: Machine, left: List[Dict[str, Any]]) -> str:
    """The window that stays, and what else its program shows: usually the question it is asking."""
    pids, mine = {int(r.get("pid") or 0) for r in left}, handles(left)
    asks = [r for r in m.windows() if int(r.get("pid") or 0) in pids and _handle(r) not in mine]
    return f"{_titles(left)} did not close" + (f"; its program also shows {_titles(asks)}" if asks else "")


def close_window(handle: int, m: Machine, seconds: float = WAIT_S) -> Dict[str, Any]:
    """One window, asked to close and watched until it is gone. Never a kill, never an answer to what it asks."""
    row = next((r for r in m.windows() if _handle(r) == int(handle)), None)
    if row is None:
        return {"ok": True, "window_handle": int(handle), "closed": False, "note": "that window is not open"}
    if not m.post_close(int(handle)):
        raise StillOpen(f"Windows refused to close {_titles([row])}")
    left = _wait_gone(m, {int(handle)}, seconds)
    if left:
        raise StillOpen(_why_open(m, left))
    return {"ok": True, "window_handle": int(handle), "closed": True, "process": row.get("process"), "title": row.get("title")}


def close_launch(pid: int, m: Machine) -> Optional[Dict[str, Any]]:
    """What `app_launch` started as *pid*: its own windows, or the ones its program opened since. None = this module
    knows no windows of it, and the caller stops the process as before."""
    with _LOCK:
        launch = _LAUNCHES.get(int(pid))
    if launch is None:
        return None
    rows = m.windows()
    own = [r for r in rows if int(r.get("pid") or 0) == int(pid)]
    same = [r for r in rows if _name(r.get("process")) in launch["names"]]
    new = own or [r for r in same if _handle(r) not in launch["before"]]
    if not new:
        if m.alive(int(pid)):
            return None
        if same:
            raise StillOpen(f"it opened inside a window that was already there ({_titles(same)}), so nothing was closed")
        return {"ok": True, "pid": int(pid), "windows_closed": [], "note": "it had already ended"}
    if len(new) > 1 and not own:
        raise StillOpen(f"more than one window came up since ({_titles(new)}); which of them is OpenFist's is not certain, so none was closed")
    for r in new:
        m.post_close(_handle(r))
    left = _wait_gone(m, handles(new), 1.0)
    if left:
        his = {int(r.get("pid") or 0) for r in m.windows() if _handle(r) in launch["before"]}
        for p in {int(r.get("pid") or 0) for r in left} - his:     # a question of his own window's is his to answer
            m.dismiss(p)
        left = _wait_gone(m, handles(new), WAIT_S)
    if left:
        raise StillOpen(_why_open(m, left))
    until = m.clock() + EXIT_S
    while m.alive(int(pid)) and m.clock() < until:
        m.sleep(0.2)
    if m.alive(int(pid)) and not any(int(r.get("pid") or 0) == int(pid) for r in m.windows()):
        m.stop(int(pid))                       # a program that hides in the tray when its window closes
    with _LOCK:
        _LAUNCHES.pop(int(pid), None)
    return {"ok": True, "pid": int(pid), "windows_closed": [str(r.get("title") or "")[:80] for r in new]}
