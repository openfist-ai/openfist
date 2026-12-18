"""PLAN 10bh LU2 (REQUIREMENTS 11gf): OpenFist's own Windows session -- a child session, found and checked.

The probe's verdict from its facts, the scripts it runs (the control's ids, the status path, the window's title), and
the guarantees: nothing is opened to the network (the session goes to localhost over the child-session transport; no
firewall, no remote desktop listener setting, no account), and the invisible check never shows its form.
"""
import base64
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import agent_session as A  # noqa: E402

WIN = {"platform": "win32", "edition": "Professional"}
OK_CHECK = {"control": True, "accepts_child": True, "error": ""}


def test_the_verdict_reads_the_facts():
    assert A.verdict({"platform": "linux"}).startswith("not Windows")
    assert "Home" in A.verdict({"platform": "win32", "edition": "Core"})
    assert "could not be made: boom" in A.verdict(dict(WIN, check={"error": "boom"}))
    assert "does not take ConnectToChildSession" in A.verdict(dict(WIN, check={"control": True, "accepts_child": False}))
    v = A.verdict(dict(WIN, check=OK_CHECK, child_sessions_enabled=False))
    assert v.startswith("a child session can be made here") and "off until the first start" in v and "password once" in v
    assert "(child sessions enabled)" in A.verdict(dict(WIN, check=OK_CHECK, child_sessions_enabled=True))
    open_ = A.verdict(dict(WIN, check=OK_CHECK, session={"state": "connected", "child_session": 3}))
    assert open_.startswith("a child session is open (session 3)")


def test_the_scripts_carry_the_control_and_the_status_path():
    for s in (A.CHECK, A.START):
        assert A.RDP_CLSID in s and A.EXT_SETTINGS_IID in s and "%CLSID%" not in s and "%IID%" not in s
    s = A.start_script(Path("C:/x/it's/agent-session.json"))
    assert "'C:" in s and "it''s" in s and "%STATUS%" not in s and A.WINDOW_TITLE in s and "%TITLE%" not in s


def test_nothing_is_opened_to_the_network_and_no_account_is_made():
    for s in (A.CHECK, A.start_script()):
        low = s.lower()
        assert "firewall" not in low and "netsh" not in low and "fdenytsconnections" not in low
        assert "new-localuser" not in low and "net user" not in low
    assert "$ocx.Server = 'localhost'" in A.START
    assert A.START.index("SetChild($ocx)") < A.START.index("$ocx.Connect()")     # the child transport, set before connecting
    assert "SetChild" in A.CHECK and "Connect()" not in A.CHECK and ".Show()" not in A.CHECK and "Application]::Run" not in A.CHECK   # the check never connects or shows


def test_the_child_runs_sta_and_encoded():
    args = A._args("Write-Output 'hi'")
    assert "-STA" in args and "-NoProfile" in args
    assert base64.b64decode(args[-1]).decode("utf-16-le") == "Write-Output 'hi'"


def test_status_reads_missing_or_bad_as_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "STATUS", tmp_path / "s.json")
    assert A.read_status() == {}
    (tmp_path / "s.json").write_text("{not json", encoding="utf-8")
    assert A.read_status() == {}
    (tmp_path / "s.json").write_text('{"state": "connected", "child_session": 2}', encoding="utf-8")
    assert A.read_status()["child_session"] == 2


# --------------------------------------------------------------------------- step c, first part: the typed tool
def test_start_is_refused_while_he_is_at_the_pc_unless_he_asked():
    assert "playing" in A.start_refusal({"level": "playing"}, owner_asked=True)       # his game first, always
    assert "at the PC" in A.start_refusal({"level": "present"}, owner_asked=False)
    assert "could not say" in A.start_refusal({}, owner_asked=False)                  # unknown is not away
    assert A.start_refusal({"level": "present"}, owner_asked=True) == ""
    assert A.start_refusal({"level": "away"}, owner_asked=False) == ""


def test_the_tool_never_starts_a_session_it_was_refused(monkeypatch):
    started = []
    monkeypatch.setattr(A, "start", lambda wait_s=60: started.append(wait_s) or {"ok": True}, raising=False)
    monkeypatch.setattr(A, "read_status", lambda: {"state": "ended"})
    A.bind(lambda: {"level": "present"})
    out = A.agent_session_tool(A.AgentSessionArgs(action="start"))
    assert out["ok"] is False and "at the PC" in out["refused"] and started == []
    A.bind(lambda: {"level": "away"})
    out = A.agent_session_tool(A.AgentSessionArgs(action="start", wait_s=10))
    assert out["ok"] is True and out["presence"]["level"] == "away" and started == [10]   # what it judged, on the record
    assert A.agent_session_tool(A.AgentSessionArgs(action="status"))["session"]["state"] == "ended"


def test_the_minimized_setting_is_read_user_first():
    assert A.keeps_drawing_minimized({"user": 2, "machine": None})
    assert not A.keeps_drawing_minimized({"user": None, "machine": None})
    assert not A.keeps_drawing_minimized({"user": 0, "machine": 2})                   # the user's value wins
    assert A.keeps_drawing_minimized({"user": None, "machine": 2})


def test_the_tool_is_typed_owner_only_and_in_a_trust_profile():
    import tool_specs
    spec = tool_specs.REGISTRY["agent_session"]
    assert spec.owner_only and not spec.read_only
    import pytest
    with pytest.raises(Exception):
        tool_specs.validate("agent_session", {"action": "delete"})
    src = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    acting = src.split("W6_ACT_TOOLS = ", 1)[1].split("}", 1)[0]
    blocked = src.split("UNAUTHENTICATED_BLOCKED_TOOLS = ", 1)[1].split("}", 1)[0]
    assert '"agent_session"' in acting and '"agent_session"' in blocked
    assert "agent_session.bind(owner_presence_now)" in src


def test_stop_signs_out_only_windows_own_child_session():
    assert A.signout_target({"child_session": 2}, 2) == 2
    assert A.signout_target({}, 3) == 3                       # a status file lost: Windows' own id still names it
    assert A.signout_target({"child_session": 2}, -1) == 0    # no child session: nothing
    assert A.signout_target({"child_session": 1}, 1) == 0     # never the console
    assert A.signout_target({"child_session": 0}, 0) == 0     # never services
    assert A.signout_target({"child_session": 4}, 2) == 0     # disagreement: nothing is signed out
