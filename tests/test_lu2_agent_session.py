"""PLAN 10bh LU2 (REQUIREMENTS 11gf): OpenFist's own Windows session -- a child session, found and checked.

The probe's verdict from its facts, the scripts it runs (the control's ids, the status path, the window's title), and
the guarantees: nothing is opened to the network (the session goes to localhost over the child-session transport; no
firewall, no remote desktop listener setting, no account), and the invisible check never shows its form.
"""
import base64
import sys
from pathlib import Path

import pytest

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
    monkeypatch.setattr(A, "start", lambda wait_s=60, unattended=True: started.append(wait_s) or {"ok": True}, raising=False)
    monkeypatch.setattr(A, "read_status", lambda: {"state": "ended"})
    monkeypatch.setattr(A, "signin", lambda: A.silent_signin(True, False), raising=False)   # LU2b's gate: its own test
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


SWEEP_CASES = [   # (process session, process path, child id, own session) -> ended?
    (3, r"C:\Program Files\Greenshot\Greenshot.exe", 3, 1, True),
    (3, r"C:\Users\someone\AppData\Local\Discord\Discord.exe", 3, 1, True),
    (3, r"C:\Program Files\WindowsApps\DuckDuckGo\DuckDuckGo.exe", 3, 1, True),
    (3, r"c:\windows\explorer.exe", 3, 1, False),                       # Windows' own parts keep running
    (3, r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe", 3, 1, False),
    (3, r"C:\WindowsApps2\x.exe", 3, 1, True),                         # a folder that only starts like the Windows one
    (3, "", 3, 1, False),                                               # no path read: left alone
    (1, r"C:\Program Files\Greenshot\Greenshot.exe", 3, 1, False),     # his console: never
    (0, r"C:\Program Files\x\svc.exe", 0, 1, False),                   # services: never
    (1, r"C:\Program Files\x\a.exe", 1, 1, False),                     # the child id read as the console: never
    (3, r"C:\Program Files\x\a.exe", 3, 3, False),                     # the window's own session: never
    (3, r"C:\Program Files\x\a.exe", -1, 1, False),                    # no child session
]


def test_the_settle_sweep_ends_only_his_programs_in_the_child_session():
    """LU2 step c (12-19): the child session ran his startup apps a second time (Synergy, the GoXLR app, ...). The start
    window ends, while the session settles, what lives outside the Windows folder -- in the child session only."""
    import re
    import shutil
    import subprocess
    fn = re.search(r"function Test-OfSweep.*?\n}\n", A.START, re.S).group(0)
    script = A.start_script()
    assert "Test-OfSweep $_ $script:sid $mySession $env:windir" in script and "%SETTLE%" not in script
    assert str(A.SETTLE_S) in script and "Stop-Process" in script
    ps = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not ps:
        pytest.skip("no PowerShell here")
    lines = [fn]
    for i, (psess, path, sid, own, _) in enumerate(SWEEP_CASES):
        lines.append(f"'{i}=' + (Test-OfSweep ([pscustomobject]@{{SessionId={psess}; Path='{path}'}}) {sid} {own} 'C:\\Windows\\')")
    out = subprocess.run([ps, "-NoProfile", "-Command", "\n".join(lines)], capture_output=True, text=True, timeout=60).stdout
    got = dict(x.strip().split("=", 1) for x in out.splitlines() if "=" in x)
    assert got == {str(i): str(c[4]) for i, c in enumerate(SWEEP_CASES)}


def test_an_unattended_start_never_leaves_a_password_prompt_on_his_screen(monkeypatch):
    """12-19: with him away 10 h, two starts each opened Windows' password prompt ("Windows Security") and left it up.
    Unattended (the tool, owner_asked false), the window closes the prompt it caused and gives up with the reason;
    every start gives up after CONNECT_S. From the command line (his own start) it waits for him."""
    import re
    import shutil
    import subprocess
    un, att = A.start_script(unattended=True), A.start_script(unattended=False)
    assert "$unattended = $true" in un and "$unattended = $false" in att
    assert "%CONNECT%" not in un and f"within {A.CONNECT_S} s" in un and "Stop-Process -Id $p.Id -Force" in un
    assert "state = 'refused'; reason = $why" in un
    seen = {}
    monkeypatch.setattr(A, "start", lambda wait_s=60, unattended=True: seen.update(u=unattended) or {"ok": False}, raising=False)
    monkeypatch.setattr(A, "_presence", lambda: {"level": "away"})
    monkeypatch.setattr(A, "signin", lambda: A.silent_signin(True, False), raising=False)   # LU2b's gate: its own test
    A.agent_session_tool(A.AgentSessionArgs(action="start"))
    assert seen["u"] is True
    monkeypatch.setattr(A, "_presence", lambda: {"level": "present"})
    A.agent_session_tool(A.AgentSessionArgs(action="start", owner_asked=True))
    assert seen["u"] is False
    fn = re.search(r"function Test-OfPrompt.*?\n}\n", A.START, re.S).group(0)
    ps = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not ps:
        pytest.skip("no PowerShell here")
    cases = [("CredentialUIBroker", "Windows Security", 10, True), ("CredentialUIBroker", "Windows Security", -10, False),
             ("CredentialUIBroker", "", 10, False), ("notepad", "Windows Security", 10, False)]
    lines = [fn, "$t0 = Get-Date"]
    for i, (name, title, dt, _) in enumerate(cases):
        lines.append(f"'{i}=' + (Test-OfPrompt ([pscustomobject]@{{ProcessName='{name}'; MainWindowTitle='{title}'; "
                     f"StartTime=$t0.AddSeconds({dt})}}) $t0)")
    out = subprocess.run([ps, "-NoProfile", "-Command", "\n".join(lines)], capture_output=True, text=True, timeout=60).stdout
    got = dict(x.strip().split("=", 1) for x in out.splitlines() if "=" in x)
    assert got == {str(i): str(c[3]) for i, c in enumerate(cases)}


def test_the_verdict_says_when_a_start_waits_for_his_password():
    sess = {"state": "refused", "reason": "Windows asked for his password: an unattended start does not wait for it"}
    v = A.verdict(dict(WIN, check=OK_CHECK, session=sess, child_sessions_enabled=True))
    assert "password" in v and "agent_session.py start" in v


# --------------------------------------------------------------------------- LU2b: no start raises a prompt it cannot pass
def test_the_saved_signin_is_read_by_target_name_only():
    assert A.saved_target("\nCurrently stored credentials for TERMSRV/localhost:\n\n    Target: Domain:target=TERMSRV/localhost\n"
                          "    Type: Domain Password\n    User: PC\\someone\n")
    assert not A.saved_target("\nCurrently stored credentials for TERMSRV/localhost:\n\n* NONE *\n")
    assert not A.saved_target("    Target: Domain:target=TERMSRV/otherhost\n")
    assert not A.saved_target("")
    assert A.policy_covers(1, ["TERMSRV/localhost"]) and A.policy_covers(1, ["wsman/x", "TERMSRV/*"])
    assert not A.policy_covers(1, ["wsman/x"]) and not A.policy_covers(None, ["TERMSRV/localhost"])
    assert A.silent_signin(None, False)["silent"] is False                              # unknown is not saved
    assert A.silent_signin(True, False)["silent"] and A.silent_signin(False, True)["silent"]


def test_an_unattended_start_without_a_saved_signin_opens_nothing(monkeypatch):
    """12-19: every unattended start put Windows' password prompt on his screen for about 3 s. With no saved sign-in
    Windows always asks, so the tool refuses before any window opens; his own start (owner_asked) still goes."""
    started = []
    monkeypatch.setattr(A, "start", lambda wait_s=60, unattended=True: started.append(unattended) or {"ok": True}, raising=False)
    monkeypatch.setattr(A, "signin", lambda: A.silent_signin(False, False), raising=False)
    monkeypatch.setattr(A, "_presence", lambda: {"level": "away"})
    out = A.agent_session_tool(A.AgentSessionArgs(action="start"))
    assert out["ok"] is False and "agent_session.py setup" in out["refused"] and started == []
    A.agent_session_tool(A.AgentSessionArgs(action="start", owner_asked=True))
    assert started == [False]
    monkeypatch.setattr(A, "signin", lambda: A.silent_signin(True, False), raising=False)
    A.agent_session_tool(A.AgentSessionArgs(action="start"))
    assert started == [False, True]
    assert "playing" in A.start_refusal({"level": "playing"}, owner_asked=False, silent=False)  # his game still first


def test_the_verdict_names_the_setup_step():
    v = A.verdict(dict(WIN, check=OK_CHECK, session={}, child_sessions_enabled=True,
                       signin=A.silent_signin(False, False)))
    assert "agent_session.py setup" in v
    v = A.verdict(dict(WIN, check=OK_CHECK, session={}, child_sessions_enabled=True, signin=A.silent_signin(True, False)))
    assert "setup" not in v


def test_setup_leaves_the_password_to_windows():
    """11gh.4: his password goes into Windows' own prompt (cmdkey's console, `/pass` with no value), never into
    OpenFist: no argument, file or pipe of ours carries it."""
    import inspect
    src = inspect.getsource(A)
    body = src[src.index("    def setup()"):src.index("    def check(")]
    assert '"/pass"]' in body and "CREATE_NEW_CONSOLE" in body and "capture_output" not in body and "input=" not in body
    assert "getpass" not in src and "ClearTextPassword" not in src
