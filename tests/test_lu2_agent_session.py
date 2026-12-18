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
