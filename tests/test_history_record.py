"""REQUIREMENTS 11fn: the public repository starts on 2026-12-04 but OpenFist is older; HISTORY.md says so publicly.

The owner asked for this record for legal reasons, so a test keeps it in the snapshot and keeps the README pointing
at it. The dates and hashes are facts from the private repository; they are pinned so an edit cannot drift them.
"""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HISTORY = REPO / "HISTORY.md"


def test_history_records_the_private_start_and_the_public_start():
    text = HISTORY.read_text(encoding="utf-8")
    assert "dad32cbd6413721731a7d50cca14093a6a78bcdd" in text      # first private commit
    assert "March 22, 2026" in text and "March 21, 2026" in text
    assert "This repository was created on December 4, 2026." in text
    assert "1de04de86660a6c28961080b8b18fdd59c579d5e" in text      # the commit the first public snapshot came from
    assert "never rewritten" in text


def test_the_readme_points_at_the_history():
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert "## History" in readme and "(HISTORY.md)" in readme


def test_history_is_not_ignored():
    """11fn: `*.md` is ignored in this repository, so HISTORY.md needs its exception or it never ships (it didn't, once)."""
    assert "!HISTORY.md" in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_the_readme_front_page_says_how_long_it_has_been_going():
    """11fn.1: the owner wants the repository's front page to show how long the project has been going."""
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    top = readme[: readme.index("## Built to extend frontier AI")]
    assert "**In development since March 21, 2026.**" in top
    assert "in%20development%20since-March%2021%2C%202026" in top


def test_the_discord_invite_is_on_the_front_page():
    """11fm.4: the owner wants the server's permanent invite placed professionally on the repository."""
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    top = readme[: readme.index("**Make your existing AI hardware work harder.**")]
    assert '<a href="https://discord.gg/SBNfVxxeW2"><img src="https://img.shields.io/badge/Discord-' in top
    assert "## Community" in readme and "[OpenFist Discord](https://discord.gg/SBNfVxxeW2)" in readme
    assert "https://discord.gg/SBNfVxxeW2" in (REPO / "CONTRIBUTING.md").read_text(encoding="utf-8")


def test_the_capabilities_list_is_linked_shipped_and_read_by_the_bot():
    """11fm.6: the owner asked for a comprehensive list of things to try, linked under "First things to try"."""
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    first = readme[readme.index("## First things to try"):readme.index("## Safety")]
    assert "(docs/CAPABILITIES.md)" in first
    caps = (REPO / "docs" / "CAPABILITIES.md").read_text(encoding="utf-8")
    assert caps.startswith("# What OpenFist can do") and caps.count("\n## ") >= 15
    assert "!docs/CAPABILITIES.md" in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()   # *.md is ignored here
    import sys
    sys.path.insert(0, str(REPO / "host-control-agent"))
    import discord_bot
    assert "docs/CAPABILITIES.md" in discord_bot.DOC_FILES
    anchors = re.findall(r"\]\(#([a-z0-9\-]+)\)", caps)
    headings = {re.sub(r"[^a-z0-9 \-]", "", h.lower()).replace(" ", "-") for h in re.findall(r"(?m)^## (.+)$", caps)}
    assert anchors and set(anchors) <= headings          # every link in its contents list lands on a section


def test_the_screenshots_ship_and_the_readme_shows_them():
    """11fm.7: the owner asked for screenshots of the application and its settings on the repository."""
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    shots = re.findall(r'src="(docs/images/[^"]+\.png)"', readme)
    assert len(shots) >= 4 and "## Screenshots" in readme and "demo data" in readme
    for shot in shots:
        data = (REPO / shot).read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) < 1_000_000, shot   # real PNGs, small enough for a README
