"""11cd -- the janitor: tidy Downloads (or Desktop) with the plan shown first, one approval, and an undo.

The owner, 2026-09-28: "go" on roadmap item 2. The most "PC automation" thing in the plan, and every piece of
it is on the box. Rules the module is built around:

  * PLAN FIRST. A scan of the folder becomes a plan -- each file, where it would go, why -- rendered
    for the owner before anything moves. Nothing moves without the confirm door (attended) or without
    him saying "tidy downloads" after a plan was left in his tray (a trigger or a schedule found new
    files while he was away).
  * NEVER DELETE, NEVER OVERWRITE, NEVER LEAVE THE FOLDER. Every move is `file_move` on the host, which
    refuses a destination that exists and a destination outside the source's own folder. Files still
    downloading (.crdownload/.part/.tmp, or modified in the last two minutes) are left alone; so are
    folders, hidden files, and anything already inside a category folder.
  * UNDO. Every move is journaled with its batch; "undo the last tidy" moves each file back, newest
    batch first, and reports anything that could not go back (the owner moved it since).
  * RULES ARE THE OWNER'S. The default extension -> category table ships here; "put .stl files in 3D
    Prints" changes it and is remembered.

Never a deletion tool; never `run_script`. Reads and moves happen through the host tools only.
"""
import calendar
import json
import re
import sqlite3
import sqlite_conn
import time
from typing import Any, Dict, List, Optional, Tuple

import job_apply
import ledger

JANITOR_TOOLS = {"folder_scan", "file_move"}
SETTLE_SECONDS = 120            # a file modified more recently than this may still be downloading
IN_FLIGHT_SUFFIXES = (".crdownload", ".part", ".tmp", ".partial", ".download", ".opdownload")
FOLDERS = ("downloads", "desktop")
DEFAULT_RULES: Dict[str, str] = {
    "exe": "Installers", "msi": "Installers", "msix": "Installers", "appx": "Installers", "dmg": "Installers", "pkg": "Installers", "deb": "Installers", "rpm": "Installers",
    "zip": "Archives", "7z": "Archives", "rar": "Archives", "gz": "Archives", "tgz": "Archives", "tar": "Archives", "bz2": "Archives", "xz": "Archives", "iso": "Archives",
    "pdf": "Documents", "doc": "Documents", "docx": "Documents", "xls": "Documents", "xlsx": "Documents", "ppt": "Documents", "pptx": "Documents",
    "txt": "Documents", "md": "Documents", "rtf": "Documents", "odt": "Documents", "csv": "Documents", "epub": "Documents",
    "jpg": "Images", "jpeg": "Images", "png": "Images", "gif": "Images", "webp": "Images", "heic": "Images", "svg": "Images", "bmp": "Images", "tif": "Images", "tiff": "Images",
    "mp4": "Videos", "mkv": "Videos", "mov": "Videos", "avi": "Videos", "webm": "Videos",
    "mp3": "Audio", "wav": "Audio", "flac": "Audio", "m4a": "Audio", "ogg": "Audio",
    "py": "Code", "js": "Code", "ts": "Code", "json": "Code", "ps1": "Code", "sh": "Code", "sql": "Code", "yaml": "Code", "yml": "Code", "xml": "Code",
    "ttf": "Fonts", "otf": "Fonts", "woff": "Fonts", "woff2": "Fonts",
    "stl": "3D", "obj": "3D", "3mf": "3D", "gcode": "3D",
}
CATEGORY_NAMES = sorted(set(DEFAULT_RULES.values()) | {"Other"})
CONFIRM_SECONDS = 600

_SCHEMA = [
    "CREATE TABLE IF NOT EXISTS janitor_rules (ext TEXT PRIMARY KEY, category TEXT)",
    """CREATE TABLE IF NOT EXISTS janitor_moves (id INTEGER PRIMARY KEY AUTOINCREMENT, batch TEXT, folder TEXT, src TEXT, dst TEXT,
       at TEXT, undone INTEGER DEFAULT 0, undone_at TEXT)""",
    "CREATE INDEX IF NOT EXISTS janitor_moves_batch ON janitor_moves(batch)",
]


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=10)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    conn.commit()
    return conn


# ------------------------------------------------------------------------- rules
def rules(db_path: Any) -> Dict[str, str]:
    out = dict(DEFAULT_RULES)
    try:
        with _conn(db_path) as conn:
            for ext, cat in conn.execute("SELECT ext, category FROM janitor_rules"):
                out[str(ext).lower().lstrip(".")] = str(cat)
    except sqlite3.Error:
        pass
    return out


def set_rule(db_path: Any, ext: str, category: str) -> Dict[str, str]:
    ext = str(ext or "").lower().lstrip(".").strip()
    category = re.sub(r"[^A-Za-z0-9 _.-]", "", str(category or "")).strip()[:40] or "Other"
    with _conn(db_path) as conn:
        conn.execute("INSERT INTO janitor_rules(ext, category) VALUES(?,?) ON CONFLICT(ext) DO UPDATE SET category=excluded.category", (ext, category))
    return {"ext": ext, "category": category}


def category_for(name: str, ext: str, table: Dict[str, str]) -> str:
    return table.get(str(ext or "").lower().lstrip("."), "Other")


# ------------------------------------------------------------------------- the plan
def _age_seconds(mtime_iso: str) -> float:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})", str(mtime_iso or ""))
    if not m:
        return 10**9
    then = calendar.timegm(tuple(int(g) for g in m.groups()) + (0, 0, 0))
    return max(0.0, time.time() - then)


def _join(folder: str, *parts: str) -> str:
    sep = "\\" if "\\" in folder or re.match(r"^[A-Za-z]:", folder) else "/"
    return folder.rstrip("\\/") + sep + sep.join(parts)


def plan(folder: str, entries: List[Dict[str, Any]], table: Dict[str, str], *, now_settle: float = SETTLE_SECONDS) -> Dict[str, Any]:
    """Which files go where. Skips folders, hidden and in-flight files, files younger than the settle time, and
    anything whose category folder would be itself. Name collisions get ' (2)' -- a move never overwrites."""
    moves: List[Dict[str, Any]] = []
    skipped: Dict[str, int] = {}
    existing_names = {str(e.get("name") or "").lower() for e in entries}
    taken: Dict[str, set] = {}
    for e in entries:
        name = str(e.get("name") or "")
        if not name or e.get("is_dir"):
            skipped["folders"] = skipped.get("folders", 0) + (1 if e.get("is_dir") else 0)
            continue
        low = name.lower()
        if low.startswith(".") or low in ("desktop.ini", "thumbs.db"):
            skipped["hidden/system"] = skipped.get("hidden/system", 0) + 1
            continue
        if low.endswith(IN_FLIGHT_SUFFIXES):
            skipped["still downloading"] = skipped.get("still downloading", 0) + 1
            continue
        if _age_seconds(str(e.get("mtime") or "")) < now_settle:
            skipped["too new (may still be writing)"] = skipped.get("too new (may still be writing)", 0) + 1
            continue
        cat = category_for(name, str(e.get("ext") or ""), table)
        dest_name = name
        used = taken.setdefault(cat, set())
        stem, dot, ext = name.rpartition(".")
        base = stem if dot else name
        n = 2
        while dest_name.lower() in used:
            dest_name = f"{base} ({n})" + (f".{ext}" if dot else "")
            n += 1
        used.add(dest_name.lower())
        moves.append({"name": name, "src": str(e.get("path") or _join(folder, name)), "dst": _join(folder, cat, dest_name),
                      "category": cat, "size": int(e.get("size") or 0), "reason": f".{e.get('ext')} → {cat}" if e.get("ext") else f"no extension → {cat}"})
    by_cat: Dict[str, int] = {}
    for m in moves:
        by_cat[m["category"]] = by_cat.get(m["category"], 0) + 1
    return {"folder": folder, "moves": moves, "by_category": by_cat, "skipped": skipped, "existing_category_folders":
            sorted(c for c in CATEGORY_NAMES if c.lower() in existing_names)}


def render_plan(p: Dict[str, Any], folder_label: str) -> str:
    if not p["moves"]:
        why = "; ".join(f"{k} {v}" for k, v in p["skipped"].items())
        return f"Nothing to tidy in {folder_label}" + (f" ({why} left alone)" if why else "") + "."
    cats = ", ".join(f"{c} ({n})" for c, n in sorted(p["by_category"].items(), key=_neg_count))
    lines = [f"Tidy {folder_label}: {len(p['moves'])} file(s) → {cats}. Nothing is deleted or renamed except to avoid a clash; every move can be undone (\"undo the last tidy\")."]
    for m in p["moves"][:12]:
        lines.append(f"- {m['name']} → {m['category']}/")
    if len(p["moves"]) > 12:
        lines.append(f"- … and {len(p['moves']) - 12} more")
    if p["skipped"]:
        lines.append("Left alone: " + "; ".join(f"{k} {v}" for k, v in p["skipped"].items()) + ".")
    return "\n".join(lines)


def _neg_count(item: Any) -> Tuple[int, str]:
    return (-int(item[1]), str(item[0]))


# ------------------------------------------------------------------------- doing it, and undoing it
async def _call(ports: Any, tool: str, args: Dict[str, Any], timeout: int = 60) -> Dict[str, Any]:
    raw = await ports.execute_tool(tool=tool, args=args, timeout_seconds=timeout)
    inner = ports.unwrap(raw) if getattr(ports, "unwrap", None) else raw
    inner = inner if isinstance(inner, dict) else {}
    ok = bool(inner.get("ok", (raw or {}).get("ok", False))) if inner else bool((raw or {}).get("ok", False))
    return {**inner, "ok": ok, "error": str(inner.get("error") or inner.get("detail") or (raw or {}).get("error") or "")}


async def scan(ports: Any, folder: str) -> Dict[str, Any]:
    return await _call(ports, "folder_scan", {"folder": folder}, 60)


async def execute(ports: Any, db_path: Any, p: Dict[str, Any]) -> Dict[str, Any]:
    """Every move through file_move, journaled as one batch. A failure is reported and the rest continue."""
    batch = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    done, failed = [], []
    for m in p["moves"]:
        r = await _call(ports, "file_move", {"src": m["src"], "dst": m["dst"]}, 60)
        if r["ok"]:
            done.append(m)
            with _conn(db_path) as conn:
                conn.execute("INSERT INTO janitor_moves(batch, folder, src, dst, at) VALUES(?,?,?,?,?)", (batch, p["folder"], m["src"], m["dst"], _now()))
        else:
            failed.append({**m, "error": r["error"][:160]})
    ledger.record(db_path, source="janitor", action="files.tidy", target=p["folder"], ok=not failed,
                  summary=f"moved {len(done)} file(s)" + (f", {len(failed)} failed" if failed else "") + f" (batch {batch})",
                  detail={"batch": batch, "by_category": p["by_category"], "failed": [f["name"] for f in failed]})
    return {"batch": batch, "moved": done, "failed": failed}


def batches(db_path: Any, folder: str = "", limit: int = 5) -> List[Dict[str, Any]]:
    try:
        with _conn(db_path) as conn:
            rows = conn.execute("SELECT batch, folder, COUNT(*), SUM(undone), MIN(at) FROM janitor_moves" +
                                (" WHERE folder=?" if folder else "") + " GROUP BY batch, folder ORDER BY MIN(at) DESC LIMIT ?",
                                ((folder, int(limit)) if folder else (int(limit),))).fetchall()
    except sqlite3.Error:
        return []
    return [{"batch": r[0], "folder": r[1], "moves": int(r[2]), "undone": int(r[3] or 0), "at": r[4]} for r in rows]


async def undo(ports: Any, db_path: Any, batch: str = "") -> Dict[str, Any]:
    """Move every file of the batch back (newest batch when none named). A file that is no longer where the tidy
    put it, or whose original name is taken again, is reported, not forced."""
    if not batch:
        pending = [b for b in batches(db_path, limit=20) if b["undone"] < b["moves"]]
        if not pending:
            return {"ok": False, "message": "There is no tidy to undo."}
        batch = pending[0]["batch"]
    with _conn(db_path) as conn:
        rows = conn.execute("SELECT id, src, dst FROM janitor_moves WHERE batch=? AND undone=0 ORDER BY id DESC", (batch,)).fetchall()
    restored, failed = 0, []
    for mid, src, dst in rows:
        r = await _call(ports, "file_move", {"src": dst, "dst": src}, 60)
        if r["ok"]:
            restored += 1
            with _conn(db_path) as conn:
                conn.execute("UPDATE janitor_moves SET undone=1, undone_at=? WHERE id=?", (_now(), mid))
        else:
            failed.append(f"{dst.replace(chr(92), '/').rsplit('/', 1)[-1]}: {r['error'][:100]}")
    ledger.record(db_path, source="janitor", action="files.undo_tidy", target=batch, ok=not failed,
                  summary=f"put back {restored} file(s)" + (f", {len(failed)} could not" if failed else ""))
    msg = f"Put back {restored} file(s) from the tidy of {batch[:8]}."
    if failed:
        msg += " Could not put back: " + "; ".join(failed[:5]) + "."
    return {"ok": not failed, "batch": batch, "restored": restored, "failed": failed, "message": msg}


# ------------------------------------------------------------------------- the flow
def folder_label(folder: str) -> str:
    low = str(folder or "").lower()
    for name in FOLDERS:
        if low == name or low.rstrip("\\/").endswith(name):
            return name.capitalize()
    return folder


async def tidy(folder: str, *, run_id: str, ports: Any, approve: bool = False) -> Dict[str, Any]:
    """Scan → plan → (attended) confirm door → execute → journal. Unattended (no run id) or a plan request:
    the plan alone, left in the tray for 'tidy downloads'."""
    db = getattr(ports, "db_path", "") or ""
    label = folder_label(folder)
    scanned = await scan(ports, folder)
    if not scanned["ok"]:
        return {"ok": False, "status": "failed", "message": f"Couldn't read {label}: {scanned['error'] or 'no listing'}."}
    real_folder = str(scanned.get("folder") or folder)
    p = plan(real_folder, list(scanned.get("entries") or []), rules(db))
    text = render_plan(p, label)
    if not p["moves"]:
        return {"ok": True, "status": "nothing", "message": text, "plan": p}
    if not run_id or not approve:
        ledger.tray_open(db, "confirm", f"{label}: {len(p['moves'])} file(s) ready to tidy", detail=text[:600], say=f"tidy {label.lower()}", source="janitor")
        return {"ok": True, "status": "planned", "message": text + (f"\nSay \"tidy {label.lower()}\" and I'll do it." if not run_id else ""), "plan": p}
    ports.open_pending(run_id, kind="confirm", prompt=text + "\nGo ahead?", skill="janitor", choices=["continue", "abort"])
    try:
        decision = await job_apply._await_owner(ports, run_id, max(float(getattr(ports, "timeout_seconds", 0) or 0), CONFIRM_SECONDS))
    finally:
        ports.clear_pending(run_id)
    if decision != "continue":
        return {"ok": False, "status": "aborted", "message": f"Left {label} as it is ({decision}); nothing moved.", "plan": p}
    result = await execute(ports, db, p)
    ledger.tray_resolve(db, run_id=str(run_id))
    ledger.tray_resolve_source(db, "janitor", "tidied")          # the plan a trigger or schedule left in the tray
    msg = f"Tidied {label}: moved {len(result['moved'])} file(s) into " + ", ".join(f"{c} ({n})" for c, n in sorted(p["by_category"].items(), key=_neg_count)) + "."
    if result["failed"]:
        msg += " Could not move: " + "; ".join(f"{f['name']} ({f['error']})" for f in result["failed"][:5]) + "."
    msg += " Say \"undo the last tidy\" to put everything back."
    return {"ok": not result["failed"], "status": "tidied", "message": msg, "batch": result["batch"], "moved": len(result["moved"]), "failed": len(result["failed"])}


async def plan_action(ports: Any, event: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The registered action a trigger or a schedule runs: plan only, tray + notify when there is something."""
    folder = str((event or {}).get("folder") or "downloads")
    r = await tidy(folder, run_id="", ports=ports, approve=False)
    if not r.get("ok"):
        return {"ok": False, "summary": r.get("message", ""), "notify": r.get("message", "")}
    if r.get("status") == "planned":
        n = len((r.get("plan") or {}).get("moves") or [])
        label = folder_label(folder)
        return {"ok": True, "summary": r["message"], "notify": f"{label}: {n} file(s) ready to tidy — say \"tidy {label.lower()}\" to approve."}
    return {"ok": True, "summary": r.get("message", ""), "notify": ""}


# ------------------------------------------------------------------------- recognising the request
_TIDY_RE = re.compile(r"\b(tidy(ing)?( up)?|clean(ing)?( up)?|organi[sz](e|ing)|sort(ing)?( out)?|declutter(ing)?)\b.{0,20}\b(my |the )?(downloads?|desktop)( folder)?\b|\b(downloads?|desktop) (tidy|clean ?up|cleanup)\b", re.I)
_PLAN_RE = re.compile(r"\b(what would you|show (me )?(the )?plan|plan (only|first)|preview|dry run|without moving)\b", re.I)
_UNDO_RE = re.compile(r"\b(undo|revert|put back|restore)\b.{0,20}\b(tidy|clean ?up|downloads|desktop|moves?)\b", re.I)
_RULE_RE = re.compile(r"\bput \.?([a-z0-9]{1,8}) files? (in|into|under) ([A-Za-z0-9 _.-]{1,40})", re.I)
_HISTORY_RE = re.compile(r"\b(what did you (tidy|move)|tidy history|last tidy)\b", re.I)


def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 160:
        return None
    m = _RULE_RE.search(text)
    if m:
        return {"action": "rule", "ext": m.group(1).lower(), "category": m.group(3).strip()}
    if _UNDO_RE.search(text):
        return {"action": "undo"}
    if _HISTORY_RE.search(text):
        return {"action": "history"}
    m = _TIDY_RE.search(text)
    if m:
        folder = "desktop" if re.search(r"\bdesktop\b", text, re.I) else "downloads"
        return {"action": "plan" if _PLAN_RE.search(text) else "tidy", "folder": folder}
    return None


def compile_janitor(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    tools = {str(t).lower() for t in (host_tools_set or set())}
    if parsed["action"] in ("tidy", "plan", "undo") and not JANITOR_TOOLS <= tools:
        parsed = {"action": "unavailable", "missing": sorted(JANITOR_TOOLS - tools)}
    return {"workflow": "files.tidy", "evidence": "captured", "terminal": True, "inputs": parsed,
            "steps": [{"tool": "__janitor__", "args": parsed}]}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    what = args.get("action")
    if what == "unavailable":
        msg = f"I can't tidy folders on this host yet: the {', '.join(args.get('missing') or [])} tool(s) aren't enabled (REQUIREMENTS 11cd)."
        return {"key": "janitor", "ok": False, "result": {"unavailable": args.get("missing")}, "public": {"unavailable": args.get("missing")}, "summary": msg}
    if what == "rule":
        r = set_rule(db, args.get("ext", ""), args.get("category", ""))
        return {"key": "janitor", "ok": True, "result": r, "public": r, "summary": f"Noted: .{r['ext']} files go to {r['category']}/ from now on."}
    if what == "history":
        rows = batches(db)
        text = "No tidy yet." if not rows else "\n".join(f"- {b['at'][:16].replace('T', ' ')} UTC: {b['moves']} file(s) in {folder_label(b['folder'])}" + (f", {b['undone']} put back" if b["undone"] else "") for b in rows)
        return {"key": "janitor", "ok": True, "result": {"batches": len(rows)}, "public": {"batches": len(rows)}, "summary": text}
    if what == "undo":
        r = await undo(ports, db)
        public = {k: r.get(k) for k in ("ok", "batch", "restored") if k in r}
        return {"key": "janitor", "ok": bool(r.get("ok")), "result": public, "public": public, "summary": str(r.get("message") or "")}
    r = await tidy(str(args.get("folder") or "downloads"), run_id=str(run_id or ""), ports=ports, approve=(what == "tidy"))
    public = {k: r.get(k) for k in ("ok", "status", "batch", "moved", "failed") if k in r}
    if r.get("plan"):
        public["planned"] = len(r["plan"].get("moves") or [])
    return {"key": "janitor", "ok": bool(r.get("ok")), "result": public, "public": public, "summary": str(r.get("message") or "")}
