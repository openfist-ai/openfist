"""10bg CAP2 C2: a desktop fast path does the whole goal or none of it.

The class (CAP1's baseline, runs 958-965, and the before-bench `20261215-205504-cap2-c2-before.json`, 0/8): a fast path
took a goal of several clauses and did only the first. "Open Calculator and work out 1234 times 5678 in it" went to
`skill.open_app` (opened, nothing worked out); "Open Notepad, type the line: ..., then save it with Save As to <path>"
and "Open Calculator and Notepad ..., type the answer into Notepad" went to `desktop.open_and_type`, which typed the rest
of the goal as the text; "Show me the folder <path> in File Explorer" went to `host.file_search`, a search for a file
named by the goal's words.

Two halves, one chokepoint (`fast_path_stage.route_workflow` asks both, for every lane):
- `uncovered(workflow, goal)`: the clauses of the goal a desktop route does not do (`COVERS` says what each one does).
  A route that leaves one undone is not taken.
- `compile_goal(goal, tools, resolve_app)`: the goal compiled clause by clause when every clause is one this module can
  do -- open apps, put windows side by side, work out arithmetic in Calculator, type text (or that answer) into an
  editor, save the document with Save As to a path, show a folder in File Explorer. One step, `__clauses__`, runs them
  in order (`run_step`), each checked by a read on the machine; the first that fails stops the rest.

Nothing here imports openfist_main; the host calls go through the ports the executor hands every delegated step."""
from __future__ import annotations

import re
import time
from decimal import Decimal, InvalidOperation
from pathlib import PureWindowsPath
from typing import Any, Callable, Dict, List, Optional, Tuple

import reliability

WORKFLOW = "desktop.clauses"
STEP = "__clauses__"

# What each desktop route does, as clause kinds (and, with "apps", only for the app it drives). A route named here is
# checked against the goal's clauses; a route not named here is not this module's to judge (a test holds every
# desktop route and app skill to an entry, so a new one cannot slip past).
COVERS: Dict[str, Tuple[str, ...]] = {
    "desktop.open_and_type": ("open", "type"),
    "desktop.generate_then_insert": ("open", "type"),
    "desktop.launch_and_verify": ("open",),
    "desktop.open_terminal_and_run": ("open", "type"),
    "skill.open_app": ("open",),
    "skill.focus_window": ("open",),
    "skill.open_then_close": ("open", "close"),
    "skill.close_app": ("close",),
    "desktop.ensure_app_closed": ("close",),
    "host.file_search": (),
    WORKFLOW: ("open", "arrange", "compute", "type", "save", "folder"),
}
# desktop routes that only read what is on the screen: not judged (they open, type and save nothing)
READS_ONLY = {"desktop.read_active_window", "desktop.capture_with_ocr"}
# routes that drive exactly the app in their inputs (a clause naming another app is undone by them)
_ONE_APP = {"desktop.open_and_type", "desktop.generate_then_insert", "desktop.launch_and_verify",
            "desktop.open_terminal_and_run", "skill.open_app", "skill.focus_window", "skill.open_then_close",
            "skill.close_app", "desktop.ensure_app_closed"}

_VERB = r"(?:open|launch|start|run|type|write|paste|enter|insert|put|work\s+out|calculate|compute|figure\s+out|save|show|close|quit|exit)"
_STRONG = re.compile(r"\s*(?:,\s*(?:and\s+)?then\s+|\s+and\s+then\s+|\s+then\s+|;\s*)", re.I)
_WEAK = re.compile(r"(?:,\s*and\s+|\s+and\s+|,\s*)(?=" + _VERB + r"\b)", re.I)
_OPS = {"times": "*", "x": "*", "*": "*", "×": "*", "multiplied by": "*", "plus": "+", "+": "+", "minus": "-",
        "-": "-", "divided by": "/", "/": "/", "over": "/", "÷": "/"}
_NUM = r"-?\d[\d,]*(?:\.\d+)?"
_COMPUTE = re.compile(r"^(?:work\s+out|calculate|compute|figure\s+out)\s+(?:what\s+)?(?P<a>" + _NUM + r")\s*"
                      r"(?P<op>times|multiplied\s+by|plus|minus|divided\s+by|over|x|\*|×|\+|-|/|÷)\s*(?P<b>" + _NUM + r")"
                      r"(?:\s+is)?(?:\s+(?:in|on|with|using)\s+(?P<app>.+?))?(?:[,.].*)?$", re.I)
_OPEN = re.compile(r"^(?:please\s+)?(?:open|launch|start|run)\s+(?:up\s+)?(?P<apps>.+?)(?P<side>\s+side\s+by\s+side)?[.!]?$", re.I)
_FOLDER = re.compile(r"^(?:please\s+)?(?:show|open|display|browse)(?:\s+me)?\s+(?:the\s+)?(?:folder|directory)\s+(?P<path>.+?)"
                     r"(?:\s+in\s+(?:the\s+)?(?:file\s+|windows\s+)?explorer)?[.!]?$", re.I)
_FOLDER_IN_EXPLORER = re.compile(r"^(?:please\s+)?(?:show|open|display|browse)(?:\s+me)?\s+(?P<path>.+?)\s+in\s+(?:the\s+)?"
                                 r"(?:file\s+|windows\s+)?explorer[.!]?$", re.I)
_TYPE = re.compile(r"^(?:then\s+)?(?:type|write|paste|enter|insert|put)\s+(?P<rest>.+?)[.!]?$", re.I | re.S)
_SAVE = re.compile(r"^save\s+(?:it|this|that|the\s+(?:file|document|note|text))?\s*(?:with\s+save\s+as\s+|using\s+save\s+as\s+|"
                   r"through\s+save\s+as\s+)?(?:as|to|in(?:to)?)\s+(?P<path>.+?)[.!]?$", re.I)
_CLOSE = re.compile(r"^(?:close|quit|exit)\s+(?P<app>.+?)[.!]?$", re.I)
_ANSWER_WORDS = re.compile(r"^(?:the\s+)?(?:answer|result|total|number|value|it)$", re.I)
_TEXT_LEAD = re.compile(r"^(?:exactly\s*:?\s*|the\s+(?:line|text|words?|sentence|phrase)\s*:?\s*)", re.I)
_ABS_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|/)")
_CORRECTION = re.compile(r"\b(?:actually|instead|rather than|scratch that|no wait|i mean)\b", re.I)
# "<the goal>. Actually, use Notepad specifically, not WordPad": a last sentence that only changes the app
_APP_CORRECTION = re.compile(
    r"^(?P<base>.+?)(?:[.;!?]|\s[-–—])\s*(?:(?:no|oh|wait|sorry|hmm)\b[,.\s]*)*"
    r"(?P<lead>(?:actually|scratch\s+that|i\s+mean|i\s+meant)\b[,:.\s]*)?"
    r"(?:please\s+)?(?:use|make\s+it|make\s+that|do\s+(?:it|that)\s+in|in|with)?\s*(?P<app>[\w+][\w .+]*?)"
    r"(?P<tail>\s+(?:specifically|instead))?(?:,?\s+(?:please|thanks))?"
    r"(?:,?\s+(?:and\s+)?(?:not|rather\s+than|instead\s+of)\s+(?P<other>[\w .+]+?))?[.!]?$", re.I | re.S)
_ANY_EDITOR = re.compile(r"^(?:(?:a|an|the|any|some|my)\s+)?(?:(?:simple|plain|basic)\s+)?(?:text\s+editor|editor|notes?\s+app)$", re.I)
_ABSENT = re.compile(r"\b404\b|not found|no such|does not exist|no file", re.I)
SAVE_AS_MENU = {"notepad": ("File", "Save as")}     # apps whose Save As this module drives: its menu, as read on the PC
READY_POLLS, POLL_SECONDS = 12, 0.3       # a window's content after its frame: about 3.6 s at most     # apps whose Save As this module drives (read on the PC, 10bg C2)


def _mask_quoted(text: str) -> str:
    """The goal with quoted text and text after a colon blanked out, so a separator inside them does not split."""
    out = list(text)
    for m in re.finditer(r"\"[^\"]*\"|'[^']*'|“[^”]*”", text):
        for i in range(m.start() + 1, m.end() - 1):
            out[i] = "_"
    return "".join(out)


def split_clauses(goal: str) -> List[str]:
    """The goal's clauses, in order: split on "then" and ";" everywhere, and before a new action verb after "and" or a
    comma -- but never inside quotes, and never after a colon in the same clause (the text of "type the line: a, b")."""
    goal = str(goal or "").strip().rstrip(".!")
    masked = _mask_quoted(goal)
    pieces: List[Tuple[int, int]] = []
    start = 0
    for m in _STRONG.finditer(masked):
        pieces.append((start, m.start()))
        start = m.end()
    pieces.append((start, len(goal)))
    clauses: List[str] = []
    for a, b in pieces:
        seg_masked = masked[a:b]
        colon = seg_masked.find(":")
        cut = a
        for m in _WEAK.finditer(seg_masked):
            if colon != -1 and m.start() > colon:
                break
            clauses.append(goal[cut:a + m.start()])
            cut = a + m.end()
        clauses.append(goal[cut:b])
    return [c.strip(" ,;") for c in clauses if c.strip(" ,;")]


def _strip_quotes(text: str) -> str:
    text = str(text or "").strip()
    if len(text) >= 2 and text[0] in "\"'“" and text[-1] in "\"'”":
        return text[1:-1]
    return text


def _apps(text: str, resolve_app: Callable[[str], Optional[Dict[str, str]]]) -> Optional[List[Dict[str, str]]]:
    names = [n for n in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+|\s*&\s*", str(text or "").strip()) if n.strip()]
    out = []
    for name in names:
        alias = resolve_app(re.sub(r"^(?:the|my)\s+", "", name.strip(), flags=re.I))
        if not alias:
            return None
        out.append(dict(alias))
    return out or None


def parse_clause(clause: str, resolve_app: Callable[[str], Optional[Dict[str, str]]]) -> Optional[Dict[str, Any]]:
    """One clause as this module's kinds: open / compute / type / save / folder / close, or None (not one of them)."""
    text = clause.strip()
    for rx in (_FOLDER, _FOLDER_IN_EXPLORER):
        m = rx.match(text)
        if m:
            path = _strip_quotes(m.group("path"))
            if rx is _FOLDER and not _ABS_PATH.match(path) and "explorer" not in text.lower():
                break       # "show me the folder Documents": a name, the file search's
            return {"kind": "folder", "path": path, "text": text}
    m = _COMPUTE.match(text)
    if m:
        app = (m.group("app") or "").strip()
        apps = None
        if app and not re.match(r"^(?:it|there|that)$", app, re.I):
            apps = _apps(app, resolve_app)
            if apps is None:
                return {"kind": "compute", "unsupported": f"work it out in {app!r}", "text": text}
        return {"kind": "compute", "a": m.group("a").replace(",", ""), "b": m.group("b").replace(",", ""),
                "op": _OPS[re.sub(r"\s+", " ", m.group("op").lower())], "apps": apps, "text": text}
    m = _SAVE.match(text)
    if m:
        return {"kind": "save", "path": _strip_quotes(m.group("path")), "text": text}
    m = _CLOSE.match(text)
    if m:
        return {"kind": "close", "apps": _apps(m.group("app"), resolve_app), "text": text}
    m = _OPEN.match(text)
    if m:
        apps = _apps(m.group("apps"), resolve_app)
        if apps:
            return {"kind": "open", "apps": apps, "side_by_side": bool(m.group("side")), "text": text}
        return None
    m = _TYPE.match(text)
    if m:
        rest = m.group("rest").strip()
        apps = None
        into = re.match(r"^(?P<what>.+?)\s+(?:into|in|to)\s+(?P<app>[\w .+-]{2,40}?)$", _mask_quoted(rest), re.I)
        if into and ":" not in into.group("what"):     # after a colon, "into X" is part of the text he gave
            maybe = _apps(rest[into.start("app"):into.end("app")], resolve_app)
            if maybe and len(maybe) == 1:
                apps, rest = maybe, rest[:into.end("what")].strip()
        quoted = re.search(r"\"([^\"]+)\"|“([^”]+)”", rest)
        if quoted:
            words = quoted.group(1) or quoted.group(2)
        elif ":" in rest:
            words = rest.split(":", 1)[1].strip()
        else:
            words = _TEXT_LEAD.sub("", rest).strip()
        if _ANSWER_WORDS.match(words):
            return {"kind": "type", "from_answer": True, "apps": apps, "text": text}
        if not quoted and ":" not in rest and re.search(r"[.!?]\s+\S", words):
            return {"kind": "type", "unsupported": "more than one sentence after the verb", "text": text}
        return {"kind": "type", "words": words, "apps": apps, "text": text} if words else None
    return None


def _workflow_apps(workflow: Dict[str, Any], resolve_app: Callable[[str], Optional[Dict[str, str]]]) -> List[str]:
    """The app a one-app route drives: a skill's resolved `app` slot, else its inputs' app resolved again."""
    inputs = workflow.get("inputs") if isinstance(workflow.get("inputs"), dict) else {}
    slots = workflow.get("slot_values") if isinstance(workflow.get("slot_values"), dict) else {}
    slot = slots.get("app") if isinstance(slots.get("app"), dict) else {}
    raw = str(inputs.get("app") or "").strip()
    alias = resolve_app(raw) if raw else None
    names = {str(slot.get("app_id") or ""), str((alias or {}).get("app_id") or ""), raw}
    return sorted(n.lower() for n in names if n)


def settle_correction(goal: str, resolve_app: Callable[[str], Optional[Dict[str, str]]]) -> Optional[str]:
    """The goal with his own correction of the app applied, or None when there is none this can settle for certain.

    `desktop.correction` failed 0 of 10 and more (runs 1623, 1624): "write the word banana. Actually, use Notepad
    specifically, not WordPad" was read as text to write, and the planner then typed the app's name into the document.
    Settled only when nothing is left to guess: the last sentence names one known app and nothing else, and the goal
    before it opens exactly one thing, an app or "a text editor". Quoted text and text after a colon are his words to
    type, never a correction; a correction of anything but the app stays the planner's."""
    goal = str(goal or "").strip()
    masked = _mask_quoted(goal)
    m = _APP_CORRECTION.match(masked)
    if not m or not (m.group("lead") or m.group("tail")) or ":" in m.group("base"):
        return None
    base = goal[:m.end("base")]
    if _CORRECTION.search(_mask_quoted(base)):
        return None                       # corrected twice: which one stands is not this module's to say
    name = goal[m.start("app"):m.end("app")].strip()
    new = resolve_app(name)
    if not new:
        return None
    other = resolve_app(m.group("other")) if m.group("other") else None
    if other and _app_key(other) == _app_key(new):
        return None
    clauses = split_clauses(base)
    opens = [(i, o) for i, o in ((i, _OPEN.match(c)) for i, c in enumerate(clauses)) if o]
    if len(opens) != 1:
        return None
    at, opened = opens[0]
    named = opened.group("apps").strip()
    old = None if _ANY_EDITOR.match(named) else _apps(named, resolve_app)
    if not _ANY_EDITOR.match(named) and (not old or len(old) != 1):
        return None
    for i, clause in enumerate(clauses):
        parsed = parse_clause(clause, resolve_app) if i != at else None
        if parsed and parsed.get("apps"):
            return None                   # another clause names an app too: which one he corrected is a guess
    clauses[at] = f"open {name}"
    return ", then ".join(clauses)


def uncovered(workflow: Optional[Dict[str, Any]], goal: str, resolve_app: Callable[[str], Optional[Dict[str, str]]]) -> List[str]:
    """The clauses of *goal* the route *workflow* leaves undone ([] = it does the whole goal, or it is not a desktop
    route this module judges). A clause that is none of this module's kinds is not counted ("leaving the answer on its
    display")."""
    name = str((workflow or {}).get("workflow") or "")
    if name not in COVERS or name == WORKFLOW:
        return []
    if settle_correction(goal, resolve_app):
        return ["his correction of the app"]      # the route read the goal as it stood before he corrected it
    does = set(COVERS[name])
    drives = set(_workflow_apps(workflow or {}, resolve_app)) if name in _ONE_APP else set()
    left = []
    for clause in split_clauses(goal):
        parsed = parse_clause(clause, resolve_app)
        if not parsed:
            continue
        kind = parsed["kind"]
        apps = [str(a.get("app_id") or "").lower() for a in (parsed.get("apps") or [])]
        if kind not in does or (name in _ONE_APP and apps and not set(apps) <= drives) or (kind == "open" and parsed.get("side_by_side")):
            left.append(clause)
    return left


def _expected(a: str, op: str, b: str) -> Optional[Decimal]:
    try:
        x, y = Decimal(a), Decimal(b)
        return {"*": x * y, "+": x + y, "-": x - y, "/": (x / y) if y else None}[op]
    except (InvalidOperation, KeyError):
        return None


def _is_calc(app: Optional[Dict[str, str]]) -> bool:
    return bool(app) and any("calc" in str(app.get(k) or "").lower() for k in ("app_id", "process", "title_hint"))


def compile_goal(goal: str, tools: set, resolve_app: Callable[[str], Optional[Dict[str, str]]],
                 platform: str = "windows") -> Optional[Dict[str, Any]]:
    """The goal as one `desktop.clauses` workflow when every clause is one this module does and the tools are here;
    else None (the planner takes the whole goal). A single clause compiles only when it is a folder in Explorer: one
    app opened, or text typed into one, are the existing routes' and they do them. Windows only for now: Calculator's
    display, Notepad's Save As and Explorer are read on a Windows PC (10bg C2's probe); elsewhere the planner's."""
    if not str(platform or "").lower().startswith("win"):
        return None
    settled = settle_correction(goal, resolve_app)
    if settled:
        goal = settled
    elif _CORRECTION.search(str(goal or "")):
        return None      # a correction this cannot settle is the planner's to read, never typed as text
    clauses = split_clauses(goal)
    if not clauses:
        return None
    plan: List[Dict[str, Any]] = []
    opened: List[Dict[str, str]] = []
    last_editor: Optional[Dict[str, str]] = None
    have_answer = False
    need = set()
    for clause in clauses:
        p = parse_clause(clause, resolve_app)
        if not p or p.get("unsupported") or p["kind"] == "close":
            return None
        kind = p["kind"]
        if kind == "open":
            for app in p["apps"]:
                plan.append({"op": "open", "app": app})
                opened.append(app)
            need |= {"app_launch", "window_wait", "window_focus"}
            if p["side_by_side"]:
                if len(p["apps"]) != 2:
                    return None
                plan.append({"op": "arrange", "apps": p["apps"]})
                need |= {"window_arrange"}
        elif kind == "folder":
            path = p["path"]
            if not _ABS_PATH.match(path):
                return None
            plan.append({"op": "folder", "path": path})
            need |= {"file_open", "window_wait"}
        elif kind == "compute":
            apps = p.get("apps") or [a for a in opened if _is_calc(a)]
            if not apps or not _is_calc(apps[0]):
                return None
            if not any(_is_calc(a) for a in opened):
                return None     # "work it out in Calculator" with Calculator never opened: the planner's
            want = _expected(p["a"], p["op"], p["b"])
            if want is None:
                return None
            plan.append({"op": "compute", "app": apps[0], "keys": f"{p['a']}{p['op']}{p['b']}=", "expect": str(want)})
            have_answer = True
            need |= {"keyboard_type", "keyboard_hotkey", "ui_find", "window_focus"}
        elif kind == "type":
            target = (p.get("apps") or [None])[0] or last_editor or next((a for a in reversed(opened) if not _is_calc(a)), None)
            if not target or _is_calc(target):
                return None
            if p.get("from_answer") and not have_answer:
                return None
            plan.append({"op": "type", "app": target, **({"from_answer": True} if p.get("from_answer") else {"text": p["words"]})})
            last_editor = target
            need |= {"window_focus", "editor_new_document", "text_insert", "active_window_read"}
        elif kind == "save":
            if not last_editor or str(last_editor.get("app_id")).lower() not in SAVE_AS_MENU:
                return None
            path = p["path"]
            if not _ABS_PATH.match(path) or not PureWindowsPath(path).suffix:
                return None
            plan.append({"op": "save", "app": last_editor, "path": path})
            need |= {"keyboard_hotkey", "window_wait", "window_focus", "ui_find", "ui_click", "ui_set_value", "file_read"}
    if len(plan) == 1 and plan[0]["op"] != "folder" and not settled:
        return None
    if not need <= set(tools or ()):
        return None
    return {
        "workflow": WORKFLOW,
        "evidence": "captured",       # every clause is checked by a read on the machine: no model verdict rewrites it
        "inputs": {"clauses": [c for c in clauses], "plan": plan, **({"settled_goal": settled} if settled else {})},
        "steps": [{"tool": STEP, "args": {"plan": plan}}],
    }


# ---------------------------------------------------------------- running the plan
def _num_text(display: str) -> str:
    """The number a Calculator display shows ("Display is 7,006,652" -> "7,006,652")."""
    m = re.search(r"-?[\d][\d,.\s  ]*", str(display or ""))
    return m.group(0).strip() if m else ""


def _as_decimal(shown: str) -> Optional[Decimal]:
    raw = re.sub(r"[\s  ,]", "", shown)
    try:
        return Decimal(raw)
    except InvalidOperation:
        return None


def _reply_error(reply: Dict[str, Any], contra: Optional[Dict[str, Any]]) -> str:
    """Why a step failed, with the host's own reason: the runner says "HTTP 409" and keeps the host's detail in
    `result.detail`; the status alone hid why a guard refused (10bg CAP2, run 1059: "could not type into Notepad:
    HTTP 409")."""
    if contra and contra.get("error"):
        return str(contra["error"])[:300]
    status = str(reply.get("error") or "").strip()
    result = reply.get("result")
    detail = result.get("detail") if isinstance(result, dict) else ""
    if isinstance(detail, (dict, list)):
        detail = str(detail)
    detail = str(detail or "").strip()
    if status and detail and detail not in status:
        return f"{status}: {detail}"[:300]
    return (status or detail or "failed")[:300]


class _Run:
    def __init__(self, ports: Any) -> None:
        self.ports = ports
        self.steps: List[Dict[str, Any]] = []
        self.windows: Dict[str, int] = {}

    async def call(self, tool: str, args: Dict[str, Any], timeout: int = 30) -> Tuple[bool, Dict[str, Any], str]:
        started = time.perf_counter()
        try:
            reply = await self.ports.execute_tool(tool=tool, args=args, timeout_seconds=timeout)
        except Exception as exc:  # noqa: BLE001 -- a failed call is an answer, never a 500 (11fj.23)
            reply = {"ok": False, "error": str(exc)[:300]}
        contra = reliability.contradicted(reply, tool)
        ok = bool(reply.get("ok", False)) and not contra
        payload = self.ports.unwrap(reply) if ok else {}
        error = "" if ok else _reply_error(reply, contra)
        self.steps.append({"tool": tool, "ok": ok, "ms": int((time.perf_counter() - started) * 1000), **({"error": error} if error else {})})
        return ok, payload if isinstance(payload, dict) else {}, error


def _app_key(app: Dict[str, str]) -> str:
    return str(app.get("app_id") or app.get("process") or "").lower()


def _window_args(app: Dict[str, str]) -> Dict[str, Any]:
    return {"process": app.get("process") or "", "title": app.get("title_hint") or ""}


async def _focus(run: _Run, app: Dict[str, str]) -> Tuple[bool, str]:
    handle = run.windows.get(_app_key(app))
    ok, _, err = await run.call("window_focus", {**_window_args(app), **({"window_handle": handle} if handle else {})})
    return ok, err


def _target(app: Dict[str, str]) -> Dict[str, Any]:
    return {"target_process": app["process"]} if app.get("process") else {"target_title": app.get("title_hint") or ""}


async def _dialog(run: _Run, app: Dict[str, str], seconds_ms: int) -> int:
    ok, payload, _ = await run.call("window_wait", {"process": app.get("process") or "", "title": "Save as", "timeout_ms": seconds_ms})
    return int(((payload.get("window") or {}).get("window_handle")) or 0) if ok else 0


async def _open_save_as(run: _Run, app: Dict[str, str]) -> int:
    """Save As's window handle, or 0, through the app's own File menu (UI Automation's Invoke: no keys, no mouse).
    Never its keys: on the owner's PC Ctrl+Shift+S belongs to a screenshot tool's global hotkey, which took the
    picture and opened its own menu instead (2026-12-16, evaluation/cap2-c2-probe2.json); a menu item is the app's."""
    window = run.windows.get(_app_key(app))
    where = {"window_handle": window} if window else {}
    first, second = SAVE_AS_MENU[_app_key(app)]
    for name, places in ((first, [where]), (second, [where, {}])):
        matches, payload = [], {}
        for place in places:      # the menu's flyout may be a window of its own
            ok, payload, _ = await run.call("ui_find", {**place, "name": name, "type": "MenuItem"})
            matches = [m for m in (payload.get("matches") or []) if str(m.get("name") or "").strip().lower() == name.lower()] if ok else []
            if matches:
                break
        if not matches:
            return 0
        ok, _, _ = await run.call("ui_click", {"snapshot_id": payload.get("snapshot_id"), "id": matches[0].get("id")})
        if not ok:
            return 0
    return await _dialog(run, app, 6000)


async def _do(run: _Run, op: Dict[str, Any], ctx: Dict[str, Any]) -> Tuple[bool, str]:
    kind = op["op"]
    if kind == "open":
        app = op["app"]
        label = app.get("title_hint") or app.get("app_id")
        ok, _, err = await run.call("app_launch", {"app_id": app.get("app_id")})
        if not ok:
            return False, f"could not open {label}: {err}"
        ok, payload, err = await run.call("window_wait", {**_window_args(app), "timeout_ms": 8000})
        if not ok:
            return False, f"{label} opened but its window did not come up: {err}"
        win = payload.get("window") if isinstance(payload.get("window"), dict) else {}
        if win.get("window_handle"):
            run.windows[_app_key(app)] = int(win["window_handle"])
        return True, f"opened {label}"
    if kind == "arrange":
        handles = [run.windows.get(_app_key(a)) for a in op["apps"]]
        if not all(handles):
            return False, "could not put the windows side by side: one of them has no window handle"
        ok, _, err = await run.call("window_arrange", {"window_handles": handles, "layout": "side_by_side"})
        return (True, "put " + " and ".join(a.get("title_hint") or a.get("app_id") for a in op["apps"]) + " side by side") if ok \
            else (False, f"could not put the windows side by side: {err}")
    if kind == "folder":
        path = op["path"]
        ok, _, err = await run.call("file_open", {"path": path})
        if not ok:
            return False, f"could not open the folder {path}: {err}"
        name = PureWindowsPath(path.rstrip("\\/")).name or path
        ok, payload, err = await run.call("window_wait", {"process": "explorer", "title": name, "timeout_ms": 8000})
        if not ok:
            return False, f"asked File Explorer to open {path}, but no Explorer window titled {name!r} came up: {err}"
        return True, f"File Explorer shows {path}"
    if kind == "compute":
        app = op["app"]
        ok, err = await _focus(run, app)
        if not ok:
            return False, f"could not bring Calculator to the front: {err}"
        handle = run.windows.get(_app_key(app))
        where = {"window_handle": handle} if handle else {"window_title": app.get("title_hint") or "Calculator"}

        async def display() -> str:
            ok, payload, _ = await run.call("ui_find", {**where, "automation_id": "CalculatorResults"})
            matches = payload.get("matches") if ok and isinstance(payload.get("matches"), list) else []
            return _num_text((matches[0] or {}).get("name") or (matches[0] or {}).get("value") or "") if matches else ""

        # the probe of 2026-12-16 (evaluation/cap2-c2-probe.json): Calculator's frame is up ~0.3 s after the launch,
        # its display later, and keys typed before it are lost ("Display is 0"). Its display first, then the keys.
        for _ in range(READY_POLLS):
            if await display():
                break
            await run.ports.sleep(POLL_SECONDS)
        else:
            return False, "Calculator opened but its display never came up, so nothing was typed into it"
        ok, _, err = await run.call("keyboard_hotkey", {"keys": ["esc"], **_target(app)})
        if not ok:
            return False, f"could not clear Calculator: {err}"
        ok, _, err = await run.call("keyboard_type", {"text": op["keys"], **_target(app)})
        if not ok:
            return False, f"could not type {op['keys']} into Calculator: {err}"
        want, shown = Decimal(op["expect"]), ""
        for _ in range(READY_POLLS):
            shown = await display()
            got = _as_decimal(shown) if shown else None
            if got is not None and abs(got - want) <= Decimal("0.000001") * max(Decimal(1), abs(want)):
                ctx["answer"] = shown
                return True, f"worked out {op['keys'].rstrip('=')} in Calculator: its display reads {shown}"
            await run.ports.sleep(POLL_SECONDS)
        if not shown:
            return False, "typed the sum into Calculator but could not read its display"
        return False, f"Calculator's display reads {shown}, not {op['expect']}: the keys did not land as typed"
    if kind == "type":
        app = op["app"]
        label = app.get("title_hint") or app.get("app_id")
        text = str(ctx.get("answer") or "") if op.get("from_answer") else str(op.get("text") or "")
        if not text:
            return False, "there was no answer to type"
        ok, err = await _focus(run, app)
        if not ok:
            return False, f"could not bring {label} to the front: {err}"
        await run.call("editor_new_document", {"target_process": app.get("process") or ""})   # optional, as open_and_type
        ok, payload, err = await run.call("text_insert", {"text": text, "mode": "paste", "require_empty_document": True, **_target(app)})
        if not ok:
            return False, f"could not type into {label}: {err}"
        ok, payload, err = await run.call("active_window_read", {"capture_text": True})
        read = str(payload.get("text") or "") if ok else ""
        if text not in read:
            return False, f"typed into {label}, but it does not read back: {read[:120]!r}"
        # The window the text was read back in is the app's window from here on, never the one the launch found first:
        # with two Notepads open, a save went to the other one and wrote its document to the path (12-22, run 1655).
        seen = payload.get("window") if isinstance(payload.get("window"), dict) else {}
        if seen.get("window_handle"):
            run.windows[_app_key(app)] = int(seen["window_handle"])
        ctx["typed"] = text
        return True, f"typed {text!r} into {label}"
    if kind == "save":
        app, path = op["app"], op["path"]
        ok, _, err = await run.call("file_read", {"path": path})
        if ok:
            return False, f"{path} is already there, and saving over it would replace a file you did not ask to replace"
        if not _ABSENT.search(err):
            return False, f"could not check {path} before saving there (the host said: {err}), so nothing was saved"
        ok, err = await _focus(run, app)
        if not ok:
            return False, f"could not bring {app.get('title_hint') or app.get('app_id')} to the front: {err}"
        dialog = await _open_save_as(run, app)
        if not dialog:
            return False, "Save As did not open from the File menu"
        box: Dict[str, Any] = {}
        snap = ""
        for query in ({"automation_id": "1001"}, {"type": "Edit", "name": "File name"}):
            ok, payload, _ = await run.call("ui_find", {"window_handle": dialog, **query})
            # the probe: automation id 1001 is the File name box (Edit) AND the address bar (ToolBar): the Edit only
            matches = [m for m in (payload.get("matches") or []) if str(m.get("type") or "").lower() == "edit"] if ok else []
            if matches:
                box, snap = matches[0], str(payload.get("snapshot_id") or "")
                break
        if not box:
            await run.call("keyboard_hotkey", {"keys": ["esc"], "target_title": "Save as"})
            return False, "Save As opened but its file name box was not found, so it was closed again"
        ok, _, err = await run.call("ui_set_value", {"snapshot_id": snap, "id": box.get("id"), "text": path, "submit": True})
        if not ok:
            return False, f"could not enter the file name in Save As: {err}"
        want = str(ctx.get("typed") or "")
        for _ in range(READY_POLLS):
            ok, payload, _ = await run.call("file_read", {"path": path})
            if ok:
                body = str(payload.get("content") or payload.get("text") or "")
                if want and want not in body:
                    return False, f"{path} was saved, but it does not hold the text typed ({body[:80]!r})"
                return True, f"saved it with Save As to {path}"
            await run.ports.sleep(POLL_SECONDS)
        return False, f"Save As took the name {path}, but no file appeared there"
    return False, f"unknown clause {kind!r}"


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    plan = (raw_step.get("args") or {}).get("plan") or []
    run, ctx, said = _Run(ports), {}, []
    ok, why = True, ""
    for op in plan:
        ok, line = await _do(run, op, ctx)
        if not ok:
            why = line
            break
        said.append(line)
    done = "; ".join(said)
    if ok:
        summary = (done[:1].upper() + done[1:] + ".") if done else "Nothing to do."
    else:
        summary = (f"{done[:1].upper() + done[1:]}; then " if done else "") + f"{why}." + (
            " Stopped there; nothing after it was done." if len(said) + 1 < len(plan) else "")
    public = {"ok": ok, "clauses": len(plan), "done": len(said), "steps": run.steps, **({"answer": ctx["answer"]} if ctx.get("answer") else {})}
    return {"key": "clauses", "ok": ok, "result": public, "public": public, "summary": summary}
