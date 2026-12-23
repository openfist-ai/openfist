"""content_find.py -- the plan's open item from §10v, the service's half (REQUIREMENTS 11fk.2): what is IN my files.

"which of my documents mention arbitration", "find the files that say quarterly budget", "search my downloads for
invoice 4471", "which pdfs in D:\\contracts mention Acme", "find notes about the boiler in my Legal folder": the
host's `file_contains` reads text, code, Word, Excel, PowerPoint and PDF under the folders named (the standard ones
when none is) and answers newest first with where each matched. The list is numbered the way a file-name search's
is, so "open it", "open the second one" or "open number 3" right after either opens that file with the program the
PC uses for it (`file_open`).
"""
import re
from typing import Any, Dict, List, Optional

STANDARD = ("documents", "downloads", "desktop", "pictures", "music", "videos")
_KIND_WORDS = {"pdf": ["pdf"], "pdfs": ["pdf"], "spreadsheet": ["xlsx", "csv"], "spreadsheets": ["xlsx", "csv"],
               "presentation": ["pptx"], "presentations": ["pptx"], "slides": ["pptx"], "slide decks": ["pptx"],
               "word documents": ["docx"], "word files": ["docx"], "word docs": ["docx"], "emails": ["eml"],
               "text files": ["txt", "md"], "notes": ["txt", "md", "docx"], "scripts": ["py", "ps1", "sh", "bat", "js"],
               "code": ["py", "js", "ts", "cs", "java", "go", "rs", "cpp", "c", "h", "gd"], "logs": ["log", "txt"]}
_NOUN = (r"(?P<noun>files?|documents?|docs|notes|pdfs?|contracts?|spreadsheets?|presentations?|slides|slide\s+decks|"
         r"word\s+(?:documents|files|docs)|emails|text\s+files|scripts|code|logs|letters|reports?|papers)")
_VERB = r"(?:mention|mentions|mentioning|contain|contains|containing|say|says|saying|talk\s+about|talks\s+about|reference|references|include|includes|with\s+the\s+words?|about)"
_WHERE = (r"(?:\s+(?:in|under|inside|from|within)\s+(?:my\s+|the\s+)?(?:(?:folder|directory)\s+(?=[A-Za-z]:|~|/))?(?P<where>[A-Za-z]:[\\/][^?!]*?|~[\\/][^?!]*?|/[^?!]*?|"
          r"(?:documents|downloads|desktop|pictures|music|videos)(?:\s+folder)?|[\w .&'-]{1,40}?\s+folder))?")
_PATTERNS = [
    # "find the files that mention X (in my documents)", "show me documents about X"
    re.compile(r"^\s*(?:please\s+)?(?:can\s+you\s+)?(?:find|show|list|get|search\s+for|look\s+for|which\s+are)\s+(?:me\s+)?"
               r"(?:the\s+|all\s+|any\s+|every\s+)?(?:of\s+)?(?:my\s+)?" + _NOUN + r"\s+(?:that|which|where)?\s*" + _VERB +
               r"\s+(?P<phrase>.+?)" + _WHERE + r"\s*[?.!]*\s*$", re.I),
    # "which of my documents (in D:\x) mention X (in my downloads)?"
    re.compile(r"^\s*(?:which|what)\s+(?:of\s+)?(?:my\s+|the\s+)?" + _NOUN + _WHERE.replace("where", "where0") +
               r"\s+(?:(?:do|does)\s+)?" + _VERB + r"\s+(?P<phrase>.+?)" + _WHERE + r"\s*[?.!]*\s*$", re.I),
    # "search my downloads for X", "search inside D:\\x for X"
    re.compile(r"^\s*(?:please\s+)?search\s+(?:inside\s+|in\s+|through\s+)?(?:my\s+|the\s+)?(?P<where>[A-Za-z]:[\\/]\S*|"
               r"(?:documents|downloads|desktop|pictures|music|videos|files)(?:\s+folder)?|[\w .&'-]{1,40}?\s+folder)\s+for\s+"
               r"(?P<phrase>.+?)\s*[?.!]*\s*$", re.I),
    # "find X inside my files", "look for X in the text of my documents"
    re.compile(r"^\s*(?:please\s+)?(?:find|search\s+for|look\s+for)\s+(?P<phrase>.+?)\s+(?:inside|within|in\s+the\s+text\s+of)\s+(?:my\s+|the\s+)?"
               r"(?:files|documents|docs)" + _WHERE + r"\s*[?.!]*\s*$", re.I),
]
_OPEN_RE = re.compile(r"^\s*(?:please\s+)?(?:now\s+)?open\s+(?P<which>it|that(?:\s+one|\s+file)?|this(?:\s+one|\s+file)?|"
                      r"the\s+(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|last|top|newest|"
                      r"\d+(?:st|nd|rd|th)?)(?:\s+(?:one|file|result|match))?|(?:number|no\.?|#)\s*\d+|(?:file|result|match)\s+\d+)\s*[.!]*\s*$", re.I)
_ORDINALS = {"first": 1, "top": 1, "newest": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6,
             "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10}
_LISTED_RE = re.compile(r"^\s*(\d+)\.\s+`([^`]+)`", re.M)


def _where(m: "re.Match[str]") -> Dict[str, Any]:
    raw = next((m.groupdict().get(k) for k in ("where", "where0") if m.groupdict().get(k)), "") or ""
    raw = raw.strip().strip("\"'").rstrip(".")
    if not raw:
        return {}
    low = re.sub(r"\s+folder$", "", raw.lower()).strip()
    if re.match(r"^(?:[a-z]:[\\/]|~[\\/]|/)", low):
        return {"roots": [raw]}
    if low in STANDARD:
        return {"roots": [low]}
    if low == "files":
        return {}
    return {"folder_hint": low}


def parse(goal: str) -> Optional[Dict[str, Any]]:
    g = str(goal or "").strip()
    for pat in _PATTERNS:
        m = pat.match(g)
        if not m:
            continue
        phrase = re.sub(r"^(?:the\s+(?:words?|phrase)\s+)", "", m.group("phrase").strip(), flags=re.I).strip().strip("\"'“”‘’")
        if not phrase or len(phrase) > 200:
            return None
        noun = re.sub(r"\s+", " ", (m.groupdict().get("noun") or "").lower())
        out: Dict[str, Any] = {"phrase": phrase, "extensions": _KIND_WORDS.get(noun, [])}
        out.update(_where(m))
        return out
    return None


def compile_content_find(goal: str, host_tools_set: set, recent_turns: Optional[List[Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
    tools = {t.lower() for t in (host_tools_set or set())}
    parsed = parse(goal)
    if parsed is not None and (not tools or "file_contains" in tools):
        return {"workflow": "host.content_find", "evidence": "captured", "terminal": True, "inputs": parsed,
                "steps": [{"tool": "__content_find__", "args": {"op": "find", **parsed}}]}
    m = _OPEN_RE.match(str(goal or ""))
    if m and (not tools or "file_open" in tools):
        listed = last_listing(recent_turns)
        if not listed:
            return None
        pick, n = choose(m.group("which"), listed)
        return {"workflow": "host.file_open", "evidence": "captured", "terminal": True,
                "inputs": {"path": pick, "of": n},
                "steps": [{"tool": "__content_find__", "args": {"op": "open", "path": pick, "index": listed.index(pick) + 1 if pick else 0, "of": n}}]}
    return None


def last_listing(recent_turns: Optional[List[Dict[str, Any]]]) -> List[str]:
    """The numbered files of the newest answer that listed some (a file-name search's or a content search's)."""
    for turn in reversed(recent_turns or []):
        if not isinstance(turn, dict) or turn.get("role") != "assistant":
            continue
        rows = sorted(((int(i), p) for i, p in _LISTED_RE.findall(str(turn.get("content") or ""))), key=lambda r: r[0])
        if rows:
            return [p for _, p in rows]
    return []


def choose(which: str, listed: List[str]) -> tuple:
    w = re.sub(r"\s+", " ", str(which or "").lower()).strip()
    n = len(listed)
    if re.search(r"\blast\b", w):
        return listed[-1], n
    digits = re.search(r"\d+", w)
    if digits:
        i = int(digits.group(0))
        return (listed[i - 1] if 1 <= i <= n else ""), n
    for word, i in _ORDINALS.items():
        if re.search(rf"\b{word}\b", w):
            return (listed[i - 1] if i <= n else ""), n
    return listed[0], n                       # "open it" / "open that": the first (newest) one


def render(result: Dict[str, Any], args: Dict[str, Any]) -> str:
    phrase = args.get("phrase") or result.get("phrase") or ""
    roots = result.get("roots_searched") or []
    where = ", ".join(str(r) for r in roots[:5]) + (" …" if len(roots) > 5 else "")
    matches = [m for m in (result.get("matches") or []) if isinstance(m, dict)]
    read = int(result.get("files_read") or 0)
    tail: List[str] = []
    if result.get("stopped_early"):
        tail.append(f"I stopped early ({result['stopped_early']}); name a folder or a kind of file to go further.")
    skipped = {k: v for k, v in (result.get("skipped") or {}).items() if k not in ("binary", "kind")}
    if skipped:
        tail.append("Not read: " + ", ".join(f"{v} {k}" for k, v in skipped.items()) + ".")
    if result.get("note"):
        tail.append(str(result["note"]) + ".")
    if not matches:
        head = f"**No file mentions \"{phrase}\"**: I read {read:,} file(s) under {where or 'the readable folders'}."
        return "\n".join([head, ""] + tail + ["I read the standard folders (Documents, Desktop, Downloads, Pictures, Videos, Music) "
                                              "and the folders you've let me read; name another folder to look there."]).strip()
    lines = [f"**{len(matches)} file{'s' if len(matches) != 1 else ''} mention{'s' if len(matches) == 1 else ''} \"{phrase}\"** (newest first; read {read:,} under {where}):", ""]
    for i, m in enumerate(matches, 1):
        where_in = f"line {m['line']}" if m.get("line") else (f"{m.get('count')} time(s)" if m.get("count") else "")
        lines.append(f"{i}. `{m.get('path')}` — modified {m.get('modified')}" + (f", {where_in}" if where_in else ""))
        if m.get("snippet"):
            lines.append(f"   > {m['snippet']}")
    lines += [""] + tail + ["Say \"open it\" (or \"open the second one\") to open one."]
    return "\n".join(lines).strip()


def _payload(reply: Any) -> Dict[str, Any]:
    d = reply if isinstance(reply, dict) else {}
    for _ in range(4):
        if any(k in d for k in ("matches", "opened")) or not isinstance(d.get("result"), dict):
            break
        d = d["result"]
    return d


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = raw_step.get("args") if isinstance(raw_step.get("args"), dict) else {}
    if args.get("op") == "open":
        if not args.get("path"):
            msg = f"There are {args.get('of')} files in that list; which one? (\"open the first one\" … \"open number {args.get('of')}\")"
            return {"key": "file_open", "ok": False, "result": {}, "public": {"ok": False}, "summary": msg}
        try:
            r = _payload(await ports.execute_tool(tool="file_open", args={"path": args["path"]}, timeout_seconds=30))
        except Exception as exc:  # noqa: BLE001 -- 11fj.23: an answer, never a 500
            r = {"ok": False, "error": str(exc)[:300]}
        ok = bool(r.get("opened"))
        name = re.split(r"[\\/]", str(args["path"]))[-1]
        msg = (f"Opened {name}" + (f" (number {args.get('index')} of {args.get('of')})" if int(args.get("of") or 0) > 1 else "") + ".") if ok \
            else f"I couldn't open {name}: " + str(r.get("error") or r.get("detail") or "no answer")[:300]
        return {"key": "file_open", "ok": ok, "result": {"opened": r.get("opened")}, "public": {"ok": ok}, "summary": msg}
    host_args = {"phrase": args.get("phrase"), "roots": args.get("roots") or [], "extensions": args.get("extensions") or [],
                 "max_results": 20, "seconds": 60}
    if args.get("folder_hint"):
        host_args["folder_hint"] = args["folder_hint"]
    try:
        r = _payload(await ports.execute_tool(tool="file_contains", args=host_args, timeout_seconds=120))
    except Exception as exc:  # noqa: BLE001
        r = {"error": str(exc)[:300]}
    if "matches" not in r:
        why = str(r.get("error") or r.get("detail") or "no answer")[:300]
        return {"key": "content_find", "ok": False, "result": {}, "public": {"ok": False}, "summary": f"I couldn't search inside the files: {why}"}
    public = {"matches": len(r.get("matches") or []), "files_read": r.get("files_read"), "stopped_early": bool(r.get("stopped_early"))}
    return {"key": "content_find", "ok": True, "result": public, "public": public, "summary": render(r, args)}
