"""everyday.py -- wishlist H1, H2, H3, H5, H6 on the service side (REQUIREMENTS 11fc): the PC's own tools, plannable,
asked about, and said in plain words.

The owner, 2026-11-29: "anything the user can do, openfist does it or asks for permission ... I want openfist to
operate as a person." The host agent now has structured tools for what a person does in services.msc, Task Scheduler,
the firewall, winget, docker, a video editor and Office (host-control-agent/pc_admin.py, media_tools.py,
office_files.py). This module:

  * names them for the planner (`EVERYDAY_HOST_TOOLS`, `EVERYDAY_TOOL_GUIDE` -- one line each, in the step prompt);
  * tells the permission door (11fa) which of their acts it asks about: a stop, a removal, a disable or an uninstall
    always (unless he chose "always"), and a start, an install or a new rule only when his words did not name it --
    the same rule as 11cg, "his word is the access level";
  * compiles his everyday words straight to one call, no planner: "is the print spooler running", "restart the
    spooler service", "install vlc", "update all my apps", "what's installed", "how are my disks", "any driver
    problems", "open port 25565", "what containers are running", "show the logs of the openfist container", "make a gif
    from D:\\clips\\goal.mp4 from 0:10 to 0:15", "extract the audio from …", "read D:\\notes\\plan.docx".
"""
import re
from typing import Any, Dict, List, Optional, Tuple

EVERYDAY_HOST_TOOLS = ("win_service", "scheduled_task", "firewall_rule", "installed_apps", "drivers", "disk_health", "pc_devices", "package",
                       "container", "media", "office_read", "office_open", "office_write", "office_edit", "ssh_run", "wake_on_lan", "job_connections", "vault_list",
                       "screen_text", "contact_sheet",   # 11fj.18-19 (D3, D2): the screen read as text; a run watched
                       "forge_list", "forge_write", "forge_test", "forge_enable", "forge_disable", "forge_run",   # 11fj.20 (T1)
                       "file_contains", "file_open")   # 11fk.2: which files mention X; open a document
EVERYDAY_TOOL_GUIDE = (
    "- THE PC'S OWN TOOLS (structured; prefer them to a script when they fit): win_service {action: list|status|start|stop|restart|"
    "set_startup, name, startup, filter}; scheduled_task {action: list|info|run|end|enable|disable|create|delete, name, command, "
    "arguments, schedule: 'daily 07:30'|'weekly mon,thu 18:00'|'once 2026-12-01 09:00'|'every 30 minutes'|'at logon'|'at startup'}; "
    "firewall_rule {action: list|add|remove|enable|disable, name, port, protocol, direction, program, allow}; installed_apps {query}; "
    "drivers {query, problems_only}; disk_health {}; pc_devices {kind: all|computer|graphics|monitor|disk|network|audio|camera|input|bluetooth|printer|usb} (the hardware of this PC); package {manager: auto|winget|choco|scoop|pip|npm|dotnet|brew|apt, action: "
    "search|list|show|install|uninstall|upgrade|upgrade_all|outdated, name, version}; container {action: ps|images|logs|start|stop|"
    "restart|rm|run|pull|inspect|stats|compose_ps|compose_up|compose_down|compose_logs|compose_restart, name, image, args, command, "
    "project_dir, tail}; media {preset: info|cut|encode|shrink|extract_audio|frames|gif|thumbnail|concat|resize|mute|speed|rotate, "
    "input, inputs, output, start, end, duration, fps, width}; office_read {path, sheet} (an .xlsx also gives each number column's sum, average, min and max: use those, never add up yourself); office_open {document (a name, 'excel', 'word' or 'powerpoint'; empty: the one in front), sheet, slide} (the document he has open in Word, Excel or PowerPoint, unsaved changes too, with the same figures); office_write {path (.docx|.xlsx|.pptx), title, "
    "paragraphs | sheets: [{name, rows}], a total as '=SUM(B2:B9)' | slides: [{title, bullets}]}; office_edit {document, sheet, and one of rows: [[...]] | cells: {'B5': 42} | text | slides: [{title, bullets}], after: 2 | find + "
    "replace_with, overwrite} (changes the document he has open, no window needed; never saved: say so); ssh_run {host (a name from the owner's ~/.ssh/config or "
    "user@host), command, timeout, identity: '{{secret:NAME}}' or empty}; wake_on_lan {mac, broadcast}; job_connections {id}; "
    "vault_list {} (secret names only: a script uses one as {{secret:NAME}}, never its value); screen_text {find} (the screen's text "
    "by this PC's OCR, each line with its centre: where ui_tree is empty, find the words and mouse_click the centre).\n")

# ============================================================================================ what the door asks about
_ALWAYS_ASK = {"win_service": {"stop", "restart"}, "scheduled_task": {"delete", "disable", "end"}, "firewall_rule": {"remove", "disable"},
               "package": {"uninstall"}, "container": {"rm", "stop", "compose_down"}}
_ASK_UNLESS_NAMED = {"win_service": {"start", "set_startup"}, "scheduled_task": {"run", "enable", "create"}, "firewall_rule": {"add", "enable"},
                     "package": {"install", "upgrade", "upgrade_all"}, "container": {"run", "pull", "start", "restart", "compose_up", "compose_restart"}}
_TARGET_KEY = {"win_service": "name", "scheduled_task": "name", "firewall_rule": "name", "package": "name", "container": "name"}


def _named(owner_request: Any, *values: Any) -> bool:
    words = re.sub(r"[^a-z0-9.+@:/\\ -]", " ", str(owner_request or "").lower())
    for v in values:
        v = str(v or "").strip().lower()
        if not v:
            continue
        tokens = [t for t in re.split(r"[\s._:/\\-]+", v) if len(t) >= 3]
        if v in words or (tokens and all(t in words for t in tokens)):
            return True
    return False


def permission_act(tool: str, args: Any, owner_request: Any) -> Optional[Dict[str, str]]:
    """{"category": "admin", "what": ...} when the permission door should ask about this act, else None."""
    name = str(tool or "").lower()
    a = args if isinstance(args, dict) else {}
    action = str(a.get("action") or "").lower()
    target = str(a.get(_TARGET_KEY.get(name, "name")) or a.get("image") or a.get("port") or "").strip()
    if name == "package" and action == "upgrade_all":
        if re.search(r"\b(?:update|upgrade)\s+(?:all|every|everything)\b", str(owner_request or ""), re.I):
            return None
        return {"category": "admin", "what": "update every installed program"}
    if action in _ALWAYS_ASK.get(name, set()):
        return {"category": "admin", "what": _what(name, action, a)}
    if action in _ASK_UNLESS_NAMED.get(name, set()) and not _named(owner_request, target, a.get("image"), a.get("port"), a.get("command")):
        return {"category": "admin", "what": _what(name, action, a)}
    return None


def _what(tool: str, action: str, a: Dict[str, Any]) -> str:
    n = str(a.get("name") or a.get("image") or "").strip()
    return {
        "win_service": f"{action.replace('_', ' ')} the Windows service {n}" + (f" ({a.get('startup')})" if a.get("startup") else ""),
        "scheduled_task": f"{action} the scheduled task {n}" + (f" to run {a.get('command')} {a.get('schedule')}" if action == "create" else ""),
        "firewall_rule": f"{action} the firewall rule {n}" + (f" (port {a.get('port')})" if a.get("port") else ""),
        "package": f"{action} {n} with {a.get('manager') or 'the package manager'}",
        "container": f"{action.replace('_', ' ')} the container {n or a.get('project_dir') or ''}".strip(),
    }.get(tool, f"{action} {n}")


# ============================================================================================ the owner's words
_PATH = r"((?:[A-Za-z]:[\\/]|\\\\|~[\\/]|/)[^\"'<>|?*\n]+?\.[A-Za-z0-9]{2,5})"
_TIME = r"(\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?|\d+(?:\.\d+)?)"
_SERVICE_ALIASES = {"print spooler": "Spooler", "spooler": "Spooler", "windows update": "wuauserv", "bluetooth": "bthserv", "audio": "Audiosrv",
                    "windows audio": "Audiosrv", "search": "WSearch", "windows search": "WSearch", "remote desktop": "TermService", "wifi": "WlanSvc",
                    "wi-fi": "WlanSvc", "time": "W32Time", "windows time": "W32Time", "firewall": "mpssvc", "defender": "WinDefend", "sql server": "MSSQLSERVER"}
_MANAGER_RE = re.compile(r"\b(?:with|using|via|from)\s+(winget|choco|chocolatey|scoop|pip|npm|dotnet|brew|apt)\b|\b(pip|npm)\s+install\b", re.I)


def _svc(name: str) -> str:
    n = re.sub(r"\s+", " ", name.strip().strip("'\"").lower())
    n = re.sub(r"^(?:the\s+)", "", n)
    n = re.sub(r"\s+service$", "", n)
    return _SERVICE_ALIASES.get(n, n)


_DRIVER_CLASS = {"display": "display", "graphics": "display", "video": "display", "gpu": "display", "network": "net", "wifi": "net",
                 "wi-fi": "net", "ethernet": "net", "audio": "media", "sound": "media", "usb": "usb", "bluetooth": "bluetooth",
                 "printer": "printer", "camera": "camera", "storage": "scsiadapter", "all": "", "installed": ""}


def _clean_name(text: str) -> str:
    t = re.sub(r"^(?:the|a|an|my)\s+", "", text.strip().strip("'\".,!?"), flags=re.I)
    t = re.sub(r"\s+(?:please|for me|on (?:this|my) (?:pc|computer))$", "", t, flags=re.I)
    return t.strip().strip("'\".,!?")


# 10bm NL1: "list out the devices on this computer". Every word has to be one of these, so "devices on my network", "what is
# a device driver" and "which devices support Miracast" are never taken for it. A kind with its own skill (GPU, CPU, USB,
# printers, disks) is left to that skill.
_DEVICE_NOUN = {"device", "devices", "hardware", "peripheral", "peripherals", "components", "specs", "specifications"}
_DEVICE_KIND = {"monitor": "monitor", "monitors": "monitor", "display": "monitor", "displays": "monitor", "camera": "camera", "cameras": "camera", "webcam": "camera", "webcams": "camera",
                "scanner": "camera", "audio": "audio", "sound": "audio", "microphone": "audio", "microphones": "audio", "speakers": "audio", "headphones": "audio",
                "keyboard": "input", "keyboards": "input", "mouse": "input", "mice": "input", "input": "input", "controllers": "input", "bluetooth": "bluetooth",
                "nic": "network", "nics": "network", "motherboard": "computer", "mainboard": "computer"}
_DEVICE_HERE = {"my", "i", "this", "pc", "pc's", "computer", "computer's", "machine", "laptop", "connected", "attached", "plugged", "here", "thing", "box", "rig"}
_DEVICE_WORDS = _DEVICE_HERE | set("""can could you please list out show me tell give a of name what what's whats which kind kinds sort is are do does have has got all the
    every on in to into inside installed there currently right now and full see see? about system desktop card cards who made makes maker manufacturer brand model""".split())


def _device_request(low: str) -> Optional[str]:
    words = re.sub(r"\b(?:network|ethernet|lan|wi-?fi)\s+(?:interface\s+)?(card|adapter)(s?)\b", r"nic\2", low.replace(",", " ")).split()
    kinds = {_DEVICE_KIND[w] for w in words if w in _DEVICE_KIND}
    if len(words) > 16 or len(kinds) > 1 or any(w not in _DEVICE_WORDS and w not in _DEVICE_NOUN and w not in _DEVICE_KIND for w in words):
        return None
    if not (kinds or _DEVICE_NOUN & set(words)) or not (_DEVICE_HERE & set(words) or words[0] in ("list", "show")) or words[:2] in (["is", "my"], ["are", "my"]):
        return None
    return kinds.pop() if kinds else "all"


# 10bm NL2: "is Blender running" went to Windows services, so an ordinary program came back as a failed look-up. Only a
# name he calls a service, or one known to be one, goes straight there; any other is looked for among the programs, then
# the services, then the containers (`_whether_running`), and "No" names where it looked.
_RUNNING_RE = re.compile(r"^(?:is|are)\s+(?:the\s+)?(.+?)\s+(service\s+)?(?:still\s+|currently\s+|already\s+)?running"
                         r"(?:\s+(?:right\s+now|now|currently|at\s+the\s+moment|here|on\s+(?:this|my|the)\s+(?:pc|computer|machine|laptop)))*$")
_NOT_A_PROGRAM = set("""it that this these those they you we he she i everything anything something nothing all any pc computer machine laptop system server servers
    game games build job jobs test tests backup backups night queue update updates download downloads script scripts process processes programs apps applications
    services tasks fan fans water engine car train trains bus buses business on at in for to of from with and or late low out""".split())
_PROGRAM_PROCESS = {"chrome": "chrome", "google chrome": "chrome", "edge": "msedge", "microsoft edge": "msedge", "word": "winword", "microsoft word": "winword",
                    "powerpoint": "powerpnt", "microsoft powerpoint": "powerpnt", "microsoft excel": "excel", "outlook": "outlook", "vs code": "code", "vscode": "code",
                    "visual studio code": "code", "visual studio": "devenv", "file explorer": "explorer", "windows explorer": "explorer", "task manager": "taskmgr",
                    "calculator": "calculatorapp", "command prompt": "cmd", "obs": "obs64", "obs studio": "obs64", "paint": "mspaint", "after effects": "afterfx"}


def _plain(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", re.sub(r"\.exe$", "", str(text or "").strip().lower()))


def _programs_named(name: str, rows: Any) -> List[Dict[str, Any]]:
    """The running programs his word names: by process name, or by the program's own part of a window title (after the last dash)."""
    alias = _PROGRAM_PROCESS.get(name.strip().lower())
    want = _plain(alias or name)
    if not want:
        return []
    out = []
    for row in rows if isinstance(rows, list) else []:
        proc = _plain(row.get("name"))
        ends = _plain(re.split(r"\s[-\u2013\u2014]\s", str(row.get("title") or ""))[-1])
        # "steam" is steam and steamwebhelper; a short or a known name must match whole ("word" is never "wordpad", "code" never "codehelper")
        if proc == want or (not alias and len(want) >= 4 and proc.startswith(want)) or (ends and ends == _plain(name)):
            out.append(row)
    return out


def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    """{"tool", "args", "say"} for an everyday request, else None."""
    t = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not t or len(t) > 300:
        return None
    low = t.lower().rstrip(" ?.!")
    # ---- services
    m = _RUNNING_RE.match(low)
    if m and not re.search(r"\b(?:container|docker|task)\b", m.group(1)):
        named = re.sub(r"\s+", " ", m.group(1)).strip(" '\"")
        if m.group(2) or named in _SERVICE_ALIASES:
            return {"tool": "win_service", "args": {"action": "status", "name": _svc(named)}}
        program = re.sub(r"^(?:my\s+)|\s+(?:app|program|application)$", "", named)
        if not program or len(program.split()) > 4 or set(program.split()) & _NOT_A_PROGRAM:
            return None                       # "is the backup running": the planner finds out what he means
        return {"tool": "process_list", "args": {}, "say": "running", "name": program}
    m = re.match(r"^(start|stop|restart)\s+(?:the\s+)?(.+?)\s+service$", low) or re.match(r"^(start|stop|restart)\s+the\s+service\s+(.+)$", low)
    if m:
        return {"tool": "win_service", "args": {"action": m.group(1), "name": _svc(m.group(2))}}
    m = re.match(r"^(?:set|make|change)\s+(?:the\s+)?(.+?)\s+service\s+(?:to\s+)?(automatic|manual|disabled|delayed)(?:\s+start(?:up)?)?$", low)
    if m:
        return {"tool": "win_service", "args": {"action": "set_startup", "name": _svc(m.group(1)), "startup": m.group(2)}}
    if re.match(r"^(?:what|which|show(?: me)?|list)\s+(?:windows\s+)?services(?:\s+are)?(?:\s+running)?(?:\s+on\s+(?:this|my)\s+(?:pc|computer))?$", low):
        return {"tool": "win_service", "args": {"action": "list", "running_only": "running" in low}}
    # ---- scheduled tasks
    if re.match(r"^(?:what|which|show(?: me)?|list)\s+(?:my\s+|the\s+)?scheduled\s+tasks$", low):
        return {"tool": "scheduled_task", "args": {"action": "list", "filter": ""}}
    m = re.match(r"^(run|disable|enable|delete|end)\s+the\s+(?:scheduled\s+)?task\s+(.+)$", low) or re.match(r"^(run|disable|enable|delete|end)\s+(?:the\s+)?(.+?)\s+scheduled\s+task$", low)
    if m:
        name = re.search(re.escape(m.group(2)), t, re.I)
        return {"tool": "scheduled_task", "args": {"action": m.group(1), "name": _clean_name(name.group(0) if name else m.group(2))}}
    # ---- firewall
    m = re.match(r"^(open|close|block|allow)\s+port\s+(\d{1,5}(?:\s*-\s*\d{1,5})?)(?:\s+(tcp|udp))?(?:\s+(?:in\s+the\s+firewall|on\s+the\s+firewall|for\s+.+))?$", low)
    if m:
        port = m.group(2).replace(" ", "")
        proto = (m.group(3) or "tcp").upper()
        name = f"OpenFist: port {port} {proto}"
        if m.group(1) == "close":
            return {"tool": "firewall_rule", "args": {"action": "remove", "name": name}}
        return {"tool": "firewall_rule", "args": {"action": "add", "name": name, "port": port, "protocol": proto, "allow": m.group(1) != "block"}}
    if re.match(r"^(?:what|which|show(?: me)?|list)\s+(?:my\s+|the\s+)?firewall\s+rules", low):
        f = re.search(r"\bfor\s+(.+)$", low)
        return {"tool": "firewall_rule", "args": {"action": "list", "filter": f.group(1) if f else ""}}
    # ---- apps, drivers, disks
    m = re.match(r"^is\s+(.+?)\s+installed(?:\s+on\s+(?:this|my)\s+(?:pc|computer))?$", low)
    if m:
        return {"tool": "installed_apps", "args": {"query": _clean_name(m.group(1))}, "say": "installed"}
    if re.match(r"^(?:what(?:'s| is)|what programs are|what apps are|which programs are|list(?: the)?|show(?: me)?(?: the)?)\s*(?:installed|programs|apps)?\s*(?:installed\s+)?(?:programs|apps|software)?\s*(?:on\s+(?:this|my)\s+(?:pc|computer))?(?:\s+installed)?$", low) and "install" in low:
        return {"tool": "installed_apps", "args": {"query": ""}}
    if re.search(r"\b(?:driver|drivers)\b", low) and re.search(r"\b(?:problem|problems|issue|issues|broken|check|any|missing|errors?)\b", low):
        return {"tool": "drivers", "args": {"problems_only": True}}
    # 11fj.1 (live check 2026-11-30, run 515): "what display drivers do I have" got Device Manager steps, not his drivers
    m = re.match(r"^(?:what|which|show(?: me)?|list)\s+(?:are\s+)?(?:all\s+)?(?:my\s+|the\s+)?(?:(\w+)\s+)?drivers?(?:\s+(?:do\s+i\s+have|"
                 r"are\s+installed|are\s+there|i\s+have|on\s+(?:this|my)\s+(?:pc|computer)))?(?:\s+installed)?$", low)
    if m and (m.group(1) or "") not in ("the", "my", "device"):
        return {"tool": "drivers", "args": {"problems_only": False, "query": _DRIVER_CLASS.get(m.group(1) or "", m.group(1) or "")}}
    if re.search(r"\b(?:disk|disks|drive|drives|ssd|hard drive)\b", low) and re.search(r"\b(?:health|healthy|smart|how are|dying|failing|wear|space|free)\b", low) \
            and not re.search(r"\bfiles?\b|\bfolder\b|\bclean\b", low):
        return {"tool": "disk_health", "args": {}}
    kind = _device_request(low)
    if kind:
        return {"tool": "pc_devices", "args": {"kind": kind}}
    # ---- packages
    m = re.match(r"^(install|uninstall|remove|update|upgrade)\s+(.+?)$", low)
    if m and not re.search(r"\b(?:service|container|driver|drivers|windows|task)\b", m.group(2)) and not _PATH_RE.search(t):
        rest = m.group(2)
        if m.group(1) in ("update", "upgrade") and re.match(r"^(?:all|every(?:thing)?)(?:\s+(?:my|of my|the))?(?:\s+(?:apps|programs|software|packages))?$", rest):
            return {"tool": "package", "args": {"manager": "auto", "action": "upgrade_all"}}
        mm = _MANAGER_RE.search(t)
        manager = (mm.group(1) or mm.group(2) or "auto").lower().replace("chocolatey", "choco") if mm else "auto"
        name = _clean_name(re.sub(r"\s+(?:with|using|via|from)\s+\w+$", "", rest))
        if re.search(r"\b(?:it|that|this|them|me|us|on|about|of|to|in|my|news|weather|status|everyone)\b", name) or len(name.split()) > 4 \
                or len(name) > 60 or not re.match(r"^[a-z0-9@][a-z0-9@._+\-/ ]*$", name):
            return None
        action = {"install": "install", "uninstall": "uninstall", "remove": "uninstall", "update": "upgrade", "upgrade": "upgrade"}[m.group(1)]
        return {"tool": "package", "args": {"manager": manager, "action": action, "name": name}}
    if re.match(r"^(?:what|which)\s+(?:apps|programs|software|packages)\s+(?:need|have)\s+(?:an?\s+)?updates?$", low) or low in ("what needs updating", "what can i update"):
        return {"tool": "package", "args": {"manager": "auto", "action": "outdated"}}
    # ---- containers
    if re.match(r"^(?:what|which)\s+(?:docker\s+)?containers\s+(?:are\s+)?(?:running|up)$", low) or low in ("docker ps", "list containers", "list my containers", "show containers"):
        return {"tool": "container", "args": {"action": "ps", "all": False}}
    # 11fj.1 (run 513): "list my docker containers" got docker's manual, not his containers
    m = re.match(r"^(?:list|show(?: me)?|what(?:'s| are| is)?|which)\s+(all\s+)?(?:of\s+)?(?:my\s+|the\s+)?(?:docker\s+)?containers"
                 r"(?:\s+(?:do\s+i\s+have|are\s+there|i\s+have|on\s+(?:this|my)\s+(?:pc|computer)))?$", low)
    if m or low in ("docker ps -a", "docker container ls"):
        return {"tool": "container", "args": {"action": "ps", "all": bool(m and m.group(1)) or low == "docker ps -a"}}
    m = re.match(r"^(?:show|get|read)(?: me)?\s+(?:the\s+)?logs?\s+(?:of|for|from)\s+(?:the\s+)?(.+?)\s+container$", low) or re.match(r"^(?:show|get)(?: me)?\s+(?:the\s+)?(.+?)\s+container(?:'s)?\s+logs?$", low)
    if m:
        return {"tool": "container", "args": {"action": "logs", "name": m.group(1).strip(), "tail": 200}}
    m = re.match(r"^(start|stop|restart)\s+(?:the\s+)?(.+?)\s+container$", low) or re.match(r"^(start|stop|restart)\s+(?:the\s+)?container\s+(.+)$", low)
    if m:
        return {"tool": "container", "args": {"action": m.group(1), "name": m.group(2).strip()}}
    # ---- media
    p = _PATH_RE.search(t)
    if p and re.search(r"\.(?:mp4|mov|mkv|avi|webm|m4v|wmv|mp3|wav|m4a|flac|ogg)\b", p.group(1), re.I):
        src = p.group(1).strip()
        span = re.search(rf"\bfrom\s+{_TIME}\s+(?:to|until|-)\s+{_TIME}", t, re.I)
        start, end = (span.group(1), span.group(2)) if span else ("", "")
        if re.search(r"\b(?:gif)\b", low):
            return {"tool": "media", "args": {"preset": "gif", "input": src, "start": start, "end": end}}
        if re.search(r"\b(?:cut|trim|clip)\b", low) and span:
            return {"tool": "media", "args": {"preset": "cut", "input": src, "start": start, "end": end}}
        if re.search(r"\b(?:audio|sound|mp3|soundtrack)\b", low) and re.search(r"\b(?:extract|pull|get|rip|save)\b", low):
            fmt = re.search(r"\b(mp3|m4a|wav|flac|ogg)\b", low)
            return {"tool": "media", "args": {"preset": "extract_audio", "input": src, "audio_format": fmt.group(1) if fmt else "mp3"}}
        if re.search(r"\b(?:shrink|compress|smaller)\b", low):
            return {"tool": "media", "args": {"preset": "shrink", "input": src}}
        at = re.search(rf"\bat\s+{_TIME}", t, re.I)
        if re.search(r"\b(?:thumbnail|still|screenshot|frame)\b", low) and not re.search(r"\bframes\b", low):
            return {"tool": "media", "args": {"preset": "thumbnail", "input": src, "start": at.group(1) if at else ""}}
        if re.search(r"\bmute\b|\bremove the (?:audio|sound)\b", low):
            return {"tool": "media", "args": {"preset": "mute", "input": src}}
        if re.search(r"^(?:what(?:'s| is)|how long is|info(?:rmation)? (?:on|about)|tell me about)\b", low):
            return {"tool": "media", "args": {"preset": "info", "input": src}}
    # ---- office files
    if p and re.search(r"\.(?:docx|xlsx|pptx)\b", p.group(1), re.I) and re.search(r"^(?:read|open and read|summari[sz]e|what(?:'s| is) in|show me|what does)\b", low):
        return {"tool": "office_read", "args": {"path": p.group(1).strip()}, "say": "summarize" if low.startswith("summar") else ""}
    return None


_PATH_RE = re.compile(_PATH)


def compile_everyday(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    if host_tools_set and parsed["tool"] not in host_tools_set:
        return None
    return {"workflow": f"everyday.{parsed['tool']}", "evidence": "captured", "terminal": True, "inputs": parsed,
            "steps": [{"tool": "__everyday__", "args": parsed}]}


# ============================================================================================ the answer
def _inner(reply: Any) -> Dict[str, Any]:
    r = reply if isinstance(reply, dict) else {}
    for _ in range(3):
        if isinstance(r.get("result"), dict):
            r = r["result"]
        else:
            break
    return r


def _error(reply: Any) -> str:
    r = reply if isinstance(reply, dict) else {}
    inner = _inner(r)
    return str(inner.get("detail") or inner.get("error") or r.get("error") or r.get("detail") or "it did not work")[:400]


_TASK_STATE = {"0": "Unknown", "1": "Disabled", "2": "Queued", "3": "Ready", "4": "Running"}


def _table(rows: List[Dict[str, Any]], cols: Tuple[str, ...], limit: int = 25) -> str:
    if not rows:
        return "(none)"
    head = "| " + " | ".join(cols) + " |\n|" + "---|" * len(cols) + "\n"
    body = "\n".join("| " + " | ".join(str(r.get(c, "") if r.get(c) is not None else "").replace("|", "/")[:60] for c in cols) + " |" for r in rows[:limit])
    more = f"\n\n…and {len(rows) - limit} more." if len(rows) > limit else ""
    return head + body + more


def render(parsed: Dict[str, Any], reply: Any) -> Tuple[bool, str]:
    tool, args = parsed["tool"], parsed.get("args") or {}
    ok = isinstance(reply, dict) and bool(reply.get("ok", True)) and bool(_inner(reply).get("ok", True))
    if not ok:
        return False, f"That didn't work: {_error(reply)}"
    r = _inner(reply)
    action = str(args.get("action") or args.get("preset") or "")
    if tool == "win_service":
        if action == "list":
            return True, f"{r.get('count', 0)} services" + (" running" if args.get("running_only") else "") + ":\n\n" + _table(r.get("services") or [], ("DisplayName", "Name", "State", "StartMode"))
        s = r.get("service") or {}
        verb = {"status": "is", "start": "started; it is now", "stop": "stopped; it is now", "restart": "restarted; it is now", "set_startup": "now starts"}[action]
        state = s.get("StartMode") if action == "set_startup" else s.get("State")
        return True, f"{s.get('DisplayName') or args.get('name')} ({s.get('Name') or ''}) {verb} **{state}**."
    if tool == "scheduled_task":
        if action == "list":       # 11fj.1 (run 517): State is a number in Windows' answer; Microsoft's own are counted, not listed
            rows = [dict(t, State=_TASK_STATE.get(str(t.get("State")), t.get("State"))) for t in r.get("tasks") or []]
            mine = [t for t in rows if not str(t.get("TaskPath") or "").startswith("\\Microsoft\\")]
            hidden = len(rows) - len(mine)
            return True, (f"{len(mine)} scheduled tasks" + (f" (and {hidden} of Windows' own, under \\Microsoft\\)" if hidden else "") + ":\n\n"
                          + _table(mine, ("TaskName", "TaskPath", "State"), 40))
        task = r.get("task") or {}
        return True, f"Done: {action} {args.get('name')}." + (f" State: {task.get('State')}." if task.get("State") else "")
    if tool == "firewall_rule":
        if action == "list":
            return True, f"{r.get('count', 0)} firewall rules:\n\n" + _table(r.get("rules") or [], ("DisplayName", "Direction", "Action", "Ports", "Protocol"))
        if action == "add":
            return True, f"Done: the firewall now {'allows' if args.get('allow', True) else 'blocks'} {args.get('protocol', 'TCP')} port {args.get('port')} inbound (rule \u201c{args.get('name')}\u201d)."
        return True, f"Done: {action} the firewall rule \u201c{args.get('name')}\u201d."
    if tool == "installed_apps":
        apps = r.get("apps") or []
        if parsed.get("say") == "installed":
            return True, ("Yes: " + "; ".join(f"{a.get('DisplayName')} {a.get('DisplayVersion') or ''}".strip() for a in apps[:5]) + ".") if apps else f"No, I don't see {args.get('query')} among the installed programs."
        return True, f"{r.get('count', 0)} programs installed:\n\n" + _table(apps, ("DisplayName", "DisplayVersion", "Publisher"), 40)
    if tool == "drivers":
        probs = r.get("problems") or []
        said = ("No device is reporting a problem." if not probs else f"{len(probs)} device(s) report a problem:\n\n" + _table(probs, ("FriendlyName", "Class", "Status", "Problem")))
        if args.get("problems_only", True):
            return True, said
        rows = r.get("drivers") or []     # 11fj.1 (run 518): "what display drivers do I have" is the list, not only the problems
        what = f" {args.get('query')}" if args.get("query") else ""
        return True, (f"{len(rows)}{what} driver(s):\n\n" + _table(rows, ("DeviceName", "DeviceClass", "DriverVersion", "DriverDate", "Manufacturer"))
                      if rows else f"No{what} drivers found.") + ("\n\n" + said if probs else "")
    if tool == "pc_devices":
        groups = [g for g in r.get("groups") or [] if g.get("devices")]
        if not groups:
            return True, "I looked at this PC and found none" + (f" of that kind ({args.get('kind')})." if args.get("kind", "all") != "all" else ".")
        said = "\n\n".join(f"**{g.get('label')}**\n" + "\n".join(f"- {d}" for d in g["devices"]) for g in groups)
        probs = r.get("problems") or []
        return True, (f"{r.get('count', 0)} devices on this PC:\n\n" + said
                      + (f"\n\nTurned off, or reporting a problem: {', '.join(probs[:8])}." if probs else "")
                      + (f"\n\n({r.get('plumbing')} more entries are the system's own parts, such as USB hubs.)" if r.get("plumbing") and args.get("kind", "all") == "all" else ""))
    if tool == "disk_health":
        att = r.get("attention") or {}
        lines = [_table(r.get("disks") or [], ("Name", "MediaType", "Health", "TemperatureC", "WearPercent", "PowerOnHours")),
                 _table(r.get("volumes") or [], ("DriveLetter", "FileSystemLabel", "SizeGB", "FreeGB", "FreePercent"))]
        note = []
        if att.get("disks"):
            note.append("Needs attention: " + ", ".join(att["disks"]) + ".")
        if att.get("low_space"):
            note.append("Low on space (<10% free): " + ", ".join(att["low_space"]) + ".")
        return True, (" ".join(note) or "All disks report healthy.") + "\n\n" + "\n\n".join(lines)
    if tool == "package":
        out = str(r.get("output") or "").strip()
        tail = "\n".join(out.splitlines()[-25:])
        head = {"install": f"Installed {args.get('name')}.", "uninstall": f"Uninstalled {args.get('name')}.", "upgrade": f"Updated {args.get('name')}.",
                "upgrade_all": "Updated what had updates.", "outdated": "These have updates:", "search": "Found:", "list": "Installed:", "show": ""}.get(action, "")
        return True, (head + f" ({r.get('manager')})\n\n```\n{tail}\n```").strip()
    if tool == "container":
        if action == "ps":
            items = r.get("items") or []
            return True, (f"{len(items)} container(s) running:\n\n" + _table(items, ("Names", "Image", "Status", "Ports"))) if items else "No containers are running."
        if action == "logs":
            return True, f"The last {args.get('tail', 200)} log lines of {args.get('name')}:\n\n```\n" + "\n".join(str(r.get("output") or "").splitlines()[-200:]) + "\n```"
        return True, f"Done: {action} {args.get('name')}."
    if tool == "media":
        if action == "info":
            streams = ", ".join(f"{s.get('codec_type')} {s.get('codec_name')}" + (f" {s.get('width')}x{s.get('height')}" if s.get("width") else "") for s in r.get("streams") or [])
            return True, f"{r.get('path')}: {r.get('format')}, {r.get('duration_seconds')} s, {round((r.get('size_bytes') or 0) / 1048576, 1)} MB; {streams}."
        size = r.get("size_bytes")
        return True, f"Done: {r.get('output')}" + (f" ({round(size / 1048576, 2)} MB" + (f", {r.get('duration_seconds')} s" if r.get("duration_seconds") else "") + ")" if size else "") + "."
    if tool == "office_read":
        text = str(r.get("text") or "")
        return True, f"{r.get('path')} ({r.get('kind')}, {r.get('chars')} characters):\n\n" + text[:6000] + ("\n\n…" if len(text) > 6000 else "")
    return True, "Done."


def _service_named(name: str, svc: Dict[str, Any]) -> bool:
    """Is this service the one he named? The host also answers with a service whose name only contains his word (Chrome closed: "Chrome Remote
    Desktop"), and that is another thing. The whole name, with or without a version ("mysql" is MySQL80)."""
    want = {_plain(name), _plain(_svc(name))}
    names = {re.sub(r"service$", "", _plain(svc.get(k))) or _plain(svc.get(k)) for k in ("Name", "DisplayName")} | {_plain(svc.get("Name"))}
    return any(w and re.fullmatch(re.escape(w) + r"(?:x64|x86)?\d*", n) for w in want for n in names)


async def _whether_running(name: str, ask: Any) -> Tuple[bool, str]:
    """10bm NL2: yes or no, from the PC. `ask(tool, args)` returns the host's reply. A place it could not look is said, never counted as a no."""
    looked: List[str] = []
    unread: List[str] = []
    reply = await ask("process_list", {})
    r = _inner(reply)
    if isinstance(r.get("processes"), list) and r["processes"]:
        looked.append("programs")
        found = _programs_named(name, r["processes"])
        if found:
            names = sorted({str(p.get("name")) for p in found}, key=str.lower)
            title = next((str(p.get("title")) for p in found if p.get("title")), "")
            return True, (f"Yes, {name} is running: " + ", ".join(names[:5]) + (f" ({len(found)} processes)" if len(found) > 1 else f" (process {found[0].get('pid')})")
                          + (f", with the window \u201c{title[:100]}\u201d" if title else "") + ".")
    else:
        unread.append(_error(reply))
    reply = await ask("win_service", {"action": "status", "name": _svc(name)})
    svc = _inner(reply).get("service") or {}
    if svc.get("State") and _service_named(name, svc):
        return True, render({"tool": "win_service", "args": {"action": "status", "name": name}}, reply)[1]
    if svc.get("State") or re.search(r"cannot find any service", _error(reply), re.I):
        looked.append("Windows services")
    reply = await ask("container", {"action": "ps", "all": False})
    r = _inner(reply)
    if isinstance(r.get("items"), list):
        looked.append("containers")
        hit = [c for c in r["items"] if _plain(name) in {_plain(c.get("Names")), _plain(str(c.get("Image") or "").split("/")[-1].split(":")[0])}]
        if hit:
            return True, f"Yes, {name} is running, as a container: " + "; ".join(f"{c.get('Names')} ({c.get('Status')})" for c in hit[:5]) + "."
    if unread:
        return False, f"I could not read the list of running programs, so I can't say whether {name} is running: {unread[0]}"
    return True, f"No, {name} is not running (I looked through the running {', '.join(looked[:-1]) + ' and ' + looked[-1] if len(looked) > 1 else looked[0]})."


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    parsed = raw_step.get("args") if isinstance(raw_step.get("args"), dict) else {}
    tool, args = str(parsed.get("tool") or ""), dict(parsed.get("args") or {})
    if parsed.get("say") == "running":
        async def ask(t: str, a: Dict[str, Any]) -> Dict[str, Any]:
            try:
                return await ports.execute_tool(tool=t, args=a, timeout_seconds=60)
            except Exception as exc:  # noqa: BLE001 -- one place that will not answer must not hide the others
                return {"ok": False, "error": str(getattr(exc, "detail", "") or exc)[:300]}
        ok, summary = await _whether_running(str(parsed.get("name") or ""), ask)
        public = {"tool": tool, "args": {"name": parsed.get("name")}, "ok": ok}
        return {"key": "everyday", "ok": ok, "result": public, "public": public, "summary": summary}
    slow = tool in ("package", "media") or (tool == "container" and args.get("action") in ("run", "pull", "compose_up"))
    try:
        reply = await ports.execute_tool(tool=tool, args=args, timeout_seconds=1500 if slow else 180)
    except Exception as exc:  # noqa: BLE001 -- 11fj.23: a refused or failed call is an answer, never a 500
        reply = {"ok": False, "error": f"{tool} did not run: {str(exc)[:300]}"}
    ok, summary = render(parsed, reply)
    public = {"tool": tool, "args": args, "ok": ok}
    return {"key": "everyday", "ok": ok, "result": public, "public": public, "summary": summary}
