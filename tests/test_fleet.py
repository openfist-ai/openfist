"""11da -- the fleet: one stack, many machines (PLAN 10ag). Alex, 2026-10-02: "Go ahead and build the fleet feature",
and before it: "I don't want openfist to be hard coded to desk-pc, den-pc, game-server-1 or any other computer on my
network. This needs to be installable and useable on anyone's network."

Discovery is mDNS on the LAN (no scan, nothing leaves the building); pairing is a six-character code read on the
stack's window and typed on the joining machine; addressing is the owner's word ("on kitchen: ..."); a member is
reached through the one chokepoint with its own key and at its own profile; the ledger line names the machine.
"""
import ast
import asyncio
import io
import json
import os
import re
import sys
import types
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "host-control-agent"))
import fleet as F  # noqa: E402
import fleet_beacon as B  # noqa: E402
import ledger  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
RUNNER = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()
INSTALL = io.open(REPO / "scripts" / "install.py", encoding="utf-8").read()
FLEET_SRC = io.open(REPO / "openfist-service" / "fleet.py", encoding="utf-8").read()
BEACON_SRC = io.open(REPO / "host-control-agent" / "fleet_beacon.py", encoding="utf-8").read()


def _code_only(text):
    """Python source without its comments (history in a comment may name a machine; code never does)."""
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


@pytest.fixture(autouse=True)
def _clean_pending():
    F._PENDING.clear()
    F._CACHE.update({"at": 0.0, "rows": []})
    yield
    F._PENDING.clear()


# ----------------------------------------------------------------------------- the owner's phrases
@pytest.mark.parametrize("goal,expected", [
    ("which machines do you see", {"action": "see"}),
    ("What computers are on my network?", {"action": "see"}),
    ("list my machines", {"action": "list"}),
    ("fleet status", {"action": "list"}),
    ("who is in my fleet", {"action": "list"}),
    ("forget the machine kitchen", {"action": "forget", "name": "kitchen"}),
    ("remove the member den-pc", {"action": "forget", "name": "den-pc"}),
    ("make kitchen admin", {"action": "profile", "name": "kitchen", "profile": "admin_destructive"}),
    ("set laptop to observe only", {"action": "profile", "name": "laptop", "profile": "observe_only"}),
    ("make den-pc desktop assist", {"action": "profile", "name": "den-pc", "profile": "desktop_assist"}),
    # not the fleet's phrases
    ("which files do you see", None),
    ("restart the kitchen pc", None),
    ("forget my anthropic key", None),
    ("make me a sandwich", None),
])
def test_the_phrases(goal, expected):
    assert F.parse_request(goal) == expected


@pytest.mark.parametrize("goal,names,expected", [
    ("on kitchen: open the downloads folder", ["kitchen", "den-pc"], ("open the downloads folder", "kitchen")),
    ("On Kitchen, take a screenshot", ["kitchen"], ("take a screenshot", "kitchen")),
    ("kitchen: list the running processes", ["kitchen"], ("list the running processes", "kitchen")),
    ("tidy the downloads on den-pc", ["kitchen", "den-pc"], ("tidy the downloads", "den-pc")),
    ("take a screenshot on the kitchen pc.", ["kitchen"], ("take a screenshot", "kitchen")),
    # a word that merely looks like a machine stays in the request; an unknown name is not a machine
    ("open the downloads on laptop", ["kitchen"], ("open the downloads on laptop", "")),
    ("turn the lights on", ["kitchen"], ("turn the lights on", "")),
    ("on kitchen: open the downloads folder", [], ("on kitchen: open the downloads folder", "")),
    # the fleet's own phrases are never split
    ("forget the machine kitchen", ["kitchen"], ("forget the machine kitchen", "")),
])
def test_a_request_names_its_machine_or_stays_here(goal, names, expected):
    assert F.split_request(goal, names) == expected


# ----------------------------------------------------------------------------- members, profiles, the runner's address
def test_members_profiles_and_the_one_call_address(tmp_path):
    db = tmp_path / "m.db"
    assert F.members(db) == [] and F.member_names(db) == []
    F.upsert(db, "kitchen", "192.168.9.20", 8091, "k" * 32, "observe_only", "abc123def456", "windows")
    F._CACHE["at"] = 0.0
    assert F.member_names(db) == ["kitchen"]
    host = F.host_for(db, "Kitchen")
    assert host == {"url": "http://192.168.9.20:8091", "api_key": "k" * 32, "name": "kitchen", "profile": "observe_only"}
    assert F.host_for(db, "nobody") is None
    # the key never comes out through the public view
    assert "api_key" not in F.public(F.member(db, "kitchen"))
    # the stack refuses an act above the member's profile before anything leaves
    assert F.profile_refusal("observe_only", "process_list") == ""
    assert "above that machine's profile" in F.profile_refusal("observe_only", "file_delete")
    assert F.profile_refusal("admin_destructive", "process_kill") == ""
    assert F.profile_refusal("desktop_assist", "process_kill") != ""
    assert F.profile_refusal("", "process_list") != ""
    assert F.set_profile(db, "kitchen", "admin_destructive") and F.member(db, "kitchen")["profile"] == "admin_destructive"
    assert not F.set_profile(db, "kitchen", "god_mode")
    F.mark_seen(db, "kitchen", "")
    assert F.member(db, "kitchen")["last_seen_at"]
    assert F.forget(db, "kitchen") and not F.forget(db, "kitchen")
    F._CACHE["at"] = 0.0
    assert F.member_names(db) == []


def test_the_profile_mirror_equals_the_agents_own_sets():
    """The stack-side mirror of TRUST_PROFILE_TOOLSETS must be the agent's, or a member's refusal and the stack's disagree."""
    tree = ast.parse(HOST)
    sets = None
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else ([node.target] if isinstance(node, ast.AnnAssign) else [])
        if targets and any(isinstance(t, ast.Name) and t.id == "TRUST_PROFILE_TOOLSETS" for t in targets) and isinstance(node.value, ast.Dict):
            sets = {ast.literal_eval(k): (set(ast.literal_eval(v)) if not (isinstance(v, ast.Call)) else set()) for k, v in zip(node.value.keys, node.value.values)}
    assert sets is not None
    for prof in ("observe_only", "desktop_assist", "browser_operator", "file_crud"):
        assert F.PROFILE_TOOLS[prof] == sets[prof], prof
    assert F.PROFILE_TOOLS["admin_destructive"] == set().union(*[sets[p] for p in sets if p != "admin_destructive"], {"process_kill", "stack_control", "remote_restart"})
    assert "fleet_browse" in sets["observe_only"] and "fleet_browse" in sets["desktop_assist"]


# ----------------------------------------------------------------------------- pairing through the two routes
class _Doors:
    def __init__(self):
        self.opened = {}
        self.state = {}
        self.cleared = []
        self.reached = []

    def open(self, run_id, kind, prompt, **extra):
        self.opened[str(run_id)] = {"kind": kind, "prompt": prompt, **extra}
        self.state[str(run_id)] = "waiting"
        return self.opened[str(run_id)]

    def pending_state(self, run_id):
        return self.state.get(str(run_id), "")

    def clear(self, run_id):
        self.cleared.append(str(run_id))
        self.state.pop(str(run_id), None)

    async def reach(self, name):
        self.reached.append(name)
        return {"ok": True, "detail": ""}


def _app(tmp_path):
    doors = _Doors()
    app = FastAPI()
    F.register_routes(app, lambda: str(tmp_path / "m.db"), lambda req: "10.0.0.77", doors.open, doors.pending_state, doors.clear, doors.reach)
    return TestClient(app), doors


def test_a_machine_joins_with_the_code_the_owner_reads_and_hands_over_its_own_key(tmp_path):
    client, doors = _app(tmp_path)
    r = client.post("/api/fleet/join", json={"name": "Kitchen", "agent_version": "abc123def456", "profile": "desktop_assist", "address": "192.168.9.20"})
    assert r.status_code == 200 and r.json()["name"] == "Kitchen" and r.json()["expires_in"] == 300
    door = doors.opened["fleet:Kitchen"]
    assert door["kind"] == "fleet_join" and door["machine"] == "Kitchen"
    code = door["code"]
    assert re.fullmatch(r"[A-Z0-9]{6}", code) and code in door["prompt"] and "192.168.9.20" in door["prompt"] and "desktop assist" in door["prompt"]
    # a wrong code is counted, not fatal
    r = client.post("/api/fleet/join/confirm", json={"name": "Kitchen", "code": "WRONG1", "api_key": "k" * 32, "port": 8091})
    assert r.status_code == 403 and "4 tries left" in r.json()["detail"]
    # a short key is refused
    r = client.post("/api/fleet/join/confirm", json={"name": "Kitchen", "code": code, "api_key": "short", "port": 8091})
    assert r.status_code == 400
    # the right code, with the member's own key: paired, door closed, reach proven
    r = client.post("/api/fleet/join/confirm", json={"name": "Kitchen", "code": code.lower(), "api_key": "k" * 32, "port": 8091, "profile": "desktop_assist",
                                                     "agent_version": "abc123def456", "os": "windows", "address": "192.168.9.20"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] and body["reachable"] and body["member"]["name"] == "Kitchen" and body["member"]["address"] == "192.168.9.20" and body["member"]["port"] == 8091
    assert "api_key" not in body["member"]
    assert doors.cleared == ["fleet:Kitchen"] and doors.reached == ["Kitchen"]
    assert F.host_for(tmp_path / "m.db", "kitchen")["api_key"] == "k" * 32
    assert F.pending_names() == []
    # the members route is the public view
    r = client.get("/api/fleet/members")
    assert r.json()["members"][0]["name"] == "Kitchen" and r.json()["pending"] == []
    # a second confirm has nothing to confirm
    r = client.post("/api/fleet/join/confirm", json={"name": "Kitchen", "code": code, "api_key": "k" * 32})
    assert r.status_code == 404


def test_a_refused_expired_or_guessed_join_pairs_nothing(tmp_path):
    client, doors = _app(tmp_path)
    # the owner refuses on the door
    client.post("/api/fleet/join", json={"name": "intruder"})
    code = doors.opened["fleet:intruder"]["code"]
    doors.state["fleet:intruder"] = "abort"
    r = client.post("/api/fleet/join/confirm", json={"name": "intruder", "code": code, "api_key": "x" * 32})
    assert r.status_code == 403 and "refused" in r.json()["detail"] and F.members(tmp_path / "m.db") == []
    # five wrong guesses drop the request; the sixth finds nothing
    client.post("/api/fleet/join", json={"name": "guesser"})
    for i in range(5):
        r = client.post("/api/fleet/join/confirm", json={"name": "guesser", "code": "AAAAA%d" % i, "api_key": "x" * 32})
        assert r.status_code == 403
    assert "dropped" in r.json()["detail"]
    r = client.post("/api/fleet/join/confirm", json={"name": "guesser", "code": "AAAAA0", "api_key": "x" * 32})
    assert r.status_code == 404
    # time runs out
    client.post("/api/fleet/join", json={"name": "slow"})
    code = doors.opened["fleet:slow"]["code"]
    F._PENDING["slow"]["at"] -= F.JOIN_TTL + 1
    r = client.post("/api/fleet/join/confirm", json={"name": "slow", "code": code, "api_key": "x" * 32})
    assert r.status_code == 410
    # a stale door closes when the next machine asks
    client.post("/api/fleet/join", json={"name": "stale"})
    F._PENDING["stale"]["at"] -= F.JOIN_TTL + 1
    client.post("/api/fleet/join", json={"name": "fresh"})
    assert "fleet:stale" in doors.cleared and F.pending_names() == ["fresh"]
    # a name is letters, digits, '-', '_', '.' -- nothing else
    assert client.post("/api/fleet/join", json={"name": "../etc"}).status_code == 400
    assert client.post("/api/fleet/join", json={}).status_code == 400
    assert F.members(tmp_path / "m.db") == []


# ----------------------------------------------------------------------------- the owner's steps
class _Ports:
    def __init__(self, db, browse=None):
        self.db_path = str(db)
        self.browse = browse
        self.calls = []

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, args))
        return {"ok": True, "result": {"ok": True, "result": self.browse}}

    async def execute_on_machine(self, machine, tool, args, timeout):
        self.calls.append((machine, tool))
        return {"ok": True, "result": {"ok": True, "processes": []}}


def _run(step, ports):
    return asyncio.run(F.run_step({"tool": "__fleet__", "args": step}, {"inputs": step}, run_id="r1", ports=ports))


def test_the_owners_steps_see_list_forget_and_profile(tmp_path):
    db = tmp_path / "m.db"
    heard = {"ok": True, "listened_seconds": 3.0,
             "agents": [{"name": "kitchen", "addresses": ["192.168.9.20"], "port": 8091, "profile": "observe_only", "version": "abc123def456"},
                        {"name": "garage", "addresses": ["192.168.9.30"], "port": 8091, "profile": "desktop_assist", "version": "abc123def456"},
                        {"name": "stackbox", "addresses": ["192.168.9.10"], "port": 8091, "profile": "admin_destructive", "version": "abc123def456"}],
             "stacks": [{"name": "stackbox", "front": "https://192.168.9.10:8443/"}],
             "this_machine": {"name": "stackbox", "address": "192.168.9.10", "advertising": True, "beacon": ""}}
    F.upsert(db, "kitchen", "192.168.9.20", 8091, "k" * 32, "observe_only")
    ports = _Ports(db, heard)
    out = _run({"action": "see"}, ports)
    assert out["ok"] and ports.calls == [("fleet_browse", {"seconds": 3})]
    assert "Heard 3 agent(s) and 1 stack(s)" in out["summary"]
    assert "kitchen at 192.168.9.20:8091 (observe only, build abc123def456) -- a member" in out["summary"]
    assert "garage at 192.168.9.30:8091 (desktop assist, build abc123def456) -- NOT paired -- run install.py --join on it" in out["summary"]
    assert "stackbox at 192.168.9.10:8091 (admin destructive, build abc123def456) -- this stack's own agent" in out["summary"]
    assert "stack stackbox at https://192.168.9.10:8443/" in out["summary"]
    assert "Fleet: 1 member(s) -- kitchen (192.168.9.20:8091, observe only)" in out["summary"]
    # no ears
    out = _run({"action": "see"}, _Ports(db, {"ok": False, "detail": "the zeroconf package is not installed on this host; no ears for the fleet"}))
    assert not out["ok"] and "No ears for the fleet: the zeroconf package" in out["summary"]
    out = _run({"action": "unavailable", "tools": ["fleet_browse"]}, ports)
    assert not out["ok"] and "fleet_browse is not available" in out["summary"]
    # list / profile / forget
    out = _run({"action": "list"}, ports)
    assert out["ok"] and out["public"]["members"][0]["name"] == "kitchen" and "api_key" not in out["public"]["members"][0]
    out = _run({"action": "profile", "name": "kitchen", "profile": "admin_destructive"}, ports)
    assert out["ok"] and "kitchen is admin destructive on this stack's side now" in out["summary"] and "--profile admin_destructive" in out["summary"]
    assert F.member(db, "kitchen")["profile"] == "admin_destructive"
    out = _run({"action": "profile", "name": "nobody", "profile": "observe_only"}, ports)
    assert not out["ok"] and "No member called nobody" in out["summary"]
    assert F.brief_line(db) == "Fleet: 1 member(s) -- kitchen."
    F.mark_seen(db, "kitchen", "timed out")
    assert "Unreachable last time: kitchen" in F.brief_line(db)
    out = _run({"action": "forget", "name": "kitchen"}, ports)
    assert out["ok"] and "Forgot the machine kitchen" in out["summary"] and F.members(db) == [] and F.brief_line(db) == ""
    assert "this stack alone" in F.status_line(db)
    # reach goes through ports.execute_on_machine, addressed
    F.upsert(db, "kitchen", "192.168.9.20", 8091, "k" * 32, "observe_only")
    res = asyncio.run(F.reach(ports, db, "kitchen"))
    assert res == {"ok": True, "detail": ""} and ports.calls[-1] == ("kitchen", "process_list") and F.member(db, "kitchen")["last_seen_at"]
    assert asyncio.run(F.reach(types.SimpleNamespace(db_path=str(db)), db, "kitchen"))["ok"] is False


def test_compile_hands_the_phrase_to_the_fleet_step_and_the_ledger_names_the_machine(tmp_path):
    wf = F.compile_fleet("which machines do you see", {"fleet_browse", "screenshot"})
    assert wf["workflow"] == "fleet.manage" and wf["steps"] == [{"tool": "__fleet__", "args": {"action": "see"}}]
    assert F.compile_fleet("which machines do you see", {"screenshot"})["inputs"] == {"action": "unavailable", "tools": ["fleet_browse"]}
    assert F.compile_fleet("open the downloads folder", {"fleet_browse"}) is None
    db = tmp_path / "l.db"
    ledger.record_tool(db, "app_launch", {"name": "notepad"}, {"ok": True, "result": {"ok": True}}, run_id="7", machine="kitchen")
    ledger.record_tool(db, "app_launch", {"name": "notepad"}, {"ok": True, "result": {"ok": True}}, run_id="7")
    rows = ledger.recent(db, hours=1)
    assert rows[0]["target"] == "notepad" and rows[1]["target"] == "kitchen: notepad"


# ----------------------------------------------------------------------------- the beacon and the ears (fake zeroconf)
class _FakeInfo:
    def __init__(self, type_, name, addresses=None, port=0, properties=None, server=""):
        self.type, self.name, self.addresses, self.port, self.properties, self.server = type_, name, list(addresses or []), port, dict(properties or {}), server


class _FakeZeroconf:
    registered = []
    closed = 0
    heard = {}

    def register_service(self, info, allow_name_change=False):
        _FakeZeroconf.registered.append(info)

    def unregister_service(self, info):
        _FakeZeroconf.registered.remove(info)

    def close(self):
        _FakeZeroconf.closed += 1

    def get_service_info(self, type_, name, timeout=0):
        return _FakeZeroconf.heard.get((type_, name))


class _FakeBrowser:
    def __init__(self, zc, type_, listener):
        for (t, n) in list(_FakeZeroconf.heard):
            if t == type_:
                listener.add_service(zc, t, n)

    def cancel(self):
        pass


@pytest.fixture
def fake_zeroconf(monkeypatch):
    _FakeZeroconf.registered, _FakeZeroconf.closed, _FakeZeroconf.heard = [], 0, {}
    monkeypatch.setattr(B, "HAVE_ZEROCONF", True)
    monkeypatch.setattr(B, "Zeroconf", _FakeZeroconf)
    monkeypatch.setattr(B, "ServiceInfo", _FakeInfo)
    monkeypatch.setattr(B, "ServiceBrowser", _FakeBrowser)
    monkeypatch.setattr(B, "lan_address", lambda: "192.168.9.10")
    monkeypatch.setattr(B.time, "sleep", lambda s: None)
    monkeypatch.delenv("OPENFIST_FLEET_ADVERTISE", raising=False)
    monkeypatch.delenv("OPENFIST_FLEET_STACK", raising=False)
    monkeypatch.setenv("OPENFIST_FLEET_NAME", "stackbox")
    monkeypatch.setenv("OPENFIST_TLS_DOMAIN", "")
    monkeypatch.setenv("OPENFIST_TLS_PORT", "8443")
    yield
    B.BEACON.stop()


def test_the_stacks_agent_advertises_itself_and_the_stack_a_member_only_itself(fake_zeroconf, monkeypatch):
    beacon = B.Beacon()
    assert beacon.start(8091, "admin_destructive") and beacon.started
    types_ = sorted(i.type for i in _FakeZeroconf.registered)
    assert types_ == sorted([B.STACK_TYPE, B.AGENT_TYPE])
    agent = next(i for i in _FakeZeroconf.registered if i.type == B.AGENT_TYPE)
    assert agent.name == "stackbox._openfist-agent._tcp.local." and agent.port == 8091 and agent.server == "stackbox.local."
    props = B._untxt(agent.properties)
    assert props["name"] == "stackbox" and props["profile"] == "admin_destructive" and props["stack"] == "" and len(props["version"]) == 12
    stack = next(i for i in _FakeZeroconf.registered if i.type == B.STACK_TYPE)
    sp = B._untxt(stack.properties)
    assert sp["front"] == "https://192.168.9.10:8443/" and stack.port == 8443 and "ca_sha256" in sp
    beacon.stop()
    assert _FakeZeroconf.registered == [] and not beacon.started
    # a member advertises only its agent, naming the stack it answers to
    monkeypatch.setenv("OPENFIST_FLEET_STACK", "https://192.168.9.10:8443/")
    monkeypatch.setenv("OPENFIST_FLEET_NAME", "kitchen")
    member = B.Beacon()
    assert member.start(8091, "observe_only")
    assert [i.type for i in _FakeZeroconf.registered] == [B.AGENT_TYPE]
    assert B._untxt(_FakeZeroconf.registered[0].properties)["stack"] == "https://192.168.9.10:8443/"
    member.stop()
    # a public name wins over the LAN address in the front
    monkeypatch.delenv("OPENFIST_FLEET_STACK")
    monkeypatch.setenv("OPENFIST_TLS_DOMAIN", "fist.example.com")
    assert B.front_url() == "https://fist.example.com:8443/"
    # the owner can make a machine silent
    monkeypatch.setenv("OPENFIST_FLEET_ADVERTISE", "false")
    quiet = B.Beacon()
    assert not quiet.start(8091, "observe_only") and "OPENFIST_FLEET_ADVERTISE is off" in quiet.reason
    # the agent starts it off its event loop and waits for the stop
    monkeypatch.delenv("OPENFIST_FLEET_ADVERTISE")
    bg = B.Beacon()
    bg.start_in_background(8091, "observe_only").join(5)
    assert bg.started, bg.reason
    assert any(i.type == B.AGENT_TYPE for i in _FakeZeroconf.registered)
    bg.stop_in_background()
    assert not bg.started


def test_browse_reports_what_the_lan_says_as_facts_and_no_ears_is_not_an_error(fake_zeroconf, monkeypatch):
    import socket
    _FakeZeroconf.heard = {
        (B.AGENT_TYPE, "kitchen._openfist-agent._tcp.local."): _FakeInfo(B.AGENT_TYPE, "kitchen._openfist-agent._tcp.local.", [socket.inet_aton("192.168.9.20")], 8091,
                                                                            B._txt({"name": "kitchen", "port": "8091", "profile": "observe_only", "version": "abc123def456", "stack": ""})),
        (B.STACK_TYPE, "stackbox._openfist._tcp.local."): _FakeInfo(B.STACK_TYPE, "stackbox._openfist._tcp.local.", [socket.inet_aton("192.168.9.10")], 8443,
                                                                      B._txt({"name": "stackbox", "front": "https://192.168.9.10:8443/", "ca_sha256": "ab" * 32})),
    }
    out = B.handle("fleet_browse", {"seconds": 1})
    assert out["ok"] and out["listened_seconds"] == 1.0
    assert out["agents"] == [{"type": "agent", "service": "kitchen._openfist-agent._tcp.local.", "addresses": ["192.168.9.20"], "port": 8091,
                              "name": "kitchen", "profile": "observe_only", "version": "abc123def456", "stack": ""}]
    assert out["stacks"][0]["front"] == "https://192.168.9.10:8443/" and out["stacks"][0]["ca_sha256"] == "ab" * 32
    assert out["this_machine"]["name"] == "stackbox" and out["this_machine"]["address"] == "192.168.9.10"
    assert _FakeZeroconf.closed == 1
    monkeypatch.setattr(B, "HAVE_ZEROCONF", False)
    out = B.handle("fleet_browse", {})
    assert out["ok"] is False and "zeroconf" in out["detail"] and out["agents"] == []
    beacon = B.Beacon()
    assert not beacon.start(8091, "observe_only") and "pip install zeroconf" in beacon.reason
    with pytest.raises(ValueError):
        B.handle("fleet_dance", {})


def test_the_ca_fingerprint_and_the_agent_version_are_digests_of_what_is_on_disk(tmp_path):
    pem = "-----BEGIN CERTIFICATE-----\nAAEC\n-----END CERTIFICATE-----\n"
    import hashlib
    assert B.fingerprint_of_pem(pem) == hashlib.sha256(b"\x00\x01\x02").hexdigest()
    assert B.fingerprint_of_pem("") == ""
    ca = tmp_path / "tls" / "data" / "caddy" / "pki" / "authorities" / "local" / "root.crt"
    ca.parent.mkdir(parents=True)
    ca.write_text(pem)
    assert B.ca_fingerprint(tmp_path) == B.fingerprint_of_pem(pem)
    assert B.ca_fingerprint(tmp_path / "nowhere") == ""
    src = tmp_path / "host_control_main.py"
    src.write_bytes(b"print(1)\n")
    assert B.agent_version(src) == hashlib.sha256(b"print(1)\n").hexdigest()[:12]
    assert B.agent_version(tmp_path / "missing.py") == "unknown"
    assert B.agent_version() == hashlib.sha256((REPO / "host-control-agent" / "host_control_main.py").read_bytes()).hexdigest()[:12]


# ----------------------------------------------------------------------------- the runner carries the member's address for one call
def test_the_runner_sends_a_member_call_to_the_member_with_its_key_and_nothing_else_changes(monkeypatch):
    monkeypatch.setenv("OPENFIST_HOST_CONTROL_API_KEY", "stack-key")
    import importlib
    sys.path.insert(0, str(REPO / "openfist-runner"))
    R = importlib.import_module("runner_main")
    seen = []

    class _Resp:
        def __init__(self, url):
            self.url = url

        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True, "result": {"ok": True, "processes": []}}

    class _Client:
        def __init__(self, timeout=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, json=None, headers=None, content=None):     # 11fj.12: the exact bytes, so a signature can cover them
            seen.append((url, headers.get("x-openfist-api-key"), headers.get("x-openfist-via")))
            return _Resp(url)

    monkeypatch.setattr(R.httpx, "Client", _Client)
    monkeypatch.setattr(R, "HOST_CONTROL_ENABLED", True)
    monkeypatch.setattr(R, "HOST_CONTROL_API_KEY", "stack-key")
    monkeypatch.setattr(R, "HOST_CONTROL_URLS", ["http://stack-agent:8091"])
    monkeypatch.setattr(R, "ALLOWED_HOST_TOOLS", set(R.ALLOWED_HOST_TOOLS) | {"process_list"})
    out = R.run_host_tool(R.ToolRequest(tool="process_list", args={}, timeout_seconds=20, host={"url": "http://192.168.9.20:8091/", "api_key": "member-key", "name": "kitchen"}))
    assert out["ok"] and out["host_control_url"] == "http://192.168.9.20:8091"
    assert seen == [("http://192.168.9.20:8091/control", "member-key", "runner")]
    out = R.run_host_tool(R.ToolRequest(tool="process_list", args={}, timeout_seconds=20))
    assert seen[-1] == ("http://stack-agent:8091/control", "stack-key", "runner")
    # an unreachable member is named, not "all configured endpoints"
    class _Down(_Client):
        def post(self, url, json=None, headers=None, content=None):
            raise R.httpx.ConnectError("refused")
    monkeypatch.setattr(R.httpx, "Client", _Down)
    out = R.run_host_tool(R.ToolRequest(tool="process_list", args={}, host={"url": "http://192.168.9.20:8091", "api_key": "member-key", "name": "kitchen"}))
    assert not out["ok"] and "the fleet member kitchen did not answer" in out["error"]
    assert "fleet_browse" in R.ALWAYS_ALLOWED_HOST_TOOLS and "fleet_browse" in R.RELEASED_HOST_TOOLS


# ----------------------------------------------------------------------------- the installer's --join (fake network, fake owner)
def _install():
    import importlib.util
    spec = importlib.util.spec_from_file_location("openfist_install_fleet", REPO / "scripts" / "install.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_install_join_pairs_through_the_front_pins_the_ca_and_writes_only_the_fleet_keys(tmp_path, monkeypatch):
    inst = _install()
    monkeypatch.setattr(inst, "REPO", tmp_path)
    monkeypatch.delenv("OPENFIST_HOST_KEY_STORE", raising=False)      # 11fj.12: the stack's key lands in tmp_path, never a real store
    monkeypatch.setattr(inst, "FLEET_CA_PATH", tmp_path / "tls" / "stack-ca.crt")
    (tmp_path / ".env").write_text("OPENFIST_PORT=8080\n", encoding="utf-8")
    calls = []
    pem = "-----BEGIN CERTIFICATE-----\nAAEC\n-----END CERTIFICATE-----\n"
    fp = B.fingerprint_of_pem(pem)

    def fake_http(url, payload, ca_path, timeout=20.0, method="POST", insecure=False):
        calls.append((url, payload, str(ca_path) if ca_path else None, insecure))
        if url.endswith("openfist-root-ca.crt"):
            return 200, pem
        if url.endswith("api/fleet/join"):
            if ca_path is None:
                return 0, {"detail": "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"}
            return 200, {"ok": True, "name": payload["name"], "expires_in": 300}
        if url.endswith("api/fleet/join/confirm"):
            if payload["code"] != "ABC123":
                return 403, {"detail": "wrong code (4 tries left)"}
            return 200, {"ok": True, "member": {"name": payload["name"]}, "reachable": True}
        raise AssertionError(url)
    monkeypatch.setattr(inst, "fleet_http", fake_http)
    monkeypatch.setattr(inst, "ensure_venv", lambda *a, **k: None)
    monkeypatch.setattr(inst, "install_host_agent", lambda *a, **k: None)
    monkeypatch.setattr(inst, "supervise_native_services", lambda *a, **k: False)
    answers = iter(["wrong1", "abc123"])
    args = types.SimpleNamespace(join="https://192.168.9.10:8443", profile="desktop_assist", name="kitchen", ca_fingerprint=fp, no_start=True)
    report = inst.Report()
    code = inst.join_fleet(args, {"os": "windows"}, report, None, ask=lambda prompt: next(answers))
    assert code == 0, report.failed
    env = inst.parse_env((tmp_path / ".env").read_text(encoding="utf-8"))
    assert env["OPENFIST_FLEET_NAME"] == "kitchen" and env["OPENFIST_FLEET_STACK"] == "https://192.168.9.10:8443/"
    assert env["OPENFIST_HOST_CONTROL_TRUST_PROFILE"] == "desktop_assist" and env["OPENFIST_HOST_CONTROL_ENABLED"] == "true"
    assert len(env["OPENFIST_HOST_CONTROL_API_KEY"]) >= 32 and env["OPENFIST_PORT"] == "8080"
    assert env["OPENFIST_FLEET_STACK_CA"].endswith("stack-ca.crt") and (tmp_path / "tls" / "stack-ca.crt").read_text() == pem
    # the order: join (fails on the stack's own CA) -> CA fetched insecurely and FINGERPRINT-CHECKED -> join again -> confirm x2
    urls = [c[0].split("8443/")[1] for c in calls]
    assert urls == ["api/fleet/join", "openfist-root-ca.crt", "api/fleet/join", "api/fleet/join/confirm", "api/fleet/join/confirm"]
    assert calls[1][3] is True and all(c[3] is False for c in calls if not c[0].endswith(".crt"))
    confirm = calls[-1][1]
    # 11fj.12 (S14): the member mints a scoped key FOR its stack and sends that, never its master key
    assert confirm["api_key"].startswith("ofk_") and confirm["api_key"] != env["OPENFIST_HOST_CONTROL_API_KEY"]
    assert env["OPENFIST_FLEET_STACK_KEY_ID"] == confirm["api_key"].split("_")[1]
    assert confirm["code"] == "ABC123" and confirm["profile"] == "desktop_assist" and confirm["port"] == 8091
    assert "stack" not in json.dumps(confirm)   # the member's own key store minted it; the stack minted nothing
    stored = json.loads((tmp_path / "security" / "host-keys.json").read_text(encoding="utf-8"))["keys"]
    assert [k["id"] for k in stored] == [env["OPENFIST_FLEET_STACK_KEY_ID"]] and stored[0]["owner_words"] and not stored[0]["elevate"]
    assert any(c == "fleet" and s == inst.Report.OK for c, s, _ in report.rows)
    # a CA whose fingerprint does not match is not pinned and nothing joins
    calls.clear()
    (tmp_path / "tls" / "stack-ca.crt").unlink()
    args.ca_fingerprint = "00" * 32
    report = inst.Report()
    assert inst.join_fleet(args, {"os": "windows"}, report, None, ask=lambda p: "y") == 1
    assert not (tmp_path / "tls" / "stack-ca.crt").exists() and any("does not match" in d for _, _, d in report.failed)
    # with nothing advertised and no --ca-fingerprint the owner compares by eye; "n" joins nothing
    args.ca_fingerprint = ""
    report = inst.Report()
    assert inst.join_fleet(args, {"os": "windows"}, report, None, ask=lambda p: "n") == 1
    assert any("not confirmed" in d for _, _, d in report.failed)
    # a bad profile word is refused before anything is sent
    calls.clear()
    args.profile = "god"
    assert inst.join_fleet(args, {"os": "windows"}, inst.Report(), None) == 2 and calls == []


def test_install_join_by_name_listens_on_the_lan(tmp_path, monkeypatch):
    inst = _install()
    report = inst.Report()
    monkeypatch.setattr(inst, "fleet_discover", lambda venv, seconds=3.0: {"ok": True, "stacks": [{"name": "stackbox", "front": "https://192.168.9.10:8443", "ca_sha256": "ab" * 32}], "agents": []})
    assert inst.resolve_stack("StackBox", tmp_path / "python", report) == ("https://192.168.9.10:8443/", "ab" * 32)
    assert inst.resolve_stack("https://fist.example.com:8443", None, report) == ("https://fist.example.com:8443/", "")
    assert inst.resolve_stack("nowhere", tmp_path / "python", report) == ("", "") and any("no stack called nowhere" in d for _, _, d in report.failed)
    assert inst.resolve_stack("stackbox", None, inst.Report()) == ("", "")
    assert "--join" in INSTALL and "-AgentOnly" in INSTALL and "import ssl\n" in INSTALL


# ----------------------------------------------------------------------------- wiring: the one chokepoint, the routes, the launchers, no machine names
def test_the_service_side_is_wired_through_the_one_chokepoint():
    assert "import fleet\n" in MAIN and '"__fleet__": fleet.run_step' in MAIN and "fleet.compile_fleet(_og, host_tools_set)" in MAIN
    assert "fleet.split_request(goal, fleet.member_names(str(get_memory_db_path())))" in MAIN and "machine=_machine or None" in MAIN
    assert '_host = fleet.host_for(str(get_memory_db_path()), _machine)' in MAIN and 'fleet.profile_refusal(_host["profile"], safe_tool)' in MAIN
    assert 'body["host"] = {"url": _host["url"], "api_key": _host["api_key"], "name": _host["name"]}' in MAIN
    assert "machine=_machine)  # 11cc: the one door; 11da" in MAIN
    assert "execute_on_machine=fleet_execute_tool" in MAIN and "async def fleet_execute_tool(machine: str" in MAIN
    assert 'path.startswith("/api/fleet/join")' in MAIN and "fleet.register_routes(app, lambda: str(get_memory_db_path()), request_client_address, open_pending_input, pending_input_state, clear_pending_input" in MAIN
    assert "if not _machine else set()" in MAIN   # a member's answer is never served from the stack's cache
    assert "fleet_join" in ledger.TRAY_KINDS
    assert "COPY fleet.py" in io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()
    ui = io.open(REPO / "openfist-service" / "static" / "main-ui.js", encoding="utf-8").read()
    assert "if (kind === 'fleet_join') return openFleetJoinDialog(el, payload, runId);" in ui and "Refuse this machine" in ui
    import workflow_registry
    assert "fleet.manage" in workflow_registry.HOST_WORKFLOW_REGISTRY
    brief_src = io.open(REPO / "openfist-service" / "brief.py", encoding="utf-8").read()
    assert "fleet.brief_line(db_path)" in brief_src and 'str(b.get("fleet") or "")' in brief_src


def test_the_host_agent_has_the_beacon_the_ears_and_both_launchers_carry_the_keys():
    # the sync zeroconf API refuses to run inside the agent's live event loop (EventLoopBlocked, live 2026-10-02): own thread
    assert "import fleet_beacon" in HOST and "fleet_beacon.BEACON.start_in_background(DEFAULT_PORT, CURRENT_TRUST_PROFILE)" in HOST and "fleet_beacon.BEACON.stop_in_background()" in HOST
    assert "if tool in fleet_beacon.TOOLS:\n        return fleet_beacon.handle(tool, args)" in HOST
    assert '"fleet": {"name": fleet_beacon.machine_name()' in HOST
    assert "zeroconf==" in (REPO / "host-control-agent" / "requirements.txt").read_text(encoding="utf-8")
    ps1 = (REPO / "scripts" / "start-host-control.ps1").read_text(encoding="utf-8-sig")
    sh = (REPO / "scripts" / "start-host-control.sh").read_text(encoding="utf-8")
    for key in ("OPENFIST_FLEET_NAME", "OPENFIST_FLEET_STACK", "OPENFIST_FLEET_ADVERTISE", "OPENFIST_TLS_DOMAIN", "OPENFIST_TLS_PORT"):
        assert key in ps1 and key in sh, key
    assert "& $py deps_check.py requirements.txt" in ps1 and '"${PY}" deps_check.py requirements.txt' in sh   # 11fk.6: any new dependency installs itself on the next start
    svc = (REPO / "scripts" / "install-services.ps1").read_text(encoding="utf-8-sig")
    assert "[switch]$AgentOnly" in svc and 'Where-Object { $_.Name -eq "OpenFist Host Control" }' in svc
    assert "#OPENFIST_FLEET_STACK=" in (REPO / ".env.example").read_text(encoding="utf-8")


def test_no_machine_of_aarons_is_named_anywhere_in_the_fleet_or_the_wiring():
    """Alex, 2026-10-01: installable and usable on anyone's network. Names come from the install, the aliases or the owner's word."""
    code = (_code_only(MAIN) + _code_only(HOST) + _code_only(RUNNER) + _code_only(INSTALL) + FLEET_SRC + BEACON_SRC).lower()
    for name in ("desk-pc", "den-pc", "game-server-1"):
        assert name not in code, name
    assert "192.168.1." not in FLEET_SRC + BEACON_SRC
