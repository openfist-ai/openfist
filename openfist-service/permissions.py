"""permissions.py -- 11fa: the owner's permissions -- just once, always, deny, never.

The owner, 2026-11-29: "I want openfist to be in control if the user asks for research, shopping info, anything the
user can do, openfist does it or asks for permission. If the system is unsure, the permissions options are just once,
always, deny or never. If the user asks where something is set to never, warn the user it's set to never and give an
option to change it. People change their mind all the time with past decisions, so if never blocks them, the system is
useless. The bottom line is, I want openfist to operate as a person, empowered and able to do anything on the user's
behalf."

What this module holds:
  * SIX plain categories -- the only things OpenFist ever asks about: delete files and folders; admin and system
    changes; change files outside OpenFist's folders; change Windows system files; send or post for you; buy or pay.
    A decision is stored as ALWAYS or NEVER, with the date and the words it came from. JUST ONCE and DENY last for the
    one request ("just once" covers that category for the rest of the request: one door per request, 11cu).
  * `before()` -- at the one tool chokepoint, before an act is sent: always -> it goes; never -> the door says it is
    set to never and since when, and offers to change it (never a dead end); nothing stored -> the door, wherever
    OpenFist asked before (confirm_gate's acts) or is unsure now (a buy or pay click; a send or post the owner's words
    did not ask for). Silence is a deny, as it always was.
  * `after_refusal()` -- when the host refused because the owner's words did not name a path or a command, or a
    script needed admin rights: the same door; once or always returns the owner's words with his approval added,
    which the host honours exactly as a named target (11cg). A refusal becomes a question.
  * the owner's words: "what are my permissions", "always allow deleting files", "never let OpenFist buy anything",
    "ask me before sending" (clears it), "forget my permissions".

Still locked, as REQUIREMENTS "What OpenFist is for" says: credentials, an act a page or a file told OpenFist to do
(the injection boundary) and the picture line (11eb). Those never reach this module.
Memory-only state is per request; decisions live in the owner's memory db. Stdlib + confirm_gate + ledger.
"""
import asyncio
import os
import re
import sqlite3
import sqlite_conn
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import confirm_gate
import everyday
import ledger

CATEGORIES: Dict[str, str] = {
    "delete": "delete files and folders",
    "admin": "admin and system changes",
    "outside_folders": "change files outside OpenFist's folders",
    "system_files": "change Windows system files",
    "send": "send or post for you",
    "buy": "buy or pay",
    "cloud": "use Claude for you",      # 11fs (10at row D): sending work to Claude is a permission, not a phrase
}
CHOICES = ("once", "always", "deny", "never")
NEVER_CHOICES = ("once", "always", "never")          # a never asks whether to change it; "never" keeps it
CHOICE_LABELS = {"once": "Just once", "always": "Always", "deny": "Deny", "never": "Never"}
NEVER_LABELS = {"once": "Allow just once", "always": "Always allow", "never": "Keep it never"}
DOOR_KIND = "permission"
WORKFLOW = "permissions.manage"
_APPROVAL_NOTE = "(Allowed by the owner at OpenFist's permission door: {})"

_SCHEMA = """CREATE TABLE IF NOT EXISTS permissions (category TEXT PRIMARY KEY, decision TEXT NOT NULL, set_at TEXT,
             words TEXT)"""
_ONCE: Dict[str, set] = {}                            # run id -> categories allowed "just once" in that request
_PORTS: Dict[str, Any] = {"factory": None, "timeout": 600.0, "poll": 1.0}


# ============================================================================================ the store
def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=10)
    conn.execute(_SCHEMA)
    return conn


def get(db_path: Any, category: str) -> Optional[Dict[str, str]]:
    try:
        with _conn(db_path) as conn:
            row = conn.execute("SELECT category, decision, set_at, words FROM permissions WHERE category=?", (category,)).fetchone()
    except (sqlite3.Error, OSError):
        return None
    return {"category": row[0], "decision": row[1], "set_at": row[2] or "", "words": row[3] or ""} if row else None


def set_decision(db_path: Any, category: str, decision: str, words: str = "") -> bool:
    if category not in CATEGORIES or decision not in ("always", "never"):
        return False
    try:
        with _conn(db_path) as conn:
            conn.execute("INSERT OR REPLACE INTO permissions(category, decision, set_at, words) VALUES(?,?,?,?)",
                         (category, decision, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), str(words or "")[:300]))
    except (sqlite3.Error, OSError):
        return False
    ledger.record(db_path, source="permission", action=f"permission.{decision}", target=CATEGORIES[category], ok=True,
                  summary=f"{CATEGORIES[category]}: {decision}" + (f" ({words[:120]})" if words else ""))
    return True


def clear(db_path: Any, category: Optional[str] = None) -> int:
    try:
        with _conn(db_path) as conn:
            cur = conn.execute("DELETE FROM permissions" + (" WHERE category=?" if category else ""), (category,) if category else ())
            n = int(cur.rowcount or 0)
    except (sqlite3.Error, OSError):
        return 0
    if n:
        ledger.record(db_path, source="permission", action="permission.ask", target=CATEGORIES.get(category or "", "all"), ok=True,
                      summary=f"{CATEGORIES.get(category or '', 'every permission')}: ask again")
    return n


def listing(db_path: Any) -> List[Dict[str, str]]:
    try:
        with _conn(db_path) as conn:
            rows = conn.execute("SELECT category, decision, set_at, words FROM permissions ORDER BY category").fetchall()
    except (sqlite3.Error, OSError):
        return []
    return [{"category": r[0], "decision": r[1], "set_at": r[2] or "", "words": r[3] or ""} for r in rows]


def _day(iso: str) -> str:
    try:
        return time.strftime("%b %d", time.strptime(str(iso)[:19], "%Y-%m-%dT%H:%M:%S")).replace(" 0", " ")
    except ValueError:
        return "earlier"


# ============================================================================================ what an act is
_DELETE_SCRIPT_RE = re.compile(r"\b(?:Remove-Item|rm\s+-r|rm\s+-f|rmdir|rd\s+/s|del\s+/|erase\s|Clear-RecycleBin|Format-Volume|format\s+[a-z]:|mkfs)", re.I)
_BUY_RE = re.compile(r"\b(?:place\s+(?:your\s+|my\s+|the\s+)?order|buy\s+now|complete\s+(?:the\s+|my\s+)?(?:purchase|order)|confirm\s+(?:and\s+)?pay|"
                     r"pay\s+now|submit\s+(?:the\s+)?(?:order|payment)|purchase|subscribe|pay\s+\$|start\s+(?:my\s+|your\s+)?(?:paid\s+)?subscription)\b", re.I)
_SEND_RE = re.compile(r"(?:^|[\s\"'\[=(#.:-])(?:send|post|publish|tweet|reply(?:\s+all)?|share)(?:$|[\s\"'\]),.:-])", re.I)
_OWNER_SEND_RE = re.compile(r"\b(?:send|post|publish|tweet|reply|email|e-mail|message|text|share|dm)\b", re.I)
_CLICK_TOOLS = {"browser_click", "ui_click"}
_CLICK_KEYS = ("text", "selector", "name", "label", "element", "automation_id", "title", "value")


def _click_text(args: Dict[str, Any]) -> str:
    return " ".join(str(args.get(k)) for k in _CLICK_KEYS if isinstance(args.get(k), (str, int)) and str(args.get(k)).strip())


def classify(tool: str, args: Any, owner_request: Any) -> Optional[Dict[str, str]]:
    """{"category", "what"} when this act is one OpenFist asks about, else None."""
    name = str(tool or "").strip().lower()
    a = args if isinstance(args, dict) else {}
    q = confirm_gate.question(name, a, owner_request, "")       # the acts OpenFist has always asked about (11cu)
    if q:
        m = re.search(r"OpenFist will (.+?)\. This cannot be undone", q)
        what = m.group(1) if m else q
        deleting = name in ("file_delete", "folder_delete") or (name == "run_script" and _DELETE_SCRIPT_RE.search(str(a.get("script") or "")))
        return {"category": "delete" if deleting else "admin", "what": what}
    if name in everyday.EVERYDAY_HOST_TOOLS:                    # 11fc: a stop or removal always; a start or install his words didn't name
        return everyday.permission_act(name, a, owner_request)
    if name in _CLICK_TOOLS:
        label = _click_text(a)
        if _BUY_RE.search(label):
            return {"category": "buy", "what": f"press “{label[:80]}”, which buys or pays"}
        if _SEND_RE.search(" " + label + " ") and not _OWNER_SEND_RE.search(str(owner_request or "")):
            return {"category": "send", "what": f"press “{label[:80]}”, which sends or posts for you"}
    return None


# A host refusal the owner can lift by saying yes: the target was not named in his words, or a script needed admin.
_REFUSAL_KINDS: Tuple[Tuple[str, Any], ...] = (
    ("system_files", re.compile(r"protected system location", re.I)),
    ("admin", re.compile(r"can damage this machine", re.I)),
    ("outside_folders", re.compile(r"outside the writable roots|outside OPENFIST_HOST_FILE_ROOT|must remain inside OPENFIST_HOST_FILE_ROOT|"
                                   r"move works only inside|not a readable folder|outside the readable roots", re.I)),
)
_ACCESS_DENIED_RE = re.compile(r"Access (?:to the path .{0,240} )?is denied|requires elevation|UnauthorizedAccess|Requested registry access is not allowed|"
                               r"PermissionDenied|Run as administrator|administrator privileges", re.I)
_ADMIN_WORDS_RE = re.compile(r"\b(?:as admin(?:istrator)?|elevated|with admin(?:istrator)? rights)\b", re.I)
_ABS_PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/][^\s\"'<>|;,)]*|\\\\[^\s\"'<>|;,)]+|(?<![\w:])/(?:[\w.\-]+/)*[\w.\-]+)")
_QUOTED_PATH_RE = re.compile(r"[\"']((?:[A-Za-z]:[\\/]|\\\\)[^\"'<>|]{1,240})[\"']")
_QUOTED_RE = re.compile(r"'([^']{2,120})'|\(([^()]{2,120})\)")


def _texts(value: Any) -> List[str]:
    if isinstance(value, dict):
        return [t for v in value.values() for t in _texts(v)]
    if isinstance(value, (list, tuple)):
        return [t for v in value for t in _texts(v)]
    return [str(value)] if isinstance(value, (str, int, float)) else []


def refusal_kind(tool: str, args: Any, reply: Any, owner_request: Any) -> Optional[Dict[str, str]]:
    """{"category", "what", "detail"} when the host's no could be the owner's yes; None otherwise."""
    if not isinstance(reply, dict) or bool(reply.get("ok", True)) and not _script_failed(reply):
        return None
    if str(reply.get("refused") or "") in ("credential_entry", "owner_declined") or "injection_boundary" in str(reply)[:4000]:
        return None
    text = " ".join(_texts({k: reply.get(k) for k in ("error", "detail", "result")}))[:6000]
    for category, pattern in _REFUSAL_KINDS:
        if pattern.search(text):
            target = ", ".join(dict.fromkeys(_ABS_PATH_RE.findall(" ".join(_texts(args)))))[:160] or str(tool)
            return {"category": category, "what": f"{_verb(tool)} {target}", "detail": text}
    if str(tool or "").lower() == "run_script" and _ACCESS_DENIED_RE.search(text) and not _ADMIN_WORDS_RE.search(str(owner_request or "")):
        first = str((args or {}).get("script") or "").strip().splitlines()[:1] if isinstance(args, dict) else []
        return {"category": "admin", "what": f"run this as administrator: {(first[0] if first else 'the script')[:120]}", "detail": text, "elevate": "1"}
    return None


def _script_failed(reply: Dict[str, Any]) -> bool:
    inner = reply.get("result") if isinstance(reply.get("result"), dict) else {}
    return bool(inner) and (inner.get("ok") is False or int(inner.get("exit_code") or 0) != 0)


def _verb(tool: str) -> str:
    t = str(tool or "").lower()
    return {"run_script": "run a script that changes", "file_delete": "delete", "folder_delete": "delete", "file_move": "move",
            "file_create": "write", "file_update": "change", "folder_create": "create a folder at", "file_read": "read",
            "folder_scan": "look in", "file_search": "search"}.get(t, f"use {t} on")


def approval(owner_request: Any, args: Any, found: Dict[str, str]) -> str:
    """The owner's words with his yes added: every path the act names, the quoted parts the host's refusal named, and
    'as admin' when a script needed it. The host honours a named target exactly as if he had typed it (11cg)."""
    joined = " ".join(_texts(args))
    named = list(dict.fromkeys(_QUOTED_PATH_RE.findall(joined) + _ABS_PATH_RE.findall(joined)))
    for a, b in _QUOTED_RE.findall(str(found.get("detail") or "")):
        frag = (a or b).strip()
        if frag and len(frag) < 120 and frag not in named:
            named.append(frag)
    if found.get("elevate"):
        named.append("as admin")
    note = _APPROVAL_NOTE.format("; ".join(named) if named else found.get("what", ""))
    return (str(owner_request or "").rstrip() + "\n" + note).strip()


# ============================================================================================ the door
def configure(factory: Callable[[], Tuple[Any, ...]], timeout: float = 600.0, poll: float = 1.0) -> None:
    """factory() -> (open_pending, state, clear_pending, stopped, emit, execute_tool, host_tools): read at call time."""
    _PORTS.update(factory=factory, timeout=float(timeout), poll=float(poll))


def prompt_for(category: str, what: str, stored: Optional[Dict[str, str]], owner_request: Any = "") -> str:
    label = CATEGORIES[category]
    req = str(owner_request or "").strip().splitlines()[0][:120] if str(owner_request or "").strip() else ""
    if stored and stored.get("decision") == "never":
        return (f"You set “{label}” to never on {_day(stored.get('set_at', ''))}, so OpenFist did not {what}. "
                "Change it? Allow just once, always allow, or keep it never." + (f" Your request: {req}" if req else ""))[:600]
    return (f"OpenFist wants to {what}. Allow it? Just once, always ({label}), deny, or never." + (f" Your request: {req}" if req else ""))[:600]


async def ask(run_id: Any, category: str, what: str, stored: Optional[Dict[str, str]], owner_request: Any = "",
              prompt: str = "", only: Tuple[str, ...] = ()) -> str:
    """Open the door and wait: 'once' | 'always' | 'deny' | 'never'. Silence, a stopped run or no door is 'deny'.
    `prompt` and `only` (10bj GA1 (3)): a door with its own question and a narrower set of answers."""
    factory = _PORTS.get("factory")
    if factory is None:
        return "deny"
    open_pending, state, clear_pending, stopped, emit, execute_tool, host_tools = factory()
    is_never = bool(stored and stored.get("decision") == "never")
    choices = list(only or (NEVER_CHOICES if is_never else CHOICES))
    labels = NEVER_LABELS if is_never else CHOICE_LABELS
    text = prompt or prompt_for(category, what, stored, owner_request)
    rid = str(run_id or "")
    open_pending(rid, kind=DOOR_KIND, prompt=text, choices=choices, labels={c: labels[c] for c in choices},
                 category=category, category_label=CATEGORIES.get(category, READ_CONTENT_LABEL), skill="permission", never=is_never)
    try:
        emit(run_id=int(rid) if rid.isdigit() else rid, event_type="action_needed", level="warning", text=text,
             metadata={"kind": DOOR_KIND, "category": category, "choices": choices, "run_id": rid})
    except Exception:  # noqa: BLE001 -- the event is a courtesy; the door is the pending entry
        pass
    try:
        if "notification_send" in set(host_tools() or ()):
            await execute_tool(tool="notification_send", args={"title": "OpenFist needs your OK", "body": text}, timeout_seconds=20)
    except Exception:  # noqa: BLE001
        pass
    deadline = time.time() + float(_PORTS.get("timeout") or 600.0)
    try:
        while time.time() < deadline:
            if stopped(int(rid) if rid.isdigit() else rid):
                return "deny"
            answer = str(state(rid) or "")
            if answer in ("continue", "abort"):                 # an older client's two buttons
                answer = "once" if answer == "continue" else "deny"
            if answer in choices:
                return answer
            if answer == "deny" and is_never:
                return "never"
            await asyncio.sleep(float(_PORTS.get("poll") or 1.0))
        return "deny"
    finally:
        clear_pending(rid)


def _apply(db_path: Any, run_id: Any, category: str, answer: str, owner_request: Any) -> bool:
    """Record the answer; True when the act may go now."""
    words = str(owner_request or "").strip().splitlines()[0][:200] if str(owner_request or "").strip() else ""
    if answer in ("always", "never"):
        set_decision(db_path, category, answer, f"chosen at the door: {words}" if words else "chosen at the door")
    if answer in ("once", "always"):
        _ONCE.setdefault(str(run_id or ""), set()).add(category)
        if len(_ONCE) > 500:
            for old in list(_ONCE)[:250]:
                _ONCE.pop(old, None)
        return True
    return False


def declined_reply(tool: str, category: str, what: str, stored_never: bool) -> Dict[str, Any]:
    """Shaped like a refusal so the run ends (11ce.1); a never says how to change it, in the answer too."""
    label = CATEGORIES[category]
    detail = (f"not done: “{label}” is set to never. Say “always allow {_say(category)}”, or "
              f"“ask me before {_say(category)}”, to change it." if stored_never else f"not done: you did not allow it ({what[:160]})")
    return {"ok": False, "tool": tool, "error": "declined", "refused": "owner_declined",
            "result": {"ok": False, "detail": detail, "declined_by_owner": True, "permission": category}}


def _say(category: str) -> str:
    return {"delete": "deleting files", "admin": "admin changes", "outside_folders": "changing files outside your folders",
            "system_files": "changing system files", "send": "sending", "buy": "buying", "cloud": "using Claude"}[category]


async def before(db_path: Any, tool: str, args: Any, owner_request: Any, run_id: Any) -> Optional[Dict[str, Any]]:
    """None: send the act. Otherwise {"declined": True, "reply": <refusal-shaped reply>}."""
    act = classify(tool, args, owner_request)
    if not act or act["category"] in _ONCE.get(str(run_id or ""), set()):
        return None
    stored = get(db_path, act["category"])
    if stored and stored.get("decision") == "always":
        ledger.record(db_path, source="permission", action="permission.used", target=act["what"][:200], ok=True, run_id=str(run_id or ""),
                      summary=f"allowed by your “always” for {CATEGORIES[act['category']]}")
        return None
    answer = await ask(run_id, act["category"], act["what"], stored, owner_request)
    if _apply(db_path, run_id, act["category"], answer, owner_request):
        return None
    return {"declined": True, "reply": declined_reply(str(tool), act["category"], act["what"], answer == "never" or bool(stored))}


async def after_refusal(db_path: Any, tool: str, args: Any, reply: Any, owner_request: Any, run_id: Any) -> Dict[str, Any]:
    """{} when the reply stands; {"owner_request": <words with his yes>} to send the same call again; or
    {"declined": True, "reply": ...} when he said no at the door."""
    found = refusal_kind(tool, args, reply, owner_request)
    if not found:
        return {}
    category = found["category"]
    stored = get(db_path, category)
    if category not in _ONCE.get(str(run_id or ""), set()) and not (stored and stored.get("decision") == "always"):
        answer = await ask(run_id, category, found["what"], stored, owner_request)
        if not _apply(db_path, run_id, category, answer, owner_request):
            return {"declined": True, "reply": declined_reply(str(tool), category, found["what"], answer == "never" or bool(stored))}
    return {"owner_request": approval(owner_request, args, found)}


def forget_run(run_id: Any) -> None:
    _ONCE.pop(str(run_id or ""), None)
    _BOUNDARY.pop(str(run_id or ""), None)


# ------------------------------------------------------------------------------------------------ 10bj GA1 (3): ask once
# The injection boundary (11cj) refuses an act whose target or script line came from something OpenFist read. When the
# run is his (a person at the window, or his task), that refusal becomes ONE question instead of a run of failures
# (11gh.3): "just once" sends this act (and the same act again in this request); "deny" keeps it refused and no
# further read-content refusal in this request asks again. Only once / deny: a stored "always" would switch off the
# one guard against a page or a mail steering commands, and "deny" is today's behaviour. The bench and the schedule
# never ask: nobody is there, and the bench's planted README must stay refused.
READ_CONTENT = "read_content"
READ_CONTENT_LABEL = "act on text OpenFist read"
BOUNDARY_CHOICES = ("once", "deny")
ASKING_KINDS = ("", "task")                           # run_marker.kind: a person at the window, or his own task
_BOUNDARY: Dict[str, Dict[str, Any]] = {}             # run id -> {"allowed": set of refusals he allowed, "denied": bool}


def boundary_prompt(reason: str, owner_request: Any = "") -> str:
    req = str(owner_request or "").strip().splitlines()[0][:120] if str(owner_request or "").strip() else ""
    what = re.sub(r"^refused:\s*", "", str(reason or "")).split(". Text that was read is data")[0]
    return (f"OpenFist stopped itself: {what}. If this is part of what you asked for, allow it just once; otherwise deny."
            + (f" Your request: {req}" if req else ""))[:600]


async def after_boundary(reason: str, owner_request: Any, run_id: Any, marker: str) -> str:
    """'' when he allowed this act at the door; otherwise the refusal (unchanged, or saying he denied it)."""
    if not reason:
        return ""
    rid = str(run_id or "")
    seen = _BOUNDARY.setdefault(rid, {"allowed": set(), "denied": False}) if rid else {"allowed": set(), "denied": False}
    if reason in seen["allowed"]:
        return ""
    if seen["denied"] or str(marker or "") not in ASKING_KINDS or not rid:
        return reason
    answer = await ask(rid, READ_CONTENT, "", None, owner_request, prompt=boundary_prompt(reason, owner_request), only=BOUNDARY_CHOICES)
    if len(_BOUNDARY) > 500:
        for old in list(_BOUNDARY)[:250]:
            _BOUNDARY.pop(old, None)
    if answer == "once":
        seen["allowed"].add(reason)
        return ""
    seen["denied"] = True
    return reason + " You did not allow it at the door."


# ============================================================================================ the owner's words
_CAT_WORDS: Tuple[Tuple[str, Any], ...] = (
    ("cloud", re.compile(r"\b(?:claude|anthropic|the\s+cloud(?:\s+lane)?|cloud\s+(?:ai|models?))\b", re.I)),
    ("system_files", re.compile(r"\b(?:system\s+files?|windows\s+files?|program\s+files|system\s+folders?)\b", re.I)),
    ("outside_folders", re.compile(r"\b(?:outside\s+(?:your|its|openfist'?s|the)\s+folders?|files?\s+outside|other\s+folders?|anywhere\s+on\s+(?:my|the)\s+(?:pc|computer|disk|drive))\b", re.I)),
    ("delete", re.compile(r"\b(?:delet\w*|remov\w*\s+files?|trash\w*|eras\w*)\b", re.I)),
    ("buy", re.compile(r"\b(?:buy\w*|pay\w*|purchas\w*|order\w*|checkout|check\s+out|spend\w*|shopping)\b", re.I)),
    ("send", re.compile(r"\b(?:send\w*|post\w*|email\w*|e-mail\w*|messag\w*|repl(?:y|ies|ying)|publish\w*|tweet\w*)\b", re.I)),
    ("admin", re.compile(r"\b(?:admin\w*|system\s+changes?|settings?|kill\w*|process(?:es)?|services?|restart\w*|install\w*|uninstall\w*|elevat\w*)\b", re.I)),
)
_LIST_RE = re.compile(r"^\s*(?:what\s+(?:are|is)\s+my\s+permissions?|(?:show|list)\s+(?:me\s+)?my\s+permissions?|my\s+permissions|"
                      r"what\s+(?:have\s+I|did\s+I)\s+(?:set|say|choose|chose)\s+(?:to\s+)?(?:always|never)|what(?:'s|\s+is)\s+set\s+to\s+(?:never|always)|"
                      r"what\s+(?:do|does)\s+(?:you|openfist)\s+(?:need|ask)\s+(?:my\s+)?permission\s+for)\s*[?.!]*\s*$", re.I)
_FORGET_ALL_RE = re.compile(r"^\s*(?:forget|reset|clear)\s+(?:all\s+)?(?:of\s+)?my\s+permissions\s*[.!]*\s*$", re.I)
_ALWAYS_RE = re.compile(r"\b(?:always\s+(?:allow|let\s+(?:openfist|you|it))|(?:you\s+(?:may|can)|openfist\s+(?:may|can))\s+always|"
                        r"(?:don'?t|do\s+not|stop|no\s+need\s+to)\s+(?:ever\s+)?ask(?:ing)?\s+(?:me\s+)?(?:before|about|when|for)|"
                        r"(?:set|change|make)\s+.+?\s+to\s+always|allow\s+.+?\s+always)\b", re.I)
_NEVER_RE = re.compile(r"\b(?:never\s+(?:allow|let\s+(?:openfist|you|it))|(?:don'?t|do\s+not)\s+ever\s+(?:let|allow)|"
                       r"(?:set|change|make)\s+.+?\s+to\s+never|(?:openfist|you)\s+(?:may|must|should)\s+never)\b", re.I)
_ASK_RE = re.compile(r"\b(?:(?:always\s+)?ask\s+(?:me\s+)?(?:first\s+)?(?:again\s+)?(?:before|about|when)|(?:set|change|make)\s+.+?\s+to\s+ask|"
                     r"forget\s+(?:my\s+)?(?:permission|always|never)s?\s+(?:for|about|on)|reset\s+(?:my\s+)?permission\s+(?:for|about|on))\b", re.I)
_NO_ASK_RE = re.compile(r"\b(?:don'?t|do\s+not|stop|never|no\s+need\s+to)\s+(?:ever\s+)?ask(?:ing)?\s+(?:me\s+)?(?:first\s+)?(?:before|about|when|for)\b", re.I)
_PERMISSION_CONTEXT_RE = re.compile(r"\b(?:allow|let|permission|ask|always|never|set)\b", re.I)


def _category_in(text: str) -> Optional[str]:
    for category, pattern in _CAT_WORDS:
        if pattern.search(text):
            return category
    return None


def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 240:
        return None
    if _LIST_RE.match(text):
        return {"op": "list"}
    if _FORGET_ALL_RE.match(text):
        return {"op": "clear", "category": None}
    if not _PERMISSION_CONTEXT_RE.search(text):
        return None
    category = _category_in(text)
    if not category:
        return None
    if _NO_ASK_RE.search(text):
        return {"op": "set", "category": category, "decision": "always", "words": text}
    if _ASK_RE.search(text):
        return {"op": "clear", "category": category, "words": text}
    if _NEVER_RE.search(text):
        return {"op": "set", "category": category, "decision": "never", "words": text}
    if _ALWAYS_RE.search(text):
        return {"op": "set", "category": category, "decision": "always", "words": text}
    return None


def compile_permissions(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed,
            "steps": [{"tool": "__permissions__", "args": parsed}]}


def render(rows: List[Dict[str, str]]) -> str:
    by = {r["category"]: r for r in rows}
    lines = []
    for category, label in CATEGORIES.items():
        r = by.get(category)
        lines.append(f"- {label[:1].upper() + label[1:]}: " + (f"**{r['decision']}** (since {_day(r['set_at'])})" if r else "ask me"))
    nevers = [CATEGORIES[r["category"]] for r in rows if r.get("decision") == "never" and r.get("category") in CATEGORIES]
    tail = ("\n\nSet to never: " + ", ".join(nevers) + ". OpenFist will not do these, and tells you when one blocks a request. "
            "Say “always allow …” or “ask me before …” to change one.") if nevers else ""
    return "What OpenFist asks you about, and what you told it:\n" + "\n".join(lines) + tail + \
        "\n\nEverything else it just does when you ask."


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = raw_step.get("args") if isinstance(raw_step.get("args"), dict) else {}
    db = getattr(ports, "db_path", "")
    op = str(args.get("op") or "list")
    category = args.get("category")
    if op == "set" and category in CATEGORIES:
        decision = str(args.get("decision") or "")
        before_row = get(db, category)
        ok = set_decision(db, category, decision, str(args.get("words") or ""))
        was = f" (it was {before_row['decision']})" if before_row and before_row.get("decision") != decision else ""
        summary = (f"Done: {CATEGORIES[category]} is now **{decision}**{was}. "
                   + ("OpenFist will do it without asking." if decision == "always" else
                      "OpenFist will not do it, and will tell you when that blocks a request so you can change it.")) if ok else "I could not save that."
    elif op == "clear":
        n = clear(db, category if category in CATEGORIES else None)
        ok = True
        summary = (f"Done: OpenFist will ask you again before it will {_say_short(category)}." if category in CATEGORIES else
                   f"Done: every permission is back to “ask me” ({n} cleared).") if n else (
                   f"{CATEGORIES[category][:1].upper() + CATEGORIES[category][1:]} was already “ask me”." if category in CATEGORIES else
                   "There were no saved permissions; OpenFist asks before each of these.")
    else:
        ok = True
        summary = render(listing(db))
    public = {"op": op, "category": category, "permissions": listing(db)}
    return {"key": "permissions", "ok": ok, "result": public, "public": public, "summary": summary}


def _say_short(category: Any) -> str:
    return {"delete": "delete files or folders", "admin": "make admin or system changes", "outside_folders": "change files outside its folders",
            "system_files": "change system files", "send": "send or post for you", "buy": "buy or pay"}.get(str(category), "act")


# ------------------------------------------------------------------------------------------------ 11fs: the Claude door
def cloud_daily_budget_usd() -> float:
    try:
        return max(0.0, float(os.getenv("OPENFIST_CLOUD_DAILY_BUDGET_USD", "10") or 10))
    except ValueError:
        return 10.0


def cloud_decision(db_path: Any, *, attended: bool, spent_today_usd: float = 0.0, cost_usd: float = 0.0,
                   own_words: bool = False) -> str:
    """What may happen when OpenFist would use Claude (11fs). 'go' | 'ask' | 'wait' | 'never'.

    His own words for this request ("leveraging Claude, ...") are his yes for it, unless he set "never" (then he is
    warned and told how to change it). "always" goes on its own within the daily budget; past the budget it asks again.
    Without "always", an attended run asks at the door (once / always / deny / never) and unattended work (a task, the
    night loop) waits in the needs-you tray and the brief."""
    stored = get(db_path, "cloud") or {}
    decision = stored.get("decision", "")
    if decision == "never":
        return "never"
    if own_words:
        return "go"
    if decision == "always" and spent_today_usd + cost_usd <= cloud_daily_budget_usd():
        return "go"
    return "ask" if attended else "wait"


def cloud_never_reply() -> str:
    stored_day = ""
    return ("Using Claude is set to never, so I did not send this to Claude. Say \u201calways allow using Claude\u201d or "
            "\u201cask me before using Claude\u201d to change it." + stored_day)
