"""11ds -- the measurements behind "is my internet working" (host side, read-only).

2026-10-29: google.com came back as 10.0.0.1 on the game server (a modem answering lookups itself), and OpenFist's own
`ping google.com` would have called that "reachable". The PC that ran the diagnosis sends its internet through a VPN
(its DNS server and the second hop of a traceroute belong to the VPN). These tests hold the parsing to real output
shapes and the probe to its fixed targets.
"""
import socket
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host-control-agent"))
import net_probe as N  # noqa: E402

ROUTE_PRINT = """===========================================================================
IPv4 Route Table
===========================================================================
Active Routes:
Network Destination        Netmask          Gateway       Interface  Metric
          0.0.0.0          0.0.0.0      192.168.1.1     192.168.1.50     25
          0.0.0.0        128.0.0.0      10.12.0.1      10.12.0.9      1
          0.0.0.0          0.0.0.0      192.168.1.1     192.168.1.51     35
===========================================================================
Persistent Routes:
  Network Address          Netmask  Gateway Address  Metric
          0.0.0.0          0.0.0.0      192.168.1.1  Default
"""

IPCONFIG = """
Windows IP Configuration

   Host Name . . . . . . . . . . . . : PC1

Unknown adapter Local Area Connection:

   Description . . . . . . . . . . . : Private Internet Access Network Adapter
   IPv4 Address. . . . . . . . . . . : 10.12.0.9(Preferred)
   DNS Servers . . . . . . . . . . . : 10.8.0.1
                                       10.8.0.2

Ethernet adapter Ethernet 3:

   Description . . . . . . . . . . . : Intel(R) Ethernet Controller I225-V
   IPv4 Address. . . . . . . . . . . : 192.168.1.50(Preferred)
   Default Gateway . . . . . . . . . : 192.168.1.1
   DNS Servers . . . . . . . . . . . : 192.168.1.1
"""

TRACERT = """
Tracing route to 1.1.1.1 over a maximum of 3 hops

  1     *        *        *     Request timed out.
  2     3 ms     3 ms     3 ms  203.0.113.254
  3     4 ms     3 ms     3 ms  72.14.202.198

Trace complete.
"""


def test_the_lowest_metric_default_route_is_the_gateway_and_vpn_half_routes_are_not():
    assert N.parse_gateway(ROUTE_PRINT, True) == "192.168.1.1"
    assert N.parse_gateway("default via 10.0.0.1 dev eth0 proto dhcp", False) == "10.0.0.1"
    assert N.parse_gateway("   route to: default\n    gateway: 192.168.0.1\n", False) == "192.168.0.1"


@pytest.mark.parametrize("text,ms", [
    ("Reply from 192.168.1.1: bytes=32 time=2ms TTL=64", 2.0),
    ("Reply from 192.168.1.1: bytes=32 time<1ms TTL=64", 0.0),
    ("64 bytes from 1.1.1.1: icmp_seq=1 ttl=57 time=12.3 ms", 12.3),
    ("Reply from 192.168.1.1: Destination host unreachable.", None),     # the router answered for a dead target
    ("Request timed out.", None),
    ("", None),
])
def test_only_a_real_echo_reply_counts(text, ms):
    assert N.parse_ping_ms(text) == ms


def test_adapters_carry_their_description_addresses_and_dns():
    ads = N.parse_adapters(IPCONFIG, True)
    assert [a["name"] for a in ads] == ["Local Area Connection", "Ethernet 3"]
    assert ads[0]["description"] == "Private Internet Access Network Adapter" and ads[0]["ipv4"] == ["10.12.0.9"]
    assert ads[0]["dns"] == ["10.8.0.1", "10.8.0.2"] and ads[1]["dns"] == ["192.168.1.1"]
    assert N.VPN_HINT_RE.search(ads[0]["description"]) and not N.VPN_HINT_RE.search(ads[1]["description"])
    linux = N.parse_adapters("2: eth0    inet 192.168.1.20/24 brd ...\n5: wg0    inet 10.6.0.2/32 scope global wg0", False)
    assert [a["name"] for a in linux] == ["eth0", "wg0"] and N.VPN_HINT_RE.search("wg0")


def test_hops_and_arp():
    assert N.parse_hops(TRACERT) == [{"hop": 1, "ip": ""}, {"hop": 2, "ip": "203.0.113.254"}, {"hop": 3, "ip": "72.14.202.198"}]
    arp = """Interface: 192.168.1.50 --- 0x5
  Internet Address      Physical Address      Type
  192.168.1.1           f0-2f-74-aa-bb-cc     dynamic
  192.168.1.12          00-11-22-33-44-55     dynamic
  192.168.1.255         ff-ff-ff-ff-ff-ff     static
  224.0.0.22            01-00-5e-00-00-16     static
"""
    assert N.parse_arp(arp) == [{"ip": "192.168.1.1", "mac": "f0:2f:74:aa:bb:cc"}, {"ip": "192.168.1.12", "mac": "00:11:22:33:44:55"}]


@pytest.mark.parametrize("ip,private", [("10.0.0.1", True), ("192.168.1.1", True), ("100.64.3.4", True), ("172.20.0.1", True),
                                        ("127.0.0.1", True), ("169.254.1.1", True), ("142.250.69.206", False), ("1.1.1.1", False)])
def test_private_addresses(ip, private):
    assert N.is_private(ip) is private


def _answer(qid, name, ips):
    """A DNS response as a resolver would send it (question echoed, A records via a name pointer)."""
    q = N._dns_name(name) + struct.pack(">HH", 1, 1)
    body = b"".join(b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, 4) + socket.inet_aton(ip) for ip in ips)
    return struct.pack(">HHHHHH", qid, 0x8180, 1, len(ips), 0, 0) + q + body


def test_a_dns_answer_is_read_by_hand():
    q = N.build_query("google.com", 1, 0x1234)
    assert q[:2] == b"\x12\x34" and b"\x06google\x03com\x00" in q
    r = N.parse_response(_answer(0x1234, "google.com", ["142.250.69.206", "142.250.69.207"]), 0x1234)
    assert r == {"rcode": 0, "a": ["142.250.69.206", "142.250.69.207"], "ptr": []}
    with pytest.raises(ValueError):
        N.parse_response(_answer(0x9999, "google.com", ["1.2.3.4"]), 0x1234)        # an answer to another question


def test_the_probe_touches_only_its_own_targets(monkeypatch):
    """The gateway, the configured resolvers, the configured names. A name a caller adds is dropped: names chosen by a
    caller would be a way to carry data out in DNS queries."""
    monkeypatch.setattr(N, "is_windows", lambda: True)
    monkeypatch.setenv("OPENFIST_NET_PROBE_RESOLVERS", "1.1.1.1,8.8.8.8,not-an-ip")
    monkeypatch.setenv("OPENFIST_NET_PROBE_NAMES", "google.com")
    asked = []

    def run(argv, timeout):
        asked.append(argv)
        if argv[0] == "route":
            return ROUTE_PRINT
        if argv[0] == "ipconfig":
            return IPCONFIG
        if argv[0] == "ping":
            return {"192.168.1.1": "Reply from 192.168.1.1: bytes=32 time=2ms TTL=64"}.get(argv[-1], "Request timed out.")
        if argv[0] == "tracert":
            return TRACERT
        return ""
    lookups = []
    monkeypatch.setattr(N, "system_lookup", lambda name, timeout=3.0: lookups.append(("system", name)) or {"answers": ["10.0.0.1"], "ms": 3})
    monkeypatch.setattr(N, "dns_query", lambda name, server, qtype=1, timeout=2.0: lookups.append((server, name)) or {"error": "no answer (timed out)"})
    monkeypatch.setattr(N, "source_ip_for", lambda target: "10.12.0.9" if not target.startswith("192.168.") else "192.168.1.50")
    p = N.probe({"names": ["exfil.attacker.example", "google.com"], "hops": 3}, run=run)
    assert sorted(lookups) == [("1.1.1.1", "google.com"), ("system", "google.com")]
    pinged = sorted(a[-1] for a in asked if a[0] == "ping")
    assert pinged == ["1.1.1.1", "192.168.1.1", "8.8.8.8"]
    assert p["gateway"] == {"ip": "192.168.1.1", "ping_ms": 2.0}
    assert p["route"]["vpn"] and p["route"]["tunnel"] and p["route"]["description"] == "Private Internet Access Network Adapter"
    assert p["dns_servers"] == ["10.8.0.1", "10.8.0.2", "192.168.1.1"]
    assert p["pings"] == [{"target": "1.1.1.1", "ms": None}, {"target": "8.8.8.8", "ms": None}]
    assert p["hops"][1]["ip"] == "203.0.113.254" and ["tracert", "-d", "-h", "3", "-w", "500", "1.1.1.1"] in asked


def test_a_lan_only_probe_touches_nothing_outside(monkeypatch):
    monkeypatch.setattr(N, "is_windows", lambda: True)
    asked = []
    monkeypatch.setattr(N, "system_lookup", lambda name, timeout=3.0: {"answers": ["142.250.69.206"]})
    monkeypatch.setattr(N, "dns_query", lambda *a, **k: asked.append(("dns",) + a) or {})
    p = N.probe({"public": False}, run=lambda argv, t: asked.append(argv) or (ROUTE_PRINT if argv[0] == "route" else ""))
    assert [a for a in asked if a[0] in ("ping",)] == [["ping", "-n", "1", "-w", "1000", "192.168.1.1"]]
    assert not [a for a in asked if a[0] == "dns"] and p["pings"] == []


def test_neighbors_ask_only_the_gateway_for_names(monkeypatch):
    monkeypatch.setattr(N, "is_windows", lambda: True)
    servers = []
    monkeypatch.setattr(N, "dns_query", lambda name, server, qtype=1, timeout=2.0: servers.append((name, server, qtype)) or {"answers": ["router.lan."] if name.startswith("1.1.168") else []})
    arp = "  192.168.1.1           f0-2f-74-aa-bb-cc     dynamic\n  192.168.1.12          00-11-22-33-44-55     dynamic\n"
    out = N.neighbors({}, run=lambda argv, t: ROUTE_PRINT if argv[0] == "route" else arp)
    assert {s[1] for s in servers} == {"192.168.1.1"} and all(s[2] == 12 for s in servers)
    assert out["devices"][0] == {"ip": "192.168.1.1", "mac": "f0:2f:74:aa:bb:cc", "name": "router.lan"} and out["count"] == 2
