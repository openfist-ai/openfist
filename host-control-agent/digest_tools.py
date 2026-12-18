"""digest_tools.py -- 11fq CC1 (PLAN 10at part 2): OpenFist reads so Claude does not pay to.

The owner, 2026-12-06: OpenFist as Claude Code's context manager, a frontline feature. Claude Code pays cloud tokens to
read a 50 MB log or a 600 KB requirements file; this PC reads them for free. His "logs first" rule means Claude must see
the REAL error and be able to check it, so a digest here never paraphrases: it returns the file's own lines, verbatim,
each with its line number, and the path to the whole file. A digest that could hide the error is worse than none.

  log_digest  {path | folder+name, query, max_lines, context, tail_mb, rank, machine}
  file_digest {path, query, max_lines, context, rank, machine}

How: search first (one streamed pass -- errors, tracebacks and the query's words; a message repeated 400 times is one
entry with its count and first line), then rank (the query's words, severity, recency). When the card is free -- the
owner is not playing, no job holds the gpu, and the model is ALREADY loaded (a digest never loads one) -- the local
model re-orders the best candidates by number. The model only picks numbers; the text returned is always the file's.
`machine` reads a fleet member's file by its name, through the stack (the member's own key never comes here).
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

from pydantic import Field

import tool_specs
from job_tools import ToolError

MAX_LINES_DEFAULT, MAX_LINES_CAP = 80, 400
LINE_CHARS = 1000
BLOCK_CAP = 60
SIG_CAP = 20000
RANK_CANDIDATES = 30
MODEL_TIMEOUT = 20.0

_SEVERE = re.compile(r"traceback \(most recent call last\)|\b(?:exception|error|fatal|critical|panic|failed|failure|refused|denied|"
                     r"unhandled|segfault|crash(?:ed)?|abort(?:ed)?|timed out|timeout|could not|cannot|not found)\b|"
                     r"exit(?:ed)? (?:with )?(?:code|status) [1-9]|status[=: ]+[45]\d\d\b", re.I)
_WARN = re.compile(r"\b(?:warn(?:ing)?|deprecated|retry(?:ing)?|slow)\b", re.I)
_TB_START = re.compile(r"^\s*Traceback \(most recent call last\)")
_HEADING = re.compile(r"^#{1,6}\s+\S")
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]*")
_STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "is", "are", "was", "be", "it", "this", "that", "with",
         "what", "why", "how", "when", "where", "which", "did", "does", "do", "log", "logs", "file", "show", "find", "me", "my"}
_SIG_SUBS = ((re.compile(r"0x[0-9a-f]+", re.I), "0x#"), (re.compile(r"[0-9a-f]{8}-[0-9a-f-]{27,}", re.I), "<id>"),
             (re.compile(r"\d+"), "#"))

_CTX: Dict[str, Any] = {"fleet_read": None, "this_machine": None, "llm": None}   # llm: a test's stand-in model


def bind(fleet_read: Optional[Callable[[str, str, Dict[str, Any]], Dict[str, Any]]] = None,
         this_machine: Optional[Callable[[], str]] = None) -> None:
    """The agent's hands: how a fleet member's file is read (through the stack), and this machine's own name."""
    _CTX.update(fleet_read=fleet_read, this_machine=this_machine)


# --------------------------------------------------------------------------- the pure core
def query_terms(query: str) -> List[str]:
    out: List[str] = []
    for w in _WORD.findall(str(query or "")):
        w = w.lower().strip(".-")
        if len(w) > 1 and w not in _STOP and w not in out:
            out.append(w)
    return out[:20]


def signature(line: str) -> str:
    s = line.strip()[:300]
    for rx, rep in _SIG_SUBS:
        s = rx.sub(rep, s)
    return s


def numbered_lines(path: Path, start_offset: int = 0) -> Tuple[int, Iterator[Tuple[int, str]]]:
    """(the line number at start_offset, an iterator of (number, text)) -- streamed, never the whole file in memory."""
    first = 1
    if start_offset > 0:
        with open(path, "rb") as f:
            left = start_offset
            while left > 0:
                chunk = f.read(min(left, 1 << 20))
                if not chunk:
                    break
                first += chunk.count(b"\n")
                left -= len(chunk)

    def gen() -> Iterator[Tuple[int, str]]:
        with open(path, "rb") as f:
            f.seek(start_offset)
            n = first
            for raw in f:
                yield n, raw.decode("utf-8", "replace").rstrip("\r\n")
                n += 1
    return first, gen()


def scan(lines: Iterable[Tuple[int, str]], terms: List[str], kind: str) -> Tuple[List[Dict[str, Any]], int, int]:
    """One pass. Candidates: (log) a severe or warning line, a traceback, or a line with the query's words; (file) a line
    with the query's words, or a heading that carries one. Repeats of one message collapse into its LAST occurrence
    with a count and the first line it was seen at. Returns (candidates, last line number, first line number)."""
    sigs: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    tb: Optional[Dict[str, Any]] = None
    block: Optional[Dict[str, Any]] = None
    first_n, last_n = 0, 0
    heading = ""
    for n, text in lines:
        if not first_n:
            first_n = n
        last_n = n
        low = text.lower()
        if kind == "file" and _HEADING.match(text):
            heading = text.strip()[:200]
        # a traceback is one block: from its first line to the exception line (the first line not indented)
        if tb is not None:
            tb["terms"].update(t for t in terms if t in low)
            if text[:1] in (" ", "\t") and n - tb["start"] < BLOCK_CAP:
                continue
            tb["end"], tb["anchor"], tb["text"] = n, n, text
            cand, tb = tb, None
            _keep(sigs, order, cand)
            continue
        if kind == "log" and _TB_START.match(text):
            tb = {"start": n, "end": n, "anchor": n, "sev": 4, "tb": True, "terms": set(t for t in terms if t in low), "text": text}
            block = None
            continue
        # indented lines right after a candidate are its stack ("   at Foo.Bar()", "  File ...")
        if block is not None and kind == "log" and text[:1] in (" ", "\t") and text.strip() and n - block["start"] < BLOCK_CAP:
            block["end"] = n
            block["terms"].update(t for t in terms if t in low)
            continue
        block = None
        hits = {t for t in terms if t in low}
        sev = 0
        if kind == "log":
            sev = 3 if _SEVERE.search(text) else (1 if _WARN.search(text) else 0)
        is_head = kind == "file" and bool(_HEADING.match(text))
        if not hits and not sev:
            continue
        cand = {"start": n, "end": n, "anchor": n, "sev": sev, "tb": False, "terms": hits, "text": text,
                "heading": "" if is_head else heading, "is_heading": is_head}
        _keep(sigs, order, cand)
        block = cand if kind == "log" else None
    if tb is not None:                                   # the file ended inside a traceback
        _keep(sigs, order, tb)
    out = []
    for key in order:
        rec = sigs.get(key)
        if rec is None:
            continue
        c = rec["cand"]
        c["repeats"], c["first_seen"] = rec["count"], rec["first"]
        out.append(c)
    return out, last_n, first_n


def _keep(sigs: Dict[str, Dict[str, Any]], order: List[str], cand: Dict[str, Any]) -> None:
    key = signature(cand["text"]) if cand.get("sev") or cand.get("tb") else f"{cand['anchor']}"
    rec = sigs.get(key)
    if rec is None:
        if len(sigs) >= SIG_CAP:                         # a pathological file: keep the newest, drop the oldest
            old = order.pop(0)
            sigs.pop(old, None)
        sigs[key] = {"count": 1, "first": cand["start"], "cand": cand}
        order.append(key)
        return
    rec["count"] += 1
    rec["cand"] = cand                                   # the latest occurrence is the one shown
    try:
        order.remove(key)
    except ValueError:
        pass
    order.append(key)


def score(c: Dict[str, Any], terms: List[str], kind: str, total: int) -> float:
    s = 10.0 * len(c["terms"]) + 4.0 * c["sev"] + (3.0 if c.get("tb") else 0.0)
    if terms and len(c["terms"]) == len(terms):
        s += 5.0
    if kind == "log" and total:
        s += 2.0 * (c["anchor"] / float(total))          # newer is likelier to matter
        s += min(int(c.get("repeats") or 1), 50) / 25.0
    if kind == "file" and c.get("is_heading"):
        s += 6.0
    return s


def model_order(query: str, cands: List[Dict[str, Any]], ask: Callable[[str], str]) -> Optional[List[int]]:
    """The local model re-orders candidates BY NUMBER. Anything it does not name keeps the search order after the ones
    it named; a number it invents is ignored. None when it gives no usable answer."""
    rows = [f"[{i}] line {c['anchor']}: {c['text'].strip()[:200]}" for i, c in enumerate(cands)]
    prompt = (f"Someone is investigating: {query or 'what went wrong'}\n\nCandidate lines from a file:\n" + "\n".join(rows) +
              "\n\nAnswer ONLY with the numbers of the candidates that matter most for the investigation, most important "
              "first, comma separated (for example: 3, 0, 7). No other words.")
    try:
        answer = str(ask(prompt) or "")
    except Exception:  # noqa: BLE001 - the model is a help, never a dependency
        return None
    picked: List[int] = []
    for m in re.findall(r"\d+", answer):
        i = int(m)
        if 0 <= i < len(cands) and i not in picked:
            picked.append(i)
    if not picked:
        return None
    return picked + [i for i in range(len(cands)) if i not in picked]


def clip(text: str) -> str:
    return text if len(text) <= LINE_CHARS else text[:LINE_CHARS] + f" ...[{len(text) - LINE_CHARS} more characters on this line]"


def build(path_label: str, size: int, cands: List[Dict[str, Any]], total: int, first: int, query: str, kind: str,
          max_lines: int, context: int, read_lines: Callable[[set], Dict[int, str]],
          ask: Optional[Callable[[str], str]], rank_note: str) -> Dict[str, Any]:
    terms = query_terms(query)
    ranked = sorted(cands, key=lambda c: -score(c, terms, kind, total))
    ranked_by, skipped = "search", rank_note
    if ask is not None and len(ranked) > 1:
        top = ranked[:RANK_CANDIDATES]
        order = model_order(query, top, ask)
        if order is not None:
            ranked = [top[i] for i in order] + ranked[RANK_CANDIDATES:]
            ranked_by, skipped = "model", ""
        else:
            skipped = "the local model gave no usable order"
    windows: List[Tuple[int, int, Dict[str, Any]]] = []
    used = 0
    for c in ranked:
        lo, hi = max(first or 1, c["start"] - context), min(total or c["end"], c["end"] + context)
        if any(not (hi < a or lo > b) for a, b, _ in windows):
            continue                                     # overlaps one already shown
        span = hi - lo + 1
        if windows and used + span > max_lines:
            continue
        if not windows and span > max_lines:
            lo, hi = max(lo, c["anchor"] - max_lines // 2), min(hi, c["anchor"] + max_lines // 2)
            span = hi - lo + 1
        windows.append((lo, hi, c))
        used += span
        if used >= max_lines:
            break
    wanted = {n for lo, hi, _ in windows for n in range(lo, hi + 1)}
    texts = read_lines(wanted) if wanted else {}
    parts = [f"== {path_label} ({size:,} bytes, {total:,} lines) -- verbatim lines with their numbers; the whole file: {path_label}"]
    hits = []
    for lo, hi, c in windows:
        why = "traceback" if c.get("tb") else ("error" if c["sev"] >= 3 else ("warning" if c["sev"] else ("heading" if c.get("is_heading") else "match")))
        rep = int(c.get("repeats") or 1)
        head = f"-- lines {lo}-{hi} ({why}" + (f"; seen {rep} times, first at line {c['first_seen']}" if rep > 1 else "") + \
               (f"; in section: {c['heading']}" if c.get("heading") else "") + ")"
        parts.append(head)
        width = len(str(hi))
        parts.extend(f"{n:>{width}}| {clip(texts.get(n, ''))}" for n in range(lo, hi + 1))
        hits.append({"start": lo, "end": hi, "why": why, "repeats": rep, "first_seen": c.get("first_seen"),
                     "terms": sorted(c["terms"])})
    more = max(0, len(ranked) - len(windows))
    if not windows:
        parts.append("-- nothing matched" + (f" {query!r}" if query else " an error or warning"))
    elif more:
        parts.append(f"-- {more} more candidate entries not shown; narrow the query or raise max_lines")
    return {"ok": True, "path": path_label, "whole_file": path_label, "bytes": size, "total_lines": total, "query": query,
            "kind": kind, "ranked_by": ranked_by, "model_skipped": skipped, "shown_lines": len(wanted), "candidates": len(ranked),
            "not_shown": more, "hits": hits, "text": "\n".join(parts)}


def digest_file(path: Path, query: str = "", kind: str = "log", max_lines: int = MAX_LINES_DEFAULT, context: int = 2,
                tail_mb: float = 0.0, ask: Optional[Callable[[str], str]] = None, rank_note: str = "") -> Dict[str, Any]:
    p = Path(path)
    size = p.stat().st_size
    offset = max(0, size - int(tail_mb * 1024 * 1024)) if tail_mb and tail_mb > 0 else 0
    if offset:
        with open(p, "rb") as f:                         # start on a whole line
            f.seek(offset)
            f.readline()
            offset = f.tell()
    t0 = time.time()
    _first, it = numbered_lines(p, offset)
    cands, total, first = scan(it, query_terms(query), kind)

    def read_lines(wanted: set) -> Dict[int, str]:
        out: Dict[int, str] = {}
        top = max(wanted)
        _f, it2 = numbered_lines(p, offset)
        for n, text in it2:
            if n in wanted:
                out[n] = text
            if n >= top:
                break
        return out
    res = build(str(p), size, cands, total, first or 1, query, kind, max_lines, context, read_lines, ask, rank_note)
    res["seconds"] = round(time.time() - t0, 2)
    if offset:
        res["from_line"] = first
    return res


def digest_text(label: str, text: str, query: str = "", kind: str = "log", max_lines: int = MAX_LINES_DEFAULT,
                context: int = 2, first_line: int = 1, ask: Optional[Callable[[str], str]] = None, rank_note: str = "") -> Dict[str, Any]:
    """The same digest over text already read (a fleet member's tail, when its agent has no digest of its own)."""
    rows = [(first_line + i, line) for i, line in enumerate(str(text or "").splitlines())]
    cands, total, first = scan(iter(rows), query_terms(query), kind)
    lookup = dict(rows)
    return build(label, len(str(text or "").encode("utf-8")), cands, total, first or first_line, query, kind, max_lines, context,
                 lambda wanted: {n: lookup.get(n, "") for n in wanted}, ask, rank_note)


# --------------------------------------------------------------------------- settings, the local model, the stack
def env_value(name: str, default: str = "") -> str:
    """The process env, else the install's .env read fresh (the start script hands the agent only its own keys)."""
    v = os.getenv(name, "").strip()
    if v:
        return v
    try:
        for line in (Path(__file__).resolve().parent.parent / ".env").read_text(encoding="utf-8", errors="replace").splitlines():
            k, sep, val = line.strip().partition("=")
            if sep and k.strip() == name and not k.lstrip().startswith("#"):
                return val.strip().strip('"').strip("'") or default
    except OSError:
        pass
    return default


def _ollama() -> Tuple[str, str]:
    url = (env_value("OPENFIST_DIGEST_LLM_URL") or f"http://127.0.0.1:{env_value('OLLAMA_PORT', '11434')}").rstrip("/")
    model = env_value("OPENFIST_DIGEST_MODEL") or env_value("OLLAMA_MODEL")
    return url, model


def service_fleet_read(machine: str, tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """A read-only tool on a fleet member, through the stack (it holds the member's address and key; this agent does
    not). Loopback to the stack with the owner's local automation token; the stack checks the member's profile."""
    token = env_value("OPENFIST_LOCAL_API_TOKEN")
    if not token:
        raise ToolError(501, "fleet reads need OPENFIST_LOCAL_API_TOKEN in .env (the stack's local automation token)")
    url = f"http://127.0.0.1:{env_value('OPENFIST_PORT', '8080')}/api/fleet/read"
    req = urllib.request.Request(url, data=json.dumps({"machine": machine, "tool": tool, "args": args}).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "X-Auth-Token": token}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            body = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read() or b"{}").get("detail")
        except ValueError:
            detail = ""
        raise ToolError(exc.code, str(detail or f"the stack answered {exc.code}")) from None
    except (urllib.error.URLError, OSError) as exc:
        raise ToolError(503, f"the stack is not reachable for a fleet read: {exc}") from None
    result = body.get("result", body)
    return result.get("result", result) if isinstance(result, dict) else {"ok": False, "error": "unreadable answer"}


def _http_json(url: str, body: Optional[Dict[str, Any]], timeout: float) -> Any:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def card_free() -> str:
    """'' when the card may be used for a ranking; else why not (the owner first, then a job holding the gpu)."""
    try:
        import job_tools as JT
        import holds as H
        import host_jobs
        c = JT.ctx()
        presence = c.presence() or {}
        if presence.get("playing"):
            return "the owner is playing; the card is his"
        running = host_jobs.jobs(c.jobs_dir, limit=200, running_only=True, with_tail=False, boot=c.boot_id)
        if H.in_use(running).get("gpu"):
            return "a job holds the gpu"
    except Exception:  # noqa: BLE001 - unknown is not free
        return "the card's state is unknown"
    return ""


def local_ranker(rank: str, num_predict: int = 60, timeout: float = MODEL_TIMEOUT) -> Tuple[Optional[Callable[[str], str]], str]:
    """(ask, why_not). rank: 'search' = never; 'auto'/'model' = when the card is free and the model is already loaded."""
    if _CTX.get("llm") is not None:                      # tests
        return _CTX["llm"], ""
    if rank == "search":
        return None, "search only (asked)"
    busy = card_free()
    if busy:
        return None, busy
    url, model = _ollama()
    if not model:
        return None, "no local model is configured"
    try:
        loaded = [str(m.get("name") or m.get("model") or "") for m in (_http_json(url + "/api/ps", None, 2.0).get("models") or [])]
    except Exception:  # noqa: BLE001
        return None, "the local model is not reachable"
    if not any(x == model or x.split(":")[0] == model.split(":")[0] for x in loaded):
        return None, "the local model is not loaded (a digest never loads one)"

    def ask(prompt: str) -> str:
        out = _http_json(url + "/api/generate", {"model": model, "prompt": prompt, "stream": False, "think": False,
                                                 "options": {"temperature": 0, "num_predict": num_predict}}, timeout)
        return str(out.get("response") or "")
    return ask, ""


# --------------------------------------------------------------------------- the tools
class DigestArgs(tool_specs.ToolArgs):
    path: str = Field("", description="the file; or folder + name for the newest file of that name")
    folder: str = Field("", description="a folder of per-run log folders: the newest `name` up to two folders down")
    name: str = ""
    query: str = Field("", description="what you are looking for; empty = errors, tracebacks and warnings")
    max_lines: int = Field(MAX_LINES_DEFAULT, ge=5, le=MAX_LINES_CAP)
    context: int = Field(2, ge=0, le=20, description="lines shown before and after each hit")
    tail_mb: float = Field(0.0, ge=0.0, le=4096.0, description="only the last N MB (0 = the whole file)")
    rank: str = Field("auto", pattern="^(auto|search|model)$", description="auto: the local model orders hits when the card is free")
    machine: str = Field("", description="a fleet member's name: read the file on that machine")


class FileDigestArgs(tool_specs.ToolArgs):
    path: str
    query: str = Field(..., min_length=1)
    max_lines: int = Field(MAX_LINES_DEFAULT, ge=5, le=MAX_LINES_CAP)
    context: int = Field(3, ge=0, le=40)
    rank: str = Field("auto", pattern="^(auto|search|model)$")
    machine: str = ""


def _target(a: Any) -> Path:
    import file_tools as FT
    import log_reads
    if str(getattr(a, "folder", "") or "").strip():
        folder = FT.ctx().resolve_read(a.folder)
        if not folder.is_dir():
            raise ToolError(404, f"no folder {folder}")
        found = log_reads.newest_file(folder, a.name)
        if found is None:
            raise ToolError(404, f"no file called {a.name!r} in {folder}")
        return FT.ctx().resolve_read(str(found))
    if not str(a.path or "").strip():
        raise ToolError(400, "give path, or folder and name")
    p = FT.ctx().resolve_read(a.path)
    if not p.is_file():
        raise ToolError(404, f"no file {p}")
    return p


def _elsewhere(machine: str) -> bool:
    m = str(machine or "").strip().lower()
    here = (_CTX["this_machine"] or (lambda: ""))()
    return bool(m) and m not in ("this", "here", "local", "localhost", str(here or "").lower())


def _remote(tool: str, a: Any) -> Dict[str, Any]:
    """A fleet member's file: its own agent digests it when it can; an older agent sends its tail and this one digests."""
    reader = _CTX.get("fleet_read")
    if reader is None:
        raise ToolError(501, "fleet reads are not wired on this agent")
    args = {k: v for k, v in a.model_dump().items() if k != "machine"}
    try:
        out = reader(a.machine, tool, args)
        return {**out, "machine": a.machine}
    except ToolError as exc:
        old_agent = exc.status in (404, 422) or (exc.status == 400 and "unsupported tool" in str(exc.detail).lower())
        if not old_agent:
            raise
    tail_args: Dict[str, Any] = {"max_bytes": 2 * 1024 * 1024}
    tail_args.update({"folder": a.folder, "name": a.name} if getattr(a, "folder", "") else {"path": a.path})
    t = reader(a.machine, "file_tail", tail_args)
    ask, why = local_ranker(a.rank)
    res = digest_text(f"{a.machine}:{t.get('path') or a.path}", str(t.get("text") or ""), a.query,
                      "log" if tool == "log_digest" else "file", a.max_lines, a.context, ask=ask, rank_note=why)
    res.update(machine=a.machine, note="that machine's agent has no digest yet: its last 2 MB were read and digested here")
    return res


@tool_specs.register("log_digest", DigestArgs, "Read a big log HERE so you do not have to: errors, tracebacks and the query's "
                     "words, repeats collapsed, ranked (by the local model when the card is free). Returns the file's own "
                     "lines VERBATIM with line numbers, plus the path to the whole file. `machine` reads a fleet member's log.",
                     group="read", read_only=True)
def log_digest(a: DigestArgs) -> Dict[str, Any]:
    if _elsewhere(a.machine):
        return _remote("log_digest", a)
    p = _target(a)
    ask, why = local_ranker(a.rank)
    return digest_file(p, a.query, "log", a.max_lines, a.context, a.tail_mb, ask, why)


@tool_specs.register("file_digest", FileDigestArgs, "Find what a big text file says about a query (a requirements file, a "
                     "spec, generated code): the matching lines and headings VERBATIM with line numbers and their section, "
                     "plus the path to the whole file. `machine` reads a fleet member's file.", group="read", read_only=True)
def file_digest(a: FileDigestArgs) -> Dict[str, Any]:
    if _elsewhere(a.machine):
        return _remote("file_digest", a)
    p = _target(a)
    ask, why = local_ranker(a.rank)
    return digest_file(p, a.query, "file", a.max_lines, a.context, 0.0, ask, why)
