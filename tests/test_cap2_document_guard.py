"""CAP2 (PLAN 10bg): a document that cannot be read is never taken for an empty one.

Logs: runs 958, 962 and 977 (2026-12-15) typed into a Windows 11 Notepad tab that Notepad was still restoring: the
guard read "empty" and the text after held the old tab's text plus the new. The probe of 2026-12-16
(`evaluation/cap2-docguard-restore2.json`) showed why: the window, titled "Notepad", had no document in its tree at
1.06 s (`found: False`, which read as empty) and 23 characters at 1.45 s; Notepad++ exposes no document at all.
All on fakes: nothing here touches a real window."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "host-control-agent"))
sys.path.insert(0, str(ROOT / "openfist-service"))

import host_control_main as h  # noqa: E402
import ui_automation as ua  # noqa: E402
import reliability  # noqa: E402


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(ua, "DOCUMENT_CONFIRM_SECONDS", 0.0)
    monkeypatch.setattr(ua, "DOCUMENT_POLL_SECONDS", 0.0)
    monkeypatch.setattr(ua._COM_STATE, "ready", True, raising=False)
    h.LAUNCHED_PROCESSES.clear()
    h.LAUNCHED_PIDS.clear()


def _found(text, title="x - Notepad"):
    return {"ok": True, "found": True, "text": text, "length": len(text), "is_empty": not text.strip(), "window": {"title": title}}


def _unreadable(title="Notepad", tab=""):
    return {"ok": True, "found": False, "text": "", "is_empty": None, "selected_tab": tab, "window": {"title": title}}


class Reads:
    """focused_document answering a script of reads (the last one repeats)."""

    def __init__(self, *reads):
        self.reads = list(reads)
        self.calls = []

    def __call__(self, args=None):
        self.calls.append(dict(args or {}))
        return dict(self.reads.pop(0) if len(self.reads) > 1 else self.reads[0])


# --------------------------------------------------------------------------- the read
def test_a_window_with_no_editable_control_is_unknown_never_empty(monkeypatch):
    monkeypatch.setattr(ua, "UIA_AVAILABLE", True)

    class Root:
        Name = "Notepad"
        ProcessId = 7

    monkeypatch.setattr(ua, "_resolve_window", lambda args: Root())
    monkeypatch.setattr(ua, "serialize_tree", lambda root, **kw: ([{"id": 1, "type": "Window", "name": "Notepad"},
                                                                  {"id": 2, "type": "TabItem", "name": "new 237", "selected": True}], {}, "h"))
    doc = ua.focused_document({})
    assert doc["found"] is False and doc["is_empty"] is None and doc["selected_tab"] == "new 237"


def test_the_probes_loading_window_is_read_as_text_not_empty(monkeypatch):
    reads = Reads(_unreadable(), _unreadable(), _found("the answer into Notepad"))
    monkeypatch.setattr(ua, "focused_document", reads)
    doc = ua.read_document({"window_handle": 5}, wait_s=2.0)
    assert doc["state"] == "text" and doc["length"] == 23
    assert all(c == {"window_handle": 5} for c in reads.calls)


def test_an_empty_read_never_stands_alone(monkeypatch):
    monkeypatch.setattr(ua, "focused_document", Reads(_found(""), _found("banana")))
    assert ua.read_document({}, wait_s=1.0)["state"] == "text"
    monkeypatch.setattr(ua, "focused_document", Reads(_found(""), _found("")))
    doc = ua.read_document({}, wait_s=1.0)
    assert doc["state"] == "empty" and doc["reads"] == 2


def test_no_document_within_the_wait_is_unreadable_and_no_uia_is_unavailable(monkeypatch):
    monkeypatch.setattr(ua, "focused_document", Reads(_unreadable()))
    assert ua.read_document({}, wait_s=0.0)["state"] == "unreadable"
    monkeypatch.setattr(ua, "focused_document", Reads({"ok": False, "error": "could not read the window: gone"}))
    assert ua.read_document({}, wait_s=0.0)["state"] == "unreadable"
    monkeypatch.setattr(ua, "focused_document", Reads({"ok": False, "error": "uiautomation unavailable", "uia": False}))
    assert ua.read_document({}, wait_s=5.0)["state"] == "unavailable"


# --------------------------------------------------------------------------- new_document's proof
class Keys:
    def __init__(self, on_send=None):
        self.sent = []
        self.on_send = on_send

    def SendKeys(self, keys, waitTime=0.0):  # noqa: N802 -- uiautomation's name
        self.sent.append(keys)
        if self.on_send:
            self.on_send()


def test_new_document_proves_a_new_tab_where_the_document_cannot_be_read(monkeypatch):
    """Notepad++: no document in UI Automation; the proof is a selected tab that was not there and a new title."""
    monkeypatch.setattr(ua, "UIA_AVAILABLE", True)
    state = {"tab": "new 236", "title": "*new 236 - Notepad++"}
    monkeypatch.setattr(ua, "focused_document", lambda args=None: _unreadable(state["title"], state["tab"]))
    monkeypatch.setattr(ua, "_tab_names", lambda args: ["new 235", "new 236"])
    keys = Keys(on_send=lambda: state.update(tab="new 237", title="new 237 - Notepad++"))
    monkeypatch.setattr(ua, "auto", keys, raising=False)
    out = ua.new_document({"_document_wait_s": 0.0})
    assert out["ok"] and out["created"] and out["verified_by"] == "new_tab" and out["tab"] == "new 237"
    assert keys.sent == ["{Ctrl}n"]


def test_new_document_refuses_when_nothing_proves_a_new_document(monkeypatch):
    monkeypatch.setattr(ua, "UIA_AVAILABLE", True)
    monkeypatch.setattr(ua, "focused_document", lambda args=None: _unreadable("*new 236 - Notepad++", "new 236"))
    monkeypatch.setattr(ua, "_tab_names", lambda args: ["new 236"])
    monkeypatch.setattr(ua, "auto", Keys(), raising=False)
    monkeypatch.setattr(ua.time, "sleep", lambda s: None)
    clock = iter(range(0, 100))
    monkeypatch.setattr(ua.time, "time", lambda: float(next(clock)))
    out = ua.new_document({"_document_wait_s": 0.0})
    assert out["ok"] is False and "cannot read" in out["error"]


def test_already_empty_needs_a_confirmed_empty_read(monkeypatch):
    """The shortcut that skipped Ctrl+N took a loading window's first read; now the read must be confirmed."""
    monkeypatch.setattr(ua, "UIA_AVAILABLE", True)
    keys = Keys()
    monkeypatch.setattr(ua, "auto", keys, raising=False)
    monkeypatch.setattr(ua, "_tab_names", lambda args: [])
    reads = Reads(_found(""), _found("restored text"), _found("restored text"), _found(""), _found(""))
    monkeypatch.setattr(ua, "focused_document", reads)
    out = ua.new_document({"_document_wait_s": 1.0})
    assert out["created"] is True and keys.sent == ["{Ctrl}n"]


# --------------------------------------------------------------------------- the guard
def _win(process="Notepad", title="Notepad", handle=42, pid=7):
    return {"process": process, "title": title, "window_handle": handle, "pid": pid}


def test_the_guard_makes_a_new_document_when_the_document_cannot_be_read(monkeypatch):
    seen = {}
    monkeypatch.setattr(h.ui_automation, "read_document", lambda args, wait_s: seen.update(args=args, wait=wait_s) or dict(_unreadable(), state="unreadable"))
    monkeypatch.setattr(h.ui_automation, "new_document", lambda args: {"ok": True, "created": True, "verified_by": "new_tab", "document_readable": False})
    out = h.enforce_document_guard("text_insert", {}, _win(process="notepad++", title="*new 236 - Notepad++"))
    assert out["created_new_document"] and out["verified_by"] == "new_tab" and out["document_readable"] is False
    assert seen["args"] == {"window_handle": 42}


def test_the_guard_refuses_an_unreadable_document_it_cannot_replace(monkeypatch):
    monkeypatch.setattr(h.ui_automation, "read_document", lambda args, wait_s: dict(_unreadable(), state="unreadable", reason="no editable control in the window"))
    monkeypatch.setattr(h.ui_automation, "new_document", lambda args: {"ok": False, "error": "no"})
    with pytest.raises(h.HTTPException) as exc:
        h.enforce_document_guard("text_insert", {}, _win())
    assert exc.value.status_code == 409 and "cannot be read" in exc.value.detail
    with pytest.raises(h.HTTPException):
        h.enforce_document_guard("text_insert", {"auto_new_document": False}, _win())


def test_the_guard_on_the_probes_sequence_never_types_into_the_restored_tab(monkeypatch):
    """Run 962's shape: the first reads of a just-launched Notepad show no document, then the restored text."""
    monkeypatch.setattr(ua, "focused_document", Reads(_unreadable(), _found("this must land in a new tab")))
    made = []
    monkeypatch.setattr(ua, "new_document", lambda args: made.append(args) or {"ok": True, "created": True})
    h.register_launched_process("notepad", ["notepad.exe"], 7)
    out = h.enforce_document_guard("text_insert", {"require_empty_document": True, "target_process": "notepad"}, _win())
    assert made and out["created_new_document"] is True and out["state"] == "text"


def test_unavailable_uia_keeps_the_old_answer(monkeypatch):
    monkeypatch.setattr(h.ui_automation, "read_document", lambda args, wait_s: {"ok": False, "error": "uiautomation unavailable", "state": "unavailable"})
    assert h.enforce_document_guard("text_insert", {}, _win())["checked"] is False


def test_a_just_launched_app_gets_time_to_show_its_document():
    assert h.document_wait_seconds(_win()) == 0.6
    h.register_launched_process("notepad", ["notepad.exe"], 7)
    assert h.document_wait_seconds(_win()) == h.DOCUMENT_LOAD_WAIT_SECONDS
    h.LAUNCHED_PROCESSES.clear()
    assert h.document_wait_seconds(_win(pid=7)) == h.DOCUMENT_LOAD_WAIT_SECONDS   # by its pid alone
    h.LAUNCHED_PROCESSES["notepad"] = 0.0
    h.LAUNCHED_PIDS.clear()
    assert h.document_wait_seconds(_win()) == 0.6


# --------------------------------------------------------------------------- the tripwire
def test_text_joined_to_old_text_is_named_and_the_service_contradicts_it(monkeypatch):
    monkeypatch.setattr(h.ui_automation, "UIA_AVAILABLE", True)
    monkeypatch.setattr(h.time, "sleep", lambda s: None)
    monkeypatch.setattr(h.ui_automation, "focused_document", lambda args: _found("this must land in a new tabthe answer into Notepad"))
    out = h._text_landed("the answer into Notepad", {"checked": True, "empty": True})
    assert out["landed"] is True and out["joined_text"] == 27
    assert "joined_text" not in h._text_landed("this must land in a new tabthe answer into Notepad", {"checked": True, "empty": True})
    assert "joined_text" not in h._text_landed("the answer into Notepad", {"checked": False})
    r = reliability._pc_typed({"text": "the answer into Notepad"}, {"text_length": 23, **out})
    assert r["outcome"] == "contradicted" and "27 characters" in r["reason"]
    r = reliability._pc_typed({"text": "abc"}, {"typed_length": 3, "joined_text": 4})
    assert r["outcome"] == "contradicted"


# --------------------------------------------------------------------------- the one chokepoint
def _body(src, name):
    start = src.index(f"def {name}(")
    nxt = src.find("\ndef ", start + 1)
    return src[start: nxt if nxt > 0 else len(src)]


def test_typing_decisions_read_the_document_only_through_read_document():
    host = (ROOT / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    uia = (ROOT / "host-control-agent" / "ui_automation.py").read_text(encoding="utf-8")
    assert "read_document(" in _body(host, "enforce_document_guard")
    assert "focused_document(" not in _body(host, "enforce_document_guard")
    assert "focused_document(" not in _body(uia, "new_document")
    # every other host caller of focused_document only uses a found document (a readback, never a decision to type)
    for line in [ln for ln in host.splitlines() if "ui_automation.focused_document(" in ln]:
        assert "doc = " in line, line
    for name in ("_text_landed", "handle_active_window_read"):
        assert 'doc.get("found")' in _body(host, name)
    # no answer says empty without having found a document
    for line in uia.splitlines():
        if '"found": False' in line:
            assert '"is_empty": True' not in line, line
