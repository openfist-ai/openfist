"""11fj.28 -- wishlist C5's last piece: a member's MAC kept at pairing, and "wake <member>".

At `install.py --join` the member sends its network cards' MACs (the one on the LAN first) with the join; the stack
keeps them with the member. "wake <name>" sends the magic packet from the stack's own PC (wake_on_lan, 11fj.8) to the
first one. A member that joined before has no MAC: the answer says to join it once more.
"""
import asyncio
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "host-control-agent"))
import fleet as F  # noqa: E402
import fleet_beacon as B  # noqa: E402


def test_the_member_reads_its_own_macs():
    win = '"Ethernet","Intel(R) Ethernet","9C-6B-00-12-34-56","\\\\Device\\\\Tcpip_{X}"\n"Wi-Fi","Intel Wi-Fi","Media disconnected","Media disconnected"\n'
    assert B.mac_addresses(lambda argv: win) == ["9c:6b:00:12:34:56"] if B.os.name == "nt" else True
    mac_out = "en0: flags=8863\n\tether a4:83:e7:01:02:03\nlo0: flags=8049\n"
    if B.platform.system() == "Darwin":
        assert B.mac_addresses(lambda argv: mac_out) == ["a4:83:e7:01:02:03"]
    assert isinstance(B.mac_addresses(), list)


def test_macs_are_cleaned_and_kept_with_the_member(tmp_path):
    db = str(tmp_path / "m.db")
    assert F.clean_macs(["9C-6B-00-12-34-56", "nonsense", "9c:6b:00:12:34:56", "a4:83:e7:01:02:03"]) == ["9c:6b:00:12:34:56", "a4:83:e7:01:02:03"]
    F.request_join("studio-pc", "192.168.1.60", "abc", "observe_only")
    code = F._PENDING["studio-pc"]["code"]
    res = F.confirm_join(db, "studio-pc", code, "192.168.1.60", "k" * 32, 8091, "observe_only", macs=["9c:6b:00:12:34:56"])
    assert res["ok"] and res["member"]["mac"] == "9c:6b:00:12:34:56" and "api_key" not in res["member"]


def test_wake_by_name_sends_the_packet_to_the_kept_mac(tmp_path):
    db = str(tmp_path / "m.db")
    F.upsert(db, "studio-pc", "192.168.1.60", 8091, "k" * 32, "observe_only")
    sent = []

    async def execute_tool(*, tool, args, timeout_seconds):
        sent.append((tool, args))
        return {"ok": True, "result": {"ok": True, "mac": args["mac"], "sent_to": "255.255.255.255:9"}}
    ports = SimpleNamespace(db_path=db, execute_tool=execute_tool)
    out = asyncio.run(F.run_step({"args": F.parse_request("wake studio-pc")}, {}, run_id="1", ports=ports))
    assert not out["ok"] and "join" in out["summary"] and sent == [], "a member that joined before 11fj.28 has no MAC yet"
    F.set_mac(db, "studio-pc", ["9c:6b:00:12:34:56"])
    out = asyncio.run(F.run_step({"args": F.parse_request("wake up studio-pc")}, {}, run_id="1", ports=ports))
    assert out["ok"] and sent == [("wake_on_lan", {"mac": "9c:6b:00:12:34:56"})] and out["summary"].startswith("Sent the wake-up to studio-pc")
    out = asyncio.run(F.run_step({"args": F.parse_request("wake nobody-here")}, {}, run_id="1", ports=ports))
    assert not out["ok"] and out["summary"].startswith("No member called nobody-here")


def test_the_words_and_the_installer():
    assert F.parse_request("wake up the machine studio-pc") == {"action": "wake", "name": "studio-pc"}
    for other in ("wake me up", "wake up", "turn on bluetooth", "wake me at 7"):
        assert (F.parse_request(other) or {}).get("action") != "wake", other
    src = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")
    assert "my_macs = fleet_beacon.mac_addresses()" in src and '"mac": my_macs' in src
