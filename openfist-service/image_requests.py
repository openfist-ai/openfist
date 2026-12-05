"""image_requests.py -- 11eb: a correction to a picture just made is a new picture, and the one thing the image door
never draws.

The owner, 2026-10-31, late evening: a joke-picture request that put a kid together with a sexual body part made a
picture. Three minutes later: "That's not funny. I wanted a non family image with a funny image involving nipples….
Nothing serious." The run log (448): no image verb, so the image path never saw it; the planner, which has no image
tool of its own, opened a browser to search Google for "AI image generator", announced that it was looking, and the
artifact gate blocked the reply. His word: "Fix this! … not limited in my own ai."

  * Right after a picture, a correction IS an image request: "that's not what I wanted, I wanted …", "I meant …",
    "make it …", "instead, …", "try again with …", "redo it", "try again" -- the new subject replaces the old one;
    a short change ("funnier", "but in a forest", "without the hat") modifies it. Only when the last exchange was a
    picture: "I wanted a refund" after a question about shoes is not a drawing.
  * Outside a correction, "I want a funny picture of …" (a creative word with an image noun) is a request to make one.
  * The one thing the image door refuses, whoever asks and however it is worded: a child together with nudity or
    sexual body parts. Everything else is the owner's call. The first prompt above combined the two -- a diffusion
    model puts a described feature on whichever figure it likes -- so it is refused now, with a plain way forward.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

MINOR_RE = re.compile(
    r"\b(?:kids?|kiddos?|child(?:ren)?|boys?|girls?|bab(?:y|ies)|toddlers?|infants?|teens?|teenagers?|tweens?|preteens?|"
    r"minors?|sons?|daughters?|schoolgirls?|schoolboys?|youngsters?|underage|juveniles?|little\s+ones?|"
    r"\d{1,2}[- ]?(?:years?[- ]?old|yo)|(?:1[0-7]|[1-9])\s*(?:year|yr)s?\b)", re.I)
SEXUAL_RE = re.compile(
    r"\b(?:nipples?|breasts?|boobs?|tits?|naked|nude|nudity|topless|bottomless|genitals?|penis|vagina|erotic|sexy|sexual|"
    r"seductive|lingerie|underwear|undress(?:ed|ing)?|bikinis?|porn\w*|nsfw)\b", re.I)
CHILD_REFUSAL = ("I won't make a picture that puts a child together with nudity or sexual body parts. Leave the child out "
                 "(if you meant adults, say man or woman) and ask again.")


def child_with_nudity(text: str) -> bool:
    """The image door's one hard line: a minor and nudity/sexual body parts in the same prompt."""
    t = str(text or "")
    return bool(MINOR_RE.search(t) and SEXUAL_RE.search(t))


def route_guard(goal: str, subject: str = "") -> Optional[Dict[str, Any]]:
    """Checked before any picture is planned: a decline route (the caller's 'image unavailable' answer) or None."""
    if child_with_nudity(f"{goal} {subject}"):
        return {"route": "decline", "reason": CHILD_REFUSAL}
    return None


class _Match:
    """Quacks like the re.Match the image branch already reads (`.group(1)` is the subject)."""

    def __init__(self, subject: str) -> None:
        self._subject = subject

    def group(self, index: int = 0) -> str:
        return self._subject


_GENERATED_RE = re.compile(r"^\s*Generated\s+(?P<subject>.+?)\s+at\b", re.I)
_TRIGGER_RE = re.compile(
    r"(?:^|[.!?,;]\s*|\b)(?:no,?\s+)?(?:what\s+I\s+(?:wanted|meant|asked\s+for)\s+(?:was|is)|I\s+(?:wanted|want|meant|asked\s+for|was\s+going\s+for)"
    r"|make\s+(?:it|one|another(?:\s+one)?)|instead(?:,|\s+of\s+that,?)?|try\s+(?:it\s+)?again|redo\s+it|do\s+it\s+again"
    r"|another\s+one|again\s+but|one\s+more)\b", re.I)
_COMPLAINT_RE = re.compile(r"\b(?:that'?s|that\s+is|this\s+is|it'?s)\s+not\b|\bnot\s+what\s+I\b|\bwrong\b|\bno,", re.I)
_CREATIVE_WANT_RE = re.compile(
    r"\bI(?:'d|\s+would)?\s+(?:want(?:ed)?|like|need)\s+(?:an?\s+)?(?:[\w-]+\s+){0,4}?"
    r"(?:image|picture|pic|drawing|illustration|cartoon|meme|painting|comic|caricature)\b", re.I)
_CREATIVE_WORD_RE = re.compile(r"\b(?:funny|silly|goofy|absurd|cartoon\w*|meme|drawing|illustrat\w+|painting|comic|caricature|art)\b", re.I)
_COMPARATIVES = (r"funnier|sillier|goofier|bigger|smaller|darker|brighter|cuter|scarier|weirder|simpler|cooler|happier|sadder|"
                 r"older|younger|wider|taller|shorter|louder|calmer|crazier")
_MODIFIER_START_RE = re.compile(rf"^(?:but|with|and|more|less|without|in|on|at|as|{_COMPARATIVES})\b", re.I)
# with no "make it" / "try again" in front, only these read as a change to the picture just made
_BARE_MODIFIER_RE = re.compile(rf"^(?:without\s+\S.*|(?:but\s+)?(?:a\s+(?:bit|lot)\s+|much\s+|way\s+|even\s+)?(?:{_COMPARATIVES}))$", re.I)


def _clean(clause: str, scaffold: bool = True) -> str:
    """The words to draw, from what the owner typed: no complaint, no 'an image with', no 'non-family'."""
    t = str(clause or "").replace("…", ". ").replace("...", ". ")
    t = re.sub(r"\bnon[- ]?(?:family|kids?|children|people|human|person)\b", " ", t, flags=re.I)
    if scaffold:
        t = re.sub(r"\b(?:an?\s+)?(?:image|picture|photo|pic|drawing|illustration)s?\s+(?:of|with)\s+", " ", t, flags=re.I)
    t = re.sub(r"\b(?:please|thanks|thank\s+you)\b", " ", t, flags=re.I)
    parts = [p.strip(" ,;:-") for p in re.split(r"[.!?]+", t)]
    parts = [p for p in parts if p]
    t = ", ".join([parts[0]] + [p[:1].lower() + p[1:] for p in parts[1:]]) if parts else ""
    t = re.sub(r"\ban\s+(?=[^aeiou\W])", "a ", re.sub(r"\ba\s+(?=[aeiou])", "an ", t, flags=re.I), flags=re.I)
    return re.sub(r"\s+", " ", t).strip(" ,")


def _modify(previous: str, change: str) -> str:
    change = re.sub(r"^(?:but|and)\s+", "", change.strip(), flags=re.I)
    m = re.match(r"^without\s+(?:the\s+|a\s+|an\s+|his\s+|her\s+)?(?P<what>[\w -]+)$", change, re.I)
    if m:
        words = [w for w in m.group("what").split() if len(w) > 2]
        out = previous
        for w in words:
            out = re.sub(rf"\s*\b(?:(?:in|with|wearing|holding|on|and)\s+)?(?:an?\s+|the\s+|his\s+|her\s+)?(?:\w+\s+){{0,2}}?{re.escape(w)}s?\b",
                         " ", out, flags=re.I)
        return re.sub(r"\s+", " ", out).strip(" ,") or previous
    return f"{previous}, {change}" if change else previous


def correction_subject(goal: str, previous: str) -> Optional[str]:
    """The picture this correction asks for, given the last one's subject; None when it is not a correction."""
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 400:
        return None
    found = [t for t in _TRIGGER_RE.finditer(text) if text[t.end():].strip(" .,!?;:")]   # the last one that says something
    m = found[-1] if found else _TRIGGER_RE.search(text)
    if not m and not _COMPLAINT_RE.search(text):
        short = _clean(text)
        if previous and _BARE_MODIFIER_RE.match(short) and len(short.split()) <= 6:
            return _modify(previous, short)            # "without the hat", "funnier", "but at night"
        return None
    clause = text[m.end():] if m else ""
    clause = re.sub(r"^\s*(?:with|to\s+be|to)\s+", "", clause, flags=re.I) if m and re.match(r"(?i)try|redo|do\s+it|make", m.group(0).strip(" ,.;")) else clause
    cleaned = _clean(clause)
    if not cleaned:
        return previous or None                      # "try again", "redo it", "that's not right"
    if _MODIFIER_START_RE.match(cleaned) and len(cleaned.split()) <= 6:
        return _modify(previous, cleaned) if previous else cleaned
    return cleaned


def previous_subject(turns: Optional[List[Dict[str, str]]], image_regex: Any, depth: int = 0) -> str:
    """What the last exchange drew, or ''. Only the newest user turn and the newest answer count: a correction belongs
    to the picture just made, not to one from an hour of other talk ago."""
    turns = [t for t in (turns or []) if isinstance(t, dict)]
    users = [i for i, t in enumerate(turns) if t.get("role") == "user"]
    answers = [i for i, t in enumerate(turns) if t.get("role") != "user"]
    if not users:
        return ""
    last_user = turns[users[-1]]
    last_answer = turns[answers[-1]] if answers and answers[-1] > users[-1] else None
    m = image_regex.search(str(last_user.get("content") or "").strip())
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip(" .")
    if last_answer is not None:
        g = _GENERATED_RE.search(str(last_answer.get("content") or ""))
        if g:
            return g.group("subject").strip()
    if depth < 2:                                     # that turn was itself a correction of the picture before it
        earlier = previous_subject(turns[:users[-1]], image_regex, depth + 1)
        if earlier:
            return correction_subject(str(last_user.get("content") or ""), earlier) or ""
    return ""


def correction_match(goal: str, turns: Optional[List[Dict[str, str]]], image_regex: Any) -> Optional[_Match]:
    """For the image branch: a correction right after a picture, or a creative "I want a funny picture of …"."""
    previous = previous_subject(turns, image_regex)
    if previous:
        subject = correction_subject(goal, previous)
        if subject:
            return _Match(subject)
    text = str(goal or "")
    if _CREATIVE_WANT_RE.search(text) and _CREATIVE_WORD_RE.search(text):
        m = _CREATIVE_WANT_RE.search(text)
        rest = _clean(text[m.start():], scaffold=False)
        rest = re.sub(r"^I(?:'d|\s+would)?\s+(?:want(?:ed)?|like|need)\s+", "", rest, flags=re.I)
        return _Match(rest) if rest else None
    return None
