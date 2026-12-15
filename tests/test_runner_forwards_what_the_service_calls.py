"""11fz (found live, 2026-12-09): the service's own calls to host tools must be tools the runner forwards.

D3 added claude_code_status/_run/_result to the service's owner lane but never to the runner's, so the first real
Claude Code request got "403 Forbidden ... /tool" and fell through to the API lane; the self-improvement night asks
owner_presence and job_list, which the runner did not forward either, so a real night could never have started. A
hand-kept list is an audit; this scans every literal host-tool call in the service and checks the runner forwards it.
"""
from __future__ import annotations

import re
from pathlib import Path

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("openfist-service/*.py",)

REPO = Path(__file__).resolve().parent.parent
RUNNER = (REPO / "openfist-runner" / "runner_main.py").read_text(encoding="utf-8")
SETS = ("RELEASED_HOST_TOOLS", "ALWAYS_ALLOWED_HOST_TOOLS", "OWNER_LANE_HOST_TOOLS", "OWNER_DIAGNOSIS_HOST_TOOLS",
        "PROJECT_HOST_TOOLS", "EVERYDAY_HOST_TOOLS", "NIGHT_HOST_TOOLS")
CALLS = (re.compile(r"execute(?:_owner)?_tool\(\s*tool\s*=\s*[\"']([a-z][a-z0-9_]+)[\"']"),   # KS1: the owner's door too
         re.compile(r"\b_call\(\s*ports\s*,\s*[\"']([a-z][a-z0-9_]+)[\"']"),
         re.compile(r"_owner_tool\(ports\)\(\s*tool\s*=\s*[\"']([a-z][a-z0-9_]+)[\"']"))


def forwarded() -> set:
    out = set()
    for name in SETS:
        for block in re.findall(name + r"[^=\n]*\|?=\s*\{(.*?)\}", RUNNER, re.S):
            out |= set(re.findall(r"[\"']([a-z][a-z0-9_]+)[\"']", block))
    return out


def called() -> dict:
    found = {}
    for path in sorted((REPO / "openfist-service").glob("*.py")):
        for rx in CALLS:
            for tool in rx.findall(path.read_text(encoding="utf-8", errors="replace")):
                found.setdefault(tool, path.name)
    return found


# Named gaps, each with its reason; open in PLAN 10ba (a safety review decides how they are forwarded).
KNOWN_GAPS = {
    "remote_restart": "credential_gate compiles it only when his opt-in list (OPENFIST_ALLOWED_HOST_TOOLS) has it",
}


def test_every_host_tool_the_service_calls_is_forwarded_by_the_runner():
    fwd = forwarded()
    missing = {t: where for t, where in called().items() if t not in fwd and not t.startswith("__") and t not in KNOWN_GAPS}
    assert not missing, f"the runner refuses these with 403 (add them to one of its sets): {missing}"


def test_the_scan_sees_the_cases_that_bit():
    c, f = called(), forwarded()
    for tool in ("claude_code_status", "owner_presence", "job_list", "job_start", "key_list", "key_revoke"):
        assert tool in c and tool in f, tool
