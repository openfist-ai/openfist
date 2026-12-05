"""owner_presence.py -- is the owner using this PC right now, and how much (wishlist W2.3: A2, F4).

F4 (wishlist, 2026-11-12): before every build the outside agent ran its own procs2.ps1 to see whether the owner was
playing -- "LanternQuest or Godot processes not started by me mean the owner is playing: no builds then". A caller should not
have to invent that. The agent answers it, in three levels:

  * `playing` -- a fullscreen window is in front, or a process on the owner's "I'm playing" list is running and was
    NOT started by an OpenFist job (the same game run by a job's look is work, not play);
  * `present` -- recent keyboard or mouse input;
  * `away`    -- neither.

A job started with `yield_to_owner` waits while he is `playing` and runs at below-normal priority while he is
`present` (holds.py decides). The list is the owner's (`OPENFIST_OWNER_PLAYING_PROCESSES`, or `playing` in
`data/owner-presence.json`), names with `*` wildcards, never anything built in: OpenFist does not know his games.
The decision is pure (`judge`); the probes that feed it are the only OS-specific part.
"""
from __future__ import annotations

import fnmatch
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

IS_WINDOWS = sys.platform.startswith("win")
DEFAULT_IDLE_SECONDS = 120.0


def playing_list(env_value: Optional[str] = None, config_path: Optional[Path] = None) -> List[str]:
    """The owner's "I'm playing" process names: the env list plus the config file's, lower-cased, de-duplicated."""
    names: List[str] = []
    raw = os.getenv("OPENFIST_OWNER_PLAYING_PROCESSES", "") if env_value is None else env_value
    names += [n.strip() for n in str(raw or "").replace(";", ",").split(",") if n.strip()]
    if config_path is not None:
        try:
            data = json.loads(Path(config_path).read_text(encoding="utf-8"))
            names += [str(n).strip() for n in (data.get("playing") or []) if str(n).strip()]
        except (OSError, ValueError, AttributeError):
            pass
    return list(dict.fromkeys(n.lower() for n in names))


def idle_threshold(config_path: Optional[Path] = None) -> float:
    try:
        return float(os.getenv("OPENFIST_OWNER_IDLE_SECONDS", "") or json.loads(Path(config_path).read_text(encoding="utf-8")).get("idle_seconds"))
    except (OSError, ValueError, TypeError, AttributeError):
        return DEFAULT_IDLE_SECONDS


def _matches(name: str, patterns: Iterable[str]) -> bool:
    n = str(name or "").lower()
    stem = n[:-4] if n.endswith(".exe") else n
    for p in patterns:
        p = p.lower()
        if fnmatch.fnmatch(n, p) or fnmatch.fnmatch(stem, p) or fnmatch.fnmatch(stem, p[:-4] if p.endswith(".exe") else p):
            return True
    return False


def judge(*, idle_seconds: Optional[float], fullscreen: Optional[str], processes: List[Dict[str, Any]],
          job_pids: Set[int], playing: List[str], idle_limit: float = DEFAULT_IDLE_SECONDS) -> Dict[str, Any]:
    """The level and the reasons, from what the probes saw. Pure."""
    reasons: List[str] = []
    games = [p for p in processes if _matches(p.get("name", ""), playing) and int(p.get("pid", 0)) not in job_pids]
    if games:
        reasons.append("running: " + ", ".join(sorted({g["name"] for g in games})))
    if fullscreen:
        reasons.append(f"fullscreen: {fullscreen}")
    if reasons:
        level = "playing"
    elif idle_seconds is not None and idle_seconds < idle_limit:
        level, reasons = "present", [f"input {int(idle_seconds)} s ago"]
    else:
        level = "away"
        reasons = [f"no input for {int(idle_seconds)} s" if idle_seconds is not None else "input idle time unknown"]
    return {"level": level, "active": level != "away", "playing": level == "playing", "reasons": reasons,
            "idle_seconds": None if idle_seconds is None else round(float(idle_seconds), 1),
            "playing_list": list(playing), "ignored_job_processes": sorted({p["name"] for p in processes
                                                                           if _matches(p.get("name", ""), playing) and int(p.get("pid", 0)) in job_pids})}


if IS_WINDOWS:  # pragma: no cover - probes, exercised on the PC
    import ctypes
    from ctypes import wintypes

    _u32 = ctypes.WinDLL("user32", use_last_error=True)

    class _RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", _RECT), ("rcWork", _RECT), ("dwFlags", wintypes.DWORD)]

    _u32.GetForegroundWindow.restype = wintypes.HWND
    _u32.MonitorFromWindow.restype = wintypes.HANDLE
    _u32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    _u32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MONITORINFO)]
    _u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    _u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _SHELL_CLASSES = {"progman", "workerw", "shell_traywnd", "windows.ui.core.corewindow"}

    def fullscreen_window() -> Optional[str]:
        """The title of a foreground window that covers its whole monitor (a game, a fullscreen video), else None."""
        hwnd = _u32.GetForegroundWindow()
        if not hwnd:
            return None
        cls = ctypes.create_unicode_buffer(256)
        _u32.GetClassNameW(hwnd, cls, 256)
        if cls.value.lower() in _SHELL_CLASSES:
            return None
        rect, mi = _RECT(), _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not _u32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        if not _u32.GetMonitorInfoW(_u32.MonitorFromWindow(hwnd, 2), ctypes.byref(mi)):
            return None
        m = mi.rcMonitor
        if rect.left <= m.left and rect.top <= m.top and rect.right >= m.right and rect.bottom >= m.bottom:
            title = ctypes.create_unicode_buffer(256)
            _u32.GetWindowTextW(hwnd, title, 256)
            return title.value or cls.value or "a fullscreen window"
        return None
else:
    def fullscreen_window() -> Optional[str]:
        return None
