"""10bh LU5 (d), from 10bk's found list (2026-12-22): with two Notepads open, `window_focus` ignored the `window_handle` it was sent and
picked a window by process. The window named is the one that comes up, or the call says it is gone."""
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "host-control-agent"))

import host_control_main as H  # noqa: E402

ROWS = [{"window_handle": 11, "title": "a - Notepad", "process": "notepad", "pid": 1}, {"window_handle": "0x16", "title": "b - Notepad", "process": "notepad", "pid": 1}]


class Desk:
    def __init__(self):
        self.asked = []

    def list_windows(self, process_filter="", title_filter=""):
        return [r for r in ROWS if process_filter in r["process"] and title_filter in r["title"]]

    def focus_window(self, pid=None, title="", process_name="", window_handle=None):
        self.asked.append(window_handle)
        return {"ok": True, "verified": True, "window_handle": window_handle}


@pytest.fixture
def desk(monkeypatch):
    d = Desk()
    monkeypatch.setattr(H, "PLATFORM_BACKEND", d)
    return d


def test_the_handle_decides_beside_a_process_or_alone(desk):
    H.handle_window_focus({"process": "notepad", "window_handle": 22})
    H.handle_window_focus({"window_handle": "22"})
    H.handle_window_focus({"process": "notepad", "title": "Notepad"})
    assert desk.asked == [22, 22, 11]


def test_a_window_that_is_gone_is_said_and_no_other_comes_up(desk):
    with pytest.raises(HTTPException) as e:
        H.handle_window_focus({"process": "notepad", "window_handle": 99})
    assert e.value.status_code == 404 and "not open any more" in e.value.detail
    with pytest.raises(HTTPException) as e:
        H.handle_window_focus({"window_handle": "the big one"})
    assert e.value.status_code == 400 and not desk.asked
