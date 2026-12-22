"""office_edit.py -- 10bh LU5 (e1) (REQUIREMENTS 11gf): a change made in the Word or Excel document that is open now.

`office_edit` writes through the object the document's own window hands out (`office_live`): no focus, no click, no key.
Exactly one kind of change a call:

- `rows` -- under a sheet's last row; above it when that row is a total, whose plain range formula then covers them too;
- `cells` -- {"B5": 42}; a cell that holds something is written over only with `overwrite`, and its old content returned;
- `text` -- paragraphs at the end of a Word document;
- `find` + `replace_with` -- every occurrence in a Word document's main text.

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


# ============================================================================================ the tool
class OfficeEditArgs(tool_specs.ToolArgs):
    document: str = Field("", description="its name or path; empty: the one in front in the program the change is for")
    sheet: str = Field("", description="one sheet of a workbook by name; empty: the one showing")
    rows: List[List[Value]] = Field(default_factory=list, max_length=1000, description="Excel: rows to add under the last one, above a total row")
    cells: Dict[str, Value] = Field(default_factory=dict, max_length=1000, description='Excel: {"B5": 42}')
    text: str = Field("", max_length=200_000, description="Word: paragraphs to add at the end")
    find: str = Field("", max_length=250, description="Word: a text to replace everywhere, with replace_with")
    replace_with: Optional[str] = Field(None, max_length=250)
    overwrite: bool = Field(False, description="cells: write over what a cell holds")
    hidden: bool = Field(False, description="also documents whose window is not shown")

    @model_validator(mode="after")
    def _one_kind(self) -> "OfficeEditArgs":
        kinds = [k for k in ("rows", "cells", "text", "find") if getattr(self, k)]
        if len(kinds) != 1:
            raise ValueError("send exactly one of rows, cells, text or find (with replace_with)")
        if (kinds[0] == "find") != (self.replace_with is not None):
            raise ValueError("find and replace_with go together")
        if self.rows and not all(any(str(v) != "" for v in r) for r in self.rows):
            raise ValueError("a row is empty")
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
    app = "excel" if a.rows or a.cells else "word"
    docs, objects = OL.opened([w for w in windows if w[0] == app], native, may_change)
    if not docs:
        raise ToolError(404, f"no document is open in {app.capitalize()} that can be changed")
    chosen = OL.pick(docs, a.document)
    doc = objects[docs.index(chosen)]
    try:
        if app == "excel":
            page = _page(doc, a.sheet)
            done = {"sheet": str(page.Name), **(add_rows(page, a.rows, begin) if a.rows else set_cells(page, a.cells, a.overwrite, begin))}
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
            raise ToolError(409, f"{app.capitalize()} {OL.BUSY}") from None
        raise ToolError(500, f"{chosen['name']} could not be changed: {type(exc).__name__} {str(exc)[:200]}. Look at it before trying again") from None
    # `file`, never `path`: nothing was made or written on disk, and a `path` counts as a file made
    return {"ok": True, "app": app, "name": chosen["name"], "file": chosen["path"], "autosave": autosave, **done, "open": docs}


@tool_specs.register("office_edit", OfficeEditArgs, "Change the Word or Excel document that is open now, without touching its window: rows added, cells set, "
                     "text added at the end, a text replaced. Read back, never saved: its owner saves it.", group="office")
def office_edit(a: OfficeEditArgs) -> Dict[str, Any]:
    if not sys.platform.startswith("win"):
        raise ToolError(400, "open documents can be changed only on Windows")
    late, begun = threading.Event(), threading.Event()

    def begin() -> None:
        if late.is_set():                                                 # the caller was already told that nothing was changed
            raise ToolError(409, "too late")
        begun.set()
    try:
        return OL._on_own_thread(lambda: change(OL._windows(a.hidden), OL._native, a, _may_change, begin))
    except OL.NoAnswer as exc:
        late.set()
        raise ToolError(409, f"{exc.detail}. " + ("It stopped answering in the middle of the change: look at the document before trying again"
                                                  if begun.is_set() else "Nothing was changed")) from None
