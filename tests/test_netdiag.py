"""11ds -- "is my internet working" as a ladder whose meaning is code, the internet watch, the LAN's devices.

From the 2026-10-29 outage (PLAN 10ak): the game server dropped its players because the house lost its internet,
nobody knew for four minutes, and the diagnosis afterwards had to be done by hand. What these tests hold:
  * the ladder reads a probe the way the write-up did -- google.com answered as 10.0.0.1 with nothing on the internet
    answering is "down upstream of your router", never "reachable"; a VPN changes the verdict and is said;
  * the watch records every drop, alerts once after the configured minutes, says when it is back, and stays silent
    for a blip; it writes one egress line an hour, not one a minute;
  * the record answers "how was my internet this week" from its own rows;
  * the phrases route here and nowhere else, and nothing about any one house is in the code.
"""
import asyncio
import io
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import ledger as L  # noqa: E402
import netdiag as N  # noqa: E402
import triggers as T  # noqa: E402

SRC = io.open(REPO / "openfist-service" / "netdiag.py", encoding="utf-8").read()
MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()


@pytest.fixture(autouse=True)
def _utc(monkeypatch):
    monkeypatch.setenv("OPENFIST_TIMEZONE", "UTC")
    monkeypatch.delenv("OPENFIST_NETWATCH_ALERT_MINUTES", raising=False)
    T.register_kind("internet", N.evaluate_internet, N.describe_internet)   # this module's copy (another test may re-import the service)


def probe(*, gw="192.168.1.1", gw_ms=1.0, net_ms=(14.0, 15.0), sys_answers=("142.250.69.206",), sys_error="",
          direct_answers=("142.250.69.206",), direct_error="", vpn=False, hops=(), source="192.168.1.10"):
    pings = [{"target": "1.1.1.1", "ms": net_ms[0] if net_ms else None}, {"target": "8.8.8.8", "ms": net_ms[1] if net_ms else None}]
    sys_l = {"name": "google.com", "via": "system", "ms": 20}
    sys_l.update({"answers": list(sys_answers)} if sys_answers else {"error": sys_error or "timed out"})
    dir_l = {"name": "google.com", "via": "1.1.1.1", "ms": 25}
    dir_l.update({"answers": list(direct_answers)} if direct_answers else {"error": direct_error or "timed out"})
    return {"ok": True, "platform": "windows", "gateway": {"ip": gw, "ping_ms": gw_ms},
            "route": {"source_ip": source, "adapter": "Ethernet" if not vpn else "wgpia0",
                      "description": "Private Internet Access Network Adapter" if vpn else "Intel Ethernet", "vpn": vpn},
            "dns_servers": ["192.168.1.1"], "pings": pings, "lookups": [sys_l, dir_l], "hops": list(hops), "ms": 900}


# ============================================================================== the ladder
def test_a_healthy_line_is_ok_and_every_rung_says_what_it_checked():
    d = N.read_probe(probe())
    assert d["verdict"] == "ok" and d["up"]
    text = N.render(d)
    assert text.startswith("Your internet is working.")
    assert "✓ Your router (192.168.1.1) answers in 1 ms" in text
    assert "The internet answers by number (1.1.1.1, 8.8.8.8: 14 ms)" in text
    assert "google.com is 142.250.69.206" in text and "What to do" not in text


def test_the_outage_of_2026_10_29_google_as_the_modems_address_is_upstream_down_not_reachable():
    """The write-up's case: the router answered, google.com came back as 10.0.0.1, nothing public answered."""
    d = N.read_probe(probe(net_ms=None, sys_answers=("10.0.0.1",), direct_answers=()))
    assert d["verdict"] == "upstream_down" and not d["up"]
    text = N.render(d)
    assert "down upstream of your router" in text
    assert "came back as 10.0.0.1, a private address" in text
    assert "Power-cycle the modem first" in text
    assert "reachable" not in text.lower()


def test_internet_down_without_a_private_answer():
    d = N.read_probe(probe(net_ms=None, sys_answers=(), direct_answers=()))
    assert d["verdict"] == "internet_down"
    assert "Nothing on the internet answers by number" in N.render(d)


def test_a_vpn_changes_the_verdict_and_is_always_said():
    down = N.read_probe(probe(net_ms=None, sys_answers=(), direct_answers=(), vpn=True))
    assert down["verdict"] == "vpn_down"
    assert "Private Internet Access" in down["headline"] and "Turn the VPN off" in N.render(down)
    up = N.read_probe(probe(vpn=True))
    assert up["verdict"] == "ok" and up["facts"]["vpn"]
    assert "• This PC sends its internet traffic through Private Internet Access Network Adapter (a VPN)" in N.render(up)


@pytest.mark.parametrize("kw,verdict", [
    ({"sys_answers": (), "direct_answers": ("1.1.1.1",)}, "dns_broken"),
    ({"sys_answers": (), "direct_answers": ()}, "dns_blocked"),
    ({"sys_answers": ("192.168.1.1",)}, "dns_wrong"),
    ({"gw_ms": None, "net_ms": None, "sys_answers": (), "direct_answers": ()}, "router_down"),
    ({"gw": "", "source": "", "gw_ms": None, "net_ms": None, "sys_answers": (), "direct_answers": ()}, "no_network"),
    ({"net_ms": (320.0, 400.0)}, "slow"),
])
def test_each_verdict(kw, verdict):
    d = N.read_probe(probe(**kw))
    assert d["verdict"] == verdict, N.render(d)
    assert d["up"] == (verdict in ("ok", "slow"))
    assert d["headline"] and d["rungs"]


def test_the_10_30_live_answer_a_vpn_that_only_allows_its_own_dns_is_not_a_failure():
    """Live on desk-pc 2026-10-30: PIA answers names itself and drops lookups to 1.1.1.1."""
    p = probe(direct_answers=(), vpn=True)
    p["lookups"].insert(1, {"name": "cloudflare.com", "via": "system", "answers": ["104.16.132.229", "104.16.133.229"]})
    d = N.read_probe(p)
    text = N.render(d)
    assert d["verdict"] == "ok" and "✗" not in text
    assert "✓ Names resolve through your DNS (192.168.1.1): google.com is 142.250.69.206; cloudflare.com is 104.16.132.229, 104.16.133.229." in text
    assert "• A lookup straight to 1.1.1.1 got no answer: this network only lets its own DNS answer (VPNs do this)." in text


def test_a_router_that_ignores_pings_is_not_a_failure():
    d = N.read_probe(probe(gw_ms=None))
    assert d["verdict"] == "ok"
    assert "• Your router (192.168.1.1) doesn't answer pings" in N.render(d)


def test_a_second_private_hop_names_the_device_in_front_of_the_router():
    d = N.read_probe(probe(hops=[{"hop": 1, "ip": "192.168.1.1"}, {"hop": 2, "ip": "10.0.0.1"}, {"hop": 3, "ip": "68.86.1.1"}]))
    assert d["facts"]["second_router"] == "10.0.0.1"
    assert "Hop 2 is 10.0.0.1, a private address: there's a second router or modem" in N.render(d)


def test_cgnat_and_loopback_are_private():
    for ip in ("10.0.0.1", "192.168.1.1", "172.16.4.4", "100.64.0.1", "127.0.0.1", "169.254.3.3"):
        assert N.is_private(ip), ip
    for ip in ("142.250.69.206", "1.1.1.1", "8.8.8.8", "not-an-ip"):
        assert not N.is_private(ip), ip


# ============================================================================== the watch
class _Ports:
    def __init__(self, db, probes):
        self.db_path = str(db)
        self.probes = list(probes)
        self.calls, self.notes, self.egress = [], [], []

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, dict(args)))
        if tool == "net_probe":
            return {"ok": True, "result": self.probes.pop(0) if len(self.probes) > 1 else self.probes[0]}
        if tool == "notification_send":
            self.notes.append(args["body"])
            return {"ok": True, "result": {"ok": True}}
        if tool == "lan_neighbors":
            return {"ok": True, "result": {"ok": True, "gateway": "192.168.1.1", "devices": self.devices}}
        return {"ok": False, "error": "unknown"}

    def unwrap(self, raw):
        return raw.get("result") if isinstance(raw, dict) else raw

    def record_egress(self, **fields):
        self.egress.append(fields)


DOWN = probe(net_ms=None, sys_answers=("10.0.0.1",), direct_answers=())
UPP = probe()
T0 = datetime(2026, 10, 29, 22, 22, 10, tzinfo=timezone.utc)


def _run_minutes(monkeypatch, db, sequence, start=T0):
    """Poll the trigger once per minute through triggers.poll (the real ticker path) over a sequence of probes."""
    ports = _Ports(db, sequence)
    T.add_trigger(str(db), "internet", "internet", "notify", {})
    fired = []
    for i in range(len(sequence)):
        monkeypatch.setattr(N, "_now", lambda i=i: start + timedelta(minutes=i))
        fired += asyncio.run(T.poll(str(db), {"notify": T.notify_action}, ports))
    return ports, fired


def test_internet_is_a_trigger_kind_registered_by_netdiag_not_imported_by_triggers():
    assert "internet" in T.kinds()
    assert "import netdiag" not in io.open(REPO / "openfist-service" / "triggers.py", encoding="utf-8").read()
    t = T.add_trigger(":memory:", "internet", "internet", "notify", {})
    assert t["kind"] == "internet"
    assert "your internet goes down" in T.describe({"kind": "internet", "target": "internet", "action": "notify"})


def test_a_drop_alerts_once_after_two_minutes_and_says_when_it_is_back(tmp_path, monkeypatch):
    db = tmp_path / "m.db"
    ports, fired = _run_minutes(monkeypatch, db, [UPP, DOWN, DOWN, DOWN, DOWN, DOWN, UPP, UPP])
    assert [f["event"]["internet"] for f in fired] == ["down", "up"]
    assert len(ports.notes) == 2
    assert ports.notes[0].startswith("Internet down since Thu 22:23: Your internet is down upstream of your router")
    assert ports.notes[1] == "Internet back after 5 min (down Thu 22:23 to Thu 22:28)."
    with N._conn(db) as conn:
        rows = conn.execute("SELECT started, ended, verdict, samples, alerted FROM net_outages").fetchall()
        n = conn.execute("SELECT count(*) FROM net_samples").fetchone()[0]
    assert rows == [("2026-10-29T22:23:10Z", "2026-10-29T22:28:10Z", "upstream_down", 5, 1)]
    assert n == 8
    assert not L.tray_items(str(db))              # the tray item opened at the alert was closed when it came back
    assert all(c[0] in ("net_probe", "notification_send") for c in ports.calls)


def test_a_blip_is_recorded_but_never_announced(tmp_path, monkeypatch):
    db = tmp_path / "m.db"
    ports, fired = _run_minutes(monkeypatch, db, [UPP, DOWN, UPP, UPP])
    assert fired == [] and ports.notes == []
    with N._conn(db) as conn:
        assert conn.execute("SELECT count(*), sum(alerted) FROM net_outages WHERE ended != ''").fetchone() == (1, 0)


def test_the_alert_threshold_is_the_owners(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_NETWATCH_ALERT_MINUTES", "4")
    ports, fired = _run_minutes(monkeypatch, tmp_path / "m.db", [DOWN, DOWN, DOWN, DOWN, DOWN])
    assert len(fired) == 1 and "since Thu 22:22" in ports.notes[0]
    with N._conn(tmp_path / "m.db") as conn:
        assert conn.execute("SELECT samples FROM net_outages").fetchone()[0] == 5


def test_the_watch_writes_one_egress_line_an_hour_not_one_a_minute(tmp_path, monkeypatch):
    start = datetime(2026, 10, 30, 9, 57, 0, tzinfo=timezone.utc)
    ports, _ = _run_minutes(monkeypatch, tmp_path / "m.db", [UPP] * 6, start=start)
    assert len(ports.egress) == 1
    e = ports.egress[0]
    assert e["opt_in"] == "netdiag" and e["tool"] == "net_probe" and "3 probes in the hour" in e["reason"]


def test_a_probe_that_fails_is_an_error_on_the_trigger_not_an_outage(tmp_path, monkeypatch):
    db = tmp_path / "m.db"
    ports, fired = _run_minutes(monkeypatch, db, [{"ok": False, "error": "tool 'net_probe' is not in OPENFIST_HOST_CONTROL_ALLOWED_TOOLS"}])
    assert fired == []
    row = T.list_triggers(str(db))[0]
    assert "net_probe" in row["last_error"]
    with N._conn(db) as conn:
        assert conn.execute("SELECT count(*) FROM net_outages").fetchone()[0] == 0


def test_stop_watching_everything_includes_the_internet(tmp_path):
    db = str(tmp_path / "m.db")
    T.add_trigger(db, "internet", "internet", "notify", {})
    T.add_trigger(db, "gpu_idle", "gpu", "notify", {})
    r = asyncio.run(T.run_step({"args": {"action": "remove", "kind": "", "target": ""}}, {}, run_id="1", ports=_Ports(db, [UPP])))
    assert r["result"]["removed"] == 2


def test_notify_action_prefers_the_events_own_sentence():
    out = asyncio.run(T.notify_action(None, {"text": "Internet back after 3 min.", "minutes": 3}))
    assert out["notify"] == "Internet back after 3 min."
    gpu = asyncio.run(T.notify_action(None, {"minutes": 10}))
    assert gpu["notify"] == "The GPU has been idle for 10 minute(s)."


# ============================================================================== the record
def _seed(db, now):
    with N._conn(db) as conn:
        for i in range(600):
            at = now - timedelta(minutes=i)
            verdict = "upstream_down" if 100 <= i < 104 else ("internet_down" if i == 300 else "ok")
            conn.execute("INSERT INTO net_samples(at, verdict) VALUES(?,?)", (N._iso(at), verdict))
        conn.execute("INSERT INTO net_outages(started, ended, verdict, headline, samples, alerted) VALUES(?,?,?,?,4,1)",
                     (N._iso(now - timedelta(minutes=103)), N._iso(now - timedelta(minutes=99)), "upstream_down", "Your internet is down upstream of your router."))
        conn.execute("INSERT INTO net_outages(started, ended, verdict, headline, samples, alerted) VALUES(?,?,?,?,1,0)",
                     (N._iso(now - timedelta(minutes=300)), N._iso(now - timedelta(minutes=299)), "internet_down", "Your router answers, but the internet doesn't."))


def test_how_was_my_internet_this_week(tmp_path):
    db = str(tmp_path / "m.db")
    now = datetime(2026, 10, 30, 12, 0, 0, tzinfo=timezone.utc)
    _seed(db, now)
    text = N.report(db, "how was my internet this week", now)
    assert text.startswith("Your internet the last 7 days: up 99.2% of 600 checks (one a minute).")
    assert "My record starts Fri Oct 30 02:01." in text
    assert "2 drop(s): 1 lasting 2 minutes or more, 1 shorter." in text
    assert "- Fri Oct 30 10:17, 4 min: Your internet is down upstream of your router." in text
    assert "I'm not watching it right now" in text


def test_no_record_offers_the_watch(tmp_path):
    text = N.report(str(tmp_path / "m.db"), "how was my internet yesterday", datetime(2026, 10, 30, tzinfo=timezone.utc))
    assert text == 'I have no record of your internet for yesterday. Say "watch my internet" and I\'ll check it once a minute from now on.'


# ============================================================================== the LAN
def test_whats_on_my_network_remembers_devices_and_marks_new_ones(tmp_path):
    db = str(tmp_path / "m.db")
    ports = _Ports(db, [UPP])
    ports.devices = [{"ip": "192.168.1.1", "mac": "aa:bb:cc:00:00:01", "name": "router.lan"},
                     {"ip": "192.168.1.12", "mac": "aa:bb:cc:00:00:52", "name": ""}]
    wf = N.compile_netdiag("what's on my network?", set())
    first = asyncio.run(N.run_step(wf["steps"][0], wf, run_id="1", ports=ports))
    assert first["ok"] and "2 device(s)" in first["summary"] and "192.168.1.1 (your router): router.lan" in first["summary"]
    assert "new since" not in first["summary"]
    ports.devices = ports.devices + [{"ip": "192.168.1.77", "mac": "aa:bb:cc:00:00:77", "name": "phone.lan"}]
    second = asyncio.run(N.run_step(wf["steps"][0], wf, run_id="2", ports=ports))
    assert "- 192.168.1.77: phone.lan [aa:bb:cc:00:00:77] ← new since I last looked" in second["summary"]
    assert second["result"]["new"] == 1


# ============================================================================== asking
def test_diagnose_runs_one_probe_logs_its_egress_and_records_a_sample(tmp_path):
    db = str(tmp_path / "m.db")
    ports = _Ports(db, [DOWN])
    wf = N.compile_netdiag("is my internet working?", set())
    r = asyncio.run(N.run_step(wf["steps"][0], wf, run_id="1", ports=ports))
    assert r["ok"] and r["result"]["verdict"] == "upstream_down"
    assert ports.calls == [("net_probe", {"public": True, "hops": 3})]
    assert len(ports.egress) == 1 and ports.egress[0]["classification"] == "internet"
    with N._conn(db) as conn:
        assert conn.execute("SELECT verdict FROM net_samples").fetchall() == [("upstream_down",)]


def test_diagnose_without_the_host_tool_says_so(tmp_path):
    ports = _Ports(str(tmp_path / "m.db"), [{"ok": False, "error": "tool 'net_probe' is not in OPENFIST_HOST_CONTROL_ALLOWED_TOOLS"}])
    wf = N.compile_netdiag("why is my internet down", set())
    r = asyncio.run(N.run_step(wf["steps"][0], wf, run_id="1", ports=ports))
    assert not r["ok"] and "couldn't run the network checks" in r["summary"] and "net_probe" in r["summary"]


def test_watch_and_unwatch(tmp_path):
    db = str(tmp_path / "m.db")
    ports = _Ports(db, [UPP])
    for goal, expect in (("watch my internet", "Watching your internet"), ("stop watching my internet", "Stopped watching"),
                         ("stop watching my internet", "I wasn't watching")):
        wf = N.compile_netdiag(goal, set())
        r = asyncio.run(N.run_step(wf["steps"][0], wf, run_id="1", ports=ports))
        assert r["summary"].startswith(expect), (goal, r["summary"])


@pytest.mark.parametrize("goal,action", [
    ("is my internet working?", "diagnose"), ("Is my internet working", "diagnose"), ("why is my internet down", "diagnose"),
    ("is the internet down?", "diagnose"), ("my wifi is slow", "diagnose"), ("check my network", "diagnose"),
    ("diagnose my connection", "diagnose"), ("am I online", "diagnose"), ("test my dns", "diagnose"),
    ("watch my internet", "watch"), ("keep an eye on my connection", "watch"),
    ("tell me when the internet goes down", "watch"), ("alert me if my connection drops", "watch"),
    ("stop watching my internet", "unwatch"), ("how was my internet this week", "report"),
    ("how was my internet last night?", "report"), ("internet outages", "report"),
    ("what's on my network", "lan"), ("what devices are on my network?", "lan"), ("who's on my wifi", "lan"),
])
def test_phrases(goal, action):
    assert (N.parse_request(goal) or {}).get("action") == action


@pytest.mark.parametrize("goal", ["ping google.com", "is google.com reachable", "watch my downloads folder",
                                  "what's the network adapter speed in this pc and how do I change the MTU on Windows 11 for gaming",
                                  "tell me about the history of the internet", "open my network settings"])
def test_not_these(goal):
    assert N.parse_request(goal) is None


def test_wired_into_the_owner_workflows_before_the_web_and_file_paths():
    assert "import netdiag" in MAIN
    assert "netdiag.compile_netdiag(_og, host_tools_set)" in MAIN
    assert '"__netdiag__": netdiag.run_step' in MAIN
    assert "COPY netdiag.py /app/netdiag.py" in io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()


def test_the_diagnosis_tools_reach_the_host_but_are_never_planned_with():
    runner = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()
    assert 'OWNER_DIAGNOSIS_HOST_TOOLS = {"net_probe", "lan_neighbors", "file_tail", "event_log_read", "jobs_list", "gpu_users"}' in runner
    assert "| OWNER_DIAGNOSIS_HOST_TOOLS" in runner
    always = MAIN.split("ALWAYS_AVAILABLE_HOST_TOOLS")[1].split("\n")[0]
    for tool in ("net_probe", "lan_neighbors", "file_tail", "event_log_read", "jobs_list", "gpu_users"):
        assert tool not in always, tool


def test_nothing_about_one_house_is_in_the_code():
    for needle in ("192.168.1.", "desk-pc", "den-pc", "game-server-1", "10.8.0.1", "pia-client"):
        assert needle.lower() not in SRC.lower(), needle
