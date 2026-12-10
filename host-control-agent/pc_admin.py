"""pc_admin.py -- wishlist H1, H2, H3 (REQUIREMENTS 11fc): the PC's administration, its package managers and its
containers, as structured tools.

The owner, 2026-11-29: "anything the user can do, openfist does it or asks for permission ... I want openfist to
operate as a person." A person runs services.msc, Task Scheduler, the firewall, winget and docker; OpenFist could only
reach them by writing a script. These tools give the model (and the owner's own phrases) one call each, with
structured answers, and give the permission door (11fa) a clear act to ask about:

- H1 `win_service` (list/status/start/stop/restart/set_startup), `scheduled_task` (list/info/run/end/enable/disable/
  create/delete), `firewall_rule` (list/add/remove/enable/disable), `installed_apps`, `drivers`, `disk_health`.
- H2 `package` -- winget, choco, scoop, pip, npm, dotnet tool, brew, apt: search/list/show/install/uninstall/upgrade.
- H3 `container` -- docker ps/images/logs/start/stop/restart/rm/run/pull/inspect/stats and compose ps/up/down/logs.

Every value the owner or the model supplies reaches PowerShell through the ENVIRONMENT ($env:OF_*), never spliced
into the script text, and every other program gets an argv list (no shell): a name like `x"; Remove-Item C:\\ -r`
is a name, not a command. Windows first; macOS/Linux answer from launchctl/systemctl/crontab where that is cheap.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import Field, model_validator

import tool_specs
from job_tools import ToolError
from quiet_spawn import quiet_run

MAX_ROWS = 400
OUT_LIMIT = 60_000


def _windows() -> bool:
    return sys.platform.startswith("win")


def _run(argv: List[str], timeout: float = 120.0, env_extra: Optional[Dict[str, str]] = None, cwd: Optional[str] = None) -> Tuple[int, str, str]:
    env = dict(os.environ)
    env.update({k: str(v) for k, v in (env_extra or {}).items()})
    try:
        cp = quiet_run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env, cwd=cwd)
    except FileNotFoundError:
        raise ToolError(404, f"{argv[0]} is not installed on this PC (or not on PATH)")
    except subprocess.TimeoutExpired:
        raise ToolError(504, f"{Path(argv[0]).name} did not finish within {int(timeout)} s")
    return cp.returncode, (cp.stdout or "")[-OUT_LIMIT:], (cp.stderr or "")[-OUT_LIMIT:]


def powershell(script: str, env: Optional[Dict[str, str]] = None, timeout: float = 120.0) -> Tuple[int, str, str]:
    """The script is fixed text; the caller's values arrive as $env:OF_* variables."""
    exe = shutil.which("powershell") or shutil.which("pwsh") or "powershell"
    full = "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; " + script
    return _run([exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", full], timeout, env)


def ps_json(script: str, env: Optional[Dict[str, str]] = None, timeout: float = 120.0) -> Any:
    code, out, err = powershell(script + " | ConvertTo-Json -Depth 4 -Compress", env, timeout)
    if code != 0:
        raise ToolError(_status(err), _first_error(err) or f"PowerShell exited {code}")
    out = out.strip()
    if not out:
        return []
    data = json.loads(out)
    return data if isinstance(data, list) else [data]


def _status(err: str) -> int:
    e = str(err or "")
    if re.search(r"Access is denied|PermissionDenied|requires elevation|UnauthorizedAccess", e, re.I):
        return 403
    if re.search(r"Cannot find any service|No MSFT_ScheduledTask|cannot find|was not found|No .* matching|ObjectNotFound", e, re.I):
        return 404
    return 500


def _first_error(err: str) -> str:
    lines = [ln.strip() for ln in str(err or "").splitlines() if ln.strip() and not ln.strip().startswith(("At line", "+ ", "At char", "~"))]
    return (lines[0] if lines else "")[:400]


def _not_here(tool: str) -> ToolError:
    return ToolError(501, f"{tool} is a Windows tool on this agent; this PC runs {sys.platform}")


def _matches(row: Dict[str, Any], words: str) -> bool:
    text = " ".join(str(v) for v in row.values()).lower()
    return all(w in text for w in str(words or "").lower().split())


# =================================================================================================== H1 services
class WinServiceArgs(tool_specs.ToolArgs):
    action: Literal["list", "status", "start", "stop", "restart", "set_startup"] = "list"
    name: str = Field("", description="the service's name or display name (e.g. Spooler, 'Print Spooler')")
    startup: Literal["", "automatic", "manual", "disabled", "delayed"] = ""
    filter: str = Field("", description="list: only services whose name, display name or state contain these words")
    running_only: bool = False

    @model_validator(mode="after")
    def _needs(self) -> "WinServiceArgs":
        if self.action != "list" and not self.name.strip():
            raise ValueError(f"{self.action} needs a service name")
        if self.action == "set_startup" and not self.startup:
            raise ValueError("set_startup needs startup: automatic, manual, disabled or delayed")
        return self


_SVC_ROW = ("Select-Object Name, DisplayName, State, StartMode, ProcessId, "
            "@{n='Description';e={if ($_.Description) { $_.Description.Substring(0, [Math]::Min(160, $_.Description.Length)) } else { '' }}}")
_SVC_FIND = ("$s = Get-CimInstance Win32_Service | Where-Object { $_.Name -eq $env:OF_NAME -or $_.DisplayName -eq $env:OF_NAME } | Select-Object -First 1; "
             "if (-not $s) { $s = Get-CimInstance Win32_Service | Where-Object { $_.DisplayName -like ('*' + $env:OF_NAME + '*') } | Select-Object -First 1 }; "
             "if (-not $s) { throw ('Cannot find any service with name ' + $env:OF_NAME) }; ")
_SVC_ACT = {
    "status": "",
    "start": "Start-Service -Name $s.Name; ",
    "stop": "Stop-Service -Name $s.Name -Force; ",
    "restart": "Restart-Service -Name $s.Name -Force; ",
    "set_startup": ("if ($env:OF_STARTUP -eq 'delayed') { & sc.exe config $s.Name start= delayed-auto | Out-Null } "
                    "else { Set-Service -Name $s.Name -StartupType $env:OF_STARTUP }; "),
}


@tool_specs.register("win_service", WinServiceArgs, "Windows services: list them (filter, running only), a service's status, or start, "
                     "stop, restart it, or set how it starts (automatic, manual, disabled, delayed).", group="pc")
def win_service(a: WinServiceArgs) -> Dict[str, Any]:
    if not _windows():
        return _unix_services(a)
    if a.action == "list":
        rows = ps_json(f"Get-CimInstance Win32_Service | {_SVC_ROW}")
        rows = [r for r in rows if (not a.running_only or r.get("State") == "Running") and _matches(r, a.filter)]
        return {"ok": True, "count": len(rows), "services": sorted(rows, key=lambda r: str(r.get("DisplayName") or ""))[:MAX_ROWS]}
    script = _SVC_FIND + _SVC_ACT[a.action] + "Start-Sleep -Milliseconds 300; Get-CimInstance Win32_Service -Filter (\"Name='\" + $s.Name + \"'\") | " + _SVC_ROW
    rows = ps_json(script, {"OF_NAME": a.name.strip(), "OF_STARTUP": a.startup})
    row = rows[0] if rows else {}
    return {"ok": True, "action": a.action, "service": row}


def _unix_services(a: WinServiceArgs) -> Dict[str, Any]:
    if shutil.which("systemctl"):
        if a.action == "list":
            code, out, err = _run(["systemctl", "list-units", "--type=service", "--all", "--no-pager", "--plain", "--no-legend"])
            rows = [dict(zip(("Name", "Load", "Active", "Sub", "Description"), re.split(r"\s+", ln.strip(), 4))) for ln in out.splitlines() if ln.strip()]
            rows = [r for r in rows if _matches(r, a.filter) and (not a.running_only or r.get("Sub") == "running")]
            return {"ok": code == 0, "count": len(rows), "services": rows[:MAX_ROWS]}
        verb = {"status": "status", "start": "start", "stop": "stop", "restart": "restart"}.get(a.action)
        if verb:
            code, out, err = _run(["systemctl", verb, a.name.strip(), "--no-pager"])
            return {"ok": code == 0 or verb == "status", "action": a.action, "output": (out or err)[-4000:]}
    if shutil.which("launchctl") and a.action in ("list", "status"):
        code, out, err = _run(["launchctl", "list"])
        rows = [dict(zip(("PID", "Status", "Label"), ln.split("\t"))) for ln in out.splitlines()[1:] if ln.strip()]
        rows = [r for r in rows if _matches(r, a.filter or a.name)]
        return {"ok": code == 0, "count": len(rows), "services": rows[:MAX_ROWS]}
    raise _not_here("win_service " + a.action)


# =================================================================================================== H1 scheduled tasks
class ScheduledTaskArgs(tool_specs.ToolArgs):
    action: Literal["list", "info", "run", "end", "enable", "disable", "create", "delete"] = "list"
    name: str = ""
    folder: str = Field("\\", description="the task folder; '\\' is the root")
    filter: str = ""
    command: str = Field("", description="create: the program to run (e.g. C:\\Tools\\backup.exe or powershell.exe)")
    arguments: str = ""
    schedule: str = Field("", description="create: 'daily 07:30', 'weekly mon,thu 18:00', 'once 2026-12-01 09:00', 'at logon', 'at startup', 'every 30 minutes'")

    @model_validator(mode="after")
    def _needs(self) -> "ScheduledTaskArgs":
        if self.action not in ("list",) and not self.name.strip():
            raise ValueError(f"{self.action} needs a task name")
        if self.action == "create":
            if not self.command.strip():
                raise ValueError("create needs a command")
            parse_schedule(self.schedule)        # raises a clear error on a schedule it cannot read
        return self


_DAYS = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday", "fri": "Friday", "sat": "Saturday", "sun": "Sunday"}


def parse_schedule(text: str) -> Dict[str, str]:
    """The trigger, as env values for the fixed script: OF_TRIG kind + OF_AT / OF_DAYS / OF_EVERY."""
    t = re.sub(r"\s+", " ", str(text or "").strip().lower())
    m = re.match(r"^(?:daily|every day)(?: at)? (\d{1,2}:\d{2})$", t)
    if m:
        return {"OF_TRIG": "daily", "OF_AT": m.group(1)}
    m = re.match(r"^weekly ((?:mon|tue|wed|thu|fri|sat|sun)(?:\s*,\s*(?:mon|tue|wed|thu|fri|sat|sun))*)(?: at)? (\d{1,2}:\d{2})$", t)
    if m:
        return {"OF_TRIG": "weekly", "OF_DAYS": ",".join(_DAYS[d.strip()] for d in m.group(1).split(",")), "OF_AT": m.group(2)}
    m = re.match(r"^once (\d{4}-\d{2}-\d{2})(?: at)? (\d{1,2}:\d{2})$", t)
    if m:
        return {"OF_TRIG": "once", "OF_AT": f"{m.group(1)} {m.group(2)}"}
    m = re.match(r"^every (\d{1,4}) minutes?$", t)
    if m and 1 <= int(m.group(1)) <= 1440:
        return {"OF_TRIG": "repeat", "OF_EVERY": m.group(1)}
    if t in ("at logon", "at log on", "at login", "logon"):
        return {"OF_TRIG": "logon"}
    if t in ("at startup", "at boot", "startup"):
        return {"OF_TRIG": "startup"}
    raise ValueError("schedule must be like 'daily 07:30', 'weekly mon,thu 18:00', 'once 2026-12-01 09:00', 'every 30 minutes', "
                     "'at logon' or 'at startup'")


_TASK_ROW = ("Select-Object TaskName, TaskPath, State, @{n='Author';e={$_.Author}}, "
             "@{n='Actions';e={($_.Actions | ForEach-Object { ($_.Execute + ' ' + $_.Arguments).Trim() }) -join ' ; '}}")
_TASK_ACT = {
    "info": "",
    "run": "Start-ScheduledTask -TaskName $env:OF_NAME -TaskPath $env:OF_FOLDER; ",
    "end": "Stop-ScheduledTask -TaskName $env:OF_NAME -TaskPath $env:OF_FOLDER; ",
    "enable": "Enable-ScheduledTask -TaskName $env:OF_NAME -TaskPath $env:OF_FOLDER | Out-Null; ",
    "disable": "Disable-ScheduledTask -TaskName $env:OF_NAME -TaskPath $env:OF_FOLDER | Out-Null; ",
}
_TASK_CREATE = (
    "$act = if ($env:OF_ARGS) { New-ScheduledTaskAction -Execute $env:OF_CMD -Argument $env:OF_ARGS } else { New-ScheduledTaskAction -Execute $env:OF_CMD }; "
    "switch ($env:OF_TRIG) { "
    "'daily' { $trg = New-ScheduledTaskTrigger -Daily -At $env:OF_AT } "
    "'weekly' { $trg = New-ScheduledTaskTrigger -Weekly -DaysOfWeek ($env:OF_DAYS -split ',') -At $env:OF_AT } "
    "'once' { $trg = New-ScheduledTaskTrigger -Once -At ([datetime]$env:OF_AT) } "
    "'repeat' { $trg = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes ([int]$env:OF_EVERY)) } "
    "'logon' { $trg = New-ScheduledTaskTrigger -AtLogOn } "
    "'startup' { $trg = New-ScheduledTaskTrigger -AtStartup } }; "
    "Register-ScheduledTask -TaskName $env:OF_NAME -TaskPath $env:OF_FOLDER -Action $act -Trigger $trg "
    "-Description 'Made by OpenFist at the owner''s request' | Out-Null; "
)


@tool_specs.register("scheduled_task", ScheduledTaskArgs, "Windows Task Scheduler: list tasks, a task's details, run or end one, enable or "
                     "disable it, create one (a command on a schedule: daily, weekly, once, every N minutes, at logon, at startup) or "
                     "delete one.", group="pc")
def scheduled_task(a: ScheduledTaskArgs) -> Dict[str, Any]:
    if not _windows():
        if a.action == "list" and shutil.which("crontab"):
            code, out, err = _run(["crontab", "-l"])
            return {"ok": True, "tasks": [{"TaskName": ln} for ln in out.splitlines() if ln.strip() and not ln.startswith("#")]}
        raise _not_here("scheduled_task " + a.action)
    folder = a.folder if a.folder.endswith("\\") else a.folder + "\\"
    env = {"OF_NAME": a.name.strip(), "OF_FOLDER": folder, "OF_CMD": a.command.strip(), "OF_ARGS": a.arguments.strip()}
    if a.action == "list":
        rows = ps_json(f"Get-ScheduledTask | {_TASK_ROW}")
        rows = [r for r in rows if _matches(r, a.filter)]
        return {"ok": True, "count": len(rows), "tasks": rows[:MAX_ROWS]}
    if a.action == "delete":
        ps_json("$t = Get-ScheduledTask -TaskName $env:OF_NAME -TaskPath $env:OF_FOLDER; Unregister-ScheduledTask -TaskName $env:OF_NAME "
                "-TaskPath $env:OF_FOLDER -Confirm:$false; $t | " + _TASK_ROW, env)
        return {"ok": True, "action": "delete", "deleted": a.name}
    if a.action == "create":
        env.update(parse_schedule(a.schedule))
        rows = ps_json(_TASK_CREATE + "Get-ScheduledTask -TaskName $env:OF_NAME -TaskPath $env:OF_FOLDER | " + _TASK_ROW, env)
        return {"ok": True, "action": "create", "task": rows[0] if rows else {}, "schedule": a.schedule}
    info = ("Get-ScheduledTask -TaskName $env:OF_NAME -TaskPath $env:OF_FOLDER | " + _TASK_ROW.replace("Select-Object TaskName,", "Select-Object TaskName, "
            "@{n='LastRunTime';e={(Get-ScheduledTaskInfo -TaskName $_.TaskName -TaskPath $_.TaskPath).LastRunTime}}, "
            "@{n='NextRunTime';e={(Get-ScheduledTaskInfo -TaskName $_.TaskName -TaskPath $_.TaskPath).NextRunTime}}, "
            "@{n='LastTaskResult';e={(Get-ScheduledTaskInfo -TaskName $_.TaskName -TaskPath $_.TaskPath).LastTaskResult}},"))
    rows = ps_json(_TASK_ACT[a.action] + info, env)
    return {"ok": True, "action": a.action, "task": rows[0] if rows else {}}


# =================================================================================================== H1 firewall
class FirewallRuleArgs(tool_specs.ToolArgs):
    action: Literal["list", "add", "remove", "enable", "disable"] = "list"
    name: str = Field("", description="the rule's display name")
    port: str = Field("", description="add: a port, a range (27015-27030) or a list (80,443)")
    protocol: Literal["TCP", "UDP", "Any"] = "TCP"
    direction: Literal["Inbound", "Outbound"] = "Inbound"
    program: str = Field("", description="add: allow this program instead of (or as well as) a port")
    allow: bool = True
    filter: str = ""
    enabled_only: bool = True

    @model_validator(mode="after")
    def _needs(self) -> "FirewallRuleArgs":
        if self.action != "list" and not self.name.strip():
            raise ValueError(f"{self.action} needs a rule name")
        if self.port and not re.fullmatch(r"\d{1,5}(?:-\d{1,5})?(?:,\d{1,5}(?:-\d{1,5})?)*", self.port.replace(" ", "")):
            raise ValueError("port must be like 25565, 27015-27030 or 80,443")
        if self.action == "add" and not (self.port or self.program):
            raise ValueError("add needs a port or a program")
        return self


_FW_ROW = ("Select-Object DisplayName, Enabled, Direction, Action, Profile, "
           "@{n='Ports';e={($_ | Get-NetFirewallPortFilter).LocalPort -join ','}}, "
           "@{n='Protocol';e={($_ | Get-NetFirewallPortFilter).Protocol}}, "
           "@{n='Program';e={($_ | Get-NetFirewallApplicationFilter).Program}}")


@tool_specs.register("firewall_rule", FirewallRuleArgs, "Windows Defender Firewall rules: list them (filter, enabled only), add one (a port "
                     "or a program, inbound or outbound, allow or block), remove, enable or disable one by name.", group="pc")
def firewall_rule(a: FirewallRuleArgs) -> Dict[str, Any]:
    if not _windows():
        raise _not_here("firewall_rule")
    env = {"OF_NAME": a.name.strip(), "OF_PORT": a.port.replace(" ", ""), "OF_PROTO": a.protocol, "OF_DIR": a.direction,
           "OF_PROGRAM": a.program.strip(), "OF_ACTION": "Allow" if a.allow else "Block"}
    if a.action == "list":
        scope = "Get-NetFirewallRule" + (" -Enabled True" if a.enabled_only else "")
        if a.filter:
            env["OF_FILTER"] = a.filter
            scope += " | Where-Object { $_.DisplayName -like ('*' + $env:OF_FILTER + '*') }"
        rows = ps_json(f"{scope} | Select-Object -First {MAX_ROWS} | {_FW_ROW}", env, timeout=180)
        return {"ok": True, "count": len(rows), "rules": rows}
    if a.action == "add":
        script = ("$p = @{ DisplayName = $env:OF_NAME; Direction = $env:OF_DIR; Action = $env:OF_ACTION; Profile = 'Any' }; "
                  "if ($env:OF_PORT) { $p.LocalPort = $env:OF_PORT -split ','; $p.Protocol = $env:OF_PROTO }; "
                  "if ($env:OF_PROGRAM) { $p.Program = $env:OF_PROGRAM }; "
                  "New-NetFirewallRule @p | " + _FW_ROW)
        rows = ps_json(script, env)
        return {"ok": True, "action": "add", "rule": rows[0] if rows else {}}
    verb = {"remove": "Remove-NetFirewallRule", "enable": "Enable-NetFirewallRule", "disable": "Disable-NetFirewallRule"}[a.action]
    rows = ps_json(f"$r = Get-NetFirewallRule -DisplayName $env:OF_NAME; $out = $r | {_FW_ROW}; {verb} -DisplayName $env:OF_NAME; $out", env)
    return {"ok": True, "action": a.action, "rules": rows}


# =================================================================================================== H1 apps, drivers, disks
class InstalledAppsArgs(tool_specs.ToolArgs):
    query: str = ""
    limit: int = Field(200, ge=1, le=2000)


_APPS = ("$keys = 'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*', 'HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*', "
         "'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'; "
         "Get-ItemProperty $keys -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -and -not $_.SystemComponent } | "
         "Select-Object DisplayName, DisplayVersion, Publisher, InstallDate, @{n='EstimatedSizeMB';e={[math]::Round(($_.EstimatedSize / 1024), 1)}} | "
         "Sort-Object DisplayName -Unique")


@tool_specs.register("installed_apps", InstalledAppsArgs, "The programs installed on this PC (name, version, publisher, install date, "
                     "size), optionally only those matching a query.", group="pc", read_only=True)
def installed_apps(a: InstalledAppsArgs) -> Dict[str, Any]:
    if _windows():
        rows = [r for r in ps_json(_APPS, timeout=120) if _matches(r, a.query)]
    elif sys.platform == "darwin":
        rows = [{"DisplayName": p.stem} for d in (Path("/Applications"), Path.home() / "Applications") if d.is_dir() for p in sorted(d.glob("*.app"))]
        rows = [r for r in rows if _matches(r, a.query)]
    else:
        code, out, err = _run(["dpkg-query", "-W", "-f", "${Package}\t${Version}\n"]) if shutil.which("dpkg-query") else (1, "", "")
        rows = [dict(zip(("DisplayName", "DisplayVersion"), ln.split("\t"))) for ln in out.splitlines() if ln.strip()]
        rows = [r for r in rows if _matches(r, a.query)]
    return {"ok": True, "count": len(rows), "apps": rows[:a.limit]}


class DriversArgs(tool_specs.ToolArgs):
    query: str = ""
    problems_only: bool = False


@tool_specs.register("drivers", DriversArgs, "Device drivers (device, version, date, maker) and any device Windows reports a problem with.",
                     group="pc", read_only=True)
def drivers(a: DriversArgs) -> Dict[str, Any]:
    if not _windows():
        raise _not_here("drivers")
    problems = ps_json("Get-PnpDevice -PresentOnly | Where-Object { $_.Status -ne 'OK' -and $_.Status -ne 'Unknown' } | "
                       "Select-Object FriendlyName, Class, Status, Problem, InstanceId", timeout=120)
    rows: List[Dict[str, Any]] = []
    if not a.problems_only:
        rows = ps_json("Get-CimInstance Win32_PnPSignedDriver | Where-Object { $_.DeviceName } | "
                       "Select-Object DeviceName, DeviceClass, DriverVersion, Manufacturer, @{n='DriverDate';e={if ($_.DriverDate) { $_.DriverDate.ToString('yyyy-MM-dd') } else { '' }}}",
                       timeout=180)
        rows = [r for r in rows if _matches(r, a.query)]
    return {"ok": True, "problems": [p for p in problems if _matches(p, a.query)], "count": len(rows), "drivers": rows[:MAX_ROWS]}


class DiskHealthArgs(tool_specs.ToolArgs):
    pass


@tool_specs.register("disk_health", DiskHealthArgs, "The PC's disks: health, wear, temperature, errors, power-on hours (SMART where the "
                     "disk reports it) and every volume's free space.", group="pc", read_only=True)
def disk_health(a: DiskHealthArgs) -> Dict[str, Any]:
    if not _windows():
        code, out, err = _run(["df", "-h"])
        return {"ok": code == 0, "volumes_text": out}
    disks = ps_json("Get-PhysicalDisk | ForEach-Object { $r = $_ | Get-StorageReliabilityCounter -ErrorAction SilentlyContinue; "
                    "[pscustomobject]@{ Name = $_.FriendlyName; MediaType = [string]$_.MediaType; Bus = [string]$_.BusType; "
                    "Health = [string]$_.HealthStatus; Status = ($_.OperationalStatus -join ','); SizeGB = [math]::Round($_.Size / 1GB, 1); "
                    "TemperatureC = $r.Temperature; WearPercent = $r.Wear; ReadErrors = $r.ReadErrorsTotal; WriteErrors = $r.WriteErrorsTotal; "
                    "PowerOnHours = $r.PowerOnHours } }", timeout=120)
    volumes = ps_json("Get-Volume | Where-Object { $_.DriveLetter } | Sort-Object DriveLetter | "
                      "Select-Object DriveLetter, FileSystemLabel, FileSystem, @{n='Health';e={[string]$_.HealthStatus}}, "
                      "@{n='SizeGB';e={[math]::Round($_.Size / 1GB, 1)}}, @{n='FreeGB';e={[math]::Round($_.SizeRemaining / 1GB, 1)}}, "
                      "@{n='FreePercent';e={if ($_.Size) { [math]::Round(100 * $_.SizeRemaining / $_.Size) } else { 0 }}}", timeout=60)
    worry = [d["Name"] for d in disks if str(d.get("Health")) not in ("Healthy", "0", "") or (d.get("WearPercent") or 0) >= 80]
    low = [f"{v['DriveLetter']}:" for v in volumes if (v.get("FreePercent") or 100) < 10]
    return {"ok": True, "disks": disks, "volumes": volumes, "attention": {"disks": worry, "low_space": low}}


# =================================================================================================== H2 packages
MANAGERS = ("winget", "choco", "scoop", "pip", "npm", "dotnet", "brew", "apt")
_NAME_RE = re.compile(r"^[A-Za-z0-9@][A-Za-z0-9@._+\-/:= ]{0,120}$")


class PackageArgs(tool_specs.ToolArgs):
    manager: Literal["winget", "choco", "scoop", "pip", "npm", "dotnet", "brew", "apt", "auto"] = "auto"
    action: Literal["search", "list", "show", "install", "uninstall", "upgrade", "upgrade_all", "outdated"] = "search"
    name: str = ""
    version: str = ""

    @model_validator(mode="after")
    def _needs(self) -> "PackageArgs":
        if self.action not in ("list", "upgrade_all", "outdated") and not self.name.strip():
            raise ValueError(f"{self.action} needs a package name")
        if self.name and not _NAME_RE.match(self.name.strip()):
            raise ValueError("a package name is letters, digits and . _ + - / @ : = only")
        if self.version and not re.fullmatch(r"[A-Za-z0-9._+\-]{1,40}", self.version):
            raise ValueError("version is like 1.2.3")
        return self


def pick_manager(manager: str) -> str:
    if manager != "auto":
        return manager
    for m in (("winget", "choco", "scoop") if _windows() else ("brew", "apt")):
        if shutil.which(m):
            return m
    return "winget" if _windows() else "brew"


def owner_python() -> str:
    """The owner's Python: the one on his PATH; the agent's own interpreter only when his PATH has none."""
    return shutil.which("python") or shutil.which("python3") or sys.executable or "python"


def package_argv(manager: str, action: str, name: str = "", version: str = "") -> List[str]:
    """The program and its arguments for one package act -- an argv list, never a shell line."""
    n, v = name.strip(), version.strip()
    # 11ga PU1: the agent may run on OpenFist's own Python; "install X with pip" means the owner's Python, the one his
    # PATH names, never the agent's own environment (which only scripts/pyruntime.py changes)
    py = [owner_python(), "-m", "pip"]
    wid = ["--id", n, "-e"] if re.fullmatch(r"[A-Za-z0-9][\w+\-]*\.[\w.+\-]+", n) else [n]     # "VideoLAN.VLC" is an id; "vlc" is a name winget resolves
    table: Dict[str, Dict[str, List[str]]] = {
        "winget": {"search": ["winget", "search", n, "--accept-source-agreements"], "list": ["winget", "list", "--accept-source-agreements"] + (["--query", n] if n else []),
                   "show": ["winget", "show"] + wid + ["--accept-source-agreements"],
                   "install": ["winget", "install"] + wid + ["--silent", "--accept-package-agreements", "--accept-source-agreements"] + (["--version", v] if v else []),
                   "uninstall": ["winget", "uninstall"] + wid + ["--silent", "--accept-source-agreements"],
                   "upgrade": ["winget", "upgrade"] + wid + ["--silent", "--accept-package-agreements", "--accept-source-agreements"],
                   "upgrade_all": ["winget", "upgrade", "--all", "--silent", "--accept-package-agreements", "--accept-source-agreements"],
                   "outdated": ["winget", "upgrade", "--accept-source-agreements"]},
        "choco": {"search": ["choco", "search", n], "list": ["choco", "list"] + ([n] if n else []), "show": ["choco", "info", n],
                  "install": ["choco", "install", n, "-y"] + (["--version", v] if v else []), "uninstall": ["choco", "uninstall", n, "-y"],
                  "upgrade": ["choco", "upgrade", n, "-y"], "upgrade_all": ["choco", "upgrade", "all", "-y"], "outdated": ["choco", "outdated"]},
        "scoop": {"search": ["scoop", "search", n], "list": ["scoop", "list"], "show": ["scoop", "info", n], "install": ["scoop", "install", n],
                  "uninstall": ["scoop", "uninstall", n], "upgrade": ["scoop", "update", n], "upgrade_all": ["scoop", "update", "*"], "outdated": ["scoop", "status"]},
        "pip": {"search": py + ["index", "versions", n], "list": py + ["list"], "show": py + ["show", n],
                "install": py + ["install", f"{n}=={v}" if v else n], "uninstall": py + ["uninstall", "-y", n], "upgrade": py + ["install", "--upgrade", n],
                "upgrade_all": py + ["list", "--outdated"], "outdated": py + ["list", "--outdated"]},
        "npm": {"search": ["npm", "search", n], "list": ["npm", "ls", "-g", "--depth=0"], "show": ["npm", "view", n],
                "install": ["npm", "install", "-g", f"{n}@{v}" if v else n], "uninstall": ["npm", "uninstall", "-g", n], "upgrade": ["npm", "update", "-g", n],
                "upgrade_all": ["npm", "update", "-g"], "outdated": ["npm", "outdated", "-g"]},
        "dotnet": {"search": ["dotnet", "tool", "search", n], "list": ["dotnet", "tool", "list", "-g"], "show": ["dotnet", "tool", "search", n, "--detail"],
                   "install": ["dotnet", "tool", "install", "-g", n] + (["--version", v] if v else []), "uninstall": ["dotnet", "tool", "uninstall", "-g", n],
                   "upgrade": ["dotnet", "tool", "update", "-g", n], "upgrade_all": ["dotnet", "tool", "list", "-g"], "outdated": ["dotnet", "tool", "list", "-g"]},
        "brew": {"search": ["brew", "search", n], "list": ["brew", "list", "--versions"], "show": ["brew", "info", n], "install": ["brew", "install", n],
                 "uninstall": ["brew", "uninstall", n], "upgrade": ["brew", "upgrade", n], "upgrade_all": ["brew", "upgrade"], "outdated": ["brew", "outdated"]},
        "apt": {"search": ["apt-cache", "search", n], "list": ["dpkg-query", "-W"], "show": ["apt-cache", "show", n],
                "install": ["sudo", "-n", "apt-get", "install", "-y", n], "uninstall": ["sudo", "-n", "apt-get", "remove", "-y", n],
                "upgrade": ["sudo", "-n", "apt-get", "install", "--only-upgrade", "-y", n], "upgrade_all": ["sudo", "-n", "apt-get", "upgrade", "-y"],
                "outdated": ["apt", "list", "--upgradable"]},
    }
    return table[manager][action]


def _exe(argv: List[str]) -> List[str]:
    """npm and scoop are .ps1/.cmd shims on Windows: run them through their host so argv stays an argv."""
    if not _windows():
        return argv
    found = shutil.which(argv[0])
    if found and found.lower().endswith(".ps1"):
        return [shutil.which("powershell") or "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", found] + argv[1:]
    if found and found.lower().endswith((".cmd", ".bat")):
        return ["cmd.exe", "/d", "/c", found] + argv[1:]
    return [found or argv[0]] + argv[1:]


@tool_specs.register("package", PackageArgs, "Install, uninstall, upgrade, search, show or list software with winget, choco, scoop, pip, "
                     "npm, dotnet tool, brew or apt (auto picks this PC's package manager).", group="pc")
def package(a: PackageArgs) -> Dict[str, Any]:
    manager = pick_manager(a.manager)
    argv = package_argv(manager, a.action, a.name, a.version)
    slow = a.action in ("install", "uninstall", "upgrade", "upgrade_all")
    code, out, err = _run(_exe(argv), timeout=1500.0 if slow else 180.0)
    text = (out + ("\n" + err if err.strip() else "")).strip()
    ok = code == 0 or (manager == "winget" and a.action in ("search", "list", "outdated") and code in (0, -1978335212))
    return {"ok": ok, "manager": manager, "action": a.action, "name": a.name, "exit_code": code, "command": " ".join(argv),
            "output": text[-12000:], "changed": ok and slow}


# =================================================================================================== H3 containers
class ContainerArgs(tool_specs.ToolArgs):
    action: Literal["ps", "images", "logs", "start", "stop", "restart", "rm", "run", "pull", "inspect", "stats",
                    "compose_ps", "compose_up", "compose_down", "compose_logs", "compose_restart"] = "ps"
    name: str = Field("", description="a container (or, for compose_*, an optional service) name")
    image: str = ""
    args: List[str] = Field(default_factory=list, description="run: extra docker run arguments, each one item (e.g. ['-p', '8081:80'])")
    command: List[str] = Field(default_factory=list, description="run: the command inside the container, each word one item")
    project_dir: str = Field("", description="compose_*: the folder holding docker-compose.yml")
    tail: int = Field(200, ge=1, le=5000)
    all: bool = True

    @model_validator(mode="after")
    def _needs(self) -> "ContainerArgs":
        if self.action in ("logs", "start", "stop", "restart", "rm", "inspect") and not self.name.strip():
            raise ValueError(f"{self.action} needs a container name")
        if self.action in ("run", "pull") and not self.image.strip():
            raise ValueError(f"{self.action} needs an image")
        if self.action.startswith("compose_") and not self.project_dir.strip():
            raise ValueError(f"{self.action} needs project_dir")
        for v in [self.name, self.image] + list(self.args) + list(self.command):
            if "\n" in v or "\r" in v:
                raise ValueError("no line breaks in container arguments")
        return self


def container_argv(a: ContainerArgs) -> List[str]:
    n = a.name.strip()
    if a.action == "ps":
        return ["docker", "ps", "--format", "{{json .}}"] + (["-a"] if a.all else [])
    if a.action == "images":
        return ["docker", "images", "--format", "{{json .}}"]
    if a.action == "logs":
        return ["docker", "logs", "--tail", str(a.tail), "--timestamps", n]
    if a.action in ("start", "stop", "restart"):
        return ["docker", a.action, n]
    if a.action == "rm":
        return ["docker", "rm", "-f", n]
    if a.action == "run":
        return ["docker", "run", "-d"] + (["--name", n] if n else []) + list(a.args) + [a.image.strip()] + list(a.command)
    if a.action == "pull":
        return ["docker", "pull", a.image.strip()]
    if a.action == "inspect":
        return ["docker", "inspect", n]
    if a.action == "stats":
        return ["docker", "stats", "--no-stream", "--format", "{{json .}}"]
    svc = [n] if n else []
    return {"compose_ps": ["docker", "compose", "ps", "--format", "json"], "compose_up": ["docker", "compose", "up", "-d"] + svc,
            "compose_down": ["docker", "compose", "down"], "compose_logs": ["docker", "compose", "logs", "--tail", str(a.tail)] + svc,
            "compose_restart": ["docker", "compose", "restart"] + svc}[a.action]


def _json_lines(text: str) -> List[Any]:
    out: List[Any] = []
    stripped = text.strip()
    if stripped.startswith("["):
        try:
            data = json.loads(stripped)
            return data if isinstance(data, list) else [data]
        except ValueError:
            pass
    for ln in text.splitlines():
        ln = ln.strip()
        if ln.startswith("{"):
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
    return out


@tool_specs.register("container", ContainerArgs, "Docker on this PC: list containers and images, a container's logs or details, start, "
                     "stop, restart, remove, run or pull one, live stats; and docker compose ps/up/down/logs/restart for a project folder.",
                     group="pc")
def container(a: ContainerArgs) -> Dict[str, Any]:
    argv = container_argv(a)
    cwd = None
    if a.action.startswith("compose_"):
        from file_tools import ctx  # noqa: PLC0415 -- the project folder is read through the file plane's roots
        folder = ctx().resolve_read(a.project_dir)
        if not folder.is_dir():
            raise ToolError(404, f"no folder {folder}")
        cwd = str(folder)
    code, out, err = _run(argv, timeout=900.0 if a.action in ("run", "pull", "compose_up") else 120.0, cwd=cwd)
    if code != 0:
        raise ToolError(_status(err) if _status(err) != 500 else 502, _first_error(err) or f"docker exited {code}", command=" ".join(argv))
    result: Dict[str, Any] = {"ok": True, "action": a.action, "command": " ".join(argv)}
    if a.action in ("ps", "images", "stats", "compose_ps", "inspect"):
        rows = _json_lines(out)
        result.update(count=len(rows), items=rows[:MAX_ROWS])
    else:
        result["output"] = (out + ("\n" + err if a.action.endswith("logs") and err else "")).strip()[-20000:]
    return result
