"""OpenFist login security (REQUIREMENTS.md 11m).

Password hashing, TOTP (RFC 6238), recovery codes, strikes and address bans, client-address
resolution behind the TLS front. Standard library only: nothing here phones anywhere.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import os
import secrets
import sqlite3
import struct
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

# --------------------------------------------------------------------------- settings

PBKDF2_ITERATIONS = 600_000
TOTP_STEP_SECONDS = 30
TOTP_DIGITS = 6
TOTP_WINDOW = 1              # accept one step either side: phone clocks drift
RECOVERY_CODE_COUNT = 8


def env_int(name: str, default: int) -> int:
    try:
        return int(str(os.getenv(name, default)).strip())
    except ValueError:
        return default


def env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def ban_after() -> int:
    return max(1, env_int("OPENFIST_AUTH_BAN_AFTER", 2))


def ban_seconds() -> int:
    return max(0, env_int("OPENFIST_AUTH_BAN_SECONDS", 0))   # 0 = permanent


# --------------------------------------------------------------------------- passwords

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2${PBKDF2_ITERATIONS}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> Tuple[bool, bool]:
    """(ok, needs_upgrade). Understands the old 'salt$sha256hex' shape so existing users can
    still log in -- and are re-hashed with PBKDF2 on that login."""
    if stored.startswith("pbkdf2$"):
        try:
            _, iterations, salt_b64, digest_b64 = stored.split("$", 3)
            digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), base64.b64decode(salt_b64), int(iterations))
            return hmac.compare_digest(digest, base64.b64decode(digest_b64)), int(iterations) < PBKDF2_ITERATIONS
        except (ValueError, TypeError):
            return False, False
    if "$" in stored:   # legacy: single-round sha256(salt + password)
        salt, hexdigest = stored.split("$", 1)
        ok = hmac.compare_digest(hashlib.sha256((salt + password).encode()).hexdigest(), hexdigest)
        return ok, ok
    return False, False


# --------------------------------------------------------------------------- TOTP (RFC 6238)

def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def totp_code(secret_b32: str, at: Optional[float] = None, step_offset: int = 0) -> str:
    key = base64.b32decode(secret_b32.upper() + "=" * (-len(secret_b32) % 8))
    counter = int((at if at is not None else time.time()) // TOTP_STEP_SECONDS) + step_offset
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    number = struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(number % (10 ** TOTP_DIGITS)).zfill(TOTP_DIGITS)


def verify_totp(secret_b32: str, code: str, at: Optional[float] = None, last_counter: int = -1) -> Tuple[bool, int]:
    """(ok, counter). A code is accepted once: the counter it matched is returned so the caller
    can store it and refuse a replay inside the same window."""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(code) != TOTP_DIGITS:
        return False, -1
    now = at if at is not None else time.time()
    base_counter = int(now // TOTP_STEP_SECONDS)
    for offset in range(-TOTP_WINDOW, TOTP_WINDOW + 1):
        counter = base_counter + offset
        if counter <= last_counter:
            continue
        if hmac.compare_digest(totp_code(secret_b32, now, offset), code):
            return True, counter
    return False, -1


def otpauth_uri(secret_b32: str, username: str, issuer: str = "OpenFist") -> str:
    from urllib.parse import quote
    return (f"otpauth://totp/{quote(issuer)}:{quote(username)}?secret={secret_b32}"
            f"&issuer={quote(issuer)}&algorithm=SHA1&digits={TOTP_DIGITS}&period={TOTP_STEP_SECONDS}")


def new_recovery_codes(count: int = RECOVERY_CODE_COUNT) -> List[str]:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    out = []
    for _ in range(count):
        raw = "".join(secrets.choice(alphabet) for _ in range(10))
        out.append(f"{raw[:5]}-{raw[5:]}")
    return out


def hash_recovery_code(code: str) -> str:
    normalised = "".join(ch for ch in code.lower() if ch.isalnum())
    return hashlib.sha256(("openfist-recovery:" + normalised).encode()).hexdigest()


# --------------------------------------------------------------------------- client address

def is_private_or_loopback(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr.strip())
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


# Loopback is NOT in the list: through the native front a local caller is forwarded as
# 127.0.0.1, which is its honest address. Docker's own ranges are the ones that hide people.
MASQUERADE_RANGES_DEFAULT = "172.16.0.0/12,192.168.127.0/24,192.168.143.0/24"


def address_is_masqueraded(address: str) -> bool:
    """Docker Desktop / Rancher Desktop rewrite every client to an address of their own
    (observed 2026-09-06: 172.18.0.6, 192.168.127.1, 192.168.143.2). Such an address says
    nothing about who is connecting, so bans and the LAN exemption are meaningless on it --
    and internet exposure must be refused until a native front supplies real addresses."""
    ranges = os.getenv("OPENFIST_MASQUERADE_RANGES", MASQUERADE_RANGES_DEFAULT)
    try:
        ip = ipaddress.ip_address(address.strip())
    except ValueError:
        return True
    for item in ranges.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            if ip in ipaddress.ip_network(item, strict=False):
                return True
        except ValueError:
            continue
    return False


def trusted_proxies() -> List[str]:
    raw = os.getenv("OPENFIST_TRUSTED_PROXIES", "")
    return [x.strip() for x in raw.split(",") if x.strip()]


def client_address(peer: str, forwarded_for: str, proxies: Optional[Sequence[str]] = None) -> str:
    """The address to judge a request by. X-Forwarded-For is believed only when the direct peer
    is a trusted proxy (the TLS front): anyone can send that header."""
    peer = (peer or "").strip()
    proxies = list(proxies if proxies is not None else trusted_proxies())
    if forwarded_for and peer and _peer_is_trusted(peer, proxies):
        first = forwarded_for.split(",")[0].strip()
        if first:
            return first
    return peer


def _peer_is_trusted(peer: str, proxies: Sequence[str]) -> bool:
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    for item in proxies:
        try:
            if "/" in item and ip in ipaddress.ip_network(item, strict=False):
                return True
            if "/" not in item and ip == ipaddress.ip_address(item):
                return True
        except ValueError:
            continue
    return False


# --------------------------------------------------------------------------- strikes & bans (SQLite)

def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS auth_failures (
        address TEXT NOT NULL, at TEXT NOT NULL, username TEXT, reason TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_auth_failures_addr ON auth_failures(address)")
    conn.execute("""CREATE TABLE IF NOT EXISTS auth_bans (
        address TEXT PRIMARY KEY, reason TEXT, created_at TEXT NOT NULL, expires_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS auth_totp (
        user_id TEXT PRIMARY KEY, secret TEXT NOT NULL, confirmed INTEGER NOT NULL DEFAULT 0,
        last_counter INTEGER NOT NULL DEFAULT -1, created_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS auth_recovery_codes (
        user_id TEXT NOT NULL, code_hash TEXT NOT NULL, used_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS auth_login_challenges (
        challenge TEXT PRIMARY KEY, user_id TEXT NOT NULL, address TEXT, expires_at TEXT NOT NULL)""")


def _now() -> datetime:
    return datetime.now(timezone.utc)


# The ban list is a plain text file at the repo root ("very clear at the root app level. If I
# mess up, I can delete the file"). One line per address:  <address>  <iso time>  <expires or ->  <reason>
BAN_FILE_DEFAULT = "/app/security/banned-addresses.txt"


def ban_file_path() -> str:
    return os.getenv("OPENFIST_BAN_FILE", BAN_FILE_DEFAULT)


def _read_ban_file() -> List[Dict[str, Any]]:
    path = ban_file_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except FileNotFoundError:
        return []
    except OSError:
        return []
    bans: List[Dict[str, Any]] = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 3)
        if len(parts) < 2:
            continue
        address, created = parts[0], parts[1]
        expires = parts[2] if len(parts) > 2 and parts[2] != "-" else None
        reason = parts[3] if len(parts) > 3 else ""
        bans.append({"address": address, "created_at": created, "expires_at": expires, "reason": reason})
    return bans


def _write_ban_file(bans: List[Dict[str, Any]]) -> None:
    path = ban_file_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    lines = ["# OpenFist banned addresses (REQUIREMENTS.md 11m). One per line:",
             "#   <address>  <banned at>  <expires or ->  <reason>",
             "# Delete a line to lift that ban; delete this file to lift them all."]
    for b in bans:
        lines.append(f"{b['address']}  {b['created_at']}  {b.get('expires_at') or '-'}  {b.get('reason', '')}".rstrip())
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.replace(tmp, path)


def is_banned(conn: sqlite3.Connection, address: str) -> Optional[Dict[str, Any]]:
    """conn is accepted for call-site symmetry; the truth is the file."""
    for ban in _read_ban_file():
        if ban["address"] != address:
            continue
        expires = ban.get("expires_at")
        if expires:
            try:
                if datetime.fromisoformat(expires) < _now():
                    lift_ban(conn, address)
                    return None
            except ValueError:
                pass
        return ban
    return None


def record_failure(conn: sqlite3.Connection, address: str, username: str, reason: str) -> Optional[Dict[str, Any]]:
    """A strike. Returns the ban it created, if it created one. LAN and loopback never ban."""
    conn.execute("INSERT INTO auth_failures (address, at, username, reason) VALUES (?, ?, ?, ?)",
                 (address, _now().isoformat(), username, reason))
    if is_private_or_loopback(address):
        return None
    strikes = conn.execute("SELECT COUNT(*) FROM auth_failures WHERE address = ?", (address,)).fetchone()[0]
    if strikes < ban_after():
        return None
    seconds = ban_seconds()
    expires = (_now() + timedelta(seconds=seconds)).isoformat() if seconds else None
    ban = {"address": address, "reason": f"{strikes} failed login attempt(s): {reason}",
           "created_at": _now().isoformat(), "expires_at": expires}
    bans = [b for b in _read_ban_file() if b["address"] != address] + [ban]
    _write_ban_file(bans)
    return ban


def clear_failures(conn: sqlite3.Connection, address: str) -> None:
    conn.execute("DELETE FROM auth_failures WHERE address = ?", (address,))


def lift_ban(conn: sqlite3.Connection, address: str) -> bool:
    bans = _read_ban_file()
    kept = [b for b in bans if b["address"] != address]
    if len(kept) != len(bans):
        _write_ban_file(kept)
    conn.execute("DELETE FROM auth_failures WHERE address = ?", (address,))
    return len(kept) != len(bans)


def list_bans(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    return sorted(_read_ban_file(), key=lambda b: b["created_at"], reverse=True)


# --------------------------------------------------------------------------- TOTP state

def totp_state(conn: sqlite3.Connection, user_id: str) -> Optional[Dict[str, Any]]:
    row = conn.execute("SELECT secret, confirmed, last_counter FROM auth_totp WHERE user_id = ?", (user_id,)).fetchone()
    if not row:
        return None
    return {"secret": row[0], "confirmed": bool(row[1]), "last_counter": int(row[2])}


def begin_totp_enrollment(conn: sqlite3.Connection, user_id: str) -> str:
    secret = new_totp_secret()
    conn.execute("INSERT OR REPLACE INTO auth_totp (user_id, secret, confirmed, last_counter, created_at) VALUES (?, ?, 0, -1, ?)",
                 (user_id, secret, _now().isoformat()))
    return secret


def confirm_totp_enrollment(conn: sqlite3.Connection, user_id: str, code: str) -> Optional[List[str]]:
    """The first correct code turns enrollment on and mints the recovery codes (returned once)."""
    state = totp_state(conn, user_id)
    if not state or state["confirmed"]:
        return None
    ok, counter = verify_totp(state["secret"], code)
    if not ok:
        return None
    conn.execute("UPDATE auth_totp SET confirmed = 1, last_counter = ? WHERE user_id = ?", (counter, user_id))
    codes = new_recovery_codes()
    conn.execute("DELETE FROM auth_recovery_codes WHERE user_id = ?", (user_id,))
    conn.executemany("INSERT INTO auth_recovery_codes (user_id, code_hash, used_at) VALUES (?, ?, NULL)",
                     [(user_id, hash_recovery_code(c)) for c in codes])
    return codes


def check_second_factor(conn: sqlite3.Connection, user_id: str, code: str) -> bool:
    """A TOTP code (once per window) or an unused recovery code (once, ever)."""
    state = totp_state(conn, user_id)
    if not state or not state["confirmed"]:
        return False
    ok, counter = verify_totp(state["secret"], code, last_counter=state["last_counter"])
    if ok:
        conn.execute("UPDATE auth_totp SET last_counter = ? WHERE user_id = ?", (counter, user_id))
        return True
    digest = hash_recovery_code(code)
    cur = conn.execute("UPDATE auth_recovery_codes SET used_at = ? WHERE user_id = ? AND code_hash = ? AND used_at IS NULL",
                       (_now().isoformat(), user_id, digest))
    return cur.rowcount == 1


def users_without_totp(conn: sqlite3.Connection) -> List[str]:
    rows = conn.execute("""SELECT u.username FROM users u LEFT JOIN auth_totp t ON t.user_id = u.id
                           WHERE u.is_active = 1 AND (t.confirmed IS NULL OR t.confirmed = 0)""").fetchall()
    return [r[0] for r in rows]


# --------------------------------------------------------------------------- login challenge (between the factors)

def new_login_challenge(conn: sqlite3.Connection, user_id: str, address: str, ttl_seconds: int = 300) -> str:
    challenge = secrets.token_urlsafe(32)
    conn.execute("DELETE FROM auth_login_challenges WHERE expires_at < ?", (_now().isoformat(),))
    conn.execute("INSERT INTO auth_login_challenges (challenge, user_id, address, expires_at) VALUES (?, ?, ?, ?)",
                 (challenge, user_id, address, (_now() + timedelta(seconds=ttl_seconds)).isoformat()))
    return challenge


def take_login_challenge(conn: sqlite3.Connection, challenge: str, address: str) -> Optional[str]:
    """Returns the user id once; the challenge is consumed whether or not the code then passes."""
    row = conn.execute("SELECT user_id, address, expires_at FROM auth_login_challenges WHERE challenge = ?",
                       (challenge,)).fetchone()
    if not row:
        return None
    conn.execute("DELETE FROM auth_login_challenges WHERE challenge = ?", (challenge,))
    if datetime.fromisoformat(row[2]) < _now() or (row[1] or "") != (address or ""):
        return None
    return row[0]


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


# --------------------------------------------------------------------------- QR (SVG) for enrollment

def qr_svg(data: str) -> str:
    """An SVG QR code for the otpauth URI, or '' if the qrcode package is missing (the manual key
    is always shown too)."""
    try:
        import qrcode  # type: ignore
        import qrcode.image.svg  # type: ignore
    except Exception:  # pylint: disable=broad-except
        return ""
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=6, border=2)
    from io import BytesIO
    buf = BytesIO()
    img.save(buf)
    return buf.getvalue().decode("utf-8")
