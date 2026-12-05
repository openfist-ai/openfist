"""REQUIREMENTS.md section 11z: the owner chooses which browser OpenFist drives.

Stated 2026-09-07: "we need a feature that asks the user native browsers found installed on the host
system, which web browser should we use? ... Another option ... should OpenFist install its own web
browser like Chromium ... Then the choice is stored in Settings and they can change their mind."
Not cornered to Edge; works on Windows, Mac or Linux.
"""
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
AGENT = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
SERVICE = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
HTML = (REPO / "openfist-service" / "static" / "index.html").read_text(encoding="utf-8")
JS = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- the host agent knows the browsers

def test_the_catalog_offers_native_browsers_and_openfists_own():
    block = AGENT[AGENT.index("_CHANNEL_CANDIDATES = {"):AGENT.index("def _catalog_installed_path(")]
    for token in ("msedge", "chrome", "brave", "bundled", "OpenFist's own browser"):
        assert token in block, token
    # cross-platform detection paths
    for token in ("Program Files", "/Applications/", "/usr/bin/", "brave.exe", "Brave Browser"):
        assert token in block, token


def test_detection_and_the_target_resolver_exist():
    assert "def detected_browsers(" in AGENT
    assert "def resolve_browser_target(" in AGENT
    # bundled is always available; native ones report installed + path
    det = AGENT[AGENT.index("def detected_browsers("):AGENT.index("def _browser_choice_from_env(")]
    assert '"installed": True if bundled else bool(path)' in det


def test_the_choice_is_read_fresh_from_env_so_settings_changes_apply_without_restart():
    fn = AGENT[AGENT.index("def _browser_choice_from_env("):AGENT.index("def resolve_browser_target(")]
    assert "_repo_root() / \".env\"" in fn and "OPENFIST_BROWSER_CHANNEL=" in fn


def test_auto_picks_an_installed_native_browser_else_bundled():
    fn = AGENT[AGENT.index("def resolve_browser_target("):AGENT.index("BROWSER_TARGET")]
    assert 'choice in ("", "auto")' in fn
    assert 'return _pack(by_id["bundled"])' in fn


def test_a_channel_browser_uses_channel_a_brave_uses_executable_path_bundled_uses_neither():
    kw = AGENT[AGENT.index("def _persistent_kwargs("):AGENT.index("def _launch_persistent_context(")]
    assert 'out["channel"] = channel' in kw
    assert 'out["executable_path"] = executable_path' in kw
    assert 'out["user_agent"] = _get_browser_user_agent()' in kw   # bundled fallback


def test_changing_the_choice_reopens_the_browser_live():
    ens = AGENT[AGENT.index("def _ensure_persistent_context("):AGENT.index("def _get_pw_page(")]
    assert "_browser_choice_from_env() != _ACTIVE_BROWSER_CHOICE" in ens
    assert "_invalidate_persistent_context()" in ens


def test_each_browser_gets_its_own_isolated_profile():
    assert "def _isolated_profile_dir(" in AGENT
    assert 'BROWSER_PROFILE_BASE.rstrip("\\\\/") + "-" + (browser_id or "chromium")' in AGENT


def test_health_lists_the_installed_browsers_and_the_choice():
    block = AGENT[AGENT.index('"browser": {"engine"'):AGENT.index('"browser": {"engine"') + 700]
    for token in ("choice", "installed", "detected_browsers()"):
        assert token in block, token


def test_the_launcher_keys_are_loaded_by_the_agent_launcher():
    ps1 = (REPO / "scripts" / "start-host-control.ps1").read_text(encoding="utf-8-sig")
    assert '"OPENFIST_BROWSER_CHANNEL"' in ps1


# --------------------------------------------------------------------------- the service exposes the picker

def test_the_service_has_the_browsers_endpoints():
    assert '@app.get("/api/browsers")' in SERVICE and '@app.post("/api/browsers")' in SERVICE
    assert "def _host_browser_info(" in SERVICE
    getb = SERVICE[SERVICE.index('@app.get("/api/browsers")'):SERVICE.index('@app.post("/api/browsers")')]
    assert "runner_get_capabilities" not in getb or "_host_browser_info" in getb  # detection via the host agent


def test_setting_the_choice_writes_env_and_needs_no_restart():
    post = SERVICE[SERVICE.index('@app.post("/api/browsers")'):SERVICE.index('@app.post("/api/browsers")') + 1200]
    assert 'write_env_changes, {"OPENFIST_BROWSER_CHANNEL": choice}' in post
    assert "no restart needed" in post
    assert "_BROWSER_CHOICE_IDS" in SERVICE   # only known ids accepted


# --------------------------------------------------------------------------- Settings shows it and lets them change

def test_settings_has_a_browser_section_that_loads_the_picker():
    assert 'id="browserSection"' in HTML and "\U0001F310 Browser" in HTML
    assert "id=\"browserList\"" in HTML
    assert "if (target.id === 'browserSection'" in JS
    assert "async function loadBrowserPicker(" in JS and "async function saveBrowserChoice(" in JS
    assert "/api/browsers" in JS


def test_the_picker_offers_automatic_and_openfists_own():
    fn = JS[JS.index("async function loadBrowserPicker("):JS.index("async function saveBrowserChoice(")]
    assert "Automatic (first installed)" in fn
    assert "bundled" in JS   # OpenFist's own option comes from the host list; subtitle names it


# --------------------------------------------------------------------------- the picker copy is clean (render pass, 2026-09-07)

def test_the_browser_section_copy_has_no_raw_unicode_escapes():
    """A 390px render showed 'OpenFist\\u2019s own \\u2014' literally -- the source held escape
    sequences, not the characters. The rendered panel must never show a backslash-u code."""
    section = HTML[HTML.index('id="browserSection"'):HTML.index('id="modelsSection"')]
    for esc in ("\\u2019", "\\u2014", "\\u2026"):
        assert esc not in section, esc


def test_a_not_installed_browser_says_so_in_its_subtitle():
    """Brave (not installed) rendered 'Installed on this computer' because a hardcoded subtitle beat
    the installed check. The subtitle must be gated on installed state."""
    fn = JS[JS.index("async function loadBrowserPicker("):JS.index("async function saveBrowserChoice(")]
    assert "b.installed ? (BROWSER_SUBTITLES[b.id] || 'Installed on this computer') : 'Not installed on this computer'" in fn
