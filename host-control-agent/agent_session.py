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
  * `stop()`   -- closes that window (WM_CLOSE by taskkill without /f): the child session signs out with it.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parent.parent
STATUS = ROOT / "evaluation" / "agent-session.json"
WINDOW_TITLE = "OpenFist agent session"
RDP_CLSID = "1df7c823-b2d4-4b54-975a-f2ac5d7cf8b8"          # MsRdpClient11NotSafeForScripting, read from mstscax's type library
EXT_SETTINGS_IID = "302D8188-0052-4807-806A-362B628F9AC5"   # IMsRdpExtendedSettings (IUnknown: put_Property, get_Property)
ENDED = ("connected", "ended", "failed", "refused")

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
  $timer.Add_Tick({
    $c = [int]$ocx.Connected
    if ($c -eq 1 -and -not $script:seen) { $script:seen = $true; Save-OfStatus @{ state = 'connected'; child_session = [OfWts]::ChildId() } }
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


def start_script(status: Path = STATUS) -> str:
    return START.replace("%STATUS%", str(status).replace("'", "''")).replace("%TITLE%", WINDOW_TITLE)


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
    tail = "enabled" if facts.get("child_sessions_enabled") else "off until the first start (enabled then)"
    return f"a child session can be made here (child sessions {tail}); the first start may ask for his Windows password once"


def read_status() -> Dict[str, Any]:
    try:
        return json.loads(STATUS.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


if sys.platform == "win32":
    import ctypes
    import winreg

    from quiet_spawn import quiet_popen, quiet_run

    def _reg(path: str, name: str) -> Any:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as k:
                return winreg.QueryValueEx(k, name)[0]
        except OSError:
            return None

    def child_sessions_enabled() -> Optional[bool]:
        try:
            out = ctypes.c_int(0)
            if ctypes.WinDLL("wtsapi32").WTSIsChildSessionsEnabled(ctypes.byref(out)):
                return bool(out.value)
        except OSError:
            pass
        return None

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

    def start(wait_s: int = 60) -> Dict[str, Any]:
        cur = read_status()
        if cur.get("state") in ("connecting", "connected") and _alive(cur.get("pid")):
            return {"ok": True, "already": True, "session": cur}
        STATUS.parent.mkdir(parents=True, exist_ok=True)
        STATUS.write_text(json.dumps({"state": "starting"}), encoding="utf-8")   # before the child, which writes its own
        quiet_popen(_args(start_script()))
        for _ in range(wait_s):
            time.sleep(1)
            cur = read_status()
            if cur.get("state") in ENDED:
                break
        return {"ok": cur.get("state") == "connected", "session": cur}

    def stop() -> Dict[str, Any]:
        cur = read_status()
        pid = cur.get("pid")
        if not _alive(pid):
            return {"ok": True, "was_running": False, "session": cur}
        quiet_run(["taskkill", "/pid", str(int(pid))], capture_output=True, text=True, timeout=20)
        return {"ok": True, "was_running": True}
else:
    def probe(run_check: bool = True) -> Dict[str, Any]:
        facts: Dict[str, Any] = {"platform": sys.platform}
        facts["verdict"] = verdict(facts)
        return facts

    def start(wait_s: int = 60) -> Dict[str, Any]:
        return {"ok": False, "reason": verdict({"platform": sys.platform})}

    def stop() -> Dict[str, Any]:
        return {"ok": False, "reason": verdict({"platform": sys.platform})}


if __name__ == "__main__":
    act = (sys.argv[1:] or ["probe"])[0]
    fn = {"probe": probe, "start": start, "stop": stop, "status": read_status}.get(act)
    if fn is None:
        sys.exit("usage: agent_session.py probe|start|stop|status")
    print(json.dumps(fn(), indent=1))
