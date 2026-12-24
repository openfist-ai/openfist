"""Conversation: what is small talk, what is an echo, and what the last turns were.

Extracted from openfist_main.py in 11br (the sixth seam). Everything here is pure or takes the
database path as an argument; it never imports openfist_main.

  * detect_conversational_goal(): the regex list plus the structural rule -- a short utterance
    with no question and no action word is conversation, not a goal for the planner.
  * response_echoes_goal(): repeating the request is not answering it.
  * recent_conversation_turns() / format_recent_turns(): the last user/assistant turns of the
    chat a goal continues, minus the scoreboard and the trace, so a follow-up is answered in the
    sense the conversation gives it.
"""
from __future__ import annotations

import os
import re
import sqlite3
import sqlite_conn
from typing import Any, Dict, List, Optional

from env_settings import scrub_env_display

# --- Conversational fast-path detection ---
_CONVERSATIONAL_PATTERNS = [
    re.compile(r"^(hi|hello|hey|howdy|good\s+(morning|afternoon|evening)|greetings)[\s,.!?]*$", re.IGNORECASE),
    re.compile(r"^(thanks|thank\s+you|thx|ty|cheers)[\s,.!?]*$", re.IGNORECASE),
    re.compile(r"^(yes|no|yeah|nah|sure|ok|okay|yep|nope)[\s.!?]*$", re.IGNORECASE),
    re.compile(r"^how\s+are\s+(?:you|we|things)[\s\w,.!?]*$", re.IGNORECASE),
    re.compile(r"^what('s|\s+is)\s+up[\s,.!?]*$", re.IGNORECASE),
    re.compile(r"^(good|great|fine|awesome|cool)[\s.!?]*$", re.IGNORECASE),
    re.compile(r"^(hello|hey|hi)[,.]?\s+how\s+are\s+(we|you)[\s\w,.!?]*$", re.IGNORECASE),
    re.compile(r"^(goodbye|bye|see\s+you|later|good\s+night)[\s,.!?]*$", re.IGNORECASE),
]


# 11br: the regex list above knew "thank you" but not "Thank you very much.", "Thank you. Thank
# you.", "So that's how it goes." or "You" -- each of which became a full agent run (one echoed
# the words back and scored 1/1; one hit the refusal-recovery re-prompt and told the owner he had
# "instructed me to call a tool"). The structural rule: a short utterance with no question and
# no action word is conversation. Action words are the one list to maintain; a new pleasantry
# needs no new regex.
_ACTION_WORDS = frozenset("""
open close start stop run launch kill quit restart show find search look get fetch list read write
make create generate build draw render design send email post upload download save export print
check tell explain describe compare summarize summarise translate convert calculate compute count
play pause resume record screenshot capture click type press scroll navigate go visit browse
install update upgrade remove delete move copy rename edit fix debug test deploy analyze analyse
what why how when where who which whose whom is are does do can could would should will
help please remember forget learn teach remind schedule set turn enable disable change
""".split())
# 10bg CAP4 N3 (run 1914): "Cancel the reminder about the chimney" was small talk, and answered "Done". An order opens with its verb.
_ORDER_WORDS = frozenset("cancel add put take clear empty cross tick unschedule snooze zip sort merge combine join split order buy book call pay reply mute unmute lock restore undo "
                         "rotate resize crop flip mirror shrink enlarge scale compress reduce extract strip halve".split())      # CAP4 N4: "Rotate <name>.png to the left" was asked to upload it
_INTERROGATIVES = frozenset("what why how when where who which whose whom is are does do can could would should will".split())
_SMALL_TALK_MAX_WORDS = 6


# 11ce.3: "hi there, how are you today?" fell through every pattern (the "there," between the greeting and the
# question) and became a documents lookup. A greeting is a prefix, not a shape: strip it and judge the rest.
_GREETING_WORDS = r"^(?:hi|hello|hey|howdy|yo|greetings|good\s+(?:morning|afternoon|evening))"
_GREETING_NAMES = ("there", "all", "everyone", "again", "openfist")
_GREETING_CACHE: dict = {}


def _greeting_prefix_re() -> "re.Pattern[str]":
    """The greeting prefix, with the owner's own name(s) from OPENFIST_OWNER_NAME (11eu: no person's name is built in;
    "Alex, Alex Doe" in .env lets "hey Alex, ..." read as a greeting)."""
    owner = os.getenv("OPENFIST_OWNER_NAME", "").strip()
    rx = _GREETING_CACHE.get(owner)
    if rx is None:
        names = list(_GREETING_NAMES) + [re.escape(n).replace("\\ ", r"\s+") for n in re.split(r"[,;]\s*", owner) if n.strip()]
        rx = re.compile(_GREETING_WORDS + r"(?:\s+(?:" + "|".join(names) + r"))?[\s,.!]*", re.IGNORECASE)
        _GREETING_CACHE[owner] = rx
    return rx


def detect_conversational_goal(goal: str) -> bool:
    """Return True if the goal is simple conversation not requiring planning."""
    clean = goal.strip()
    if not clean or len(clean) > 200:
        return False
    rest = _greeting_prefix_re().sub("", clean, count=1).strip()
    if rest != clean and not rest:
        return True
    if any(p.search(clean) or (rest and p.search(rest)) for p in _CONVERSATIONAL_PATTERNS):
        return True
    if "?" in clean:
        return False
    words = [w.strip("'") for w in re.findall(r"[a-z']+", (rest or clean).lower())]   # judge what follows the greeting
    if not words or len(words) > _SMALL_TALK_MAX_WORDS:
        return False
    # An interrogative in the middle of a statement ("so that's how it goes") is not a question;
    # one that opens the sentence ("how do I ...") is.
    if words[0] in _INTERROGATIVES or (words[0] in _ORDER_WORDS and words[1:2] not in (["care"], ["it"], ["your"], ["that"])):
        return False
    if any(w in _ACTION_WORDS and w not in _INTERROGATIVES for w in words):
        return False
    return True



def _echo_words(t: str) -> List[str]:
    return re.sub(r"[^a-z0-9 ]+", " ", str(t or "").lower()).split()


# 10at row B (run 567, 2026-12-06): "Done: <his whole pasted note>" + "Actions: ..." got past the echo gate, because the
# run's own report lines made the reply longer than the request. A status word in front and the run's report lines
# after are not an answer either.
ECHO_LONG_WORDS = 12           # a request this long is never restated as a report (render_desktop_summary keeps to it)
_STATUS_LEAD_RE = re.compile(r"^\s*(?:done|completed?|finished|sure|ok(?:ay)?|got it|all set|not done)\s*[:.!,\-\u2014]\s*", re.I)
_REPORT_LINE_RE = re.compile(r"^\s*(?:(?:actions?|observed|evidence|results?|steps?)\s*:|verifier note\b|>\s*\*\*blocked)", re.I)


def _echo_test(r: List[str], g: List[str]) -> bool:
    if not r or not g:
        return False
    if r == g:
        return True
    # The goal plus at most two words of padding ("Sure! So that's how it goes.") is still an echo.
    return len(r) <= len(g) + 2 and " ".join(g) in " ".join(r)


def response_echoes_goal(response: str, goal: str) -> bool:
    """11br: "So that's how it goes." -> the model answered "So that's how it goes." and the verifier
    scored it 1/1. Repeating the request is not answering it, whatever the criteria say."""
    g = _echo_words(goal)
    if _echo_test(_echo_words(response), g):
        return True
    if len(g) < ECHO_LONG_WORDS:
        return False           # "Done: open notepad" + "Actions: app_launch (ok)" is the desktop report, not an echo
    body = "\n".join(ln for ln in str(response or "").splitlines() if not _REPORT_LINE_RE.match(ln))
    return _echo_test(_echo_words(_STATUS_LEAD_RE.sub("", body, count=1)), g)



# 10at row C (runs 566 and 567, 2026-12-06): the owner pasted his notes (1,772 characters, "The plan is in D:\openfist:
# ...") and OpenFist executed them: 57 steps, a file named "D:\openfist:", and "Done: <the note>". A long paste that
# carries no request of its own is material: ask what to do with it, and act on nothing.
MATERIAL_MIN_CHARS = 600
_IMPERATIVES = (
    r"open|close|find|search|look|show|tell|give|get|make|create|write|draft|summari[sz]e|read|check|fix|run|start|stop|"
    r"restart|install|uninstall|update|upgrade|delete|remove|move|rename|copy|save|send|post|play|pause|set|turn|add|"
    r"put|explain|translate|compare|list|review|analy[sz]e|use|using|work|resume|continue|implement|build|do|go|remind|"
    r"schedule|watch|take|download|upload|print|type|paste|keep|remember|note|plan|research|rewrite|edit|change|"
    r"convert|clean|tidy|organi[sz]e|sort|merge|split|reply|respond|answer|draw|generate|compose|leverag(?:e|ing)|"
    r"try|retry|book|buy|order|call|email|text|message|ask|proofread|polish|format|extract|pull|push|commit|deploy|"
    r"test|debug|verify|confirm|cancel|enable|disable|connect|disconnect|launch|kill|load|unload|help|brief|"
    r"rotate|resize|crop|flip|mirror|shrink|enlarge|scale|compress|reduce|strip|halve|"
    r"translate|rate|grade|score|critique|improve|shorten|expand|outline|transcribe")
_ASK_START_RE = re.compile(
    r"^[\s\"'(\[]*(?:(?:please|pls|kindly|hey|hi|ok(?:ay)?|so|now|then|also|openfist)\b[,:!.]?\s*)*"
    r"(?:(?:can|could|would|will|should|may)\s+(?:you|we|i)\b|i(?:'d|\s+would)?\s+(?:like|want|need)\b|let'?s\b|"
    r"(?:what|who|whom|whose|when|where|why|how|which|is|are|am|was|were|do|does|did|have|has)\b|"
    r"(?:" + _IMPERATIVES + r")\b)", re.I)


def pasted_material(goal: str) -> bool:
    """True for a long paste with no request of its own: neither its opening sentence nor a short last line asks
    for anything. "summarize this: <note>" and "<note>\n\nsummarize it" are requests; "The plan is in ...: <note>"
    is not."""
    text = str(goal or "").strip()
    if len(text) < MATERIAL_MIN_CHARS:
        return False
    first = re.split(r"(?<=[.!?])\s+|:\s|\n", text, maxsplit=1)[0]
    if _ASK_START_RE.match(first):
        return False
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    last = lines[-1] if lines else ""
    if len(lines) > 1 and len(last) <= 200 and _ASK_START_RE.match(last):
        return False
    return True


def material_question(goal: str) -> str:
    n = len(str(goal or "").strip())
    return (f"That reads like a note you pasted ({n:,} characters) rather than a request, so I have not acted on it. "
            "Tell me what to do with it and paste it after a colon, for example \u201csummarize this: \u2026\u201d, "
            "\u201csave this as a note: \u2026\u201d or \u201cwork on this: \u2026\u201d.")


RECENT_TURNS_LIMIT = 6
RECENT_TURN_MAX_CHARS = 500
_RESULT_TRAILER_RE = re.compile(r"\n---\s*\n\*\*Results:.*", re.DOTALL)


def recent_conversation_turns(db_path: Any, conversation_id: Optional[str], goal: str,
                              limit: int = RECENT_TURNS_LIMIT) -> List[Dict[str, str]]:
    """11br: the last few user/assistant turns of the chat this goal continues, oldest first.
    The current goal (already stored by the UI) is dropped; the result trailer and execution
    trace are stripped from answers so the model sees the answer, not the scoreboard."""
    conv_id = str(conversation_id or "").strip()
    if not conv_id:
        return []
    try:
        with sqlite_conn.connect(str(db_path)) as conn:
            rows = conn.execute(
                "SELECT role, content FROM messages WHERE conversation_id=? AND role IN ('user','ai_result') "
                "ORDER BY id DESC LIMIT ?", (conv_id, limit + 1),
            ).fetchall()
    except Exception:
        return []
    rows = list(reversed(rows))
    if rows and rows[-1][0] == "user" and str(rows[-1][1] or "").strip() == str(goal or "").strip():
        rows = rows[:-1]
    turns: List[Dict[str, str]] = []
    for role, content in rows[-limit:]:
        text = scrub_env_display(_RESULT_TRAILER_RE.sub("", str(content or ""))).strip()   # 11fu d: the .env shown in the chat never rides into the next prompt
        if not text:
            continue
        if len(text) > RECENT_TURN_MAX_CHARS:
            text = text[:RECENT_TURN_MAX_CHARS].rstrip() + " ..."
        turns.append({"role": "user" if role == "user" else "assistant", "content": text})
    return turns


def user_turns_only(turns: Optional[List[Dict[str, str]]]) -> List[Dict[str, str]]:
    """The owner's side of the recent conversation. 11bt.2: an earlier assistant answer is not a
    source -- the document-backed synthesizer copied a wrong one verbatim -- and it is not evidence
    for a URL either."""
    return [t for t in (turns or []) if isinstance(t, dict) and t.get("role") == "user"]


def format_recent_turns(turns: Optional[List[Dict[str, str]]]) -> str:
    if not turns:
        return ""
    return "\n".join(f"{'User' if t.get('role') == 'user' else 'Assistant'}: {t.get('content', '')}" for t in turns)


