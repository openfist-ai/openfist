"""10bg CAP3 B2: one fact of a JSON page, read by its key, with no model call.

The class (bench browser.extract_fact): "tell me the title of the slideshow in the JSON" took the planner about five model
calls to read one value the page states outright. `asked` reads the question into (key, parent) pairs; `answer` finds each
value in the page the browser shows. A key that is there twice, not at all, or holds a list or an object is a judgment, not
a reading: the caller gets a reason and the planner takes the goal. Pure functions, no I/O."""
from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

MAX_VALUE = 500           # a longer value is a text to sum up, not a fact to quote
_IN_JSON = re.compile(r"\s+(?:in|from|inside)\s+(?:the|that|this|its)\s+json(?:\s+(?:page|document|data|response|file|object|body))?$", re.I)
_KEY = r"(?:[\"'“](?P<{0}q>[^\"'“”]+)[\"'”]|(?P<{0}>[\w-]+(?:\s+[\w-]+){{0,3}}?))"
_PART = re.compile(r"^(?:the\s+|its\s+)?(?:values?\s+(?:of|for)\s+(?:the\s+)?)?" + _KEY.format("key")
                   + r"(?:\s+(?:field|key|value))?(?:\s+(?:of|for|in|from)\s+(?:the\s+|its\s+)?" + _KEY.format("parent")
                   + r"(?:\s+(?:object|section))?)?$", re.I)
# "the first title", "the number of slides", "all titles": a count, a choice or a list, not a key
_JUDGED = re.compile(r"\b(?:first|second|third|last|next|other|number|count|total|sum|average|all|each|every|any|which|how|many|most|least"
                     r"|what|who|whose|why|when|where|whether|if|longest|shortest|highest|lowest|biggest|smallest|largest|latest|newest|oldest|not|or)\b", re.I)


def _words(name: str) -> str:
    """`sampleTitle`, `sample_title` and "sample title" are one name."""
    return " ".join(re.sub(r"[_\W]+", " ", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name))).lower().split())


def asked(items: str) -> Optional[List[List[str]]]:
    """[[key, parent or ""], ...] when the question is for values in the JSON by their keys; else None."""
    text = " ".join(str(items or "").split()).rstrip(" ?.!")
    body = _IN_JSON.sub("", text)
    if body == text:
        return None
    found: List[List[str]] = []
    for part in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", body):
        m = _PART.match(part)
        if not m or (_JUDGED.search(part) and not m.group("keyq")):
            return None
        found.append([m.group("keyq") or m.group("key"), m.group("parentq") or m.group("parent") or ""])
    parent = ""
    for pair in reversed(found):          # "the title and the author of the slideshow": both are the slideshow's
        parent = pair[1] = pair[1] or parent
    return found if all(_words(k) for k, _ in found) else None


class _Pre(HTMLParser):
    """The text of a page that is one <pre> and nothing else: how the browser shows a JSON answer."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth, self.count, self.text, self.other, self.skip = 0, 0, [], False, 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == "pre":
            self.depth, self.count = self.depth + 1, self.count + 1
        elif tag in ("script", "style", "title"):
            self.skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "pre":
            self.depth -= 1
        elif tag in ("script", "style", "title"):
            self.skip -= 1

    def handle_data(self, data: str) -> None:
        if self.depth > 0:
            self.text.append(data)
        elif data.strip() and not self.skip:
            self.other = True


def _once(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    if len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("a key is written twice")
    return dict(pairs)


def document(page: Any) -> Any:
    """The JSON the page shows, numbers kept as they are written; ValueError when it is not a JSON page."""
    text = str(page or "").strip().lstrip("\ufeff")
    if text.startswith("<"):
        reader = _Pre()
        reader.feed(text)
        reader.close()
        if reader.count != 1 or reader.other:
            raise ValueError("the page is not JSON")
        text = "".join(reader.text)
    node = json.loads(text, object_pairs_hook=_once, parse_int=str, parse_float=str)
    if not isinstance(node, (dict, list)):
        raise ValueError("the page is not JSON")
    return node


def _find(node: Any, key: str, parent: str, above: str = "") -> List[Any]:
    """Every value under this key (whose nearest named holder is `parent`, when one is asked for)."""
    hits: List[Any] = []
    if isinstance(node, dict):
        for name, value in node.items():
            if _words(name) == key and (not parent or above == parent):
                hits.append(value)
            hits += _find(value, key, parent, _words(name))
    elif isinstance(node, list):
        for value in node:
            hits += _find(value, key, parent, above)
    return hits


def answer(page: Any, facts: List[List[str]]) -> Tuple[str, List[str]]:
    """('', one sentence per fact), or (why not, [])."""
    try:
        node = document(page)
    except (ValueError, RecursionError):
        return "the page is not JSON that can be read", []
    said: List[str] = []
    for key, parent in facts:
        name = f"{key} of the {parent}" if parent else key
        hits = _find(node, _words(key), _words(parent))
        if len(hits) != 1:
            return f"the JSON has {'no' if not hits else 'more than one'} {name}", []
        value = hits[0]
        if isinstance(value, bool):
            value = "true" if value else "false"
        if not isinstance(value, str) or not value.strip() or len(value) > MAX_VALUE:
            return f"the {name} in the JSON is not one short value", []
        said.append(f"The {name} in the JSON is “{value}”.")
    return "", said
