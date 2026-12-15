"""Files a person or git runs directly are executable in git (PLAN 10bf, found 2026-12-15).

The README says `./install.sh`; git runs `scripts/git-hooks/*` only when they are executable. On Windows the
filesystem keeps no mode, so a mode is whatever git records, and the clean repo's export copies git's record (its
`executable_paths`). One rule for every such file: each tracked `.sh` script and git hook is 100755 in git.
Set one with `git update-index --chmod=+x -- <file>`.
"""
from __future__ import annotations

import pytest

import repo_git

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("*",)


def _modes():
    cp = repo_git.run("ls-files", "-s")
    out = {}
    for line in (cp.stdout or "").splitlines():
        meta, _, path = line.partition("\t")
        if path:
            out[path] = meta.split()[0]
    return out


def test_shell_scripts_and_git_hooks_are_executable_in_git():
    modes = _modes()
    if not modes:
        pytest.skip("not a git checkout")
    runnable = [p for p in modes if p.endswith(".sh") or p.startswith("scripts/git-hooks/")]
    assert runnable, "no shell scripts found: the listing is wrong"
    flat = sorted(p for p in runnable if modes[p] != "100755")
    assert not flat, f"not executable in git (git update-index --chmod=+x -- <file>): {flat}"
