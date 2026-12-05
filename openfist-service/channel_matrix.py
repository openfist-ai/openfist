"""channel_matrix.py -- 11cw: the channel's provider, and it is the owner's own server.

The owner, 2026-10-01: "I don't want the messages to go to Telegram. I never wanted this. We need a local
solution." So the homeserver is part of the stack: a Conduit container (`openfist-matrix`) that federates with
nobody and checks for updates with nobody, reached by the phone through the same HTTPS front as the OpenFist
page (the service proxies `/_matrix/*` to it), and by this module over the compose network. Nothing leaves the
owner's machines; the egress log stays empty because no outbound call exists to log.

This module is the whole Matrix client-server surface OpenFist uses: register the bot once (with the stack's
registration token), sync (long poll), join the room the owner invites it to, read `m.room.message`, send text.
The channel seam (`channel.py`) owns pairing, the doors, the outbox and the phrases; it hands this module a
state dict and gets facts back in the provider shape it already speaks:
  poll(state)  -> {"ok", "messages": [{update_id, chat_id, chat_type, from_id, from_name, text, date}], "next_offset"}
  send(chat_id, text) -> {"ok", "sent", "chars"}
  status()     -> {"ok", "connected", "host", "bot"}

Fail closed: the homeserver URL must be a compose-internal name (`llm_endpoints.is_internal_url`); anything
else is refused with the reason, never contacted.
"""
import json
import os
import secrets
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx
from fastapi import Request
from fastapi.responses import Response

import llm_endpoints

PROVIDER = "matrix"
DEFAULT_URL = "http://openfist-matrix:6167"
BOT_LOCALPART = "openfist"
SYNC_TIMEOUT_MS = 25000
MESSAGE_LIMIT = 4000


class MatrixError(Exception):
    def __init__(self, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.status = status


def base_url() -> str:
    return os.getenv("OPENFIST_MATRIX_URL", DEFAULT_URL).strip().rstrip("/") or DEFAULT_URL


def server_name() -> str:
    return os.getenv("OPENFIST_MATRIX_SERVER_NAME", "openfist.local").strip() or "openfist.local"


def registration_token() -> str:
    return os.getenv("OPENFIST_MATRIX_REGISTRATION_TOKEN", "").strip()


def url_is_local(url: str) -> bool:
    """The homeserver must live in the stack: a compose service name (llm_endpoints.INTERNAL_HOST_NAMES), nothing the internet resolves."""
    return llm_endpoints.is_internal_url(url)


def check_local(url: str = "") -> str:
    u = url or base_url()
    return "" if url_is_local(u) else f"the Matrix homeserver {u} is not inside the stack; OpenFist only talks to its own homeserver (set OPENFIST_MATRIX_URL to the compose service)"


# ------------------------------------------------------------------------------------ the client-server API
def _client(timeout: float) -> httpx.Client:
    return httpx.Client(base_url=base_url(), timeout=timeout)


def _raw(method: str, path: str, token: str = "", body: Any = None, params: Optional[Dict[str, Any]] = None, timeout: float = 30.0) -> Tuple[int, Any]:
    """One request to the stack's homeserver: (status, decoded body). Refuses any address outside the stack first."""
    why = check_local()
    if why:
        raise MatrixError(why, 403)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        with _client(timeout) as c:
            resp = c.request(method, path, headers=headers, json=body, params=params)
    except httpx.HTTPError as exc:
        raise MatrixError(f"homeserver unreachable: {exc.__class__.__name__}", 502) from None
    try:
        data = resp.json()
    except ValueError:
        data = {}
    return resp.status_code, data


def _call(method: str, path: str, token: str = "", body: Any = None, params: Optional[Dict[str, Any]] = None, timeout: float = 30.0) -> Any:
    status, data = _raw(method, path, token, body, params, timeout)
    if status >= 400:
        err = (data or {}).get("error") if isinstance(data, dict) else None
        code = (data or {}).get("errcode") if isinstance(data, dict) else None
        raise MatrixError(f"homeserver said {status}: {err or code or 'error'}", status if status in (401, 403, 404, 429) else 502)
    return data


def versions() -> List[str]:
    return list((_call("GET", "/_matrix/client/versions", timeout=10.0) or {}).get("versions") or [])


def register_bot() -> Dict[str, str]:
    """The bot's account on the stack's homeserver, made once with the registration token (user-interactive auth:
    the first POST is answered 401 with a session, the second carries the token). Returns {user_id, access_token,
    device_id, password}; the password is kept so a lost token means a login, not a second account."""
    tok = registration_token()
    if not tok:
        raise MatrixError("OPENFIST_MATRIX_REGISTRATION_TOKEN is not set; the installer writes it into .env", 409)
    password = secrets.token_urlsafe(24)
    body: Dict[str, Any] = {"username": BOT_LOCALPART, "password": password, "initial_device_display_name": "OpenFist", "inhibit_login": False}
    status, data = _raw("POST", "/_matrix/client/v3/register", body=body)
    if status == 401 and isinstance(data, dict) and data.get("session"):
        body["auth"] = {"type": "m.login.registration_token", "token": tok, "session": data["session"]}
        status, data = _raw("POST", "/_matrix/client/v3/register", body=body)
    if status >= 400:
        code = str((data or {}).get("errcode") or "") if isinstance(data, dict) else ""
        if code == "M_USER_IN_USE":
            raise MatrixError("the bot account already exists on the homeserver but its password is gone; reset the homeserver's data volume (openfist_matrix_data) and connect again", 409)
        err = (data or {}).get("error") if isinstance(data, dict) else None
        raise MatrixError(f"registration refused ({status}): {err or code or 'error'}", 502)
    out = {"user_id": str(data.get("user_id") or ""), "access_token": str(data.get("access_token") or ""), "device_id": str(data.get("device_id") or ""), "password": password}
    if not out["access_token"]:
        raise MatrixError("registration returned no access token", 502)
    return out


def login_bot(password: str) -> Dict[str, str]:
    data = _call("POST", "/_matrix/client/v3/login", body={"type": "m.login.password", "identifier": {"type": "m.id.user", "user": BOT_LOCALPART},
                                                           "password": password, "initial_device_display_name": "OpenFist"}) or {}
    return {"user_id": str(data.get("user_id") or ""), "access_token": str(data.get("access_token") or ""), "device_id": str(data.get("device_id") or "")}


def whoami(token: str) -> str:
    return str((_call("GET", "/_matrix/client/v3/account/whoami", token=token, timeout=10.0) or {}).get("user_id") or "")


def join(token: str, room_id: str) -> None:
    _call("POST", f"/_matrix/client/v3/rooms/{quote(room_id, safe='')}/join", token=token, body={})


def _display_name(ev: Dict[str, Any]) -> str:
    sender = str(ev.get("sender") or "")
    return sender.split(":")[0].lstrip("@") or sender


def sync(token: str, since: str, bot_user: str, timeout_ms: int = SYNC_TIMEOUT_MS) -> Dict[str, Any]:
    """One long poll. Invites are joined (the owner starting a chat with the bot); messages from anyone but the
    bot become facts in the channel's shape. `next_offset` is the sync token."""
    params = {"timeout": int(timeout_ms), "set_presence": "offline"}
    if since:
        params["since"] = since
    data = _call("GET", "/_matrix/client/v3/sync", token=token, params=params, timeout=timeout_ms / 1000.0 + 15.0) or {}
    rooms = data.get("rooms") or {}
    joined_now = 0
    for room_id in list((rooms.get("invite") or {}).keys()):
        try:
            join(token, room_id)
            joined_now += 1
        except MatrixError:
            pass
    facts: List[Dict[str, Any]] = []
    for room_id, room in (rooms.get("join") or {}).items():
        for ev in ((room.get("timeline") or {}).get("events") or []):
            if ev.get("type") != "m.room.message" or str(ev.get("sender") or "") == bot_user:
                continue
            content = ev.get("content") or {}
            if content.get("msgtype") not in (None, "m.text", "m.notice", "m.emote"):
                continue
            facts.append({"update_id": str(ev.get("event_id") or ""), "chat_id": str(room_id), "chat_type": "room",
                          "from_id": str(ev.get("sender") or ""), "from_name": _display_name(ev), "from_username": str(ev.get("sender") or ""),
                          "text": str(content.get("body") or ""), "date": int((ev.get("origin_server_ts") or 0) // 1000)})
    return {"messages": facts, "next_offset": str(data.get("next_batch") or since or ""), "joined": joined_now}


def chunks(text: str, limit: int = MESSAGE_LIMIT) -> List[str]:
    text = str(text or "").strip() or "(nothing to say)"
    out: List[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        out.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    out.append(text)
    return out


def send(token: str, room_id: str, text: str) -> Dict[str, Any]:
    sent = 0
    for part in chunks(text):
        txn = f"openfist-{int(time.time() * 1000)}-{secrets.token_hex(4)}"
        _call("PUT", f"/_matrix/client/v3/rooms/{quote(room_id, safe='')}/send/m.room.message/{txn}", token=token, body={"msgtype": "m.text", "body": part})
        sent += 1
    return {"sent": sent, "chars": len(str(text or ""))}


# ------------------------------------------------------------------------------------ the phone's path in: the service passes /_matrix/* through
PASS_HEADERS = ("authorization", "content-type", "accept", "x-requested-with")
DROP_HEADERS = {"content-length", "transfer-encoding", "connection", "content-encoding", "server", "date"}
PROXY_TIMEOUT = 95.0            # a client's /sync long-polls up to 30 s; Conduit answers well inside this


def _json_reply(status: int, errcode: str, error: str) -> Tuple[int, Dict[str, str], bytes]:
    return status, {"content-type": "application/json", "access-control-allow-origin": "*"}, json.dumps({"errcode": errcode, "error": error}).encode("utf-8")


async def proxy_request(method: str, path: str, params: Any, headers: Dict[str, str], body: bytes) -> Tuple[int, Dict[str, str], bytes]:
    """One client-server call from the phone, passed to the stack's homeserver unchanged (the few headers that matter,
    the body, the query). Refuses any homeserver address outside the stack. Returns (status, headers, content)."""
    why = check_local()
    if why:
        return _json_reply(403, "M_FORBIDDEN", why)
    url = base_url() + "/_matrix/" + str(path or "").lstrip("/")
    passed = {k: v for k, v in (headers or {}).items() if str(k).lower() in PASS_HEADERS}
    try:
        async with _async_client() as client:
            up = await client.request(str(method or "GET").upper(), url, params=params, content=body or None, headers=passed)
    except httpx.HTTPError as exc:
        return _json_reply(502, "M_UNKNOWN", f"homeserver unreachable: {exc.__class__.__name__}")
    out = {k: v for k, v in up.headers.items() if str(k).lower() not in DROP_HEADERS}
    out.setdefault("access-control-allow-origin", "*")
    return up.status_code, out, up.content


def _async_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(PROXY_TIMEOUT, connect=10.0))


# ------------------------------------------------------------------------------------ the two routes on the service's app
_CLOSED = '{"errcode":"M_NOT_FOUND","error":"No chat server is connected. Say \\"connect my phone\\" in OpenFist first."}'
_OPEN: Dict[str, Any] = {"connected": None}


def _closed() -> Response:
    return Response(content=_CLOSED, status_code=404, media_type="application/json", headers={"access-control-allow-origin": "*"})


def _is_open() -> bool:
    fn = _OPEN.get("connected")
    try:
        return bool(fn()) if fn else False
    except Exception:  # pylint: disable=broad-except
        return False


async def matrix_well_known(request: Request) -> Response:
    """What a Matrix app asks first: where the homeserver is. The answer is this front, so the phone needs one address."""
    if not _is_open():
        return _closed()
    proto = request.headers.get("x-forwarded-proto", "") or request.url.scheme
    host = request.headers.get("x-forwarded-host", "") or request.headers.get("host", "") or request.url.netloc
    return Response(content=json.dumps({"m.homeserver": {"base_url": f"{proto}://{host}"}}), media_type="application/json", headers={"access-control-allow-origin": "*"})


async def matrix_proxy(path: str, request: Request) -> Response:
    """The Matrix client-server API, passed through to the homeserver inside the stack (proxy_request: a compose-internal
    name or nothing). Opened by "connect my phone", closed again by "disconnect my phone": until then the homeserver is
    not reachable from outside at all. The homeserver's own login applies to every call; OpenFist's session is not
    needed, because the phone has none."""
    if not _is_open():
        return _closed()
    status, headers, content = await proxy_request(request.method, path, dict(request.query_params), dict(request.headers), await request.body())
    return Response(content=content, status_code=status, headers=headers)


def register_routes(app: Any, connected: Callable[[], bool]) -> None:
    """One call from the service: GET /.well-known/matrix/client and every method on /_matrix/{path} -- both outside the
    login (the auth middleware exempts the two prefixes) and both closed until `connected()` says the owner asked."""
    _OPEN["connected"] = connected
    app.add_api_route("/.well-known/matrix/client", matrix_well_known, methods=["GET"])
    app.add_api_route("/_matrix/{path:path}", matrix_proxy, methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD"])


# ------------------------------------------------------------------------------------ the provider the channel seam drives
class Provider:
    """What channel.Loop needs: state in (the channel_state dict), facts out."""

    name = PROVIDER

    def status(self, state: Dict[str, str]) -> Dict[str, Any]:
        return {"ok": True, "connected": bool(state.get("access_token")), "host": base_url(), "bot": state.get("bot") or ""}

    def connect(self, state: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """Reach the homeserver, make (or find) the bot. Returns the state fields to keep. A token kept from before is
        checked first; a kept password logs in again; otherwise the bot is registered with the stack's token."""
        why = check_local()
        if why:
            return {"ok": False, "detail": why}
        st = dict(state or {})
        try:
            versions()
            if st.get("access_token"):
                try:
                    if whoami(st["access_token"]):
                        return {"ok": True, "bot": st.get("bot") or "", "access_token": st["access_token"], "device_id": st.get("device_id") or "", "bot_password": st.get("bot_password") or "", "server_name": server_name()}
                except MatrixError as exc:
                    if exc.status not in (401, 403):
                        raise
            if st.get("bot_password"):
                acct = login_bot(st["bot_password"])
                acct["password"] = st["bot_password"]
            else:
                acct = register_bot()
        except MatrixError as exc:
            return {"ok": False, "detail": str(exc)}
        return {"ok": True, "bot": acct["user_id"], "access_token": acct["access_token"], "device_id": acct["device_id"], "bot_password": acct.get("password") or "", "server_name": server_name()}

    def forget(self, state: Dict[str, str]) -> Dict[str, Any]:
        tok = state.get("access_token") or ""
        if tok:
            try:
                _call("POST", "/_matrix/client/v3/logout", token=tok, body={}, timeout=10.0)
            except MatrixError:
                pass
        return {"ok": True, "forgotten": bool(tok), "connected": False}

    def poll(self, state: Dict[str, str], timeout_ms: int = SYNC_TIMEOUT_MS) -> Dict[str, Any]:
        tok = state.get("access_token") or ""
        if not tok:
            return {"ok": False, "detail": "no bot account; say \"connect my phone\" first"}
        try:
            out = sync(tok, state.get("offset") or "", state.get("bot") or "", timeout_ms)
        except MatrixError as exc:
            return {"ok": False, "detail": str(exc), "status": exc.status}
        return {"ok": True, **out}

    def send(self, state: Dict[str, str], chat_id: str, text: str) -> Dict[str, Any]:
        tok = state.get("access_token") or ""
        if not tok:
            return {"ok": False, "detail": "no bot account"}
        try:
            return {"ok": True, **send(tok, str(chat_id), text)}
        except MatrixError as exc:
            return {"ok": False, "detail": str(exc)}


def connect_instructions(front_url: str, reg_token: str, bot: str, code: str) -> str:
    """What the owner does once on the phone. Everything named here is his own."""
    return ("Your phone talks to OpenFist through its own chat server inside the stack -- nothing leaves your machines.\n"
            f"1. Install Element (or any Matrix app) on your phone.\n"
            f"2. Sign up with the homeserver address {front_url or 'the address you use for OpenFist'} -- the same one as this page.\n"
            f"3. When it asks for a registration token, enter: {reg_token}\n"
            f"4. Start a chat with {bot} and send this pairing code: {code}\n"
            "Only the chat that sends the code is yours; every other sender is ignored. Then message it anything you would type here.")
