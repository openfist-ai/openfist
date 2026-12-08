"""content_search.py -- the plan's open item from §10v (REQUIREMENTS 11fk.2): which of my files mention X, and "open it".

The owner asks about what is IN his files ("which of my documents mention arbitration", "find the file that says
quarterly budget"), not only their names (that is file_search). Two typed tools:

- `file_contains {phrase, roots, extensions, max_results, max_files, seconds}` (read-only): the files under the
  readable roots (the standard folders and OPENFIST_HOST_READABLE_ROOTS by name, or a folder the file plane lets it
  read) whose TEXT contains the phrase -- case-insensitive, any run of spaces or line breaks between its words. Plain
  text and code by their bytes (UTF-16 with a BOM, else UTF-8); Word, Excel and PowerPoint by their own text
  (office_files); PDF through pypdf when the agent's Python has it (and said plainly when it does not). Newest first,
  each with a short snippet of where it matched (and the line, for text). Bounded and honest about it: a file over
  25 MB is skipped, at most `max_files` files are read in `seconds`, and the reply says how many it read, what it
  skipped and whether it stopped early.
- `file_open {path}`: opens a document with the program this PC opens it with -- the owner's double-click. A program
  or a script (.exe, .bat, .ps1, .lnk ...) is not a document; app_launch starts programs.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import Field

import file_tools as FT
import office_files
import tool_specs
from job_tools import ToolError
from quiet_spawn import quiet_popen   # every child process through the one door (11r)

TEXT_KINDS = {"txt", "md", "markdown", "csv", "tsv", "log", "json", "xml", "yaml", "yml", "ini", "cfg", "conf", "toml",
              "py", "js", "ts", "tsx", "jsx", "cs", "java", "c", "cpp", "h", "hpp", "go", "rs", "rb", "php", "html", "htm",
              "css", "sql", "ps1", "psm1", "bat", "cmd", "sh", "rtf", "eml", "srt", "vtt", "tex", "gd", "lua", "kt", "swift"}
OFFICE_KINDS = {"docx", "xlsx", "pptx"}
PDF_KINDS = {"pdf"}
SKIP_DIRS = {"node_modules", "__pycache__", ".git", ".svn", ".hg", "venv", ".venv", "$recycle.bin", "appdata", ".cache",
             "site-packages", "dist", "build", "obj", "bin"}
MAX_BYTES = 25 * 1024 * 1024
MAX_WALK = 200_000
PROGRAM_SUFFIXES = {".exe", ".bat", ".cmd", ".com", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".msi",
                    ".msp", ".lnk", ".scr", ".pif", ".jar", ".reg", ".cpl", ".hta", ".sh", ".app", ".command", ".url"}
_PORTS: Dict[str, Any] = {"roots": None}


def configure(roots: Callable[[Any], List[Path]]) -> None:
    """roots(names) -> the readable folders those standard names (or all, for none) stand for."""
    _PORTS["roots"] = roots


# ============================================================================================== matching
def phrase_pattern(phrase: str) -> "re.Pattern[str]":
    words = [re.escape(w) for w in re.split(r"\s+", str(phrase or "").strip()) if w]
    if not words:
        raise ToolError(400, "file_contains needs a phrase to look for")
    return re.compile(r"\s+".join(words), re.IGNORECASE)


def snippet(text: str, m: "re.Match[str]", width: int = 70) -> str:
    start, end = max(0, m.start() - width), min(len(text), m.end() + width)
    s = re.sub(r"\s+", " ", text[start:end]).strip()
    return ("…" if start else "") + s + ("…" if end < len(text) else "")


def text_of(path: Path, kind: str) -> Tuple[Optional[str], str]:
    """(the text, "") or (None, why it was not read)."""
    if kind in TEXT_KINDS:
        data = path.read_bytes()
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            return data.decode("utf-16", errors="ignore"), ""
        if b"\x00" in data[:4096]:
            return None, "binary"
        return data.decode("utf-8", errors="ignore"), ""
    if kind in OFFICE_KINDS:
        try:
            with zipfile.ZipFile(path) as z:
                return {"docx": office_files.read_docx, "xlsx": office_files.read_xlsx, "pptx": office_files.read_pptx}[kind](z), ""
        except (zipfile.BadZipFile, KeyError, ValueError):
            return None, "unreadable"
    if kind in PDF_KINDS:
        try:
            import pypdf  # type: ignore
        except ImportError:
            return None, "no PDF reader"
        try:
            reader = pypdf.PdfReader(str(path))
            return "\n".join((page.extract_text() or "") for page in reader.pages[:300]), ""
        except Exception:  # noqa: BLE001 -- a damaged or encrypted PDF is skipped, not a failure of the search
            return None, "unreadable"
    return None, "kind"


def _kinds(extensions: List[str]) -> set:
    asked = {e.lower().lstrip(".") for e in extensions if str(e).strip()}
    return asked or (TEXT_KINDS | OFFICE_KINDS | PDF_KINDS)


CLOUD_ONLY = 0x00400000 | 0x00040000 | 0x00001000   # RECALL_ON_DATA_ACCESS | RECALL_ON_OPEN | OFFLINE: reading downloads it


def candidates(roots: List[Path], kinds: set, limit: int = MAX_WALK, folder_hint: str = "", deadline: float = 0.0,
               clock: Callable[[], float] = time.monotonic) -> Tuple[List[Tuple[float, int, Path]], str, Dict[str, int]]:
    """Every file of those kinds under the roots (in a folder whose name holds `folder_hint`, when given), newest first.
    11fk.2 live (26,312 files in his Documents): os.walk plus a stat per file took the whole budget before one file was
    read. A scandir walk reads size and time from the directory listing itself (no call per file on Windows), and the
    walk stops at `deadline`, keeping what it found. A file that is only in the cloud (OneDrive's placeholder) is
    counted, never opened: reading it would download it. Returns (files, why the walk stopped early or "", skipped)."""
    hint = folder_hint.strip().lower()
    out: List[Tuple[float, int, Path]] = []
    skipped: Dict[str, int] = {}
    seen, walked, stopped = set(), 0, ""
    for root in roots:
        stack = [(str(root), root.name.lower())]
        while stack and not stopped:
            here, trail = stack.pop()
            try:
                entries = list(os.scandir(here))
            except OSError:
                continue
            for e in entries:
                walked += 1
                if walked > limit:
                    stopped = "the folder walk hit its limit"
                    break
                if deadline and walked % 500 == 0 and clock() > deadline:
                    stopped = "the folder walk used its share of the time"
                    break
                name = e.name
                try:
                    if e.is_dir(follow_symlinks=False):
                        if name.lower() not in SKIP_DIRS and not name.startswith("."):
                            stack.append((e.path, trail + "\\" + name.lower()))
                        continue
                except OSError:
                    continue
                kind = name.rsplit(".", 1)[-1].lower() if "." in name else ""
                if kind not in kinds or name.startswith("~$"):        # ~$ = Office's lock file beside an open document
                    continue
                if hint and hint not in trail:
                    continue
                key = os.path.normcase(e.path)
                if key in seen:
                    continue
                seen.add(key)
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                if getattr(st, "st_file_attributes", 0) & CLOUD_ONLY:
                    skipped["only in the cloud"] = skipped.get("only in the cloud", 0) + 1
                    continue
                out.append((st.st_mtime, st.st_size, Path(e.path)))
        if stopped:
            break
    out.sort(key=lambda t: t[0], reverse=True)
    return out, stopped, skipped


def search(roots: List[Path], phrase: str, kinds: set, max_results: int = 20, max_files: int = 5000,
           seconds: float = 60.0, clock: Callable[[], float] = time.monotonic, folder_hint: str = "") -> Dict[str, Any]:
    pat = phrase_pattern(phrase)
    began = clock()
    files, walk_stop, skipped = candidates(roots, kinds, folder_hint=folder_hint, deadline=began + seconds * 0.4, clock=clock)
    matches: List[Dict[str, Any]] = []
    read, stopped = 0, ""
    for mtime, size, p in files:
        if len(matches) >= max_results:
            stopped = f"found {max_results}, the most it lists"
            break
        if read >= max_files:
            stopped = f"read {max_files} files, the most it reads at once"
            break
        if clock() - began > seconds:
            stopped = f"{int(seconds)} seconds were up"
            break
        if size > MAX_BYTES:
            skipped["over 25 MB"] = skipped.get("over 25 MB", 0) + 1
            continue
        kind = p.suffix.lower().lstrip(".")
        try:
            text, why = text_of(p, kind)
        except OSError:
            text, why = None, "unreadable"
        if text is None:
            skipped[why] = skipped.get(why, 0) + 1
            continue
        read += 1
        m = pat.search(text)
        if not m:
            continue
        hit = {"path": str(p), "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime)), "bytes": size,
               "kind": kind, "snippet": snippet(text, m), "count": min(len(pat.findall(text)), 999)}
        if kind in TEXT_KINDS:
            hit["line"] = text.count("\n", 0, m.start()) + 1
        matches.append(hit)
    return {"ok": True, "phrase": phrase, "matches": matches, "files_read": read, "candidates": len(files),
            "skipped": skipped, "stopped_early": "; ".join(x for x in (walk_stop, stopped) if x),
            "roots_searched": [str(r) for r in roots], "seconds": round(clock() - began, 2)}


# ================================================================================================ the tools
class FileContainsArgs(tool_specs.ToolArgs):
    phrase: str = Field(..., min_length=1, max_length=300)
    roots: List[str] = Field(default_factory=list, description="standard folders by name (documents, downloads, desktop ...) or "
                                                               "absolute folders; none = every readable folder")
    extensions: List[str] = Field(default_factory=list, description="e.g. [\"pdf\", \"docx\"]; none = text, code, Office and PDF")
    folder_hint: str = Field("", max_length=80, description="only files in a folder whose name holds this (\"my Legal folder\")")
    max_results: int = Field(20, ge=1, le=200)
    max_files: int = Field(20000, ge=1, le=50000)
    seconds: float = Field(60.0, ge=1, le=600)


def _roots(requested: List[str]) -> List[Path]:
    names = [r for r in requested if r.strip() and not Path(r).is_absolute()]
    folders = [r for r in requested if r.strip() and Path(r).is_absolute()]
    picked: List[Path] = []
    for f in folders:
        p = FT.ctx().resolve_read(f)            # the file plane decides, as for office_read (owner's words, key roots)
        if not p.is_dir():
            raise ToolError(404, f"no folder {p}")
        picked.append(p)
    if names or not folders:
        if _PORTS["roots"] is None:
            raise ToolError(503, "file_contains is not bound to the agent's readable folders")
        picked += [r for r in _PORTS["roots"](names) if r not in picked]
    return picked


@tool_specs.register("file_contains", FileContainsArgs, "Which files mention a phrase: text, code, Word, Excel, PowerPoint and PDF "
                     "under the standard folders (or a folder named), newest first, with where it matched.", group="files", read_only=True)
def file_contains(a: FileContainsArgs) -> Dict[str, Any]:
    out = search(_roots(a.roots), a.phrase, _kinds(a.extensions), a.max_results, a.max_files, a.seconds, folder_hint=a.folder_hint)
    if out["skipped"].get("no PDF reader"):
        out["note"] = (f"{out['skipped']['no PDF reader']} PDF(s) were not read: the agent's PDF reader (pypdf) is not installed yet; "
                       "it installs itself the next time the agent starts")
    return out


class FileOpenArgs(tool_specs.ToolArgs):
    path: str = Field(..., min_length=1)


def open_with_default(path: Path) -> None:
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606 -- the owner's double-click
    elif sys.platform == "darwin":
        quiet_popen(["open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603,S607
    else:
        quiet_popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603,S607


@tool_specs.register("file_open", FileOpenArgs, "Open a document with the program this PC opens it with (a double-click). "
                     "Programs and scripts are started with app_launch, not this.", group="files")
def file_open(a: FileOpenArgs) -> Dict[str, Any]:
    path = FT.ctx().resolve_read(a.path)
    if not path.exists():
        raise ToolError(404, f"no file {path}")
    if path.suffix.lower() in PROGRAM_SUFFIXES:
        raise ToolError(400, f"{path.name} is a program or script, not a document: app_launch starts programs")
    try:
        open_with_default(path)
    except OSError as exc:
        raise ToolError(500, f"could not open {path.name}: {exc}") from None
    return {"ok": True, "opened": str(path)}
