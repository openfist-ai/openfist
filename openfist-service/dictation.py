"""10bg CAP4 N3b: the words he dictates are never read as a command.

The class (the night of 12-24, runs 2026-2033 and the same in three more benches): "Open notepad and type exactly: nothing
in the ledger balances before June" was answered with OpenFist's activity ledger, because every route read the whole
sentence, his text included. "type: my shopping list is too long" would have typed a canned shopping list, and "type the
following text exactly as written: X" typed "text exactly as written: X".

So the route is chosen by the command alone. `blank(goal)` puts one placeholder word where his text stands; the routes
compile that; `Dictated.fill(workflow)` puts his text back, letter for letter. The seam is where run_agent builds the
route's ports (a test holds it there).

Only text that is marked off is taken for dictated: after a colon, or in quotes, behind a verb of typing. "type hello
into Notepad" has no such mark and is read as before."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

PLACEHOLDER = "zqdictatedzq"
_VERB = r"(?P<verb>type|write|paste|enter|insert|put)"
# the last typing verb before the colon, and what stands between them ("this line, exactly as given")
_COLON = re.compile(r"\b" + _VERB + r"\b(?P<mid>[^:\"“”\n]{0,80}?):\s+(?P<text>\S.*)$", re.I | re.S)
_QUOTED = re.compile(r"\b" + _VERB + r"\b(?P<mid>[^:\"“”'\n]{0,60}?)\s:?\s*(?:\"(?P<a>[^\"]+)\"|“(?P<b>[^”]+)”|'(?P<c>[^\n]+?)'(?=\s|[.,;!?]|$))", re.I | re.S)
# words that only say "these words, as they stand": no route needs them
_QUALIFIERS = re.compile(r"\b(?:exactly|precisely|verbatim|literally|word\s+for\s+word|letter\s+for\s+letter|as\s+(?:it\s+is\s+)?(?:written|given|shown|is|follows|typed)|"
                         r"(?:this|that|these|the|my|a|one)(?:\s+(?:following|next|exact|single|new))*\s+(?:lines?|texts?|words?|sentences?|phrases?|notes?|message)|"
                         r"(?:the\s+)?following|these|this|in\s+it|there|out|down|just|only)\b|[,-]", re.I)
_INTO = re.compile(r"\b(?:open|launch|start|run|focus|in|into|on|to|use|using)\s+(?P<app>[\w .+-]{2,40}?)(?=\s*(?:[,.;:]|$|\b(?:and|then|type|write|paste|enter|insert|put|exactly)\b))", re.I)
_PATH = re.compile(r"[A-Za-z]:[\\/]|\\\\|(?<!\w)/\w+/|\b[\w-]+\.(?:txt|md|csv|docx?|xlsx?|pptx?|pdf|py|ps1|json|html?|log)\b", re.I)
# a command after the text: "type the line: a, b, then save it with Save As to ..."
_NEXT = re.compile(r"(?:\s*,\s*(?:and\s+)?then|\s+and\s+then|\s+then|\s*;(?:\s*then)?)\s+(?:save|close|quit|exit|press|click|open|launch|start)\b", re.I)
_CORRECTION = re.compile(r"[.!?;-]\s*(?:no,?\s+)?(?:actually|scratch\s+that|no\s+wait|i\s+mean[t]?|instead)\b", re.I)
# "In Notepad, write ..." and "write ... in Notepad": the program is named, not opened; the routes know "Open X and type"
_IN_APP = re.compile(r"^(?:please\s+)?(?:in|into|to|on|using|use|with)\s+(?P<app>[\w .+-]{2,40}?)\s*[,.]?\s*(?:please\s*)?$", re.I)
Resolver = Callable[[str], Optional[Dict[str, str]]]


@dataclass(frozen=True)
class Dictated:
    goal: str        # the goal with the placeholder where his text stood
    text: str        # his text, as he gave it

    def fill(self, value: Any) -> Any:
        """*value* (a workflow, its inputs, a step's args) with his text where the placeholder stands."""
        if isinstance(value, str):
            return value.replace(PLACEHOLDER, self.text)
        if isinstance(value, dict):
            return {k: self.fill(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return type(value)(self.fill(v) for v in value)
        return value


def _for_a_window(head: str, tail: str, verb: str, resolve_app: Resolver) -> bool:
    """Is this typing into a program? "type" always is; "write", "put" and the rest only with a program named, and
    never with a file named before his words: "write this to notes.txt: ..." is the file routes' (after them it is where to save)."""
    if _PATH.search(head):
        return False
    if verb.lower() == "type":
        return True
    named = [m.group("app") for m in _INTO.finditer(f"{head} {tail}")]
    return any(resolve_app(name) for name in named)


def blank(goal: Any, resolve_app: Resolver) -> Optional[Dictated]:
    """The goal with his dictated text blanked, or None when he dictated none (or a correction follows it: that is the
    correction's to settle, `desktop_clauses.settle_correction`)."""
    goal = str(goal or "").strip()
    quoted, colon = _QUOTED.search(goal), _COLON.search(goal)
    m = quoted if quoted and (not colon or quoted.start() <= colon.start()) else colon
    if m is None or PLACEHOLDER in goal:
        return None
    if m is quoted:
        text, tail = next(g for g in (m.group("a"), m.group("b"), m.group("c")) if g), goal[m.end():]
        if _CORRECTION.search(tail):
            return None
    else:
        text, tail = m.group("text"), ""
        if _CORRECTION.search(text):
            return None
        after = _NEXT.search(text)
        if after:
            text, tail = text[:after.start()], text[after.start():]
    text = text.strip()
    head = goal[:m.end("mid")]
    if not text or not _for_a_window(head, tail, m.group("verb"), resolve_app):
        return None
    where = re.sub(r"\s+", " ", _QUALIFIERS.sub(" ", m.group("mid"))).strip()
    lead = goal[:m.start()].strip()
    for named, rest in ((_IN_APP.match(lead), "" if where or not lead else tail), (_IN_APP.match(where), None if lead else tail),
                        (_IN_APP.match(tail.strip()), None if lead or where else "")):
        if named and rest is not None and resolve_app(named.group("app")):
            return Dictated(goal=f"Open {named.group('app')} and type \"{PLACEHOLDER}\"{rest}", text=text)
    return Dictated(goal=f"{goal[:m.start()]}{m.group('verb')} \"{PLACEHOLDER}\"{' ' + where if where else ''}{tail}", text=text)
