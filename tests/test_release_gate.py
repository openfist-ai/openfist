"""11fk -- what is pushed can be published: the release gate runs with the pre-push suite.

One `git push` updates both repos (scripts/release/sync.py publishes what the original's remote holds). For that to be
a no-brainer, a commit the clean repo's export would refuse must be stopped before it is pushed, not found afterwards:
this test runs the export's own gate over the commit being pushed (HEAD) and names every line it would refuse.

The clean repo carries no scripts/release/ (the export drops it), so there the test has nothing to check and skips.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "scripts" / "release" / "export.py"
CONFIG = REPO / "scripts" / "release" / "release.json"

pytestmark = pytest.mark.skipif(not (TOOL.exists() and CONFIG.exists()), reason="no release tool in this clone")


def _export():
    spec = importlib.util.spec_from_file_location("release_export_gate", str(TOOL))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod          # dataclasses look their module up while the file runs
    spec.loader.exec_module(mod)
    return mod


def test_the_commit_being_pushed_passes_the_release_gate(tmp_path):
    export = _export()
    cfg = export.load_config(CONFIG)
    try:
        report = export.build_snapshot(REPO, cfg, "HEAD", tmp_path / "snapshot")
    except RuntimeError as exc:          # not a git checkout (an unpacked copy): nothing to gate
        pytest.skip(f"no commit to check: {exc}")
    assert report.clean, ("The clean repo's export would refuse this commit, so the push stops here. Fix each line in "
                          "the code (the owner's name, machines, addresses, paths or a secret), commit, push again:\n"
                          + report.as_text())


def test_the_gate_still_has_teeth(tmp_path):
    """The check above means something only if the same gate refuses a planted line."""
    export = _export()
    cfg = export.load_config(CONFIG)
    planted = "TOKEN = '" + "ghp_" + "Zx9" * 10 + "'\n"
    assert export.scan_text(cfg, "app/leak.py", planted), "a GitHub-token-shaped line must be refused"
