"""10at CC3b (REQUIREMENTS 11fq.3): the local model writes where a Claude Code session stands.

Before compaction the summary is told what must survive. The deterministic pass (claude_context.on_pre_compact) keeps
his words verbatim, the files changed and the running jobs; this adds where the session stands -- goal, done, in
progress, decisions, next -- in a few lines the LOCAL model read from the transcript on disk. No cloud token.

PreCompact has an 8 s budget, too short for a 26B model to read a transcript, so the reading happens earlier: the Stop
hook (each turn's end) hands `refresh_later` the transcript; at most once per REFRESH_EVERY_S per session, only when
the transcript grew, only when the card is free and the model already loaded (digest_tools' gate: never while he
plays, never loading a model), a background thread asks the model and stores a `state` note. PreCompact reads the
newest fresh one (`latest_state`). Every failure -- no model, a late, empty or odd answer -- leaves the checkpoint as
it was: never in his way.
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

REFRESH_EVERY_S = 600.0       # one reading per session per 10 minutes at most
STATE_MAX_AGE_S = 7200.0      # PreCompact uses a reading at most 2 hours old
TEXT_CAP = 12000              # transcript characters the model reads (the newest)
STATE_CAP = 1500              # characters of the model's answer kept
NUM_PREDICT = 400
MODEL_TIMEOUT = 90.0          # background: a slow card is fine, a hung one is not
SECTIONS = ("Goal", "Done", "In progress", "Decisions", "Next")
HEADING = "Where this session stands (OpenFist's local model read the transcript):"

_CTX: Dict[str, Any] = {"ask": None}          # tests: a stand-in model (prompt -> answer); None = digest_tools' gate
_LAST: Dict[str, Tuple[float, int]] = {}      # session -> (when it was read, transcript size then)
_LOCK = threading.Lock()
_RUNNER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cc-state")


def _blocks(row: Dict[str, Any]) -> List[Any]:
    msg = row.get("message") if isinstance(row.get("message"), dict) else {}
    c = msg.get("content")
    return c if isinstance(c, list) else ([{"type": "text", "text": c}] if isinstance(c, str) else [])


def _target(inp: Any) -> str:
    if not isinstance(inp, dict):
        return ""
    for k in ("file_path", "notebook_path", "path", "pattern", "command", "description", "url", "query"):
        v = inp.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip().splitlines()[0][:120]
    return ""


def transcript_text(rows: List[Dict[str, Any]], cap: int = TEXT_CAP) -> str:
    """His messages, the assistant's prose and each tool call's name and target, oldest first; the newest `cap` chars."""
    lines: List[str] = []
    for row in rows:
        kind = row.get("type")
        if kind not in ("user", "assistant") or row.get("isMeta"):
            continue
        for b in _blocks(row):
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text":
                t = str(b.get("text") or "").strip()
                if not t or (kind == "user" and t.startswith("<")):
                    continue
                if row.get("isCompactSummary"):
                    lines.append("SUMMARY OF EARLIER: " + t[:1500])
                else:
                    lines.append(("OWNER: " if kind == "user" else "CLAUDE: ") + t[:800])
            elif b.get("type") == "tool_use" and kind == "assistant":
                lines.append(f"TOOL {b.get('name')}: {_target(b.get('input'))}")
    text = "\n".join(lines)
    return text[-cap:] if len(text) > cap else text


def build_prompt(text: str) -> str:
    return ("You read a coding session between the OWNER and CLAUDE (an AI coding agent). Write where the session "
            "stands, for Claude to pick up after its memory is cleared. Use exactly these headings, each followed by "
            "at most three short bullets: " + ", ".join(f"{s}:" for s in SECTIONS) + ". Name files, commands and ids "
            "exactly as written. Only what the session shows; write 'none' under a heading with nothing. No preamble.\n\n"
            "SESSION:\n" + text + "\n\nWHERE IT STANDS:\n")


def check_answer(answer: str) -> str:
    """The model's answer, kept only when it is the sections asked for; '' otherwise (an odd answer adds nothing)."""
    a = re.sub(r"<think>.*?</think>", "", str(answer or ""), flags=re.S).strip()
    a = re.sub(r"^```\w*\s*|\s*```$", "", a).strip()
    found = [s for s in SECTIONS if re.search(r"(?im)^\W*" + re.escape(s) + r"\W*:", a)]
    if len(found) < 3:
        return ""
    if len(a) > STATE_CAP:
        a = a[:STATE_CAP].rsplit("\n", 1)[0]
    return a


def due(session: str, size: int, now: float) -> bool:
    with _LOCK:
        last = _LAST.get(session)
    return bool(session) and size > 0 and (last is None or (now - last[0] >= REFRESH_EVERY_S and size != last[1]))


def _ask() -> Tuple[Optional[Callable[[str], str]], str]:
    if _CTX.get("ask") is not None:
        return _CTX["ask"], ""
    import digest_tools
    return digest_tools.local_ranker("auto", num_predict=NUM_PREDICT, timeout=MODEL_TIMEOUT)


def refresh(session: str, transcript_path: str, read_rows: Callable[[str], List[Dict[str, Any]]],
            store: Callable[[str], None], now: Optional[float] = None) -> str:
    """One reading, now (the background thread's body). Returns '' when a state was stored, else why not."""
    now = time.time() if now is None else now
    try:
        size = Path(str(transcript_path or "")).stat().st_size if str(transcript_path or "").strip() else 0
    except OSError:
        size = 0
    if not due(session, size, now):
        return "not due"
    ask, why = _ask()
    if ask is None:
        return why or "no local model"
    with _LOCK:
        _LAST[session] = (now, size)            # claimed before the call: a slow answer is not asked twice
    text = transcript_text(read_rows(transcript_path))
    if len(text) < 200:
        return "too little to read"
    try:
        state = check_answer(ask(build_prompt(text)))
    except Exception as exc:  # noqa: BLE001 - a late or failed model adds nothing
        return f"model: {type(exc).__name__}"
    if not state:
        return "the answer was not the sections asked for"
    store(state)
    return ""


def refresh_later(session: str, transcript_path: str, read_rows: Callable[[str], List[Dict[str, Any]]],
                  store: Callable[[str], None]) -> bool:
    """From the Stop hook: queue one reading when due; never waits on it. True = queued."""
    try:
        size = Path(str(transcript_path or "")).stat().st_size if str(transcript_path or "").strip() else 0
    except OSError:
        return False
    if not due(session, size, time.time()):
        return False
    _RUNNER.submit(refresh, session, transcript_path, read_rows, store)
    return True


def latest_state(conn: sqlite3.Connection, root: str, session: str, now: Optional[float] = None) -> str:
    """The newest `state` note of this session, if fresh enough for PreCompact; ''."""
    if not session:
        return ""
    now = time.time() if now is None else now
    row = conn.execute("SELECT text, at FROM notes WHERE root=? AND kind='state' AND session=? ORDER BY at DESC, id DESC "
                       "LIMIT 1", (root, session)).fetchone()
    return str(row[0]) if row and now - float(row[1] or 0) <= STATE_MAX_AGE_S else ""
