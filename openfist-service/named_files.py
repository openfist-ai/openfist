"""named_files.py -- 10bg CAP4 N3: a file told by its name and not its path, found on his disk and then worked on.

On 2026-12-23 "when does the lease in <name>.docx end?" was answered "I do not have access to that document" after 52 s, a
rename cost the planner 23 model calls and was not done, and a copy ran out of time (runs 1906-1910): everything of N1 and N2
wanted a full path. Here the name is looked up in his own folders first and everywhere readable after that, put into the
request as its path, and the request read again by `own_files` and `own_docs`; one file renamed, copied or moved is read here.

A question may take the newest of several files with that name, and says which it took. A change never does: it asks. A name
that is nowhere is said, never handed on to a planner that goes looking by typing.

Nothing here imports openfist_main; host calls go through the ports every delegated step is given."""
from __future__ import annotations

import asyncio
import re
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

import local_files
import own_docs as D
import own_files as F
import own_media as V
import own_sheets as S
import own_sound as A
import sqlite_conn

WORKFLOW, STEP = "files.named", "__named_files__"
NEAR = list(local_files.NEAR_ROOTS)

_EXT = (r"(?:txt|md|log|csv|tsv|xlsx|xlsm|xls|docx|doc|rtf|odt|ods|pdf|pptx|ppt|json|xml|ini|jpe?g|png|gif|webp|heic|bmp|tiff?|mp3|m4a|wav|flac|ogg|"
        r"mp4|mov|mkv|avi|webm|zip|7z|rar|epub|html?)")
_PLACE = r"(?:\s*,?\s+(?:(?:that|which)\s+is\s+)?(?:in|from|inside|on)\s+(?:my|the)\s+(?P<{0}>documents|downloads|desktop|pictures|videos|music)(?:\s+folder)?(?!\s+(?:app|file)))?"
_NAME_RE = re.compile(r"[\"“'](?P<q>[^\"”“'\\/:*?<>|\n]{1,120}\." + _EXT + r")[\"”'](?!\w)" + _PLACE.format("r1") + r"|"
                      r"(?<![\w\\/:.@~-])(?P<w>\w[\w.()&+-]*\." + _EXT + r")(?![\w\\/@-])(?!\.\w)" + _PLACE.format("r2"), re.I)
# "the boat costs spreadsheet": a kind of file and words of its name
_KIND_EXTS = {"spreadsheet": ["xlsx", "xlsm", "csv"], "workbook": ["xlsx", "xlsm"], "excel file": ["xlsx", "xlsm"], "csv": ["csv"], "csv file": ["csv"], "pdf": ["pdf"],
              "pdf file": ["pdf"], "word document": ["docx"], "word file": ["docx"], "text file": ["txt", "md"], "powerpoint": ["pptx"], **{k: ["mp4", "mov", "mkv", "avi", "webm", "m4v"] for k in ("video", "video file")}, **{k: ["mp3", "m4a", "wav", "flac", "ogg"] for k in ("recording", "song", "audio file", "voice memo")}, **{k: ["jpg", "jpeg", "png", "webp"] for k in ("photo", "picture", "image")}}
_KINDED_RE = re.compile(r"\b(?:the|my)\s+(?P<w>[\w'&-]+(?:\s+[\w'&-]+){0,4}?)\s+(?P<k>" + "|".join(sorted(_KIND_EXTS, key=len, reverse=True)) + r")\b(?!\s*(?:called|named|@|[\"“']))"
                        + _PLACE.format("r1"), re.I)
_NO_NAME = set("open current active attached uploaded this that latest last newest new first second same other others whole entire above following excel word old previous next best "
               "whichever right wrong own a an the my of in on for and or to is are was does do did has have can which what with from it its be by as at".split())
_THERE = "C:\\_named_\\"

_FILE = r"(?:the\s+|my\s+)?(?:(?:\w+\s+)?(?:file|document|spreadsheet|picture|photo)\s+)?(?:(?:called|named)\s+)?@(?P<a>\d)"
_DIR = r"(?:the\s+|my\s+)?(?:(?:folder|directory)\s+)?@(?P<b>\d)(?:\s+(?:folder|directory))?"
_RENAME_RE = re.compile(r"^(?:rename|change\s+the\s+(?:file\s*)?name\s+of)\s+" + _FILE + r"\s+(?:to|as|into)\s+(?:be\s+)?(?:@(?P<b>\d)|[\"“']?(?P<n>[^\"”“'@]+?)[\"”']?)$", re.I)
_COPY_RE = re.compile(r"^(?:copy|duplicate|back\s+up|(?:make|put|save)\s+a\s+copy\s+of)\s+" + _FILE + r"\s+(?:(?:in)?to|in|on(?:to)?|as|under)\s+" + _DIR + "$", re.I)
_MOVE_RE = re.compile(r"^(?:move|put)\s+" + _FILE + r"\s+(?:(?:in)?to|in|on(?:to)?)\s+" + _DIR + "$", re.I)
_HOME_NAMES = ("downloads", "documents", "desktop", "pictures", "music", "videos")


def _parent(path: str) -> str:
    return re.sub(r"[\\/][^\\/]*$", "", path)


def parse_one(goal: str) -> Optional[Dict[str, Any]]:
    """One file renamed, copied or moved, its places written out; None = something else."""
    t, places = F._masked(goal)
    if not 1 <= len(places) <= 2:
        return None
    for op, rx in (("rename", _RENAME_RE), ("copy", _COPY_RE), ("move", _MOVE_RE)):
        m = rx.match(t)
        if not m or not F._ext(places[int(m.group("a"))]):
            continue
        src = places[int(m.group("a"))]
        if m.group("b") is not None:
            to = places[int(m.group("b"))]
            return None if to == src or (op == "rename" and not F._ext(to)) else {"op": op, "path": src, "to": to}
        name = m.group("n").strip()
        if not name or F._BAD_NAME_RE.search(name) or len(name) > 120:
            return None
        return {"op": op, "path": src, "to": F._join(_parent(src), name if re.search(r"\.\w{1,5}$", name) else f"{name}.{F._ext(src)}")}
    return None


def spans(goal: str) -> List[Dict[str, Any]]:
    """The bare file names in his words: where each stands, its words, and the folder he put it in."""
    out = []
    for m in _NAME_RE.finditer(goal):
        root = (m.group("r1") or m.group("r2") or "").lower()
        end = m.end() if root else (m.end("w") if m.group("w") else m.end("q") + 1)
        out.append({"start": m.start(), "end": end, "name": m.group("q") or m.group("w"), "quoted": bool(m.group("q")), "root": root})
    return out


def _put(goal: str, found: List[Dict[str, Any]]) -> str:
    """His words with each name's path in its place."""
    for s in sorted(found, key=lambda x: -x["start"]):
        goal = goal[:s["start"]] + '"' + s["path"] + '"' + goal[s["end"]:]
    return goal


def _read(goal: str, tools: Any, platform: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    """(who does it, the work) for a request with whole paths in it."""
    one = parse_one(goal)
    if one:
        return "one", {**one, "platform": platform}
    for who, mod in (("files", F), ("sheets", S), ("media", V), ("sound", A), ("docs", D)):
        flow = mod.compile_goal(goal, tools, platform)
        if flow:
            return who, flow["steps"][0]["args"]
    return "", None


def _kinded(goal: str) -> Optional[Dict[str, Any]]:
    """"the boat costs spreadsheet" as a name to look for, when its words are a name at all."""
    m = _KINDED_RE.search(goal)
    words = re.sub(r"'s\b", "", m.group("w").lower()).split() if m else []
    if not words or any(w in _NO_NAME for w in words) or _KINDED_RE.search(goal, m.end()):
        return None
    k = re.sub(r"\s+", " ", m.group("k").lower())
    return {"start": m.start(), "end": m.end(), "name": " ".join(words) + "." + _KIND_EXTS[k][0], "words": words, "exts": _KIND_EXTS[k], "kind": k, "root": (m.group("r1") or "").lower(), "quoted": True}


def compile_goal(goal: Any, host_tools_set: Any, platform: str = "") -> Optional[Dict[str, Any]]:
    """Read with a stand-in path for each name: only a request that would be done with the path is taken."""
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    tools = {str(x).lower() for x in host_tools_set or ()}
    if not text or len(text) > 600 or not {"file_search", "file_move", "run_script"} <= tools or re.search(r"https?://|\bwww\.", text, re.I):
        return None
    named, platform = spans(text), str(platform or "").lower()
    if len(named) > 4:
        return None
    if not named:
        kinded = None if F.local_paths(text) else _kinded(text)
        if kinded is None or _read(_put(text, [{**kinded, "path": _THERE + kinded["name"]}]), tools, platform)[0] not in ("files", "docs", "media", "sheets", "sound"):
            return None
        named = [kinded]
    else:
        for back in range(5):                               # "boat costs.xlsx" without quotes: up to four words more are its name
            tried = [dict(s) for s in named]
            if back:
                lead = re.search(r"(?:\S+ ){%d}$" % back, text[:tried[0]["start"]])
                if tried[0]["quoted"] or not lead:
                    return None
                tried[0]["start"] = lead.start()
            if _read(_put(text, [{**s, "path": f"{_THERE}{i}\\{s['name']}"} for i, s in enumerate(tried)]), tools, platform)[1]:
                break
        else:
            return None
    ask = {"goal": text, "names": named, "platform": platform, "tools": sorted(tools)}
    # terminal: a name found nowhere, or found twice, is said; the planner would go looking by typing
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": {"goal": text}, "steps": [{"tool": STEP, "args": ask}]}


def taken_short(workflow: Any, goal: str, host_tools_set: Any) -> List[str]:
    """The names, when another route took a request that is read whole here ("I do not have access to that document")."""
    if not workflow or str(workflow.get("workflow") or "") in (WORKFLOW, "host.file_search"):
        return []
    flow = compile_goal(goal, host_tools_set)
    return [s["name"] for s in flow["steps"][0]["args"]["names"]] if flow else []


# ============================================================================================ the work
def _out(ok: bool, summary: str, **public: Any) -> Dict[str, Any]:
    return {"key": "named_files", "ok": ok, "result": public, "public": public, "summary": summary}


def matching(s: Dict[str, Any], goal: str, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The files that carry the name he said, newest first, with where the name begins in his words: "boat costs.xlsx" before
    "costs.xlsx" when he said the longer one."""
    seen, out = set(), []
    for r in rows:
        path, name = str(r.get("path") or ""), str(r.get("name") or "").lower()
        if path.lower() in seen:
            continue
        seen.add(path.lower())
        if s.get("words"):
            if all(w in re.sub(r"[^a-z0-9]+", " ", name) for w in s["words"]) and not name.startswith("~$"):
                out.append({"path": path, "start": s["start"], "len": 0})
            continue
        said = s["name"].lower()
        if name == said:
            out.append({"path": path, "start": s["start"], "len": len(said)})
        elif not s["quoted"] and name.endswith(" " + said):
            begin = s["start"] - (len(name) - len(said))
            if begin >= 0 and goal[begin:s["start"]].lower() + said == name and (begin == 0 or goal[begin - 1] == " "):
                out.append({"path": path, "start": begin, "len": len(name)})
    if s.get("words"):                                             # "the beach photo": beach.jpg before beach-small.jpg
        whole = [x for x in out if re.findall(r"[a-z0-9]+", F._leaf(x["path"]).lower().rpartition(".")[0]) == re.findall(r"[a-z0-9]+", " ".join(s["words"]))]
        out = whole or out
    longest = max((x["len"] for x in out), default=0)
    return [x for x in out if x["len"] == longest]


async def _find(s: Dict[str, Any], goal: str, ports: Any) -> Tuple[List[Dict[str, Any]], str, bool]:
    """(the files, why it could not look, whether it looked everywhere)."""
    args = {"query": " ".join(s.get("words") or s["name"].split()), "max_results": 60, **({"extensions": s["exts"]} if s.get("exts") else {})}
    whole = True
    for roots in ([[s["root"]]] if s["root"] else [NEAR, []]):
        got = await F._call(ports, "file_search", {**args, **({"roots": roots} if roots else {})}, 90)
        if not got["ok"]:
            return [], str(got.get("why") or "no answer"), False
        rows = matching(s, goal, got.get("matches") or [])
        if rows:
            return rows, "", True
        whole = not got.get("truncated")
    return [], "", whole


def _given(ports: Any, name: str) -> bool:
    """A document he handed over in the chat, that is not on the disk: the documents' own lane answers from it."""
    try:
        with sqlite_conn.connect(f"file:{getattr(ports, 'db_path', '')}?mode=ro", uri=True, timeout=5) as conn:
            return conn.execute("SELECT 1 FROM rag_documents WHERE lower(filename)=? LIMIT 1", (name.lower(),)).fetchone() is not None
    except sqlite3.Error:
        return False


def copy_script(src: str, to: str, windows: bool) -> str:
    """A copy only where there is no such file, checked by its content."""
    if windows:
        a, b = D._home(src, True), D._home(to, True)
        return (f"$ErrorActionPreference='Stop'; $s={a}; $d={b}; if (-not (Test-Path -LiteralPath $s -PathType Leaf)) {{ 'no file'; exit 0 }}; "
                "if (Test-Path -LiteralPath $d) { 'already there'; exit 0 }; $p=Split-Path -Parent $d; "
                "if (-not (Test-Path -LiteralPath $p -PathType Container)) { 'no folder'; exit 0 }; Copy-Item -LiteralPath $s -Destination $d; "
                "if ((Get-FileHash -LiteralPath $s).Hash -eq (Get-FileHash -LiteralPath $d).Hash) { 'copied' } else { 'differs' }")
    a, b = D._home(src, False), D._home(to, False)
    return (f"s={a}; d={b}; [ -f \"$s\" ] || {{ echo 'no file'; exit 0; }}; [ -e \"$d\" ] && {{ echo 'already there'; exit 0; }}; "
            "[ -d \"$(dirname \"$d\")\" ] || { echo 'no folder'; exit 0; }; cp -p \"$s\" \"$d\" && cmp -s \"$s\" \"$d\" && echo copied || echo differs")


async def _one(ask: Dict[str, Any], ports: Any) -> Dict[str, Any]:
    src, to, op = ask["path"], ask["to"], ask["op"]
    if to.lower() in _HOME_NAMES or not F._ext(to):
        folder, why = await D._folder({"folder": to}, ports)
        if not folder:
            return _out(False, f"I couldn't find the folder {to}: {why}.")
        to = F._join(folder, F._leaf(src))
    elif not re.search(r"[\\/]", to):
        to = F._join(_parent(src), to)
    if F._flat(src) == F._flat(to):
        return _out(False, f"Nothing was changed: {src} is there already.")
    if op == "copy":
        said, why = await D._script(ports, copy_script(src, to, D._windows(ask, src)), D._windows(ask, src))
        last = said.splitlines()[-1].strip() if said else ""
        if last == "copied":
            return _out(True, f"Copied {src} to {to}. The first one is where it was.", path=to)
        return _out(False, {"already there": f"Nothing was copied: {to} is already there, and I write over nothing.", "no file": f"There is no file {src}.",
                            "no folder": f"Nothing was copied: there is no folder {_parent(to)}."}.get(last, f"I couldn't copy {src}: {why or said[:200]}."))
    got = await F._call(ports, "file_move", {"src": src, "dst": to})
    if not got["ok"]:
        why = str(got.get("why") or "")
        if "never leaves" in why:
            why = "a move stays inside one of your folders. I can copy it there instead: say \"copy\" for \"move\""
        elif "never overwrites" in why:
            why = f"{to} is already there, and I write over nothing"
        return _out(False, f"{F._leaf(src)} is where it was: {why.rstrip('.')}.")
    if not (got.get("dst_exists", True) and got.get("src_gone", True)):
        return _out(False, f"I moved {src}, but reading it back did not show it at {to}.")
    return _out(True, f"Renamed {src} to {F._leaf(to)}." if op == "rename" else f"Moved {F._leaf(src)} to {to}.", path=to)


def _what(s: Dict[str, Any]) -> str:
    return f"no {s['kind']} with \"{' '.join(s['words'])}\" in its name" if s.get("words") else f"no file called {s['name']}"


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    ask = dict(raw_step.get("args") or {})
    goal, names, tools, platform = ask["goal"], [dict(s) for s in ask["names"]], ask["tools"], ask.get("platform", "")
    # a name that says where the result goes ("into both.txt", "to spring.txt") is not looked for: it stands beside the first file
    dry = _read(_put(goal, [{**s, "path": f"{_THERE}{i}\\{s['name']}"} for i, s in enumerate(names)]), tools, platform)[1] or {}
    target = next((i for i, s in enumerate(names) if (len(names) > 1 or F.local_paths(goal)) and str(dry.get("to") or "") == f"{_THERE}{i}\\{s['name']}"), -1)
    notes = []
    wanted = [s for i, s in enumerate(names) if i != target]
    for s, (rows, why, whole) in zip(wanted, await asyncio.gather(*(_find(s, goal, ports) for s in wanted))):
        if why:
            return _out(False, f"I couldn't look for {s['name']}: {why.rstrip('.')}.")
        if not rows:
            if _given(ports, s["name"]):
                workflow["terminal"] = False
            where = f"your {s['root'].capitalize()} folder" if s["root"] else "your folders"
            return _out(False, f"There is {_what(s)} in {where}." + ("" if whole else " I ran out of time before I had seen them all.") + " If it is somewhere else, give me its folder.")
        s.update(path=rows[0]["path"], start=rows[0]["start"], others=[r["path"] for r in rows[1:]])
    if target >= 0:
        first = next((s["path"] for i, s in enumerate(names) if i != target), "") or F.local_paths(goal)[0]
        names[target]["path"] = F._join(_parent(first), names[target]["name"])
    who, work = _read(_put(goal, names), tools, platform)
    if not work:
        workflow["terminal"] = False
        return _out(False, "I found " + ", ".join(s["path"] for s in names) + ", but could not read the request as one of the things I do with a file.")
    changes = work["op"] in ("rename", "move", "replace") or who == "sheets" and S.in_place(work)          # the others leave the file he named as it was
    for s in names:
        if s.get("others"):
            if changes:
                return _out(False, f"Nothing was changed: {len(s['others']) + 1} files are called {F._leaf(s['path'])}. Say which one, with its folder:\n" + F._names([s["path"], *s["others"]]))
            notes.append(f"I took the newest, {s['path']}. The same name is also at:\n" + F._names(s["others"], 5) if not s.get("words")
                         else f"I took {s['path']}, the newest. These have the words in their name too:\n" + F._names(s["others"], 5))
        elif work["op"] in ("answer", "summary", "ask", "count", "pull"):
            notes.append(f"File: {s['path']}")
    did = await (_one(work, ports) if who == "one" else {"files": F, "docs": D, "media": V, "sheets": S, "sound": A}[who].run_step({"args": work}, workflow, run_id=run_id, ports=ports))
    return {**did, "key": "named_files", "summary": did["summary"] + ("\n\n" + "\n".join(notes) if notes and did["ok"] else "")}
