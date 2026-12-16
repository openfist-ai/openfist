"""macOS platform backend — osascript / JXA implementations."""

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


def _run_osascript(script: str, timeout_seconds: float = 10.0) -> subprocess.CompletedProcess:
    return _run_process(["osascript", "-e", script], timeout_seconds=timeout_seconds)


def _run_jxa(script: str, timeout_seconds: float = 10.0) -> subprocess.CompletedProcess:
    return _run_process(["osascript", "-l", "JavaScript", "-e", script], timeout_seconds=timeout_seconds)


class MacOSBackend(PlatformBackend):

    @property
    def platform_name(self) -> str:
        return "macos"

    # --- Window management ---------------------------------------------------

    def list_windows(
        self, process_filter: str = "", title_filter: str = ""
    ) -> List[Dict[str, Any]]:
        jxa = '''
(() => {
    const se = Application("System Events");
    const procs = se.processes.whose({visible: true})();
    const results = [];
    for (const p of procs) {
        try {
            const pName = p.name();
            const pid = p.unixId();
            const wins = p.windows();
            for (const w of wins) {
                try {
                    results.push({
                        pid: pid,
                        process: pName,
                        title: w.name() || "",
                        window_handle: w.properties().id || 0
                    });
                } catch(e) {}
            }
        } catch(e) {}
    }
    return JSON.stringify(results);
})()
'''
        result = _run_jxa(jxa, timeout_seconds=10.0)
        if result.returncode != 0:
            return []
        try:
            rows = json.loads(result.stdout.strip())
        except (json.JSONDecodeError, ValueError):
            return []
        if not isinstance(rows, list):
            return []
        process_lower = process_filter.strip().lower()
        title_lower = title_filter.strip().lower()
        filtered = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            pname = str(item.get("process") or "").lower()
            wtitle = str(item.get("title") or "").lower()
            if process_lower and process_lower not in pname:
                continue
            if title_lower and title_lower not in wtitle:
                continue
            filtered.append({
                "pid": int(item.get("pid") or 0),
                "process": str(item.get("process") or "").strip(),
                "title": str(item.get("title") or "").strip(),
                "window_handle": int(item.get("window_handle") or 0),
            })
        return filtered

    def focus_window(
        self,
        pid: Optional[int],
        title: str,
        process_name: str,
        window_handle: Optional[int] = None,
    ) -> Dict[str, Any]:
        # Try by process name first
        target = process_name or title
        if target:
            safe = target.replace('"', '\\"')
            script = f'tell application "{safe}" to activate'
            result = _run_osascript(script, timeout_seconds=5.0)
            if result.returncode == 0:
                return {
                    "ok": True,
                    "pid": pid or 0,
                    "process": process_name,
                    "title": title,
                    "window_handle": 0,
                }
        raise RuntimeError("window not found")

    def get_foreground_window(self) -> Dict[str, Any]:
        jxa = '''
(() => {
    const se = Application("System Events");
    const fp = se.processes.whose({frontmost: true})();
    if (fp.length === 0) return JSON.stringify({title:"",process:"",pid:0,window_handle:0});
    const p = fp[0];
    const name = p.name();
    const pid = p.unixId();
    let title = "";
    try { title = p.windows[0].name() || ""; } catch(e) {}
    return JSON.stringify({title:title,process:name,pid:pid,window_handle:0});
})()
'''
        result = _run_jxa(jxa, timeout_seconds=5.0)
        if result.returncode != 0:
            return {"title": "", "process": "", "pid": 0, "window_handle": 0}
        try:
            parsed = json.loads(result.stdout.strip())
        except (json.JSONDecodeError, ValueError):
            return {"title": "", "process": "", "pid": 0, "window_handle": 0}
        return {
            "title": str(parsed.get("title") or "").strip(),
            "process": str(parsed.get("process") or "").strip(),
            "pid": int(parsed.get("pid") or 0),
            "window_handle": int(parsed.get("window_handle") or 0),
        }

    def get_window_bounds(self, window_handle: int) -> Dict[str, Any]:
        jxa = '''
(() => {
    const se = Application("System Events");
    const fp = se.processes.whose({frontmost: true})();
    if (fp.length === 0) return JSON.stringify({});
    const w = fp[0].windows[0];
    const pos = w.position();
    const sz = w.size();
    return JSON.stringify({left:pos[0],top:pos[1],width:sz[0],height:sz[1],right:pos[0]+sz[0],bottom:pos[1]+sz[1]});
})()
'''
        result = _run_jxa(jxa, timeout_seconds=5.0)
        if result.returncode != 0:
            raise RuntimeError("window_bounds failed on macOS")
        try:
            parsed = json.loads(result.stdout.strip())
        except (json.JSONDecodeError, ValueError):
            raise RuntimeError("window_bounds returned invalid payload")
        return {key: int(parsed.get(key) or 0) for key in ("left", "top", "right", "bottom", "width", "height")}

    # --- App / target discovery ----------------------------------------------

    def discover_launch_targets(
        self, query: str = "", limit: int = 24
    ) -> List[Dict[str, Any]]:
        candidates: List[Dict[str, Any]] = []
        safe_limit = max(1, min(limit, 100))
        query_lower = str(query or "").strip().lower()

        # Scan /Applications and ~/Applications
        app_dirs = [Path("/Applications"), Path.home() / "Applications"]
        for app_dir in app_dirs:
            if not app_dir.exists():
                continue
            for entry in app_dir.iterdir():
                if not entry.name.endswith(".app"):
                    continue
                name = entry.stem
                if query_lower and query_lower not in name.lower():
                    continue
                candidates.append({
                    "type": "app",
                    "label": name,
                    "launch_value": name,
                    "path": str(entry),
                    "confidence": 0.85,
                    "evidence_source": "applications_dir",
                })
                if len(candidates) >= safe_limit:
                    break

        # Spotlight search
        if query_lower and len(candidates) < safe_limit:
            result = _run_process(
                ["mdfind", f"kMDItemKind == 'Application' && kMDItemDisplayName == '*{query}*'"],
                timeout_seconds=8.0,
            )
            if result.returncode == 0:
                for line in result.stdout.strip().splitlines()[:safe_limit]:
                    path = line.strip()
                    if not path or not path.endswith(".app"):
                        continue
                    name = Path(path).stem
                    candidates.append({
                        "type": "app",
                        "label": name,
                        "launch_value": name,
                        "path": path,
                        "confidence": 0.80,
                        "evidence_source": "spotlight",
                    })

        return candidates[:safe_limit]

    def resolve_app_launch_command(
        self, app_id: str, args: List[str], cwd: Optional[str]
    ) -> Tuple[List[str], Optional[Path], str]:
        normalized = str(app_id or "").strip().lower()
        safe_args = [str(item) for item in (args or [])]
        working_dir = host_paths.safe_resolve(Path(cwd), cwd) if cwd else None
        mac_aliases: Dict[str, List[str]] = {
            "notepad": ["open", "-a", "TextEdit"],
            "calculator": ["open", "-a", "Calculator"],
            "chrome": ["open", "-a", "Google Chrome"],
            "edge": ["open", "-a", "Microsoft Edge"],
            "firefox": ["open", "-a", "Firefox"],
            "excel": ["open", "-a", "Microsoft Excel"],
            "terminal": ["open", "-a", "Terminal"],
        }
        base = mac_aliases.get(normalized)
        if base is None:
            base = ["open", "-a", normalized]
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
            return _run_process(
                ["python3", "-c", script],
                timeout_seconds=timeout_seconds,
                cwd=working_dir,
            )
        if language == "pwsh":
            if not shutil.which("pwsh"):
                raise RuntimeError("PowerShell Core (pwsh) is not installed on this macOS system")
            return _run_process(
                ["pwsh", "-NoProfile", "-Command", script],
                timeout_seconds=timeout_seconds,
                cwd=working_dir,
            )
        if language == "osascript":
            return _run_osascript(script, timeout_seconds=timeout_seconds)
        raise RuntimeError(f"unsupported script language on macOS: {language}")

    def get_native_shell(self) -> str:
        shell = os.environ.get("SHELL", "/bin/zsh")
        if "zsh" in shell:
            return "zsh"
        return "bash"

    # --- Notification --------------------------------------------------------

    def send_notification(self, title: str, body: str) -> Dict[str, Any]:
        safe_title = title.replace('"', '\\"')
        safe_body = body.replace('"', '\\"')
        result = _run_osascript(
            f'display notification "{safe_body}" with title "{safe_title}"',
            timeout_seconds=5.0,
        )
        return {"ok": result.returncode == 0, "title": title, "body": body}
