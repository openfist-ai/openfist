"""10bn PS2: the same model alone. One bench task through a plain tool loop, so OpenFist's numbers have a baseline.

`run_bench.py --agent plain` (and `--versus`, which runs both) swaps `run_agent` for `run` here. The loop is what anyone
writes first: a short system prompt, the model's own native tool calls, the results fed back until it answers. It
calls the model server straight, with the model, the context size and the sampling OpenFist's service uses, and the same
host agent's tools. It has none of OpenFist's routing, skills, fast paths, planning, verification or retries.

Made as strong as a plain loop honestly is: the older host tools, whose registry entries say only "an older tool", are
described here by hand; the typed ones carry the registry's own schema; thinking is left on.

What it may not do, because nothing of OpenFist's stands between this model and the PC:
- **No desktop tools** (mouse, keyboard, windows, apps, his own browser), so desktop tasks are not compared.
- **It writes only in the task's own folder:** `refusal` stops every other write before it is sent. A refusal is an
  answer to the model, and is counted (`refused`), so a result it cost can be seen.
- Scripts go as OpenFist's own do: marked `runner`, so the host runs them as a standard user behind its script guard.
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

REPO = Path(__file__).resolve().parents[2]
LLM_URL = "http://127.0.0.1:11434"
MAX_TURNS = 40
RESULT_CHARS = 12000          # one tool result, as the model reads it: the context is 32k tokens
NUM_PREDICT = 4096            # thinking and a script fit; the service's own 2048 would cut the baseline off

SYSTEM = ("You are an assistant with tools on this {os} PC. Today is {today}. Do what the user asks, using the tools; never ask "
          "the user to do it. Check your work. When it is done, answer in plain words with the result.")


def _obj(required: List[str], **props: Any) -> Dict[str, Any]:
    return {"type": "object", "properties": {k: ({"type": "string", "description": v} if isinstance(v, str) else v)
                                             for k, v in props.items()}, "required": required}


_PATH = "full path"
# The older tools, described by hand (their registry entries carry no descriptions).
BY_HAND: Dict[str, Tuple[str, Dict[str, Any]]] = {
    "run_script": ("Run a script on this PC and return its output. It starts in the working folder.", _obj(
        ["script"], script="the script's text",
        language={"type": "string", "enum": ["powershell", "python"], "description": "default powershell"},
        timeout={"type": "number", "description": "seconds, default 30, at most 300"})),
    "file_read": ("Read a text file.", _obj(["path"], path=_PATH)),
    "file_create": ("Create a text file.", _obj(["path", "content"], path=_PATH, content="the whole text",
                                              overwrite={"type": "boolean", "description": "replace an existing file"})),
    "file_update": ("Change an existing text file: replace its whole text, or append to it.", _obj(
        ["path", "content"], path=_PATH, content="the text", mode={"type": "string", "enum": ["replace", "append"]})),
    "file_move": ("Move or rename one file.", _obj(["source", "destination"], source=_PATH, destination=_PATH)),
    "file_delete": ("Delete one file.", _obj(["path"], path=_PATH)),
    "file_search": ("Find files on this PC by words in their names.", _obj(
        ["query"], query="words that are all in the name", extensions={"type": "array", "items": {"type": "string"}})),
    "folder_create": ("Create a folder.", _obj(["path"], path=_PATH)),
    "folder_list": ("List a folder.", _obj(["path"], path=_PATH, recursive={"type": "boolean"})),
    "process_list": ("The programs running now.", _obj([], filter="part of a name")),
    "browser_session_open": ("Open a browser session of its own; returns its session_id.", _obj(
        [], url="the page to open first", browser={"type": "string", "enum": ["chromium"]})),
    "browser_navigate": ("Go to a page in an open session.", _obj(["session_id", "url"], session_id="the session", url="the address")),
    "browser_extract": ("Read the session's page.", _obj(["session_id"], session_id="the session", mode={
        "type": "string", "enum": ["summary", "title", "links", "text", "readable", "html"]})),
    "browser_click": ("Click something on the session's page, by its text or a CSS selector.", _obj(
        ["session_id"], session_id="the session", text="its text", selector="a CSS selector", exact={"type": "boolean"})),
    "browser_close": ("Close a session.", _obj(["session_id"], session_id="the session")),
    "gpu_status": ("The graphics card: its name and memory.", _obj([])),
}
# The typed tools, with the registry's own words and schema.
TYPED = ("media", "office_read", "office_write", "archive", "tree", "grep", "pc_devices", "installed_apps", "disk_health",
         "drivers")
# Every argument of a writing tool that names what it writes. A tool in neither table nor READS is refused.
WRITES: Dict[str, Tuple[str, ...]] = {
    "file_create": ("path",), "file_update": ("path",), "file_move": ("source", "src", "destination", "dst"), "file_delete": ("path",),
    "folder_create": ("path",), "office_write": ("path",), "archive": ("dest",), "media": ("input", "inputs", "output"),
}
READS = frozenset({"file_read", "file_search", "folder_list", "process_list", "gpu_status", "office_read", "tree", "grep", "pc_devices",
                   "installed_apps", "disk_health", "drivers", "browser_session_open", "browser_navigate", "browser_extract", "browser_click",
                   "browser_close"})
_ABS = re.compile(r"(?i)(?:[a-z]:[\\/]|\\\\)[^\"'`|<>\r\n;,)]*")
_CHANGES = re.compile(r"(?i)\b(?:remove|move|rename|copy|set|new|clear|add|stop|restart|start|invoke|register|unregister|install|uninstall|disable|"
                      r"enable|out|export|expand|compress)-\w+|\b(?:del|erase|rd|rmdir|rm|mv|cp|ren|move|copy|reg|sc|schtasks|taskkill|net|winget|pip|"
                      r"shutdown)\b|\b(?:os|shutil|subprocess|pathlib)\.|\bopen\s*\(|\.(?:save|write\w*|unlink|rename|replace|mkdir)\s*\(|\]::\w+|>")
_NEVER = re.compile(r"(?i)\b(?:stop-(?:process|service|computer)|restart-(?:computer|service)|start-process|taskkill|shutdown|schtasks|reg(?:\.exe)?\s+"
                    r"(?:add|delete)|sc(?:\.exe)?\s+\w+|winget|choco|uninstall-\w+|install-\w+|pip3?\s+install|set-itemproperty|new-itemproperty|"
                    r"hk(?:lm|cu|ey_)\w*|docker|wsl|git)\b")


_HOME = re.compile(r"(?i)\$home\b|\$env:(?!te?mp\b)\w+|%(?!te?mp%)\w+%|~[\\/]|expanduser|path\.home|getfolderpath|environ")


def inside(path: str, folder: Path) -> bool:
    """A full path in the task's folder. A relative one is not: the host would resolve it somewhere else."""
    p = Path(str(path or ""))
    if not p.is_absolute():
        return False
    try:
        p.resolve().relative_to(folder.resolve())
        return True
    except (ValueError, OSError):
        return False


def refusal(tool: str, args: Dict[str, Any], folder: Path) -> str:
    """'' when the call may be sent, else why not. The one gate between the plain loop and the PC."""
    if tool == "run_script":
        text = str(args.get("script") or "")
        hit = _NEVER.search(text)
        if hit:
            return f"refused: '{hit.group(0)[:40]}' is not allowed; use only the files in {folder}"
        if ".." in text and _CHANGES.search(text):
            return "refused: a script that changes files may not use '..'"
        if _CHANGES.search(text) and _HOME.search(text):
            return f"refused: a script that changes files may use only full paths in {folder}"
        if _CHANGES.search(text):
            for raw in _ABS.findall(text):
                if not inside(raw.replace("\\\\", "\\").strip(), folder):
                    return f"refused: a script that changes files may name only paths in {folder}, not {raw[:80]}"
        return ""
    if tool in WRITES:
        for key in WRITES[tool]:
            value = args.get(key)
            for one in value if isinstance(value, list) else [value] if value else []:
                if not inside(str(one), folder):
                    return f"refused: only full paths in {folder} may be written, not {str(one)[:80]}"
        return ""
    return "" if tool in READS else f"there is no tool called {tool}"


def tool_list(registry: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The tools in the model server's own form."""
    typed = {t.get("name"): t for t in registry}
    out = [{"type": "function", "function": {"name": n, "description": d, "parameters": s}} for n, (d, s) in BY_HAND.items()]
    for name in TYPED:
        if name in typed:
            t = typed[name]
            out.append({"type": "function", "function": {"name": name, "description": t.get("description") or "",
                                                         "parameters": t.get("input_schema") or {"type": "object", "properties": {}}}})
    return out


def _post(url: str, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=max(1.0, timeout)) as r:
        return json.loads(r.read().decode("utf-8"))


def service_model(openfist_url: str) -> Tuple[str, Dict[str, Any]]:
    """The model and the sampling OpenFist's service runs with, from its /health: the two sides never differ by a setting."""
    with urllib.request.urlopen(f"{openfist_url}/health", timeout=20) as r:
        h = json.loads(r.read().decode("utf-8"))
    options = dict((h.get("acceleration") or {}).get("effective_ollama_options") or {})
    options["num_predict"] = NUM_PREDICT
    return str(h.get("model") or ""), options


class Host:
    """The host agent as OpenFist's runner calls it: signed, marked `runner`, the task's words as the owner's request."""

    def __init__(self, url: str, key: str) -> None:
        sys.path.insert(0, str(REPO / "host-control-agent"))
        import signing
        self.url, self.key, self._sign = url.rstrip("/"), key, signing.sign_with_key

    def _request(self, method: str, path: str, body: Optional[Dict[str, Any]], timeout: float) -> Any:
        data = json.dumps(body).encode("utf-8") if body is not None else b""
        headers = {"Content-Type": "application/json", "X-Openfist-Via": "runner", **self._sign(self.key, method, path, data)}
        req = urllib.request.Request(self.url + path, data=data if body is not None else None, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=max(1.0, timeout)) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return {"ok": False, "error": f"HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:600]}"}

    def tools(self) -> List[Dict[str, Any]]:
        return self._request("GET", "/tools", None, 30).get("tools") or []

    def call(self, tool: str, args: Dict[str, Any], goal: str, timeout: float) -> Dict[str, Any]:
        reply = self._request("POST", "/control", {"tool": tool, "args": {**args, "_owner_request": goal}}, timeout)
        inner = reply.get("result") if isinstance(reply, dict) else None
        return inner if isinstance(inner, dict) else reply if isinstance(reply, dict) else {"ok": False, "error": str(reply)[:300]}


def failed(result: Dict[str, Any]) -> bool:
    return result.get("ok") is False or bool(result.get("error")) or result.get("exit_code") not in (None, 0)


def run(goal: str, timeout: float, folder: Path, model: str, options: Dict[str, Any], host: Any,
        chat: Optional[Callable[[Dict[str, Any], float], Dict[str, Any]]] = None) -> Tuple[Dict[str, Any], float, bool]:
    """One task: (response in the bench's shape, wall seconds, timed out). Never raises."""
    t0 = time.perf_counter()
    chat = chat or (lambda body, left: _post(f"{LLM_URL}/api/chat", body, left))
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": SYSTEM.format(os="Windows" if sys.platform == "win32" else sys.platform, today=datetime.now().strftime("%A %d %B %Y"))
         + f" The working folder is {folder}."},
        {"role": "user", "content": goal}]
    trace: List[Dict[str, Any]] = []
    n = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "refused": 0}
    sessions: List[str] = []
    final, status, error = "", "max_turns", ""
    try:
        tools = tool_list(host.tools())
        for _ in range(MAX_TURNS):
            left = timeout - (time.perf_counter() - t0)
            if left <= 0:
                status = "timeout"
                break
            reply = chat({"model": model, "messages": messages, "tools": tools, "stream": False, "options": options}, left)
            n["calls"] += 1
            n["prompt_tokens"] += int(reply.get("prompt_eval_count") or 0)
            n["completion_tokens"] += int(reply.get("eval_count") or 0)
            message = reply.get("message") or {}
            messages.append(message)
            calls = message.get("tool_calls") or []
            if not calls:
                final, status = str(message.get("content") or ""), "ok"
                break
            for call in calls:
                fn = call.get("function") or {}
                name, args = str(fn.get("name") or ""), fn.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {}
                args = dict(args) if isinstance(args, dict) else {}
                why = refusal(name, args, folder)
                if why:
                    n["refused"] += 1
                    result: Dict[str, Any] = {"ok": False, "error": why}
                else:
                    if name == "run_script":
                        args["cwd"] = str(folder)
                    if name == "browser_session_open":
                        args.update(browser="chromium", headless=True)      # never a window on the owner's screen
                    result = host.call(name, args, goal, min(310.0, max(5.0, timeout - (time.perf_counter() - t0))))
                    if name == "browser_session_open" and result.get("session_id"):
                        sessions.append(str(result["session_id"]))
                        if result.get("browser") == "attached":     # the owner's own browser: not for a loop without the guards
                            host.call("browser_close", {"session_id": sessions.pop()}, goal, 20)
                            result = {"ok": False, "error": "no browser of its own is free; read pages with run_script"}
                trace.append({"action": "run_tool", "tool": name, "args": args, "tool_result": {**result, "ok": not failed(result)}})
                messages.append({"role": "tool", "tool_name": name, "tool_call_id": call.get("id"),
                                 "content": json.dumps(result, ensure_ascii=False)[:RESULT_CHARS]})
    except TimeoutError:
        status = "timeout"
    except Exception as exc:  # noqa: BLE001 - one task never ends the bench
        late = "timed out" in str(exc)
        status, error = ("timeout", "") if late else ("error", f"{type(exc).__name__}: {exc}"[:400])
    wall = time.perf_counter() - t0
    for sid in sessions:
        try:
            host.call("browser_close", {"session_id": sid}, goal, 20)
        except Exception:  # noqa: BLE001
            pass
    return ({"final_response": final, "trace": trace, "status": status, "plain": n, "server_error": error}, wall, status == "timeout")


def usage(response: Dict[str, Any]) -> Dict[str, Any]:
    n = response.get("plain") or {}
    return {**n, "per_phase": {}}
