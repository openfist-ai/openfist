"""11ci -- "watch me do this": teach by showing (roadmap item 5).

The owner demonstrates once with his own mouse and keyboard; the host's hooks record facts (element under the
click, text per field, chords -- never injected input, never a password's characters); the service compiles
them into a LEARNED SKILL that replays through the same store, matcher, executor and postconditions as any
skill learned from a run. These tests prove the compile is deterministic and honest, the coalescing on the
host side is right without a desktop, the phrases route, and every list a new tool must be on has it.
"""
import asyncio
import io
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "host-control-agent"))
import learned_skills as LS  # noqa: E402
import recorder as R  # noqa: E402
import action_recorder as AR  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
RUNNER = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()


def _w(title, proc):
    return {"title": title, "process": proc, "pid": 1, "hwnd": 2}


# A real-shaped demonstration: he opens Notepad from Start, types a note, saves it under a name, then types
# "stop recording" into the OpenFist window.
DEMO = [
    {"kind": "click", "button": "left", "x": 30, "y": 1060, "window": _w("", "explorer.exe"), "element": {"type": "Button", "name": "Start"}},
    {"kind": "typed", "text": "notepad", "window": _w("Search", "searchhost.exe"), "element": {"type": "Edit", "name": "Search box"}},
    {"kind": "key", "key": "enter", "window": _w("Search", "searchhost.exe")},
    {"kind": "typed", "text": "Dyson V8 -- broken hose, bought 2024-03-02", "window": _w("Untitled - Notepad", "notepad.exe"), "element": {"type": "Document", "name": "Text Editor"}},
    {"kind": "hotkey", "keys": ["ctrl", "s"], "window": _w("*Untitled - Notepad", "notepad.exe")},
    {"kind": "click", "button": "left", "x": 500, "y": 400, "window": _w("Save As", "notepad.exe"), "element": {"type": "Edit", "name": "File name:", "automation_id": "1001"}},
    {"kind": "typed", "text": "warranty.txt", "window": _w("Save As", "notepad.exe"), "element": {"type": "Edit", "name": "File name:", "automation_id": "1001"}},
    {"kind": "click", "button": "left", "x": 700, "y": 500, "window": _w("Save As", "notepad.exe"), "element": {"type": "Button", "name": "Save", "automation_id": "1"}},
    {"kind": "click", "button": "left", "x": 900, "y": 900, "window": _w("OpenFist", "msedge.exe"), "element": {"type": "Edit", "name": "Message"}},
    {"kind": "typed", "text": "stop recording", "window": _w("OpenFist", "msedge.exe"), "element": {"type": "Edit", "name": "Message"}},
]


# ----------------------------------------------------------------------------- the compile
def test_a_demonstration_compiles_into_the_steps_the_owner_would_recognise():
    built = R.steps_from_events(DEMO)
    tools = [s["tool"] for s in built["steps"]]
    assert tools == ["app_launch", "keyboard_type", "keyboard_hotkey", "ui_find", "ui_click", "ui_find", "ui_set_value", "ui_find", "ui_click"]
    assert built["steps"][0]["args"] == {"app_id": "notepad"}                               # opened from Start -> launch, not focus
    assert built["steps"][1]["args"] == {"text": "Dyson V8 -- broken hose, bought 2024-03-02", "target_process": "notepad.exe"}
    assert built["steps"][2]["args"] == {"keys": ["ctrl", "s"], "target_process": "notepad.exe"}
    assert built["steps"][3]["args"] == {"name": "File name:", "type": "Edit"} and built["steps"][3]["capture"] == {"fields": {"ui_target_id": "matches.0.id"}}
    assert built["steps"][6]["args"] == {"id": "{{ui_target_id}}", "text": "warranty.txt"}   # a named field is SET, not typed at
    assert built["steps"][7]["args"] == {"name": "Save", "type": "Button"} and built["steps"][8]["args"] == {"id": "{{ui_target_id}}"}
    assert built["dropped_conversation"] == 2 and built["sign_in"] is False and built["notes"] == []
    lines = R.describe_steps(built["steps"], [])
    assert lines == ["open notepad", 'type "Dyson V8 -- broken hose, bought 2024-03-02"', "press ctrl+s", "click 'File name:' (Edit)",
                     'set \'File name:\' (Edit) to "warranty.txt"', "click 'Save' (Button)"]


def test_switching_to_a_running_program_is_a_focus_and_an_unnamed_click_replays_by_position():
    events = [
        {"kind": "click", "button": "left", "x": 100, "y": 100, "window": _w("Calculator", "calculatorapp.exe"), "element": {"type": "Button", "name": "Seven"}},
        {"kind": "click", "button": "right", "x": 640, "y": 300, "window": _w("Untitled - Paint", "mspaint.exe"), "element": {"type": "Pane"}},
    ]
    built = R.steps_from_events(events)
    assert [s["tool"] for s in built["steps"]] == ["window_focus", "ui_find", "ui_click", "window_focus", "mouse_click"]
    assert built["steps"][0]["args"] == {"process": "calculatorapp.exe"}
    assert built["steps"][4]["args"] == {"x": 640, "y": 300, "button": "right"}
    assert any("replays by position" in n for n in built["notes"])


def test_a_password_typed_during_the_demonstration_is_kept_out_and_flags_the_skill():
    events = [
        {"kind": "click", "button": "left", "x": 1, "y": 1, "window": _w("Sign in", "msedge.exe"), "element": {"type": "Edit", "name": "Email"}},
        {"kind": "typed", "text": "alex@example.com", "window": _w("Sign in", "msedge.exe"), "element": {"type": "Edit", "name": "Email"}},
        {"kind": "secret_typed", "window": _w("Sign in", "msedge.exe"), "element": {"type": "Edit", "name": "Password"}},
        {"kind": "key", "key": "enter", "window": _w("Sign in", "msedge.exe")},
    ]
    built = R.steps_from_events(events)
    assert built["sign_in"] is True and [s["tool"] for s in built["steps"]] == ["window_focus", "ui_find", "ui_click", "ui_find", "ui_set_value", "keyboard_hotkey"]
    assert all("Password" not in str(s) and "secret" not in str(s) for s in built["steps"])      # the field and its contents are absent
    assert any("sign-in stays yours" in n for n in built["notes"])


def test_typed_texts_are_slots_with_the_demonstration_as_the_default():
    built = R.compile_recording("file a warranty claim", DEMO)
    skill = built["skill"]
    assert [s["name"] for s in skill["slots"]] == ["text_1", "text_2"] and skill["slots"][1]["example"] == "warranty.txt"
    assert skill["goal_template"] == "file a warranty claim with {{text_1}}, {{text_2}}"
    assert skill["example_goal"] == "file a warranty claim with Dyson V8 -- broken hose, bought 2024-03-02, warranty.txt"
    rx = re.compile(skill["goal_regex"], re.I)
    assert rx.match("file a warranty claim") and rx.match("File a warranty claim.")
    assert rx.match("file a warranty claim with Shark, shark.txt").groupdict() == {"text_1": "Shark", "text_2": "shark.txt"}
    assert rx.match("file a warranty claim with Shark").groupdict() == {"text_1": "Shark", "text_2": None}
    assert not rx.match("file a warranty claims") and not rx.match("please file a warranty claim")
    typed = [s for s in skill["steps"] if s["tool"] == "keyboard_type"][0]
    assert typed["args"]["text"] == "{{text_1}}"
    # the postconditions come from the same rules learned skills use: the launch and the typed text
    assert {"type": "process_running", "name": "notepad"} in skill["postconditions"]
    assert {"type": "window_text_contains", "text": "{{text_1}}"} in skill["postconditions"]
    assert skill["task_class"] == "recorded" and skill["name"] == "file a warranty claim"
    # "the second one only" still reads: the literal first
    assert "warranty.txt" in R.describe_steps(skill["steps"], skill["slots"])[4]


def test_a_matched_recorded_skill_fills_missing_slots_from_the_demonstration(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(tmp_path / "m.db"))
    LS.clear_all()
    skill = R.compile_recording("file a warranty claim", DEMO)["skill"]
    sid = LS.save_skill(skill)
    m = LS.match_skill("file a warranty claim")
    assert m and m["skill"]["id"] == sid and m["slot_values"] == {"text_1": "Dyson V8 -- broken hose, bought 2024-03-02", "text_2": "warranty.txt"}
    m2 = LS.match_skill("file a warranty claim with Shark, shark.txt")
    assert m2["slot_values"] == {"text_1": "Shark", "text_2": "shark.txt"}
    wf = LS.render_workflow(m2)
    assert wf["workflow"] == f"learned.{sid}" and any(s["tool"] == "keyboard_type" and s["args"]["text"] == "Shark" for s in wf["steps"])
    assert {"type": "window_text_contains", "text": "Shark"} in wf["postconditions"]
    assert LS.match_skill("file a warranty claims") is None


# ----------------------------------------------------------------------------- phrases and routing
@pytest.mark.parametrize("goal,expected", [
    ("watch me file a warranty claim", {"action": "start", "name": "file a warranty claim"}),
    ("Watch me do this", {"action": "start", "name": ""}),
    ("record this", {"action": "start", "name": ""}),
    ("let me show you how to renew the parking permit", {"action": "start", "name": "renew the parking permit"}),
    ("start recording", {"action": "start", "name": ""}),
    ("stop recording", {"action": "stop", "name": ""}),
    ("Stop recording and call it file a claim", {"action": "stop", "name": "file a claim"}),
    ("done watching me, name it renew permit", {"action": "stop", "name": "renew permit"}),
    ("are you recording?", {"action": "status"}),
    ("discard that recording", {"action": "discard"}),
    ("call that skill warranty claim", {"action": "rename", "name": "warranty claim"}),
    ("what did I teach you", {"action": "list"}),
    ("show my recordings", {"action": "list"}),
    # not the recorder's
    ("watch my arma server at M:\\A_ArmaReforger_Server", None),
    ("watch my downloads folder and tidy it", None),
    ("stop the daily job check", None),
    ("record a video of the screen", None),
    ("call it a day", None),
    ("watch jobs at https://boards.greenhouse.io/acme", None),
])
def test_the_phrases(goal, expected):
    assert R.parse_request(goal) == expected


def test_compile_needs_the_record_tools_and_is_terminal():
    wf = R.compile_recorder("watch me file a claim", set(R.RECORD_TOOLS))
    assert wf["workflow"] == "skills.record" and wf["terminal"] is True and wf["steps"][0]["tool"] == "__recorder__" and wf["inputs"]["action"] == "start"
    missing = R.compile_recorder("watch me file a claim", {"record_status"})
    assert missing["inputs"] == {"action": "unavailable", "tools": ["record_start", "record_stop"]}
    assert R.compile_recorder("what did I teach you", set())["inputs"] == {"action": "list"}       # memory-only asks need no host
    assert R.compile_recorder("tidy my downloads", set(R.RECORD_TOOLS)) is None


# ----------------------------------------------------------------------------- the delegated step end to end
class _Host:
    """The host's record_* tools as the service sees them through the runner."""
    def __init__(self, db, events):
        self.db_path = str(db)
        self.events = events
        self.calls = []
        self.recording = False

    async def execute_tool(self, tool, args, timeout_seconds=30):
        self.calls.append((tool, dict(args)))
        if tool == "record_start":
            already, self.recording = self.recording, True
            return {"ok": True, "tool": tool, "result": {"ok": True, "already": already, "recording_id": "abc123", "label": args.get("label"), "started": 1.0, "events": [], "event_count": 0}}
        if tool == "record_status":
            return {"ok": True, "tool": tool, "result": {"ok": True, "recording": self.recording, "label": "x", "seconds": 12.0, "event_count": len(self.events)}}
        if tool == "record_stop":
            if not self.recording:
                return {"ok": False, "tool": tool, "error": "HTTP 409", "result": {"detail": "nothing is being recorded"}}
            self.recording = False
            return {"ok": True, "tool": tool, "result": {"ok": True, "recording_id": "abc123", "label": "x", "started": 1.0, "stopped": 40.0, "seconds": 39.0,
                                                          "events": self.events, "event_count": len(self.events), "error": ""}}
        raise AssertionError(tool)


def _run(ports, goal):
    wf = R.compile_recorder(goal, set(R.RECORD_TOOLS))
    return asyncio.run(R.run_step(wf["steps"][0], wf, run_id="7", ports=ports))


def test_watch_me_then_stop_saves_a_skill_and_says_what_it_learned(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(tmp_path / "m.db"))
    LS.clear_all()
    ports = _Host(tmp_path / "m.db", DEMO)
    out = _run(ports, "watch me file a warranty claim")
    assert out["ok"] and "Watching \"file a warranty claim\"" in out["summary"] and "never a password" in out["summary"]
    assert ports.calls[-1] == ("record_start", {"label": "file a warranty claim"})
    st = _run(ports, "are you recording?")
    assert st["ok"] and "10 event(s) so far" in st["summary"]
    out = _run(ports, "stop recording")
    assert out["ok"] and out["public"]["steps"] == 9 and out["public"]["slots"] == 2 and out["public"]["status"] == "saved"
    assert "Saved \"file a warranty claim\" as a skill (9 step(s))" in out["summary"]
    assert "1. open notepad" in out["summary"] and "6. click 'Save' (Button)" in out["summary"]
    assert "2 event(s) in the OpenFist window were the conversation" in out["summary"]
    assert 'Say "file a warranty claim" to replay it' in out["summary"] and "{{text_1}}, {{text_2}}" in out["summary"]
    skills = LS.list_skills()
    assert len(skills) == 1 and skills[0]["enabled"] and skills[0]["task_class"] == "recorded" and len(skills[0]["steps"]) == 9
    rows = R.list_recordings(str(tmp_path / "m.db"))
    assert rows[0]["name"] == "file a warranty claim" and rows[0]["status"] == "saved" and rows[0]["events"] == 10 and rows[0]["skill_id"] == skills[0]["id"]
    # the matcher now knows it
    assert LS.match_skill("file a warranty claim")["skill"]["id"] == skills[0]["id"]
    # rename moves the trigger, keeps the steps
    out = _run(ports, "call that skill warranty note")
    assert out["ok"] and 'say "warranty note"' in out["summary"]
    assert LS.match_skill("warranty note with Shark, s.txt")["slot_values"]["text_1"] == "Shark" and LS.match_skill("file a warranty claim") is None
    listed = _run(ports, "what did I teach you")
    assert "warranty note -- 10 event(s), saved" in listed["summary"]
    # discard removes the skill too
    out = _run(ports, "discard that recording")
    assert out["ok"] and LS.list_skills() == [] and R.list_recordings(str(tmp_path / "m.db"))[0]["status"] == "discarded"


def test_a_stop_with_a_name_names_it_and_an_empty_recording_saves_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(tmp_path / "m.db"))
    LS.clear_all()
    ports = _Host(tmp_path / "m.db", DEMO)
    _run(ports, "watch me do this")
    out = _run(ports, "stop recording, call it renew permit")
    assert out["ok"] and LS.list_skills()[0]["name"] == "renew permit" and LS.match_skill("renew permit")
    only_talk = _Host(tmp_path / "m.db", DEMO[-2:])
    _run(only_talk, "watch me do this")
    out = _run(only_talk, "stop recording")
    assert not out["ok"] and "saw nothing to keep" in out["summary"] and "2 of them in the OpenFist window" in out["summary"]
    assert len(LS.list_skills()) == 1
    assert not _run(only_talk, "stop recording")["ok"]                          # nothing recording now


def test_a_sign_in_in_the_demonstration_saves_the_skill_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(tmp_path / "m.db"))
    LS.clear_all()
    events = [{"kind": "typed", "text": "alex@example.com", "window": _w("Sign in", "msedge.exe"), "element": {"type": "Edit", "name": "Email"}},
              {"kind": "secret_typed", "window": _w("Sign in", "msedge.exe"), "element": {"type": "Edit", "name": "Password"}}]
    ports = _Host(tmp_path / "m.db", events)
    _run(ports, "watch me sign in to the portal")
    out = _run(ports, "stop recording")
    assert out["ok"] and out["public"]["status"] == "saved_disabled" and "disabled because it includes a sign-in" in out["summary"]
    assert LS.list_skills()[0]["enabled"] is False if isinstance(LS.list_skills()[0]["enabled"], bool) else not LS.list_skills()[0]["enabled"]
    assert LS.match_skill("sign in to the portal") is None


# ----------------------------------------------------------------------------- the host side: coalescing without a desktop
class _Desk:
    def __init__(self):
        self.t = 100.0
        self.focus = {"type": "Edit", "name": "Search box", "is_password": False}
        self.window = {"title": "Untitled - Notepad", "process": "notepad.exe"}

    def now(self):
        return self.t

    def session(self):
        return AR.Session("demo", lambda x, y: {"type": "Button", "name": f"at{x}"}, lambda: dict(self.focus), lambda x, y: dict(self.window), now=self.now)


def _type(s, text):
    for ch in text:
        s.key(ord(ch.upper()), ch, shift=ch.isupper())


def test_typing_is_one_event_per_field_and_a_click_flushes_it():
    d = _Desk()
    s = d.session()
    _type(s, "hello")
    s.key(0x08, "")                       # backspace edits what was typed
    _type(s, "p me")
    assert s.events == []                 # still open
    s.click(10, 20)
    assert [e["kind"] for e in s.events] == ["typed", "click"]
    assert s.events[0]["text"] == "hellp me" and s.events[0]["element"]["name"] == "Search box" and s.events[0]["window"]["process"] == "notepad.exe"
    assert s.events[1]["element"] == {"type": "Button", "name": "at10"} and s.events[1]["button"] == "left"


def test_special_keys_chords_and_idle_time_close_a_typed_run():
    d = _Desk()
    s = d.session()
    _type(s, "notepad")
    s.key(0x0D, "\r")                     # enter
    _type(s, "x")
    s.key(ord("S"), "", ctrl=True)        # ctrl+s
    _type(s, "y")
    d.t += AR.IDLE_FLUSH_SECONDS + 0.1
    s.tick()
    s.key(0x10, "")                       # a bare shift is nothing
    assert [(e["kind"], e.get("text") or e.get("key") or e.get("keys")) for e in s.events] == [
        ("typed", "notepad"), ("key", "enter"), ("typed", "x"), ("hotkey", ["ctrl", "s"]), ("typed", "y")]


def test_a_password_field_yields_secret_typed_and_never_a_character():
    d = _Desk()
    d.focus = {"type": "Edit", "name": "Password", "is_password": True}
    s = d.session()
    _type(s, "hunter2")
    out = s.stop()
    assert [e["kind"] for e in out["events"]] == ["secret_typed"]
    assert "hunter2" not in str(out) and out["events"][0]["element"] == {"type": "Edit", "name": "Password"} and out["event_count"] == 1


def test_a_recording_is_capped_and_lookups_that_fail_are_missing_facts_not_a_stopped_recording():
    def boom(*a):
        raise RuntimeError("no UIA")
    s = AR.Session("x", boom, boom, boom, now=lambda: 5.0)
    for i in range(AR.MAX_EVENTS + 3):
        s.click(i, i)
    assert len(s.events) == AR.MAX_EVENTS and s.error.startswith("recording capped") and s.events[0]["element"] == {} and s.events[0]["window"] == {}
    # a stopped recording is not stopped twice (the live agent answered ok to a second record_stop)
    src = io.open(REPO / "host-control-agent" / "action_recorder.py", encoding="utf-8").read()
    assert "if not self.session or self.session.stopped is not None:" in src


# ----------------------------------------------------------------------------- structure: every list a new tool must be on
def test_the_record_tools_are_released_observation_tools_available_without_opting_in():
    for t in R.RECORD_TOOLS:
        assert f'"{t}",' in HOST.split("IMPLEMENTED_HOST_CONTROL_TOOLS")[0]                  # released on the agent
        assert f'"{t}"' in RUNNER.split("IMPLEMENTED_HOST_TOOLS")[0]                        # released on the runner
    assert 'ALWAYS_ALLOWED_HOST_TOOLS = {"file_search", "file_fetch", "folder_scan", "record_start", "record_status", "record_stop", "fleet_browse"}' in RUNNER   # 11cr added the channel's five
    assert 'ALWAYS_AVAILABLE_HOST_TOOLS = ("file_search", "file_fetch", "folder_scan", "record_start", "record_status", "record_stop", "fleet_browse")' in MAIN
    observe = HOST.split('"observe_only": {')[1].split("},")[0]
    assert all(f'"{t}"' in observe for t in R.RECORD_TOOLS)
    assert 'if tool in ("record_start", "record_status", "record_stop"):\n        return handle_record(tool, args)' in HOST
    assert "import action_recorder" in HOST and 'status_code=501, detail="recording needs a Windows desktop' in HOST


def test_the_hooks_never_record_openfist_itself_or_a_password():
    src = io.open(REPO / "host-control-agent" / "action_recorder.py", encoding="utf-8").read()
    assert "info.flags & INJECTED_MOUSE" in src and "info.flags & INJECTED_KEY" in src       # pyautogui's own input is skipped
    assert "IsPasswordProperty" in src and '"secret_typed"' in src
    assert "user32.CallNextHookEx(None, n_code, w_param, l_param)" in src                     # every event passes through untouched
    assert "queue.Queue" in src                                                               # the hook callbacks only enqueue


def test_the_service_side_is_wired_like_every_other_owner_seam():
    assert MAIN.count("\nimport recorder") == 1
    assert '"__recorder__": recorder.run_step' in MAIN
    chain = MAIN[MAIN.index("return credential_gate.compile_remote_restart"):]
    chain = chain[:chain.index("\n")]
    assert chain.index("scheduler.compile_schedule") < chain.index("recorder.compile_recorder") < chain.index("mod_watch.compile_mod_watch")
    assert "COPY recorder.py /app/recorder.py" in io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()
    import workflow_registry as WR
    assert WR.HOST_WORKFLOW_REGISTRY["skills.record"]["trust_label"] == "observe_only"
    # the recorder never acts on the host: its only tools are the three record_* tools
    src = io.open(REPO / "openfist-service" / "recorder.py", encoding="utf-8").read()
    assert set(re.findall(r'execute_tool\(tool="([a-z_]+)"', src)) == set(R.RECORD_TOOLS)

# ----------------------------------------------------------------------------- the browser half (11ci.2)
def _b(kind, **kw):
    return {"kind": kind, "browser": True, "session_id": "sess1", "url": kw.pop("url", "https://portal.example.com/claims"), **kw}


BROWSER_DEMO = [
    {"kind": "click", "button": "left", "x": 5, "y": 5, "window": _w("Claims - Google Chrome", "chrome.exe"), "element": {"type": "Edit", "name": "Address and search bar"}},
    _b("browser_navigate", first=True),
    _b("browser_input", selector="#serial", tag="input", input_type="text", value="SN-4471"),
    {"kind": "typed", "text": "SN-4471", "window": _w("Claims - Google Chrome", "chrome.exe"), "element": {"type": "Edit", "name": "Serial number"}},
    _b("browser_input", selector="select[name=\"reason\"]", tag="select", input_type="select-one", value="defect"),
    _b("browser_input", selector="textarea[name=\"notes\"]", tag="textarea", input_type="", value="hose split at the joint"),
    _b("browser_key", key="enter", selector="textarea[name=\"notes\"]"),
    _b("browser_click", selector="text=Submit claim", tag="button", text="Submit claim"),
    _b("browser_navigate", url="https://portal.example.com/claims/thanks"),
    _b("browser_click", selector="", tag="span", text="Print this page"),
    {"kind": "typed", "text": "stop recording", "window": _w("OpenFist", "chrome.exe"), "element": {"type": "Edit", "name": "Message"}},
    _b("browser_click", selector="text=Send", tag="button", text="Send", url="http://127.0.0.1:8080/"),
]


def test_a_browser_demonstration_compiles_into_session_steps_and_the_desktop_echo_is_dropped():
    built = R.steps_from_events(BROWSER_DEMO)
    tools = [s["tool"] for s in built["steps"]]
    assert tools == ["browser_session_open", "browser_navigate", "browser_type", "browser_select_option", "browser_type", "browser_click", "browser_navigate", "browser_click"]
    assert built["steps"][0] == {"tool": "browser_session_open", "args": {"browser": "chromium"}, "capture": {"session_id": "browser_session_id"}}
    assert built["steps"][1]["args"] == {"url": "https://portal.example.com/claims", "session_id": "{{browser_session_id}}"}
    assert built["steps"][2]["args"] == {"selector": "#serial", "text": "SN-4471", "session_id": "{{browser_session_id}}"}
    assert built["steps"][3]["args"] == {"selector": 'select[name="reason"]', "values": ["defect"], "session_id": "{{browser_session_id}}"}
    assert built["steps"][4]["args"]["press_enter"] is True                                    # Enter folded into the typing before it
    assert built["steps"][5]["args"] == {"selector": "text=Submit claim", "session_id": "{{browser_session_id}}"}
    assert built["steps"][7]["args"] == {"text": "Print this page", "session_id": "{{browser_session_id}}"}     # no selector: click by text
    assert built["dropped_browser_dupes"] == 2 and built["dropped_conversation"] == 2 and built["sign_in"] is False
    lines = R.describe_steps(built["steps"], [])
    assert lines[0] == "open the browser" and lines[1] == "go to https://portal.example.com/claims" and lines[2] == 'type "SN-4471" into #serial'
    assert lines[3] == "choose defect in select[name=\"reason\"]" and lines[4].endswith("and press Enter") and lines[5] == "click Submit claim"
    skill = R.compile_recording("file a claim on the portal", BROWSER_DEMO)["skill"]
    assert [sl["example"] for sl in skill["slots"]] == ["SN-4471", "hose split at the joint"]
    assert skill["steps"][2]["args"]["text"] == "{{text_1}}"


def test_a_browser_password_is_a_sign_in_and_a_recording_without_page_events_keeps_the_desktop_account():
    built = R.steps_from_events([_b("browser_navigate", first=True), _b("secret_typed", selector="#password")])
    assert built["sign_in"] is True and [s["tool"] for s in built["steps"]] == ["browser_session_open", "browser_navigate"]
    desktop_only = R.steps_from_events([{"kind": "click", "button": "left", "x": 5, "y": 5, "window": _w("Claims - Google Chrome", "chrome.exe"), "element": {"type": "Button", "name": "Submit claim"}}])
    assert [s["tool"] for s in desktop_only["steps"]] == ["window_focus", "ui_find", "ui_click"] and desktop_only["dropped_browser_dupes"] == 0


def test_the_session_takes_a_page_drain_and_notes_navigations_that_were_not_clicks():
    d = _Desk()
    s = d.session()
    s.browser("sess1", "https://a.example/start", [])
    assert s.events[-1] == {"kind": "browser_navigate", "browser": True, "session_id": "sess1", "url": "https://a.example/start", "first": True, "t": 0.0}
    s.browser("sess1", "https://a.example/start", [{"kind": "browser_input", "selector": "#pw", "secret": True, "value": "", "url": "https://a.example/start"},
                                                   {"kind": "browser_click", "selector": "text=Go", "tag": "button", "text": "Go", "url": "https://a.example/start", "t": 1}])
    d.t += 1.0
    s.browser("sess1", "https://a.example/next", [])                     # within 3 s of the click: the click caused it
    d.t += 5.0
    s.browser("sess1", "https://a.example/typed", [])                    # 5 s later with no click: the owner navigated
    kinds = [(e["kind"], e.get("url")) for e in s.events]
    assert kinds == [("browser_navigate", "https://a.example/start"), ("secret_typed", "https://a.example/start"), ("browser_click", "https://a.example/start"), ("browser_navigate", "https://a.example/typed")]
    assert "value" not in s.events[1] and s.events[1]["selector"] == "#pw"


def test_the_page_script_is_valid_javascript_that_never_buffers_a_secret_and_survives_a_navigation():
    js = AR.PAGE_SCRIPT
    assert "secret ? '' :" in js and "type === 'password'" in js                              # a password field's value is never buffered
    assert "sessionStorage.setItem('__openfist_events'" in js and "sessionStorage.getItem('__openfist_events')" in js   # a same-origin navigation keeps the buffer
    assert "'text=' + text" in js and "'#' + esc(el.id)" in js and "aria-label" in js           # stable selectors first
    assert "addEventListener('click'" in js and "addEventListener('change'" in js and "addEventListener('keydown'" in js
    assert "sessionStorage.removeItem('__openfist_events')" in AR.DRAIN_SCRIPT
    # the host drains where Playwright lives and attaches every managed page at start
    assert "run_on_playwright_thread(_record_attach_browser_pages)" in HOST and "run_on_playwright_thread(_record_drain_browser_pages)" in HOST
    assert 'pump=_record_pump_browser_pages' in HOST
