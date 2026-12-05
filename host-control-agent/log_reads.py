"""log_reads.py -- 11dt: reading logs as they grow, and the Windows event log for a time window (PLAN 10ak, pilot P1).

The 2026-10-29 outage was in the logs the whole time: the game server's console log said "DS Room Heartbeat fail"
from 22:22 and "DS Heartbeat Failing for too long, shutting down" at 22:26, and this PC's System log had a DNS
timeout at 22:20. Nothing was reading them. A watcher needs the NEW part of a log each minute (not the whole
2.7 MB file), the newest log in a folder of per-boot folders, and the event log between two times.

Read-only. Paths are resolved by the caller's resolver (the agent's readable roots); the event log is limited to
the System and Application logs.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from quiet_spawn import quiet_run

TAIL_DEFAULT = 256 * 1024
TAIL_MAX = 2 * 1024 * 1024
EVENT_LOGS = ("System", "Application")
NEWEST_DIRS = 3


def newest_file(folder: Path, name: str, depth: int = 2) -> Optional[Path]:
    """The most recently written file called `name` in `folder` or up to `depth` folders below it
    ("console.log" in a game server's logs\\logs_<stamp>\\ folders)."""
    best: Optional[Path] = None
    best_m = -1.0
    pattern = str(name or "").strip().lower()
    if not pattern:
        return None
    stack = [(Path(folder), 0)]
    while stack:
        d, lvl = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        dirs = []
        for e in entries:
            try:
                if e.is_file() and e.name.lower() == pattern:
                    m = e.stat().st_mtime
                    if m > best_m:
                        best, best_m = Path(e.path), m
                elif e.is_dir() and lvl < depth:
                    dirs.append((e.stat().st_mtime, e.name, e.path))
            except OSError:
                continue
        # only the most recently changed folders: a server's logs folder holds one folder per boot, hundreds of them
        # over a network drive, and the newest log is in one of the newest folders
        for _m, _n, path in sorted(dirs, reverse=True)[:NEWEST_DIRS]:
            stack.append((Path(path), lvl + 1))
    return best


def tail(path: Path, offset: int = -1, max_bytes: int = TAIL_DEFAULT) -> Dict[str, Any]:
    """The text of `path` from `offset` (or its last `max_bytes` when offset < 0), cut back to the last whole line,
    with the offset to ask for next time. A file shorter than the offset was replaced: read from its start."""
    p = Path(path)
    st = p.stat()
    size = int(st.st_size)
    cap = max(1024, min(int(max_bytes or TAIL_DEFAULT), TAIL_MAX))
    rotated = False
    start = int(offset) if offset is not None else -1
    if start < 0:
        start = max(0, size - cap)
    elif start > size:
        start, rotated = 0, True
    with open(p, "rb") as f:
        f.seek(start)
        data = f.read(cap)
    end = start + len(data)
    if end < size and b"\n" in data:                 # more to come: stop at a whole line
        cut = data.rfind(b"\n") + 1
        data, end = data[:cut], start + cut
    elif end >= size and data and not data.endswith(b"\n") and b"\n" in data:
        cut = data.rfind(b"\n") + 1                  # the last line is still being written: leave it for next time
        data, end = data[:cut], start + cut
    return {"ok": True, "path": str(p), "size": size, "mtime": st.st_mtime, "offset": start, "next_offset": end,
            "rotated": rotated, "more": end < size, "text": data.decode("utf-8", "replace")}


def event_log(log: str, since: str, until: str, max_events: int = 200,
              run: Optional[Callable[..., Any]] = None) -> Dict[str, Any]:
    """Windows event log entries between two local times ("2026-10-29T22:15:00"). System or Application only."""
    if os.name != "nt":
        return {"ok": False, "error": "the Windows event log exists only on Windows"}
    name = next((x for x in EVENT_LOGS if x.lower() == str(log or "System").strip().lower()), "")
    if not name:
        return {"ok": False, "error": f"only the {' and '.join(EVENT_LOGS)} logs can be read"}
    stamp = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?$")
    if not stamp.match(str(since or "")) or not stamp.match(str(until or "")):
        return {"ok": False, "error": "since/until must look like 2026-10-29T22:15:00"}
    n = max(1, min(int(max_events or 200), 500))
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        f"$e = Get-WinEvent -FilterHashtable @{{LogName='{name}'; StartTime=[datetime]'{since.replace('T', ' ')}'; "
        f"EndTime=[datetime]'{until.replace('T', ' ')}'}} -MaxEvents {n};"
        "$e | ForEach-Object { [pscustomobject]@{ at=$_.TimeCreated.ToString('o'); source=$_.ProviderName; id=$_.Id; "
        "level=$_.LevelDisplayName; text=(($_.Message -replace '\\s+',' ') + '').Substring(0, [Math]::Min(300, (($_.Message -replace '\\s+',' ') + '').Length)) } } "
        "| ConvertTo-Json -Compress"
    )
    runner = run or (lambda argv, timeout: quiet_run(argv, capture_output=True, text=True, timeout=timeout, errors="replace").stdout)
    try:
        out = runner(["powershell", "-NoProfile", "-Command", script], 60)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:200]}
    out = str(out or "").strip()
    if not out:
        return {"ok": True, "log": name, "events": []}
    try:
        data = json.loads(out)
    except ValueError:
        return {"ok": False, "error": "the event log answer could not be read"}
    events = data if isinstance(data, list) else [data]
    return {"ok": True, "log": name, "events": [e for e in events if isinstance(e, dict)]}
