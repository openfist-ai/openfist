"""10bg CAP2 C4: launch an app by the name the shell knows it by.

CreateProcess finds a program only on PATH; Windows' shell also knows the App Paths registry (Office's WINWORD,
POWERPNT, OUTLOOK ...) and Store apps by their AppUserModelID. The service's records had `app_launch winword` and
`app_launch microsoft.windowscalculator_8wekyb3d8bbwe!app` answering 404 on a PC that has both. This is the one place
a Windows app name becomes a command line (`host_control_main.resolve_app_launch_command` calls it).
"""
from __future__ import annotations

import os
import re
import shutil
from typing import Callable, Dict, List, Optional, Tuple

# What people call an app -> the program's own name.
FRIENDLY_NAMES: Dict[str, str] = {
    "word": "winword", "microsoft word": "winword", "ms word": "winword",
    "excel": "excel", "microsoft excel": "excel", "ms excel": "excel",
    "powerpoint": "powerpnt", "microsoft powerpoint": "powerpnt", "power point": "powerpnt",
    "outlook": "outlook", "microsoft outlook": "outlook",
    "onenote": "onenote", "microsoft onenote": "onenote",
    "access": "msaccess", "microsoft access": "msaccess",
    "publisher": "mspub", "microsoft publisher": "mspub",
}

# Programs better launched by their App Paths path than by an alias (the pid is then the app's own).
PREFER_APP_PATHS = {"winword", "excel", "powerpnt", "outlook", "onenote", "msaccess", "mspub"}

# Store apps OpenFist already has an alias for: the alias keeps the window pick's process names.
KNOWN_AUMIDS: Dict[str, str] = {
    "microsoft.windowscalculator_8wekyb3d8bbwe!app": "calculator",
    "microsoft.windowsnotepad_8wekyb3d8bbwe!app": "notepad",
    "microsoft.paint_8wekyb3d8bbwe!app": "paint",
}

_AUMID = re.compile(r"^[a-z0-9][a-z0-9.\-]*_[a-z0-9]+![a-z0-9][a-z0-9.\-]*$")
_APP_PATHS_KEY = r"Software\Microsoft\Windows\CurrentVersion\App Paths"


def registry_app_path(exe_name: str) -> Optional[str]:
    """The App Paths entry for `exe_name` (HKCU first, then HKLM), or None. Windows only."""
    try:
        import winreg  # noqa: PLC0415
    except ImportError:
        return None
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, _APP_PATHS_KEY + "\\" + exe_name) as key:
                value = winreg.QueryValueEx(key, "")[0]
        except OSError:
            continue
        if value:
            return str(value)
    return None


def _clean_path(value: str) -> str:
    return os.path.expandvars(str(value or "").strip().strip('"'))


def store_package_installed(family: str) -> bool:
    """A Store app's package family has its folder under the user's LOCALAPPDATA\\Packages once installed."""
    base = os.environ.get("LOCALAPPDATA", "")
    return bool(base and family) and os.path.isdir(os.path.join(base, "Packages", family))


def is_aumid(name: str) -> bool:
    return bool(_AUMID.match(str(name or "").strip().lower()))


def aumid_app_name(aumid: str) -> str:
    """A short name for a Store app: 'microsoft.windowscalculator_8wekyb3d8bbwe!app' -> 'windowscalculator'."""
    package = str(aumid or "").lower().split("_", 1)[0]
    return package.rsplit(".", 1)[-1] or package


def resolve_windows(
    app_id: str,
    aliases: Dict[str, List[str]],
    which: Callable[[str], Optional[str]] = shutil.which,
    app_path: Callable[[str], Optional[str]] = registry_app_path,
    exists: Callable[[str], bool] = os.path.isfile,
    package_installed: Optional[Callable[[str], bool]] = None,
) -> Tuple[List[str], str, bool]:
    """(argv, resolved app id, shell_launch). shell_launch means argv[0] is Explorer handing the launch to the
    shell: the launched app is the resolved id, never Explorer (the typing guard must not trust his Explorer)."""
    name = str(app_id or "").strip().lower()
    if name.endswith(".exe") and os.sep not in name and "/" not in name:
        bare = name[:-4]
    else:
        bare = name
    if is_aumid(name):
        known = KNOWN_AUMIDS.get(name)
        if known:
            return list(aliases.get(known, [known])), known, False
        installed = package_installed or store_package_installed
        if not installed(name.split("!", 1)[0]):
            return [name], name, False      # not installed here: the launch answers 404, no shell error dialog
        return ["explorer.exe", "shell:AppsFolder\\" + name], aumid_app_name(name), True
    program = FRIENDLY_NAMES.get(bare, bare)
    if program in PREFER_APP_PATHS or program not in aliases:
        if program not in aliases and which(program):
            return [program], program, False
        found = app_path(program + ".exe")
        if found:
            path = _clean_path(found)
            if path and exists(path):
                return [path], program, False
    if program in aliases:
        return list(aliases[program]), program, False
    return ([name], name, False) if program == bare else ([program], program, False)
