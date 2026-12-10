"""recorder.py -- "watch me do this": teach by showing (11ci, roadmap item 5).

The owner says "watch me file a warranty claim", does it once with his own mouse and keyboard, says "stop
recording". The host agent watched (action_recorder: clicks resolved to UI Automation elements, typing
coalesced per field, chords, never injected input, never a password's characters) and hands back EVENTS.
This module compiles them into a LEARNED SKILL -- the same store, matcher, executor and postconditions
the skills learned from the model's own runs use (learned_skills.py), so a demonstrated skill replays the
way a learned one does: "file a warranty claim" runs it; "file a warranty claim with <text>" changes what
gets typed; a postcondition that fails disables it after three strikes like any other.

Compilation is deterministic, no model: a click on a named element becomes ui_find (by name / automation
id / type) + ui_click; an unnamed click a mouse_click at the recorded point; typing into a named field
ui_set_value, into a document keyboard_type aimed at that process; Enter / Tab / chords keyboard_hotkey;
the first act in a program the owner opened from the taskbar or Start becomes app_launch, a switch to a
program already running window_focus. Typed texts are the slots; the demonstration's values are the
defaults. Everything the owner did in the OpenFist window itself (typing "stop recording") is the
conversation, not the demonstration, and is dropped. A password typed during the demonstration is kept
out and the skill saved disabled: sign-in stays the owner's (11v).

11cq -- a taught skill is edited by phrase, never re-taught: "show me the skill X" numbers its steps the way
the save did; "in X, step 2 types <text>" / "step 3 of X goes to <url>" / "step 4 of X presses ctrl+s" change
one act; "drop step 2 from X" removes it (and the find that aimed it); "rename the skill X to Y", "delete the
skill X", "disable / enable the skill X". "That skill" is the last one taught. The slots, the trigger phrase
and the postconditions are recompiled from the edited steps, so "X with <text>" keeps working. The owner
naming a skill he taught is his word (11cg): a replay has no confirm door; the preview is "show me the skill".
"""
import json
import re
import sqlite3
import sqlite_conn
import time
from typing import Any, Dict, List, Optional, Tuple

import learned_skills

WORKFLOW = "skills.record"
RECORD_TOOLS = ("record_start", "record_status", "record_stop")
LAUNCHER_PROCESSES = {"explorer.exe", "searchhost.exe", "startmenuexperiencehost.exe", "shellexperiencehost.exe", "searchui.exe"}
BROWSER_PROCESSES = {"chrome.exe", "msedge.exe", "firefox.exe", "chromium.exe", "brave.exe", "opera.exe", "vivaldi.exe"}
CONVERSATION_TITLE_WORDS = ("openfist",)
_CONVERSATION_URL_RE = re.compile(r"^https?://(?:127\.0\.0\.1|localhost|[\w.-]+):(?:8080|8443)(?:/|$)", re.I)
FIELD_TYPES = {"edit", "combobox", "spinner"}
MAX_STEPS = 40
MIN_SLOT_CHARS = 2

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS recordings (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, host_id TEXT, started_at TEXT,
       stopped_at TEXT, status TEXT, event_count INTEGER DEFAULT 0, events_json TEXT, skill_id INTEGER, summary TEXT)""",
)
_START_RE = re.compile(r"^(?:ok(?:ay)?[,.]?\s+|please\s+)?(?:watch me(?: do(?: this)?)?|record (?:me|this|how i do (?:this|it))|let me show you how (?:to|i)|start recording|start watching(?: me)?|learn this by watching(?: me)?)\b[:,]?\s*(?P<name>.*)$", re.I)
_STOP_RE = re.compile(r"^(?:ok(?:ay)?[,.]?\s+)?(?:stop|done|finish(?:ed)?|end) (?:the )?(?:recording|watching(?: me)?)(?:[,.:;]?\s*(?:and )?(?:call|name) (?:it|that|this) (?P<name>.+?))?[.!]?$", re.I)
_STATUS_RE = re.compile(r"^(?:are you (?:still )?(?:recording|watching)(?: me)?|what have you (?:seen|recorded) so far|how much have you recorded)\??$", re.I)
_DISCARD_RE = re.compile(r"^(?:discard|forget|throw away|delete) (?:that|the|this|the last) recording[.!]?$", re.I)
_NAME_RE = re.compile(r"^(?:call|name) (?:that|the|the last|this) (?:recording|skill) (?P<name>.+?)[.!]?$", re.I)
_LIST_RE = re.compile(r"^(?:what have (?:you|i) (?:recorded|taught you)|(?:list|show) (?:my |the )?recordings|what (?:skills )?did i teach you)\??$", re.I)
_PLACEHOLDER_NAMES = {"", "this", "do this", "it", "that", "something", "how"}
# 11cq: editing by phrase. "the skill"/"recording" is the word that keeps these away from files, aliases and processes.
_LATEST_WORDS = {"that", "it", "this", "that skill", "this skill", "the skill", "the last skill", "that recording", "this recording",
                 "the recording", "the last recording", "the last one", "the last"}
_SKILL_WORD = r"(?:the |my )?(?:skill|recording)"
_SKILL_REF = r"(?:(?P<latest>(?:that|this|the last) (?:skill|recording))|" + _SKILL_WORD + r" (?P<skill>.+?))"     # a name, or "that skill"
_SHOW_RE = re.compile(r"^(?:show me|what(?:'s| is| are) (?:in|the steps (?:of|in)|inside)|what does|walk me through|list the steps (?:of|in)|describe) "
                      + _SKILL_REF + r"(?: do)?\??$", re.I)
_DROP_RE = re.compile(r"^(?:in " + _SKILL_WORD + r"? ?(?P<s1>.+?),?\s+)?(?:drop|remove|delete|take out|cut) step (?P<n>\d+)"
                      r"(?: (?:from|of|in) " + _SKILL_WORD + r"? ?(?P<s2>.+?))?[.!]?$", re.I)
_EDIT_RE = re.compile(r"^(?:in " + _SKILL_WORD + r"? ?(?P<s1>.+?),?\s+)?(?:(?:change|make|have) )?step (?P<n>\d+)"
                      r"(?: (?:of|in) " + _SKILL_WORD + r"? ?(?P<s2>.+?))?,? (?:should |to )?"
                      r"(?P<verb>types?|says?|enters?|sets? (?:it|the field|the value) to|goes? to|navigates? to|opens? the url|press(?:es)?) (?P<value>.+?)[.!]?$", re.I)
_RENAME_RE = re.compile(r"^rename " + _SKILL_REF + r" (?:to|as) (?P<name>.+?)[.!]?$", re.I)
_DELETE_RE = re.compile(r"^(?:delete|forget|remove|drop) " + _SKILL_REF + r"[.!]?$", re.I)
_TOGGLE_RE = re.compile(r"^(?P<verb>enable|disable|turn on|turn off) " + _SKILL_REF + r"[.!]?$", re.I)
_EDIT_KINDS = (("type", ("type", "types", "say", "says", "enter", "enters", "set", "sets")), ("url", ("go", "goes", "navigate", "navigates", "open", "opens")), ("keys", ("press", "presses")))


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=10)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    return conn


# ------------------------------------------------------------------------- phrases
def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 200:
        return None
    m = _STOP_RE.match(text)
    if m:
        return {"action": "stop", "name": (m.group("name") or "").strip()}
    m = _STATUS_RE.match(text)
    if m:
        return {"action": "status"}
    m = _DISCARD_RE.match(text)
    if m:
        return {"action": "discard"}
    m = _LIST_RE.match(text)
    if m:
        return {"action": "list"}
    m = _NAME_RE.match(text)
    if m:
        return {"action": "rename", "name": m.group("name").strip()}
    parsed = parse_edit(text)
    if parsed:
        return parsed
    m = _START_RE.match(text)
    if m:
        name = re.sub(r"^(?:how (?:to|i) |to |me )", "", (m.group("name") or "").strip().rstrip(".!")).strip()
        return {"action": "start", "name": "" if name.lower() in _PLACEHOLDER_NAMES else name}
    return None


def _unquote(value: str) -> str:
    value = str(value or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'\u201c\u201d":
        return value[1:-1]
    if len(value) >= 2 and value[0] in "\u201c\"" and value[-1] in "\u201d\"":
        return value[1:-1]
    return value


def _ref(m: "re.Match") -> str:
    return str(m.group("skill") or m.group("latest") or "").strip()


def parse_edit(text: str) -> Optional[Dict[str, Any]]:
    """11cq: the editing phrases. Returns None for anything that is not one of them."""
    m = _SHOW_RE.match(text)
    if m:
        return {"action": "show", "skill": _ref(m)}
    m = _DROP_RE.match(text)
    if m:
        return {"action": "drop", "skill": (m.group("s1") or m.group("s2") or "").strip(), "step": int(m.group("n"))}
    m = _EDIT_RE.match(text)
    if m:
        first = m.group("verb").lower().split()[0]
        kind = next((k for k, verbs in _EDIT_KINDS if first in verbs), "type")
        return {"action": "edit", "skill": (m.group("s1") or m.group("s2") or "").strip(), "step": int(m.group("n")), "kind": kind,
                "value": _unquote(m.group("value"))}
    m = _RENAME_RE.match(text)
    if m:
        return {"action": "rename_skill", "skill": _ref(m), "name": _unquote(m.group("name"))}
    m = _DELETE_RE.match(text)
    if m:
        return {"action": "delete_skill", "skill": _ref(m)}
    m = _TOGGLE_RE.match(text)
    if m:
        return {"action": "toggle", "skill": _ref(m), "enabled": m.group("verb").lower() in ("enable", "turn on")}
    return None


def compile_recorder(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    tools = set(host_tools_set or ())
    if parsed["action"] in ("start", "stop", "status") and not all(t in tools for t in RECORD_TOOLS):
        parsed = {"action": "unavailable", "tools": [t for t in RECORD_TOOLS if t not in tools]}
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed,
            "steps": [{"tool": "__recorder__", "args": parsed}]}


# ------------------------------------------------------------------------- events -> steps
def _proc(event: Dict[str, Any]) -> str:
    return str((event.get("window") or {}).get("process") or "").lower()


def _title(event: Dict[str, Any]) -> str:
    return str((event.get("window") or {}).get("title") or "")


def is_conversation(event: Dict[str, Any]) -> bool:
    """What the owner did in the OpenFist window is the conversation (typing "stop recording"), not the demonstration."""
    if event.get("browser"):
        return bool(_CONVERSATION_URL_RE.match(str(event.get("url") or "")))
    title = _title(event).lower()
    return any(w in title for w in CONVERSATION_TITLE_WORDS) or _proc(event).startswith("openfist")


def _find_args(element: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    name = str(element.get("name") or "").strip()
    aid = str(element.get("automation_id") or "").strip()
    etype = str(element.get("type") or "").strip()
    if name:
        out["name"] = name[:120]
    elif aid:
        out["automation_id"] = aid
    if etype and etype.lower() not in ("pane", "group", "custom", "window"):
        out["type"] = etype
    return out


def steps_from_events(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Deterministic: the owner's events become host tool steps. Returns steps, what was dropped and notes."""
    steps: List[Dict[str, Any]] = []
    notes: List[str] = []
    dropped_conversation = 0
    dropped_browser_dupes = 0
    seen_procs: set = set()
    current = ""
    pending_launch = False
    sign_in = False
    browser_open = False
    has_browser = any(isinstance(ev, dict) and ev.get("browser") for ev in events)
    for ev in events:
        if not isinstance(ev, dict):
            continue
        if is_conversation(ev):
            dropped_conversation += 1
            continue
        kind = str(ev.get("kind") or "")
        proc = _proc(ev)
        if ev.get("browser"):
            if kind == "secret_typed":
                sign_in = True
                notes.append("a password was typed in the browser; that step is left out and the skill is saved disabled -- sign-in stays yours")
                continue
            if not browser_open:
                steps.append({"tool": "browser_session_open", "args": {"browser": "chromium"}, "capture": {"session_id": "browser_session_id"}})
                browser_open = True
            sid = {"session_id": "{{browser_session_id}}"}
            selector = str(ev.get("selector") or "").strip()
            if kind == "browser_navigate":
                steps.append({"tool": "browser_navigate", "args": {"url": str(ev.get("url") or ""), **sid}})
            elif kind == "browser_click":
                if selector:
                    steps.append({"tool": "browser_click", "args": {"selector": selector, **sid}})
                elif str(ev.get("text") or "").strip():
                    steps.append({"tool": "browser_click", "args": {"text": str(ev.get("text")).strip()[:80], **sid}})
            elif kind == "browser_input" and selector:
                value = str(ev.get("value") or "")
                if str(ev.get("tag") or "") == "select":
                    steps.append({"tool": "browser_select_option", "args": {"selector": selector, "values": [value], **sid}})
                elif value:
                    steps.append({"tool": "browser_type", "args": {"selector": selector, "text": value, **sid}})
            elif kind == "browser_key" and str(ev.get("key") or "") == "enter":
                last = steps[-1] if steps else {}
                if last.get("tool") == "browser_type" and last["args"].get("selector") == selector:
                    last["args"]["press_enter"] = True
                else:
                    notes.append("an Enter press in the browser had no typed field before it and is left out")
            continue
        if has_browser and proc in BROWSER_PROCESSES and kind in ("click", "typed", "key", "hotkey", "secret_typed"):
            dropped_browser_dupes += 1        # the page's own account of the same act is the one kept
            continue
        if proc in LAUNCHER_PROCESSES:
            pending_launch = True             # taskbar / Start / search: the owner is opening something
            continue
        if kind == "secret_typed":
            sign_in = True
            notes.append("a password was typed; that step is left out and the skill is saved disabled -- sign-in stays yours")
            continue
        if proc and proc != current:
            stem = proc[:-4] if proc.endswith(".exe") else proc
            if pending_launch and proc not in seen_procs:
                steps.append({"tool": "app_launch", "args": {"app_id": stem}})
            else:
                steps.append({"tool": "window_focus", "args": {"process": proc}})
            seen_procs.add(proc)
            current = proc
            pending_launch = False
        if kind == "click":
            el = ev.get("element") if isinstance(ev.get("element"), dict) else {}
            find = _find_args(el)
            button = str(ev.get("button") or "left")
            if find.get("name") or find.get("automation_id"):
                steps.append({"tool": "ui_find", "args": find, "capture": {"fields": {"ui_target_id": "matches.0.id"}}})
                click: Dict[str, Any] = {"id": "{{ui_target_id}}"}
                if button != "left":
                    click["button"] = button
                steps.append({"tool": "ui_click", "args": click})
            else:
                steps.append({"tool": "mouse_click", "args": {"x": int(ev.get("x") or 0), "y": int(ev.get("y") or 0), "button": button}})
                notes.append(f"one click at ({ev.get('x')}, {ev.get('y')}) had no named element; it replays by position")
        elif kind == "typed":
            text = str(ev.get("text") or "")
            if not text:
                continue
            el = ev.get("element") if isinstance(ev.get("element"), dict) else {}
            etype = str(el.get("type") or "").lower()
            find = _find_args(el)
            if etype in FIELD_TYPES and find.get("name"):
                steps.append({"tool": "ui_find", "args": find, "capture": {"fields": {"ui_target_id": "matches.0.id"}}})
                steps.append({"tool": "ui_set_value", "args": {"id": "{{ui_target_id}}", "text": text}})
            else:
                args: Dict[str, Any] = {"text": text}
                if proc:
                    args["target_process"] = proc
                steps.append({"tool": "keyboard_type", "args": args})
        elif kind in ("key", "hotkey"):
            keys = list(ev.get("keys") or ([ev.get("key")] if ev.get("key") else []))
            keys = [str(k) for k in keys if str(k or "").strip()]
            if not keys:
                continue
            args = {"keys": keys}
            if proc:
                args["target_process"] = proc
            steps.append({"tool": "keyboard_hotkey", "args": args})
    if len(steps) > MAX_STEPS:
        notes.append(f"kept the first {MAX_STEPS} of {len(steps)} steps")
        steps = steps[:MAX_STEPS]
    return {"steps": steps, "dropped_conversation": dropped_conversation, "dropped_browser_dupes": dropped_browser_dupes, "notes": notes, "sign_in": sign_in}


def _slug(name: str) -> str:
    return re.sub(r"\s+", " ", str(name or "")).strip().lower()


def slots_and_template(name: str, steps: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], str, str, str]:
    """Typed texts become slots with the demonstration as default. Returns (slots, steps, template, regex, example)."""
    slots: List[Dict[str, Any]] = []
    by_text: Dict[str, str] = {}
    out_steps: List[Dict[str, Any]] = []
    for step in steps:
        args = dict(step.get("args") or {})
        if step.get("tool") in ("keyboard_type", "ui_set_value", "browser_type"):
            text = str(args.get("text") or "")
            if len(text.strip()) >= MIN_SLOT_CHARS:
                if text not in by_text:
                    by_text[text] = f"text_{len(by_text) + 1}"
                    slots.append({"name": by_text[text], "example": text, "arg_key": "text"})
                args["text"] = "{{" + by_text[text] + "}}"
        out_steps.append({**step, "args": args})
    base = _slug(name)
    template = base
    regex = "^" + re.escape(base)
    if slots:
        template += " with " + ", ".join("{{" + s["name"] + "}}" for s in slots)
        tail = ""                                   # "with a, b, c" -- each later value optional, the demonstration fills the rest
        for s in reversed(slots):
            group = f"(?P<{s['name']}>.+?)"
            tail = group + (r"(?:\s*,\s*" + tail + ")?" if tail else "")
        regex += r"(?:\s+with\s+" + tail + ")?"
    regex += r"[.!]?$"
    example = base
    if slots:
        example += " with " + ", ".join(s["example"] for s in slots)
    return slots, out_steps, template, regex, example


def compile_recording(name: str, events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The whole compile: events -> steps -> slots -> postconditions -> a learned-skill dict, plus the human summary."""
    built = steps_from_events(events)
    steps = built["steps"]
    slots, steps, template, regex, example = slots_and_template(name, steps)
    postconditions = learned_skills._postconditions_from_steps(steps)
    skill = {"name": _slug(name)[:120], "task_class": "recorded", "goal_template": template, "goal_regex": regex,
             "example_goal": example, "slots": slots, "steps": steps, "postconditions": postconditions, "source_run_id": ""}
    return {"skill": skill, "steps": steps, "slots": slots, "postconditions": postconditions, "notes": built["notes"],
            "dropped_conversation": built["dropped_conversation"], "dropped_browser_dupes": built["dropped_browser_dupes"], "sign_in": built["sign_in"]}


def describe_steps(steps: List[Dict[str, Any]], slots: List[Dict[str, Any]]) -> List[str]:
    """One line per act, for the reply -- the owner should recognise what he did."""
    examples = {"{{" + s["name"] + "}}": s["example"] for s in slots}
    out: List[str] = []
    pending_find = ""
    for step in steps:
        tool, args = step.get("tool"), dict(step.get("args") or {})
        if tool == "ui_find":
            pending_find = f"'{args.get('name') or args.get('automation_id') or ''}'" + (f" ({args['type']})" if args.get("type") else "")
            continue
        if tool == "ui_click":
            out.append(f"{'right-' if args.get('button') == 'right' else ''}click {pending_find}")
        elif tool == "mouse_click":
            out.append(f"click at ({args.get('x')}, {args.get('y')})")
        elif tool == "ui_set_value":
            out.append(f"set {pending_find} to \"{examples.get(str(args.get('text')), args.get('text'))}\"")
        elif tool == "keyboard_type":
            out.append(f"type \"{examples.get(str(args.get('text')), args.get('text'))}\"")
        elif tool == "keyboard_hotkey":
            out.append("press " + "+".join(str(k) for k in args.get("keys") or []))
        elif tool == "app_launch":
            out.append(f"open {args.get('app_id')}")
        elif tool == "window_focus":
            out.append(f"switch to {args.get('process')}")
        elif tool == "browser_session_open":
            out.append("open the browser")
        elif tool == "browser_navigate":
            out.append(f"go to {args.get('url')}")
        elif tool == "browser_click":
            out.append("click " + str(args.get("text") or str(args.get("selector") or "").replace("text=", "", 1)))
        elif tool == "browser_type":
            out.append(f"type \"{examples.get(str(args.get('text')), args.get('text'))}\" into {args.get('selector')}" + (" and press Enter" if args.get("press_enter") else ""))
        elif tool == "browser_select_option":
            out.append(f"choose {', '.join(str(v) for v in args.get('values') or [])} in {args.get('selector')}")
        else:
            out.append(str(tool) + (" " + json.dumps(args, sort_keys=True)[:160] if args else ""))
        pending_find = ""
    return out


def visible_steps(steps: List[Dict[str, Any]]) -> List[List[int]]:
    """11cq: the step numbers the owner sees (describe_steps' lines) -> the indices behind each. A ui_find belongs to the act it aims."""
    groups: List[List[int]] = []
    pending: List[int] = []
    for i, step in enumerate(steps):
        if step.get("tool") == "ui_find":
            pending.append(i)
            continue
        groups.append(pending + [i])
        pending = []
    return groups


def unrender_steps(steps: List[Dict[str, Any]], slots: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The recorded skill's steps with the demonstration's texts back in place of the slot markers."""
    examples = {"{{" + str(s.get("name")) + "}}": str(s.get("example") or "") for s in slots if isinstance(s, dict)}
    out = []
    for step in steps:
        args = dict(step.get("args") or {})
        if isinstance(args.get("text"), str) and args["text"] in examples:
            args["text"] = examples[args["text"]]
        out.append({**step, "args": args})
    return out


def apply_edit(steps: List[Dict[str, Any]], lines: List[str], number: int, kind: str, value: str = "") -> Tuple[Optional[List[Dict[str, Any]]], str]:
    """One edit on the owner's step number: drop it, or change what it types / where it goes / what it presses."""
    groups = visible_steps(steps)
    if number < 1 or number > len(groups):
        return None, f"There is no step {number}; it has {len(groups)} step(s)."
    idxs = groups[number - 1]
    target = steps[idxs[-1]]
    tool = str(target.get("tool") or "")
    line = lines[number - 1] if number - 1 < len(lines) else tool
    if kind == "drop":
        return [s for i, s in enumerate(steps) if i not in idxs], ""
    args = dict(target.get("args") or {})
    if kind == "type":
        if tool not in ("keyboard_type", "ui_set_value", "browser_type"):
            return None, f"Step {number} is \"{line}\" -- it doesn't type anything. Say \"drop step {number}\" to remove it."
        args["text"] = value
    elif kind == "url":
        if tool != "browser_navigate":
            return None, f"Step {number} is \"{line}\" -- it doesn't go to a page."
        args["url"] = value
    elif kind == "keys":
        if tool != "keyboard_hotkey":
            return None, f"Step {number} is \"{line}\" -- it doesn't press keys."
        args["keys"] = [k.strip().lower() for k in re.split(r"[+\s]+", value) if k.strip()]
    else:
        return None, "I didn't understand that edit."
    out = list(steps)
    out[idxs[-1]] = {**target, "args": args}
    return out, ""


def recompile_skill(skill: Dict[str, Any], raw_steps: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Store the edited steps. A recorded skill gets its slots, trigger phrase and postconditions rebuilt from them (the same
    compile as the save); a skill learned from a run keeps its trigger and postconditions -- only the steps change."""
    if skill.get("task_class") == "recorded":
        slots, steps, template, regex, example = slots_and_template(skill["name"], raw_steps)
        return learned_skills.update_skill(int(skill["id"]), slots=slots, steps=steps, goal_template=template, goal_regex=regex,
                                           example_goal=example, postconditions=learned_skills._postconditions_from_steps(steps))
    return learned_skills.update_skill(int(skill["id"]), steps=raw_steps)


def skill_lines(skill: Dict[str, Any]) -> List[str]:
    return describe_steps(list(skill.get("steps") or []), list(skill.get("slots") or []))


def describe_skill(skill: Dict[str, Any]) -> str:
    """The reply for "show me the skill X": what it does, numbered the way it was saved, and how to change it."""
    name = skill["name"]
    lines = skill_lines(skill)
    how = "taught by showing" if skill.get("task_class") == "recorded" else "learned from a run"
    uses = int(skill.get("uses") or 0)
    head = f"\"{name}\" ({len(lines)} step(s), {how}" + (f", replayed {uses}x, {int(round(float(skill.get('reliability') or 0) * 100))}% reliable" if uses else "") \
        + (", disabled" if not skill.get("enabled") else "") + "):"
    msg = [head] + [f"  {i + 1}. {line}" for i, line in enumerate(lines)]
    slots = [s for s in (skill.get("slots") or []) if isinstance(s, dict)]
    if slots:
        msg.append(f"Say \"{name}\" to replay it, or \"{name} with <text>\" to type something else"
                   + (" (" + ", ".join("{{" + str(s.get("name")) + "}}" for s in slots) + " in that order)." if len(slots) > 1 else "."))
    else:
        msg.append(f"Say \"{name}\" to replay it.")
    msg.append(f"Change it: \"in {name}, step 2 types <text>\", \"drop step 2 from {name}\", \"rename the skill {name} to <name>\".")
    return "\n".join(msg)


def _skill_id(skill: Dict[str, Any]) -> int:
    return int(skill.get("id") or 0)


def skill_named(db: str, name: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """The skill the owner means: its name (any case), a unique part of it, every word of it, or "that skill" = the last one taught."""
    want = _slug(_unquote(name))
    if not want or want in _LATEST_WORDS:
        last = _latest_saved(db) if db else None
        skill = learned_skills.get_skill(int(last["skill_id"])) if last and last.get("skill_id") else None
        return (skill, "") if skill else (None, "There is no recorded skill yet. Say \"watch me <do something>\" to teach one.")
    skills = learned_skills.list_skills()
    words = set(re.findall(r"[a-z0-9]+", want))
    exact = [s for s in skills if _slug(s["name"]) == want]
    part = [s for s in skills if want in _slug(s["name"])]
    every = [s for s in skills if words and words <= set(re.findall(r"[a-z0-9]+", _slug(s["name"])))]
    for found in (exact, part, every):
        if len(found) == 1:
            return found[0], ""
        if found:
            if all(_slug(s["name"]) == _slug(found[0]["name"]) for s in found):
                return sorted(found, key=_skill_id)[-1], ""
            return None, "Which one: " + ", ".join(f"\"{s['name']}\"" for s in found[:6]) + "?"
    known = ", ".join(f"\"{s['name']}\"" for s in skills[:8])
    return None, f"I don't have a skill called \"{name}\"." + (f" I know: {known}." if known else " Teach one: \"watch me <do something>\".")


# ------------------------------------------------------------------------- the recordings table
def _save_recording(db: str, name: str, host: Dict[str, Any], status: str, skill_id: Optional[int], summary: str) -> int:
    with _conn(db) as conn:
        cur = conn.execute("INSERT INTO recordings(name, host_id, started_at, stopped_at, status, event_count, events_json, skill_id, summary) VALUES(?,?,?,?,?,?,?,?,?)",
                           (name, str(host.get("recording_id") or ""), str(host.get("started") or ""), _now(), status,
                            int(host.get("event_count") or 0), json.dumps(host.get("events") or [])[:400_000], skill_id, summary[:1000]))
        return int(cur.lastrowid)


def _mark_started(db: str, name: str, host: Dict[str, Any]) -> None:
    with _conn(db) as conn:
        conn.execute("DELETE FROM recordings WHERE status='recording'")
        conn.execute("INSERT INTO recordings(name, host_id, started_at, status) VALUES(?,?,?,'recording')", (name, str(host.get("recording_id") or ""), _now()))


def _active(db: str) -> Optional[Dict[str, Any]]:
    with _conn(db) as conn:
        row = conn.execute("SELECT id, name, host_id, started_at FROM recordings WHERE status='recording' ORDER BY id DESC LIMIT 1").fetchone()
    return {"id": row[0], "name": row[1] or "", "host_id": row[2], "started_at": row[3]} if row else None


def _latest_saved(db: str) -> Optional[Dict[str, Any]]:
    with _conn(db) as conn:
        row = conn.execute("SELECT id, name, skill_id, status FROM recordings WHERE status IN ('saved','saved_disabled') ORDER BY id DESC LIMIT 1").fetchone()
    return {"id": row[0], "name": row[1] or "", "skill_id": row[2], "status": row[3]} if row else None


def list_recordings(db: str, limit: int = 12) -> List[Dict[str, Any]]:
    with _conn(db) as conn:
        rows = conn.execute("SELECT id, name, status, event_count, stopped_at, skill_id FROM recordings WHERE status != 'recording' ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    return [{"id": r[0], "name": r[1] or "", "status": r[2], "events": r[3], "at": r[4], "skill_id": r[5]} for r in rows]


def rename_skill(skill_id: int, new_name: str) -> Optional[Dict[str, Any]]:
    """The trigger phrase follows the name; the steps and slots stay."""
    skill = learned_skills.get_skill(int(skill_id))
    if not skill:
        return None
    slots, steps, template, regex, example = slots_and_template(new_name, unrender_steps(skill["steps"], skill.get("slots") or []))
    return learned_skills.update_skill(int(skill_id), name=_slug(new_name)[:120], goal_template=template, goal_regex=regex, example_goal=example)


# ------------------------------------------------------------------------- the delegated step
def _inner(result: Any) -> Dict[str, Any]:
    node = result if isinstance(result, dict) else {}
    for _ in range(2):
        nested = node.get("result")
        if isinstance(nested, dict) and ("ok" in nested or "events" in nested or "recording" in nested):
            node = nested
        else:
            break
    return node


def _out(ok: bool, public: Dict[str, Any], summary: str) -> Dict[str, Any]:
    return {"key": "recorder", "ok": ok, "result": public, "public": public, "summary": summary}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    if not db:
        return _out(False, {}, "No memory database is configured.")
    what = args.get("action")
    if what == "unavailable":
        return _out(False, {"unavailable": args.get("tools")}, f"I can't watch on this host: {', '.join(args.get('tools') or [])} is not available.")
    if what == "list":
        rows = list_recordings(db)
        if not rows:
            return _out(True, {"recordings": 0}, "You haven't taught me anything by showing yet. Say \"watch me <do something>\", do it once, then \"stop recording\".")
        lines = [f"{r['id']}. {r['name'] or '(unnamed)'} -- {r['events']} event(s), {r['status'].replace('_', ', ')}" for r in rows]
        return _out(True, {"recordings": len(rows)}, "Recorded skills:\n" + "\n".join(lines))
    if what == "rename":
        last = _latest_saved(db)
        if not last or not last.get("skill_id"):
            return _out(False, {}, "There is no recorded skill to name yet.")
        try:
            skill = rename_skill(int(last["skill_id"]), str(args.get("name") or ""))
        except ValueError as exc:
            return _out(False, {}, f"I can't call it that: {exc}.")
        with _conn(db) as conn:
            conn.execute("UPDATE recordings SET name=? WHERE id=?", (_slug(str(args.get("name") or "")), last["id"]))
        return _out(True, {"skill_id": last["skill_id"], "name": skill["name"] if skill else ""},
                    f"Done: say \"{skill['name']}\" to replay it." if skill else "The skill is gone.")
    if what == "discard":
        last = _latest_saved(db)
        if not last:
            return _out(False, {}, "There is no recording to discard.")
        if last.get("skill_id"):
            learned_skills.delete_skill(int(last["skill_id"]))
        with _conn(db) as conn:
            conn.execute("UPDATE recordings SET status='discarded', skill_id=NULL WHERE id=?", (last["id"],))
        return _out(True, {"discarded": last["id"]}, f"Discarded the recording \"{last['name'] or last['id']}\" and its skill.")
    if what == "status":
        try:
            res = _inner(await ports.execute_tool(tool="record_status", args={}, timeout_seconds=20))
        except Exception as exc:  # noqa: BLE001
            return _out(False, {}, f"I couldn't ask the host: {exc}")
        if not res.get("recording"):
            return _out(True, {"recording": False}, "I'm not recording. Say \"watch me <do something>\" to start.")
        return _out(True, {"recording": True, "events": res.get("event_count", 0)},
                    f"Recording \"{res.get('label') or ''}\" for {res.get('seconds', 0)} s -- {res.get('event_count', 0)} event(s) so far. Say \"stop recording\" when you're done.")
    if what == "start":
        name = str(args.get("name") or "").strip()
        try:
            res = _inner(await ports.execute_tool(tool="record_start", args={"label": name}, timeout_seconds=30))
        except Exception as exc:  # noqa: BLE001
            return _out(False, {}, f"I couldn't start watching: {exc}")
        if not res.get("ok"):
            return _out(False, {}, f"I couldn't start watching: {res.get('detail') or res.get('error') or 'the host refused'}")
        _mark_started(db, name, res)
        if res.get("already"):
            return _out(True, {"recording": True}, "I'm already watching. Do it, then say \"stop recording\".")
        label = f" \"{name}\"" if name else ""
        pages = int(res.get("browser_pages") or 0)
        if pages:
            label += f" (and {pages} open browser page(s))"
        return _out(True, {"recording": True, "name": name, "browser_pages": pages},
                    f"Watching{label}. Do it once, the way you normally would -- I record what you click and type (never a password). "
                    "Then say \"stop recording\"" + ("" if name else ", call it <a name>") + ".")
    if what == "stop":
        active = _active(db)
        try:
            res = _inner(await ports.execute_tool(tool="record_stop", args={}, timeout_seconds=30))
        except Exception as exc:  # noqa: BLE001
            return _out(False, {}, f"I couldn't stop the recording: {exc}")
        if not res.get("ok"):
            return _out(False, {}, "Nothing is being recorded." if "nothing" in str(res.get("detail") or res.get("error") or "").lower() else f"The host could not stop: {res.get('detail') or res.get('error')}")
        name = str(args.get("name") or (active or {}).get("name") or res.get("label") or "").strip()
        events = res.get("events") if isinstance(res.get("events"), list) else []
        with _conn(db) as conn:
            conn.execute("DELETE FROM recordings WHERE status='recording'")
        if not name:
            name = f"recorded skill {int(time.time()) % 100000}"
        built = compile_recording(name, events)
        if not built["steps"]:
            rid = _save_recording(db, name, res, "empty", None, "nothing to keep")
            return _out(False, {"recording": rid, "events": len(events)},
                        f"I watched for {res.get('seconds', 0)} s but saw nothing to keep ({len(events)} event(s), {built['dropped_conversation']} of them in the OpenFist window). Nothing saved.")
        skill_id = learned_skills.save_skill(built["skill"])
        status = "saved"
        if built["sign_in"] and skill_id:
            learned_skills.set_enabled(int(skill_id), False)
            status = "saved_disabled"
        lines = describe_steps(built["steps"], built["slots"])
        rid = _save_recording(db, name, res, status, skill_id, "; ".join(lines))
        msg = [f"Saved \"{name}\" as a skill ({len(built['steps'])} step(s)):"] + [f"  {i + 1}. {line}" for i, line in enumerate(lines)]
        if built["slots"]:
            msg.append(f"Say \"{name}\" to replay it with what you typed, or \"{name} with <text>\" to type something else"
                       + (" (" + ", ".join("{{" + s["name"] + "}}" for s in built["slots"]) + " in that order)." if len(built["slots"]) > 1 else "."))
        else:
            msg.append(f"Say \"{name}\" to replay it.")
        if built["dropped_conversation"]:
            msg.append(f"{built['dropped_conversation']} event(s) in the OpenFist window were the conversation and were left out.")
        for note in built["notes"]:
            msg.append("Note: " + note + ".")
        if status == "saved_disabled":
            msg.append("The skill is saved but disabled because it includes a sign-in; enable it in Skills once you've moved the sign-in out of it.")
        msg.append("Not what you meant? \"discard that recording\". Wrong name? \"call that skill <name>\".")
        return _out(True, {"recording": rid, "skill_id": skill_id, "steps": len(built["steps"]), "slots": len(built["slots"]), "status": status}, "\n".join(msg))
    if what in ("show", "drop", "edit", "rename_skill", "delete_skill", "toggle"):
        return _edit_step(db, what, args)
    return _out(False, {}, "I didn't understand that recording request.")


def _edit_step(db: str, what: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """11cq: the editing actions -- memory only, no host call."""
    skill, why = skill_named(db, str(args.get("skill") or ""))
    if not skill:
        return _out(False, {}, why)
    name, sid = skill["name"], int(skill["id"])
    if what == "show":
        return _out(True, {"skill_id": sid, "steps": len(skill_lines(skill))}, describe_skill(skill))
    if what == "delete_skill":
        learned_skills.delete_skill(sid)
        with _conn(db) as conn:
            conn.execute("UPDATE recordings SET status='discarded', skill_id=NULL WHERE skill_id=?", (sid,))
        return _out(True, {"deleted": sid, "name": name}, f"Deleted the skill \"{name}\".")
    if what == "toggle":
        on = bool(args.get("enabled"))
        learned_skills.set_enabled(sid, on)
        with _conn(db) as conn:
            conn.execute("UPDATE recordings SET status=? WHERE skill_id=? AND status IN ('saved','saved_disabled')", ("saved" if on else "saved_disabled", sid))
        return _out(True, {"skill_id": sid, "enabled": on}, f"\"{name}\" is {'on: say its name to replay it' if on else 'off: it will not replay until you enable it'}.")
    if what == "rename_skill":
        try:
            renamed = rename_skill(sid, str(args.get("name") or ""))
        except ValueError as exc:
            return _out(False, {}, f"I can't call it that: {exc}.")
        with _conn(db) as conn:
            conn.execute("UPDATE recordings SET name=? WHERE skill_id=?", (renamed["name"] if renamed else name, sid))
        return _out(True, {"skill_id": sid, "name": renamed["name"] if renamed else ""}, f"Done: \"{name}\" is now \"{renamed['name']}\" -- say that to replay it." if renamed else "The skill is gone.")
    lines = skill_lines(skill)
    raw = unrender_steps(skill["steps"], skill.get("slots") or []) if skill.get("task_class") == "recorded" else list(skill["steps"])
    new_steps, why = apply_edit(raw, lines, int(args.get("step") or 0), "drop" if what == "drop" else str(args.get("kind") or "type"), str(args.get("value") or ""))
    if new_steps is None:
        return _out(False, {"skill_id": sid}, why)
    if not new_steps:
        return _out(False, {"skill_id": sid}, f"That is the only step of \"{name}\"; say \"delete the skill {name}\" if you don't want it.")
    updated = recompile_skill(skill, new_steps)
    if not updated:
        return _out(False, {}, "The skill is gone.")
    n = int(args.get("step") or 0)
    changed = f"dropped step {n} ({lines[n - 1]})" if what == "drop" else f"step {n} is now: {skill_lines(updated)[n - 1]}"
    with _conn(db) as conn:
        conn.execute("UPDATE recordings SET summary=? WHERE skill_id=?", ("; ".join(skill_lines(updated))[:1000], sid))
    return _out(True, {"skill_id": sid, "steps": len(skill_lines(updated)), "slots": len(updated.get("slots") or [])},
                f"Done -- {changed}.\n" + describe_skill(updated))
