"""office_live.py -- 10bh LU5 (d), (e2) (REQUIREMENTS 11gf): the Word, Excel or PowerPoint document that is open right now.

`office_read` reads a file as it was last saved; what the owner has in front of him has changes that no file holds yet.
`office_open {document, sheet, max_chars}` reads the open document itself, through the object its own window hands out
(`AccessibleObjectFromWindow` with OBJID_NATIVEOM): no focus, no click, no key, nothing saved, nothing changed.

Why that road and not the running-object table (`GetActiveObject`): the table knows one Excel of several, and an Excel
reached through it stayed alive after it was closed (measured 2026-12-22). Here every call has a thread of its own, the
handles are dropped before that thread ends its COM, and the program closes as it always did.

A program that is busy (a cell being edited, a dialog open, still starting) refuses or keeps the caller waiting: it is asked
again for `PATIENCE_SECONDS`, the call has a deadline, and both say so. A scoped key sees only documents saved inside its roots.
"""
from __future__ import annotations

import contextvars
import datetime
import gc
import sys
import threading
import time
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import Field

import file_tools as FT
import office_files as OF
import tool_specs
from job_tools import ToolError

OBJID_NATIVEOM = 0xFFFFFFF0
# top window class -> (app, the document pane's class). PowerPoint's is `mdiClass`; the documented `paneClassDC` was not there (measured 2026-12-22)
APPS = {"XLMAIN": ("excel", ("EXCEL7",)), "OpusApp": ("word", ("_WwG",)), "PPTFrameClass": ("powerpoint", ("mdiClass", "paneClassDC"))}
TITLES = {"excel": "Excel", "word": "Word", "powerpoint": "PowerPoint"}
DEADLINE_SECONDS = 25.0
PATIENCE_SECONDS = 8.0                                                    # an Office that is still starting refuses for its first seconds
MAX_CELLS = 1_000_000
BUSY = "is busy: a cell is being edited or a dialog is open there. Finish that (Enter or Esc), then ask again"
# RPC_E_CALL_REJECTED, RPC_E_SERVERCALL_RETRYLATER, Excel's own VBA_E_IGNORE
_BUSY_CODES = {-2147418111, -2147417846, -2146777998}

# what a name's ending says about its program, so that a question for a deck is never answered with "Excel is busy"
_ENDINGS = {"excel": (".xlsx", ".xlsm", ".xlsb", ".xls", ".csv"), "word": (".docx", ".docm", ".doc", ".rtf"),
            "powerpoint": (".pptx", ".pptm", ".ppt", ".ppsx")}

Cell = Tuple[str, bool]


class Busy(ToolError):
    """The program refused before anything was read or changed: asking again is safe."""

    def __init__(self, app: str):
        super().__init__(409, f"{TITLES[app]} {BUSY}")


def app_of(wanted: str) -> str:
    """The program a document's name belongs to, where the name says it; else ''."""
    name = str(wanted or "").strip().lower()
    return name if name in TITLES else next((app for app, ends in _ENDINGS.items() if name.endswith(ends)), "")


def patient(work: Callable[[], Dict[str, Any]], seconds: float = PATIENCE_SECONDS, pause: float = 0.5) -> Dict[str, Any]:
    """`work`, asked again while the program is busy, for *seconds* at most."""
    until = time.monotonic() + seconds
    while True:
        try:
            return work()
        except Busy:
            if time.monotonic() + pause > until:
                raise
        time.sleep(pause)


# ============================================================================================ values (pure)
def cell_of(value: Any) -> Optional[Cell]:
    """One cell as `office_files` keeps it: (text, is it a number). A date is a date and an error is its name: neither
    is ever added up."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return ("TRUE" if value else "FALSE"), False
    if isinstance(value, datetime.datetime):
        if value.year < 1900:                                             # a time of day alone: Excel's day nought
            return value.strftime("%H:%M:%S"), False
        return (value.strftime("%Y-%m-%d") if value.time() == datetime.time() else value.strftime("%Y-%m-%d %H:%M:%S")), False
    if isinstance(value, (int, float, Decimal)):
        return str(OF._plain(Decimal(str(value)))), True
    return (value if isinstance(value, str) else "#ERROR"), False          # =1/0 comes over as an empty VARIANT, not a value


def rows_of(value: Any, first_column: int = 1) -> List[Dict[int, Cell]]:
    """A range's value (one cell, or rows of cells) as sheet rows keyed by the real column."""
    grid = value if isinstance(value, (tuple, list)) else ((value,),)
    out: List[Dict[int, Cell]] = []
    for line in grid:
        cells = {first_column - 1 + i: c for i, c in enumerate(cell_of(v) for v in line) if c is not None}
        if cells:
            out.append(cells)
    return out


def word_text(raw: Any) -> str:
    """Word's text: a paragraph ends in \\r, a table cell in \\r\\x07 (a row in one more), a line break is \\x0b, a page break \\x0c."""
    text = str(raw or "").replace("\r\x07\r\x07", "\n").replace("\r\x07", "\t").replace("\x07", "\n")
    for old in ("\r", "\x0b", "\x0c"):
        text = text.replace(old, "\n")
    return "".join(ch for ch in text if ch in "\n\t" or ord(ch) >= 32).strip()


def pick(docs: List[Dict[str, Any]], wanted: str) -> Dict[str, Any]:
    """The document he named, else the front-most (`docs` is in the order the windows lie on the screen)."""
    name = str(wanted or "").strip().lower()
    if not name:
        return docs[0]
    if name in TITLES:
        found = [d for d in docs if d["app"] == name]
    else:
        found = ([d for d in docs if name in (d["name"].lower(), d["path"].lower())]
                 or [d for d in docs if name in d["name"].lower()])
    if not found:
        raise ToolError(404, f"no open document called {wanted}; open now: " + ", ".join(d["name"] for d in docs)[:300])
    return found[0]


# ============================================================================================ the windows (Windows only)
def _windows(hidden: bool) -> List[Tuple[str, int]]:  # pragma: no cover - needs a desktop
    """[(app, the document pane's window)], front-most first."""
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes as wt  # noqa: PLC0415
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    user32.EnumWindows.argtypes, user32.EnumChildWindows.argtypes = [proc, wt.LPARAM], [wt.HWND, proc, wt.LPARAM]
    user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = user32.IsHungAppWindow.argtypes = [wt.HWND]

    def class_of(hwnd: Any) -> str:
        buf = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, buf, 64)
        return buf.value
    out: List[Tuple[str, int]] = []

    def top(hwnd: Any, _: Any) -> bool:
        app, panes = APPS.get(class_of(hwnd), ("", ()))
        if app and (hidden or user32.IsWindowVisible(hwnd)) and not user32.IsHungAppWindow(hwnd):
            def child(h: Any, _l: Any) -> bool:
                if class_of(h) in panes:
                    out.append((app, int(h)))
                return True
            user32.EnumChildWindows(hwnd, proc(child), 0)
        return True
    user32.EnumWindows(proc(top), 0)
    return out


def _native(hwnd: int) -> Any:  # pragma: no cover - needs Office
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes as wt  # noqa: PLC0415
    import comtypes.automation as automation  # noqa: PLC0415
    import comtypes.client.dynamic as dynamic  # noqa: PLC0415
    ptr = ctypes.POINTER(automation.IDispatch)()
    ctypes.oledll.oleacc.AccessibleObjectFromWindow(wt.HWND(hwnd), ctypes.c_uint(OBJID_NATIVEOM),
                                                    ctypes.byref(automation.IDispatch._iid_), ctypes.byref(ptr))
    return dynamic.Dispatch(ptr)


def _document(app: str, window: Any) -> Any:
    return window.Parent if app == "excel" else window.Presentation if app == "powerpoint" else window.Document


# ============================================================================================ a presentation
GROUP = 6                                                                 # msoGroup


def items_of(collection: Any) -> List[Any]:
    return [collection.Item(i) for i in range(1, int(collection.Count) + 1)]


def text_ranges(shapes: Any) -> List[List[Any]]:
    """The text of these shapes in order, a line's ranges together: a shape is one, a table's row one per cell, a group its members."""
    out: List[List[Any]] = []
    for shape in items_of(shapes):
        if int(shape.Type) == GROUP:
            out += text_ranges(shape.GroupItems)
        elif shape.HasTable:
            table = shape.Table
            wide = int(table.Columns.Count)
            out += [[table.Cell(r, c).Shape.TextFrame.TextRange for c in range(1, wide + 1)] for r in range(1, int(table.Rows.Count) + 1)]
        elif shape.HasTextFrame:
            out.append([shape.TextFrame.TextRange])
    return out


def notes_ranges(slide: Any) -> List[Any]:
    """The speaker notes' text (a placeholder of the body kind); a slide without notes is not given a notes page by asking."""
    if not slide.HasNotesPage:
        return []
    return [s.TextFrame.TextRange for s in items_of(slide.NotesPage.Shapes.Placeholders) if int(s.PlaceholderFormat.Type) == 2 and s.HasTextFrame]


def slide_text(slide: Any, number: int) -> str:
    """One slide as `office_read` gives a saved one."""
    lines = ["\t".join(word_text(r.Text) for r in line) for line in text_ranges(slide.Shapes)]
    notes = " ".join(t for t in (word_text(r.Text) for r in notes_ranges(slide)) if t)
    return "\n".join([f"## Slide {number}", *(t for t in lines if t.strip()), *([f"(notes) {notes}"] if notes else [])])


def _showing(window: Any) -> int:
    """The number of the slide in front of him; 0 where no one slide is (the sorter, the master)."""
    try:
        return int(window.View.Slide.SlideIndex)
    except Exception:  # noqa: BLE001
        return 0


def _deck(window: Any, deck: Any, wanted: int) -> Tuple[str, Dict[str, Any]]:
    count, showing = int(deck.Slides.Count), _showing(window)
    extra = {"slides": count, "showing": showing}
    if not wanted:
        return "\n".join(slide_text(deck.Slides.Item(i), i) for i in range(1, count + 1)), extra
    number = showing if wanted < 0 else wanted
    if not 1 <= number <= count:
        raise ToolError(404, "no one slide is showing in PowerPoint now: name its number" if wanted < 0 else f"there is no slide {number} in {deck.Name}: it has {count}")
    return slide_text(deck.Slides.Item(number), number), {**extra, "slide": number}


def _facts(app: str, doc: Any) -> Dict[str, Any]:
    path = str(doc.FullName or "") if str(doc.Path or "") else ""        # never saved: the name stands where a path would
    return {"app": app, "name": str(doc.Name), "path": path, "saved": bool(path) and bool(doc.Saved)}


def _sheets(book: Any, wanted: str) -> Tuple[List[Tuple[str, List[Dict[int, Cell]]]], List[str], bool]:
    """(the sheets read, every sheet's name, was a sheet too big to read whole)."""
    pages = [book.Worksheets.Item(i) for i in range(1, int(book.Worksheets.Count) + 1)]
    names = [str(p.Name) for p in pages]
    chosen = OF.pick_sheet(list(zip(names, pages)), wanted)
    out, cut, left = [], False, MAX_CELLS
    for name, page in chosen:
        used = page.UsedRange
        wide, tall = int(used.Columns.Count), int(used.Rows.Count)
        if wide * tall > left:                                            # a figure over half a column would be a wrong figure
            out.append((name, []))
            cut = True
            continue
        left -= wide * tall
        out.append((name, rows_of(used.Value(), int(used.Column))))
    return out, names, cut


def _is_busy(exc: BaseException) -> bool:
    codes = {getattr(exc, "hresult", None), getattr(exc, "winerror", None), *(a for a in getattr(exc, "args", ()) if isinstance(a, int))}
    return bool(codes & _BUSY_CODES)


def opened(windows: List[Tuple[str, int]], native: Callable[[int], Any],
           may_see: Callable[[Dict[str, Any]], bool], wanted: str = "") -> Tuple[List[Dict[str, Any]], List[Any]]:
    """(each open document's facts, (its object, its window's)), front-most first. `Busy` when a refusing program may hold
    the one that is wanted: the program its name belongs to with nothing else open, or, unnamed, the one in front (the
    document behind it is not the one he means)."""
    docs: List[Dict[str, Any]] = []
    objects: List[Any] = []
    asked, busy = app_of(wanted), ""
    for app, hwnd in windows:
        try:
            window = native(hwnd)
            doc = _document(app, window)
            facts = _facts(app, doc)
        except Exception as exc:  # noqa: BLE001 - a pane with no document (Protected View, a start screen) is not one he has open
            if _is_busy(exc) and not busy and asked in ("", app) and not (docs and not asked):
                busy = app
            continue
        if any(d["app"] == app and (d["name"], d["path"]) == (facts["name"], facts["path"]) for d in docs) or not may_see(facts):
            continue                                                      # one document in two windows or panes
        docs.append(facts)
        objects.append((doc, window))
    if busy and not (any(d["app"] == asked for d in docs) if asked else docs and str(wanted or "").strip()):
        raise Busy(busy)
    return docs, objects


def collect(windows: List[Tuple[str, int]], native: Callable[[int], Any], wanted: str, sheet: str, max_chars: int,
            may_see: Callable[[Dict[str, Any]], bool], slide: int = 0) -> Dict[str, Any]:
    """The reading itself; the windows and their objects are handed in, so a test needs no Office."""
    docs, objects = opened(windows, native, may_see, wanted)
    if not docs:
        return {"ok": True, "open": [], "text": "", "chars": 0, "truncated": False}
    chosen = pick(docs, wanted)
    doc, window = objects[docs.index(chosen)]
    if slide and chosen["app"] != "powerpoint":
        raise ToolError(400, f"{chosen['name']} has no slides: it is open in {TITLES[chosen['app']]}")
    extra: Dict[str, Any] = {}
    try:
        if chosen["app"] == "excel":
            sheets, names, cut = _sheets(doc, sheet)
            extra = {"sheets": names, "active_sheet": str(doc.ActiveSheet.Name), "columns": OF.number_columns(sheets)}
            if cut:
                extra["too_big"] = f"a sheet with more than {MAX_CELLS} cells was left out: name a smaller one with `sheet`"
            text = OF.sheet_text(sheets)
        elif chosen["app"] == "powerpoint":
            text, extra = _deck(window, doc, slide)
        else:
            text = word_text(doc.Content.Text)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        if _is_busy(exc):
            raise Busy(chosen["app"]) from None
        raise ToolError(500, f"{chosen['name']} is open but could not be read: {type(exc).__name__} {str(exc)[:200]}") from None
    return {"ok": True, **chosen, "open": docs, "chars": len(text), "truncated": len(text) > max_chars, **extra, "text": text[:max_chars]}


class NoAnswer(ToolError):
    """The deadline passed; the thread may still be waiting for the program."""


_READING = threading.Lock()


def _on_own_thread(work: Callable[[], Dict[str, Any]], seconds: float = DEADLINE_SECONDS) -> Dict[str, Any]:
    """`work` on a thread with COM of its own, its handles dropped before COM ends there. One at a time: a program that
    never answers holds one thread, not one more with every question."""
    if not _READING.acquire(blocking=False):
        raise ToolError(409, "Word, Excel or PowerPoint is still answering the question before this one; ask again in a moment")
    box: Dict[str, Any] = {}

    def body() -> None:
        com = None
        try:
            try:
                import comtypes as com  # noqa: PLC0415
                com.CoInitializeEx(com.COINIT_APARTMENTTHREADED)
            except ImportError:
                com = None
            try:
                box["value"] = work()
            except ToolError as exc:
                box["error"] = ToolError(exc.status, exc.detail)          # without its traceback, which holds the handles
            except Exception as exc:  # noqa: BLE001
                box["error"] = ToolError(500, f"{type(exc).__name__}: {str(exc)[:200]}")
        finally:
            gc.collect()
            if com is not None:
                com.CoUninitialize()
            _READING.release()
    # the caller's key goes with it: a new thread's context starts empty, and an empty one means the owner's key
    thread = threading.Thread(target=contextvars.copy_context().run, args=(body,), name="office-open", daemon=True)
    thread.start()
    thread.join(seconds)
    if "error" in box:
        raise box["error"]
    if "value" not in box:
        raise NoAnswer(409, f"Word, Excel or PowerPoint {BUSY}")
    return box["value"]


# ============================================================================================ the tool
class OfficeOpenArgs(tool_specs.ToolArgs):
    document: str = Field("", description="its name or path, or 'excel' / 'word' / 'powerpoint'; empty: the one in front")
    sheet: str = Field("", description="one sheet of a workbook by name; empty: every sheet")
    slide: int = Field(0, ge=-1, description="one slide of a presentation by number; -1: the one showing; 0: every slide")
    max_chars: int = Field(OF.MAX_READ, ge=1000, le=2_000_000)
    hidden: bool = Field(False, description="also documents whose window is not shown")


def _may_see(facts: Dict[str, Any]) -> bool:
    """The owner's own agent reads what is on his screen; a scoped key only what is saved inside its roots."""
    if FT.ctx().caller() == "owner":
        return True
    try:
        return bool(facts["path"]) and bool(FT.ctx().resolve_read(facts["path"]))
    except ToolError:
        return False


@tool_specs.register("office_open", OfficeOpenArgs, "The Word, Excel or PowerPoint document that is open now, as it stands on the screen, unsaved changes "
                     "too: its text, every number column's sum and average, which slide is showing, and what else is open. Touches no window.", group="office", read_only=True)
def office_open(a: OfficeOpenArgs) -> Dict[str, Any]:
    if not sys.platform.startswith("win"):
        raise ToolError(400, "open documents can be read only on Windows; read the saved file with office_read")
    return _on_own_thread(lambda: patient(lambda: collect(_windows(a.hidden), _native, a.document, a.sheet, a.max_chars, _may_see, a.slide)))
