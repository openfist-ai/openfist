"""signing.py -- signed requests: the key never travels (wishlist W2.6: S1).

S1 (wishlist, 2026-11-12): the agent speaks plain HTTP on the LAN with a static key in a header -- anyone who sees one
request can replay it, or reuse the key. A signed request carries, instead of the key:

  X-Openfist-Key-Id     "master", or a scoped key's id
  X-Openfist-Timestamp  unix seconds; more than 60 s from the agent's clock is refused
  X-Openfist-Nonce      16+ random hex characters; a nonce seen in the last 10 minutes is refused (replay)
  X-Openfist-Signature  hex HMAC-SHA256 over  METHOD \\n PATH?QUERY \\n sha256(body) \\n TIMESTAMP \\n NONCE

The HMAC key is `sha256("openfist-sign:" + <the key>)`, computed by the client from its key and kept by the agent (the
master key's from .env; a scoped key's next to its hash in the key store). A tampered body or path, a replayed nonce
or a stale timestamp is a 401. Plain keys are still accepted (every client signs before strict mode is switched on:
OPENFIST_HOST_REQUIRE_SIGNED=lan refuses a plain key from anywhere but this machine). Pure stdlib, so the same file
is the client's.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from typing import Dict, Mapping, Optional, Tuple

WINDOW_SECONDS = 60.0
NONCE_TTL_SECONDS = 600.0
MAX_NONCES = 100000
HEADERS = ("x-openfist-key-id", "x-openfist-timestamp", "x-openfist-nonce", "x-openfist-signature")


def signing_secret(key: str) -> bytes:
    return hashlib.sha256(("openfist-sign:" + str(key)).encode("utf-8")).digest()


def canonical(method: str, path: str, body: bytes, timestamp: str, nonce: str) -> bytes:
    return "\n".join([method.upper(), path, hashlib.sha256(body or b"").hexdigest(), str(timestamp), nonce]).encode("utf-8")


def sign(secret: bytes, method: str, path: str, body: bytes, *, key_id: str, now: Optional[float] = None,
         nonce: Optional[str] = None) -> Dict[str, str]:
    """The four headers for one request."""
    ts = str(int(time.time() if now is None else now))
    n = nonce or secrets.token_hex(16)
    sig = hmac.new(secret, canonical(method, path, body, ts, n), hashlib.sha256).hexdigest()
    return {"X-Openfist-Key-Id": key_id, "X-Openfist-Timestamp": ts, "X-Openfist-Nonce": n, "X-Openfist-Signature": sig}


def sign_with_key(key: str, method: str, path: str, body: bytes, **kw) -> Dict[str, str]:
    """For a client: sign with your own key (the master key's id is "master"; a scoped key carries its id)."""
    kid = key.split("_", 2)[1] if key.startswith("ofk_") and key.count("_") >= 2 else "master"
    return sign(signing_secret(key), method, path, body, key_id=kid, **kw)


def is_signed(headers: Mapping[str, str]) -> bool:
    return bool(headers.get("x-openfist-signature"))


class Verifier:
    """Checks a signed request; remembers nonces so a replay is refused."""

    def __init__(self, window: float = WINDOW_SECONDS) -> None:
        self.window = window
        self._lock = threading.Lock()
        self._seen: Dict[str, float] = {}

    def check(self, headers: Mapping[str, str], method: str, path: str, body: bytes, secret_for: "callable",
              now: Optional[float] = None) -> Tuple[Optional[str], str]:
        """(key id, "") when the signature is good; (None, why) when it is not. `secret_for(key_id)` -> bytes or None."""
        now = time.time() if now is None else now
        kid = str(headers.get("x-openfist-key-id") or "")
        ts = str(headers.get("x-openfist-timestamp") or "")
        nonce = str(headers.get("x-openfist-nonce") or "")
        sig = str(headers.get("x-openfist-signature") or "")
        if not (kid and ts and nonce and sig):
            return None, "a signed request needs all four X-Openfist signature headers"
        if len(nonce) < 16 or len(nonce) > 128:
            return None, "the nonce must be 16-128 characters"
        try:
            age = abs(now - float(ts))
        except ValueError:
            return None, "the timestamp is not a number"
        if age > self.window:
            return None, f"the timestamp is {int(age)} s from this machine's clock (more than {int(self.window)} s)"
        secret = secret_for(kid)
        if not secret:
            return None, "unknown key id"
        want = hmac.new(secret, canonical(method, path, body, ts, nonce), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(want, sig.lower()):
            return None, "the signature does not match this request"
        with self._lock:
            if len(self._seen) > MAX_NONCES:
                self._seen = {k: t for k, t in self._seen.items() if t > now}
            tag = kid + ":" + nonce
            if self._seen.get(tag, 0.0) > now:
                return None, "this nonce was already used (a replay)"
            self._seen[tag] = now + NONCE_TTL_SECONDS
        return kid, ""
