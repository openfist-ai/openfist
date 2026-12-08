"""screen_reader.py -- wishlist D3 (REQUIREMENTS 11fj.18): reading a screen that has no accessibility tree.

`ui_tree` reads what an app tells Windows' UI Automation; games, canvas apps, remote-desktop windows and many Electron
screens tell it nothing, so the agent was left with a picture and no words or places. `screen_text` reads the screen's
TEXT with the OCR engine already on the machine -- Windows' own (Windows.Media.Ocr, every Windows 10/11, nothing to
install, nothing leaves the PC), or Tesseract where it is installed (Linux, a Mac) -- and answers each line with its
box and centre in screen coordinates, so "click Continue" works where there is no tree: `find` names the words, the
answer gives the place, mouse_click goes there. `screenshot_marks` uses the same lines as its marks when the tree is
empty.

Windows' engine reads images up to OcrEngine.MaxImageDimension (2600 px a side); a larger screen is read in
overlapping tiles, a line cut by a tile's inner edge is taken from the tile that holds it whole, and duplicates from
the overlap are dropped.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

import tool_specs
from job_tools import ToolError
from quiet_spawn import quiet_run

MAX_SIDE = 2600
OVERLAP = 400
EDGE = 4
_PORTS: Dict[str, Any] = {"grab": None, "offset": None}

_WIN_OCR = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false   # 10aw: the text read is UTF-8, not the OEM code page
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, [Type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $null = $task.Wait(-1); $task.Result }
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $engine) { throw 'no OCR language is installed for this user' }
$out = @()
foreach ($p in $args) {
  $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($p)) ([Windows.Storage.StorageFile])
  $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
  $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
  $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
  $res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
  $lines = @(foreach ($l in $res.Lines) { @{ text = $l.Text; words = @(foreach ($w in $l.Words) { $r = $w.BoundingRect; ,@(([int]$r.X), ([int]$r.Y), ([int]($r.X + $r.Width)), ([int]($r.Y + $r.Height))) }) } })
  $stream.Dispose()
  $out += ,@{ path = $p; lines = $lines }
}
ConvertTo-Json -InputObject @($out) -Depth 6 -Compress
"""


def configure(grab: Callable[[Optional[Tuple[int, int, int, int]], bool], Any], offset: Callable[[bool], Tuple[int, int]]) -> None:
    """The agent's own screenshot (region, all_screens) and where that image's (0, 0) is on the virtual screen."""
    _PORTS.update(grab=grab, offset=offset)


# ---------------------------------------------------------------------------------------------------- pure parts
def tiles(width: int, height: int, max_side: int = MAX_SIDE, overlap: int = OVERLAP) -> List[Tuple[int, int, int, int]]:
    """Boxes (l, t, r, b) no bigger than max_side that cover the image, overlapping by at least `overlap`."""
    def spans(n: int) -> List[Tuple[int, int]]:
        if n <= max_side:
            return [(0, n)]
        step = max_side - overlap
        out, start = [], 0
        while True:
            end = min(n, start + max_side)
            out.append((end - max_side, end))
            if end >= n:
                return out
            start += step
    return [(l, t, r, b) for (t, b) in spans(height) for (l, r) in spans(width)]


def _union(rects: List[List[int]]) -> List[int]:
    return [min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects)]


def parse_windows(text: str) -> Dict[str, List[Dict[str, Any]]]:
    """{path: [{text, rect}]} from the PowerShell script's JSON (rects in the tile's own pixels)."""
    try:
        data = json.loads(str(text or "").strip() or "[]")
    except ValueError:
        return {}
    data = [data] if isinstance(data, dict) else data
    out: Dict[str, List[Dict[str, Any]]] = {}
    for item in data or []:
        if not isinstance(item, dict):
            continue
        lines = item.get("lines") or []
        lines = [lines] if isinstance(lines, dict) else lines
        got = []
        for ln in lines:
            if not isinstance(ln, dict) or not str(ln.get("text") or "").strip():
                continue
            words = ln.get("words") or []
            if words and isinstance(words[0], (int, float)):          # PowerShell flattened the boxes: four numbers each
                words = [words[i:i + 4] for i in range(0, len(words) - 3, 4)]
            rects = [list(map(int, w)) for w in words if isinstance(w, list) and len(w) == 4]
            if rects:
                got.append({"text": str(ln["text"]).strip(), "rect": _union(rects)})
        out[str(item.get("path") or "")] = got
    return out


def parse_tesseract(tsv: str) -> List[Dict[str, Any]]:
    """`tesseract img stdout tsv`: words (level 5) grouped into their lines."""
    groups: Dict[Tuple[str, str, str, str], Dict[str, Any]] = {}
    order: List[Tuple[str, str, str, str]] = []
    rows = str(tsv or "").splitlines()
    for row in rows[1:]:
        f = row.split("\t")
        if len(f) < 12 or f[0] != "5" or not f[11].strip():
            continue
        try:
            if float(f[10]) < 30:
                continue
            l, t, w, h = (int(f[6]), int(f[7]), int(f[8]), int(f[9]))
        except ValueError:
            continue
        key = (f[1], f[2], f[3], f[4])
        if key not in groups:
            groups[key] = {"words": [], "rects": []}
            order.append(key)
        groups[key]["words"].append(f[11].strip())
        groups[key]["rects"].append([l, t, l + w, t + h])
    return [{"text": " ".join(groups[k]["words"]), "rect": _union(groups[k]["rects"])} for k in order]


def merge(per_tile: List[Tuple[Tuple[int, int, int, int], List[Dict[str, Any]]]], width: int, height: int) -> List[Dict[str, Any]]:
    """Tile lines into image coordinates: a line touching an INNER tile edge is cut (another tile holds it whole) and
    dropped; a line two tiles both read whole is kept once. Top to bottom, left to right."""
    kept: List[Dict[str, Any]] = []
    for (l, t, r, b), lines in per_tile:
        for ln in lines:
            x0, y0, x1, y1 = ln["rect"]
            cut = (x0 <= EDGE and l > 0) or (x1 >= (r - l) - EDGE and r < width) or (y0 <= EDGE and t > 0) or (y1 >= (b - t) - EDGE and b < height)
            if cut and len(per_tile) > 1:
                continue
            rect = [x0 + l, y0 + t, x1 + l, y1 + t]
            cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
            if any(k["text"] == ln["text"] and abs(k["center"][0] - cx) <= 8 and abs(k["center"][1] - cy) <= 8 for k in kept):
                continue
            kept.append({"text": ln["text"], "rect": rect, "center": [cx, cy]})
    kept.sort(key=lambda k: (k["rect"][1] // 10, k["rect"][0]))
    return kept


def find(lines: List[Dict[str, Any]], words: str) -> List[Dict[str, Any]]:
    """Lines that contain the words (case and spacing ignored), best first: exact line, then shortest containing."""
    want = re.sub(r"\s+", " ", str(words or "")).strip().lower()
    if not want:
        return []
    hits = [ln for ln in lines if want in re.sub(r"\s+", " ", ln["text"]).lower()]
    return sorted(hits, key=lambda ln: (ln["text"].strip().lower() != want, len(ln["text"])))


def shift(lines: List[Dict[str, Any]], dx: int, dy: int) -> List[Dict[str, Any]]:
    """Image coordinates -> screen coordinates (a region's corner, or the virtual screen's, can be anywhere)."""
    if not dx and not dy:
        return lines
    return [dict(ln, rect=[ln["rect"][0] + dx, ln["rect"][1] + dy, ln["rect"][2] + dx, ln["rect"][3] + dy],
                 center=[ln["center"][0] + dx, ln["center"][1] + dy]) for ln in lines]


# ---------------------------------------------------------------------------------------------------- the engines
def engine() -> str:
    if os.name == "nt":
        return "windows"
    return "tesseract" if shutil.which("tesseract") else ""


def read_image(image: Any, run: Callable[..., Any] = quiet_run) -> Tuple[str, List[Dict[str, Any]]]:
    """(engine, lines in the image's own pixels). Raises ToolError when no engine is on this machine."""
    eng = engine()
    if not eng:
        raise ToolError(501, "no OCR engine on this machine: Windows has one built in; elsewhere install Tesseract "
                             "(apt install tesseract-ocr, brew install tesseract)")
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    width, height = image.size
    boxes = tiles(width, height) if eng == "windows" else [(0, 0, width, height)]
    with tempfile.TemporaryDirectory(prefix="of-ocr-") as tmp:
        paths = []
        for i, box in enumerate(boxes):
            p = str(Path(tmp) / f"tile{i}.png")
            (image if box == (0, 0, width, height) else image.crop(box)).save(p, format="PNG")
            paths.append(p)
        per_tile: List[Tuple[Tuple[int, int, int, int], List[Dict[str, Any]]]] = []
        if eng == "windows":
            script = Path(tmp) / "ocr.ps1"
            script.write_text(_WIN_OCR, encoding="utf-8-sig")         # Windows PowerShell 5.1: the WinRT projection lives there
            proc = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script), *paths],
                       capture_output=True, text=True, timeout=90)
            if proc.returncode != 0:
                raise ToolError(502, "Windows OCR failed: " + (proc.stderr or proc.stdout or "").strip()[-300:])
            parsed = parse_windows(proc.stdout)
            per_tile = [(box, parsed.get(p, [])) for box, p in zip(boxes, paths)]
        else:
            proc = run(["tesseract", paths[0], "stdout", "tsv"], capture_output=True, text=True, timeout=90)
            if proc.returncode != 0:
                raise ToolError(502, "tesseract failed: " + (proc.stderr or "").strip()[-300:])
            per_tile = [(boxes[0], parse_tesseract(proc.stdout))]
    return eng, merge(per_tile, width, height)


def nodes_for_marks(image: Any) -> List[Dict[str, Any]]:
    """screenshot_marks' fallback: the text lines as marks when the accessibility tree gave none."""
    try:
        _eng, lines = read_image(image)
    except Exception:  # noqa: BLE001 -- the marks stay empty as before
        return []
    return [{"id": None, "type": "Text", "name": ln["text"][:80], "rect": ln["rect"]} for ln in lines]


# ---------------------------------------------------------------------------------------------------- the tool
class ScreenTextArgs(BaseModel):
    find: str = Field("", max_length=200, description="words to locate; the answer lists the lines that contain them, best first")
    x: Optional[int] = Field(None, description="a region's left edge (screen pixels); with y, width, height")
    y: Optional[int] = None
    width: Optional[int] = Field(None, ge=8)
    height: Optional[int] = Field(None, ge=8)
    all_screens: bool = Field(False, description="every monitor, not just the primary")
    max_lines: int = Field(200, ge=1, le=1000)


@tool_specs.register("screen_text", ScreenTextArgs, "Read the text on the screen with this PC's own OCR (no accessibility tree "
                     "needed): each line with its box and centre in screen pixels; `find` locates words to click.",
                     group="screen", read_only=True)
def screen_text(a: ScreenTextArgs) -> Dict[str, Any]:
    grab, offset = _PORTS.get("grab"), _PORTS.get("offset")
    if not callable(grab):
        raise ToolError(503, "the screen reader is not configured on this agent")
    region = (int(a.x), int(a.y), int(a.width), int(a.height)) if None not in (a.x, a.y, a.width, a.height) else None
    image = grab(region, bool(a.all_screens))
    eng, lines = read_image(image)
    dx, dy = (region[0], region[1]) if region else (offset(bool(a.all_screens)) if callable(offset) else (0, 0))
    lines = shift(lines, int(dx), int(dy))
    out: Dict[str, Any] = {"ok": True, "engine": eng, "size": list(image.size), "line_count": len(lines), "lines": lines[:a.max_lines],
                           "text": "\n".join(ln["text"] for ln in lines[:a.max_lines])}
    if a.find:
        hits = find(lines, a.find)
        out["matches"] = hits[:10]
        out["found"] = bool(hits)
        if hits:
            out["hint"] = f"mouse_click at {hits[0]['center']} clicks “{hits[0]['text'][:60]}”."
    if sys.platform == "win32" and not lines:
        out["note"] = "no text was read: the screen may be locked, blank, or the text too small"
    return out
