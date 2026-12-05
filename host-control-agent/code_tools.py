"""code_tools.py -- wishlist W3.4 (G3, B2's parsers): code context a local model can reason over (REQUIREMENTS 11eq).

A model reasons far better over `ClientNode.cs:1248: CS0103 'mount' does not exist` than over 300 lines of raw build
output; structure is the cheapest intelligence a local model can get (PLAN 10ak). Four tools, the parsers pure:

- `read_range {path, start, end}` -- numbered lines and the file's sha256 (what an edit's base_sha needs).
- `repo_map {root, goal, limit}` -- the repo's files ranked by the goal's words in their path and their symbols;
  symbols from universal-ctags when it is on PATH, else a regex pass for py, cs, ts/js, go, rs, c/cpp/h, java, gd.
- `build_parse {text}` -- MSBuild/dotnet, gcc/clang, tsc, cargo, go, python tracebacks and Godot script errors into
  [{file, line, col, severity, code, message, tool}], deduplicated (MSBuild prints every error twice).
- `test_parse {path | text}` -- TRX, JUnit XML, pytest's JSON report, and pytest's own terminal output into a summary
  and the failures with their message (and file:line where the format says).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pydantic import Field, model_validator

import file_tools as FT
import tool_specs
from job_tools import ToolError
from quiet_spawn import quiet_run

MAX_RANGE_LINES = 2000
SYMBOL_FILE_BYTES = 1024 * 1024
SKIP_DIRS = {".git", "node_modules", "bin", "obj", "__pycache__", ".venv", "venv", ".godot", ".import", "build", "dist",
             "target", ".idea", ".vs", ".mypy_cache", ".pytest_cache"}


# --------------------------------------------------------------------------- read_range
class ReadRangeArgs(tool_specs.ToolArgs):
    path: str
    start: int = Field(1, ge=1)
    end: int = Field(0, ge=0, description="the last line to show; 0 = start + 199")


@tool_specs.register("read_range", ReadRangeArgs, "Lines start..end of a text file, numbered, with the file's sha256 (an "
                     "edit's base_sha).", group="code", read_only=True)
def read_range(a: ReadRangeArgs) -> Dict[str, Any]:
    path = FT.ctx().resolve_read(a.path)
    if not path.is_file():
        raise ToolError(404, f"no file {path}")
    data = path.read_bytes()
    text = data.decode("utf-8", "replace")
    lines = text.splitlines()
    end = a.end or a.start + 199
    end = min(end, len(lines), a.start + MAX_RANGE_LINES - 1)
    width = len(str(max(end, 1)))
    shown = [f"{n:>{width}}| {lines[n - 1]}" for n in range(a.start, end + 1)] if a.start <= len(lines) else []
    return {"ok": True, "path": str(path), "sha256": FT.sha256_bytes(data), "total_lines": len(lines),
            "start": a.start, "end": end if shown else a.start - 1, "text": "\n".join(shown)}


# --------------------------------------------------------------------------- repo_map
SYMBOL_PATTERNS: Dict[str, List[re.Pattern]] = {
    ".py": [re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+(\w+)")],
    ".cs": [re.compile(r"\b(?:class|interface|struct|enum|record)\s+(\w+)"),
            re.compile(r"^\s*(?:(?:public|private|protected|internal|static|virtual|override|abstract|async|sealed|partial|new|extern|unsafe)\s+)+"
                       r"[\w<>\[\],.?\s]+?\s+(\w+)\s*\([^;]*$")],
    ".ts": [re.compile(r"\b(?:function|class|interface|type|enum)\s+(\w+)"),
            re.compile(r"\b(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?(?:\(|function\b|[\w$]+\s*=>)")],
    ".go": [re.compile(r"^func\s+(?:\([^)]*\)\s*)?(\w+)"), re.compile(r"^type\s+(\w+)")],
    ".rs": [re.compile(r"\bfn\s+(\w+)"), re.compile(r"\b(?:struct|enum|trait|mod)\s+(\w+)"), re.compile(r"^impl(?:<[^>]*>)?\s+(\w+)")],
    ".c": [re.compile(r"^(?!\s*(?:if|for|while|switch|return)\b)[A-Za-z_][\w\s\*&:<>,]*?\b(\w+)\s*\([^;]*$"),
           re.compile(r"\b(?:struct|class|enum|union)\s+(\w+)\s*[{:]")],
    ".java": [re.compile(r"\b(?:class|interface|enum|record)\s+(\w+)"),
              re.compile(r"^\s*(?:(?:public|private|protected|static|final|abstract|synchronized)\s+)+[\w<>\[\],.?\s]+?\s+(\w+)\s*\(")],
    ".gd": [re.compile(r"^(?:static\s+)?func\s+(\w+)"), re.compile(r"^class_name\s+(\w+)"), re.compile(r"^class\s+(\w+)"),
            re.compile(r"^signal\s+(\w+)")],
}
for _ext, _same in ((".tsx", ".ts"), (".js", ".ts"), (".jsx", ".ts"), (".mjs", ".ts"), (".cpp", ".c"), (".cc", ".c"),
                    (".h", ".c"), (".hpp", ".c"), (".kt", ".java")):
    SYMBOL_PATTERNS[_ext] = SYMBOL_PATTERNS[_same]
NOT_SYMBOLS = {"if", "for", "while", "switch", "return", "new", "else", "catch", "using", "lock", "foreach", "sizeof", "main"}


def symbols_of(path: Path, text: Optional[str] = None) -> List[Tuple[str, int]]:
    pats = SYMBOL_PATTERNS.get(path.suffix.lower())
    if not pats:
        return []
    if text is None:
        try:
            if path.stat().st_size > SYMBOL_FILE_BYTES:
                return []
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
    out: List[Tuple[str, int]] = []
    seen = set()
    for n, line in enumerate(text.splitlines(), 1):
        for p in pats:
            m = p.search(line)
            if m and m.group(1) not in NOT_SYMBOLS and (m.group(1), n) not in seen:
                seen.add((m.group(1), n))
                out.append((m.group(1), n))
                break
    return out


def _ctags(root: Path, files: List[Path]) -> Optional[Dict[str, List[Tuple[str, int]]]]:
    exe = shutil.which("ctags")
    if not exe:
        return None
    try:
        r = quiet_run([exe, "--output-format=json", "--fields=+n", "-f", "-", "-L", "-"], cwd=str(root), input="\n".join(
            str(f.relative_to(root)) for f in files), capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    if r.returncode != 0 or not r.stdout.startswith("{"):
        return None                                                     # an Exuberant/BSD ctags: no JSON, use regexes
    tags: Dict[str, List[Tuple[str, int]]] = {}
    for line in r.stdout.splitlines():
        try:
            t = json.loads(line)
        except ValueError:
            continue
        if t.get("_type") == "tag":
            tags.setdefault(str(Path(t["path"])), []).append((t["name"], int(t.get("line") or 0)))
    return tags


def _files(root: Path, max_files: int) -> List[Path]:
    listed = FT._repo_files(root) if (root / ".git").exists() else None
    if listed is None:
        listed = []
        for dirpath, dirnames, names in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
            listed.extend(Path(dirpath) / n for n in names)
            if len(listed) > max_files * 2:
                break
    return [p for p in listed if p.is_file()][:max_files]


def words(goal: str) -> List[str]:
    """The goal's words, lower case, camelCase and snake_case split, short and common words dropped."""
    parts = re.findall(r"[A-Za-z][a-z0-9]*|[A-Z]+(?![a-z])|\d+", goal or "")
    stop = {"the", "and", "for", "with", "that", "this", "from", "into", "when", "make", "add", "fix", "a", "an", "to", "of",
            "in", "on", "it", "is", "be", "or"}
    return [w for w in dict.fromkeys(p.lower() for p in parts) if len(w) > 2 and w not in stop]


def _split(name: str) -> List[str]:
    return [p.lower() for p in re.findall(r"[A-Za-z][a-z0-9]*|[A-Z]+(?![a-z])|\d+", name)]


def rank(root: Path, files: List[Path], symbols: Dict[str, List[Tuple[str, int]]], goal: str) -> List[Dict[str, Any]]:
    want = set(words(goal))
    out = []
    for f in files:
        rel = f.relative_to(root).as_posix()
        syms = symbols.get(str(f.relative_to(root))) or symbols.get(rel) or []
        path_words = set(_split(rel))
        score = 3.0 * len(want & path_words)
        hits = []
        for name, line in syms:
            k = len(want & set(_split(name)))
            if k:
                score += 1.0 * k
                hits.append({"name": name, "line": line})
        out.append({"path": rel, "score": score, "symbols": len(syms),
                    "matching_symbols": hits[:12], "top_symbols": [{"name": n, "line": ln} for n, ln in syms[:8]]})
    out.sort(key=lambda r: (-r["score"], -r["symbols"], r["path"]))
    return out


class RepoMapArgs(tool_specs.ToolArgs):
    root: str
    goal: str = Field("", description="what the work is about; files are ranked by its words")
    limit: int = Field(40, ge=1, le=500)
    max_files: int = Field(5000, ge=1, le=50000)


@tool_specs.register("repo_map", RepoMapArgs, "The repo's files ranked against a goal, with their symbols (ctags when "
                     "present, else a regex pass): where to start reading.", group="code", read_only=True)
def repo_map(a: RepoMapArgs) -> Dict[str, Any]:
    root = FT.ctx().resolve_read(a.root)
    if not root.is_dir():
        raise ToolError(404, f"no folder {root}")
    files = _files(root, a.max_files)
    tags = _ctags(root, [f for f in files if f.suffix.lower() in SYMBOL_PATTERNS])
    engine = "ctags" if tags is not None else "regex"
    if tags is None:
        tags = {str(f.relative_to(root)): symbols_of(f) for f in files if f.suffix.lower() in SYMBOL_PATTERNS}
    ranked = rank(root, files, tags, a.goal)
    return {"ok": True, "root": str(root), "engine": engine, "files": len(files), "goal_words": words(a.goal),
            "ranked": ranked[: a.limit]}


# --------------------------------------------------------------------------- build_parse
_MSBUILD = re.compile(r"^\s*(?P<file>[^\s(][^(\r\n]*?)\((?P<line>\d+)(?:,(?P<col>\d+))?(?:,\d+,\d+)?\)\s*:\s*"
                      r"(?P<sev>error|warning)\s+(?P<code>[A-Z]{1,4}\d{3,5})\s*:\s*(?P<msg>.+?)(?:\s+\[[^\]]+\])?\s*$")
_TSC_PRETTY = re.compile(r"^(?P<file>[^\s:][^:\r\n]*?\.[jt]sx?):(?P<line>\d+):(?P<col>\d+)\s+-\s+(?P<sev>error|warning)\s+"
                         r"(?P<code>TS\d+):\s*(?P<msg>.+)$")
_GCC = re.compile(r"^(?P<file>(?:[A-Za-z]:)?[^:\r\n]+?):(?P<line>\d+):(?:(?P<col>\d+):)?\s*(?P<sev>fatal error|error|warning|note):\s*"
                  r"(?P<msg>.+?)(?:\s+\[(?P<code>-W[\w-]+)\])?$")
_GO = re.compile(r"^(?P<file>[^\s:]+\.go):(?P<line>\d+):(?P<col>\d+):\s*(?P<msg>.+)$")
_CARGO_HEAD = re.compile(r"^(?P<sev>error|warning)(?:\[(?P<code>E\d+)\])?:\s*(?P<msg>.+)$")
_CARGO_AT = re.compile(r"^\s*-->\s*(?P<file>.+?):(?P<line>\d+):(?P<col>\d+)\s*$")
_PY_FRAME = re.compile(r'^\s*File "(?P<file>.+)", line (?P<line>\d+)(?:, in (?P<func>.+))?$')
_PY_END = re.compile(r"^(?P<type>[A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Warning|Failure))(?::\s*(?P<msg>.*))?$")
_GODOT_HEAD = re.compile(r"^(?:SCRIPT ERROR|ERROR|WARNING|USER ERROR|USER WARNING|SCRIPT WARNING):\s*(?P<msg>.+)$")
_GODOT_AT = re.compile(r"^\s+at:\s*(?P<func>.*?)\s*\((?P<file>res://[^:)]+):(?P<line>\d+)\)")


def _diag(tool: str, file: str, line: Any, col: Any, sev: str, code: str, msg: str) -> Dict[str, Any]:
    sev = (sev or "error").lower()
    return {"file": file.strip(), "line": int(line) if line else None, "col": int(col) if col else None,
            "severity": "error" if sev in {"fatal error", "error"} else sev, "code": code or "", "message": msg.strip(), "tool": tool}


ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def parse_build(text: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    lines = ANSI.sub("", text or "").splitlines()                       # tsc --pretty, cargo and gcc colour their output
    pending_cargo: Optional[Dict[str, str]] = None
    pending_godot: Optional[Tuple[str, str]] = None
    frames: List[Tuple[str, str]] = []
    for raw in lines:
        line = raw.rstrip()
        if pending_cargo is not None:
            m = _CARGO_AT.match(line)
            if m:
                out.append(_diag("cargo", m["file"], m["line"], m["col"], pending_cargo["sev"], pending_cargo["code"], pending_cargo["msg"]))
                pending_cargo = None
                continue
            if line and not line.startswith(" ") and not line.startswith("|"):
                pending_cargo = None
        if pending_godot is not None:
            m = _GODOT_AT.match(line)
            if m:
                out.append(_diag("godot", m["file"], m["line"], None, pending_godot[0], "", pending_godot[1]))
                pending_godot = None
                continue
            pending_godot = None
        m = _MSBUILD.match(line)
        if m:
            tool = "tsc" if m["code"].startswith("TS") else "msbuild"
            out.append(_diag(tool, m["file"], m["line"], m["col"], m["sev"], m["code"], m["msg"]))
            continue
        m = _TSC_PRETTY.match(line)
        if m:
            out.append(_diag("tsc", m["file"], m["line"], m["col"], m["sev"], m["code"], m["msg"]))
            continue
        m = _GO.match(line)
        if m:
            out.append(_diag("go", m["file"], m["line"], m["col"], "error", "", m["msg"]))
            continue
        m = _GCC.match(line)
        if m and not line.lstrip().startswith("File "):
            out.append(_diag("gcc", m["file"], m["line"], m["col"], m["sev"], m["code"] or "", m["msg"]))
            continue
        m = _CARGO_HEAD.match(line)
        if m:
            pending_cargo = {"sev": m["sev"], "code": m["code"] or "", "msg": m["msg"]}
            continue
        m = _GODOT_HEAD.match(line)
        if m:
            sev = "warning" if "WARNING" in line.split(":", 1)[0] else "error"
            pending_godot = (sev, m["msg"])
            continue
        m = _PY_FRAME.match(line)
        if m:
            frames.append((m["file"], m["line"]))
            continue
        if frames:
            m = _PY_END.match(line)
            if m:
                file, ln = frames[-1]
                out.append(_diag("python", file, ln, None, "error", m["type"], m["msg"] or m["type"]))
                frames = []
    seen, unique = set(), []
    for d in out:                                                       # MSBuild repeats every error in its summary
        key = (d["file"].lower(), d["line"], d["col"], d["code"], d["message"])
        if key not in seen:
            seen.add(key)
            unique.append(d)
    return unique


class BuildParseArgs(tool_specs.ToolArgs):
    text: str = Field(..., max_length=5_000_000)


@tool_specs.register("build_parse", BuildParseArgs, "Build or run output (MSBuild/dotnet, gcc/clang, tsc, cargo, go, python "
                     "tracebacks, Godot) as file:line diagnostics.", group="code", read_only=True)
def build_parse(a: BuildParseArgs) -> Dict[str, Any]:
    d = parse_build(a.text)
    return {"ok": True, "errors": sum(1 for x in d if x["severity"] == "error"),
            "warnings": sum(1 for x in d if x["severity"] == "warning"), "diagnostics": d[:500], "cut": max(0, len(d) - 500)}


# --------------------------------------------------------------------------- test_parse
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_trx(root: ET.Element) -> Dict[str, Any]:
    tests, failures = [], []
    for el in root.iter():
        if _local(el.tag) != "UnitTestResult":
            continue
        name, outcome = el.get("testName", ""), (el.get("outcome") or "").lower()
        msg = trace = ""
        for sub in el.iter():
            if _local(sub.tag) == "Message" and sub.text:
                msg = sub.text.strip()
            if _local(sub.tag) == "StackTrace" and sub.text:
                trace = sub.text.strip()
        state = {"passed": "passed", "failed": "failed", "notexecuted": "skipped", "inconclusive": "skipped"}.get(outcome, outcome)
        tests.append({"name": name, "outcome": state})
        if state == "failed":
            m = re.search(r" in (?P<file>.+?):line (?P<line>\d+)", trace)
            failures.append({"name": name, "message": msg[:2000], "file": m["file"] if m else None,
                             "line": int(m["line"]) if m else None})
    return {"format": "trx", "tests": tests, "failures": failures}


def parse_junit(root: ET.Element) -> Dict[str, Any]:
    tests, failures = [], []
    for case in root.iter():
        if _local(case.tag) != "testcase":
            continue
        name = ".".join(x for x in (case.get("classname"), case.get("name")) if x)
        state, msg = "passed", ""
        for sub in case:
            t = _local(sub.tag)
            if t in {"failure", "error"}:
                state, msg = "failed", (sub.get("message") or (sub.text or "")).strip()
            elif t == "skipped":
                state = "skipped"
        tests.append({"name": name, "outcome": state})
        if state == "failed":
            failures.append({"name": name, "message": msg[:2000], "file": case.get("file"),
                             "line": int(case.get("line")) if (case.get("line") or "").isdigit() else None})
    return {"format": "junit", "tests": tests, "failures": failures}


def parse_pytest_json(data: Dict[str, Any]) -> Dict[str, Any]:
    tests, failures = [], []
    for t in data.get("tests", []):
        outcome = str(t.get("outcome", "")).lower()
        state = {"passed": "passed", "failed": "failed", "error": "failed", "skipped": "skipped", "xfailed": "skipped",
                 "xpassed": "passed"}.get(outcome, outcome)
        tests.append({"name": t.get("nodeid", ""), "outcome": state})
        if state == "failed":
            phase = next((t.get(p) for p in ("call", "setup", "teardown") if (t.get(p) or {}).get("outcome") in {"failed", "error"}), {}) or {}
            crash = phase.get("crash") or {}
            failures.append({"name": t.get("nodeid", ""), "message": str(crash.get("message") or phase.get("longrepr") or "")[:2000],
                             "file": crash.get("path"), "line": crash.get("lineno")})
    return {"format": "pytest-json", "tests": tests, "failures": failures}


_PYTEST_FAILED = re.compile(r"^(?:FAILED|ERROR) (?P<name>\S+?)(?: - (?P<msg>.*))?$")
_PYTEST_SUMMARY = re.compile(r"=*\s*(?P<body>(?:\d+ (?:passed|failed|skipped|errors?|xfailed|xpassed|deselected|warnings?)(?:, )?)+) in [\d.]+s")
_PYTEST_LOC = re.compile(r"^(?P<file>[^\s:][^:]*\.py):(?P<line>\d+): (?P<type>\w+)")


def parse_pytest_text(text: str) -> Dict[str, Any]:
    failures, counts = [], {}
    locs = {}
    for raw in text.splitlines():
        line = raw.rstrip()
        m = _PYTEST_LOC.match(line)
        if m:
            locs.setdefault(m["file"].replace("\\", "/"), (m["file"], int(m["line"])))
        m = _PYTEST_FAILED.match(line)
        if m:
            name = m["name"]
            file = name.split("::", 1)[0]
            loc = locs.get(file.replace("\\", "/"))
            failures.append({"name": name, "message": (m["msg"] or "")[:2000], "file": loc[0] if loc else file,
                             "line": loc[1] if loc else None})
        m = _PYTEST_SUMMARY.search(line)
        if m:
            for n, word in re.findall(r"(\d+) (\w+)", m["body"]):
                counts[word.rstrip("s") if word in {"errors", "warnings"} else word] = int(n)
    return {"format": "pytest", "tests": [], "failures": failures, "counts": counts}


def parse_tests(text: str) -> Dict[str, Any]:
    s = (text or "").lstrip("﻿").lstrip()
    if s.startswith("<"):
        root = ET.fromstring(s)
        return parse_trx(root) if _local(root.tag) == "TestRun" else parse_junit(root)
    if s.startswith("{"):
        return parse_pytest_json(json.loads(s))
    return parse_pytest_text(text)


def summarize(parsed: Dict[str, Any]) -> Dict[str, Any]:
    if parsed.get("counts"):
        c = parsed["counts"]
        summary = {"passed": c.get("passed", 0), "failed": c.get("failed", 0) + c.get("error", 0), "skipped": c.get("skipped", 0)}
    else:
        summary = {k: sum(1 for t in parsed["tests"] if t["outcome"] == k) for k in ("passed", "failed", "skipped")}
        summary["failed"] = max(summary["failed"], len(parsed["failures"]))
    return summary


class TestParseArgs(tool_specs.ToolArgs):
    path: str = ""
    text: str = Field("", max_length=20_000_000)

    @model_validator(mode="after")
    def _one(self) -> "TestParseArgs":
        if bool(self.path) == bool(self.text):
            raise ValueError("test_parse needs exactly one of path or text")
        return self


@tool_specs.register("test_parse", TestParseArgs, "Test results (TRX, JUnit XML, pytest's JSON report or its terminal "
                     "output) as a summary and the failures with their messages.", group="code", read_only=True)
def test_parse(a: TestParseArgs) -> Dict[str, Any]:
    text = a.text
    if a.path:
        p = FT.ctx().resolve_read(a.path)
        if not p.is_file():
            raise ToolError(404, f"no file {p}")
        text = p.read_bytes().decode("utf-8", "replace")
    try:
        parsed = parse_tests(text)
    except (ET.ParseError, ValueError) as exc:
        raise ToolError(422, f"not a test report this tool reads ({type(exc).__name__}: {exc})") from None
    return {"ok": True, "format": parsed["format"], "summary": summarize(parsed), "failures": parsed["failures"][:200],
            "tests": parsed["tests"][:2000]}
