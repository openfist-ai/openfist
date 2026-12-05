"""REQUIREMENTS.md section 11u: the public name is part of the front's own configuration.

Stated 2026-09-07: "I think openfist is down. I cannot access it from my phone." The LAN front
answered, every container was healthy, every task was Running -- and the house name was gone:
native/conf.d/public.caddy (a generated, git-ignored side file) had vanished at 18:31 the evening
before, and the front's next restart, hours later, read an empty conf.d. Nothing noticed.

The structural guarantee: native/Caddyfile is a function of .env and nothing else. The public
blocks are rendered into it every time it is written; there is no side file to lose.
"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("openfist_install_public", REPO / "scripts" / "install.py")
assert SPEC and SPEC.loader
install = importlib.util.module_from_spec(SPEC)
sys.modules["openfist_install_public"] = install
SPEC.loader.exec_module(install)

sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as service  # noqa: E402

HOUSE = {
    "OPENFIST_TLS_FRONT": "native", "OPENFIST_TLS_PORT": "8443", "OPENFIST_PORT": "8080",
    "OPENFIST_TLS_SITES": "https://localhost:8443, https://192.168.1.10:8443",
    "OPENFIST_TLS_DOMAIN": "openfist.example.net", "OPENFIST_TLS_DOMAIN_TARGET": "home.example.net",
    "OPENFIST_TLS_DNS_PROVIDER": "cloudflare", "OPENFIST_TLS_DNS_API_KEY": "k",
    "OPENFIST_TLS_DNS_RESOLVERS": "10.8.0.1",
    "OPENFIST_NAMES_SERVICE": "https://names.example.org", "OPENFIST_NAMES_ID": "abc123xyz9", "OPENFIST_NAMES_KEY": "s",
    "OPENFIST_NAMES_DOMAIN": "abc123xyz9.of.example.net",
}


def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(install, "NATIVE_DIR", tmp_path / "native")
    monkeypatch.setattr(install, "PUBLIC_CADDY_PATH", tmp_path / "tls" / "conf.d" / "public.caddy")
    monkeypatch.setattr(install, "remember_env_value", lambda env, key, value: env.__setitem__(key, value))


# --------------------------------------------------------------------------- the guarantee

def test_the_native_caddyfile_carries_every_public_name_from_env_alone():
    text = install.render_native_caddyfile(HOUSE)
    assert "https://openfist.example.net:8443 {" in text
    assert "https://abc123xyz9.of.example.net:8443 {" in text
    assert "dns cloudflare {$OPENFIST_TLS_DNS_API_KEY}" in text      # the credential stays in .env
    assert "k" not in text.split("dns cloudflare")[1].split("\n")[0]
    assert "resolvers 10.8.0.1" in text                            # remembered, not probed
    assert text.index("https://localhost:8443") < text.index("https://openfist.example.net:8443")
    assert "conf.d/*.caddy" in text                                   # hand-added extras still import


def test_rendering_is_pure_and_repeatable():
    assert install.render_native_caddyfile(HOUSE) == install.render_native_caddyfile(dict(HOUSE))


def test_a_name_without_credentials_gets_no_block_so_the_front_still_starts():
    env = {k: v for k, v in HOUSE.items() if k != "OPENFIST_TLS_DNS_API_KEY"}
    text = install.render_native_caddyfile(env)
    assert "openfist.example.net" not in text
    assert "https://abc123xyz9.of.example.net:8443 {" in text    # the other name is unaffected
    assert "https://localhost:8443" in text


def test_no_public_name_means_no_public_block():
    env = {k: v for k, v in HOUSE.items() if not k.startswith(("OPENFIST_TLS_DOMAIN", "OPENFIST_NAMES"))}
    text = install.render_native_caddyfile(env)
    assert "11u" not in text and "dns " not in text


# --------------------------------------------------------------------------- the writer

def test_write_native_caddyfile_is_idempotent_and_removes_the_side_file(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    legacy = tmp_path / "native" / "conf.d" / "public.caddy"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("https://openfist.example.net:8443 {\n}\n")
    assert install.write_native_caddyfile(HOUSE) is True
    assert not legacy.exists(), "a pre-11u import file would duplicate the site now"
    written = (tmp_path / "native" / "Caddyfile").read_text(encoding="utf-8")
    assert "https://openfist.example.net:8443 {" in written
    assert install.write_native_caddyfile(HOUSE) is False              # unchanged: no restart


def test_every_writer_of_the_native_caddyfile_goes_through_the_one_function():
    src = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")
    assert src.count('(NATIVE_DIR / "Caddyfile").write_text') == 0
    assert src.count("caddyfile.write_text(text") == 1                   # inside write_native_caddyfile only
    supervise = src[src.index("def supervise_native_services("):src.index("def install_host_agent(")]
    start = src[src.index("def start_native_front("):src.index("def start_native_front(") + 1200]
    assert "write_native_caddyfile(env)" in supervise and "write_native_caddyfile(env)" in start


# --------------------------------------------------------------------------- the installer

def _no_network(monkeypatch, record_ok: bool, resolvers):
    monkeypatch.setattr(install, "ensure_dns_record", lambda cfg, addr, report: record_ok)
    monkeypatch.setattr(install, "working_dns_resolvers", lambda root: resolvers)
    monkeypatch.setattr(install, "primary_lan_address", lambda *a, **k: "192.168.1.10")


def test_native_mode_writes_no_side_file_and_keeps_the_name_when_the_dns_api_fails(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    _no_network(monkeypatch, record_ok=False, resolvers=[])
    report = install.Report()
    active = install.configure_public_tls(dict(HOUSE), report)
    assert active and active["domain"] == "openfist.example.net"
    assert not (tmp_path / "native" / "conf.d" / "public.caddy").exists()
    assert not (tmp_path / "tls" / "conf.d" / "public.caddy").exists()
    rows = [r for r in report.rows if r[0] == "public https"]
    assert rows and all(r[1] == install.Report.WARN for r in rows)      # reported, never removed
    assert "site block stays" in rows[0][2]


def test_native_mode_removes_the_container_fronts_stale_file(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    _no_network(monkeypatch, record_ok=True, resolvers=["10.8.0.1"])
    stale = tmp_path / "tls" / "conf.d" / "public.caddy"
    stale.parent.mkdir(parents=True)
    stale.write_text("stale")
    install.configure_public_tls(dict(HOUSE), install.Report())
    assert not stale.exists()


def test_probed_resolvers_are_remembered_in_env_so_every_render_agrees(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    _no_network(monkeypatch, record_ok=True, resolvers=["10.8.0.1", "1.1.1.1"])
    env = {k: v for k, v in HOUSE.items() if k != "OPENFIST_TLS_DNS_RESOLVERS"}
    install.configure_public_tls(env, install.Report())
    assert env["OPENFIST_TLS_DNS_RESOLVERS"] == "10.8.0.1 1.1.1.1"
    assert "resolvers 10.8.0.1 1.1.1.1" in install.render_native_caddyfile(env)


def test_container_mode_keeps_its_block_when_the_dns_api_fails(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    _no_network(monkeypatch, record_ok=False, resolvers=["10.8.0.1"])
    env = {**HOUSE, "OPENFIST_TLS_FRONT": "container"}
    active = install.configure_public_tls(env, install.Report())
    assert active and (tmp_path / "tls" / "conf.d" / "public.caddy").is_file()


def test_the_public_block_path_is_the_active_fronts_own_configuration(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    assert install.public_block_path(HOUSE) == tmp_path / "native" / "Caddyfile"
    assert install.public_block_path({**HOUSE, "OPENFIST_TLS_FRONT": "container"}) == tmp_path / "tls" / "conf.d" / "public.caddy"


def test_remember_env_value_keeps_everything_else(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "REPO", tmp_path)
    (tmp_path / ".env").write_text("# mine\nOPENFIST_TLS_DOMAIN=openfist.example.net\nOPENFIST_TLS_DNS_RESOLVERS=\n", encoding="utf-8")
    env = {"OPENFIST_TLS_DOMAIN": "openfist.example.net", "OPENFIST_TLS_DNS_RESOLVERS": ""}
    install.remember_env_value(env, "OPENFIST_TLS_DNS_RESOLVERS", "10.8.0.1")
    text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert text.startswith("# mine\nOPENFIST_TLS_DOMAIN=openfist.example.net\n")
    assert "OPENFIST_TLS_DNS_RESOLVERS=10.8.0.1" in text and env["OPENFIST_TLS_DNS_RESOLVERS"] == "10.8.0.1"


# --------------------------------------------------------------------------- the service tells the truth

def test_the_service_reports_the_public_name_from_the_fronts_real_configuration(tmp_path, monkeypatch):
    caddyfile = tmp_path / "Caddyfile"
    monkeypatch.setenv("OPENFIST_TLS_DOMAIN", "openfist.example.net")
    monkeypatch.setenv("OPENFIST_TLS_PUBLIC_CADDY", str(tmp_path / "absent.caddy"))
    monkeypatch.setenv("OPENFIST_TLS_NATIVE_CADDYFILE", str(caddyfile))
    caddyfile.write_text(install.render_native_caddyfile({k: v for k, v in HOUSE.items() if not k.startswith("OPENFIST_TLS_DOMAIN")}))
    assert service.tls_info("192.168.1.10:8443")["public_domain"] == ""       # the name in .env alone proves nothing
    caddyfile.write_text(install.render_native_caddyfile(HOUSE))
    info = service.tls_info("192.168.1.10:8443")
    assert info["public_domain"] == "openfist.example.net"
    assert info["https_url"] == "https://openfist.example.net:8443/" and info["needs_trust_step"] is False


def test_the_service_container_can_see_the_native_fronts_caddyfile():
    compose = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    assert "./native:/app/native-front:ro" in compose
