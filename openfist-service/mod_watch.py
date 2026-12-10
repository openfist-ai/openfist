"""11cf -- the first non-job campaign kind: Arma Reforger mod updates, watched from the servers' own folders.

PLAN §10ae/§10af item 4. Strip the word "job" out of 11bv-11ca and what is left is a campaign engine: watch
named sources, normalize what they publish into items, notice change, attribute an outcome, learn a taste,
schedule it, tell the owner. This module is that loop with "mod" for "job", and it is the direction with no
egress at all: everything it reads is on the owner's own machines.

What the servers expose (read on 2026-09-28, read-only): the two server boxes' C: drives are mapped on the
OpenFist host (M: and N:); a server root has `live\\<name>.json` (the live config: game.mods[] = id + name,
regenerated from addon.gproj on every start) and `mods-gproj-last-run.log`, which names the live config and
the profile's addons folder; the profile has `addons\\<Name_ID>\\ServerData.json` (id, name, revision.version)
and `logs\\logs_<stamp>\\console.log` per boot. A mod update is a version change between two looks; the
outcome is the first boot after it, classified from its console.log: online (clean), online with script
errors, a bind failure, a crash, or -- top severity, the owner's rule -- an alarm line the mod itself writes about
player property. Taste = per mod, updates followed by bad boots versus clean ones: an ops safety record that
answers "which mods break my server".

Posture: watch and tell. No acting, no network, no writes anywhere -- the module's only host tools are
folder_scan, file_fetch and notification_send (pinned). The generic tables (campaign_items / campaign_events /
campaign_outcomes, keyed by kind) were introduced here and now live in campaigns.py (11ch), where the job
kind joined them as the zero-diff case.
"""
import base64
import calendar
import json
import re
import sqlite3
import sqlite_conn
import time
from typing import Any, Dict, List, Optional, Tuple

import campaigns
import ledger

KIND = "mod"
WATCH_TOOLS = {"folder_scan", "file_fetch"}
MAX_BOOTS_PER_POLL = 6
LOG_FETCH_MAX_BYTES = 24 * 1024 * 1024
RUNNING_GRACE_MINUTES = 5.0
_SCHEMA = (
    # campaign_items / campaign_events / campaign_outcomes live in campaigns.py since 11ch (one boot = one outcome row
    # per (source, ref) -- the partial unique index there keeps INSERT OR IGNORE meaning what it did here)
    """CREATE TABLE IF NOT EXISTS mod_servers (id INTEGER PRIMARY KEY AUTOINCREMENT, root TEXT UNIQUE, label TEXT, enabled INTEGER DEFAULT 1,
       live_config TEXT, addons_dir TEXT, logs_dir TEXT, last_poll TEXT, last_summary TEXT, added_at TEXT)""",
    "CREATE TABLE IF NOT EXISTS mod_alarm_patterns (pattern TEXT PRIMARY KEY, added_at TEXT)",
)
# The mod's own alarms about player property, as the owner's log reviews grep for them; he adds more by phrase.
DEFAULT_ALARM_PATTERNS = (r"Locker deleted", r"locker.{0,40}destroyed", r"PLAYER PROPERTY", r"structure registry.{0,20}(wiped|cleared)", r"\[MOO_\w*Canary\].{0,60}\b[1-9]\d*\b.{0,40}\b(deleted|destroyed|lost)\b")   # a canary REPORTING 0 is not an alarm
_ONLINE_RE = re.compile(r"Entered online game state|BACKEND\s*:.*Server registered", re.I)
_BIND_FAIL_RE = re.compile(r"ENGINE\s*\(E\)\s*:\s*Unable to initialize the game", re.I)
_CRASH_RE = re.compile(r"CrashReporter|Application crashed|Fatal error|Unhandled exception|EXCEPTION_ACCESS_VIOLATION", re.I)
_SCRIPT_ERR_RE = re.compile(r"^\s*[\d:.]+\s+SCRIPT\s+\(E\)", re.M)
_SCRIPT_WARN_RE = re.compile(r"^\s*[\d:.]+\s+SCRIPT\s+\(W\)", re.M)
_CLI_RE = re.compile(r"CLI Params:.*?-config\s+(\S+).*?-profile\s+(\S+)", re.I)
_LOGDIR_RE = re.compile(r"^logs_(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})$")
_ADDON_DIR_RE = re.compile(r"^(?P<name>.+)_(?P<id>[0-9A-F]{16})$")
_LASTRUN_CONFIG_RE = re.compile(r"^\s*config\s*:\s*(.+?)\s*$", re.M)
_LASTRUN_ADDONS_RE = re.compile(r"^\s*addons\s*:\s*(.+?)\s*$", re.M)
_STARTED_RE = re.compile(r"started at .*?\((\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2}) UTC\)")
SEVERITY = {"clean": 0, "warnings": 1, "errors": 2, "failed": 3, "crash": 3, "alarms": 4}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=10)
    campaigns.ensure(conn)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    conn.commit()
    return conn


def _inner(result: Any) -> Dict[str, Any]:
    if not isinstance(result, dict):
        return {}
    node = result
    for _ in range(2):
        nested = node.get("result")
        if isinstance(nested, dict) and ("ok" in nested or "result" in nested):
            node = nested
        else:
            break
    return node


# ------------------------------------------------------------------------- paths on a mapped drive
def map_server_path(root: str, server_local_path: str) -> str:
    """A path the SERVER wrote about itself (`C:\\Users\\alex\\...`) as the OpenFist host sees it through the
    mapped drive the root lives on (`M:\\Users\\alex\\...`). A root that is not a drive letter is left alone."""
    root = str(root or "").strip()
    local = str(server_local_path or "").strip()
    m = re.match(r"^([A-Za-z]):\\", root)
    n = re.match(r"^([A-Za-z]):[\\/](.*)$", local)
    if not m or not n:
        return local
    return f"{m.group(1).upper()}:\\" + n.group(2).replace("/", "\\")


def _json_or_none(text: str) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# ------------------------------------------------------------------------- the servers (the opt-in)
def add_server(db_path: Any, root: str, label: str = "") -> Dict[str, Any]:
    root = str(root or "").strip().rstrip("\\/")
    label = str(label or "").strip() or root        # the root itself: M:\...Server and N:\...Server are different machines
    with _conn(db_path) as conn:
        conn.execute("INSERT INTO mod_servers(root, label, enabled, added_at) VALUES(?,?,1,?) ON CONFLICT(root) DO UPDATE SET enabled=1, label=excluded.label",
                     (root, label, _now()))
    return {"root": root, "label": label}


def remove_server(db_path: Any, root: str) -> bool:
    with _conn(db_path) as conn:
        cur = conn.execute("UPDATE mod_servers SET enabled=0 WHERE root=? AND enabled=1", (str(root or "").strip().rstrip("\\/"),))
    return cur.rowcount > 0


def list_servers(db_path: Any, include_disabled: bool = False) -> List[Dict[str, Any]]:
    cols = ("id", "root", "label", "enabled", "live_config", "addons_dir", "logs_dir", "last_poll", "last_summary")
    with _conn(db_path) as conn:
        rows = conn.execute(f"SELECT {', '.join(cols)} FROM mod_servers" + ("" if include_disabled else " WHERE enabled=1") + " ORDER BY id").fetchall()
    return [dict(zip(cols, r)) for r in rows]


def add_alarm_pattern(db_path: Any, pattern: str) -> bool:
    pattern = str(pattern or "").strip()
    if not pattern:
        return False
    try:
        re.compile(pattern, re.I)
    except re.error:
        pattern = re.escape(pattern)
    with _conn(db_path) as conn:
        conn.execute("INSERT OR IGNORE INTO mod_alarm_patterns(pattern, added_at) VALUES(?,?)", (pattern, _now()))
    return True


def alarm_patterns(db_path: Any) -> List[str]:
    with _conn(db_path) as conn:
        rows = conn.execute("SELECT pattern FROM mod_alarm_patterns ORDER BY added_at").fetchall()
    return list(DEFAULT_ALARM_PATTERNS) + [str(r[0]) for r in rows]


# ------------------------------------------------------------------------- reading a boot
def classify_boot(text: str, patterns: Optional[List[str]] = None, *, still_writing: bool = False, baseline_errors: Optional[int] = None) -> Dict[str, Any]:
    """One console.log -> outcome. Pure. `still_writing` (the log's mtime is recent and no online marker yet)
    means the server is starting: come back later rather than call it failed. `baseline_errors` is the previous
    boot's SCRIPT (E) count: his servers boot with a handful every time, so only a JUMP is an "errors" boot."""
    text = str(text or "")
    online = bool(_ONLINE_RE.search(text))
    errors = len(_SCRIPT_ERR_RE.findall(text))
    warnings = len(_SCRIPT_WARN_RE.findall(text))
    alarms: List[str] = []
    for pat in (patterns or list(DEFAULT_ALARM_PATTERNS)):
        try:
            rx = re.compile(pat, re.I)
        except re.error:
            continue
        for m in rx.finditer(text):
            line_start = text.rfind("\n", 0, m.start()) + 1
            line_end = text.find("\n", m.end())
            line = text[line_start: line_end if line_end != -1 else len(text)].strip()
            if line and line not in alarms:
                alarms.append(line[:200])
            if len(alarms) >= 20:
                break
    m = _CLI_RE.search(text)
    config = m.group(1) if m else ""
    profile = m.group(2) if m else ""
    if alarms:
        outcome = "alarms"
    elif _CRASH_RE.search(text):
        outcome = "crash"
    elif _BIND_FAIL_RE.search(text) or (not online and not still_writing):
        outcome = "failed"
    elif not online and still_writing:
        outcome = "starting"
    elif errors and (baseline_errors is None or baseline_errors == 0 or errors >= 2 * baseline_errors or errors - baseline_errors >= 5):
        outcome = "errors"           # a jump against the previous boot; the usual handful is not news
    elif warnings > 50:
        outcome = "warnings"
    else:
        outcome = "clean"
    return {"outcome": outcome, "severity": SEVERITY.get(outcome, 0), "online": online, "script_errors": errors, "script_warnings": warnings,
            "alarms": alarms, "config": config, "profile": profile}


def boot_stamp(dirname: str) -> str:
    """logs_2026-09-27_20-21-39 -> 2026-09-27T20:21:39 (the server's local clock; ordering is what matters)."""
    m = _LOGDIR_RE.match(str(dirname or "").strip())
    if not m:
        return ""
    return f"{m.group(1)}T{m.group(2)}:{m.group(3)}:{m.group(4)}"


def parse_addon_dir(name: str) -> Tuple[str, str]:
    m = _ADDON_DIR_RE.match(str(name or "").strip())
    return (m.group("name"), m.group("id")) if m else ("", "")


def parse_last_run(text: str) -> Dict[str, str]:
    """mods-gproj-last-run.log -> the live config path and the addons folder, as the server spells them."""
    c = _LASTRUN_CONFIG_RE.search(str(text or ""))
    a = _LASTRUN_ADDONS_RE.search(str(text or ""))
    return {"config": c.group(1).strip() if c else "", "addons": a.group(1).strip() if a else ""}


def mods_from_config(cfg: Dict[str, Any]) -> List[Dict[str, str]]:
    game = cfg.get("game") if isinstance(cfg.get("game"), dict) else {}
    out: List[Dict[str, str]] = []
    for m in (game.get("mods") or []) if isinstance(game.get("mods"), list) else []:
        if isinstance(m, dict) and m.get("modId"):
            out.append({"id": str(m.get("modId")).upper(), "name": str(m.get("name") or "")})
    return out


# ------------------------------------------------------------------------- host reads (the only I/O)
async def _scan(ports: Any, folder: str) -> List[Dict[str, Any]]:
    try:
        res = await ports.execute_tool(tool="folder_scan", args={"folder": folder}, timeout_seconds=60)
    except Exception:  # noqa: BLE001
        return []
    r = _inner(res)
    entries = r.get("entries") if bool(r.get("ok", False)) and isinstance(r.get("entries"), list) else []
    return [e for e in entries if isinstance(e, dict)]


async def _fetch_text(ports: Any, path: str, max_bytes: int = LOG_FETCH_MAX_BYTES) -> str:
    try:
        res = await ports.execute_tool(tool="file_fetch", args={"path": path}, timeout_seconds=120)
    except Exception:  # noqa: BLE001
        return ""
    r = _inner(res)
    if not bool(r.get("ok", False)) or int(r.get("bytes") or 0) > max_bytes:
        return ""
    b64 = r.get("content_base64")
    if not b64:
        return ""
    try:
        return base64.b64decode(b64).decode("utf-8", "replace")
    except (ValueError, TypeError):
        return ""


async def _notify(ports: Any, body: str) -> None:
    try:
        await ports.execute_tool(tool="notification_send", args={"title": "OpenFist", "body": body[:400]}, timeout_seconds=20)
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------------------- one poll of one server
async def resolve_server(ports: Any, server: Dict[str, Any]) -> Dict[str, str]:
    """Where the live config, the addons folder and the logs folder are -- from the server's own last-run log,
    else from the newest config under live\\ and the -profile in the newest console.log."""
    root = str(server["root"])
    found = {"live_config": str(server.get("live_config") or ""), "addons_dir": str(server.get("addons_dir") or ""), "logs_dir": str(server.get("logs_dir") or "")}
    last_run = await _fetch_text(ports, root + "\\mods-gproj-last-run.log", 256 * 1024)
    parsed = parse_last_run(last_run)
    if parsed["config"]:
        found["live_config"] = map_server_path(root, parsed["config"])
    if parsed["addons"]:
        found["addons_dir"] = map_server_path(root, parsed["addons"])
        found["logs_dir"] = found["addons_dir"].rsplit("\\", 1)[0] + "\\logs"
    if not found["live_config"]:
        newest = ""
        newest_at = ""
        for e in await _scan(ports, root + "\\live"):
            if not e.get("is_dir") and str(e.get("ext") or "") == "json" and str(e.get("mtime") or "") > newest_at:
                newest, newest_at = str(e.get("path") or ""), str(e.get("mtime") or "")
        found["live_config"] = newest
    return found


def _upsert_item(conn: sqlite3.Connection, source: str, mod_id: str, name: str, version: str, changed_at: str) -> Tuple[str, str]:
    """Returns (old_version, new_version); old == '' on first sight."""
    key = f"{source}|{mod_id}"
    row = conn.execute("SELECT version FROM campaign_items WHERE kind=? AND key=?", (KIND, key)).fetchone()
    now = _now()
    if row is None:
        conn.execute("INSERT INTO campaign_items(kind, key, source, title, version, first_seen, changed_at, seen_at, status, detail_json) VALUES(?,?,?,?,?,?,?,?,'active',?)",
                     (KIND, key, source, name, version, now, changed_at or now, now, json.dumps({"mod_id": mod_id})))
        return "", version
    old = str(row[0] or "")
    if old != version:
        conn.execute("UPDATE campaign_items SET version=?, title=?, changed_at=?, seen_at=?, status='active' WHERE kind=? AND key=?",
                     (version, name, changed_at or now, now, KIND, key))
        conn.execute("INSERT INTO campaign_events(kind, item_key, source, at, what, old_value, new_value, detail_json) VALUES(?,?,?,?,?,?,?,?)",
                     (KIND, key, source, changed_at or now, "update", old, version, json.dumps({"mod_id": mod_id, "name": name})))
    else:
        conn.execute("UPDATE campaign_items SET title=?, seen_at=?, status='active' WHERE kind=? AND key=?", (name, now, KIND, key))
    return old, version


async def poll_server(db_path: Any, ports: Any, server: Dict[str, Any]) -> Dict[str, Any]:
    """Read one server's live mod list, each mod's installed version, and the boots since the last look.
    Returns what changed. Never raises; a server that cannot be read says so in its summary."""
    root = str(server["root"])
    label = str(server.get("label") or root)
    where = await resolve_server(ports, server)
    if not where["live_config"] or not where["addons_dir"]:
        missing = "the live config" if not where["live_config"] else "the profile's addons folder"
        summary = (f"{label}: could not find {missing} -- no mods-gproj-last-run.log under {root} (the start script writes it; this root's "
                   f"SCRIPTS_PATH may point at another folder) or the drive is not mapped and readable")
        with _conn(db_path) as conn:
            conn.execute("UPDATE mod_servers SET last_poll=?, last_summary=? WHERE root=?", (_now(), summary[:400], root))
        return {"ok": False, "server": label, "summary": summary, "updates": [], "boots": []}
    cfg = _json_or_none(await _fetch_text(ports, where["live_config"], 2 * 1024 * 1024)) or {}
    live_mods = mods_from_config(cfg)
    live_ids = {m["id"] for m in live_mods}
    addon_dirs = [e for e in await _scan(ports, where["addons_dir"]) if e.get("is_dir")]
    updates: List[Dict[str, Any]] = []
    seen_ids = set()
    with _conn(db_path) as conn:
        for e in addon_dirs:
            name, mod_id = parse_addon_dir(str(e.get("name") or ""))
            if not mod_id or (live_ids and mod_id.upper() not in live_ids):
                continue
            seen_ids.add(mod_id.upper())
            data = _json_or_none(await _fetch_text(ports, str(e.get("path") or "") + "\\ServerData.json", 64 * 1024)) or {}
            rev = data.get("revision") if isinstance(data.get("revision"), dict) else {}
            version = str(rev.get("version") or "") or "?"
            title = str(data.get("name") or name)
            old, new = _upsert_item(conn, label, mod_id.upper(), title, version, str(e.get("mtime") or ""))
            if old and old != new:
                updates.append({"mod_id": mod_id.upper(), "name": title, "old": old, "new": new, "at": str(e.get("mtime") or "")})
        for m in live_mods:      # listed in the config but not on disk yet: the server has not pulled it
            if m["id"] not in seen_ids:
                _upsert_item(conn, label, m["id"], m["name"], "not downloaded", "")
        # boots
        boots: List[Dict[str, Any]] = []
        log_dirs = sorted((e for e in await _scan(ports, where["logs_dir"]) if e.get("is_dir") and boot_stamp(str(e.get("name") or ""))),
                          key=_entry_name, reverse=True)[:MAX_BOOTS_PER_POLL]
        known = {str(r[0]) for r in conn.execute("SELECT ref FROM campaign_outcomes WHERE kind=? AND source=?", (KIND, label)).fetchall()}
        first_look = not known
        prev = conn.execute("SELECT evidence_json FROM campaign_outcomes WHERE kind=? AND source=? ORDER BY at DESC LIMIT 1", (KIND, label)).fetchone()
        baseline = (_json_or_none(str(prev[0] or "")) or {}).get("script_errors") if prev else None
        patterns = alarm_patterns(db_path)
        for e in reversed(log_dirs):
            ref = str(e.get("name") or "")
            if ref in known:
                continue
            text = await _fetch_text(ports, str(e.get("path") or "") + "\\console.log")
            if not text:
                continue
            age_min = _age_minutes(str(e.get("mtime") or ""))
            verdict = classify_boot(text, patterns, still_writing=age_min < RUNNING_GRACE_MINUTES,
                                    baseline_errors=int(baseline) if isinstance(baseline, int) else None)
            if verdict["outcome"] == "starting":
                continue           # come back next tick
            baseline = verdict["script_errors"]
            started = boot_started_utc(text, str(e.get("mtime") or ""))
            since = conn.execute("SELECT item_key, old_value, new_value, detail_json FROM campaign_events WHERE kind=? AND source=? AND what='update' AND at <= ? "
                                 "AND at > COALESCE((SELECT MAX(at) FROM campaign_outcomes WHERE kind=? AND source=?), '')",
                                 (KIND, label, started, KIND, label)).fetchall()
            evidence = {"script_errors": verdict["script_errors"], "script_warnings": verdict["script_warnings"], "alarms": verdict["alarms"][:8],
                        "online": verdict["online"],
                        "updates_before": [{"key": r[0], "old": r[1], "new": r[2], "name": str((_json_or_none(r[3] or "") or {}).get("name") or r[0].split("|")[-1])} for r in since]}
            conn.execute("INSERT OR IGNORE INTO campaign_outcomes(kind, source, ref, at, outcome, severity, evidence_json) VALUES(?,?,?,?,?,?,?)",
                         (KIND, label, ref, started or _now(), verdict["outcome"], int(verdict["severity"]), json.dumps(evidence)))
            boots.append({"ref": ref, "outcome": verdict["outcome"], "severity": verdict["severity"], "updates_before": evidence["updates_before"],
                          "alarms": verdict["alarms"][:3], "script_errors": verdict["script_errors"]})
        summary = _poll_summary(label, len(live_mods), updates, boots)
        conn.execute("UPDATE mod_servers SET live_config=?, addons_dir=?, logs_dir=?, last_poll=?, last_summary=? WHERE root=?",
                     (where["live_config"], where["addons_dir"], where["logs_dir"], _now(), summary[:400], root))
    return {"ok": True, "server": label, "summary": summary, "updates": updates, "boots": boots, "mods": len(live_mods), "first_look": first_look}


def _entry_name(e: Dict[str, Any]) -> str:
    return str(e.get("name") or "")


def _age_minutes(iso: str) -> float:
    try:
        t = time.strptime(str(iso or "")[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return 1e9
    return max(0.0, (time.time() - calendar.timegm(t)) / 60.0)


def boot_started_utc(text: str, fallback: str) -> str:
    """The console.log's own first line: 'started at 2026-09-27 20:21:39 (2026-09-28 03:21:39 UTC)' -> ISO UTC,
    the same clock as the folder mtimes folder_scan reports. Falls back to the log folder's mtime."""
    m = _STARTED_RE.search(str(text or "")[:2000])
    return f"{m.group(1)}T{m.group(2)}Z" if m else str(fallback or "")


def _poll_summary(label: str, n_mods: int, updates: List[Dict[str, Any]], boots: List[Dict[str, Any]]) -> str:
    bits = [f"{label}: {n_mods} mod(s) live"]
    if updates:
        bits.append("updated: " + ", ".join(f"{u['name']} {u['old']}→{u['new']}" for u in updates[:6]))
    if boots:
        bits.append("boots: " + ", ".join(f"{b['ref'][5:]} {b['outcome']}" for b in boots[:4]))
    return "; ".join(bits)


# ------------------------------------------------------------------------- the whole watch, scheduled
async def poll_all(db_path: Any, ports: Any) -> Dict[str, Any]:
    servers = list_servers(db_path)
    if not servers:
        return {"ok": True, "summary": "No Arma servers are being watched. Say \"watch my arma server at M:\\A_ArmaReforger_Server\".", "results": []}
    results = []
    notify_bits: List[str] = []
    for s in servers:
        out = await poll_server(db_path, ports, s)
        results.append(out)
        for b in ([] if out.get("first_look") else out.get("boots", [])):     # the first look is a baseline, not news
            if int(b.get("severity") or 0) >= SEVERITY["errors"] or b.get("alarms"):
                why = ", ".join(f"{u.get('name') or u['key'].split('|')[-1]} {u['old']}→{u['new']}" for u in b.get("updates_before", [])[:3]) or "no mod updates since the previous boot"
                notify_bits.append(f"{out['server']}: boot {b['ref'][5:]} {b['outcome']}" + (f" — after {why}" if why else ""))
                ledger.tray_open(db_path, "check_failed", f"Arma {out['server']}: {b['outcome']} boot", detail=(", ".join(b.get("alarms") or []) or why)[:300],
                                 say="what changed on my arma servers", source="mod_watch")
        if out.get("updates"):
            ledger.record(db_path, source="mod_watch", action="mod.update", target=out["server"], ok=True,
                          summary=", ".join(f"{u['name']} {u['old']}→{u['new']}" for u in out["updates"])[:300])
    summary = " | ".join(str(r.get("summary") or "") for r in results)
    notify = "; ".join(notify_bits)[:400]
    return {"ok": all(bool(r.get("ok")) for r in results), "summary": summary, "results": results, "notify": notify}


async def watch_scheduled(ports: Any, event: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    db = getattr(ports, "db_path", "") or ""
    if not db:
        return {"ok": False, "summary": "No memory database is configured."}
    out = await poll_all(db, ports)
    return {"ok": bool(out.get("ok")), "summary": str(out.get("summary") or ""), "notify": str(out.get("notify") or "")}


# ------------------------------------------------------------------------- what the owner asks
def recent_changes(db_path: Any, hours: float = 24.0 * 7) -> Dict[str, Any]:
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours * 3600.0))
    with _conn(db_path) as conn:
        events = [dict(zip(("item_key", "source", "at", "old", "new", "detail"), r)) for r in conn.execute(
            "SELECT item_key, source, at, old_value, new_value, detail_json FROM campaign_events WHERE kind=? AND at >= ? ORDER BY at DESC LIMIT 40", (KIND, since)).fetchall()]
        boots = [dict(zip(("source", "ref", "at", "outcome", "severity", "evidence"), r)) for r in conn.execute(
            "SELECT source, ref, at, outcome, severity, evidence_json FROM campaign_outcomes WHERE kind=? AND at >= ? ORDER BY at DESC LIMIT 40", (KIND, since)).fetchall()]
        items = conn.execute("SELECT COUNT(*) FROM campaign_items WHERE kind=? AND status='active'", (KIND,)).fetchone()[0]
    for e in events:
        d = _json_or_none(e.pop("detail") or "") or {}
        e["name"] = str(d.get("name") or e["item_key"].split("|")[-1])
    for b in boots:
        b["evidence"] = _json_or_none(b.pop("evidence") or "") or {}
    return {"hours": hours, "events": events, "boots": boots, "items": int(items), "servers": list_servers(db_path)}


def risk_table(db_path: Any) -> List[Dict[str, Any]]:
    """Per mod: how many updates were followed by a bad first boot versus a clean one. The taste."""
    with _conn(db_path) as conn:
        rows = conn.execute("SELECT source, evidence_json, severity, outcome FROM campaign_outcomes WHERE kind=?", (KIND,)).fetchall()
        names = {str(r[0]): str(r[1] or "") for r in conn.execute("SELECT key, title FROM campaign_items WHERE kind=?", (KIND,)).fetchall()}
    tally: Dict[str, Dict[str, Any]] = {}
    for source, evidence_json, severity, outcome in rows:
        ev = _json_or_none(evidence_json or "") or {}
        for u in ev.get("updates_before") or []:
            key = str(u.get("key") or "")
            t = tally.setdefault(key, {"key": key, "name": names.get(key, key.split("|")[-1]), "updates": 0, "bad": 0, "clean": 0, "worst": ""})
            t["updates"] += 1
            if int(severity or 0) >= SEVERITY["errors"]:
                t["bad"] += 1
                if SEVERITY.get(str(t["worst"]), -1) < int(severity or 0):
                    t["worst"] = str(outcome)
            else:
                t["clean"] += 1
    out = list(tally.values())
    out.sort(key=_risk_key)
    return out


def _risk_key(t: Dict[str, Any]) -> Tuple[float, int]:
    return (-(t["bad"] / max(1, t["updates"])), -t["bad"])


def render_changes(rep: Dict[str, Any]) -> str:
    days = int(rep["hours"] // 24) or 1
    if not rep["servers"]:
        return "No Arma servers are being watched. Say \"watch my arma server at M:\\A_ArmaReforger_Server\" (one per server root)."
    lines = [f"Arma servers watched: " + ", ".join(f"{s['label']}" + (f" (last look {str(s['last_poll'])[:16].replace('T', ' ')} UTC)" if s.get("last_poll") else " (not looked yet)") for s in rep["servers"])
             + f"; {rep['items']} mod(s) tracked."]
    if rep["events"]:
        lines.append(f"Mod updates, last {days} day(s):")
        for e in rep["events"][:12]:
            lines.append(f"- {e['source']}: {e['name']} {e['old']} → {e['new']} ({str(e['at'])[:16].replace('T', ' ')})")
    else:
        lines.append(f"No mod updates in the last {days} day(s).")
    if rep["boots"]:
        lines.append("Boots:")
        for b in rep["boots"][:10]:
            ev = b.get("evidence") or {}
            after = ", ".join(f"{u.get('name') or u['key'].split('|')[-1]} {u['old']}→{u['new']}" for u in (ev.get("updates_before") or [])[:3])
            line = f"- {b['source']} {b['ref'][5:]}: {b['outcome']}"
            if ev.get("script_errors"):
                line += f" ({ev['script_errors']} script error(s)" + (", the usual" if b["outcome"] == "clean" else "") + ")"
            if ev.get("alarms"):
                line += f" — ALARM: {ev['alarms'][0][:100]}"
            if after:
                line += f" — after {after}"
            lines.append(line)
    return "\n".join(lines)


def render_risk(rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return "No boot has followed a mod update yet, so there is nothing to blame. Keep watching; the table fills in as updates arrive."
    lines = ["Which mods break the server (first boot after each update):"]
    for t in rows[:12]:
        lines.append(f"- {t['name']}: {t['updates']} update(s) → {t['bad']} bad boot(s), {t['clean']} clean" + (f" (worst: {t['worst']})" if t["worst"] else ""))
    return "\n".join(lines)


# ------------------------------------------------------------------------- recognising the request
_ARMA_RE = re.compile(r"\b(arma|reforger|game server|mod (updates?|list)|mods)\b", re.I)
_WATCH_RE = re.compile(r"\bwatch\b.{0,30}\b(arma|reforger|game server|server)\b.{0,40}?\b(at|in|under)\s+(?P<root>[A-Za-z]:\\[^\s\"']+)", re.I)
_WATCH_SIMPLE_RE = re.compile(r"\bwatch\s+(?:my\s+)?(arma|reforger)\s+servers?\b", re.I)
_UNWATCH_RE = re.compile(r"\b(stop watching|unwatch|forget)\b.{0,30}\b(arma|reforger|server)\b(?:.{0,40}?\b(?:at|in|under)\s+(?P<root>[A-Za-z]:\\[^\s\"']+))?", re.I)
_CHANGES_RE = re.compile(r"\b(what changed on my (arma|reforger|game) servers?|arma (mod )?updates?|mod updates? on my servers?|"
                         r"what updated on (my|the) (arma|reforger|game) servers?|how are my (arma|reforger|game) servers?|check (my )?(arma|reforger|game) servers?)\b", re.I)
_RISK_RE = re.compile(r"\b(which mods? (break|broke|crash|crashed) (my|the) server|mod risk|which mods? (are|is) risky|blame the mods?)\b", re.I)
_ALARM_RE = re.compile(r"\btreat\s+['\"](?P<pat>[^'\"]{2,120})['\"]\s+as an? alarm\b", re.I)
_SCHEDULE_RE = re.compile(r"\b(every|each|hourly|daily|nightly|on a schedule|at \d)\b", re.I)


def parse_mod_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 240:
        return None
    m = _ALARM_RE.search(text)
    if m and (_ARMA_RE.search(text) or "log" in text.lower() or "boot" in text.lower()):
        return {"action": "alarm", "pattern": m.group("pat")}
    if _SCHEDULE_RE.search(text):
        return None          # "check my arma servers every hour" is the scheduler's
    m = _UNWATCH_RE.search(text)
    if m and _ARMA_RE.search(text):
        return {"action": "unwatch", "root": (m.group("root") or "").rstrip("\\")}
    m = _WATCH_RE.search(text)
    if m:
        return {"action": "watch", "root": m.group("root").rstrip("\\")}
    if _WATCH_SIMPLE_RE.search(text):
        return {"action": "watch", "root": ""}
    if _RISK_RE.search(text):
        return {"action": "risk"}
    if _CHANGES_RE.search(text):
        return {"action": "changes"}
    return None


def compile_mod_watch(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_mod_request(goal)
    if not parsed:
        return None
    tools = {str(t).lower() for t in (host_tools_set or set())}
    if parsed["action"] in ("watch", "changes") and not WATCH_TOOLS.issubset(tools):
        parsed = {"action": "unavailable", "tools": sorted(WATCH_TOOLS - tools)}
    return {"workflow": "mods.watch", "evidence": "captured", "terminal": True, "inputs": parsed,
            "steps": [{"tool": "__mod_watch__", "args": parsed}]}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    if not db:
        return {"key": "mod_watch", "ok": False, "result": {}, "public": {}, "summary": "No memory database is configured."}
    what = args.get("action")
    if what == "unavailable":
        msg = f"I can't read the servers' folders on this host: {', '.join(args.get('tools') or [])} is not enabled for the service."
        return {"key": "mod_watch", "ok": False, "result": {"unavailable": args.get("tools")}, "public": {"unavailable": args.get("tools")}, "summary": msg}
    if what == "alarm":
        add_alarm_pattern(db, str(args.get("pattern") or ""))
        pats = alarm_patterns(db)
        return {"key": "mod_watch", "ok": True, "result": {"patterns": len(pats)}, "public": {"patterns": len(pats)},
                "summary": f"Noted: a console line matching '{args.get('pattern')}' is an alarm (top severity) from now on. {len(pats)} pattern(s) in all."}
    if what == "watch":
        root = str(args.get("root") or "")
        if not root:
            servers = list_servers(db)
            if servers:
                return {"key": "mod_watch", "ok": True, "result": {"servers": len(servers)}, "public": {"servers": len(servers)},
                        "summary": "Already watching: " + ", ".join(s["root"] for s in servers) + ". Say \"watch my arma server at <root>\" to add one."}
            return {"key": "mod_watch", "ok": False, "result": {}, "public": {},
                    "summary": "Which server? Say \"watch my arma server at M:\\A_ArmaReforger_Server\" -- the folder that holds live\\ and the start script -- one per server."}
        added = add_server(db, root)
        out = await poll_server(db, ports, {**added, "live_config": "", "addons_dir": "", "logs_dir": ""})
        public = {"root": added["root"], "ok": bool(out.get("ok")), "mods": out.get("mods", 0)}
        msg = (f"Watching {added['root']} ({added['label']}). First look: {out.get('summary')}" if out.get("ok")
               else f"Added {added['root']}, but the first look failed: {out.get('summary')}")
        ledger.record(db, source="run", action="mods.watch", target=added["root"], ok=bool(out.get("ok")), summary=str(out.get("summary") or "")[:300], run_id=run_id)
        return {"key": "mod_watch", "ok": True, "result": public, "public": public, "summary": msg}
    if what == "unwatch":
        root = str(args.get("root") or "")
        if root:
            n = 1 if remove_server(db, root) else 0
        else:
            n = sum(1 for s in list_servers(db) if remove_server(db, s["root"]))
        return {"key": "mod_watch", "ok": True, "result": {"removed": n}, "public": {"removed": n},
                "summary": f"Stopped watching {n} server(s)." if n else "Nothing was being watched there."}
    if what == "risk":
        rows = risk_table(db)
        return {"key": "mod_watch", "ok": True, "result": {"mods": len(rows)}, "public": {"mods": len(rows)}, "summary": render_risk(rows)}
    # changes: look now, then report
    polled = await poll_all(db, ports)
    rep = recent_changes(db)
    public = {"servers": len(rep["servers"]), "updates": len(rep["events"]), "boots": len(rep["boots"]), "polled_ok": bool(polled.get("ok"))}
    return {"key": "mod_watch", "ok": True, "result": public, "public": public, "summary": render_changes(rep)}
