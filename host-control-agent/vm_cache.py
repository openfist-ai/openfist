"""vm_cache.py -- PLAN 10bd GW5 part 2 (REQUIREMENTS 11gb): while the card is lent to his game, OpenFist's Docker VM
hands its file cache back to Windows.

Logs first (2026-12-18, 16:43 local): OpenFist idle, yet its Docker VM (Rancher Desktop's WSL VM, `vmmemWSL`) held
18.8 GB of RAM while its containers used about 3 GB -- Linux file cache the VM does not give back; free RAM was 1.9 GB
of 64 with his game up. Dropping the VM's cache by hand (`sync; echo 3 > /proc/sys/vm/drop_caches` as root) brought the
VM to 8.3 GB and free RAM to 28.4 GB.

So: at each backstop look (`gpu_backstop.Backstop.tick`, every 20 s), while the last FRESH courtesy beat says the card is
lent (by the check itself or by his hand), the VM's cache is dropped -- at most once every five minutes, and only when
it holds at least 1 GB -- with one log line carrying the before and after. Dropping clean page cache loses no data and
stops nothing: any Claude session's call into OpenFist simply reads from disk again. Off with OPENFIST_VM_CACHE_DROP=off
(read fresh at each look); inert where there is no WSL VM of that name (not Windows, Rancher Desktop not running, a
staging agent that never hears a beat).
"""
from __future__ import annotations

import os
import re
import time
from typing import Any, Callable, Dict, List, Optional

from quiet_spawn import quiet_run

EVERY_SECONDS = 300.0           # at most one drop per five minutes while he plays
MIN_CACHED_KB = 1024 * 1024     # under 1 GB of cache is not worth a drop
FAIL_QUIET_SECONDS = 1800.0     # a VM that is not there is asked again after half an hour, not every look
OFF = {"0", "off", "false", "no"}
READ = "grep -E '^(MemAvailable|Cached):' /proc/meminfo"
DROP = "sync; echo 3 > /proc/sys/vm/drop_caches; " + READ


def _meminfo(text: str) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for key, kb in re.findall(r"^(MemAvailable|Cached):\s+(\d+)\s*kB", text or "", flags=re.M):
        out[key] = int(kb)
    return out


def _gb(kb: Optional[int]) -> str:
    return "?" if kb is None else f"{kb / 1048576:.1f} GB"


class VmCache:
    def __init__(self) -> None:
        self.env: Callable[..., str] = lambda name, default="": os.getenv(name, default)
        self.run: Callable[[str], Optional[str]] = self._wsl
        self.log: Callable[[str], None] = lambda line: print(f"[vm-cache] {line}", flush=True)
        self.clock: Callable[[], float] = time.time
        self.last_drop = 0.0
        self.failed_at = 0.0
        self.last: Dict[str, Any] = {}

    def distro(self) -> str:
        return (self.env("OPENFIST_VM_DISTRO", "rancher-desktop") or "rancher-desktop").strip()

    def enabled(self) -> bool:
        return os.name == "nt" or self.run is not self._wsl

    def on(self) -> bool:
        return str(self.env("OPENFIST_VM_CACHE_DROP", "on") or "on").strip().lower() not in OFF

    def _wsl(self, script: str) -> Optional[str]:
        """One shell line as root in the VM's distro; None when the VM is not there or the call failed."""
        try:
            r = quiet_run(["wsl.exe", "-d", self.distro(), "-u", "root", "--", "sh", "-c", script],
                          capture_output=True, text=True, timeout=60)
        except Exception:  # noqa: BLE001 -- no wsl.exe, a timeout: nothing to give back
            return None
        return r.stdout if r.returncode == 0 else None

    def maybe_drop(self, lent: bool) -> str:
        """Called on every backstop look. Returns what it did, in a word or two (for the tests and the status)."""
        now = self.clock()
        if not lent:
            return "not lent"
        if not self.on():
            return "off"
        if not self.enabled():
            return "no vm"
        if now - self.last_drop < EVERY_SECONDS:
            return "dropped recently"
        if self.failed_at and now - self.failed_at < FAIL_QUIET_SECONDS:
            return "no vm"
        before = _meminfo(self.run(READ) or "")
        if "Cached" not in before:
            self.failed_at = now
            return "no vm"
        self.failed_at = 0.0
        self.last_drop = now        # a look that found little cache also waits the full interval
        if before["Cached"] < MIN_CACHED_KB:
            return "little cache"
        after = _meminfo(self.run(DROP) or "")
        line = (f"card lent: the VM ({self.distro()}) gave back its file cache: cached {_gb(before.get('Cached'))} -> "
                f"{_gb(after.get('Cached'))}, available {_gb(before.get('MemAvailable'))} -> {_gb(after.get('MemAvailable'))}")
        self.last = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "before": before, "after": after}
        self.log(line)
        return "dropped" if "Cached" in after else "drop failed"

    def status(self) -> Dict[str, Any]:
        return {"on": self.on(), "last": dict(self.last)}


VM_CACHE = VmCache()
