"""11cx.1 -- nothing a launcher builds is ever tracked.

2026-10-01: the 11cu.1 deploy's `git add -A` ran after start-stack had built the native venvs (11bo: the launcher
builds .venv-runner / .venv-service itself) and 3,332 site-packages files went into the repo and to GitHub. They
are untracked again and ignored; this test keeps every build product out, whatever the next launcher makes.
"""
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
_BUILT = re.compile(r"(^|/)(\.venv[^/]*|__pycache__|node_modules|site-packages)/|\.pyc$|(^|/)pyvenv\.cfg$")


def _tracked():
    out = subprocess.run(["git", "ls-files", "-z"], cwd=str(REPO), capture_output=True, check=True).stdout
    return [p.decode("utf-8", "replace") for p in out.split(b"\0") if p]


def test_no_build_product_is_tracked():
    bad = [p for p in _tracked() if _BUILT.search(p)]
    assert not bad, f"{len(bad)} built file(s) tracked, e.g. {bad[:5]}"


def test_the_launchers_venvs_are_ignored():
    text = (REPO / ".gitignore").read_text(encoding="utf-8")
    for name in (".venv/", ".venv-test/", ".venv-runner/", ".venv-service/", ".venv-image/", ".venv-host/"):
        assert name in text.splitlines(), name
