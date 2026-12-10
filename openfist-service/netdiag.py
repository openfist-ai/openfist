"""netdiag.py -- 11ds: "is my internet working", the internet watch, and the devices on the LAN (PLAN 10ak, pilots P1-P3).

The 2026-10-29 outage: the game server dropped every player at 22:26 because the house lost its internet at 22:22, and
nobody knew until the players were gone. The diagnosis afterwards was done by hand and taught three things:
  * a diagnosis is a ladder of checks whose MEANING is fixed -- router, internet by number, names through the PC's
    DNS, names straight to a public resolver, the path the traffic really takes. A 26B model improvising it runs the
    wrong check or believes the wrong answer: google.com came back as 10.0.0.1 (a modem answering lookups itself) and
    OpenFist's own `ping google.com` would have called that "reachable". So the host measures (net_probe) and this
    module decides what each result means, in code; the reply says what was checked and what it means, so the owner
    learns how it was diagnosed;
  * the PC that did the checking sends its internet through a VPN, which changes what every result means; the ladder
    says so instead of pretending the VPN is the house line;
  * an outage nobody watches is found by the players. "watch my internet" probes once a minute (two pings and one DNS
    query to the configured public resolvers -- its own record of every probe, an hourly line in the egress log),
    remembers every drop with its start and end, alerts after OPENFIST_NETWATCH_ALERT_MINUTES (2), says when it is back,
    and answers "how was my internet this week" -- the week-long record the outage write-up asked for.
"what's on my network" lists the devices this PC has seen (ARP), named by the router's own DNS, and remembers them, so
a new device is noticed. Nothing about any one house is in this file.
"""
from __future__ import annotations

import ipaddress
import os
import re
import sqlite3
import sqlite_conn
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import ledger
import scheduler
import triggers

WORKFLOW = "netdiag.manage"
UP = ("ok", "slow")
SLOW_MS = 150.0
KEEP_DAYS = 30
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS net_samples (at TEXT NOT NULL, verdict TEXT, gw_ms REAL, net_ms REAL, vpn INTEGER)",
    "CREATE INDEX IF NOT EXISTS net_samples_at ON net_samples(at)",
    """CREATE TABLE IF NOT EXISTS net_outages (id INTEGER PRIMARY KEY AUTOINCREMENT, started TEXT NOT NULL, ended TEXT DEFAULT '',
       verdict TEXT, headline TEXT DEFAULT '', samples INTEGER DEFAULT 0, alerted INTEGER DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS lan_devices (ip TEXT PRIMARY KEY, mac TEXT, name TEXT DEFAULT '', first_seen TEXT, last_seen TEXT)""",
)


def alert_minutes() -> float:
    try:
        return max(1.0, float(os.getenv("OPENFIST_NETWATCH_ALERT_MINUTES", "2") or 2))
    except ValueError:
        return 2.0


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s: str) -> datetime:
    return datetime.strptime(str(s), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=10)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    return conn


def is_private(ip: str) -> bool:
    try:
        a = ipaddress.IPv4Address(str(ip))
    except ValueError:
        return False
    return bool(a.is_private or a.is_loopback or a.is_link_local or a.is_unspecified or a.is_reserved
                or a in ipaddress.IPv4Network("100.64.0.0/10"))


def _ms(v: Any) -> str:
    return f"{float(v):.0f} ms" if isinstance(v, (int, float)) else "no answer"


# ============================================================================================ reading the probe
def _public(x: Dict[str, Any]) -> bool:
    """A lookup that got at least one real, public address."""
    return any(not is_private(a) for a in (x.get("answers") or []))


def _private_only(x: Dict[str, Any]) -> bool:
    """A lookup whose every answer is private: something on the LAN answered for a public name."""
    return bool(x.get("answers")) and all(is_private(a) for a in x["answers"])


def read_probe(p: Dict[str, Any]) -> Dict[str, Any]:
    """The ladder: what each measurement means, a verdict, and what to do. Pure; the owner reads `rungs`."""
    gw = p.get("gateway") or {}
    gw_ip, gw_ms = str(gw.get("ip") or ""), gw.get("ping_ms")
    route = p.get("route") or {}
    pings = [x for x in (p.get("pings") or []) if isinstance(x, dict)]
    answered = [x for x in pings if isinstance(x.get("ms"), (int, float))]
    net_ms = min((float(x["ms"]) for x in answered), default=None)
    looks = [x for x in (p.get("lookups") or []) if isinstance(x, dict)]
    sys_l = [x for x in looks if x.get("via") == "system"]
    dir_l = [x for x in looks if x.get("via") != "system"]
    sys_good = any(_public(x) for x in sys_l)
    sys_private = next((x for x in sys_l if _private_only(x)), None)
    dir_good = any(_public(x) for x in dir_l)
    vpn = bool(route.get("vpn"))
    vpn_name = str(route.get("description") or route.get("adapter") or "a VPN").strip()
    dns = ", ".join(p.get("dns_servers") or []) or "this PC's DNS"
    targets = ", ".join(str(x.get("target")) for x in pings)
    rungs: List[Dict[str, Any]] = []
    facts: Dict[str, Any] = {"gateway": gw_ip, "vpn": vpn, "vpn_name": vpn_name if vpn else "", "net_ms": net_ms, "gw_ms": gw_ms}

    if not gw_ip and not route.get("source_ip"):
        verdict = "no_network"
    elif gw_ms is None and net_ms is None and not sys_good:
        verdict = "router_down"
    elif pings and net_ms is None:
        verdict = "upstream_down" if sys_private else ("vpn_down" if vpn else "internet_down")
    elif sys_l and not sys_good:
        verdict = "dns_wrong" if sys_private else ("dns_broken" if dir_good else "dns_blocked")
    else:
        verdict = "slow" if (net_ms is not None and net_ms > SLOW_MS) else "ok"

    # --- the rungs, in the order a person would check
    if not gw_ip:
        rungs.append({"ok": False, "line": "This PC has no default route: it isn't connected to a network (cable, Wi-Fi, or its adapter has no address)."})
    elif gw_ms is not None:
        rungs.append({"ok": True, "line": f"Your router ({gw_ip}) answers in {_ms(gw_ms)}: this PC's link to it is fine."})
    elif net_ms is not None or sys_good:
        rungs.append({"ok": None, "line": f"Your router ({gw_ip}) doesn't answer pings. Some routers ignore them, and everything beyond it works, so that's fine."})
    else:
        rungs.append({"ok": False, "line": f"Your router ({gw_ip}) doesn't answer: the problem is between this PC and the router (cable, Wi-Fi) or the router itself."})
    if pings:
        if net_ms is not None:
            rungs.append({"ok": True, "line": f"The internet answers by number ({targets}: {_ms(net_ms)}): the line out of the house works."})
        else:
            rungs.append({"ok": False, "line": f"Nothing on the internet answers by number ({targets}): the connection past your router is down."})
    good = [x for x in sys_l[:3] if _public(x)]
    if good:
        named = "; ".join(f"{x.get('name')} is {', '.join((x.get('answers') or [])[:2])}" for x in good)
        rungs.append({"ok": True, "line": f"Names resolve through your DNS ({dns}): {named}."})
    for x in sys_l[:3]:
        ans = ", ".join((x.get("answers") or [])[:2])
        if _public(x):
            continue
        elif _private_only(x):
            rungs.append({"ok": False, "line": f"{x.get('name')} came back as {ans}, a private address. The real {x.get('name')} is never private, "
                                                "so a device on your network answered instead of the internet (often the modem, when its own connection is down)."})
        else:
            rungs.append({"ok": False, "line": f"{x.get('name')} doesn't resolve through your DNS ({dns}): {x.get('error') or 'no answer'}."})
    for x in dir_l[:1]:
        if _public(x):
            rungs.append({"ok": True, "line": f"The same lookup straight to {x.get('via')} works, so the internet's DNS is fine."})
        elif sys_good:
            rungs.append({"ok": None, "line": f"A lookup straight to {x.get('via')} got no answer: this network only lets its own DNS answer"
                                              + (" (VPNs do this)" if vpn else "") + ". Not a problem while your own DNS works."})
        else:
            rungs.append({"ok": False, "line": f"A lookup straight to {x.get('via')} got {x.get('error') or 'no answer'}."})
    if vpn:
        rungs.append({"ok": None, "line": f"This PC sends its internet traffic through {vpn_name} (a VPN), so these results describe the VPN's path. "
                                          "Your home line itself can differ: a device without the VPN tells them apart."})
    hops = [h for h in (p.get("hops") or []) if isinstance(h, dict) and h.get("ip")]
    second = next((h for h in hops if int(h.get("hop") or 0) >= 2 and is_private(str(h["ip"])) and h["ip"] != gw_ip), None)
    if second:
        facts["second_router"] = second["ip"]
        rungs.append({"ok": None, "line": f"Hop {second['hop']} is {second['ip']}, a private address: there's a second router or modem in front of yours. "
                                          "When the internet drops, that device is the first suspect."})

    headline, steps = {
        "ok": ("Your internet is working.", []),
        "slow": (f"Your internet is working, but slowly ({_ms(net_ms)} to the internet).", ["If it stays slow, restart the modem and router, then check with your provider."]),
        "no_network": ("This PC isn't connected to a network.", ["Check the cable or Wi-Fi on this PC."]),
        "router_down": ("This PC can't reach your router, or anything past it.", ["Check this PC's cable or Wi-Fi, then restart the router."]),
        "upstream_down": ("Your internet is down upstream of your router: the modem (or your provider) has lost the connection.",
                          ["Check whether other devices are offline too and whether your provider reports an outage.",
                           "Power-cycle the modem first, then the router about a minute later."]),
        "internet_down": ("Your router answers, but the internet doesn't: the connection is down past your router.",
                          ["Check whether other devices are offline too and whether your provider reports an outage.",
                           "Power-cycle the modem first, then the router about a minute later."]),
        "vpn_down": (f"Your router answers, but nothing on the internet does through {vpn_name}.",
                     ["Turn the VPN off for a moment, or try a device without it: if that works, the VPN is the problem."]),
        "dns_broken": ("The internet works, but name lookups through your DNS fail.",
                       [f"Set this PC's DNS to 1.1.1.1 and 8.8.8.8, or fix the DNS setting on your router (now {dns})."]),
        "dns_blocked": ("The internet works by number, but no name lookups work, not even straight to a public resolver.",
                        ["A firewall or the VPN is blocking DNS: check their settings."]),
        "dns_wrong": ("The internet works, but your DNS answers with wrong, private addresses.",
                      ["Something on your network answers lookups itself (a captive portal, a filter, the router's DNS): check the router's DNS setting."]),
    }[verdict]
    return {"verdict": verdict, "up": verdict in UP, "headline": headline, "rungs": rungs, "next": steps, "facts": facts}


def render(d: Dict[str, Any]) -> str:
    marks = {True: "✓", False: "✗", None: "•"}
    out = [d["headline"], ""] + [f"{marks[r['ok']]} {r['line']}" for r in d["rungs"]]
    if d["next"]:
        out += ["", "What to do:"] + [f"{i}. {s}" for i, s in enumerate(d["next"], 1)]
    return "\n".join(out)


async def _probe(ports: Any, args: Dict[str, Any], timeout: int = 40) -> Dict[str, Any]:
    raw = await ports.execute_tool(tool="net_probe", args=args, timeout_seconds=timeout)
    inner = ports.unwrap(raw) if getattr(ports, "unwrap", None) else raw
    inner = inner if isinstance(inner, dict) else {}
    if isinstance(inner.get("result"), dict) and "gateway" in inner["result"]:
        inner = inner["result"]
    return inner


def _egress(ports: Any, reason: str, n: int = 1) -> None:
    fn = getattr(ports, "record_egress", None)
    if not callable(fn):
        return
    try:
        fn(server=os.getenv("OPENFIST_NET_PROBE_RESOLVERS", "1.1.1.1,8.8.8.8"), tool="net_probe", url="", allowed=True,
           classification="internet", bytes=64 * n, received=0, reason=reason[:200], opt_in="netdiag")
    except Exception:  # noqa: BLE001
        pass


# ============================================================================================ the watch
def _record(db: Any, d: Dict[str, Any], at: datetime) -> None:
    f = d.get("facts") or {}
    with _conn(db) as conn:
        conn.execute("INSERT INTO net_samples(at, verdict, gw_ms, net_ms, vpn) VALUES(?,?,?,?,?)",
                     (_iso(at), d["verdict"], f.get("gw_ms"), f.get("net_ms"), 1 if f.get("vpn") else 0))


def _prune(db: Any, now: datetime) -> None:
    cut = _iso(now - timedelta(days=KEEP_DAYS))
    with _conn(db) as conn:
        conn.execute("DELETE FROM net_samples WHERE at < ?", (cut,))
        conn.execute("DELETE FROM net_outages WHERE ended != '' AND ended < ?", (cut,))


async def evaluate_internet(ports: Any, t: Dict[str, Any]) -> Tuple[bool, Dict[str, Any], Dict[str, Any], str]:
    """The trigger kind "internet": one probe a minute, every drop remembered, an alert once it has lasted, word when
    it is back. (fired, event, state, error)."""
    db = getattr(ports, "db_path", "") or ""
    state = dict(t.get("state") or {})
    now = _now()
    try:
        p = await _probe(ports, {"public": True}, 30)
    except Exception as exc:  # noqa: BLE001
        return False, {}, state, f"net_probe failed: {exc}"[:200]
    if not p.get("gateway") and not p.get("route"):
        return False, {}, state, str(p.get("error") or "net_probe gave no answer")[:200]
    d = read_probe(p)
    _record(db, d, now)
    hour = now.strftime("%Y%m%d%H")
    if state.get("hour") != hour:
        if state.get("hour"):
            _egress(ports, f"internet watch: {int(state.get('probes') or 0)} probes in the hour (2 pings and 1 DNS query each)", int(state.get("probes") or 0))
            _prune(db, now)
        state.update(hour=hour, probes=0)
    state["probes"] = int(state.get("probes") or 0) + 1
    if not d["up"]:
        with _conn(db) as conn:
            if not state.get("down_since"):
                cur = conn.execute("INSERT INTO net_outages(started, verdict, headline, samples) VALUES(?,?,?,1)", (_iso(now), d["verdict"], d["headline"]))
                state.update(down_since=_iso(now), outage=int(cur.lastrowid), alerted=False)
            else:
                conn.execute("UPDATE net_outages SET samples=samples+1, verdict=?, headline=? WHERE id=?", (d["verdict"], d["headline"], int(state.get("outage") or 0)))
        minutes = (now - _parse(state["down_since"])).total_seconds() / 60.0
        if minutes >= alert_minutes() - 0.05 and not state.get("alerted"):
            state["alerted"] = True
            with _conn(db) as conn:
                conn.execute("UPDATE net_outages SET alerted=1 WHERE id=?", (int(state.get("outage") or 0),))
            local = _local(_parse(state["down_since"]))
            text = f"Internet down since {local}: {d['headline']}"
            ledger.tray_open(str(db), "check_failed", "Your internet is down", detail=render(d)[:900], say="is my internet working", source="netdiag")
            return True, {"internet": "down", "verdict": d["verdict"], "text": text}, state, ""
        return False, {}, state, ""
    if state.get("down_since"):
        started = _parse(state["down_since"])
        minutes = max(1.0, round((now - started).total_seconds() / 60.0))
        with _conn(db) as conn:
            conn.execute("UPDATE net_outages SET ended=? WHERE id=?", (_iso(now), int(state.get("outage") or 0)))
        alerted = bool(state.get("alerted"))
        state.update(down_since=None, outage=None, alerted=False)
        if alerted:
            ledger.tray_resolve_source(str(db), "netdiag", "back up")
            text = f"Internet back after {minutes:.0f} min (down {_local(started)} to {_local(now)})."
            return True, {"internet": "up", "minutes": minutes, "text": text}, state, ""
    return False, {}, state, ""


def _local(dt: datetime) -> str:
    tz, _name = scheduler.configured_timezone()
    return dt.astimezone(tz).strftime("%a %H:%M")


def describe_internet(t: Dict[str, Any]) -> str:
    return "your internet goes down (checked once a minute) → tell you"


triggers.register_kind("internet", evaluate_internet, describe_internet)


# ============================================================================================ the record
_WINDOWS = (("last night", 0), ("yesterday", 1), ("today", 0), ("this week", 7), ("last week", 14), ("this month", 30))


def report(db: Any, words: str = "", now: Optional[datetime] = None) -> str:
    now = now or _now()
    tz, _ = scheduler.configured_timezone()
    low = str(words or "").lower()
    local_now = now.astimezone(tz)
    if "yesterday" in low:
        start = (local_now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        end, label = start + timedelta(days=1), "yesterday"
    elif "last night" in low:
        start = (local_now - timedelta(days=1)).replace(hour=18, minute=0, second=0, microsecond=0)
        end, label = start + timedelta(hours=14), "last night"
    elif "today" in low:
        start, end, label = local_now.replace(hour=0, minute=0, second=0, microsecond=0), local_now, "today"
    elif "month" in low:
        start, end, label = local_now - timedelta(days=30), local_now, "the last 30 days"
    else:
        start, end, label = local_now - timedelta(days=7), local_now, "the last 7 days"
    a, b = _iso(start), _iso(end)
    with _conn(db) as conn:
        n, up = conn.execute(f"SELECT count(*), sum(CASE WHEN verdict IN ({','.join('?' * len(UP))}) THEN 1 ELSE 0 END) FROM net_samples WHERE at >= ? AND at <= ?",
                             (*UP, a, b)).fetchone()
        rows = conn.execute("SELECT started, ended, verdict, headline FROM net_outages WHERE started < ? AND (ended = '' OR ended >= ?) ORDER BY started",
                            (b, a)).fetchall()
        first = conn.execute("SELECT min(at) FROM net_samples").fetchone()[0]
    watching = any(x["kind"] == "internet" for x in triggers.list_triggers(db))
    if not n:
        tail = "" if watching else " Say \"watch my internet\" and I'll check it once a minute from now on."
        return f"I have no record of your internet for {label}.{tail}"
    lines = [f"Your internet {label}: up {100.0 * (up or 0) / n:.1f}% of {n} checks (one a minute)."]
    if first and _parse(first) > start.astimezone(timezone.utc):
        lines[0] += f" My record starts {_parse(first).astimezone(tz).strftime('%a %b %d %H:%M')}."
    if not rows:
        lines.append("No drops.")
    else:
        long_ = [r for r in rows if not r[1] or (_parse(r[1]) - _parse(r[0])).total_seconds() >= alert_minutes() * 60]
        blips = len(rows) - len(long_)
        lines.append(f"{len(rows)} drop(s): {len(long_)} lasting {alert_minutes():.0f} minutes or more, {blips} shorter.")
        for s, e, verdict, headline in rows[-12:]:
            st = _parse(s).astimezone(tz)
            if e:
                mins = max(1, round((_parse(e) - _parse(s)).total_seconds() / 60.0))
                lines.append(f"- {st.strftime('%a %b %d %H:%M')}, {mins} min: {headline}")
            else:
                lines.append(f"- {st.strftime('%a %b %d %H:%M')}, still down: {headline}")
    if not watching:
        lines.append("I'm not watching it right now; say \"watch my internet\" to start again.")
    return "\n".join(lines)


# ============================================================================================ the LAN
def remember_devices(db: Any, devices: List[Dict[str, Any]], now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Upsert what was seen; returns the devices with `new` set for addresses never seen before."""
    at = _iso(now or _now())
    out = []
    with _conn(db) as conn:
        for d in devices:
            ip = str(d.get("ip") or "")
            if not ip:
                continue
            row = conn.execute("SELECT mac, name, first_seen FROM lan_devices WHERE ip=?", (ip,)).fetchone()
            name = str(d.get("name") or "") or (row[1] if row else "")
            if row:
                conn.execute("UPDATE lan_devices SET mac=?, name=?, last_seen=? WHERE ip=?", (d.get("mac") or row[0], name, at, ip))
            else:
                conn.execute("INSERT INTO lan_devices(ip, mac, name, first_seen, last_seen) VALUES(?,?,?,?,?)", (ip, d.get("mac") or "", name, at, at))
            out.append({**d, "name": name, "new": row is None, "first_seen": row[2] if row else at})
    return out


def _ip_key(d: Dict[str, Any]) -> Tuple[int, ...]:
    try:
        return tuple(int(x) for x in str(d["ip"]).split("."))
    except ValueError:
        return (999,)


def render_devices(gateway: str, devices: List[Dict[str, Any]], first_look: bool) -> str:
    lines = [f"{len(devices)} device(s) this PC has seen on your network recently:"]
    for d in sorted(devices, key=_ip_key):
        tag = " (your router)" if d["ip"] == gateway else ""
        new = " ← new since I last looked" if d.get("new") and not first_look else ""
        lines.append(f"- {d['ip']}{tag}: {d.get('name') or 'no name'} [{d.get('mac') or '?'}]{new}")
    lines.append("Names come from your router's own records; a device that sleeps may be missing until it talks again.")
    return "\n".join(lines)


# ============================================================================================ phrases
_DIAG_RE = re.compile(r"^(?:is|why is|why's|whats wrong with|what's wrong with|check|test|diagnose|troubleshoot)\b.{0,12}\b(?:my|the|our)?\s*"
                      r"(?:internet|network|connection|wi-?fi|dns)\b|^(?:my|the|our) (?:internet|connection|wi-?fi) (?:is |seems )?(?:down|out|broken|slow|not working|dead)\b"
                      r"|^(?:is )?(?:the )?internet (?:down|out|working)\b|^(?:am i|are we) (?:online|offline)\b", re.I)
_WATCH_RE = re.compile(r"\b(?:watch|monitor|keep an eye on|track)\b.{0,15}\b(?:my|the|our)?\s*(?:internet|connection|network)\b"
                       r"|\b(?:tell|alert|notify|ping|warn) me\b.{0,20}\b(?:when|if|whenever)\b.{0,20}\b(?:internet|connection|network)\b.{0,25}\b(?:down|drops?|out|fails?|dies)\b", re.I)
_STOP_RE = re.compile(r"\b(?:stop|quit|cancel|don'?t keep) (?:watching|monitoring|tracking)\b.{0,12}\b(?:my|the|our)?\s*(?:internet|connection|network)\b", re.I)
_REPORT_RE = re.compile(r"\bhow (?:was|has been|is|'s been) (?:my|the|our) (?:internet|connection)\b|\b(?:internet|connection) (?:history|outages?|report|uptime|drops)\b"
                        r"|\bhow (?:many times|often) (?:did|has) (?:my|the|our) (?:internet|connection) (?:drop|dropped|go down|gone down)\b|\bwhen did (?:my|the) internet (?:drop|go down)\b", re.I)
_LAN_RE = re.compile(r"\bwhat(?:'s| is) on my (?:home )?network\b|\b(?:list|show)(?: me)? (?:the |all )?devices on (?:my|the) network\b|\bwhat devices are on (?:my|the) network\b"
                     r"|\bscan my (?:home )?network\b|\bwho(?:'s| is) on my (?:wi-?fi|network)\b", re.I)


def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip().rstrip("?!. ")
    if not text or len(text) > 160:
        return None
    if _STOP_RE.search(text):
        return {"action": "unwatch"}
    if _WATCH_RE.search(text):
        return {"action": "watch"}
    if _REPORT_RE.search(text):
        return {"action": "report", "words": text}
    if _LAN_RE.search(text):
        return {"action": "lan"}
    if _DIAG_RE.search(text):
        return {"action": "diagnose"}
    return None


def compile_netdiag(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed, "steps": [{"tool": "__netdiag__", "args": parsed}]}


def _out(ok: bool, result: Dict[str, Any], summary: str) -> Dict[str, Any]:
    return {"key": "netdiag", "ok": ok, "result": result, "public": result, "summary": summary}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    what = args.get("action")
    if what == "watch":
        t = triggers.add_trigger(db, "internet", "internet", "notify", {})
        return _out(True, t, ("Watching your internet: I check once a minute (two pings and one DNS lookup to public resolvers), "
                              f"remember every drop, and tell you if one lasts {alert_minutes():.0f} minutes, and again when it's back. "
                              "Say \"how was my internet this week\" any time, or \"stop watching my internet\"."))
    if what == "unwatch":
        n = triggers.remove_trigger(db, "internet")
        return _out(True, {"removed": n}, "Stopped watching your internet; the record so far is kept." if n else "I wasn't watching your internet.")
    if what == "report":
        return _out(True, {}, report(db, str(args.get("words") or "")))
    if what == "lan":
        raw = await ports.execute_tool(tool="lan_neighbors", args={}, timeout_seconds=60)
        inner = ports.unwrap(raw) if getattr(ports, "unwrap", None) else raw
        inner = inner.get("result") if isinstance(inner, dict) and isinstance(inner.get("result"), dict) and "devices" in inner["result"] else inner
        if not isinstance(inner, dict) or not inner.get("ok", True) or "devices" not in inner:
            return _out(False, {}, f"I couldn't list the devices on your network: {(inner or {}).get('error') if isinstance(inner, dict) else 'no answer'}")
        with _conn(db) as conn:
            first_look = conn.execute("SELECT count(*) FROM lan_devices").fetchone()[0] == 0
        devs = remember_devices(db, list(inner.get("devices") or []))
        return _out(True, {"count": len(devs), "new": sum(1 for d in devs if d.get("new"))}, render_devices(str(inner.get("gateway") or ""), devs, first_look))
    # diagnose
    try:
        p = await _probe(ports, {"public": True, "hops": 3}, 60)
    except Exception as exc:  # noqa: BLE001
        return _out(False, {}, f"I couldn't run the network checks on this PC: {exc}")
    if not p.get("gateway") and not p.get("route"):
        return _out(False, {}, f"I couldn't run the network checks on this PC: {p.get('error') or p.get('detail') or 'no answer from the host agent'}")
    _egress(ports, "network check: pings and one DNS query to public resolvers, traceroute of 3 hops (the owner asked)")
    d = read_probe(p)
    if db:
        _record(db, d, _now())
    return _out(True, {"verdict": d["verdict"], "facts": d["facts"]}, render(d))
