"""key_store.py -- scoped keys: privilege is a property of the key, not a header (wishlist W2.5: S6, F11).

F11 (wishlist, 2026-11-12): every outside client held the same all-powerful key and was therefore "the owner"; the
AI's de-elevation hung on the caller sending `X-Openfist-Via: runner`, and the owner-named exemption trusted whatever
`_owner_request` text came in the body. One leaked key was the whole machine.

Now a key can be SCOPED. The `.env` key stays the owner's master key with every power it had; the owner (master key
only) mints others with `key_create`:

  tools        globs of the tools it may call ("job_*", "file_get", "git") -- anything else is a 403 naming the key
  roots        the folders its paths must stay inside (checked after the agent resolves them)
  elevate      false = its scripts run as a standard user, whatever the request's headers or words say
  owner_words  false = `_owner_request` is dropped: it cannot borrow the owner's word for a protected path
  rate         calls per minute (429 past it)
  expires      a date; past it the key is a 401. Outside agents get 30 days unless the owner says otherwise
  machines     which fleet members it is for (recorded now; enforced when the fleet routes jobs, W4)

The store (`security/host-keys.json`) holds a salted hash per key, never the key: a key is shown once, at creation.
A key reads `ofk_<id>_<secret>`, so the id finds the record without trying every hash. W2.6: it also keeps each key's
SIGNING secret (sha256("openfist-sign:" + key), signing.py) -- HMAC needs a secret both ends hold. A stolen store
therefore cannot send a plain-key request, but it can sign one: protect the file like .env (it is gitignored, in
security/, on the owner's disk).
"""
from __future__ import annotations

import fnmatch
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_DAYS = 30
DEFAULT_RATE = 600
_LOCK = threading.Lock()


@dataclass
class Identity:
    id: str
    name: str
    master: bool
    tools: List[str] = field(default_factory=lambda: ["*"])
    roots: List[str] = field(default_factory=list)
    elevate: bool = True
    owner_words: bool = True
    rate: int = 0
    expires: Optional[float] = None
    machines: List[str] = field(default_factory=list)
    os_roots: bool = False          # S10 (11fj.10): its jobs run at Low integrity; only its roots (labelled Low) are writable

    def public(self) -> Dict[str, Any]:
        return {"id": self.id, "name": self.name, "master": self.master, "tools": self.tools, "roots": self.roots,
                "elevate": self.elevate, "owner_words": self.owner_words, "rate_per_minute": self.rate,
                "expires": self.expires, "machines": self.machines, "os_roots": self.os_roots}


MASTER = Identity(id="master", name="the owner's master key (.env)", master=True)


def _hash(salt: str, secret: str) -> str:
    return hashlib.sha256((salt + ":" + secret).encode("utf-8")).hexdigest()


def _norm(path: str) -> str:
    p = str(path or "").replace("\\", "/").rstrip("/")
    return p.lower() if os.name == "nt" or (len(p) > 1 and p[1] == ":") else p


class Store:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._uses: Dict[str, List[float]] = {}

    def _load(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) and isinstance(data.get("keys"), list) else {"keys": []}
        except (OSError, ValueError):
            return {"keys": []}

    def _save(self, data: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(str(tmp), str(self.path))

    def create(self, *, name: str, tools: List[str], roots: List[str], elevate: bool = False, owner_words: bool = False,
               days: Optional[float] = DEFAULT_DAYS, rate: int = DEFAULT_RATE, machines: Optional[List[str]] = None,
               now: Optional[float] = None, os_roots: bool = False) -> Tuple[str, Dict[str, Any]]:
        now = time.time() if now is None else now
        kid = secrets.token_hex(3)
        secret = secrets.token_urlsafe(24).replace("_", "x").replace("-", "y")
        salt = secrets.token_hex(8)
        rec = {"id": kid, "name": name, "salt": salt, "hash": _hash(salt, secret), "tools": list(tools) or ["*"],
               "roots": [str(r) for r in roots], "elevate": bool(elevate), "owner_words": bool(owner_words),
               "rate": int(rate), "expires": (now + float(days) * 86400.0) if days else None, "machines": list(machines or []),
               "created": now, "revoked": False, "os_roots": bool(os_roots),
               "sign": hashlib.sha256(("openfist-sign:" + f"ofk_{kid}_{secret}").encode("utf-8")).hexdigest()}
        with _LOCK:
            data = self._load()
            data["keys"].append(rec)
            self._save(data)
        return f"ofk_{kid}_{secret}", self._public(rec)

    @staticmethod
    def _public(rec: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in rec.items() if k not in {"salt", "hash", "sign"}}

    def _live(self, kid: str, now: Optional[float] = None) -> Tuple[Optional[Dict[str, Any]], str]:
        now = time.time() if now is None else now
        for r in self._load()["keys"]:
            if r.get("id") == kid:
                if r.get("revoked"):
                    return None, f"key {kid} was revoked"
                if r.get("expires") and now > float(r["expires"]):
                    return None, f"key {kid} expired"
                return r, ""
        return None, "unknown key id"

    def signing_secret(self, kid: str) -> Optional[bytes]:
        """W2.6: the HMAC key a live scoped key signs with (None when the key is unknown, revoked or expired)."""
        r, _ = self._live(kid)
        return bytes.fromhex(r["sign"]) if r and r.get("sign") else None

    def identity_by_id(self, kid: str) -> Optional["Identity"]:
        r, _ = self._live(kid)
        return self._identity(r) if r else None

    @staticmethod
    def _identity(r: Dict[str, Any]) -> "Identity":
        return Identity(id=str(r["id"]), name=str(r.get("name", "")), master=False, tools=list(r.get("tools") or []),
                        roots=list(r.get("roots") or []), elevate=bool(r.get("elevate")), owner_words=bool(r.get("owner_words")),
                        rate=int(r.get("rate") or 0), expires=r.get("expires"), machines=list(r.get("machines") or []),
                        os_roots=bool(r.get("os_roots")))

    def list(self) -> List[Dict[str, Any]]:
        return [self._public(r) for r in self._load()["keys"]]

    def revoke(self, kid: str) -> bool:
        with _LOCK:
            data = self._load()
            hit = False
            for r in data["keys"]:
                if r.get("id") == kid and not r.get("revoked"):
                    r["revoked"], r["revoked_at"], hit = True, time.time(), True
            if hit:
                self._save(data)
        return hit

    def identify(self, key: Optional[str], now: Optional[float] = None) -> Tuple[Optional[Identity], str]:
        """(identity, "") for a live scoped key; (None, why) otherwise. Constant-time on the secret."""
        k = str(key or "")
        if not k.startswith("ofk_") or k.count("_") < 2:
            return None, "not a scoped key"
        _, kid, secret = k.split("_", 2)
        now = time.time() if now is None else now
        for r in self._load()["keys"]:
            if r.get("id") != kid:
                continue
            if not hmac.compare_digest(_hash(str(r.get("salt", "")), secret), str(r.get("hash", ""))):
                return None, "wrong key"
            if r.get("revoked"):
                return None, f"key {kid} was revoked"
            if r.get("expires") and now > float(r["expires"]):
                return None, f"key {kid} expired"
            return self._identity(r), ""
        return None, "wrong key"

    def over_rate(self, ident: Identity, now: Optional[float] = None) -> bool:
        if ident.master or not ident.rate:
            return False
        now = time.time() if now is None else now
        with _LOCK:
            recent = [t for t in self._uses.get(ident.id, []) if now - t < 60.0]
            if len(recent) >= ident.rate:
                self._uses[ident.id] = recent
                return True
            recent.append(now)
            self._uses[ident.id] = recent
        return False


def tool_allowed(ident: Identity, tool: str) -> bool:
    return ident.master or any(fnmatch.fnmatch(tool, pattern) for pattern in ident.tools)


def path_allowed(ident: Identity, path: Any) -> bool:
    """A scoped key's resolved path must be one of its roots or inside one ('..' cannot help: paths come resolved)."""
    if ident.master:
        return True
    want = _norm(str(path))
    for root in ident.roots:
        r = _norm(root)
        if r and (want == r or want.startswith(r + "/")):
            return True
    return False


# argument names a legacy (untyped) tool uses for a path; a scoped key's values here must stay inside its roots
PATH_ARG_NAMES = {"path", "paths", "cwd", "dest", "destination", "source", "src", "target", "folder", "directory", "dir",
                  "repo", "save_as", "file", "root", "roots"}


def path_args(args: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    for k, v in (args or {}).items():
        if str(k).lower() not in PATH_ARG_NAMES:
            continue
        if isinstance(v, str) and v.strip():
            out.append(v)
        elif isinstance(v, list):
            out += [str(x) for x in v if isinstance(x, str) and x.strip()]
    for ch in (args or {}).get("changes") or []:
        if isinstance(ch, dict) and isinstance(ch.get("path"), str):
            out.append(ch["path"])
    return out
