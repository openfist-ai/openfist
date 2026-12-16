"""10bg CAP2 C1 (2026-12-16): focus reaches the window OpenFist launched, never a lookalike of the owner's.

Read in the 2026-12-15 bench's run records (runs 944, 958, 962): OpenFist launched Notepad, and 30 ms later
window_wait(process="notepad", title="Notepad") returned the owner's Notepad++ window (its process name contains
"notepad", its title "Notepad"); window_focus focused that window and said so; the next step was refused because his
window was in front. The real Notepad's window was not up yet. Also: the PowerShell fallback of the focus said ok
without looking, a focus or wait with no target matched any window, and `$pid` in a PowerShell script is PowerShell's
own read-only `$PID`. All of it on fakes: nothing here touches a real window."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
# the $pid scan below reads these folders (10be NA2: a pre-push selects this file for a change in any of them)
PREPUSH_SCANS = ("host-control-agent/*.py", "host-control-agent/platform_backends/*.py", "openfist-service/*.py", "scripts/*.py")
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(REPO / "openfist-service"))

import host_control_main as h  # noqa: E402
from platform_backends import windows_backend  # noqa: E402

NPP = {"pid": 5, "process": "notepad++", "title": "*new 1 - Notepad++", "window_handle": 11}
NOTEPAD = {"pid": 9, "process": "Notepad", "title": "Untitled - Notepad", "window_handle": 22}


class Desk:
    """A fake desktop: the windows it lists change over calls (an app's window comes up late)."""

    def __init__(self, frames, focus_ok=True):
        self.frames = list(frames)
        self.focused = []
        self.focus_ok = focus_ok
        self.fg = dict(NPP)

    def list_windows(self, process_filter="", title_filter=""):
        rows = self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]
        pf, tf = process_filter.lower(), title_filter.lower()
        return [dict(r) for r in rows if pf in r["process"].lower() and tf in r["title"].lower()]

    def focus_window(self, pid, title, process_name, window_handle=None):
        self.focused.append(window_handle)
        rows = [r for f in [self.frames[0]] for r in f]
        target = next((r for r in rows if r["window_handle"] == window_handle), None) or rows[0]
        if self.focus_ok:
            self.fg = dict(target)
        return {"ok": self.focus_ok, "verified": self.focus_ok, **target}

    def get_foreground_window(self):
        return dict(self.fg)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    h.LAUNCHED_PROCESSES.clear()
    h.LAUNCHED_PIDS.clear()
    monkeypatch.setattr(h, "FOCUS_LAUNCH_GRACE_SECONDS", 0.4)
    monkeypatch.setattr(h.time, "sleep", lambda s: None)
    yield
    h.LAUNCHED_PROCESSES.clear()
    h.LAUNCHED_PIDS.clear()


# ----------------------------------------------------------------------------- the pick
def test_the_app_openfist_launched_is_never_taken_from_a_lookalike():
    h.register_launched_process("notepad", ["notepad.exe"], 123)
    row, why = h._launched_window_pick([NPP], "notepad")
    assert row is None and "notepad++" in why and "only shares the name" in why
    row, why = h._launched_window_pick([NPP, NOTEPAD], "notepad")
    assert row["pid"] == 9 and why == ""


def test_an_app_openfist_did_not_launch_keeps_the_old_preference():
    assert h._launched_window_pick([NPP], "notepad")[0]["pid"] == 5          # nothing launched: the substring stands
    assert h._launched_window_pick([NPP, NOTEPAD], "notepad")[0]["pid"] == 9  # exact first, as before
    assert h._launched_window_pick([NPP], "")[0]["pid"] == 5
    assert h._launched_window_pick([], "notepad") == (None, "")


def test_launch_aliases_count_as_the_app():
    h.register_launched_process("calculator", ["calc.exe"], 77)
    calc = {"pid": 3, "process": "CalculatorApp", "title": "Calculator", "window_handle": 33}
    assert h._launched_window_pick([calc], "calculator")[0]["pid"] == 3


# ----------------------------------------------------------------------------- window_wait
def test_window_wait_waits_past_the_lookalike_for_the_launched_window(monkeypatch):
    h.register_launched_process("notepad", ["notepad.exe"], 123)
    desk = Desk([[NPP], [NPP], [NPP, NOTEPAD]])
    monkeypatch.setattr(h, "PLATFORM_BACKEND", desk)
    out = h.handle_window_wait({"process": "notepad", "title": "Notepad", "timeout_ms": 5000})
    assert out["window"]["pid"] == 9


def test_window_wait_times_out_naming_the_lookalike(monkeypatch):
    h.register_launched_process("notepad", ["notepad.exe"], 123)
    monkeypatch.setattr(h, "PLATFORM_BACKEND", Desk([[NPP]]))
    clock = iter(x * 0.2 for x in range(1000))
    monkeypatch.setattr(h.time, "perf_counter", lambda: next(clock))
    with pytest.raises(h.HTTPException) as exc:
        h.handle_window_wait({"process": "notepad", "title": "Notepad", "timeout_ms": 500})
    assert exc.value.status_code == 504 and "only shares the name" in exc.value.detail


def test_window_wait_and_focus_refuse_no_target(monkeypatch):
    monkeypatch.setattr(h, "PLATFORM_BACKEND", Desk([[NPP]]))
    for handler in (h.handle_window_wait, h.handle_window_focus):
        with pytest.raises(h.HTTPException) as exc:
            handler({"window_title_contains": "Notepad"})   # a name the host does not read is no target
        assert exc.value.status_code == 400


# ----------------------------------------------------------------------------- window_focus
def test_window_focus_focuses_the_launched_window_by_its_handle(monkeypatch):
    h.register_launched_process("notepad", ["notepad.exe"], 123)
    desk = Desk([[NPP], [NPP, NOTEPAD]])
    monkeypatch.setattr(h, "PLATFORM_BACKEND", desk)
    out = h.handle_window_focus({"process": "notepad", "title": "Notepad"})
    assert desk.focused == [22] and out["pid"] == 9


def test_window_focus_refuses_when_only_the_lookalike_is_there(monkeypatch):
    h.register_launched_process("notepad", ["notepad.exe"], 123)
    desk = Desk([[NPP]])
    monkeypatch.setattr(h, "PLATFORM_BACKEND", desk)
    with pytest.raises(h.HTTPException) as exc:
        h.handle_window_focus({"process": "notepad", "title": "Notepad"})
    assert exc.value.status_code == 404 and "only shares the name" in exc.value.detail
    assert desk.focused == []   # his window was never brought forward


def test_a_focus_the_host_did_not_see_is_a_failure(monkeypatch):
    desk = Desk([[NOTEPAD]], focus_ok=False)
    monkeypatch.setattr(h, "PLATFORM_BACKEND", desk)
    monkeypatch.setattr(h, "_foreground", lambda: dict(NPP))
    with pytest.raises(h.HTTPException) as exc:
        h.handle_window_focus({"process": "notepad"})
    assert exc.value.status_code == 409 and "did not come to the front" in exc.value.detail
    assert "Notepad++" in exc.value.detail    # it names what is in front


def test_a_pid_or_title_alone_still_goes_straight_to_the_backend(monkeypatch):
    desk = Desk([[NPP, NOTEPAD]])
    monkeypatch.setattr(h, "PLATFORM_BACKEND", desk)
    h.handle_window_focus({"title": "Untitled - Notepad"})
    h.handle_window_focus({"pid": 9})
    assert desk.focused == [None, None]


# ----------------------------------------------------------------------------- the PowerShell fallback is honest
def test_the_powershell_fallback_is_ok_only_when_its_window_is_in_front(monkeypatch):
    b = windows_backend.WindowsBackend.__new__(windows_backend.WindowsBackend)
    monkeypatch.setattr(windows_backend, "_FAST", True)
    monkeypatch.setattr(windows_backend.win32_fast, "focus_window",
                        lambda *a, **k: {"ok": False, "verified": False, "window_handle": 22})
    monkeypatch.setattr(b, "_focus_window_powershell",
                        lambda pid, title, process_name, window_handle=None: {"ok": True, "pid": 9, "process": "Notepad",
                                                                             "title": "Untitled - Notepad", "window_handle": 22},
                        raising=False)
    monkeypatch.setattr(b, "get_foreground_window", lambda: dict(NPP), raising=False)
    out = b.focus_window(None, "", "notepad", window_handle=22)
    assert out["ok"] is False and out["verified"] is False
    monkeypatch.setattr(b, "get_foreground_window", lambda: dict(NOTEPAD), raising=False)
    out = b.focus_window(None, "", "notepad", window_handle=22)
    assert out["ok"] is True and out["verified"] is True


# ----------------------------------------------------------------------------- the focus recipe
def test_the_focus_tries_an_empty_mouse_input_before_any_alt_tap():
    fast = (REPO / "host-control-agent" / "platform_backends" / "win32_fast.py").read_text(encoding="utf-8")
    body = fast[fast.index("def focus_window("):fast.index("class _GUITHREADINFO")]
    assert body.index("_empty_mouse_input()") < body.index("user32.keybd_event(0x12, 0, 0, 0)")
    nudge = fast[fast.index("def _empty_mouse_input("):fast.index("def _foreground_is(")]
    assert "_INPUT(type=INPUT_MOUSE)" in nudge and "SendInput(1," in nudge
    assert "dwFlags" not in nudge.split('"""')[-1]   # no movement, no button: the input carries nothing
    assert '"mouse_nudged": mouse_nudged' in body


def test_every_backend_takes_the_window_handle():
    import inspect
    from platform_backends import base, linux_backend, macos_backend
    for cls in (base.PlatformBackend, windows_backend.WindowsBackend, linux_backend.LinuxBackend, macos_backend.MacOSBackend):
        assert "window_handle" in inspect.signature(cls.focus_window).parameters, cls


# ----------------------------------------------------------------------------- $pid in PowerShell, by class
_PS_PID = re.compile(r"\$pid\s*=(?!=)|\[ref\]\s*\$pid\b|-Id\s+\$pid\b|if\s*\(\s*\$pid\s*\)", re.I)


def test_no_powershell_script_text_writes_or_reads_pid_as_its_own():
    """`$pid` is PowerShell's own read-only $PID: `$pid = 0` fails and `[ref]$pid` reads back PowerShell's pid
    (checked on the PC 2026-12-16: "Cannot overwrite variable PID because it is read-only or constant")."""
    hits = []
    for folder in ("host-control-agent", "host-control-agent/platform_backends", "openfist-service", "scripts"):
        for path in sorted((REPO / folder).glob("*.py")):
            for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if _PS_PID.search(line) and "never $pid" not in line:
                    hits.append(f"{path.relative_to(REPO)}:{n}: {line.strip()[:100]}")
    assert not hits, "\n".join(hits)


# ----------------------------------------------------------------------------- the service's side
def test_the_service_reads_the_focus_its_host_saw():
    import reliability
    ok = reliability.verify("window_focus", {"process": "notepad"},
                            {"ok": True, "result": {"ok": True, "verified": True, "process": "Notepad", "title": "Untitled - Notepad"}})
    assert ok["outcome"] == "verified"
    seen_not = reliability.verify("window_focus", {}, {"ok": True, "result": {"ok": True, "verified": False, "title": "x"}})
    assert seen_not["outcome"] == "contradicted" and reliability.contradicted({"ok": True, "postcondition": seen_not})
    assert reliability.verify("window_focus", {}, {"ok": True, "result": {"ok": True}})["outcome"] == "unverified"


def test_the_service_maps_the_names_small_models_use_for_a_window_title():
    main = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    for tool in ("window_focus", "window_wait"):
        line = next(l for l in main.splitlines() if l.strip().startswith(f'"{tool}": {{"title": ('))
        assert '"window_title_contains"' in line and '"title_contains"' in line, tool
