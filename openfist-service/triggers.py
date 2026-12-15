"""11cd -- triggers: the machine itself as a source. A file lands in Downloads, a window with a title
appears, the GPU goes idle -- and a REGISTERED action runs, the same fence the scheduler has.

The owner, 2026-09-28: "go" on roadmap item 2. The scheduler (11bz) runs registered actions on the owner's
clock; triggers run the same registered actions on the machine's events, polled by the same ticker, so
there is still one loop and one fence: a trigger can name only an action in the service's registry, and
the goal text that created it is never re-run through the planner.

Kinds (each polled once a minute through the host's read-only tools):
  * folder   -- new files in a standard folder (folder_scan); fires with the new names
  * window   -- a window whose title contains the text appears (window_list); fires once per appearance
  * gpu_idle -- GPU utilisation under a threshold for N consecutive polls (gpu_status); fires once per idle spell
Every fire is in the ledger; a failing action goes to the tray. Memory-only otherwise.

11ds: other modules add kinds through `register_kind(kind, evaluate, describe)` (netdiag's "internet", flightlog's
"log"), so this module never imports them. A registered evaluator has the same contract as `evaluate` below and may
put the owner-facing sentence in the event's "text".
"""
import json
import re
import sqlite3
import sqlite_conn
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import ledger
import run_marker   # 10be NA1: each fired action in a context of its own

KINDS = ("folder", "window", "gpu_idle")
_EVALUATORS: Dict[str, Callable[..., Awaitable[Tuple[bool, Dict[str, Any], Dict[str, Any], str]]]] = {}
_DESCRIBERS: Dict[str, Callable[[Dict[str, Any]], str]] = {}
GPU_IDLE_POLLS = 10             # ten one-minute polls under the threshold = idle
GPU_IDLE_UTIL = 5.0
MAX_NEW_PER_FIRE = 200
_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS triggers (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, target TEXT, action TEXT, args_json TEXT,
       enabled INTEGER, state_json TEXT, last_fired TEXT, fires INTEGER DEFAULT 0, last_error TEXT, created_at TEXT)""",
]


def register_kind(kind: str, evaluate_fn: Callable[..., Awaitable[Tuple[bool, Dict[str, Any], Dict[str, Any], str]]],
                  describe_fn: Callable[[Dict[str, Any]], str]) -> None:
    """A module's own kind of trigger: polled by the same ticker, firing the same registered actions."""
    _EVALUATORS[str(kind)] = evaluate_fn
    _DESCRIBERS[str(kind)] = describe_fn


def kinds() -> Tuple[str, ...]:
    return KINDS + tuple(k for k in _EVALUATORS if k not in KINDS)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=10)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    conn.commit()
    return conn


# ------------------------------------------------------------------------- rows
def add_trigger(db_path: Any, kind: str, target: str, action: str, args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if kind not in kinds():
        raise ValueError(f"unknown trigger kind: {kind}")
    with _conn(db_path) as conn:
        row = conn.execute("SELECT id FROM triggers WHERE kind=? AND lower(target)=lower(?) AND action=?", (kind, target, action)).fetchone()
        if row:
            conn.execute("UPDATE triggers SET enabled=1, args_json=? WHERE id=?", (json.dumps(args or {}), row[0]))
            tid = int(row[0])
        else:
            cur = conn.execute("INSERT INTO triggers(kind, target, action, args_json, enabled, state_json, created_at) VALUES(?,?,?,?,1,'{}',?)",
                               (kind, target, action, json.dumps(args or {}), _now()))
            tid = int(cur.lastrowid)
    return {"id": tid, "kind": kind, "target": target, "action": action}


def remove_trigger(db_path: Any, kind: str = "", target: str = "") -> int:
    with _conn(db_path) as conn:
        if kind and target:
            cur = conn.execute("UPDATE triggers SET enabled=0 WHERE enabled=1 AND kind=? AND lower(target)=lower(?)", (kind, target))
        elif kind:
            cur = conn.execute("UPDATE triggers SET enabled=0 WHERE enabled=1 AND kind=?", (kind,))
        else:
            return 0
    return int(cur.rowcount)


def list_triggers(db_path: Any) -> List[Dict[str, Any]]:
    cols = ("id", "kind", "target", "action", "args_json", "enabled", "state_json", "last_fired", "fires", "last_error")
    with _conn(db_path) as conn:
        rows = conn.execute(f"SELECT {', '.join(cols)} FROM triggers WHERE enabled=1 ORDER BY id").fetchall()
    out = []
    for r in rows:
        d = dict(zip(cols, r))
        d["args"] = json.loads(d.pop("args_json") or "{}")
        d["state"] = json.loads(d.pop("state_json") or "{}")
        out.append(d)
    return out


def _save_state(db_path: Any, tid: int, state: Dict[str, Any], fired: bool, error: str = "") -> None:
    with _conn(db_path) as conn:
        if fired:
            conn.execute("UPDATE triggers SET state_json=?, last_fired=?, fires=fires+1, last_error=? WHERE id=?", (json.dumps(state), _now(), error[:300], tid))
        else:
            conn.execute("UPDATE triggers SET state_json=?, last_error=? WHERE id=?", (json.dumps(state), error[:300], tid))


def describe(t: Dict[str, Any]) -> str:
    if t["kind"] in _DESCRIBERS:
        try:
            return _DESCRIBERS[t["kind"]](t)
        except Exception:  # noqa: BLE001
            return f"{t['kind']}: {t['target']}"
    if t["kind"] == "folder":
        what = f"new files in {t['target']}"
    elif t["kind"] == "window":
        what = f"a window titled \"{t['target']}\" appears"
    else:
        what = f"the GPU has been idle for {GPU_IDLE_POLLS} minutes"
    return f"when {what} → {t['action']}"


def render(ts: List[Dict[str, Any]]) -> str:
    if not ts:
        return ("Not watching anything on this machine. Try \"watch my Downloads folder and tidy it\", "
                "\"tell me when the GPU is idle\", or \"tell me when a window titled Setup appears\".")
    lines = [f"Watching {len(ts)} thing(s):"]
    for t in ts:
        tail = f" — fired {t['fires']}×, last {str(t['last_fired'])[:16].replace('T', ' ')} UTC" if t.get("fires") else " — not fired yet"
        if t.get("last_error"):
            tail += f"; last error: {t['last_error'][:80]}"
        lines.append(f"- {describe(t)}{tail}")
    return "\n".join(lines)


# ------------------------------------------------------------------------- evaluating one trigger
async def _call(ports: Any, tool: str, args: Dict[str, Any], timeout: int = 45) -> Dict[str, Any]:
    raw = await ports.execute_tool(tool=tool, args=args, timeout_seconds=timeout)
    inner = ports.unwrap(raw) if getattr(ports, "unwrap", None) else raw
    inner = inner if isinstance(inner, dict) else {}
    ok = bool(inner.get("ok", (raw or {}).get("ok", False))) if inner else bool((raw or {}).get("ok", False))
    return {**inner, "ok": ok, "error": str(inner.get("error") or inner.get("detail") or (raw or {}).get("error") or "")}


def _folder_keys(entries: List[Dict[str, Any]]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for e in entries:
        if e.get("is_dir"):
            continue
        name = str(e.get("name") or "")
        if not name or name.lower().endswith((".crdownload", ".part", ".tmp", ".partial")):
            continue
        out[name] = f"{e.get('size')}:{e.get('mtime')}"
    return out


async def evaluate(ports: Any, t: Dict[str, Any]) -> Tuple[bool, Dict[str, Any], Dict[str, Any], str]:
    """(fired, event, new_state, error). Pure read: nothing here changes the machine."""
    state = dict(t.get("state") or {})
    if t["kind"] in _EVALUATORS:
        return await _EVALUATORS[t["kind"]](ports, t)
    if t["kind"] == "folder":
        r = await _call(ports, "folder_scan", {"folder": t["target"]})
        if not r["ok"]:
            return False, {}, state, r["error"] or "folder_scan failed"
        keys = _folder_keys(list(r.get("entries") or []))
        known = state.get("known")
        state = {"known": keys, "folder": str(r.get("folder") or t["target"])}
        if known is None:
            return False, {}, state, ""                      # first look: baseline, not an event
        new = sorted(n for n in keys if n not in known)[:MAX_NEW_PER_FIRE]
        if not new:
            return False, {}, state, ""
        return True, {"folder": t["target"], "new": new, "count": len(new)}, state, ""
    if t["kind"] == "window":
        r = await _call(ports, "window_list", {})
        if not r["ok"]:
            return False, {}, state, r["error"] or "window_list failed"
        titles = []
        for w in (r.get("windows") or r.get("value") or []):
            titles.append(str((w.get("title") if isinstance(w, dict) else w) or ""))
        present = any(t["target"].lower() in x.lower() for x in titles)
        was = bool(state.get("present"))
        state = {"present": present}
        if present and not was:
            match = next(x for x in titles if t["target"].lower() in x.lower())
            return True, {"title": match}, state, ""
        return False, {}, state, ""
    if t["kind"] == "gpu_idle":
        r = await _call(ports, "gpu_status", {})
        if not r["ok"]:
            return False, {}, state, r["error"] or "gpu_status failed"
        util = _gpu_util(r)
        streak = int(state.get("streak") or 0) + 1 if (util is not None and util < GPU_IDLE_UTIL) else 0
        fired_for_spell = bool(state.get("fired")) and streak > 0
        state = {"streak": streak, "fired": fired_for_spell or (streak >= GPU_IDLE_POLLS), "util": util}
        if streak >= GPU_IDLE_POLLS and not fired_for_spell:
            return True, {"util": util, "minutes": streak}, state, ""
        return False, {}, state, ""
    return False, {}, state, f"unknown kind {t['kind']}"


def _gpu_util(r: Dict[str, Any]) -> Optional[float]:
    for key in ("utilization", "util", "gpu_util", "utilization_gpu", "utilization_percent"):
        v = r.get(key)
        if isinstance(v, (int, float)):
            return float(v)
    gpus = r.get("gpus") or r.get("devices") or []
    if isinstance(gpus, list) and gpus and isinstance(gpus[0], dict):
        for key in ("utilization", "util", "utilization_gpu", "gpu_util"):
            v = gpus[0].get(key)
            if isinstance(v, (int, float)):
                return float(v)
    return None


Action = Callable[..., Awaitable[Dict[str, Any]]]


async def poll(db_path: Any, actions: Dict[str, Action], ports: Any) -> List[Dict[str, Any]]:
    """One pass over every enabled trigger: evaluate, and run the registered action for each that fired.
    Never raises: the ticker that calls this must survive anything here."""
    results = []
    for t in list_triggers(db_path):
        try:
            fired, event, state, err = await evaluate(ports, t)
        except Exception as exc:  # noqa: BLE001
            fired, event, state, err = False, {}, dict(t.get("state") or {}), f"{type(exc).__name__}: {exc}"[:200]
        if not fired:
            _save_state(db_path, t["id"], state, False, err)
            continue
        action = actions.get(t["action"])
        if action is None:
            _save_state(db_path, t["id"], state, True, "action not registered")
            ledger.record(db_path, source="trigger", action=t["action"], target=t["target"], ok=False, summary="action not registered")
            continue
        try:
            out = await run_marker.apart(action(ports, {**event, **(t.get("args") or {}), "trigger": describe(t)}))
            ok, summary, notify = bool(out.get("ok", True)), str(out.get("summary") or ""), str(out.get("notify") or "")
        except Exception as exc:  # noqa: BLE001
            ok, summary, notify = False, f"{type(exc).__name__}: {exc}"[:300], ""
        _save_state(db_path, t["id"], state, True, "" if ok else summary)
        ledger.record(db_path, source="trigger", action=t["action"], target=t["target"], ok=ok, summary=summary[:300], detail=event)
        if not ok:
            ledger.tray_open(db_path, "check_failed", f"Trigger '{describe(t)}' failed", detail=summary[:300], say="what are you watching", source="triggers")
            notify = notify or f"Trigger failed: {describe(t)} — {summary[:120]}"
        if notify:
            try:
                await ports.execute_tool(tool="notification_send", args={"title": "OpenFist", "body": notify[:400]}, timeout_seconds=20)
            except Exception:  # noqa: BLE001
                pass
        results.append({"id": t["id"], "action": t["action"], "ok": ok, "summary": summary, "event": event})
    return results


async def notify_action(ports: Any, event: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The simplest registered action: tell the owner what happened."""
    ev = event or {}
    if str(ev.get("text") or "").strip():
        text = str(ev["text"]).strip()
    elif "new" in ev:
        text = f"{ev.get('count', len(ev['new']))} new file(s) in {ev.get('folder', 'the folder')}: " + ", ".join(list(ev["new"])[:5])
    elif "title" in ev:
        text = f"A window appeared: \"{ev['title']}\""
    elif "minutes" in ev:
        text = f"The GPU has been idle for {ev['minutes']} minute(s)."
    else:
        text = str(ev.get("trigger") or "Something you asked me to watch happened.")
    return {"ok": True, "summary": text, "notify": text}


# ------------------------------------------------------------------------- recognising the request
_WATCH_FOLDER_RE = re.compile(r"\b(watch|monitor|keep an eye on)\b.{0,12}\b(my )?(downloads?|desktop)( folder)?\b(?P<tidy>.{0,30}\b(tidy|sort|organi[sz]e|clean)\b)?", re.I)
_WATCH_TIDY_RE = re.compile(r"\b(tidy|sort|organi[sz]e|clean( up)?)\b.{0,12}\b(downloads?|desktop)\b.{0,20}\b(when|whenever|as) .{0,20}(land|arrive|appear|download|new)", re.I)
_GPU_RE = re.compile(r"\b(tell|notify|ping|let) me\b.{0,20}\bwhen\b.{0,20}\b(gpu|graphics card|video card)\b.{0,20}\b(idle|free|done|finished)\b", re.I)
# 11co: idle GPU time is working time -- "when the gpu is idle, run the bench" / "bench me whenever the gpu is free"
_GPU_BENCH_RE = re.compile(r"\b(?:when(?:ever)?|once|while)\b.{0,20}\b(gpu|graphics card|video card)\b.{0,20}\b(idle|free|done|finished)\b.{0,40}\b(run the )?bench\b|\bbench me\b.{0,20}\b(when(?:ever)?|once|while)\b.{0,20}\b(gpu|graphics card|video card)\b.{0,20}\b(idle|free)\b", re.I)
_WINDOW_RE = re.compile(r"\b(tell|notify|ping|let) me\b.{0,20}\bwhen\b.{0,20}\bwindow\b.{0,12}\b(titled|called|named|containing)\b\s+\"?(?P<title>[^\"]{2,60}?)\"?\s*(appears|opens|shows up|comes up)?[.!]?$", re.I)
_STOP_RE = re.compile(r"\b(stop|quit|cancel) (watching|monitoring)\b.{0,12}\b(my )?(?P<what>downloads?|desktop|gpu|windows?|everything|all)\b", re.I)
_LIST_RE = re.compile(r"\bwhat are you (watching|monitoring)\b|\b(show|list) (my |the )?(triggers|watches)\b|\bwhat do you watch\b", re.I)


def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 160:
        return None
    if _LIST_RE.search(text):
        return {"action": "list"}
    m = _STOP_RE.search(text)
    if m:
        what = m.group("what").lower()
        if what in ("everything", "all"):
            return {"action": "remove", "kind": "", "target": ""}
        if what.startswith("download") or what == "desktop":
            return {"action": "remove", "kind": "folder", "target": "downloads" if what.startswith("download") else "desktop"}
        if what == "gpu":
            return {"action": "remove", "kind": "gpu_idle", "target": "gpu"}
        return {"action": "remove", "kind": "window", "target": ""}
    m = _WATCH_FOLDER_RE.search(text) or _WATCH_TIDY_RE.search(text)
    if m:
        folder = "desktop" if re.search(r"\bdesktop\b", text, re.I) else "downloads"
        tidy = bool(re.search(r"\b(tidy|sort|organi[sz]e|clean)\b", text, re.I))
        return {"action": "add", "kind": "folder", "target": folder, "run": "janitor.plan" if tidy else "notify", "args": {"folder": folder}}
    if _GPU_BENCH_RE.search(text):
        return {"action": "add", "kind": "gpu_idle", "target": "gpu", "run": "bench.nightly", "args": {}}
    if _GPU_RE.search(text):
        return {"action": "add", "kind": "gpu_idle", "target": "gpu", "run": "notify", "args": {}}
    m = _WINDOW_RE.search(text)
    if m:
        return {"action": "add", "kind": "window", "target": m.group("title").strip(), "run": "notify", "args": {}}
    return None


def compile_triggers(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    tools = {str(t).lower() for t in (host_tools_set or set())}
    need = {"folder": "folder_scan", "window": "window_list", "gpu_idle": "gpu_status"}.get(str(parsed.get("kind") or ""), "")
    if parsed["action"] == "add" and need and need not in tools:
        parsed = {"action": "unavailable", "tool": need, "kind": parsed["kind"]}
    return {"workflow": "triggers.manage", "evidence": "captured", "terminal": True, "inputs": parsed,
            "steps": [{"tool": "__triggers__", "args": parsed}]}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    what = args.get("action")
    if what == "unavailable":
        msg = f"I can't watch that on this host yet: the '{args.get('tool')}' tool isn't enabled (REQUIREMENTS 11cd)."
        return {"key": "triggers", "ok": False, "result": {"unavailable": args.get("tool")}, "public": {"unavailable": args.get("tool")}, "summary": msg}
    if what == "list":
        ts = list_triggers(db)
        return {"key": "triggers", "ok": True, "result": {"count": len(ts)}, "public": {"count": len(ts)}, "summary": render(ts)}
    if what == "remove":
        kind, target = str(args.get("kind") or ""), str(args.get("target") or "")
        if not kind:
            n = sum(remove_trigger(db, k) for k in kinds())
        else:
            n = remove_trigger(db, kind, target) if target else remove_trigger(db, kind)
        msg = f"Stopped watching {n} thing(s)." if n else "I wasn't watching that."
        return {"key": "triggers", "ok": True, "result": {"removed": n}, "public": {"removed": n}, "summary": msg}
    t = add_trigger(db, str(args.get("kind")), str(args.get("target")), str(args.get("run") or "notify"), dict(args.get("args") or {}))
    row = next(x for x in list_triggers(db) if x["id"] == t["id"])
    msg = f"Watching: {describe(row)}. I check once a minute and only ever read; nothing moves without you."
    if row["action"] == "janitor.plan":
        msg += " When new files settle I'll show you the tidy plan and leave it in your tray; say \"tidy downloads\" to approve."
    return {"key": "triggers", "ok": True, "result": t, "public": t, "summary": msg}
