"""Reaching OpenFist from a phone, from outside the house.

The UI is same-origin and relative throughout, so putting TLS in front of :8080 is all the page
needs. What was in the way was advice: on an https page the UI told you the stack was "HTTP only"
and sent you to http://localhost:8080 — a machine your phone is not.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))

import openfist_main as m  # noqa: E402


def _ui() -> str:
    return (ROOT / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8", errors="replace")


def _html() -> str:
    return (ROOT / "openfist-service" / "static" / "index.html").read_text(encoding="utf-8", errors="replace")


def _service() -> str:
    return (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")


# --------------------------------------------------------------------------- https is the goal now
def test_https_is_no_longer_reported_as_a_problem():
    """Behind Tailscale Serve or any reverse proxy, https is exactly what we want."""
    js = _ui()
    assert "This Open Fist stack is running HTTP only" not in js
    assert "This Open Fist stack is HTTP-only" not in js


def test_no_advice_anywhere_sends_a_phone_to_localhost_as_the_fix():
    """localhost may only ever be offered as "on the machine itself", never as a general fix."""
    js = _ui()
    for match in re.finditer(r"localhost:8080", js):
        window = js[max(0, match.start() - 320):match.end() + 120]
        assert "machine itself" in window, window


def test_the_page_never_hardcodes_a_scheme_host_or_port_for_its_own_backend():
    """One absolute URL and the app stops working behind a proxy or from another device."""
    js = _ui()
    offenders = [u for u in re.findall(r"['\"](https?://[^'\"]+)['\"]", js)
                 if "localhost:8080" not in u and "cdn." not in u and "jsdelivr" not in u]
    assert offenders == [], offenders
    assert "location.protocol === 'https:' ? 'wss:' : 'ws:'" in js   # sockets follow the page
    assert "'//' + location.host + '/ws/voice'" in js


# --------------------------------------------------------------------------- installable on a phone
def test_ios_add_to_home_screen_has_an_icon_and_a_name():
    """iOS ignores the web manifest's icons for Add to Home Screen and wants its own link tag."""
    html = _html()
    assert 'rel="apple-touch-icon"' in html
    assert 'name="apple-mobile-web-app-capable"' in html
    assert 'name="apple-mobile-web-app-title"' in html


def test_the_page_is_laid_out_for_a_phone_at_all():
    html = _html()
    assert 'name="viewport"' in html and "width=device-width" in html
    assert "@media (max-width: 480px)" in html


# --------------------------------------------------------------------------- safe to expose
def test_the_service_says_out_loud_when_it_is_exposed_without_a_login():
    """This UI launches apps, types, and reads files. Published with no login, that is handed over."""
    source = _service()
    assert "if not AUTH_ENABLED and bind_host not in" in source
    assert "can launch apps, type, and read files on this machine" in source


def test_readiness_names_the_blockers_rather_than_reporting_a_bare_status():
    source = _service()
    assert '"remote_access"' in source
    assert '"blockers"' in source
    assert "OPENFIST_AUTH_ENABLED=true" in source


def test_a_missing_login_only_blocks_when_the_origin_is_not_loopback():
    """On the machine itself, no login is a reasonable default; from a phone it is not."""
    source = _service()
    assert '"blocking": not loopback_origin' in source


# --------------------------------------------------------------------------- the setup script
def test_the_setup_script_refuses_to_publish_an_unauthenticated_desktop_controller():
    script = (ROOT / "scripts" / "remote-access.ps1").read_text(encoding="utf-8-sig", errors="replace")
    assert "Refusing to publish an unauthenticated desktop-control UI" in script
    assert "exit 2" in script


def test_the_setup_script_checks_the_internal_services_are_still_internal():
    script = (ROOT / "scripts" / "remote-access.ps1").read_text(encoding="utf-8-sig", errors="replace")
    assert "OPENFIST_RUNNER_BIND" in script and "OLLAMA_BIND" in script
    assert "/run and /tool have no auth" in script


def test_the_setup_script_offers_a_way_out_when_tailscale_is_not_wanted():
    script = (ROOT / "scripts" / "remote-access.ps1").read_text(encoding="utf-8-sig", errors="replace")
    assert "mkcert" in script and "Caddy" in script


# --------------------------------------------------------------------------- typing a goal
def test_enter_makes_a_new_line_and_only_send_sends():
    """11fv (2026-12-08) replaces the 2026-09-05 Enter-sends rule: "The user should be able to press enter without
    sending a message and when they are ready to send it, they will press the send button." Ctrl/Cmd+Enter stays a
    keyboard way to send. (The headless-browser test is tests/integration/test_browser_integration.py.)"""
    js = _ui()
    start = js.index("11fv (2026-12-08): Enter makes a new line; only the Send button sends.")
    block = js[start:start + 1200]
    assert "if (event.key !== 'Enter' || !(event.ctrlKey || event.metaKey)) return;" in block
    assert "event.preventDefault()" in block
    assert "runAgent()" in block


def test_it_does_not_fire_mid_composition_or_mid_run():
    """Enter accepts an IME candidate; sending there would eat the word. And the Run button is
    disabled while a run is in flight, so the key must match it."""
    js = _ui()
    start = js.index("11fv (2026-12-08): Enter makes a new line; only the Send button sends.")
    block = js[start:start + 1200]
    assert "event.isComposing || event.keyCode === 229" in block
    assert "if (agentRunning) return;" in block
    assert "if (!goalBox.value.trim()) return;" in block


def test_the_shortcut_is_discoverable_from_the_label():
    html = _html()
    assert "Enter for a new line; Send (or Ctrl+Enter) sends" in html
