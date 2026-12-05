"""net_probe.py -- 11ds: the measurements behind "is my internet working", read-only (PLAN 10ak, pilot P2).

The 2026-10-29 outage was diagnosed by hand: ping the router, ping the internet by number, look a name up through
the PC's own DNS and through a public resolver, notice that google.com came back as a PRIVATE address (a modem
answering lookups itself), and see which path the PC's traffic really takes (that PC sends its internet through a
VPN). This module takes those measurements in one call so the service can read them with code, not improvisation.

What it touches, and nothing else:
  * the default gateway (ping), found from the routing table;
  * the public resolvers in OPENFIST_NET_PROBE_RESOLVERS (ping + one DNS query each) -- default 1.1.1.1, 8.8.8.8;
  * the names in OPENFIST_NET_PROBE_NAMES (looked up through the system and through those resolvers) -- default
    google.com, cloudflare.com. A caller cannot add a name or a resolver: names chosen by a caller would be a way
    to carry data out in DNS queries, so anything not on the lists is dropped;
  * optionally the first hops toward the first resolver (traceroute), which shows a second router or modem;
  * the gateway's own DNS for reverse lookups of LAN addresses (`neighbors`), which never leaves the LAN.
Every child process goes through quiet_spawn (no console window flashes).
"""
from __future__ import annotations

import ipaddress
import os
import platform
import random
import re
import socket
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

from quiet_spawn import quiet_run

Runner = Callable[[List[str], float], str]

VPN_HINT_RE = re.compile(r"\b(?:tap|tun|wintun|wireguard|wg\d*|vpn|private internet access|openvpn|tailscale|zerotier|"
                         r"anyconnect|nordlynx|mullvad|proton|forticlient|globalprotect|pangp|ppp|utun\d*)\b", re.I)
_TIME_RE = re.compile(r"time\s*[=<]\s*([\d.]+)\s*ms", re.I)


def _env_list(key: str, default: str) -> List[str]:
    return [x.strip() for x in str(os.getenv(key, default) or default).split(",") if x.strip()]


def resolvers() -> List[str]:
    out = []
    for r in _env_list("OPENFIST_NET_PROBE_RESOLVERS", "1.1.1.1,8.8.8.8"):
        try:
            ipaddress.IPv4Address(r)
            out.append(r)
        except ValueError:
            continue
    return out[:3]


def probe_names() -> List[str]:
    return [n.lower() for n in _env_list("OPENFIST_NET_PROBE_NAMES", "google.com,cloudflare.com")
            if re.fullmatch(r"[a-z0-9.-]{3,80}", n.lower())][:3]


def is_windows() -> bool:
    return platform.system().lower() == "windows"


def _default_run(argv: List[str], timeout: float) -> str:
    try:
        r = quiet_run(argv, capture_output=True, text=True, timeout=timeout, errors="replace")
        return (r.stdout or "") + ("\n" + r.stderr if r.stderr else "")
    except Exception:  # noqa: BLE001 -- a missing tool or a timeout is "no answer"
        return ""


def is_private(ip: str) -> bool:
    """True for addresses that are never a public site's real address: RFC 1918, CGNAT 100.64/10, loopback,
    link-local, unspecified, reserved."""
    try:
        a = ipaddress.IPv4Address(str(ip))
    except ValueError:
        return False
    return bool(a.is_private or a.is_loopback or a.is_link_local or a.is_unspecified or a.is_reserved
                or a in ipaddress.IPv4Network("100.64.0.0/10"))


# ----------------------------------------------------------------------------------------------- parsing
def parse_ping_ms(text: str) -> Optional[float]:
    """The round trip of the first reply that is a real echo reply (a line with a TTL), else None.
    "Reply from 192.168.1.1: Destination host unreachable" has no TTL and is not an answer from the target."""
    for line in str(text or "").splitlines():
        if "ttl=" not in line.lower():
            continue
        if "<1ms" in line.replace(" ", "").lower():
            return 0.0
        m = _TIME_RE.search(line)
        if m:
            return float(m.group(1))
    return None


def parse_gateway(text: str, windows: bool) -> str:
    if windows:
        best: Tuple[int, str] = (1 << 30, "")
        for line in str(text or "").splitlines():
            cols = line.split()
            if len(cols) >= 5 and cols[0] == "0.0.0.0" and cols[1] == "0.0.0.0":
                try:
                    ipaddress.IPv4Address(cols[2])
                    metric = int(cols[4])
                except ValueError:
                    continue
                if metric < best[0]:
                    best = (metric, cols[2])
        return best[1]
    m = re.search(r"default via (\d+\.\d+\.\d+\.\d+)", str(text or "")) or re.search(r"gateway:\s*(\d+\.\d+\.\d+\.\d+)", str(text or ""))
    return m.group(1) if m else ""


def parse_adapters(text: str, windows: bool) -> List[Dict[str, Any]]:
    """[{name, description, ipv4: [..], dns: [..]}] from `ipconfig /all` (Windows) or `ip -o -4 addr` (Linux) or
    `ifconfig` (macOS)."""
    out: List[Dict[str, Any]] = []
    if windows:
        cur: Optional[Dict[str, Any]] = None
        in_dns = False
        for raw in str(text or "").splitlines():
            if raw and not raw.startswith(" ") and raw.rstrip().endswith(":") and "adapter" in raw.lower():
                cur = {"name": raw.split("adapter", 1)[1].strip().rstrip(":").strip(), "description": "", "ipv4": [], "dns": []}
                out.append(cur)
                in_dns = False
                continue
            if cur is None:
                continue
            line = raw.strip()
            key, _, val = line.partition(":")
            k = key.replace(".", "").strip().lower()
            if _ and k.startswith("description"):
                cur["description"] = val.strip()
                in_dns = False
            elif _ and k.startswith("ipv4 address"):
                m = re.search(r"(\d+\.\d+\.\d+\.\d+)", val)
                if m:
                    cur["ipv4"].append(m.group(1))
                in_dns = False
            elif _ and k.startswith("dns servers"):
                m = re.search(r"(\d+\.\d+\.\d+\.\d+)", val)
                if m:
                    cur["dns"].append(m.group(1))
                in_dns = True
            elif in_dns and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", line):
                cur["dns"].append(line)
            elif _:
                in_dns = False
        return out
    for line in str(text or "").splitlines():
        m = re.match(r"\s*\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)", line)
        if m:
            out.append({"name": m.group(1), "description": m.group(1), "ipv4": [m.group(2)], "dns": []})
    if not out:   # macOS ifconfig
        name = ""
        for line in str(text or "").splitlines():
            m = re.match(r"^(\S+?):\s+flags", line)
            if m:
                name = m.group(1)
                continue
            m = re.search(r"\binet (\d+\.\d+\.\d+\.\d+)", line)
            if m and name:
                out.append({"name": name, "description": name, "ipv4": [m.group(1)], "dns": []})
    return out


def parse_hops(text: str) -> List[Dict[str, Any]]:
    hops = []
    for line in str(text or "").splitlines():
        m = re.match(r"\s*(\d+)\s+(.*)$", line)
        if not m:
            continue
        n = int(m.group(1))
        ips = re.findall(r"(\d+\.\d+\.\d+\.\d+)", m.group(2))
        if n > 30:
            continue
        hops.append({"hop": n, "ip": ips[-1] if ips else ""})
    return hops


def parse_arp(text: str) -> List[Dict[str, str]]:
    out, seen = [], set()
    for line in str(text or "").splitlines():
        m = re.search(r"(\d+\.\d+\.\d+\.\d+)\D+?(([0-9a-f]{2}[:-]){5}[0-9a-f]{2})", line, re.I)
        if not m:
            continue
        ip, mac = m.group(1), m.group(2).lower().replace("-", ":")
        a = ipaddress.IPv4Address(ip)
        if a.is_multicast or ip.endswith(".255") or mac in ("ff:ff:ff:ff:ff:ff",) or mac.startswith("01:00:5e") or ip in seen:
            continue
        seen.add(ip)
        out.append({"ip": ip, "mac": mac})
    return out


# ----------------------------------------------------------------------------------------------- DNS, by hand
def _dns_name(name: str) -> bytes:
    return b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.strip(".").split(".")) + b"\x00"


def build_query(name: str, qtype: int = 1, qid: Optional[int] = None) -> bytes:
    qid = random.randint(0, 0xFFFF) if qid is None else qid
    return struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0) + _dns_name(name) + struct.pack(">HH", qtype, 1)


def _read_name(data: bytes, pos: int, depth: int = 0) -> Tuple[str, int]:
    labels, jumped, end = [], False, pos
    while depth < 20 and pos < len(data):
        n = data[pos]
        if n == 0:
            pos += 1
            break
        if n & 0xC0 == 0xC0:
            ptr = ((n & 0x3F) << 8) | data[pos + 1]
            if not jumped:
                end = pos + 2
            jumped = True
            pos, depth = ptr, depth + 1
            continue
        labels.append(data[pos + 1: pos + 1 + n].decode("ascii", "replace"))
        pos += 1 + n
    return ".".join(labels), (end if jumped else pos)


def parse_response(data: bytes, qid: int) -> Dict[str, Any]:
    """{rcode, a: [ipv4...], ptr: [names...]} from one DNS response; raises ValueError on garbage."""
    if len(data) < 12:
        raise ValueError("short answer")
    rid, flags, qd, an, _ns, _ar = struct.unpack(">HHHHHH", data[:12])
    if rid != qid:
        raise ValueError("answer to another question")
    pos = 12
    for _ in range(qd):
        _, pos = _read_name(data, pos)
        pos += 4
    a, ptr = [], []
    for _ in range(an):
        _, pos = _read_name(data, pos)
        rtype, _rclass, _ttl, rdlen = struct.unpack(">HHIH", data[pos: pos + 10])
        pos += 10
        rdata = data[pos: pos + rdlen]
        if rtype == 1 and rdlen == 4:
            a.append(socket.inet_ntoa(rdata))
        elif rtype == 12:
            ptr.append(_read_name(data, pos)[0])
        pos += rdlen
    return {"rcode": flags & 0x0F, "a": a, "ptr": ptr}


def dns_query(name: str, server: str, qtype: int = 1, timeout: float = 2.0) -> Dict[str, Any]:
    """One query to one server over UDP. {"answers": [...], "ms": n} or {"error": "..."}."""
    qid = random.randint(0, 0xFFFF)
    t0 = time.perf_counter()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            s.sendto(build_query(name, qtype, qid), (server, 53))
            data, _ = s.recvfrom(4096)
        r = parse_response(data, qid)
    except socket.timeout:
        return {"error": "no answer (timed out)"}
    except (OSError, ValueError, struct.error) as exc:
        return {"error": str(exc)[:120] or type(exc).__name__}
    if r["rcode"]:
        return {"error": {2: "server failure", 3: "no such name", 5: "refused"}.get(r["rcode"], f"error code {r['rcode']}"),
                "ms": round((time.perf_counter() - t0) * 1000, 1)}
    return {"answers": r["a"] if qtype == 1 else r["ptr"], "ms": round((time.perf_counter() - t0) * 1000, 1)}


def system_lookup(name: str, timeout: float = 3.0) -> Dict[str, Any]:
    t0 = time.perf_counter()
    ex = ThreadPoolExecutor(max_workers=1)
    fut = ex.submit(socket.getaddrinfo, name, 80, socket.AF_INET, socket.SOCK_STREAM)
    try:
        infos = fut.result(timeout=timeout)
    except Exception as exc:  # noqa: BLE001 -- gaierror, or a resolver that hangs (getaddrinfo has no timeout of its own)
        return {"error": "no answer (timed out)" if "timeout" in type(exc).__name__.lower() else (str(exc)[:120] or "lookup failed")}
    finally:
        ex.shutdown(wait=False)
    answers = sorted({i[4][0] for i in infos})
    return {"answers": answers, "ms": round((time.perf_counter() - t0) * 1000, 1)}


def source_ip_for(target: str) -> str:
    """The local address the OS would send from to reach `target` (a UDP connect sends nothing)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((target, 53))
            return s.getsockname()[0]
    except OSError:
        return ""


# ----------------------------------------------------------------------------------------------- the probe
def ping(host: str, run: Runner, timeout_ms: int = 1000) -> Optional[float]:
    argv = ["ping", "-n", "1", "-w", str(timeout_ms), host] if is_windows() else ["ping", "-c", "1", "-W", str(max(1, timeout_ms // 1000)), host]
    return parse_ping_ms(run(argv, timeout_ms / 1000.0 + 2))


def gateway(run: Runner) -> str:
    if is_windows():
        return parse_gateway(run(["route", "print", "-4", "0.0.0.0"], 8), True)
    text = run(["ip", "route", "show", "default"], 5) or run(["route", "-n", "get", "default"], 5)
    return parse_gateway(text, False)


def adapters(run: Runner) -> List[Dict[str, Any]]:
    if is_windows():
        return parse_adapters(run(["ipconfig", "/all"], 10), True)
    return parse_adapters(run(["ip", "-o", "-4", "addr", "show"], 5) or run(["ifconfig"], 5), False)


def _adapter_for(ip: str, ads: List[Dict[str, Any]]) -> Dict[str, Any]:
    return next((a for a in ads if ip and ip in a.get("ipv4", [])), {})


def probe(args: Optional[Dict[str, Any]] = None, run: Optional[Runner] = None) -> Dict[str, Any]:
    """One look at the path from this PC to the internet. Read-only; bounded by the lists at the top."""
    args = dict(args or {})
    run = run or _default_run
    public = bool(args.get("public", True))
    hops = max(0, min(int(args.get("hops", 0) or 0), 4))
    allowed = probe_names()
    names = [n for n in (args.get("names") or allowed) if str(n).lower() in allowed] or allowed
    targets = resolvers() if public else []
    t0 = time.perf_counter()
    gw = gateway(run)
    with ThreadPoolExecutor(max_workers=10) as ex:
        f_gw = ex.submit(ping, gw, run) if gw else None
        f_pings = {t: ex.submit(ping, t, run) for t in targets}
        f_sys = {n: ex.submit(system_lookup, n) for n in names}
        f_dir = {(n, t): ex.submit(dns_query, n, t) for n in names[:1] for t in targets[:1]}
        f_ads = ex.submit(adapters, run)
        hop_argv = (["tracert", "-d", "-h", str(hops), "-w", "500", targets[0]] if is_windows()
                    else ["traceroute", "-n", "-m", str(hops), "-w", "1", targets[0]]) if (hops and targets) else None
        f_hops = ex.submit(run, hop_argv, 4.0 * hops + 4) if hop_argv else None
        gw_ms = f_gw.result() if f_gw else None
        pings = [{"target": t, "ms": f.result()} for t, f in f_pings.items()]
        sys_lookups = [{"name": n, "via": "system", **f.result()} for n, f in f_sys.items()]
        direct = [{"name": n, "via": t, **f.result()} for (n, t), f in f_dir.items()]
        ads = f_ads.result()
        hop_list = parse_hops(f_hops.result()) if f_hops else []
    src_net = source_ip_for(targets[0]) if targets else source_ip_for("1.1.1.1")
    src_gw = source_ip_for(gw) if gw else ""
    net_ad, gw_ad = _adapter_for(src_net, ads), _adapter_for(src_gw, ads)
    tunnel = bool(src_net and src_gw and src_net != src_gw)
    hint = " ".join(str(net_ad.get(k) or "") for k in ("name", "description"))
    vpn = tunnel or bool(VPN_HINT_RE.search(hint))
    return {
        "ok": True,
        "platform": platform.system(),
        "gateway": {"ip": gw, "ping_ms": gw_ms},
        "route": {"source_ip": src_net, "adapter": net_ad.get("name", ""), "description": net_ad.get("description", ""),
                  "lan_source_ip": src_gw, "lan_adapter": gw_ad.get("name", ""), "vpn": vpn, "tunnel": tunnel},
        "dns_servers": list(dict.fromkeys((net_ad.get("dns") or []) + (gw_ad.get("dns") or []))),
        "pings": pings,
        "lookups": sys_lookups + direct,
        "hops": hop_list,
        "ms": round((time.perf_counter() - t0) * 1000),
    }


def neighbors(args: Optional[Dict[str, Any]] = None, run: Optional[Runner] = None) -> Dict[str, Any]:
    """The devices this PC has seen on the LAN (ARP table), named by the router's own DNS where it knows them.
    The reverse lookups go to the gateway only, so nothing about the LAN leaves it."""
    run = run or _default_run
    rows = parse_arp(run(["arp", "-a"], 10) if is_windows() else (run(["ip", "neigh"], 5) or run(["arp", "-an"], 5)))
    gw = gateway(run)
    lan = [r for r in rows if is_private(r["ip"])]
    if gw and bool((args or {}).get("names", True)):
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {r["ip"]: ex.submit(dns_query, ".".join(reversed(r["ip"].split("."))) + ".in-addr.arpa", gw, 12, 1.0) for r in lan[:64]}
            for r in lan:
                f = futs.get(r["ip"])
                ans = (f.result().get("answers") or []) if f else []
                r["name"] = str(ans[0]).rstrip(".") if ans else ""
    return {"ok": True, "gateway": gw, "devices": lan, "count": len(lan)}
