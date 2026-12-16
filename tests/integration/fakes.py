"""
Deterministic fakes for end-to-end agent-loop tests.

FakeWorld    — a simulated Windows desktop + workspace the host tools act on (processes, windows,
               UI trees with values, files). Every tool result has the same shape the real runner
               returns, so run_agent cannot tell the difference.
ScriptedLLM  — answers /api/chat and /api/generate from a policy function that sees the messages and
               the world, so a test can encode "a competent model", "a hallucinating model", "a model
               that emits garbage JSON" and check what the orchestrator does with each.
mock_transport(world, llm) — an httpx.MockTransport routing the orchestrator's HTTP calls
               (Ollama + tool runner) into the two fakes.

No network, no GPU, no Windows. Runs in CI in a few seconds.
"""
from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import httpx


# --------------------------------------------------------------------------- world
@dataclass
class FakeApp:
    """A text editor with TABS, like Windows 11 Notepad and Notepad++: several of the user's documents live
    inside one process, so `.text` means "the active tab" and the other tabs must survive untouched."""

    process: str
    title: str
    pid: int
    tabs: List[str] = field(default_factory=lambda: [""])
    active_tab: int = 0
    focused_edit_id: int = 2
    launched_by_agent: bool = True   # False = the user's own window (pre-existing); the typing guard protects it

    @property
    def text(self) -> str:
        return self.tabs[self.active_tab] if self.tabs else ""

    @text.setter
    def text(self, value: str) -> None:
        if not self.tabs:
            self.tabs = [""]
        self.tabs[self.active_tab] = value

    def new_tab(self) -> int:
        self.tabs.append("")
        self.active_tab = len(self.tabs) - 1
        return self.active_tab


@dataclass
class FakeWorld:
    apps: List[FakeApp] = field(default_factory=list)
    files: Dict[str, str] = field(default_factory=dict)
    # 11bs: the owner's own disk, as file_search / file_fetch see it. One resume in Documents.
    disk: Dict[str, bytes] = field(default_factory=lambda: {
        "C:\\Users\\alex\\Documents\\Resumes 2026\\Alex Doe SDM.pdf": b"%PDF-1.4 resume",
        # 11bt: a learnable folder. Text files, so the fake needs no PDF library; the real PDF/DOCX
        # readers are exercised by tests/test_learn_my_documents.py.
        "C:\\Users\\alex\\Documents\\Campaign\\oracle_summary.txt":
            b"Software Development Manager at Contoso Cloud; led Northwind Analytics (NWA).",
        "C:\\Users\\alex\\Documents\\Campaign\\leidos_offer.md": b"# Initech\nOCI Architect and Engineering Manager, July 2026.",
        "C:\\Users\\alex\\Documents\\Campaign\\headshot.jpg": b"\xff\xd8not text",
    })
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    commands: List[str] = field(default_factory=list)
    next_pid: int = 1000
    fail_tools: Dict[str, int] = field(default_factory=dict)   # tool -> how many times it should fail first
    typing_guard: bool = True   # mirror host_control_main.enforce_typing_guard (mode "launched")
    folders: set = field(default_factory=set)
    sessions: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    user_browser_tabs: List[Dict[str, str]] = field(default_factory=list)   # the user's own Chrome (CDP); empty = not running
    pages: Dict[str, Dict[str, str]] = field(default_factory=lambda: {
        "https://example.com": {"title": "Example Domain", "text": "Example Domain. This domain is for use in illustrative examples."},
        "https://httpbin.org/json": {"title": "", "text": '{"slideshow": {"author": "Yours Truly", "title": "Sample Slide Show"}}'},
        # 11bk: two articles long enough to pass __research_read__'s cookie-wall rule (>= 400 chars),
        # so the research.web workflow can be driven end to end through this world.
        "https://pinpane.example/always-on-top": {
            "title": "Clearing WS_EX_TOPMOST from a window",
            "text": ("A window stays above every other window when its extended style carries WS_EX_TOPMOST. "
                     "To put it back you do not need to close it: call SetWindowPos with HWND_NOTOPMOST as the "
                     "insert-after handle and pass SWP_NOMOVE, SWP_NOSIZE and SWP_NOACTIVATE so nothing else "
                     "about the window changes. From PowerShell the usual route is Add-Type with a small "
                     "DllImport block for user32.dll, then Get-Process to find the MainWindowHandle of the "
                     "process you want, then one SetWindowPos call. The change is immediate and the window "
                     "keeps its size and position. This works for any top-level window you own the desktop for.") * 1},
        "https://docs.example/setwindowpos": {
            "title": "SetWindowPos function (winuser.h)",
            "text": ("SetWindowPos changes the size, position, and Z order of a child, pop-up, or top-level window. "
                     "hWndInsertAfter may be HWND_TOPMOST to place the window above all non-topmost windows, or "
                     "HWND_NOTOPMOST to place it above all non-topmost windows behind all topmost windows -- this "
                     "flag has no effect if the window is already a non-topmost window. uFlags is a combination "
                     "of SWP_NOMOVE, SWP_NOSIZE, SWP_NOACTIVATE, SWP_SHOWWINDOW and others. Return value is nonzero "
                     "on success. Remarks: if you have changed certain window data using SetWindowLong, you must "
                     "call SetWindowPos for the changes to take effect.") * 1},
    })
    # 11bk: what a search engine answers when the research workflow asks for `search_results`.
    search_results: List[Dict[str, str]] = field(default_factory=lambda: [
        {"url": "https://pinpane.example/always-on-top", "title": "Clearing WS_EX_TOPMOST from a window",
         "snippet": "call SetWindowPos with HWND_NOTOPMOST"},
        {"url": "https://docs.example/setwindowpos", "title": "SetWindowPos function (winuser.h)",
         "snippet": "changes the size, position, and Z order of a window"},
    ])

    def preexisting_app(self, process: str, title: str, text: str = "") -> "FakeApp":
        """A window the user already had open (e.g. Notepad++ with a document). Becomes the foreground window."""
        self.next_pid += 1
        app = FakeApp(process=process, title=title, pid=self.next_pid, tabs=[text], launched_by_agent=False)
        self.apps.append(app)
        return app

    def _guarded_target(self, tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Return {'app': FakeApp} or an error dict, applying the same rules as the real host agent."""
        app = self.active()
        if not app:
            return {"error": "no active window"}
        if not self.typing_guard or args.get("allow_foreign_window"):
            return {"app": app}
        target = str(args.get("target_process") or "").lower().replace(".exe", "")
        title = str(args.get("target_title") or "").lower()
        if target or title:
            if (target and app.process == target) or (title and title in app.title.lower()):
                return {"app": app}
            wanted = next((a for a in reversed(self.apps) if (target and a.process == target) or (title and title in a.title.lower())), None)
            if wanted:   # focus it, like the host does
                self.apps.remove(wanted)
                self.apps.append(wanted)
                return {"app": wanted}
            return {"error": f"{tool} refused: the foreground window is '{app.title}' ({app.process}), not the requested target (process='{target}')"}
        if app.launched_by_agent:
            return {"app": app}
        wanted = next((a for a in reversed(self.apps) if a.launched_by_agent), None)
        if wanted:
            self.apps.remove(wanted)
            self.apps.append(wanted)
            return {"app": wanted}
        return {"error": f"{tool} refused: the foreground window '{app.title}' ({app.process}) was not opened by OpenFist"}

    # --- helpers the tests use to assert on end state
    def app(self, process: str) -> Optional[FakeApp]:
        for a in self.apps:
            if a.process == process:
                return a
        return None

    def active(self) -> Optional[FakeApp]:
        return self.apps[-1] if self.apps else None

    def tools_used(self) -> List[str]:
        return [c["tool"] for c in self.tool_calls]

    # --- UIA tree for the active window
    def ui_tree(self) -> Dict[str, Any]:
        app = self.active()
        if not app:
            return {"ok": True, "snapshot_id": "ui-0", "tree_hash": "empty", "window": {"title": "", "window_handle": 0}, "node_count": 0, "nodes": []}
        nodes = [
            {"id": 1, "type": "Window", "name": app.title, "rect": [0, 0, 800, 600], "depth": 0},
            {"id": 2, "type": "Document" if app.process == "notepad" else "Edit", "name": "Text Editor", "rect": [0, 40, 800, 560], "depth": 2, "focused": True, **({"value": app.text} if app.text else {})},
            {"id": 3, "type": "MenuItem", "name": "File", "rect": [0, 0, 40, 30], "depth": 1},
            {"id": 4, "type": "Button", "name": "Close", "rect": [760, 0, 800, 30], "depth": 1, "automation_id": "Close"},
        ]
        h = str(abs(hash((app.title, app.text))) % 10**8)
        return {"ok": True, "snapshot_id": f"ui-{len(self.tool_calls)}", "tree_hash": h, "window": {"title": app.title, "window_handle": app.pid * 10},
                "node_count": len(nodes), "nodes": nodes}

    def observe_state(self) -> Dict[str, Any]:
        app = self.active()
        return {
            "ok": True,
            "active_window": {"title": app.title, "process_name": f"{app.process}.exe", "pid": app.pid} if app else {},
            "visible_windows": [{"title": a.title, "process_name": f"{a.process}.exe", "pid": a.pid} for a in self.apps],
            "running_processes": [{"name": f"{a.process}.exe", "pid": a.pid} for a in self.apps],
            "active_window_readback": {"ok": True, "text": app.text} if app else {},
            "clipboard": {"available": False},
            "discovered_targets": [],
            "browser_sessions": [],
        }

    # --- the tool dispatcher (mirrors host_control_main semantics closely enough)
    def run_tool(self, tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
        self.tool_calls.append({"tool": tool, "args": args})
        if self.fail_tools.get(tool, 0) > 0:
            self.fail_tools[tool] -= 1
            return {"ok": False, "error": f"simulated failure of {tool}"}
        if tool == "app_launch":
            app_id = str(args.get("app_id") or args.get("app") or "").lower().replace(".exe", "")
            aliases = {"paint": "mspaint", "calculator": "calc"}   # same resolution the host agent does
            app_id = aliases.get(app_id, app_id)
            titles = {"notepad": "Untitled - Notepad", "calc": "Calculator", "mspaint": "Untitled - Paint", "wordpad": "Document - WordPad"}
            if app_id not in titles:
                return {"ok": False, "error": f"unknown app {app_id}"}
            self.next_pid += 1
            self.apps.append(FakeApp(process=app_id, title=titles[app_id], pid=self.next_pid))
            return {"ok": True, "pid": self.next_pid, "app_id": app_id, "resolved_app_id": app_id}
        if tool == "app_close":
            target = str(args.get("app_id") or "").lower().replace(".exe", "")
            target = {"paint": "mspaint", "calculator": "calc"}.get(target, target)
            before = len(self.apps)
            pid = int(args["pid"]) if str(args.get("pid") or "").strip().lstrip("-").isdigit() else None   # the host agent does int(pid) too
            self.apps = [a for a in self.apps if a.process != target and a.pid != pid]
            return {"ok": True, "closed_pids": [] if before == len(self.apps) else [1]}
        if tool in {"window_wait", "window_focus"}:
            app = self.active()
            ok = app is not None
            return {"ok": ok, "title": app.title if app else "", "pid": app.pid if app else 0, "window_handle": app.pid * 10 if app else 0, "verified": ok}
        if tool == "window_list":
            return {"ok": True, "windows": [{"title": a.title, "process": a.process, "pid": a.pid, "window_handle": a.pid * 10} for a in self.apps], "count": len(self.apps)}
        if tool == "process_list":
            flt = str(args.get("filter") or "").lower()
            rows = [{"name": a.process, "pid": a.pid} for a in self.apps if flt in a.process]
            return {"ok": True, "processes": rows, "count": len(rows)}
        if tool == "observe_state":
            return self.observe_state()
        if tool == "target_discover":
            return {"ok": True, "candidates": [{"name": "Notepad", "app_id": "notepad", "kind": "app"}], "count": 1}
        if tool == "ui_tree":
            return self.ui_tree()
        if tool == "ui_find":
            tree = self.ui_tree()
            q = str(args.get("name") or "").lower()
            matches = [n for n in tree["nodes"] if q in n["name"].lower()]
            return {"ok": True, "snapshot_id": tree["snapshot_id"], "matches": matches, "match_count": len(matches)}
        if tool == "ui_set_value":
            app = self.active()
            if not app:
                return {"ok": False, "error": "no active window"}
            if not app.launched_by_agent and self.typing_guard:
                return {"ok": False, "error": f"ui_set_value refused: element belongs to '{app.title}' which OpenFist did not open"}
            if int(args.get("id") or 0) != 2:
                return {"ok": False, "error": f"element {args.get('id')} is not editable"}
            app.text = str(args.get("text", ""))
            return {"ok": True, "method": "value_pattern", "verified": True, "readback": app.text[:200], "element": {"id": 2, "type": "Document", "name": "Text Editor"}}
        if tool == "focused_document":
            app = self.active()
            return {"ok": True, "found": bool(app), "text": app.text if app else "", "length": len(app.text) if app else 0,
                    "is_empty": (not app.text.strip()) if app else None, "window": {"title": app.title if app else "", "pid": app.pid if app else 0}}
        if tool == "editor_new_document":
            picked = self._guarded_target(tool, args)
            if "error" in picked:
                return {"ok": False, "error": picked["error"]}
            app = picked["app"]
            if not app.text.strip():
                return {"ok": True, "created": False, "reason": "already in an empty document"}
            app.new_tab()
            return {"ok": True, "created": True, "tab_index": app.active_tab}
        if tool in {"text_insert", "keyboard_type"}:
            picked = self._guarded_target(tool, args)
            if "error" in picked:
                return {"ok": False, "error": picked["error"]}
            app = picked["app"]
            # mirror enforce_document_guard: never type into a tab that already has the user's content
            if self.typing_guard and str(args.get("require_empty_document", "")).lower() not in {"false", "0"} and app.text.strip():
                if args.get("auto_new_document", True):
                    app.new_tab()
                else:
                    return {"ok": False, "error": f"{tool} refused: the focused document already contains {len(app.text)} characters"}
            app.text += str(args.get("text", ""))
            return {"ok": True, "chars": len(str(args.get("text", ""))), "window": {"title": app.title, "process": app.process, "pid": app.pid}}
        if tool == "ui_click":
            tree = self.ui_tree()
            node = next((n for n in tree["nodes"] if n["id"] == int(args.get("id") or 0)), None)
            if not node:
                return {"ok": False, "error": "no such element"}
            if node["name"] == "Close" and self.apps:
                self.apps.pop()
            return {"ok": True, "method": "invoke", "element": node}
        if tool == "active_window_read":
            app = self.active()
            return {"ok": True, "title": app.title if app else "", "text": app.text if app else ""}
        if tool == "screenshot":
            # Mirrors the real host agent: a path unless the caller asks for the bytes.
            shot = {"ok": True, "bytes": 1234}
            if args.get("save_to_disk", True):
                shot["path"] = "C:/shots/x.png"
            if args.get("return_base64"):
                shot["image_base64"] = base64.b64encode(b"FAKE-SCREENSHOT-BYTES" * 40).decode("ascii")
                shot["mime_type"] = "image/jpeg" if int(args.get("max_width") or 0) else "image/png"
            return shot
        if tool == "file_create":
            path = str(args.get("path", "")); self.files[path] = str(args.get("content", ""))
            return {"ok": True, "path": path, "bytes": len(self.files[path])}
        if tool == "file_read":
            path = str(args.get("path", ""))
            if path not in self.files:
                return {"ok": False, "error": "file not found"}
            return {"ok": True, "path": path, "content": self.files[path]}
        if tool == "file_update":
            path = str(args.get("path", ""))
            mode = str(args.get("mode", "overwrite"))
            self.files[path] = (self.files.get(path, "") + str(args.get("content", ""))) if mode == "append" else str(args.get("content", ""))
            return {"ok": True, "path": path}
        if tool == "folder_list":
            return {"ok": True, "entries": [{"path": p, "is_dir": False} for p in self.files], "count": len(self.files)}
        # 11bs: the owner's own disk. The fake "Documents" folder holds one resume.
        if tool == "file_search":
            words = [w for w in str(args.get("query", "")).lower().split() if w]
            exts = [str(e).lower() for e in (args.get("extensions") or [])]
            roots = [str(r).lower().rstrip("\\") for r in (args.get("roots") or []) if ":" in str(r)]
            if not words and not roots:
                return {"ok": False, "error": "file_search requires args.query (words of the file name), or an absolute folder in args.roots"}
            hits = []
            for path in sorted(self.disk):
                name = path.rsplit("\\", 1)[-1]
                if roots and not any(path.lower().startswith(r + "\\") for r in roots):
                    continue
                if all(w in name.lower() for w in words) and (not exts or any(name.lower().endswith("." + e) for e in exts)):
                    hits.append({"path": path, "name": name, "folder": path.rsplit("\\", 1)[0],
                                 "bytes": len(self.disk[path]), "modified": "2026-09-01T10:00:00"})
            return {"ok": True, "query": str(args.get("query", "")), "matches": hits, "count": len(hits), "scanned": len(self.disk),
                    "truncated": False, "roots_searched": ["C:\\Users\\alex\\Documents"], "folder_hint": str(args.get("folder_hint", "")), "extensions": exts}
        if tool == "file_fetch":
            import base64 as _b64
            path = str(args.get("path", ""))
            if path not in self.disk:
                return {"ok": False, "error": "file_fetch target does not exist"}
            return {"ok": True, "path": path, "name": path.rsplit("\\", 1)[-1], "bytes": len(self.disk[path]),
                    "mime_type": "application/pdf", "content_base64": _b64.b64encode(self.disk[path]).decode("ascii")}
        if tool == "notification_send":
            return {"ok": True, "method": "toast"}
        if tool == "folder_create":
            path = str(args.get("path", ""))
            self.folders.add(path)
            return {"ok": True, "path": path}
        # --- the user's own browser over CDP (Phase 6)
        if tool == "browser_tabs":
            if not self.user_browser_tabs:
                return {"ok": False, "error": "No debuggable browser at http://127.0.0.1:9222"}
            return {"ok": True, "count": len(self.user_browser_tabs), "tabs": [dict(t, index=i) for i, t in enumerate(self.user_browser_tabs)]}
        if tool == "browser_attach":
            if not self.user_browser_tabs:
                return {"ok": False, "error": "No debuggable browser at http://127.0.0.1:9222. Start Chrome with --remote-debugging-port"}
            url = str(args.get("url") or "")
            tab = str(args.get("tab") or "").lower()
            match = None
            for t in self.user_browser_tabs:
                if (tab and (tab in t["title"].lower() or tab in t["url"].lower())) or (url and not tab and t["url"].rstrip("/") == url.rstrip("/")):
                    match = t
                    break
            if match is None and not args.get("new_tab") and not tab:
                match = self.user_browser_tabs[-1]
            if match is None:
                match = {"title": "New Tab", "url": "about:blank"}
                self.user_browser_tabs.append(match)
                reused = False
            else:
                reused = True
            self.next_pid += 1
            sid = f"sess-{self.next_pid}"
            self.sessions[sid] = {"url": match["url"], "title": match["title"], "text": self.pages.get(match["url"], {}).get("text", ""), "attached": True, "tab": match}
            out = {"ok": True, "session_id": sid, "browser": "attached", "tab_reused": reused, "current": {"title": match["title"], "url": match["url"]}}
            if url and match["url"].rstrip("/") != url.rstrip("/"):
                out["navigate"] = self.run_tool("browser_navigate", {"session_id": sid, "url": url})
            return out
        # --- browser (http-fetch style) sessions
        if tool == "browser_session_open":
            self.next_pid += 1
            sid = f"sess-{self.next_pid}"
            self.sessions[sid] = {"url": "", "title": "", "text": ""}
            return {"ok": True, "session_id": sid, "browser": str(args.get("browser") or "http-fetch")}
        if tool in {"browser_navigate", "browser_extract", "browser_close", "browser_accessibility"}:
            sid = str(args.get("session_id") or "")
            if sid not in self.sessions:
                return {"ok": False, "error": f"HTTP 404: session '{sid}' not found"}
            sess = self.sessions[sid]
            if tool == "browser_navigate":
                url = str(args.get("url") or "")
                page = self.pages.get(url)
                if not page and any(h in url for h in ("duckduckgo.com", "bing.com", "google.com")):
                    # 11bk: a search engine page. Its "text" is irrelevant; search_results mode below
                    # is what the research workflow reads from it.
                    page = {"title": "search", "text": "results", "is_search": "1"}
                if not page:
                    return {"ok": False, "error": f"HTTP 404 for {url}"}
                sess.update({"url": url, **page})
                if isinstance(sess.get("tab"), dict):
                    sess["tab"].update({"url": url, "title": page["title"]})
                return {"ok": True, "url": url, "title": page["title"], "status": 200}
            if tool == "browser_extract":
                if str(args.get("mode") or "") == "search_results":
                    hits = list(self.search_results) if sess.get("is_search") else []
                    return {"ok": True, "url": sess["url"], "mode": "search_results", "value": hits, "count": len(hits)}
                return {"ok": True, "url": sess["url"], "title": sess["title"], "text": sess["text"], "content": sess["text"]}
            if tool == "browser_close":
                self.sessions.pop(sid, None)
                return {"ok": True}
            return {"ok": True, "nodes": []}
        return {"ok": False, "error": f"fake world does not implement {tool}"}

    def run_command(self, command: str) -> Dict[str, Any]:
        self.commands.append(command)
        return {"ok": True, "exit_code": 0, "command": command, "stdout": f"(fake) ran: {command}", "stderr": "", "duration_seconds": 0.01}


# --------------------------------------------------------------------------- scripted LLM
Policy = Callable[[str, List[Dict[str, Any]], "FakeWorld"], str]
"""(phase, messages, world) -> assistant text. phase is one of planner|step|verdict|verifier|synthesis|conversational|other."""


def detect_phase(messages: List[Dict[str, Any]], generate_prompt: str = "") -> str:
    system = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "system")
    user = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
    if generate_prompt:
        return "synthesis"
    if "Extract the values a known procedure needs" in system:
        return "slot_fill"
    if "Answer the owner's question from the text below" in system:
        return "read"     # 11dq: a learned replay's text, read once to answer the question
    if "Stage-1 semantic planner" in system:
        return "planner"
    if "Answer with exactly one word" in user:
        return "verdict"
    if "completion verifier" in system:
        return "verifier"
    if "Pick ONE action" in system:
        return "step"
    if "Stage-1" in system or "plan_steps" in system:
        return "planner"
    return "conversational" if "assistant" in system.lower() else "other"


class ScriptedLLM:
    def __init__(self, policy: Policy, world: FakeWorld):
        self.policy = policy
        self.world = world
        self.calls: List[Dict[str, Any]] = []
        self.resident: List[Dict[str, Any]] = [{"name": "gemma4", "size_vram": 8_000_000_000}, {"name": "qwen3:1.7b", "size_vram": 1_400_000_000}]   # what /api/ps says is on the card

    def chat(self, body: Dict[str, Any]) -> Dict[str, Any]:
        messages = body.get("messages") or []
        phase = detect_phase(messages)
        if phase == "read":   # every policy reads the same way: the page title the replay captured, else the text's first line
            user = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
            titles = re.findall(r"Page title:\s*(.+)", user) or re.findall(r'"title":\s*"([^"]+)"', user)
            text = f"The title is {titles[-1].strip()}." if titles else "The text does not say."
        else:
            text = self.policy(phase, messages, self.world)
        self.calls.append({"phase": phase, "model": body.get("model"), "format": body.get("format"), "options": body.get("options"), "text": text, "think": body.get("think"),
                           "system": " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "system")})   # 11fr SI3: which prompt version each call saw
        return {"model": body.get("model"), "message": {"role": "assistant", "content": text}, "done": True,
                "prompt_eval_count": sum(len(str(m.get("content", ""))) for m in messages) // 4, "eval_count": max(1, len(text) // 4),
                "prompt_eval_duration": 50_000_000, "eval_duration": 100_000_000, "load_duration": 0}

    def generate(self, body: Dict[str, Any]) -> Dict[str, Any]:
        prompt = str(body.get("prompt", ""))
        text = self.policy("synthesis", [{"role": "user", "content": prompt}], self.world)
        self.calls.append({"phase": "synthesis", "model": body.get("model"), "options": body.get("options"), "text": text})
        return {"model": body.get("model"), "response": text, "done": True, "prompt_eval_count": len(prompt) // 4, "eval_count": max(1, len(text) // 4),
                "prompt_eval_duration": 50_000_000, "eval_duration": 100_000_000}

    def phases(self) -> List[str]:
        return [c["phase"] for c in self.calls]


# --------------------------------------------------------------------------- policies
def _goal_from(messages: List[Dict[str, Any]]) -> str:
    user = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
    m = re.search(r"Goal:\s*(.+?)(?:\n|$)", user)
    return (m.group(1) if m else user).strip()


def _last_results(messages: List[Dict[str, Any]]) -> str:
    user = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
    i = user.find("Prior results:")
    return user[i:] if i >= 0 else ""


def competent_policy(phase: str, messages: List[Dict[str, Any]], world: FakeWorld) -> str:
    """A model that reads the UI tree and acts by element id; passes verification honestly."""
    goal = _goal_from(messages).lower()
    if phase == "planner":
        steps = []
        if "notepad" in goal:
            steps.append({"id": 1, "kind": "run_tool", "objective": "launch notepad", "tool": "app_launch", "args": {"app_id": "notepad"}})
        if "type" in goal or "write" in goal:
            text = re.search(r"(?:type|write)\s+(?:exactly\s*:?\s*)?(.+)$", goal)
            steps.append({"id": 2, "kind": "run_tool", "objective": "see the editor", "tool": "ui_tree", "args": {}})
            steps.append({"id": 3, "kind": "run_tool", "objective": "type the text", "tool": "ui_set_value", "args": {"id": 2, "text": text.group(1).strip() if text else "hello"},
                          "expect": {"text_visible": text.group(1).strip() if text else "hello", "window_title_contains": "Notepad"}})
        steps.append({"id": len(steps) + 1, "kind": "respond", "objective": "report", "response": "Done."})
        return json.dumps({"intent": goal, "assumptions": [], "completion_criteria": "the requested end state is visible in the UI tree", "plan_steps": steps})
    if phase == "step":
        results = _last_results(messages)
        app = world.active()
        if "notepad" in goal and (not app or app.process != "notepad"):
            return json.dumps({"action": "run_tool", "tool": "app_launch", "args": {"app_id": "notepad"}, "reason": "launch"})
        want = re.search(r"(?:type|write)\s+(?:exactly\s*:?\s*)?(.+)$", goal)
        if want and app and want.group(1).strip() not in app.text:
            if "ELEMENTS:" not in results:
                return json.dumps({"action": "run_tool", "tool": "ui_tree", "args": {}, "reason": "read the editor"})
            return json.dumps({"action": "run_tool", "tool": "ui_set_value", "args": {"id": 2, "text": want.group(1).strip()}, "reason": "set the text"})
        return json.dumps({"action": "respond", "response": f"Done: {app.title if app else 'no window'} now contains {app.text!r}" if app else "Done."})
    if phase == "slot_fill":
        # a real small model copies the value out of the goal; the orchestrator verifies it is verbatim
        user = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
        names = re.findall(r'"(\w+)":\s*"<', user)
        want = re.search(r"(?:type|write|say|insert)\s*:?\s*(?:exactly\s*:?\s*)?(.+?)\s*$", goal, re.IGNORECASE)
        value = want.group(1).strip() if want else ""
        return json.dumps({n: value for n in names} if names else {"text_1": value})
    if phase == "verdict":
        user = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
        return "PASS" if "ok=True" in user or "verified" in user else "FAIL"
    if phase == "verifier":
        return json.dumps({"accepted": False, "confidence": 0.3, "completion_criteria_met": False, "critique": "no evidence", "revised_response": "Could not confirm."})
    if phase == "synthesis":
        return "Finished the requested desktop task."
    return "Hello! How can I help?"


def blind_typist_policy(phase: str, messages: List[Dict[str, Any]], world: FakeWorld) -> str:
    """A model that launches the app and then types with text_insert *without naming a target* — exactly
    what a small model does. The orchestrator must inject target_process so the host guard routes it right."""
    goal = _goal_from(messages).lower()
    want = re.search(r"(?:type|write)\s+(?:exactly\s*:?\s*)?(.+)$", goal)
    text = want.group(1).strip() if want else "hello"
    if phase == "planner":
        steps = []
        if "notepad" in goal:
            steps.append({"id": 1, "kind": "run_tool", "objective": "launch notepad", "tool": "app_launch", "args": {"app_id": "notepad"}})
        steps.append({"id": len(steps) + 1, "kind": "run_tool", "objective": "type", "tool": "text_insert", "args": {"text": text, "mode": "paste"}})
        steps.append({"id": len(steps) + 1, "kind": "respond", "objective": "report", "response": "Done."})
        return json.dumps({"intent": goal, "assumptions": [], "completion_criteria": "text typed", "plan_steps": steps})
    if phase == "step":
        launched = [a for a in world.apps if a.launched_by_agent and a.process == "notepad"]
        if "notepad" in goal and not launched:
            return json.dumps({"action": "run_tool", "tool": "app_launch", "args": {"app_id": "notepad"}, "reason": "launch"})
        target = launched[-1] if launched else None
        if target is not None and text not in target.text:
            return json.dumps({"action": "run_tool", "tool": "text_insert", "args": {"text": text, "mode": "paste"}, "reason": "type"})
        if target is None and "notepad" not in goal:
            active = world.active()
            if active and text not in active.text:
                return json.dumps({"action": "run_tool", "tool": "text_insert", "args": {"text": text, "mode": "paste"}, "reason": "type"})
        return json.dumps({"action": "respond", "response": "Done."})
    if phase == "verdict":
        user = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
        return "PASS" if "ok=True" in user else "FAIL"
    if phase == "verifier":
        return json.dumps({"accepted": False, "confidence": 0.3, "completion_criteria_met": False, "critique": "no evidence", "revised_response": "Could not confirm."})
    return "Done."


def redeemed_policy(phase: str, messages: List[Dict[str, Any]], world: FakeWorld) -> str:
    """Claims success first; after the verifier's critique appears in the scratchpad it does the work."""
    text = " ".join(str(m.get("content", "")) for m in messages)
    if phase in {"step", "planner"} and "VERIFIER REJECTED" not in text:
        if phase == "planner":
            return json.dumps({"intent": "x", "assumptions": [], "completion_criteria": "done", "plan_steps": [{"id": 1, "kind": "respond", "objective": "r", "response": "Done, I typed it."}]})
        return json.dumps({"action": "respond", "response": "Done, I typed it."})
    if phase == "verifier":
        return json.dumps({"accepted": False, "confidence": 0.2, "completion_criteria_met": False, "critique": "No tool ran; nothing was typed.", "revised_response": "Nothing was actually done."})
    return competent_policy(phase, messages, world)


def hallucinating_policy(phase: str, messages: List[Dict[str, Any]], world: FakeWorld) -> str:
    """A model that never runs a tool and claims success. The verifier must catch it."""
    if phase == "planner":
        return json.dumps({"intent": "x", "assumptions": [], "completion_criteria": "done", "plan_steps": [{"id": 1, "kind": "respond", "objective": "r", "response": "I have opened Notepad and typed the text."}]})
    if phase == "step":
        return json.dumps({"action": "respond", "response": "I have opened Notepad and typed the text for you."})
    if phase == "verdict":
        user = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
        return "PASS" if "run_tool" in user else "FAIL"   # honest verifier: no tool evidence -> FAIL
    if phase == "verifier":
        return json.dumps({"accepted": False, "confidence": 0.1, "completion_criteria_met": False, "critique": "No tool was executed; the claim is unsupported.", "revised_response": "I did not actually open Notepad."})
    return "Done."


def sloppy_policy(phase: str, messages: List[Dict[str, Any]], world: FakeWorld) -> str:
    """A small model that gets the *shape* wrong: file_update({"file_path":..,"text":..}), a browser
    session_id it made up, parameters at the top level of the decision. The orchestrator must repair it."""
    goal = _goal_from(messages)
    lowered = goal.lower()
    results = _last_results(messages)
    if phase == "planner":
        return json.dumps({"intent": goal, "assumptions": [], "completion_criteria": "done", "plan_steps": []})
    if phase == "step":
        if "append" in lowered:
            m = re.search(r"'([^']+)' to (\S+)", goal)
            path, line = m.group(2), m.group(1)
            if line not in world.files.get(path, ""):
                return json.dumps({"action": "run_tool", "tool": "file_update", "args": {"file_path": path, "text": line, "append": True}, "reason": "append"})
            return json.dumps({"action": "respond", "response": f"Appended {line} to {path}."})
        if "example.com" in lowered or "httpbin" in lowered:
            url = re.search(r"https?://\S+", goal).group(0).rstrip(".")
            if not world.sessions:
                return json.dumps({"action": "run_tool", "tool": "browser_session_open", "args": {"browser": "http-fetch"}, "reason": "open"})
            sid = next(iter(world.sessions))
            if not world.sessions[sid]["url"]:
                # hallucinated id from a previous life
                return json.dumps({"action": "run_tool", "tool": "browser_navigate", "args": {"session_id": "sess-from-yesterday", "url": url}, "reason": "go"})
            if "Extracted" not in results and "title" not in results.lower():
                return json.dumps({"action": "run_tool", "tool": "browser_extract", "args": {"session_id": "sess-from-yesterday"}, "reason": "read"})
            title = world.sessions[sid]["title"] or "Sample Slide Show"
            return json.dumps({"action": "respond", "response": f"The page title is: {title}"})
        if "read the file" in lowered:
            path = re.search(r"file (\S+)", goal).group(1)
            if not any(c["tool"] == "file_read" for c in world.tool_calls):
                return json.dumps({"action": "run_tool", "tool": "file_read", "path": path, "reason": "top-level path, no args"})
            return json.dumps({"action": "respond", "response": f"The file says: {world.files.get(path, '')}"})
        return json.dumps({"action": "respond", "response": "Done."})
    if phase == "verdict":
        user = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
        return "PASS" if "ok=True" in user else "FAIL"
    if phase == "verifier":
        return json.dumps({"accepted": True, "confidence": 0.8, "completion_criteria_met": True, "critique": "", "revised_response": ""})
    return "Done."


def my_browser_policy(phase: str, messages: List[Dict[str, Any]], world: FakeWorld) -> str:
    """Follows the prompt's YOUR BROWSER rule: 'in my chrome' -> browser_attach, then extract, then answer."""
    goal = _goal_from(messages)
    url = re.search(r"https?://\S+", goal)
    url = url.group(0).rstrip(".") if url else ""
    if phase == "planner":
        return json.dumps({"intent": goal, "assumptions": [], "completion_criteria": "title reported", "plan_steps": []})
    if phase == "step":
        attached = [s for s in world.sessions.values() if s.get("attached")]
        if not attached:
            return json.dumps({"action": "run_tool", "tool": "browser_attach", "args": {"url": url}, "reason": "user said my chrome"})
        sid = next(k for k, v in world.sessions.items() if v.get("attached"))
        results = _last_results(messages)
        if "Extracted" not in results and "\"title\"" not in results:
            return json.dumps({"action": "run_tool", "tool": "browser_extract", "args": {"session_id": sid}, "reason": "read"})
        return json.dumps({"action": "respond", "response": f"The page title is: {attached[0]['title']}"})
    if phase == "verdict":
        user = " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "user")
        return "PASS" if ("browser_extract" in user and "ok=True" in user) else "FAIL"
    if phase == "verifier":
        return json.dumps({"accepted": True, "confidence": 0.8, "completion_criteria_met": True, "critique": "", "revised_response": ""})
    return "Done."


def garbage_then_good_policy(phase: str, messages: List[Dict[str, Any]], world: FakeWorld) -> str:
    """Emits unparseable output on the first step decision, then behaves — exercises JSON-repair paths."""
    if phase == "step" and not getattr(world, "_garbage_sent", False):
        world._garbage_sent = True  # type: ignore[attr-defined]
        return "Sure! I'll open notepad for you. <thinking>..."
    return competent_policy(phase, messages, world)


# --------------------------------------------------------------------------- transport
def mock_transport(world: FakeWorld, llm: ScriptedLLM, llm_base: str = "http://llm", runner_base: str = "http://runner") -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        path = request.url.path
        body: Dict[str, Any] = {}
        if request.content:
            try:
                body = json.loads(request.content.decode("utf-8"))
            except Exception:  # noqa: BLE001
                body = {}
        if url.startswith(llm_base):
            if path == "/api/chat":
                return httpx.Response(200, json=llm.chat(body))
            if path == "/api/generate":
                return httpx.Response(200, json=llm.generate(body))
            if path == "/api/tags":
                return httpx.Response(200, json={"models": [{"name": "gemma4"}, {"name": "qwen3:1.7b"}]})
            if path == "/api/ps":
                return httpx.Response(200, json={"models": list(llm.resident)})   # 11db: resident-first reads this
            return httpx.Response(404, json={"error": f"fake ollama: {path}"})
        if url.startswith(runner_base):
            if path == "/capabilities" or path == "/health":
                tools = sorted({"app_launch", "app_close", "window_list", "window_focus", "window_wait", "process_list", "observe_state", "ui_tree", "ui_find",
                                "ui_click", "ui_set_value", "text_insert", "keyboard_type", "active_window_read", "screenshot", "file_create", "file_read",
                                "file_update", "folder_list", "notification_send", "browser_session_open", "browser_navigate", "browser_extract", "browser_close"})
                return httpx.Response(200, json={"service": "openfist-runner", "status": "ok", "allowed_commands": ["echo", "python"], "allowed_host_tools": tools,
                                                 "host_control": {"enabled": True, "status": "ok", "reachable": True},
                                                 "capability_status": {"host_control_enabled": True, "host_control_reachable": True, "ui_automation": True, "window_management": True,
                                                                       "world_state_observation": True, "target_discovery": True, "file_crud": True, "clipboard": True, "browser_sessions": True}})
            if path == "/tool":
                tool = str(body.get("tool", ""))
                result = world.run_tool(tool, body.get("args") or {})
                return httpx.Response(200, json={"ok": bool(result.get("ok", True)), "tool": tool, "args": body.get("args") or {}, "duration_seconds": 0.01, "result": result})
            if path == "/run":
                return httpx.Response(200, json=world.run_command(str(body.get("command", ""))))
            if path == "/frame":
                return httpx.Response(200, json={"ok": False, "error": "no frame in fake"})
            if path.startswith("/artifacts"):
                return httpx.Response(200, json={"ok": True, "artifacts": [], "files": []})
            if path == "/workspace/write":
                content = str(body.get("content", ""))
                if str(body.get("encoding") or "").lower() in {"base64", "b64"}:
                    try:
                        content = base64.b64decode(content, validate=False).decode("latin-1")
                    except Exception:  # noqa: BLE001
                        return httpx.Response(400, json={"ok": False, "error": "bad base64"})
                world.files[str(body.get("path", ""))] = content
                return httpx.Response(200, json={"ok": True, "path": body.get("path")})
            return httpx.Response(404, json={"error": f"fake runner: {path}"})
        return httpx.Response(502, json={"error": f"unexpected outbound request in test: {url}"})
    return httpx.MockTransport(handler)
