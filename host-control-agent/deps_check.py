"""deps_check.py -- REQUIREMENTS 11fk.6: every dependency the host agent lists installs itself on the next start.

The owner, 2026-11-30: "I think we should make the Python pdf reader an auto install versus something I do manually."
The start scripts used to check one package (`import zeroconf`, 11da) before installing requirements.txt, so a package
added later (pypdf, for reading PDFs in a content search) stayed missing until someone ran pip by hand. Now the start
scripts run this first: it prints every requirement this Python does not have (by its installed distribution, so a
package whose import name differs is still found), one per line as written in requirements.txt, and the start scripts
install exactly those -- never the whole file, which would also move pinned packages the agent already runs on to
other versions. A Windows-only binding (uiautomation) is not asked for elsewhere, as scripts/install.py already does.

    python deps_check.py [requirements.txt]   -> prints the missing requirements, exit 1 when any are missing
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Callable, List, Optional, Tuple

WINDOWS_ONLY = ("uiautomation",)


def requirements(text: str, windows: bool) -> List[Tuple[str, str]]:
    """(distribution name, the requirement as written without an environment marker) for this platform."""
    out = []
    for line in text.splitlines():
        entry = line.split("#", 1)[0].split(";", 1)[0].strip()
        if not entry or entry.startswith("-"):
            continue
        name = re.split(r"[\s<>=!~\[]", entry, maxsplit=1)[0].strip()
        if not name or (name.lower() in WINDOWS_ONLY and not windows):
            continue
        out.append((name, re.sub(r"\s+", "", entry)))
    return out


def _installed(name: str) -> bool:
    try:
        from importlib import metadata
    except ImportError:  # pragma: no cover -- Python < 3.8
        import importlib_metadata as metadata  # type: ignore
    try:
        metadata.version(name)
        return True
    except metadata.PackageNotFoundError:
        return False


def missing(text: str, windows: Optional[bool] = None, installed: Callable[[str], bool] = _installed) -> List[str]:
    """The requirements (as written) whose distribution this Python does not have."""
    win = sys.platform.startswith("win") if windows is None else windows
    return [spec for name, spec in requirements(text, win) if not installed(name)]


def main(argv: List[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parent / "requirements.txt"
    gone = missing(path.read_text(encoding="utf-8"))
    if gone:
        print("\n".join(gone))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
