"""11dc -- a paste that did not land is not a success. Alex, 2026-10-02, with a screenshot of an EMPTY Notepad
("0 characters") and its menu key tips showing, after a run that had said "2/2 criteria met":

  * window_focus tapped ALT to take the foreground; a lone ALT tap is also "open the menu bar", so Notepad went
    into menu mode and ate the Ctrl+V that followed;
  * active_window_read then pressed Ctrl+A, Ctrl+C and read the CLIPBOARD -- which still held the text text_insert
    had just put there -- so the "read-back" was the run's own input, and the verifier passed it.

Now: the focus tries SetForegroundWindow first and taps ALT only if that failed, then checks the thread is not in
menu mode and taps again if it is; the read-back is the editor's own text through UI Automation, and the clipboard
fallback is seeded with a sentinel so "nothing copied" is reported as nothing; the paste reads the document after
itself and the postcondition is CONTRADICTED when the text is not there.
"""
import io
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(REPO / "openfist-service"))
import host_control_main as h  # noqa: E402
import reliability  # noqa: E402

HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
FAST = io.open(REPO / "host-control-agent" / "platform_backends" / "win32_fast.py", encoding="utf-8").read()
MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()


# ----------------------------------------------------------------------------- the paste proves itself from the document
def test_the_paste_reads_the_document_after_itself(monkeypatch):
    monkeypatch.setattr(h.ui_automation, "UIA_AVAILABLE", True)
    monkeypatch.setattr(h.time, "sleep", lambda s: None)
    monkeypatch.setattr(h.ui_automation, "focused_document", lambda args: {"ok": True, "found": True, "text": "resident first", "length": 14})
    assert h._text_landed("resident first") == {"landed": True, "document_after": {"length": 14, "text": "resident first"}}
    monkeypatch.setattr(h.ui_automation, "focused_document", lambda args: {"ok": True, "found": True, "text": "", "length": 0})
    assert h._text_landed("resident first") == {"landed": False, "document_after": {"length": 0, "text": ""}}
    # nothing readable: no claim either way (unverified), never "verified"
    monkeypatch.setattr(h.ui_automation, "focused_document", lambda args: {"ok": True, "found": False})
    assert h._text_landed("x") == {}
    monkeypatch.setattr(h.ui_automation, "UIA_AVAILABLE", False)
    assert h._text_landed("x") == {}
    assert "out.update(_text_landed(text, document_guard))" in HOST


def test_the_service_contradicts_a_paste_whose_text_is_not_in_the_document():
    args = {"text": "resident first"}
    assert reliability._pc_typed(args, {"text_length": 14, "landed": False, "document_after": {"length": 0}})["outcome"] == "contradicted"
    assert "not in the document" in reliability._pc_typed(args, {"text_length": 14, "landed": False, "document_after": {"length": 0}})["reason"]
    ok = reliability._pc_typed(args, {"text_length": 14, "landed": True})
    assert ok["outcome"] == "verified" and "read back from the document" in ok["reason"]
    assert reliability._pc_typed(args, {"text_length": 14})["outcome"] == "unverified"   # the old host, honest
    # the chokepoint judgement is what the ledger and the step see
    payload = {"ok": True, "result": {"ok": True, "text_length": 14, "landed": False, "document_after": {"length": 0}}}
    reliability.attach("text_insert", args, payload)
    assert payload["postcondition"]["outcome"] == "contradicted"


# ----------------------------------------------------------------------------- the read-back is the document, not the clipboard
class _Clip:
    def __init__(self):
        self.text = "resident first"   # what text_insert left on the clipboard

    def read(self):
        return {"ok": True, "text": self.text}

    def write(self, t):
        self.text = t
        return {"ok": True}


def _wire(monkeypatch, clip, copied=None):
    """copied: what Ctrl+A/Ctrl+C would put on the clipboard; None = the hotkeys were swallowed (nothing copied)."""
    monkeypatch.setattr(h, "clipboard_read_text", clip.read)
    monkeypatch.setattr(h, "clipboard_write_text", clip.write)
    monkeypatch.setattr(h, "ensure_pyautogui", lambda: None)
    monkeypatch.setattr(h, "input_idle_seconds", lambda: 0)
    monkeypatch.setattr(h.PLATFORM_BACKEND, "get_foreground_window", lambda: {"title": "Untitled", "process": "notepad.exe", "pid": 1})
    monkeypatch.setattr(h.time, "sleep", lambda s: None)

    class _PA:
        def hotkey(self, *keys):
            if "c" in keys and copied is not None:
                clip.text = copied
    monkeypatch.setattr(h, "pyautogui", _PA())


def test_a_swallowed_copy_or_an_empty_document_reads_back_as_nothing_not_as_the_pasted_text(monkeypatch):
    clip = _Clip()
    _wire(monkeypatch, clip, copied=None)
    monkeypatch.setattr(h.ui_automation, "UIA_AVAILABLE", False)
    out = h.handle_active_window_read({"capture_text": True})
    assert out["captured"] is False and out["text"] == "" and "nothing was copied" in out["reason"] and out["text_source"] == "clipboard_roundtrip"
    assert clip.text == "resident first"   # the owner's clipboard restored
    # a real copy comes back as what was copied
    clip = _Clip()
    _wire(monkeypatch, clip, copied="what the window holds")
    out = h.handle_active_window_read({"capture_text": True})
    assert out["captured"] is True and out["text"] == "what the window holds"


def test_the_editors_own_text_is_read_first_without_a_single_keystroke(monkeypatch):
    clip = _Clip()
    pressed = []
    _wire(monkeypatch, clip, copied="never")
    monkeypatch.setattr(h.pyautogui, "hotkey", lambda *k: pressed.append(k))
    monkeypatch.setattr(h.ui_automation, "UIA_AVAILABLE", True)
    monkeypatch.setattr(h.ui_automation, "focused_document", lambda args: {"ok": True, "found": True, "text": "", "length": 0, "element": {"type": "Document"}})
    out = h.handle_active_window_read({"capture_text": True})
    assert out["text"] == "" and out["text_source"] == "uia" and out["captured"] is True and pressed == []
    # no editable control under focus: the clipboard fallback, with its sentinel
    monkeypatch.setattr(h.ui_automation, "focused_document", lambda args: {"ok": True, "found": False})
    out = h.handle_active_window_read({"capture_text": True})
    assert out["text_source"] == "clipboard_roundtrip" and pressed and ("c" in pressed[-1])


# ----------------------------------------------------------------------------- the focus never leaves the window in menu mode
def test_the_focus_tries_the_plain_way_first_and_leaves_no_menu_mode_behind():
    body = FAST[FAST.index("def focus_window("):FAST.index("class _GUITHREADINFO")]
    first_set = body.index("user32.SetForegroundWindow(hwnd)")
    alt_tap = body.index("user32.keybd_event(0x12, 0, 0, 0)")
    assert first_set < alt_tap, "SetForegroundWindow must be tried before the ALT tap"
    # 10bg CAP2 C1: before the ALT tap, an empty mouse input (nothing moves, nothing opens) and SetForegroundWindow again
    nudge = body.index("mouse_nudged = _empty_mouse_input()")
    assert first_set < nudge < alt_tap
    assert 'if not _foreground_is(target["window_handle"], 0.05):' in body[:nudge]
    assert 'if not _foreground_is(target["window_handle"]):' in body[nudge:alt_tap]
    assert "_leave_menu_mode(target[\"window_handle\"]) if alt_tapped else False" in body
    assert "GUI_INMENUMODE = 0x0004" in FAST and "def window_in_menu_mode(" in FAST and "GetGUIThreadInfo" in FAST
    leave = FAST[FAST.index("def _leave_menu_mode("):]
    assert "if not window_in_menu_mode(window_handle):\n            return False" in leave and "return not window_in_menu_mode(window_handle)" in leave


def test_the_fast_path_summary_never_says_verified_on_nothing():
    assert 'if read_back.get("captured") is False:' in MAIN
    assert "but couldn't read the window back to confirm it landed" in MAIN   # 11df wording
    assert "Verification preview" not in MAIN


def test_the_words_to_be_typed_are_not_a_file_search():
    """Live 2026-10-02: 'open notepad and type exactly: read back from the document' went to file_search because
    the text to type contained 'document'. A desktop typing act is never a search, whatever it types."""
    import local_files
    assert not local_files.goal_asks_to_find_a_file("open notepad and type exactly: read back from the document")
    assert not local_files.goal_asks_to_find_a_file("open notepad and type exactly: my resume file")
    assert not local_files.goal_asks_to_find_a_file("launch word and paste the document text")
    assert local_files.goal_asks_to_find_a_file("find my resume document on my computer")
    assert local_files.goal_asks_to_find_a_file("open the document called budget in my downloads folder")
