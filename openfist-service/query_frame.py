"""query_frame.py -- 11fu (PLAN 10aw, classes a and c): the request's frame is not the query.

Runs 575 and 576 (2026-12-07): "find the cheapest version of this available on the internet: MacBook Pro M4 Max ..."
went to the search engine whole, and the words that carried the search were "cheapest ... available on the internet",
so the results were flights. The words before the colon are the FRAME (what to do with the subject: find, cheapest,
on the internet); the words after it are the SUBJECT. The subject is the query; a price word in the frame ("cheapest",
"lowest price") is a qualifier and stays; "this", "on the internet", "search the web for" are not search words.

Run 578: the planner sent an http fetch to google.com/search and read what came back -- a page that needs script to
show results -- as "only the landing page". Google's results page is not readable by a plain fetch; Bing's is (the
fast paths already use it), so a Google search URL handed to the browser tools becomes the same search on Bing.

Pure functions; never imports openfist_main.
"""
from __future__ import annotations

import re
from typing import List
from urllib.parse import parse_qs, quote_plus, urlparse

# "<frame>: <subject>". The frame is short and is a frame only when it points at what follows ("this", "the
# following") or names where or how to look ("on the internet", "search", "cheapest"). "Note: ..." and "3:00" are not.
_COLON = re.compile(r"^(?P<frame>[^:\n]{2,140}?)\s*:\s*(?P<subject>\S.*)$", re.S)
_FRAME_CUE = re.compile(
    r"\b(?:this|these|that|those|it|them|the\s+following|following|below|here|internet|web|online|google|bing|"
    r"search|look\s*up|lookup|find|price|prices|pricing|cheapest|cheaper|cheap|lowest|deals?|version|versions|listings?|"
    r"buy|purchase|order)\b|\bfor\s*$", re.I)
# the qualifiers a frame carries into the query, in the words he used
_QUALIFIER = re.compile(
    r"\b(?:cheapest|cheaper|cheap|lowest[\s-]+priced?|lowest\s+price|best\s+(?:price|deal)s?|deals?|on\s+sale|"
    r"discounts?|used|refurbished|reviews?|specs|specifications)\b", re.I)
# where to look is not what to look for
_SCOPE = re.compile(
    r"\b(?:(?:that\s+is\s+|that'?s\s+|which\s+is\s+)?available\s+)?(?:anywhere\s+)?(?:on|from|across|over|in)\s+"
    r"(?:the\s+)?(?:internet|web|net)\b|\bavailable\s+online\s*$", re.I)


def strip_request_frame(text: str) -> str:
    """The subject of a search request, with the frame's qualifiers kept: "cheapest version of this available on the
    internet: MacBook Pro M4 Max" -> "cheapest MacBook Pro M4 Max". Text with no frame comes back unchanged except for
    a scope phrase ("on the internet"), which is never a search word."""
    raw = str(text or "")
    out = raw.strip()
    m = _COLON.match(out)
    if m and not m.group("frame").rstrip()[-1:].isdigit() and not re.match(r"^\s*https?$", m.group("frame"), re.I):
        frame, subject = m.group("frame"), m.group("subject").strip()
        if _FRAME_CUE.search(frame) and len(subject) >= 2:
            quals: List[str] = []
            for q in _QUALIFIER.findall(frame):
                q = " ".join(q.lower().split())
                if q not in quals and q not in subject.lower():
                    quals.append(q)
            out = " ".join(quals + [subject])
    stripped = _SCOPE.sub(" ", out)
    stripped = " ".join(stripped.split()).strip(" ,;")
    return stripped or raw.strip()


_GOOGLE_HOST = re.compile(r"^(?:www\.)?google\.[a-z.]{2,8}$", re.I)


def readable_search_url(url: str) -> str:
    """A Google results URL becomes the same search on Bing (a plain fetch of Google's results page gets a page that
    needs script, run 578). Every other URL is returned unchanged."""
    text = str(url or "")
    try:
        parts = urlparse(text)
    except ValueError:
        return text
    if parts.scheme not in ("http", "https") or not _GOOGLE_HOST.match(parts.hostname or "") or parts.path.rstrip("/") != "/search":
        return text
    q = (parse_qs(parts.query).get("q") or [""])[0].strip()
    if not q:
        return text
    return "https://www.bing.com/search?q=" + quote_plus(q)
