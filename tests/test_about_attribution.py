"""REQUIREMENTS 11eu and 11fl: the UI's About section carries the attribution, the copyright, the no-warranty line and
the license line, and NOTICE carries the same attribution as PolyForm "Required Notice:" lines that every copy must
pass on. A test pins them in the page the service actually serves and in the files that ship."""
import hashlib
import io
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PAGE = REPO / "openfist-service" / "static" / "index.html"
ATTRIBUTION = "OpenFist, created by Aaron Reed."


def _about():
    html = io.open(PAGE, encoding="utf-8").read()
    m = re.search(r'<div class="settings-section" id="aboutSection">(.*?)\n    </div>', html, re.S)
    assert m, "the About section is missing from Settings"
    return m.group(1)


def test_the_about_section_carries_the_attribution_and_the_notices():
    about = _about()
    assert ATTRIBUTION in about
    assert "Copyright (C) 2026 Aaron Reed." in about
    assert "NO WARRANTY" in about
    assert "PolyForm Noncommercial License 1.0.0" in about and "LICENSE" in about and "NOTICE" in about


def test_the_about_section_is_inside_settings_so_it_gets_a_tab():
    html = io.open(PAGE, encoding="utf-8").read()
    content = html.index('id="settingsContent"')
    tasks = html.index('id="tasksOverlay"')
    assert content < html.index('id="aboutSection"') < tasks
    assert "<h4" in _about() and "About</h4>" in _about()


def test_notice_states_the_same_attribution_the_ui_shows():
    notice = (REPO / "NOTICE")
    if not notice.exists():
        return  # the clean repo's private stage ships no NOTICE yet
    assert ATTRIBUTION.rstrip(".") in notice.read_text(encoding="utf-8")


# sha256 of the canonical PolyForm Noncommercial 1.0.0 text (polyformproject/polyform-licenses, tag 1.0.0), LF endings.
POLYFORM_NONCOMMERCIAL_SHA256 = "c0ea4a896d2c8c394b29f9427589996db826cd501c512279ff0ed3ef48fabbe5"


def test_license_is_the_unmodified_polyform_noncommercial_text():
    """11fl: a PolyForm license is used as published; changes to the terms go in NOTICE as added permissions."""
    text = (REPO / "LICENSE").read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(text).hexdigest() == POLYFORM_NONCOMMERCIAL_SHA256


def test_notice_carries_the_required_notices_and_the_individuals_permission():
    notice = (REPO / "NOTICE").read_text(encoding="utf-8")
    required = [line for line in notice.splitlines() if line.startswith("Required Notice:")]
    assert "Required Notice: OpenFist, created by Aaron Reed." in required
    assert any(line.startswith("Required Notice: Copyright (C) 2026 Aaron Reed") for line in required)
    assert "Additional permission for individuals" in notice
    assert "does not allow anyone to sell, rent, sublicense or host OpenFist" in notice
    assert "OpenFist is a trademark of Aaron Reed." in notice


def test_no_shipped_file_still_grants_the_agpl():
    """11fl: the AGPL-3.0 of 2026-12-04 was replaced; a leftover grant in a shipped file would contradict LICENSE."""
    for rel in ("README.md", "NOTICE", "CONTRIBUTING.md", "openfist-service/static/index.html"):
        text = (REPO / rel).read_text(encoding="utf-8")
        assert "Affero" not in text and "AGPL" not in text, rel
