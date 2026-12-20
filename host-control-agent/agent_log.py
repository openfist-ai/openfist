"""agent_log.py -- the host agent's own record: who it is this boot, and one timed line per call (W1: F2, F13, F15).

F2 (wishlist, 2026-11-12): start-host-control.ps1 deleted the log before every start, so the restart after a crash
erased the crash -- the project's first rule is "read the logs", and after the 01:27 outage there was nothing to read.
And the lines that were there (`"POST /control HTTP/1.1" 200 OK`) had no time, no tool, no duration, no caller.

Now:
  * the start script ROTATES the log (host-control.log -> .1 ... .9) instead of deleting it;
  * every line the agent writes starts with its UTC time (`install_line_stamps`), tracebacks included, whichever
    launcher started it (the .ps1, the .sh, launchd) -- the stamp is the agent's, not the launcher's;
  * one structured line per call (`call_line`): time, request id, key id, source, tool, duration, status, job id.
    Never the arguments, never the owner's words;
  * one BOOT line at start: boot id, pid, version, bind address, key id.

F13: PowerShell 5.1 turns every line a native program writes to stderr into an ErrorRecord, so a log read through
the start script showed "NativeCommandError" at every start. The stamped writer sends stderr's lines down stdout, so
the launcher's pipe only ever sees plain text.

F15: a caller polling a job could not tell the agent had restarted under it. BOOT_ID / BOOT_STARTED identify this
process; every reply carries them.
"""
from __future__ import annotations

import hashlib
import io
import os
import secrets
import sys
import threading
import time
from typing import Any, Dict, Optional

BOOT_ID = secrets.token_hex(6)
BOOT_STARTED = time.time()


def utc_stamp(t: Optional[float] = None) -> str:
    t = time.time() if t is None else t
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int((t % 1) * 1000):03d}Z"


def boot_info() -> Dict[str, Any]:
    return {"id": BOOT_ID, "started": utc_stamp(BOOT_STARTED), "pid": os.getpid()}


def key_id(key: Optional[str]) -> str:
    """A key named without being shown: the first 6 hex of its sha256 (S6 will give keys real names)."""
    k = str(key or "").strip()
    return ("k:" + hashlib.sha256(k.encode("utf-8")).hexdigest()[:6]) if k else "none"


def _clean(value: Any, limit: int = 80) -> str:
    text = str(value if value is not None else "-")
    text = "".join(ch if ch.isprintable() and not ch.isspace() else "_" for ch in text)
    return text[:limit] or "-"


# 11fm.2: the community bot's poll is a heartbeat every few seconds (about 21,000 lines a day); it is logged only when it
# fails, so the log stays readable. Its questions are counted in the service's egress log instead.
QUIET_OK_TOOLS = {"discord_poll"}


def should_log_call(method: str, path: str, tool: str, status: int) -> bool:
    if method == "GET" and path == "/health":
        return False
    return not (tool in QUIET_OK_TOOLS and int(status) < 400)


def call_line(*, req: str, key: str, src: str, method: str, path: str, status: int, ms: float,
              tool: str = "", job: str = "", why: Any = "") -> str:
    parts = [f"CALL req={_clean(req, 16)}", f"key={_clean(key, 12)}", f"src={_clean(src, 46)}",
             f"{_clean(method, 8)} {_clean(path, 60)}"]
    if tool:
        parts.append(f"tool={_clean(tool, 40)}")
    parts.append(f"status={int(status)}")
    parts.append(f"ms={int(round(ms))}")
    if job:
        parts.append(f"job={_clean(job, 32)}")
    if why:                                   # 10bj GA1: a refusal says why, so every guard can be judged by its records
        parts.append(f"why={_clean(why, 160)}")
    return " ".join(parts)


def boot_line(*, version: str, host: str, port: int, key: Optional[str], note: str = "") -> str:
    line = (f"BOOT id={BOOT_ID} pid={os.getpid()} version={_clean(version, 40)} bind={_clean(host, 46)}:{int(port)} "
            f"key={key_id(key)} python={sys.version.split()[0]}")
    return line + (f" {note}" if note else "")


class StampedLines(io.TextIOBase):
    """A text stream that starts every line with the UTC time, and writes to `target` (stdout for both streams)."""

    def __init__(self, target: Any) -> None:
        super().__init__()
        self._target = target
        self._lock = threading.Lock()
        self._at_line_start = True

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:  # type: ignore[override]
        if not text:
            return 0
        with self._lock:
            out = []
            for piece in str(text).splitlines(keepends=True):
                if self._at_line_start:
                    out.append(utc_stamp() + " ")
                out.append(piece)
                self._at_line_start = piece.endswith(("\n", "\r"))
            try:
                self._target.write("".join(out))
                if self._at_line_start:
                    self._target.flush()
            except (OSError, ValueError):
                pass
        return len(text)

    def flush(self) -> None:
        try:
            self._target.flush()
        except (OSError, ValueError):
            pass

    def isatty(self) -> bool:
        return False

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return getattr(self._target, "encoding", "utf-8") or "utf-8"


def install_line_stamps() -> bool:
    """Stamp every line the agent prints; stderr joins stdout (F13). Idempotent. Only for the running agent."""
    if isinstance(sys.stdout, StampedLines):
        return False
    target = sys.stdout if sys.stdout is not None else sys.__stdout__
    if target is None:
        return False
    try:
        target.reconfigure(errors="replace")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass
    stamped = StampedLines(target)
    sys.stdout = stamped  # type: ignore[assignment]
    sys.stderr = stamped  # type: ignore[assignment]
    return True


def uvicorn_log_config() -> Dict[str, Any]:
    """uvicorn's own lines through the stamped stdout, without its default (timeless) access lines: the agent writes
    one CALL line per request instead."""
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"plain": {"format": "%(levelname)s %(name)s: %(message)s"}},
        "handlers": {"out": {"class": "logging.StreamHandler", "formatter": "plain", "stream": "ext://sys.stdout"}},
        "loggers": {
            "uvicorn": {"handlers": ["out"], "level": "INFO", "propagate": False},
            "uvicorn.error": {"handlers": ["out"], "level": "INFO", "propagate": False},
            "uvicorn.access": {"handlers": [], "level": "WARNING", "propagate": False},
        },
        "root": {"handlers": ["out"], "level": "WARNING"},
    }
