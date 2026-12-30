"""The owner's file requests, read from his words: create, save, append, read, update, delete, write a script.

HO1, 2026-12-09 (REQUIREMENTS 11fr, PLAN 10au). The first held-out run
(scripts/bench/results/20261208-230900-si-heldout.json) passed 2 of 8 reworded tasks while the fixed bench passed
15 of 15 -- teaching to the test, caught. The run records said:
  * "Save this line to <file>, exactly as written: <text>" made the file and wrote "Open Fist host file CRUD
    artifact" in it (runs 609, 610, 619, 620): the verbs were found as substrings ("written" holds "write"), his
    text after the colon was never looked for, and a default stood in for it.
  * "Create a Python file <file> which, when run, prints N" got the same default (617, 618): the script rule
    wanted "file at <path>" and "that".
  * "Add this line to the end of <file> without removing what is already there: <text>" read the file and wrote
    nothing ("already" holds "read"; 621, 622).
  * "Open <file> and report the reference code written in it" was answered from the model's memory with a
    Python function (613, 614): see local_files.names_a_file_on_this_pc.

The rules, by class rather than by sentence:
  1. Verbs are words, never substrings (`operations`).
  2. What goes into his file is his words -- quoted, after a content cue, after the colon that follows the path,
     or "save <text> to <path>" -- or code a model writes for a script he described. Never a default.
     `writes_only_his_words` checks every literal write at the one exit of `parse_host_file_crud_goal`; a flow
     that would write anything else is not a fast path (the planner takes it, and can ask).
  3. A request to read a file he named is a read (`parse_read_request`), and the report follows the act
     (openfist_main.summarize_fast_path_result says "Read", not "Created").

Pure: no I/O, never imports openfist_main.
"""
from __future__ import annotations

import os
import platform
import re
from typing import Any, Dict, List, Optional

import office_docs
from workflow_context import extract_quoted_text

_TEXT_QUALIFIER_RE = re.compile(  # 11dm.3: a colon ends the qualifiers -- "type exactly: this must land" keeps "this"
    r"^(?:(?:exactly|precisely|verbatim|literally|the text|the words?|the following|these words?|the phrase|the sentence)\s*[,-]?\s+)*"
    r"(?:(?:exactly|precisely|verbatim|literally|the text|the words?|the following|this|these words?|the phrase|the sentence)\s*:\s*)?", re.IGNORECASE)


_FILE_CONTENT_RE = re.compile(
    r"\b(?:containing|contains|that\s+says|saying|with\s+(?:the\s+)?(?:content|contents|text|line|body))\b\s*:?\s*"
    r"(?:the\s+(?:single\s+|following\s+)?(?:line|text|words?|content|sentence)\s*:?\s*)?(.+)$",
    re.IGNORECASE | re.DOTALL,
)


def infer_file_content_from_goal(goal: str) -> str:
    """'Create a file X containing the single line: hello' -> 'hello' (unquoted content after a cue)."""
    match = _FILE_CONTENT_RE.search(str(goal or ""))
    if not match:
        return ""
    return strip_text_qualifiers(match.group(1)).strip().strip("\"'")


def strip_text_qualifiers(candidate: str) -> str:
    """'exactly: hello' / 'the words hello' / 'the following: hello' -> 'hello'. The old code typed the
    qualifier into the app (integration test caught 'exactly: delta check' landing in Notepad)."""
    value = str(candidate or "").strip()
    stripped = _TEXT_QUALIFIER_RE.sub("", value).strip()
    if stripped and stripped != value and (stripped.startswith('"') or stripped.startswith("'")):
        stripped = stripped.strip("\"'")
    return stripped or value


# --------------------------------------------------------------------------- words, not substrings

_OPERATION_WORDS = (
    ("create", re.compile(r"\b(?:create|write|save|generate|put|store)\b|\bmake\s+(?:a\s+|an\s+|the\s+)?(?:new\s+)?(?:text\s+)?file\b",
                          re.IGNORECASE)),
    ("update", re.compile(r"\bupdate\b", re.IGNORECASE)),
    ("read", re.compile(r"\bread\b", re.IGNORECASE)),
    ("delete", re.compile(r"\bdelete\b", re.IGNORECASE)),
)
_FILE_WORD_RE = re.compile(r"\b(?:files?|scripts?)\b", re.IGNORECASE)
_HOST_CUE_RE = re.compile(r"\b(?:host|desktop|on my pc|on my computer|local file)\b", re.IGNORECASE)
_EMPTY_FILE_RE = re.compile(r"\b(?:empty|blank)\b", re.IGNORECASE)
# An absolute path on this PC (Windows drive or the usual POSIX roots). Ends at whitespace or , ; " ' < > |
# A path never ends in ':' or '.': "Save to <path>: <text>" keeps the colon for his text.
_ABS_PATH_RE = re.compile(r"(?<![\w/])([A-Za-z]:\\[^\s,;\"'<>|]*[^\s,;\"'<>|:.]|/(?:home|tmp|var|usr|opt|mnt|share|Users)/[^\s,;\"'<>|]*[^\s,;\"'<>|:.])")
_SCRIPT_EXTS = {".ps1": "PowerShell", ".py": "Python", ".sh": "Bash", ".bat": "Windows Batch", ".cmd": "Windows Batch",
                ".zsh": "Zsh", ".rb": "Ruby"}
# "this line", "the following", "it": words that point at the text, not the text
_POINTER_RE = re.compile(r"^(?:(?:this|that|the|a|an|my|new|following|single|one)\s+)*"
                         r"(?:line|lines|text|sentence|note|words?|following|it|this|string|row|entry)?$", re.IGNORECASE)


def operations(goal: str) -> List[str]:
    """The file operations his words ask for, as whole words: 'exactly as written' asks for none."""
    text = str(goal or "")
    return [name for name, rx in _OPERATION_WORDS if rx.search(text)]


def _clean_path(raw: str) -> str:
    return str(raw or "").strip().rstrip(".:)!?")


def first_absolute_path(goal: str) -> Optional[re.Match]:
    return _ABS_PATH_RE.search(str(goal or ""))


def _is_pointer(text: str) -> bool:
    return bool(_POINTER_RE.match(str(text or "").strip().strip(",.:").strip()))


def _after_path_colon(goal: str, path_end: int) -> str:
    """'<path>, exactly as written: <text>' / '<path> whose contents are: <text>' -> <text>."""
    colon = _HIS_COLON_RE.search(goal[path_end:])
    if not colon:
        return ""
    return strip_text_qualifiers(goal[path_end + colon.end():]).strip().strip("\"'").strip()


# the colon of "D:\\" or "https://" is part of a place, never the colon before his text: on 2026-12-23 "put the contents of
# <a> and <b> together in <c>" wrote "\\...\\<b> together, in that order, in <c>" over <a> (run 1750)
_HIS_COLON_RE = re.compile(r":(?![\\/])")


def names_another_file(flow: Optional[Dict[str, Any]], goal: str) -> bool:
    """A flow is about one file. A path he named that is neither that file nor inside the text he gave is another one:
    the goal is about several, and one of them alone is not it."""
    if not flow or not flow.get("path"):
        return False
    rest = str(goal or "").replace(str(flow["path"]), " ")
    texts = [str((s.get("args") or {}).get("content") or "").strip() for s in flow.get("steps") or [] if isinstance(s, dict)]
    for text in [str(flow.get("initial_content") or ""), *texts]:
        rest = rest.replace(text, " ") if text else rest
    return bool(first_absolute_path(rest))


_BEFORE_PATH_RE = re.compile(
    r"^\s*(?:please\s+)?(?:save|write|put|store|append|add)\s+(?P<text>.+?)\s+(?:to|into|in|onto|at)\s+"
    r"(?:the\s+)?(?:(?:end|bottom)\s+of\s+)?(?:the\s+)?(?:file\s+)?$",
    re.IGNORECASE | re.DOTALL,
)


def _before_path_text(goal: str, path_start: int) -> str:
    """'Write hello there to <path>' -> 'hello there'; 'Save this line to <path>' -> '' (a pointer, not text)."""
    match = _BEFORE_PATH_RE.match(goal[:path_start])
    if not match:
        return ""
    text = strip_text_qualifiers(match.group("text")).strip().strip("\"'").strip()
    return "" if _is_pointer(text) else text


def _quoted_content(goal: str, path: str) -> str:
    quoted = extract_quoted_text(goal)
    if quoted and (quoted == path or _ABS_PATH_RE.fullmatch(quoted)):
        return ""
    return quoted


def content_for(goal: str, path_match: Optional[re.Match]) -> str:
    """His text for the file, from his words only: quoted, after a content cue, after the colon that follows the
    path, or before 'to <path>'. '' when he gave none -- never a default."""
    goal = str(goal or "")
    path = path_match.group(1) if path_match else ""
    found = _quoted_content(goal, path) or infer_file_content_from_goal(goal)
    if found:
        return found
    if path_match:
        return _after_path_colon(goal, path_match.end()) or _before_path_text(goal, path_match.start())
    return ""


# --------------------------------------------------------------------------- the one honesty check

_WRITE_TOOLS = ("file_create", "__workspace_write__", "file_update")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().strip("\"'").strip().lower()


def writes_only_his_words(flow: Optional[Dict[str, Any]], goal: str) -> bool:
    """Every literal a write step puts in a file is in his request. A template ({{script_content}}) is a model's
    work for a script he described, filled in at run time; an empty file only when he asked for one."""
    if not isinstance(flow, dict):
        return True
    said = _norm(goal)
    for step in flow.get("steps") or []:
        if not isinstance(step, dict) or str(step.get("tool") or "") not in _WRITE_TOOLS:
            continue
        content = str((step.get("args") or {}).get("content") or "")
        if "{{" in content:
            continue
        if not _norm(content):
            if flow.get("needs_llm_content_generation") or _EMPTY_FILE_RE.search(goal or ""):
                continue
            return False
        if _norm(content) not in said:
            return False
    return True


# --------------------------------------------------------------------------- the requests

_SCRIPT_RE = re.compile(
    r"\b(?:write|create|generate|make)\s+(?:a\s+|an\s+|the\s+)?(?:new\s+)?"
    r"(?:(?P<ext>ps1|powershell|python|py|bash|sh|bat|cmd)\s+)?"
    r"(?P<kind>script|program|file)\s+"
    r"(?:(?P<prep>at|to|in|under|named|called)\s*:?\s*)?"
    r"(?P<path>[A-Za-z]:\\[^\s,;]+|/[^\s,;]+|[A-Za-z0-9._/-]+)",
    re.IGNORECASE,
)
_EXT_HINTS = {"ps1": ".ps1", "powershell": ".ps1", "python": ".py", "py": ".py",
              "bash": ".sh", "sh": ".sh", "bat": ".bat", "cmd": ".cmd"}


def parse_script_request(goal: str) -> Optional[Dict[str, Any]]:
    """'Write a Python script at <path> that prints X' / 'Create a Python file <path> which, when run, prints X':
    a model writes the code for what he described. A plain text file is never a script (it is his words)."""
    goal = str(goal or "")
    match = _SCRIPT_RE.search(goal)
    if not match:
        return None
    raw_path = _clean_path(match.group("path"))
    ext_hint = (match.group("ext") or "").strip().lower()
    path_ext = os.path.splitext(raw_path)[1].lower() if re.search(r"\.[A-Za-z0-9]{1,6}$", raw_path) else ""
    looks_like_path = bool(re.match(r"[A-Za-z]:\\|/", raw_path)) or bool(path_ext)
    if not match.group("prep") and not looks_like_path:
        return None   # "create a python script that prints hi": "that" is not a path
    if match.group("kind").lower() == "file" and not ext_hint and path_ext not in _SCRIPT_EXTS:
        return None   # a text file holds his words, not generated code
    default_ext = ".ps1" if platform.system() == "Windows" else ".sh"
    target_ext = _EXT_HINTS.get(ext_hint, default_ext)
    if path_ext and not ext_hint:
        target_ext = path_ext if path_ext in _SCRIPT_EXTS else target_ext
    desc_match = re.search(r"\b(?:that|which)\b\s*,?\s*(.+)$", goal[match.end():], flags=re.IGNORECASE | re.DOTALL)
    content_desc = desc_match.group(1).strip().strip(",").strip().rstrip(".") if desc_match else ""
    if not path_ext:
        # No extension: a folder; name the file after what it does.
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", content_desc).strip("_").lower()[:40] if content_desc else "script"
        raw_path = os.path.join(raw_path.rstrip("\\/"), (slug or "script") + target_ext)
    lang = _SCRIPT_EXTS.get(os.path.splitext(raw_path)[1].lower(), "script")
    file_name = os.path.basename(raw_path)
    if content_desc:
        prompt = (f"Write a complete, working {lang} script for the file {file_name} that {content_desc}. "
                  f"Output ONLY the raw script code with no markdown fences, no explanations, and no commentary.")
    else:
        prompt = (f"Generate a complete, working {lang} script for the file {file_name}. Goal: {goal}. "
                  f"Output ONLY the raw script code with no markdown fences, no explanations, and no commentary.")
    return {
        "workflow": "filesystem.write_script",
        "path": raw_path,
        "steps": [{"tool": "file_create", "args": {"path": raw_path, "content": "", "overwrite": True},
                   "capture": {"created_path": raw_path}}],
        "initial_content": "",
        "needs_llm_content_generation": True,
        "content_prompt": prompt,
    }


_APPEND_HEAD_RE = re.compile(r"^\s*(?:please\s+)?(?:append|add)\b", re.IGNORECASE)


def parse_append_request(goal: str) -> Optional[Dict[str, Any]]:
    """'Append the line X to <path>' / 'Add this line to the end of <path> ...: X' / 'Append to <path>: X'."""
    goal = str(goal or "")
    if not _APPEND_HEAD_RE.match(goal):
        return None
    path_match = first_absolute_path(goal)
    if not path_match:
        return None
    target = _clean_path(path_match.group(1))
    added = (_quoted_content(goal, target) or _after_path_colon(goal, path_match.end())
             or _before_path_text(goal, path_match.start()))
    if not added:
        return None   # "add a line to <path>" names no line: not a fast path
    return {
        "workflow": "filesystem.create_update_read_delete",
        "path": target,
        "steps": [
            {"tool": "file_update", "args": {"path": target, "content": added + "\n", "mode": "append"}},
            {"tool": "file_read", "args": {"path": target}, "capture": {"read_back_key": "file_content"}},
        ],
        "initial_content": added,
        "append": True,
    }


_READ_HEAD_RE = re.compile(
    r"^\s*(?:please\s+)?(?:(?P<plain>read|show\s+me|show|cat|type\s+out)|"
    r"(?P<look>open|check|look\s+(?:at|in|inside|into)|view|display|go\s+through))\b", re.IGNORECASE)
_READ_ASK_RE = re.compile(r"\b(?:report|tell|say|says|show|give|what|which|list|read|find|contain|contains|written|"
                          r"inside|in\s+it|in\s+there)\b", re.IGNORECASE)
_WHAT_IS_IN_RE = re.compile(r"^\s*what(?:'s|\s+is|\s+does)\s+(?:in\s+|inside\s+)?(?:the\s+file\s+)?$", re.IGNORECASE)
_CHANGE_WORD_RE = re.compile(r"\b(?:create|write|save|append|add|delete|remove|update|edit|replace|rename|move|copy|run|execute)\b",
                             re.IGNORECASE)


def parse_read_request(goal: str) -> Optional[Dict[str, Any]]:
    """'Open <file> and report what is written in it' / 'Read <file>' / 'What's in <file>?': read it. What is in
    his file is read from the file, never recalled by a model."""
    goal = str(goal or "")
    path_match = first_absolute_path(goal)
    if not path_match or not re.search(r"\.[A-Za-z0-9]{1,6}$", _clean_path(path_match.group(1))):
        return None
    before, after = goal[:path_match.start()], goal[path_match.end():]
    if _CHANGE_WORD_RE.search(before) or _CHANGE_WORD_RE.search(after):
        return None   # a change is not a read; the CRUD rule below takes it
    head = _READ_HEAD_RE.match(before)
    if head:
        if head.group("look") and not _READ_ASK_RE.search(after):
            return None   # "open <file>" alone may mean open it in its app
    elif not _WHAT_IS_IN_RE.match(before):
        return None
    target = _clean_path(path_match.group(1))
    return {
        "workflow": "filesystem.create_update_read_delete",
        "path": target,
        "steps": [{"tool": "file_read", "args": {"path": target}, "capture": {"read_back_key": "file_content"}}],
        "initial_content": "",
        "read_only": True,
    }


def _parse_crud(goal: str) -> Optional[Dict[str, Any]]:
    """The general rule: create / update / read / delete on one file he named."""
    lowered = goal.lower()
    ops = operations(goal)
    path_match = first_absolute_path(goal)
    has_named_file = bool(path_match and re.search(r"\.[A-Za-z0-9]{1,6}$", _clean_path(path_match.group(1))))
    if not ops or not (_FILE_WORD_RE.search(goal) or has_named_file):
        return None
    # "create a folder X with two files inside" needs folder_create + several file_create steps with
    # distinct contents; the single-file template below would write one file named after the folder.
    if re.search(r"\b(?:folder|directory)\b", lowered) or re.search(r"\b(?:two|three|\d+)\s+files\b", lowered):
        return None
    if "/workspace" in lowered:
        return None
    if len(ops) < 2 and not _HOST_CUE_RE.search(goal) and not path_match:
        return None
    name_match = re.search(r"(?:named|called)\s+([A-Za-z0-9._/-]+)", goal, flags=re.IGNORECASE)
    if not name_match:
        name_match = re.search(r"\bfile\s+([A-Za-z0-9._/-]+)", goal, flags=re.IGNORECASE)
    if path_match:
        relative_path = _clean_path(path_match.group(1))
    elif name_match:
        relative_path = _clean_path(name_match.group(1)) or "workflow-note.txt"
    else:
        relative_path = "workflow-note.txt"
    quoted = [q for q in re.findall(r'"([^"]+)"|\'([^\']+)\'', goal)]
    quoted = [(a or b).strip() for a, b in quoted if (a or b).strip() and (a or b).strip() != relative_path]
    content = content_for(goal, path_match)
    steps: List[Dict[str, Any]] = []
    if "create" in ops:
        steps.append({"tool": "__workspace_write__", "args": {"path": relative_path, "content": content},
                      "capture": {"created_path": relative_path}})
    if "update" in ops:
        # The new text is his: the second quoted text after a create, else the text he gave.
        updated = (quoted[1] if len(quoted) > 1 else "") if "create" in ops else content
        steps.append({"tool": "file_update", "args": {"path": relative_path, "content": updated, "mode": "replace"}})
    if "read" in ops:
        steps.append({"tool": "file_read", "args": {"path": relative_path}, "capture": {"read_back_key": "file_content"}})
    if "delete" in ops:
        steps.append({"tool": "file_delete", "args": {"path": relative_path}})
    if not steps:
        return None
    return {"workflow": "filesystem.create_update_read_delete", "path": relative_path, "steps": steps, "initial_content": content}


_DELETE_RE = re.compile(r"\bdelet(?:e|es|ing)\b", re.IGNORECASE)
# Between "delete" and the path: a word that makes the thing deleted a part of the file, or several files.
_PART_OF_RE = re.compile(r"\b(?:of|in|from|inside|within|about|on|for|to|under|with|without|where|which|containing|except|all|every|everything|"
                         r"each|any|anything|both|files|folders|lines?|rows?|words?|columns?|paragraphs?|entry|entries|text(?!\s+file))\b", re.IGNORECASE)
# After "delete", when the path came before it or there is none: "it", "the file", "that text file", "the file notes.txt".
_THE_FILE_RE = re.compile(r"^\s*(?:it|this|that|(?:(?:the|this|that|my|a)\s+)?(?:(?:same|new|old|text|temp|temporary|test)\s+)*(?:file|script))"
                          r"(?=\s*(?:$|[.,;:!?)]|[\"']|(?:and|then|again|after|afterwards|at the end|when|once|permanently|on|please|too|now|named|called|"
                          r"from\s+(?:my|the|this))\b|[\w\-]+\.\w{1,6}\b))", re.IGNORECASE)


def deletes_the_file(goal: str) -> bool:
    """Every "delete" in his words is of the one file he named, not of something in it. Found 2026-12-30 by the bench's
    fresh tasks: "Delete the last line of <file>" was read as "delete <file>", and "delete the empty files in <folder>"
    as "delete <folder>". What this rule does not know goes to the agent, which reads the request; it never deletes on a guess."""
    text = str(goal or "")
    path = first_absolute_path(text)
    bare = text
    for quoted in re.findall(r'"[^"]*"|\'[^\']*\'', text):         # a "delete" inside the text he gave is his text
        if not first_absolute_path(quoted):
            bare = bare.replace(quoted, " " * len(quoted))
    for m in _DELETE_RE.finditer(bare):
        if path and path.start() <= m.start() < path.end():
            continue
        if path and m.end() <= path.start():
            between = bare[m.end():path.start()]
            if _PART_OF_RE.search(between):
                return False
        elif not _THE_FILE_RE.match(bare[m.end():]):
            return False
    return True


def parse_host_file_crud_goal(goal: str) -> Optional[Dict[str, Any]]:
    """The one exit: a script, an append, a read, or the general rule -- and nothing that writes words he did not
    give (`writes_only_his_words`)."""
    goal = str(goal or "")
    flow = parse_script_request(goal) or parse_append_request(goal) or parse_read_request(goal) or _parse_crud(goal)
    if flow is not None and office_docs.is_office_path(flow.get("path")) and any(s["tool"] not in ("file_read", "file_delete") for s in flow["steps"]):
        return None      # 10bh LU5: plain text under an Office name is a file Word will not open
    if flow is not None and (not writes_only_his_words(flow, goal) or names_another_file(flow, goal)):
        return None
    if flow is not None and any(s["tool"] == "file_delete" for s in flow["steps"]) and not deletes_the_file(goal):
        return None
    return flow
