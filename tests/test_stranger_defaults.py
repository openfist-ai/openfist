"""Release R13 (PLAN 10ao, release plan Step 7): what a stranger gets from a new install, pinned.

README "Safety" promises: "A new install is local only. The public name, the cloud lane and admin-level actions are
off until you turn them on." Each line below holds one part of that promise against a later edit -- in the file a new
install starts from (.env.example) AND in the code's own fallback when the setting is missing, so neither a trimmed
.env nor a typo turns anything on. Nothing here reads the owner's .env.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))
sys.path.insert(0, str(ROOT / "host-control-agent"))
sys.path.insert(0, str(ROOT / "scripts"))

EXAMPLE = (ROOT / ".env.example").read_text(encoding="utf-8")
COMPOSE = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")


def setting(name):
    """The value .env.example gives a setting, or None when it is absent or commented out."""
    m = re.search(rf"^{re.escape(name)}=(.*)$", EXAMPLE, re.M)
    return m.group(1).strip().strip('"') if m else None


def test_the_readme_states_the_promise_these_tests_hold():
    assert "A new install is local only." in README and "admin-level actions are" in README
    assert "VPN" in README and "SECURITY.md" in README


def test_the_public_name_is_off():
    import install
    assert install.DEFAULT_NAMES_SERVICE == ""
    assert setting("OPENFIST_NAMES_SERVICE") in ("", "off")


def test_the_internet_route_is_not_open():
    assert setting("OPENFIST_EXPOSURE") is None                       # the readiness checks for the internet are opt-in
    tls = COMPOSE[COMPOSE.index("  openfist-tls:"):].split("\n  openfist", 1)[0]
    assert 'profiles: ["tls-container"]' in tls                       # the container front starts only when asked for
    code = [l for l in COMPOSE.splitlines() if l.strip() and not l.strip().startswith("#")]
    assert not any("public-tls" in l for l in code)                    # the public-certificate route is a separate opt-in file


def test_what_has_no_login_listens_on_this_machine_only():
    assert '"${OLLAMA_BIND:-127.0.0.1}:' in COMPOSE                     # the model server
    assert '"${OPENFIST_RUNNER_BIND:-127.0.0.1}:' in COMPOSE            # /run and /tool have no auth
    assert setting("OLLAMA_BIND") in (None, "127.0.0.1") and setting("OPENFIST_RUNNER_BIND") in (None, "127.0.0.1")


def test_the_cloud_lane_is_off_until_the_owner_connects_it(tmp_path):
    import cloud_lane
    assert cloud_lane.connected(tmp_path / "fresh.db") == []
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENFIST_CLOUD_PROVIDER"):
        assert not setting(key), key


def test_mcp_trust_is_local_and_a_typo_falls_back_to_local():
    import mcp_trust
    assert setting("OPENFIST_MCP_TRUST") == "local"
    assert mcp_trust.normalise_trust("") == mcp_trust.TRUST_LOCAL == "local"
    assert mcp_trust.normalise_trust("curatd") == "local" and mcp_trust.normalise_trust(None) == "local"
    main = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert 'os.getenv("OPENFIST_MCP_TRUST", "local")' in main
    assert setting("OPENFIST_MCP_ALLOW_SECRET_EGRESS") == "false"


def test_the_host_agent_never_starts_in_the_admin_profile(monkeypatch):
    import host_control_main as h
    assert setting("OPENFIST_HOST_CONTROL_TRUST_PROFILE") == "desktop_assist"
    monkeypatch.delenv("OPENFIST_HOST_CONTROL_TRUST_PROFILE", raising=False)
    assert h.parse_trust_profile() == "desktop_assist"
    for typo in ("admin", "ADMIN_DESTRUCTIVE ", "full", "root"):
        monkeypatch.setenv("OPENFIST_HOST_CONTROL_TRUST_PROFILE", typo)
        assert h.parse_trust_profile() == ("admin_destructive" if typo.strip().lower() == "admin_destructive" else "desktop_assist")
    destructive = {"process_kill", "remote_restart"}     # stack_control is everyday (restart a service), never down -v
    assert not destructive & h.TRUST_PROFILE_TOOLSETS["desktop_assist"]
    assert destructive <= h.TRUST_PROFILE_TOOLSETS["admin_destructive"]


def test_the_host_agent_key_is_empty_in_the_example_so_the_installer_makes_one():
    assert setting("OPENFIST_HOST_CONTROL_API_KEY") == "" and setting("OPENFIST_LOCAL_API_TOKEN") == ""
