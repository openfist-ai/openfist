"""11cr/11cw -- a channel to the owner's phone, through the owner's OWN chat server.

Alex, 2026-10-01: "I don't want the messages to go to Telegram. I never wanted this. We need a local solution."
The homeserver is a Conduit container in the stack (federates with nobody, checks for updates with nobody); the
phone reaches it through the same HTTPS front as the page; the service talks to it over the compose network and
refuses any other address. No host tool, no token dialog, no egress record -- there is no outbound call to log.
The doors, the pairing code, the outbox and the one entry point are unchanged from 11cr.
"""
import asyncio
import io
import json
import re
import sys
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import channel as C  # noqa: E402
import channel_matrix as CM  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
RUNNER = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()
DOCKERFILE = io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()
COMPOSE = io.open(REPO / "docker-compose.yml", encoding="utf-8").read()
ENV_EXAMPLE = io.open(REPO / ".env.example", encoding="utf-8").read()
INSTALL = io.open(REPO / "scripts" / "install.py", encoding="utf-8").read()
UI = io.open(REPO / "openfist-service" / "static" / "main-ui.js", encoding="utf-8").read()
INDEX = io.open(REPO / "openfist-service" / "static" / "index.html", encoding="utf-8").read()

BOT = "@openfist:openfist.local"
ROOM = "!abc:openfist.local"


# ----------------------------------------------------------------------------- phrases and routing
@pytest.mark.parametrize("goal,expected", [
    ("connect my phone", {"action": "connect"}),
    ("Connect my phone.", {"action": "connect"}),
    ("set up the chat", {"action": "connect"}),
    ("connect matrix", {"action": "connect"}),
    ("pair the phone to openfist", {"action": "connect"}),
    ("disconnect my phone", {"action": "disconnect"}),
    ("forget the chat", {"action": "disconnect"}),
    ("is my phone connected?", {"action": "status"}),
    ("phone status", {"action": "status"}),
    ("pause the chat", {"action": "pause", "paused": True}),
    ("resume the chat", {"action": "pause", "paused": False}),
    ("mute my phone", {"action": "pause", "paused": True}),
    # not the channel's
    ("connect telegram", None),
    ("connect to the printer", None),
    ("call my phone", None),
    ("what is matrix", None),
    ("track my time", None),
])
def test_the_phrases(goal, expected):
    assert C.parse_request(goal) == expected


def test_connecting_needs_no_host_tool_and_is_terminal():
    wf = C.compile_channel("connect my phone", set())
    assert wf["workflow"] == "channel.manage" and wf["terminal"] is True and wf["steps"][0]["tool"] == "__channel__"
    assert C.compile_channel("tidy my downloads", set()) is None


# ----------------------------------------------------------------------------- a provider that is the homeserver, faked
class _Provider:
    name = "matrix"

    def __init__(self):
        self.inbox, self.sent, self.registered, self.logged_out, self.fail = [], [], 0, 0, ""

    def status(self, state):
        return {"ok": True, "connected": bool(state.get("access_token")), "host": "http://openfist-matrix:6167", "bot": state.get("bot") or ""}

    def connect(self, state):
        if self.fail:
            return {"ok": False, "detail": self.fail}
        if not state.get("access_token"):
            self.registered += 1
        return {"ok": True, "bot": BOT, "access_token": "tok-1", "device_id": "DEV", "bot_password": "pw-kept", "server_name": "openfist.local"}

    def forget(self, state):
        self.logged_out += 1
        return {"ok": True, "forgotten": bool(state.get("access_token")), "connected": False}

    def poll(self, state, timeout_ms=0):
        msgs, self.inbox = list(self.inbox), []
        return {"ok": True, "messages": msgs, "next_offset": f"s{len(msgs)}"}

    def send(self, state, chat_id, text):
        self.sent.append((chat_id, text))
        return {"ok": True, "sent": 1, "chars": len(text)}


class _Ports:
    def __init__(self, db, provider=None, front="https://openfist.example.net:8443/"):
        self.db_path, self.channel_provider, self.front_url = str(db), provider or _Provider(), front


def _msg(text, room=ROOM, sender="@alex:openfist.local", eid="$e1"):
    return {"update_id": eid, "chat_id": room, "chat_type": "room", "from_id": sender, "from_name": sender.split(":")[0].lstrip("@"), "from_username": sender, "text": text, "date": 1}


def _run(ports, goal, run_id="1"):
    wf = C.compile_channel(goal, set())
    assert wf is not None, goal
    return asyncio.run(C.run_step(wf["steps"][0], wf, run_id=run_id, ports=ports))


def _pair(ports, doors=None):
    out = _run(ports, "connect my phone")
    assert out["ok"]
    code = C.state(ports.db_path)["pairing_code"]
    ports.channel_provider.inbox.append(_msg(code))
    loop = _loop(ports, doors or _Doors())
    asyncio.run(loop.tick())
    assert C.paired(ports.db_path)
    return loop


# ----------------------------------------------------------------------------- connect / disconnect / status
def test_connect_registers_the_bot_on_the_stacks_homeserver_and_tells_the_owner_the_three_things(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_MATRIX_REGISTRATION_TOKEN", "reg-tok-xyz")
    ports = _Ports(tmp_path / "m.db")
    out = _run(ports, "connect my phone")
    assert out["ok"] and out["public"] == {"connected": True, "bot": BOT, "paired": False}
    st = C.state(ports.db_path)
    assert st["access_token"] == "tok-1" and st["bot"] == BOT and st["bot_password"] == "pw-kept" and st["connected_at"] and re.fullmatch(r"[A-Z2-9]{6}", st["pairing_code"])
    assert ports.channel_provider.registered == 1
    text = out["summary"]
    assert "nothing leaves your machines" in text
    assert "https://openfist.example.net:8443/" in text and "reg-tok-xyz" in text and BOT in text and st["pairing_code"] in text
    assert "Element" in text and "Telegram" not in text and "token" in text.lower()
    # asking again before the phone paired keeps the same code and makes no second account
    again = _run(ports, "connect my phone")
    assert again["ok"] and C.state(ports.db_path)["pairing_code"] == st["pairing_code"] and ports.channel_provider.registered == 1
    assert "paired" in C.status_line(ports.db_path) and st["pairing_code"] in C.status_line(ports.db_path)


def test_a_homeserver_that_does_not_answer_connects_nothing(tmp_path):
    ports = _Ports(tmp_path / "m.db")
    ports.channel_provider.fail = "homeserver unreachable: ConnectError"
    out = _run(ports, "connect my phone")
    assert not out["ok"] and "homeserver unreachable" in out["summary"]
    assert not C.connected(ports.db_path) and C.state(ports.db_path) == {}
    assert C.status_line(ports.db_path).startswith("Phone: not connected")


def test_disconnect_logs_the_bot_out_and_status_pause_resume_read_the_state(tmp_path):
    ports = _Ports(tmp_path / "m.db")
    assert not _run(ports, "pause the chat")["ok"]                                    # nothing to pause yet
    _pair(ports)
    assert _run(ports, "connect my phone")["summary"].startswith("Your phone is already connected and paired with alex")
    st = _run(ports, "is my phone connected")
    assert st["ok"] and st["public"] == {"connected": True, "paired": True} and "paired with alex" in st["summary"]
    assert _run(ports, "pause the chat")["public"] == {"paused": True} and C.state(ports.db_path)["paused"] == "1" and "paused" in C.status_line(ports.db_path)
    assert _run(ports, "resume the chat")["public"] == {"paused": False} and C.state(ports.db_path)["paused"] == ""
    gone = _run(ports, "disconnect my phone")
    assert gone["ok"] and gone["public"] == {"connected": False, "forgotten": True} and ports.channel_provider.logged_out == 1
    assert C.state(ports.db_path) == {} and not C.connected(ports.db_path) and not C.paired(ports.db_path)


# ----------------------------------------------------------------------------- the loop
class _Doors:
    """The service's pending-input registry and the UI's entry point, faked."""
    def __init__(self):
        self.waiting = []
        self.answered = []
        self.goals = []
        self.reply = "Nothing is watching your Downloads.\n\n---\n**Results: 2/2 criteria met**\n- ✅ x\n\n<details><summary>📋 Execution trace</summary>\n\n- ✅ `triggers` ok\n\n</details>"

    async def run_goal(self, goal):
        self.goals.append(goal)
        await asyncio.sleep(0)
        return {"final_response": self.reply, "run_id": 300 + len(self.goals)}

    def waiting_inputs(self):
        return list(self.waiting)

    def answer_pending(self, run_id, action):
        self.answered.append((run_id, action))
        self.waiting = [w for w in self.waiting if w["run_id"] != run_id]
        return True


def _loop(ports, doors):
    return C.Loop(ports.db_path, ports, doors.run_goal, doors.waiting_inputs, doors.answer_pending)


async def _settle():
    for _ in range(30):
        await asyncio.sleep(0.01)


def test_the_first_message_with_the_code_pairs_that_room_and_every_other_sender_is_dropped(tmp_path):
    ports = _Ports(tmp_path / "m.db")
    doors = _Doors()
    _run(ports, "connect my phone")
    code = C.state(ports.db_path)["pairing_code"]
    prov = ports.channel_provider
    prov.inbox += [_msg("hello?", room="!stranger:openfist.local", sender="@mallory:openfist.local", eid="$s1"),
                   _msg("wrong code", eid="$e0"),
                   _msg(code.lower(), eid="$e1"),                                           # case does not matter
                   _msg("brief me", room="!stranger:openfist.local", sender="@mallory:openfist.local", eid="$s2")]
    loop = _loop(ports, doors)
    taken = asyncio.run(loop.tick())
    st = C.state(ports.db_path)
    assert taken == 1 and st["chat_id"] == ROOM and st["chat_name"] == "alex" and st["paired_at"] and st["offset"] == "s4"
    assert int(st["ignored"]) == 3 and doors.goals == []                                     # strangers and the wrong code: counted, never run
    assert prov.sent == [(ROOM, "Paired with alex. This chat is now the only one I answer. Say \"help\" for what I can do.")]
    assert "paired with alex" in C.status_line(ports.db_path) and "3 from other senders ignored" in C.status_line(ports.db_path)


def test_an_owner_message_runs_through_the_uis_entry_point_and_the_reply_comes_back_without_the_trace(tmp_path):
    ports = _Ports(tmp_path / "m.db")
    doors = _Doors()
    loop = _pair(ports, doors)
    prov = ports.channel_provider
    prov.sent.clear()
    prov.inbox += [_msg("help", eid="$h"), _msg("what is watching my downloads?", eid="$q"),
                   _msg("brief me", room="!other:openfist.local", sender="@mallory:openfist.local", eid="$x")]

    async def go():
        n = await loop.tick()
        await _settle()
        return n

    assert asyncio.run(go()) == 2
    assert doors.goals == ["what is watching my downloads?"]
    assert prov.sent[0][1].startswith("You're paired. Message me anything")
    assert prov.sent[1] == (ROOM, "Nothing is watching your Downloads.")                     # no criteria block, no trace, no tags
    st = C.state(ports.db_path)
    assert st["messages_in"] == "2" and st["messages_out"] == "3" and st["ignored"] == "1"      # out: the pairing reply, help, the answer


def test_a_waiting_door_is_forwarded_once_and_yes_or_no_answers_it(tmp_path):
    ports = _Ports(tmp_path / "m.db")
    doors = _Doors()
    loop = _pair(ports, doors)
    prov = ports.channel_provider
    prov.sent.clear()
    doors.waiting = [{"run_id": "41", "kind": "confirm", "prompt": "Are you sure? OpenFist will delete the folder C:\\old. This cannot be undone.", "asked_at": "t1", "state": "waiting"},
                     {"run_id": "42", "kind": "remote_restart", "prompt": "type the machine's name", "asked_at": "t2", "state": "waiting"}]
    asyncio.run(loop.tick())
    asyncio.run(loop.tick())                                                                  # a second poll does not repeat the question
    assert [t for _, t in prov.sent] == ["OpenFist is asking: Are you sure? OpenFist will delete the folder C:\\old. This cannot be undone.\nReply yes or no.",
                                         "OpenFist needs you in the OpenFist window (remote restart): type the machine's name"]
    prov.inbox.append(_msg("yes", eid="$y"))
    asyncio.run(loop.tick())
    assert doors.answered == [("41", "continue")] and prov.sent[-1] == (ROOM, "Going ahead.")  # the typed-field door is not answerable by yes
    doors.waiting = [{"run_id": "43", "kind": "confirm", "prompt": "Kill chrome?", "asked_at": "t3", "state": "waiting"}]
    prov.inbox.append(_msg("no", eid="$n"))
    asyncio.run(loop.tick())
    assert doors.answered[-1] == ("43", "abort") and prov.sent[-1] == (ROOM, "Stopped.") and doors.goals == []


def test_notifications_are_mirrored_to_the_phone_from_the_outbox(tmp_path):
    ports = _Ports(tmp_path / "m.db")
    assert C.enqueue(ports.db_path, "OpenFist: early") == 0                                  # not connected: nothing queued
    loop = _pair(ports)
    prov = ports.channel_provider
    prov.sent.clear()
    assert C.enqueue(ports.db_path, "Job watch: 3 new postings at Acme") > 0 and C.enqueue(ports.db_path, "   ") == 0
    asyncio.run(loop.tick())
    assert prov.sent == [(ROOM, "Job watch: 3 new postings at Acme")]
    asyncio.run(loop.tick())
    assert len(prov.sent) == 1                                                                # sent once
    _run(ports, "disconnect my phone")
    assert C._pending_outbox(ports.db_path) == []


def test_the_loop_does_nothing_while_paused_or_disconnected_and_the_reply_renderer_is_plain(tmp_path):
    ports = _Ports(tmp_path / "m.db")
    doors = _Doors()
    loop = _loop(ports, doors)
    ports.channel_provider.inbox.append(_msg("brief me"))
    assert asyncio.run(loop.tick()) == 0 and loop.polls == 0                                 # disconnected: the homeserver is not even polled
    _pair(ports, doors)
    _run(ports, "pause the chat")
    ports.channel_provider.inbox.append(_msg("brief me"))
    assert asyncio.run(loop.tick()) == 0 and doors.goals == []
    assert C.render_reply("**Done** -- 2 files moved.\n\n---\n**Results: 1/1**\n<details>x</details>") == "Done -- 2 files moved."
    assert C.render_reply("") == "Done."
    assert C.render_reply({"a": 1}) == "{'a': 1}"


def test_a_failing_homeserver_is_a_state_line_and_the_loop_backs_off(tmp_path):
    ports = _Ports(tmp_path / "m.db")
    loop = _pair(ports)
    ports.channel_provider.poll = lambda state, timeout_ms=0: {"ok": False, "detail": "homeserver said 401: token revoked", "status": 401}
    with pytest.raises(RuntimeError):
        asyncio.run(loop.tick())
    assert "last problem: homeserver said 401" in C.status_line(ports.db_path)


# ----------------------------------------------------------------------------- the Matrix client (a fake homeserver on a mock transport)
class _Homeserver:
    """Enough of the client-server API for the bot: register with a token (UIAA), login, whoami, sync, join, send, logout."""
    def __init__(self, reg_token="reg-tok-xyz"):
        self.reg_token, self.users, self.tokens, self.invites, self.joined, self.sent, self.calls = reg_token, {}, {}, [], [], [], []
        self.timeline = []

    def _who(self, request):
        auth = request.headers.get("authorization", "")
        return self.tokens.get(auth.replace("Bearer ", ""))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        p = request.url.path
        body = json.loads(request.content or b"{}") if request.content else {}
        if p == "/_matrix/client/versions":
            return httpx.Response(200, json={"versions": ["v1.11"]})
        if p == "/_matrix/client/v3/register":
            auth = body.get("auth") or {}
            if auth.get("type") != "m.login.registration_token":
                return httpx.Response(401, json={"session": "sess1", "flows": [{"stages": ["m.login.registration_token"]}]})
            if auth.get("token") != self.reg_token or auth.get("session") != "sess1":
                return httpx.Response(401, json={"errcode": "M_UNAUTHORIZED", "error": "Invalid registration token"})
            if body["username"] in self.users:
                return httpx.Response(400, json={"errcode": "M_USER_IN_USE", "error": "Desired user ID is already taken."})
            self.users[body["username"]] = body["password"]
            self.tokens["tok-" + body["username"]] = f"@{body['username']}:openfist.local"
            return httpx.Response(200, json={"user_id": f"@{body['username']}:openfist.local", "access_token": "tok-" + body["username"], "device_id": "DEV1"})
        if p == "/_matrix/client/v3/login":
            u = body["identifier"]["user"]
            if self.users.get(u) != body["password"]:
                return httpx.Response(403, json={"errcode": "M_FORBIDDEN", "error": "Invalid password"})
            self.tokens["tok2-" + u] = f"@{u}:openfist.local"
            return httpx.Response(200, json={"user_id": f"@{u}:openfist.local", "access_token": "tok2-" + u, "device_id": "DEV2"})
        who = self._who(request)
        if not who:
            return httpx.Response(401, json={"errcode": "M_UNKNOWN_TOKEN", "error": "Unrecognised access token"})
        if p == "/_matrix/client/v3/account/whoami":
            return httpx.Response(200, json={"user_id": who})
        if p == "/_matrix/client/v3/logout":
            self.tokens = {k: v for k, v in self.tokens.items() if v != who}
            return httpx.Response(200, json={})
        if p.endswith("/join"):
            self.joined.append(p.split("/")[-2])
            return httpx.Response(200, json={"room_id": p.split("/")[-2]})
        if "/send/m.room.message/" in p:
            self.sent.append((p.split("/")[5], body))
            return httpx.Response(200, json={"event_id": "$sent"})
        if p == "/_matrix/client/v3/sync":
            inv = {r: {} for r in self.invites}
            self.invites = []
            return httpx.Response(200, json={"next_batch": "s_next", "rooms": {"invite": inv, "join": {ROOM: {"timeline": {"events": self.timeline}}}}})
        return httpx.Response(404, json={"errcode": "M_UNRECOGNIZED"})


@pytest.fixture
def homeserver(monkeypatch):
    hs = _Homeserver()
    monkeypatch.setenv("OPENFIST_MATRIX_REGISTRATION_TOKEN", "reg-tok-xyz")
    monkeypatch.delenv("OPENFIST_MATRIX_URL", raising=False)
    monkeypatch.setattr(CM, "_client", lambda timeout: httpx.Client(base_url=CM.base_url(), transport=httpx.MockTransport(hs.handle), timeout=timeout))
    return hs


def test_the_client_only_talks_to_the_stacks_own_homeserver(monkeypatch):
    assert CM.base_url() == "http://openfist-matrix:6167" and CM.url_is_local(CM.base_url()) and CM.check_local() == ""
    monkeypatch.setenv("OPENFIST_MATRIX_URL", "https://matrix.org")
    assert not CM.url_is_local(CM.base_url()) and "not inside the stack" in CM.check_local()
    calls = []
    monkeypatch.setattr(CM, "_client", lambda timeout: calls.append(timeout) or httpx.Client(base_url=CM.base_url(), transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"versions": []}))))
    with pytest.raises(CM.MatrixError) as exc:
        CM.versions()
    assert exc.value.status == 403 and calls == []                                            # refused before any request is built
    assert CM.Provider().connect({}) == {"ok": False, "detail": CM.check_local()}
    assert CM.Provider().poll({"access_token": "t"})["ok"] is False


def test_the_bot_registers_with_the_registration_token_then_logs_in_with_its_kept_password(homeserver):
    prov = CM.Provider()
    res = prov.connect({})
    assert res["ok"] and res["bot"] == BOT and res["access_token"] == "tok-openfist" and res["device_id"] == "DEV1" and res["server_name"] == "openfist.local"
    assert len(res["bot_password"]) >= 24 and homeserver.users["openfist"] == res["bot_password"]
    assert homeserver.calls[:3] == [("GET", "/_matrix/client/versions"), ("POST", "/_matrix/client/v3/register"), ("POST", "/_matrix/client/v3/register")]
    # the kept token is checked and reused; a revoked token means a login with the kept password, never a second account
    assert prov.connect(res)["access_token"] == "tok-openfist"
    homeserver.tokens.clear()
    again = prov.connect(res)
    assert again["ok"] and again["access_token"] == "tok2-openfist" and again["bot_password"] == res["bot_password"] and list(homeserver.users) == ["openfist"]
    # a lost password and a taken name is said plainly
    bad = prov.connect({"bot_password": "wrong"})
    assert not bad["ok"] and "Invalid password" in bad["detail"]
    assert "already exists" in prov.connect({})["detail"]
    assert prov.forget(again) == {"ok": True, "forgotten": True, "connected": False} and "tok2-openfist" not in homeserver.tokens
    assert prov.status(again)["connected"] and not prov.status({})["connected"]


def test_sync_joins_the_owners_invite_reads_messages_and_skips_the_bots_own(homeserver):
    prov = CM.Provider()
    st = {**prov.connect({}), "bot": BOT}
    homeserver.invites = ["!new:openfist.local"]
    homeserver.timeline = [{"type": "m.room.message", "sender": "@alex:openfist.local", "event_id": "$1", "origin_server_ts": 1700000000123, "content": {"msgtype": "m.text", "body": "brief me"}},
                           {"type": "m.room.message", "sender": BOT, "event_id": "$2", "origin_server_ts": 1, "content": {"msgtype": "m.text", "body": "(mine)"}},
                           {"type": "m.room.message", "sender": "@alex:openfist.local", "event_id": "$3", "origin_server_ts": 1, "content": {"msgtype": "m.image", "url": "mxc://x"}},
                           {"type": "m.room.member", "sender": "@alex:openfist.local", "event_id": "$4", "content": {"membership": "join"}}]
    res = prov.poll(st)
    assert res["ok"] and res["joined"] == 1 and homeserver.joined == ["!new:openfist.local"] and res["next_offset"] == "s_next"
    assert res["messages"] == [{"update_id": "$1", "chat_id": ROOM, "chat_type": "room", "from_id": "@alex:openfist.local", "from_name": "alex",
                                "from_username": "@alex:openfist.local", "text": "brief me", "date": 1700000000}]
    out = prov.send(st, ROOM, "x" * 9000)
    assert out["ok"] and out["sent"] == 3 and [r for r, _ in homeserver.sent] == [ROOM] * 3 and homeserver.sent[0][1]["msgtype"] == "m.text"
    assert CM.chunks("a\n" * 3000, 4000)[0].endswith("a") and CM.chunks("") == ["(nothing to say)"]
    assert not prov.poll({})["ok"] and not prov.send({}, ROOM, "x")["ok"]


def test_the_pass_through_carries_the_phones_call_to_the_stacks_homeserver_and_nowhere_else(monkeypatch):
    seen = []

    def handle(request):
        seen.append((request.method, str(request.url), dict(request.headers), request.content))
        return httpx.Response(200, json={"next_batch": "s9"}, headers={"content-type": "application/json", "content-length": "99", "server": "Conduit"})

    monkeypatch.delenv("OPENFIST_MATRIX_URL", raising=False)
    monkeypatch.setattr(CM, "_async_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    status, headers, content = asyncio.run(CM.proxy_request("GET", "client/v3/sync", {"since": "s8", "timeout": "30000"},
                                                             {"Authorization": "Bearer tok", "Cookie": "openfist=session", "Host": "home.example.net", "Accept": "application/json"}, b""))
    assert status == 200 and json.loads(content) == {"next_batch": "s9"}
    assert headers["content-type"] == "application/json" and "content-length" not in headers and "server" not in headers and headers["access-control-allow-origin"] == "*"
    method, url, sent_headers, body = seen[0]
    assert method == "GET" and url == "http://openfist-matrix:6167/_matrix/client/v3/sync?since=s8&timeout=30000"
    assert sent_headers["authorization"] == "Bearer tok" and "cookie" not in sent_headers                     # OpenFist's own session never crosses
    status, _, content = asyncio.run(CM.proxy_request("PUT", "/client/v3/rooms/!r:x/send/m.room.message/t1", {}, {}, b'{"body":"hi"}'))
    assert status == 200 and seen[1][0] == "PUT" and seen[1][3] == b'{"body":"hi"}'
    monkeypatch.setattr(CM, "_async_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("down")))))
    status, _, content = asyncio.run(CM.proxy_request("GET", "client/versions", {}, {}, b""))
    assert status == 502 and json.loads(content)["errcode"] == "M_UNKNOWN"
    monkeypatch.setenv("OPENFIST_MATRIX_URL", "https://matrix.org")
    status, _, content = asyncio.run(CM.proxy_request("GET", "client/versions", {}, {}, b""))
    assert status == 403 and "not inside the stack" in json.loads(content)["error"]


def test_the_two_routes_are_closed_until_the_owner_connects_and_then_answer_for_this_front(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    gate = {"open": False}
    CM.register_routes(app, lambda: gate["open"])
    seen = []
    monkeypatch.setattr(CM, "_async_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda r: seen.append(str(r.url)) or httpx.Response(200, json={"versions": ["v1.11"]}))))
    monkeypatch.delenv("OPENFIST_MATRIX_URL", raising=False)
    with TestClient(app) as c:
        assert c.get("/_matrix/client/versions").status_code == 404 and c.get("/.well-known/matrix/client").status_code == 404
        assert "connect my phone" in c.get("/_matrix/client/versions").json()["error"] and seen == []
        gate["open"] = True
        r = c.get("/.well-known/matrix/client", headers={"host": "home.example.net:8443", "x-forwarded-proto": "https"})
        assert r.json() == {"m.homeserver": {"base_url": "https://home.example.net:8443"}} and r.headers["access-control-allow-origin"] == "*"
        r = c.get("/_matrix/client/versions?x=1")
        assert r.status_code == 200 and r.json() == {"versions": ["v1.11"]} and seen == ["http://openfist-matrix:6167/_matrix/client/versions?x=1"]
        assert c.put("/_matrix/client/v3/rooms/!r:x/send/m.room.message/t1", json={"body": "hi"}).status_code == 200
        gate["open"] = False
        assert c.get("/_matrix/client/versions").status_code == 404


def test_the_instructions_name_only_the_owners_own_things():
    text = CM.connect_instructions("https://home.example.net:8443/", "reg-1", BOT, "ABC234")
    assert "https://home.example.net:8443/" in text and "reg-1" in text and BOT in text and "ABC234" in text
    assert "nothing leaves your machines" in text and "telegram" not in text.lower()
    assert "the address you use for OpenFist" in CM.connect_instructions("", "r", BOT, "C")


# ----------------------------------------------------------------------------- wired like every other owner seam -- and Telegram gone
def test_the_service_side_is_wired_like_every_other_owner_seam():
    assert "import channel\n" in MAIN and "COPY channel.py" in DOCKERFILE and "COPY channel_matrix.py" in DOCKERFILE
    assert '"__channel__": channel.run_step' in MAIN
    assert "channel.compile_channel(_og, host_tools_set)" in MAIN
    assert "channel.run_forever(" in MAIN and "_CHANNEL[\"stop\"]" in MAIN and "host_tools=" not in MAIN[MAIN.index("channel.run_forever("):MAIN.index("channel.run_forever(") + 600]
    assert "channel.FRONT_URL = " in MAIN and 'tls_info("")' in MAIN[MAIN.index("channel.FRONT_URL = "):MAIN.index("channel.FRONT_URL = ") + 200]
    # notifications are mirrored from the ONE chokepoint, nowhere else
    assert MAIN.count("channel.enqueue(") == 1
    hook = MAIN.index("channel.enqueue(")
    head = max(MAIN.rfind("\nasync def ", 0, hook), MAIN.rfind("\ndef ", 0, hook))
    assert MAIN[head + 1:].startswith("async def runner_execute_tool(")
    # the phone reaches the homeserver through the service's own front: the proxy, the well-known, both outside the login
    assert "channel_matrix.register_routes(app, lambda: channel.connected(str(get_memory_db_path())))" in MAIN
    CMSRC = io.open(REPO / "openfist-service" / "channel_matrix.py", encoding="utf-8").read()
    assert '"/_matrix/{path:path}"' in CMSRC and '"/.well-known/matrix/client"' in CMSRC
    mw = MAIN[MAIN.index("async def auth_middleware("):MAIN.index("async def auth_middleware(") + 1500]
    assert 'path.startswith("/_matrix/")' in mw and 'path.startswith("/.well-known/")' in mw
    proxy = CMSRC[CMSRC.index("async def matrix_proxy("):CMSRC.index("async def matrix_proxy(") + 1200]
    assert "if not _is_open():" in proxy and "await proxy_request(" in proxy   # closed until "connect my phone"; the pass-through refuses any server outside the stack
    assert "openfist-matrix" in __import__("llm_endpoints").INTERNAL_HOST_NAMES


def test_telegram_is_gone_from_every_side():
    for name, text in (("service", MAIN), ("host", HOST), ("runner", RUNNER), ("ui", UI), ("index", INDEX), ("compose", COMPOSE)):
        assert "telegram" not in text.lower(), name
        assert "channel_store_token" not in text and "channel_poll" not in text and "channel_token" not in text, name
    assert not (REPO / "host-control-agent" / "channel_telegram.py").exists()
    assert 'ALWAYS_AVAILABLE_HOST_TOOLS = ("file_search", "file_fetch", "folder_scan", "record_start", "record_status", "record_stop", "fleet_browse")' in MAIN
    assert 'ALWAYS_ALLOWED_HOST_TOOLS = {"file_search", "file_fetch", "folder_scan", "record_start", "record_status", "record_stop", "fleet_browse"}' in RUNNER
    assert "api.telegram.org" not in MAIN and "api.telegram.org" not in HOST
    # the one-time secret dialog stays, generic (kind `secret`), for a key the owner types once (the cloud lane)
    assert "kind === 'secret'" in UI and "function openSecretDialog" in UI and "secret: value" in UI
    assert 'id="secretFields"' in INDEX and 'id="secretValue"' in INDEX and 'type="password"' in INDEX[INDEX.index('id="secretFields"'):INDEX.index('id="secretFields"') + 900]


def test_the_homeserver_is_part_of_the_stack_and_federates_with_nobody():
    block = COMPOSE[re.search(r"^  openfist-matrix:\n", COMPOSE, re.M).start():re.search(r"^  openfist-voice:\n", COMPOSE, re.M).start()]
    assert re.search(r"image: matrixconduit/matrix-conduit:v\d+\.\d+\.\d+", block)         # pinned
    assert 'CONDUIT_ALLOW_FEDERATION: "false"' in block and 'CONDUIT_ALLOW_CHECK_FOR_UPDATES: "false"' in block
    assert 'CONDUIT_ALLOW_REGISTRATION: "true"' in block and "CONDUIT_REGISTRATION_TOKEN: ${OPENFIST_MATRIX_REGISTRATION_TOKEN" in block
    assert "CONDUIT_SERVER_NAME: ${OPENFIST_MATRIX_SERVER_NAME:-openfist.local}" in block and "matrix_data:/var/lib/matrix-conduit" in block
    assert "ports:" not in block                                                               # reachable only through the service's front
    assert "OPENFIST_MATRIX_URL: ${OPENFIST_MATRIX_URL:-http://openfist-matrix:6167}" in COMPOSE
    assert "OPENFIST_MATRIX_REGISTRATION_TOKEN=" in ENV_EXAMPLE and "OPENFIST_MATRIX_SERVER_NAME=" in ENV_EXAMPLE
    assert 'updates["OPENFIST_MATRIX_REGISTRATION_TOKEN"] = secrets.token_urlsafe(' in INSTALL   # the installer makes it; no manual step


def test_workflow_registry_knows_the_channel():
    import workflow_registry
    desc = workflow_registry.HOST_WORKFLOW_REGISTRY["channel.manage"]["description"]
    assert "telegram" not in desc.lower() and "connect my phone" in desc


def test_an_owner_phrase_is_never_small_talk():
    """Live (11cr.1): "brief me" took the conversational fast path. The small-talk gate asks the owner compilers first."""
    import openfist_main as mod
    assert mod.detect_conversational_goal("brief me") is True
    assert mod.compile_owner_workflow("brief me", set())["workflow"] == "owner.brief"
    assert mod.compile_owner_workflow("is my phone connected", set())["workflow"] == "channel.manage"
    assert mod.compile_owner_workflow("thanks!", set()) is None
    # 11fx: the owner phrase is decided once, and the small-talk gate (and every other early stage) respects it
    assert "_owner_phrase = not resume_source_state and compile_owner_workflow(goal, set(agent_host_tools())) is not None" in MAIN
    assert "not _owner_phrase and detect_conversational_goal(goal)" in MAIN
    assert "if missing_intake_field and (_skill_packs.match_skill(goal, SKILL_PACKS) or compile_owner_workflow(goal, set(agent_host_tools())) is not None)" in MAIN
