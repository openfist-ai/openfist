"""11ea -- the host agent writes down where it can be reached (2026-10-30).

Alex's Mac moved from 192.168.1.194 to 192.168.8.119 on a Wi-Fi switch and the Cowork session driving it lost it,
because its client had the old address typed in. Alex, asked whether the agent should write its own address into
the shared OpenFist folder so a changed address never cuts the link again: "yes".

The note is addresses only (no key, nothing sent anywhere), out of git (the repo is public), written atomically and
only on change, and it can never take the agent down.
"""
import json
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))

import address_note as A  # noqa: E402
import fleet_beacon as B  # noqa: E402


def _fake_ifaddr(ips):
    adapter = types.SimpleNamespace(ips=[types.SimpleNamespace(ip=ip) for ip in ips])
    return types.SimpleNamespace(get_adapters=lambda: [adapter])


def test_the_route_address_comes_first_and_only_usable_ones_are_listed(monkeypatch):
    monkeypatch.setattr(B, "lan_address", lambda: "192.168.8.119")
    monkeypatch.setattr(A, "ifaddr", _fake_ifaddr(
        ["127.0.0.1", "169.254.10.2", "10.0.0.5", "192.168.8.119", ("fe80::1", 0, 4), "0.0.0.0"]))
    assert A.addresses() == ["192.168.8.119", "10.0.0.5"]


def test_without_the_adapter_list_the_route_address_is_enough(monkeypatch):
    monkeypatch.setattr(B, "lan_address", lambda: "192.168.1.194")
    monkeypatch.setattr(A, "ifaddr", None)
    assert A.addresses() == ["192.168.1.194"]
    monkeypatch.setattr(B, "lan_address", lambda: "127.0.0.1")       # no route at all
    assert A.addresses() == []


def test_the_note_holds_addresses_and_never_a_key(monkeypatch):
    monkeypatch.setenv("OPENFIST_HOST_CONTROL_API_KEY", "sekrit-key-123")
    data = A.note(8091, ["192.168.8.119", "10.0.0.5"])
    assert set(data) == {"service", "port", "primary", "addresses", "hostname", "since"}
    assert data["primary"] == "192.168.8.119" and data["port"] == 8091
    assert "sekrit" not in json.dumps(data)


def test_it_writes_only_when_the_addresses_change(tmp_path):
    p = tmp_path / A.NOTE_NAME
    assert A.write_if_changed(p, A.note(8091, ["192.168.1.194"])) is True
    first = p.read_text()
    assert A.write_if_changed(p, A.note(8091, ["192.168.1.194"], since="later")) is False, "same addresses: untouched"
    assert p.read_text() == first
    assert A.write_if_changed(p, A.note(8091, ["192.168.8.119"])) is True, "the Wi-Fi switch"
    assert json.loads(p.read_text())["addresses"] == ["192.168.8.119"]
    assert not list(tmp_path.glob("*.tmp")), "written through a temp file, nothing left behind"


def test_a_broken_note_file_is_simply_rewritten(tmp_path):
    p = tmp_path / A.NOTE_NAME
    p.write_text("{half a fi")
    assert A.write_if_changed(p, A.note(8091, ["192.168.8.119"])) is True
    assert json.loads(p.read_text())["primary"] == "192.168.8.119"


def test_running_it_keeps_the_note_current(tmp_path):
    seen = {"ips": ["192.168.1.194"]}
    n = A.AddressNote(find=lambda: list(seen["ips"]), every=0.05)
    n.start_in_background(8091, tmp_path)
    try:
        p = tmp_path / A.NOTE_NAME
        for _ in range(60):
            if p.exists():
                break
            time.sleep(0.02)
        assert json.loads(p.read_text())["addresses"] == ["192.168.1.194"]
        seen["ips"] = ["192.168.8.119"]
        for _ in range(60):
            if json.loads(p.read_text())["addresses"] == ["192.168.8.119"]:
                break
            time.sleep(0.02)
        assert json.loads(p.read_text())["addresses"] == ["192.168.8.119"], "followed the move"
    finally:
        n.stop_in_background()
    assert not n._thread.is_alive()


def test_a_failure_never_reaches_the_agent(tmp_path):
    def boom():
        raise OSError("no network stack today")
    n = A.AddressNote(find=boom, every=0.05)
    n.path, n.port = tmp_path / A.NOTE_NAME, 8091
    assert n.tick() is False
    n.start_in_background(8091, tmp_path / "missing" / "dir")      # unwritable: logged, not raised
    time.sleep(0.15)
    n.stop_in_background()


def test_the_agent_starts_and_stops_it():
    host = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    assert "import address_note" in host
    assert "address_note.NOTE.start_in_background(DEFAULT_PORT, _repo_root())" in host
    assert "address_note.NOTE.stop_in_background()" in host


def test_the_note_stays_out_of_the_public_repo():
    lines = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert A.NOTE_NAME in lines and A.NOTE_NAME + ".tmp" in lines
    if (REPO / ".git").exists():
        r = subprocess.run(["git", "check-ignore", "-q", A.NOTE_NAME], cwd=REPO, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
        assert r.returncode == 0, "git ignores it"
