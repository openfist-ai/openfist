"""
In-process Win32 window primitives via ctypes.

The PowerShell + Add-Type path compiles a C# helper on *every call* (300 ms - 1.5 s, and window_wait
polled it every 150 ms). These functions do the same work in-process in well under 5 ms and return
the same dict shapes the PowerShell versions did, so WindowsBackend can try them first and fall back.

Windows-only; importing on other platforms is safe (functions raise RuntimeError when called).
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys
import time
from typing import Any, Dict, List, Optional

IS_WINDOWS = sys.platform.startswith("win")

if IS_WINDOWS:  # pragma: no cover - exercised only on Windows
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user32.GetForegroundWindow.restype = wt.HWND
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    user32.IsWindowVisible.argtypes = [wt.HWND]
    user32.IsIconic.argtypes = [wt.HWND]
    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, ctypes.c_bool]
    user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.OpenProcess.argtypes = [wt.DWORD, ctypes.c_bool, wt.DWORD]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort), ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("u", _INPUTUNION)]


INPUT_MOUSE = 0


def _empty_mouse_input() -> bool:
    """One mouse input with no movement and no button (dwFlags 0): nothing moves, nothing is pressed, no menu opens.

    10bg CAP2 C1 (2026-12-16): Windows lets a process take the foreground when it gave the last input. Measured on the
    PC with another process giving input just before each try (evaluation/cap2-focus-probe*.json): SetForegroundWindow
    alone took the foreground 2 times in 11; this input first, then SetForegroundWindow, 11 in 11 (with the thread
    attach too, 11 in 11). The ALT tap it replaces as the second try also opens the target's menu bar (2026-10-02)."""
    try:
        inp = _INPUT(type=INPUT_MOUSE)
        return bool(user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)))
    except Exception:  # noqa: BLE001
        return False


def _foreground_is(window_handle: int, wait_s: float = 0.15) -> bool:
    deadline = time.time() + wait_s
    while True:
        if user32.GetForegroundWindow() == window_handle:
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.02)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SW_RESTORE = 9
SW_SHOW = 5
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
_DPI_SET = False


def _require_windows() -> None:
    if not IS_WINDOWS:
        raise RuntimeError("win32_fast is only available on Windows")


def set_dpi_awareness() -> bool:
    """Make this process per-monitor DPI aware so screenshot pixels == pyautogui/UIA coordinates.
    Without this, coordinates are wrong on any display above 100% scaling."""
    global _DPI_SET
    if not IS_WINDOWS or _DPI_SET:
        return _DPI_SET
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ok = bool(user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)))
        if not ok:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        _DPI_SET = True
    except Exception:  # noqa: BLE001
        try:
            user32.SetProcessDPIAware()
            _DPI_SET = True
        except Exception:  # noqa: BLE001
            _DPI_SET = False
    return _DPI_SET


def _window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _window_pid(hwnd: int) -> int:
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


_PROCESS_NAME_CACHE: Dict[int, str] = {}


def process_name_for_pid(pid: int) -> str:
    """Executable base name (without .exe) for a pid, cached; empty string if unavailable."""
    _require_windows()
    if pid in _PROCESS_NAME_CACHE:
        return _PROCESS_NAME_CACHE[pid]
    name = ""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if handle:
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wt.DWORD(1024)
            # QueryFullProcessImageNameW works for protected/UWP processes where psapi fails
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                name = os.path.splitext(os.path.basename(buf.value))[0]
        finally:
            kernel32.CloseHandle(handle)
    if len(_PROCESS_NAME_CACHE) > 4096:
        _PROCESS_NAME_CACHE.clear()
    _PROCESS_NAME_CACHE[pid] = name
    return name


def process_matches(filter_value: str, process_name: str, *, exact_only: bool = False) -> bool:
    """Does a process filter match a process name?

    Exact (case-insensitive, '.exe' stripped) match first; a bare substring match is only accepted when
    *exact_only* is False. Callers use exact_only when any exact match exists so 'notepad' never
    picks 'notepad++' when a real Notepad window is present."""
    f = (filter_value or "").strip().lower()
    if f.endswith(".exe"):
        f = f[:-4]
    p = (process_name or "").strip().lower()
    if p.endswith(".exe"):
        p = p[:-4]
    if not f:
        return True
    if f == p:
        return True
    return (not exact_only) and f in p


def _prefer_exact(rows: List[Dict[str, Any]], process_filter: str) -> List[Dict[str, Any]]:
    """Keep only exact process matches when at least one exists; otherwise keep the substring matches."""
    if not (process_filter or "").strip():
        return rows
    exact = [r for r in rows if process_matches(process_filter, str(r.get("process") or ""), exact_only=True)]
    return exact if exact else rows


def list_windows(process_filter: str = "", title_filter: str = "") -> List[Dict[str, Any]]:
    """Visible top-level windows with a title, same dict shape as the PowerShell implementation."""
    _require_windows()
    rows: List[Dict[str, Any]] = []
    pf = (process_filter or "").strip().lower()
    tf = (title_filter or "").strip().lower()

    @EnumWindowsProc
    def _cb(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
                return True
            title = _window_title(hwnd)
            if not title:
                return True
            pid = _window_pid(hwnd)
            proc = process_name_for_pid(pid)
            if pf and not process_matches(pf, proc):
                return True
            if tf and tf not in title.lower():
                return True
            rows.append({"pid": pid, "process": proc, "title": title, "window_handle": int(hwnd)})
        except Exception:  # noqa: BLE001
            pass
        return True

    user32.EnumWindows(_cb, 0)
    return _prefer_exact(rows, pf)


def get_foreground_window() -> Dict[str, Any]:
    _require_windows()
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return {"title": "", "process": "", "pid": 0, "window_handle": 0}
    pid = _window_pid(hwnd)
    return {"title": _window_title(hwnd), "process": process_name_for_pid(pid), "pid": pid, "window_handle": int(hwnd)}


def get_window_bounds(window_handle: int) -> Dict[str, Any]:
    _require_windows()
    rect = wt.RECT()
    if not user32.GetWindowRect(wt.HWND(int(window_handle)), ctypes.byref(rect)):
        raise RuntimeError("GetWindowRect failed")
    return {
        "left": rect.left, "top": rect.top, "right": rect.right, "bottom": rect.bottom,
        "width": rect.right - rect.left, "height": rect.bottom - rect.top,
    }


def focus_window(pid: Optional[int], title: str, process_name: str, window_handle: Optional[int] = None) -> Dict[str, Any]:
    """Bring a window to the foreground and *verify* it happened.

    Windows refuses SetForegroundWindow from a background process; the reliable recipe is to attach
    our input queue to the foreground thread, send a no-op ALT keypress (grants foreground rights),
    restore if minimised, then SetForegroundWindow. We return ok=False rather than pretending."""
    _require_windows()
    target: Optional[Dict[str, Any]] = None
    if window_handle:
        wins = [w for w in list_windows() if w["window_handle"] == int(window_handle)]
        target = wins[0] if wins else None
    if target is None:
        t = (title or "").strip().lower()
        p = (process_name or "").strip().lower()
        wins = list_windows()
        # pid beats title beats process; within process, an exact name wins over a substring match
        # so process_name='notepad' focuses Notepad, never a Notepad++ dialog that happens to be up.
        if pid:
            target = next((w for w in wins if w["pid"] == int(pid)), None)
        if target is None and t:
            candidates = [w for w in wins if t in w["title"].lower()]
            if p:
                candidates = _prefer_exact([w for w in candidates if process_matches(p, w["process"])], p) or candidates
            target = candidates[0] if candidates else None
        if target is None and p:
            candidates = _prefer_exact([w for w in wins if process_matches(p, w["process"])], p)
            target = candidates[0] if candidates else None
    if target is None:
        raise RuntimeError("window not found")

    hwnd = wt.HWND(target["window_handle"])
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    else:
        user32.ShowWindow(hwnd, SW_SHOW)

    fg = user32.GetForegroundWindow()
    fg_thread = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    cur_thread = kernel32.GetCurrentThreadId()
    attached = False
    if fg_thread and fg_thread != cur_thread:
        attached = bool(user32.AttachThreadInput(cur_thread, fg_thread, True))
    alt_tapped = False
    mouse_nudged = False
    try:
        # With the input queues attached, SetForegroundWindow usually succeeds on its own. The synthetic ALT
        # press/release that lets a background process take foreground is a last resort: a lone ALT tap is
        # also "open the menu bar" -- Notepad showed its key tips (F E V ... H L B I G K T C) and ate the
        # paste that followed; the run read its own clipboard back and called it done (2026-10-02).
        user32.SetForegroundWindow(hwnd)
        if not _foreground_is(target["window_handle"], 0.05):
            mouse_nudged = _empty_mouse_input()   # CAP2 C1: be the last input's source, then ask again
            user32.SetForegroundWindow(hwnd)
        if not _foreground_is(target["window_handle"]):
            user32.keybd_event(0x12, 0, 0, 0)
            user32.keybd_event(0x12, 0, 0x0002, 0)
            alt_tapped = True
            user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(cur_thread, fg_thread, False)

    ok = False
    for _ in range(10):
        if user32.GetForegroundWindow() == target["window_handle"]:
            ok = True
            break
        time.sleep(0.03)
    menu_mode_cleared = _leave_menu_mode(target["window_handle"]) if alt_tapped else False
    return {"ok": ok, "pid": target["pid"], "process": target["process"], "title": target["title"],
            "window_handle": target["window_handle"], "verified": ok, "mouse_nudged": mouse_nudged, "alt_tapped": alt_tapped, "menu_mode_cleared": menu_mode_cleared}


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("flags", wt.DWORD), ("hwndActive", wt.HWND), ("hwndFocus", wt.HWND), ("hwndCapture", wt.HWND),
                ("hwndMenuOwner", wt.HWND), ("hwndMoveSize", wt.HWND), ("hwndCaret", wt.HWND), ("rcCaret", wt.RECT)]


GUI_INMENUMODE = 0x0004


def window_in_menu_mode(window_handle: int) -> bool:
    """True when the window's thread is in menu (ALT key-tip) mode: keystrokes would go to the menu bar."""
    _require_windows()
    thread_id = user32.GetWindowThreadProcessId(wt.HWND(window_handle), None)
    info = _GUITHREADINFO()
    info.cbSize = ctypes.sizeof(_GUITHREADINFO)
    if not thread_id or not user32.GetGUIThreadInfo(thread_id, ctypes.byref(info)):
        return False
    return bool(info.flags & GUI_INMENUMODE)


def _leave_menu_mode(window_handle: int) -> bool:
    """A second lone ALT tap toggles the menu mode off again; checked, not assumed."""
    try:
        if not window_in_menu_mode(window_handle):
            return False
        user32.keybd_event(0x12, 0, 0, 0)
        user32.keybd_event(0x12, 0, 0x0002, 0)
        time.sleep(0.05)
        return not window_in_menu_mode(window_handle)
    except Exception:  # noqa: BLE001
        return False
