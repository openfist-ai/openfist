"""agent_session.py -- PLAN 10bh LU2 (REQUIREMENTS 11gf): OpenFist's own Windows session, so it works while he does.

What this PC offers (logs first, 2026-12-18; `probe()` reads it again each time):
  * Windows' Agent Workspace (the preview's agent account and desktop) is not on this build: no On-device Agent
    Registry (`odr.exe`), no agent packages, no agentic settings keys.
  * A second Windows user in its own session cannot run beside him: a Pro client allows one interactive session, so a
    loopback remote desktop as another user signs his console out. (A8's Option 2 assumed it could; it cannot.)
  * A CHILD SESSION can: the session Power Automate's and UFO2's Picture-in-Picture use. It is his own user in a
    session of its own (its own input, windows, screen and clipboard), reached by the remote desktop control over a
    local transport (no network listener). Termsrv refuses it only on SKUs without it (Home). The API is here:
    `WTSEnableChildSessions` in wtsapi32, and the control (`mstscax.dll`) takes `ConnectToChildSession`.

So LU2 uses a child session. No account is made, nothing is opened to the network. The first connection may ask for
his Windows password once (the control's own prompt, on his screen): that is the needs-the-owner step (PLAN 10am.3).

Three acts, each as one Windows PowerShell child (STA, for the ActiveX control):
  * `check()`  -- invisible: makes the control in a form that is never shown, sets ConnectToChildSession and reads it
                  back, and asks whether child sessions are enabled. Changes nothing.
  * `start()`  -- enables child sessions if they are off (an elevated agent; Windows remembers it), opens a small
                  window "OpenFist agent session" holding the control, connects, and writes what happened to
                  `evaluation/agent-session.json` (connecting / connected with the child session's id / ended and why).
  * `stop()`   -- closes that window (WM_CLOSE by taskkill without /f), then signs the child session out: closing
                  the window only DISCONNECTS it (seen 2026-12-18: session 2 stayed signed in, "Disc", with his
                  startup apps running a second time inside it).
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from pydantic import Field

import tool_specs

ROOT = Path(__file__).resolve().parent.parent
STATUS = ROOT / "evaluation" / "agent-session.json"
WINDOW_TITLE = "OpenFist agent session"
RDP_CLSID = "1df7c823-b2d4-4b54-975a-f2ac5d7cf8b8"          # MsRdpClient11NotSafeForScripting, read from mstscax's type library
EXT_SETTINGS_IID = "302D8188-0052-4807-806A-362B628F9AC5"   # IMsRdpExtendedSettings (IUnknown: put_Property, get_Property)
ENDED = ("connected", "ended", "failed", "refused")
CONNECT_S = 120     # a start that has not connected by then gives up (its window closes)
SETTLE_S = 180      # LU2 step c: how long after connecting the start window ends his startup programs in the child session

PRELUDE = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -ReferencedAssemblies System.Windows.Forms -TypeDefinition @'
using System; using System.Windows.Forms; using System.Runtime.InteropServices;
[ComImport, Guid("%IID%"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IOfExtSettings {
  void PutProperty([MarshalAs(UnmanagedType.BStr)] string name, [In] ref object value);
  [return: MarshalAs(UnmanagedType.Struct)] object GetProperty([MarshalAs(UnmanagedType.BStr)] string name);
}
public class OfRdpHost : AxHost {
  public OfRdpHost() : base("%CLSID%") {}
  public object Ocx { get { return GetOcx(); } }
}
public static class OfWts {
  [DllImport("wtsapi32.dll", SetLastError=true)] public static extern bool WTSIsChildSessionsEnabled(out bool e);
  [DllImport("wtsapi32.dll", SetLastError=true)] public static extern bool WTSEnableChildSessions(bool e);
  [DllImport("wtsapi32.dll", SetLastError=true)] public static extern bool WTSGetChildSessionId(out uint id);
  public static void SetChild(object o) { object v = true; ((IOfExtSettings)o).PutProperty("ConnectToChildSession", ref v); }
  public static object GetChild(object o) { return ((IOfExtSettings)o).GetProperty("ConnectToChildSession"); }
  public static bool Enabled() { bool e; return WTSIsChildSessionsEnabled(out e) && e; }
  public static long ChildId() { uint id; return WTSGetChildSessionId(out id) ? (long)id : -1; }
}
'@
function New-OfControl($form) {
  $rdp = New-Object OfRdpHost
  ([System.ComponentModel.ISupportInitialize]$rdp).BeginInit()
  $form.Controls.Add($rdp)
  ([System.ComponentModel.ISupportInitialize]$rdp).EndInit()
  $null = $form.Handle; $null = $rdp.Handle
  return $rdp
}
""".replace("%IID%", EXT_SETTINGS_IID).replace("%CLSID%", RDP_CLSID)

CHECK = PRELUDE + r"""
$out = @{ control = $false; accepts_child = $false; child_sessions_enabled = [OfWts]::Enabled(); error = '' }
try {
  $form = New-Object Windows.Forms.Form; $form.ShowInTaskbar = $false
  $rdp = New-OfControl $form
  $ocx = $rdp.Ocx
  $out.control = ($ocx -ne $null); $out.control_version = [string]$ocx.Version
  [OfWts]::SetChild($ocx); $out.accepts_child = [bool]([OfWts]::GetChild($ocx))
  $out.form_shown = $form.Visible
  $rdp.Dispose(); $form.Dispose()
} catch { $out.error = $_.Exception.Message }
$out | ConvertTo-Json -Compress
"""

START = PRELUDE + r"""
$status = '%STATUS%'
$mySession = [System.Diagnostics.Process]::GetCurrentProcess().SessionId
function Test-OfSweep($proc, $sid, $own, $windir) {
  # Only Windows' own child-session id (never services 0, the console 1 or this window's session), and only a program
  # with a path outside the Windows folder: Windows' own parts of the session keep running.
  if ($sid -le 1 -or $sid -eq $own -or $proc.SessionId -ne $sid) { return $false }
  $path = [string]$proc.Path
  if (-not $path -or -not $windir) { return $false }
  return -not $path.StartsWith($windir.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)
}
function Test-OfPrompt($proc, $t0) {
  # Windows' password prompt (CredentialUIBroker, "Windows Security") that opened after this start began: ours.
  return ($proc.ProcessName -eq 'CredentialUIBroker' -and [string]$proc.MainWindowTitle -ne '' -and $proc.StartTime -ge $t0)
}
function Save-OfStatus($h) {
  $h.pid = $PID; $h.at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
  [IO.File]::WriteAllText($status, ($h | ConvertTo-Json -Compress), (New-Object Text.UTF8Encoding($false)))
}
try {
  if (-not [OfWts]::Enabled()) { $null = [OfWts]::WTSEnableChildSessions($true) }
  if (-not [OfWts]::Enabled()) { Save-OfStatus @{ state = 'refused'; reason = 'child sessions could not be enabled (an elevated agent is needed)' }; exit 2 }
  $form = New-Object Windows.Forms.Form
  $form.Text = '%TITLE%'; $form.Width = 1040; $form.Height = 800; $form.StartPosition = 'Manual'
  $form.Left = 40; $form.Top = 40
  $rdp = New-OfControl $form
  $rdp.Dock = 'Fill'
  $ocx = $rdp.Ocx
  $ocx.Server = 'localhost'
  $ocx.DesktopWidth = 1024; $ocx.DesktopHeight = 768
  $ocx.AdvancedSettings9.EnableCredSspSupport = $true
  [OfWts]::SetChild($ocx)
  $script:seen = $false
  Save-OfStatus @{ state = 'connecting' }
  $timer = New-Object Windows.Forms.Timer; $timer.Interval = 1000
  $script:swept = @(); $script:sid = -1; $script:settleEnd = $null
  $script:t0 = (Get-Date).AddSeconds(-2); $script:deadline = (Get-Date).AddSeconds(%CONNECT%); $unattended = %UNATTENDED%
  $timer.Add_Tick({
    $c = [int]$ocx.Connected
    if (-not $script:seen) {
      # 12-19: the sign-in is not always silent. Unattended, a password prompt is never left on his screen: the window
      # closes the prompt it caused and itself. With him there (he asked), it waits for him until the deadline.
      $prompts = @(Get-Process CredentialUIBroker -ErrorAction SilentlyContinue | Where-Object { Test-OfPrompt $_ $script:t0 })
      $why = ''
      if ($unattended -and $prompts.Count -gt 0) { $why = 'Windows asked for his password: an unattended start does not wait for it' }
      elseif ((Get-Date) -ge $script:deadline) { $why = 'not connected within %CONNECT% s' }
      if ($why) {
        # A modal prompt keeps a polite close from landing (seen 12-19): its broker is ended (the same as Cancel) and
        # this window's process exits outright.
        foreach ($p in $prompts) { try { Stop-Process -Id $p.Id -Force -ErrorAction Stop } catch {} }
        Save-OfStatus @{ state = 'refused'; reason = $why }
        [Environment]::Exit(3)
      }
    }
    if ($c -eq 1 -and -not $script:seen) {
      $script:seen = $true; $script:sid = [OfWts]::ChildId(); $script:settleEnd = (Get-Date).AddSeconds(%SETTLE%)
      Save-OfStatus @{ state = 'connected'; child_session = $script:sid; settling = $true; swept = @() }
    }
    if ($c -eq 1 -and $script:settleEnd) {
      # LU2 step c: nothing of his runs twice. While the session settles, every program in the CHILD session that
      # lives outside the Windows folder is ended (his Run keys, Startup folder, Store startup tasks, logon tasks).
      $ended = @(Get-Process | Where-Object { Test-OfSweep $_ $script:sid $mySession $env:windir })
      foreach ($p in $ended) { try { Stop-Process -Id $p.Id -Force -ErrorAction Stop; $script:swept += $p.ProcessName } catch {} }
      $done = (Get-Date) -ge $script:settleEnd
      if ($ended.Count -gt 0 -or $done) {
        Save-OfStatus @{ state = 'connected'; child_session = $script:sid; settling = (-not $done); swept = @($script:swept | Sort-Object -Unique) }
      }
      if ($done) { $script:settleEnd = $null }
    }
    if ($c -eq 0 -and $script:seen) {
      Save-OfStatus @{ state = 'ended'; reason = [string]$ocx.ExtendedDisconnectReason }
      $timer.Stop(); $form.Close()
    }
  })
  $form.Add_Shown({ $ocx.Connect(); $timer.Start() })
  $form.Add_FormClosing({ if ([int]$ocx.Connected -ne 0) { try { $ocx.Disconnect() } catch {} } })
  [Windows.Forms.Application]::Run($form)
  if (-not $script:seen) { Save-OfStatus @{ state = 'ended'; reason = 'never connected: ' + [string]$ocx.ExtendedDisconnectReason } }
} catch { Save-OfStatus @{ state = 'failed'; reason = $_.Exception.Message }; exit 1 }
"""


def _powershell() -> str:
    return shutil.which("powershell.exe") or shutil.which("powershell") or "powershell.exe"


def _args(script: str) -> list:
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return [_powershell(), "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc]


def start_script(status: Path = STATUS, unattended: bool = True) -> str:
    return (START.replace("%STATUS%", str(status).replace("'", "''")).replace("%TITLE%", WINDOW_TITLE)
            .replace("%SETTLE%", str(SETTLE_S)).replace("%CONNECT%", str(CONNECT_S))
            .replace("%UNATTENDED%", "$true" if unattended else "$false"))


def verdict(facts: Dict[str, Any]) -> str:
    """One line from probe()'s facts: which path LU2 can take here, and what it waits on."""
    if facts.get("platform") != "win32":
        return "not Windows: LU2's session is a Windows feature"
    if str(facts.get("edition", "")).lower().startswith("core"):
        return "Windows Home: no child sessions on this edition; LU2 cannot run here"
    chk = facts.get("check") or {}
    if chk.get("error"):
        return "the remote desktop control could not be made: " + str(chk["error"])
    if not chk.get("accepts_child"):
        return "the remote desktop control here does not take ConnectToChildSession"
    sess = facts.get("session") or {}
    if sess.get("state") == "connected":
        return f"a child session is open (session {sess.get('child_session')}): LU2's host agent can start in it"
    sign = facts.get("signin") or {}
    if sign and not sign.get("silent"):
        return ("no saved sign-in for the local connection: an unattended start would only raise Windows' password "
                "prompt, so it is refused before any window opens; the owner runs `python "
                "host-control-agent/agent_session.py setup` once (Windows' own prompt keeps his password)")
    if sess.get("state") == "refused" and "password" in str(sess.get("reason", "")):
        return ("the last unattended start met Windows' password prompt and gave up: a start waits for the owner "
                "(he runs `python host-control-agent/agent_session.py start` and signs in once)")
    tail = "enabled" if facts.get("child_sessions_enabled") else "off until the first start (enabled then)"
    return f"a child session can be made here (child sessions {tail}); the first start may ask for his Windows password once"


SUPPRESS_KEY = r"Software\Microsoft\Terminal Server Client"
SUPPRESS_VALUE = "RemoteDesktop_SuppressWhenMinimized"


def keeps_drawing_minimized(values: Dict[str, Any]) -> bool:
    """2 keeps a minimized session drawing; the user's value wins over the machine's (the client reads HKCU first)."""
    v = values.get("user") if values.get("user") is not None else values.get("machine")
    return v == 2


def signout_target(status: Dict[str, Any], windows_child_id: int) -> int:
    """The session `stop` signs out, or 0. Only Windows' own child-session id, never the console (1) or services (0):
    the status file's id must agree with it, or nothing is signed out."""
    if windows_child_id is None or windows_child_id <= 1:
        return 0
    recorded = status.get("child_session")
    if recorded not in (None, windows_child_id):
        return 0
    return int(windows_child_id)


# LU2b (1), logs first 2026-12-20: the 12-18 starts were not silent either. Windows' prompt (CredentialUIBroker) opened
# at both and was answered 57 s and 9 s later; 12-19's were closed unanswered. Local account, no Windows Hello, no saved
# credential for TERMSRV/localhost, no delegation policy naming it: every start asks. A silent start needs one of these.
SIGNIN_TARGET = "TERMSRV/localhost"
DELEGATION_KEY = r"SOFTWARE\Policies\Microsoft\Windows\CredentialsDelegation"
DELEGATION_LISTS = ("AllowDefaultCredentials", "AllowDefCredentialsWhenNTLMOnly")


def saved_target(cmdkey_list_output: str) -> bool:
    """`cmdkey /list:TERMSRV/localhost` names a saved credential (target names only; cmdkey never prints a password)."""
    return any("target" in line.lower() and SIGNIN_TARGET.lower() in line.lower()
               for line in (cmdkey_list_output or "").splitlines())


def policy_covers(enabled: Any, entries: list) -> bool:
    """A default-credential delegation list that is on and names this PC's own connection (or every TERMSRV)."""
    return bool(enabled) and any(str(e).strip().lower() in (SIGNIN_TARGET.lower(), "termsrv/*") for e in entries)


def silent_signin(saved: Optional[bool], policy: bool) -> Dict[str, Any]:
    return {"saved_credential": saved, "delegation_policy": bool(policy), "silent": bool(saved) or bool(policy)}


def read_status() -> Dict[str, Any]:
    try:
        return json.loads(STATUS.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


if sys.platform == "win32":
    import ctypes
    import winreg

    from quiet_spawn import CREATE_NEW_CONSOLE, quiet_popen, quiet_run

    def _reg(path: str, name: str) -> Any:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as k:
                return winreg.QueryValueEx(k, name)[0]
        except OSError:
            return None

    def suppress_when_minimized() -> Dict[str, Any]:
        """`RemoteDesktop_SuppressWhenMinimized` (Terminal Server Client), read in both hives, never written here."""
        out: Dict[str, Any] = {}
        for hive, label in ((winreg.HKEY_CURRENT_USER, "user"), (winreg.HKEY_LOCAL_MACHINE, "machine")):
            try:
                with winreg.OpenKey(hive, SUPPRESS_KEY) as k:
                    out[label] = winreg.QueryValueEx(k, SUPPRESS_VALUE)[0]
            except OSError:
                out[label] = None
        out["keeps_drawing"] = keeps_drawing_minimized(out)
        return out

    def child_sessions_enabled() -> Optional[bool]:
        try:
            out = ctypes.c_int(0)
            if ctypes.WinDLL("wtsapi32").WTSIsChildSessionsEnabled(ctypes.byref(out)):
                return bool(out.value)
        except OSError:
            pass
        return None

    def signin() -> Dict[str, Any]:
        """Whether the control can sign in without a prompt: a credential Windows keeps for TERMSRV/localhost, or a
        default-credential delegation policy naming it. Read only; never a password."""
        try:
            r = quiet_run(["cmdkey", f"/list:{SIGNIN_TARGET}"], capture_output=True, text=True, timeout=20)
            saved: Optional[bool] = saved_target(r.stdout or "")
        except Exception:  # noqa: BLE001 -- unknown is not saved
            saved = None
        policy = False
        for name in DELEGATION_LISTS:
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, DELEGATION_KEY + "\\" + name) as k:
                    entries = [winreg.EnumValue(k, i)[1] for i in range(winreg.QueryInfoKey(k)[1])]
            except OSError:
                continue
            policy = policy or policy_covers(_reg(DELEGATION_KEY, name), entries)
        return silent_signin(saved, policy)

    def setup() -> Dict[str, Any]:
        """The owner's one setup step (11gh.4), from his own command line: Windows' cmdkey opens its own console and
        asks for his password; Windows keeps it for TERMSRV/localhost. OpenFist never sees, types or stores it."""
        user = os.environ.get("USERDOMAIN") or os.environ.get("COMPUTERNAME") or "."
        user = user + "\\" + os.environ.get("USERNAME", "")
        print("Windows asks for your Windows password in its own window (cmdkey); OpenFist never sees it.")
        r = quiet_run(["cmdkey", f"/add:{SIGNIN_TARGET}", f"/user:{user}", "/pass"],
                      creationflags=CREATE_NEW_CONSOLE, timeout=600)
        return {"ok": r.returncode == 0, "signin": signin()}

    def check(timeout: float = 40.0) -> Dict[str, Any]:
        try:
            r = quiet_run(_args(CHECK), capture_output=True, text=True, timeout=timeout)
        except Exception as e:  # noqa: BLE001 -- the answer is the reason
            return {"error": f"{type(e).__name__}: {e}"}
        line = next((x for x in reversed((r.stdout or "").splitlines()) if x.startswith("{")), "")
        try:
            return json.loads(line)
        except ValueError:
            return {"error": ((r.stderr or r.stdout or "").strip().splitlines() or ["no answer"])[-1][:300]}

    def probe(run_check: bool = True) -> Dict[str, Any]:
        cv = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
        sysdir = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
        facts: Dict[str, Any] = {
            "platform": "win32",
            "edition": str(_reg(cv, "EditionID") or ""),
            "build": f"{_reg(cv, 'CurrentBuild')}.{_reg(cv, 'UBR')}",
            "agent_workspace": (sysdir / "odr.exe").exists(),
            "child_sessions_enabled": child_sessions_enabled(),
            # His own setting, read and never changed: the TCP listener for remote desktop (a child session does not use it).
            "rdp_tcp_listener_on": _reg(r"SYSTEM\CurrentControlSet\Control\Terminal Server", "fDenyTSConnections") == 0,
            "session": read_status(),
            # Step b reads it first: the remote desktop client stops drawing a minimized session unless this is 2.
            "suppress_when_minimized": suppress_when_minimized(),
            # LU2b: whether a start can sign in without Windows' prompt (a saved sign-in or the delegation policy).
            "signin": signin(),
        }
        if run_check:
            facts["check"] = check()
        facts["verdict"] = verdict(facts)
        return facts

    def _alive(pid: Any) -> bool:
        if not pid:
            return False
        r = quiet_run(["tasklist", "/fi", f"PID eq {int(pid)}", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=20)
        return f'"{int(pid)}"' in (r.stdout or "")

    def start(wait_s: int = 60, unattended: bool = True) -> Dict[str, Any]:
        """unattended: a password prompt is closed at once (never left on his screen); False when he started it."""
        cur = read_status()
        if cur.get("state") in ("connecting", "connected") and _alive(cur.get("pid")):
            return {"ok": True, "already": True, "session": cur}
        STATUS.parent.mkdir(parents=True, exist_ok=True)
        STATUS.write_text(json.dumps({"state": "starting"}), encoding="utf-8")   # before the child, which writes its own
        quiet_popen(_args(start_script(unattended=unattended)))
        for _ in range(wait_s):
            time.sleep(1)
            cur = read_status()
            if cur.get("state") in ENDED:
                break
        return {"ok": cur.get("state") == "connected", "session": cur}

    def child_session_id() -> int:
        """Windows' own answer: the id of this user's child session, or -1 when there is none."""
        try:
            out = ctypes.c_ulong(0)
            if ctypes.WinDLL("wtsapi32").WTSGetChildSessionId(ctypes.byref(out)):
                return int(out.value)
        except OSError:
            pass
        return -1

    def stop() -> Dict[str, Any]:
        cur = read_status()
        pid = cur.get("pid")
        was_running = _alive(pid)
        if was_running:
            quiet_run(["taskkill", "/pid", str(int(pid))], capture_output=True, text=True, timeout=20)
        sid = signout_target(cur, child_session_id())
        if sid:
            quiet_run(["logoff", str(sid)], capture_output=True, text=True, timeout=30)
        if was_running or sid:
            STATUS.write_text(json.dumps({"state": "ended", "reason": "stopped", "signed_out": sid or None,
                                          "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}), encoding="utf-8")
        return {"ok": True, "was_running": was_running, "signed_out": sid or None}
else:
    def signin() -> Dict[str, Any]:
        return silent_signin(False, False)

    def setup() -> Dict[str, Any]:
        return {"ok": False, "reason": verdict({"platform": sys.platform})}

    def probe(run_check: bool = True) -> Dict[str, Any]:
        facts: Dict[str, Any] = {"platform": sys.platform}
        facts["verdict"] = verdict(facts)
        return facts

    def start(wait_s: int = 60, unattended: bool = True) -> Dict[str, Any]:
        return {"ok": False, "reason": verdict({"platform": sys.platform})}

    def stop() -> Dict[str, Any]:
        return {"ok": False, "reason": verdict({"platform": sys.platform})}


# --------------------------------------------------------------------------- the typed host tool (LU2 step c, master key)
ACTIONS = ("status", "probe", "start", "stop")
_presence: Optional[Callable[[], Dict[str, Any]]] = None


def bind(presence: Callable[[], Dict[str, Any]]) -> None:
    """The host agent hands over its owner_presence, so `start` knows whether he is at the PC."""
    global _presence
    _presence = presence


def start_refusal(presence: Dict[str, Any], owner_asked: bool, silent: bool = True) -> str:
    """Why `start` must not open its window now ('' = go). The window and a possible password prompt land on his
    screen: never while he plays, and while he is at the PC only when he asked for it himself. Unknown is not away."""
    level = str((presence or {}).get("level") or "")
    if level == "playing":
        return "the owner is playing: the session's window would land on his game"
    if owner_asked:
        return ""
    if level != "away":
        return ("the owner is at the PC" if level == "present" else "the host could not say whether the owner is here") + \
            ": the first start opens a window and may ask for his Windows password; he starts it himself (owner_asked)"
    if not silent:
        # LU2b: with no saved sign-in Windows always asks; an unattended start would only put a prompt on his screen.
        return ("no saved sign-in for the local connection: Windows would ask for his password; the owner runs "
                "`python host-control-agent/agent_session.py setup` once")
    return ""


class AgentSessionArgs(tool_specs.ToolArgs):
    action: str = Field("status", pattern="^(status|probe|start|stop)$", description="status | probe | start | stop")
    owner_asked: bool = Field(False, description="start while the owner is at the PC: only when he asked for it")
    wait_s: int = Field(60, ge=5, le=90, description="start: seconds to wait for the session to connect")


@tool_specs.register("agent_session", AgentSessionArgs, "LU2: OpenFist's own Windows session (a child session): its "
                     "status, the probe, start (a window 'OpenFist agent session'; refused while he is at the PC unless "
                     "he asked) and stop.", group="seat", owner_only=True)
def agent_session_tool(a: AgentSessionArgs) -> Dict[str, Any]:
    if a.action == "status":
        return {"ok": True, "session": read_status()}
    if a.action == "probe":
        return dict(probe(), ok=True)
    if a.action == "stop":
        return stop()
    presence = _presence() if _presence else {}
    seen = {k: presence.get(k) for k in ("level", "idle_seconds")}       # on the record: what start judged by
    silent = True if a.owner_asked else bool(signin().get("silent"))
    why = start_refusal(presence, a.owner_asked, silent)
    if why:
        return {"ok": False, "refused": why, "presence": seen, "session": read_status()}
    return dict(start(a.wait_s, unattended=not a.owner_asked), presence=seen)


if __name__ == "__main__":
    act = (sys.argv[1:] or ["probe"])[0]
    # From the command line it is the owner's own start (10am.3): he may answer Windows' password prompt himself.
    fn = {"probe": probe, "start": lambda: start(unattended=False), "stop": stop, "status": read_status,
          "setup": setup}.get(act)
    if fn is None:
        sys.exit("usage: agent_session.py probe|setup|start|stop|status")
    print(json.dumps(fn(), indent=1))
