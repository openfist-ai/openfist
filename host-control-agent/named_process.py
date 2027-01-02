"""10bp TL0: a program he named is the one that is stopped, never another by its id.

What the records showed (run 1670, 2026-12-22): he asked to end every notepad.exe. None was running; the run listed
"*notepad*", found his Notepad++ with a document open, and force-stopped it by its process id. The permission door had
his "always" for stopping programs, so it rightly did not ask; nothing compared the id with the name he had said.

So `refusal` does, at the host's one tool dispatch, where an id can be turned into a program:
  * only when his words ask for a stop AND name a program; with no name ("free port 8080", "close whatever is slow")
    the choice is the run's, as before;
  * a program named as `x.exe` is exact: any other program is refused. A plain word that is a running program's name
    refuses only a program with a window of its own (his open document), so a named program's helpers still stop;
  * an id or a program's name in his words is his word, and a pid that no longer runs is nobody's.
The refusal says which program the id is, so the run can go on or ask him; it is never a question of permission."""
from __future__ import annotations

import fnmatch
import re
from typing import Any, Callable, Dict, Iterable, List, Set

_STOP_WORDS_RE = re.compile(r"\b(?:end(?:ing)?|kill|stop|close|terminate|quit|exit|shut\s+(?:it\s+|them\s+)?down|force[- ]?(?:quit|close|stop))\b", re.I)
_OPEN_CHOICE_RE = re.compile(r"\b(?:what(?:ever|'s)?|any(?:thing|\s+other)|everything|which(?:ever)?|all\s+(?:the\s+)?other|port\s+\d+|using|holding|locking|blocking)\b", re.I)
_EXE_RE = re.compile(r"([\w+#.\-]+)\.exe\b", re.I)
_WORD_RE = re.compile(r"[\w+#\-]+(?:\.[\w+#\-]+)*")
_PID_STOP_RE = re.compile(
    r"\b(?:Stop-Process|spps)\b[^|;\n]*?-Id\s+(\d+(?:\s*,\s*\d+)*)|\b(?:Stop-Process|spps|kill)\s+(?:-(?:Force|9|KILL|TERM|15)\s+)*(\d+(?:\s*,\s*\d+)*)|"
    r"\btaskkill\b[^|;\n]*?/PID\s+(\d+)", re.I)
_MORE_TASKKILL_RE = re.compile(r"/PID\s+(\d+)", re.I)
_NAME_STOP_RE = re.compile(r"\b(?:Stop-Process|spps)\b[^|;\n]*?-(?:Process)?Name\s+[\"']?([^\s\"';|]+)|\btaskkill\b[^|;\n]*?/IM\s+[\"']?([^\s\"';|]+)", re.I)
SCRIPT_TOOLS = frozenset({"run_script", "job_start"})
PID_TOOLS = frozenset({"process_kill", "app_close"})


def _bare(name: Any) -> str:
    text = str(name or "").strip().lower()
    return text[:-4] if text.endswith(".exe") else text


def _asked(tool: str, args: Dict[str, Any]) -> Dict[str, Set[Any]]:
    """The process ids and the wildcard names this call stops."""
    pids: Set[int] = set()
    patterns: Set[str] = set()
    if tool in PID_TOOLS and str(args.get("pid") or "").isdigit():
        pids.add(int(args["pid"]))
    if tool in SCRIPT_TOOLS:
        script = str(args.get("script") or "")
        for m in _PID_STOP_RE.finditer(script):
            pids.update(int(n) for n in re.findall(r"\d+", next(g for g in m.groups() if g)))
        if "taskkill" in script.lower():
            pids.update(int(n) for n in _MORE_TASKKILL_RE.findall(script))
        for m in _NAME_STOP_RE.finditer(script):
            name = _bare(m.group(1) or m.group(2))
            if "*" in name or "?" in name:
                patterns.add(name)
    return {"pids": pids, "patterns": patterns}


def refusal(tool: str, args: Any, owner_request: Any, processes: Callable[[], Iterable[Dict[str, Any]]],
            aliases: Dict[str, List[str]], own: Callable[[int], bool] = lambda _pid: False) -> str:
    """'' when the call may go; otherwise why not. `processes` ({pid, name, title}) is read only when a stop is asked."""
    words = str(owner_request or "")
    if not isinstance(args, dict) or not _STOP_WORDS_RE.search(words) or _OPEN_CHOICE_RE.search(words):
        return ""
    asked = _asked(str(tool or ""), args)
    if not asked["pids"] and not asked["patterns"]:
        return ""
    rows = [{"pid": int(r.get("pid") or 0), "name": _bare(r.get("name")), "title": str(r.get("title") or "").strip()} for r in processes() or []]
    running = {r["name"] for r in rows}
    exact = {_bare(n) for n in _EXE_RE.findall(words)}
    plain = {w.lower() for w in _WORD_RE.findall(words)} & (running | set(aliases))
    named = exact | plain
    if not named:
        return ""
    allowed = named | {_bare(a) for n in named for a in aliases.get(n, [])}
    for row in rows:
        hit = row["pid"] in asked["pids"] or any(fnmatch.fnmatchcase(row["name"], p) for p in asked["patterns"])
        if not hit or row["name"] in allowed or own(row["pid"]) or re.search(rf"(?<!\d){row['pid']}(?!\d)", words):
            continue
        if exact or row["title"]:
            return (f"refused: process {row['pid']} is {row['name']}, a different program from the one the request names "
                    f"({', '.join(sorted(exact or plain))}); nothing was stopped. If no {sorted(exact or plain)[0]} is running, say so")
    return ""
