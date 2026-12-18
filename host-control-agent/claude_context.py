"""claude_context.py -- 11fq CC2-CC5 (PLAN 10at part 2): OpenFist as Claude Code's context manager.

The owner, 2026-12-06: "Is it possible to use OpenFist as a context manager for Claude Code running on my system? I would
like this to be a frontline feature for OpenFist." Claude Code already loads CLAUDE.md and its own memory and
summarises at compaction; it cannot read big things for free, know this repo's records, keep what he said across
compactions and sessions, or reach logs on other machines. This module does those, per CONNECTED repo:

  * the store (CC2): per repo, checkpoints, decisions, lessons and what he said, in SQLite on this PC; the repo's record
    files (REQUIREMENTS*.md, PLAN*.md, NOTES*.md, DECISIONS*.md) indexed by section (FTS5 when this Python has it);
  * the hooks (CC3), one tool `claude_context_hook` for every event:
      SessionStart       the brief: where things stand, what is next, open jobs (again after compaction or /clear)
      UserPromptSubmit   the few sections that bear on the prompt, under a budget; nothing for "ok" or a repeat
      PreCompact         what the summary must keep: his words this session, files in flight, running jobs
      PostCompact/Stop/SessionEnd   checkpoints and his words into the store
    Each answers within its budget or adds nothing (Claude Code goes on exactly as without it). Every add is an
    egress line (bytes, sources, session) -- it goes to Anthropic with the prompt -- and is masked by the vault first;
    no egress line, no add;
  * connect / disconnect (CC4): hooks in `<repo>/.claude/settings.local.json`, the MCP entry, a key scoped to that
    repo kept in the OS credential store (never a config file) -- Claude Code's `headersHelper` and the SessionStart
    command ask `openfist_client.py` for it at run time;
  * measurement (CC5): tokens at the start, tokens spent reading logs and records, compactions -- from Claude Code's
    own transcripts, before and after connecting.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from pydantic import Field

import claude_burn
import claude_checkpoint
import host_paths
import tool_specs
from job_tools import ToolError
from quiet_spawn import quiet_run

SERVER = "openfist"
HOOK_TOOL = "claude_context_hook"
EVENTS = ("SessionStart", "UserPromptSubmit", "PreCompact", "PostCompact", "Stop", "SessionEnd")
BUDGET_SECONDS = {"SessionStart": 6.0, "UserPromptSubmit": 3.0, "PreCompact": 8.0, "PostCompact": 3.0, "Stop": 3.0, "SessionEnd": 2.0}
HOOK_TIMEOUTS = {"SessionStart": 10, "UserPromptSubmit": 5, "PreCompact": 12, "PostCompact": 5, "Stop": 5, "SessionEnd": 3}
CLAUDE_CAP = 10000                     # Claude Code's cap per additionalContext / stdout string
RECORD_GLOBS = ("REQUIREMENTS*.md", "PLAN*.md", "NOTES*.md", "DECISIONS*.md")
RECORDS_FILE = ".openfist-records"      # 11fq CC6: a repo's own record globs, one a line, relative to it (docs/STATUS.md)
KEY_TOOLS = [HOOK_TOOL, "log_digest", "file_digest", "read_range", "grep", "tree", "file_get", "repo_map", "build_parse",
             "test_parse", "job_list", "job_tail", "job_result", "job_wait", "holds_status"]
KEY_DAYS = 365
CRED_PREFIX = "openfist-claude-code:"
FOLLOW_UP = re.compile(r"^\s*(?:y|yes|yep|yeah|ok(?:ay)?|k|sure|go(?: on| ahead)?|continue|keep going|next|proceed|do it|"
                       r"thanks?(?: you)?|thx|ty|great|perfect|cool|nice|good|done|right|correct|agreed|sounds good|lgtm|"
                       r"ship it|please do|carry on|and\??|then\??|more)[\s.!?]*$", re.I)
_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]*")
_IDENT = re.compile(r"\b(\d{1,2}[a-z]{1,3}(?:\.\d+)?|[A-Z]{1,3}\d{1,2}[a-z]?)\b")
_HEADING = re.compile(r"^(#{1,4})\s+(.*\S)")
_STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "is", "are", "was", "were", "be", "it", "this", "that",
         "with", "what", "why", "how", "when", "where", "which", "who", "did", "does", "do", "can", "could", "would", "should",
         "will", "you", "your", "me", "my", "we", "our", "i", "please", "now", "then", "there", "here", "about", "from", "into",
         "just", "also", "need", "want", "make", "let", "lets", "get", "use", "using", "all", "any", "some", "not", "no", "if",
         "but", "so", "at", "by", "as", "up", "out", "have", "has", "had", "its", "it's", "i'm", "don't", "file", "files", "code"}
_SAID = re.compile(r"\b(?:i want|i'd like|i would like|i need|we need|must|never|always|don't|do not|should|make sure|"
                   r"instead|stop|from now on|remember|rule|requirement|prefer)\b", re.I)
_SECRET_SHAPES = re.compile(r"\b(?:ofk_[0-9a-f]{6}_[A-Za-z0-9]{20,}|sk-(?:ant-)?[A-Za-z0-9_\-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|"
                            r"AKIA[0-9A-Z]{16}|xox[abpr]-[A-Za-z0-9\-]{20,})\b")
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="claude-context")
_LOCK = threading.Lock()

_CTX: Dict[str, Any] = {"state": None, "keys": None, "cred_store": None, "cred_read": None, "cred_forget": None,
                        "running_jobs": None, "mask": None, "python": None, "agent_dir": None, "agent_url": None,
                        "home": None, "key_roots": None, "this_os": os.name}


def bind(*, state_dir: Path, keys: Any, cred_store: Callable[[str, str], None], cred_read: Callable[[str], Optional[str]],
         cred_forget: Callable[[str], bool], running_jobs: Callable[[], List[Dict[str, Any]]], mask: Callable[[str], str],
         python: str, agent_dir: Path, agent_url: str, key_roots: Callable[[], Optional[List[str]]] = lambda: None,
         home: Optional[Path] = None) -> None:
    _CTX.update(state=Path(state_dir), keys=keys, cred_store=cred_store, cred_read=cred_read, cred_forget=cred_forget,
                running_jobs=running_jobs, mask=mask, python=python, agent_dir=Path(agent_dir), agent_url=agent_url.rstrip("/"),
                key_roots=key_roots, home=Path(home) if home else Path.home())


def settings() -> Dict[str, Any]:
    tokens = int(os.getenv("OPENFIST_CLAUDE_CONTEXT_TOKENS", "") or 2000)
    return {"chars": max(1000, min(tokens * 4, CLAUDE_CAP - 200)), "brief_chars": max(1000, min(tokens * 4, CLAUDE_CAP - 200)),
            "sections": 3}


# --------------------------------------------------------------------------- the store
def _db() -> sqlite3.Connection:
    state = _CTX["state"]
    if state is None:
        raise ToolError(503, "the Claude Code context store is not bound")
    state.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(state / "claude-context.sqlite"), timeout=5)
    conn.execute("CREATE TABLE IF NOT EXISTS repos (root TEXT PRIMARY KEY, name TEXT, connected_at REAL, key_id TEXT, "
                 "mcp TEXT, settings TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY AUTOINCREMENT, root TEXT, kind TEXT, session TEXT, "
                 "at REAL, text TEXT, digest TEXT, UNIQUE(root, kind, digest))")
    conn.execute("CREATE TABLE IF NOT EXISTS sections (root TEXT, file TEXT, start INTEGER, end_line INTEGER, heading TEXT, "
                 "ident TEXT, body TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS indexed (root TEXT, file TEXT, stamp TEXT, PRIMARY KEY(root, file))")
    conn.execute("CREATE TABLE IF NOT EXISTS sent (session TEXT, item TEXT, at REAL, PRIMARY KEY(session, item))")
    conn.execute("CREATE TABLE IF NOT EXISTS sessions (session TEXT PRIMARY KEY, root TEXT, started REAL, last REAL, ended REAL)")
    # 10bb TB1: each measured session's numbers (never its text), kept so the baseline outlives Claude Code's own cleanup
    conn.execute("CREATE TABLE IF NOT EXISTS burn_sessions (session TEXT PRIMARY KEY, root TEXT, mtime REAL, numbers TEXT)")
    try:
        conn.execute("ALTER TABLE repos ADD COLUMN trimmed TEXT")    # TB2: the start-trimming switches connect wrote
    except sqlite3.OperationalError:
        pass
    return conn


def norm_root(path: Any) -> str:
    try:
        return str(host_paths.safe_resolve(Path(str(path)), str(path)))     # a malformed path is a 400 naming it (10aw LR4)
    except host_paths.BadPath as exc:
        raise ToolError(400, str(exc)) from None


def repo_for(cwd: str, conn: sqlite3.Connection) -> Optional[str]:
    """The connected repo that holds `cwd` (the deepest one), or None: an unconnected folder gets nothing."""
    if not str(cwd or "").strip():
        return None
    here = norm_root(cwd).lower().rstrip("\\/")
    best = None
    for (root,) in conn.execute("SELECT root FROM repos"):
        r = root.lower().rstrip("\\/")
        if (here == r or here.startswith(r + os.sep) or here.startswith(r + "/")) and (best is None or len(root) > len(best)):
            best = root
    return best


def add_note(conn: sqlite3.Connection, root: str, kind: str, text: str, session: str = "") -> bool:
    text = str(text or "").strip()
    if not text:
        return False
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
    cur = conn.execute("INSERT OR IGNORE INTO notes (root, kind, session, at, text, digest) VALUES (?,?,?,?,?,?)",
                       (root, kind, session, time.time(), text[:4000], digest))
    return cur.rowcount > 0


def notes(conn: sqlite3.Connection, root: str, kind: str, limit: int = 5, session: str = "") -> List[str]:
    q = "SELECT text FROM notes WHERE root=? AND kind=?" + (" AND session=?" if session else "") + " ORDER BY at DESC, id DESC LIMIT ?"
    args: Tuple[Any, ...] = (root, kind, session, limit) if session else (root, kind, limit)
    return [r[0] for r in conn.execute(q, args)]


def repo_record_globs(root: str) -> List[str]:
    """11fq CC6 (2026-12-15, a project of the owner's keeps its records under docs/): the globs in `<repo>/.openfist-records`, one a
    line, `#` starting a comment. Only patterns inside the repo: an absolute path, a drive, or a `..` part is skipped."""
    f = Path(root) / RECORDS_FILE
    if not f.is_file():
        return []
    out: List[str] = []
    for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
        g = line.split("#", 1)[0].strip().replace("\\", "/")
        if not g or g.startswith("/") or re.match(r"^[A-Za-z]:", g) or ".." in g.split("/"):
            continue
        if g not in out:
            out.append(g)
    return out


def record_files(root: str) -> List[Path]:
    extra = [g.strip() for g in os.getenv("OPENFIST_CLAUDE_RECORD_FILES", "").split(",") if g.strip()]
    base = host_paths.safe_resolve(Path(root), root)        # a malformed root is a 400 naming it (10aw LR4)
    out: List[Path] = []
    for pattern in RECORD_GLOBS + tuple(extra) + tuple(repo_record_globs(root)):
        for p in sorted(Path(root).glob(pattern)):
            try:
                inside = host_paths.safe_resolve(p).is_relative_to(base)   # a link out of the repo is not its record
            except host_paths.BadPath:
                inside = False
            if inside and p.is_file() and p not in out and p.stat().st_size < 64 * 1024 * 1024:
                out.append(p)
    return out


def record_name(root: str, p: Path) -> str:
    """A record's key and the name a section is cited by: its path inside the repo (`docs/STATUS.md`), so Claude can
    read the lines it is pointed at; a record at the root keeps its bare name as before."""
    try:
        return p.relative_to(root).as_posix()
    except ValueError:
        return p.name


def split_sections(text: str) -> List[Dict[str, Any]]:
    """Markdown sections at headings #..####: {start, end, heading, ident, body} with 1-based line numbers."""
    lines = text.splitlines()
    heads = [(i, m.group(2)) for i, line in enumerate(lines) for m in [_HEADING.match(line)] if m]
    out = []
    for k, (i, heading) in enumerate(heads):
        end = heads[k + 1][0] if k + 1 < len(heads) else len(lines)
        idm = _IDENT.search(heading)
        out.append({"start": i + 1, "end": end, "heading": lines[i].strip(), "ident": idm.group(1).lower() if idm else "",
                    "body": "\n".join(lines[i:end])})
    return out


def index_repo(conn: sqlite3.Connection, root: str) -> int:
    """(Re)index the record files whose size or time changed. Returns how many files were indexed."""
    done = 0
    for p in record_files(root):
        st = p.stat()
        stamp = f"{st.st_size}:{int(st.st_mtime)}"
        rel = record_name(root, p)
        row = conn.execute("SELECT stamp FROM indexed WHERE root=? AND file=?", (root, rel)).fetchone()
        if row and row[0] == stamp:
            continue
        secs = split_sections(p.read_text(encoding="utf-8", errors="replace"))
        conn.execute("DELETE FROM sections WHERE root=? AND file=?", (root, rel))
        conn.executemany("INSERT INTO sections (root, file, start, end_line, heading, ident, body) VALUES (?,?,?,?,?,?,?)",
                         [(root, rel, s["start"], s["end"], s["heading"], s["ident"], s["body"]) for s in secs])
        conn.execute("INSERT OR REPLACE INTO indexed (root, file, stamp) VALUES (?,?,?)", (root, rel, stamp))
        done += 1
    if done:
        conn.commit()
    return done


def terms_of(text: str) -> List[str]:
    out: List[str] = []
    for w in _WORD.findall(str(text or "").lower()):
        if len(w) > 2 and w not in _STOP and w not in out:
            out.append(w)
    return out[:24]


def is_follow_up(prompt: str) -> bool:
    p = str(prompt or "").strip()
    if p and not FOLLOW_UP.match(p) and _IDENT.search(p):
        return False                                   # "do SI2" is short and names a section: not a follow-up
    return not p or bool(FOLLOW_UP.match(p)) or (len(p) < 25 and len(terms_of(p)) < 2)


def relevant_sections(conn: sqlite3.Connection, root: str, prompt: str, limit: int = 3) -> List[Dict[str, Any]]:
    """Sections the prompt names by id ("11fq", "PLAN 10au", "CC1"), then the ones that share its rare words. A section
    must carry two of the prompt's words, or one word that is rare in these records: nothing beats a wrong section."""
    rows = conn.execute("SELECT file, start, end_line, heading, ident, body FROM sections WHERE root=?", (root,)).fetchall()
    if not rows:
        return []
    named = {m.lower() for m in _IDENT.findall(str(prompt or ""))}
    words = terms_of(prompt)
    lows = [(r, (r[3] + "\n" + r[5]).lower()) for r in rows]
    df = {w: sum(1 for _r, low in lows if w in low) for w in words}
    rare = {w for w, n in df.items() if 0 < n <= max(2, len(rows) // 50)}
    scored = []
    for r, low in lows:
        file, start, end, heading, ident, body = r
        if ident and ident in named:
            scored.append((1000.0 - start / 1e6, r))
            continue
        covered = [w for w in words if w in low]
        rare_hits = [w for w in covered if w in rare]
        if len(covered) < 2 and not rare_hits:
            continue
        head_hits = sum(1 for w in covered if w in heading.lower())
        s = 3.0 * len(rare_hits) + len(covered) + 2.0 * head_hits - min(len(body), 40000) / 40000.0
        if s >= 4.0 or rare_hits:
            scored.append((s, r))
    scored.sort(key=lambda x: -x[0])
    out = []
    for s, (file, start, end, heading, ident, body) in scored[:limit]:
        out.append({"file": file, "start": start, "end": end, "heading": heading, "ident": ident, "body": body, "score": s})
    return out


def clip_section(sec: Dict[str, Any], chars: int) -> str:
    where = f"[{sec['file']}:{sec['start']}-{sec['end']}]"
    body = sec["body"]
    if len(body) <= chars:
        return f"{where}\n{body}"
    cut = body[:chars].rsplit("\n", 1)[0]
    shown = sec["start"] + cut.count("\n")
    return f"{where}\n{cut}\n... (cut at line {shown}; the rest is {sec['file']} lines {shown + 1}-{sec['end']})"


def mask(text: str) -> str:
    fn = _CTX.get("mask")
    out = fn(text) if fn else text
    return _SECRET_SHAPES.sub("«secret»", str(out or ""))


def egress(event: str, session: str, root: str, text: str, sources: List[str]) -> None:
    """One line per add: it goes to Anthropic with the prompt (REQUIREMENTS 11fq item 7). Raises when it cannot be
    written -- the caller then adds nothing."""
    line = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, "session": session, "repo": root,
            "bytes": len(text.encode("utf-8")), "sources": sources[:20], "to": "Claude Code (Anthropic, with the prompt)"}
    path = _CTX["state"] / "egress.jsonl"
    with _LOCK, open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(line) + "\n")


def was_sent(conn: sqlite3.Connection, session: str, item: str) -> bool:
    return bool(session) and conn.execute("SELECT 1 FROM sent WHERE session=? AND item=?", (session, item)).fetchone() is not None


def mark_sent(conn: sqlite3.Connection, session: str, items: Iterable[str]) -> None:
    if session:
        conn.executemany("INSERT OR IGNORE INTO sent (session, item, at) VALUES (?,?,?)", [(session, i, time.time()) for i in items])


# --------------------------------------------------------------------------- reading Claude Code's transcript (on disk)
def transcript_rows(path: str, tail_bytes: int = 8 * 1024 * 1024) -> List[Dict[str, Any]]:
    p = Path(str(path or ""))
    if not str(path or "").strip() or not p.is_file():
        return []
    size = p.stat().st_size
    with open(p, "rb") as f:
        if size > tail_bytes:
            f.seek(size - tail_bytes)
            f.readline()
        raw = f.read()
    rows = []
    for line in raw.decode("utf-8", "replace").splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def _content_blocks(row: Dict[str, Any]) -> List[Any]:
    msg = row.get("message") if isinstance(row.get("message"), dict) else {}
    c = msg.get("content")
    return c if isinstance(c, list) else ([{"type": "text", "text": c}] if isinstance(c, str) else [])


def his_words(rows: List[Dict[str, Any]], limit: int = 10) -> List[str]:
    """What he typed (not tool results, not wrappers) that states a requirement, a rule or a decision -- verbatim."""
    out: List[str] = []
    for row in rows:
        if row.get("type") != "user" or row.get("isMeta") or row.get("isCompactSummary"):
            continue
        for b in _content_blocks(row):
            if not isinstance(b, dict) or b.get("type") != "text":
                continue
            t = str(b.get("text") or "").strip()
            if not t or t.startswith("<") or len(t) < 12:
                continue
            if _SAID.search(t):
                out.append(t[:600])
    seen: List[str] = []
    for t in reversed(out):
        if t not in seen:
            seen.append(t)
    return list(reversed(seen[:limit]))


def files_in_flight(rows: List[Dict[str, Any]], limit: int = 15) -> List[str]:
    out: List[str] = []
    for row in rows:
        if row.get("type") != "assistant":
            continue
        for b in _content_blocks(row):
            if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
                fp = str((b.get("input") or {}).get("file_path") or (b.get("input") or {}).get("notebook_path") or "")
                if fp:
                    if fp in out:
                        out.remove(fp)
                    out.append(fp)
    return out[-limit:]


def repo_jobs(root: str) -> List[str]:
    fn = _CTX.get("running_jobs")
    try:
        jobs = fn() if fn else []
    except Exception:  # noqa: BLE001
        return []
    r = root.lower()
    out = []
    for j in jobs:
        if str(j.get("cwd") or "").lower().startswith(r):
            out.append(f"job {j.get('id')} \"{str(j.get('label') or '')[:80]}\" running {j.get('minutes', '?')} min")
    return out[:8]


def git_line(root: str) -> str:
    if not (Path(root) / ".git").exists():
        return ""
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")              # read-only: never leave an index.lock behind
    try:
        kw: Dict[str, Any] = {"cwd": root, "capture_output": True, "text": True, "timeout": 3, "env": env}
        branch = quiet_run(["git", "rev-parse", "--abbrev-ref", "HEAD"], **kw).stdout.strip()    # no window (11r)
        last = quiet_run(["git", "log", "-1", "--oneline"], **kw).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""
    return f"branch {branch}, last commit {last[:120]}" if branch or last else ""


def next_line(conn: sqlite3.Connection, root: str) -> str:
    """The records' own "next" pointer, verbatim with its place (e.g. PLAN's "Next agent starts at ..."): a plan file's
    hand-over line first, then any record's "Next:" line."""
    strong = re.compile(r"next (?:agent|session) starts (?:here|at)", re.I)
    weak = re.compile(r"^[ \t]*(?:\*\*)?next(?:\*\*)?:", re.I | re.M)
    rows = conn.execute("SELECT file, start, body FROM sections WHERE root=? ORDER BY file, start", (root,)).fetchall()
    rows.sort(key=lambda r: (not r[0].upper().startswith("PLAN"), r[0], r[1]))
    for rx in (strong, weak):
        for file, start, body in rows:
            m = rx.search(body)
            if m:
                k = body[:m.start()].count("\n")
                line = body.splitlines()[k].strip()
                if line:
                    return f"[{file}:{start + k}] {line[:600]}"
    return ""


# --------------------------------------------------------------------------- the hooks
def _json_out(event: str, text: str) -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}})


def brief(conn: sqlite3.Connection, root: str, session: str, source: str) -> Tuple[str, List[str]]:
    budget = settings()["brief_chars"]
    parts = [f"OpenFist brief for {Path(root).name} ({root}). Records are verbatim; read the cited lines for more. "
             "OpenFist tools on the `openfist` MCP server: log_digest / file_digest read big logs and files on this PC "
             "and return numbered lines, so you need not read them whole."]
    sources = []
    g = git_line(root)
    if g:
        parts.append("Git: " + g)
        sources.append("git")
    nxt = next_line(conn, root)
    if nxt:
        parts.append("Next, per the records: " + nxt)
        sources.append(nxt.split("]")[0].strip("["))
    cp = notes(conn, root, "checkpoint", 1)
    if cp:
        parts.append("Where the last session stood:\n" + cp[0][:2500])
        sources.append("checkpoint")
    said = notes(conn, root, "said", 6, session=session if source in ("compact", "resume") else "") if source in ("compact", "resume") \
        else notes(conn, root, "said", 4)
    if said:
        parts.append("The owner said (verbatim):\n" + "\n".join(f"- {s[:400]}" for s in said))
        sources.append("said")
    dec = notes(conn, root, "decision", 5)
    if dec:
        parts.append("Decisions recorded:\n" + "\n".join(f"- {d[:300]}" for d in dec))
        sources.append("decisions")
    jobs = repo_jobs(root)
    if jobs:
        parts.append("Running on this PC:\n" + "\n".join(f"- {j}" for j in jobs))
        sources.append("jobs")
    text = "\n\n".join(parts)
    if len(text) > budget:
        text = text[:budget].rsplit("\n", 1)[0] + "\n... (brief cut at its budget)"
    return text, sources


def on_session_start(conn: sqlite3.Connection, root: str, a: Any) -> Tuple[str, List[str]]:
    if a.source in ("compact", "clear"):
        conn.execute("DELETE FROM sent WHERE session=?", (a.session_id,))     # what compaction dropped may be added again
    index_repo(conn, root)
    text, sources = brief(conn, root, a.session_id, a.source or "startup")
    return _json_out("SessionStart", text), sources


def sent_key(sec: Dict[str, Any]) -> str:
    """What `sent` remembers: the section verbatim ("file:start") or only its pointer ("ptr:file:start")."""
    return ("" if sec.get("verbatim") else "ptr:") + f"{sec['file']}:{sec['start']}"


def prompt_addition(conn: sqlite3.Connection, root: str, prompt: str, already: Callable[[str], bool]) -> Tuple[str, List[Dict[str, Any]]]:
    """What the prompt hook adds for one prompt, and the sections it used: the one implementation behind the live hook
    and TB4's replay of his old sessions (which passes its own `already`).

    TB4 (measured 2026-12-09): replayed on his real sessions, verbatim sections for every word match cost ~2,000 tokens
    on 8 of 13 prompts -- about 3,300 tokens per call, more than reading the records by hand ever cost -- and none of
    those prompts named a section. So a section the prompt NAMES ("11fq", "PLAN 10au") comes verbatim; one that only
    shares its words comes as a pointer (file, lines, heading) that Claude reads with read_range if it matters."""
    if is_follow_up(prompt):
        return "", []
    budget = settings()["chars"]
    named = {m.lower() for m in _IDENT.findall(str(prompt or ""))}
    secs = []
    for s in relevant_sections(conn, root, prompt, settings()["sections"]):
        s = dict(s, verbatim=bool(s.get("ident")) and s["ident"] in named)
        if already(f"{s['file']}:{s['start']}") or (not s["verbatim"] and already(sent_key(s))):
            continue
        secs.append(s)
    if not secs:
        return "", []
    full = [s for s in secs if s["verbatim"]]
    parts = []
    if full:
        share = max(600, budget // len(full))
        parts.append("OpenFist: this repo's records the prompt names (verbatim, with file and lines):\n\n" + "\n\n".join(clip_section(s, share) for s in full))
    pointers = [s for s in secs if not s["verbatim"]]
    if pointers:
        parts.append("OpenFist: records that may bear on the prompt (read the lines if they matter):\n"
                     + "\n".join(f"- [{s['file']}:{s['start']}-{s['end']}] {s['heading'][:160]}" for s in pointers))
    return "\n\n".join(parts)[:budget], secs


def on_prompt(conn: sqlite3.Connection, root: str, a: Any) -> Tuple[str, List[str]]:
    if is_follow_up(a.prompt):
        return "", []
    index_repo(conn, root)
    text, secs = prompt_addition(conn, root, a.prompt, lambda item: was_sent(conn, a.session_id, item))
    if not secs:
        return "", []
    mark_sent(conn, a.session_id, [sent_key(s) for s in secs])
    return _json_out("UserPromptSubmit", text), [f"{s['file']}:{s['start']}-{s['end']}" for s in secs]


def replay_hook(conn: sqlite3.Connection, root: str) -> Callable[[str], int]:
    """TB4: a fresh session's prompt hook, for replaying an old transcript: the characters it would add to each prompt
    (with what this session was already given held in memory, never written)."""
    sent: set = set()

    def hook(prompt: str) -> int:
        text, secs = prompt_addition(conn, root, prompt, lambda item: item in sent)
        sent.update(sent_key(s) for s in secs)
        return len(mask(_json_out("UserPromptSubmit", text))) if text else 0   # what the live hook sends: masked
    return hook


def on_pre_compact(conn: sqlite3.Connection, root: str, a: Any) -> Tuple[str, List[str]]:
    rows = transcript_rows(a.transcript_path)
    said = his_words(rows)
    flight = files_in_flight(rows)
    jobs = repo_jobs(root)
    for s in said:
        add_note(conn, root, "said", s, a.session_id)
    parts = []
    if said:
        parts.append("Keep the owner's own words below VERBATIM in the summary (requirements and decisions he stated):\n"
                     + "\n".join(f"- \"{s}\"" for s in said))
    if flight:
        parts.append("Files changed this session (keep the list): " + ", ".join(flight))
    if jobs:
        parts.append("Still running (keep their ids): " + "; ".join(jobs))
    state = claude_checkpoint.latest_state(conn, root, a.session_id)       # CC3b: read earlier, off the 8 s budget
    if state:
        parts.append(claude_checkpoint.HEADING + "\n" + state)
    if not parts:
        return "", []
    cp = "\n".join(parts)
    add_note(conn, root, "checkpoint", cp[:4000], a.session_id)
    return cp[:CLAUDE_CAP - 100], ["transcript"] + (["jobs"] if jobs else []) + (["local model"] if state else [])


def on_store(conn: sqlite3.Connection, root: str, a: Any) -> Tuple[str, List[str]]:
    """PostCompact, Stop, SessionEnd: nothing is added to Claude's context; what he said and where things stand go to the store."""
    if a.event == "PostCompact" and a.compact_summary.strip():
        add_note(conn, root, "checkpoint", a.compact_summary.strip()[:4000], a.session_id)
    if a.event == "Stop":                                   # CC3b: the local model reads the session in the background
        claude_checkpoint.refresh_later(a.session_id, a.transcript_path, transcript_rows, state_store(root, a.session_id))
    if a.event in ("Stop", "SessionEnd"):
        rows = transcript_rows(a.transcript_path, tail_bytes=2 * 1024 * 1024)
        for s in his_words(rows, limit=5):
            add_note(conn, root, "said", s, a.session_id)
        for line in str(a.last_assistant_message or "").splitlines():
            m = re.match(r"^\s*[-*]?\s*(?:\*\*)?(decision|decided|default taken|lesson)(?:\*\*)?\s*[:\-]\s*(.{12,400})", line, re.I)
            if m:
                add_note(conn, root, "lesson" if m.group(1).lower() == "lesson" else "decision", m.group(2).strip(), a.session_id)
    return "", []


def state_store(root: str, session: str) -> Callable[[str], None]:
    """CC3b: where the background reading puts its answer (its own connection: the hook's is closed by then)."""
    def store(text: str) -> None:
        conn = _db()
        try:
            add_note(conn, root, "state", text, session)
            conn.commit()
        finally:
            conn.close()
    return store


HANDLERS = {"SessionStart": on_session_start, "UserPromptSubmit": on_prompt, "PreCompact": on_pre_compact,
            "PostCompact": on_store, "Stop": on_store, "SessionEnd": on_store}


def handle(a: Any) -> Dict[str, Any]:
    """One hook. Answers within the event's budget or adds nothing; an add without its egress line is not sent."""
    t0 = time.time()
    allowed = (_CTX.get("key_roots") or (lambda: None))()      # read HERE: the caller's key does not follow into the pool

    def work() -> Dict[str, Any]:
        conn = _db()
        try:
            root = repo_for(a.cwd, conn)
            if not root:
                return {"text": "", "why": "not a connected repo"}
            if allowed is not None and not any(norm_root(root).lower().startswith(norm_root(x).lower()) for x in allowed):
                return {"text": "", "why": "outside this key's repo"}
            note_session(conn, root, a.session_id, a.event)
            text, sources = HANDLERS[a.event](conn, root, a)
            conn.commit()
            return {"text": text, "sources": sources, "repo": root}
        finally:
            conn.close()
    try:
        out = _POOL.submit(work).result(timeout=BUDGET_SECONDS.get(a.event, 3.0))
        if out.get("text"):
            out["text"] = mask(out["text"])
            egress(a.event, a.session_id, out["repo"], out["text"], out.get("sources") or [])
    except Exception as exc:  # noqa: BLE001 - never in his way: a late or failed hook (or an unwritten egress line) adds nothing
        out = {"text": "", "why": f"{type(exc).__name__}: {str(exc)[:160]}"}
    return {"ok": True, "text": out.get("text", ""), "added": len(out.get("text", "")), "repo": out.get("repo", ""),
            "sources": out.get("sources", []), "why": out.get("why", ""), "ms": int((time.time() - t0) * 1000)}


# --------------------------------------------------------------------------- 11fz NG2: is a session open in this repo?
OPEN_SESSION_HOURS = 8.0      # a session with no SessionEnd and activity within this is open (a crash ages out by morning)


def note_session(conn: sqlite3.Connection, root: str, session: str, event: str, now: Optional[float] = None) -> None:
    if not session:
        return
    now = time.time() if now is None else now
    conn.execute("INSERT INTO sessions (session, root, started, last, ended) VALUES (?,?,?,?,NULL) "
                 "ON CONFLICT(session) DO UPDATE SET last=excluded.last, root=excluded.root", (session, root, now, now))
    if event == "SessionStart":
        conn.execute("UPDATE sessions SET ended=NULL WHERE session=?", (session,))   # resumed
    elif event == "SessionEnd":
        conn.execute("UPDATE sessions SET ended=? WHERE session=?", (now, session))


def open_sessions(root: str, now: Optional[float] = None, conn: Optional[sqlite3.Connection] = None) -> List[str]:
    """Claude Code sessions open in this repo (or a folder inside it), from its own hooks: started, not ended, active
    within OPEN_SESSION_HOURS. A repo that was never connected has no hooks, so nothing here -- the clean-tree check
    still applies."""
    now = time.time() if now is None else now
    own = conn is None
    conn = conn or _db()
    try:
        rows = conn.execute("SELECT session, root, last FROM sessions WHERE ended IS NULL AND last >= ?",
                            (now - OPEN_SESSION_HOURS * 3600,)).fetchall()
    finally:
        if own:
            conn.close()
    want = norm_root(root).lower()
    return [r[0] for r in rows if norm_root(str(r[1] or "")).lower().startswith(want)]


# --------------------------------------------------------------------------- connect / disconnect (CC4)
def cred_target(root: str) -> str:
    return CRED_PREFIX + hashlib.sha1(norm_root(root).lower().encode("utf-8")).hexdigest()[:16]


def _q(path: Any) -> str:
    return '"' + str(path).replace("\\", "/") + '"'


def client_command(sub: str, root: str = "") -> str:
    """The command Claude Code runs: this agent's own Python and its client (an existing entry point, not a hook script)."""
    cmd = f"{_q(_CTX['python'])} {_q(Path(_CTX['agent_dir']) / 'openfist_client.py')} --url {_CTX['agent_url']} {sub}"
    return cmd + (f" --repo {_q(root)}" if root else "")


def hooks_block() -> Dict[str, Any]:
    def mcp(event: str, extra: Dict[str, str]) -> Dict[str, Any]:
        args = {"event": event, "session_id": "${session_id}", "cwd": "${cwd}", "transcript_path": "${transcript_path}", **extra}
        return {"hooks": [{"type": "mcp_tool", "server": SERVER, "tool": HOOK_TOOL, "input": args, "timeout": HOOK_TIMEOUTS[event]}]}
    return {
        # SessionStart at launch runs before MCP servers exist: the one command hook (Claude Code's own rule)
        "SessionStart": [{"hooks": [{"type": "command", "command": client_command("claude-hook"), "timeout": HOOK_TIMEOUTS["SessionStart"]}]}],
        "UserPromptSubmit": [mcp("UserPromptSubmit", {"prompt": "${prompt}"})],
        "PreCompact": [mcp("PreCompact", {"trigger": "${trigger}"})],
        "PostCompact": [mcp("PostCompact", {"compact_summary": "${compact_summary}"})],
        "Stop": [mcp("Stop", {"last_assistant_message": "${last_assistant_message}"})],
        "SessionEnd": [mcp("SessionEnd", {"reason": "${reason}"})],
    }


def _ours(hook: Dict[str, Any]) -> bool:
    cmd = str(hook.get("command") or "")
    return (hook.get("server") == SERVER and hook.get("tool") == HOOK_TOOL) or ("openfist_client.py" in cmd and "claude-hook" in cmd)


def _read_json(p: Path) -> Dict[str, Any]:
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8") or "{}")
    except ValueError as exc:
        raise ToolError(409, f"{p} is not valid JSON; fix it or move it aside first ({exc})") from None
    return data if isinstance(data, dict) else {}


def _write_json(p: Path, data: Dict[str, Any]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".openfist.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(str(tmp), str(p))


def merge_hooks(settings_obj: Dict[str, Any], add: bool) -> Dict[str, Any]:
    """Our entries in, or out -- his own hooks and settings are never touched."""
    hooks = dict(settings_obj.get("hooks")) if isinstance(settings_obj.get("hooks"), dict) else {}
    for event in EVENTS:
        kept = []
        for g in [g for g in (hooks.get(event) or []) if isinstance(g, dict)]:
            hs = [h for h in (g.get("hooks") or []) if isinstance(h, dict) and not _ours(h)]
            if hs:
                kept.append({**g, "hooks": hs})
        if add:
            kept.extend(hooks_block()[event])
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event, None)
    out = dict(settings_obj)
    if hooks:
        out["hooks"] = hooks
    else:
        out.pop("hooks", None)
    servers = [x for x in (out.get("enabledMcpjsonServers") or []) if x != SERVER] + ([SERVER] if add else [])
    if servers:
        out["enabledMcpjsonServers"] = servers
    else:
        out.pop("enabledMcpjsonServers", None)
    return out


def mcp_entry(root: str) -> Dict[str, Any]:
    # TB4: "alwaysLoad": false keeps every OpenFist tool behind Claude Code's tool search (documented per server,
    # Claude Code 2.1.287+): only the names and the server's instructions are in each call, the definitions load when
    # Claude searches for one. The hooks call the server directly, so they are unaffected.
    return {"type": "http", "url": f"{_CTX['agent_url']}/mcp", "headersHelper": client_command("claude-headers", root), "alwaysLoad": False}


def mcp_cost(sessions: List[Dict[str, Any]], entry: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """TB4: what OpenFist's MCP server puts in every Claude Code call, by the same estimate as the baseline's tool sizes
    (the tool as the API receives it, characters / 4). Deferred (tool search on and the entry not `alwaysLoad: true`):
    the names and the instructions; otherwise every definition too."""
    import mcp_face   # noqa: WPS433 - json/typing only; imported here so a test can load this module alone
    listed = tool_specs.listing(KEY_TOOLS)
    api_form = [{"name": f"mcp__{SERVER}__{t['name']}", "description": t.get("description", ""), "input_schema": t.get("input_schema") or {}} for t in listed]
    definitions = sum(claude_burn._est(len(json.dumps(t))) for t in api_form)
    names = sum(claude_burn._est(len(t["name"])) + 1 for t in api_form)
    instructions = claude_burn._est(len(mcp_face.instructions_for([t["name"] for t in listed])))
    seen = [s for s in sessions if s.get("tool_tokens")]
    tool_search = (not seen) or "ToolSearch" in (seen[-1].get("tool_tokens") or {})   # Claude Code's default is on
    deferred = tool_search and (entry or {}).get("alwaysLoad") is not True
    return {"tools": len(listed), "definitions": definitions, "names": names, "instructions": instructions, "tool_search": tool_search,
            "deferred": deferred, "per_call": instructions + (names if deferred else definitions)}


def _exclude(root: str, names: List[str]) -> None:
    """Keep what connect writes out of git without a git command: .git/info/exclude (local, never committed)."""
    if not (Path(root) / ".git").is_dir():
        return
    info = Path(root) / ".git" / "info"
    info.mkdir(parents=True, exist_ok=True)
    ex = info / "exclude"
    have = ex.read_text(encoding="utf-8", errors="replace").splitlines() if ex.is_file() else []
    add = [n for n in names if n not in have]
    if add:
        with open(ex, "a", encoding="utf-8") as f:
            f.write(("" if not have else "\n") + "# OpenFist: connect claude code (11fq)\n" + "\n".join(add) + "\n")


def _user_config() -> Path:
    return Path(_CTX["home"]) / ".claude.json"


def _project_key(root: str) -> str:
    return norm_root(root).replace("\\", "/")


def connect(root: str) -> Dict[str, Any]:
    root = norm_root(root)
    if not Path(root).is_dir():
        raise ToolError(404, f"no folder {root}")
    conn = _db()
    try:
        old = conn.execute("SELECT key_id FROM repos WHERE root=?", (root,)).fetchone()
        if old and old[0]:
            try:
                _CTX["keys"].revoke(old[0])
            except Exception:  # noqa: BLE001
                pass
        key, rec = _CTX["keys"].create(name=f"Claude Code: {Path(root).name}", tools=list(KEY_TOOLS), roots=[root],
                                       elevate=False, owner_words=False, days=KEY_DAYS)
        _CTX["cred_store"](cred_target(root), key)
        del key
        sfile = Path(root) / ".claude" / "settings.local.json"
        settings = merge_hooks(_read_json(sfile), True)
        prior = conn.execute("SELECT trimmed FROM repos WHERE root=?", (root,)).fetchone()
        trimmed = [t for t in json.loads((prior[0] if prior and prior[0] else "[]")) if settings.get(t.get("key")) == t.get("value")]
        trimmed += claude_burn.trim_plan(_sessions_for(conn, root), settings)     # TB2: never-used tools out of the start
        for t in trimmed:
            settings[t["key"]] = t["value"]
        _write_json(sfile, settings)
        mfile = Path(root) / ".mcp.json"
        mcp_data = _read_json(mfile)
        if (not mfile.exists()) or set((mcp_data.get("mcpServers") or {}).keys()) <= {SERVER}:
            _write_json(mfile, {**mcp_data, "mcpServers": {SERVER: mcp_entry(root)}})
            where = str(mfile)
            _exclude(root, [".claude/settings.local.json", ".mcp.json"])
        else:                                            # the repo has its own .mcp.json: his local scope instead
            ucfg = _user_config()
            data = _read_json(ucfg)
            proj = data.setdefault("projects", {}).setdefault(_project_key(root), {})
            proj.setdefault("mcpServers", {})[SERVER] = mcp_entry(root)
            _write_json(ucfg, data)
            where = f"{ucfg} (local scope for {_project_key(root)})"
            _exclude(root, [".claude/settings.local.json"])
        conn.execute("INSERT OR REPLACE INTO repos (root, name, connected_at, key_id, mcp, settings, trimmed) VALUES (?,?,?,?,?,?,?)",
                     (root, Path(root).name, time.time(), rec["id"], where, str(sfile), json.dumps(trimmed)))
        conn.commit()
        index_repo(conn, root)
        return {"ok": True, "repo": root, "key_id": rec["id"], "key_expires": rec.get("expires"), "written": [str(sfile), where],
                "records": [record_name(root, p) for p in record_files(root)], "trimmed": trimmed}
    finally:
        conn.close()


def disconnect(root: str) -> Dict[str, Any]:
    root = norm_root(root)
    conn = _db()
    try:
        row = conn.execute("SELECT key_id, trimmed FROM repos WHERE root=?", (root,)).fetchone()
        sfile = Path(root) / ".claude" / "settings.local.json"
        if sfile.is_file():
            left = merge_hooks(_read_json(sfile), False)
            for t in json.loads(row[1]) if row and row[1] else []:     # TB2: only what connect wrote, and only if unchanged since
                if left.get(t.get("key")) == t.get("value"):
                    left.pop(t["key"], None)
            if left:
                _write_json(sfile, left)
            else:
                sfile.unlink()
        mfile = Path(root) / ".mcp.json"
        if mfile.is_file():
            data = _read_json(mfile)
            servers = dict(data.get("mcpServers") or {})
            if SERVER in servers:
                servers.pop(SERVER)
                if servers or set(data) - {"mcpServers"}:
                    _write_json(mfile, {**data, "mcpServers": servers})
                else:
                    mfile.unlink()
        ucfg = _user_config()
        if ucfg.is_file():
            data = _read_json(ucfg)
            proj = (data.get("projects") or {}).get(_project_key(root)) or {}
            if SERVER in (proj.get("mcpServers") or {}):
                proj["mcpServers"].pop(SERVER)
                _write_json(ucfg, data)
        if row and row[0]:
            try:
                _CTX["keys"].revoke(row[0])
            except Exception:  # noqa: BLE001
                pass
        _CTX["cred_forget"](cred_target(root))
        for table in ("repos", "sections", "indexed"):
            conn.execute(f"DELETE FROM {table} WHERE root=?", (root,))
        conn.commit()
        return {"ok": True, "repo": root, "was_connected": bool(row), "kept": "notes (decisions, checkpoints, his words) stay for a reconnect"}
    finally:
        conn.close()


# --------------------------------------------------------------------------- measurement (CC5)
_RECORD_RX = re.compile(r"(?:REQUIREMENTS|PLAN|NOTES|DECISIONS)[^\\/]*\.md\b|\.log(?:\.\d+)?\b|\.(?:out|err)\.txt\b", re.I)


def measure_session(path: Path, hook: Optional[Callable[[str], int]] = None) -> Dict[str, Any]:
    """One Claude Code transcript: tokens at the start, tokens spent reading logs and records, compactions."""
    rows = transcript_rows(str(path), tail_bytes=1 << 40)
    start_tokens, compactions, read_chars, first_at, total_out = 0, 0, 0, "", 0
    pending: Dict[str, bool] = {}
    for row in rows:
        first_at = first_at or str(row.get("timestamp") or "")
        if row.get("subtype") == "compact_boundary":
            compactions += 1
        msg = row.get("message") if isinstance(row.get("message"), dict) else {}
        usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
        if row.get("type") == "assistant" and usage:
            total = (int(usage.get("input_tokens") or 0) + int(usage.get("cache_read_input_tokens") or 0)
                     + int(usage.get("cache_creation_input_tokens") or 0))
            start_tokens = start_tokens or total
            total_out += int(usage.get("output_tokens") or 0)
        for b in _content_blocks(row):
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                inp = b.get("input") or {}
                target = str(inp.get("file_path") or inp.get("command") or inp.get("path") or "")
                pending[str(b.get("id"))] = bool(_RECORD_RX.search(target))
            elif b.get("type") == "tool_result" and pending.get(str(b.get("tool_use_id"))):
                c = b.get("content")
                read_chars += len(c) if isinstance(c, str) else len(json.dumps(c))
    burn = claude_burn.burn_session(rows, hook=hook)   # 10bb TB1: the per-category breakdown (numbers only); TB4: + the hook replay
    return {**burn, "session": path.stem, "started": first_at, "tokens_at_start": start_tokens, "record_and_log_read_tokens": read_chars // 4,
            "compactions": compactions}


MEASURE_VERSION = 2   # TB4: bump when the method (or the prompt hook it replays) changes, so kept numbers are redone


def _sessions_for(conn: sqlite3.Connection, root: str, limit: int = 200) -> List[Dict[str, Any]]:
    """Every measured session of this repo: today's transcripts measured (and their numbers kept), plus the numbers
    kept from transcripts Claude Code has since cleaned up."""
    folder_name = re.sub(r"[^A-Za-z0-9]", "-", root)
    base = Path(_CTX["home"]) / ".claude" / "projects"
    folders = [p for p in base.glob("*") if p.is_dir() and p.name.lower() == folder_name.lower()] if base.is_dir() else []
    files = sorted((f for d in folders for f in d.glob("*.jsonl")), key=lambda f: f.stat().st_mtime)[-limit:]
    kept = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT session, mtime, numbers FROM burn_sessions WHERE root=?", (root,))}
    for f in files:
        mt = f.stat().st_mtime
        if f.stem in kept and abs(float(kept[f.stem][0] or 0) - mt) < 1 and f'"measure_v": {MEASURE_VERSION}' in str(kept[f.stem][1] or ""):
            continue                                   # numbers from an older method are measured again while the transcript lasts
        numbers = dict(measure_session(f, hook=replay_hook(conn, root)), mtime=mt, measure_v=MEASURE_VERSION)
        conn.execute("INSERT OR REPLACE INTO burn_sessions (session, root, mtime, numbers) VALUES (?,?,?,?)", (f.stem, root, mt, json.dumps(numbers)))
        kept[f.stem] = (mt, json.dumps(numbers))
    conn.commit()
    return sorted((json.loads(v[1]) for v in kept.values()), key=lambda r: float(r.get("mtime") or 0))[-limit:]



def _mcp_entry_now(root: str, where: str) -> Dict[str, Any]:
    """The openfist entry as Claude Code will read it: the repo's .mcp.json, or his local scope in ~/.claude.json."""
    try:
        if where and Path(where).name == ".mcp.json":
            return dict((_read_json(Path(where)).get("mcpServers") or {}).get(SERVER) or {})
        data = _read_json(_user_config())
        return dict((((data.get("projects") or {}).get(_project_key(root)) or {}).get("mcpServers") or {}).get(SERVER) or {})
    except Exception:  # noqa: BLE001
        return {}


def measure(root: str, limit: int = 40) -> Dict[str, Any]:
    """Claude Code's transcripts for this repo (~/.claude/projects/<the repo path, separators as dashes>), split into
    before and after connecting."""
    root = norm_root(root)
    folder_name = re.sub(r"[^A-Za-z0-9]", "-", root)
    base = Path(_CTX["home"]) / ".claude" / "projects"
    folders = [p for p in base.glob("*") if p.is_dir() and p.name.lower() == folder_name.lower()] if base.is_dir() else []
    conn = _db()
    try:
        row = conn.execute("SELECT connected_at, trimmed, mcp FROM repos WHERE root=?", (root,)).fetchone()
        index_repo(conn, root)                         # TB4: the replay reads the records' sections
        measured = _sessions_for(conn, root, limit)
        brief_text = brief(conn, root, "", "startup")[0] if row else ""
    finally:
        conn.close()
    since = float(row[0]) if row else 0.0
    sessions = [dict(s, connected=bool(since) and float(s.get("mtime") or 0) >= since) for s in measured]

    def avg(rows: List[Dict[str, Any]], k: str) -> Optional[float]:
        return round(sum(r[k] for r in rows) / len(rows), 1) if rows else None
    groups = {name: [s for s in sessions if s["connected"] == flag] for name, flag in (("before", False), ("after", True))}
    summary = {name: {"sessions": len(g), "tokens_at_start": avg(g, "tokens_at_start"),
                      "record_and_log_read_tokens": avg(g, "record_and_log_read_tokens"), "compactions": avg(g, "compactions")}
               for name, g in groups.items()}
    before = claude_burn.summarize(groups["before"])
    after = claude_burn.summarize(groups["after"])
    trimmed = json.loads(row[1]) if row and row[1] else []
    entry = _mcp_entry_now(root, str(row[2] or "") if row else "")
    mcp = mcp_cost(sessions, entry)
    fixed = {("OpenFist's MCP tools (names only: deferred)" if mcp["deferred"] else "OpenFist's MCP tool definitions"): mcp["names"] if mcp["deferred"] else mcp["definitions"],
             "the MCP server's instructions": mcp["instructions"],
             "the start brief": claude_burn._est(len(_json_out("SessionStart", brief_text))) if brief_text else 0}
    saves = {f"the {t['tool']} tool off": int(t.get("tokens_per_call") or 0) for t in trimmed}
    tb4 = claude_burn.net(groups["before"], fixed=fixed, saves=saves)
    tb4.update({"mcp": mcp, "connected": bool(row), "records_note": "reading REQUIREMENTS/PLAN by hand is not counted as saved until connected sessions show it"})
    burn = {"before": before, "after": after, "compare": claude_burn.compare(before, after), "net": tb4,
            "unused_tools": [{"tool": n, "tokens_per_call": t} for n, t in claude_burn.unused_tools(sessions)[:8]],
            "trimmed": [dict(t, projected=claude_burn.projected_saving(groups["before"], int(t.get("tokens_per_call") or 0))) for t in trimmed]}
    slim = [{k: v for k, v in s.items() if k not in ("tool_tokens", "tools_used", "added")} for s in sessions[-10:]]
    return {"ok": True, "repo": root, "transcripts": str(folders[0]) if folders else "", "summary": summary, "burn": burn, "sessions": slim,
            "note": "" if sessions else "no Claude Code sessions found for this repo on this PC yet"}


# --------------------------------------------------------------------------- the tools
class HookArgs(tool_specs.ToolArgs):
    event: str = Field(..., pattern="^(" + "|".join(EVENTS) + ")$")
    session_id: str = ""
    cwd: str = ""
    transcript_path: str = ""
    prompt: str = ""
    source: str = ""
    trigger: str = ""
    custom_instructions: str = ""
    compact_summary: str = ""
    last_assistant_message: str = ""
    reason: str = ""
    hook_event_name: str = ""
    model: str = ""
    permission_mode: str = ""


class ConnectArgs(tool_specs.ToolArgs):
    action: str = Field("status", pattern="^(connect|disconnect|status|measure)$")
    repos: List[str] = Field(default_factory=list, description="repo folders; empty = this install's own repo")


def _clean(v: str) -> str:
    v = str(v or "")
    return "" if v in ("null", "None") or (v.startswith("${") and v.endswith("}")) else v


@tool_specs.register(HOOK_TOOL, HookArgs, "Claude Code's hooks (SessionStart, UserPromptSubmit, PreCompact, PostCompact, "
                     "Stop, SessionEnd) for a connected repo: the brief, the records that bear on a prompt, what a "
                     "compaction must keep. Answers within its budget or adds nothing.", group="claude")
def claude_context_hook(a: HookArgs) -> Dict[str, Any]:
    a = a.model_copy(update={k: _clean(v) for k, v in a.model_dump().items() if isinstance(v, str)})
    return handle(a)


@tool_specs.register("claude_connect", ConnectArgs, "Connect Claude Code to a repo (hooks, the MCP entry, a key scoped to "
                     "the repo in the OS credential store), disconnect it, list connected repos, or measure sessions "
                     "before and after.", group="claude", owner_only=True)
def claude_connect(a: ConnectArgs) -> Dict[str, Any]:
    repos = [norm_root(r) for r in a.repos] or [norm_root(Path(_CTX["agent_dir"]).parent)]
    if a.action == "connect":
        return {"ok": True, "results": [connect(r) for r in repos]}
    if a.action == "disconnect":
        return {"ok": True, "results": [disconnect(r) for r in repos]}
    if a.action == "measure":
        return {"ok": True, "results": [measure(r) for r in repos]}
    conn = _db()
    try:
        rows = conn.execute("SELECT root, connected_at, key_id, mcp FROM repos ORDER BY root").fetchall()
        counts = {k: n for k, n in conn.execute("SELECT kind, COUNT(*) FROM notes GROUP BY kind")}
    finally:
        conn.close()
    eg = _CTX["state"] / "egress.jsonl"
    recent = eg.read_text(encoding="utf-8", errors="replace").splitlines()[-10:] if eg.is_file() else []
    return {"ok": True, "connected": [{"repo": r[0], "since": r[1], "key_id": r[2], "mcp": r[3]} for r in rows],
            "notes": counts, "egress_recent": [json.loads(x) for x in recent if x.strip().startswith("{")]}
