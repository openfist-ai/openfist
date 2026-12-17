"""fleet.py -- 11da: one stack, many machines (PLAN 10ag, built on the owner's go of 2026-10-02).

A fleet is one STACK (the service, the runner, the model, the homeserver -- what start-stack brings up on the
always-on machine) and any number of MEMBERS: machines that run only the host control agent and answer to that
stack. A member is a place the owner's word can reach ("restart the kitchen PC", "tidy the downloads on my
laptop"); the stack is where the thinking, the memory, the ledger and the doors live. The agent is hands, the
stack is the head -- the split that already exists between the stack's own agent and its containers.

  * Discovery is the host agent's (fleet_beacon.py: DNS-SD over mDNS, LAN only, no scan, no cloud rendezvous);
    "which machines do you see" asks the stack's agent to listen for a few seconds.
  * Pairing: `install.py --join <stack>` on the joining machine asks this stack (POST join, outside the login,
    one pending join per name, five minutes); the stack shows a six-character code on its window, tray and phone
    (the same door every other owner question uses); the owner types it on the joining machine, which then hands
    over its own agent API key (POST confirm). The stack keeps the member (name, address, port, key, profile) and
    at once asks the member's agent for a cheap fact to prove it can reach it. A wrong code five times, or five
    minutes, ends the pending join; the key is never minted by the stack, so there is nothing to revoke but the
    member's own key ("forget the machine <name>" drops the row; the member's agent then takes nothing from us).
  * Addressing: the owner names the machine in his word ("... on kitchen", "on kitchen: ...", "kitchen: ...";
    aliases from 11ck do the naming) and the run carries `machine`; at the one chokepoint the call goes to that
    member's agent (the runner is handed the member's address and key for THAT call), the member's profile is
    checked on the stack's side as well as on the member's own, and the ledger line says which machine.
  * Profiles are the agent's existing ones, chosen at pairing: observe_only / desktop_assist / admin_destructive.
    "make kitchen admin" changes the stack's side; the member's own gate changes when the owner re-joins with
    --profile (it is pinned on the member, by design: a member refuses an act above its profile even if the
    stack is wrong).
  * Nothing here names a machine: every name comes from the owner's install, his aliases or his word (11cv).
"""
import json
import re
import secrets
import sqlite3
import sqlite_conn
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse

WORKFLOW = "fleet.manage"
JOIN_TTL = 300.0
MAX_CODE_ATTEMPTS = 5
PROFILES = ("observe_only", "desktop_assist", "admin_destructive")
MEMBER_CACHE_SECONDS = 10.0
REACH_TOOL = "process_list"

# The agent's trust-profile tool sets, mirrored so the stack refuses an act above a member's profile before the
# call leaves (tests/test_fleet.py holds this equal to host_control_main.TRUST_PROFILE_TOOLSETS).
PROFILE_TOOLS: Dict[str, set] = {
    "observe_only": {"gpu_status", "file_search", "file_fetch", "folder_scan", "record_start", "record_status", "record_stop", "screenshot", "screen_capture",
                     "clipboard_read", "active_window_read", "ocr_read", "window_list", "window_wait", "window_bounds", "process_list", "file_read", "folder_list",
                     "browser_extract", "browser_wait", "target_discover", "observe_state", "fleet_browse",
                     "net_probe", "lan_neighbors", "file_tail", "event_log_read", "jobs_list", "gpu_users"},
    "desktop_assist": {"gpu_status", "secret_store", "secret_forget", "secret_status", "cloud_complete", "claude_code_status", "claude_code_install", "claude_code_run", "claude_code_result", "discord_connect", "discord_disconnect", "discord_status", "discord_poll", "discord_reply", "discord_post", "discord_docs", "discord_create_channel", "browser_open", "keyboard_type", "keyboard_hotkey", "mouse_move",
                       "mouse_click", "screenshot", "screen_capture", "app_launch", "app_close", "window_list", "window_focus", "window_wait", "window_bounds", "process_list",
                       "clipboard_read", "clipboard_write", "notification_send", "text_insert", "active_window_read", "file_create", "file_read", "file_update", "file_delete",
                       "folder_list", "folder_create", "file_search", "folder_scan", "file_fetch", "ocr_read", "browser_session_open", "browser_navigate", "browser_wait",
                       "browser_extract", "browser_click", "browser_type", "browser_find_element", "browser_screenshot", "browser_upload", "browser_select_option",
                       "target_discover", "observe_state", "browser_close", "run_script", "stack_control", "ui_tree", "ui_find", "ui_click", "ui_set_value", "ui_wait_change",
                       "screenshot_marks", "browser_accessibility", "browser_attach", "browser_tabs", "browser_download", "editor_new_document", "focused_document", "window_arrange",
                       "browser_owner_view", "browser_owner_input", "browser_session_tabs", "fleet_browse",
                       "net_probe", "lan_neighbors", "file_tail", "event_log_read", "jobs_list", "gpu_users"},
    "browser_operator": {"browser_open", "screenshot", "screen_capture", "clipboard_read", "clipboard_write", "browser_session_open", "browser_navigate", "browser_wait",
                         "browser_extract", "browser_download", "browser_click", "browser_type", "browser_find_element", "browser_screenshot", "browser_upload",
                         "browser_select_option", "target_discover", "observe_state", "browser_close", "ocr_read"},
    "file_crud": {"file_create", "file_read", "file_update", "file_delete", "folder_list", "folder_create", "folder_delete", "file_search", "folder_scan", "file_move",
                  "file_fetch", "clipboard_read", "clipboard_write", "screenshot", "screen_capture", "observe_state", "run_script"},
}
PROFILE_TOOLS["admin_destructive"] = set().union(*PROFILE_TOOLS.values(), {"process_kill", "stack_control", "remote_restart"})
PROFILE_WORDS = {"observe_only": ("observe only", "observe-only", "observe", "watch only", "read only", "read-only"),
                 "desktop_assist": ("assist", "desktop assist", "desktop-assist", "normal"),
                 "admin_destructive": ("admin", "administrator", "admin destructive", "admin-destructive", "full")}

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS fleet_members (name TEXT PRIMARY KEY, address TEXT NOT NULL, port INTEGER NOT NULL, api_key TEXT NOT NULL,
       profile TEXT NOT NULL, agent_version TEXT, os TEXT, joined_at TEXT, last_seen_at TEXT, last_error TEXT)""",
)
_PENDING: Dict[str, Dict[str, Any]] = {}
_CACHE: Dict[str, Any] = {"at": 0.0, "rows": []}

_NAME = r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,62}"
_SEE_RE = re.compile(r"^(?:which|what) (?:machines|computers|pcs|agents) (?:do you see|can you see|are (?:on|in) (?:my|the) (?:network|lan|fleet)|are (?:there|around))\??$|"
                     r"^(?:scan|look|listen) for (?:machines|computers|agents)(?: on (?:my|the) (?:network|lan))?\??$", re.I)
_LIST_RE = re.compile(r"^(?:list|show) (?:my|the) (?:machines|fleet|members)\??$|^(?:who|what) is (?:in|on) (?:my|the) fleet\??$|^(?:my )?fleet status\??$", re.I)
_FORGET_RE = re.compile(r"^(?:forget|remove|unpair|drop) (?:the )?(?:machine|member|pc|computer) (?P<name>" + _NAME + r")[.!]?$|"
                        r"^(?:remove|unpair|drop) (?P<name2>" + _NAME + r") from (?:my|the) fleet[.!]?$", re.I)
_WAKE_RE = re.compile(r"^wake(?: up)? (?:the )?(?:machine |pc |computer )?(?P<name>" + _NAME + r")(?: up)?(?: (?:for me|now|please))?[.!]?$", re.I)
_PROFILE_RE = re.compile(r"^(?:make|set) (?P<name>" + _NAME + r") (?:to )?(?P<prof>observe[ -]only|observe|watch only|read[ -]only|assist|desktop[ -]assist|normal|admin(?:istrator)?(?:[ -]destructive)?|full)[.!]?$|"
                         r"^(?P<name2>" + _NAME + r") is (?P<prof2>observe[ -]only|read[ -]only|assist|desktop[ -]assist|admin(?:istrator)?)[.!]?$", re.I)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=30)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    if "mac" not in {r[1] for r in conn.execute("PRAGMA table_info(fleet_members)")}:
        conn.execute("ALTER TABLE fleet_members ADD COLUMN mac TEXT DEFAULT ''")   # C5 (11fj.28): kept at pairing, for "wake <name>"
    return conn


def new_code() -> str:
    return "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))


def clean_name(name: Any) -> str:
    n = re.sub(r"[^A-Za-z0-9_.\-]", "", str(name or "").strip())[:63]
    return n if n and n[0].isalnum() else ""


def profile_of(word: str) -> str:
    w = str(word or "").strip().lower().replace("_", " ")
    for prof, words in PROFILE_WORDS.items():
        if w in words or w == prof.replace("_", " "):
            return prof
    return ""


# ---------------------------------------------------------------------------------------- members
def members(db_path: Any) -> List[Dict[str, Any]]:
    cols = ("name", "address", "port", "api_key", "profile", "agent_version", "os", "joined_at", "last_seen_at", "last_error", "mac")
    try:
        with _conn(db_path) as conn:
            rows = conn.execute(f"SELECT {', '.join(cols)} FROM fleet_members ORDER BY name").fetchall()
    except sqlite3.Error:
        return []
    return [dict(zip(cols, r)) for r in rows]


def member_names(db_path: Any) -> List[str]:
    """Cached for a few seconds: asked on every request and every tool call."""
    now = time.time()
    if now - float(_CACHE["at"]) > MEMBER_CACHE_SECONDS:
        _CACHE["rows"], _CACHE["at"] = members(db_path), now
    return [str(m["name"]) for m in _CACHE["rows"]]


def member(db_path: Any, name: str) -> Optional[Dict[str, Any]]:
    want = str(name or "").strip().lower()
    for m in members(db_path):
        if str(m["name"]).lower() == want:
            return m
    return None


def public(m: Dict[str, Any]) -> Dict[str, Any]:
    """A member without its key."""
    return {k: v for k, v in (m or {}).items() if k != "api_key"}


def upsert(db_path: Any, name: str, address: str, port: int, api_key: str, profile: str, agent_version: str = "", os_name: str = "") -> Dict[str, Any]:
    with _conn(db_path) as conn:
        conn.execute("INSERT INTO fleet_members(name, address, port, api_key, profile, agent_version, os, joined_at) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
                     "address=excluded.address, port=excluded.port, api_key=excluded.api_key, profile=excluded.profile, agent_version=excluded.agent_version, os=excluded.os, "
                     "joined_at=excluded.joined_at, last_error=NULL", (name, address, int(port), api_key, profile, agent_version, os_name, _now()))
    _CACHE["at"] = 0.0
    return member(db_path, name) or {}


def forget(db_path: Any, name: str) -> bool:
    with _conn(db_path) as conn:
        gone = conn.execute("DELETE FROM fleet_members WHERE lower(name)=lower(?)", (name,)).rowcount
    _CACHE["at"] = 0.0
    return bool(gone)


def set_profile(db_path: Any, name: str, profile: str) -> bool:
    if profile not in PROFILES:
        return False
    with _conn(db_path) as conn:
        n = conn.execute("UPDATE fleet_members SET profile=? WHERE lower(name)=lower(?)", (profile, name)).rowcount
    _CACHE["at"] = 0.0
    return bool(n)


def mark_seen(db_path: Any, name: str, error: str = "") -> None:
    try:
        with _conn(db_path) as conn:
            conn.execute("UPDATE fleet_members SET last_seen_at=?, last_error=? WHERE lower(name)=lower(?)", (_now() if not error else None, error[:200] or None, name))
    except sqlite3.Error:
        pass


def host_for(db_path: Any, name: str) -> Optional[Dict[str, Any]]:
    """What the runner needs for ONE call: {url, api_key, name, profile}; None for an unknown machine."""
    m = member(db_path, name)
    if not m:
        return None
    return {"url": f"http://{m['address']}:{int(m['port'])}", "api_key": str(m["api_key"]), "name": str(m["name"]), "profile": str(m["profile"])}


def profile_refusal(profile: str, tool: str) -> str:
    allowed = PROFILE_TOOLS.get(str(profile or ""), set())
    t = str(tool or "").strip().lower()
    if t in allowed:
        return ""
    return f"'{t}' is above that machine's profile ({profile or 'unknown'}); say \"make <machine> admin\" and re-join it with --profile admin_destructive to allow it"


# ---------------------------------------------------------------------------------------- pairing
def request_join(name: str, address: str, agent_version: str = "", profile: str = "") -> Dict[str, Any]:
    """A machine asks to join: a code the owner reads on the stack's window and types on the joining machine."""
    n = clean_name(name)
    if not n:
        return {"ok": False, "detail": "the machine needs a name (letters, digits, '-', '_', '.')"}
    now = time.time()
    expired = [v["name"] for k, v in _PENDING.items() if now - float(v["at"]) > JOIN_TTL]
    for key in [k for k, v in _PENDING.items() if now - float(v["at"]) > JOIN_TTL]:
        _PENDING.pop(key, None)
    if len(_PENDING) >= 8:
        return {"ok": False, "detail": "too many machines are waiting to join; try again in a few minutes", "expired": expired}
    code = new_code()
    _PENDING[n.lower()] = {"name": n, "code": code, "address": str(address or ""), "at": now, "attempts": 0, "agent_version": str(agent_version or ""), "profile": profile_of(profile) or "observe_only"}
    return {"ok": True, "name": n, "code": code, "expires_in": int(JOIN_TTL), "address": str(address or ""), "expired": expired}


def pending_names() -> List[str]:
    return [v["name"] for v in _PENDING.values()]


def door_prompt(p: Dict[str, Any]) -> str:
    return (f"A machine called {p['name']} at {p['address'] or 'an unknown address'} wants to join your OpenFist stack as {p['profile'].replace('_', ' ')}. "
            f"Its code is {p['code']} -- type it on that machine (the installer is waiting). Abort to refuse. Nothing happens until the code is typed there.")


def confirm_join(db_path: Any, name: str, code: str, address: str, api_key: str, port: int, profile: str, agent_version: str = "", os_name: str = "",
                 macs: Optional[List[str]] = None) -> Dict[str, Any]:
    n = clean_name(name)
    p = _PENDING.get(n.lower())
    if not p:
        return {"ok": False, "detail": "no pending join for that name; run the installer's --join again", "status": 404}
    if time.time() - float(p["at"]) > JOIN_TTL:
        _PENDING.pop(n.lower(), None)
        return {"ok": False, "detail": "that join request expired; run --join again", "status": 410}
    if str(code or "").strip().upper() != p["code"]:
        p["attempts"] += 1
        if p["attempts"] >= MAX_CODE_ATTEMPTS:
            _PENDING.pop(n.lower(), None)
            return {"ok": False, "detail": "wrong code five times; the join request is dropped", "status": 403}
        return {"ok": False, "detail": f"wrong code ({MAX_CODE_ATTEMPTS - p['attempts']} tries left)", "status": 403}
    key = str(api_key or "").strip()
    if len(key) < 16:
        return {"ok": False, "detail": "the member must send its own agent API key (16+ characters)", "status": 400}
    prof = profile_of(profile) or p["profile"]
    if prof not in PROFILES:
        prof = "observe_only"
    try:
        port_n = int(port or 8091)
    except (TypeError, ValueError):
        port_n = 8091
    _PENDING.pop(n.lower(), None)
    m = upsert(db_path, n, str(address or p["address"]), port_n, key, prof, agent_version, os_name)
    if macs:
        set_mac(db_path, n, macs)
        m = member(db_path, n) or m
    return {"ok": True, "member": public(m), "status": 200}


_MAC_OK = re.compile(r"^[0-9a-f]{2}(?::[0-9a-f]{2}){5}$")


def clean_macs(value: Any) -> List[str]:
    items = value if isinstance(value, list) else [value]
    out = []
    for v in items:
        mac = str(v or "").strip().lower().replace("-", ":")
        if _MAC_OK.match(mac) and mac not in out:
            out.append(mac)
    return out[:4]


def set_mac(db_path: Any, name: str, macs: List[str]) -> None:
    with _conn(db_path) as conn:
        conn.execute("UPDATE fleet_members SET mac=? WHERE lower(name)=lower(?)", (",".join(macs), name))
    _CACHE["at"] = 0.0


# ---------------------------------------------------------------------------------------- phrases and addressing
def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 160:
        return None
    if _SEE_RE.match(text):
        return {"action": "see"}
    if _LIST_RE.match(text):
        return {"action": "list"}
    m = _FORGET_RE.match(text)
    if m:
        return {"action": "forget", "name": m.group("name") or m.group("name2")}
    m = _WAKE_RE.match(text)
    if m and m.group("name").lower() not in ("up", "me", "everything", "my", "the"):
        return {"action": "wake", "name": m.group("name")}
    m = _PROFILE_RE.match(text)
    if m:
        prof = profile_of(m.group("prof") or m.group("prof2"))
        if prof:
            return {"action": "profile", "name": m.group("name") or m.group("name2"), "profile": prof}
    return None


def compile_fleet(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    if parsed["action"] == "see" and "fleet_browse" not in host_tools_set:
        parsed = {"action": "unavailable", "tools": ["fleet_browse"]}
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed, "steps": [{"tool": "__fleet__", "args": parsed}]}


def split_request(goal: str, names: List[str]) -> Tuple[str, str]:
    """("the request without the machine words", "<member name>" | ""). Only a known member's name counts; a word
    that merely looks like a machine stays in the request. Forms: "on kitchen: ...", "on kitchen, ...",
    "kitchen: ...", "... on kitchen", "... on the kitchen pc"."""
    text = str(goal or "").strip()
    if not text or not names or parse_request(text):
        return text, ""
    alts = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    m = re.match(r"^(?:on|at|using) (?:the )?(?P<m>" + alts + r")(?: (?:pc|machine|computer|box))?\s*[:,\-]\s*(?P<rest>.+)$", text, re.I | re.S)
    if m:
        return m.group("rest").strip(), _canon(m.group("m"), names)
    m = re.match(r"^(?P<m>" + alts + r")\s*:\s*(?P<rest>.+)$", text, re.I | re.S)
    if m:
        return m.group("rest").strip(), _canon(m.group("m"), names)
    m = re.match(r"^(?P<rest>.+?)[,;]?\s+(?:on|at) (?:the )?(?P<m>" + alts + r")(?: (?:pc|machine|computer|box))?[.!]?$", text, re.I | re.S)
    if m and m.group("rest").strip():
        return m.group("rest").strip(), _canon(m.group("m"), names)
    return text, ""


def _canon(word: str, names: List[str]) -> str:
    w = str(word or "").lower()
    for n in names:
        if n.lower() == w:
            return n
    return str(word or "")


# ---------------------------------------------------------------------------------------- the owner's step
def _out(ok: bool, pub: Dict[str, Any], summary: str) -> Dict[str, Any]:
    return {"key": "fleet", "ok": ok, "result": pub, "public": pub, "summary": summary}


def _inner(result: Any) -> Dict[str, Any]:
    node = result if isinstance(result, dict) else {}
    for _ in range(2):
        nested = node.get("result")
        if isinstance(nested, dict) and any(k in nested for k in ("ok", "stacks", "agents", "detail", "error", "processes")):
            node = nested
        else:
            break
    return node


def status_line(db_path: Any) -> str:
    rows = members(db_path)
    if not rows:
        return "Fleet: this stack alone. On another machine run `install.py --join <this stack's name or address>` to add it; say \"which machines do you see\" to listen for others."
    bits = []
    for m in rows:
        b = f"{m['name']} ({m['address']}:{m['port']}, {str(m['profile']).replace('_', ' ')}"
        if m.get("last_seen_at"):
            b += f", reached {str(m['last_seen_at'])[:16].replace('T', ' ')}"
        if m.get("last_error"):
            b += f", last problem: {m['last_error']}"
        bits.append(b + ")")
    pend = pending_names()
    return f"Fleet: {len(rows)} member(s) -- " + "; ".join(bits) + "." + (f" Waiting to join: {', '.join(pend)}." if pend else "")


async def reach(ports: Any, db_path: Any, name: str) -> Dict[str, Any]:
    """Prove the stack can reach a member: one cheap, read-only fact through the one chokepoint, addressed to it."""
    fn = getattr(ports, "execute_on_machine", None)
    if fn is None:
        return {"ok": False, "detail": "no fleet path on ports"}
    try:
        res = _inner(await fn(name, REACH_TOOL, {}, 20))
    except Exception as exc:  # noqa: BLE001
        mark_seen(db_path, name, str(exc)[:160])
        return {"ok": False, "detail": str(exc)[:160]}
    ok = bool(res.get("ok", False))
    mark_seen(db_path, name, "" if ok else str(res.get("detail") or res.get("error") or "no answer")[:160])
    return {"ok": ok, "detail": "" if ok else str(res.get("detail") or res.get("error") or "no answer")[:160]}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    if not db:
        return _out(False, {}, "No memory database is configured.")
    what = args.get("action")
    if what == "unavailable":
        return _out(False, {"unavailable": args.get("tools")}, "I can't listen for machines from this host: fleet_browse is not available.")
    if what == "see":
        try:
            res = _inner(await ports.execute_tool(tool="fleet_browse", args={"seconds": 3}, timeout_seconds=30))
        except Exception as exc:  # noqa: BLE001
            return _out(False, {}, f"I couldn't listen for machines: {str(exc)[:160]}.")
        if not res.get("ok"):
            return _out(False, {}, f"No ears for the fleet: {res.get('detail') or 'the host could not listen'}. " + status_line(db))
        known = {n.lower() for n in member_names(db)}
        agents = [a for a in (res.get("agents") or []) if isinstance(a, dict)]
        stacks = [s for s in (res.get("stacks") or []) if isinstance(s, dict)]
        mine = res.get("this_machine") or {}
        lines = [f"Heard {len(agents)} agent(s) and {len(stacks)} stack(s) on the LAN in {res.get('listened_seconds', 3)} s."]
        for a in agents:
            nm = str(a.get("name") or a.get("service") or "?")
            tag = "this stack's own agent" if nm.lower() == str(mine.get("name") or "").lower() else ("a member" if nm.lower() in known else "NOT paired -- run install.py --join on it")
            lines.append(f"  {nm} at {', '.join(a.get('addresses') or ['?'])}:{a.get('port') or '?'} ({str(a.get('profile') or '?').replace('_', ' ')}, build {a.get('version') or '?'}) -- {tag}")
        for s in stacks:
            lines.append(f"  stack {s.get('name') or '?'} at {s.get('front') or '?'}")
        if not mine.get("advertising"):
            lines.append(f"  (this stack's agent is not advertising itself: {mine.get('beacon') or 'unknown reason'})")
        lines.append(status_line(db))
        return _out(True, {"agents": [public(a) for a in agents], "stacks": stacks, "members": [m["name"] for m in members(db)]}, "\n".join(lines))
    if what == "list":
        return _out(True, {"members": [public(m) for m in members(db)], "pending": pending_names()}, status_line(db))
    if what == "forget":
        name = str(args.get("name") or "")
        if forget(db, name):
            return _out(True, {"forgotten": name}, f"Forgot the machine {name}: this stack sends it nothing any more. Its agent keeps running on its own; re-join it with install.py --join to pair again.")
        return _out(False, {}, f"No member called {name}. " + status_line(db))
    if what == "wake":                  # C5 (11fj.28): the magic packet from THIS stack's PC, to the MAC kept at pairing
        m = member(db, str(args.get("name") or ""))
        if not m:
            return _out(False, {}, f"No member called {args.get('name')}. " + status_line(db))
        macs = [x for x in str(m.get("mac") or "").split(",") if x]
        if not macs:
            return _out(False, {}, f"I don't know {m['name']}'s network card: it joined before OpenFist kept that. Run install.py --join on it once more and I can wake it.")
        try:
            res = _inner(await ports.execute_tool(tool="wake_on_lan", args={"mac": macs[0]}, timeout_seconds=30))
        except Exception as exc:  # noqa: BLE001
            return _out(False, {}, f"I couldn't send the wake-up to {m['name']}: {str(exc)[:160]}.")
        if not res.get("ok"):
            return _out(False, {}, f"I couldn't send the wake-up to {m['name']}: {res.get('detail') or res.get('error') or 'the host refused'}.")
        return _out(True, {"woke": m["name"]}, f"Sent the wake-up to {m['name']} ({macs[0]}). If it can wake from the network it will be up in a minute or so; "
                    f"\"list my machines\" shows when its agent answers.")
    if what == "profile":
        name, prof = str(args.get("name") or ""), str(args.get("profile") or "")
        if set_profile(db, name, prof):
            return _out(True, {"name": name, "profile": prof},
                        f"{name} is {prof.replace('_', ' ')} on this stack's side now. Its own agent keeps the profile it was joined with until you run install.py --join --profile {prof} on it -- a member refuses an act above its own profile even if the stack is wrong.")
        return _out(False, {}, f"No member called {name}. " + status_line(db))
    return _out(False, {}, "I didn't understand that fleet request.")


def brief_line(db_path: Any) -> str:
    rows = members(db_path)
    if not rows:
        return ""
    bad = [m["name"] for m in rows if m.get("last_error")]
    return f"Fleet: {len(rows)} member(s) -- " + ", ".join(m["name"] for m in rows) + "." + (f" Unreachable last time: {', '.join(bad)}." if bad else "")


# ---------------------------------------------------------------------------------------- the two routes (outside the login)
_ROUTE: Dict[str, Any] = {}


async def api_join(request: Request) -> JSONResponse:
    body = await _json(request)
    # the member says its own LAN address (the one seen here may be a Docker bridge or a front's); the owner reads it on the door
    res = request_join(str(body.get("name") or ""), _stated_address(body) or _ROUTE["address"](request), str(body.get("agent_version") or ""), str(body.get("profile") or ""))
    for stale in res.get("expired") or []:   # a door nobody answered in five minutes closes with the request it was for
        _ROUTE["clear"](f"fleet:{stale}")
    if not res.get("ok"):
        return JSONResponse({"detail": res.get("detail")}, status_code=400)
    p = _PENDING[res["name"].lower()]
    try:
        _ROUTE["open"](f"fleet:{res['name']}", "fleet_join", door_prompt(p), skill="fleet join", machine=res["name"], code=p["code"])
    except Exception:  # pylint: disable=broad-except
        pass
    return JSONResponse({"ok": True, "name": res["name"], "expires_in": res["expires_in"], "detail": "type the code shown on the stack's OpenFist window"})


async def api_confirm(request: Request) -> JSONResponse:
    body = await _json(request)
    name = clean_name(body.get("name"))
    if name and _ROUTE["state"](f"fleet:{name}") == "abort":
        _PENDING.pop(name.lower(), None)
        _ROUTE["clear"](f"fleet:{name}")
        return JSONResponse({"detail": "the owner refused this join"}, status_code=403)
    res = confirm_join(_ROUTE["db"](), name, str(body.get("code") or ""), _stated_address(body) or _ROUTE["address"](request), str(body.get("api_key") or ""),
                       body.get("port") or 8091, str(body.get("profile") or ""), str(body.get("agent_version") or ""), str(body.get("os") or ""),
                       clean_macs(body.get("mac")))
    if not res.get("ok"):
        return JSONResponse({"detail": res.get("detail")}, status_code=int(res.get("status") or 400))
    _ROUTE["clear"](f"fleet:{name}")
    reached = await _ROUTE["reach"](name)
    return JSONResponse({"ok": True, "member": res["member"], "reachable": bool(reached.get("ok")), "reach_detail": reached.get("detail") or ""})


async def api_members(request: Request) -> JSONResponse:
    return JSONResponse({"members": [public(m) for m in members(_ROUTE["db"]())], "pending": pending_names()})


def register_routes(app: Any, db_fn: Callable[[], str], address_fn: Callable[[Any], str], open_pending: Callable[..., Any],
                    pending_state: Callable[[Any], str], clear_pending: Callable[[Any], Any], reach_fn: Callable[[str], Any]) -> None:
    """POST /api/fleet/join {name, agent_version, profile} -> {name, expires_in} and the owner's door opens;
    POST /api/fleet/join/confirm {name, code, api_key, port, profile, agent_version, os} -> {member, reachable};
    GET /api/fleet/members (behind the login)."""
    _ROUTE.update({"db": db_fn, "address": address_fn, "open": open_pending, "state": pending_state, "clear": clear_pending, "reach": reach_fn})
    app.add_api_route("/api/fleet/join", api_join, methods=["POST"])
    app.add_api_route("/api/fleet/join/confirm", api_confirm, methods=["POST"])
    app.add_api_route("/api/fleet/members", api_members, methods=["GET"])
    app.add_api_route("/api/fleet/read", api_read, methods=["POST"])


# 11fq CC1: a fleet member's file, read for the host agent's digest tools (Claude Code asks the agent on this PC; the
# member's address and key live here). Read-only tools only, each checked at the level of the tail it amounts to.
FLEET_READ_TOOLS = {"log_digest": "file_tail", "file_digest": "file_tail", "file_tail": "file_tail"}


async def member_read(host: Dict[str, Any], tool: str, args: Dict[str, Any], post: Optional[Callable[..., Any]] = None) -> Tuple[int, Any]:
    """POST the member's /control with its own key; (status, body)."""
    if post is None:
        async with httpx.AsyncClient(timeout=110.0) as client:
            r = await client.post(host["url"] + "/control", json={"tool": tool, "args": args},
                                  headers={"X-Openfist-Api-Key": host["api_key"], "Content-Type": "application/json"})
            try:
                return r.status_code, r.json()
            except ValueError:
                return r.status_code, {"detail": r.text[:300]}
    return await post(host, tool, args)


async def api_read(request: Request) -> JSONResponse:
    """POST /api/fleet/read {machine, tool, args} -> the member's answer (behind the login; the host agent presents the
    local automation token from loopback)."""
    body = await _json(request)
    tool = str(body.get("tool") or "")
    if tool not in FLEET_READ_TOOLS:
        return JSONResponse({"detail": f"only {', '.join(sorted(FLEET_READ_TOOLS))} are read through the fleet this way"}, status_code=400)
    name = str(body.get("machine") or "").strip()
    host = host_for(_ROUTE["db"](), name)
    if not host:
        return JSONResponse({"detail": f"no fleet member called {name!r}; say \"list my machines\""}, status_code=404)
    refusal = profile_refusal(host["profile"], FLEET_READ_TOOLS[tool])
    if refusal:
        return JSONResponse({"detail": refusal}, status_code=403)
    args = body.get("args") if isinstance(body.get("args"), dict) else {}
    try:
        status, out = await member_read(host, tool, args, _ROUTE.get("member_post"))
    except Exception as exc:  # pylint: disable=broad-except
        mark_seen(_ROUTE["db"](), name, str(exc)[:200])
        return JSONResponse({"detail": f"{name} did not answer: {exc}"[:300]}, status_code=503)
    if status >= 400:
        detail = out.get("detail") if isinstance(out, dict) else out
        return JSONResponse({"detail": detail if isinstance(detail, str) else json.dumps(detail)[:500]}, status_code=status)
    return JSONResponse({"ok": True, "machine": name, "result": out})


def _stated_address(body: Dict[str, Any]) -> str:
    """The joining machine's own address, when it is a plausible one (an IPv4 literal or a host name, no scheme, no path)."""
    a = str(body.get("address") or "").strip()
    return a if a and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.\-]{0,253}", a) else ""


async def _json(request: Any) -> Dict[str, Any]:
    try:
        body = await request.json()
    except Exception:  # pylint: disable=broad-except
        return {}
    return body if isinstance(body, dict) else {}
