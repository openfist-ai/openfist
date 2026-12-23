"""office_edit.py -- 10bh LU5 (e1), (e2) (REQUIREMENTS 11gf): a change made in the Word, Excel or PowerPoint document that is open now.

`office_edit` writes through the object the document's own window hands out (`office_live`): no focus, no click, no key.
Exactly one kind of change a call:

- `rows` -- under a sheet's last row; above it when that row is a total, whose plain range formula then covers them too;
- `cells` -- {"B5": 42}; a cell that holds something is written over only with `overwrite`, and its old content returned;
- `text` -- paragraphs at the end of a Word document;
- `slides` -- slides with a title and bullets, in the look of the ones there, at the end or `after` a slide of a presentation;
- `find` + `replace_with` -- every occurrence in a Word document's main text, or in a presentation's slides and notes.

Nothing is saved: the file on disk stays as it was until its owner saves it (or AutoSave does, which the answer says). In
Word one Ctrl+Z takes the whole change back; Excel keeps no undo for a program's change, so the old content is returned.
What was written is read back from the document. A formula goes in as one only when it is a plain range (SUM, AVERAGE, MIN,
MAX, COUNT); any other text that Excel would take for a formula stays text.
"""
from __future__ import annotations

import re
import sys
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from pydantic import Field, model_validator

import file_tools as FT
import office_files as OF
import office_live as OL
import tool_specs
from job_tools import ToolError

_REF_RE = re.compile(r"^\$?([A-Z]{1,3})\$?([1-9]\d{0,6})$", re.I)
_OWN_RANGE_RE = re.compile(r"^=([A-Z]+)\((\$?[A-Z]{1,3}\$?\d+):(\$?[A-Z]{1,3}\$?)(\d+)\)$", re.I)
Value = Union[int, float, str]


# ============================================================================================ values (pure)
def entry(value: Any) -> Any:
    """What the cell is given: a number as a number, a plain range formula as one, other text as if it were typed --
    except text that would become some other formula, which is kept as text by Excel's own mark for that."""
    if OF._is_number(value):
        return float(value)
    text = str(value)
    if OF._FORMULA_RE.match(text.strip()):
        return text.strip()
    return "'" + text if text.lstrip()[:1] in ("=", "+", "-", "@") else text


def _filled(used: Any) -> Tuple[List[Tuple[int, Dict[int, OL.Cell]]], int]:
    """([(the row's number on the sheet, its cells)] for each row that holds something, the first column in use)."""
    if int(used.Columns.Count) * int(used.Rows.Count) > OL.MAX_CELLS:
        raise ToolError(400, f"that sheet has more than {OL.MAX_CELLS} cells: name the cells to write with `cells`")
    value, top, left = used.Value(), int(used.Row), int(used.Column)
    grid = value if isinstance(value, (tuple, list)) else ((value,),)
    rows = [(top + i, found[0]) for i, line in enumerate(grid) for found in [OL.rows_of((line,), left)] if found]
    return rows, min((min(cells) for _, cells in rows), default=0)


# ============================================================================================ Excel
def _page(book: Any, sheet: str) -> Any:
    pages = [book.Worksheets.Item(i) for i in range(1, int(book.Worksheets.Count) + 1)]
    names = [str(p.Name) for p in pages]
    wanted = str(sheet or "").strip() or str(book.ActiveSheet.Name)
    page = OF.pick_sheet(list(zip(names, pages)), wanted)[0][1]
    if bool(page.ProtectContents):
        raise ToolError(409, f"the sheet {page.Name} is protected: unprotect it first (Review, Unprotect Sheet)")
    return page


def _now(page: Any, ref: str) -> str:
    cell = OL.cell_of(page.Range(ref).Value())
    return cell[0] if cell else ""


def add_rows(page: Any, rows: List[List[Any]], begin: Callable[[], None]) -> Dict[str, Any]:
    filled, first_col = _filled(page.UsedRange)
    n, total_at = len(rows), 0
    at = filled[-1][0] + 1 if filled else 1
    if len(filled) > 1 and any(OF._TOTAL_ROW_RE.match(t.strip()) for t, number in filled[-1][1].values() if not number):
        total_at, at = filled[-1][0], filled[-2][0] + 1
    total_cells = sorted(filled[-1][1]) if total_at else []
    begin()
    if total_at:
        page.Range(f"{at}:{at + n - 1}").Insert()
    for i, row in enumerate(rows):
        for j, value in enumerate(row):
            if str(value) != "":
                page.Range(f"{OF._col(first_col + j)}{at + i}").Value2 = entry(value)
    out: Dict[str, Any] = {"first_row": at, "rows": [[_now(page, f"{OF._col(first_col + j)}{at + i}") for j in range(len(row))]
                                                      for i, row in enumerate(rows)]}
    if total_at:
        totals = {}
        for col in total_cells:
            cell = page.Range(f"{OF._col(col)}{total_at + n}")
            formula = _OWN_RANGE_RE.match(str(cell.Formula or ""))
            if formula and int(formula.group(4)) == at - 1:             # it ended on the last row there was: now on the last there is
                cell.Formula = f"={formula.group(1)}({formula.group(2)}:{formula.group(3)}{at + n - 1})"
            if str(cell.Formula or "").startswith("="):
                totals[f"{OF._col(col)}{total_at + n}"] = _now(page, f"{OF._col(col)}{total_at + n}")
        out["total_row"] = {"row": total_at + n, "formulas": totals}
    return out


def set_cells(page: Any, cells: Dict[str, Any], overwrite: bool, begin: Callable[[], None]) -> Dict[str, Any]:
    refs = {}
    for ref, value in cells.items():
        m = _REF_RE.match(str(ref).strip())
        if not m:
            raise ToolError(400, f"{ref} is not a cell: use a letter and a row, like B5")
        refs[f"{m.group(1).upper()}{m.group(2)}"] = value
    before = {ref: str(page.Range(ref).Formula or "") for ref in refs}
    held = [f"{ref} ({old[:40]})" for ref, old in before.items() if old]
    if held and not overwrite:
        raise ToolError(409, f"already filled: {', '.join(held[:10])}; send overwrite to write over it. Nothing was changed")
    begin()
    for ref, value in refs.items():
        if str(value) == "":
            page.Range(ref).ClearContents()
        else:
            page.Range(ref).Value2 = entry(value)                         # Value takes an argument, so it cannot be set by name
    return {"before": {r: b for r, b in before.items() if b}, "cells": {ref: _now(page, ref) for ref in refs}}


# ============================================================================================ Word
def _word_change(doc: Any, change: Callable[[], None]) -> None:
    """The change as one step of Word's own undo list."""
    undo = doc.Application.UndoRecord
    undo.StartCustomRecord("OpenFist")
    try:
        change()
    finally:
        undo.EndCustomRecord()


def add_text(doc: Any, text: str, begin: Callable[[], None]) -> Dict[str, Any]:
    raw = str(doc.Content.Text or "")
    said = text.strip("\r\n").replace("\r\n", "\n").replace("\n", "\r")
    lead = "" if raw in ("", "\r") or raw.endswith("\r\r") else "\r"
    begin()
    _word_change(doc, lambda: doc.Content.InsertAfter(lead + said))
    now = OL.word_text(doc.Content.Text)
    if not now.endswith(OL.word_text(said)):
        raise ToolError(500, f"the text was sent to {doc.Name}, but its end does not read like it: look at the document")
    return {"added": OL.word_text(said), "tail": now[-400:]}


def replace_text(doc: Any, find: str, new: str, begin: Callable[[], None]) -> Dict[str, Any]:
    before = str(doc.Content.Text or "").lower().count(find.lower())
    if not before:
        raise ToolError(404, f"\"{find}\" is not in {doc.Name}. Nothing was changed")
    begin()
    # FindText, MatchCase, WholeWord, Wildcards, SoundsLike, AllWordForms, Forward, Wrap (stop), Format, ReplaceWith, Replace (all)
    _word_change(doc, lambda: doc.Content.Find.Execute(find.replace("^", "^^"), False, False, False, False, False, True, 0, False,
                                                       new.replace("^", "^^"), 2))
    after = str(doc.Content.Text or "").lower().count(find.lower())
    kept = new.lower().count(find.lower()) * before                      # "Ann" -> "Anna" still holds "Ann"
    if after > kept:
        raise ToolError(500, f"{after - kept} of the {before} places in {doc.Name} still read \"{find}\": look at the document")
    return {"replaced": before, "tail": OL.word_text(doc.Content.Text)[-400:]}


# ============================================================================================ PowerPoint
# a layout's placeholders: a title (centred too); a body or an object; the slide number, the footer, the date
TITLE_KINDS, BODY_KINDS, SMALL_KINDS = {1, 3}, {2, 7}, {13, 15, 16}


def _places(shapes: Any) -> Tuple[List[Any], List[Any], int]:
    """(the title placeholders, the ones bullets go in, how many more would stay empty: a subtitle, a picture)."""
    kinds = [(int(s.PlaceholderFormat.Type), s) for s in OL.items_of(shapes.Placeholders)]
    return [s for k, s in kinds if k in TITLE_KINDS], [s for k, s in kinds if k in BODY_KINDS], sum(k not in TITLE_KINDS | BODY_KINDS | SMALL_KINDS for k, _ in kinds)


def _layout(deck: Any, at: int, bullets: bool) -> Any:
    """The look of the new slide: that of the nearest slide before it with one title and one body (or a title alone for no
    bullets), else the first such layout the presentation has."""
    def fits(places: Tuple[List[Any], List[Any], int], bodies: int, spare: bool) -> bool:
        return len(places[0]) == 1 and len(places[1]) == bodies and (spare or not places[2])
    near = [deck.Slides.Item(i).CustomLayout for i in range(at - 1, 0, -1)]
    layouts = near + OL.items_of((near[0].Design.SlideMaster if near else deck.SlideMaster).CustomLayouts)
    known = [(x, _places(x.Shapes)) for x in layouts]
    for bodies, spare in ([(1, False), (1, True)] if bullets else [(0, False), (1, False), (0, True), (1, True)]):
        found = next((x for x, places in known if fits(places, bodies, spare)), None)
        if found is not None:
            return found
    raise ToolError(409, f"no layout in {deck.Name} has a title and one text box to write in. Nothing was changed")


def add_slides(deck: Any, slides: List[OF.Slide], after: Optional[int], begin: Callable[[], None]) -> Dict[str, Any]:
    count = int(deck.Slides.Count)
    if after is not None and after > count:
        raise ToolError(404, f"there is no slide {after} in {deck.Name}: it has {count}. Nothing was changed")
    first = (count if after is None else after) + 1
    looks = {kind: _layout(deck, first, kind) for kind in {bool(s.bullets) for s in slides}}      # once a kind: a scan of the deck
    begin()
    deck.Application.StartNewUndoEntry()
    for i, slide in enumerate(slides):
        titles, bodies, _ = _places(deck.Slides.AddSlide(first + i, looks[bool(slide.bullets)]).Shapes)
        if slide.title:
            titles[0].TextFrame.TextRange.Text = _one_line(slide.title)
        if slide.bullets:
            bodies[0].TextFrame.TextRange.Text = "\r".join(_one_line(b) for b in slide.bullets)
    read = [OL.slide_text(deck.Slides.Item(first + i), first + i) for i in range(len(slides))]
    for slide, text in zip(slides, read):
        if not {t for t in map(_one_line, [slide.title, *slide.bullets]) if t} <= set(text.split("\n")):   # a footer may be there too
            raise ToolError(500, f"slides were added to {deck.Name}, but they do not read like what was sent: look at the presentation")
    return {"first_slide": first, "added": "\n".join(read), "slides": int(deck.Slides.Count)}


def _one_line(text: Any) -> str:
    return " ".join(OL.word_text(text).split())


def replace_in_slides(deck: Any, find: str, new: str, begin: Callable[[], None]) -> Dict[str, Any]:
    places = []
    for slide in OL.items_of(deck.Slides):
        for r in [r for line in OL.text_ranges(slide.Shapes) for r in line] + OL.notes_ranges(slide):
            n = str(r.Text or "").lower().count(find.lower())
            places += [(r, n)] if n else []
    if not places:
        raise ToolError(404, f"\"{find}\" is not in {deck.Name}. Nothing was changed")
    begin()
    deck.Application.StartNewUndoEntry()
    done = 0
    for whole, n in places:                                              # Replace changes one place a call: the next is after it
        after = 0
        for _ in range(n):
            got = whole.Replace(find, new, after, False, False)
            if not got:
                break
            done, after = done + 1, int(got.Start) + int(got.Length) - 1
    wanted = sum(n for _, n in places)
    if done != wanted:
        raise ToolError(500, f"{done} of the {wanted} places in {deck.Name} were replaced: look at the presentation")
    return {"replaced": done}


# ============================================================================================ the tool
class OfficeEditArgs(tool_specs.ToolArgs):
    document: str = Field("", description="its name or path; empty: the one in front in the program the change is for")
    sheet: str = Field("", description="one sheet of a workbook by name; empty: the one showing")
    rows: List[List[Value]] = Field(default_factory=list, max_length=1000, description="Excel: rows to add under the last one, above a total row")
    cells: Dict[str, Value] = Field(default_factory=dict, max_length=1000, description='Excel: {"B5": 42}')
    text: str = Field("", max_length=200_000, description="Word: paragraphs to add at the end")
    slides: List[OF.Slide] = Field(default_factory=list, max_length=40, description='PowerPoint: slides to add, [{"title", "bullets": [...]}]')
    after: Optional[int] = Field(None, ge=0, description="slides: the number of the slide they go after (0: first); empty: at the end")
    find: str = Field("", max_length=250, description="Word or PowerPoint: a text to replace everywhere, with replace_with")
    replace_with: Optional[str] = Field(None, max_length=250)
    overwrite: bool = Field(False, description="cells: write over what a cell holds")
    hidden: bool = Field(False, description="also documents whose window is not shown")

    @model_validator(mode="after")
    def _one_kind(self) -> "OfficeEditArgs":
        kinds = [k for k in ("rows", "cells", "text", "slides", "find") if getattr(self, k)]
        if len(kinds) != 1:
            raise ValueError("send exactly one of rows, cells, text, slides or find (with replace_with)")
        if (kinds[0] == "find") != (self.replace_with is not None):
            raise ValueError("find and replace_with go together")
        if self.rows and not all(any(str(v) != "" for v in r) for r in self.rows):
            raise ValueError("a row is empty")
        if not all(_one_line(s.title) or any(map(_one_line, s.bullets)) for s in self.slides):
            raise ValueError("a slide is empty")
        if self.after is not None and not self.slides:
            raise ValueError("after goes with slides")
        return self


def _may_change(facts: Dict[str, Any]) -> bool:
    if FT.ctx().caller() == "owner":
        return True
    try:
        return bool(facts["path"]) and bool(FT.ctx().resolve_write(facts["path"]))
    except ToolError:
        return False


def change(windows: List[Tuple[str, int]], native: Callable[[int], Any], a: OfficeEditArgs,
           may_change: Callable[[Dict[str, Any]], bool], begin: Callable[[], None] = lambda: None) -> Dict[str, Any]:
    """The change itself; the windows and their objects are handed in, so a test needs no Office."""
    apps = ("excel",) if a.rows or a.cells else ("word",) if a.text else ("powerpoint",) if a.slides else ("word", "powerpoint")
    docs, objects = OL.opened([w for w in windows if w[0] in apps], native, may_change, a.document)
    if not docs:
        raise ToolError(404, f"no document is open in {' or '.join(OL.TITLES[x] for x in apps)} that can be changed")
    chosen = OL.pick(docs, a.document)
    doc, app = objects[docs.index(chosen)][0], chosen["app"]
    try:
        if app == "excel":
            page = _page(doc, a.sheet)
            done = {"sheet": str(page.Name), **(add_rows(page, a.rows, begin) if a.rows else set_cells(page, a.cells, a.overwrite, begin))}
        elif app == "powerpoint":
            if bool(doc.Final):
                raise ToolError(409, f"{chosen['name']} is marked as final (File, Info, Protect Presentation)")
            done = add_slides(doc, a.slides, a.after, begin) if a.slides else replace_in_slides(doc, a.find, str(a.replace_with), begin)
        else:
            if int(doc.ProtectionType) != -1:
                raise ToolError(409, f"{chosen['name']} is protected against changes (Review, Restrict Editing)")
            done = add_text(doc, a.text, begin) if a.text else replace_text(doc, a.find, str(a.replace_with), begin)
        try:
            autosave = bool(doc.AutoSaveOn)
        except Exception:  # noqa: BLE001 - an Office without AutoSave has no such property
            autosave = False
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        if OL._is_busy(exc):
            raise ToolError(409, f"{OL.TITLES[app]} {OL.BUSY}") from None
        raise ToolError(500, f"{chosen['name']} could not be changed: {type(exc).__name__} {str(exc)[:200]}. Look at it before trying again") from None
    # `file`, never `path`: nothing was made or written on disk, and a `path` counts as a file made
    return {"ok": True, "app": app, "name": chosen["name"], "file": chosen["path"], "autosave": autosave, **done, "open": docs}


@tool_specs.register("office_edit", OfficeEditArgs, "Change the Word, Excel or PowerPoint document that is open now, without touching its window: rows added, cells set, "
                     "text added at the end, slides added, a text replaced. Read back, never saved: its owner saves it.", group="office")
def office_edit(a: OfficeEditArgs) -> Dict[str, Any]:
    if not sys.platform.startswith("win"):
        raise ToolError(400, "open documents can be changed only on Windows")
    late, begun = threading.Event(), threading.Event()

    def begin() -> None:
        if late.is_set():                                                 # the caller was already told that nothing was changed
            raise ToolError(409, "too late")
        begun.set()
    try:
        return OL._on_own_thread(lambda: OL.patient(lambda: change(OL._windows(a.hidden), OL._native, a, _may_change, begin)))      # only a refusal before `begin` is asked again
    except OL.NoAnswer as exc:
        late.set()
        raise ToolError(409, f"{exc.detail}. " + ("It stopped answering in the middle of the change: look at the document before trying again"
                                                  if begun.is_set() else "Nothing was changed")) from None
