"""action_recorder.py -- "watch me do this" (11ci): the OWNER's own desktop actions, captured as facts.

The owner says "watch me <do something>", does it once with his own mouse and keyboard, says "stop
recording". This module watches with two low-level Windows hooks (WH_MOUSE_LL / WH_KEYBOARD_LL, ctypes,
no new dependency) and turns what it sees into EVENTS the service compiles into a learned skill:

  click        -> the element under the pointer at button-down (UI Automation: type, name, automation id)
                  and the window it lives in (title, process)
  typed        -> the characters typed into one focused element, coalesced (backspace edits the buffer),
                  flushed by a click, a special key, a chord, idle time or stop
  key / hotkey -> Enter, Tab, Escape, arrows, F-keys; Ctrl/Alt/Win chords

What it never records: injected input (OpenFist's own pyautogui keystrokes carry the INJECTED flag, so
a recording cannot loop back on itself), and the characters typed into a password field (UIA IsPassword):
the event says `secret_typed` and nothing else -- 11v, the owner types his own credentials, the record
has none. Nothing here acts; the hooks call the next hook in the chain and let every event through.

The hook callbacks only enqueue raw facts (a slow low-level hook is silently removed by Windows); a
worker thread owns the UI Automation lookups and the coalescing. `Session` is pure Python so the
coalescing is testable without a desktop: resolvers are injected.

The browser half (11ci.2): every OpenFist-managed Playwright page (its persistent profile, or the owner's
own Chrome attached over CDP) gets a small page script that buffers the owner's clicks, field changes and
Enter presses with a stable selector for each element (`#id`, `[name=]`, `[aria-label=]`, `text=`, else a
short CSS path). The host drains that buffer once a second and on stop, and notes navigations. A password
field's value is never buffered (`secret: true`). The desktop hooks see those same clicks through the
browser's own accessibility tree; the service prefers the page's account when it has one.
"""
import ctypes
import queue
import sys
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

IS_WINDOWS = sys.platform.startswith("win")
try:  # pragma: no cover - Windows only
    import uiautomation as auto  # type: ignore
except Exception:  # noqa: BLE001
    auto = None  # type: ignore

IDLE_FLUSH_SECONDS = 2.5
MAX_EVENTS = 400
MAX_RECORDING_SECONDS = 30 * 60
SPECIAL_KEYS = {0x08: "backspace", 0x09: "tab", 0x0D: "enter", 0x1B: "esc", 0x20: " ", 0x2E: "delete", 0x25: "left", 0x26: "up",
                0x27: "right", 0x28: "down", 0x24: "home", 0x23: "end", 0x21: "pageup", 0x22: "pagedown", 0x2D: "insert"}
SPECIAL_KEYS.update({0x70 + i: f"f{i + 1}" for i in range(12)})
MODIFIER_VKS = {0x10, 0x11, 0x12, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C, 0x14}   # shift/ctrl/alt/win/capslock
INJECTED_KEY = 0x10
INJECTED_MOUSE = 0x01


PAGE_SCRIPT = r"""
(() => {
  if (window.__openfist_rec_installed) return;
  window.__openfist_rec_installed = true;
  window.__openfist_events = [];
  try { const kept = sessionStorage.getItem('__openfist_events'); if (kept) { window.__openfist_events = JSON.parse(kept) || []; } } catch (e) {}
  const push = (ev) => { window.__openfist_events.push(ev); try { sessionStorage.setItem('__openfist_events', JSON.stringify(window.__openfist_events.slice(-200))); } catch (e) {} };
  const esc = (s) => (window.CSS && CSS.escape) ? CSS.escape(s) : String(s).replace(/([^\w-])/g, '\\$1');
  const attr = (el, name) => { const v = el.getAttribute && el.getAttribute(name); return v && v.length < 120 ? v : ''; };
  const sel = (el) => {
    if (!el || el.nodeType !== 1) return '';
    const tag = el.tagName.toLowerCase();
    if (el.id && !/^\d|^[a-z]+\d{3,}|[:_-][a-z0-9]{6,}$/i.test(el.id)) return '#' + esc(el.id);
    for (const a of ['name', 'data-testid', 'aria-label', 'placeholder', 'title']) { const v = attr(el, a); if (v) return tag + '[' + a + '="' + v.replace(/"/g, '\\"') + '"]'; }
    const text = (el.innerText || el.value || '').trim().replace(/\s+/g, ' ');
    if (/^(a|button|summary)$/.test(tag) || /^(button|link|tab|menuitem)$/.test(attr(el, 'role'))) { if (text && text.length <= 60) return 'text=' + text; }
    const parts = [];
    let node = el;
    while (node && node.nodeType === 1 && parts.length < 5) {
      let part = node.tagName.toLowerCase();
      if (node.id && !/^\d/.test(node.id)) { parts.unshift('#' + esc(node.id)); break; }
      const sibs = Array.from(node.parentNode ? node.parentNode.children : []).filter(c => c.tagName === node.tagName);
      if (sibs.length > 1) part += ':nth-of-type(' + (sibs.indexOf(node) + 1) + ')';
      parts.unshift(part);
      node = node.parentNode;
    }
    return parts.join(' > ');
  };
  const secretField = (t) => { const type = (t.type || '').toLowerCase(); const hint = [t.name, t.id, t.autocomplete, t.getAttribute && t.getAttribute('aria-label')].join(' '); return type === 'password' || /passw|passcode|\botp\b|one[\s_-]?time|verification|security[\s_-]?code|totp|2fa/i.test(hint); };
  document.addEventListener('click', (e) => {
    const t = (e.target && e.target.closest) ? (e.target.closest('a,button,input,select,textarea,[role=button],[role=link],[role=tab],[role=menuitem],label,summary') || e.target) : e.target;
    if (!t || t.nodeType !== 1) return;
    push({ kind: 'browser_click', t: Date.now(), selector: sel(t), tag: t.tagName.toLowerCase(), text: (t.innerText || t.value || '').trim().replace(/\s+/g, ' ').slice(0, 80), url: location.href });
  }, true);
  document.addEventListener('change', (e) => {
    const t = e.target;
    if (!t || t.nodeType !== 1 || !('value' in t)) return;
    const tag = t.tagName.toLowerCase();
    if (!/^(input|textarea|select)$/.test(tag)) return;
    const type = (t.type || '').toLowerCase();
    if (/^(checkbox|radio|file|submit|button)$/.test(type)) return;
    const secret = secretField(t);
    push({ kind: 'browser_input', t: Date.now(), selector: sel(t), tag, input_type: type, secret, value: secret ? '' : String(t.value || '').slice(0, 4000), url: location.href });
  }, true);
  document.addEventListener('keydown', (e) => {
    const t = e.target;
    if (e.key === 'Enter' && t && t.nodeType === 1 && /^(input|textarea)$/i.test(t.tagName)) push({ kind: 'browser_key', t: Date.now(), key: 'enter', selector: sel(t), url: location.href });
  }, true);
})();
"""
DRAIN_SCRIPT = "() => { const e = window.__openfist_events || []; window.__openfist_events = []; try { sessionStorage.removeItem('__openfist_events'); } catch (x) {} return e; }"


def attach_page(page: Any) -> str:
    """Install the page script for this page's future navigations and its current document. Playwright thread only."""
    try:
        page.add_init_script(PAGE_SCRIPT)
    except Exception:  # noqa: BLE001 - an init script already added, or a closed page
        pass
    try:
        page.evaluate(PAGE_SCRIPT)
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"[:120]
    return ""


def drain_page(page: Any) -> List[Dict[str, Any]]:
    """The events the page buffered since the last drain. Playwright thread only."""
    try:
        out = page.evaluate(DRAIN_SCRIPT)
    except Exception:  # noqa: BLE001 - mid-navigation or closed: nothing to read this time
        return []
    return [e for e in out if isinstance(e, dict)] if isinstance(out, list) else []


def page_url(page: Any) -> str:
    try:
        return str(page.url or "")
    except Exception:  # noqa: BLE001
        return ""


class Session:
    """One recording: raw facts in, coalesced events out. Pure Python; the resolvers look things up."""

    def __init__(self, label: str, resolve_point: Callable[[int, int], Dict[str, Any]], resolve_focus: Callable[[], Dict[str, Any]],
                 window_at: Callable[[Optional[int], Optional[int]], Dict[str, Any]], now: Callable[[], float] = time.time):
        self.id = uuid.uuid4().hex[:12]
        self.label = str(label or "").strip()
        self.started = now()
        self.now = now
        self._resolve_point, self._resolve_focus, self._window_at = resolve_point, resolve_focus, window_at
        self.events: List[Dict[str, Any]] = []
        self._typed: List[str] = []
        self._typed_meta: Optional[Dict[str, Any]] = None
        self._typed_secret = False
        self._last_key_at = 0.0
        self.stopped: Optional[float] = None
        self.error = ""
        self._page_urls: Dict[str, str] = {}
        self._last_browser_click_at = 0.0
        self.browser_pages = 0

    # -- raw facts -------------------------------------------------------------------------------------
    def click(self, x: int, y: int, button: str = "left") -> None:
        self.flush_typed()
        window = self._safe(self._window_at, x, y) or {}
        element = self._safe(self._resolve_point, x, y) or {}
        self._add({"kind": "click", "button": button, "x": int(x), "y": int(y), "window": window, "element": element})

    def key(self, vk: int, char: str, ctrl: bool = False, alt: bool = False, win: bool = False, shift: bool = False) -> None:
        if vk in MODIFIER_VKS:
            return
        if ctrl or alt or win:
            self.flush_typed()
            keys = [m for m, on in (("ctrl", ctrl), ("alt", alt), ("win", win), ("shift", shift)) if on]
            plain = char.lower() if char else (chr(vk).lower() if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A else f"vk{vk}")
            keys.append(SPECIAL_KEYS.get(vk, plain).strip() or f"vk{vk}")
            self._add({"kind": "hotkey", "keys": keys, "window": self._safe(self._window_at, None, None) or {}})
            return
        if vk == 0x08 and self._typed:            # backspace edits what was typed, as it did on screen
            self._typed.pop()
            self._last_key_at = self.now()
            return
        if vk in SPECIAL_KEYS and vk != 0x20:
            self.flush_typed()
            self._add({"kind": "key", "key": SPECIAL_KEYS[vk], "window": self._safe(self._window_at, None, None) or {}})
            return
        if not char:
            return
        if not self._typed and self._typed_meta is None:
            focus = self._safe(self._resolve_focus) or {}
            self._typed_meta = {"window": self._safe(self._window_at, None, None) or {}, "element": focus}
            self._typed_secret = bool(focus.get("is_password"))
        if not self._typed_secret:
            self._typed.append(char)
        else:
            self._typed.append("")           # counts a keystroke, keeps no character
        self._last_key_at = self.now()

    def browser(self, session_id: str, url: str, events: List[Dict[str, Any]]) -> None:
        """What one page buffered since the last drain, plus a navigation when its URL moved on its own."""
        for ev in events:
            kind = str(ev.get("kind") or "")
            if kind not in ("browser_click", "browser_input", "browser_key"):
                continue
            if ev.get("secret"):
                out = {"kind": "secret_typed", "browser": True, "session_id": session_id, "selector": str(ev.get("selector") or "")[:300], "url": str(ev.get("url") or "")[:500]}
            else:
                out = {k: ev.get(k) for k in ("selector", "tag", "text", "input_type", "value", "key") if ev.get(k) not in (None, "")}
                out.update({"kind": kind, "browser": True, "session_id": session_id, "url": str(ev.get("url") or "")[:500]})
                if "selector" in out:
                    out["selector"] = str(out["selector"])[:300]
                if "value" in out:
                    out["value"] = str(out["value"])[:4000]
            if kind == "browser_click":
                self._last_browser_click_at = self.now()
            self.flush_typed()
            self._add(out)
        known = self._page_urls.get(session_id)
        if url and url != known:
            if known is not None and self.now() - self._last_browser_click_at > 3.0:
                self._add({"kind": "browser_navigate", "browser": True, "session_id": session_id, "url": url[:500]})
            elif known is None:
                self._add({"kind": "browser_navigate", "browser": True, "session_id": session_id, "url": url[:500], "first": True})
            self._page_urls[session_id] = url

    def tick(self) -> None:
        if self._typed_meta is not None and self.now() - self._last_key_at >= IDLE_FLUSH_SECONDS:
            self.flush_typed()

    def flush_typed(self) -> None:
        meta = self._typed_meta
        if meta is None:
            return
        n = len(self._typed)
        text = "".join(self._typed)
        self._typed, self._typed_meta, secret = [], None, self._typed_secret
        self._typed_secret = False
        if n == 0:
            return
        if secret:
            self._add({"kind": "secret_typed", "window": meta["window"], "element": _public_element(meta["element"])})
        else:
            self._add({"kind": "typed", "text": text, "window": meta["window"], "element": meta["element"]})

    def stop(self) -> Dict[str, Any]:
        self.flush_typed()
        self.stopped = self.now()
        return self.summary()

    def summary(self) -> Dict[str, Any]:
        return {"recording_id": self.id, "label": self.label, "started": self.started, "stopped": self.stopped,
                "seconds": round((self.stopped or self.now()) - self.started, 1), "events": list(self.events),
                "event_count": len(self.events), "browser_pages": self.browser_pages, "error": self.error}

    # -- internals -------------------------------------------------------------------------------------
    def _add(self, event: Dict[str, Any]) -> None:
        if len(self.events) >= MAX_EVENTS:
            self.error = f"recording capped at {MAX_EVENTS} events"
            return
        event["t"] = round(self.now() - self.started, 3)
        self.events.append(event)

    @staticmethod
    def _safe(fn: Callable, *args: Any) -> Any:
        try:
            return fn(*args)
        except Exception:  # noqa: BLE001 - a lookup that fails is a missing fact, not a stopped recording
            return None


def _public_element(element: Dict[str, Any]) -> Dict[str, Any]:
    """A password field's identity without anything typed into it."""
    return {k: element.get(k) for k in ("type", "name", "automation_id") if element.get(k)}


# --------------------------------------------------------------------------------- the Windows side
if IS_WINDOWS:  # pragma: no cover - needs a desktop
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    LRESULT = ctypes.c_ssize_t
    HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

    class MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    user32.SetWindowsHookExW.restype = wintypes.HHOOK
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
    user32.CallNextHookEx.restype = LRESULT
    user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    user32.GetAncestor.restype = wintypes.HWND
    user32.WindowFromPoint.restype = wintypes.HWND
    user32.WindowFromPoint.argtypes = [wintypes.POINT]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE          # a truncated 64-bit handle was "error 126: module not found"
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]

    def _window_info(hwnd: int) -> Dict[str, Any]:
        root = user32.GetAncestor(hwnd, 2) or hwnd            # GA_ROOT
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(root, buf, 512)
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(root, ctypes.byref(pid))
        name = ""
        handle = kernel32.OpenProcess(0x1000, False, pid.value)   # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            try:
                size = wintypes.DWORD(1024)
                path = ctypes.create_unicode_buffer(1024)
                if kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
                    name = path.value.replace("/", "\\").rsplit("\\", 1)[-1]
            finally:
                kernel32.CloseHandle(handle)
        return {"title": buf.value, "process": name.lower(), "pid": int(pid.value), "hwnd": int(root)}

    def window_at(x: Optional[int], y: Optional[int]) -> Dict[str, Any]:
        if x is None or y is None:
            return _window_info(user32.GetForegroundWindow())
        return _window_info(user32.WindowFromPoint(wintypes.POINT(int(x), int(y))))

    def _element_facts(control: Any) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        if control is None:
            return out
        try:
            out["type"] = str(control.ControlTypeName or "").replace("Control", "")
            out["name"] = str(control.Name or "")[:200]
            out["automation_id"] = str(control.AutomationId or "")[:120]
            try:
                out["is_password"] = bool(control.GetPropertyValue(getattr(auto.PropertyId, "IsPasswordProperty", 30019)))
            except Exception:  # noqa: BLE001
                out["is_password"] = False
            r = control.BoundingRectangle
            out["rect"] = [int(r.left), int(r.top), int(r.right), int(r.bottom)]
        except Exception:  # noqa: BLE001
            pass
        return out

    def resolve_point(x: int, y: int) -> Dict[str, Any]:
        return _element_facts(auto.ControlFromPoint(int(x), int(y))) if auto else {}

    def resolve_focus() -> Dict[str, Any]:
        return _element_facts(auto.GetFocusedControl()) if auto else {}

    def _char_for(vk: int, scan: int) -> str:
        state = (ctypes.c_ubyte * 256)()
        user32.GetKeyboardState(state)
        for mod in (0x10, 0x11, 0x12, 0x14):          # the live state of shift/ctrl/alt/caps, not the stale thread state
            pressed = user32.GetAsyncKeyState(mod) & 0x8000
            state[mod] = 0x80 if pressed else 0
            if mod == 0x14:
                state[mod] = 0x01 if (user32.GetKeyState(0x14) & 1) else 0
        buf = ctypes.create_unicode_buffer(8)
        owner_pid = wintypes.DWORD(0)
        layout = user32.GetKeyboardLayout(user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(owner_pid)))
        n = user32.ToUnicodeEx(vk, scan, state, buf, 8, 0, layout)
        text = buf.value[:n] if n > 0 else ""
        return text if text.isprintable() else ""


class Recorder:
    """The one live recording on this machine: hooks on their own message-loop thread, a worker for lookups."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.session: Optional[Session] = None
        self._raw: "queue.Queue[tuple]" = queue.Queue()
        self._hook_thread: Optional[threading.Thread] = None
        self._worker: Optional[threading.Thread] = None
        self._hook_tid = 0
        self._stop = threading.Event()
        self._hooks: List[Any] = []
        self._procs: List[Any] = []
        self._pump: Optional[Callable[[], None]] = None
        self._last_pump = 0.0

    def available(self) -> bool:
        return IS_WINDOWS

    def start(self, label: str, pump: Optional[Callable[[], None]] = None) -> Dict[str, Any]:
        """`pump` (optional) drains every open browser page into the session; called about once a second and at stop."""
        if not IS_WINDOWS:
            raise RuntimeError("recording needs a Windows desktop (low-level input hooks)")
        with self._lock:
            if self.session and self.session.stopped is None:
                return {"ok": True, "already": True, **self.session.summary()}
            self._stop.clear()
            self._pump = pump
            self.session = Session(label, resolve_point, resolve_focus, window_at)
            self._worker = threading.Thread(target=self._work, name="openfist-record-worker", daemon=True)
            self._worker.start()
            ready = threading.Event()
            self._hook_thread = threading.Thread(target=self._hook_loop, args=(ready,), name="openfist-record-hooks", daemon=True)
            self._hook_thread.start()
            if not ready.wait(3.0) or not self._hooks:
                self._stop.set()
                err = self.session.error or "could not install the input hooks"
                self.session = None
                raise RuntimeError(err)
            return {"ok": True, "already": False, **self.session.summary()}

    def status(self) -> Dict[str, Any]:
        with self._lock:
            if not self.session:
                return {"ok": True, "recording": False}
            s = self.session.summary()
            return {"ok": True, "recording": self.session.stopped is None, **s}

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            if not self.session or self.session.stopped is not None:
                return {"ok": False, "recording": False, "error": "nothing is being recorded"}
            self._stop.set()
            if self._hook_tid:
                user32.PostThreadMessageW(self._hook_tid, 0x0012, 0, 0)     # WM_QUIT
            if self._hook_thread:
                self._hook_thread.join(2.0)
            if self._worker:
                self._worker.join(2.0)
            self._drain_browser()
            self._pump = None
            out = self.session.stop()
            out["ok"] = True
            return out

    def _drain_browser(self) -> None:
        pump = self._pump
        if pump is None:
            return
        try:
            pump()
        except Exception as exc:  # noqa: BLE001 - a page that will not answer is a missing fact
            if self.session and not self.session.error:
                self.session.error = f"browser drain failed: {type(exc).__name__}"
        self._last_pump = time.time()

    # -- threads ---------------------------------------------------------------------------------------
    def _hook_loop(self, ready: threading.Event) -> None:  # pragma: no cover - needs a desktop
        self._hook_tid = kernel32.GetCurrentThreadId()

        def mouse_proc(n_code, w_param, l_param):
            try:
                if n_code == 0 and w_param in (0x0201, 0x0204):          # WM_LBUTTONDOWN / WM_RBUTTONDOWN
                    info = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    if not (info.flags & INJECTED_MOUSE):
                        self._raw.put(("click", int(info.pt.x), int(info.pt.y), "left" if w_param == 0x0201 else "right"))
            except Exception:  # noqa: BLE001
                pass
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        def key_proc(n_code, w_param, l_param):
            try:
                if n_code == 0 and w_param in (0x0100, 0x0104):          # WM_KEYDOWN / WM_SYSKEYDOWN
                    info = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    if not (info.flags & INJECTED_KEY):
                        vk = int(info.vkCode)
                        mods = {m: bool(user32.GetAsyncKeyState(v) & 0x8000) for m, v in (("ctrl", 0x11), ("alt", 0x12), ("shift", 0x10))}
                        mods["win"] = bool((user32.GetAsyncKeyState(0x5B) | user32.GetAsyncKeyState(0x5C)) & 0x8000)
                        char = "" if (mods["ctrl"] or mods["alt"] or mods["win"] or vk in MODIFIER_VKS) else _char_for(vk, int(info.scanCode))
                        self._raw.put(("key", vk, char, mods))
            except Exception:  # noqa: BLE001
                pass
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        self._procs = [HOOKPROC(mouse_proc), HOOKPROC(key_proc)]
        self._hooks = []
        module = kernel32.GetModuleHandleW(None)
        for idx, proc in ((14, self._procs[0]), (13, self._procs[1])):
            h = user32.SetWindowsHookExW(idx, proc, module, 0) or user32.SetWindowsHookExW(idx, proc, None, 0)
            if h:
                self._hooks.append(h)
        if len(self._hooks) < 2 and self.session:
            self.session.error = f"SetWindowsHookEx failed (error {ctypes.get_last_error()})"
            for h in self._hooks:
                user32.UnhookWindowsHookEx(h)
            self._hooks = []
        ready.set()
        if not self._hooks:
            return
        msg = wintypes.MSG()
        while not self._stop.is_set() and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        for h in self._hooks:
            user32.UnhookWindowsHookEx(h)
        self._hooks = []

    def _work(self) -> None:  # pragma: no cover - needs a desktop
        initializer = auto.UIAutomationInitializerInThread() if auto else None
        try:
            if initializer:
                initializer.__enter__()
            while not self._stop.is_set():
                s = self.session
                if s is None:
                    return
                if self.session and time.time() - s.started > MAX_RECORDING_SECONDS:
                    s.error = "recording stopped after 30 minutes"
                    self._stop.set()
                    break
                if self._pump is not None and time.time() - self._last_pump >= 1.0:
                    self._drain_browser()
                try:
                    item = self._raw.get(timeout=0.5)
                except queue.Empty:
                    s.tick()
                    continue
                if item[0] == "click":
                    s.click(item[1], item[2], item[3])
                elif item[0] == "key":
                    mods = item[3]
                    s.key(item[1], item[2], ctrl=mods.get("ctrl", False), alt=mods.get("alt", False), win=mods.get("win", False), shift=mods.get("shift", False))
            while True:                                   # drain what arrived before the hooks came down
                try:
                    item = self._raw.get_nowait()
                except queue.Empty:
                    break
                if self.session and item[0] == "click":
                    self.session.click(item[1], item[2], item[3])
                elif self.session and item[0] == "key":
                    mods = item[3]
                    self.session.key(item[1], item[2], ctrl=mods.get("ctrl", False), alt=mods.get("alt", False), win=mods.get("win", False), shift=mods.get("shift", False))
        finally:
            if initializer:
                try:
                    initializer.__exit__(None, None, None)
                except Exception:  # noqa: BLE001
                    pass


RECORDER = Recorder()
