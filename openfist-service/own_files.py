"""own_files.py -- 10bg CAP4 N1: everyday work on the files and folders he names, done by code and read back.

Twelve everyday requests were run on 2026-12-23 and three passed (runs 1739-1750). A question about his spreadsheet was
sent to a web search with the file's path in it; four were answered from the model's memory ("I do not have access to
your local file system"); "put these two files together in a third" wrote over the first; "the largest file in <folder>"
was answered for his whole home folder. Three things live here:

- `untouched` -- the rule for every route: one that does not touch a path he named has not done the goal, and the web and
  the model's memory never have. `without_local_paths` is its other half: no address that leaves this house carries one.
- `compile_goal` / `run_step` -- the work: move files of a kind, rename many, join, replace a word, zip, the largest or
  newest, a CSV as a spreadsheet and back, and a question about a table (`table_ask`). Each is read from the whole request
  or not at all: words left over mean the planner's. Everything is checked before the first change, nothing is ever written
  over, and the answer is what the folder or the file reads afterwards.

Nothing here imports openfist_main; host calls go through the ports every delegated step is given."""
from __future__ import annotations

import asyncio
import csv
import io
import ipaddress
import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, quote, unquote_plus, urlencode, urlsplit, urlunsplit

import table_ask

WORKFLOW, STEP = "files.own", "__own_files__"
MODEL_TIMEOUT, MAX_FILES = 600, 500

# ============================================================================================ the paths he names
_POSIX = r"/(?:home|Users|tmp|mnt|share|var|opt|media|srv)/"
_ROOT = r"(?:[A-Za-z]:[\\/]|\\\\[\w.-]+\\|~[\\/]|" + _POSIX + ")"
_PATH_RE = re.compile(r"[\"“](?P<q>" + _ROOT + r"[^\"”\n<>|*?]+)[\"”]|(?<!\w)'(?P<q1>" + _ROOT + r"[^'\n<>|*?]+)'(?!\w)|"
                      r"(?<![\w:/.\\])(?P<p>(?:[A-Za-z]:\\|[A-Za-z]:/(?!/)|\\\\[\w.-]+\\|~[\\/]|" + _POSIX + r")[^\s\"“”'<>|*?,;]*)")
_STANDARD_RE = re.compile(r"(?:\b(?:my|the)\s+(?P<n>downloads|documents|desktop|pictures|music|videos)\s+folder|"       # "the pictures" are pictures
                          r"(?:(?<=\bin )|(?<=\bto )|(?<=\bfrom ))my\s+(?P<n1>downloads|documents|desktop|pictures|music|videos)(?!\s+(?:folder|file|app|window)))\b", re.I)


def local_paths(text: Any) -> List[str]:
    """Every absolute path of this PC in *text*, as written, without the punctuation that ends a sentence."""
    out = []
    for m in _PATH_RE.finditer(str(text or "")):
        path = (m.group("q") or m.group("q1") or m.group("p") or "").strip().rstrip(".,;:!?)")
        if len(path) > 3 and path not in out:
            out.append(path)
    return out


def _flat(text: Any) -> str:
    return re.sub(r"[\\/]+", "/", str(text)).lower()


# --------------------------------------------------------------------------- the rule for every route
_NOT_FROM_HERE = ("llm.knowledge_synthesis", "research.")        # the model's memory, and the web


def untouched(workflow: Optional[Dict[str, Any]], goal: str) -> List[str]:
    """The paths he named that *workflow* does not touch ([] = it touches them all, or he named none)."""
    paths = local_paths(goal)
    if not paths or not workflow:
        return []
    if str(workflow.get("workflow") or "").startswith(_NOT_FROM_HERE):
        return paths
    carried = _flat(json.dumps([workflow.get("steps"), {k: v for k, v in (workflow.get("inputs") or {}).items() if k != "goal"}], ensure_ascii=False, default=str))
    return [p for p in paths if _flat(p).rstrip("/") not in carried]


# --------------------------------------------------------------------------- nothing of his disk in an address
def _stays_here(host: str) -> bool:
    if not host or host == "localhost" or "." not in host or host.endswith((".local", ".lan", ".internal", ".home.arpa")):
        return True                                    # a container or a machine of the house
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def strip_paths(text: Any) -> str:
    out = str(text or "")
    for p in local_paths(out):
        out = out.replace(p, " ")
    return re.sub(r"\s+", " ", re.sub(r"[\"“'][\s]*[\"”']", " ", out)).strip()


def without_local_paths(url: Any) -> str:
    """A web address without any path of this PC in its query. Addresses inside the house, and all others, as they were."""
    text = str(url or "")
    try:
        parts = urlsplit(text)
        if parts.scheme.lower() not in ("http", "https") or not parts.query or _stays_here((parts.hostname or "").lower()) or not local_paths(unquote_plus(parts.query).replace("=", " ")):
            return text
    except ValueError:
        return text
    return urlunsplit(parts._replace(query=urlencode([(k, strip_paths(v)) for k, v in parse_qsl(parts.query, keep_blank_values=True)], quote_via=quote)))


def private_args(args: Any) -> Any:
    """A tool call's arguments with `without_local_paths` over its address: the net under every lane that builds one."""
    if isinstance(args, dict) and isinstance(args.get("url"), str):
        url = without_local_paths(args["url"])
        return args if url == args["url"] else {**args, "url": url}
    return args


# ============================================================================================ the requests
_KINDS: Dict[str, Tuple[str, ...]] = {
    "pdf": ("pdf",), "word": ("docx", "doc"), "excel": ("xlsx", "xls", "xlsm"), "spreadsheet": ("xlsx", "xls", "xlsm", "csv"), "csv": ("csv",),
    "powerpoint": ("pptx", "ppt"), "presentation": ("pptx", "ppt"), "text": ("txt",), "txt": ("txt",), "zip": ("zip",),
    "image": ("jpg", "jpeg", "png", "gif", "webp", "heic", "bmp", "tif", "tiff"), "video": ("mp4", "mov", "mkv", "avi", "webm", "m4v"),
    "song": ("mp3", "m4a", "flac", "wav", "ogg", "aac"), "log": ("log",)}
_KINDS.update({"picture": _KINDS["image"], "photo": _KINDS["image"], "music": _KINDS["song"], "audio": _KINDS["song"]})
_KIND = (r"(?P<kind>(?:(?:" + "|".join(_KINDS) + r")(?:\s+(?:files?|documents?|docs?))?|(?:" + "|".join(_KINDS) + r")s|\.[a-z0-9]{1,8}(?:\s+files?)?|"
         r"(?!(?:the|all|every)\b)[a-z0-9]{2,5}\s+files?|files?))")
_ALL = r"(?:(?:all|every|each)\s+)?(?:of\s+)?(?:(?:the|my|single|one\s+of\s+the)\s+)*"
_IN = r"\s+(?:(?:that|which)\s+(?:are|is)\s+)?(?:in|inside|from|within|under|of)\s+"
_D = r"(?:the\s+|my\s+)?(?:(?:folder|directory)\s+)?@(?P<{0}>\d)(?:\s+(?:folder|directory))?"
_F = r"(?:the\s+)?(?:(?:new\s+)?(?:text\s+|csv\s+|excel\s+)?(?:file|spreadsheet|workbook)\s+)?(?:(?:called|named|at)\s+)?@(?P<{0}>\d)"
_V = r"(?:\"(?P<{0}q>[^\"]+)\"|'(?P<{0}s>[^']+)'|(?P<{0}>[^\s\"',]+))"
_NEW = r"(?:a\s+|the\s+)?(?:new\s+)?(?:sub\s*-?)?folder\s+(?:in\s+(?:it|there)\s+)?(?:called|named)\s+" + _V.format("n") + r"(?:\s+(?:in\s+(?:it|there)|inside\s+it))?"
_REST_STAYS = (r"(?:\s*,?\s*(?:and|but)?\s*(?:leave|leaving|keep|keeping)\s+(?:all\s+)?(?:of\s+)?(?:the\s+)?(?:other|others|rest|everything\s+else)(?:\s+(?:files?|of\s+(?:the|them)(?:\s+files?)?))?"
               r"(?:\s+(?:where\s+(?:they\s+are|it\s+is)|as\s+(?:they\s+are|it\s+is)|alone|there|in\s+place|untouched))?)?")
_NAME = r"(?:the\s+)?(?:file\s*)?names?"

_MOVE_RE = re.compile(r"^(?:move|put)\s+" + _ALL + _KIND + _IN + _D.format("a") + r"\s+(?:in)?to\s+(?:" + _D.format("b") + "|" + _NEW + ")" + _REST_STAYS + "$", re.I)
_RENAME_RE = re.compile(r"^rename\s+" + _ALL + _KIND + _IN + _D.format("a") + r"\s*,?\s*(?:so|such)\s+(?:that\s+)?(?:its|their|the|each|every|all)\s+(?:of\s+their\s+)?(?:file\s*)?names?\s+(?:all\s+)?"
                        r"(?P<at>starts?|begins?|ends?)\s+(?:with|in)\s+" + _V.format("v") + _REST_STAYS + "$", re.I)
_AFFIX_RE = re.compile(r"^(?:add|put)\s+" + _V.format("v") + r"\s+(?:to|at|in|on)\s+(?:the\s+)?(?P<at>front|start|beginning|end)\s+of\s+(?:" + _NAME + r"\s+of\s+)?" + _ALL + _KIND + r"(?:'?s?'?\s+names?)?"
                       + _IN + _D.format("a") + _REST_STAYS + "$", re.I)
_RESWAP_RE = re.compile(r"^(?:replace|change)\s+" + _V.format("v") + r"\s+(?:with|to|by)\s+" + _V.format("w") + r"\s+in\s+" + _NAME + r"\s+of\s+" + _ALL + _KIND + _IN + _D.format("a") + _REST_STAYS + "$", re.I)
_JOIN_RE = re.compile(r"^(?:put|combine|merge|join|append)\s+(?:together\s+)?(?:the\s+)?(?:(?:contents?|text)\s+of\s+)?(?:the\s+)?(?:text\s+)?(?:files\s+)?(?P<srcs>@\d(?:(?:\s*,\s*and\s+|\s*,\s*|\s+and\s+|\s+with\s+)@\d)+)"
                      r"\s*(?:together)?\s*(?:,?\s*in\s+(?:that|this)\s+order\s*,?)?\s*(?:together)?\s*,?\s*(?:in|into|to|as)\s+(?:(?:one|a\s+single)\s+(?:text\s+)?file\s*,?\s*(?:called\s+|named\s+|at\s+)?)?(?:a\s+)?"
                      + _F.format("b") + r"(?:\s*,?\s*in\s+(?:that|this)\s+order)?$", re.I)
_TEXT_SWAP_RES = (re.compile(r"^in\s+" + _F.format("a") + r"\s*,?\s*(?:please\s+)?(?:change|replace|swap)\s+(?:every|all|each)?\s*(?:(?:the\s+)?(?:words?|occurrences?\s+of|instances?\s+of|mentions?\s+of)\s+)?"
                             + _V.format("v") + r"\s+(?:to|with|by|for|into)\s+" + _V.format("w") + r"(?:\s+everywhere)?$", re.I),
                  re.compile(r"^(?:change|replace|swap)\s+(?:every|all|each)?\s*(?:(?:the\s+)?(?:words?|occurrences?\s+of|instances?\s+of|mentions?\s+of)\s+)?" + _V.format("v") + r"\s+(?:to|with|by|for|into)\s+" + _V.format("w")
                             + r"\s+(?:everywhere\s+)?in\s+" + _F.format("a") + r"(?:\s+everywhere)?$", re.I))
_ZIP_RE = re.compile(r"^(?:zip|compress)\s+(?:up\s+)?" + _D.format("a") + r"\s*(?:in)?(?:to|as)\s+(?:a\s+)?(?:zip\s+)?(?:(?:file|archive)\s+)?(?:(?:called|named|at)\s+)?@(?P<b>\d)$", re.I)
_MOST_RE = re.compile(r"^(?:what(?:'s|\s+is|\s+are)?|which(?:\s+is|\s+are)?|show\s+me|find(?:\s+me)?|tell\s+me|list|give\s+me|name)\s+(?:the\s+)?(?:(?P<n>\d{1,3}|two|three|four|five|six|seven|eight|nine|ten)\s+)?"
                      r"(?P<how>largest|biggest|smallest|newest|latest|most\s+recent|oldest)\s+(?:(?P<n2>\d{1,3}|two|three|five|ten)\s+)?" + _KIND + _IN + _D.format("a") + r"(?:\s*,?\s*and\s+(?:how\s+(?:big|large|old)\s+(?:is\s+it|it\s+is|are\s+they|they\s+are)|(?:its|their)\s+(?:sizes?|dates?)))?$", re.I)
_CONVERT_RE = re.compile(r"^(?:turn|convert|export|save|change|make|open)\s+" + _F.format("a") + r"\s*(?:,?\s*and\s+save\s+it\s+)?(?:in)?(?:to|as)\s+(?:an?\s+)?(?P<kind>excel(?:\s+(?:file|spreadsheet|workbook))?|spreadsheet|xlsx(?:\s+file)?|csv(?:\s+file)?)?\s*"
                         r"(?:,?\s*(?:called|named|at|in|to|as)?\s*@(?P<b>\d))?$", re.I)
_LEAD_RE = re.compile(r"^\s*(?:(?:hey|ok(?:ay)?|openfist|please|can you|could you|would you|will you|i(?:'d| would) like you to|i (?:want|need) you to|go ahead and|just)\b[,:]?\s+)*", re.I)
_BAD_NAME_RE = re.compile(r"[\\/:*?\"<>|\x00-\x1f]")
_COUNTS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_TEXT_EXTS = ("txt", "md", "log", "text")


def _masked(goal: str) -> Tuple[str, List[str]]:
    """His words with each place as "@n", and the places: a path, or the name of one of his own folders."""
    places: List[str] = []

    def place(value: str, tail: str = "") -> str:
        if value not in places:
            places.append(value)
        return f"@{places.index(value)}{tail}"

    def path(m: "re.Match[str]") -> str:
        if m.group("p") is None:
            return place((m.group("q") or m.group("q1")).strip())
        bare = m.group("p").rstrip(".,;:!?)")
        return place(bare, m.group("p")[len(bare):])
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    text = _PATH_RE.sub(path, text[_LEAD_RE.match(text).end():])
    text = _STANDARD_RE.sub(lambda m: place((m.group("n") or m.group("n1")).lower()), text)
    return text.strip(" ?.!"), places


def _ext(path: str) -> str:
    m = re.search(r"\.([A-Za-z0-9]{1,8})$", str(path))
    return m.group(1).lower() if m else ""


def _exts(kind: str) -> Tuple[str, ...]:
    """() = every file."""
    k = re.sub(r"\s+(?:files?|documents?|docs?)$", "", kind.lower().strip())
    if k in ("file", "files"):
        return ()
    k = k.lstrip(".")
    return _KINDS.get(k) or _KINDS.get(k.removesuffix("s")) or (k,)


def _value(m: "re.Match[str]", key: str) -> str:
    return m.group(key + "q") or m.group(key + "s") or m.group(key) or ""


def parse(goal: Any) -> Optional[Dict[str, Any]]:
    """The whole request as one of the works above, or None."""
    if len(str(goal or "")) > 900 or re.search(r"https?://|\bwww\.", str(goal or ""), re.I):
        return None
    t, places = _masked(str(goal or ""))
    if not places or len(places) > 9:
        return None

    def at(m: "re.Match[str]", key: str) -> str:
        return places[int(m.group(key))]
    m = _MOVE_RE.match(t)
    if m:
        name = "" if m.group("b") else _value(m, "n")
        if name and _BAD_NAME_RE.search(name):
            return None
        return {"op": "move", "folder": at(m, "a"), "exts": _exts(m.group("kind")), **({"to": at(m, "b")} if m.group("b") else {"sub": name})}
    for rx in (_RENAME_RE, _AFFIX_RE, _RESWAP_RE):
        m = rx.match(t)
        if m:
            v, w = _value(m, "v"), (_value(m, "w") if rx is _RESWAP_RE else "")
            if not v or _BAD_NAME_RE.search(v + w):
                return None
            how = "swap" if rx is _RESWAP_RE else "suffix" if m.group("at").lower().startswith("end") else "prefix"
            return {"op": "rename", "folder": at(m, "a"), "exts": _exts(m.group("kind")), "how": how, "text": v, "with": w}
    m = _JOIN_RE.match(t)
    if m:
        sources = [places[int(i)] for i in re.findall(r"@(\d)", m.group("srcs"))]
        if at(m, "b") in sources or any(_ext(p) not in _TEXT_EXTS for p in [*sources, at(m, "b")]):
            return None
        return {"op": "join", "sources": sources, "to": at(m, "b")}
    for rx in _TEXT_SWAP_RES:
        m = rx.match(t)
        if m and _ext(at(m, "a")) in _TEXT_EXTS:
            return {"op": "replace", "path": at(m, "a"), "text": _value(m, "v"), "with": _value(m, "w")}
    m = _ZIP_RE.match(t)
    if m and _ext(at(m, "b")) == "zip" and not _ext(at(m, "a")):
        return {"op": "zip", "folder": at(m, "a"), "to": at(m, "b")}
    m = _MOST_RE.match(t)
    if m:
        n = (m.group("n") or m.group("n2") or "").lower()
        return {"op": "most", "folder": at(m, "a"), "exts": _exts(m.group("kind")), "how": re.sub(r"\s+", " ", m.group("how").lower()),
                "n": _COUNTS.get(n) or int(n or (5 if m.group("kind").lower().endswith("s") else 1))}
    m = _CONVERT_RE.match(t)
    if m and (m.group("kind") or m.group("b")):
        src, dst = at(m, "a"), at(m, "b") if m.group("b") else ""
        want = "csv" if (m.group("kind") or "").lower().startswith("csv") else "xlsx" if m.group("kind") else _ext(dst)
        dst = dst or re.sub(r"\.[A-Za-z0-9]+$", "." + want, src)
        if (_ext(src), want) in (("csv", "xlsx"), ("tsv", "xlsx"), ("xlsx", "csv")) and _ext(dst) == want:
            return {"op": "convert", "path": src, "to": dst}
        return None
    if len(places) == 1 and table_ask.names_a_table(places[0]) and table_ask.is_question(t.replace("@0", "@")):
        return {"op": "ask", "path": places[0], "words": re.sub(r"\s+", " ", t.replace("@0", table_ask.HERE))}
    return None


_NEEDS = {"move": {"folder_scan", "file_move"}, "rename": {"folder_scan", "file_move"}, "join": {"file_read", "file_create"}, "replace": {"file_read", "file_update"},
          "zip": {"run_script"}, "most": {"folder_scan"}, "convert": {"file_read", "office_read", "office_write", "file_create"}, "ask": {"file_read", "office_read"}}


def compile_goal(goal: str, host_tools_set: Any, platform: str = "") -> Optional[Dict[str, Any]]:
    ask = parse(goal)
    tools = {str(x).lower() for x in host_tools_set or ()}
    if ask is None or not _NEEDS[ask["op"]] <= tools:
        return None
    ask = {**ask, "platform": str(platform or "").lower()}
    return {"workflow": WORKFLOW, "evidence": "captured", "inputs": ask, "steps": [{"tool": STEP, "args": ask}]}


# ============================================================================================ the work
def _inner(reply: Any) -> Dict[str, Any]:
    r = reply if isinstance(reply, dict) else {}
    for _ in range(4):
        if not isinstance(r.get("result"), dict):
            break
        r = r["result"]
    return r


async def _call(ports: Any, tool: str, args: Dict[str, Any], seconds: int = 120) -> Dict[str, Any]:
    """The tool's own answer with "ok", and "why" when it was refused: never an exception."""
    if tool == "run_script":                           # the host ends a script after 30 s unless told how long it may take (300 at most)
        args = {"timeout": min(seconds, 300), **args}
    try:
        reply = await ports.execute_tool(tool=tool, args=args, timeout_seconds=seconds)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "why": str(exc)[:300]}
    inner = _inner(reply)
    if isinstance(reply, dict) and reply.get("ok", True) and inner.get("ok", True) and inner:
        return {**inner, "ok": True}
    why = inner.get("detail") or inner.get("error") or (reply or {}).get("error") or "it gave no reason"
    return {"ok": False, "why": (why if isinstance(why, str) else json.dumps(why))[:300]}


def _out(ok: bool, summary: str, **public: Any) -> Dict[str, Any]:
    return {"key": "own_files", "ok": ok, "result": public, "public": public, "summary": summary}


def _join(folder: str, name: str) -> str:
    sep = "\\" if "\\" in folder or re.match(r"[A-Za-z]:", folder) else "/"
    return folder.rstrip("\\/") + sep + name


def _leaf(path: str) -> str:
    return re.split(r"[\\/]", path)[-1]


def _names(names: List[str], most: int = 20) -> str:
    return "\n".join(f"- {n}" for n in names[:most]) + (f"\n- … and {len(names) - most} more" if len(names) > most else "")


def _s(n: int, word: str = "file") -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


async def _files(ports: Any, folder: str, exts: Any) -> Tuple[Optional[str], List[Dict[str, Any]], List[Dict[str, Any]], str]:
    """(the folder as the host has it, its files of that kind, everything in it, why not)."""
    got = await _call(ports, "folder_scan", {"folder": folder}, 60)
    if not got["ok"]:
        return None, [], [], got["why"]
    if got.get("truncated"):
        return None, [], [], "it holds more files than I can list at once, so I would miss some"
    entries = [e for e in got.get("entries") or [] if isinstance(e, dict)]
    return str(got.get("folder") or folder), [e for e in entries if not e.get("is_dir") and (not exts or str(e.get("ext") or "").lower() in exts)], entries, ""


async def _moved(ports: Any, moves: List[Tuple[str, str]]) -> Tuple[List[str], str]:
    """Each move by the host, which writes over nothing and says both halves; stops at the first that fails."""
    done: List[str] = []
    for src, dst in moves:
        got = await _call(ports, "file_move", {"src": src, "dst": dst}, 60)
        if not got["ok"] or got.get("dst_exists") is False or got.get("src_gone") is False:
            return done, f"{_leaf(src)}: {got.get('why') or 'it is not where it was moved to'}"
        done.append(dst)
    return done, ""


async def _move(ask: Dict[str, Any], ports: Any) -> Dict[str, Any]:
    folder, files, entries, why = await _files(ports, ask["folder"], ask["exts"])
    if folder is None:
        return _out(False, f"I couldn't read {ask['folder']}: {why}.")
    kind = "/".join("." + e for e in ask["exts"]) + " " if ask["exts"] else ""
    to = ask.get("to") or _join(folder, ask["sub"])
    if _flat(to).rstrip("/") == _flat(folder).rstrip("/"):
        return _out(True, f"Those files are already in {folder}.", moved=0)
    if not files:
        return _out(True, f"There are no {kind}files in {folder}, so nothing was moved.", moved=0)
    if len(files) > MAX_FILES:
        return _out(True, f"There are {len(files)} {kind}files in {folder}; I move at most {MAX_FILES} at a time, so nothing was moved.", moved=0)
    there = await _call(ports, "folder_scan", {"folder": to}, 60)
    taken = {str(e.get("name")).lower() for e in there.get("entries") or []} if there["ok"] else set()
    clash = [e["name"] for e in files if e["name"].lower() in taken]
    if clash:
        return _out(True, f"Nothing was moved: {to} already has {_s(len(clash))} of the same name, and I write over nothing:\n\n{_names(clash)}", moved=0, clash=len(clash))
    done, failed = await _moved(ports, [(e["path"], _join(to, e["name"])) for e in files])
    if failed and not done:
        return _out(False, f"I couldn't move them: {failed}", moved=0)
    left = len([e for e in entries if not e.get("is_dir")]) - len(done)
    said = f"Moved {_s(len(done))} from {folder} to {to}:\n\n{_names([_leaf(d) for d in done])}"
    said += f"\n\nThen it stopped at {failed}. The rest were not moved." if failed else f"\n\n{_s(left, 'other file')} stayed where {'it was' if left == 1 else 'they were'}." if left else ""
    return _out(True, said, moved=len(done), stopped=failed)


def new_name(name: str, ask: Dict[str, Any]) -> str:
    stem, dot, ext = name.rpartition(".")
    stem, tail = (stem, dot + ext) if stem else (name, "")
    text = ask["text"]
    if ask["how"] == "prefix":
        return name if name.lower().startswith(text.lower()) else text + name
    if ask["how"] == "suffix":
        return name if stem.lower().endswith(text.lower()) else stem + text + tail
    return stem.replace(text, ask["with"]) + tail


async def _rename(ask: Dict[str, Any], ports: Any) -> Dict[str, Any]:
    folder, files, entries, why = await _files(ports, ask["folder"], ask["exts"])
    if folder is None:
        return _out(False, f"I couldn't read {ask['folder']}: {why}.")
    plan = [(e["name"], new_name(e["name"], ask)) for e in files]
    plan = [(a, b) for a, b in plan if a != b]
    if not plan:
        return _out(True, f"Nothing to rename in {folder}: " + ("every one of its files already has that name." if files else "it has no such files."), renamed=0)
    if len(plan) > MAX_FILES:
        return _out(True, f"That is {len(plan)} files; I rename at most {MAX_FILES} at a time, so nothing was renamed.", renamed=0)
    names = [b.lower() for _, b in plan]
    taken = {str(e.get("name")).lower() for e in entries}
    clash = [f"{a} -> {b}" for a, b in plan if b.lower() in taken or names.count(b.lower()) > 1 or not b.strip(" .") or b.startswith(".") and not a.startswith(".")]
    if clash:
        return _out(True, f"Nothing was renamed: {_s(len(clash))} would get a name that is taken or no name:\n\n{_names(clash)}", renamed=0, clash=len(clash))
    done, failed = await _moved(ports, [(_join(folder, a), _join(folder, b)) for a, b in plan])
    if failed and not done:
        return _out(False, f"I couldn't rename them: {failed}", renamed=0)
    return _out(True, f"Renamed {_s(len(done))} in {folder}:\n\n" + _names([f"{a} -> {b}" for a, b in plan[:len(done)]])
                + (f"\n\nThen it stopped at {failed}. The rest keep their names." if failed else ""), renamed=len(done), stopped=failed)


async def _joined(ask: Dict[str, Any], ports: Any) -> Dict[str, Any]:
    parts = []
    for p in ask["sources"]:
        got = await _call(ports, "file_read", {"path": p})
        if not got["ok"]:
            return _out(False, f"I couldn't read {p}: {got['why']}. Nothing was written.")
        parts.append(str(got.get("content") or ""))
    text = "".join(p if p.endswith("\n") or i == len(parts) - 1 or not p else p + "\n" for i, p in enumerate(parts))
    made = await _call(ports, "file_create", {"path": ask["to"], "content": text})
    if not made["ok"]:
        return _out("already exists" in made["why"], f"I didn't write {ask['to']}: {made['why'].split(';')[0]}. The files are as they were.")
    back = await _call(ports, "file_read", {"path": ask["to"]})
    if not back["ok"] or str(back.get("content") or "") != text:
        return _out(False, f"I wrote {ask['to']}, but it does not read back as the files put together.")
    return _out(True, f"Put {_s(len(parts))} together in {ask['to']} ({len(text):,} characters), in this order:\n\n{_names(ask['sources'])}", path=ask["to"], files=len(parts))


async def _replace(ask: Dict[str, Any], ports: Any) -> Dict[str, Any]:
    got = await _call(ports, "file_read", {"path": ask["path"]})
    if not got["ok"]:
        return _out(False, f"I couldn't read {ask['path']}: {got['why']}.")
    before, old, new = str(got.get("content") or ""), ask["text"], ask["with"]
    rx = re.compile((r"(?<!\w)" if re.match(r"\w", old) else "") + re.escape(old) + (r"(?!\w)" if re.search(r"\w$", old) else ""))
    after, n = rx.subn(lambda _m: new, before)
    other = len(re.findall(rx.pattern, before, re.I)) - n
    note = f" {_s(other, 'place')} with other capitals {'was' if other == 1 else 'were'} left alone." if other > 0 else ""
    if not n:
        return _out(True, f"\"{old}\" is not in {ask['path']}, so nothing was changed.{note}", changed=0)
    wrote = await _call(ports, "file_update", {"path": ask["path"], "content": after, "mode": "replace"})
    if not wrote["ok"]:
        return _out(False, f"I couldn't change {ask['path']}: {wrote['why']}.")
    back = await _call(ports, "file_read", {"path": ask["path"]})
    if not back["ok"] or str(back.get("content") or "") != after:
        return _out(False, f"I changed {ask['path']}, but it does not read back as it should.")
    lines = [ln.strip() for ln in after.splitlines() if new and new in ln][:5]
    return _out(True, f"Changed \"{old}\" to \"{new}\" in {_s(n, 'place')} in {ask['path']}.{note}" + ("\n\n```\n" + "\n".join(lines) + "\n```" if lines else ""), changed=n, path=ask["path"])


def zip_script(folder: str, to: str, windows: bool) -> str:
    """Make the archive only where there is none, then count what is in it against what is in the folder."""
    if windows:
        a, b = folder.rstrip("\\/").replace("'", "''"), to.replace("'", "''")
        return (f"$ErrorActionPreference='Stop'; $s='{a}'; $d='{b}'; if (-not (Test-Path -LiteralPath $s -PathType Container)) {{ 'no folder'; exit 0 }}; "
                "if (Test-Path -LiteralPath $d) { 'already there'; exit 0 }; Add-Type -AssemblyName System.IO.Compression.FileSystem; "
                "[IO.Compression.ZipFile]::CreateFromDirectory($s, $d, [IO.Compression.CompressionLevel]::Optimal, $true); "
                "$z=[IO.Compression.ZipFile]::OpenRead($d); $n=@($z.Entries | Where-Object { $_.Name }).Count; $z.Dispose(); "
                "$f=@(Get-ChildItem -LiteralPath $s -Recurse -File -Force).Count; \"zipped $n of $f, $((Get-Item -LiteralPath $d).Length) bytes\"")
    a, b = ("'" + x.replace("'", "'\\''") + "'" for x in (folder.rstrip("/"), to))
    return (f"s={a}; d={b}; [ -d \"$s\" ] || {{ echo 'no folder'; exit 0; }}; [ -e \"$d\" ] && {{ echo 'already there'; exit 0; }}; "
            "(cd \"$(dirname \"$s\")\" && zip -qr \"$d\" \"$(basename \"$s\")\") && "
            "echo \"zipped $(unzip -Z1 \"$d\" | grep -vc '/$') of $(find \"$s\" -type f | wc -l | tr -d ' '), $(wc -c < \"$d\" | tr -d ' ') bytes\"")


async def _zip(ask: Dict[str, Any], ports: Any) -> Dict[str, Any]:
    if (_flat(ask["to"]) + "/").startswith(_flat(ask["folder"]).rstrip("/") + "/"):
        return _out(True, f"Nothing was made: {ask['to']} is inside the folder it would hold. Name a place outside it.")
    windows = ask.get("platform", "").startswith("win") or bool(re.match(r"[A-Za-z]:", ask["folder"]))
    got = await _call(ports, "run_script", {"script": zip_script(ask["folder"], ask["to"], windows), "language": "powershell" if windows else "bash"}, 600)
    said = str(got.get("stdout") or "").strip()
    if "already there" in said:
        return _out(True, f"Nothing was made: {ask['to']} is already there, and I write over nothing.")
    if "no folder" in said:
        return _out(True, f"There is no folder {ask['folder']}.")
    m = re.search(r"zipped (\d+) of (\d+), (\d+) bytes", said)
    if not m or m.group(1) != m.group(2):
        return _out(False, f"I couldn't zip {ask['folder']}: " + (f"only {m.group(1)} of its {m.group(2)} files are in it" if m else str(got.get("stderr") or got.get("why") or said or "no answer")[:300]) + ".")
    return _out(True, f"Zipped {ask['folder']} into {ask['to']}: {_s(int(m.group(1)))}, {_size(int(m.group(3)))}. The folder is as it was.", path=ask["to"], files=int(m.group(1)))


def _size(n: int) -> str:
    for unit, size in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= size:
            return f"{n / size:,.1f} {unit}"
    return f"{n} bytes"


async def _most(ask: Dict[str, Any], ports: Any) -> Dict[str, Any]:
    folder, files, entries, why = await _files(ports, ask["folder"], ask["exts"])
    if folder is None:
        return _out(False, f"I couldn't read {ask['folder']}: {why}.")
    if not files:
        return _out(True, f"There are no such files in {folder}.", files=0)
    by_size = ask["how"] in ("largest", "biggest", "smallest")
    files.sort(key=lambda e: (int(e.get("size") or 0) if by_size else str(e.get("mtime") or "")), reverse=ask["how"] not in ("smallest", "oldest"))
    top = files[:max(1, min(ask["n"], 50))]
    said = [f"{'' if len(top) == 1 else '- '}**{e['name']}**: {_size(int(e.get('size') or 0))}, changed {str(e.get('mtime') or '')[:16].replace('T', ' ')} UTC" for e in top]
    folders = sum(1 for e in entries if e.get("is_dir"))
    head = f"The {ask['how']} of {_s(len(files))} in {folder}" if len(top) == 1 else f"The {len(top)} {ask['how']} of {_s(len(files))} in {folder}"
    return _out(True, head + (": " if len(top) == 1 else ":\n\n") + "\n".join(said) + (f"\n\n(Not looked into: its {_s(folders, 'folder')}.)" if folders else ""), files=len(files), top=[e["name"] for e in top])


async def _tables(path: str, ports: Any) -> Tuple[List[table_ask.Table], List[Tuple[str, List[List[str]]]], str]:
    """(the tables, their raw lines by sheet, why not)."""
    if _ext(path) == "xlsx":
        got = await _call(ports, "office_read", {"path": path})
        if not got["ok"]:
            return [], [], got["why"]
        if got.get("truncated"):
            return [], [], "it is too big to work through here"
        sheets = table_ask.sheets_of(str(got.get("text") or ""))
        tables = []
        for name, lines in sheets:
            t = table_ask.table_of(lines, table_ask.cell_number, name)
            if t and not table_ask.agrees(t, [c for c in got.get("columns") or [] if c.get("sheet") == name]):
                return [], [], "its rows did not read back as the numbers in its cells"
            tables += [t] if t else []
        return tables, sheets, ""
    got = await _call(ports, "file_read", {"path": path})
    if not got["ok"]:
        return [], [], got["why"]
    lines = table_ask.csv_lines(str(got.get("content") or ""))
    t = table_ask.table_of(lines, table_ask.money)
    return ([t] if t else []), [("Sheet1", lines)], ""


async def _ask(ask: Dict[str, Any], ports: Any) -> Dict[str, Any]:
    tables, _sheets, why = await _tables(ask["path"], ports)
    if why:
        return _out(False, f"I couldn't work that out from {ask['path']}: {why}.")
    table = table_ask.pick(tables, ask["words"])
    if table is None:
        return _out(False, f"I couldn't tell which table of {ask['path']} is meant." if tables else f"{ask['path']} holds no table with column names.")
    try:
        query = await asyncio.wait_for(table_ask.ask_model(table, ask["words"], ports.chat_json), timeout=MODEL_TIMEOUT)
    except asyncio.TimeoutError:
        return _out(False, "The model didn't finish reading the question in 10 minutes. Ask again in a minute.")
    if query is None:
        return _out(False, f"I couldn't turn that into a question about the columns of {ask['path']}: {', '.join(table.headers[:20])}.")
    return _out(True, table_ask.answer(table, query), read=ask["path"], rows=len(table.rows), query={k: query.get(k) for k in ("figure", "column", "where", "group_by")})


def _typed(cell: str) -> Any:
    """A number as a number; a date, a code with leading zeros or a long digit string stays the text it is."""
    t = cell.strip()
    if not re.fullmatch(r"-?(?:0|[1-9]\d{0,14})(?:\.\d{1,10})?", t):
        return cell
    return float(t) if "." in t else int(t)


async def _convert(ask: Dict[str, Any], ports: Any) -> Dict[str, Any]:
    _t, sheets, why = await _tables(ask["path"], ports)
    lines = [ln for ln in (sheets[0][1] if sheets else []) if any(c.strip() for c in ln)]
    if why or not lines:
        return _out(False, f"I couldn't read {ask['path']}: {why or 'it is empty'}.")
    if _ext(ask["to"]) == "xlsx":
        if any(c.lstrip().startswith("=") for ln in lines for c in ln):
            return _out(False, "Some of its cells start with \"=\", which a spreadsheet would run as a formula.")
        made = await _call(ports, "office_write", {"path": ask["to"], "sheets": [{"name": "Sheet1", "rows": [[_typed(c) for c in ln] for ln in lines]}]})
    else:
        text = io.StringIO()
        csv.writer(text, lineterminator="\n").writerows(lines)
        made = await _call(ports, "file_create", {"path": ask["to"], "content": text.getvalue()})
    if not made["ok"]:
        return _out("already exists" in made["why"], f"I didn't make {ask['to']}: {made['why'].split(';')[0]}.")
    _b, back, why = await _tables(ask["to"], ports)
    again = [ln for ln in (back[0][1] if back else []) if any(c.strip() for c in ln)]

    def cells(rows: List[List[str]]) -> List[List[str]]:
        return [[str(_typed(c)).strip() for c in ("\t".join(r).rstrip("\t").split("\t"))] for r in rows]
    if why or cells(again) != cells(lines):
        return _out(False, f"I made {ask['to']}, but it does not read back the same as {ask['path']}{': ' + why if why else ''}.")
    more = f" Only its first sheet, {sheets[0][0]}: a CSV holds one ({len(sheets)} in the workbook)." if len(sheets) > 1 else ""
    return _out(True, f"Made {ask['to']} from {ask['path']}: {_s(len(lines), 'row')}, the header among them, read back the same.{more} The original is as it was.", path=ask["to"], rows=len(lines))


_DO: Dict[str, Callable[..., Any]] = {"move": _move, "rename": _rename, "join": _joined, "replace": _replace, "zip": _zip, "most": _most, "convert": _convert, "ask": _ask}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    ask = dict(raw_step.get("args") or {})
    return await _DO[ask["op"]](ask, ports)
