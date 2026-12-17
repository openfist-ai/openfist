"""
10bg CAP2 C2: `window_arrange`, windows put side by side and read back.

"Open Calculator and Notepad side by side, ..." compiled clause by clause (openfist-service/desktop_clauses.py) needs one
host call that tiles the windows OpenFist just opened. This module is that call:

- `columns(work, n)`: the work area (the monitor's, without the taskbar) cut into n equal columns. Pure, tested.
- `fits(target, got, tol)`: a window's visible frame is where it was put, within `tol` pixels. Pure, tested.
- `arrange_side_by_side(handles)`: Windows only. Each window restored if maximised or minimised (a maximised window
  ignores a move), moved to its column on the monitor of the first window, then corrected for the invisible resize
  border Windows 10/11 draws around a frame (the DWM extended frame bounds), so the visible frames meet edge to edge.
  Then every frame is read back: a window that would not take its column (an app with a minimum width wider than half
  the screen) is reported as not arranged, never claimed.
- `handle_window_arrange(args, arrange)`: the tool's argument checks; `ArrangeError` carries a plain reason.
"""
from __future__ import annotations

import sys
import time
from typing import Any, Callable, Dict, List, Sequence, Tuple

Rect = Tuple[int, int, int, int]   # left, top, right, bottom

LAYOUTS = ("side_by_side",)
MAX_WINDOWS = 4
TOLERANCE_PX = 16   # a frame within this of its column counts as placed (rounding, a 1-2 px shadow, DPI scaling)


class ArrangeError(Exception):
    """The arrangement was refused or did not take; the message says why in plain words."""


def columns(work: Rect, n: int) -> List[Rect]:
    """The work area cut into n columns of equal width, left to right; the last takes any remainder."""
    left, top, right, bottom = (int(v) for v in work)
    if n < 1 or right - left < n or bottom <= top:
        raise ArrangeError(f"cannot cut a {right - left}x{bottom - top} work area into {n} columns")
    width = (right - left) // n
    out = []
    for i in range(n):
        l = left + i * width
        out.append((l, top, right if i == n - 1 else l + width, bottom))
    return out


def fits(target: Rect, got: Rect, tol: int = TOLERANCE_PX) -> bool:
    """True when every edge of `got` is within `tol` pixels of `target`'s."""
    return all(abs(int(a) - int(b)) <= tol for a, b in zip(target, got))


def handle_window_arrange(args: Dict[str, Any], arrange: Callable[[List[int]], Dict[str, Any]]) -> Dict[str, Any]:
    """Check the arguments, then arrange. `arrange` is the platform's (arrange_side_by_side on Windows)."""
    layout = str(args.get("layout") or "side_by_side").strip().lower()
    if layout not in LAYOUTS:
        raise ArrangeError(f"layout '{layout}' is not one window_arrange does (it does: {', '.join(LAYOUTS)})")
    raw = args.get("window_handles")
    if not isinstance(raw, (list, tuple)):
        raise ArrangeError("window_arrange needs window_handles: a list of two to four window handles, left to right")
    try:
        handles = [int(h) for h in raw]
    except (TypeError, ValueError):
        raise ArrangeError("window_handles must be whole numbers (the window_handle window_wait or window_list gave)") from None
    if not 2 <= len(handles) <= MAX_WINDOWS or any(h <= 0 for h in handles) or len(set(handles)) != len(handles):
        raise ArrangeError(f"window_arrange needs two to {MAX_WINDOWS} different non-zero window handles, got {handles}")
    return {"ok": True, "layout": layout, **arrange(handles)}


# ---- Windows ------------------------------------------------------------------------------------------------------

SW_RESTORE = 9
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
MONITOR_DEFAULTTONEAREST = 2
DWMWA_EXTENDED_FRAME_BOUNDS = 9


def _win32():   # pragma: no cover - Windows only
    import ctypes
    import ctypes.wintypes as wt

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]

    user32 = ctypes.windll.user32
    user32.IsWindow.argtypes = [wt.HWND]
    user32.IsWindowVisible.argtypes = [wt.HWND]
    user32.IsIconic.argtypes = [wt.HWND]
    user32.IsZoomed.argtypes = [wt.HWND]
    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
    user32.MonitorFromWindow.restype = wt.HANDLE
    user32.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.POINTER(MONITORINFO)]
    dwm = ctypes.windll.dwmapi
    return ctypes, wt, user32, dwm, MONITORINFO


def arrange_side_by_side(handles: Sequence[int], settle_s: float = 0.15) -> Dict[str, Any]:   # pragma: no cover - Windows only
    if not sys.platform.startswith("win"):
        raise ArrangeError("window_arrange is Windows-only for now")
    ctypes, wt, user32, dwm, MONITORINFO = _win32()

    def window_rect(h) -> Rect:
        r = wt.RECT()
        if not user32.GetWindowRect(wt.HWND(h), ctypes.byref(r)):
            raise ArrangeError(f"could not read window {h}'s position")
        return (r.left, r.top, r.right, r.bottom)

    def frame_rect(h) -> Rect:
        """The visible frame (no invisible resize border); the window rect when DWM cannot say."""
        r = wt.RECT()
        if dwm.DwmGetWindowAttribute(wt.HWND(h), DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), ctypes.sizeof(r)) == 0:
            return (r.left, r.top, r.right, r.bottom)
        return window_rect(h)

    for h in handles:
        if not user32.IsWindow(wt.HWND(h)) or not user32.IsWindowVisible(wt.HWND(h)):
            raise ArrangeError(f"window {h} is not an open, visible window (it may have closed)")
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    if not user32.GetMonitorInfoW(user32.MonitorFromWindow(wt.HWND(handles[0]), MONITOR_DEFAULTTONEAREST), ctypes.byref(info)):
        raise ArrangeError("could not read the monitor's work area")
    work = (info.rcWork.left, info.rcWork.top, info.rcWork.right, info.rcWork.bottom)
    targets = columns(work, len(handles))

    def place(h, rect: Rect) -> None:
        l, t, r, b = rect
        if not user32.SetWindowPos(wt.HWND(h), None, l, t, r - l, b - t, SWP_NOZORDER | SWP_NOACTIVATE):
            raise ArrangeError(f"Windows refused to move window {h}")

    for h, target in zip(handles, targets):
        if user32.IsIconic(wt.HWND(h)) or user32.IsZoomed(wt.HWND(h)):
            user32.ShowWindow(wt.HWND(h), SW_RESTORE)
        place(h, target)
    time.sleep(settle_s)
    # The invisible border: the window rect is wider than what is seen. Grow the rect by it so the frames tile.
    for h, target in zip(handles, targets):
        win, frame = window_rect(h), frame_rect(h)
        border = (frame[0] - win[0], frame[1] - win[1], win[2] - frame[2], win[3] - frame[3])
        if any(border) and all(0 <= v <= 32 for v in border):
            place(h, (target[0] - border[0], target[1] - border[1], target[2] + border[2], target[3] + border[3]))
    time.sleep(settle_s)
    rows, wrong = [], []
    for h, target in zip(handles, targets):
        got = frame_rect(h)
        rows.append({"window_handle": int(h), "target": list(target), "frame": list(got)})
        if not fits(target, got):
            wrong.append(f"window {h} is at {list(got)}, not its column {list(target)} (the app may not shrink that far)")
    if wrong:
        raise ArrangeError("; ".join(wrong))
    return {"work_area": list(work), "windows": rows}
