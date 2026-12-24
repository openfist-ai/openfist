"""11cc -- the ledger and the needs-you tray: what OpenFist did, and what it is waiting on.

The owner, 2026-09-27: "Go. Implement the new plan with more 'loved' features... ledger, the tray and brief."
And the standing rule behind it: an alarm nobody reads is not an alarm.

  * the LEDGER is one table every effectful act passes through: host tools that change something
    (a file written, a key pressed, a page clicked, a script run, a machine restarted), every
    delegated workflow's result, every scheduled run. Reads are not in it -- a screenshot is not an
    act. Each row: when, which run, what, on what, did it work, one line of summary. The one door
    is `record_tool`, called from the service's single host-tool chokepoint; typed text is recorded
    by length, never by content; password-shaped fields are scrubbed before they get here.
  * the TRAY holds what needs the owner: every pending-input door (a sign-in, a confirm, a restart,
    a job question) becomes an open item the moment it opens and is resolved the moment it is
    answered; a mail that named two companies, a schedule that failed, a check that could not run
    become items too. Items survive the run that raised them, so a phone that was asleep still sees
    them; each carries the exact phrase (or the live dialog) that resolves it.

Memory-only, stdlib + credential_gate.scrub. No lambdas with parameters, no nested defs.
"""
import hashlib
import json
import re
import sqlite3
import sqlite_conn
import time
from typing import Any, Dict, List, Optional, Tuple

import credential_gate

# Host tools whose success changes something on the machine, in a browser, or on another machine.
EFFECTFUL_TOOLS = {
    "file_create", "file_update", "file_delete", "folder_create", "folder_delete",
    "keyboard_type", "keyboard_hotkey", "mouse_click", "text_insert", "clipboard_write",
    "app_launch", "app_close", "window_focus", "process_kill", "stack_control", "remote_restart", "run_script", "file_move",
    "browser_click", "browser_type", "browser_upload", "browser_select_option", "browser_download", "browser_owner_input",
    "ui_click", "ui_set_value", "editor_new_document", "notification_send", "desktop_workflow", "window_arrange",
    "secret_store", "secret_forget", "cloud_complete",     # 11cx: a key stored or removed; every cloud call, with what left
    "discord_connect", "discord_disconnect", "discord_create_channel",   # 11fm: the community bot connected or removed (answers and posts are filed by community_discord)
    "win_service", "scheduled_task", "firewall_rule", "package", "container", "media", "office_write", "office_edit",   # 11fc (H1-H6; S11: every install)
}
# Typed text is a fact about the owner, not about the act: the ledger keeps its length only.
_TYPED_TEXT_TOOLS = {"keyboard_type", "text_insert", "browser_type", "ui_set_value", "clipboard_write", "browser_owner_input", "office_edit"}
_TARGET_KEYS = ("url", "path", "server", "title", "selector", "name", "app", "command", "action", "script")
TRAY_KINDS = ("sign_in", "confirm", "permission", "remote_restart", "job_questions", "needs_you", "schedule_failed", "check_failed", "note", "fleet_join")
TRAY_EXPIRE_HOURS = 72
# 11gg (10bi UI1): one rule, in one place, for what the "Needs you" badge counts. A kind that asks him something, waits
# on his approval or reports a failure he must act on needs him; a kind that only tells him something (queue-run
# reports, the night's notes, "Task N finished") is an update: listed beside it, never in the count. A test fails on
# any kind tray_open is called with that is not in one of the two.
TRAY_NEEDS_YOU_KINDS = ("sign_in", "confirm", "permission", "remote_restart", "job_questions", "needs_you", "schedule_failed", "check_failed", "fleet_join")
TRAY_UPDATE_KINDS = ("note",)
TRAY_GROUPS = {"needs_you": TRAY_NEEDS_YOU_KINDS, "updates": TRAY_UPDATE_KINDS}


def tray_group(kind: Any) -> str:
    """'updates' for a kind that only informs, 'needs_you' for every other (an unknown kind is never hidden)."""
    return "updates" if str(kind or "") in TRAY_UPDATE_KINDS else "needs_you"

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, run_id TEXT, source TEXT,
       action TEXT, target TEXT, ok INTEGER, summary TEXT, detail_json TEXT)""",
    "CREATE INDEX IF NOT EXISTS ledger_at ON ledger(at)",
    """CREATE TABLE IF NOT EXISTS tray (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, run_id TEXT, kind TEXT, title TEXT,
       detail TEXT, say TEXT, state TEXT, answer TEXT, answered_at TEXT, source TEXT)""",
    "CREATE INDEX IF NOT EXISTS tray_state ON tray(state)",
]


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _iso_hours_ago(hours: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours * 3600.0))


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=10)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    _chain_migrate(conn, str(db_path))
    conn.commit()
    return conn


# ------------------------------------------------------------------------- S12: a record that can't be edited quietly
# Wishlist S12 (11fd): each ledger row carries the hash of the row before it, so changing, removing or reordering a
# row anywhere breaks every hash after it, and `verify_chain` says where. Rows written before the chain existed are
# chained once, in order, the first time a new build opens the db (they were the record as it stood).
GENESIS = "0" * 64
_CHAINED: set = set()


def _row_hash(prev: str, row: Any) -> str:
    at, run_id, source, action, target, ok, summary, detail = row
    body = json.dumps([prev, at, run_id, source, action, target, int(ok or 0), summary, detail], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _chain_migrate(conn: sqlite3.Connection, key: str) -> None:
    if key in _CHAINED:
        return
    cols = {r[1] for r in conn.execute("PRAGMA table_info(ledger)")}
    if "row_hash" not in cols:
        conn.execute("ALTER TABLE ledger ADD COLUMN prev_hash TEXT")
        conn.execute("ALTER TABLE ledger ADD COLUMN row_hash TEXT")
    todo = conn.execute("SELECT id FROM ledger WHERE row_hash IS NULL ORDER BY id LIMIT 1").fetchone()
    if todo:
        last = conn.execute("SELECT row_hash FROM ledger WHERE id < ? AND row_hash IS NOT NULL ORDER BY id DESC LIMIT 1", (todo[0],)).fetchone()
        prev = last[0] if last else GENESIS
        for rid, *row in conn.execute("SELECT id, at, run_id, source, action, target, ok, summary, detail_json FROM ledger "
                                      "WHERE id >= ? ORDER BY id", (todo[0],)).fetchall():
            h = _row_hash(prev, row)
            conn.execute("UPDATE ledger SET prev_hash=?, row_hash=? WHERE id=?", (prev, h, rid))
            prev = h
    _CHAINED.add(key)


def verify_chain(db_path: Any) -> Dict[str, Any]:
    """{"ok", "rows", "broken_at", "reason"}: every row's hash recomputed from the row and the one before it."""
    try:
        with _conn(db_path) as conn:
            rows = conn.execute("SELECT id, prev_hash, row_hash, at, run_id, source, action, target, ok, summary, detail_json FROM ledger ORDER BY id").fetchall()
    except (sqlite3.Error, OSError) as exc:
        return {"ok": False, "rows": 0, "broken_at": None, "reason": f"could not read the ledger: {exc}"}
    prev = GENESIS
    for rid, prev_hash, row_hash, *row in rows:
        if prev_hash != prev:
            return {"ok": False, "rows": len(rows), "broken_at": rid, "reason": "the row before it was changed, removed or moved"}
        if _row_hash(prev, row) != row_hash:
            return {"ok": False, "rows": len(rows), "broken_at": rid, "reason": "this row was changed after it was written"}
        prev = row_hash
    return {"ok": True, "rows": len(rows), "broken_at": None, "reason": "", "head": prev}


# ------------------------------------------------------------------------- the ledger
def record(db_path: Any, *, source: str, action: str, target: str = "", ok: bool = True, summary: str = "",
           run_id: str = "", detail: Optional[Dict[str, Any]] = None) -> int:
    """One row. Never raises: the ledger must not be able to break the act it records."""
    try:
        with _conn(db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")                       # S12: one writer at a time, so two rows never chain to the same parent
            last = conn.execute("SELECT row_hash FROM ledger ORDER BY id DESC LIMIT 1").fetchone()
            prev = (last[0] if last and last[0] else GENESIS)
            row = (_now(), str(run_id or ""), str(source or "")[:40], str(action or "")[:80], str(target or "")[:200],
                   1 if ok else 0, str(summary or "")[:400], json.dumps(credential_gate.scrub(detail or {}), default=str)[:2000])
            cur = conn.execute("INSERT INTO ledger(at, run_id, source, action, target, ok, summary, detail_json, prev_hash, row_hash) "
                               "VALUES(?,?,?,?,?,?,?,?,?,?)", row + (prev, _row_hash(prev, row)))
            return int(cur.lastrowid)
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return 0


def tool_target(tool: str, args: Dict[str, Any]) -> str:
    """What the act was on, in one short string, without the owner's typed text."""
    args = args if isinstance(args, dict) else {}
    if tool == "cloud_complete":
        return f"{args.get('provider') or '?'}/{args.get('model') or '?'}"
    if tool in _TYPED_TEXT_TOOLS:
        text = str(args.get("text") or args.get("value") or "")
        where = str(args.get("selector") or args.get("title") or "")
        return (f"{len(text)} chars" + (f" into {where[:60]}" if where else "")).strip()
    for key in _TARGET_KEYS:
        val = args.get(key)
        if val:
            return str(val)[:200]
    return ""


def secret_values(args: Dict[str, Any]) -> List[str]:
    """The VALUES of password-shaped fields, so free text (an error echoing them) can be redacted too."""
    out: List[str] = []
    for k, v in (args or {}).items():
        if str(k).strip().lower() in credential_gate._SECRET_KEYS and isinstance(v, str) and len(v) >= 3:
            out.append(v)
    return out


def redact(text: str, secrets: List[str]) -> str:
    for sec in secrets:
        text = text.replace(sec, credential_gate.SECRET_PLACEHOLDER)
    return text


def record_tool(db_path: Any, tool: str, args: Dict[str, Any], result: Any, run_id: str = "", machine: str = "") -> int:
    """The one door for host tools: called from the service's single tool chokepoint after every call;
    records only the effectful ones. Args are scrubbed of password-shaped fields before storage, and their
    VALUES are redacted from any error text a lower layer echoed (a runner reply once carried one)."""
    name = str(tool or "").strip().lower()
    if name not in EFFECTFUL_TOOLS:
        return 0
    secrets = secret_values(args if isinstance(args, dict) else {})
    res = result if isinstance(result, dict) else {}
    inner = res.get("result") if isinstance(res.get("result"), dict) else res
    ok = bool(inner.get("ok", res.get("ok", True))) if isinstance(inner, dict) else bool(res.get("ok", True))
    err = ""
    if isinstance(inner, dict):
        err = str(inner.get("error") or inner.get("detail") or "")
    summary = ("ok" if ok else ("failed: " + redact(err, secrets)[:200] if err else "failed"))
    # 11ce: the postcondition judged at the chokepoint (reliability.attach). A contradiction files as a failure.
    pc = res.get("postcondition") if isinstance(res.get("postcondition"), dict) else {}
    if pc:
        pc = dict(pc, reason=redact(str(pc.get("reason") or ""), secrets)[:220])
    outcome = str(pc.get("outcome") or "")
    if ok and outcome == "contradicted":
        ok, summary = False, "contradicted: " + redact(str(pc.get("reason") or ""), secrets)[:220]
    elif ok and outcome:
        summary = f"ok, {outcome}: " + redact(str(pc.get("reason") or ""), secrets)[:220]
    safe_args = credential_gate.scrub(dict(args or {}))
    safe_args.pop("_owner_request", None)      # 11cg: the goal text rides on every call; the run record already has it
    for k in list(safe_args):
        if k in ("text", "value", "rows", "cells", "slides", "find", "replace_with") and name in _TYPED_TEXT_TOOLS:
            safe_args[k] = f"<{len(str(safe_args[k]))} chars>"
    if name == "cloud_complete":   # 11cx: the ledger says how much left and came back, never the prompt itself
        msgs = args.get("messages") if isinstance(args, dict) and isinstance(args.get("messages"), list) else []
        safe_args["messages"] = f"<{sum(len(str((m or {}).get('content') or '')) for m in msgs if isinstance(m, dict))} chars in {len(msgs)} messages>"
        if ok and isinstance(inner, dict):
            node = inner
            for _ in range(2):   # 10ba (run 652): the runner wraps the host's reply, which wraps the tool's -- the counts are in the tool's
                if "bytes_out" in node or not isinstance(node.get("result"), dict):
                    break
                node = node["result"]
            summary += f", {int(node.get('bytes_out') or 0):,} B out, {int(node.get('bytes_in') or 0):,} B in"
    target = tool_target(name, args if isinstance(args, dict) else {})
    detail: Dict[str, Any] = {"args": safe_args}
    if pc:
        detail["postcondition"] = pc
    if machine:   # 11da: an act on a fleet member says so, in the target and in the detail
        target = f"{machine}: {target}"
        detail["machine"] = str(machine)
    return record(db_path, source="tool", action=name, target=target, ok=ok, summary=summary, run_id=run_id, detail=detail)


def recent(db_path: Any, hours: float = 24.0, limit: int = 300, source: str = "") -> List[Dict[str, Any]]:
    cols = ("id", "at", "run_id", "source", "action", "target", "ok", "summary")
    q = f"SELECT {', '.join(cols)} FROM ledger WHERE at >= ?" + (" AND source=?" if source else "") + " ORDER BY id DESC LIMIT ?"
    params = [_iso_hours_ago(hours)] + ([source] if source else []) + [int(limit)]
    try:
        with _conn(db_path) as conn:
            rows = conn.execute(q, params).fetchall()
    except sqlite3.Error:
        return []
    return [dict(zip(cols, r)) for r in rows]


def details(db_path: Any, run_id: str, action: str, limit: int = 50) -> List[Dict[str, Any]]:
    """The detail of one run's rows for one action, oldest first (11fk.1: what a task's own earlier use_tool runs made)."""
    try:
        with _conn(db_path) as conn:
            rows = conn.execute("SELECT detail_json FROM ledger WHERE run_id=? AND action=? ORDER BY id DESC LIMIT ?",
                                (str(run_id), str(action), int(limit))).fetchall()
    except sqlite3.Error:
        return []
    out = []
    for (raw,) in reversed(rows):
        try:
            out.append(json.loads(raw or "{}"))
        except ValueError:
            continue
    return out


def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Counts the brief can read: acts by action, failures, sources."""
    by_action: Dict[str, int] = {}
    failures: List[Dict[str, Any]] = []
    by_source: Dict[str, int] = {}
    verification = {"verified": 0, "unverified": 0, "contradicted": 0}
    for r in rows:
        by_action[r["action"]] = by_action.get(r["action"], 0) + 1
        by_source[r["source"]] = by_source.get(r["source"], 0) + 1
        if not r["ok"]:
            failures.append(r)
        s = str(r.get("summary") or "")
        for key in verification:                       # 11ce: "ok, verified: ..." / "ok, unverified: ..." / "contradicted: ..."
            if s.startswith(("ok, " + key) if key != "contradicted" else key):
                verification[key] += 1
    return {"total": len(rows), "by_action": by_action, "by_source": by_source, "failures": failures, "verification": verification}


def _when(iso: str) -> str:
    return str(iso or "")[11:16] + " UTC" if len(str(iso or "")) >= 16 else str(iso or "")


def render_recent(rows: List[Dict[str, Any]], hours: float) -> str:
    if not rows:
        return f"Nothing effectful in the last {int(hours)} hour(s): no files changed, nothing typed or clicked, no scripts run, no schedules fired."
    s = summarize(rows)
    top = sorted(s["by_action"].items(), key=_count_key, reverse=True)[:8]
    lines = [f"{s['total']} act(s) in the last {int(hours)} hour(s)" + (f", {len(s['failures'])} failed" if s["failures"] else "") + ": "
             + "; ".join(f"{a} ×{n}" for a, n in top) + "."]
    for r in rows[:15]:
        mark = "✓" if r["ok"] else "✗"
        lines.append(f"{_when(r['at'])} {mark} {r['action']}" + (f" — {r['target']}" if r["target"] else "") +
                     (f" ({r['summary']})" if r["summary"] and r["summary"] != "ok" else ""))
    if len(rows) > 15:
        lines.append(f"… and {len(rows) - 15} more.")
    return "\n".join(lines)


def _count_key(item: Any) -> int:
    return int(item[1])


# ------------------------------------------------------------------------- the tray
def tray_open(db_path: Any, kind: str, title: str, *, detail: str = "", say: str = "", run_id: str = "", source: str = "") -> int:
    """Open an item; a second open for the same run and kind updates the first (one door, one item)."""
    kind = str(kind or "note")
    if kind not in TRAY_KINDS:
        kind = "note"
    try:
        with _conn(db_path) as conn:
            if run_id:
                row = conn.execute("SELECT id FROM tray WHERE run_id=? AND kind=? AND state='open'", (str(run_id), kind)).fetchone()
                if row:
                    conn.execute("UPDATE tray SET title=?, detail=?, say=?, at=? WHERE id=?",
                                 (str(title)[:200], str(detail)[:1000], str(say)[:200], _now(), row[0]))
                    return int(row[0])
            cur = conn.execute("INSERT INTO tray(at, run_id, kind, title, detail, say, state, source) VALUES(?,?,?,?,?,?,'open',?)",
                               (_now(), str(run_id or ""), kind, str(title)[:200], str(detail)[:1000], str(say)[:200], str(source or "")[:40]))
            return int(cur.lastrowid)
    except (sqlite3.Error, OSError):
        return 0


def tray_resolve(db_path: Any, *, run_id: str = "", tray_id: int = 0, answer: str = "answered") -> int:
    """Close open items for a run (the door was answered or the run ended) or one item by id."""
    try:
        with _conn(db_path) as conn:
            if tray_id:
                cur = conn.execute("UPDATE tray SET state='answered', answer=?, answered_at=? WHERE id=? AND state='open'",
                                   (str(answer)[:80], _now(), int(tray_id)))
            elif run_id:
                cur = conn.execute("UPDATE tray SET state='answered', answer=?, answered_at=? WHERE run_id=? AND state='open'",
                                   (str(answer)[:80], _now(), str(run_id)))
            else:
                return 0
            return int(cur.rowcount)
    except (sqlite3.Error, OSError):
        return 0


def tray_resolve_source(db_path: Any, source: str, answer: str = "done") -> int:
    """Close every open item a module raised (a janitor plan once the tidy ran, whoever ran it)."""
    try:
        with _conn(db_path) as conn:
            cur = conn.execute("UPDATE tray SET state='answered', answer=?, answered_at=? WHERE source=? AND state='open'",
                               (str(answer)[:80], _now(), str(source)))
            return int(cur.rowcount)
    except (sqlite3.Error, OSError):
        return 0


def tray_dismiss(db_path: Any, tray_id: int = 0, group: str = "") -> int:
    """The owner set it aside (one item, all of one group -- "needs_you" or "updates" -- or all)."""
    try:
        with _conn(db_path) as conn:
            if tray_id:
                cur = conn.execute("UPDATE tray SET state='dismissed', answered_at=? WHERE id=? AND state='open'", (_now(), int(tray_id)))
            elif group in TRAY_GROUPS:
                cur = conn.execute("UPDATE tray SET state='dismissed', answered_at=? WHERE state='open' AND "
                                   + ("kind IN" if group == "updates" else "kind NOT IN") + " (" + ",".join("?" * len(TRAY_UPDATE_KINDS)) + ")",
                                   (_now(), *TRAY_UPDATE_KINDS))
            else:
                cur = conn.execute("UPDATE tray SET state='dismissed', answered_at=? WHERE state='open'", (_now(),))
            return int(cur.rowcount)
    except (sqlite3.Error, OSError):
        return 0


def tray_expire(db_path: Any, hours: float = TRAY_EXPIRE_HOURS) -> int:
    try:
        with _conn(db_path) as conn:
            cur = conn.execute("UPDATE tray SET state='expired', answered_at=? WHERE state='open' AND at < ?", (_now(), _iso_hours_ago(hours)))
            return int(cur.rowcount)
    except (sqlite3.Error, OSError):
        return 0


def tray_items(db_path: Any, state: str = "open", limit: int = 50, group: str = "") -> List[Dict[str, Any]]:
    """Items newest first; `group` ("needs_you" or "updates", tray_group's rule) keeps one side only."""
    cols = ("id", "at", "run_id", "kind", "title", "detail", "say", "state", "answer", "answered_at", "source")
    where, args = "state=?", [state]
    if group in TRAY_GROUPS:
        where += (" AND kind IN" if group == "updates" else " AND kind NOT IN") + " (" + ",".join("?" * len(TRAY_UPDATE_KINDS)) + ")"
        args += list(TRAY_UPDATE_KINDS)
    try:
        with _conn(db_path) as conn:
            rows = conn.execute(f"SELECT {', '.join(cols)} FROM tray WHERE {where} ORDER BY id DESC LIMIT ?", (*args, int(limit))).fetchall()
    except sqlite3.Error:
        return []
    return [dict(zip(cols, r)) for r in rows]


def _tray_split(items: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    return ([it for it in items if tray_group(it.get("kind")) == "needs_you"],
            [it for it in items if tray_group(it.get("kind")) == "updates"])


def tray_number_to_id(db_path: Any, number: int) -> int:
    """"dismiss 2" names the second item as render_tray numbered it (needs-you first, then updates), not a row id."""
    needs, updates = _tray_split(tray_items(db_path))
    listed = needs + updates
    return int(listed[number - 1]["id"]) if 1 <= int(number) <= len(listed) else 0


def render_tray(items: List[Dict[str, Any]], live_runs: Optional[set] = None) -> str:
    """What needs him, numbered; updates after it under their own heading, never counted as needing him (11gg)."""
    if not items:
        return "Nothing needs you right now."
    live_runs = live_runs or set()
    needs, updates = _tray_split(items)
    lines = [f"{len(needs)} thing(s) need you:" if needs else "Nothing needs you right now."]
    if updates and not needs:
        lines.append(f"Updates ({len(updates)}), nothing to do:")
    for i, it in enumerate(needs + updates, 1):
        if needs and updates and i == len(needs) + 1:
            lines.append(f"Updates ({len(updates)}), nothing to do:")
        live = it["run_id"] and it["run_id"] in live_runs
        how = ("the dialog is open in the app" if live else (f"say \"{it['say']}\"" if it.get("say") else "")) or ""
        lines.append(f"{i}. [{it['kind'].replace('_', ' ')}] {it['title']}" + (f" — {it['detail'][:160]}" if it.get("detail") else "") +
                     (f" ({how})" if how else "") + f"  · {_when(it['at'])}")
    lines.append("Say \"clear the tray\" to set them all aside, or \"dismiss 2\" for one.")
    return "\n".join(lines)


# ------------------------------------------------------------------------- recognising the request
_LEDGER_RE = re.compile(r"\b(show (me )?(the |your )?(ledger|activity log|action log)|what have you (done|changed)( today| tonight| overnight| recently)?|"
                        r"list (your|the) (actions|acts)|what did you (do|change) (today|tonight|overnight|recently|in the last \d+ hours?))\b", re.I)
# the bare word: a request for it, not a file called ledger.txt and not "write a poem about the ledger" (10bg CAP4 N3b)
_LEDGER_WORD_RE = re.compile(r"(?<![\w\\/.-])ledger\b(?![\\/-]|\.\w)", re.I)
_MAKES_RE = re.compile(r"\b(?:write|type|paste|insert|put|add|append|create|make|draft|compose|save|open|launch|rename|copy|move|delete|remind)\b", re.I)
_TRAY_RE = re.compile(r"\b(what needs me|anything (waiting|pending) (on|for) me|what are you waiting (on|for)|what('s| is) (in the |on the )?(tray|waiting)|"
                      r"needs[- ]you|pending (questions|items)|show (me )?the tray)\b", re.I)
_DISMISS_RE = re.compile(r"\b(clear|dismiss|empty) (the )?tray\b|\bdismiss (item |#)?(\d+)\b", re.I)
_HOURS_RE = re.compile(r"last (\d{1,3}) hours?", re.I)
_VERIFY_RE = re.compile(r"\b(?:check|verify|audit)\s+(?:the\s+|your\s+|my\s+)?(?:ledger|activity log|action log|record)\b|"
                        r"\bhas\s+(?:the|your)\s+(?:ledger|record)\s+been\s+(?:changed|tampered|edited)\b|\bis\s+the\s+ledger\s+(?:intact|ok)\b", re.I)


def parse_ledger_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 160:
        return None
    if _VERIFY_RE.search(text):                               # S12 (11fd)
        return {"action": "verify"}
    m = _DISMISS_RE.search(text)
    if m:
        return {"action": "dismiss", "id": int(m.group(4)) if m.group(4) else 0}
    if _TRAY_RE.search(text):
        return {"action": "tray"}
    if _LEDGER_RE.search(text) or (_LEDGER_WORD_RE.search(text) and not _MAKES_RE.search(text)):
        h = _HOURS_RE.search(text)
        hours = int(h.group(1)) if h else (24 if re.search(r"today|tonight|overnight|recently", text, re.I) else 24)
        return {"action": "ledger", "hours": max(1, min(hours, 24 * 14))}
    return None


def compile_ledger(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_ledger_request(goal)
    if not parsed:
        return None
    return {"workflow": "owner.ledger", "evidence": "captured", "terminal": True, "inputs": parsed,
            "steps": [{"tool": "__ledger__", "args": parsed}]}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    if not db:
        return {"key": "ledger", "ok": False, "result": {}, "public": {}, "summary": "No memory database is configured."}
    what = args.get("action")
    if what == "dismiss":
        number = int(args.get("id") or 0)
        tid = tray_number_to_id(db, number) if number else 0
        n = tray_dismiss(db, tid) if (tid or not number) else 0
        msg = (f"Set aside {n} item(s)." if n else (f"There is no item {number} in the tray." if number else "Nothing was open to dismiss."))
        return {"key": "ledger", "ok": True, "result": {"dismissed": n}, "public": {"dismissed": n}, "summary": msg}
    if what == "verify":
        v = verify_chain(db)
        msg = (f"The ledger is intact: all {v['rows']} rows chain to the one before them, so none was changed, removed or moved."
               if v["ok"] else f"The ledger has been changed: row {v['broken_at']} does not match ({v['reason']}). Everything from there on "
               "can't be trusted as written.")
        return {"key": "ledger", "ok": True, "result": v, "public": {k: v.get(k) for k in ("ok", "rows", "broken_at")}, "summary": msg}
    if what == "tray":
        tray_expire(db)
        items = tray_items(db)
        live = getattr(ports, "live_runs", None)
        live_set = set(live()) if callable(live) else set()
        needs, updates = _tray_split(items)
        public = {"open": len(needs), "updates": len(updates)}
        return {"key": "ledger", "ok": True, "result": public, "public": public, "summary": render_tray(items, live_set)}
    hours = float(args.get("hours") or 24)
    rows = recent(db, hours)
    public = {"acts": len(rows), "hours": hours}
    return {"key": "ledger", "ok": True, "result": public, "public": public, "summary": render_recent(rows, hours)}


# ------------------------------------------------------------------------- the tray on the wire
# Module-level handlers (no nested defs) registered on the service's FastAPI app by register_routes; the
# app's auth middleware covers /api/* like every other route. `_DB_FN` is set once at registration.
_DB_FN: Any = None
_LIVE_FN: Any = None


async def api_tray_get() -> Dict[str, Any]:
    """`open` and `count` are what needs him (the badge); `updates` are the notes beside it, never counted (11gg)."""
    db = _DB_FN() if callable(_DB_FN) else ""
    tray_expire(db)
    needs, updates = _tray_split(tray_items(db, limit=100))
    live = set(_LIVE_FN()) if callable(_LIVE_FN) else set()
    for it in needs + updates:
        it["live"] = bool(it.get("run_id") and it["run_id"] in live)
    return {"open": needs, "count": len(needs), "updates": updates, "updates_count": len(updates), "generated_at": _now()}


async def api_tray_dismiss(item_id: int, group: str = "") -> Dict[str, Any]:
    """One item by id; id 0 with ?group=needs_you or ?group=updates clears that list; id 0 alone clears all."""
    db = _DB_FN() if callable(_DB_FN) else ""
    n = tray_dismiss(db, int(item_id), group=str(group or ""))
    return {"ok": n > 0, "dismissed": n}


async def api_ledger_get(hours: float = 24.0) -> Dict[str, Any]:
    db = _DB_FN() if callable(_DB_FN) else ""
    rows = recent(db, max(1.0, min(float(hours), 24.0 * 14)))
    return {"acts": rows, "summary": summarize(rows), "generated_at": _now()}


def register_routes(app: Any, db_fn: Any, live_fn: Any = None) -> None:
    """One call from the service: GET /api/tray, POST /api/tray/{item_id}/dismiss, GET /api/ledger."""
    global _DB_FN, _LIVE_FN
    _DB_FN, _LIVE_FN = db_fn, live_fn
    app.add_api_route("/api/tray", api_tray_get, methods=["GET"])
    app.add_api_route("/api/tray/{item_id}/dismiss", api_tray_dismiss, methods=["POST"])
    app.add_api_route("/api/ledger", api_ledger_get, methods=["GET"])
