"""REQUIREMENTS.md 11m -- login for access from the internet.

Password + authenticator-app code, strikes and bans, hardened sessions, the voice WebSocket
behind the same session. The module is standard-library only; nothing here phones anywhere.
"""
from __future__ import annotations

import base64
import hashlib
import sqlite3
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "openfist-service"))
import auth_security as a  # noqa: E402


@pytest.fixture(autouse=True)
def _ban_file(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_BAN_FILE", str(tmp_path / "security" / "banned-addresses.txt"))
    yield


def _db():
    c = sqlite3.connect(":memory:")
    a.ensure_tables(c)
    c.execute("CREATE TABLE users (id TEXT, username TEXT, is_active INTEGER)")
    c.execute("INSERT INTO users VALUES ('u1', 'alex', 1)")
    return c


# --------------------------------------------------------------------------- passwords

def test_passwords_are_pbkdf2_with_a_per_user_salt_and_old_hashes_upgrade():
    h1, h2 = a.hash_password("correct horse"), a.hash_password("correct horse")
    assert h1 != h2 and h1.startswith("pbkdf2$600000$")
    assert a.verify_password("correct horse", h1) == (True, False)
    assert a.verify_password("wrong", h1) == (False, False)
    legacy = "salt$" + hashlib.sha256(b"saltcorrect horse").hexdigest()   # the old single-round shape
    assert a.verify_password("correct horse", legacy) == (True, True)       # accepted, and flagged for re-hash


# --------------------------------------------------------------------------- TOTP

def test_totp_matches_the_rfc_6238_test_vectors():
    secret = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
    assert a.totp_code(secret, at=59) == "287082"
    assert a.totp_code(secret, at=1111111109) == "081804"
    assert a.totp_code(secret, at=1234567890) == "005924"


def test_a_code_is_accepted_once_and_the_window_tolerates_clock_drift():
    secret = a.new_totp_secret()
    now = 1_700_000_000.0
    ok, counter = a.verify_totp(secret, a.totp_code(secret, at=now - 30), at=now)
    assert ok                                                   # one step behind: fine
    assert a.verify_totp(secret, a.totp_code(secret, at=now - 30), at=now, last_counter=counter) == (False, -1)  # replay
    assert a.verify_totp(secret, a.totp_code(secret, at=now + 90), at=now)[0] is False               # too far


def test_enrollment_confirms_with_a_code_and_mints_recovery_codes_once():
    c = _db()
    assert a.users_without_totp(c) == ["alex"]
    secret = a.begin_totp_enrollment(c, "u1")
    a.confirm_totp_enrollment(c, "u1", "000000")                          # a wrong code never confirms
    assert a.totp_state(c, "u1")["confirmed"] is False
    codes = a.confirm_totp_enrollment(c, "u1", a.totp_code(secret))
    assert codes and len(codes) == 8 and all("-" in x for x in codes)
    assert a.users_without_totp(c) == []
    assert a.check_second_factor(c, "u1", codes[3]) is True
    assert a.check_second_factor(c, "u1", codes[3]) is False              # one use, ever
    assert a.check_second_factor(c, "u1", a.totp_code(secret, step_offset=1)) is True


def test_the_otpauth_uri_is_what_authenticator_apps_expect():
    uri = a.otpauth_uri("ABC234", "alex")
    assert uri.startswith("otpauth://totp/OpenFist:alex?secret=ABC234&issuer=OpenFist")
    assert "digits=6" in uri and "period=30" in uri


# --------------------------------------------------------------------------- strikes and bans

def test_two_wrong_passwords_from_outside_are_a_permanent_ban_by_default(monkeypatch):
    """'2 attempts and permanent ban.'"""
    monkeypatch.delenv("OPENFIST_AUTH_BAN_AFTER", raising=False)
    monkeypatch.delenv("OPENFIST_AUTH_BAN_SECONDS", raising=False)
    c = _db()
    assert a.record_failure(c, "8.8.8.8", "alex", "wrong password") is None
    ban = a.record_failure(c, "8.8.8.8", "alex", "wrong password")
    assert ban and ban["expires_at"] is None
    assert a.is_banned(c, "8.8.8.8")["address"] == "8.8.8.8"
    assert a.lift_ban(c, "8.8.8.8") and a.is_banned(c, "8.8.8.8") is None


def test_the_house_never_bans_itself():
    c = _db()
    for addr in ("192.168.1.20", "10.0.0.5", "127.0.0.1", "172.20.0.3"):
        for _ in range(5):
            assert a.record_failure(c, addr, "alex", "wrong password") is None
        assert a.is_banned(c, addr) is None


def test_the_strike_count_and_duration_are_his_to_set(monkeypatch):
    monkeypatch.setenv("OPENFIST_AUTH_BAN_AFTER", "3")
    monkeypatch.setenv("OPENFIST_AUTH_BAN_SECONDS", "3600")
    c = _db()
    assert a.record_failure(c, "8.8.8.8", "alex", "x") is None
    assert a.record_failure(c, "8.8.8.8", "alex", "x") is None
    ban = a.record_failure(c, "8.8.8.8", "alex", "x")
    assert ban and ban["expires_at"] is not None


# --------------------------------------------------------------------------- client address

def test_forwarded_for_is_believed_only_from_the_tls_front():
    proxies = ["172.16.0.0/12", "127.0.0.1"]
    assert a.client_address("172.18.0.6", "8.8.4.4, 172.18.0.6", proxies) == "8.8.4.4"
    assert a.client_address("8.8.8.8", "192.168.1.5", proxies) == "8.8.8.8"    # a stranger claiming to be the house
    assert a.client_address("", "8.8.4.4", proxies) == ""


def test_login_challenges_are_single_use_bound_to_the_address_and_expire():
    c = _db()
    ch = a.new_login_challenge(c, "u1", "8.8.8.8")
    assert a.take_login_challenge(c, ch, "1.1.1.1") is None       # a different address cannot finish it (and it is consumed)
    ch = a.new_login_challenge(c, "u1", "8.8.8.8")
    assert a.take_login_challenge(c, ch, "8.8.8.8") == "u1"
    assert a.take_login_challenge(c, ch, "8.8.8.8") is None
    ch = a.new_login_challenge(c, "u1", "8.8.8.8", ttl_seconds=-1)
    assert a.take_login_challenge(c, ch, "8.8.8.8") is None


# --------------------------------------------------------------------------- the service wiring

def _main():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    return src


def test_the_service_uses_the_module_not_its_own_sha256():
    src = _main()
    assert "import auth_security" in src
    assert "return auth_security.hash_password(password)" in src
    assert 'hashlib.sha256((salt + password).encode())' not in src


def test_banned_addresses_get_403_before_anything_else_and_sockets_check_the_session():
    src = _main()
    mw = src[src.index("async def auth_middleware("):src.index("def websocket_user(")]
    assert "auth_security.is_banned(conn, address)" in mw and "status_code=403" in mw
    assert mw.index("is_banned") < mw.index("AUTH_PUBLIC_PATHS")      # a ban beats a public path
    ws = src[src.index('@app.websocket("/ws/voice")'):src.index('@app.websocket("/ws/voice")') + 600]
    assert "websocket_user(ws) is None" in ws and "4401" in ws


def test_login_is_two_steps_and_off_lan_needs_a_second_factor():
    src = _main()
    login = src[src.index("async def auth_login("):src.index("async def auth_login_code(")]
    assert "new_login_challenge" in login and '"totp_required": True' in login
    assert "AUTH_REQUIRE_TOTP and not on_lan" in login and "status_code=403" in login
    code = src[src.index("async def auth_login_code("):src.index("async def auth_logout(")]
    assert "take_login_challenge" in code and "check_second_factor" in code and "record_failure" in code


def test_sessions_are_httponly_and_secure_over_https_and_bans_lift_only_from_the_lan():
    src = _main()
    assert 'set_cookie("openfist_token", token, httponly=True, samesite="lax",' in src
    assert "secure=_session_cookie_secure(request)" in src
    unban = src[src.index("async def auth_unban("):src.index("async def auth_list_users(")]
    assert "is_private_or_loopback(request_client_address(request))" in unban and "status_code=403" in unban


def test_first_account_only_from_the_lan_and_passwords_are_ten_chars():
    src = _main()
    reg = src[src.index("async def auth_register("):src.index("async def auth_login(")]
    assert "len(password) < 10" in reg
    assert "The first account can only be created from the local network" in reg


def test_the_login_page_and_module_ship_in_the_image():
    assert (REPO / "openfist-service" / "static" / "login.html").is_file()
    dockerfile = (REPO / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY auth_security.py" in dockerfile
    assert "qrcode==" in (REPO / "openfist-service" / "requirements.txt").read_text(encoding="utf-8")
    src = _main()
    assert '"/login"' in src and '_load_static_text("login.html")' in src


# --------------------------------------------------------------------------- the whole flow, in-process

@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_AUTH_ENABLED", "true")
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(tmp_path / "of.db"))
    monkeypatch.setenv("OPENFIST_TRUSTED_PROXIES", "127.0.0.1")
    monkeypatch.delenv("OPENFIST_AUTH_BAN_AFTER", raising=False)
    monkeypatch.setenv("OPENFIST_BAN_FILE", str(tmp_path / "security" / "banned-addresses.txt"))
    import importlib
    import openfist_main as mod
    importlib.reload(mod)
    mod.ensure_memory_db()
    mod.ensure_platform_tables()
    from fastapi.testclient import TestClient
    return TestClient(mod.app, base_url="http://testserver", client=("127.0.0.1", 50000))  # the peer is the TLS front


def _as(client, address):
    """The TLS front (127.0.0.1, trusted) forwarding a request from `address`."""
    return {"X-Forwarded-For": address}


def test_end_to_end_password_then_code_then_a_stranger_is_banned(client):
    lan, outside = _as(client, "192.168.1.20"), _as(client, "8.8.8.8")
    # first account: LAN only
    r = client.post("/api/auth/register", json={"username": "alex", "password": "correct horse battery"}, headers=outside)
    assert r.status_code == 403
    r = client.post("/api/auth/register", json={"username": "alex", "password": "correct horse battery"}, headers=lan)
    assert r.status_code == 200 and r.json()["role"] == "admin"
    # no second factor yet: LAN login works, off-LAN login is refused
    r = client.post("/api/auth/login", json={"username": "alex", "password": "correct horse battery"}, headers=outside)
    assert r.status_code == 403
    assert client.get("/health", headers=outside).status_code == 200   # a RIGHT password is not a strike: the owner is not banned
    r = client.post("/api/auth/login", json={"username": "alex", "password": "correct horse battery"}, headers=lan)
    assert r.status_code == 200 and r.json()["totp_enrolled"] is False
    token = r.json()["token"]
    auth = {"X-Auth-Token": token, **lan}
    # enroll
    r = client.post("/api/auth/totp/setup", json={}, headers=auth)
    assert r.status_code == 200 and r.json()["otpauth_uri"].startswith("otpauth://totp/OpenFist:alex")
    secret = r.json()["secret"]
    r = client.post("/api/auth/totp/confirm", json={"code": a.totp_code(secret)}, headers=auth)
    assert r.status_code == 200 and len(r.json()["recovery_codes"]) == 8
    # from now on: password -> challenge -> code
    r = client.post("/api/auth/login", json={"username": "alex", "password": "correct horse battery"}, headers=outside)
    assert r.status_code == 200 and r.json()["totp_required"] is True
    challenge = r.json()["challenge"]
    r = client.post("/api/auth/login/code", json={"challenge": challenge, "code": a.totp_code(secret, step_offset=1)}, headers=outside)
    assert r.status_code == 200 and r.json()["totp_enrolled"] is True
    outside_token = r.json()["token"]
    r = client.get("/api/auth/status", headers={"X-Auth-Token": outside_token, **outside})
    assert r.json()["user"]["username"] == "alex" and r.json()["totp_enrolled"] is True
    # a stranger with a wrong password: banned on the second strike, 403 on everything after
    stranger = _as(client, "93.184.216.34")
    r = client.post("/api/auth/login", json={"username": "alex", "password": "nope nope nope"}, headers=stranger)
    assert r.status_code == 401 and client.get("/health", headers=stranger).status_code == 200
    r = client.post("/api/auth/login", json={"username": "alex", "password": "nope nope nope"}, headers=stranger)
    assert r.status_code == 401
    r = client.get("/health", headers=stranger)
    assert r.status_code == 403
    r = client.get("/api/auth/status", headers={"X-Auth-Token": outside_token, **stranger})
    assert r.status_code == 403
    # the house is untouched, and the admin can lift the ban -- from the LAN only
    assert client.get("/health", headers=lan).status_code == 200
    r = client.delete("/api/auth/bans/93.184.216.34", headers={"X-Auth-Token": outside_token, **outside})
    assert r.status_code == 403
    r = client.delete("/api/auth/bans/93.184.216.34", headers=auth)
    assert r.status_code == 200 and r.json()["lifted"] is True
    assert client.get("/health", headers=stranger).status_code == 200


def test_anonymous_visitors_are_sent_to_the_login_page_and_the_voice_socket_refuses_them(client):
    lan = _as(client, "192.168.1.20")
    r = client.get("/", headers=lan, follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "/login"
    assert client.get("/login", headers=lan).status_code == 200
    assert client.get("/api/capabilities", headers=lan).status_code == 401
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/ws/voice", headers=lan):
            pass
    assert exc.value.code == 4401


def test_the_login_page_offers_to_create_the_first_account_on_a_fresh_install(client):
    lan = _as(client, "192.168.1.20")
    s = client.get("/api/auth/status", headers=lan).json()
    assert s["needs_first_account"] is True and s["on_lan"] is True
    html = (REPO / "openfist-service" / "static" / "login.html").read_text(encoding="utf-8")
    assert 'id="first"' in html and "needs_first_account" in html and "enroll=1" in html


def test_masqueraded_addresses_are_recognised_and_reported():
    """Rancher/Docker rewrite every client to their own address; a ban on that address bans
    the world and the LAN exemption admits it. The status must say so, so nobody forwards a
    router port on top of it (observed 2026-09-06: client_address 192.168.127.1 for everyone)."""
    for addr in ("172.18.0.6", "192.168.127.1", "192.168.143.2"):
        assert a.address_is_masqueraded(addr), addr
    for addr in ("192.168.1.20", "10.0.0.5", "93.184.216.34", "127.0.0.1"):   # loopback via the native front is honest
        assert not a.address_is_masqueraded(addr), addr
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert '"masqueraded": auth_security.address_is_masqueraded' in src
    ui = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    assert "data.masqueraded" in ui and "Do not forward a router port" in ui


def test_the_ban_list_is_a_plain_file_he_can_read_edit_or_delete(tmp_path, monkeypatch):
    """'The ban list can be very clear at the root app level. If I mess up, I can delete the file.'"""
    path = tmp_path / "security" / "banned-addresses.txt"
    monkeypatch.setenv("OPENFIST_BAN_FILE", str(path))
    monkeypatch.delenv("OPENFIST_AUTH_BAN_AFTER", raising=False)
    c = _db()
    a.record_failure(c, "8.8.8.8", "alex", "wrong password"); a.record_failure(c, "8.8.8.8", "alex", "wrong password")
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# OpenFist banned addresses") and "8.8.8.8" in text and "wrong password" in text
    assert a.is_banned(c, "8.8.8.8")
    # he deletes the line by hand -> lifted
    path.write_text("\n".join(ln for ln in text.splitlines() if not ln.startswith("8.8.8.8")) + "\n", encoding="utf-8")
    assert a.is_banned(c, "8.8.8.8") is None
    # he deletes the file -> everything lifted, and the service does not care
    a.record_failure(c, "8.8.4.4", "alex", "x"); a.record_failure(c, "8.8.4.4", "alex", "x"); assert a.is_banned(c, "8.8.4.4")
    path.unlink()
    assert a.is_banned(c, "8.8.4.4") is None and a.list_bans(c) == []
    assert (REPO / "docker-compose.yml").read_text(encoding="utf-8").count("./security:/app/security") == 1


def test_sessions_are_long_and_slide_while_in_use(client):
    lan = _as(client, "192.168.1.20")
    client.post("/api/auth/register", json={"username": "alex", "password": "correct horse battery"}, headers=lan)
    r = client.post("/api/auth/login", json={"username": "alex", "password": "correct horse battery"}, headers=lan)
    token = r.json()["token"]
    import openfist_main as mod
    assert mod.AUTH_SESSION_HOURS >= 24 * 90            # months, not days
    from datetime import datetime, timedelta, timezone
    with mod._auth_conn() as conn:
        # age the session as if it had 10 days left; the next use pushes it back out to the full lifetime
        conn.execute("UPDATE auth_sessions SET expires_at = ? WHERE token = ?",
                     ((datetime.now(timezone.utc) + timedelta(days=10)).isoformat(), token)); conn.commit()
    assert client.get("/api/auth/status", headers={"X-Auth-Token": token, **lan}).json()["user"]["username"] == "alex"
    with mod._auth_conn() as conn:
        expires = datetime.fromisoformat(conn.execute("SELECT expires_at FROM auth_sessions WHERE token = ?", (token,)).fetchone()[0])
    assert expires - datetime.now(timezone.utc) > timedelta(days=89)


# --------------------------------------------------------------------------- local automation token
# Stated 2026-09-07: "I think you can test this for me until it works, right?" -- the owner's own
# automation on the machine needs a way in that is not a password + authenticator code, and that
# way must be worthless from the internet.

def test_local_token_is_a_user_from_the_lan_and_nothing_from_the_internet(monkeypatch):
    import importlib
    import openfist_main as mod
    monkeypatch.setenv("OPENFIST_LOCAL_API_TOKEN", "x" * 40)
    assert mod.local_automation_user("x" * 40, "127.0.0.1")["role"] == "admin"
    assert mod.local_automation_user("x" * 40, "192.168.1.20") is not None
    assert mod.local_automation_user("x" * 40, "75.172.106.243") is None, "a public address never gets in on this token"
    assert mod.local_automation_user("y" * 40, "127.0.0.1") is None
    monkeypatch.setenv("OPENFIST_LOCAL_API_TOKEN", "")
    assert mod.local_automation_user("", "127.0.0.1") is None
    monkeypatch.setenv("OPENFIST_LOCAL_API_TOKEN", "short")
    assert mod.local_automation_user("short", "127.0.0.1") is None, "a weak token is off, not on"


def test_the_installer_generates_the_local_token_once():
    src = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")
    assert 'if not current.get("OPENFIST_LOCAL_API_TOKEN")' in src
    assert 'updates["OPENFIST_LOCAL_API_TOKEN"] = secrets.token_urlsafe(32)' in src
