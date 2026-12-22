"""office_docs.py -- 10bh LU5 (REQUIREMENTS 11gf): Office files finished, without a window.

The bench's office class with gemma4 (runs 1218-1242, 1583-1586): a Word document was typed into Word and never saved,
six times of six, and the total of a three-row column was reached twice in six. The host already had the two tools that
do both (`office_read`, `office_write`); what was missing is the road to them. Two requests, each done whole or not taken:

- **a question about a column** ("the total of its Amount column in <path>.xlsx"): one `office_read`; the figure is the
  one the host worked out from the cells, never a model's arithmetic. A column that is not there is said, with the ones
  that are. A question with a condition in it ("where the category is food", "per month") is not taken.
- **a file made** ("Make a Word document at <path>.docx titled ..., with ..."): one model call for the content, decoded
  under that file's schema, then `office_write`, then the file read back. His words that are not in the file send it
  round once more; what is still missing is said. A request that needs anything else (another file, a page, the news, a
  mail, Word itself) is not taken: the planner has it, as before.

Pure but for the ports it is handed; never imports openfist_main.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Dict, List, Optional, Set

from llm_client import extract_json_object

WORKFLOW_FIGURE, WORKFLOW_MAKE = "office.column_figure", "office.make_file"
MODEL_TIMEOUT = 600
SHOWN = 1500

_OFFICE_PATH_RE = re.compile(r"((?:[A-Za-z]:[\\/]|\\\\|~[\\/]|/)[^\"'<>|?*\n]+?\.(docx|xlsx|pptx))\b", re.I)
_ANY_PATH_RE = re.compile(r"(?:\b[A-Za-z]:[\\/]|\\\\[\w.-]+\\|https?://|\bwww\.|(?:^|\s)~?/\w+/)", re.I)


def is_office_path(path: Any) -> bool:
    return bool(re.search(r"\.(?:docx|xlsx|pptx)$", str(path or "").strip(), re.I))


# ============================================================================================ a column's figure
_FIGURES = (("sum", "total", r"totals?|sum|add(?:s|ed)?\s+up|altogether"), ("average", "average", r"average|mean"),
            ("max", "highest value", r"highest|largest|biggest|maximum|max"),
            ("min", "lowest value", r"lowest|smallest|minimum|min"))
_COLUMN_RES = (re.compile(r"\bcolumn\s+(?:called|named)\s+[\"']?(?P<c>[\w$%#&/ .()-]{1,40}?)[\"']?(?=\s+(?:in|of|from|on)\b|[?.!,]|$)", re.I),
               re.compile(r"\b(?:of|in|for|up)\s+(?:its\s+|the\s+|all\s+(?:of\s+)?(?:the\s+)?)?[\"']?(?P<c>[\w$%#&/.()-]+(?:\s+[\w$%#&/.()-]+){0,3}?)[\"']?\s+column\b", re.I),
               re.compile(r"\bcolumn\s+[\"']?(?P<c>[A-Z]{1,2})[\"']?(?![\w])"))
# a condition, a grouping, a change or a second thing to do: not one column's one figure
_NOT_ONE_FIGURE_RE = re.compile(
    r"\b(?:where|whose|which|when|if|except|excluding|without|only|per|each|every|by|between|above|below|over|under|than|"
    r"before|after|since|until|last|first|top|rows?|write|save|add\s+(?!up)|put|insert|create|make|change|update|replace|delete|remove|email|send|chart|"
    r"graph|plot|compare|sort|filter|difference|percent(?:age)?|both|sheet)\b", re.I)


def column_question(goal: Any) -> Optional[Dict[str, str]]:
    """{"path", "column", "figure"} when the whole request is one figure of one column of one .xlsx, else None."""
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    paths = _OFFICE_PATH_RE.findall(text)
    if len(text) > 400 or len(paths) != 1 or paths[0][1].lower() != "xlsx":
        return None
    rest = text.replace(paths[0][0], " ")
    if _ANY_PATH_RE.search(rest):
        return None
    column = next((m for m in (r.search(rest) for r in _COLUMN_RES) if m), None)
    if not column:
        return None
    around = rest[:column.start("c")] + " " + rest[column.end("c"):]      # the column's own name is not an instruction
    asked = [key for key, _, words in _FIGURES if re.search(rf"\b(?:{words})\b", around, re.I)]
    if len(asked) != 1 or _NOT_ONE_FIGURE_RE.search(around) or re.search(r"\bcolumns\b", around, re.I):
        return None
    return {"path": paths[0][0].strip(), "column": column.group("c").strip(), "figure": asked[0]}


def _column_entries(columns: List[Dict[str, Any]], wanted: str) -> List[Dict[str, Any]]:
    name = re.sub(r"\s+", " ", wanted).strip().lower()
    exact = [c for c in columns if str(c.get("column") or "").strip().lower() == name]
    if exact:
        return exact
    letter = [c for c in columns if str(c.get("letter") or "").lower() == name]
    if letter:
        return letter
    near = [c for c in columns if name in str(c.get("column") or "").lower()]
    return near if len({str(c.get("column")).lower() for c in near}) == 1 else []


def figure_answer(ask: Dict[str, str], reply: Dict[str, Any]) -> str:
    """The sentence, from the host's figures."""
    if "columns" not in reply:
        return ""                                          # an older agent: no figures, so no answer from here
    columns = [c for c in reply.get("columns") or [] if isinstance(c, dict)]
    found = _column_entries(columns, ask["column"])
    if not found:
        have = ", ".join(dict.fromkeys(str(c.get("column")) for c in columns)) or "none"
        return f"There is no number column called {ask['column']} in {ask['path']}. Its number columns: {have}."
    label = next(lbl for key, lbl, _ in _FIGURES if key == ask["figure"])
    said = []
    for c in found:
        where = f" on the sheet {c.get('sheet')}" if len(found) > 1 else ""
        n = int(c.get("numbers") or 0)
        line = f"The {label} of the {c.get('column')} column{where} is **{c.get(ask['figure'])}** ({n} number{'' if n == 1 else 's'})."
        if c.get("not_numbers"):
            line += f" {c['not_numbers']} of its cells hold text, not a number, and are not counted."
        if ask["figure"] == "sum" and c.get("total_row") is not None and c["total_row"] != c.get("sum"):
            line += f" The sheet's own total row says {c['total_row']}."
        said.append(line)
    return "\n".join(said)


# ============================================================================================ a file made
_LEAD_RE = re.compile(r"^\s*(?:(?:hey|ok(?:ay)?|openfist|please|can you|could you|would you|will you|i(?:'d| would) like you to|"
                      r"i (?:want|need) you to|go ahead and|just)\b[,:]?\s+)*", re.I)
_MAKE_RE = re.compile(r"^(?:make|create|write|build|generate|prepare|draft|put\s+together|save|set\s+up|start)\b", re.I)
# what the content cannot come from his words alone, or a second thing to do. Read outside the content he gave.
_NEEDS_MORE_RE = re.compile(
    r"\b(?:from|based\s+on|using|summar\w+|research\w*|look\s+up|search\w*|find|latest|current|recent|today'?s|news|weather|"
    r"prices?|screenshots?|pictures?|images?|photos?|charts?|graphs?|convert|copy|copies|same\s+as|like\s+the|template|my\s+(?!team\b)\w+|this\s+(?:chat|conversation|page|"
    r"screen|file)|it\s+(?:in|to|with)\s+(?:word|excel|powerpoint)|(?:open|launch|e-?mail|send|print|upload|attach|share|show|read|run|"
    r"delete|move|rename|install|close|append|edit|update|add\s+to|in\s+(?:microsoft\s+)?(?:word|excel|powerpoint))\b)", re.I)
_AND_THEN_RE = re.compile(r"(?:\bthen\b|\bafterwards\b|\bafter\s+that\b|[.;\n]\s*(?:and\s+)?(?:please\s+)?(?:open|e-?mail|send|print|upload|show|"
                          r"attach|share|delete|move|rename|copy|convert|run|also)\b|\band\s+(?:open|e-?mail|send|print|upload|show)\s+(?:it|me|this|that)\b)", re.I)
# material he does not give, even in the list after a colon: "with: a summary of my last five mails" would be made up
_NOT_GIVEN_RE = re.compile(r"\bsummar(?:y|ies|i[sz]e)\s+(?:of\s+)?(?:my|the|this|that|these)\b|\bmy\s+(?:last|latest|recent|unread|next)\b|"
                           r"\b(?:today'?s|the\s+latest|the\s+current|this\s+week'?s)\s+(?:news|weather|mails?|e-?mails?|prices?|scores?|events?|headlines?)\b", re.I)
_REPLACE_RE = re.compile(r"\b(?:overwrite|replace|replacing|overwriting)\b", re.I)


def make_request(goal: Any) -> Optional[Dict[str, Any]]:
    """{"goal", "path", "kind", "overwrite"} when the whole request is one Office file made from his own words, else None."""
    text = str(goal or "").strip()
    if not text or len(text) > 6000:
        return None
    rest = text[_LEAD_RE.match(text).end():]
    if not _MAKE_RE.match(rest):
        return None
    paths = _OFFICE_PATH_RE.findall(rest)
    if len(paths) != 1:
        return None
    path, suffix = paths[0][0].strip(), paths[0][1].lower()
    without = rest.replace(paths[0][0], " ", 1)
    if _ANY_PATH_RE.search(without) or _NOT_GIVEN_RE.search(without) or _AND_THEN_RE.search(re.sub(r"\"[^\"]*\"", '""', without)):
        return None
    colon = re.search(r":\s", without)
    told = re.sub(r"\"[^\"]*\"", '""', without[:colon.start()] if colon else without)      # quoted text and a list after a colon are content
    told = re.sub(r"\b(?:titled|called|named|entitled)\s+[^,:;\n]+", " ", told, flags=re.I)
    if _NEEDS_MORE_RE.search(told):
        return None
    return {"goal": text, "path": path, "kind": suffix, "overwrite": bool(_REPLACE_RE.search(told))}


_TEXT = {"type": "string"}
SCHEMAS: Dict[str, Dict[str, Any]] = {
    "docx": {"type": "object", "properties": {"title": _TEXT, "paragraphs": {"type": "array", "items": _TEXT}},
             "required": ["title", "paragraphs"]},
    "xlsx": {"type": "object", "properties": {"sheets": {"type": "array", "minItems": 1, "items": {
        "type": "object", "properties": {"name": _TEXT, "rows": {"type": "array", "items": {
            "type": "array", "items": {"type": ["string", "number"]}}}}, "required": ["name", "rows"]}}}, "required": ["sheets"]},
    "pptx": {"type": "object", "properties": {"title": _TEXT, "slides": {"type": "array", "minItems": 1, "items": {
        "type": "object", "properties": {"title": _TEXT, "bullets": {"type": "array", "items": _TEXT}},
        "required": ["title", "bullets"]}}}, "required": ["slides"]},
}
_HOW = {
    "docx": 'a Word document: {"title", "paragraphs"}. The title goes only in "title" (empty when he gave none). Each paragraph is one '
            'string; a line that starts with "# " or "## " is a heading, "- " a bullet point, **words** are bold.',
    "xlsx": 'an Excel workbook: {"sheets": [{"name", "rows"}]}. The first row holds the column names; numbers are numbers, not text. '
            'A total he asks for is a formula over its cells, like "=SUM(B2:B5)" (also AVERAGE, MIN, MAX, COUNT): never add up yourself; its row is labelled "Total".',
    "pptx": 'a PowerPoint presentation: {"slides": [{"title", "bullets"}]}, one entry a slide.',
}
SYSTEM = ("You write the content of one Office file for the owner of this computer, as JSON. The file is {how} Put in exactly what he asks "
          "for, his own words as he wrote them. Never invent names, numbers, dates or items he did not give; when he asks you to write "
          "about a subject, or for points on one, write real ones. No placeholders (\"bullet 1\"), and nothing about how the file was made.")

_PLACEHOLDER_RE = re.compile(r"^[-*\u2022#\s]*(?:bullet|point|item|slide|paragraph|heading|row|text)(?:\s+point)?\s*#?\d+[.:]?$|\blorem ipsum\b|\[(?:insert|your)\b", re.I)
# a piece of his list that says how the file is laid out, not what is in it ("and a total row at the bottom")
_LAYOUT_RE = re.compile(r"\b(?:rows?|bullets?|points?|slides?|columns?|headings?|paragraphs?|sheets?|tables?|total|bold|each|title|layout)\b", re.I)
_COMMON = {"the", "and", "with", "for", "one", "two", "three", "four", "five", "bullet", "bullets", "point", "points", "row", "rows", "column",
           "columns", "slide", "slides", "heading", "headings", "paragraph", "paragraphs", "each", "then", "called", "titled", "named", "that",
           "total", "bold", "title", "sheet", "list", "says", "saying", "table"}


def _words(text: str) -> List[str]:
    out = []
    for w in re.findall(r"\d+(?:[.,]\d+)*(?![^\W_])|[^\W_]+(?:[.'’][^\W_]+)*", text.lower()):
        if re.fullmatch(r"\d+(?:,\d{3})*(?:\.\d+)?", w):
            out.append(f"{float(w.replace(',', '')):.10g}")             # 420.50, 420.5 and 1,200 / 1200 are the same number
        elif len(w) >= 3 or w.isdigit():
            out.append(w)
    return out


def his_words(goal: str, path: str) -> Set[str]:
    """The words that must be in the file: what he quoted, its title, and what follows his first colon."""
    text = goal.replace(path, " ", 1)
    given = re.findall(r"\"([^\"]+)\"", text)
    given += re.findall(r"\b(?:titled|entitled)\s+([^,:;\n\"]+?)(?=,|:|;|\n|\s+with\b|\s+and\b|$)", text, re.I)
    colon = re.search(r":\s", text)
    if colon:
        given += [p for p in re.split(r"[;\n]|,\s|\s+and\s+|\.\s", text[colon.end():]) if not _LAYOUT_RE.search(p)]
    return {w for part in given for w in _words(part)} - _COMMON


def missing_words(wanted: Set[str], text: str) -> List[str]:
    have = set(_words(text))
    return sorted(w for w in wanted if w not in have)


def _args(ask: Dict[str, Any], content: Any) -> Optional[Dict[str, Any]]:
    """`office_write`'s arguments from the model's content; None when it holds nothing to write."""
    if not isinstance(content, dict):
        return None
    keep = {"docx": ("title", "paragraphs"), "xlsx": ("sheets",), "pptx": ("title", "slides")}[ask["kind"]]
    args = {k: content[k] for k in keep if content.get(k) not in (None, "")}
    if not args.get(keep[-1]) and not (ask["kind"] == "docx" and args.get("title")):
        return None
    if ask["kind"] == "docx":
        args.setdefault("paragraphs", [])
    return {"path": ask["path"], **args, "overwrite": bool(ask.get("overwrite"))}


def placeholders(args: Any) -> List[str]:
    if isinstance(args, dict):
        return [p for k, v in args.items() if k != "path" for p in placeholders(v)]
    if isinstance(args, list):
        return [p for v in args for p in placeholders(v)]
    return [args] if isinstance(args, str) and _PLACEHOLDER_RE.search(args.strip()) else []


async def _content(ports: Any, ask: Dict[str, Any], wanted: Set[str]) -> Optional[Dict[str, Any]]:
    messages = [{"role": "system", "content": SYSTEM.replace("{how}", _HOW[ask["kind"]])}, {"role": "user", "content": ask["goal"]}]
    best = None
    for _ in range(2):
        reply = await asyncio.wait_for(ports.chat_json(messages, SCHEMAS[ask["kind"]]), timeout=MODEL_TIMEOUT)
        raw = str(((reply or {}).get("message") or {}).get("content") or (reply or {}).get("content") or "")
        args = _args(ask, extract_json_object(raw))
        left = missing_words(wanted, json.dumps(args, ensure_ascii=False)) if args else sorted(wanted)
        filler = placeholders(args) if args else []
        if args and (best is None or len(left) + len(filler) < best[1]):
            best = (args, len(left) + len(filler))
        if args and not left and not filler:
            break
        messages += [{"role": "assistant", "content": raw[:6000]}, {"role": "user", "content": (
            (("These words of mine are not in it: " + ", ".join(left[:30]) + ". ") if left else "")
            + (("These are placeholders; write the real text: " + ", ".join(filler[:10]) + ". ") if filler else "") + "Give the whole file again."
            if args else "That is not the file's content. Give it again as the JSON asked for.")}]
    return best[0] if best else None


# ============================================================================================ the workflow
def compile_office(goal: str, host_tools_set: Any) -> Optional[Dict[str, Any]]:
    tools = set(host_tools_set or ())
    ask: Optional[Dict[str, Any]] = column_question(goal)
    name, need = WORKFLOW_FIGURE, {"office_read"}
    if ask is None:
        ask, name, need = make_request(goal), WORKFLOW_MAKE, {"office_read", "office_write"}
    if ask is None or (tools and not need <= tools):
        return None
    return {"workflow": name, "evidence": "captured", "terminal": True, "inputs": {k: v for k, v in ask.items() if k != "goal"},
            "steps": [{"tool": "__office__", "args": ask}]}


def _inner(reply: Any) -> Dict[str, Any]:
    r = reply if isinstance(reply, dict) else {}
    for _ in range(3):
        if not isinstance(r.get("result"), dict):
            break
        r = r["result"]
    return r


async def _call(ports: Any, tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """{"ok", ...the tool's answer} or {"ok": False, "why"}: a refused call is an answer, never an exception."""
    try:
        reply = await ports.execute_tool(tool=tool, args=args, timeout_seconds=120)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "why": str(exc)[:300]}
    inner = _inner(reply)
    if isinstance(reply, dict) and reply.get("ok", True) and inner.get("ok", True) and "path" in inner:
        return {**inner, "ok": True}
    why = inner.get("detail") or inner.get("error") or (reply or {}).get("error") or "it gave no reason"
    return {"ok": False, "why": (why if isinstance(why, str) else json.dumps(why))[:300]}


def _out(ok: bool, public: Dict[str, Any], summary: str) -> Dict[str, Any]:
    return {"key": "office", "ok": ok, "result": public, "public": public, "summary": summary}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    ask = dict(raw_step.get("args") or {})
    if workflow.get("workflow") == WORKFLOW_FIGURE:
        read = await _call(ports, "office_read", {"path": ask["path"]})
        if not read["ok"]:
            return _out(False, {"read": ask["path"]}, f"I couldn't read {ask['path']}: {read['why']}")
        said = figure_answer(ask, read)
        return _out(bool(said), {"read": ask["path"], "figure": ask["figure"], "column": ask["column"], "columns": (read.get("columns") or [])[:20]},
                    said or "This PC's host agent is older than this question: restart it, then ask again.")
    wanted = his_words(ask["goal"], ask["path"])
    try:
        args = await _content(ports, ask, wanted)
    except asyncio.TimeoutError:
        return _out(False, {}, "The model didn't finish writing in 10 minutes, so no file was made. Ask again in a minute.")
    if not args:
        return _out(False, {}, "I couldn't write that file: the model gave no content for it. Nothing was made.")
    made = await _call(ports, "office_write", args)
    if not made["ok"]:
        again = " Ask again with the word \"replace\" to write over it." if "already exists" in made["why"] else ""
        return _out(False, {}, f"I didn't make the file: {made['why']}.{again}")
    read = await _call(ports, "office_read", {"path": made["path"]})
    text = str(read.get("text") or made.get("read_back") or "")
    left = missing_words(wanted, text)
    said = f"Made {made['path']}. It reads:\n\n{text[:SHOWN]}" + ("\n\n…" if len(text) > SHOWN else "")
    if left:
        said += "\n\nThese words of yours are not in it: " + ", ".join(left[:20]) + "."
    return _out(True, {"path": made["path"], "bytes": made.get("bytes"), "sha256": made.get("sha256"), "words_missing": left[:20]}, said)
