"""Finding the owner's own files, and handing over a copy.

11bs, 2026-09-18 (the owner: "Is this something we can improve?"). "Find the Alex Doe Resume PDF
on my documents in the resumes* sub directory and send a copy to me" went to DuckDuckGo and came
back as five strangers' CVs. Told "No. This file is on the computer", the model invented
C:\\Users\\<your_username>\\Documents\\resumes\\Alex_Doe_Curriculum_Vitae.pdf and scored 1/1
"lookup findings with source evidence" with no tool ever called. Told the path was not real, it
tried file_read on the invented path, then a browser. Told again where the file was -- with
source_scope=local_files in its own intake contract -- it searched the web twice more.

Three things, each pure and unit-tested here, never importing openfist_main:

  * goal_names_a_local_place(): a goal that names the owner's disk is never a web search.
  * compile_local_file_search(): the deterministic workflow -- host file_search over the owner's
    standard folders, then (when asked for a copy) file_fetch + a workspace write so the chat
    shows a download. Query words, extension, folder hint and the deliver flag are parsed from
    the sentence; no model call is needed to find a file by name.
  * answer_has_placeholder_path(): "<your_username>", "(or similar path)" -- a path the model
    made up is not a finding.
"""
from __future__ import annotations

import functools
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

# --------------------------------------------------------------------------- the owner's disk

LOCAL_PLACE_REGEX = re.compile(
    r"(?:\b(?:my|the|this)\s+(?:documents|downloads|desktop|pictures|photos|videos|music)\b"
    r"|\bon\s+(?:my|this|the)\s+(?:computer|pc|machine|laptop|desktop|box|hard\s*drive|disk|drive)\b"
    r"|\b(?:local|host)\s+(?:file|files|disk|drive|folder|directory|file\s*system)\b"
    r"|\bfile\s*system\b"
    r"|\b(?:sub\s*-?\s*directory|sub\s*-?\s*folder|directory|folder)\b"
    r"|\b[a-z]:\\"
    r"|\bin\s+(?:my|the)\s+\w+\s+(?:directory|folder)\b)",
    re.IGNORECASE,
)

# A file noun proper; on its own with a find-verb it means the owner's disk.
_FILE_NOUN_REGEX = re.compile(
    r"\b(?:file|files|pdf|document|docx|doc|spreadsheet|xlsx|xls|csv|presentation|pptx|ppt|"
    r"resume|résumé|cv|mp3|zip|txt)\b",
    re.IGNORECASE,
)
# Media words are ambiguous ("show a picture of Jaxon Smith-Njigba" is a web lookup); they count
# as a file only when the goal also names a place on the owner's disk.
_MEDIA_NOUN_REGEX = re.compile(r"\b(?:photo|photos|picture|pictures|image|images|screenshot|video|videos|song|songs|note|notes)\b", re.IGNORECASE)
_FIND_VERB_REGEX = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+|i\s+want\s+you\s+to\s+|you\s+need\s+to\s+)*"
    r"(?:find|locate|look\s+for|search\s+for|search|get|fetch|grab|send|copy|give|show|open|where\s+is|where's|pull\s+up)\b",
    re.IGNORECASE,
)
NEAR_ROOTS = ("documents", "desktop", "downloads", "pictures", "videos", "music", "host-files")     # his own, and OpenFist's folder
_WHOLE_NAME_REGEX = re.compile(r"[\w)-]\.(?:[a-z]{2,5}|mp[34]|m4[av]|7z)\b", re.IGNORECASE)
_DELIVER_REGEX = re.compile(
    r"(?:\bsend\s+(?:me|it|a\s+copy|the\s+file|the\s+pdf)\b|\bcopy\s+(?:of\s+it\s+)?to\s+me\b|\ba\s+copy\b|"
    r"\bgive\s+(?:it\s+to\s+)?me\b|\battach\b|\bdownload\b|\bshare\s+it\b|\bget\s+me\b)",
    re.IGNORECASE,
)
_EXTENSION_WORDS = {
    "pdf": "pdf", "docx": "docx", "doc": "doc", "xlsx": "xlsx", "xls": "xls", "csv": "csv", "pptx": "pptx",
    "ppt": "ppt", "txt": "txt", "md": "md", "jpg": "jpg", "jpeg": "jpeg", "png": "png", "gif": "gif",
    "mp3": "mp3", "mp4": "mp4", "zip": "zip", "json": "json", "spreadsheet": "xlsx", "presentation": "pptx",
}
_FOLDER_HINT_REGEX = re.compile(
    r"(?:\b(?:in|under|inside)\s+(?:the\s+|a\s+|my\s+)?(?P<a>(?!(?:sub|a|an|the|my)\b)[\w*-]+)\s+(?:sub\s*-?\s*directory|sub\s*-?\s*folder|directory|folder)\b"
    r"|\b(?:sub\s*-?\s*directory|sub\s*-?\s*folder|directory|folder)\s+(?:with|named|called)\s+(?P<b>[\w*-]+)\b"
    r"|\b(?:sub\s*-?\s*directory|sub\s*-?\s*folder|folder)\s+(?P<c>[\w*-]+)\b)",
    re.IGNORECASE,
)
_IN_THE_NAME_REGEX = re.compile(r"\bwith\s+(?P<w>.+?)\s+in\s+(?:the|its)\s+(?:file\s*)?name\b", re.IGNORECASE)
_QUOTED_REGEX = re.compile(r"[\"“']([^\"”']{2,})[\"”']")
_STANDARD_FOLDER_REGEX = re.compile(r"\b(documents|downloads|desktop|pictures|videos|music)\b", re.IGNORECASE)
_STOP_WORDS = {
    "the", "a", "an", "my", "me", "to", "it", "of", "on", "in", "and", "with", "for", "from", "that", "this",
    "is", "please", "find", "locate", "look", "search", "get", "fetch", "grab", "send", "copy", "give",
    "show", "open", "where", "file", "files", "document", "documents", "folder", "directory", "sub",
    "subdirectory", "subfolder", "computer", "pc", "machine", "local", "disk", "drive", "system", "named",
    "called", "name", "its", "you", "need", "want", "i", "can", "could", "up", "pull", "download",
    "attach", "share", "under", "inside", "at", "onto", "into", "then", "also", "one", "resume", "resumes",
    "downloads", "desktop", "pictures", "videos", "music", "photos", "internet", "not", "no", "these",
    "links", "are", "link", "web", "s", "t", "real", "isn", "doesn", "exist", "exists", "there", "but",
    # 11fu a (runs 572-574): what to DO with the file is not its name -- "find and print out the .env file" searched
    # for a file named "print out env"
    "print", "out", "printout", "display", "contents", "content", "full", "whole", "entire", "dump", "view", "cat",
    "see", "read",
}
# 11fu a: a dot-file is named by its dot (".env", ".gitignore"); the word regex below drops the dot, and "env" alone
# is a different search
_DOT_FILE_REGEX = re.compile(r"(?<![\w.\\/])(\.[A-Za-z0-9][\w-]*(?:\.[\w-]+)*)")
_PLACEHOLDER_PATH_REGEX = re.compile(
    r"(?:<[^>]{2,40}>|\byour[_ ]?user\s*name\b|\bor\s+similar\s+path\b|\\username\\|/username/|\(or\s+similar\))",
    re.IGNORECASE,
)


def goal_names_a_local_place(goal: str) -> bool:
    """The goal points at the owner's disk: a folder, a drive, 'my documents', 'on my computer'."""
    return bool(LOCAL_PLACE_REGEX.search(str(goal or "")))


# A goal that already names the exact file, or asks to change one, is not a search: "Append the
# line X to C:\\bench\\log.txt" went to file_search once the tool became visible (11bs.1).
_EXACT_FILE_PATH_REGEX = re.compile(r"(?:[a-z]:\\|/)[^\s\"']*\.[a-z0-9]{1,5}\b", re.IGNORECASE)
_WRITE_VERB_REGEX = re.compile(
    r"^\s*(?:please\s+)?(?:append|create|write|make|update|edit|modify|delete|remove|rename|move|save|"
    r"overwrite|replace|touch|generate|add)\b",
    re.IGNORECASE,
)


# 11dc: "open notepad and type exactly: read back from the document" is a desktop act, not a search -- the words
# the owner wants TYPED are not a query, whatever nouns they contain (it went to file_search, 2026-10-02).
_DESKTOP_TYPING_REGEX = re.compile(r"\b(?:open|launch|start)\s+\S+.*\band\s+(?:type|paste|write|enter|put)\b|\btype\s+exactly\s*:", re.IGNORECASE)


# HO1 (2026-12-09): "Open <file> and report the reference code written in it" was answered from the model's memory
# with a Python function (runs 613, 614). A file on this PC, named by its path, is read; a model cannot know what is
# in it. A URL is not a file on this PC ("https://x/a.py": the slash after the colon is not a local root).
_FILE_ON_THIS_PC_REGEX = re.compile(
    r"(?<![\w:/])(?:[A-Za-z]:\\|~[\\/]|/(?:home|Users|tmp|mnt|share|var|opt)/)[^\s\"'<>|,;]*\.[A-Za-z0-9]{1,5}\b")


def names_a_file_on_this_pc(goal: str) -> bool:
    return bool(_FILE_ON_THIS_PC_REGEX.search(str(goal or "")))


def goal_asks_to_find_a_file(goal: str) -> bool:
    text = str(goal or "").strip()
    if not text or "?" in text and not _FIND_VERB_REGEX.search(text):
        return False
    if _EXACT_FILE_PATH_REGEX.search(text) or _WRITE_VERB_REGEX.search(text) or _DESKTOP_TYPING_REGEX.search(text):
        return False
    local = goal_names_a_local_place(text)
    if _FILE_NOUN_REGEX.search(text):
        return bool(_FIND_VERB_REGEX.search(text)) or local
    return bool(_MEDIA_NOUN_REGEX.search(text)) and local


def answer_has_placeholder_path(text: str) -> bool:
    """A made-up path is not a finding."""
    return bool(_PLACEHOLDER_PATH_REGEX.search(str(text or "")))


def parse_file_search_request(goal: str) -> Dict[str, Any]:
    """Words of the file name, extension, folder hint, standard folder, and whether a copy is wanted."""
    text = str(goal or "").strip()
    extensions: List[str] = []
    for tok in re.findall(r"[a-z0-9]+", text.lower()):
        ext = _EXTENSION_WORDS.get(tok)
        if ext and ext not in extensions:
            extensions.append(ext)
    if re.search(r"\b(?:resume|résumé|cv)\b", text, re.IGNORECASE) and not extensions:
        extensions = ["pdf", "docx", "doc"]
    folder_hint = ""
    hint_spans: List[str] = []
    for m in _FOLDER_HINT_REGEX.finditer(text):
        hint_spans.append(m.group(0))
        candidate = (m.group("a") or m.group("b") or m.group("c") or "").strip("*-").lower()
        if candidate and candidate not in {"my", "the", "a", "sub", "documents", "downloads", "desktop", "pictures", "videos", "music", "this", "that"}:
            folder_hint = folder_hint or candidate
    roots: List[str] = []
    for f in _STANDARD_FOLDER_REGEX.findall(text):
        if f.lower() not in roots:
            roots.append(f.lower())
    if folder_hint and folder_hint in roots:
        folder_hint = ""
    named = _IN_THE_NAME_REGEX.search(text)
    quoted = _QUOTED_REGEX.search(text)
    if named:
        core = named.group("w")
    elif quoted:
        core = quoted.group(1)
    else:
        core = text
        for span in hint_spans:
            core = core.replace(span, " ")
        core = _FIND_VERB_REGEX.sub(" ", core)
        core = LOCAL_PLACE_REGEX.sub(" ", core)
        core = _DELIVER_REGEX.sub(" ", core)
    # Apostrophes split ("it's" -> it, s; both stop words) so a contraction never becomes a name.
    words = [w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9-]*", core)
             if w.lower() not in _STOP_WORDS and w.lower() not in _EXTENSION_WORDS]
    # A resume/CV goal keeps "resume" as a name word only when nothing else names the file.
    if not words and re.search(r"\b(?:resume|résumé|cv)\b", text, re.IGNORECASE):
        words = ["resume"]
    dots = [d for d in _DOT_FILE_REGEX.findall(core) if d[1:].lower() not in _EXTENSION_WORDS]
    if dots:
        words = list(dict.fromkeys(dots))
    query = " ".join(dict.fromkeys(words))
    return {
        "query": query,
        "extensions": extensions,
        "folder_hint": folder_hint,
        "roots": roots,
        "deliver": bool(_DELIVER_REGEX.search(text)),
    }


def compile_local_file_search(goal: str, host_tools_set: set,
                              recent_turns: Optional[List[Dict[str, str]]] = None) -> Optional[Dict[str, Any]]:
    """The deterministic workflow, or None when the goal is not a file-finding request or the host
    agent has no file_search (an older agent): the caller then falls through to the planner --
    never to the web.

    A follow-up that names no file ("I want you to find it", "No, it's on the computer") reuses the
    name words, extension and folder from the last user turn that did name one: the owner is
    correcting the previous attempt, not starting a new request."""
    if not goal_asks_to_find_a_file(goal):
        return None
    if "file_search" not in host_tools_set:
        return None
    parsed = parse_file_search_request(goal)
    if not parsed["query"]:
        for turn in reversed(recent_turns or []):
            if not isinstance(turn, dict) or turn.get("role") != "user":
                continue
            earlier = parse_file_search_request(str(turn.get("content") or ""))
            if earlier["query"] and goal_asks_to_find_a_file(str(turn.get("content") or "")):
                parsed = {
                    "query": earlier["query"],
                    "extensions": parsed["extensions"] or earlier["extensions"],
                    "folder_hint": parsed["folder_hint"] or earlier["folder_hint"],
                    "roots": parsed["roots"] or earlier["roots"],
                    "deliver": parsed["deliver"] or earlier["deliver"],
                    "carried_from": str(turn.get("content") or "")[:120],
                }
                break
    if not parsed["query"]:
        return None
    steps: List[Dict[str, Any]] = [{
        "tool": "file_search",
        "args": {
            "query": parsed["query"],
            "extensions": parsed["extensions"],
            "folder_hint": parsed["folder_hint"],
            "roots": parsed["roots"],
            "max_results": 10,
        },
        "capture": {"read_back_key": "file_search"},
    }]
    if parsed["deliver"] and parsed["query"] and not parsed["roots"] and _WHOLE_NAME_REGEX.search(goal):
        # 10bg CAP4 N3: a copy of one file told by its whole name: his own folders first (3 s), everywhere (18 s) only when it is not there
        near = dict(steps[0], args={**steps[0]["args"], "roots": list(NEAR_ROOTS)})
        steps = [near, dict(steps[0], when={"context_empty": "file_search.matches"})]
    if parsed["deliver"] and "file_fetch" in host_tools_set:
        steps.append({
            "tool": "__deliver_host_file__",
            "args": {"from_context": "file_search"},
            "when": {"context_present": "file_search.matches"},
        })
    return {
        "workflow": "host.file_search",
        # The listing IS the evidence (as with browser.search_and_extract): a model verdict could
        # only rewrite ground truth.
        "evidence": "captured",
        "inputs": parsed,
        "steps": steps,
    }


async def deliver_host_file(
    context: Dict[str, Any],
    *,
    execute_tool: Callable[..., Awaitable[Dict[str, Any]]],
    unwrap: Callable[[Dict[str, Any]], Dict[str, Any]],
    workspace_write_base64: Callable[[str, str], Awaitable[Dict[str, Any]]],
    download_path_for: Callable[[str], str],
) -> Dict[str, Any]:
    """Best match -> host file_fetch -> runner workspace (deliveries/<name>) -> a download the chat
    can show. Returns the delivery record; raises nothing it can report instead."""
    search = context.get("file_search") if isinstance(context.get("file_search"), dict) else {}
    matches = search.get("matches") if isinstance(search.get("matches"), list) else []
    if not matches:
        return {"ok": False, "error": "no matching file to deliver"}
    best = matches[0] if isinstance(matches[0], dict) else {}
    path = str(best.get("path") or "")
    fetched_raw = await execute_tool(tool="file_fetch", args={"path": path}, timeout_seconds=60)
    fetched = unwrap(fetched_raw)
    if not fetched_raw.get("ok", False) or not fetched.get("content_base64"):
        return {"ok": False, "error": str(fetched_raw.get("error") or fetched.get("error") or "file_fetch failed"), "path": path}
    name = re.sub(r"[^A-Za-z0-9._ -]+", "_", str(fetched.get("name") or best.get("name") or "file"))
    rel = f"deliveries/{name}"
    written = await workspace_write_base64(rel, str(fetched["content_base64"]))
    if not written.get("ok", False):
        return {"ok": False, "error": str(written.get("error") or "workspace write failed"), "path": path}
    return {
        "ok": True,
        "source_path": path,
        "name": name,
        "bytes": int(fetched.get("bytes") or 0),
        "mime_type": str(fetched.get("mime_type") or ""),
        "workspace_path": rel,
        "url": download_path_for(rel),
    }


async def _workspace_write_base64(get_http_client, get_runner_url, describe_error, rel_path: str, b64: str) -> Dict[str, Any]:
    try:
        client = await get_http_client()
        response = await client.post(f"{get_runner_url()}/workspace/write",
                                     json={"path": rel_path, "content": b64, "encoding": "base64"}, timeout=120)
        response.raise_for_status()
        return {"ok": True, "path": rel_path}
    except Exception as exc:  # pylint: disable=broad-except
        return {"ok": False, "error": describe_error("The tool runner (workspace write)", exc)}


# 11cn: "Create a folder <path> with two files inside it: a.txt containing 'alpha' and b.txt containing 'beta'" -- a shape
# the planner once took 198 s and 54 steps to satisfy (11ce.4). It is one folder_create and N file_creates; it is compiled.
_FOLDER_WITH_FILES_REGEX = re.compile(
    r"^\s*(?:please\s+)?(?:create|make|add)\s+(?:a\s+|the\s+)?(?:new\s+)?(?:folder|directory|dir)\s+(?:called\s+|named\s+|at\s+)?"
    r"(?P<folder>[A-Za-z]:\\[^\s,;:]+|/(?:home|tmp|var|usr|opt|mnt|share)[^\s,;:]+)\s*"
    r"(?:with|containing|holding)\s+(?:(?:two|three|four|five|\d+)\s+)?(?:text\s+)?(?:files?\s*)?(?:inside(?:\s+it)?|in\s+it)?\s*[:,]?\s*(?P<files>.+?)\s*[.!]?\s*$",
    re.IGNORECASE | re.DOTALL)
_FILE_SPEC_REGEX = re.compile(
    r"(?P<name>[A-Za-z0-9_][A-Za-z0-9_.\-]*\.[A-Za-z0-9]{1,6})\s*(?:\(|,)?\s*(?:containing|with(?:\s+the\s+(?:text|content|line))?|that\s+says|saying|=|:)\s*"
    r"(?:[\"“](?P<dq>[^\"”]*)[\"”]|[\'‘](?P<sq>[^\'’]*)[\'’]|(?P<bare>[^,;]*?))\s*\)?\s*(?=(?:,|;|\band\b|$))", re.IGNORECASE | re.DOTALL)


def parse_folder_with_files(goal: str) -> Dict[str, Any]:
    """{'folder': path, 'files': [(name, text), ...]} when the goal is that shape, else {}."""
    m = _FOLDER_WITH_FILES_REGEX.match(str(goal or ""))
    if not m:
        return {}
    folder = m.group("folder").rstrip("\\/")
    files: List[Tuple[str, str]] = []
    for fm in _FILE_SPEC_REGEX.finditer(m.group("files")):
        name = fm.group("name").strip()
        text = next((fm.group(g) for g in ("dq", "sq", "bare") if fm.group(g) is not None), "").strip()
        if name and all(name.lower() != n.lower() for n, _ in files):
            files.append((name, text))
    if not files:
        return {}
    return {"folder": folder, "files": files}


def compile_folder_with_files(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    """One folder_create and one file_create per file, deterministic; None when the shape or the tools are absent."""
    parsed = parse_folder_with_files(goal)
    if not parsed or not {"folder_create", "file_create"} <= set(host_tools_set or ()):
        return None
    sep = "/" if parsed["folder"].startswith("/") else "\\"
    steps: List[Dict[str, Any]] = [{"tool": "folder_create", "args": {"path": parsed["folder"]}, "capture": {"created_path": parsed["folder"]}}]
    for name, text in parsed["files"]:
        steps.append({"tool": "file_create", "args": {"path": parsed["folder"] + sep + name, "content": text + ("\n" if text else ""), "overwrite": True}})
    # evidence: captured -- every file_create is judged by its own bytes on disk (11ce); a model verdict on top of that
    # added ~70 s and no information on the first live run
    return {"workflow": "filesystem.create_update_read_delete", "path": parsed["folder"], "steps": steps, "evidence": "captured",
            "inputs": {"path": parsed["folder"], "files": [n for n, _ in parsed["files"]]}, "initial_content": ""}


def workspace_write_base64_port(get_http_client, get_runner_url, describe_error):
    """The runner /workspace/write call as a port, so openfist_main hands over its client and URL
    getters instead of this module importing them."""
    return functools.partial(_workspace_write_base64, get_http_client, get_runner_url, describe_error)


def delivery_summary(delivery: Dict[str, Any]) -> str:
    if delivery.get("ok"):
        return f"copied {delivery.get('name')} ({delivery.get('bytes')} bytes) to the workspace"
    return str(delivery.get("error") or "delivery failed")


_URL_REGEX = re.compile(r"https?://[^\s)\]>\"'`]+", re.IGNORECASE)


def unsupported_urls(final_response: str, evidence_text: str) -> List[str]:
    """URLs the answer cites that nothing in this run visited, returned, or was asked about.
    11bt.1: "the interview details are stored in the browser session at
    https://www.globex.example/interviews" -- no browser tool ran, the site does not exist, and the
    verifier's 0/1 still let the sentence through. A URL is evidence only when the trace has it."""
    evidence = str(evidence_text or "").lower()
    out: List[str] = []
    for url in _URL_REGEX.findall(str(final_response or "")):
        bare = url.rstrip(".,;:!?").lower()
        if bare not in evidence and bare.rstrip("/") not in evidence:
            out.append(url.rstrip(".,;:!?"))
    return out


def url_gate(final_response: str, evidence_text: str) -> Tuple[str, str, List[str]]:
    """(response with invented URLs removed, gap or '', the URLs)."""
    made_up = unsupported_urls(final_response, evidence_text)
    if not made_up:
        return final_response, "", []
    cleaned = str(final_response or "")
    for u in made_up:
        cleaned = cleaned.replace(u, "[URL removed: not from this run]")
    return cleaned, f"the answer cites a URL nothing in this run visited or returned: {made_up[0]}", made_up


def lookup_evidence_gate(final_response: str, goal_type: str, trace: List[Dict[str, Any]],
                         fast_path_used: bool) -> tuple:
    """(gate_name, gap, replacement_response) or ("", "", "") when the answer may stand.

    A placeholder path ("C:\\Users\\<your_username>\\...") is a guess dressed as a finding; an
    information_lookup that never ran a successful tool consulted nothing. The criterion the
    system wrote for itself says "with source evidence" -- hold it to that."""
    if answer_has_placeholder_path(final_response):
        return ("placeholder_gate", "the answer contains a placeholder path, not a real one",
                "I did not actually find that file -- the path I gave was made up. Ask me to find it and I will search your folders.")
    if goal_type == "information_lookup" and not fast_path_used:
        any_tool_ok = any(isinstance(t, dict) and t.get("action") == "run_tool"
                          and isinstance(t.get("tool_result"), dict) and t["tool_result"].get("ok")
                          for t in trace)
        if not any_tool_ok:
            return ("evidence_gate", "the lookup consulted no source: nothing was searched or read", "")
    return ("", "", "")


def render_file_search_answer(workflow: Dict[str, Any], context: Dict[str, Any]) -> str:
    inputs = workflow.get("inputs") if isinstance(workflow.get("inputs"), dict) else {}
    search = context.get("file_search") if isinstance(context.get("file_search"), dict) else {}
    matches = search.get("matches") if isinstance(search.get("matches"), list) else []
    roots = search.get("roots_searched") if isinstance(search.get("roots_searched"), list) else []
    query = str(inputs.get("query") or search.get("query") or "")
    where = ", ".join(str(r) for r in roots[:6]) + (" …" if len(roots) > 6 else "")
    if not matches:
        hint = str(inputs.get("folder_hint") or "")
        exts = ", ".join(str(e) for e in (inputs.get("extensions") or []))
        lines = [f"**No file with \"{query}\" in its name** was found under {where or 'the readable folders'}"
                 + (f" (folder hint: {hint})" if hint else "") + (f" ({exts})" if exts else "") + "."]
        lines.append("I only read the standard folders (Documents, Desktop, Downloads, Pictures, Videos, Music) "
                     "and the OpenFist file root. If it lives elsewhere, tell me the folder or add it to "
                     "`OPENFIST_HOST_READABLE_ROOTS`.")
        return "\n".join(lines)
    delivery = context.get("delivery") if isinstance(context.get("delivery"), dict) else {}
    lines: List[str] = []
    if delivery.get("ok"):
        lines.append(f"**Here is your copy: [{delivery.get('name')}]({delivery.get('url')})** "
                     f"({int(delivery.get('bytes') or 0):,} bytes, from `{delivery.get('source_path')}`)")
        lines.append("")
    elif delivery:
        lines.append(f"Found it, but could not hand over a copy: {delivery.get('error')}")
        lines.append("")
    count = int(search.get("count") or len(matches))
    lines.append(f"**{count} match{'es' if count != 1 else ''} for \"{query}\"** (newest first, searched {where}):")
    lines.append("")
    for i, m in enumerate(matches[:10], 1):
        if not isinstance(m, dict):
            continue
        lines.append(f"{i}. `{m.get('path')}` — {int(m.get('bytes') or 0):,} bytes, modified {m.get('modified')}")
    if search.get("truncated"):
        lines.append("")
        lines.append("(More matches exist; narrow the name or the folder.)")
    return "\n".join(lines).strip()
