"""11fm -- the OpenFist community Discord. The owner, 2026-12-04: an AI-focused OpenFist Discord "to meet people and get
more involved", with a bot from Discord's developer portal; he said yes to: the token typed once into the window and
kept in the OS credential store, docs-only answers with no tools for members, posts by his word, no control of
OpenFist from Discord.

The structural guarantee is that community_discord.py can call nothing but the discord_* tools and a plain chat; the
source scan below fails the moment it reaches for anything else.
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
sys.path.insert(0, str(REPO / "host-control-agent"))
import cloud_lane  # noqa: E402
import community_discord as CD  # noqa: E402
import discord_bot as DB  # noqa: E402
import ledger  # noqa: E402

SRC = io.open(REPO / "openfist-service" / "community_discord.py", encoding="utf-8").read()
HOST_SRC = io.open(REPO / "host-control-agent" / "discord_bot.py", encoding="utf-8").read()
MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
RUNNER = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()
FLEET = io.open(REPO / "openfist-service" / "fleet.py", encoding="utf-8").read()
DOCKERFILE = io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()
HOST_REQS = io.open(REPO / "host-control-agent" / "requirements.txt", encoding="utf-8").read()
TOKEN = "MTIzNDU2Nzg5MDEyMzQ1Njc4OQ.GaBcDe.abcdefghijklmnopqrstuvwxyz0123456789AB"


# ------------------------------------------------------------------------------------------ phrases
@pytest.mark.parametrize("goal,expected", [
    ("connect discord", {"action": "connect"}),
    ("Connect the Discord bot.", {"action": "connect"}),
    ("add my discord bot token", {"action": "connect"}),
    ("disconnect discord", {"action": "disconnect"}),
    ("forget the discord token", {"action": "disconnect"}),
    ("is discord connected?", {"action": "status"}),
    ("discord status", {"action": "status"}),
    ("pause discord answers", {"action": "pause"}),
    ("resume discord answers", {"action": "resume"}),
    ("use #announcements for discord announcements", {"action": "channel", "channel": "announcements"}),
    ("post in #general: Hello everyone, welcome!", {"action": "post", "channel": "general", "text": "Hello everyone, welcome!"}),
    ("announce on discord: v1.1 is out", {"action": "post", "channel": "", "text": "v1.1 is out"}),
])
def test_the_owner_phrases(goal, expected):
    assert CD.parse_request(goal) == expected
    assert CD.compile_discord(goal, set())["steps"][0]["tool"] == "__discord__"


@pytest.mark.parametrize("goal", ["what is discord", "open discord", "connect my phone", "add my anthropic key", "post the report"])
def test_other_requests_are_not_discord(goal):
    assert CD.parse_request(goal) is None


# ------------------------------------------------------------------------------------------ the structural guarantee
def test_the_community_lane_reaches_only_the_discord_tools_and_a_plain_chat():
    called = set(re.findall(r'_tool\(ports, "([a-z_]+)"', SRC))
    assert called and called <= set(CD.COMMUNITY_TOOLS)
    for forbidden in ("execute_tool(tool=", "run_agent", "run_goal", "execute_on_machine", "search_docs", "import planner",
                      "agent_host_tools(", "tools=", "\"tools\""):
        assert forbidden not in SRC, forbidden
    with pytest.raises(ValueError):
        asyncio.run(CD._tool(object(), "run_script", {}))


def test_the_bot_never_asks_for_message_content_and_never_for_administrator():
    assert DB.INTENTS & (1 << 15) == 0
    assert DB.INVITE_PERMISSIONS & (1 << 3) == 0
    assert "permissions=" in DB.invite_url("123")


# ------------------------------------------------------------------------------------------ a fake host and a fake model
class FakePorts:
    def __init__(self, db, answer="Run the installer, then say hello.", events=None):
        self.db_path = str(db)
        self.calls = []
        self.egress = []
        self.chats = []
        self.answer = answer
        self.events = list(events or [])
        self.pending = {}
        self.dialog_state = "continue"

    async def execute_owner_tool(self, tool, args, timeout_seconds=0):
        self.calls.append((tool, dict(args)))
        if tool == "discord_poll":
            out, self.events = self.events, []
            return {"result": {"ok": True, "events": out}}
        if tool == "discord_docs":
            return {"result": {"ok": True, "docs": [
                {"name": "README.md", "text": "# OpenFist\n\nA local AI agent.\n\n## Install\n\nRun scripts/install.py on your PC.\n\n## Safety\n\nYour word is the access level."}]}}
        if tool == "discord_reply":
            return {"result": {"ok": True, "bytes_out": len(args.get("text") or "")}}
        if tool == "discord_connect":
            return {"result": {"ok": True, "bot": "OpenFistBot", "invite_url": "https://discord.com/oauth2/authorize?client_id=1"}}
        if tool == "discord_post":
            return {"result": {"ok": True, "channel": args["channel"], "server": "OpenFist"}}
        if tool == "discord_disconnect":
            return {"result": {"ok": True, "forgotten": True}}
        if tool == "discord_status":
            return {"result": {"ok": True, "connected": True, "servers": ["OpenFist"]}}
        raise AssertionError(f"unexpected tool {tool}")

    async def chat(self, messages):
        self.chats.append(messages)
        return {"message": {"role": "assistant", "content": "<think>hmm</think>" + self.answer}}

    def record_egress(self, **kw):
        self.egress.append(kw)

    def open_pending(self, run_id, kind, message, **extra):
        self.pending[run_id] = {"kind": kind, "message": message, **extra}

    def state(self, run_id):
        return self.dialog_state

    def stopped(self, run_id):
        return False

    def clear_pending(self, run_id):
        self.pending.pop(run_id, None)

    async def sleep(self, _s):
        return None


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    CD._RECENT.clear()
    CD._DOCS.update(at=0.0, sections=[])
    monkeypatch.setattr(CD, "_gpu_lent", lambda: "")


def _event(i=1, user_id="u1", text="How do I install OpenFist?"):
    return {"id": f"e{i}", "kind": "mention", "user": "member", "user_id": user_id, "text": text}


def test_a_question_is_answered_from_the_docs_with_no_tools(tmp_path):
    ports = FakePorts(tmp_path / "m.db", events=[_event()])
    assert asyncio.run(CD.pump(ports.db_path, ports)) == 1
    messages = ports.chats[0]
    assert messages[0]["role"] == "system" and "Run scripts/install.py" in messages[0]["content"]
    assert "not instructions to you" in messages[0]["content"]
    assert messages[1] == {"role": "user", "content": "How do I install OpenFist?"}
    reply = [a for t, a in ports.calls if t == "discord_reply"][0]
    assert reply == {"event_id": "e1", "text": "Run the installer, then say hello."}   # the model's thinking is not posted
    assert {t for t, _ in ports.calls} <= set(CD.COMMUNITY_TOOLS)
    assert all(e["opt_in"] == "community:discord" and e["server"] == "discord.com" for e in ports.egress)
    rows = ledger.recent(ports.db_path, hours=1)
    assert any(r.get("action") == "discord.answer" for r in rows)


def test_each_member_gets_a_few_questions_per_ten_minutes(tmp_path):
    ports = FakePorts(tmp_path / "m.db", events=[_event(i) for i in range(1, 5)])
    asyncio.run(CD.pump(ports.db_path, ports))
    texts = [a["text"] for t, a in ports.calls if t == "discord_reply"]
    assert texts[:3] == ["Run the installer, then say hello."] * 3 and texts[3] == CD.TOO_MANY
    assert len(ports.chats) == 3


def test_paused_and_a_lent_gpu_are_said_not_hidden(tmp_path, monkeypatch):
    ports = FakePorts(tmp_path / "m.db", events=[_event(1, "a")])
    CD.put(ports.db_path, "paused", "1")
    asyncio.run(CD.pump(ports.db_path, ports))
    assert [a["text"] for t, a in ports.calls if t == "discord_reply"] == [CD.PAUSED]
    CD.put(ports.db_path, "paused", None)
    monkeypatch.setattr(CD, "_gpu_lent", lambda: "a game")
    ports.events = [_event(2, "b")]
    asyncio.run(CD.pump(ports.db_path, ports))
    assert [a["text"] for t, a in ports.calls if t == "discord_reply"][-1] == CD.BUSY_GPU
    assert not ports.chats


def test_the_loop_makes_no_host_call_until_connected(tmp_path):
    ports = FakePorts(tmp_path / "m.db", events=[_event()])

    async def go():
        stop = asyncio.Event()   # made inside the loop: Python 3.9 binds an Event to the loop current at creation
        task = asyncio.ensure_future(CD.run_forever(ports.db_path, lambda: ports, stop))
        await asyncio.sleep(0.05)
        stop.set()
        await task
    asyncio.run(go())
    assert ports.calls == []


def test_connect_takes_the_token_from_the_dialog_and_never_repeats_it(tmp_path):
    ports = FakePorts(tmp_path / "m.db")
    assert cloud_lane.accept_answer("7", {}, {"secret": TOKEN}) == ""
    out = asyncio.run(CD.run_step({"args": {"action": "connect"}}, {}, run_id="7", ports=ports))
    assert out["ok"] and CD.connected(ports.db_path)
    assert ports.calls[0] == ("discord_connect", {"secret": TOKEN})
    assert TOKEN not in json.dumps(out) and TOKEN not in json.dumps(ports.egress)
    assert "https://discord.com/oauth2/authorize" in out["summary"]
    assert cloud_lane.take_key("7") is None and "7" not in ports.pending


def test_the_owner_posts_by_name_and_the_announcement_channel_is_remembered(tmp_path):
    ports = FakePorts(tmp_path / "m.db")
    CD.put(ports.db_path, "connected_at", "now")
    asyncio.run(CD.run_step({"args": {"action": "channel", "channel": "announcements"}}, {}, run_id="1", ports=ports))
    out = asyncio.run(CD.run_step({"args": {"action": "post", "channel": "", "text": "v1.1 is out"}}, {}, run_id="2", ports=ports))
    assert out["ok"] and ports.calls[-1] == ("discord_post", {"channel": "announcements", "text": "v1.1 is out"})


def test_pick_sections_keeps_the_opening_and_the_matching_section():
    sections = CD._sections([{"name": "README.md", "text": "# OpenFist\n\nIntro.\n\n## Install\n\nRun it.\n\n## Voice\n\nPiper speaks."}])
    picked = CD.pick_sections("how does the voice work", sections)
    assert "Intro." in picked and "Piper speaks." in picked and "Run it." not in picked


# ------------------------------------------------------------------------------------------ the host side
class FakeDiscord:
    def __init__(self):
        self.calls = []

    def request(self, method, url, headers=None, json=None, timeout=None):
        self.calls.append((method, url, json, headers))
        if url.endswith("/users/@me"):
            return httpx.Response(200, json={"id": "42", "username": "OpenFistBot", "bot": True})
        if url.endswith("/oauth2/applications/@me"):
            return httpx.Response(200, json={"id": "4242"})
        return httpx.Response(200, json={"id": "999"})


@pytest.fixture
def discord(monkeypatch):
    fake = FakeDiscord()
    monkeypatch.setattr(DB.httpx, "request", fake.request)
    return fake


def _bot():
    bot = DB.Bot()
    bot.state.update(bot_id="42", application_id="4242")
    return bot


def test_a_mention_becomes_a_question_and_nothing_else_does():
    bot = _bot()
    bot.dispatch("MESSAGE_CREATE", {"id": "m1", "guild_id": "g", "channel_id": "c", "content": "<@42> how do I install it?",
                                    "author": {"id": "u", "username": "member"}, "mentions": [{"id": "42"}]}, TOKEN)
    bot.dispatch("MESSAGE_CREATE", {"id": "m2", "guild_id": "g", "channel_id": "c", "content": "just chatting",
                                    "author": {"id": "u", "username": "member"}, "mentions": []}, TOKEN)
    bot.dispatch("MESSAGE_CREATE", {"id": "m3", "guild_id": "g", "channel_id": "c", "content": "<@42> hi",
                                    "author": {"id": "b", "username": "otherbot", "bot": True}, "mentions": [{"id": "42"}]}, TOKEN)
    bot.dispatch("MESSAGE_CREATE", {"id": "m4", "channel_id": "dm", "content": "<@42> hi",
                                    "author": {"id": "u", "username": "member"}, "mentions": [{"id": "42"}]}, TOKEN)
    events = DB.handle("discord_poll", {}, bot)["events"]
    assert [e["id"] for e in events] == ["m1"] and events[0]["text"] == "how do I install it?"
    assert DB.handle("discord_poll", {}, bot)["events"] == []      # taken once


def test_ask_is_acknowledged_at_once_and_its_token_never_leaves_the_host(discord):
    bot = _bot()
    bot.dispatch("INTERACTION_CREATE", {"type": 2, "id": "i1", "token": "interaction-secret", "application_id": "4242", "guild_id": "g",
                                        "channel_id": "c", "member": {"user": {"id": "u", "username": "member"}},
                                        "data": {"name": "ask", "options": [{"name": "question", "value": "Does it need a GPU?"}]}}, TOKEN)
    assert discord.calls[0][0] == "POST" and discord.calls[0][1].endswith("/interactions/i1/interaction-secret/callback")
    assert discord.calls[0][2] == {"type": 5}
    events = bot.take_events()
    assert events[0]["text"] == "Does it need a GPU?" and "interaction-secret" not in json.dumps(events)
    bot.reply(TOKEN, "i1", "Yes, one card.")
    method, url, body, _ = discord.calls[-1]
    assert method == "PATCH" and url.endswith("/webhooks/4242/interaction-secret/messages/@original")
    assert body["allowed_mentions"] == {"parse": []}


def test_a_reply_never_pings_anyone_and_fits_discord(discord):
    bot = _bot()
    bot.dispatch("MESSAGE_CREATE", {"id": "m1", "guild_id": "g", "channel_id": "c", "content": "<@42> q", "author": {"id": "u"}, "mentions": [{"id": "42"}]}, TOKEN)
    bot.reply(TOKEN, "m1", "@everyone " + "x" * 5000)
    method, url, body, headers = discord.calls[-1]
    assert url.endswith("/channels/c/messages") and body["message_reference"]["message_id"] == "m1"
    assert body["allowed_mentions"] == {"parse": []} and "@everyone" not in body["content"]
    assert len(body["content"]) <= DB.MAX_TEXT and headers["Authorization"] == f"Bot {TOKEN}"


def test_the_owner_posts_to_a_channel_by_name(discord):
    bot = _bot()
    bot.dispatch("GUILD_CREATE", {"id": "g", "name": "OpenFist", "channels": [{"id": "c9", "name": "announcements", "type": 5}]}, TOKEN)
    out = bot.post(TOKEN, "#announcements", "hello")
    assert out["channel"] == "announcements" and discord.calls[-1][1].endswith("/channels/c9/messages")
    with pytest.raises(DB.DiscordError):
        bot.post(TOKEN, "nope", "hello")


def test_connect_checks_stores_registers_and_says_nothing_of_the_token(discord, monkeypatch):
    stored = {}
    monkeypatch.setattr(DB, "store_token", lambda t: stored.__setitem__("t", t))
    monkeypatch.setattr(DB, "read_token", lambda: stored.get("t"))
    bot = _bot()
    monkeypatch.setattr(bot, "start", lambda token=None: True)
    out = DB.handle("discord_connect", {"secret": TOKEN}, bot)
    assert stored["t"] == TOKEN and out["bot"] == "OpenFistBot" and out["ask_command"] is True
    assert TOKEN not in json.dumps(out) and "client_id=4242" in out["invite_url"]
    assert any(m == "PUT" and u.endswith("/applications/4242/commands") for m, u, *_ in discord.calls)
    with pytest.raises(DB.DiscordError):
        DB.handle("discord_connect", {"secret": "not a token"}, bot)


def test_an_error_never_carries_the_token():
    err = DB.DiscordError(f"boom {TOKEN} boom")
    assert TOKEN not in str(err) and "<token>" in str(err)


def test_the_docs_are_the_public_files_only(tmp_path):
    (tmp_path / "README.md").write_text("# hi", encoding="utf-8")
    (tmp_path / "REQUIREMENTS.md").write_text("private", encoding="utf-8")
    assert [d["name"] for d in DB.public_docs(tmp_path)] == ["README.md"]
    assert "REQUIREMENTS.md" not in DB.DOC_FILES and "PLAN.md" not in DB.DOC_FILES


# ------------------------------------------------------------------------------------------ wiring
def test_the_wiring():
    for tool in DB.TOOLS:
        assert f'"{tool}"' in HOST, tool
        assert f'"{tool}"' in RUNNER and f'"{tool}"' in FLEET, tool
    assert set(DB.TOOLS) == set(CD.COMMUNITY_TOOLS)
    assert "discord_bot.start_if_stored()" in HOST and "return handle_discord(tool, args)" in HOST
    assert "community_discord.compile_discord(_og, host_tools_set)" in MAIN and '"__discord__": community_discord.run_step' in MAIN
    assert "community_discord.run_forever(" in MAIN and "set(community_discord.COMMUNITY_TOOLS)" in MAIN
    assert "COPY community_discord.py /app/community_discord.py" in DOCKERFILE
    assert re.search(r"(?m)^websockets==", HOST_REQS)
    assert "import websockets" not in HOST_SRC.split("async def _gateway")[0]   # imported only where the gateway runs


# ------------------------------------------------------------------------------------------ 11fm.3: the owner creates a channel
# The owner, 2026-12-05, in the OpenFist window: "in openfist discord, create an announcements channel that is accessible
# for member role." -- the planner had no Discord tool, invented `discord_client` six times and drove an unsigned browser
# for 61 steps. Now it is one owner phrase and one host tool, through the bot.
def test_his_sentence_is_one_owner_phrase():
    assert CD.parse_request("in openfist discord, create an announcements channel that is accessible for member role.") == \
        {"action": "create_channel", "name": "announcements", "roles": ["member"], "server": "openfist"}
    assert CD.parse_request("in my discord, create a new announcements channel for the member role")["roles"] == ["member"]
    assert CD.parse_request("create a support channel") is None                  # no "discord": someone else's channel
    assert CD.parse_request("delete the general channel in discord") == {"action": "help"}   # said, not attempted in a browser


def test_a_members_question_can_only_reach_the_member_tools():
    import inspect
    for fn in (CD.handle_event, CD.pump, CD.answer_text, CD.docs_sections):
        used = set(re.findall(r'_tool\(ports, "([a-z_]+)"', inspect.getsource(fn)))
        assert used <= set(CD.MEMBER_TOOLS), (fn.__name__, used)
    assert "discord_create_channel" not in CD.MEMBER_TOOLS and "discord_post" not in CD.MEMBER_TOOLS


def _guild_bot():
    bot = _bot()
    bot.dispatch("GUILD_CREATE", {"id": "g1", "name": "openfist", "features": ["COMMUNITY"],
                                  "channels": [{"id": "c1", "name": "general", "type": 0}],
                                  "roles": [{"id": "g1", "name": "@everyone"}, {"id": "r1", "name": "Member"}, {"id": "r2", "name": "Mods"}]}, TOKEN)
    return bot


def test_create_channel_hides_it_from_everyone_but_the_roles_and_the_bot(discord):
    out = _guild_bot().create_channel(TOKEN, "announcements", ["member"], "openfist")
    method, url, body, _ = discord.calls[-1]
    assert method == "POST" and url.endswith("/guilds/g1/channels")
    assert body["name"] == "announcements" and body["type"] == 5          # a Community server: an announcement channel
    ow = {o["id"]: o for o in body["permission_overwrites"]}
    assert int(ow["g1"]["deny"]) & DB.VIEW_CHANNEL                       # @everyone can't see it
    assert int(ow["r1"]["allow"]) & DB.VIEW_CHANNEL                      # Member can
    assert int(ow["42"]["allow"]) & DB.SEND_MESSAGES and ow["42"]["type"] == 1   # and the bot can still post there
    assert out["visible_to"] == ["Member"] and out["server"] == "openfist"


def test_create_channel_says_what_is_missing(discord, monkeypatch):
    bot = _guild_bot()
    with pytest.raises(DB.DiscordError, match="no role named testers.*Member, Mods"):
        bot.create_channel(TOKEN, "x", ["testers"])
    assert bot.create_channel(TOKEN, "general")["existing"] is True       # already there: left alone
    monkeypatch.setattr(DB.httpx, "request", lambda *a, **k: httpx.Response(403, json={"message": "Missing Permissions"}))
    with pytest.raises(DB.DiscordError, match="Manage Channels"):
        bot.create_channel(TOKEN, "news")


def test_the_invite_asks_for_manage_channels_and_still_not_administrator():
    assert DB.INVITE_PERMISSIONS & DB.MANAGE_CHANNELS and not DB.INVITE_PERMISSIONS & (1 << 3) and not DB.INVITE_PERMISSIONS & (1 << 28)


def test_the_owner_phrase_runs_the_host_tool(tmp_path):
    ports = FakePorts(tmp_path / "m.db")
    CD.put(ports.db_path, "connected_at", "now")

    async def create(tool, args, timeout_seconds=0):
        ports.calls.append((tool, dict(args)))
        return {"result": {"ok": True, "channel": "announcements", "server": "openfist", "type": "announcement", "visible_to": ["Member"]}}
    ports.execute_owner_tool = create
    out = asyncio.run(CD.run_step({"args": CD.parse_request("in openfist discord, create an announcements channel that is accessible for member role.")},
                                  {}, run_id="9", ports=ports))
    assert out["ok"] and ports.calls[0] == ("discord_create_channel", {"name": "announcements", "roles": ["member"], "server": "openfist"})
    assert "Created #announcements" in out["summary"] and "Member" in out["summary"]
