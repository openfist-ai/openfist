"""channel.py -- 11cr/11cw: a channel to the owner's phone, with the same doors (roadmap item 6).

OpenClaw's most loved feature is presence: you message it from wherever you are. Its cost was a bot token
in a config file, a chat anyone could reach, and a third party carrying the messages. This is the same
presence the OpenFist way -- and, since 11cw, with nothing leaving the owner's machines: the chat server is
part of the stack (`channel_matrix.py`, a Conduit homeserver that federates with nobody), the phone reaches
it through the same HTTPS front as this page, and the egress log stays empty because there is no outbound
call to log. The owner, 2026-10-01: "I don't want the messages to go to Telegram. I never wanted this. We need a
local solution."

  * "connect my phone" registers OpenFist's bot on the stack's homeserver (with the stack's own
    registration token, which the installer wrote into .env) and tells the owner the three things he does
    once on the phone: the homeserver address (this page's), the registration token, the pairing code;
  * exactly ONE room is the owner's: the first message that carries the pairing code pairs that room;
    every other sender is dropped before a word of theirs becomes a goal (counted, never answered);
  * a message from the paired room is the owner's word: it runs through the SAME entry point the UI uses
    (`run_goal` = the agent API), so the roots, the guards, the injection boundary, the confirm doors and the
    ledger all apply unchanged; the reply goes back without the trace;
  * the doors reach the phone: a waiting confirm / sign-in is forwarded once with "reply yes or no", and the
    owner's yes/no answers it; doors that need typed fields are pointed at the OpenFist window instead;
  * every notification the service sends (notification_send at the one chokepoint) is mirrored to the phone.

Phrases: "connect my phone" / "set up the chat" / "connect matrix", "disconnect my phone", "is my phone
connected", "pause the chat" / "resume the chat". From the phone: anything OpenFist understands; "help".
"""
import asyncio
import functools
import re
import secrets
import sqlite3
import sqlite_conn
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

import channel_matrix
import run_marker   # 10be NA1: each poll in a context of its own

WORKFLOW = "channel.manage"
PROVIDER = channel_matrix.PROVIDER
IDLE_SLEEP = 5.0
ERROR_SLEEP = 30.0
YES_WORDS = {"yes", "y", "ok", "okay", "go", "do it", "continue", "confirm", "approve", "yep", "yeah", "sure"}
NO_WORDS = {"no", "n", "stop", "abort", "cancel", "don't", "dont", "nope"}
FIELD_KINDS = {"remote_restart", "job_questions", "secret"}          # doors that need typed fields: the OpenFist window
_TRACE_CUT_RE = re.compile(r"\n-{3,}\n\*\*Results:.*", re.S)
_DETAILS_RE = re.compile(r"<details>.*?</details>", re.S)
_TAGS_RE = re.compile(r"</?(?:details|summary|b|i|code|pre)>", re.I)

_WHAT = r"(?:my phone|the phone|a phone|matrix|the chat|chat|the channel|a channel|messaging|the messaging)"
_CONNECT_RE = re.compile(r"^(?:please )?(?:connect|set ?up|link|enable|turn on|pair) " + _WHAT + r"(?: to openfist)?[.!]?$", re.I)
_DISCONNECT_RE = re.compile(r"^(?:please )?(?:disconnect|unlink|unpair|remove|forget|disable|turn off) " + _WHAT + r"[.!]?$", re.I)
_STATUS_RE = re.compile(r"^(?:is " + _WHAT + r" (?:connected|linked|paired|on)|(?:phone|chat|channel|matrix) status|am i connected)\??$", re.I)
_PAUSE_RE = re.compile(r"^(?P<verb>pause|mute|resume|unmute) " + _WHAT + r"[.!]?$", re.I)

_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS channel_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS channel_outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, text TEXT NOT NULL, sent_at TEXT)",
)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=30)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    return conn


def state(db_path: Any) -> Dict[str, str]:
    with _conn(db_path) as conn:
        rows = conn.execute("SELECT key, value FROM channel_state").fetchall()
    return {str(k): str(v) for k, v in rows}


def set_state(db_path: Any, **values: Any) -> None:
    with _conn(db_path) as conn:
        for k, v in values.items():
            if v is None:
                conn.execute("DELETE FROM channel_state WHERE key=?", (k,))
            else:
                conn.execute("INSERT OR REPLACE INTO channel_state(key, value) VALUES(?,?)", (k, str(v)))


def clear_state(db_path: Any) -> None:
    with _conn(db_path) as conn:
        conn.execute("DELETE FROM channel_state")
        conn.execute("DELETE FROM channel_outbox WHERE sent_at IS NULL")


def connected(db_path: Any) -> bool:
    try:
        return bool(state(db_path).get("connected_at"))
    except sqlite3.Error:
        return False


def paired(db_path: Any) -> bool:
    try:
        return bool(state(db_path).get("chat_id"))
    except sqlite3.Error:
        return False


# ---------------------------------------------------------------------------------------- phrases
def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 120:
        return None
    if _CONNECT_RE.match(text):
        return {"action": "connect"}
    if _DISCONNECT_RE.match(text):
        return {"action": "disconnect"}
    if _STATUS_RE.match(text):
        return {"action": "status"}
    m = _PAUSE_RE.match(text)
    if m:
        return {"action": "pause", "paused": m.group("verb").lower() in ("pause", "mute")}
    return None


def compile_channel(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed,
            "steps": [{"tool": "__channel__", "args": parsed}]}


def _out(ok: bool, public: Dict[str, Any], summary: str) -> Dict[str, Any]:
    return {"key": "channel", "ok": ok, "result": public, "public": public, "summary": summary}


def new_code() -> str:
    return "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))


def provider_for(ports: Any) -> Any:
    """The provider: a test hands one in on ports; the service uses the stack's homeserver."""
    return getattr(ports, "channel_provider", None) or channel_matrix.Provider()


def _no_front() -> str:
    return ""


FRONT_URL = _no_front        # the service sets this to its own HTTPS front (tls_info) at start-up


def front_url(ports: Any) -> str:
    """The address the phone types in: the one on ports (tests), else the service's front, else nothing."""
    try:
        return str(getattr(ports, "front_url", "") or FRONT_URL() or "")
    except Exception:  # pylint: disable=broad-except
        return ""


def _connect(ports: Any, db: str) -> Dict[str, Any]:
    st = state(db)
    prov = provider_for(ports)
    front = front_url(ports)
    if st.get("connected_at") and st.get("chat_id"):
        return _out(True, {"connected": True, "bot": st.get("bot"), "paired": True},
                    f"Your phone is already connected and paired with {st.get('chat_name') or 'your chat'} through {st.get('bot')}. Say \"disconnect my phone\" to start over.")
    res = prov.connect(st)
    if not res.get("ok"):
        return _out(False, {"connected": False}, f"Not connected: {res.get('detail') or 'the chat server did not answer'}.")
    code = st.get("pairing_code") if st.get("connected_at") else new_code()
    set_state(db, provider=PROVIDER, bot=str(res.get("bot") or ""), access_token=str(res.get("access_token") or ""), device_id=str(res.get("device_id") or ""),
              bot_password=str(res.get("bot_password") or ""), server_name=str(res.get("server_name") or ""), pairing_code=code,
              connected_at=st.get("connected_at") or _now(), offset=st.get("offset") or "", paused="", chat_id=None, chat_name=None, ignored=0)
    text = channel_matrix.connect_instructions(front, channel_matrix.registration_token(), str(res.get("bot") or ""), code)
    return _out(True, {"connected": True, "bot": str(res.get("bot") or ""), "paired": False}, text)


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    if not db:
        return _out(False, {}, "No memory database is configured.")
    what = args.get("action")
    if what == "connect":
        return await asyncio.to_thread(_connect, ports, db)
    if what == "disconnect":
        res = await asyncio.to_thread(provider_for(ports).forget, state(db))
        clear_state(db)
        return _out(True, {"connected": False, "forgotten": bool(res.get("forgotten"))}, "Your phone is disconnected: the bot is logged out and nothing is read or sent any more. The chat server keeps running inside the stack.")
    if what == "pause":
        if not connected(db):
            return _out(False, {"connected": False}, "Your phone is not connected. Say \"connect my phone\" to set it up.")
        set_state(db, paused="1" if args.get("paused") else "")
        return _out(True, {"paused": bool(args.get("paused"))}, "The chat is paused: nothing is read or sent until you say \"resume the chat\"." if args.get("paused") else "The chat is back on.")
    if what == "status":
        return _out(True, {"connected": connected(db), "paired": paired(db)}, status_line(db))
    return _out(False, {}, "I didn't understand that channel request.")


def status_line(db: Any) -> str:
    try:
        st = state(db)
    except sqlite3.Error:
        st = {}
    if not st.get("connected_at"):
        return "Phone: not connected. Say \"connect my phone\" to talk to me from your phone through your own chat server."
    bits = [f"Phone: connected through {st.get('bot')} on your own chat server"]
    bits.append(f"paired with {st.get('chat_name') or 'your chat'}" if st.get("chat_id") else f"NOT paired yet (send {st.get('bot')} the code {st.get('pairing_code')})")
    if st.get("paused"):
        bits.append("paused")
    if st.get("messages_in"):
        bits.append(f"{st.get('messages_in')} message(s) in, {st.get('messages_out') or 0} out")
    if int(st.get("ignored") or 0):
        bits.append(f"{st.get('ignored')} from other senders ignored")
    if st.get("last_error"):
        bits.append(f"last problem: {st.get('last_error')}")
    return "; ".join(bits) + "."


# ---------------------------------------------------------------------------------- the outbox
def enqueue(db_path: Any, text: str) -> int:
    """notification_send at the chokepoint mirrors here; the loop sends it to the paired room."""
    if not connected(db_path) or not str(text or "").strip():
        return 0
    with _conn(db_path) as conn:
        cur = conn.execute("INSERT INTO channel_outbox(at, text) VALUES(?,?)", (_now(), str(text).strip()[:3900]))
        return int(cur.lastrowid)


def _pending_outbox(db_path: Any) -> List[Dict[str, Any]]:
    with _conn(db_path) as conn:
        rows = conn.execute("SELECT id, text FROM channel_outbox WHERE sent_at IS NULL ORDER BY id LIMIT 10").fetchall()
    return [{"id": r[0], "text": r[1]} for r in rows]


def _mark_sent(db_path: Any, ids: List[int]) -> None:
    with _conn(db_path) as conn:
        conn.executemany("UPDATE channel_outbox SET sent_at=? WHERE id=?", [(_now(), i) for i in ids])


# ---------------------------------------------------------------------------------- the reply
def render_reply(final_response: Any) -> str:
    """The answer the UI shows, without the criteria block and the collapsed trace: a phone screen."""
    text = str(final_response or "").strip()
    text = _TRACE_CUT_RE.sub("", text)
    text = _DETAILS_RE.sub("", text)
    text = _TAGS_RE.sub("", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text or "Done."


PERMISSION_WORDS = {"once": "once", "just once": "once", "only once": "once", "this once": "once", "always": "always", "always allow": "always",
                    "deny": "deny", "not now": "deny", "never": "never", "keep it never": "never", "keep never": "never"}


def permission_choice(low: str, entry: Dict[str, Any]) -> str:
    """11fa: the phone's answer to a permission door, or '' when the message is not one."""
    if str(entry.get("kind") or "") != "permission":
        return ""
    choices = [str(c) for c in (entry.get("choices") or ("once", "always", "deny", "never"))]
    word = PERMISSION_WORDS.get(low) or ("once" if low in YES_WORDS else "deny" if low in NO_WORDS else "")
    if word == "deny" and "deny" not in choices:
        word = "never"                             # a never's door: no = keep it never
    return word if word in choices else ""


def _door_text(entry: Dict[str, Any]) -> str:
    kind = str(entry.get("kind") or "")
    prompt = str(entry.get("prompt") or "").strip()
    if kind in FIELD_KINDS:
        return f"OpenFist needs you in the OpenFist window ({kind.replace('_', ' ')}): {prompt[:300]}"
    if kind == "permission":                       # 11fa: the four answers, from the phone too
        return f"OpenFist is asking: {prompt[:600]}\nReply " + ", ".join(str(c) for c in (entry.get("choices") or ("once", "always", "deny", "never"))) + "."
    return f"OpenFist is asking: {prompt[:600]}\nReply yes or no."


# ---------------------------------------------------------------------------------- the loop
class Loop:
    """One long-poll loop on the service's event loop. Owner messages become runs (in the background, so the
    loop keeps listening for the owner's yes/no while a run waits on a door); everything else is dropped."""

    def __init__(self, db_path: str, ports: Any, run_goal: Callable[[str], Awaitable[Dict[str, Any]]],
                 waiting_inputs: Callable[[], List[Dict[str, Any]]], answer_pending: Callable[[str, str], bool]) -> None:
        self.db, self.ports, self.run_goal = db_path, ports, run_goal
        self.waiting_inputs, self.answer_pending = waiting_inputs, answer_pending
        self.provider = provider_for(ports)
        self.runs: List[asyncio.Task] = []
        self.forwarded: set = set()
        self.polls = 0

    async def _send(self, chat_id: str, text: str) -> bool:
        st = state(self.db)
        res = await asyncio.to_thread(self.provider.send, st, str(chat_id), text)
        if res.get("ok"):
            set_state(self.db, messages_out=int(st.get("messages_out") or 0) + 1, last_error=None)
            return True
        set_state(self.db, last_error=str(res.get("detail") or "send failed")[:160])
        return False

    async def _finish_run(self, chat_id: str, task: asyncio.Task) -> None:
        try:
            result = task.result()
            reply = render_reply((result or {}).get("final_response") if isinstance(result, dict) else result)
        except Exception as exc:  # noqa: BLE001
            reply = f"That didn't go through: {str(exc)[:300]}"
        await self._send(chat_id, reply)

    async def _handle_owner(self, st: Dict[str, str], msg: Dict[str, Any]) -> None:
        chat_id = str(st["chat_id"])
        text = str(msg.get("text") or "").strip()
        low = text.lower().strip(" .!")
        set_state(self.db, messages_in=int(st.get("messages_in") or 0) + 1, last_message_at=_now())
        if low in ("/start", "help", "/help", "?"):
            await self._send(chat_id, "You're paired. Message me anything you would type in the OpenFist window -- \"brief me\", \"what needs me\", "
                                      "\"tidy my downloads\", \"restart <a machine you named>\". When I ask before acting, reply yes or no. \"pause the chat\" from the window stops this.")
            return
        waiting = [e for e in self.waiting_inputs() if str(e.get("kind") or "") not in FIELD_KINDS]
        choice = permission_choice(low, waiting[-1]) if waiting else ""
        if choice:                                 # 11fa: once / always / deny / never (yes = once, no = deny)
            ok = self.answer_pending(str(waiting[-1].get("run_id")), choice)
            await self._send(chat_id, (f"OK: {choice}." if ok else "That question was already answered."))
            return
        if waiting and (low in YES_WORDS or low in NO_WORDS):
            entry = waiting[-1]
            ok = self.answer_pending(str(entry.get("run_id")), "continue" if low in YES_WORDS else "abort")
            await self._send(chat_id, ("Going ahead." if low in YES_WORDS else "Stopped.") if ok else "That question was already answered.")
            return
        task = asyncio.ensure_future(self.run_goal(text))
        task.add_done_callback(functools.partial(self._on_done, chat_id))
        self.runs.append(task)

    def _on_done(self, chat_id: str, task: asyncio.Task) -> None:
        asyncio.ensure_future(self._finish_run(chat_id, task))
        if task in self.runs:
            self.runs.remove(task)

    async def _forward_doors(self, chat_id: str) -> None:
        for entry in self.waiting_inputs():
            key = str(entry.get("run_id") or "") + ":" + str(entry.get("asked_at") or "")
            if key in self.forwarded:
                continue
            self.forwarded.add(key)
            await self._send(chat_id, _door_text(entry))
        if len(self.forwarded) > 500:
            self.forwarded = set(list(self.forwarded)[-200:])

    async def _drain_outbox(self, chat_id: str) -> None:
        sent: List[int] = []
        for item in _pending_outbox(self.db):
            if await self._send(chat_id, str(item["text"])):
                sent.append(int(item["id"]))
        if sent:
            _mark_sent(self.db, sent)

    async def tick(self) -> int:
        """One poll: returns the number of messages taken from the owner. Safe to call from tests."""
        st = state(self.db)
        if not st.get("connected_at") or st.get("paused"):
            return 0
        chat_id = str(st.get("chat_id") or "")
        if chat_id:
            await self._drain_outbox(chat_id)
            await self._forward_doors(chat_id)
        res = await asyncio.to_thread(self.provider.poll, st)
        self.polls += 1
        if not res.get("ok"):
            set_state(self.db, last_error=str(res.get("detail") or "poll failed")[:160])
            raise RuntimeError(str(res.get("detail") or "poll failed"))
        msgs = res.get("messages") if isinstance(res.get("messages"), list) else []
        set_state(self.db, offset=str(res.get("next_offset") or st.get("offset") or ""), last_poll_at=_now(), last_error=None)
        taken = 0
        for msg in msgs:
            if not isinstance(msg, dict):
                continue
            st = state(self.db)
            text = str(msg.get("text") or "").strip()
            if not st.get("chat_id"):
                if text and text.upper() == str(st.get("pairing_code") or "").upper():
                    name = str(msg.get("from_name") or msg.get("from_username") or msg.get("chat_id"))
                    set_state(self.db, chat_id=str(msg.get("chat_id") or ""), chat_name=name, paired_at=_now())
                    await self._send(str(msg.get("chat_id") or ""), f"Paired with {name}. This chat is now the only one I answer. Say \"help\" for what I can do.")
                    taken += 1
                else:
                    set_state(self.db, ignored=int(st.get("ignored") or 0) + 1)
                continue
            if str(msg.get("chat_id") or "") != str(st["chat_id"]):
                set_state(self.db, ignored=int(st.get("ignored") or 0) + 1)
                continue
            await self._handle_owner(st, msg)
            taken += 1
        return taken


async def run_forever(db_path: str, ports_factory: Callable[..., Any], stop: asyncio.Event, run_goal: Callable[[str], Awaitable[Dict[str, Any]]],
                      waiting_inputs: Callable[[], List[Dict[str, Any]]], answer_pending: Callable[[str, str], bool]) -> None:
    """The service's channel loop, started at boot next to the scheduler. Idle (not connected / paused) it wakes
    every few seconds; connected it long-polls back to back; an error backs off half a minute."""
    loop = Loop(db_path, ports_factory(60), run_goal, waiting_inputs, answer_pending)
    while not stop.is_set():
        try:
            if not connected(db_path) or state(db_path).get("paused"):
                await asyncio.wait_for(stop.wait(), timeout=IDLE_SLEEP)
                continue
            await run_marker.apart(loop.tick())   # 10be NA1: each poll in a context of its own
        except asyncio.TimeoutError:
            continue
        except asyncio.CancelledError:
            raise
        except Exception:  # pylint: disable=broad-except
            try:
                await asyncio.wait_for(stop.wait(), timeout=ERROR_SLEEP)
            except asyncio.TimeoutError:
                continue
