"""The owner does not want tests run on GitHub (2026-11-29): the local pre-push suite is the gate (REQUIREMENTS 11ez).

A workflow file is the only way GitHub runs anything, and a snapshot publishes whatever the original repo holds, so
the guarantee is here, structurally: no workflow in this repo runs a test suite, on any trigger.
"""
import re
from pathlib import Path

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("*.yml", "*.yaml")

ROOT = Path(__file__).resolve().parent.parent
TESTING = re.compile(r"\bpytest\b|\bunittest\b|\b(?:npm|pnpm|yarn)\s+(?:run\s+)?test\b|\bgo\s+test\b|\bcargo\s+test\b|\bdotnet\s+test\b", re.I)


def test_no_workflow_runs_tests_on_github():
    found = []
    for wf in sorted((ROOT / ".github" / "workflows").glob("*.y*ml")) if (ROOT / ".github" / "workflows").is_dir() else []:
        for i, line in enumerate(wf.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if TESTING.search(line) and not line.lstrip().startswith("#"):
                found.append(f"{wf.name}:{i}: {line.strip()[:100]}")
    assert not found, "tests are run locally (the pre-push suite), never on GitHub:\n" + "\n".join(found)
