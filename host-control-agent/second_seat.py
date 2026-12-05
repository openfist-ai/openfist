"""second_seat.py -- wishlist A8 (REQUIREMENTS 11fj.21): GUI work on a second seat -- the spike, measured on the machine.

A8 asks whether OpenFist can drive a GUI program WITHOUT the owner's screen: his mouse, keyboard and windows untouched
while it works. Option 1 is a second desktop in his own session (CreateDesktop): windows there are never shown on his,
but SendInput and screenshots belong to the INPUT desktop, so the agent has to drive by messages and UI Automation, and
see by PrintWindow. Option 2 (a second Windows user, its own session) is the stronger seat and needs him to make that
user -- it waits for him.

`second_seat_probe` measures Option 1 here, end to end, and cleans up after itself:
  1. make a desktop (OpenFistSeat-<n>) in his window station;
  2. start a small WinForms window there (Windows PowerShell; a text box and a button) -- never on his desktop;
  3. from a thread placed on that desktop: find the window, set the text box by WM_SETTEXT and read it back, press the
     button by BM_CLICK and read the title it changes, and (when the uiautomation package is there) read the tree;
  4. picture the window with PrintWindow and count its colours (a black picture means it cannot be seen there);
  5. ask Windows which desktop takes input (still his), end the process it started, close the desktop.
The answer is each step's result, so the plan can say what Option 1 can and cannot do on this PC.
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes
from typing import Any, Dict, List, Optional

import tool_specs
from job_tools import ToolError

FORM = r"""
Add-Type -AssemblyName System.Windows.Forms
$f = New-Object Windows.Forms.Form
$f.Text = 'OpenFist seat probe'
$f.Width = 420; $f.Height = 180
$t = New-Object Windows.Forms.TextBox
$t.Name = 'seatbox'; $t.Left = 10; $t.Top = 10; $t.Width = 380
$b = New-Object Windows.Forms.Button
$b.Text = 'Press'; $b.Left = 10; $b.Top = 50
$b.Add_Click({ $f.Text = 'pressed: ' + $t.Text })
$f.Controls.Add($t); $f.Controls.Add($b)
[Windows.Forms.Application]::Run($f)
"""


def verdict(steps: Dict[str, Any]) -> str:
    """What the measurements say about Option 1, in one line. Pure."""
    if not steps.get("desktop"):
        return "no second desktop could be made here"
    if not steps.get("window_found"):
        return "a program started on the second desktop but its window was not found there"
    can = [w for w, k in (("type by message", "settext_readback"), ("press by message", "click_changed_title"),
                           ("read the UI tree", "uia_children"), ("see it (PrintWindow)", "picture_colours")) if steps.get(k)]
    cannot = [w for w, k in (("type by message", "settext_readback"), ("press by message", "click_changed_title"),
                              ("see it (PrintWindow)", "picture_colours")) if not steps.get(k)]
    own = "his desktop kept the input" if steps.get("input_desktop_is_his") else "INPUT MOVED -- not usable"
    return f"Option 1 on this PC: can {', '.join(can) or 'nothing'}" + (f"; cannot {', '.join(cannot)}" if cannot else "") + f"; {own}."


if sys.platform == "win32":  # pragma: no cover - Windows only
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
                    ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD), ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
                    ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                    ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE), ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                    ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                    ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.CreateDesktopW.restype = wintypes.HANDLE
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    user32.GetThreadDesktop.restype = wintypes.HANDLE
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p]
    user32.FindWindowExW.restype = wintypes.HWND
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.EnumDesktopWindows.argtypes = [wintypes.HANDLE, WNDENUMPROC, wintypes.LPARAM]
    user32.EnumChildWindows.argtypes = [wintypes.HWND, WNDENUMPROC, wintypes.LPARAM]
    WM_SETTEXT, WM_GETTEXT, WM_GETTEXTLENGTH, BM_CLICK = 0x000C, 0x000D, 0x000E, 0x00F5
    UOI_NAME = 2

    def _desktop_name(h: Any) -> str:
        buf = ctypes.create_unicode_buffer(256)
        need = wintypes.DWORD(0)
        return buf.value if user32.GetUserObjectInformationW(h, UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(need)) else ""

    def _text(hwnd: int) -> str:
        n = int(user32.SendMessageW(hwnd, WM_GETTEXTLENGTH, 0, None))
        buf = ctypes.create_unicode_buffer(n + 2)
        user32.SendMessageW(hwnd, WM_GETTEXT, n + 1, ctypes.cast(buf, ctypes.c_void_p))
        return buf.value

    def _class(hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, 256)
        return buf.value

    def _children(hwnd: int) -> List[int]:
        out: List[int] = []
        cb = WNDENUMPROC(lambda h, _l: out.append(int(h)) or True)
        user32.EnumChildWindows(hwnd, cb, 0)
        return out

    def _picture_colours(hwnd: int) -> int:
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w, h = max(1, rect.right - rect.left), max(1, rect.bottom - rect.top)
        hdc_win = user32.GetWindowDC(hwnd)
        hdc = gdi32.CreateCompatibleDC(hdc_win)
        bmp = gdi32.CreateCompatibleBitmap(hdc_win, w, h)
        old = gdi32.SelectObject(hdc, bmp)
        try:
            user32.PrintWindow(hwnd, hdc, 2)                     # PW_RENDERFULLCONTENT
            bih = BITMAPINFOHEADER(biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=w, biHeight=-h, biPlanes=1, biBitCount=32, biCompression=0)
            buf = ctypes.create_string_buffer(w * h * 4)
            gdi32.GetDIBits(hdc, bmp, 0, h, buf, ctypes.byref(bih), 0)
            raw = buf.raw
            step = max(4, (len(raw) // 4 // 4000) * 4)          # about 4000 sampled pixels
            return len({raw[i:i + 3] for i in range(0, len(raw) - 3, step)})
        finally:
            gdi32.SelectObject(hdc, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(hdc)
            user32.ReleaseDC(hwnd, hdc_win)

    def probe(timeout: float = 25.0) -> Dict[str, Any]:
        steps: Dict[str, Any] = {"desktop": "", "window_found": False}
        name = f"OpenFistSeat-{os.getpid()}-{int(time.time()) % 100000}"
        hdesk = user32.CreateDesktopW(name, None, None, 0, 0x10000000, None)      # GENERIC_ALL
        if not hdesk:
            steps["error"] = f"CreateDesktop failed ({ctypes.get_last_error()})"
            return steps
        steps["desktop"] = name
        pi = PROCESS_INFORMATION()
        try:
            si = STARTUPINFOW()
            si.cb = ctypes.sizeof(STARTUPINFOW)
            si.lpDesktop = "WinSta0\\" + name
            ps = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), r"System32\WindowsPowerShell\v1.0\powershell.exe")
            cmd = ctypes.create_unicode_buffer(f'"{ps}" -NoProfile -STA -ExecutionPolicy Bypass -Command "{FORM.strip().replace(chr(34), chr(39))}"'.replace("\n", "; "))
            if not kernel32.CreateProcessW(None, cmd, None, None, False, 0, None, None, ctypes.byref(si), ctypes.byref(pi)):
                steps["error"] = f"CreateProcess on the second desktop failed ({ctypes.get_last_error()})"
                return steps
            steps["pid"] = int(pi.dwProcessId)
            result: Dict[str, Any] = {}

            def on_seat() -> None:                                 # a fresh thread: it owns no windows, so it may move
                if not user32.SetThreadDesktop(hdesk):
                    result["error"] = f"SetThreadDesktop failed ({ctypes.get_last_error()})"
                    return
                deadline = time.time() + timeout
                form = 0
                while time.time() < deadline and not form:
                    found: List[int] = []

                    def each(h: int, _l: int) -> bool:
                        pid = wintypes.DWORD(0)
                        user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                        if int(pid.value) == int(pi.dwProcessId) and "seat probe" in _text(h):
                            found.append(int(h))
                        return True
                    user32.EnumDesktopWindows(hdesk, WNDENUMPROC(each), 0)
                    form = found[0] if found else 0
                    if not form:
                        time.sleep(0.5)
                result["window_found"] = bool(form)
                if not form:
                    return
                kids = _children(form)
                edit = next((k for k in kids if "EDIT" in _class(k).upper()), 0)
                button = next((k for k in kids if "BUTTON" in _class(k).upper()), 0)
                result["controls"] = [_class(k)[:60] for k in kids][:10]
                if edit:
                    want = "typed on the second seat"
                    sent = ctypes.create_unicode_buffer(want)
                    user32.SendMessageW(edit, WM_SETTEXT, 0, ctypes.cast(sent, ctypes.c_void_p))
                    result["settext_readback"] = _text(edit) == want
                if button:
                    user32.SendMessageW(button, BM_CLICK, 0, None)
                    time.sleep(0.5)
                    result["title_after_click"] = _text(form)
                    result["click_changed_title"] = _text(form).startswith("pressed: typed on the second seat")
                try:
                    import uiautomation as auto  # type: ignore
                    with auto.UIAutomationInitializerInThread():
                        c = auto.ControlFromHandle(form)
                        result["uia_children"] = len(c.GetChildren()) if c else 0
                except Exception as exc:  # noqa: BLE001
                    result["uia_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
                try:
                    result["picture_colours"] = _picture_colours(form)
                except Exception as exc:  # noqa: BLE001
                    result["picture_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            th = threading.Thread(target=on_seat, name="second-seat", daemon=True)
            th.start()
            th.join(timeout + 15)
            steps.update(result)
            colours = int(steps.get("picture_colours") or 0)
            steps["picture_colours"] = colours if colours > 2 else 0
            hin = user32.OpenInputDesktop(0, False, 0x0001)          # DESKTOP_READOBJECTS
            steps["input_desktop"] = _desktop_name(hin) if hin else "(could not ask)"
            steps["input_desktop_is_his"] = steps["input_desktop"].lower() == "default"
            if hin:
                user32.CloseDesktop(hin)
        finally:
            if pi.hProcess:
                kernel32.TerminateProcess(pi.hProcess, 0)            # the probe's own window, started above
                kernel32.CloseHandle(pi.hProcess)
                kernel32.CloseHandle(pi.hThread)
                steps["ended"] = True
            user32.CloseDesktop(hdesk)
        return steps
else:
    def probe(timeout: float = 25.0) -> Dict[str, Any]:
        raise ToolError(501, "the second-seat probe is for Windows (a second desktop in the owner's session)")


@tool_specs.register("second_seat_probe", tool_specs.ToolArgs, "A8 spike: make a hidden second desktop, start a small test window "
                     "there, drive it by messages and UI Automation, picture it with PrintWindow, and clean up -- what works here.",
                     group="seat")
def second_seat_probe(_a: Any) -> Dict[str, Any]:
    steps = probe()
    return {"ok": bool(steps.get("desktop")), "steps": steps, "verdict": verdict(steps),
            "option_2": "a second Windows user (its own session) is the stronger seat; it needs the owner to make that user"}
