"""office_files.py -- wishlist H6 (REQUIREMENTS 11fc): read and write Word, Excel and PowerPoint files natively.

The owner, 2026-11-29: "anything the user can do, openfist does it". Office files are the commonest thing a person
reads and makes on a PC, and the host had only `xlsx_text` for reading. Two tools, no dependency required:

- `office_read {path, sheet, max_chars}` -- the text of a .docx (paragraphs, headings marked, tables as rows), an .xlsx
  (every sheet, rows as tab-separated cells, shared strings and inline strings resolved, numbers as written) or a
  .pptx (each slide's text in order, notes included). Read straight from the OOXML zip. An .xlsx also gives `columns`:
  every number column's sum, average, lowest and highest, worked out here (10bh LU5: a model that added three amounts
  said 500.75 and 500.0 for 499.75), a total row left out of the sum.
- `office_write {path, title, paragraphs | sheets | slides, overwrite}` -- a new .docx ("# " / "## " lines become
  headings, "- " lines bullets), .xlsx (one or more sheets of rows; numbers stay numbers) or .pptx (title + bullets
  per slide). "=SUM(B2:B9)" (also AVERAGE, MIN, MAX, COUNT over one range) is a real formula with its value beside it;
  any other text that starts with "=" stays text. Written as minimal, valid OOXML (Word, Excel, PowerPoint and LibreOffice open them), atomically
  (temp file + rename), refusing to overwrite unless asked.

Paths go through the agent's file plane (`file_tools.ctx()`): outside the folders OpenFist uses, the owner's words
or his yes at the permission door decide (11cg, 11fa).
"""
from __future__ import annotations

import datetime
import io
import os
import re
import tempfile
import zipfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape

from pydantic import Field, model_validator

import file_tools as FT
import tool_specs
from job_tools import ToolError

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
S_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
MAX_READ = 400_000
KINDS = (".docx", ".xlsx", ".pptx")


# =================================================================================================== reading
def _xml(z: zipfile.ZipFile, name: str) -> str:
    try:
        return z.read(name).decode("utf-8", "replace")
    except KeyError:
        return ""


def _unescape(text: str) -> str:
    return (text.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'").replace("&amp;", "&"))


def _texts(fragment: str, tag: str) -> str:
    return "".join(_unescape(t) for t in re.findall(rf"<{tag}(?:\s[^>]*)?>([^<]*)</{tag}>", fragment))


def read_docx(z: zipfile.ZipFile) -> str:
    body = _xml(z, "word/document.xml")
    out: List[str] = []
    for block in re.finditer(r"<w:tbl>.*?</w:tbl>|<w:p[ >].*?</w:p>|<w:p/>", body, re.S):
        chunk = block.group(0)
        if chunk.startswith("<w:tbl>"):
            for row in re.findall(r"<w:tr[ >].*?</w:tr>", chunk, re.S):
                cells = [" ".join(_texts(p, "w:t") for p in re.findall(r"<w:p[ >].*?</w:p>", c, re.S)).strip()
                         for c in re.findall(r"<w:tc>.*?</w:tc>", row, re.S)]
                out.append("\t".join(cells))
            continue
        text = _texts(chunk.replace("<w:tab/>", "<w:t>\t</w:t>"), "w:t")
        style = re.search(r'<w:pStyle w:val="([^"]+)"', chunk)
        level = re.match(r"(?i)heading(\d)", style.group(1)) if style else None
        if level and text.strip():
            text = "#" * int(level.group(1)) + " " + text
        elif style and style.group(1).lower().startswith("list") and text.strip():
            text = "- " + text.lstrip("\u2022 ")
        out.append(text)
    return "\n".join(out).strip()


def _col_index(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref or "A")
    n = 0
    for ch in (letters.group(0) if letters else "A"):
        n = n * 26 + (ord(ch) - 64)
    return n - 1


_DATE_FORMATS = set(range(14, 23)) | {45, 47}                 # the built-in ones; 46 is hours that add up


def date_styles(z: zipfile.ZipFile) -> List[bool]:
    """For each cell style of the workbook: is it a date or a time of day. An .xlsx keeps a date as a day count, and only its style
    says so: without this a column of dates had a sum. Elapsed time ([h]:mm) is an amount and stays a number."""
    xml = _xml(z, "xl/styles.xml")
    custom: Dict[int, bool] = {}
    for tag in re.findall(r"<numFmt [^>]*>", xml):
        fid, code = re.search(r'numFmtId="(\d+)"', tag), re.search(r'formatCode="([^"]*)"', tag)
        if fid and code:
            shown = _unescape(code.group(1)).split(";")[0]
            elapsed = re.search(r"\[(?:h+|m+|s+)\]", shown, re.I)
            bare = re.sub(r"\"[^\"]*\"|\\.|\[[^\]]*\]|_.|General", "", shown)
            custom[int(fid.group(1))] = bool(re.search(r"[ymdhs]", bare, re.I)) and not elapsed
    block = re.search(r"<cellXfs[ >].*?</cellXfs>", xml, re.S)
    ids = [int(m) for m in re.findall(r'<xf [^>]*?numFmtId="(\d+)"', block.group(0))] if block else []
    return [custom.get(i, i in _DATE_FORMATS) for i in ids]


def date_text(text: str, since_1904: bool) -> Optional[str]:
    days = _decimal(text)
    if days is None or not 0 <= days < 2958466:                # 9999-12-31: past it Excel shows no date either
        return None
    when = datetime.datetime(1904, 1, 1) if since_1904 else datetime.datetime(1899, 12, 30)
    when += datetime.timedelta(seconds=round(float(days) * 86400))
    if days < 1 and not since_1904:
        return when.strftime("%H:%M:%S")
    return when.strftime("%Y-%m-%d") if when.time() == datetime.time() else when.strftime("%Y-%m-%d %H:%M:%S")


def xlsx_rows(z: zipfile.ZipFile) -> List[Tuple[str, List[Dict[int, Tuple[str, bool]]]]]:
    """[(sheet name, its rows)]; a row is {column index: (text, is it a number)}."""
    shared = [_texts(si, "t") for si in re.findall(r"<si>.*?</si>", _xml(z, "xl/sharedStrings.xml"), re.S)]
    book = _xml(z, "xl/workbook.xml")
    rels = dict(re.findall(r'<Relationship[^>]*Id="([^"]+)"[^>]*Target="([^"]+)"', _xml(z, "xl/_rels/workbook.xml.rels")))
    rels.update({k: v for v, k in re.findall(r'<Relationship[^>]*Target="([^"]+)"[^>]*Id="([^"]+)"', _xml(z, "xl/_rels/workbook.xml.rels"))})
    sheets = re.findall(r'<sheet [^>]*name="([^"]+)"[^>]*r:id="([^"]+)"', book) or re.findall(r'<sheet [^>]*name="([^"]+)"[^>]*\bid="([^"]+)"', book)
    dates, since_1904 = date_styles(z), bool(re.search(r'<workbookPr[^>]*date1904="(?:1|true)"', book))
    out: List[Tuple[str, List[Dict[int, Tuple[str, bool]]]]] = []
    for name, rid in sheets:
        target = rels.get(rid, "")
        part = "xl/" + target.lstrip("/").replace("xl/", "", 1) if target else ""
        xml = _xml(z, part)
        rows: List[Dict[int, Tuple[str, bool]]] = []
        for row in re.findall(r"<row[ >].*?</row>|<row[^>]*/>", xml, re.S):
            cells: Dict[int, Tuple[str, bool]] = {}
            for c in re.finditer(r"<c ([^>]*?)(?:/>|>(.*?)</c>)", row, re.S):
                attrs, inner = c.group(1), c.group(2) or ""
                ref = re.search(r'r="([A-Z]+)\d*"', attrs)
                kind = re.search(r't="([^"]+)"', attrs)
                value = re.search(r"<v>([^<]*)</v>", inner)
                if kind and kind.group(1) == "s" and value:
                    idx = int(value.group(1)) if value.group(1).isdigit() else -1
                    text = shared[idx] if 0 <= idx < len(shared) else ""
                elif kind and kind.group(1) == "inlineStr":
                    text = _texts(inner, "t")
                else:
                    text = _unescape(value.group(1)) if value else ""
                number = bool(value) and (kind is None or kind.group(1) == "n") and _decimal(text) is not None
                style = re.search(r'\bs="(\d+)"', attrs)
                if number and style and int(style.group(1)) < len(dates) and dates[int(style.group(1))]:
                    shown = date_text(text, since_1904)
                    text, number = (shown, False) if shown else (text, number)
                cells[_col_index(ref.group(1)) if ref else len(cells)] = (text, number)
            if cells:
                rows.append(cells)
        out.append((_unescape(name), rows))
    return out


def _decimal(text: str) -> Optional[Decimal]:
    try:
        d = Decimal(str(text).strip())
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _plain(d: Decimal) -> Any:
    """The number as a person writes it: the file's binary noise (79.249999999999996) rounded away, 420 not 420.0."""
    f = round(float(d), 10)
    return int(f) if f == int(f) and abs(f) < 1e15 else f


def sheet_text(sheets: List[Tuple[str, List[Dict[int, Tuple[str, bool]]]]]) -> str:
    out: List[str] = []
    for name, rows in sheets:
        out.append(f"## {name}")
        for cells in rows:
            out.append("\t".join(cells.get(i, ("", False))[0] for i in range(max(cells) + 1)).rstrip("\t"))
    return "\n".join(out).strip()


def read_xlsx(z: zipfile.ZipFile) -> str:
    return sheet_text(xlsx_rows(z))


_TOTAL_ROW_RE = re.compile(r"^(?:(?:grand|sub)[\s-]?)?(?:totals?|sum)\s*:?$", re.I)
MAX_COLUMNS = 60


def number_columns(sheets: List[Tuple[str, List[Dict[int, Tuple[str, bool]]]]]) -> List[Dict[str, Any]]:
    """Each number column's figures, by code. The header is the widest all-text row above the first number; a row that
    calls itself a total is left out and its own figure given as `total_row`."""
    out: List[Dict[str, Any]] = []
    for name, rows in sheets:
        first = next((i for i, r in enumerate(rows) if any(n for _, n in r.values())), None)
        if first is None:
            continue
        above = [(i, sum(1 for t, _ in r.values() if t.strip())) for i, r in enumerate(rows[:first])]
        head = max(above, key=lambda p: (p[1], -p[0]))[0] if any(w for _, w in above) else -1
        header = rows[head] if head >= 0 else {}
        body = rows[head + 1:]
        for col in sorted({c for r in body for c, (_, n) in r.items() if n}):
            values: List[Decimal] = []
            skipped, total_row = 0, None
            for r in body:
                text, number = r.get(col, ("", False))
                if any(_TOTAL_ROW_RE.match(t.strip()) for t, n in r.values() if not n):
                    total_row = _plain(_decimal(text)) if number else total_row
                elif number:
                    values.append(_decimal(text))
                elif text.strip():
                    skipped += 1
            if not values:
                continue
            total = sum(values, Decimal(0))
            entry = {"sheet": name, "column": header.get(col, ("", False))[0].strip() or _col(col), "letter": _col(col),
                     "numbers": len(values), "sum": _plain(total), "average": _plain(total / len(values)),
                     "min": _plain(min(values)), "max": _plain(max(values))}
            if skipped:
                entry["not_numbers"] = skipped
            if total_row is not None:
                entry["total_row"] = total_row
            out.append(entry)
            if len(out) >= MAX_COLUMNS:
                return out
    return out


def pick_sheet(sheets: List[Tuple[str, Any]], sheet: str) -> List[Tuple[str, Any]]:
    wanted = str(sheet or "").strip()
    if not wanted:
        return sheets
    found = [s for s in sheets if s[0].strip().lower() == wanted.lower()]
    if not found:
        raise ToolError(404, f"no sheet named {wanted}; the sheets are: " + ", ".join(s[0] for s in sheets)[:300])
    return found


def read_pptx(z: zipfile.ZipFile) -> str:
    names = sorted((n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)), key=lambda n: int(re.findall(r"\d+", n)[-1]))
    out: List[str] = []
    for i, name in enumerate(names, 1):
        xml = _xml(z, name)
        paras = [_texts(p, "a:t") for p in re.findall(r"<a:p>.*?</a:p>|<a:p [^>]*>.*?</a:p>", xml, re.S)]
        out.append(f"## Slide {i}")
        out.extend(p for p in paras if p.strip())
        notes = _xml(z, name.replace("slides/slide", "notesSlides/notesSlide"))
        note_text = " ".join(t for t in (_texts(p, "a:t") for p in re.findall(r"<a:p>.*?</a:p>", notes, re.S)) if t.strip() and not t.strip().isdigit())
        if note_text:
            out.append(f"(notes) {note_text}")
    return "\n".join(out).strip()


def is_office_path(path: Any) -> bool:
    return Path(str(path)).suffix.lower() in KINDS


def text_of(path: Path) -> Optional[str]:
    """An Office file's text for `file_read`; None for any other file (one only named .docx is read as what it is)."""
    if not (is_office_path(path) and zipfile.is_zipfile(path)):
        return None
    got = read_office(path)
    figures = [f"{c['sheet']}, {c['column']}: {c['numbers']} numbers, sum {c['sum']}, average {c['average']}, lowest {c['min']}, highest {c['max']}"
               for c in got.get("columns") or []]
    return got["text"] + ("\n\n(Number columns, worked out from the cells)\n" + "\n".join(figures) if figures else "")


def refuse_plain_text(path: Any, tool: str) -> None:
    """Plain text under an Office name is a file Word or Excel will not open, and over a real one it destroys it."""
    if is_office_path(path):
        raise ToolError(400, f"{tool} writes plain text, and {Path(str(path)).name} is an Office file: make it with office_write")


def read_office(path: Path, max_chars: int = MAX_READ, sheet: str = "") -> Dict[str, Any]:
    suffix = path.suffix.lower()
    if suffix not in KINDS:
        raise ToolError(400, f"{path.name}: office_read reads .docx, .xlsx and .pptx (a .doc/.xls/.ppt needs converting first)")
    try:
        with zipfile.ZipFile(path) as z:
            sheets = pick_sheet(xlsx_rows(z), sheet) if suffix == ".xlsx" else []
            text = sheet_text(sheets) if suffix == ".xlsx" else {".docx": read_docx, ".pptx": read_pptx}[suffix](z)
    except zipfile.BadZipFile:
        raise ToolError(400, f"{path.name} is not a valid {suffix} file (not an OOXML zip)")
    figures = {"columns": number_columns(sheets)} if suffix == ".xlsx" else {}      # before the text: a long sheet is cut, these are not
    return {"ok": True, "path": str(path), "kind": suffix[1:], "chars": len(text), "truncated": len(text) > max_chars, **figures, "text": text[:max_chars]}


# =================================================================================================== writing
_CT_DEFAULTS = ('<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>')
_ROOT_RELS = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="%s">'
              '<Relationship Id="rId1" Type="%s/officeDocument" Target="%s"/></Relationships>')


def _run(text: str, bold: bool = False) -> str:
    rpr = "<w:rPr><w:b/></w:rPr>" if bold else ""
    return f'<w:r>{rpr}<w:t xml:space="preserve">{escape(text)}</w:t></w:r>'


def docx_bytes(paragraphs: List[str], title: str = "") -> bytes:
    body: List[str] = []
    if title:
        body.append(f'<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr>{_run(title)}</w:p>')
    for line in paragraphs:
        m = re.match(r"^(#{1,3})\s+(.*)$", line)
        if m:
            body.append(f'<w:p><w:pPr><w:pStyle w:val="Heading{len(m.group(1))}"/></w:pPr>{_run(m.group(2))}</w:p>')
        elif re.match(r"^[-*•]\s+", line):
            bullet = _run("• " + re.sub(r"^[-*•]\s+", "", line))
            body.append(f'<w:p><w:pPr><w:pStyle w:val="ListBullet"/></w:pPr>{bullet}</w:p>')
        else:
            parts = re.split(r"(\*\*[^*]+\*\*)", line)
            body.append("<w:p>" + "".join(_run(p[2:-2], True) if p.startswith("**") and p.endswith("**") else _run(p) for p in parts if p) + "</w:p>")
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:styles xmlns:w="%s">' % W_NS
              + '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:rPr><w:sz w:val="22"/></w:rPr></w:style>'
              + "".join(f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{name}"/><w:basedOn w:val="Normal"/>'
                        f'<w:pPr><w:spacing w:before="240" w:after="120"/><w:outlineLvl w:val="{lvl}"/></w:pPr><w:rPr><w:b/><w:sz w:val="{size}"/></w:rPr></w:style>'
                        for sid, name, lvl, size in (("Title", "Title", 0, 48), ("Heading1", "heading 1", 0, 32), ("Heading2", "heading 2", 1, 28), ("Heading3", "heading 3", 2, 24)))
              + '<w:style w:type="paragraph" w:styleId="ListBullet"><w:name w:val="List Bullet"/><w:basedOn w:val="Normal"/><w:pPr><w:ind w:left="360"/></w:pPr></w:style>'
              + "</w:styles>")
    document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{W_NS}" xmlns:r="{R_NS}"><w:body>'
                + "".join(body) + '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
                'w:header="720" w:footer="720" w:gutter="0"/></w:sectPr></w:body></w:document>')
    files = {
        "[Content_Types].xml": ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                                + _CT_DEFAULTS + '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                                '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/></Types>'),
        "_rels/.rels": _ROOT_RELS % (REL_NS, R_NS, "word/document.xml"),
        "word/_rels/document.xml.rels": (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{REL_NS}">'
                                         f'<Relationship Id="rId1" Type="{R_NS}/styles" Target="styles.xml"/></Relationships>'),
        "word/document.xml": document,
        "word/styles.xml": styles,
    }
    return _zip(files)


def _col(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


_NUMBER_RE = re.compile(r"^-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?$")


_FORMULA_RE = re.compile(r"^=\s*(SUM|AVERAGE|MIN|MAX|COUNT)\(\s*([A-Z]{1,3})(\d{1,7})\s*:\s*([A-Z]{1,3})(\d{1,7})\s*\)$", re.I)


def _formula(value: Any, rows: List[Any], here: Tuple[int, int]) -> Optional[Tuple[str, Any]]:
    """("SUM(B2:B4)", its value) for a plain range formula over cells already in the sheet, else None (it stays text:
    a formula that reaches outside the sheet, or anything this cannot work out, is never written as one)."""
    m = _FORMULA_RE.match(value.strip()) if isinstance(value, str) else None
    if not m:
        return None
    name, c1, r1, c2, r2 = m.group(1).upper(), _col_index(m.group(2).upper()), int(m.group(3)), _col_index(m.group(4).upper()), int(m.group(5))
    if (r1 <= here[0] <= r2 and c1 <= here[1] <= c2) or r2 < r1 or c2 < c1 or r1 < 1 or r2 > len(rows):
        return None                                       # its own cell in the range is a circular reference
    values: List[Decimal] = []
    for row in rows[r1 - 1:r2]:
        for v in (row if isinstance(row, (list, tuple)) else [row])[c1:c2 + 1]:
            if isinstance(v, str) and v.strip().startswith("="):
                return None                               # a formula of formulas is not worked out here
            if _is_number(v):
                values.append(_decimal(str(v)))
    if not values and name != "COUNT":
        return None
    total = sum(values, Decimal(0))
    result = {"SUM": lambda: total, "AVERAGE": lambda: total / len(values), "MIN": lambda: min(values), "MAX": lambda: max(values),
              "COUNT": lambda: Decimal(len(values))}[name]()
    return f"{name}({_col(c1)}{r1}:{_col(c2)}{r2})", _plain(result)


def _is_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    return isinstance(value, (int, float)) or (isinstance(value, str) and bool(_NUMBER_RE.match(value.strip()))
                                               and len(value.strip()) < 16 and not re.match(r"^0\d", value.strip()))


def _cell(ref: str, value: Any, formula: Optional[Tuple[str, Any]] = None) -> str:
    if formula:
        return f'<c r="{ref}"><f>{formula[0]}</f><v>{formula[1]}</v></c>'
    if isinstance(value, bool):
        return f'<c r="{ref}" t="b"><v>{1 if value else 0}</v></c>'
    if _is_number(value):
        return f'<c r="{ref}"><v>{str(value).strip()}</v></c>'
    if value is None or value == "":
        return ""
    return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escape(str(value))}</t></is></c>'


def xlsx_bytes(sheets: List[Dict[str, Any]]) -> bytes:
    sheets = sheets or [{"name": "Sheet1", "rows": []}]
    files: Dict[str, str] = {}
    book_sheets, book_rels, overrides = [], [], []
    for i, sheet in enumerate(sheets, 1):
        name = re.sub(r"[\[\]:*?/\\]", " ", str(sheet.get("name") or f"Sheet{i}"))[:31] or f"Sheet{i}"
        rows_xml = []
        rows = sheet.get("rows") or []
        for r, row in enumerate(rows, 1):
            cells = "".join(_cell(f"{_col(c)}{r}", v, _formula(v, rows, (r, c))) for c, v in enumerate(row if isinstance(row, (list, tuple)) else [row]))
            rows_xml.append(f'<row r="{r}">{cells}</row>')
        files[f"xl/worksheets/sheet{i}.xml"] = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="{S_NS}" xmlns:r="{R_NS}">'
                                                f'<sheetData>{"".join(rows_xml)}</sheetData></worksheet>')
        book_sheets.append(f'<sheet name="{escape(name, {chr(34): "&quot;"})}" sheetId="{i}" r:id="rId{i}"/>')
        book_rels.append(f'<Relationship Id="rId{i}" Type="{R_NS}/worksheet" Target="worksheets/sheet{i}.xml"/>')
        overrides.append(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
    n = len(sheets) + 1
    files["xl/workbook.xml"] = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="{S_NS}" xmlns:r="{R_NS}">'
                                f'<sheets>{"".join(book_sheets)}</sheets></workbook>')
    files["xl/_rels/workbook.xml.rels"] = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{REL_NS}">'
                                           + "".join(book_rels) + f'<Relationship Id="rId{n}" Type="{R_NS}/styles" Target="styles.xml"/></Relationships>')
    files["xl/styles.xml"] = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="{S_NS}">'
                              '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
                              '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
                              '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
                              '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
                              '<cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>'
                              '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')
    files["[Content_Types].xml"] = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                                    + _CT_DEFAULTS + '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                                    '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                                    + "".join(overrides) + "</Types>")
    files["_rels/.rels"] = _ROOT_RELS % (REL_NS, R_NS, "xl/workbook.xml")
    return _zip(files)


_THEME = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><a:theme xmlns:a="%s" name="OpenFist"><a:themeElements>'
          '<a:clrScheme name="OpenFist"><a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1><a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1>'
          '<a:dk2><a:srgbClr val="1F2937"/></a:dk2><a:lt2><a:srgbClr val="F3F4F6"/></a:lt2><a:accent1><a:srgbClr val="2563EB"/></a:accent1>'
          '<a:accent2><a:srgbClr val="DC2626"/></a:accent2><a:accent3><a:srgbClr val="059669"/></a:accent3><a:accent4><a:srgbClr val="D97706"/></a:accent4>'
          '<a:accent5><a:srgbClr val="7C3AED"/></a:accent5><a:accent6><a:srgbClr val="0891B2"/></a:accent6><a:hlink><a:srgbClr val="2563EB"/></a:hlink>'
          '<a:folHlink><a:srgbClr val="7C3AED"/></a:folHlink></a:clrScheme><a:fontScheme name="OpenFist"><a:majorFont><a:latin typeface="Calibri"/>'
          '<a:ea typeface=""/><a:cs typeface=""/></a:majorFont><a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont>'
          '</a:fontScheme><a:fmtScheme name="OpenFist"><a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/>'
          '</a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst><a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/>'
          '</a:solidFill></a:ln><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/>'
          '</a:solidFill></a:ln></a:lnStyleLst><a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle>'
          '<a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst><a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill>'
          '<a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>')


def _sp(idx: int, ph: str, x: int, y: int, cx: int, cy: int, paras: List[str], size: int) -> str:
    body = "".join(f'<a:p><a:r><a:rPr lang="en-US" sz="{size}" dirty="0"/><a:t>{escape(p)}</a:t></a:r></a:p>' for p in paras) or "<a:p><a:endParaRPr lang=\"en-US\"/></a:p>"
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{idx}" name="{ph} {idx}"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="{ph}"'
            + ('' if ph == "title" else ' idx="1"') + f'/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr><p:txBody><a:bodyPr/><a:lstStyle/>{body}</p:txBody></p:sp>')


def _shapes(title: str, bullets: List[str]) -> str:
    """A slide's title and body; on the layout, empty: without them there a slide added later, by PowerPoint too, has nowhere to write."""
    return _sp(2, "title", 457200, 274638, 8229600, 1143000, [title] if title else [], 3600) + _sp(3, "body", 457200, 1600200, 8229600, 4525963, bullets, 2400)


def pptx_bytes(slides: List[Dict[str, Any]]) -> bytes:
    slides = slides or [{"title": "", "bullets": []}]
    ns = f'xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}"'
    tree = '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
    files: Dict[str, str] = {
        "ppt/theme/theme1.xml": _THEME % A_NS,
        "ppt/slideMasters/slideMaster1.xml": (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:sldMaster {ns}><p:cSld><p:spTree>{tree}</p:spTree></p:cSld>'
                                              '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" '
                                              'accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/><p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/>'
                                              '</p:sldLayoutIdLst></p:sldMaster>'),
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{REL_NS}">'
                                                         f'<Relationship Id="rId1" Type="{R_NS}/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
                                                         f'<Relationship Id="rId2" Type="{R_NS}/theme" Target="../theme/theme1.xml"/></Relationships>'),
        "ppt/slideLayouts/slideLayout1.xml": (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:sldLayout {ns} type="obj" preserve="1"><p:cSld name="Title and Content">'
                                              f'<p:spTree>{tree}{_shapes("", [])}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>'),
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{REL_NS}">'
                                                         f'<Relationship Id="rId1" Type="{R_NS}/slideMaster" Target="../slideMasters/slideMaster1.xml"/></Relationships>'),
    }
    ids, rels, overrides = [], [f'<Relationship Id="rId1" Type="{R_NS}/slideMaster" Target="slideMasters/slideMaster1.xml"/>',
                                f'<Relationship Id="rId2" Type="{R_NS}/theme" Target="theme/theme1.xml"/>'], []
    for i, slide in enumerate(slides, 1):
        title = str(slide.get("title") or "")
        bullets = [str(b) for b in (slide.get("bullets") or [])]
        shapes = _shapes(title, bullets)
        files[f"ppt/slides/slide{i}.xml"] = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:sld {ns}><p:cSld><p:spTree>{tree}{shapes}</p:spTree></p:cSld>'
                                             '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>')
        files[f"ppt/slides/_rels/slide{i}.xml.rels"] = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{REL_NS}">'
                                                        f'<Relationship Id="rId1" Type="{R_NS}/slideLayout" Target="../slideLayouts/slideLayout1.xml"/></Relationships>')
        ids.append(f'<p:sldId id="{255 + i}" r:id="rId{i + 2}"/>')
        rels.append(f'<Relationship Id="rId{i + 2}" Type="{R_NS}/slide" Target="slides/slide{i}.xml"/>')
        overrides.append(f'<Override PartName="/ppt/slides/slide{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>')
    files["ppt/presentation.xml"] = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:presentation {ns}><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/>'
                                     f'</p:sldMasterIdLst><p:sldIdLst>{"".join(ids)}</p:sldIdLst><p:sldSz cx="9144000" cy="6858000" type="screen4x3"/>'
                                     '<p:notesSz cx="6858000" cy="9144000"/></p:presentation>')
    files["ppt/_rels/presentation.xml.rels"] = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{REL_NS}">' + "".join(rels) + "</Relationships>"
    files["[Content_Types].xml"] = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                                    + _CT_DEFAULTS + '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
                                    '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
                                    '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
                                    '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
                                    + "".join(overrides) + "</Types>")
    files["_rels/.rels"] = _ROOT_RELS % (REL_NS, R_NS, "ppt/presentation.xml")
    return _zip(files)


def _zip(files: Dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", files.pop("[Content_Types].xml"))     # first, as Office likes
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def write_atomic(path: Path, data: bytes, overwrite: bool) -> None:
    if path.exists() and not overwrite:
        raise ToolError(409, f"{path} already exists; say overwrite to replace it", path=str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".openfist-", suffix=path.suffix, dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# =================================================================================================== the tools
def _rename(raw: Any, names: Dict[str, str]) -> Dict[str, Any]:
    """The names models give these arguments (`file_path`, `content`), read as the ones the tool has. A name that is
    already there wins; anything else unknown is still refused."""
    data = dict(raw) if isinstance(raw, dict) else {}
    for old, new in names.items():
        if old in data and data.get(new) is None:
            data[new] = data.pop(old)
    return data


class OfficeReadArgs(tool_specs.ToolArgs):
    path: str
    sheet: str = Field("", description="one sheet of an .xlsx by name; empty: every sheet")
    max_chars: int = Field(MAX_READ, ge=1000, le=2_000_000)

    @model_validator(mode="before")
    @classmethod
    def _shapes(cls, raw: Any) -> Any:
        return _rename(raw, {"file_path": "path"}) if isinstance(raw, dict) else raw


@tool_specs.register("office_read", OfficeReadArgs, "The text of a Word (.docx), Excel (.xlsx) or PowerPoint (.pptx) file: headings, "
                     "paragraphs, tables, every sheet's rows and every number column's sum and average, every slide with its notes.", group="office", read_only=True)
def office_read(a: OfficeReadArgs) -> Dict[str, Any]:
    path = FT.ctx().resolve_read(a.path)
    if not path.is_file():
        raise ToolError(404, f"no file {path}")
    return read_office(path, a.max_chars, a.sheet)


class Slide(tool_specs.ToolArgs):
    title: str = ""
    bullets: List[str] = Field(default_factory=list)


class Sheet(tool_specs.ToolArgs):
    name: str = "Sheet1"
    rows: List[List[Any]] = Field(default_factory=list)


class OfficeWriteArgs(tool_specs.ToolArgs):
    path: str
    title: str = ""
    paragraphs: Optional[List[str]] = Field(None, description="for a .docx: '# ' and '## ' lines are headings, '- ' lines bullets, **bold** spans bold")
    sheets: Optional[List[Sheet]] = Field(None, description="for an .xlsx: one or more sheets of rows; numbers stay numbers")
    slides: Optional[List[Slide]] = Field(None, description="for a .pptx: a title and bullets per slide")
    overwrite: bool = False

    @model_validator(mode="before")
    @classmethod
    def _shapes(cls, raw: Any) -> Any:
        """What models send (runs 1583-1612: `content`, `format`, a document as one string), read as what it means."""
        if not isinstance(raw, dict):
            return raw
        data = _rename(raw, {"file_path": "path"})
        suffix = Path(str(data.get("path") or "")).suffix.lower()
        if str(data.get("format") or "").strip().lower().lstrip(".") == suffix[1:]:
            data.pop("format", None)                      # it repeats the path's own ending
        if suffix == ".docx":
            data = _rename(data, {"content": "paragraphs", "text": "paragraphs"})
            if isinstance(data.get("paragraphs"), str):
                data["paragraphs"] = [ln.rstrip() for ln in data["paragraphs"].strip().splitlines()]
            lines, title = data.get("paragraphs"), str(data.get("title") or "").strip().lower()
            if title and isinstance(lines, list) and lines and re.sub(r"^#{1,3}\s+", "", str(lines[0])).strip().lower() == title:
                data["paragraphs"] = lines[1:]            # the title is not written twice
        elif suffix == ".xlsx" and isinstance(data.get("rows"), list) and data.get("sheets") is None:
            data["sheets"] = [{"rows": data.pop("rows")}]
        return data

    @model_validator(mode="after")
    def _fits(self) -> "OfficeWriteArgs":
        suffix = Path(self.path).suffix.lower()
        if suffix not in KINDS:
            raise ValueError("path must end in .docx, .xlsx or .pptx")
        need = {".docx": "paragraphs", ".xlsx": "sheets", ".pptx": "slides"}[suffix]
        if getattr(self, need) is None:
            raise ValueError(f"a {suffix} file needs {need}")
        return self


@tool_specs.register("office_write", OfficeWriteArgs, "Make a new Word (.docx), Excel (.xlsx) or PowerPoint (.pptx) file from paragraphs, "
                     "sheets of rows, or slides; refuses to replace an existing file unless overwrite is set.", group="office")
def office_write(a: OfficeWriteArgs) -> Dict[str, Any]:
    path = FT.ctx().resolve_write(a.path)
    suffix = path.suffix.lower()
    if suffix == ".docx":
        data = docx_bytes(list(a.paragraphs or []), a.title)
    elif suffix == ".xlsx":
        data = xlsx_bytes([s.model_dump() for s in (a.sheets or [])])
    else:
        slides = [s.model_dump() for s in (a.slides or [])]
        if a.title and slides and not slides[0].get("title"):
            slides[0]["title"] = a.title
        data = pptx_bytes(slides)
    write_atomic(path, data, a.overwrite)
    check = read_office(path, 4000)
    return {"ok": True, "path": str(path), "kind": suffix[1:], "bytes": len(data), "sha256": FT.sha256_bytes(data), "read_back": check["text"][:600]}
