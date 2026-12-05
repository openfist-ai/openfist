"""
Tests for the UI Automation perception layer (host-control-agent/ui_automation.py).

The real backend is Windows-only; here we drive serialize_tree / snapshots / click / set_value with a
fake `uiautomation` module so the tree shape, id addressing, pattern preference and set-of-marks drawing
are verified on any platform. On non-Windows hosts the tools must degrade to a clear error, not crash.
"""
import importlib
import json
import sys
import types
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = REPO_ROOT / "host-control-agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


class _Rect:
    def __init__(self, l, t, r, b):
        self.left, self.top, self.right, self.bottom = l, t, r, b


class FakeControl:
    """Minimal stand-in for a uiautomation Control."""

    def __init__(self, type_name, name="", rect=(0, 0, 100, 30), children=(), automation_id="", value=None,
                 invokable=False, valuable=False, enabled=True, focus=False, offscreen=False):
        self.ControlTypeName = type_name + "Control"
        self.Name = name
        self.AutomationId = automation_id
        self.BoundingRectangle = _Rect(*rect)
        self.IsEnabled = enabled
        self.HasKeyboardFocus = focus
        self.IsOffscreen = offscreen
        self.NativeWindowHandle = 4242 if type_name == "Window" else 0
        self._children = list(children)
        self._value = value
        self._invokable = invokable
        self._valuable = valuable
        self.invoked = 0
        self.clicked = 0
        self.focused = 0

    # patterns
    def GetInvokePattern(self):
        if not self._invokable:
            return None
        ctl = self

        class P:
            def Invoke(self_inner):
                ctl.invoked += 1
        return P()

    def GetValuePattern(self):
        if not self._valuable:
            return None
        ctl = self

        class P:
            IsReadOnly = False

            @property
            def Value(self_inner):
                return ctl._value or ""

            def SetValue(self_inner, v):
                ctl._value = v
        return P()

    def GetTogglePattern(self):
        return None

    def GetSelectionItemPattern(self):
        return None

    def GetExpandCollapsePattern(self):
        return None

    def GetTextPattern(self):
        return None

    def SetFocus(self):
        self.focused += 1

    def Click(self, waitTime=0):
        self.clicked += 1

    def GetTopLevelControl(self):
        return self

    def GetChildren(self):
        return self._children


def _walk(root, includeTop=True, maxDepth=14):
    def rec(c, d):
        if d > maxDepth:
            return
        yield c, d
        for ch in c._children:
            yield from rec(ch, d + 1)
    yield from rec(root, 0)


def build_fake_tree():
    ok_btn = FakeControl("Button", "OK", (10, 200, 90, 230), invokable=True, automation_id="btnOK")
    cancel_btn = FakeControl("Button", "Cancel", (100, 200, 180, 230))
    name_edit = FakeControl("Edit", "Name", (10, 40, 300, 70), valuable=True, value="")
    label = FakeControl("Text", "Enter your name", (10, 10, 300, 30))
    pane = FakeControl("Pane", "", (0, 0, 400, 300), children=[label, name_edit, ok_btn, cancel_btn])
    hidden = FakeControl("Button", "Ghost", (0, 0, 50, 20), offscreen=True)
    window = FakeControl("Window", "Test Dialog", (0, 0, 400, 300), children=[pane, hidden])
    return window, {"ok": ok_btn, "cancel": cancel_btn, "edit": name_edit}


def load_with_fake_auto():
    fake = types.ModuleType("uiautomation")
    window, refs = build_fake_tree()
    fake.WalkControl = _walk
    fake.GetForegroundControl = lambda: window
    fake.GetRootControl = lambda: FakeControl("Root", children=[window])
    fake.ControlFromHandle = lambda h: window
    fake.sent_keys = []
    fake.SendKeys = lambda text, interval=0.0, waitTime=0.0: fake.sent_keys.append(text)
    sys.modules["uiautomation"] = fake
    if "ui_automation" in sys.modules:
        del sys.modules["ui_automation"]
    mod = importlib.import_module("ui_automation")
    mod.UIA_AVAILABLE = True  # force on for the fake, regardless of platform
    mod.auto = fake
    return mod, fake, refs


class UiAutomationTests(unittest.TestCase):
    def tearDown(self):
        sys.modules.pop("uiautomation", None)
        sys.modules.pop("ui_automation", None)

    def test_tree_is_compact_and_interactive_only(self):
        mod, fake, refs = load_with_fake_auto()
        out = mod.handle_ui_tree({})
        self.assertTrue(out["ok"])
        types_ = [n["type"] for n in out["nodes"]]
        self.assertEqual(types_[0], "Window")
        self.assertNotIn("Pane", types_)             # structure skipped
        self.assertNotIn("Ghost", [n["name"] for n in out["nodes"]])  # offscreen skipped
        self.assertIn("Edit", types_)
        self.assertIn("Text", types_)                # named text kept (labels matter)
        ok = next(n for n in out["nodes"] if n["name"] == "OK")
        self.assertEqual(ok["automation_id"], "btnOK")
        self.assertEqual(ok["rect"], [10, 200, 90, 230])
        self.assertEqual(out["window"]["window_handle"], 4242)
        self.assertTrue(out["snapshot_id"].startswith("ui-"))
        self.assertEqual(len(out["tree_hash"]), 16)
        # ids are dense 1..n
        self.assertEqual([n["id"] for n in out["nodes"]], list(range(1, len(out["nodes"]) + 1)))

    def test_click_prefers_invoke_pattern_then_mouse(self):
        mod, fake, refs = load_with_fake_auto()
        tree = mod.handle_ui_tree({})
        ok_id = next(n["id"] for n in tree["nodes"] if n["name"] == "OK")
        cancel_id = next(n["id"] for n in tree["nodes"] if n["name"] == "Cancel")
        r = mod.handle_ui_click({"id": ok_id})
        self.assertTrue(r["ok"]); self.assertEqual(r["method"], "invoke")
        self.assertEqual(refs["ok"].invoked, 1); self.assertEqual(refs["ok"].clicked, 0)
        r = mod.handle_ui_click({"id": cancel_id})
        self.assertTrue(r["ok"]); self.assertEqual(r["method"], "mouse_left")
        self.assertEqual(refs["cancel"].clicked, 1)

    def test_set_value_uses_value_pattern_and_verifies(self):
        mod, fake, refs = load_with_fake_auto()
        tree = mod.handle_ui_tree({})
        edit_id = next(n["id"] for n in tree["nodes"] if n["type"] == "Edit")
        r = mod.handle_ui_set_value({"id": edit_id, "text": "Alex Réed"})
        self.assertTrue(r["ok"]); self.assertEqual(r["method"], "value_pattern")
        self.assertTrue(r["verified"]); self.assertEqual(refs["edit"]._value, "Alex Réed")
        self.assertEqual(fake.sent_keys, [])  # no keystrokes needed

    def test_set_value_falls_back_to_keys_with_brace_escaping(self):
        mod, fake, refs = load_with_fake_auto()
        tree = mod.handle_ui_tree({})
        btn_id = next(n["id"] for n in tree["nodes"] if n["name"] == "Cancel")  # no ValuePattern
        r = mod.handle_ui_set_value({"id": btn_id, "text": "a{b}", "submit": True})
        self.assertTrue(r["ok"]); self.assertEqual(r["method"], "send_keys")
        self.assertEqual(fake.sent_keys, ["{Ctrl}a", "a{{}b{}}", "{Enter}"])

    def test_bad_id_and_missing_snapshot_are_clear_errors(self):
        mod, fake, refs = load_with_fake_auto()
        with self.assertRaises(ValueError):
            mod.handle_ui_click({"id": 1})  # no snapshot yet
        mod.handle_ui_tree({})
        with self.assertRaises(ValueError) as cm:
            mod.handle_ui_click({"id": 999})
        self.assertIn("ids run 1..", str(cm.exception))

    def test_find_by_name_and_type(self):
        mod, fake, refs = load_with_fake_auto()
        r = mod.handle_ui_find({"name": "ok"})
        self.assertEqual([m["name"] for m in r["matches"]], ["OK"])
        r = mod.handle_ui_find({"type": "button"})
        self.assertEqual(sorted(m["name"] for m in r["matches"]), ["Cancel", "OK"])

    def test_draw_marks_overlays_and_numbers(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("PIL not installed")
        mod, fake, refs = load_with_fake_auto()
        img = Image.new("RGB", (400, 300), "white")
        nodes = [{"id": 3, "type": "Button", "name": "OK", "rect": [10, 200, 90, 230]},
                 {"id": 4, "type": "Button", "name": "tiny", "rect": [0, 0, 2, 2]},   # too small → skipped
                 {"id": 5, "type": "Edit", "name": "Name", "rect": [10, 40, 300, 70]}]
        out, marks = mod.draw_marks(img, nodes)
        self.assertEqual([m["mark"] for m in marks], [1, 2])
        self.assertEqual(marks[0]["id"], 3); self.assertEqual(marks[0]["center"], [50, 215])
        self.assertNotEqual(out.getpixel((10, 215)), (255, 255, 255))  # box drawn

    def test_screenshot_marks_returns_jpeg_and_marks(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("PIL not installed")
        mod, fake, refs = load_with_fake_auto()
        out = mod.handle_screenshot_marks({"max_width": 200}, lambda: Image.new("RGB", (400, 300), "white"))
        self.assertTrue(out["ok"]); self.assertEqual(out["mime_type"], "image/jpeg")
        self.assertGreaterEqual(out["mark_count"], 3)
        self.assertAlmostEqual(out["scale"], 0.5, places=3)
        self.assertTrue(len(out["image_base64"]) > 100)

    def test_unavailable_backend_degrades_cleanly(self):
        sys.modules["uiautomation"] = None  # force ImportError
        sys.modules.pop("ui_automation", None)
        mod = importlib.import_module("ui_automation")
        self.assertFalse(mod.UIA_AVAILABLE)
        r = mod.handle_ui_tree({})
        self.assertFalse(r["ok"]); self.assertIn("uiautomation", r["error"])
        self.assertEqual(mod.current_tree_hash(), "")


if __name__ == "__main__":
    unittest.main()
