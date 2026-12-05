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
from typing import Any, Dict, List, Optional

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
    if words[0] in _INTERROGATIVES:
        return False
    if any(w in _ACTION_WORDS and w not in _INTERROGATIVES for w in words):
        return False
    return True



def _echo_words(t: str) -> List[str]:
    return re.sub(r"[^a-z0-9 ]+", " ", str(t or "").lower()).split()


def response_echoes_goal(response: str, goal: str) -> bool:
    """11br: "So that's how it goes." -> the model answered "So that's how it goes." and the verifier
    scored it 1/1. Repeating the request is not answering it, whatever the criteria say."""
    r, g = _echo_words(response), _echo_words(goal)
    if not r or not g:
        return False
    if r == g:
        return True
    # The goal plus at most two words of padding ("Sure! So that's how it goes.") is still an echo.
    return len(r) <= len(g) + 2 and " ".join(g) in " ".join(r)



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
        with sqlite3.connect(str(db_path)) as conn:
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
        text = _RESULT_TRAILER_RE.sub("", str(content or "")).strip()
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


