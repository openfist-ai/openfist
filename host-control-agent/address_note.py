"""address_note.py -- 11ea: the agent writes down where it can be reached (2026-10-30).

The owner's Mac moved from 192.168.1.194 to 192.168.8.119 when he switched Wi-Fi, and the Cowork session that drives
the Mac through this agent lost it: its client had the old address typed in. The agent always knows its own
addresses, and the repo folder is shared with that session as plain files. So the agent writes them there, when it
starts and whenever they change, and a client reads them before trying anything else.

The note is `.openfist-host-control.addr` at the repo root, JSON:
    {"service", "port", "primary", "addresses", "hostname", "since"}
- Addresses only: no key (that stays in .env) and nothing is sent anywhere. The primary address comes from
  fleet_beacon.lan_address() (a UDP connect picks the route; no packet leaves), the rest from the adapter list,
  read locally. Data locality holds (REQUIREMENTS §11 privacy rules).
- Kept out of git (.gitignore): the repo is public, and LAN addresses are not for publishing.
- Written atomically (temp file + rename) and only when the addresses change, so a reader never sees half a file
  and the disk is not touched every tick. "since" is when this set of addresses was first seen.
- Never takes the agent down: every failure is logged and the agent serves exactly as before.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import fleet_beacon

LOGGER = logging.getLogger("openfist.address_note")
NOTE_NAME = ".openfist-host-control.addr"
CHECK_SECONDS = 20.0

try:  # ships with zeroconf (requirements.txt); optional all the same
    import ifaddr  # type: ignore
except Exception:  # pylint: disable=broad-except
    ifaddr = None  # type: ignore


def usable(ip: str) -> bool:
    """An IPv4 address another machine could use: not loopback, link-local or unspecified."""
    parts = ip.split(".")
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        return False
    return not (ip.startswith("127.") or ip.startswith("169.254.") or ip == "0.0.0.0")


def adapter_addresses() -> List[str]:
    if ifaddr is None:
        return []
    out: List[str] = []
    for adapter in ifaddr.get_adapters():
        for entry in adapter.ips:
            ip = entry.ip if isinstance(entry.ip, str) else ""
            if ip and usable(ip):
                out.append(ip)
    return out


def addresses() -> List[str]:
    """Every usable IPv4 address of this machine, the one on the default route first."""
    primary = fleet_beacon.lan_address()
    out = [primary] if usable(primary) else []
    for ip in sorted(set(adapter_addresses())):
        if ip not in out:
            out.append(ip)
    return out


def note(port: int, addrs: List[str], since: Optional[str] = None) -> Dict[str, Any]:
    return {
        "service": "openfist-host-control-agent",
        "port": int(port),
        "primary": addrs[0] if addrs else "",
        "addresses": list(addrs),
        "hostname": socket.gethostname(),
        "since": since or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def _same(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    keys = ("port", "addresses", "hostname")
    return all(a.get(k) == b.get(k) for k in keys)


def write_if_changed(path: Path, data: Dict[str, Any]) -> bool:
    """Write `data` to `path` unless it already says the same; True when written."""
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(old, dict) and _same(old, data):
            return False
    except (OSError, ValueError):
        pass
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return True


class AddressNote:
    def __init__(self, find: Callable[[], List[str]] = addresses, every: float = CHECK_SECONDS) -> None:
        self.find = find
        self.every = every
        self.path: Optional[Path] = None
        self.port = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def tick(self) -> bool:
        """Check once; True when the note was (re)written. Never raises."""
        if self.path is None:
            return False
        try:
            data = note(self.port, self.find())
            wrote = write_if_changed(self.path, data)
            if wrote:
                LOGGER.info("address note: reachable on %s port %s", ", ".join(data["addresses"]) or "nothing", self.port)
            return wrote
        except Exception:  # pylint: disable=broad-except
            LOGGER.exception("address note: could not write %s; the agent carries on", self.path)
            return False

    def _run(self) -> None:
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(self.every)

    def start_in_background(self, port: int, repo_root: Path) -> None:
        try:
            self.port = int(port)
            self.path = Path(repo_root) / NOTE_NAME
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="address-note", daemon=True)
            self._thread.start()
        except Exception:  # pylint: disable=broad-except
            LOGGER.exception("address note: not started; the agent carries on")

    def stop_in_background(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)


NOTE = AddressNote()
