"""Deciding whether a goal needs reading, and whether a step got anywhere.

Extracted from openfist_main.py on 2026-09-13, the second seam after answer_formatting. Pure
decisions over strings and tool results -- no service, no database, no host tools.

  11ar  a definitional question is answerable from recall and must not be sent to the web
  11ax  a question about how to do something is RESEARCH, and research runs before any desktop
        rail can claim it; ok=true with nothing in it is not progress
  11bg  ...but that rule was right about reads and wrong about everything else. An action that
        changes the world reports its result BY changing the world, and silence is only a dead
        end the second time.

Nothing here may import openfist_main; tests/test_module_split.py enforces that.
"""
import hashlib
import json
import re
from typing import Any, Dict, List, Optional, Set, Tuple


EFFECTFUL_TOOLS = {
    # desktop
    "app_launch", "app_close", "window_focus", "process_kill", "keyboard_type", "keyboard_hotkey",
    "mouse_move", "mouse_click", "text_insert", "clipboard_write", "notification_send",
    "editor_new_document",
    # ui automation
    "ui_click", "ui_set_value",
    # files
    "file_create", "file_update", "file_delete", "folder_create", "folder_delete",
    # browser: navigating and interacting change where you are; extracting does not
    "browser_open", "browser_session_open", "browser_navigate", "browser_click", "browser_type",
    "browser_select_option", "browser_upload", "browser_close", "browser_download",
    # stack
    "stack_control",
}


def tool_result_is_progress(tool_name: str, tool_result: Any, seen_digests: set) -> bool:
    """Did this successful step move the run forward?

    Three cases, in order:
      * an effectful tool that succeeded — yes, always. The world changed; its silence is not
        evidence of nothing happening.
      * output we have not seen before — yes.
      * silence or a repeat — only a dead end ONCE THE TOOL HAS ALREADY BEEN SILENT. The first
        quiet result from a tool is not proof the approach is exhausted; the second is, which
        still catches the twenty-guesses run by its second guess.
    """
    if str(tool_name or "").strip().lower() in EFFECTFUL_TOOLS:
        return True
    digest = tool_output_digest(tool_result)
    if digest and digest not in seen_digests:
        return True
    return False


def tool_output_digest(tool_result: Any) -> str:
    """A short fingerprint of what a tool actually told us, or "" when it told us nothing.

    Whitespace-insensitive, because `Get-Process | Select -First 1` and the same command with
    different formatting produce the same information dressed differently.
    """
    if not isinstance(tool_result, dict):
        return ""
    payload = tool_result.get("result") if isinstance(tool_result.get("result"), dict) else tool_result
    parts: List[str] = []
    for key in ("stdout", "output", "text", "value", "content", "stderr"):
        piece = payload.get(key) if isinstance(payload, dict) else None
        if piece in (None, "", [], {}):
            continue
        parts.append(piece if isinstance(piece, str) else json.dumps(piece, sort_keys=True, default=str))
    body = re.sub(r"\s+", " ", " ".join(parts)).strip()
    if not body:
        return ""
    return hashlib.sha256(body.encode("utf-8", "ignore")).hexdigest()[:16]


def _research_goal_text(goal: str) -> str:
    """Phrase a stuck goal as a question so the research workflow will take it.

    The escalation reaches here with whatever the owner originally typed -- often an imperative
    ("force the claude window out of always-on-top"). research.web only compiles for a question,
    and that is the right gate for the normal path, so the escalation asks the question on the
    run's behalf.
    """
    text = str(goal or "").strip().rstrip("?.!")
    if goal_is_research_question(text):
        return text
    return "how do i " + text[:180]


# 2026-09-11 (§11ar): "what is a monad in functional programming" went to a search engine and came
# back with *Monad (philosophy)*. The knowledge detector below is a ~200-line vocabulary list -- it
# knows "in javascript" and "in kubernetes" but not "in functional programming", and it will always
# not know the next one. Enumerating nouns is an audit, not a guarantee.
#
# The real discriminator is not WHICH subject, it is whether the answer changes over time. A
# definitional or explanatory question about a COMMON noun is answerable from training data;
# time-sensitive questions are already caught by the two signal lists that run first.
_DEFINITIONAL_QUESTION_REGEX = re.compile(
    r"^\s*(?:so[,]?\s+|ok(?:ay)?[,]?\s+|hey[,]?\s+)?"
    r"(?:what(?:['’]s|\s+is|\s+are)\s+(?:an?\s+|the\s+)?(?P<what>.+?)"
    r"|what\s+does\s+(?P<mean>.+?)\s+mean"
    r"|how\s+(?:does|do)\s+(?P<how>.+?)\s+work(?:s)?"
    r")\s*[?.!]?\s*$",
    flags=re.IGNORECASE,
)


def is_definitional_concept_question(goal: str) -> bool:
    """A definition question about a common noun ("what is a monad in functional programming").

    Deliberately NOT a vocabulary list: the subject is whatever the owner typed. Two guards keep it
    honest. The caller checks the real-time and web-search-required signals FIRST, so anything whose
    answer changes over time is already gone. And a subject carrying a capitalised word is left to
    the web, because a proper noun may be a product, company or person this model has never seen --
    a confident wrong answer about one is worse than five links.
    """
    match = _DEFINITIONAL_QUESTION_REGEX.match(str(goal or "").strip())
    if not match:
        return False
    subject = (match.group("what") or match.group("mean") or match.group("how") or "").strip()
    if len(subject) < 3 or len(subject.split()) > 10:
        return False
    return not any(token[:1].isupper() for token in re.findall(r"[A-Za-z][A-Za-z0-9+.#_-]*", subject))


_RESEARCH_QUESTION_REGEX = re.compile(
    r"(?:"
    r"is\s+there\s+(?:a\s+|any\s+)?(?:way|method|means|trick|setting|option|command|script|tool)\b"
    r"|how\s+(?:do|can|would|should|might)\s+(?:i|we|you|one)\b"
    r"|how\s+to\s+\w+"
    r"|what(?:'s|\s+is)\s+the\s+(?:best|right|correct|proper|usual|standard|recommended)\s+way\b"
    r"|can\s+(?:you|i|we)\s+(?:find\s+out|figure\s+out|work\s+out|look\s+up|research)\b"
    r"|why\s+(?:does|do|is|are|won'?t|can'?t|did)\b"
    r")",
    flags=re.IGNORECASE,
)

# NOT anchored to the start of the message. The question that cost five minutes opened with a
# scene-setting clause -- "In Windows, is there a way to force a window..." -- and an anchored
# pattern walks straight past it. People put the question in the middle of the sentence.

# An explicit order beats a question: "how do I open notepad -- just do it" is an order.
_RESEARCH_IMPERATIVE_OVERRIDE = re.compile(
    r"\b(?:just\s+do\s+it|do\s+it\s+now|go\s+ahead\s+and|don'?t\s+(?:search|look\s+it\s+up))\b",
    re.IGNORECASE,
)

# A question about THIS machine and its software wants a researched, specific answer, not a
# recollection. "why does my NVMe drive show the wrong capacity" is not "what is a monad".
_RESEARCH_BEATS_RECALL = re.compile(
    # Allow an adjective or two: "my NVMe drive", "this second monitor", "my main display".
    r"\b(?:my|this)\s+(?:[\w-]+\s+){0,2}?(?:pc|computer|machine|laptop|desktop|drive|disk|window|"
    r"screen|monitor|display|printer|router|server|system|install|setup|keyboard|mouse|card|gpu)\b"
    r"|\.exe\b|\bpowershell\b|\bregistry\b|\bwin32\b|\bhwnd\b|\bgroup\s+policy\b|\bdriver\b",
    re.IGNORECASE,
)


def goal_is_research_question(goal: str) -> bool:
    """Does this goal ask to be TOLD something rather than to have something done?

    Deliberately about the FORM of the sentence, not its subject. "Is there a way to force a
    window out of always-on-top" is about the desktop, and it is still a question -- the words
    "window" and "powershell" are what dragged it onto the desktop_control rail and made it launch
    PowerShell to "investigate".
    """
    text = str(goal or "").strip()
    if not text:
        return False
    if not _RESEARCH_QUESTION_REGEX.search(text):
        return False
    if _RESEARCH_IMPERATIVE_OVERRIDE.search(text):
        return False
    return True


def research_beats_recall(goal: str) -> bool:
    """A question about this machine's own software is researched, not recalled from training."""
    return bool(_RESEARCH_BEATS_RECALL.search(str(goal or "")))


def research_question_core(goal: str) -> str:
    """The searchable question inside a paragraph.

    His message was three sentences: the question, a guess at the answer, and a note about how many
    processes are running. Searching all of that is searching for nothing -- engines match on the
    long tail and return the owner's own phrasing back. Take the clause that carries the question
    and stop at the end of that sentence.
    """
    text = re.sub(r"\s+", " ", str(goal or "").strip())
    match = _RESEARCH_QUESTION_REGEX.search(text)
    if match:
        text = text[match.start():]
    # One sentence only.
    text = re.split(r"(?<=[.?!])\s", text)[0]
    # Drop the interrogative opener so the query reads like a search, not a sentence.
    text = re.sub(
        r"^\s*(?:is\s+there\s+(?:a\s+|any\s+)?(?:way|method|means|trick|setting|option|command|script|tool)\s+to\s+"
        r"|how\s+(?:do|can|would|should|might)\s+(?:i|we|you|one)\s+"
        r"|how\s+to\s+"
        r"|what(?:'s|\s+is)\s+the\s+(?:best|right|correct|proper|usual|standard|recommended)\s+way\s+to\s+"
        r"|can\s+(?:you|i|we)\s+(?:find\s+out|figure\s+out|work\s+out|look\s+up|research)\s+)",
        "", text, flags=re.IGNORECASE)
    return text.strip().rstrip("?.!,")[:120]


def research_query_variants(goal: str) -> List[str]:
    """Several phrasings of one question, because one query is one opinion.

    The eight-second answer came from reading many sources at once. Retrieval is the cheap part:
    each of these costs about half a second, while one more planner round-trip costs twelve.
    """
    core = research_question_core(goal) or re.sub(r"\s+", " ", str(goal or "").strip())[:120]
    variants = ["how to " + core, core]
    lowered = (core + " " + str(goal or "")).lower()
    # Site-scoped queries are where the authoritative answer usually is. Chosen from what the
    # question is about, not bolted on to everything.
    if re.search(r"\b(?:windows|powershell|win32|registry|\.exe|hwnd|dll|explorer)\b", lowered):
        variants.append(core + " site:learn.microsoft.com")
        variants.append(core + " powershell site:stackoverflow.com")
    elif re.search(r"\b(?:python|javascript|typescript|node|react|css|html|git|docker|kubernetes|linux|bash|ssh)\b", lowered):
        variants.append(core + " site:stackoverflow.com")
    else:
        variants.append(core + " how to fix")
    seen, out = set(), []
    for v in variants:
        key = v.strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(v.strip())
    return out[:4]


# 11br: "Show me a binary search tree in python" went to DuckDuckGo and came back as five links.
# A request for code in a named language, or for a snippet/example/implementation, is answered
# by writing the code -- unless it asks for a file, a run, or a project (those are artifacts).
_CODE_LANGUAGES = (
    r"python|javascript|typescript|java|c#|csharp|c\+\+|cpp|c|go|golang|rust|ruby|php|swift|kotlin|"
    r"scala|bash|shell|powershell|sql|html|css|lua|perl|r|matlab|dart|elixir|haskell|zig"
)
_CODE_EXAMPLE_REQUEST_REGEX = re.compile(
    r"(?:\b(?:in|using|with)\s+(?:" + _CODE_LANGUAGES + r")\b"
    r"|\b(?:code|snippet|one-?liner|implementation|example\s+code|pseudo-?code|regex|regular\s+expression)\b"
    r"|\b(?:implement|how\s+(?:do\s+i|to)\s+(?:write|code|implement))\b)",
    re.IGNORECASE,
)
_CODE_ARTIFACT_REQUEST_REGEX = re.compile(
    r"\b(?:save|write\s+(?:it\s+)?to|create\s+(?:a\s+)?(?:file|project|repo|script\s+file)|run\s+(?:it|this|the)|execute|"
    r"install|deploy|\.py\b|\.js\b|\.ts\b|workspace)\b",
    re.IGNORECASE,
)


def is_code_example_request(goal: str) -> bool:
    """A request to SEE code (a language named, or a snippet/example asked for), not to make a file."""
    text = str(goal or "").strip()
    if not text or _CODE_ARTIFACT_REQUEST_REGEX.search(text):
        return False
    return bool(_CODE_EXAMPLE_REQUEST_REGEX.search(text))
