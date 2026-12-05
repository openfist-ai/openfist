"""front_door.py -- the host agent's front door, locked without theater (wishlist W1: S2, S3, S4, S5; F12, F16).

What the wishlist found (F12): the agent binds 0.0.0.0:8091 in plain HTTP; with OPENFIST_HOST_CONTROL_API_KEY empty,
`require_api_key` returned at once -- no authentication at all; the key was compared with `!=`; /health told anyone
the tools, the install root, the writable roots, the browser profile and the CDP URL; nothing slowed repeated 401s.

The rules here, each with a test that shows the attack failing:

  S2  no key = this machine only. The agent binds loopback and refuses any other source; /health says `locked`.
  S3  the key is compared in constant time; a source that keeps failing waits (backoff), then is shut out for an hour
      (a temporary ban). Every 401 is logged with its source. This machine itself is never banned: a process here can
      already read the key file.
  S4  /health without a key says alive, version, boot -- nothing an attacker can plan with. The detail needs the key.
  S5  DNS rebinding and CSRF: a request whose Host is a NAME this machine does not answer to is refused (a literal IP
      cannot be a rebinding attack -- the browser sends the name it resolved). A browser Origin from somewhere else is
      refused. A body that is not JSON is refused (a page can POST text/plain without asking first; it cannot send
      application/json). The second door (F16: same-origin fetch from http://127.0.0.1:8091/health in a browser on
      this machine) keeps working: its Host and Origin are this machine's own.

The owner is not slowed down by any of it: his key opens every door it opened before.
"""
from __future__ import annotations

import hmac
import ipaddress
import os
import socket
import threading
import time
from typing import Callable, Dict, Iterable, Optional, Set, Tuple

LOOPBACK_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost"}
# the names a container on this machine uses for it (Docker Desktop, Rancher Desktop)
CONTAINER_NAMES = {"host.docker.internal", "host.rancher-desktop.internal", "gateway.docker.internal"}
BACKOFF_AFTER = 5              # failures inside the window before a source has to wait
BAN_AFTER = 20                 # failures inside the window before it is shut out
WINDOW_SECONDS = 600.0
BAN_SECONDS = 3600.0
MAX_BACKOFF_SECONDS = 300.0
MAX_TRACKED = 4096


def is_loopback(addr: Optional[str]) -> bool:
    a = str(addr or "").strip().strip("[]").lower()
    if a in LOOPBACK_NAMES:
        return True
    try:
        ip = ipaddress.ip_address(a)
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped  # type: ignore[assignment]
    return ip.is_loopback


def keys_match(given: Optional[str], expected: str) -> bool:
    """Constant time: the comparison takes as long for a nearly-right key as for a wrong one."""
    if not expected:
        return False
    return hmac.compare_digest(str(given or "").encode("utf-8"), str(expected).encode("utf-8"))


def host_of(value: Optional[str]) -> str:
    """'name:8091' -> 'name'; '[::1]:8091' -> '::1'; 'Name.' -> 'name'."""
    v = str(value or "").strip().lower()
    if not v:
        return ""
    if "://" in v:
        v = v.split("://", 1)[1].split("/", 1)[0]
    if v.startswith("["):
        return v[1:].split("]", 1)[0]
    if v.count(":") == 1:
        v = v.split(":", 1)[0]
    return v.rstrip(".")


def is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(str(host).strip("[]"))
        return True
    except ValueError:
        return False


def known_names(extra: Iterable[str] = ()) -> Set[str]:
    names = set(LOOPBACK_NAMES) | set(CONTAINER_NAMES)
    for n in (socket.gethostname(), socket.getfqdn()):
        if n:
            names.add(n.lower().rstrip("."))
            names.add(n.lower().split(".", 1)[0])
    for n in str(os.getenv("OPENFIST_HOST_CONTROL_ALLOWED_HOSTS", "")).replace(";", ",").split(","):
        if n.strip():
            names.add(host_of(n))
    for n in extra:
        if n:
            names.add(host_of(n))
    return {n for n in names if n}


def host_allowed(host_header: Optional[str], names: Set[str]) -> bool:
    h = host_of(host_header)
    if not h:
        return True                    # HTTP/1.0 without Host: not a browser
    return is_ip_literal(h) or h in names


def origin_allowed(origin: Optional[str], host_header: Optional[str], names: Set[str]) -> bool:
    if origin is None or origin == "":
        return True                    # not a browser, or a same-origin GET
    if origin.strip().lower() == "null":
        return False                   # a sandboxed page or a file:// page
    o = host_of(origin)
    return bool(o) and (o == host_of(host_header) or o in names or is_loopback(o))


def body_type_allowed(method: str, content_type: Optional[str]) -> bool:
    """A POST may say nothing about its body (curl -d with no header) or say JSON; never text/plain or a form."""
    if str(method).upper() not in {"POST", "PUT", "PATCH"}:
        return True
    ct = str(content_type or "").split(";", 1)[0].strip().lower()
    return not ct or ct == "application/json" or ct.endswith("+json")


class Gate:
    """Per-source failure counting: backoff, then a temporary ban. In memory: a restart forgives (and is logged)."""

    def __init__(self, backoff_after: int = BACKOFF_AFTER, ban_after: int = BAN_AFTER, window: float = WINDOW_SECONDS,
                 ban_seconds: float = BAN_SECONDS) -> None:
        self.backoff_after, self.ban_after, self.window, self.ban_seconds = backoff_after, ban_after, window, ban_seconds
        self._lock = threading.Lock()
        self._fails: Dict[str, list] = {}
        self._banned: Dict[str, float] = {}
        self._wait_until: Dict[str, float] = {}

    def check(self, src: Optional[str], now: Optional[float] = None) -> Optional[Tuple[int, str, int]]:
        """None to let the request in, else (status, reason, retry-after seconds)."""
        s = str(src or "")
        if is_loopback(s):
            return None
        now = time.time() if now is None else now
        with self._lock:
            until = self._banned.get(s, 0.0)
            if until > now:
                return 403, "too many failed keys from this address; shut out for now", int(until - now) + 1
            wait = self._wait_until.get(s, 0.0)
            if wait > now:
                return 429, "too many failed keys from this address; wait before trying again", int(wait - now) + 1
        return None

    def failed(self, src: Optional[str], now: Optional[float] = None) -> str:
        """Count a failed key; returns 'fail', 'backoff' or 'banned' for the log line."""
        s = str(src or "")
        if is_loopback(s):
            return "fail"
        now = time.time() if now is None else now
        with self._lock:
            if len(self._fails) > MAX_TRACKED:
                self._fails.clear()
                self._wait_until.clear()
            recent = [t for t in self._fails.get(s, []) if now - t < self.window] + [now]
            self._fails[s] = recent
            n = len(recent)
            if n >= self.ban_after:
                self._banned[s] = now + self.ban_seconds
                return "banned"
            if n >= self.backoff_after:
                self._wait_until[s] = now + min(MAX_BACKOFF_SECONDS, float(2 ** (n - self.backoff_after)))
                return "backoff"
        return "fail"

    def succeeded(self, src: Optional[str]) -> None:
        s = str(src or "")
        with self._lock:
            self._fails.pop(s, None)
            self._wait_until.pop(s, None)

    def banned(self, now: Optional[float] = None) -> Dict[str, int]:
        now = time.time() if now is None else now
        with self._lock:
            return {s: int(t - now) for s, t in self._banned.items() if t > now}


def decide(*, src: str, path: str, method: str, host: Optional[str], origin: Optional[str], content_type: Optional[str],
           key: Optional[str], api_key: str, names: Set[str], gate: Gate,
           public_paths: Iterable[str] = ("/health",),
           key_valid: Optional[Callable[[Optional[str]], bool]] = None) -> Optional[Tuple[int, str, Optional[int], str]]:
    """The whole front door in one place. None lets the request in; otherwise (status, reason, retry-after, note) --
    the note is non-empty when the refusal belongs in the log as an AUTH line (a failed key)."""
    if not api_key and not is_loopback(src):
        return 403, "this agent has no key, so it answers only this machine (S2)", None, ""
    if not host_allowed(host, names):
        return 403, "refused: this agent does not answer to that Host name (S5)", None, ""
    if not origin_allowed(origin, host, names):
        return 403, "refused: a page from another site may not call this agent (S5)", None, ""
    if not body_type_allowed(method, content_type):
        return 415, "send the body as application/json (S5)", None, ""
    if path in set(public_paths) or not api_key:
        return None
    blocked = gate.check(src)
    if blocked:
        return blocked[0], blocked[1], blocked[2], ""
    ok = key_valid(key) if key_valid is not None else keys_match(key, api_key)   # W2.5: the master key or a live scoped key
    if not ok:
        return 401, "Invalid or missing API key", None, gate.failed(src)
    gate.succeeded(src)
    return None


def bind_host(requested: str, has_key: bool) -> Tuple[str, str]:
    """S2: (address to bind, why) -- with no key, nothing but loopback, whatever was asked for."""
    if has_key or is_loopback(requested):
        return requested, ""
    return "127.0.0.1", (f"no OPENFIST_HOST_CONTROL_API_KEY is set, so the agent answers only this machine "
                         f"(asked to bind {requested}); the installer mints a key -- re-run it, or set one in .env")
