"""Host-agent typing guard: keystrokes never go to a window OpenFist did not open (or was not told to target)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host-control-agent"))

import host_control_main as h  # noqa: E402
from platform_backends import win32_fast  # noqa: E402

REAL_IFEO = h.ifeo_redirect_names   # the fixture stubs it; one test reads the real one against a fake registry


class StubBackend:
    def __init__(self):
        self.fg = {"title": "config.json - Notepad++", "process": "notepad++.exe", "pid": 5, "window_handle": 1}
        self.focus_calls = []

    def get_foreground_window(self):
        return dict(self.fg)

    def focus_window(self, pid, title, process_name):
        self.focus_calls.append(process_name or title or pid)
        if process_name == "notepad" or title == "Untitled - Notepad":
            self.fg = {"title": "Untitled - Notepad", "process": "Notepad.exe", "pid": 9, "window_handle": 2}
            return {"ok": True}
        raise RuntimeError("window not found")


@pytest.fixture(autouse=True)
def stub(monkeypatch):
    b = StubBackend()
    monkeypatch.setattr(h, "PLATFORM_BACKEND", b)
    monkeypatch.setattr(h, "TYPING_GUARD_MODE", "launched")
    monkeypatch.setattr(h, "ifeo_redirect_names", lambda process: [])   # this machine's registry never decides a test
    h.LAUNCHED_PROCESSES.clear()
    h.LAUNCHED_PIDS.clear()
    return b


def test_refuses_foreign_window_when_nothing_launched(stub):
    with pytest.raises(h.HTTPException) as exc:
        h.enforce_typing_guard("text_insert", {})
    assert exc.value.status_code == 409
    assert "Notepad++" in exc.value.detail and "not opened by OpenFist" in exc.value.detail


def test_refocuses_launched_app_before_typing(stub):
    h.register_launched_process("notepad", ["notepad.exe"], 123)
    win = h.enforce_typing_guard("text_insert", {})
    assert win["title"] == "Untitled - Notepad"
    assert stub.focus_calls == ["notepad"]


def test_explicit_target_process_is_honoured(stub):
    win = h.enforce_typing_guard("keyboard_type", {"target_process": "notepad"})
    assert win["process"] == "Notepad.exe"


def test_explicit_target_that_cannot_be_focused_refuses(stub):
    with pytest.raises(h.HTTPException) as exc:
        h.enforce_typing_guard("keyboard_type", {"target_process": "mspaint"})
    assert exc.value.status_code == 409


def test_allow_foreign_window_overrides(stub):
    assert h.enforce_typing_guard("text_insert", {"allow_foreign_window": True})["process"] == "notepad++.exe"


def test_off_mode_disables(stub, monkeypatch):
    monkeypatch.setattr(h, "TYPING_GUARD_MODE", "off")
    assert h.enforce_typing_guard("text_insert", {})["process"] == "notepad++.exe"


# --------------------------------------------------------------------------- 11dq: "notepad" that Windows redirects
def test_the_window_windows_opened_for_the_target_is_the_target(stub, monkeypatch):
    """desk-pc, 21 Oct: Image File Execution Options sends notepad.exe to notepad++.exe, and the guard refused the window
    OpenFist had just opened: "the foreground window is '*new 232 - Notepad++' (notepad++), not the requested target"."""
    monkeypatch.setattr(h, "ifeo_redirect_names", lambda process: ["notepad++"] if process == "notepad" else [])
    stub.fg = {"title": "*new 232 - Notepad++", "process": "notepad++.exe", "pid": 7, "window_handle": 3}
    assert h.enforce_typing_guard("text_insert", {"target_process": "notepad"})["process"] == "notepad++.exe"
    with pytest.raises(h.HTTPException):                        # the redirect is the target's, not every editor's
        h.enforce_typing_guard("text_insert", {"target_process": "wordpad"})


def test_the_redirect_target_is_focused_when_the_target_name_finds_no_window(stub, monkeypatch):
    monkeypatch.setattr(h, "ifeo_redirect_names", lambda process: ["notepad++"] if process == "notepad" else [])
    stub.fg = {"title": "Downloads", "process": "explorer.exe", "pid": 2, "window_handle": 4}

    def focus(pid, title, process_name):
        stub.focus_calls.append(process_name)
        if process_name == "notepad++":
            stub.fg = {"title": "new 1 - Notepad++", "process": "notepad++.exe", "pid": 7, "window_handle": 3}
            return {"ok": True}
        raise RuntimeError("window not found")
    monkeypatch.setattr(stub, "focus_window", focus)
    assert h.enforce_typing_guard("keyboard_type", {"target_process": "notepad"})["title"] == "new 1 - Notepad++"
    assert stub.focus_calls == ["notepad", "notepad++"]


def test_the_redirect_is_read_from_the_debugger_value(monkeypatch):
    import types
    reads = []

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    fake = types.SimpleNamespace(HKEY_LOCAL_MACHINE="HKLM", OpenKey=lambda root, path: reads.append(path) or Key(),
                                 QueryValueEx=lambda key, name: ('"C:\\Program Files\\Notepad++\\notepad++.exe" -notepadStyleCmdline -z', 1))
    monkeypatch.setitem(sys.modules, "winreg", fake)
    monkeypatch.setattr(h.os, "name", "nt")
    monkeypatch.setattr(h, "_IFEO_CACHE", {})
    fn = REAL_IFEO
    assert fn("Notepad.exe") == ["notepad++"] and fn("notepad") == ["notepad++"] and len(reads) == 1   # read once
    assert reads[0].endswith("Image File Execution Options\\notepad.exe")


# --------------------------------------------------------------------------- document guard
class FakeDoc:
    """Stands in for ui_automation: what the caret is sitting in, and what Ctrl+N does."""

    def __init__(self, text="", new_doc_works=True):
        self.text = text
        self.new_doc_works = new_doc_works
        self.new_document_calls = 0

    def focused_document(self, args=None):
        return {"ok": True, "found": True, "text": self.text, "length": len(self.text),
                "is_empty": not self.text.strip(), "window": {"title": "x", "pid": 1}}

    def new_document(self, args=None):
        self.new_document_calls += 1
        if not self.new_doc_works:
            return {"ok": False, "error": "still not empty"}
        self.text = ""
        return {"ok": True, "created": True}


def _win(process="notepad", title="user-notes.txt - Notepad"):
    return {"process": process, "title": title, "pid": 7}


def test_empty_document_passes(monkeypatch):
    doc = FakeDoc("")
    monkeypatch.setattr(h.ui_automation, "focused_document", doc.focused_document)
    out = h.enforce_document_guard("text_insert", {}, _win())
    assert out["checked"] and out["empty"] and doc.new_document_calls == 0


def test_document_with_content_gets_a_new_tab_first(monkeypatch):
    """The exact scenario: Notepad already has the user's file in a tab. Ctrl+N, then type there."""
    doc = FakeDoc("the user's real notes")
    monkeypatch.setattr(h.ui_automation, "focused_document", doc.focused_document)
    monkeypatch.setattr(h.ui_automation, "new_document", doc.new_document)
    out = h.enforce_document_guard("text_insert", {}, _win())
    assert out["created_new_document"] is True and doc.new_document_calls == 1


def test_refuses_when_a_new_document_cannot_be_opened(monkeypatch):
    doc = FakeDoc("the user's real notes", new_doc_works=False)
    monkeypatch.setattr(h.ui_automation, "focused_document", doc.focused_document)
    monkeypatch.setattr(h.ui_automation, "new_document", doc.new_document)
    with pytest.raises(h.HTTPException) as exc:
        h.enforce_document_guard("text_insert", {}, _win())
    assert exc.value.status_code == 409
    assert "dirty a document the user has open" in exc.value.detail
    assert "21 characters" in exc.value.detail


def test_no_auto_new_document_refuses_immediately(monkeypatch):
    doc = FakeDoc("mine")
    monkeypatch.setattr(h.ui_automation, "focused_document", doc.focused_document)
    monkeypatch.setattr(h.ui_automation, "new_document", doc.new_document)
    with pytest.raises(h.HTTPException):
        h.enforce_document_guard("text_insert", {"auto_new_document": False}, _win())
    assert doc.new_document_calls == 0


def test_non_editor_windows_are_not_document_checked(monkeypatch):
    doc = FakeDoc("a terminal full of output")
    monkeypatch.setattr(h.ui_automation, "focused_document", doc.focused_document)
    out = h.enforce_document_guard("keyboard_type", {}, _win(process="cmd", title="Command Prompt"))
    assert out["checked"] is False


def test_explicit_require_empty_applies_to_any_window(monkeypatch):
    doc = FakeDoc("something")
    monkeypatch.setattr(h.ui_automation, "focused_document", doc.focused_document)
    monkeypatch.setattr(h.ui_automation, "new_document", doc.new_document)
    out = h.enforce_document_guard("text_insert", {"require_empty_document": True}, _win(process="somefancyeditor"))
    assert out["created_new_document"] is True


def test_opt_out_skips_the_check(monkeypatch):
    doc = FakeDoc("an existing file the user asked to edit")
    monkeypatch.setattr(h.ui_automation, "focused_document", doc.focused_document)
    out = h.enforce_document_guard("text_insert", {"require_empty_document": "false"}, _win())
    assert out["checked"] is False


def test_notepad_plus_plus_is_treated_as_tabbed(monkeypatch):
    doc = FakeDoc("demo config")
    monkeypatch.setattr(h.ui_automation, "focused_document", doc.focused_document)
    monkeypatch.setattr(h.ui_automation, "new_document", doc.new_document)
    out = h.enforce_document_guard("text_insert", {}, _win(process="notepad++.exe", title="demo_new.json - Notepad++"))
    assert out["created_new_document"] is True


def test_launch_registers_uwp_aliases():
    names = h.register_launched_process("calc", ["calc.exe"], 1)
    assert "calculatorapp" in names and "calc" in names
    names = h.register_launched_process("chrome", ["cmd", "/c", "start", "", "chrome"], 2)
    assert "chrome" in names


def test_process_matching_prefers_exact_over_substring():
    assert win32_fast.process_matches("notepad", "Notepad.exe")
    assert win32_fast.process_matches("notepad", "notepad++.exe")            # substring still allowed alone...
    assert not win32_fast.process_matches("notepad", "notepad++.exe", exact_only=True)
    rows = [{"process": "notepad++.exe", "title": "a"}, {"process": "Notepad.exe", "title": "b"}]
    assert win32_fast._prefer_exact(rows, "notepad") == [rows[1]]           # ...but never wins when Notepad exists
    assert win32_fast._prefer_exact(rows[:1], "notepad") == rows[:1]
