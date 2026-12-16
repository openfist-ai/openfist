"""Windows platform backend — extracts Win32/PowerShell code from host_control_main.py."""

import json
import os
import re
import shutil
import subprocess

try:
    from quiet_spawn import quiet_popen, quiet_run   # every child process, no flashing windows
    import host_paths                                # 10aw LR4: a caller's path is resolved in one place
except ImportError:   # imported as a package from outside the agent directory
    import sys as _sys, pathlib as _pathlib
    _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parent.parent))
    from quiet_spawn import quiet_popen, quiet_run
    import host_paths
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .base import PlatformBackend
from . import win32_fast

# In-process ctypes path (<5 ms) is tried first; the PowerShell/Add-Type path (300 ms - 1.5 s per call)
# remains as a fallback. Set OPENFIST_HOST_WIN32_FAST=false to force the old path.
_FAST = os.getenv("OPENFIST_HOST_WIN32_FAST", "true").strip().lower() in {"1", "true", "yes", "on"}


def _run_process(
    argv: List[str],
    *,
    timeout_seconds: float = 15.0,
    input_text: Optional[str] = None,
    cwd: Optional[Path] = None,
) -> subprocess.CompletedProcess:
    try:
        return quiet_run(
            argv,
            input=input_text,
            text=True,
            capture_output=True,
            timeout=timeout_seconds,
            cwd=str(cwd) if cwd else None,
            check=False,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"required executable not found: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"subprocess timed out after {timeout_seconds}s: {argv[0]}") from exc


def _run_powershell(
    script: str,
    timeout_seconds: float = 15.0,
    input_text: Optional[str] = None,
) -> subprocess.CompletedProcess:
    return _run_process(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        timeout_seconds=timeout_seconds,
        input_text=input_text,
    )


def _parse_json_output(stdout: str) -> Any:
    text = str(stdout or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _parse_window_rows(stdout: str) -> List[Dict[str, Any]]:
    parsed = _parse_json_output(stdout)
    if parsed is None:
        return []
    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, list):
        return []
    rows: List[Dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        rows.append(
            {
                "pid": int(item.get("Id") or item.get("pid") or 0),
                "process": str(item.get("ProcessName") or item.get("process") or "").strip(),
                "title": str(item.get("MainWindowTitle") or item.get("title") or "").strip(),
                "window_handle": int(item.get("MainWindowHandle") or item.get("window_handle") or 0),
            }
        )
    return [item for item in rows if item.get("window_handle") or item.get("title")]


class WindowsBackend(PlatformBackend):

    def __init__(self) -> None:
        if _FAST:
            win32_fast.set_dpi_awareness()

    @property
    def platform_name(self) -> str:
        return "windows"

    # --- Window management ---------------------------------------------------

    def list_windows(
        self, process_filter: str = "", title_filter: str = ""
    ) -> List[Dict[str, Any]]:
        if _FAST:
            try:
                return win32_fast.list_windows(process_filter, title_filter)
            except Exception:  # noqa: BLE001 - fall back to PowerShell
                pass
        return self._list_windows_powershell(process_filter, title_filter)

    def _list_windows_powershell(
        self, process_filter: str = "", title_filter: str = ""
    ) -> List[Dict[str, Any]]:
        script = r'''
Add-Type @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public class WinEnum {
    public delegate bool EnumWinProc(IntPtr h, IntPtr lp);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWinProc cb, IntPtr lp);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    public static extern int GetWindowText(IntPtr h, StringBuilder sb, int max);
    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);

    public static List<object[]> List() {
        var r = new List<object[]>();
        EnumWindows((h, lp) => {
            if (IsWindowVisible(h)) {
                var sb = new StringBuilder(1024);
                GetWindowText(h, sb, 1024);
                var t = sb.ToString();
                if (!string.IsNullOrWhiteSpace(t)) {
                    uint pid; GetWindowThreadProcessId(h, out pid);
                    r.Add(new object[] { (long)h, (int)pid, t });
                }
            }
            return true;
        }, IntPtr.Zero);
        return r;
    }
}
"@
$wins = [WinEnum]::List()
$wins | ForEach-Object {
    $p = Get-Process -Id $_[1] -ErrorAction SilentlyContinue
    [pscustomobject]@{
        MainWindowHandle = $_[0]
        Id = $_[1]
        ProcessName = if ($p) { $p.ProcessName } else { '' }
        MainWindowTitle = $_[2]
    }
} | ConvertTo-Json -Depth 3
'''
        result = _run_powershell(script, timeout_seconds=10.0)
        if result.returncode != 0:
            raise RuntimeError(f"window_list failed: {result.stderr or result.stdout}")
        rows = _parse_window_rows(result.stdout)
        process_filter_lower = process_filter.strip().lower()
        title_filter_lower = title_filter.strip().lower()
        filtered: List[Dict[str, Any]] = []
        for item in rows:
            process_name = str(item.get("process") or "").lower()
            title = str(item.get("title") or "").lower()
            if process_filter_lower and not win32_fast.process_matches(process_filter_lower, process_name):
                continue
            if title_filter_lower and title_filter_lower not in title:
                continue
            filtered.append(item)
        return win32_fast._prefer_exact(filtered, process_filter_lower)

    def focus_window(
        self,
        pid: Optional[int],
        title: str,
        process_name: str,
        window_handle: Optional[int] = None,
    ) -> Dict[str, Any]:
        if _FAST:
            try:
                result = win32_fast.focus_window(pid, title, process_name, window_handle=window_handle)
                if result.get("ok"):
                    return result
            except RuntimeError as exc:
                if "window not found" in str(exc):
                    raise
            except Exception:  # noqa: BLE001
                pass
        result = self._focus_window_powershell(pid, title, process_name, window_handle=window_handle)
        # 10bg CAP2 C1: this path said ok without looking (the 2026-12-15 bench: 704 ms, "ok", and the next step found
        # another window in front). It is ok only when the window it named is the one in front now.
        try:
            in_front = int(self.get_foreground_window().get("window_handle") or 0)
        except Exception:  # noqa: BLE001
            in_front = 0
        verified = bool(in_front) and in_front == int(result.get("window_handle") or 0)
        result.update({"ok": verified, "verified": verified})
        return result

    def _focus_window_powershell(
        self,
        pid: Optional[int],
        title: str,
        process_name: str,
        window_handle: Optional[int] = None,
    ) -> Dict[str, Any]:
        safe_title = title.replace("'", "''")
        safe_process = process_name.replace("'", "''")
        pid_expr = str(int(pid)) if pid else "$null"
        script = rf'''
param()
Add-Type @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class WindowActivator {{
  public delegate bool EnumWinProc(IntPtr h, IntPtr lp);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWinProc cb, IntPtr lp);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)]
  public static extern int GetWindowText(IntPtr h, StringBuilder sb, int max);
  [DllImport("user32.dll")]
  public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  public static List<object[]> List() {{
      var r = new List<object[]>();
      EnumWindows((h, lp) => {{
          if (IsWindowVisible(h)) {{
              var sb = new StringBuilder(1024);
              GetWindowText(h, sb, 1024);
              var t = sb.ToString();
              if (!string.IsNullOrWhiteSpace(t)) {{
                  uint pid; GetWindowThreadProcessId(h, out pid);
                  r.Add(new object[] {{ (long)h, (int)pid, t }});
              }}
          }}
          return true;
      }}, IntPtr.Zero);
      return r;
  }}
}}
"@

$wantPid = {pid_expr}   # never $pid: PowerShell's own read-only $PID
$title = '{safe_title}'
$processName = '{safe_process}'
$targetHandle = [IntPtr]::Zero
$targetPid = 0
$targetTitle = ''
$targetProcess = ''
$askedHandle = {int(window_handle or 0)}
if ($askedHandle -ne 0) {{
  foreach ($w in [WindowActivator]::List()) {{
    if ([int64]$w[0] -eq $askedHandle) {{
      $targetHandle = [intptr]$w[0]
      $targetPid = $w[1]
      $targetTitle = [string]$w[2]
      $p0 = Get-Process -Id $w[1] -ErrorAction SilentlyContinue
      $targetProcess = if ($p0) {{ $p0.ProcessName }} else {{ '' }}
    }}
  }}
}}

if ($targetHandle -eq [IntPtr]::Zero -and $wantPid) {{
  $proc = Get-Process -Id $wantPid -ErrorAction SilentlyContinue
  if ($proc -and $proc.MainWindowHandle -ne 0) {{
    $targetHandle = [intptr]$proc.MainWindowHandle
    $targetPid = $proc.Id
    $targetTitle = $proc.MainWindowTitle
    $targetProcess = $proc.ProcessName
  }}
}}

if ($targetHandle -eq [IntPtr]::Zero -and $title) {{
  $proc = Get-Process | Where-Object {{ $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle -like "*{safe_title}*" }} | Select-Object -First 1
  if ($proc) {{
    $targetHandle = [intptr]$proc.MainWindowHandle
    $targetPid = $proc.Id
    $targetTitle = $proc.MainWindowTitle
    $targetProcess = $proc.ProcessName
  }}
}}

if ($targetHandle -eq [IntPtr]::Zero -and $processName) {{
  $proc = Get-Process -Name $processName -ErrorAction SilentlyContinue | Where-Object {{ $_.MainWindowHandle -ne 0 }} | Select-Object -First 1
  if ($proc) {{
    $targetHandle = [intptr]$proc.MainWindowHandle
    $targetPid = $proc.Id
    $targetTitle = $proc.MainWindowTitle
    $targetProcess = $proc.ProcessName
  }}
}}

if ($targetHandle -eq [IntPtr]::Zero) {{
  $wins = [WindowActivator]::List()
  foreach ($w in $wins) {{
    $wTitle = [string]$w[2]
    $wTitleLower = $wTitle.ToLower()
    $match = $false
    if ($title -and $wTitleLower.Contains($title.ToLower())) {{ $match = $true }}
    if (-not $match -and $processName) {{
      $p = Get-Process -Id $w[1] -ErrorAction SilentlyContinue
      if ($p -and $p.ProcessName.ToLower().Contains($processName.ToLower())) {{ $match = $true }}
    }}
    if ($match) {{
      $targetHandle = [intptr]$w[0]
      $targetPid = $w[1]
      $targetTitle = $wTitle
      $p2 = Get-Process -Id $w[1] -ErrorAction SilentlyContinue
      $targetProcess = if ($p2) {{ $p2.ProcessName }} else {{ '' }}
      break
    }}
  }}
}}

if ($targetHandle -eq [IntPtr]::Zero) {{
  throw 'window not found'
}}
[WindowActivator]::ShowWindowAsync($targetHandle, 9) | Out-Null
Start-Sleep -Milliseconds 120
$wshell = New-Object -ComObject WScript.Shell
[void]$wshell.AppActivate($targetPid)
[WindowActivator]::SetForegroundWindow($targetHandle) | Out-Null
[pscustomobject]@{{
  pid = $targetPid
  process = $targetProcess
  title = $targetTitle
  window_handle = [int64]$targetHandle
}} | ConvertTo-Json -Depth 3
'''
        result = _run_powershell(script, timeout_seconds=10.0)
        if result.returncode != 0:
            raise RuntimeError(f"window_focus failed: {result.stderr or result.stdout}")
        parsed = _parse_json_output(result.stdout)
        if not isinstance(parsed, dict):
            raise RuntimeError("window_focus returned invalid payload")
        return {
            "ok": True,
            "pid": int(parsed.get("pid") or 0),
            "process": str(parsed.get("process") or "").strip(),
            "title": str(parsed.get("title") or "").strip(),
            "window_handle": int(parsed.get("window_handle") or 0),
        }

    def get_foreground_window(self) -> Dict[str, Any]:
        if _FAST:
            try:
                return win32_fast.get_foreground_window()
            except Exception:  # noqa: BLE001
                pass
        return self._get_foreground_window_powershell()

    def _get_foreground_window_powershell(self) -> Dict[str, Any]:
        script = r'''
Add-Type @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class ForegroundWindowReader {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll", SetLastError=true, CharSet=CharSet.Unicode)]
  public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int maxCount);
  [DllImport("user32.dll", SetLastError=true)]
  public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);
}
"@
$handle = [ForegroundWindowReader]::GetForegroundWindow()
$builder = New-Object System.Text.StringBuilder 1024
[void][ForegroundWindowReader]::GetWindowText($handle, $builder, $builder.Capacity)
$winPid = [uint32]0   # never $pid: PowerShell's own read-only $PID (10bg CAP2 C1)
[void][ForegroundWindowReader]::GetWindowThreadProcessId($handle, [ref]$winPid)
$proc = Get-Process -Id $winPid -ErrorAction SilentlyContinue
[pscustomobject]@{
  title = $builder.ToString()
  pid = $winPid
  process = if ($proc) { $proc.ProcessName } else { '' }
  window_handle = [int64]$handle
} | ConvertTo-Json -Depth 3
'''
        result = _run_powershell(script, timeout_seconds=10.0)
        if result.returncode != 0:
            raise RuntimeError(f"active window read failed: {result.stderr or result.stdout}")
        parsed = _parse_json_output(result.stdout)
        if not isinstance(parsed, dict):
            return {"title": "", "process": "", "pid": 0, "window_handle": 0}
        return {
            "title": str(parsed.get("title") or "").strip(),
            "process": str(parsed.get("process") or "").strip(),
            "pid": int(parsed.get("pid") or 0),
            "window_handle": int(parsed.get("window_handle") or 0),
        }

    def get_window_bounds(self, window_handle: int) -> Dict[str, Any]:
        if not window_handle:
            raise ValueError("window_bounds requires a non-zero window_handle")
        if _FAST:
            try:
                return win32_fast.get_window_bounds(window_handle)
            except Exception:  # noqa: BLE001
                pass
        return self._get_window_bounds_powershell(window_handle)

    def _get_window_bounds_powershell(self, window_handle: int) -> Dict[str, Any]:
        script = rf'''
Add-Type @"
using System;
using System.Runtime.InteropServices;
public struct RECT {{ public int Left; public int Top; public int Right; public int Bottom; }}
public static class WindowRectReader {{
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
}}
"@
$rect = New-Object RECT
$ok = [WindowRectReader]::GetWindowRect([intptr]{int(window_handle)}, [ref]$rect)
if (-not $ok) {{ throw 'GetWindowRect failed' }}
[pscustomobject]@{{
  left = $rect.Left
  top = $rect.Top
  right = $rect.Right
  bottom = $rect.Bottom
  width = ($rect.Right - $rect.Left)
  height = ($rect.Bottom - $rect.Top)
}} | ConvertTo-Json -Depth 3
'''
        result = _run_powershell(script, timeout_seconds=10.0)
        if result.returncode != 0:
            raise RuntimeError(f"window_bounds failed: {result.stderr or result.stdout}")
        parsed = _parse_json_output(result.stdout)
        if not isinstance(parsed, dict):
            raise RuntimeError("window_bounds returned invalid payload")
        return {key: int(parsed.get(key) or 0) for key in ("left", "top", "right", "bottom", "width", "height")}

    # --- App / target discovery ----------------------------------------------

    def discover_launch_targets(
        self, query: str = "", limit: int = 24
    ) -> List[Dict[str, Any]]:
        normalized_query = str(query or "").strip().lower()
        safe_limit = max(1, min(int(limit or 24), 100))
        safe_query = normalized_query.replace("'", "''")
        script = rf'''
$query = '{safe_query}'
$limit = {safe_limit}
$items = New-Object System.Collections.Generic.List[object]

function Add-Candidate($type, $label, $launchValue, $confidence, $evidence, $extra) {{
  if ([string]::IsNullOrWhiteSpace($launchValue) -and [string]::IsNullOrWhiteSpace($label)) {{ return }}
  $row = [ordered]@{{
    type = $type
    label = $label
    launch_value = $launchValue
    confidence = [double]$confidence
    evidence_source = $evidence
  }}
  if ($extra -is [hashtable]) {{
    foreach ($key in $extra.Keys) {{ $row[$key] = $extra[$key] }}
  }}
  $items.Add([pscustomobject]$row) | Out-Null
}}

$roots = @(
  [Environment]::GetFolderPath('Desktop'),
  "$env:PUBLIC\Desktop",
  "$env:APPDATA\Microsoft\Windows\Start Menu\Programs",
  "$env:ProgramData\Microsoft\Windows\Start Menu\Programs"
) | Where-Object {{ $_ -and (Test-Path $_) }}

try {{ $wshell = New-Object -ComObject WScript.Shell }} catch {{ $wshell = $null }}
if ($wshell) {{
  foreach ($root in $roots) {{
    Get-ChildItem -Path $root -Recurse -File -Include *.lnk -ErrorAction SilentlyContinue |
      Select-Object -First ($limit * 3) |
      ForEach-Object {{
        $name = $_.BaseName
        $full = $_.FullName
        if ($query) {{
          $hay = ($name + ' ' + $full).ToLowerInvariant()
          if ($hay -notlike "*$query*") {{ return }}
        }}
        try {{
          $shortcut = $wshell.CreateShortcut($full)
          $targetPath = [string]$shortcut.TargetPath
          Add-Candidate 'shortcut' $name ($targetPath -or $full) 0.86 'shortcut_index' @{{
            path = $full
            target_path = $targetPath
          }}
        }} catch {{}}
      }}
  }}
}}

if ($query) {{
  Get-Command "$query*" -CommandType Application -ErrorAction SilentlyContinue |
    Select-Object -First $limit |
    ForEach-Object {{
      Add-Candidate 'exe' $_.Name $_.Source 0.78 'path_executable' @{{ path = $_.Source }}
    }}

  try {{
    Get-StartApps |
      Where-Object {{ $_.Name -like "*$query*" -or $_.AppID -like "*$query*" }} |
      Select-Object -First $limit |
      ForEach-Object {{
        Add-Candidate 'uwp_app' $_.Name $_.AppID 0.74 'startapps' @{{ app_id = $_.AppID }}
      }}
  }} catch {{}}
}}

$items | Select-Object -First $limit | ConvertTo-Json -Depth 6
'''
        result = _run_powershell(script, timeout_seconds=18.0)
        candidates: List[Dict[str, Any]] = []
        if result.returncode == 0:
            parsed = _parse_json_output(result.stdout)
            if isinstance(parsed, dict):
                parsed = [parsed]
            if isinstance(parsed, list):
                for item in parsed:
                    if isinstance(item, dict):
                        candidates.append(dict(item))
        return candidates[:safe_limit]

    def resolve_app_launch_command(
        self, app_id: str, args: List[str], cwd: Optional[str]
    ) -> Tuple[List[str], Optional[Path], str]:
        normalized = str(app_id or "").strip().lower()
        safe_args = [str(item) for item in (args or [])]
        working_dir = host_paths.safe_resolve(Path(cwd), cwd) if cwd else None
        windows_aliases: Dict[str, List[str]] = {
            "notepad": ["notepad.exe"],
            "calculator": ["calc.exe"],
            "calc": ["calc.exe"],
            "powershell": ["powershell.exe"],
            "cmd": ["cmd.exe"],
            "explorer": ["explorer.exe"],
            "paint": ["mspaint.exe"],
            "wordpad": ["write.exe"],
            "chrome": ["cmd", "/c", "start", "", "chrome"],
            "edge": ["cmd", "/c", "start", "", "msedge"],
            "firefox": ["cmd", "/c", "start", "", "firefox"],
            "excel": ["cmd", "/c", "start", "", "excel"],
        }
        base = windows_aliases.get(normalized, [normalized])
        return base + safe_args, working_dir, normalized

    def app_launch_popen_kwargs(self) -> Dict[str, Any]:
        import subprocess as _subprocess
        return {"creationflags": _subprocess.CREATE_NEW_CONSOLE}

    # --- Script / shell execution --------------------------------------------

    def run_script(
        self,
        script: str,
        language: str = "auto",
        timeout_seconds: float = 30.0,
        cwd: Optional[str] = None,
    ) -> subprocess.CompletedProcess:
        if language == "auto":
            language = self.get_native_shell()

        working_dir = host_paths.safe_resolve(Path(cwd), cwd) if cwd else None

        if language in {"powershell", "ps1"}:
            return _run_process(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                timeout_seconds=timeout_seconds,
                cwd=working_dir,
            )
        if language == "pwsh":
            return _run_process(
                ["pwsh", "-NoProfile", "-Command", script],
                timeout_seconds=timeout_seconds,
                cwd=working_dir,
            )
        if language in {"cmd", "bat"}:
            return _run_process(
                ["cmd", "/c", script],
                timeout_seconds=timeout_seconds,
                cwd=working_dir,
            )
        if language == "python":
            return _run_process(
                ["python", "-c", script],
                timeout_seconds=timeout_seconds,
                cwd=working_dir,
            )
        if language in {"bash", "sh"}:
            bash_path = shutil.which("bash")
            if not bash_path:
                raise RuntimeError("bash is not available on this Windows system (install Git Bash or WSL)")
            return _run_process(
                [bash_path, "-c", script],
                timeout_seconds=timeout_seconds,
                cwd=working_dir,
            )
        raise RuntimeError(f"unsupported script language on Windows: {language}")

    def get_native_shell(self) -> str:
        return "powershell"

    # --- Notification --------------------------------------------------------

    def send_notification(self, title: str, body: str) -> Dict[str, Any]:
        # A Windows toast (non-blocking, no focus steal). The previous WScript Popup was a modal dialog
        # that held focus for 3 s and could swallow the agent's next keystrokes.
        safe_title = title.replace("'", "''").replace("&", "&amp;").replace("<", "&lt;")
        safe_body = body.replace("'", "''").replace("&", "&amp;").replace("<", "&lt;")
        script = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
            "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null; "
            f"$xml = '<toast><visual><binding template=\"ToastGeneric\"><text>{safe_title}</text><text>{safe_body}</text></binding></visual></toast>'; "
            "$doc = New-Object Windows.Data.Xml.Dom.XmlDocument; $doc.LoadXml($xml); "
            "$toast = New-Object Windows.UI.Notifications.ToastNotification $doc; "
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Open Fist').Show($toast)"
        )
        try:
            quiet_popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return {"ok": True, "title": title, "body": body, "method": "toast"}
        except Exception:  # noqa: BLE001
            result = _run_powershell(
                f"$wshell = New-Object -ComObject WScript.Shell; [void]$wshell.Popup('{safe_body}', 3, '{safe_title}', 64)",
                timeout_seconds=5.0,
            )
            return {"ok": result.returncode == 0, "title": title, "body": body, "method": "popup"}
