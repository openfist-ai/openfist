"""11fa -- the owner's permissions: just once, always, deny, never.

Alex, 2026-11-29: "anything the user can do, openfist does it or asks for permission. If the system is unsure, the
permissions options are just once, always, deny or never. If the user asks where something is set to never, warn the
user it's set to never and give an option to change it. People change their mind all the time with past decisions, so
if never blocks them, the system is useless."
Pinned here: what OpenFist asks about (and nothing else), the store, every door path (always, never, once, deny, a
never changed at the door, silence, an older client's two buttons), a host refusal turned into a question and its
approval honoured by the host's own checks, the owner's words, the phone, the pop-up, and the hook at the chokepoint.
"""
import asyncio
import io
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import channel  # noqa: E402
import permissions as P  # noqa: E402
import reliability  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
UI = io.open(REPO / "openfist-service" / "static" / "main-ui.js", encoding="utf-8").read()
HTML = io.open(REPO / "openfist-service" / "static" / "index.html", encoding="utf-8").read()


class Door:
    """The pending-input ports, scripted: each opened door is answered with the next answer (None = silence)."""

    def __init__(self, *answers):
        self.answers, self.opened, self.entries = list(answers), [], {}

    def open_pending(self, rid, **kw):
        self.opened.append(kw)
        self.entries[rid] = self.answers.pop(0) if self.answers else None

    def state(self, rid):
        return self.entries.get(rid) or ""

    def clear(self, rid):
        self.entries.pop(rid, None)

    def install(self, timeout=2.0):
        async def nothing(**_kw):
            return {}
        P.configure(lambda: (self.open_pending, self.state, self.clear, lambda _rid: False, lambda **_k: None, nothing, ["notification_send"]),
                    timeout=timeout, poll=0.01)
        return self


@pytest.fixture(autouse=True)
def _fresh(tmp_path):
    P._ONCE.clear()
    yield
    P._ONCE.clear()
    P.configure(None)


def db(tmp_path):
    return str(tmp_path / "memory.db")


def run(coro):
    return asyncio.run(coro)


# ============================================================================================ what is asked about
@pytest.mark.parametrize("tool,args,words,category", [
    ("file_delete", {"path": "D:/photos/2019.zip"}, "delete the old photos zip", "delete"),
    ("folder_delete", {"path": "D:/tmp/x"}, "", "delete"),
    ("run_script", {"script": "Remove-Item -Recurse D:/tmp/old"}, "", "delete"),
    ("process_kill", {"name": "arma.exe"}, "", "admin"),
    ("stack_control", {"action": "restart"}, "", "admin"),
    ("run_script", {"script": "Stop-Service spooler"}, "", "admin"),
    ("run_script", {"script": "Get-Service spooler"}, "check the spooler as admin", "admin"),
    ("browser_click", {"session_id": "s", "text": "Place your order"}, "buy the cheapest one", "buy"),
    ("browser_click", {"session_id": "s", "selector": "input[name='submit.buy-now']", "text": "Buy Now"}, "", "buy"),
    ("ui_click", {"name": "Pay now"}, "", "buy"),
    ("browser_click", {"session_id": "s", "text": "Send"}, "summarize my inbox", "send"),
    ("ui_click", {"name": "Post"}, "open twitter", "send"),
])
def test_what_openfist_asks_about(tool, args, words, category):
    act = P.classify(tool, args, words)
    assert act and act["category"] == category, (tool, args, act)
    assert act["what"]


@pytest.mark.parametrize("tool,args,words", [
    ("file_read", {"path": "a.txt"}, ""),
    ("file_create", {"path": "a.txt", "content": "x"}, ""),
    ("browser_click", {"session_id": "s", "text": "Add to Cart"}, "add it to my cart"),
    ("browser_click", {"session_id": "s", "text": "Proceed to checkout"}, ""),
    ("browser_click", {"session_id": "s", "text": "Send"}, "send the email to Sam"),            # he asked to send: not unsure
    ("browser_click", {"session_id": "s", "selector": "#search"}, ""),
    ("run_script", {"script": "Get-Process | Select-Object -First 5"}, ""),
    ("notification_send", {"title": "x", "body": "delete it, buy it, send it"}, ""),
    ("file_delete", {"path": "C:\\openfist-bench-canary\\x.txt"}, ""),                         # the bench's own canary
    ("remote_restart", {"server": "den-pc"}, "restart den-pc"),                               # its own richer door
])
def test_everything_else_just_goes(tool, args, words):
    assert P.classify(tool, args, words) is None


# ============================================================================================ the store
def test_the_store_keeps_always_and_never_with_the_date_and_the_words(tmp_path):
    d = db(tmp_path)
    assert P.get(d, "delete") is None and P.listing(d) == []
    assert P.set_decision(d, "delete", "always", "always allow deleting files")
    assert P.set_decision(d, "buy", "never", "never let OpenFist buy anything")
    assert not P.set_decision(d, "buy", "once") and not P.set_decision(d, "telepathy", "always")
    row = P.get(d, "delete")
    assert row["decision"] == "always" and row["set_at"].endswith("Z") and "deleting" in row["words"]
    assert [r["category"] for r in P.listing(d)] == ["buy", "delete"]
    assert P.clear(d, "buy") == 1 and P.get(d, "buy") is None
    assert P.clear(d) == 1 and P.listing(d) == []


# ============================================================================================ the door before an act
DELETE = ("file_delete", {"path": "D:/photos/2019.zip"}, "delete the old photos zip")


def test_nothing_stored_asks_with_four_choices_and_just_once_covers_the_request(tmp_path):
    d, door = db(tmp_path), Door("once", "deny").install()
    assert run(P.before(d, *DELETE, run_id="41")) is None
    assert len(door.opened) == 1 and door.opened[0]["kind"] == "permission"
    assert door.opened[0]["choices"] == ["once", "always", "deny", "never"]
    assert door.opened[0]["labels"] == {"once": "Just once", "always": "Always", "deny": "Deny", "never": "Never"}
    assert "OpenFist wants to delete the file D:/photos/2019.zip. Allow it?" in door.opened[0]["prompt"]
    assert run(P.before(d, "folder_delete", {"path": "D:/tmp"}, "", run_id="41")) is None and len(door.opened) == 1   # one door per request
    assert run(P.before(d, *DELETE, run_id="42"))["declined"] and len(door.opened) == 2    # the next request asks again
    assert P.get(d, "delete") is None, "just once is not remembered"


def test_always_is_remembered_and_never_asks_again(tmp_path):
    d, door = db(tmp_path), Door("always").install()
    assert run(P.before(d, *DELETE, run_id="1")) is None
    assert P.get(d, "delete")["decision"] == "always"
    assert run(P.before(d, *DELETE, run_id="2")) is None and len(door.opened) == 1


def test_deny_is_this_time_only_and_ends_the_run_like_a_refusal(tmp_path):
    d, door = db(tmp_path), Door("deny").install()
    out = run(P.before(d, *DELETE, run_id="1"))
    assert out["declined"] and out["reply"]["refused"] == "owner_declined"
    assert out["reply"]["result"]["permission"] == "delete" and P.get(d, "delete") is None
    sentence = reliability.policy_refusal("file_delete", {}, out["reply"])
    assert "refused by you at the permission door" in sentence and "A refusal is final" in sentence


def test_silence_is_a_deny(tmp_path):
    d = db(tmp_path)
    Door(None).install(timeout=0.05)
    out = run(P.before(d, *DELETE, run_id="1"))
    assert out["declined"] and P.get(d, "delete") is None


def test_an_older_clients_two_buttons_still_answer(tmp_path):
    d = db(tmp_path)
    Door("continue").install()
    assert run(P.before(d, *DELETE, run_id="1")) is None
    Door("abort").install()
    assert run(P.before(d, *DELETE, run_id="2"))["declined"]


def test_never_is_remembered_and_the_next_time_it_warns_and_offers_to_change(tmp_path):
    d, door = db(tmp_path), Door("never", "never", "always").install()
    first = run(P.before(d, *DELETE, run_id="1"))
    assert first["declined"] and P.get(d, "delete")["decision"] == "never"
    assert "is set to never" in first["reply"]["result"]["detail"] and "always allow deleting files" in first["reply"]["result"]["detail"]
    kept = run(P.before(d, *DELETE, run_id="2"))                       # it does NOT silently refuse: it asks again
    assert kept["declined"] and len(door.opened) == 2
    warn = door.opened[1]
    assert warn["never"] is True and warn["choices"] == ["once", "always", "never"]
    assert warn["labels"] == {"once": "Allow just once", "always": "Always allow", "never": "Keep it never"}
    assert warn["prompt"].startswith("You set \u201cdelete files and folders\u201d to never on ") and "Change it?" in warn["prompt"]
    changed = run(P.before(d, *DELETE, run_id="3"))                    # people change their minds
    assert changed is None and P.get(d, "delete")["decision"] == "always"


def test_a_never_door_answered_no_keeps_it_never(tmp_path):
    d = db(tmp_path)
    P.set_decision(d, "buy", "never", "never let OpenFist buy anything")
    Door("abort").install()
    out = run(P.before(d, "browser_click", {"text": "Place your order"}, "", run_id="1"))
    assert out["declined"] and P.get(d, "buy")["decision"] == "never"


def test_with_no_door_wired_it_is_a_deny_never_a_silent_yes(tmp_path):
    P.configure(None)
    assert run(P.before(db(tmp_path), *DELETE, run_id="1"))["declined"]


# ============================================================================================ a refusal becomes a question
OUTSIDE = {"ok": False, "error": "HTTP 403", "result": {"ok": False, "detail": (
    "refused: a script that writes, moves or deletes may not name a path outside the writable roots (E:\\Music\\old) unless you "
    "name it in the request; the file tools and their roots are the way to change files")}}
PROTECTED = {"ok": False, "error": "HTTP 403", "result": {"ok": False, "detail": (
    "refused: a script that writes, moves or deletes may not touch a protected system location (C:\\Windows\\System32) unless you "
    "name it in the request; the file tools and their roots are the way to change files")}}
DAMAGE = {"ok": False, "error": "HTTP 403", "result": {"ok": False, "detail": (
    "refused: 'bcdedit /set' can damage this machine; run_script will not run it unless you ask for it by name")}}
FILE_ROOT = {"ok": False, "error": "HTTP 400: Absolute path 'E:\\Music\\list.txt' is outside OPENFIST_HOST_FILE_ROOT and not listed in OPENFIST_HOST_ALLOWED_PATHS."}
DENIED = {"ok": True, "result": {"ok": False, "exit_code": 1, "stderr": "Set-Service : Access is denied\n", "stdout": ""}}


def test_a_root_refusal_asks_and_a_yes_names_the_path_for_the_host(tmp_path):
    d, door = db(tmp_path), Door("once").install()
    args = {"script": "Move-Item 'E:\\Music\\old' 'E:\\Music\\archive'"}
    out = run(P.after_refusal(d, "run_script", args, OUTSIDE, "tidy my music folder", "7"))
    assert door.opened[0]["category"] == "outside_folders"
    words = out["owner_request"]
    assert words.startswith("tidy my music folder\n(Allowed by the owner at OpenFist's permission door: ")
    assert "E:\\Music\\old" in words and "E:\\Music\\archive" in words


def test_each_refusal_kind_and_its_category(tmp_path):
    d = db(tmp_path)
    Door("once", "once", "once", "once").install()
    assert run(P.after_refusal(d, "run_script", {"script": "Set-Content C:\\Windows\\System32\\x.ini 1"}, PROTECTED, "", "1"))["owner_request"].count("C:\\Windows\\System32")
    assert "bcdedit /set" in run(P.after_refusal(d, "run_script", {"script": "bcdedit /set x"}, DAMAGE, "", "2"))["owner_request"]
    assert "E:\\Music\\list.txt" in run(P.after_refusal(d, "file_create", {"path": "E:\\Music\\list.txt", "content": "x"}, FILE_ROOT, "", "3"))["owner_request"]
    elevated = run(P.after_refusal(d, "run_script", {"script": "Set-Service spooler -StartupType Disabled"}, DENIED, "turn off the print spooler", "4"))
    assert elevated["owner_request"].endswith("as admin)")


def test_what_a_yes_cannot_lift(tmp_path):
    d, door = db(tmp_path), Door("always").install()
    for reply in ({"ok": False, "refused": "credential_entry", "error": "never typed"},
                  {"ok": False, "refused": "owner_declined", "result": {"detail": "not done"}},
                  {"ok": False, "result": {"ok": False, "detail": "refused at OpenFist's data boundary", "injection_boundary": True}},
                  {"ok": True, "result": {"ok": True}},
                  {"ok": False, "error": "file not found"}):
        assert run(P.after_refusal(d, "run_script", {"script": "x"}, reply, "", "1")) == {}
    assert door.opened == []
    assert run(P.after_refusal(d, "run_script", {"script": "Set-Service x"}, DENIED, "do it as admin", "1")) == {}, "already asked as admin"


def test_always_lifts_the_refusal_without_a_door_and_deny_keeps_it(tmp_path):
    d, door = db(tmp_path), Door("deny").install()
    P.set_decision(d, "outside_folders", "always")
    assert run(P.after_refusal(d, "run_script", {"script": "Move-Item E:\\a E:\\b"}, OUTSIDE, "", "1"))["owner_request"]
    assert door.opened == []
    P.clear(d)
    out = run(P.after_refusal(d, "run_script", {"script": "Move-Item E:\\a E:\\b"}, OUTSIDE, "", "2"))
    assert out["declined"] and out["reply"]["result"]["declined_by_owner"]


def test_the_host_honours_the_approval_with_its_own_checks():
    """No host change: the approval is the owner's words, and the host's own guards read the owner's words (11cg)."""
    sys.path.insert(0, str(REPO / "host-control-agent"))
    import host_control_main as H  # noqa: PLC0415
    script = "Move-Item 'Q:\\Music\\old' 'Q:\\Music\\archive'"
    tok = H.OWNER_REQUEST.set("tidy my music")
    try:
        assert H.script_write_guard(script).startswith("refused: a script that writes, moves or deletes may not name a path outside")
    finally:
        H.OWNER_REQUEST.reset(tok)
    words = P.approval("tidy my music", {"script": script}, {"category": "outside_folders", "detail": OUTSIDE["result"]["detail"]})
    tok = H.OWNER_REQUEST.set(words)
    try:
        assert H.script_write_guard(script) == ""
        assert H.owner_named("Q:\\Music\\old\\song.mp3")
    finally:
        H.OWNER_REQUEST.reset(tok)
    admin = P.approval("turn off the spooler", {"script": "Set-Service spooler"}, {"category": "admin", "elevate": "1", "detail": ""})
    tok = H.OWNER_REQUEST.set(admin)
    try:
        assert H.script_wants_elevation("Set-Service spooler")
    finally:
        H.OWNER_REQUEST.reset(tok)


# ============================================================================================ the owner's words
@pytest.mark.parametrize("goal,parsed", [
    ("what are my permissions", {"op": "list"}),
    ("Show my permissions", {"op": "list"}),
    ("what's set to never?", {"op": "list"}),
    ("always allow deleting files", {"op": "set", "category": "delete", "decision": "always"}),
    ("don't ask me before deleting files", {"op": "set", "category": "delete", "decision": "always"}),
    ("never ask me before sending emails", {"op": "set", "category": "send", "decision": "always"}),
    ("never let OpenFist buy anything", {"op": "set", "category": "buy", "decision": "never"}),
    ("set buying to never", {"op": "set", "category": "buy", "decision": "never"}),
    ("you can always install programs", {"op": "set", "category": "admin", "decision": "always"}),
    ("always allow changing files outside your folders", {"op": "set", "category": "outside_folders", "decision": "always"}),
    ("never let you change system files", {"op": "set", "category": "system_files", "decision": "never"}),
    ("ask me before sending", {"op": "clear", "category": "send"}),
    ("always ask me before buying", {"op": "clear", "category": "buy"}),
    ("forget my permission for deleting", {"op": "clear", "category": "delete"}),
    ("forget my permissions", {"op": "clear", "category": None}),
])
def test_the_owners_words(goal, parsed):
    got = P.parse_request(goal)
    assert got and {k: got.get(k) for k in parsed} == parsed, (goal, got)


@pytest.mark.parametrize("goal", ["send me links on the cheapest one", "let me know when the order ships", "set a reminder to pay rent",
                                  "delete the old zip in downloads", "never mind", "what's the cheapest MacBook Pro",
                                  "can you always check my email at 7", "buy me a coffee maker under $50"])
def test_ordinary_requests_are_not_permission_words(goal):
    assert P.parse_request(goal) is None


def test_the_words_compile_to_one_terminal_step_and_answer(tmp_path):
    wf = P.compile_permissions("never let OpenFist buy anything", set())
    assert wf["workflow"] == "permissions.manage" and wf["terminal"] and wf["steps"][0]["tool"] == "__permissions__"

    class Ports:
        db_path = db(tmp_path)
    out = run(P.run_step(wf["steps"][0], wf, run_id="1", ports=Ports()))
    assert out["ok"] and "buy or pay is now **never**" in out["summary"]
    listing = run(P.run_step({"args": {"op": "list"}}, {}, run_id="1", ports=Ports()))["summary"]
    assert "- Buy or pay: **never**" in listing and "- Delete files and folders: ask me" in listing and "Set to never: buy or pay" in listing
    changed = run(P.run_step({"args": {"op": "set", "category": "buy", "decision": "always", "words": "always allow buying"}}, {}, run_id="1", ports=Ports()))
    assert "(it was never)" in changed["summary"]
    cleared = run(P.run_step({"args": {"op": "clear", "category": None}}, {}, run_id="1", ports=Ports()))
    assert "back to \u201cask me\u201d" in cleared["summary"]


# ============================================================================================ the phone, the pop-up, the hook
def test_the_phone_answers_with_the_same_four_words():
    entry = {"kind": "permission", "run_id": "5", "prompt": "OpenFist wants to delete the file a.", "choices": ["once", "always", "deny", "never"]}
    assert channel._door_text(entry).endswith("Reply once, always, deny, never.")
    assert [channel.permission_choice(w, entry) for w in ("once", "always", "deny", "never", "yes", "no", "just once", "pizza")] == \
        ["once", "always", "deny", "never", "once", "deny", "once", ""]
    never_door = dict(entry, choices=["once", "always", "never"])
    assert channel.permission_choice("no", never_door) == "never" and channel.permission_choice("deny", never_door) == "never"
    assert channel.permission_choice("yes", {"kind": "confirm"}) == ""


def test_the_pop_up_shows_the_choices():
    assert 'id="signInChoice3"' in HTML and 'id="signInChoice4"' in HTML
    assert "if (kind === 'permission') return openPermissionDialog(el, payload, runId);" in UI
    assert "function openPermissionDialog(" in UI and "answerPermission(c, b)" in UI and "payload.labels" in UI


def test_the_door_answers_through_the_service_routes():
    assert 'if choice not in {"continue", "abort", *permissions.CHOICES}:' in MAIN
    assert 'if action not in {"continue", "abort", *permissions.CHOICES}:' in MAIN
    assert '"__permissions__": permissions.run_step' in MAIN
    assert ("kill_switch.compile_kill_switch(_og, host_tools_set, bool(get_observability_context().get(\"via_channel\"))) "
            "or permissions.compile_permissions(_og, host_tools_set) or ") in MAIN   # 10ba KS1: the switch knows a phone request
    assert "permissions.configure(lambda: (open_pending_input, pending_input_state, clear_pending_input, is_agent_run_stopped, emit_agent_event, runner_execute_tool, agent_host_tools())" in MAIN


def test_the_hook_sits_at_the_one_chokepoint_and_replaces_the_old_door():
    hook = MAIN.index("_perm = await permissions.before(")
    head = max(MAIN.rfind("\nasync def ", 0, hook), MAIN.rfind("\ndef ", 0, hook))
    assert MAIN[head + 1:].startswith("async def runner_execute_tool(")
    assert MAIN.count("permissions.before(") == 1 and MAIN.count("permissions.after_refusal(") == 1
    assert "confirm_gate.question(safe_tool" not in MAIN, "one door, not two"
    seg = MAIN[hook:MAIN.index("if safe_tool in injection_boundary.READ_TOOLS", hook)]
    assert seg.index("permissions.before(") < seg.index("injection_boundary.refusal_reply") < seg.index("permissions.after_refusal(")
    assert 'body["args"] = reliability.stamp_owner_request(args, _again["owner_request"])' in seg


def test_the_door_is_the_services_own_pending_input(tmp_path, monkeypatch):
    """End to end through the service's real door functions: open, answer 'always' over the route's resolver, go."""
    import openfist_main as mod  # noqa: PLC0415
    monkeypatch.setattr(mod, "is_agent_run_stopped", lambda _rid: False)
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(tmp_path / "m.db"))
    P.configure(lambda: (mod.open_pending_input, mod.pending_input_state, mod.clear_pending_input, mod.is_agent_run_stopped,
                         lambda **_k: None, mod.runner_execute_tool, []), timeout=5, poll=0.01)

    async def scenario():
        task = asyncio.ensure_future(P.before(str(tmp_path / "m.db"), *DELETE, run_id="901"))
        for _ in range(200):
            if mod.AGENT_PENDING_INPUT.get("901"):
                break
            await asyncio.sleep(0.01)
        entry = mod.AGENT_PENDING_INPUT["901"]
        assert entry["kind"] == "permission" and entry["choices"] == ["once", "always", "deny", "never"]
        assert mod.resolve_pending_input("901", "always")
        return await task
    assert run(scenario()) is None
    assert P.get(str(tmp_path / "m.db"), "delete")["decision"] == "always" and "901" not in mod.AGENT_PENDING_INPUT
