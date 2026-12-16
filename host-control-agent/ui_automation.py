"""
UI Automation perception + grounded actions for the host-control agent (Windows).

Why: until now the model only ever saw window titles. Clicks required absolute x,y it had no way to
derive, and "verification" meant reading the foreground title. This module gives the agent an element
tree it can read (`ui_tree`), addressable elements it can act on by id (`ui_click`, `ui_set_value`),
search (`ui_find`), change detection (`ui_wait_change`) and, for surfaces where UIA is thin (games,
canvas apps), a set-of-marks screenshot (`screenshot_marks`) where the model answers with a mark number
instead of coordinates.

Backend: the `uiautomation` package (pip install uiautomation). Import is optional — on other platforms
or without the package every tool returns {"ok": False, "error": ...} and health reports the capability
as unavailable, so nothing else in the agent breaks.
"""
from __future__ import annotations

import base64
import functools
import hashlib
import io
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

try:  # pragma: no cover - Windows only
    import uiautomation as auto  # type: ignore

    UIA_AVAILABLE = sys.platform.startswith("win")
    UIA_IMPORT_ERROR = ""
except Exception as _exc:  # noqa: BLE001
    auto = None  # type: ignore
    UIA_AVAILABLE = False
    UIA_IMPORT_ERROR = f"{type(_exc).__name__}: {_exc}"

# Control types a user can act on. Everything else is structure (Pane, Group, Custom...) and is
# skipped unless include_all=True, which keeps trees small enough for a 4-12B model to reason over.
INTERACTIVE_TYPES = {
    "Button", "CheckBox", "ComboBox", "Edit", "Hyperlink", "ListItem", "MenuItem", "MenuBar", "Menu",
    "RadioButton", "Slider", "Spinner", "SplitButton", "Tab", "TabItem", "TreeItem", "Document",
    "DataItem", "HeaderItem", "ScrollBar", "Thumb",
}
TEXT_TYPES = {"Text", "Document", "Edit"}
_MAX_SNAPSHOTS = 6
_SNAPSHOTS: Dict[str, Dict[str, Any]] = {}  # snapshot_id -> {"nodes": [...], "controls": {id: control}, "hwnd": int}
_LATEST_SNAPSHOT_ID = ""


# ----------------------------------------------------------------------------- COM on the calling thread
# 10aw LR5 (run 570, host-control.log.1 2026-12-07 05:58): ui_tree answered HTTP 500 "CoInitialize has not been called".
# FastAPI runs each call on a worker thread; uiautomation creates its IUIAutomation object on first use, and COM had
# never been initialised on the worker thread that made that first call (whether it worked depended on which thread
# came first). Every entry point of this module initialises COM on its own thread through one wrapper, `com_thread`;
# tests/test_lr345_host_paths.py fails when a public function that reaches `auto` is not wrapped, or when another
# module of the agent talks to UI Automation / COM without an initialiser.
_COM_STATE = threading.local()


def ensure_com() -> None:
    """COM ready on this thread, once per thread; never uninitialised (worker threads live as long as the agent, and
    the snapshots below keep elements made on them)."""
    if getattr(_COM_STATE, "ready", False) or not UIA_AVAILABLE:
        return
    init = getattr(auto, "InitializeUIAutomationInCurrentThread", None)    # comtypes.CoInitializeEx() for this thread
    if init is None:
        try:
            import comtypes  # type: ignore  # an older uiautomation without the helper
            init = comtypes.CoInitializeEx
        except Exception:  # noqa: BLE001 - no COM here (not Windows): nothing to initialise
            init = None
    if init is not None:
        try:
            init()
        except OSError:
            pass                                           # already initialised here in another apartment: COM is usable
    _COM_STATE.ready = True


def com_thread(fn: Callable[..., Any]) -> Callable[..., Any]:
    """The one wrapper for every entry point that reaches UI Automation."""
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        ensure_com()
        return fn(*args, **kwargs)
    wrapper.com_thread = True  # type: ignore[attr-defined]
    return wrapper


# ----------------------------------------------------------------------------- helpers
def _unavailable(tool: str) -> Dict[str, Any]:
    return {
        "ok": False,
        "error": (
            f"{tool} requires UI Automation, which is unavailable "
            f"({'not Windows' if not sys.platform.startswith('win') else UIA_IMPORT_ERROR or 'unknown'}). "
            "Install with: pip install uiautomation"
        ),
        "capability": "ui_automation",
    }


def _rect(control: Any) -> List[int]:
    try:
        r = control.BoundingRectangle
        return [int(r.left), int(r.top), int(r.right), int(r.bottom)]
    except Exception:  # noqa: BLE001
        return [0, 0, 0, 0]


def _control_value(control: Any, type_name: str) -> str:
    """Current text value for edits/documents/combos; short and best-effort."""
    if type_name not in {"Edit", "Document", "ComboBox", "Text"}:
        return ""
    try:
        vp = control.GetValuePattern()
        if vp is not None:
            return str(vp.Value or "")[:200]
    except Exception:  # noqa: BLE001
        pass
    if type_name in {"Document", "Edit"}:
        try:
            tp = control.GetTextPattern()
            if tp is not None:
                return str(tp.DocumentRange.GetText(200) or "")[:200]
        except Exception:  # noqa: BLE001
            pass
    return ""


def _control_states(control: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    try:
        tp = control.GetTogglePattern()
        if tp is not None:
            out["checked"] = int(tp.ToggleState) == 1
    except Exception:  # noqa: BLE001
        pass
    try:
        sp = control.GetSelectionItemPattern()
        if sp is not None:
            out["selected"] = bool(sp.IsSelected)
    except Exception:  # noqa: BLE001
        pass
    try:
        ep = control.GetExpandCollapsePattern()
        if ep is not None:
            out["expanded"] = int(ep.ExpandCollapseState) == 1
    except Exception:  # noqa: BLE001
        pass
    return out


def _resolve_window(args: Dict[str, Any]) -> Any:
    """Root control for the requested window: active window (default), a window_handle, or a title substring."""
    hwnd = int(args.get("window_handle") or 0)
    if hwnd:
        return auto.ControlFromHandle(hwnd)
    title = str(args.get("window_title") or args.get("title") or "").strip().lower()
    if title:
        for w in auto.GetRootControl().GetChildren():
            try:
                if title in str(w.Name or "").lower():
                    return w
            except Exception:  # noqa: BLE001
                continue
        raise ValueError(f"no top-level window matching {title!r}")
    fg = auto.GetForegroundControl()
    # climb to the top-level window so the tree covers the whole app surface
    top = fg
    try:
        top = fg.GetTopLevelControl() or fg
    except Exception:  # noqa: BLE001
        pass
    return top


@com_thread
def serialize_tree(
    root: Any,
    max_nodes: int = 200,
    max_depth: int = 14,
    interactive_only: bool = True,
    include_offscreen: bool = False,
) -> Tuple[List[Dict[str, Any]], Dict[int, Any], str]:
    """Walk a UIA subtree into compact node dicts. Returns (nodes, id->control map, tree_hash)."""
    nodes: List[Dict[str, Any]] = []
    controls: Dict[int, Any] = {}
    hasher = hashlib.sha1()
    next_id = 1
    for control, depth in auto.WalkControl(root, includeTop=True, maxDepth=max_depth):
        try:
            type_name = str(control.ControlTypeName or "").replace("Control", "")
            name = str(control.Name or "").strip()
            rect = _rect(control)
            offscreen = bool(getattr(control, "IsOffscreen", False))
            if not include_offscreen and offscreen and depth > 0:
                continue
            if rect[2] - rect[0] <= 0 or rect[3] - rect[1] <= 0:
                if depth > 0:
                    continue
            is_interactive = type_name in INTERACTIVE_TYPES
            is_text = type_name in TEXT_TYPES and bool(name)
            if interactive_only and depth > 0 and not (is_interactive or is_text):
                continue
            node: Dict[str, Any] = {
                "id": next_id,
                "type": type_name,
                "name": name[:120],
                "rect": rect,
                "depth": depth,
            }
            aid = str(control.AutomationId or "").strip()
            if aid:
                node["automation_id"] = aid[:80]
            if not bool(getattr(control, "IsEnabled", True)):
                node["enabled"] = False
            if bool(getattr(control, "HasKeyboardFocus", False)):
                node["focused"] = True
            value = _control_value(control, type_name)
            if value:
                node["value"] = value
            node.update(_control_states(control))
            nodes.append(node)
            controls[next_id] = control
            hasher.update(f"{type_name}|{name}|{aid}|{rect}|{node.get('value','')}".encode("utf-8", "replace"))
            next_id += 1
            if len(nodes) >= max_nodes:
                break
        except Exception:  # noqa: BLE001
            continue
    return nodes, controls, hasher.hexdigest()[:16]


def _store_snapshot(nodes: List[Dict[str, Any]], controls: Dict[int, Any], hwnd: int, tree_hash: str) -> str:
    global _LATEST_SNAPSHOT_ID
    sid = f"ui-{int(time.time() * 1000)}"
    _SNAPSHOTS[sid] = {"nodes": nodes, "controls": controls, "hwnd": hwnd, "hash": tree_hash, "at": time.time()}
    while len(_SNAPSHOTS) > _MAX_SNAPSHOTS:
        _SNAPSHOTS.pop(next(iter(_SNAPSHOTS)))
    _LATEST_SNAPSHOT_ID = sid
    return sid


def _lookup(args: Dict[str, Any]) -> Tuple[Any, Dict[str, Any]]:
    """Resolve an element id from a snapshot (default: latest). Falls back to re-finding by name/type."""
    sid = str(args.get("snapshot_id") or _LATEST_SNAPSHOT_ID)
    snap = _SNAPSHOTS.get(sid)
    if not snap:
        raise ValueError("no ui_tree snapshot available - call ui_tree first")
    node_id = int(args.get("id") or 0)
    node = next((n for n in snap["nodes"] if n["id"] == node_id), None)
    control = snap["controls"].get(node_id)
    if node is None or control is None:
        raise ValueError(f"element id {node_id} not in snapshot {sid} (ids run 1..{len(snap['nodes'])})")
    try:
        _ = control.BoundingRectangle  # still alive?
    except Exception:  # noqa: BLE001
        raise ValueError(f"element {node_id} ({node.get('type')} {node.get('name')!r}) no longer exists; call ui_tree again")
    return control, node


# ----------------------------------------------------------------------------- tools
@com_thread
def handle_ui_tree(args: Dict[str, Any]) -> Dict[str, Any]:
    if not UIA_AVAILABLE:
        return _unavailable("ui_tree")
    root = _resolve_window(args)
    nodes, controls, tree_hash = serialize_tree(
        root,
        max_nodes=max(10, min(int(args.get("max_nodes", 200) or 200), 600)),
        max_depth=max(1, min(int(args.get("max_depth", 14) or 14), 40)),
        interactive_only=not bool(args.get("include_all", False)),
        include_offscreen=bool(args.get("include_offscreen", False)),
    )
    hwnd = 0
    try:
        hwnd = int(root.NativeWindowHandle or 0)
    except Exception:  # noqa: BLE001
        pass
    sid = _store_snapshot(nodes, controls, hwnd, tree_hash)
    window = {"title": nodes[0]["name"] if nodes else "", "window_handle": hwnd, "rect": nodes[0]["rect"] if nodes else [0, 0, 0, 0]}
    return {
        "ok": True,
        "snapshot_id": sid,
        "tree_hash": tree_hash,
        "window": window,
        "node_count": len(nodes),
        "nodes": nodes,
        "hint": "Act on elements with ui_click(id=...) / ui_set_value(id=..., text=...) using these ids.",
    }


@com_thread
def handle_ui_find(args: Dict[str, Any]) -> Dict[str, Any]:
    """Search the active window for elements by name substring / control type / automation id."""
    if not UIA_AVAILABLE:
        return _unavailable("ui_find")
    query = str(args.get("name") or args.get("query") or "").strip().lower()
    ctype = str(args.get("type") or "").strip().lower().replace("control", "")
    aid = str(args.get("automation_id") or "").strip().lower()
    if not (query or ctype or aid):
        raise ValueError("ui_find requires name, type or automation_id")
    root = _resolve_window(args)
    nodes, controls, tree_hash = serialize_tree(root, max_nodes=600, max_depth=40, interactive_only=False, include_offscreen=False)
    matches = [
        n for n in nodes
        if (not query or query in n.get("name", "").lower() or query in n.get("value", "").lower())
        and (not ctype or n.get("type", "").lower() == ctype)
        and (not aid or aid == n.get("automation_id", "").lower())
    ]
    sid = _store_snapshot(nodes, controls, 0, tree_hash)
    return {"ok": True, "snapshot_id": sid, "matches": matches[:40], "match_count": len(matches)}


DISCARD_BUTTON_NAMES = ("don't save", "don’t save", "dont save", "discard", "don't save changes", "close without saving")


@com_thread
def dismiss_save_prompt(pid: int, timeout_s: float = 2.0) -> Dict[str, Any]:
    """After WM_CLOSE, Notepad/WordPad may ask 'Save changes?'. Find that dialog for *pid* and press
    the discard button (UIA Invoke), so app_close on a scratch document does not hang and Win11 Notepad
    does not resurrect the tab on next launch. Never touches other processes' dialogs."""
    if not UIA_AVAILABLE:
        return {"handled": False, "reason": "uia unavailable"}
    deadline = time.time() + max(0.2, timeout_s)
    while time.time() < deadline:
        try:
            for win in auto.GetRootControl().GetChildren():
                try:
                    if int(getattr(win, "ProcessId", 0) or 0) != int(pid):
                        continue
                    found = win.ButtonControl(searchDepth=6, Compare=lambda c, d: str(c.Name or "").strip().lower() in DISCARD_BUTTON_NAMES)
                    if found and found.Exists(0, 0):
                        try:
                            found.GetInvokePattern().Invoke()
                        except Exception:  # noqa: BLE001
                            found.Click(waitTime=0.05)
                        return {"handled": True, "button": str(found.Name), "window": str(win.Name)}
                except Exception:  # noqa: BLE001
                    continue
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.15)
    return {"handled": False, "reason": "no save prompt"}


# ----------------------------------------------------------------------------- document safety
EDITABLE_TYPES = {"Edit", "Document"}

# CAP2 (PLAN 10bg): a window that cannot show its document is not an empty one. Windows 11 Notepad restoring a
# session shows a window titled "Notepad" with no document in its tree for about a second, then the restored tab's
# text (evaluation probe 2026-12-16: unreadable at 1.06 s, 23 characters at 1.45 s); Notepad++ never exposes its
# document at all. Each was read as empty, and the bench's keystrokes joined text already there (runs 958, 962, 977).
DOCUMENT_CONFIRM_SECONDS = 0.2      # an empty read is taken again after this, and both must agree
DOCUMENT_POLL_SECONDS = 0.15        # between reads while no document is readable yet


@com_thread
def focused_document(args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The editable control that keystrokes would land in, and what it already contains.

    Windows 11 Notepad opens a NEW TAB inside the running notepad.exe, so "this process is ours" is not
    enough to know the caret is not sitting in one of the user's own documents. This reports the text so
    callers can refuse to type into a document that already has content. No editable control in the window is
    `found: False` with `is_empty: None`: unknown, never empty (CAP2)."""
    if not UIA_AVAILABLE:
        return {"ok": False, "error": "uiautomation unavailable", "uia": False}
    try:
        root = _resolve_window(args or {})
        nodes, controls, _hash = serialize_tree(root, max_nodes=400, max_depth=40, interactive_only=False, include_offscreen=False)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"could not read the window: {exc}"}
    candidates = [n for n in nodes if str(n.get("type") or "") in EDITABLE_TYPES]
    focused = [n for n in candidates if n.get("focused")] or candidates
    selected_tab = next((str(n.get("name") or "") for n in nodes if n.get("type") == "TabItem" and n.get("selected")), "")
    if not focused:
        return {"ok": True, "found": False, "text": "", "is_empty": None, "reason": "no editable control in the window",
                "selected_tab": selected_tab, "window": _window_info(root)}
    node = focused[0]
    text = str(node.get("value") or "")
    return {
        "ok": True,
        "found": True,
        "text": text[:4000],
        "length": len(text),
        "is_empty": not text.strip(),
        "element": {k: node.get(k) for k in ("id", "type", "name")},
        "selected_tab": selected_tab,
        "window": _window_info(root),
    }


def _window_info(root: Any) -> Dict[str, Any]:
    try:
        return {"title": str(root.Name or ""), "pid": int(getattr(root, "ProcessId", 0) or 0)}
    except Exception:  # noqa: BLE001
        return {"title": "", "pid": 0}


def _same_read(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    return (bool(a.get("found")) == bool(b.get("found")) and a.get("length") == b.get("length")
            and (a.get("window") or {}).get("title") == (b.get("window") or {}).get("title"))


@com_thread
def read_document(args: Optional[Dict[str, Any]] = None, *, wait_s: float = 0.6) -> Dict[str, Any]:
    """The one read a decision to type is taken from (CAP2): the focused document, with `state` one of
    `empty` (found, and an empty read confirmed by a second one), `text` (found, with text), `unreadable` (no document
    in the window within `wait_s`, or the window could not be read) or `unavailable` (no UI Automation here).
    An empty read never stands alone: a window still loading reads empty first."""
    deadline = time.time() + max(0.0, float(wait_s))
    reads = 0
    doc: Dict[str, Any] = {}
    while True:
        doc = focused_document(args)
        reads += 1
        if doc.get("uia") is False:
            return dict(doc, state="unavailable", reads=reads)
        if doc.get("ok") and doc.get("found"):
            break
        if time.time() >= deadline:
            return dict(doc, state="unreadable", reads=reads)
        time.sleep(DOCUMENT_POLL_SECONDS)
    if not doc.get("is_empty"):
        return dict(doc, state="text", reads=reads)
    while True:
        time.sleep(DOCUMENT_CONFIRM_SECONDS)
        again = focused_document(args)
        reads += 1
        if again.get("ok") and again.get("found") and again.get("is_empty") and _same_read(doc, again):
            return dict(again, state="empty", reads=reads)
        if again.get("ok") and again.get("found") and not again.get("is_empty"):
            return dict(again, state="text", reads=reads)
        if time.time() >= deadline:
            return dict(again, state="unreadable", reads=reads)
        doc = again


@com_thread
def new_document(args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Ctrl+N in the focused editor, then verify the caret is in a NEW, EMPTY document.

    Used before any benchmark/agent typing so the text never lands in a document the user already had
    open (Notepad tabs, a Notepad++ session). Reports ok=False rather than typing into someone's file.
    Proof is the document read empty and confirmed (`read_document`); for an editor whose document UI Automation
    cannot read (Notepad++), proof is a selected tab that was not there before and a window title that changed."""
    if not UIA_AVAILABLE:
        return {"ok": False, "error": "uiautomation unavailable"}
    args = dict(args or {})
    wait_s = float(args.pop("_document_wait_s", 0.6) or 0.6)
    before = read_document(args, wait_s=wait_s)
    if before.get("state") == "empty":
        return {"ok": True, "created": False, "reason": "already in an empty document", "document": before}
    tabs_before = _tab_names(args)
    title_before = str((before.get("window") or {}).get("title") or "")
    try:
        auto.SendKeys("{Ctrl}n", waitTime=0.05)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"could not send Ctrl+N: {exc}", "document": before}
    deadline = time.time() + 3.0
    after: Dict[str, Any] = {}
    while time.time() < deadline:
        time.sleep(0.2)
        after = read_document(args, wait_s=0.0)
        if after.get("state") == "empty":
            return {"ok": True, "created": True, "document": after}
        if after.get("state") == "unreadable" and before.get("state") == "unreadable":
            tab = str(after.get("selected_tab") or "")
            title = str((after.get("window") or {}).get("title") or "")
            if tab and tab not in tabs_before and title and title != title_before:
                return {"ok": True, "created": True, "verified_by": "new_tab", "document_readable": False,
                        "tab": tab, "document": after}
    return {
        "ok": False,
        "created": False,
        "error": (
            "Ctrl+N did not produce a new empty document; the editor is still showing "
            + (f"content ({after.get('length', '?')} chars)" if after.get("state") == "text" else
               "a document UI Automation cannot read, and no new tab came up")
            + ". Refusing so the user's open document is not modified."
        ),
        "document": after or before,
    }


def _tab_names(args: Dict[str, Any]) -> List[str]:
    """Names of the tabs the window shows (visible ones), for new_document's proof on an unreadable editor."""
    try:
        root = _resolve_window(args or {})
        nodes, _controls, _hash = serialize_tree(root, max_nodes=600, max_depth=40, interactive_only=False, include_offscreen=False)
    except Exception:  # noqa: BLE001
        return []
    return [str(n.get("name") or "") for n in nodes if n.get("type") == "TabItem"]


@com_thread
def handle_editor_new_document(args: Dict[str, Any]) -> Dict[str, Any]:
    return new_document(args)


@com_thread
def handle_focused_document(args: Dict[str, Any]) -> Dict[str, Any]:
    return focused_document(args)


@com_thread
def handle_ui_click(args: Dict[str, Any]) -> Dict[str, Any]:
    """Activate an element by id. Prefers UIA patterns (no mouse movement, works when occluded),
    falls back to a real click at the element's centre."""
    if not UIA_AVAILABLE:
        return _unavailable("ui_click")
    control, node = _lookup(args)
    button = str(args.get("button") or "left").lower()
    method = ""
    try:
        control.SetFocus()
    except Exception:  # noqa: BLE001
        pass
    if button == "left" and not bool(args.get("force_mouse", False)):
        for pattern_name, action in (
            ("GetInvokePattern", lambda p: p.Invoke()),
            ("GetTogglePattern", lambda p: p.Toggle()),
            ("GetSelectionItemPattern", lambda p: p.Select()),
            ("GetExpandCollapsePattern", lambda p: p.Expand()),
        ):
            try:
                pattern = getattr(control, pattern_name)()
                if pattern is not None:
                    action(pattern)
                    method = pattern_name.replace("Get", "").replace("Pattern", "").lower()
                    break
            except Exception:  # noqa: BLE001
                continue
    if not method:
        try:
            if button == "right":
                control.RightClick(waitTime=0.05)
            elif button == "double":
                control.DoubleClick(waitTime=0.05)
            else:
                control.Click(waitTime=0.05)
            method = f"mouse_{button}"
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"click failed: {exc}", "element": node}
    return {"ok": True, "method": method, "element": {k: node.get(k) for k in ("id", "type", "name", "rect")}}


@com_thread
def handle_ui_set_value(args: Dict[str, Any]) -> Dict[str, Any]:
    """Set text on an edit/document/combo by id. ValuePattern first (atomic, unicode-safe); otherwise
    focus + select-all + typed keys. Never touches the clipboard."""
    if not UIA_AVAILABLE:
        return _unavailable("ui_set_value")
    control, node = _lookup(args)
    text = str(args.get("text", ""))
    submit = bool(args.get("submit", False))
    method = ""
    try:
        vp = control.GetValuePattern()
        if vp is not None and not bool(getattr(vp, "IsReadOnly", False)):
            vp.SetValue(text)
            method = "value_pattern"
    except Exception:  # noqa: BLE001
        method = ""
    if not method:
        try:
            control.SetFocus()
            time.sleep(0.05)
            if bool(args.get("replace", True)):
                auto.SendKeys("{Ctrl}a", waitTime=0.02)
            escaped = "".join("{{}" if ch == "{" else "{}}" if ch == "}" else ch for ch in text)  # uiautomation SendKeys syntax
            auto.SendKeys(escaped, interval=0.005, waitTime=0.02)
            method = "send_keys"
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"set_value failed: {exc}", "element": node}
    if submit:
        try:
            auto.SendKeys("{Enter}", waitTime=0.02)
        except Exception:  # noqa: BLE001
            pass
    readback = ""
    try:
        readback = _control_value(control, node.get("type", ""))
    except Exception:  # noqa: BLE001
        pass
    verified = (text[:200] in readback) if readback else None
    return {"ok": True, "method": method, "verified": verified, "readback": readback[:200],
            "element": {k: node.get(k) for k in ("id", "type", "name")}}


@com_thread
def current_tree_hash(max_nodes: int = 200) -> str:
    """Cheap fingerprint of the active window's interactive tree (used for change detection / state diffs)."""
    if not UIA_AVAILABLE:
        return ""
    try:
        root = _resolve_window({})
        _nodes, _controls, tree_hash = serialize_tree(root, max_nodes=max_nodes, interactive_only=True)
        return tree_hash
    except Exception:  # noqa: BLE001
        return ""


@com_thread
def handle_ui_wait_change(args: Dict[str, Any]) -> Dict[str, Any]:
    """Block until the active window's tree differs from `before_hash` (default: the latest snapshot)."""
    if not UIA_AVAILABLE:
        return _unavailable("ui_wait_change")
    timeout = max(0.1, min(float(args.get("timeout_seconds", 5.0) or 5.0), 60.0))
    interval = max(0.05, min(float(args.get("interval_seconds", 0.25) or 0.25), 2.0))
    before = str(args.get("before_hash") or (_SNAPSHOTS.get(_LATEST_SNAPSHOT_ID, {}).get("hash") if _LATEST_SNAPSHOT_ID else "") or current_tree_hash())
    t0 = time.perf_counter()
    after = before
    while time.perf_counter() - t0 < timeout:
        after = current_tree_hash()
        if after and after != before:
            return {"ok": True, "changed": True, "before_hash": before, "after_hash": after, "elapsed_ms": int((time.perf_counter() - t0) * 1000)}
        time.sleep(interval)
    return {"ok": True, "changed": False, "before_hash": before, "after_hash": after, "elapsed_ms": int((time.perf_counter() - t0) * 1000)}


# ----------------------------------------------------------------------------- set-of-marks
def draw_marks(image: Any, nodes: List[Dict[str, Any]], max_marks: int = 60) -> Tuple[Any, List[Dict[str, Any]]]:
    """Overlay numbered boxes on a PIL image for the given nodes (screen coordinates). Pure; testable."""
    from PIL import ImageDraw, ImageFont  # local import: PIL is a pyautogui dependency

    draw = ImageDraw.Draw(image, "RGBA")
    try:
        font = ImageFont.truetype("arial.ttf", 14)
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()
    marks: List[Dict[str, Any]] = []
    width, height = image.size
    for node in nodes:
        if len(marks) >= max_marks:
            break
        l, t, r, b = node.get("rect") or [0, 0, 0, 0]
        if r - l < 4 or b - t < 4 or r < 0 or b < 0 or l > width or t > height:
            continue
        mark = len(marks) + 1
        draw.rectangle([l, t, r, b], outline=(255, 64, 0, 230), width=2)
        label = str(mark)
        tw = draw.textlength(label, font=font) if hasattr(draw, "textlength") else 8 * len(label)
        lx, ly = max(0, l), max(0, t - 18)
        draw.rectangle([lx, ly, lx + tw + 8, ly + 18], fill=(255, 64, 0, 235))
        draw.text((lx + 4, ly + 1), label, fill=(255, 255, 255, 255), font=font)
        marks.append({"mark": mark, "id": node.get("id"), "type": node.get("type"), "name": node.get("name"),
                      "rect": [l, t, r, b], "center": [(l + r) // 2, (t + b) // 2]})
    return image, marks


@com_thread
def handle_screenshot_marks(args: Dict[str, Any], capture_screenshot: Callable[[], Any],
                            text_nodes: Optional[Callable[[Any], List[Dict[str, Any]]]] = None) -> Dict[str, Any]:
    """Set-of-marks screenshot: numbered boxes over interactive elements, plus the mark table. The model
    replies with a mark number; the agent maps it to ui_click(id) or a centre click. D3 (11fj.18): when the tree
    gives nothing (a game, a canvas, a remote desktop), the screen's text lines are the marks (centre clicks)."""
    image = capture_screenshot()
    nodes: List[Dict[str, Any]] = []
    snapshot_id = ""
    if UIA_AVAILABLE:
        try:
            tree = handle_ui_tree({"max_nodes": int(args.get("max_nodes", 120) or 120)})
            nodes = tree.get("nodes", [])[1:]  # skip the window node itself
            snapshot_id = tree.get("snapshot_id", "")
        except Exception:  # noqa: BLE001
            nodes = []
    source = "ui_tree"
    if not nodes and callable(text_nodes):
        nodes, source = text_nodes(image.copy()), "screen_text"
    image, marks = draw_marks(image, nodes, max_marks=int(args.get("max_marks", 60) or 60))
    max_width = int(args.get("max_width", 1280) or 1280)
    scale = 1.0
    if max_width and image.width > max_width:
        scale = max_width / float(image.width)
        image = image.resize((max_width, max(1, int(image.height * scale))))
    if image.mode not in {"RGB", "L"}:
        image = image.convert("RGB")
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=70)
    return {
        "ok": True,
        "snapshot_id": snapshot_id,
        "mark_count": len(marks),
        "marks": marks,
        "marks_from": source,
        "scale": round(scale, 4),
        "image_base64": base64.b64encode(buf.getvalue()).decode("ascii"),
        "mime_type": "image/jpeg",
        "hint": "Reply with a mark number; use ui_click(id=<mark's id>) or mouse_click at the mark's center.",
    }


def capability_status() -> Dict[str, Any]:
    return {"ui_automation": UIA_AVAILABLE, "error": UIA_IMPORT_ERROR or None}
