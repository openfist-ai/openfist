"""The tests' one door to git on OpenFist's own checkout (PLAN 10bc PU2d, 2026-12-12).

The night runs the whole suite as the standard user (the agent's de-elevated token). On a PC where the elevated agent
made the clone, `.git` belongs to the Administrators group, so git trusts the checkout only through `safe.directory`,
which lives in the user's global config. One test ran git with an environment of its own (PATH alone): git found no
global config, called the checkout "dubious ownership" (exit 128), and the night read OpenFist's own tests as red and
held a Python patch back. Through this door: the caller's whole environment (less a hook's GIT_DIR / GIT_INDEX_FILE /
GIT_WORK_TREE), GIT_OPTIONAL_LOCKS=0, and this checkout named safe on git's command line (protected config), so git
reads the checkout whoever runs the suite and whatever is in its environment.
`tests/test_repo_git_door.py` fails on a test that runs git on the checkout any other way.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
from quiet_spawn import quiet_run  # noqa: E402

_HOOK_REDIRECTS = ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE")


def env() -> Dict[str, str]:
    """The environment git gets here: the caller's, less a hook's redirects, and no optional locks."""
    out = {k: v for k, v in os.environ.items() if k not in _HOOK_REDIRECTS}
    out["GIT_OPTIONAL_LOCKS"] = "0"
    return out


def argv(*args: str) -> List[str]:
    """git, this checkout named safe for this one command, then `args`."""
    return ["git", "-c", "safe.directory=" + str(REPO).replace("\\", "/"), "-c", "core.quotepath=off", *args]


def run(*args: str, text: bool = True, timeout: float = 120) -> "subprocess.CompletedProcess":
    """git `args` in the checkout; the caller reads returncode, stdout, stderr."""
    kw = {"encoding": "utf-8", "errors": "replace"} if text else {}
    return quiet_run(argv(*args), cwd=str(REPO), env=env(), capture_output=True, timeout=timeout, **kw)


def tracked(*pathspec: str) -> List[str]:
    """The checkout's tracked paths (forward slashes), optionally under `pathspec`; raises when git cannot say."""
    done = run("ls-files", "-z", *(("--",) + pathspec if pathspec else ()), text=False)
    if done.returncode != 0:
        raise RuntimeError("git ls-files: " + done.stderr.decode("utf-8", "replace").strip()[:400])
    return [p.decode("utf-8", "replace") for p in done.stdout.split(b"\0") if p]


def ignored(path: str) -> bool:
    """Does git ignore `path` (which need not exist)? Raises when git cannot say."""
    done = run("check-ignore", "-q", path)
    if done.returncode not in (0, 1):
        raise RuntimeError("git check-ignore: " + (done.stderr or "").strip()[:400])
    return done.returncode == 0
