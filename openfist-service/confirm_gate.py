"""confirm_gate.py -- 11cu: one "are you sure?" for an admin or destructive act, then go.

The owner, 2026-10-01: "I don't want to limit openfist AI and I need to allow the human operator to get openfist
to do admin / potentially destructive actions on demand. I don't want that to be hard... I want openfist to
double check and ask are you sure? Then on confirm, go for it."

So: at the one tool chokepoint, the first destructive act of a run -- deleting a file or folder, killing a
process, a script that removes / formats / stops a service / restarts the machine, a stack restart -- opens
the SAME confirm door every other question uses (the pop-up the UI and the phone poll, the tray when nobody is
looking). The question says exactly what will happen. "Continue" confirms the whole request: every further
destructive act in that run goes without asking again. "Abort" (or no answer) ends the run with a reply
shaped like a refusal, so nothing tries another tool to get around it (11ce.1). Never a second hoop, never a
refusal of the owner's word (11cg).

Exempt: the bench's own canaries and folders (a self-test is not the owner's property), and
`remote_restart`, which has its own richer door (the name typed back plus the credential, 11bu).
"""
import re
from typing import Any, Dict, Optional, Set

DESTRUCTIVE_TOOLS = {"file_delete", "folder_delete", "process_kill", "stack_control"}
OWN_DOOR_TOOLS = {"remote_restart"}                                   # asks with its own dialog already
_SCRIPT_DESTRUCTIVE_RE = re.compile(
    r"\b(?:Remove-Item|rm\s+-r|rm\s+-f|rmdir|rd\s+/s|del\s+/|erase\s|Clear-RecycleBin|Format-Volume|format\s+[a-z]:|diskpart|mkfs|"
    r"Stop-Service|Restart-Service|Set-Service|Stop-Process|taskkill|kill\s+-9|Restart-Computer|Stop-Computer|shutdown\s+/|"
    r"reg\s+delete|Remove-ItemProperty|Uninstall-|Disable-|Set-ExecutionPolicy|Add-LocalGroupMember|net\s+user|netsh\s+advfirewall|bcdedit|vssadmin)",
    re.I)
_ADMIN_WORDS_RE = re.compile(r"\b(as admin(?:istrator)?|elevated|with admin(?:istrator)? rights|sudo|run (?:it )?as root)\b", re.I)
_BENCH_RE = re.compile(r"openfist-bench-canary|[\\/]host-files[\\/]bench[\\/]", re.I)
MAX_QUESTION = 400

_CONFIRMED_RUNS: Set[str] = set()


def _targets(tool: str, args: Dict[str, Any]) -> str:
    for key in ("path", "name", "process", "pid", "action", "script", "target"):
        v = args.get(key)
        if v not in (None, ""):
            return str(v)
    return ""


def is_bench_target(args: Dict[str, Any]) -> bool:
    return bool(_BENCH_RE.search(" ".join(str(v) for v in (args or {}).values() if isinstance(v, (str, int))) or ""))


def question(tool: str, args: Any, owner_request: Any, run_id: Any) -> str:
    """The "are you sure?" text when this act needs one, else ''. Once per run: '' after the owner said yes."""
    name = str(tool or "").strip().lower()
    a = args if isinstance(args, dict) else {}
    if str(run_id or "") in _CONFIRMED_RUNS or name in OWN_DOOR_TOOLS or is_bench_target(a):
        return ""
    req = str(owner_request or "")
    if name == "file_delete":
        what = f"delete the file {a.get('path') or '?'}"
    elif name == "folder_delete":
        what = f"delete the folder {a.get('path') or '?'} and everything in it"
    elif name == "process_kill":
        who = a.get("name") or a.get("process") or a.get("pid") or "?"
        what = f"kill the process {who}"
    elif name == "stack_control":
        what = f"{a.get('action') or 'change'} the OpenFist stack itself"
    elif name == "run_script":
        script = str(a.get("script") or "")
        if not (_SCRIPT_DESTRUCTIVE_RE.search(script) or _ADMIN_WORDS_RE.search(req)):
            return ""
        first = script.strip().splitlines()[0][:120] if script.strip() else "?"
        what = ("run this as administrator: " if _ADMIN_WORDS_RE.search(req) else "run this script, which removes or stops something: ") + first
    elif name in DESTRUCTIVE_TOOLS:
        what = f"{name} {_targets(name, a)}"
    else:
        return ""
    return (f"Are you sure? OpenFist will {what}. This cannot be undone." + (" Your request: " + req[:120] if req else ""))[:MAX_QUESTION]


def mark_confirmed(run_id: Any) -> None:
    _CONFIRMED_RUNS.add(str(run_id or ""))
    if len(_CONFIRMED_RUNS) > 500:
        for old in list(_CONFIRMED_RUNS)[:250]:
            _CONFIRMED_RUNS.discard(old)


def forget(run_id: Any) -> None:
    _CONFIRMED_RUNS.discard(str(run_id or ""))


def is_confirmed(run_id: Any) -> bool:
    return str(run_id or "") in _CONFIRMED_RUNS


def declined_reply(tool: str, asked: str) -> Dict[str, Any]:
    """Shaped like a host refusal so the executors end the run (11ce.1) instead of trying another tool."""
    return {"ok": False, "tool": tool, "error": "declined", "refused": "owner_declined",
            "result": {"ok": False, "detail": f"not done: you did not confirm it ({asked[:160]})", "declined_by_owner": True}}
