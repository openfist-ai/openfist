"""11et.10: the host agent's persistent browser is reopened visibly when a visible one is asked for and the open one is
hidden (eBay walls off a headless browser); a hidden request reuses whatever is open, and visible-on-visible reuses."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "host-control-agent"))
sys.path.insert(0, str(ROOT / "openfist-service"))

import host_control_main as h  # noqa: E402


class Ctx:
    def __init__(self, headless):
        self.headless, self.closed = headless, False

    def new_page(self):
        return self

    def close(self):
        self.closed = True


def test_a_visible_request_reopens_a_hidden_browser_and_nothing_else_does(monkeypatch):
    launched = []

    def launch(headless=False):
        h.PLAYWRIGHT_PERSISTENT_HEADLESS = bool(headless)
        h.PLAYWRIGHT_PERSISTENT_CONTEXT = Ctx(headless)
        launched.append(headless)
        return h.PLAYWRIGHT_PERSISTENT_CONTEXT

    monkeypatch.setattr(h, "_launch_persistent_context", launch)
    monkeypatch.setattr(h, "_ACTIVE_BROWSER_CHOICE", None)
    monkeypatch.setattr(h, "PLAYWRIGHT_PERSISTENT_CONTEXT", None)
    hidden = h._ensure_persistent_context(headless=True)
    assert h._ensure_persistent_context(headless=True) is hidden and launched == [True]       # hidden reuses hidden
    visible = h._ensure_persistent_context(headless=False)
    assert hidden.closed and visible is not hidden and launched == [True, False]               # visible reopens it
    assert h._ensure_persistent_context(headless=True) is visible and launched == [True, False]   # hidden reuses visible
    assert h._ensure_persistent_context(headless=False) is visible
    monkeypatch.setattr(h, "PLAYWRIGHT_PERSISTENT_CONTEXT", None)
