"""One door for starting processes, so nothing OpenFist runs flashes a console window.

Stated 2026-09-07: "Whatever scripts openfist runs, please make sure they run minimized across
the system instead of brief pop-up windows."

Every helper, docker call, PowerShell script and screenshot probe the agent runs is a child
process, and on Windows a console child with no flags gets a console WINDOW -- a black rectangle
that blinks on the desktop, steals focus for an instant, and does it again on the next poll.
`CREATE_NO_WINDOW` is the flag that stops it.

This module is the chokepoint rather than a flag sprinkled at each call site: a test walks the
agent's source and fails if anything calls subprocess.run/Popen directly, so call site N+1 cannot
quietly reintroduce the flicker (his rule: prefer a structural guarantee to an audit).

A deliberately VISIBLE launch -- app_launch opening Notepad or Chrome for the owner -- passes
CREATE_NEW_CONSOLE (or any of the visible-console flags) and is left exactly as the caller asked.
"""
from __future__ import annotations

import contextvars
import os
import subprocess
from typing import Any, Dict, Optional

# 11fj.6 (S7): secrets by handle reach ONE process through its environment. The caller sets this around the spawn
# (secret_vault.resolve gives the variables); every child started through this door inside that context gets them,
# and nothing else does -- the agent's own environment never holds a secret.
CHILD_ENV: "contextvars.ContextVar[Optional[Dict[str, str]]]" = contextvars.ContextVar("openfist_child_env", default=None)


def child_env(base: Optional[Dict[str, str]] = None) -> Optional[Dict[str, str]]:
    """The environment for a child: `base` (or the agent's) plus this context's secrets; None when there are none."""
    extra = CHILD_ENV.get()
    if not extra:
        return base
    env = dict(base if base is not None else os.environ)
    env.update(extra)
    return env

IS_WINDOWS = os.name == "nt"

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)

# Windows ignores CREATE_NO_WINDOW when either of these is also set, so a caller that asked for a
# visible console keeps it and a caller that asked to detach gets the quiet equivalent instead.
_VISIBLE_CONSOLE_FLAGS = CREATE_NEW_CONSOLE


def quiet_creationflags(existing: int = 0) -> int:
    """The flags to spawn with: silent, unless the caller explicitly wanted a visible console."""
    if not IS_WINDOWS:
        return existing
    if existing & _VISIBLE_CONSOLE_FLAGS:
        return existing               # an intentional visible launch: leave it alone
    if existing & DETACHED_PROCESS:
        # DETACHED_PROCESS suppresses CREATE_NO_WINDOW; the quiet way to outlive the parent is
        # CREATE_NO_WINDOW with its own process group.
        existing = (existing & ~DETACHED_PROCESS) | CREATE_NEW_PROCESS_GROUP
    return existing | CREATE_NO_WINDOW


def quiet_kwargs(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(kwargs)
    # 10aw (host-control.log.2, 2026-12-05 20:11): a text-mode child decoded with the console code page (cp1252) died
    # in subprocess's reader thread on byte 0x81 and its output was lost. Text from a child is read as UTF-8, and a
    # byte that is not UTF-8 becomes U+FFFD instead of an exception -- unless the caller named an encoding.
    if out.get("text") or out.get("universal_newlines"):
        out.setdefault("encoding", "utf-8")
        out.setdefault("errors", "replace")
    if CHILD_ENV.get():
        out["env"] = child_env(out.get("env"))
    out["creationflags"] = quiet_creationflags(int(out.get("creationflags", 0) or 0))
    if not IS_WINDOWS:
        out.pop("creationflags", None)
    return out


def quiet_run(*args: Any, **kwargs: Any) -> "subprocess.CompletedProcess":
    """subprocess.run that never flashes a window."""
    return subprocess.run(*args, **quiet_kwargs(kwargs))  # noqa: S603


def quiet_popen(*args: Any, **kwargs: Any) -> "subprocess.Popen":
    """subprocess.Popen that never flashes a window."""
    return subprocess.Popen(*args, **quiet_kwargs(kwargs))  # noqa: S603
