"""REQUIREMENTS 11fn: the public repository starts on 2026-12-04 but OpenFist is older; HISTORY.md says so publicly.

The owner asked for this record for legal reasons, so a test keeps it in the snapshot and keeps the README pointing
at it. The dates and hashes are facts from the private repository; they are pinned so an edit cannot drift them.
"""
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
