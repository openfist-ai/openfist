"""Linux platform backend — xdotool / wmctrl / .desktop file implementations."""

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


def _is_wayland() -> bool:
    return os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"


class LinuxBackend(PlatformBackend):

    @property
    def platform_name(self) -> str:
        return "linux"

    # --- Window management ---------------------------------------------------

    def list_windows(
        self, process_filter: str = "", title_filter: str = ""
    ) -> List[Dict[str, Any]]:
        # Prefer wmctrl for richer output
        if shutil.which("wmctrl"):
            return self._list_windows_wmctrl(process_filter, title_filter)
        if shutil.which("xdotool"):
            return self._list_windows_xdotool(process_filter, title_filter)
        return []

    def _list_windows_wmctrl(
        self, process_filter: str, title_filter: str
    ) -> List[Dict[str, Any]]:
        result = _run_process(["wmctrl", "-lp"], timeout_seconds=5.0)
        if result.returncode != 0:
            return []
        process_lower = process_filter.strip().lower()
        title_lower = title_filter.strip().lower()
        rows: List[Dict[str, Any]] = []
        for line in result.stdout.splitlines():
            parts = line.split(None, 4)
            if len(parts) < 5:
                continue
            wid_hex, desktop, pid_str, _host = parts[0], parts[1], parts[2], parts[3]
            title = parts[4] if len(parts) > 4 else ""
            pid = int(pid_str)
            # Resolve process name from /proc
            process_name = ""
            try:
                cmdline = Path(f"/proc/{pid}/comm").read_text().strip()
                process_name = cmdline
            except OSError:
                pass
            if process_lower and process_lower not in process_name.lower():
                continue
            if title_lower and title_lower not in title.lower():
                continue
            try:
                wid = int(wid_hex, 16)
            except ValueError:
                wid = 0
            rows.append({
                "pid": pid,
                "process": process_name,
                "title": title.strip(),
                "window_handle": wid,
            })
        return rows

    def _list_windows_xdotool(
        self, process_filter: str, title_filter: str
    ) -> List[Dict[str, Any]]:
        result = _run_process(
            ["xdotool", "search", "--onlyvisible", "--name", ""],
            timeout_seconds=5.0,
        )
        if result.returncode != 0:
            return []
        process_lower = process_filter.strip().lower()
        title_lower = title_filter.strip().lower()
        rows: List[Dict[str, Any]] = []
        for wid_str in result.stdout.strip().splitlines():
            wid_str = wid_str.strip()
            if not wid_str:
                continue
            wid = int(wid_str)
            # Get title
            name_result = _run_process(["xdotool", "getwindowname", wid_str], timeout_seconds=2.0)
            title = name_result.stdout.strip() if name_result.returncode == 0 else ""
            # Get PID
            pid_result = _run_process(["xdotool", "getwindowpid", wid_str], timeout_seconds=2.0)
            pid = int(pid_result.stdout.strip()) if pid_result.returncode == 0 and pid_result.stdout.strip().isdigit() else 0
            # Resolve process name
            process_name = ""
            if pid:
                try:
                    process_name = Path(f"/proc/{pid}/comm").read_text().strip()
                except OSError:
                    pass
            if process_lower and process_lower not in process_name.lower():
                continue
            if title_lower and title_lower not in title.lower():
                continue
            rows.append({
                "pid": pid,
                "process": process_name,
                "title": title,
                "window_handle": wid,
            })
        return rows

    def focus_window(
        self,
        pid: Optional[int],
        title: str,
        process_name: str,
        window_handle: Optional[int] = None,
    ) -> Dict[str, Any]:
        # Try wmctrl first
        if shutil.which("wmctrl") and title:
            result = _run_process(["wmctrl", "-a", title], timeout_seconds=5.0)
            if result.returncode == 0:
                return {
                    "ok": True,
                    "pid": pid or 0,
                    "process": process_name,
                    "title": title,
                    "window_handle": 0,
                }
        # Fallback to xdotool
        if shutil.which("xdotool"):
            search_args = ["xdotool", "search", "--onlyvisible"]
            if title:
                search_args.extend(["--name", title])
            elif process_name:
                search_args.extend(["--name", process_name])
            search_result = _run_process(search_args, timeout_seconds=5.0)
            if search_result.returncode == 0 and search_result.stdout.strip():
                wid = search_result.stdout.strip().splitlines()[0].strip()
                _run_process(["xdotool", "windowactivate", wid], timeout_seconds=5.0)
                return {
                    "ok": True,
                    "pid": pid or 0,
                    "process": process_name,
                    "title": title,
                    "window_handle": int(wid) if wid.isdigit() else 0,
                }
        raise RuntimeError("window not found (install wmctrl or xdotool for window management)")

    def get_foreground_window(self) -> Dict[str, Any]:
        if not shutil.which("xdotool"):
            return {"title": "", "process": "", "pid": 0, "window_handle": 0}
        wid_result = _run_process(["xdotool", "getactivewindow"], timeout_seconds=3.0)
        if wid_result.returncode != 0 or not wid_result.stdout.strip():
            return {"title": "", "process": "", "pid": 0, "window_handle": 0}
        wid = wid_result.stdout.strip()
        name_result = _run_process(["xdotool", "getwindowname", wid], timeout_seconds=2.0)
        title = name_result.stdout.strip() if name_result.returncode == 0 else ""
        pid_result = _run_process(["xdotool", "getwindowpid", wid], timeout_seconds=2.0)
        pid = int(pid_result.stdout.strip()) if pid_result.returncode == 0 and pid_result.stdout.strip().isdigit() else 0
        process_name = ""
        if pid:
            try:
                process_name = Path(f"/proc/{pid}/comm").read_text().strip()
            except OSError:
                pass
        return {
            "title": title,
            "process": process_name,
            "pid": pid,
            "window_handle": int(wid) if wid.isdigit() else 0,
        }

    def get_window_bounds(self, window_handle: int) -> Dict[str, Any]:
        if not shutil.which("xdotool"):
            raise RuntimeError("xdotool is required for window_bounds on Linux")
        result = _run_process(
            ["xdotool", "getwindowgeometry", "--shell", str(window_handle)],
            timeout_seconds=3.0,
        )
        if result.returncode != 0:
            raise RuntimeError(f"window_bounds failed: {result.stderr or result.stdout}")
        # Parse shell output: WINDOW=..., X=..., Y=..., WIDTH=..., HEIGHT=...
        values: Dict[str, int] = {}
        for line in result.stdout.splitlines():
            if "=" in line:
                key, _, val = line.partition("=")
                try:
                    values[key.strip().lower()] = int(val.strip())
                except ValueError:
                    pass
        left = values.get("x", 0)
        top = values.get("y", 0)
        width = values.get("width", 0)
        height = values.get("height", 0)
        return {
            "left": left,
            "top": top,
            "right": left + width,
            "bottom": top + height,
            "width": width,
            "height": height,
        }

    # --- App / target discovery ----------------------------------------------

    def discover_launch_targets(
        self, query: str = "", limit: int = 24
    ) -> List[Dict[str, Any]]:
        candidates: List[Dict[str, Any]] = []
        safe_limit = max(1, min(limit, 100))
        query_lower = str(query or "").strip().lower()

        # Parse .desktop files
        xdg_data_dirs = os.environ.get("XDG_DATA_DIRS", "/usr/share:/usr/local/share").split(":")
        app_dirs = [Path(d) / "applications" for d in xdg_data_dirs]
        app_dirs.append(Path.home() / ".local" / "share" / "applications")

        seen: set = set()
        for app_dir in app_dirs:
            if not app_dir.exists():
                continue
            for desktop_file in app_dir.glob("*.desktop"):
                if desktop_file.name in seen:
                    continue
                seen.add(desktop_file.name)
                try:
                    content = desktop_file.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                name = ""
                exec_cmd = ""
                for line in content.splitlines():
                    if line.startswith("Name=") and not name:
                        name = line[5:].strip()
                    elif line.startswith("Exec=") and not exec_cmd:
                        exec_cmd = line[5:].strip()
                        # Remove field codes like %f %u %U etc.
                        exec_cmd = re.sub(r'%[fFuUdDnNickvm]', '', exec_cmd).strip()
                if not name:
                    continue
                if query_lower and query_lower not in name.lower() and query_lower not in exec_cmd.lower():
                    continue
                candidates.append({
                    "type": "desktop_entry",
                    "label": name,
                    "launch_value": exec_cmd or name,
                    "path": str(desktop_file),
                    "confidence": 0.82,
                    "evidence_source": "desktop_files",
                })
                if len(candidates) >= safe_limit:
                    break
            if len(candidates) >= safe_limit:
                break

        # which fallback
        if query_lower and len(candidates) < safe_limit:
            exe_path = shutil.which(query_lower)
            if exe_path:
                candidates.append({
                    "type": "exe",
                    "label": query_lower,
                    "launch_value": exe_path,
                    "path": exe_path,
                    "confidence": 0.75,
                    "evidence_source": "which",
                })

        return candidates[:safe_limit]

    def resolve_app_launch_command(
        self, app_id: str, args: List[str], cwd: Optional[str]
    ) -> Tuple[List[str], Optional[Path], str]:
        normalized = str(app_id or "").strip().lower()
        safe_args = [str(item) for item in (args or [])]
        working_dir = host_paths.safe_resolve(Path(cwd), cwd) if cwd else None
        linux_aliases: Dict[str, List[str]] = {
            "chrome": ["google-chrome"],
            "edge": ["microsoft-edge"],
            "firefox": ["firefox"],
            "calculator": ["gnome-calculator"],
            "notepad": ["gedit"],
            "terminal": ["gnome-terminal"],
            "files": ["nautilus"],
        }
        base = linux_aliases.get(normalized, [normalized])
        return base + safe_args, working_dir, normalized

    def app_launch_popen_kwargs(self) -> Dict[str, Any]:
        return {}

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

        if language in {"bash", "sh"}:
            return _run_process(
                ["bash", "-c", script],
                timeout_seconds=timeout_seconds,
                cwd=working_dir,
            )
        if language == "zsh":
            return _run_process(
                ["zsh", "-c", script],
                timeout_seconds=timeout_seconds,
                cwd=working_dir,
            )
        if language == "python":
            python_cmd = "python3" if shutil.which("python3") else "python"
            return _run_process(
                [python_cmd, "-c", script],
                timeout_seconds=timeout_seconds,
                cwd=working_dir,
            )
        if language == "pwsh":
            if not shutil.which("pwsh"):
                raise RuntimeError("PowerShell Core (pwsh) is not installed on this Linux system")
            return _run_process(
                ["pwsh", "-NoProfile", "-Command", script],
                timeout_seconds=timeout_seconds,
                cwd=working_dir,
            )
        if language in {"powershell", "ps1"}:
            # On Linux, "powershell" means pwsh
            if not shutil.which("pwsh"):
                raise RuntimeError("PowerShell Core (pwsh) is required for powershell scripts on Linux")
            return _run_process(
                ["pwsh", "-NoProfile", "-Command", script],
                timeout_seconds=timeout_seconds,
                cwd=working_dir,
            )
        raise RuntimeError(f"unsupported script language on Linux: {language}")

    def get_native_shell(self) -> str:
        return "bash"

    # --- Notification --------------------------------------------------------

    def send_notification(self, title: str, body: str) -> Dict[str, Any]:
        if shutil.which("notify-send"):
            result = _run_process(["notify-send", title, body], timeout_seconds=5.0)
            return {"ok": result.returncode == 0, "title": title, "body": body}
        return {"ok": False, "title": title, "body": body, "detail": "notify-send not available"}
