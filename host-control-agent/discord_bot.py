"""discord_bot.py -- 11fm: the OpenFist community Discord. The bot's hands, and the only code that holds its token.

The owner, 2026-12-04: an AI-focused OpenFist Discord "to meet people and get more involved", with a bot he set up in
Discord's developer portal. A community bot, never a door into the owner's machines:

  * the token is typed once into the OpenFist window's secret dialog, checked with Discord, and kept in the OS
    credential store (Windows Credential Manager / macOS Keychain) under `OpenFist/discord-bot`. Never a file, never
    logged, never echoed; an error's text is scrubbed of anything token-shaped before it leaves this module;
  * this module is the only Discord client: discord.com (REST) and gateway.discord.gg (the gateway). Nothing else;
  * what members say is queued as questions and nothing more. The service answers them from OpenFist's public docs
    with no tools (community_discord.py); this module only receives, queues and posts text;
  * no privileged intents: the bot sees a server message only when it is @mentioned, or a `/ask` command. It never
    reads a channel's conversation;
  * every post goes out with mentions switched off, so a reply can never ping @everyone or anyone else.

Tools (owner lane, never a planner's):
  discord_connect    {secret}           check the token with Discord, store it, register /ask, start the gateway
  discord_disconnect {}                 stop, forget the token
  discord_status     {}                 stored / connected / bot name / servers / waiting questions / last problem
  discord_poll       {}                 the questions that arrived since the last poll (taken once)
  discord_reply      {event_id, text}   answer one question (a reply to the message, or the /ask's own answer)
  discord_post       {channel, text}    the owner's own post to a channel by name ("announcements")
  discord_docs       {}                 the public docs this install ships, for the answers
  discord_create_channel {name, roles?, server?}
                                        the owner's "create an announcements channel for the member role": a text
                                        (or, in a Community server, announcement) channel; with roles named, only
                                        those roles (and the bot) can see it. Needs the bot's Manage Channels.
"""
import asyncio
import collections
import json
import logging
import platform
import random
import re
import threading
import time
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

import httpx

import cloud_keys

LOG = logging.getLogger("openfist.discord")

TARGET = "OpenFist/discord-bot"
API = "https://discord.com/api/v10"
GATEWAY_URL = "wss://gateway.discord.gg/?v=10&encoding=json"
HOSTS = ("discord.com", "gateway.discord.gg")
TOOLS = ("discord_connect", "discord_disconnect", "discord_status", "discord_poll", "discord_reply", "discord_post", "discord_docs",
         "discord_create_channel")
INTENTS = (1 << 0) | (1 << 9) | (1 << 12)   # GUILDS, GUILD_MESSAGES, DIRECT_MESSAGES -- never MESSAGE_CONTENT (1 << 15)
MANAGE_CHANNELS, VIEW_CHANNEL, SEND_MESSAGES, EMBED_LINKS, READ_HISTORY = 1 << 4, 1 << 10, 1 << 11, 1 << 14, 1 << 16
# View Channels, Send Messages, Embed Links, Read Message History, Send Messages in Threads, and (11fm.3, the owner's
# "create an announcements channel") Manage Channels. Not Administrator, not Manage Roles.
INVITE_PERMISSIONS = VIEW_CHANNEL | SEND_MESSAGES | EMBED_LINKS | READ_HISTORY | (1 << 38) | MANAGE_CHANNELS
MAX_QUEUE = 50
MAX_TEXT = 1900                 # Discord's limit is 2000 characters
MAX_QUESTION = 1000
FATAL_CLOSE_CODES = {4004, 4010, 4011, 4012, 4013, 4014}   # bad token, bad shard, bad intents: retrying cannot help
DOC_FILES = ("README.md", "docs/CAPABILITIES.md", "HISTORY.md", "CONTRIBUTING.md", "SECURITY.md")
NO_MENTIONS = {"parse": []}
ASK_COMMAND = {
    "name": "ask",
    "type": 1,
    "description": "Ask OpenFist a question about OpenFist",
    "options": [{"type": 3, "name": "question", "description": "Your question", "required": True, "max_length": MAX_QUESTION}],
}

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{18,}\.[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{20,}$")
_TOKEN_IN_TEXT_RE = re.compile(r"[A-Za-z0-9_\-]{18,}\.[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{20,}")
_MENTION_RE = re.compile(r"<@!?\d+>|<@&\d+>")


class DiscordError(Exception):
    """Something Discord or the credential store said. Its text never carries the token."""

    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(sanitize(message))
        self.status = status


def sanitize(text: Any) -> str:
    return _TOKEN_IN_TEXT_RE.sub("<token>", str(text or ""))


def looks_like_token(secret: str) -> bool:
    return bool(_TOKEN_RE.match(str(secret or "").strip()))


def invite_url(application_id: str) -> str:
    return (f"https://discord.com/oauth2/authorize?client_id={application_id}"
            f"&scope=bot%20applications.commands&permissions={INVITE_PERMISSIONS}")


def clean_text(text: Any, limit: int = MAX_TEXT) -> str:
    """What may be posted: plain text, cut to Discord's size. Mentions are also switched off on every post."""
    out = sanitize(text).replace("@everyone", "@​everyone").replace("@here", "@​here").strip()
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "…"


# ------------------------------------------------------------------------------------------ the token
def store_token(token: str) -> None:
    cloud_keys.store_at(TARGET, token, "OpenFist community Discord bot token (11fm)")


def read_token() -> Optional[str]:
    try:
        return cloud_keys.read_at(TARGET)
    except cloud_keys.CloudError as exc:
        raise DiscordError(str(exc), 500) from None


def forget_token() -> bool:
    try:
        return cloud_keys.forget_at(TARGET)
    except cloud_keys.CloudError as exc:
        raise DiscordError(str(exc), 500) from None


# ------------------------------------------------------------------------------------------ REST
def _rest(method: str, path: str, token: str, body: Any = None, timeout: float = 20.0) -> httpx.Response:
    headers = {"Authorization": f"Bot {token}", "User-Agent": "DiscordBot (https://github.com/openfist-ai/openfist, 1.0)"}
    for attempt in (1, 2):
        try:
            resp = httpx.request(method, API + path, headers=headers, json=body, timeout=timeout)
        except httpx.HTTPError as exc:
            raise DiscordError(f"could not reach Discord: {exc}", 502) from None
        if resp.status_code == 429 and attempt == 1:   # rate limited: wait what Discord says, once
            try:
                wait = float((resp.json() or {}).get("retry_after") or 1.0)
            except ValueError:
                wait = 1.0
            time.sleep(min(max(wait, 0.2), 10.0))
            continue
        return resp
    return resp


def _error_text(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        return f"{resp.status_code} {data.get('message') or data}"[:200]
    except ValueError:
        return f"{resp.status_code} {resp.text[:160]}"


def check_token(token: str) -> Dict[str, str]:
    """The bot's own user and application: proves the token works and gives the invite link."""
    me = _rest("GET", "/users/@me", token)
    if me.status_code in (401, 403):
        raise DiscordError("Discord rejected that token. Copy it again from the developer portal (Bot > Reset Token).", 401)
    if me.status_code >= 400:
        raise DiscordError(f"Discord said: {_error_text(me)}", 502)
    user = me.json() if me.content else {}
    if not user.get("bot"):
        raise DiscordError("that token is not a bot's token", 400)
    app = _rest("GET", "/oauth2/applications/@me", token)
    app_id = str((app.json() or {}).get("id") or "") if app.status_code < 400 and app.content else str(user.get("id") or "")
    return {"bot": str(user.get("username") or "OpenFist"), "bot_id": str(user.get("id") or ""), "application_id": app_id}


def register_ask(token: str, application_id: str) -> bool:
    resp = _rest("PUT", f"/applications/{application_id}/commands", token, body=[ASK_COMMAND])
    return resp.status_code < 400


# ------------------------------------------------------------------------------------------ the bot
class Bot:
    """One gateway connection in its own thread. Receives questions; the service answers them through the tools."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.events: Deque[Dict[str, Any]] = collections.deque(maxlen=MAX_QUEUE)
        self.routes: Dict[str, Dict[str, Any]] = {}
        self.guilds: Dict[str, Dict[str, Any]] = {}
        self.thread: Optional[threading.Thread] = None
        self.stop_evt = threading.Event()
        self.seq: Optional[int] = None
        self.state: Dict[str, Any] = {"running": False, "connected": False, "bot": "", "bot_id": "", "application_id": "",
                                      "last_error": "", "fatal": False, "received": 0, "answered": 0, "dropped": 0}

    # ---- life
    def start(self, token: Optional[str] = None) -> bool:
        if self.thread is not None and self.thread.is_alive():
            return True
        token = token or read_token()
        if not token:
            return False
        self.stop_evt.clear()
        self.state.update(running=True, fatal=False, last_error="")
        self.thread = threading.Thread(target=self._thread_main, args=(token,), name="discord-gateway", daemon=True)
        self.thread.start()
        return True

    def stop(self, wait: float = 5.0) -> None:
        self.stop_evt.set()
        thread, self.thread = self.thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=wait)
        with self.lock:
            self.events.clear()
            self.routes.clear()
        self.state.update(running=False, connected=False)

    def _thread_main(self, token: str) -> None:
        try:
            asyncio.run(self._gateway(token))
        except Exception as exc:  # noqa: BLE001
            self.state.update(last_error=sanitize(exc)[:200])
            LOG.error("discord gateway stopped: %s", sanitize(exc))
        finally:
            self.state.update(running=False, connected=False)
            token = ""

    async def _gateway(self, token: str) -> None:
        import websockets  # pylint: disable=import-outside-toplevel  (installed with the agent's requirements)
        backoff = 2.0
        while not self.stop_evt.is_set():
            try:
                async with websockets.connect(GATEWAY_URL, max_size=1 << 23, open_timeout=20, close_timeout=5) as ws:
                    hello = json.loads(await ws.recv())
                    interval = float((hello.get("d") or {}).get("heartbeat_interval") or 41250) / 1000.0
                    await ws.send(json.dumps({"op": 2, "d": {"token": token, "intents": INTENTS,
                                                             "properties": {"os": platform.system().lower(), "browser": "openfist", "device": "openfist"}}}))
                    beat = asyncio.ensure_future(self._heartbeat(ws, interval))
                    watch = asyncio.ensure_future(self._watch_stop(ws))
                    try:
                        async for raw in ws:
                            msg = json.loads(raw)
                            if msg.get("s") is not None:
                                self.seq = msg["s"]
                            op = msg.get("op")
                            if op == 0:
                                await asyncio.get_event_loop().run_in_executor(None, self.dispatch, str(msg.get("t") or ""), msg.get("d") or {}, token)
                            elif op == 1:
                                await ws.send(json.dumps({"op": 1, "d": self.seq}))
                            elif op in (7, 9):   # Discord asks for a reconnect / the session is invalid
                                break
                    finally:
                        beat.cancel()
                        watch.cancel()
                backoff = 2.0
            except Exception as exc:  # noqa: BLE001
                code = getattr(exc, "code", None) or getattr(getattr(exc, "rcvd", None), "code", None)
                self.state.update(connected=False, last_error=sanitize(exc)[:200])
                if code in FATAL_CLOSE_CODES:
                    self.state.update(fatal=True, last_error=f"Discord closed the connection ({code}): the token or the bot's settings are wrong; say \"connect discord\" again")
                    LOG.error("discord: %s", self.state["last_error"])
                    return
                LOG.warning("discord gateway dropped: %s (retrying in %.0f s)", sanitize(exc), backoff)
            self.state["connected"] = False
            if self.stop_evt.wait(backoff + random.random()):
                return
            backoff = min(backoff * 2, 60.0)

    async def _heartbeat(self, ws: Any, interval: float) -> None:
        await asyncio.sleep(interval * random.random())
        while True:
            await ws.send(json.dumps({"op": 1, "d": self.seq}))
            await asyncio.sleep(interval)

    async def _watch_stop(self, ws: Any) -> None:
        while not self.stop_evt.is_set():
            await asyncio.sleep(0.5)
        await ws.close()

    # ---- what arrives
    def dispatch(self, kind: str, data: Dict[str, Any], token: str) -> None:
        if kind == "READY":
            user = data.get("user") or {}
            self.state.update(connected=True, bot=str(user.get("username") or self.state.get("bot") or ""), bot_id=str(user.get("id") or ""),
                              application_id=str((data.get("application") or {}).get("id") or self.state.get("application_id") or ""), last_error="")
            LOG.info("discord: connected as %s", self.state["bot"])
        elif kind == "GUILD_CREATE":
            channels = [{"id": str(c.get("id")), "name": str(c.get("name") or ""), "type": int(c.get("type") or 0)} for c in data.get("channels") or []]
            roles = [{"id": str(r.get("id")), "name": str(r.get("name") or "")} for r in data.get("roles") or []]
            with self.lock:
                self.guilds[str(data.get("id"))] = {"name": str(data.get("name") or ""), "channels": channels, "roles": roles,
                                                    "features": [str(f) for f in data.get("features") or []]}
        elif kind == "GUILD_DELETE":
            with self.lock:
                self.guilds.pop(str(data.get("id")), None)
        elif kind == "MESSAGE_CREATE":
            self._on_message(data)
        elif kind == "INTERACTION_CREATE":
            self._on_interaction(data, token)

    def _queue(self, event: Dict[str, Any], route: Dict[str, Any]) -> None:
        with self.lock:
            if len(self.events) == self.events.maxlen:
                gone = self.events.popleft()
                self.routes.pop(gone["id"], None)
                self.state["dropped"] += 1
            self.events.append(event)
            self.routes[event["id"]] = route
            self.state["received"] += 1

    def _on_message(self, data: Dict[str, Any]) -> None:
        author = data.get("author") or {}
        if author.get("bot") or not data.get("guild_id"):
            return   # other bots, and DMs: questions are asked in the server
        bot_id = self.state.get("bot_id")
        if not bot_id or bot_id not in {str(m.get("id")) for m in data.get("mentions") or []}:
            return
        text = _MENTION_RE.sub(" ", str(data.get("content") or "")).strip()[:MAX_QUESTION]
        if not text:
            return
        mid = str(data.get("id"))
        self._queue({"id": mid, "kind": "mention", "user": str(author.get("username") or ""), "user_id": str(author.get("id") or ""),
                     "guild_id": str(data.get("guild_id") or ""), "channel_id": str(data.get("channel_id") or ""), "text": text, "at": time.time()},
                    {"type": "message", "channel_id": str(data.get("channel_id")), "message_id": mid})

    def _on_interaction(self, data: Dict[str, Any], token: str) -> None:
        cmd = data.get("data") or {}
        if int(data.get("type") or 0) != 2 or cmd.get("name") != "ask":
            return
        iid, itoken = str(data.get("id")), str(data.get("token") or "")
        if not data.get("guild_id"):
            _rest("POST", f"/interactions/{iid}/{itoken}/callback", token,
                  body={"type": 4, "data": {"content": "Ask in the OpenFist server, please.", "flags": 64, "allowed_mentions": NO_MENTIONS}})
            return
        question = ""
        for opt in cmd.get("options") or []:
            if opt.get("name") == "question":
                question = str(opt.get("value") or "").strip()[:MAX_QUESTION]
        user = (data.get("member") or {}).get("user") or data.get("user") or {}
        # Discord wants an answer within 3 seconds: say "thinking", answer within 15 minutes.
        _rest("POST", f"/interactions/{iid}/{itoken}/callback", token, body={"type": 5})
        if not question:
            return
        self._queue({"id": iid, "kind": "ask", "user": str(user.get("username") or ""), "user_id": str(user.get("id") or ""),
                     "guild_id": str(data.get("guild_id") or ""), "channel_id": str(data.get("channel_id") or ""), "text": question, "at": time.time()},
                    {"type": "interaction", "application_id": str(data.get("application_id") or self.state.get("application_id") or ""), "token": itoken})

    # ---- what the tools do
    def take_events(self) -> List[Dict[str, Any]]:
        with self.lock:
            out = list(self.events)
            self.events.clear()
        return out

    def reply(self, token: str, event_id: str, text: str) -> Dict[str, Any]:
        with self.lock:
            route = self.routes.pop(str(event_id), None)
        if route is None:
            raise DiscordError(f"no question {event_id} is waiting for an answer", 404)
        body = {"content": clean_text(text), "allowed_mentions": NO_MENTIONS}
        if route["type"] == "message":
            body["message_reference"] = {"message_id": route["message_id"], "fail_if_not_exists": False}
            resp = _rest("POST", f"/channels/{route['channel_id']}/messages", token, body=body)
        else:
            resp = _rest("PATCH", f"/webhooks/{route['application_id']}/{route['token']}/messages/@original", token, body=body)
        if resp.status_code >= 400:
            raise DiscordError(f"Discord refused the answer: {_error_text(resp)}", 502)
        self.state["answered"] += 1
        return {"ok": True, "event_id": str(event_id), "bytes_out": len(json.dumps(body))}

    def find_channel(self, name: str) -> Optional[Dict[str, str]]:
        want = str(name or "").strip().lstrip("#").lower()
        with self.lock:
            for gid, guild in self.guilds.items():
                for ch in guild["channels"]:
                    if ch["type"] in (0, 5) and ch["name"].lower() == want:
                        return {"id": ch["id"], "name": ch["name"], "guild": guild["name"], "guild_id": gid}
        return None

    def post(self, token: str, channel: str, text: str) -> Dict[str, Any]:
        found = self.find_channel(channel)
        if found is None:
            raise DiscordError(f"the bot does not see a text channel named #{str(channel).lstrip('#')}", 404)
        body = {"content": clean_text(text), "allowed_mentions": NO_MENTIONS}
        resp = _rest("POST", f"/channels/{found['id']}/messages", token, body=body)
        if resp.status_code >= 400:
            raise DiscordError(f"Discord refused the post: {_error_text(resp)}", 502)
        return {"ok": True, "channel": found["name"], "server": found["guild"], "bytes_out": len(json.dumps(body))}

    def pick_guild(self, server: str = "") -> Dict[str, Any]:
        want = str(server or "").strip().lower()
        with self.lock:
            guilds = [dict(g, id=gid) for gid, g in self.guilds.items()]
        if not guilds:
            raise DiscordError("the bot is not in any server yet (or is still connecting); open the invite link from \"connect discord\"", 409)
        if want:
            named = [g for g in guilds if g["name"].lower() == want]
            if named:
                return named[0]
            if len(guilds) > 1:
                raise DiscordError(f"the bot is not in a server named {server}; it is in: " + ", ".join(g["name"] for g in guilds), 404)
        if len(guilds) > 1:
            raise DiscordError("the bot is in more than one server; say which: " + ", ".join(g["name"] for g in guilds), 400)
        return guilds[0]

    def create_channel(self, token: str, name: str, roles: Optional[List[str]] = None, server: str = "") -> Dict[str, Any]:
        guild = self.pick_guild(server)
        channel = re.sub(r"[^a-z0-9_\-]+", "-", str(name or "").strip().lstrip("#").lower()).strip("-")[:100]
        if not channel:
            raise DiscordError("a channel needs a name", 400)
        for ch in guild.get("channels") or []:
            if ch["name"].lower() == channel and ch["type"] in (0, 5):
                return {"ok": True, "existing": True, "channel": ch["name"], "server": guild["name"], "id": ch["id"]}
        role_ids: List[Dict[str, str]] = []
        for wanted in [str(r).strip().lstrip("@") for r in roles or [] if str(r).strip()]:
            w = wanted.lower()
            hits = [r for r in guild.get("roles") or [] if r["name"].lower() in (w, w.rstrip("s"), w + "s") and r["name"] != "@everyone"]
            if not hits:
                names = ", ".join(r["name"] for r in guild.get("roles") or [] if r["name"] != "@everyone") or "(none besides @everyone)"
                raise DiscordError(f"there is no role named {wanted} in {guild['name']}; its roles are: {names}", 404)
            role_ids.append(hits[0])
        overwrites: List[Dict[str, Any]] = []
        if role_ids:   # only those roles (and the bot, so it can still post there) see it
            overwrites.append({"id": guild["id"], "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)})   # @everyone's role id is the server's id
            for role in role_ids:
                overwrites.append({"id": role["id"], "type": 0, "allow": str(VIEW_CHANNEL | READ_HISTORY), "deny": "0"})
            if self.state.get("bot_id"):
                overwrites.append({"id": self.state["bot_id"], "type": 1, "allow": str(VIEW_CHANNEL | SEND_MESSAGES | EMBED_LINKS | READ_HISTORY), "deny": "0"})
        kind = 5 if ("announce" in channel and "COMMUNITY" in (guild.get("features") or [])) else 0
        body = {"name": channel, "type": kind, "permission_overwrites": overwrites}
        resp = _rest("POST", f"/guilds/{guild['id']}/channels", token, body=body)
        if resp.status_code == 403:
            raise DiscordError("the bot is not allowed to create channels: give it Manage Channels (open the invite link again, "
                               "or Server Settings > Roles > the bot's role > Manage Channels)", 403)
        if resp.status_code >= 400:
            raise DiscordError(f"Discord refused the channel: {_error_text(resp)}", 502)
        made = resp.json() if resp.content else {}
        with self.lock:
            g = self.guilds.get(guild["id"])
            if g is not None:
                g["channels"].append({"id": str(made.get("id") or ""), "name": str(made.get("name") or channel), "type": kind})
        return {"ok": True, "existing": False, "channel": str(made.get("name") or channel), "id": str(made.get("id") or ""), "server": guild["name"],
                "type": "announcement" if kind == 5 else "text", "visible_to": [r["name"] for r in role_ids] or ["everyone"]}

    def status(self) -> Dict[str, Any]:
        with self.lock:
            servers = [g["name"] for g in self.guilds.values()]
            roles = {g["name"]: [r["name"] for r in g.get("roles") or [] if r["name"] != "@everyone"] for g in self.guilds.values()}
            waiting = len(self.events)
        out = {k: self.state[k] for k in ("running", "connected", "bot", "application_id", "last_error", "received", "answered", "dropped")}
        out.update(servers=servers, roles=roles, waiting=waiting)
        if self.state.get("application_id"):
            out["invite_url"] = invite_url(self.state["application_id"])
        return out


BOT = Bot()


def start_if_stored() -> None:
    """At agent start: a stored token means the owner connected the bot; bring it back."""
    try:
        if BOT.start():
            LOG.info("discord: token found, gateway starting")
    except Exception as exc:  # noqa: BLE001
        LOG.warning("discord: not started: %s", sanitize(exc))


def public_docs(root: Optional[Path] = None) -> List[Dict[str, str]]:
    """The docs this install ships (the same files the public repository carries). Nothing private is read."""
    base = root or Path(__file__).resolve().parent.parent
    docs = []
    for name in DOC_FILES:
        path = base / name
        if path.is_file():
            docs.append({"name": name, "text": path.read_text(encoding="utf-8", errors="replace")[:200_000]})
    return docs


# ------------------------------------------------------------------------------------------ the tools
def _token_or_409() -> str:
    token = read_token()
    if not token:
        raise DiscordError("no Discord bot token is stored on this host; say \"connect discord\" in OpenFist first", 409)
    return token


def handle(tool: str, args: Dict[str, Any], bot: Optional[Bot] = None) -> Dict[str, Any]:
    bot = bot or BOT
    args = args if isinstance(args, dict) else {}
    if tool == "discord_connect":
        secret = str(args.get("secret") or "").strip()
        if not looks_like_token(secret):
            raise DiscordError("that does not look like a Discord bot token (three parts separated by dots)", 400)
        who = check_token(secret)
        store_token(secret)
        registered = register_ask(secret, who["application_id"]) if who.get("application_id") else False
        bot.stop()
        bot.state.update(bot=who["bot"], bot_id=who["bot_id"], application_id=who["application_id"])
        bot.start(secret)
        secret = ""
        return {"ok": True, "bot": who["bot"], "application_id": who["application_id"], "ask_command": registered,
                "invite_url": invite_url(who["application_id"]) if who.get("application_id") else ""}
    if tool == "discord_disconnect":
        bot.stop()
        return {"ok": True, "forgotten": forget_token()}
    if tool == "discord_status":
        out = bot.status()
        out.update(ok=True, stored=bool(read_token()))
        return out
    if tool == "discord_poll":
        return {"ok": True, "events": bot.take_events()}
    if tool == "discord_reply":
        return bot.reply(_token_or_409(), str(args.get("event_id") or ""), str(args.get("text") or ""))
    if tool == "discord_post":
        text = str(args.get("text") or "").strip()
        if not text:
            raise DiscordError("discord_post needs text", 400)
        return bot.post(_token_or_409(), str(args.get("channel") or ""), text)
    if tool == "discord_docs":
        return {"ok": True, "docs": public_docs()}
    if tool == "discord_create_channel":
        roles = args.get("roles") if isinstance(args.get("roles"), list) else ([args["roles"]] if args.get("roles") else [])
        return bot.create_channel(_token_or_409(), str(args.get("name") or ""), [str(r) for r in roles], str(args.get("server") or ""))
    raise DiscordError(f"unknown discord tool {tool}", 400)
