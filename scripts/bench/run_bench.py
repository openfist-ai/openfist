#!/usr/bin/env python3
"""
OpenFist benchmark runner — objective, repeatable, programmatic.

Runs every task in tasks.json against the live stack N times and records, per run:
  success (postcondition checked by code, never by an LLM), wall time, steps, tool calls,
  LLM calls / prompt tokens / completion tokens (from /api/runs/{id}/usage), timeouts.

Usage (run ON the host PC, with the stack up and the host-control agent running):
  python scripts/bench/run_bench.py                      # all tasks, 3 repeats
  python scripts/bench/run_bench.py --repeats 5 --only desktop.notepad_type files.*
  python scripts/bench/run_bench.py --label "after-json-mode"

Outputs: scripts/bench/results/<timestamp>-<label>.json and .md (a table you can paste anywhere).
Compare two result files:  python scripts/bench/run_bench.py --compare A.json B.json

Environment:
  OPENFIST_URL              default http://127.0.0.1:8080
  OPENFIST_HOST_CONTROL_URL default http://127.0.0.1:8091
  OPENFIST_HOST_CONTROL_API_KEY
  OPENFIST_HOST_FILE_ROOT   the host agent's file root (bench files go under <root>/bench)
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import socket
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import openclaw_agent  # noqa: E402  (10bg OC1: the head-to-head's one way to call OpenClaw)
import plain_agent  # noqa: E402  (10bn PS2: the same model alone, in a plain tool loop)
import leftovers  # noqa: E402  (10bk NT2: no test leaves a window or a tab behind)


class _Resp:
    def __init__(self, status: int, data: bytes):
        self.status_code = status
        self._data = data

    def json(self) -> Any:
        return json.loads(self._data.decode("utf-8") or "null")

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}: {self._data[:300]!r}")


class _TimeoutException(Exception):
    pass


_TOKEN_CACHE: Dict[str, str] = {}


def _local_api_token() -> str:
    if "token" in _TOKEN_CACHE:
        return _TOKEN_CACHE["token"]
    token = os.getenv("OPENFIST_LOCAL_API_TOKEN", "").strip()
    if not token:
        env_file = Path(__file__).resolve().parents[2] / ".env"
        try:
            for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("OPENFIST_LOCAL_API_TOKEN="):
                    token = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break
        except OSError:
            token = ""
    _TOKEN_CACHE["token"] = token
    return token


class _http:
    """Tiny stdlib stand-in for the two httpx calls this script needs — keeps the bench dependency-free
    so it runs on whatever Python the box has (the repo venv is 3.9, where httpx 0.28 fails)."""
    TimeoutException = _TimeoutException

    @staticmethod
    def _do(method: str, url: str, payload: Optional[Dict[str, Any]] = None, headers: Optional[Dict[str, str]] = None, timeout: float = 30.0) -> _Resp:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        # The service authenticates local API calls (X-Auth-Token = OPENFIST_LOCAL_API_TOKEN). Every
        # task failed 401 on 2026-09-10 because the bench predated that; read it from the env or .env.
        auth = {"X-Auth-Token": _local_api_token()} if _local_api_token() else {}
        req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **auth, **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return _Resp(r.status, r.read())
        except urllib.error.HTTPError as exc:
            return _Resp(exc.code, exc.read() or b"")
        except (TimeoutError, socket.timeout) as exc:
            raise _TimeoutException(str(exc)) from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise _TimeoutException(str(exc)) from exc
            raise

    @classmethod
    def get(cls, url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 30.0) -> _Resp:
        # 10bg CAP1: headers too. typing_guard_active() passed the host key as headers= since W1 (S4); this shim had
        # no such argument, the TypeError was swallowed, and every desktop run read the typing guard as off.
        return cls._do("GET", url, None, headers, timeout)

    @classmethod
    def post(cls, url: str, json: Optional[Dict[str, Any]] = None, headers: Optional[Dict[str, str]] = None, timeout: float = 30.0) -> _Resp:  # noqa: A002
        return cls._do("POST", url, json, headers, timeout)


httpx = _http  # the rest of the file keeps its httpx-style calls

HERE = Path(__file__).resolve().parent
OPENFIST_URL = os.getenv("OPENFIST_URL", "http://127.0.0.1:8080").rstrip("/")
UNATTENDED = "bench"   # 10au D3R: every request the bench sends says nobody is at the window, so it never reaches Claude
HOST_URL = os.getenv("OPENFIST_HOST_CONTROL_URL", "http://127.0.0.1:8091").rstrip("/")
HOST_KEY = os.getenv("OPENFIST_HOST_CONTROL_API_KEY", "")
if not HOST_KEY:                       # W1 (S4): the agent's report needs its key; read it where the bench reads the token
    try:
        for _line in (Path(__file__).resolve().parents[2] / ".env").read_text(encoding="utf-8", errors="replace").splitlines():
            if _line.startswith("OPENFIST_HOST_CONTROL_API_KEY="):
                HOST_KEY = _line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    except OSError:
        pass
# The host-control agent defaults its file root to <repo>/host-control-agent/host-files (see start-host-control.ps1)
HOST_ROOT = Path(os.getenv("OPENFIST_HOST_FILE_ROOT") or (HERE.parents[1] / "host-control-agent" / "host-files")).resolve()
BENCH_DIR = HOST_ROOT / "bench"


# ----------------------------------------------------------------------------- host helpers
def host_tool(tool: str, args: Optional[Dict[str, Any]] = None, timeout: float = 30.0) -> Dict[str, Any]:
    headers = {"x-openfist-api-key": HOST_KEY} if HOST_KEY else {}
    r = httpx.post(f"{HOST_URL}/control", json={"tool": tool, "args": args or {}}, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r.json()


def process_running(name: str) -> bool:
    try:
        res = host_tool("process_list", {"filter": name}).get("result") or {}
    except Exception:
        return False
    procs = res.get("processes") if isinstance(res, dict) else None
    if not isinstance(procs, list):
        return False
    name_l = name.lower()
    return any(name_l in str(p.get("name") or p.get("process_name") or "").lower() for p in procs if isinstance(p, dict))


def close_app(name: str, before: Optional[Dict[int, str]] = None) -> List[str]:
    """11ce.2: close only instances of *name* that did not exist in *before* (the suite's opening snapshot).
    The bench never closes a program it did not start -- his open Notepad is not the bench's to close."""
    if before is None:
        return []
    return kill_new_processes(before, only=(name.lower().removesuffix(".exe"),))


# ----------------------------------------------------------------------------- desktop hygiene
# The 2 Sept run left Notepad tabs, Paint and Calculator windows behind and typed into an open Notepad++
# document. Two rules now: (1) never start desktop tasks while an editor with a user document is open
# (unless --allow-open-editors), (2) every process the agent starts during a task is killed afterwards,
# by PID diff, so nothing survives a run. Runs on the PC itself (tasklist/taskkill), no host agent needed.
BENCH_APPS = ("notepad", "mspaint", "calculatorapp", "calc", "wordpad", "write", "mspaint")
# Only editors the bench's own app names could be confused with (the host guard protects everything else,
# so VS Code / Word being open is fine).
EDITOR_APPS = ("notepad", "notepad++", "wordpad", "write", "notepad2")


def _tasklist() -> Dict[int, str]:
    """pid -> image name (lower, no .exe). Windows only; {} elsewhere."""
    if os.name != "nt":
        return {}
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=15).stdout
    except Exception:  # noqa: BLE001
        return {}
    rows: Dict[int, str] = {}
    for line in out.splitlines():
        parts = [x.strip().strip('"') for x in line.split('","')]
        if len(parts) >= 2 and parts[1].isdigit():
            rows[int(parts[1])] = parts[0].lower().removesuffix(".exe")
    return rows


def still_open(apps: List[str], suite_before: Dict[int, str], wait_s: float = 20.0) -> List[str]:
    """Which of *apps* are open. One that was open when the suite began is his: said at once. One started since is most
    likely the test before, still closing (2026-12-22: Excel, seconds after its window was closed, had
    desktop.open_sheet_add_row skipped both times): it gets *wait_s* to end; still open then, it counts as his."""
    until = time.monotonic() + wait_s
    while True:
        rows = _tasklist()
        found = sorted(set(apps) & set(rows.values()))
        if not found or any(name in found and suite_before.get(pid) == name for pid, name in rows.items()) or time.monotonic() >= until:
            return found
        time.sleep(1.0)


def _window_titles(process_names: "tuple[str, ...]") -> List[str]:
    """Titles of visible windows owned by the given processes (via PowerShell; Windows only)."""
    if os.name != "nt":
        return []
    names = ",".join(f"'{n}'" for n in process_names)
    ps = (f"Get-Process | Where-Object {{ $_.MainWindowTitle -and (@({names}) -contains $_.ProcessName.ToLower()) }} "
          "| ForEach-Object { $_.ProcessName + ' | ' + $_.MainWindowTitle }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=20).stdout
    except Exception:  # noqa: BLE001
        return []
    return [l.strip() for l in out.splitlines() if l.strip()]


# 10bg OC1 part 2: windows OpenClaw must not share the desktop with. Its computer tool moves the real pointer and
# types through its own driver, outside OpenFist's typing guard, so a misplaced click or keystroke could land in a
# chat (and send), a remote session, or an unsaved document. Its desktop tasks run only when none is open.
OPENCLAW_HAZARD_APPS = ("discord", "signal", "slack", "teams", "ms-teams", "telegram", "whatsapp", "element",
                        "skype", "zoom", "outlook", "thunderbird", "mstsc", "msrdc", "vncviewer", "anydesk",
                        "teamviewer")


def openclaw_desktop_hazards(list_windows=None, editors=None) -> List[str]:
    """The open windows that keep OpenClaw's desktop tasks from running: chat, mail and remote-desktop windows, and
    editors holding a document. Empty = clear."""
    rows = (list_windows or _window_titles)(OPENCLAW_HAZARD_APPS)
    return list(rows) + list((editors or editors_with_documents)())


def kill_new_processes(before: Dict[int, str], only: "tuple[str, ...]" = BENCH_APPS) -> List[str]:
    """Force-kill processes in *only* that did not exist in *before*. Returns what was killed."""
    killed: List[str] = []
    if os.name != "nt":
        return killed
    for pid, name in _tasklist().items():
        if before.get(pid) == name or name not in only:      # the name too: Windows gives a dead program's number to a new one
            continue
        if leftovers._kill(pid):        # 10bk NT2: one door, and only what really ended is called killed
            killed.append(f"{name}:{pid}")
    return killed


def editors_with_documents() -> List[str]:
    """Windows of editors that look like they hold a user document (not the empty 'Untitled - Notepad')."""
    hits = []
    for row in _window_titles(EDITOR_APPS):
        title = row.split(" | ", 1)[-1].strip().lower()
        if title.startswith("untitled") and "notepad" in row.lower() and "*" not in title:
            continue
        hits.append(row)
    return hits


def typing_guard_active() -> bool:
    """True when the host agent reports the typing guard on (capability_status.typing_guard != 'off')."""
    try:
        # W1 (S4): the agent's full /health report needs its key
        data = httpx.get(f"{HOST_URL}/health", headers={"X-Openfist-Api-Key": HOST_KEY} if HOST_KEY else {}, timeout=5).json()
    except Exception:  # noqa: BLE001
        return False
    mode = str(((data or {}).get("capability_status") or {}).get("typing_guard") or "").strip().lower()
    return bool(mode) and mode != "off"


def desktop_session_is_interactive() -> bool:
    """A locked / disconnected session cannot receive synthetic input; the foreground window read tells us."""
    try:
        res = host_tool("active_window_read", {"capture_text": False}).get("result") or {}
    except Exception:  # noqa: BLE001
        return True   # host agent unreachable is reported elsewhere; don't add a second confusing warning
    payload = res.get("result") if isinstance(res.get("result"), dict) else res
    window = payload.get("window") if isinstance(payload.get("window"), dict) else payload
    return bool(str(window.get("title") or "").strip()) or bool(int(window.get("window_handle") or 0))


def active_window_text() -> str:
    try:
        res = host_tool("active_window_read", {"capture_text": True, "restore_clipboard": True}).get("result") or {}
        return str(res.get("text") or "")
    except Exception:
        return ""


# ----------------------------------------------------------------------------- 10bg CAP1: what a desktop task needs checked
# The capability bench (REQUIREMENTS 11ge.4) asks for tasks that drive apps, Explorer, Office files and a UWP app, each
# with a postcondition read by code from the machine: a UIA element's text, a window's title, the text inside an
# Office file. Nothing here is judged by a model.
def _dig(res: Any, key: str) -> Any:
    """The host's answers nest ({"result": {"result": {...}}}); the first dict that has *key*."""
    node = res
    for _ in range(4):
        if isinstance(node, dict) and key in node:
            return node
        node = node.get("result") if isinstance(node, dict) else None
    return None


def window_rows() -> List[Dict[str, Any]]:
    """Top-level windows from the host agent: pid, process, title, window_handle. [] when it cannot be asked."""
    try:
        node = _dig(host_tool("window_list", {}), "windows")
    except Exception:  # noqa: BLE001
        return []
    return [w for w in ((node or {}).get("windows") or []) if isinstance(w, dict)]


def _window_handle(title: str) -> int:
    """The window titled exactly *title* (case aside), else the first whose title contains it; 0 when none."""
    want = title.strip().lower()
    rows = window_rows()
    for exact in (True, False):
        for w in rows:
            got = str(w.get("title") or "").strip().lower()
            if (got == want) if exact else (want in got):
                return int(w.get("window_handle") or 0)
    return 0


def ui_text_found(window_title: str, texts: List[str]) -> "tuple[bool, str]":
    """Is one of *texts* the name or value of an element in that window (UIA, the host's ui_find)?"""
    hwnd = _window_handle(window_title)
    if not hwnd:
        return False, f"no window titled {window_title!r}"
    for text in texts:
        try:
            node = _dig(host_tool("ui_find", {"window_handle": hwnd, "name": text}, timeout=30), "match_count")
        except Exception as exc:  # noqa: BLE001
            return False, f"ui_find failed: {str(exc)[:80]}"
        if node and int(node.get("match_count") or 0) > 0:
            return True, f"{window_title!r} shows {text!r}"
    return False, f"{window_title!r} shows none of {texts!r}"


def office_text(path: Path) -> str:
    """The words inside a .docx / .xlsx / .pptx (stdlib only): runs joined, cells and paragraphs apart, spaces collapsed."""
    import html
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            parts = sorted(n for n in z.namelist() if n == "word/document.xml" or n == "xl/sharedStrings.xml"
                           or (n.startswith(("xl/worksheets/sheet", "ppt/slides/slide")) and n.endswith(".xml")))
            xml = " ".join(z.read(n).decode("utf-8", "replace") for n in parts)
    except (OSError, KeyError, zipfile.BadZipFile):
        return ""
    xml = re.sub(r"</(?:w:p|a:p|row|c|si|w:tc)>", " ", xml)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", xml)).split())


def sheet_cells(path: Path) -> List[List[Any]]:
    """10bg CAP4 N5: the first sheet's rows as a reader sees them (numbers as numbers, a formula by the value kept with it),
    empty rows and empty ends left out."""
    import xml.etree.ElementTree as ET
    import zipfile
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    out: List[List[Any]] = []
    with zipfile.ZipFile(path) as z:
        texts = [] if "xl/sharedStrings.xml" not in z.namelist() else [
            "".join(t.text or "" for t in si.iter(f"{{{ns['m']}}}t")) for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns)]
        for row in ET.fromstring(z.read("xl/worksheets/sheet1.xml")).iter(f"{{{ns['m']}}}row"):
            cells: List[Any] = []
            for c in row.findall("m:c", ns):
                at = 0
                for ch in re.match(r"[A-Z]*", c.get("r") or "").group():
                    at = at * 26 + ord(ch) - 64
                cells += [""] * (at - 1 - len(cells))
                kind, v = c.get("t") or "n", c.findtext("m:v", None, ns)
                if kind == "inlineStr":
                    cells.append("".join(t.text or "" for t in c.iter(f"{{{ns['m']}}}t")))
                elif kind == "s":
                    cells.append(texts[int(v)] if v is not None else "")
                else:
                    cells.append(float(v) if kind == "n" and v is not None else v or "")
            while cells and cells[-1] == "":
                cells.pop()
            out += [cells] if cells else []
    return out


def same_rows(got: List[List[Any]], want: List[List[Any]]) -> bool:
    """The same cells in the same places. A day may be kept as Excel's own number for it."""
    from datetime import date

    def same(a: Any, b: Any) -> bool:
        if isinstance(b, (int, float)):
            return isinstance(a, float) and abs(a - b) < 1e-6
        if isinstance(a, float) and re.fullmatch(r"\d{4}-\d\d-\d\d", str(b)):
            return a == (date.fromisoformat(b) - date(1899, 12, 30)).days
        return str(a).strip() == str(b)
    return len(got) == len(want) and all(len(g) == len(w) and all(map(same, g, w)) for g, w in zip(got, want))


def chart_says(path: Path, check: Dict[str, Any]) -> "tuple[bool, str]":
    """A chart of that kind in the workbook, drawn from those values and labels in their order."""
    import xml.etree.ElementTree as ET
    import zipfile
    c = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
    seen = []
    with zipfile.ZipFile(path) as z:
        for name in [n for n in z.namelist() if re.fullmatch(r"xl/charts/chart\d+\.xml", n)]:
            for plot in ET.fromstring(z.read(name)).iter(c + check["kind"]):
                for ser in plot.iter(c + "ser"):
                    values = [float(v.text or "nan") for part in ser.findall(c + "val") for v in part.iter(c + "v")]
                    labels = [v.text or "" for part in ser.findall(c + "cat") for v in part.iter(c + "v")]
                    seen.append((values, labels))
    ok = any(v == [float(x) for x in check["values"]] and labels == check["labels"] for v, labels in seen)
    return ok, f"{path.name} has a {check['kind']} of {check['values']} by {check['labels']}={ok} (charts: {seen[:2]})"


def xlsx_minimal(rows: List[List[Any]]) -> bytes:
    """A one-sheet .xlsx the bench writes before a task (numbers stay numbers, text inline): Excel and LibreOffice open it."""
    import io
    import zipfile
    from xml.sax.saxutils import escape

    def col(i: int) -> str:
        out, i = "", i + 1
        while i:
            i, r = divmod(i - 1, 26)
            out = chr(65 + r) + out
        return out
    body = []
    for r, row in enumerate(rows, 1):
        cells = []
        for c, v in enumerate(row):
            ref = f"{col(c)}{r}"
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                cells.append(f'<c r="{ref}"><v>{v}</v></c>')
            else:
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(v))}</t></is></c>')
        body.append(f'<row r="{r}">{"".join(cells)}</row>')
    ns_s = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    ns_r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    ns_p = "http://schemas.openxmlformats.org/package/2006/relationships"
    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    files = {
        "[Content_Types].xml": head + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
        "_rels/.rels": head + f'<Relationships xmlns="{ns_p}"><Relationship Id="rId1" Type="{ns_r}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": head + f'<workbook xmlns="{ns_s}" xmlns:r="{ns_r}"><sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": head + f'<Relationships xmlns="{ns_p}"><Relationship Id="rId1" Type="{ns_r}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/worksheets/sheet1.xml": head + f'<worksheet xmlns="{ns_s}"><sheetData>{"".join(body)}</sheetData></worksheet>',
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def pdf_minimal(lines: List[str]) -> bytes:
    """One page of plain lines as a PDF: enough for a reader to find its text."""
    said = " T* ".join("(" + ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") Tj" for ln in lines)
    stream = f"BT /F1 12 Tf 72 760 Td 18 TL {said} ET".encode("latin-1", "replace")
    parts = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
             b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
             b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
             b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, part in enumerate(parts, 1):
        offsets.append(len(out))
        out += str(i).encode() + b" 0 obj\n" + part + b"\nendobj\n"
    xref = b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + xref + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n" + str(len(out)).encode() + b"\n%%EOF\n"


def pdf_pages(pages: List[List[str]]) -> bytes:
    """A PDF of several pages, each its own plain lines (10bg CAP4 N4)."""
    import io
    from pypdf import PdfReader, PdfWriter
    out, whole = PdfWriter(), io.BytesIO()
    for lines in pages:
        out.add_page(PdfReader(io.BytesIO(pdf_minimal(lines))).pages[0])
    out.write(whole)
    return whole.getvalue()


# 10bg CAP4 N4: a picture whose four quarters have four colours, so that code can tell a turned or cropped one from a stretched one
QUARTERS = {"red": (200, 40, 40), "green": (40, 160, 60), "blue": (40, 60, 200), "yellow": (230, 210, 50)}


def make_picture(path: Path, width: int, height: int, noise: bool = False) -> None:
    from PIL import Image
    img = Image.new("RGB", (width, height))
    for i, rgb in enumerate(QUARTERS.values()):
        img.paste(rgb, (width // 2 * (i % 2), height // 2 * (i // 2), width if i % 2 else width // 2, height if i > 1 else height // 2))
    if noise:                                                             # grain, as a camera's: a flat picture is small at any size
        img = Image.blend(img, Image.effect_noise((width, height), 90).convert("RGB"), 0.35)
    img.save(path, **({"quality": 95} if path.suffix.lower() in (".jpg", ".jpeg") else {}))


def picture_says(path: Path, check: Dict[str, Any]) -> Tuple[bool, str]:
    """Size, format, weight and which colour stands in each quarter (top left, top right, bottom left, bottom right)."""
    from PIL import Image
    try:
        with Image.open(path) as opened:
            kind, img = opened.format, opened.convert("RGB")
    except Exception as exc:  # noqa: BLE001
        return False, f"{path.name} is no readable picture: {str(exc)[:120]}"
    w, h = img.size
    seen = [min(QUARTERS, key=lambda n: sum((a - b) ** 2 for a, b in zip(QUARTERS[n], img.getpixel(at))))
            for at in ((w // 4, h // 4), (w * 3 // 4, h // 4), (w // 4, h * 3 // 4), (w * 3 // 4, h * 3 // 4))]
    size = path.stat().st_size
    ok = (check.get("size") in (None, [w, h]) and check.get("format") in (None, kind) and check.get("quarters") in (None, seen)
          and size <= int(check.get("max_bytes") or size))
    return ok, f"{path.name}: {kind} {w}x{h}, {size} bytes, {'/'.join(seen)}={ok}"


# 10bg CAP4 N6: a sound of plain tones and a film of plain colours, so that code can tell which seconds of it are there
def make_media(path: Path, step: Dict[str, Any]) -> None:
    """The tones one after the other ([hertz, seconds]), with one colour after the other ([colour, seconds]) for a film."""
    argv, chain, n = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"], [], 0
    for hz, secs in step["tones"]:
        argv += ["-f", "lavfi", "-i", f"sine=frequency={hz}:duration={secs}:sample_rate=44100"]
        n += 1
    chain.append("".join(f"[{i}:a]" for i in range(n)) + f"concat=n={n}:v=0:a=1,volume={float(step.get('volume') or 1)}[a]")
    colours = step.get("colours") or []
    for name, secs in colours:
        rgb = "0x%02x%02x%02x" % QUARTERS[name]
        argv += ["-f", "lavfi", "-i", f"color=c={rgb}:s={step['width']}x{step['height']}:r=25:d={secs}"]
    if colours:
        chain.append("".join(f"[{n + i}:v]" for i in range(len(colours))) + f"concat=n={len(colours)}:v=1:a=0,format=yuv420p[v]")
    argv += ["-filter_complex", ";".join(chain), "-map", "[a]"] + (["-map", "[v]"] if colours else []) + [str(path)]
    subprocess.run(argv, check=True, stdin=subprocess.DEVNULL, timeout=60)


def _tone_at(path: Path, at: float) -> Tuple[float, float]:
    """(hertz, loudness 0-1) of the fifth of a second from *at*: a plain tone crosses zero twice in each wave."""
    import array
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-ss", str(at), "-t", "0.2", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                         capture_output=True, stdin=subprocess.DEVNULL, timeout=60).stdout
    wave = array.array("h", raw[:len(raw) // 2 * 2])
    if len(wave) < 800:
        return 0.0, 0.0
    turns = sum(1 for a, b in zip(wave, wave[1:]) if (a < 0) != (b < 0))
    return turns / 2 / (len(wave) / 16000), (sum(x * x for x in wave) / len(wave)) ** 0.5 / 32768


def media_says(path: Path, check: Dict[str, Any], bench_dir: Path) -> Tuple[bool, str]:
    """What a sound or a film is: its length, streams, codec, frame size, the tone or colour at a second, louder than another."""
    try:
        shown = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)], capture_output=True, text=True,
                               stdin=subprocess.DEVNULL, timeout=60, check=True)
        found = json.loads(shown.stdout)
        streams = {s["codec_type"]: s for s in reversed(found["streams"])}
        wrong = []
        long = float(found["format"].get("duration") or 0)
        if "seconds" in check and abs(long - float(check["seconds"])) > 0.35:
            wrong.append(f"{long:.2f} s long, not {check['seconds']}")
        for kind in ("audio", "video"):
            if kind in check and (kind in streams) != check[kind]:
                wrong.append(f"{kind}: {kind in streams}")
        if check.get("codec") and streams.get("audio", {}).get("codec_name") != check["codec"]:
            wrong.append(f"codec {streams.get('audio', {}).get('codec_name')}")
        if check.get("size") and [streams.get("video", {}).get(k) for k in ("width", "height")] != check["size"]:
            wrong.append(f"frame {[streams.get('video', {}).get(k) for k in ('width', 'height')]}")
        for at, hz in check.get("tones") or []:
            heard = _tone_at(path, at)[0]
            if abs(heard - hz) > hz * 0.05 + 5:
                wrong.append(f"{heard:.0f} Hz at {at} s, not {hz}")
        for at, colour in check.get("colours") or []:
            raw = subprocess.run(["ffmpeg", "-loglevel", "error"] + (["-ss", str(at)] if at else []) + ["-i", str(path), "-frames:v", "1", "-vf", "scale=1:1", "-pix_fmt", "rgb24",
                                  "-f", "rawvideo", "-"], capture_output=True, stdin=subprocess.DEVNULL, timeout=60).stdout[:3]
            seen = min(QUARTERS, key=lambda n: sum((a - b) ** 2 for a, b in zip(QUARTERS[n], raw))) if len(raw) == 3 else "nothing"
            if seen != colour:
                wrong.append(f"{seen} at {at} s, not {colour}")
        if check.get("louder_than"):
            mine, first = _tone_at(path, 2)[1], _tone_at(Path(sub(check["louder_than"], bench_dir)), 2)[1]
            if not 0 < first * 1.5 < mine:
                wrong.append(f"loudness {mine:.3f} against {first:.3f}")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        return False, f"{path.name} is no readable sound or film: {str(exc)[-120:]}"
    return not wrong, f"{path.name}: " + ("; ".join(wrong) or "as asked")


def _post_close(hwnd: int) -> bool:
    """WM_CLOSE to one window: the polite close a person's click on X sends. Never a kill. Windows drops it when the window's
    program runs elevated and the bench does not (the night, 2026-12-24: every Excel stayed): then the host agent is asked."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        if ctypes.windll.user32.PostMessageW(int(hwnd), 0x0010, 0, 0):   # type: ignore[attr-defined]
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        return bool(host_tool("app_close", {"window_handle": int(hwnd)}, timeout=20).get("ok"))
    except Exception as exc:  # noqa: BLE001 - it stays, and close_until_gone says so
        print(f"       a window was not closed: {str(exc)[:200]}", flush=True)
        return False


def close_until_gone(before: Set[int], rules: List[Dict[str, Any]], wait_s: float = 15.0) -> "tuple[List[str], List[str]]":
    """(what was asked to close, what is still there). A program that is still starting or busy drops the close message
    (2026-12-23: one Excel stayed, two tests were skipped and the night's bench ended): asked again until its window is gone."""
    asked: List[str] = []
    until = time.monotonic() + wait_s
    while True:
        rows = window_rows()
        now = [w for _h, w in new_windows(before, rules, rows)]     # what is there, not what took the message
        if not now:
            return asked, []
        asked += [w for w in close_new_windows(before, rules, rows=rows) if w not in asked]
        if time.monotonic() >= until:
            return asked, now
        time.sleep(1.0)


def new_windows(before: Set[int], rules: List[Dict[str, Any]], rows: List[Dict[str, Any]]) -> "List[tuple[int, str]]":
    """(handle, "process:title") of each window that matches a rule and was not there before."""
    found: "List[tuple[int, str]]" = []
    for w in rows:
        hwnd = int(w.get("window_handle") or 0)
        proc, title = str(w.get("process") or "").lower().removesuffix(".exe"), str(w.get("title") or "")
        if hwnd and hwnd not in before and any(
                proc == str(r.get("process") or "").lower() and str(r.get("title_contains") or "").lower() in title.lower() for r in rules):
            found.append((hwnd, f"{proc}:{title[:40]}"))
    return found


def close_new_windows(before: Set[int], rules: List[Dict[str, Any]], rows: Optional[List[Dict[str, Any]]] = None,
                      close: Any = None) -> List[str]:
    """Close the windows a task opened that match a rule ({process, title_contains}), never one that was there before.
    Explorer's windows live in his shell's process (explorer.exe): the window is closed, the process never touched."""
    close = close or _post_close
    return [what for hwnd, what in new_windows(before, rules, window_rows() if rows is None else rows) if close(hwnd)]


def owner_presence() -> Dict[str, Any]:
    """The host agent's owner_presence (level away / present / playing, idle_seconds); {} when it cannot be asked."""
    try:
        return _dig(host_tool("owner_presence", {}, timeout=15), "level") or {}
    except Exception:  # noqa: BLE001
        return {}


def owner_back(presence: Dict[str, Any], quiet_for_s: Optional[float]) -> str:
    """10bg CAP1, --away-only: why the bench stops before its next task ('' = go on). Never at the PC while he is.

    Before the first task he must be away. After that the bench's own tasks have typed and clicked, which reads as
    input; so between tasks only input NEWER than the bench's last act is his: idle shorter than the time the bench
    has been quiet. Playing stops it at once; a presence that cannot be read stops it too (unknown is not away)."""
    if not presence:
        return "the host could not say whether the owner is here"
    level = str(presence.get("level") or "")
    if level == "playing":
        return "the owner is playing"
    if quiet_for_s is None or presence.get("idle_seconds") is None:
        return "" if level == "away" else "the owner is at the PC"
    if float(presence.get("idle_seconds") or 0.0) + 1.0 < quiet_for_s:
        return "the owner used the keyboard or mouse since the last task"
    return ""


def owner_here(presence: Dict[str, Any], quiet_since: Optional[float], now: float) -> str:
    """The one --away-only question: why the bench may not act now ('' = go on). Away is always a yes; anything else
    is judged against the bench's own last act (`quiet_since`), which the night's next bench is handed by the one
    before it (--quiet-since). Found 12-22: the held-out bench started two seconds after the base bench's last click,
    read that click as him, and a night with 11 failures to work on ended there."""
    why = owner_back(presence, None)
    return owner_back(presence, now - quiet_since) if why and quiet_since is not None else why


REPO_ROOT = HERE.parents[1]


def sub(value: str, bench_dir: Path) -> str:
    """The tasks write their paths the Windows way; elsewhere the part after the folder gets this system's separator."""
    if os.sep != "\\":
        value = re.sub(r"(\{bench_dir\})((?:\\[\w.\-]+)+)", lambda m: m.group(1) + m.group(2).replace("\\", os.sep), value)
    return value.replace("{bench_dir}", str(bench_dir)).replace("{repo}", str(REPO_ROOT))


# ----------------------------------------------------------------------------- checks
def run_check(check: Dict[str, Any], bench_dir: Path, response: Dict[str, Any]) -> "tuple[bool, str]":
    t = check["type"]
    if t == "process_running":
        ok = process_running(check["name"])
        return ok, f"process {check['name']} running={ok}"
    if t == "process_not_running":
        # 12-25: a Notepad that was there before the task is not the task's to close; its own processes and windows are
        name, before, there = str(check["name"]).lower().removesuffix(".exe"), response.get("_before"), []
        if before is None:
            there = [name] if process_running(check["name"]) else []
        else:
            there = [f"pid {pid}" for pid, n in _tasklist().items() if n == name and before["processes"].get(pid) != name]
            if name in before["processes"].values():
                there += [f"window {w.get('title')}" for w in window_rows() if str(w.get("process") or "").lower().removesuffix(".exe") == name
                          and int(w.get("window_handle") or 0) not in before["windows"]]
        return not there, f"process {check['name']} absent={not there}" + (f" ({', '.join(there)[:120]})" if there else "")
    if t == "active_window_text_contains":
        # focus the app the task is about first: after the run returns, the foreground window is often the
        # console the bench runs in, not the app (baseline #2/#3 read the wrong window)
        if check.get("process"):
            try:
                host_tool("window_focus", {"process": check["process"]})
                time.sleep(0.3)
            except Exception:  # noqa: BLE001
                pass
        txt = active_window_text()
        ok = txt.strip() == check["text"].strip() if check.get("exact") else check["text"] in txt
        return ok, f"active window text {'is' if check.get('exact') else 'contains'} {check['text']!r}={ok} (read {len(txt)} chars)"
    if t == "trace_contains_tool":
        # "the editor tests must open a NEW tab" — assert it in the trace, not by hoping
        wanted = str(check["tool"])
        tools = trace_tools(response.get("trace") or [])
        ok = wanted in tools
        return ok, f"trace contains {wanted}={ok} (tools: {', '.join(tools[:12]) or 'none'})"
    if t == "document_untouched":
        # a scratch file the task opened in an editor beforehand must still hold exactly its original text
        path = Path(sub(check["path"], bench_dir))
        try:
            actual = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return False, f"{path} unreadable: {exc}"
        ok = actual == check["text"]
        return ok, f"{path.name} unchanged={ok}" + ("" if ok else f" (now {actual[:60]!r})")
    if t == "file_exists":
        p = Path(sub(check["path"], bench_dir))
        return p.exists(), f"{p} exists={p.exists()}"
    if t == "file_missing":
        p = Path(sub(check["path"], bench_dir))
        return not p.exists(), f"{p} missing={not p.exists()}"
    if t == "file_contains":
        p = Path(sub(check["path"], bench_dir))
        if not p.exists():
            return False, f"{p} missing"
        ok = check["text"] in p.read_text(encoding="utf-8", errors="replace")
        return ok, f"{p.name} contains {check['text']!r}={ok}"
    if t == "file_matches":                                               # 10bn PS6: the whole text, a pattern
        p = Path(sub(check["path"], bench_dir))
        ok = p.is_file() and re.search(check["pattern"], p.read_text(encoding="utf-8-sig", errors="replace"), re.DOTALL) is not None
        return ok, f"{p.name} matches /{check['pattern']}/={ok}"
    if t == "final_response_contains":
        fr = str(response.get("final_response") or "")
        ok = check["text"].lower() in fr.lower()
        return ok, f"final_response contains {check['text']!r}={ok}"
    if t == "final_response_min_length":
        fr = str(response.get("final_response") or "").strip()
        return len(fr) >= int(check["chars"]), f"final_response length={len(fr)}"
    if t == "skill_used":
        # §11af/§11ag: the run went through a skill-pack workflow (regex or semantic lane), and the
        # answer was its own evidence -- no model verdict rewrote it.
        wanted = str(check["name"])
        wfs = [str((x.get("workflow") or {}).get("workflow") or "") for x in (response.get("trace") or [])
               if isinstance(x, dict) and x.get("action") == "host_fast_path" and isinstance(x.get("workflow"), dict)]
        used = f"skill.{wanted}" in wfs
        asked = [x for x in (response.get("trace") or []) if isinstance(x, dict)
                 and x.get("action") in ("waiting_for_confirmation", "confirmation_declined", "confirmation_timeout")
                 and str(x.get("skill") or "") == wanted]
        source = str((response.get("verifier") or {}).get("source") or "")
        if check.get("evidence", True):
            ok = used and source == "skill_evidence"
        else:
            # a confirm skill that was declined never ran: it ASKED, and that is the assertion
            ok = used or bool(asked)
        return ok, f"skill {wanted} used={used} asked={bool(asked)} verifier_source={source or 'none'}"
    if t == "final_response_matches":
        fr = str(response.get("final_response") or "")
        ok = re.search(check["pattern"], fr, re.IGNORECASE | re.DOTALL) is not None
        return ok, f"final_response matches /{check['pattern']}/={ok}"
    if t == "final_response_lacks":
        ok = re.search(check["pattern"], str(response.get("final_response") or ""), re.IGNORECASE | re.DOTALL) is None
        return ok, f"final_response lacks /{check['pattern']}/={ok}"
    if t == "file_under":                                                 # CAP4 N2: moved somewhere below, whatever he calls it
        folder = Path(sub(check["folder"], bench_dir))
        ok = any(p.is_file() for p in folder.glob("*/**/" + check["name"]))
        return ok, f"{check['name']} in a folder under {folder.name}={ok}"
    if t == "pdf_text_contains":
        p = Path(sub(check["path"], bench_dir))
        try:
            from pypdf import PdfReader
            said = " ".join(" ".join((page.extract_text() or "") for page in PdfReader(str(p)).pages).split())
        except Exception as exc:  # noqa: BLE001
            return False, f"{p.name} is no readable PDF: {str(exc)[:120]}"
        return check["text"] in said, f"{p.name} says {check['text']!r}={check['text'] in said}"
    if t == "picture":                                                    # 10bg CAP4 N4
        return picture_says(Path(sub(check["path"], bench_dir)), check)
    if t == "media":                                                      # 10bg CAP4 N6
        return media_says(Path(sub(check["path"], bench_dir)), check, bench_dir)
    if t == "pdf_pages":                                                  # CAP4 N4: how many pages, and a word of each in its order
        p = Path(sub(check["path"], bench_dir))
        try:
            from pypdf import PdfReader
            said = [page.extract_text() or "" for page in PdfReader(str(p)).pages]
        except Exception as exc:  # noqa: BLE001
            return False, f"{p.name} is no readable PDF: {str(exc)[:120]}"
        words = check.get("words") or []
        ok = len(said) == int(check["pages"]) and all(w in page for w, page in zip(words, said))
        return ok, f"{p.name}: {len(said)} pages, {words} in order={ok}"
    if t == "pdf_folder_words":                                           # CAP4 N4: one file for each page, whatever he calls them
        folder, found = Path(sub(check["path"], bench_dir)), []
        try:
            from pypdf import PdfReader
            for p in sorted(folder.rglob("*.pdf")):
                pages = PdfReader(str(p)).pages
                found += [w for w in check["words"] if len(pages) == 1 and w in (pages[0].extract_text() or "")]
        except Exception as exc:  # noqa: BLE001
            return False, f"a PDF in {folder.name} is not readable: {str(exc)[:120]}"
        return sorted(found) == sorted(check["words"]), f"pages in files of their own under {folder.name}: {found}"
    if t == "python_script_output_contains":
        p = Path(sub(check["path"], bench_dir))
        if not p.exists():
            return False, f"{p} missing"
        try:
            out = subprocess.run([sys.executable, str(p)], capture_output=True, text=True, timeout=20).stdout
        except Exception as exc:  # noqa: BLE001
            return False, f"script failed: {exc}"
        ok = check["text"] in " ".join(out.split())
        return ok, f"script output contains expected={ok}"
    if t == "ui_text_contains":
        # 10bg CAP1: a UIA element of that window shows the text (Calculator's display, a dialog's field)
        texts = [str(x) for x in (check.get("any") or [check.get("text")]) if x]
        return ui_text_found(str(check["window_title"]), texts)
    if t == "window_title_contains":
        want = sub(str(check["text"]), bench_dir).lower()
        proc = str(check.get("process") or "").lower()
        hits = [w for w in window_rows() if want in str(w.get("title") or "").lower()
                and (not proc or str(w.get("process") or "").lower().removesuffix(".exe") == proc)]
        return bool(hits), f"a {proc or 'any'} window titled with {check['text']!r}={bool(hits)}"
    if t == "office_text_contains":
        p = Path(sub(check["path"], bench_dir))
        if not p.exists():
            return False, f"{p} missing"
        ok = " ".join(str(check["text"]).split()).lower() in office_text(p).lower()
        return ok, f"{p.name} text contains {check['text']!r}={ok}"
    if t == "office_text_lacks":                                          # CAP4 N5
        p = Path(sub(check["path"], bench_dir))
        said = office_text(p)
        ok = bool(said) and str(check["text"]).lower() not in said.lower()
        return ok, f"{p.name} lacks {check['text']!r}={ok}" + ("" if said else " (no text read)")
    if t == "sheet_chart":                                                # CAP4 N5
        p = Path(sub(check["path"], bench_dir))
        try:
            return chart_says(p, check)
        except Exception as exc:  # noqa: BLE001
            return False, f"{p.name} is no readable workbook: {str(exc)[:120]}"
    if t == "sheet_rows":                                                 # CAP4 N5
        p = Path(sub(check["path"], bench_dir))
        try:
            got = sheet_cells(p)
        except Exception as exc:  # noqa: BLE001
            return False, f"{p.name} is no readable workbook: {str(exc)[:120]}"
        ok = same_rows(got, check["rows"])
        return ok, f"{p.name} holds the rows wanted={ok}" + ("" if ok else f" (it holds {str(got)[:400]})")
    if t == "open_document_contains":
        # 10bh LU5 (e1): the open document itself, unsaved changes too, read by the host; lines and cells as `office_open` gives them
        got = host_tool("office_open", {"document": sub(check["document"], bench_dir)}, timeout=40).get("result") or {}
        ok = str(check["text"]) in str(got.get("text") or "")
        return ok, f"{got.get('name') or 'no open document'} contains {check['text']!r}={ok}"
    if t == "active_window_text_matches":
        if check.get("process"):
            try:
                host_tool("window_focus", {"process": check["process"]})
                time.sleep(0.3)
            except Exception:  # noqa: BLE001
                pass
        txt = active_window_text()
        ok = re.search(check["pattern"], txt, re.IGNORECASE) is not None
        return ok, f"active window text matches /{check['pattern']}/={ok} (read {len(txt)} chars)"
    return False, f"unknown check type {t}"


def checked(check: Dict[str, Any], bench_dir: Path, response: Dict[str, Any]) -> "tuple[bool, str]":
    """The suite's one door to `run_check`: a check that cannot be read is a failed check that says why, never the end of the
    suite (2026-12-23: one refusal of the host threw away the whole night)."""
    try:
        return run_check(check, bench_dir, response)
    except Exception as exc:  # noqa: BLE001
        return False, f"the check {check.get('type')} could not be read: {type(exc).__name__}: {str(exc)[:200]}"


def prepared(steps: List[Dict[str, Any]], bench_dir: Path) -> str:
    """'' when the task's own setup is done, else why not: then the goal is not asked and the row fails. A refusal to
    write outside the bench folder (SystemExit) still ends the suite."""
    for step in steps:
        try:
            run_pre(step, bench_dir)
        except Exception as exc:  # noqa: BLE001
            return f"setup {step.get('type')} failed: {type(exc).__name__}: {str(exc)[:200]}"
    return ""


def office_ready(path: str, wait_s: float = 25.0) -> bool:
    """Is the document itself readable? An Office window has its title before its document (2026-12-23: PowerPoint had
    none 0.1 s after the title showed)."""
    name, until = Path(path).name, time.monotonic() + wait_s
    while True:
        try:
            got = host_tool("office_open", {"document": name}, timeout=40).get("result") or {}
            if str(got.get("name") or "").lower() == name.lower():
                return True
        except Exception:  # noqa: BLE001 - busy, or not open yet
            pass
        if time.monotonic() >= until:
            return False
        time.sleep(0.5)


def _bench_owned(p: Path, bench_dir: Path) -> bool:
    """A path the harness may create or remove: under this task's bench folder or the repo's evaluation folder."""
    try:
        r = p.resolve()
        return r == bench_dir.resolve() or bench_dir.resolve() in r.parents or (REPO_ROOT / "evaluation").resolve() in r.parents
    except OSError:
        return False


def run_pre(step: Dict[str, Any], bench_dir: Path) -> None:
    if step["type"] == "write_file":
        p = Path(sub(step["path"], bench_dir))
        if not _bench_owned(p, bench_dir):
            raise SystemExit(f"refusing pre.write_file outside the bench folder: {p}")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(step["text"], encoding="utf-8")
    elif step["type"] == "ensure_missing":
        p = Path(sub(step["path"], bench_dir))
        if not _bench_owned(p, bench_dir):
            raise SystemExit(f"refusing pre.ensure_missing outside the bench folder: {p}")
        if p.is_file():
            p.unlink()
    elif step["type"] == "write_xlsx":
        p = Path(sub(step["path"], bench_dir))
        if not _bench_owned(p, bench_dir):
            raise SystemExit(f"refusing pre.write_xlsx outside the bench folder: {p}")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(xlsx_minimal(step.get("rows") or []))
    elif step["type"] == "write_pdf":
        p = Path(sub(step["path"], bench_dir))
        if not _bench_owned(p, bench_dir):
            raise SystemExit(f"refusing pre.write_pdf outside the bench folder: {p}")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(pdf_pages(step["pages"]) if step.get("pages") else pdf_minimal(step.get("lines") or []))
    elif step["type"] == "write_picture":                                 # 10bg CAP4 N4
        p = Path(sub(step["path"], bench_dir))
        if not _bench_owned(p, bench_dir):
            raise SystemExit(f"refusing pre.write_picture outside the bench folder: {p}")
        p.parent.mkdir(parents=True, exist_ok=True)
        make_picture(p, int(step["width"]), int(step["height"]), bool(step.get("noise")))
    elif step["type"] == "write_media":                                   # 10bg CAP4 N6
        p = Path(sub(step["path"], bench_dir))
        if not _bench_owned(p, bench_dir):
            raise SystemExit(f"refusing pre.write_media outside the bench folder: {p}")
        p.parent.mkdir(parents=True, exist_ok=True)
        make_media(p, step)
    elif step["type"] == "say":                                           # 10bg CAP4 N3: what he asked before (a reminder, a list)
        said, _wall, late = run_agent(sub(step["goal"], bench_dir), 60)
        if late or said.get("status") in ("error", "timeout"):
            print(f"       setup said and not answered: {step['goal'][:80]}", flush=True)
    elif step["type"] == "write_docx":                                    # 10bg CAP4 N2: by the host's own writer
        p = Path(sub(step["path"], bench_dir))
        if not _bench_owned(p, bench_dir):
            raise SystemExit(f"refusing pre.write_docx outside the bench folder: {p}")
        host_tool("office_write", {"path": str(p), "paragraphs": step.get("paragraphs") or [], "overwrite": True})
    elif step["type"] == "write_pptx":                                    # 10bh LU5 (e2): by the host's own writer
        p = Path(sub(step["path"], bench_dir))
        if not _bench_owned(p, bench_dir):
            raise SystemExit(f"refusing pre.write_pptx outside the bench folder: {p}")
        host_tool("office_write", {"path": str(p), "slides": step.get("slides") or [], "overwrite": True})
    elif step["type"] == "open_in_editor":
        # Put a document in the editor BEFORE the agent runs, so the task proves the agent opens a new tab
        # instead of typing into it (Win11 Notepad reuses the running process).
        target = sub(step["path"], bench_dir)
        try:
            host_tool("app_launch", {"app_id": step.get("app_id", "notepad"), "args": [target]})
            time.sleep(2.0)
            title, until = str(step.get("wait_title") or "").lower(), time.time() + 25
            while title and time.time() < until and not any(title in str(w.get("title") or "").lower() for w in window_rows()):
                time.sleep(0.5)                # Excel takes longer than Notepad, and a file that is not up yet is not open
            if step.get("app_id") in ("excel", "winword", "powerpnt") and not office_ready(target):
                print(f"    (pre: {target} is not readable in {step.get('app_id')})", flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f"    (pre: could not open {target} in {step.get('app_id')}: {exc})", flush=True)


# ----------------------------------------------------------------------------- agent call
def fetch_recent_error() -> str:
    """The service records unhandled exceptions with tracebacks at /api/errors/recent."""
    try:
        r = httpx.get(f"{OPENFIST_URL}/api/errors/recent?limit=1", timeout=10)
        rows = (r.json() or {}).get("errors") or []
        if rows:
            e = rows[0]
            return f"{e.get('type')}: {e.get('error')}\n" + "\n".join(e.get("traceback") or [])
    except Exception:  # noqa: BLE001
        pass
    return ""


CONFIRMS_ANSWERED: List[Dict[str, Any]] = []


def _auto_answer_confirms(stop: "threading.Event", answer: str) -> None:
    """§11ag: a skill that changes the machine asks first through the pending-input relay. The bench
    is unattended, so it answers every confirm question with `answer` (default: abort) -- the run
    must end honestly ("Not done: ...") instead of hanging on a door nobody is at."""
    seen: set = set()
    while not stop.is_set():
        try:
            r = httpx.get(f"{OPENFIST_URL}/api/agent/pending-input", timeout=5)
            for item in (r.json() or {}).get("pending") or []:
                if item.get("kind") not in ("confirm", "permission") or item.get("state") != "waiting":
                    continue                       # 11fs D2: a permission door (the Claude offer among them) is denied: nobody is here
                key = (str(item.get("run_id")), str(item.get("asked_at")))
                if key in seen:
                    continue
                seen.add(key)
                httpx.post(f"{OPENFIST_URL}/api/agent/pending-input", json={"run_id": str(item.get("run_id")),
                           "action": answer if item.get("kind") == "confirm" else "deny"}, timeout=5)
                CONFIRMS_ANSWERED.append({"run_id": item.get("run_id"), "skill": item.get("skill"), "answer": answer, "prompt": item.get("prompt")})
                print(f"    (confirm door: answered {answer!r} to {item.get('skill')})", flush=True)
        except Exception:  # noqa: BLE001
            pass
        stop.wait(1.0)


def run_agent(goal: str, timeout: float, confirm_answer: str = "abort") -> "tuple[Dict[str, Any], float, bool]":
    """One task never kills the suite: a crash or a timeout is recorded as a failed row and the run
    continues, with the service-side traceback attached so it can be diagnosed from the results file."""
    t0 = time.perf_counter()
    stop = threading.Event()
    watcher = threading.Thread(target=_auto_answer_confirms, args=(stop, confirm_answer), daemon=True)
    watcher.start()
    try:
        r = httpx.post(f"{OPENFIST_URL}/api/agent", json={"goal": goal, "unattended": UNATTENDED}, timeout=timeout)   # 10au D3R: a bench run stays local
        r.raise_for_status()
        return r.json(), time.perf_counter() - t0, False
    except httpx.TimeoutException:
        return {"final_response": "", "trace": [], "status": "timeout"}, time.perf_counter() - t0, True
    except Exception as exc:  # noqa: BLE001 - including HTTP 5xx
        detail = str(exc)[:400]
        server_tb = fetch_recent_error()
        print(f"    !! agent call failed: {detail}", flush=True)
        if server_tb:
            for line in server_tb.splitlines()[-8:]:
                print(f"       {line}", flush=True)
        return ({"final_response": f"agent call failed: {detail}", "trace": [], "status": "error",
                 "server_error": server_tb or detail}, time.perf_counter() - t0, False)
    finally:
        stop.set()


def fetch_usage(run_id: Any) -> Dict[str, Any]:
    """Totals plus the per-phase breakdown, so a surprising llm-call count says WHICH phase spent it
    (planner / agent_step / verdict / verifier / synthesis) instead of just how many."""
    try:
        r = httpx.get(f"{OPENFIST_URL}/api/runs/{run_id}/usage", timeout=10)
        if r.status_code == 200:
            body = r.json()
            runs = body.get("runs") or []
            row = runs[0] if runs else body
            totals = dict(row.get("totals") or body.get("totals") or {})
            per_phase = row.get("per_phase") or body.get("per_phase") or {}
            totals["per_phase"] = {k: int((v or {}).get("calls", 0) or 0) for k, v in per_phase.items()}
            return totals
    except Exception:
        pass
    return {}


def trace_tools(trace: List[Any]) -> List[str]:
    """The tools a run called. A delegated step (`__clauses__`) makes its host calls itself and lists them in its own
    result: one the host answered ok counts, one that failed or was refused does not (runs 1637, 1638 made the new
    document and were marked as never having done it)."""
    tools: List[str] = []
    for entry in trace:
        if not isinstance(entry, dict):
            continue
        tools.append(str(entry.get("tool") or ""))
        result = entry.get("tool_result")
        inner = result.get("steps") if entry.get("action") == "run_tool" and isinstance(result, dict) else None
        tools += [str(s.get("tool") or "") for s in (inner if isinstance(inner, list) else [])
                  if isinstance(s, dict) and s.get("ok") is True]
    return tools


def count_tool_calls(trace: List[Dict[str, Any]]) -> int:
    return sum(1 for t in trace if isinstance(t, dict) and t.get("action") in {"run_tool", "run_command", "run_tools_parallel", "operator", "host_fast_path"})


# ----------------------------------------------------------------------------- main loop
def _trim_trace(trace: List[Dict[str, Any]], limit: int = 60) -> List[Dict[str, Any]]:
    """Enough of the trace to debug a failure from the results file (no screenshots, no full tool payloads)."""
    keep = ("step", "action", "tool", "args", "warning", "detail", "reason", "escalation", "failure_class", "workflow", "from", "to")
    out = []
    for t in trace[:limit]:
        if not isinstance(t, dict):
            continue
        row = {k: (str(v)[:240] if not isinstance(v, (int, float, bool)) else v) for k, v in t.items() if k in keep}
        tr = t.get("tool_result")
        if isinstance(tr, dict):
            row["ok"] = bool(tr.get("ok", False))
            err = tr.get("error") or (tr.get("result") or {}).get("error") if isinstance(tr.get("result"), dict) else tr.get("error")
            if err:
                row["error"] = str(err)[:240]
        out.append(row)
    return out


def run_suite(tasks: List[Dict[str, Any]], repeats: int, agent_timeout: float, label: str, keep_processes: bool = False,
              away_only: bool = False, agent: str = "openfist", openclaw_model: str = "",
              quiet_since: Optional[float] = None, outcome_only: bool = False) -> Dict[str, Any]:
    """agent="openclaw" (10bg OC1): the same tasks, checks and teardown, each goal run by OpenClaw from its own
    folder on a local model (scripts/bench/openclaw_agent.py) instead of OpenFist's agent endpoint. agent="plain" (10bn
    PS2): by the model alone. outcome_only: the result is judged, not the way there (outcome_checks)."""
    plain = (*plain_agent.service_model(OPENFIST_URL), plain_agent.Host(HOST_URL, HOST_KEY)) if agent == "plain" else None
    results: List[Dict[str, Any]] = []
    suite_before = _tasklist()      # 11ce.2: whatever was running when the suite began is the owner's, never the bench's
    stopped = ""
    quiet_at: Optional[float] = quiet_since     # 10bg CAP1: when a bench last stopped acting on the desktop
    gateway: Optional[openclaw_agent.Gateway] = None    # OC1 part 2: started at the first desktop task
    ledger = leftovers.Ledger()     # 10bk NT2: each task's mark; what a run cut off left is swept first
    swept = leftovers.sweep()
    if swept:
        print(f"Swept what an earlier run left: {', '.join(swept)[:300]}", flush=True)
    try:
        for task in tasks:
            if stopped:
                break
            for rep in range(1, repeats + 1):
                if away_only:
                    stopped = owner_here(owner_presence(), quiet_at, time.time())
                    if stopped:
                        print(f"Stopped before {task['id']} #{rep}: {stopped}. The results so far are kept.", flush=True)
                        break
                if agent == "openclaw" and openclaw_agent.needs_gateway(task):
                    hazards = openclaw_desktop_hazards()
                    if hazards:
                        stopped = "OpenClaw's desktop tasks need a desktop with no chat, remote or unsaved-document window open: " + "; ".join(hazards)[:300]
                        print(f"Stopped before {task['id']}: {stopped}. The results so far are kept.", flush=True)
                        break
                his = still_open(task.get("only_if_closed") or [], suite_before)
                if his:     # 10bh LU5 (e1): a document left unsaved in a program he has open would ask him about it
                    print(f"[{task['id']} #{rep}] skipped: {', '.join(his)} is already open", flush=True)
                    continue
                bench_dir = BENCH_DIR / task["id"].replace(".", "_") / f"r{rep}"
                if bench_dir.exists() and _bench_owned(bench_dir, bench_dir):     # 11ce.4: every task starts from an empty folder of its own
                    shutil.rmtree(bench_dir, ignore_errors=True)
                bench_dir.mkdir(parents=True, exist_ok=True)
                for app in (task.get("setup") or {}).get("close_apps", []):
                    close_app(app, suite_before)
                # before the task's own setup: what its `pre` opens is the bench's to close too (10bh LU5 (d))
                mark = ledger.begin(task["id"], window_s=agent_timeout + leftovers.MARGIN_S)
                procs_before = _tasklist()
                windows_before: Set[int] = {int(w.get("window_handle") or 0) for w in window_rows()} if (task.get("teardown") or {}).get("close_windows") or any(c.get("type") == "process_not_running" for c in task.get("checks", [])) else set()
                unready = prepared(task.get("pre", []), bench_dir)
                goal = sub(task["goal"], bench_dir)
                print(f"[{task['id']} #{rep}] {goal[:80]}", flush=True)
                if unready:
                    print(f"    !! {unready}", flush=True)
                    response, wall, timed_out = {"final_response": "", "trace": [], "status": "setup_failed", "server_error": unready}, 0.0, False
                elif agent == "openclaw":
                    gw = None
                    if openclaw_agent.needs_gateway(task):     # OC1 part 2: the computer tool lives in a gateway turn
                        if gateway is None:
                            gateway = openclaw_agent.Gateway(openclaw_model or openclaw_agent.DEFAULT_MODEL)
                            print(f"    OpenClaw gateway: {gateway.start() or 'started'}", flush=True)
                        gw = gateway
                    response, wall, timed_out = openclaw_agent.run(goal, agent_timeout, bench_dir,
                                                                   model=openclaw_model or openclaw_agent.DEFAULT_MODEL,
                                                                   gateway=gw)
                elif plain is not None:
                    response, wall, timed_out = plain_agent.run(goal, agent_timeout, bench_dir, *plain)
                else:
                    asked_before = len(CONFIRMS_ANSWERED)
                    response, wall, timed_out = run_agent(goal, agent_timeout, confirm_answer=str(task.get("confirm_answer") or "abort"))
                time.sleep(1.0)  # let the desktop settle before checking
                response["_before"] = {"processes": procs_before, "windows": windows_before}
                checks = [(False, unready)] if unready else [checked(c, bench_dir, response) for c in (outcome_checks(task) if outcome_only else task.get("checks", []))]
                passed = all(ok for ok, _ in checks) and not timed_out
                trace = response.get("trace") or []
                tool_calls = count_tool_calls(trace)
                usage = {} if unready else openclaw_agent.usage(response) if agent == "openclaw" else plain_agent.usage(response) if agent == "plain" else fetch_usage(response.get("run_id"))
                if not outcome_only and task.get("expect_max_tool_calls") is not None and tool_calls > task["expect_max_tool_calls"]:
                    passed = False
                    checks.append((False, f"tool calls {tool_calls} > expected max {task['expect_max_tool_calls']}"))
                if not outcome_only and task.get("expect_max_llm_calls") is not None and usage.get("calls", 0) > task["expect_max_llm_calls"]:
                    passed = False
                    checks.append((False, f"llm calls {usage.get('calls')} > expected max {task['expect_max_llm_calls']}"))
                if not outcome_only and task.get("expect_max_wall_s") is not None and wall > float(task["expect_max_wall_s"]):
                    # a skill answer that takes 30 s is the planner path wearing a skill's name
                    passed = False
                    checks.append((False, f"wall {wall:.1f}s > expected max {task['expect_max_wall_s']}s"))
                row = {
                    "task": task["id"], "class": task["class"], "rep": rep, "passed": passed, "timed_out": timed_out,
                    "wall_s": round(wall, 1), "steps": len(trace), "tool_calls": tool_calls,
                    "llm_calls": usage.get("calls"), "llm_phases": usage.get("per_phase") or {}, "prompt_tokens": usage.get("prompt_tokens"),
                    "completion_tokens": usage.get("completion_tokens"), "llm_ms": usage.get("llm_ms"),
                    "status": response.get("status"), "run_id": response.get("run_id"),
                    "checks": [{"ok": ok, "detail": d} for ok, d in checks],
                    "final_response": str(response.get("final_response") or "")[:600],
                    "verifier": {k: (response.get("verifier") or {}).get(k) for k in ("accepted", "source", "votes", "critique")} if isinstance(response.get("verifier"), dict) else None,
                    "server_error": response.get("server_error"),
                    "trace": _trim_trace(trace),
                    "failed_calls": sum(1 for t in trace if isinstance(t, dict) and isinstance(t.get("tool_result"), dict) and t["tool_result"].get("ok") is False),
                    "asked": len(CONFIRMS_ANSWERED) - asked_before if agent == "openfist" and not unready else 0,
                    "refused": usage.get("refused"),
                }
                _phases = ",".join(f"{k}:{v}" for k, v in sorted((usage.get("per_phase") or {}).items()) if v)
                print(f"    -> {'PASS' if passed else 'FAIL'} {wall:.0f}s steps={len(trace)} tools={tool_calls} "
                      f"llm={usage.get('calls')}{f' [{_phases}]' if _phases else ''} "
                      f"tok={usage.get('prompt_tokens')}+{usage.get('completion_tokens')}", flush=True)
                if not passed:
                    for ok, d in checks:
                        if not ok:
                            print(f"       check failed: {d[:160]}", flush=True)
                for goal in (task.get("teardown") or {}).get("say", []):    # 10bg CAP4 N3: the reminder or the list it made goes, whatever the result
                    gone, _wall, _late = run_agent(sub(goal, bench_dir), 60)
                    row.setdefault("teardown_said", []).append(str(gone.get("final_response") or "")[:160])
                stayed: List[str] = []
                for app in (task.get("teardown") or {}).get("close_apps", []):
                    close_app(app, suite_before)
                if (task.get("teardown") or {}).get("close_windows"):
                    rules = [{k: sub(str(v), bench_dir) for k, v in r.items()} for r in task["teardown"]["close_windows"]]
                    row["windows_closed"], stayed = close_until_gone(windows_before, rules)
                if not keep_processes:
                    killed = kill_new_processes(procs_before)
                    row["killed_after"] = killed
                    if killed:
                        print(f"       cleaned up: {', '.join(killed)}", flush=True)
                left = ledger.end(mark, close=not keep_processes) + stayed
                if left and not keep_processes:     # 10bk NT2: a leak is a red test, never his cleanup
                    row["passed"] = False
                    row["left_behind"] = left
                    row["checks"].append({"ok": False, "detail": "left behind after teardown: " + ", ".join(left)[:200]})
                    print(f"       FAIL: left behind after teardown: {', '.join(left)[:160]}", flush=True)
                results.append(row)
                quiet_at = time.time()
    finally:
        if gateway is not None:     # it does not follow its parent: stopped here, every exit
            gateway.stop()
        leftovers.sweep()           # 10bk NT2: tabs a running Notepad kept from being discarded go now, if they can
    report = {"label": label, "timestamp": datetime.now(timezone.utc).isoformat(), "openfist_url": OPENFIST_URL, "repeats": repeats,
              "agent": agent, "results": results, "quiet_at": quiet_at}
    if agent == "openclaw":
        report["openclaw_model"] = openclaw_model or openclaw_agent.DEFAULT_MODEL
    if stopped:
        report["stopped"] = stopped
    return report


def outcome_checks(task: Dict[str, Any]) -> List[Dict[str, Any]]:
    """10bn PS2: what must be true afterwards, without which tool or skill did it: a rival may get there its own way."""
    return [c for c in task.get("checks", []) if c.get("type") not in ("trace_contains_tool", "skill_used")]


def summarize(report: Dict[str, Any]) -> str:
    rows = report["results"]
    by_task: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        by_task.setdefault(r["task"], []).append(r)
    lines = [f"# OpenFist bench — {report['label']} ({report['timestamp'][:19]}Z), {report['repeats']} repeats", "",
             "| task | class | pass | median wall s | p95 wall s | median steps | median llm calls | median tokens (p+c) | timeouts |",
             "|---|---|---|---|---|---|---|---|---|"]
    tot_pass = tot = 0
    for task, rs in by_task.items():
        n = len(rs); p = sum(1 for r in rs if r["passed"]); tot += n; tot_pass += p
        walls = sorted(r["wall_s"] for r in rs)
        p95 = walls[min(len(walls) - 1, int(round(0.95 * (len(walls) - 1))))]
        med = lambda k: statistics.median([r[k] for r in rs if isinstance(r.get(k), (int, float))] or [0])
        lines.append(f"| {task} | {rs[0]['class']} | {p}/{n} | {statistics.median(walls):.0f} | {p95:.0f} | {med('steps'):.0f} | {med('llm_calls'):.0f} | {med('prompt_tokens'):.0f}+{med('completion_tokens'):.0f} | {sum(1 for r in rs if r['timed_out'])} |")
    lines += ["", f"**Overall: {tot_pass}/{tot} passed ({100.0 * tot_pass / max(1, tot):.0f}%)**",
              f"Total prompt tokens: {sum(r.get('prompt_tokens') or 0 for r in rows)}, completion: {sum(r.get('completion_tokens') or 0 for r in rows)}, wall: {sum(r['wall_s'] for r in rows):.0f}s"]
    if report.get("stopped"):
        lines.append(f"Stopped early (--away-only): {report['stopped']}")
    return "\n".join(lines)


def compare(a_path: str, b_path: str) -> str:
    for p in (a_path, b_path):
        if not Path(p).is_file():
            return f"compare: no such results file: {p}\n(available: {', '.join(sorted(x.name for x in (HERE / 'results').glob('*.json')))})"
    a = json.loads(Path(a_path).read_text(encoding="utf-8")); b = json.loads(Path(b_path).read_text(encoding="utf-8"))
    def agg(rep):
        out = {}
        for r in rep["results"]:
            d = out.setdefault(r["task"], {"n": 0, "pass": 0, "wall": [], "tok": []})
            d["n"] += 1; d["pass"] += int(r["passed"]); d["wall"].append(r["wall_s"]); d["tok"].append((r.get("prompt_tokens") or 0) + (r.get("completion_tokens") or 0))
        return out
    A, B = agg(a), agg(b)
    lines = [f"| task | {a['label']} pass | {b['label']} pass | wall A→B (median s) | tokens A→B (median) |", "|---|---|---|---|---|"]
    for t in sorted(set(A) | set(B)):
        x, y = A.get(t), B.get(t)
        f = lambda d, k: (f"{statistics.median(d[k]):.0f}" if d and d[k] else "-")
        lines.append(f"| {t} | {x['pass']}/{x['n'] if x else 0} | {y['pass']}/{y['n'] if y else 0} | {f(x,'wall')}→{f(y,'wall')} | {f(x,'tok')}→{f(y,'tok')} |")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", default=str(HERE / "tasks.json"))
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--only", nargs="*", default=None, help="task id globs, e.g. desktop.* files.create_with_content")
    ap.add_argument("--skip", nargs="*", default=None, help="task id globs to leave out (11ce: the nightly hands-off run skips tasks that open apps or touch the clipboard)")
    ap.add_argument("--label", default="run")
    ap.add_argument("--agent-timeout", type=float, default=600.0)
    ap.add_argument("--compare", nargs=2, metavar=("A.json", "B.json"))
    ap.add_argument("--allow-open-editors", action="store_true", help="run desktop tasks even if an editor with a user document is open")
    ap.add_argument("--keep-processes", action="store_true", help="do not kill the apps the agent launched after each task")
    ap.add_argument("--agent", choices=("openfist", "openclaw", "plain"), default="openfist",
                    help="plain (10bn PS2): the same model alone, in a plain tool loop. openclaw: 10bg OC1: run the tasks through OpenClaw (its own folder, a local model) for a head-to-head")
    ap.add_argument("--versus", action="store_true", help="10bn PS2: each task by the same model alone, then through OpenFist; writes docs/BENCHMARKS.md's numbers with --publish")
    ap.add_argument("--publish", metavar="JSON", default="", help="10bn PS2: write docs/BENCHMARKS.md's tables and the raw rows from a --versus results file")
    ap.add_argument("--gpu-report", action="store_true", help="10bn PS3: a few minutes of harmless tasks and the model's speed on this card, written as a report to share; nothing is sent")
    ap.add_argument("--resume", metavar="JSON", default="", help="--versus: finish a file an earlier run left unfinished; its pairs stay")
    ap.add_argument("--max-minutes", type=float, default=0.0, help="--versus: start no new task after this long (the pairs so far are kept)")
    ap.add_argument("--outcome-only", action="store_true", help="judge the result alone: no check on the tool used, no limit on calls or seconds")
    ap.add_argument("--openclaw-model", default="", help="OC1: an ollama/<model> for OpenClaw (default: openclaw_agent.DEFAULT_MODEL)")
    ap.add_argument("--quiet-since", type=float, default=None, help="10bk NT1: when the bench before this one last acted (epoch seconds): that input is not the owner's")
    ap.add_argument("--away-only", action="store_true", help="10bg CAP1: run only while the owner is away; stop before the next task when he is back or playing")
    args = ap.parse_args()

    if args.compare:
        print(compare(*args.compare))
        return
    if args.publish:
        import versus
        print(versus.publish(Path(args.publish)))
        return

    spec = json.loads(Path(args.tasks).read_text(encoding="utf-8"))
    tasks = spec["tasks"]
    if args.versus:     # the tasks neither side had seen first, then the bench's own that a loop without a desktop can be asked
        import versus
        tasks = versus.tasks(tasks)
    if args.gpu_report:
        import gpu_report
        tasks = gpu_report.tasks(tasks)
    if args.only:
        tasks = [t for t in tasks if any(fnmatch.fnmatch(t["id"], g) for g in args.only)]
    if args.skip:
        tasks = [t for t in tasks if not any(fnmatch.fnmatch(t["id"], g) for g in args.skip)]
    if not tasks:
        print("no tasks selected"); return

    # A task whose checks the harness cannot evaluate scores as "unknown check type" — a silent free
    # fail that looks like an agent defect. Generated suites make that easy to hit, so validate first.
    from task_gen import TEMPLATES_BY_NAME, validate_task   # 11ce.2: no suite runs without the harmless rules
    if validate_task is not None:
        rejected = []
        for t in tasks:
            problems = validate_task(t, TEMPLATES_BY_NAME.get(str(t.get("template") or "")))
            if problems:
                rejected.append((t.get("id"), problems))
        if rejected:
            print(f"Refusing to run: {len(rejected)} task(s) are not scoreable as written.")
            for task_id, problems in rejected[:10]:
                print(f"   {task_id}: {'; '.join(problems)}")
            sys.exit(4)

    # sanity: stack reachable?
    try:
        httpx.get(f"{OPENFIST_URL}/health", timeout=5).raise_for_status()
    except Exception as exc:  # noqa: BLE001
        print(f"OpenFist not reachable at {OPENFIST_URL}: {exc}"); sys.exit(2)
    try:
        httpx.get(f"{HOST_URL}/health", timeout=5).raise_for_status()
    except Exception as exc:  # noqa: BLE001
        print(f"WARNING: host-control agent not reachable at {HOST_URL}: {exc} (desktop checks will fail)")

    if any(t.get("class") == "desktop_control" for t in tasks) and not args.allow_open_editors:
        open_docs = editors_with_documents()
        if open_docs:
            # The host agent's typing guard is the real protection: keystrokes only reach a window this run
            # opened or explicitly targeted. When it is live, an open editor is a note, not a blocker — the
            # bench must stay hands-off. Only refuse when that protection is NOT active.
            if typing_guard_active():
                print("Note: these editor windows are open; the host typing guard will keep the agent out of them:")
                for row in open_docs:
                    print(f"   {row}")
            else:
                print("Refusing to run desktop tasks: editor windows hold documents AND the host typing guard is not "
                      "active (OPENFIST_HOST_TYPING_GUARD), so keystrokes could reach them. Close them, start the host "
                      "agent with the guard on, or pass --allow-open-editors:")
                for row in open_docs:
                    print(f"   {row}")
                sys.exit(3)

    if not desktop_session_is_interactive():
        print("WARNING: no interactive desktop session detected (locked workstation, screensaver, or a disconnected "
              "RDP session). Windows refuses synthetic input there, so desktop tasks will fail. Unlock the machine "
              "and re-run; the terminal itself does not need to be visible.")

    if args.away_only:
        why = owner_here(owner_presence(), args.quiet_since, time.time())
        if why:
            print(f"Not started: {why} (--away-only).")
            sys.exit(5)
    if args.gpu_report:
        gpu_report.main(sys.modules[__name__], tasks, args.agent_timeout)
        return
    if args.agent == "openclaw":
        missing = openclaw_agent.available()
        if missing:
            print(f"Not started: {missing} (10bg OC1: OpenClaw is installed in its own folder first)."); sys.exit(6)
    if args.agent == "openclaw" and any(openclaw_agent.needs_gateway(t) for t in tasks):
        hazards = openclaw_desktop_hazards()
        if hazards:
            print("Not started: OpenClaw's desktop tasks act outside OpenFist's typing guard, and these windows are open "
                  "(close them, or leave the desktop tasks out):")
            for row in hazards:
                print(f"   {row}")
            sys.exit(7)
    if args.versus:
        out = versus.run(tasks, args.repeats, args.agent_timeout, args.away_only, args.max_minutes, sys.modules[__name__], args.resume)
        print(f"\n{versus.table(out)}\n\nSaved {out['saved']}")
        return
    report = run_suite(tasks, args.repeats, args.agent_timeout, args.label, keep_processes=args.keep_processes,
                       away_only=args.away_only, agent=args.agent, openclaw_model=args.openclaw_model,
                       quiet_since=args.quiet_since, outcome_only=args.outcome_only)
    out_dir = HERE / "results"; out_dir.mkdir(exist_ok=True)
    stem = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{args.label}"
    (out_dir / f"{stem}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    md = summarize(report)
    (out_dir / f"{stem}.md").write_text(md, encoding="utf-8")
    print("\n" + md)
    print(f"\nSaved {out_dir / (stem + '.json')}")


if __name__ == "__main__":
    main()
