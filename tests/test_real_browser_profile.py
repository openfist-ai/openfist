"""REQUIREMENTS.md section 11y (A): OpenFist drives the owner's REAL browser profile, so his
existing sessions are present and most tasks need no sign-in.

Stated across sessions, and finally 2026-09-07: "I've been asking for this from the start." His
default browser (DuckDuckGo, a WebView2 build) has no automation port; his Edge/Chrome profiles do.
OPENFIST_BROWSER_PROFILE = openfist (isolated, default) | edge | chrome | an explicit User-Data path.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
AGENT_SRC = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- the resolver's contract (structural)

def test_the_profile_source_env_and_resolver_exist():
    assert 'OPENFIST_BROWSER_PROFILE"' in AGENT_SRC or "OPENFIST_BROWSER_PROFILE'" in AGENT_SRC
    assert "def resolve_browser_profile(" in AGENT_SRC
    assert "OPENFIST_BROWSER_PROFILE_DIRECTORY" in AGENT_SRC


def test_openfist_is_the_default_and_is_isolated():
    # the env default is the isolated profile -- other installs are unchanged unless they opt in
    assert 'os.getenv("OPENFIST_BROWSER_PROFILE", "openfist")' in AGENT_SRC
    block = AGENT_SRC[AGENT_SRC.index("def resolve_browser_profile("):AGENT_SRC.index("BROWSER_PROFILE: Dict")]
    assert '"kind": "isolated"' in block and '"kind": "real"' in block


def test_real_user_data_dirs_cover_edge_and_chrome_on_every_os():
    block = AGENT_SRC[AGENT_SRC.index("_REAL_USER_DATA_DIRS = {"):AGENT_SRC.index("def _channel_installed(")]
    for token in ("Microsoft", "Edge", "User Data", "Google", "Chrome",
                  "Application Support", ".config/microsoft-edge", ".config/google-chrome"):
        assert token in block, token


def test_a_real_profile_selects_its_subprofile_with_profile_directory():
    kw = AGENT_SRC[AGENT_SRC.index("def _persistent_kwargs("):AGENT_SRC.index("def _launch_persistent_context(")]
    assert '"--profile-directory=" + profile_directory' in kw
    launch = AGENT_SRC[AGENT_SRC.index("def _launch_persistent_context("):]
    assert 'spec.get("kind") == "real"' in launch
    assert 'spec.get("profile_directory")' in launch


# --------------------------------------------------------------------------- the safety line: never fight his running browser

def test_a_locked_real_profile_falls_back_to_isolated_and_never_clears_his_locks():
    launch = AGENT_SRC[AGENT_SRC.index("def _launch_persistent_context("):]
    real_block = launch[:launch.index("if iso_dir:")]
    # in the REAL branch we do not clear the owner's singleton locks
    assert "_clear_stale_profile_locks" not in real_block
    assert "BROWSER_PROFILE_FALLBACK_REASON =" in real_block
    assert "close it so OpenFist can use your logins" in real_block
    # the isolated branch keeps its self-healing
    iso_block = launch[launch.index("if iso_dir:"):]
    assert "_clear_stale_profile_locks(_ISO)" in iso_block


def test_the_isolated_default_is_untouched_for_other_installs():
    # a fresh install with no OPENFIST_BROWSER_PROFILE still gets an isolated profile per browser (11w)
    assert 'BROWSER_PROFILE_DIR.rstrip("\\\\/") + "-" + BROWSER_CHANNEL' in AGENT_SRC


# --------------------------------------------------------------------------- it is visible in /health and every session

def test_health_reports_the_profile_kind_source_and_any_fallback():
    block = AGENT_SRC[AGENT_SRC.index('"browser": {"engine"'):AGENT_SRC.index('"browser": {"engine"') + 700]
    for token in ("profile_kind", "profile_source", "fallback_reason"):
        assert token in block, token


def test_a_session_reports_the_real_profile_label():
    assert 'str(resolve_browser_profile().get("label")) if session.get("persistent")' in AGENT_SRC


def test_the_launcher_loads_the_browser_profile_keys_from_env():
    """A setting the agent reads is worthless if its launcher does not export it (the 'delivered
    fix never running' trap). start-host-control.ps1 must load these from .env."""
    ps1 = (REPO / "scripts" / "start-host-control.ps1").read_text(encoding="utf-8-sig")
    assert '"OPENFIST_BROWSER_PROFILE"' in ps1
    assert '"OPENFIST_BROWSER_PROFILE_DIRECTORY"' in ps1
    assert '"OPENFIST_BROWSER_CHANNEL"' in ps1
