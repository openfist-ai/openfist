"""REQUIREMENTS.md 11h -- HTTPS is part of installed.

2026-09-06: the phone opens OpenFist at http://192.168.1.10:8080, an insecure origin, so the
browser never offers the page a microphone.  He asked for a "full fledged cert for local https
and beyond", self-installed.  These tests pin the shape of that: a TLS front in the stack with a
pinned image, a local CA as the default issuer, the installer computing the names the certificate
must cover and trusting the CA on the machine, /trust for every other device, and the public
certificate strictly opt-in behind the login.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("openfist_install_tls", REPO / "scripts" / "install.py")
install = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(install)  # type: ignore[union-attr]


def _service_block(name: str, path: Path = REPO / "docker-compose.yml") -> str:
    """The text of one compose service (the suite runs on a bare interpreter -- no PyYAML)."""
    text = path.read_text(encoding="utf-8")
    after = text.split(f"\n  {name}:\n", 1)[1]
    return re.split(r"\n  [a-z][a-z0-9_-]*:\n", after, maxsplit=1)[0]


def _caddyfile() -> str:
    return (REPO / "tls" / "Caddyfile").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- the TLS front

def test_the_stack_has_a_tls_front_with_a_pinned_image():
    svc = _service_block("openfist-tls")
    assert "context: ./tls" in svc            # built from tls/Dockerfile ...
    dockerfile = (REPO / "tls" / "Dockerfile").read_text(encoding="utf-8")
    pins = re.findall(r"FROM caddy:(\d+\.\d+\.\d+)", dockerfile)
    assert len(pins) == 2 and len(set(pins)) == 1, pins   # ... both stages pinned to one version
    assert "caddy-dns/porkbun" in dockerfile and "caddy-dns/cloudflare" in dockerfile
    assert '"${OPENFIST_TLS_PORT:-8443}:8443"' in svc
    assert re.search(r"env_file:\s*\n\s*- \.env", svc)  # OPENFIST_TLS_* reaches the container
    assert "./tls/Caddyfile:/etc/caddy/Caddyfile:ro" in svc
    assert "./tls/conf.d:/etc/caddy/conf.d:ro" in svc
    assert "./tls/data:/data" in svc  # the CA is readable by the installer


def test_the_default_issuer_is_the_local_ca_and_never_phones_home():
    text = _caddyfile()
    assert "tls internal" in text
    assert "{$OPENFIST_TLS_SITES:https://localhost:8443}" in text
    assert "skip_install_trust" in text          # the container does not try to touch a trust store
    # IP URLs carry no SNI and Docker NAT hides the host address: without this, https://<ip> is a
    # handshake failure even though the IP certificate exists (2026-09-06).
    assert "default_sni {$OPENFIST_TLS_DEFAULT_SNI:localhost}" in text
    assert "reverse_proxy openfist:8080" in text
    assert "/openfist-root-ca.crt" in text       # devices can fetch the CA from the https side too


def test_the_public_certificate_arrives_through_the_dns_challenge_not_an_open_port():
    text = _caddyfile()
    assert "import /etc/caddy/conf.d/*.caddy" in text    # the public block only exists when configured
    assert "disabled.invalid" not in text
    base = _service_block("openfist-tls")
    assert ':443"' not in base and '"80:80"' not in base  # 80/443 never by default


def test_opening_public_ports_needs_an_explicit_ask_and_the_login():
    """docker-compose.public-tls.yml (80/443, HTTP challenge) is for a name reachable from the
    internet. Never merged by a domain alone -- the DNS route needs no port -- and never without
    the login: an exposed desktop controller without one is not a configuration."""
    assert "public-tls" not in " ".join(install.compose_files("wsl2", {"OPENFIST_TLS_DOMAIN": "openfist.example.com"}))
    assert "public-tls" not in " ".join(install.compose_files("wsl2", {"OPENFIST_TLS_PUBLIC_PORTS": "true"}))
    both = install.compose_files("wsl2", {"OPENFIST_TLS_PUBLIC_PORTS": "true", "OPENFIST_AUTH_ENABLED": "true"})
    assert "docker-compose.public-tls.yml" in " ".join(both)


def test_the_tls_data_dir_is_ignored_but_the_caddyfile_is_tracked():
    ignore = (REPO / ".gitignore").read_text(encoding="utf-8")
    assert "tls/data/" in ignore
    assert (REPO / "tls" / "Caddyfile").is_file()


# --------------------------------------------------------------------------- the installer

def test_the_certificate_covers_every_name_this_machine_answers_to(monkeypatch):
    monkeypatch.setattr(install, "lan_addresses", lambda: ["192.168.1.10"])
    monkeypatch.setattr(install.socket, "gethostname", lambda: "Alex-PC")
    sites = install.tls_sites(8443)
    assert sites.split(", ") == ["https://localhost:8443", "https://127.0.0.1:8443",
                                 "https://192.168.1.10:8443", "https://alex-pc:8443"]


def test_recomputing_the_site_list_keeps_names_someone_added_by_hand(monkeypatch):
    monkeypatch.setattr(install, "lan_addresses", lambda: ["10.0.0.5"])
    monkeypatch.setattr(install.socket, "gethostname", lambda: "box")
    sites = install.tls_sites(8443, "https://openfist.lan:8443, https://localhost:8443")
    assert sites.endswith("https://openfist.lan:8443")
    assert sites.count("https://localhost:8443") == 1


def test_lan_addresses_never_include_loopback_or_link_local(monkeypatch):
    class FakeSock:
        def __init__(self, *a): pass
        def connect(self, *a): pass
        def getsockname(self): return ("127.0.0.1", 0)
        def close(self): pass
    monkeypatch.setattr(install.socket, "socket", FakeSock)
    monkeypatch.setattr(install.socket, "gethostbyname_ex", lambda h: (h, [], ["127.0.0.1", "169.254.3.3", "192.168.9.9"]))
    assert install.lan_addresses() == ["192.168.9.9"]


def test_the_installer_trusts_the_ca_in_a_user_store_on_each_platform(tmp_path, monkeypatch):
    ca = tmp_path / "root.crt"; ca.write_text("-----BEGIN CERTIFICATE-----\nx\n-----END CERTIFICATE-----\n")
    calls = []
    class Done:
        returncode = 0; stdout = ""; stderr = ""
    monkeypatch.setattr(install, "run", lambda cmd, **kw: (calls.append(list(cmd)), Done())[1])
    report = install.Report()
    monkeypatch.setattr(install, "windows_is_elevated", lambda: True)
    assert install.trust_ca_on_this_machine(ca, {"os": "windows"}, report)
    assert calls[-1][:4] == ["certutil", "-addstore", "-f", "Root"]   # machine store: silent
    monkeypatch.setattr(install, "windows_is_elevated", lambda: False)
    assert install.trust_ca_on_this_machine(ca, {"os": "windows"}, report)
    assert calls[-1][:4] == ["certutil", "-user", "-addstore", "-f"]   # user store: one OS prompt
    assert install.trust_ca_on_this_machine(ca, {"os": "macos"}, report)
    assert calls[-1][:3] == ["security", "add-trusted-cert", "-r"] and "login.keychain-db" in calls[-1][5]


def test_a_failed_trust_step_is_a_warning_with_the_reason_not_a_silent_ok(tmp_path, monkeypatch):
    ca = tmp_path / "root.crt"; ca.write_text("x")
    class Done:
        returncode = 1; stdout = "CertUtil: -addstore command FAILED"; stderr = ""
    monkeypatch.setattr(install, "run", lambda cmd, **kw: Done())
    monkeypatch.setattr(install, "windows_is_elevated", lambda: True)
    report = install.Report()
    assert not install.trust_ca_on_this_machine(ca, {"os": "windows"}, report)
    entries = [e for e in report.rows if e[0] == "https trust"]
    assert entries and entries[-1][1] == install.Report.WARN and "FAILED" in entries[-1][2]


def test_ensure_env_writes_the_tls_keys(monkeypatch, tmp_path):
    monkeypatch.setattr(install, "REPO", tmp_path)
    (tmp_path / ".env.example").write_text("OPENFIST_PORT=8080\n")
    monkeypatch.setattr(install, "lan_addresses", lambda: ["192.168.1.10"])
    monkeypatch.setattr(install.socket, "gethostname", lambda: "pc")
    monkeypatch.setattr(install, "register_with_names_service", lambda env, report: {
        "OPENFIST_NAMES_ID": "k7m2p9q4rs", "OPENFIST_NAMES_KEY": "s", "OPENFIST_NAMES_DOMAIN": "k7m2p9q4rs.of.example.net"})
    env = install.ensure_env({"os": "windows", "accelerator": "cuda"}, install.Report())
    assert env["OPENFIST_NAMES_DOMAIN"] == "k7m2p9q4rs.of.example.net"   # registration lands in .env
    assert env["OPENFIST_TLS_PORT"] == "8443"
    assert "https://192.168.1.10:8443" in env["OPENFIST_TLS_SITES"]
    assert env["OPENFIST_TLS_DEFAULT_SNI"] == "192.168.1.10"


def test_install_runs_the_https_step_after_the_stack_is_up():
    src = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")
    main = src[src.index("def main("):]
    assert "install_tls(env, info, report)" in main
    assert main.index("install_stack(") < main.index("install_tls(")


# --------------------------------------------------------------------------- the app's side

def test_the_service_serves_trust_and_the_ca_over_plain_http_too():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert '@app.get("/trust"' in src
    assert '@app.get("/openfist-root-ca.crt")' in src
    assert '@app.get("/api/tls")' in src
    assert "application/x-x509-ca-cert" in src
    assert "./tls/data:/app/tls-data:ro" in _service_block("openfist")


def test_the_trust_page_covers_every_device_he_uses():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    page = src[src.index('async def trust_page'):src.index('@app.get("/debug-ui"')]
    for platform_name in ("iPhone", "Android", "Mac", "Windows", "Linux"):
        assert platform_name in page, platform_name
    assert "Certificate Trust Settings" in page   # the iOS step everyone misses


def test_the_ui_points_a_phone_at_https_and_trust_not_at_localhost():
    ui = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    assert "fetch('/api/tls')" in ui
    assert "/trust" in ui
    assert "tlsInfo.https_url" in ui


def test_env_example_documents_https_with_the_public_route_commented_out():
    text = (REPO / ".env.example").read_text(encoding="utf-8")
    assert "OPENFIST_TLS_PORT=8443" in text
    assert "OPENFIST_TLS_SITES=" in text
    assert "#OPENFIST_TLS_DOMAIN=" in text   # opt-in, shipped off
    assert "OPENFIST_TLS_DNS_PROVIDER" in text and "OPENFIST_TLS_DNS_API_KEY" in text


def test_an_unanswered_trust_prompt_is_reported_not_a_crash(tmp_path, monkeypatch):
    """2026-09-06: certutil -user hung 60 s on the Windows consent dialog and the installer
    died with a traceback. A timeout is a WARN with what to do, never an exception."""
    ca = tmp_path / "root.crt"; ca.write_text("x")
    def hang(cmd, **kw):
        raise install.subprocess.TimeoutExpired(cmd, 1)
    monkeypatch.setattr(install, "run", hang)
    monkeypatch.setattr(install, "windows_is_elevated", lambda: False)
    report = install.Report()
    assert not install.trust_ca_on_this_machine(ca, {"os": "windows"}, report)
    row = [r for r in report.rows if r[0] == "https trust"][-1]
    assert row[1] == install.Report.WARN and "re-run" in row[2]


def test_the_default_certificate_is_the_home_network_address_not_a_vpn_adapter():
    """2026-09-06: the default-route probe returned 10.42.135.18 (a virtual adapter) and the
    phone, typing https://192.168.1.10:8443, got a certificate for the wrong address."""
    assert install.primary_lan_address(["10.42.135.18", "172.20.0.1", "192.168.1.10"]) == "192.168.1.10"
    assert install.primary_lan_address(["172.20.0.1", "10.0.0.7"]) == "10.0.0.7"
    assert install.primary_lan_address([]) == "localhost"


# --------------------------------------------------------------------------- the public certificate (11k)

def test_no_domain_means_no_public_block_and_no_outbound_call(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "PUBLIC_CADDY_PATH", tmp_path / "public.caddy")
    (tmp_path / "public.caddy").write_text("stale")
    calls = []
    monkeypatch.setattr(install, "ensure_dns_record", lambda *a, **k: calls.append(a) or True)
    assert install.configure_public_tls({}, install.Report()) is None
    assert not (tmp_path / "public.caddy").exists()   # a stale block is removed
    assert calls == []


def test_a_domain_without_credentials_falls_back_honestly(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "PUBLIC_CADDY_PATH", tmp_path / "public.caddy")
    report = install.Report()
    assert install.configure_public_tls({"OPENFIST_TLS_DOMAIN": "openfist.example.net"}, report) is None
    rows = [r for r in report.rows if r[0] == "public https"]
    assert rows[0][1] == install.Report.FAIL and "OPENFIST_TLS_DNS_API_KEY" in rows[0][2]   # the reason, named
    assert rows[-1][1] == install.Report.SKIP                                               # then the local CA


def test_the_public_block_uses_the_dns_challenge_and_keeps_secrets_in_the_environment():
    cfg = {"domain": "openfist.example.net", "provider": "porkbun", "api_key": "pk_secret",
           "api_secret": "sk_secret", "email": "a@b.c", "port": "8443"}
    text = install.render_public_caddy(cfg)
    assert text.startswith("#") and "https://openfist.example.net:8443 {" in text
    assert "dns porkbun" in text and "{$OPENFIST_TLS_DNS_API_KEY}" in text and "{$OPENFIST_TLS_DNS_API_SECRET}" in text
    assert "pk_secret" not in text and "sk_secret" not in text      # the file is not where secrets live
    assert "email a@b.c" in text and "reverse_proxy openfist:8080" in text
    cf = install.render_public_caddy({**cfg, "provider": "cloudflare"})
    assert "dns cloudflare {$OPENFIST_TLS_DNS_API_KEY}" in cf


def test_the_installer_points_the_name_at_the_lan_address_idempotently(monkeypatch):
    """Porkbun: an existing correct record is left alone; a wrong one is edited; none is created."""
    seen = []
    state = {"records": [{"content": "192.168.1.10"}]}
    def fake_post(url, payload, headers=None, method="POST", timeout=20.0):
        seen.append(url)
        if "retrieveByNameType" in url:
            return 200, {"status": "SUCCESS", "records": state["records"]}
        return 200, {"status": "SUCCESS"}
    monkeypatch.setattr(install, "_json_post", fake_post)
    cfg = {"domain": "openfist.example.net", "provider": "porkbun", "api_key": "k", "api_secret": "s", "email": "", "port": "8443"}
    report = install.Report()
    assert install.ensure_dns_record(cfg, "192.168.1.10", report)
    assert not any("create" in u or "edit" in u for u in seen)            # already right: untouched
    state["records"] = [{"content": "10.0.0.9"}]; seen.clear()
    assert install.ensure_dns_record(cfg, "192.168.1.10", report)
    assert any("editByNameType/example.net/A/openfist" in u for u in seen)
    state["records"] = []; seen.clear()
    assert install.ensure_dns_record(cfg, "192.168.1.10", report)
    assert any(u.endswith("/dns/create/example.net") for u in seen)


def test_a_registrar_refusal_is_a_failure_with_its_message_not_a_silent_fallback(monkeypatch):
    monkeypatch.setattr(install, "_json_post", lambda *a, **k: (403, {"status": "ERROR", "message": "Invalid API key"}))
    report = install.Report()
    cfg = {"domain": "openfist.example.net", "provider": "porkbun", "api_key": "k", "api_secret": "s", "email": "", "port": "8443"}
    assert not install.ensure_dns_record(cfg, "192.168.1.10", report)
    assert "Invalid API key" in [r for r in report.rows if r[0] == "dns record"][-1][2]


def test_a_router_that_hides_private_dns_answers_is_named(monkeypatch):
    monkeypatch.setattr(install.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("0.0.0.0", 0))])
    ok, detail = install.resolver_returns_lan_address("openfist.example.net", "192.168.1.10")
    assert not ok and "192.168.1.10" in detail
    src = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")
    assert "rebind protection" in src


def test_no_warning_is_proved_the_way_a_browser_would_not_with_pythons_openssl(monkeypatch):
    """Python 3.9's OpenSSL rejected a valid Let's Encrypt chain as expired (old cross-sign path)
    while curl.exe (Schannel), PowerShell and every browser accepted it (2026-09-06)."""
    src = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")
    body = src[src.index("def verify_public_tls("):src.index("def readiness_through_the_front(")]
    assert "fetch_with_os_trust(url)" in body and "cafile" not in body
    calls = []
    class Done:
        stdout = "200"; stderr = ""; returncode = 0
    monkeypatch.setattr(install, "IS_WINDOWS", True)
    monkeypatch.setattr(install.shutil, "which", lambda name: "C:/Windows/System32/curl.exe")
    monkeypatch.setattr(install, "run", lambda cmd, **kw: (calls.append(cmd), Done())[1])
    ok, detail = install.fetch_with_os_trust("https://n.of.example.net:8443/health")
    assert ok and calls[-1][0] == "curl.exe" and "--max-time" in calls[-1]


def test_the_app_prefers_the_public_name_and_says_nothing_to_install(tmp_path, monkeypatch):
    import sys
    sys.path.insert(0, str(REPO / "openfist-service"))
    import openfist_main as mod
    # 11u: the block has to NAME the site; a file that merely exists proves nothing.
    public = tmp_path / "public.caddy"; public.write_text("https://openfist.example.net:8443 {\n}\n")
    monkeypatch.setenv("OPENFIST_TLS_DOMAIN", "openfist.example.net")
    monkeypatch.setenv("OPENFIST_TLS_PUBLIC_CADDY", str(public))
    monkeypatch.setenv("OPENFIST_TLS_NATIVE_CADDYFILE", str(tmp_path / "no-native-front"))
    info = mod.tls_info("192.168.1.10:8080")
    assert info["https_url"] == "https://openfist.example.net:8443/"
    assert info["public_domain"] == "openfist.example.net" and info["needs_trust_step"] is False
    monkeypatch.setenv("OPENFIST_TLS_PUBLIC_CADDY", str(tmp_path / "absent"))
    info = mod.tls_info("192.168.1.10:8080")
    assert info["https_url"] == "https://192.168.1.10:8443/" and info["needs_trust_step"] is True


# --------------------------------------------------------------------------- the name service (11l)

def test_the_caddy_image_carries_the_acmedns_module_the_name_service_speaks():
    dockerfile = (REPO / "tls" / "Dockerfile").read_text(encoding="utf-8")
    assert "caddy-dns/acmedns" in dockerfile


def test_the_name_service_is_opt_in_and_off_by_default():
    """Stated 2026-09-06: 'optional -- heavy on the word optional': an offline, privacy-guarding
    system sends nothing anywhere unless the person asks for a trusted name."""
    assert install.names_service_url({}) == ""
    assert install.names_service_url({"OPENFIST_NAMES_SERVICE": "off"}) == ""
    # no built-in service (11eu): "on" alone names nothing, so nothing is contacted
    assert install.DEFAULT_NAMES_SERVICE == ""
    assert install.names_service_url({"OPENFIST_NAMES_SERVICE": "on"}) == ""
    assert install.names_service_url({"OPENFIST_NAMES_SERVICE": "https://names.example.org/"}) == "https://names.example.org"
    text = (REPO / ".env.example").read_text(encoding="utf-8")
    assert "OPENFIST_NAMES_SERVICE=off" in text
    src = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")
    assert '"--trusted-name"' in src and '"--no-trusted-name"' in src
    ps1 = (REPO / "install.ps1").read_text(encoding="utf-8-sig")
    assert "--trusted-name" in ps1


def test_a_default_install_never_contacts_the_name_service(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("outbound call on a default install")
    monkeypatch.setattr(install, "_json_post", boom)
    report = install.Report()
    assert install.register_with_names_service({}, report) == {}
    row = [r for r in report.rows if r[0] == "https name"][-1]
    assert row[1] == install.Report.SKIP and "optional" in row[2]


def test_a_fresh_install_registers_once_and_keeps_its_identity(monkeypatch):
    calls = []
    monkeypatch.setattr(install, "_json_post", lambda url, payload, *a, **k: (calls.append(url), (201, {
        "username": "k7m2p9q4rs", "password": "secret", "name": "k7m2p9q4rs.of.example.net"}))[1])
    report = install.Report()
    got = install.register_with_names_service({"OPENFIST_NAMES_SERVICE": "https://names.example.org"}, report)
    assert got == {"OPENFIST_NAMES_ID": "k7m2p9q4rs", "OPENFIST_NAMES_KEY": "secret",
                   "OPENFIST_NAMES_DOMAIN": "k7m2p9q4rs.of.example.net"}
    assert calls == ["https://names.example.org/register"]
    # already registered: no second call, nothing rewritten
    calls.clear()
    assert install.register_with_names_service({**got, "OPENFIST_NAMES_SERVICE": "https://names.example.org"}, report) == {} and calls == []
    # own domain set: the service is not consulted at all
    assert install.register_with_names_service({"OPENFIST_TLS_DOMAIN": "openfist.example.net"}, report) == {} and calls == []


def test_an_unreachable_name_service_is_a_warning_and_the_local_ca_still_comes_up(monkeypatch):
    def down(*a, **k):
        raise install.urllib.error.URLError("no route")
    monkeypatch.setattr(install, "_json_post", down)
    report = install.Report()
    assert install.register_with_names_service({"OPENFIST_NAMES_SERVICE": "https://names.example.org"}, report) == {}
    row = [r for r in report.rows if r[0] == "https name"][-1]
    assert row[1] == install.Report.WARN and "local CA" in row[2]


def test_a_registered_install_gets_an_acmedns_site_block_with_no_secret_in_the_file():
    env = {"OPENFIST_NAMES_SERVICE": "https://names.example.org", "OPENFIST_NAMES_ID": "k7m2p9q4rs", "OPENFIST_NAMES_KEY": "secret",
           "OPENFIST_NAMES_DOMAIN": "k7m2p9q4rs.of.example.net"}
    assert install.public_tls_config({**env, "OPENFIST_NAMES_SERVICE": "off"}) is None   # opting out wins over old credentials
    cfg = install.public_tls_config(env)
    assert cfg and cfg["provider"] == "acmedns" and cfg["domain"] == "k7m2p9q4rs.of.example.net"
    text = install.render_public_caddy(cfg)
    assert "dns acmedns" in text and "server_url https://names.example.org" in text
    assert "{$OPENFIST_NAMES_KEY}" in text and "secret" not in text
    assert "https://k7m2p9q4rs.of.example.net:8443 {" in text


def test_an_own_domain_outranks_the_name_service():
    env = {"OPENFIST_TLS_DOMAIN": "openfist.example.net", "OPENFIST_TLS_DNS_API_KEY": "k",
           "OPENFIST_TLS_DNS_API_SECRET": "s", "OPENFIST_NAMES_ID": "x", "OPENFIST_NAMES_KEY": "y",
           "OPENFIST_NAMES_DOMAIN": "x.of.example.net"}
    assert install.public_tls_config(env)["provider"] == "porkbun"


def test_the_address_goes_to_the_name_service_with_the_install_credentials(monkeypatch):
    seen = {}
    def fake_post(url, payload, headers=None, method="POST", timeout=20.0):
        seen.update(url=url, payload=payload, headers=headers)
        return 200, {"ip": payload["ip"], "result": "updated"}
    monkeypatch.setattr(install, "_json_post", fake_post)
    cfg = install.public_tls_config({"OPENFIST_NAMES_SERVICE": "https://names.example.org", "OPENFIST_NAMES_ID": "k7m2p9q4rs",
                                     "OPENFIST_NAMES_KEY": "secret", "OPENFIST_NAMES_DOMAIN": "k7m2p9q4rs.of.example.net"})
    assert install.ensure_dns_record(cfg, "192.168.1.10", install.Report())
    assert seen["url"].endswith("/address") and seen["payload"] == {"ip": "192.168.1.10"}
    assert seen["headers"] == {"X-Api-User": "k7m2p9q4rs", "X-Api-Key": "secret"}


def test_the_worker_only_ever_names_private_addresses_and_hashes_keys():
    src = (REPO / "names-service" / "worker.js").read_text(encoding="utf-8")
    assert "PRIVATE_V4" in src and "192\\.168" in src and "10\\." in src
    assert "sha256Hex(password)" in src and "keyHash" in src        # the key is never stored in clear
    assert "proxied: false" in src                                  # the record must resolve to the LAN address itself
    assert "cf-connecting-ip" in src and "REGISTER_LIMIT_PER_HOUR" in src
    assert "appendTxtKeepingTwo" in src and "ttl: 60" in src   # acme-dns keeps two values, short TTL
    for route in ('"/register"', '"/update"', '"/address"', '"/health"'):
        assert route in src, route


def test_the_installer_identifies_itself_to_the_name_service():
    """Cloudflare's Browser Integrity Check refused Python's default User-Agent with error 1010."""
    src = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")
    body = src[src.index("def _json_post("):src.index("def ensure_dns_record(")]
    assert '"User-Agent": "OpenFist-installer/' in body


# --------------------------------------------------------------------------- a machine that cannot see its own name

def test_the_machine_gets_a_hosts_entry_for_its_own_name(tmp_path, monkeypatch):
    """2026-09-06: the PC's first resolver was a VPN's -- NXDOMAIN for the new name and 1.1.1.1
    blocked -- while public DNS was correct. The machine must reach its own name regardless."""
    hosts = tmp_path / "hosts"
    hosts.write_text("127.0.0.1 localhost\n10.0.0.9 old.of.example.net # openfist-name\n")
    monkeypatch.setattr(install, "hosts_file_path", lambda: hosts)
    report = install.Report()
    assert install.ensure_hosts_entry("abc123xyz9.of.example.net", "192.168.1.10", report)
    text = hosts.read_text()
    assert "192.168.1.10 abc123xyz9.of.example.net # openfist-name" in text
    assert "old.of.example.net" not in text          # the managed line is replaced, not accumulated
    assert "127.0.0.1 localhost" in text                  # everything else untouched
    assert install.ensure_hosts_entry("abc123xyz9.of.example.net", "192.168.1.10", report)
    assert text == hosts.read_text()                      # idempotent


def test_a_hosts_file_it_cannot_write_is_a_warning_not_a_crash(tmp_path, monkeypatch):
    hosts = tmp_path / "hosts"; hosts.write_text("x\n")
    monkeypatch.setattr(install, "hosts_file_path", lambda: hosts)
    def denied(*a, **k):
        raise PermissionError("denied")
    monkeypatch.setattr(type(hosts), "write_text", denied)
    report = install.Report()
    assert not install.ensure_hosts_entry("n.of.example.net", "192.168.1.10", report)
    assert [r for r in report.rows if r[0] == "hosts entry"][-1][1] == install.Report.WARN


def test_public_dns_is_checked_over_https_so_a_filtering_resolver_cannot_hide_the_truth():
    src = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")
    body = src[src.index("def public_dns_answer("):src.index("HOSTS_MARK =")]
    assert "https://cloudflare-dns.com/dns-query" in body and "application/dns-json" in body
    verify = src[src.index("def verify_public_tls("):src.index("def install_tls(")]
    assert "public_dns_answer(" in verify and '"local resolver"' in verify and '"public dns"' in verify


def test_the_public_block_does_not_wait_on_the_local_resolver():
    cfg = {"domain": "n.of.example.net", "provider": "acmedns", "api_key": "k", "api_secret": "",
           "acmedns_user": "n", "acmedns_server": "https://names.of.example.net", "email": "", "port": "8443"}
    text = install.render_public_caddy(cfg)
    assert "propagation_timeout -1" in text and "propagation_delay 30s" in text


def test_a_changed_site_block_restarts_the_tls_front():
    src = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")
    assert "def restart_tls_front(" in src
    tls = src[src.index("def install_tls("):src.index("def verify(")]
    assert "restart_tls_front(report, env)" in tls and "_TLS_BLOCK_CHANGED" in tls


def test_the_solver_gets_resolvers_that_answer_soa(monkeypatch):
    """Rancher's DNS shim answers A records and nothing for SOA; the ACME solver walks SOA to
    find the zone. The installer probes the host's resolvers and hands Caddy the ones that work."""
    monkeypatch.setattr(install, "host_dns_servers", lambda: ["192.168.127.1", "10.8.0.1", "1.1.1.1"])
    monkeypatch.setattr(install, "resolver_answers_soa", lambda srv, name, timeout=2.5: srv == "10.8.0.1")
    assert install.working_dns_resolvers("example.net") == ["10.8.0.1"]
    cfg = {"domain": "n.of.example.net", "provider": "acmedns", "api_key": "k", "api_secret": "",
           "acmedns_user": "n", "acmedns_server": "https://names.of.example.net", "email": "", "port": "8443",
           "resolvers": "10.8.0.1"}
    assert "resolvers 10.8.0.1" in install.render_public_caddy(cfg)
    assert "\t\tresolvers " not in install.render_public_caddy({**cfg, "resolvers": ""})


def test_the_soa_probe_is_a_real_dns_packet_and_fails_closed(monkeypatch):
    class Sock:
        def __init__(self, *a): pass
        def settimeout(self, t): pass
        def sendto(self, packet, addr):
            assert packet[-4:] == b"\x00\x06\x00\x01"   # QTYPE SOA, IN
            self.txn = packet[:2]
        def recvfrom(self, n):
            return self.txn + b"\x81\x80\x00\x01\x00\x00\x00\x01\x00\x00", ("x", 53)  # NOERROR, 1 authority record
        def close(self): pass
    monkeypatch.setattr(install.socket, "socket", Sock)
    assert install.resolver_answers_soa("10.8.0.1", "example.net")
    class Empty(Sock):
        def recvfrom(self, n):
            return self.txn + b"\x81\x80\x00\x01\x00\x00\x00\x00\x00\x00", ("x", 53)  # NOERROR, nothing (the shim)
    monkeypatch.setattr(install.socket, "socket", Empty)
    assert not install.resolver_answers_soa("192.168.127.1", "example.net")
    class Dead(Sock):
        def recvfrom(self, n):
            raise install.socket.timeout()
    monkeypatch.setattr(install.socket, "socket", Dead)
    assert not install.resolver_answers_soa("1.1.1.1", "example.net")


# --------------------------------------------------------------------------- the native front (11n)

def test_the_front_is_native_where_docker_masquerades_and_container_on_linux(monkeypatch):
    monkeypatch.setattr(install, "IS_WINDOWS", True); monkeypatch.setattr(install, "IS_MAC", False)
    assert install.tls_front_mode({}) == "native"
    monkeypatch.setattr(install, "IS_WINDOWS", False); monkeypatch.setattr(install, "IS_MAC", False)
    assert install.tls_front_mode({}) == "container"
    assert install.tls_front_mode({"OPENFIST_TLS_FRONT": "native"}) == "native"
    assert install.tls_upstream({"OPENFIST_TLS_FRONT": "native"}) == "127.0.0.1:8080"
    assert install.tls_upstream({"OPENFIST_TLS_FRONT": "container"}) == "openfist:8080"


def test_native_mode_binds_the_service_to_loopback_so_the_front_cannot_be_bypassed(monkeypatch, tmp_path):
    monkeypatch.setattr(install, "REPO", tmp_path)
    (tmp_path / ".env.example").write_text("OPENFIST_PORT=8080\n")
    monkeypatch.setattr(install, "lan_addresses", lambda: ["192.168.1.10"])
    monkeypatch.setattr(install.socket, "gethostname", lambda: "pc")
    monkeypatch.setattr(install, "register_with_names_service", lambda env, report: {})
    monkeypatch.setattr(install, "IS_WINDOWS", True)
    env = install.ensure_env({"os": "windows", "accelerator": "cuda"}, install.Report())
    assert env["OPENFIST_TLS_FRONT"] == "native" and env["OPENFIST_BIND"] == "127.0.0.1"
    assert "192.168.127.0/24" in env["OPENFIST_TRUSTED_PROXIES"]
    compose = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    assert '"${OPENFIST_BIND:-0.0.0.0}:${OPENFIST_PORT:-8080}:8080"' in compose
    assert '"${OPENFIST_BIND:-0.0.0.0}:${OPENFIST_VOICE_PORT:-8095}:8095"' in compose
    assert 'profiles: ["tls-container"]' in _service_block("openfist-tls")
    assert "--profile tls-container" in " ".join(install.compose_files("wsl2", {"OPENFIST_TLS_FRONT": "container"}))
    assert "--profile" not in " ".join(install.compose_files("wsl2", {"OPENFIST_TLS_FRONT": "native"}))


def test_the_native_caddyfile_serves_the_same_sites_and_still_imports_conf_d():
    env = {"OPENFIST_TLS_FRONT": "native", "OPENFIST_TLS_SITES": "https://localhost:8443, https://192.168.1.10:8443",
           "OPENFIST_TLS_DEFAULT_SNI": "192.168.1.10", "OPENFIST_PORT": "8080"}
    text = install.render_native_caddyfile(env)
    assert "default_sni 192.168.1.10" in text and "skip_install_trust" in text
    assert "https://localhost:8443, https://192.168.1.10:8443 {" in text and "tls internal" in text
    assert "reverse_proxy 127.0.0.1:8080" in text and "http://127.0.0.1:8442" in text   # supervisor health listener
    assert "/openfist-root-ca.crt" in text and "conf.d/*.caddy" in text
    assert "evaluation/tls-front.log" in text and "roll_size" in text   # a hidden task's log must be a file


def test_the_native_front_is_a_supervised_task_like_the_host_agent():
    ps1 = (REPO / "scripts" / "install-services.ps1").read_text(encoding="utf-8-sig")
    assert '"OpenFist TLS Front"' in ps1 and "start-tls-front.ps1" in ps1 and "127.0.0.1:8442/health" in ps1
    agent = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    assert '"OpenFist TLS Front"' in agent
    start = (REPO / "scripts" / "start-tls-front.ps1").read_text(encoding="utf-8")
    assert "caddy-dns/cloudflare" in start and "caddy-dns/acmedns" in start   # same modules as the container build
    assert "XDG_DATA_HOME" in start and "tls\\data" in start                    # same CA and certificates
    assert "caddy run --config" in start or "run --config $conf" in start


def test_both_public_names_are_served_together_own_name_first():
    env = {"OPENFIST_TLS_FRONT": "native", "OPENFIST_TLS_DOMAIN": "openfist.example.net",
           "OPENFIST_TLS_DNS_PROVIDER": "cloudflare", "OPENFIST_TLS_DNS_API_KEY": "k",
           "OPENFIST_TLS_DOMAIN_TARGET": "home.example.net",
           "OPENFIST_NAMES_SERVICE": "https://names.example.org", "OPENFIST_NAMES_ID": "k7m2p9q4rs", "OPENFIST_NAMES_KEY": "s",
           "OPENFIST_NAMES_DOMAIN": "k7m2p9q4rs.of.example.net"}
    cfgs = install.public_tls_configs(env)
    assert [c["domain"] for c in cfgs] == ["openfist.example.net", "k7m2p9q4rs.of.example.net"]
    assert cfgs[0]["target"] == "home.example.net" and cfgs[0]["upstream"] == "127.0.0.1:8080"


def test_a_house_name_is_a_cname_to_the_dynamic_dns_name(monkeypatch):
    seen = []
    def fake_post(url, payload, headers=None, method="POST", timeout=20.0):
        seen.append((url, payload, method))
        if "/zones?name=" in url: return 200, {"result": [{"id": "z1"}]}
        if "dns_records?type=CNAME" in url: return 200, {"result": []}
        return 200, {"success": True}
    monkeypatch.setattr(install, "_json_post", fake_post)
    cfg = {"domain": "openfist.example.net", "provider": "cloudflare", "api_key": "k", "api_secret": "",
           "email": "", "port": "8443", "upstream": "127.0.0.1:8080", "target": "home.example.net"}
    assert install.ensure_dns_record(cfg, "192.168.1.10", install.Report())
    created = [p for u, p, m in seen if p and p.get("type")][-1]
    assert created == {"type": "CNAME", "name": "openfist.example.net", "content": "home.example.net", "ttl": 300, "proxied": False}


def test_internet_access_is_a_readiness_gate_that_names_every_missing_condition(monkeypatch):
    monkeypatch.setattr(install, "readiness_through_the_front", lambda env: {"users": 1, "users_without_totp": 1, "masqueraded": True})
    report = install.Report()
    assert install.exposure_report({}, report) is False
    assert [r for r in report.rows if r[0] == "internet access"][-1][1] == install.Report.SKIP   # not requested: nothing
    report = install.Report()
    env = {"OPENFIST_EXPOSURE": "internet", "OPENFIST_TLS_FRONT": "container"}
    assert install.exposure_report(env, report) is False
    detail = [r for r in report.rows if r[0] == "internet access"][-1][2]
    for phrase in ("login is off", "masqueraded", "loopback", "house name", "without an authenticator"):
        assert phrase in detail, phrase
    # everything in place: READY, with the router rule and nothing opened by the software
    monkeypatch.setattr(install, "readiness_through_the_front", lambda env: {"users": 1, "users_without_totp": 0, "masqueraded": False})
    monkeypatch.setattr(install, "public_dns_answer", lambda name: ["75.172.106.243"])
    monkeypatch.setattr(install, "front_answers_with_certificate_for", lambda a, p, n: (True, "certificate matches"))
    monkeypatch.setattr(install, "primary_lan_address", lambda *a: "192.168.1.10")
    report = install.Report()
    ready = {"OPENFIST_EXPOSURE": "internet", "OPENFIST_AUTH_ENABLED": "true", "OPENFIST_TLS_FRONT": "native",
             "OPENFIST_BIND": "127.0.0.1", "OPENFIST_TLS_DOMAIN": "openfist.example.net",
             "OPENFIST_TLS_DNS_API_KEY": "k", "OPENFIST_TLS_DNS_PROVIDER": "cloudflare",
             "OPENFIST_TLS_DOMAIN_TARGET": "home.example.net"}
    assert install.exposure_report(ready, report) is True
    line = [r for r in report.rows if r[0] == "internet access"][-1][2]
    assert "PROVEN" in line and "https://openfist.example.net:8443" in line
    src = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")
    assert "upnp" not in src.lower()     # the software never opens the router itself
    assert "cdn-cgi/trace" not in src    # never "what is my address": through a VPN that is the VPN's (2026-09-07)
    # the forward not proven: still READY on this side, with the router rule, never a FAIL
    monkeypatch.setattr(install, "front_answers_with_certificate_for", lambda a, p, n: (False, "timed out"))
    report = install.Report()
    assert install.exposure_report(ready, report) is True
    rows = [r for r in report.rows if r[0] == "internet access"]
    assert rows[-2][1] == install.Report.WARN and "forward TCP 8443 -> 192.168.1.10:8443" in rows[-1][2]
    ps1 = (REPO / "scripts" / "start-tls-front.ps1").read_text(encoding="utf-8")
    assert "must not run elevated" in ps1


def test_opting_in_without_naming_a_service_sends_nothing_and_says_why(monkeypatch):
    """11eu: there is no built-in name service (it would point every stranger's install at one person's domain)."""
    monkeypatch.setattr(install, "_json_post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("outbound call")))
    report = install.Report()
    assert install.register_with_names_service({"OPENFIST_NAMES_SERVICE": "on"}, report) == {}
    row = [r for r in report.rows if r[0] == "https name"][-1]
    assert row[1] == install.Report.WARN and "names.example.com" in row[2]


def test_trusted_name_takes_a_url_or_reuses_the_one_in_env():
    assert install.trusted_name_choice("https://names.example.org/", {}) == "https://names.example.org"
    assert install.trusted_name_choice("", {"OPENFIST_NAMES_SERVICE": "https://names.example.net"}) == "https://names.example.net"
    assert install.trusted_name_choice("", {"OPENFIST_NAMES_SERVICE": "on"}) == ""
    assert install.trusted_name_choice("", {}) == ""
