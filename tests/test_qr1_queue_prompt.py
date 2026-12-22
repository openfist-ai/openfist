"""10bf QR1 part 2 (REQUIREMENTS 11gd): the queue's own prompt, for a run of headless Claude Code on the owner's PC.

Done means for this part: the prompt is where `queue_runs.PROMPT` says; it is generic (the release gate ships it); it
runs the scheduled queue's guard in the same order (the lock, the tree, other jobs, the game check) and reads the last
run's outcome; it names its own job's label so its own job is not taken for another session's; it starts no other
Claude work (10au D3R: this run is the one exception his words named); Python goes through the door; it stays short
(every run pays for it). And the owner's firm rule on commit messages holds for every worker, by the repo's
commit-msg hook, not by the prompt's words alone.
"""
from __future__ import annotations

import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

import pytest

pytest.importorskip("pydantic")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))

import queue_runs as Q  # noqa: E402
import repo_git  # noqa: E402
from quiet_spawn import quiet_run  # noqa: E402

PROMPT = (REPO / Q.PROMPT).read_text(encoding="utf-8") if (REPO / Q.PROMPT).is_file() else ""
HOOK = REPO / "scripts" / "git-hooks" / "commit-msg"


def test_the_prompt_is_where_the_host_reads_it_and_stays_short():
    assert PROMPT, Q.PROMPT
    assert len(PROMPT.split()) <= 2200, "every queue run pays for the prompt: keep it short, history goes in PLAN"
    assert "﻿" not in PROMPT[:1]


def test_the_prompt_is_not_ignored_by_git():
    """`.gitignore` ignores `*.md` but a short list; a prompt git never saw would leave every other checkout without it."""
    cp = repo_git.run("check-ignore", "-q", "--", Q.PROMPT)
    assert cp.returncode == 1, "list the prompt under the *.md exceptions in .gitignore"


def test_the_guard_runs_in_the_scheduled_queues_order():
    guard = PROMPT[PROMPT.find("## 1. The guard"):PROMPT.find("## 2.")]
    marks = [Q.LOCK_FILE, "git status --porcelain", "job_list", "scripts/selfimprove/loop.py playing", "queue_result"]
    at = [guard.find(m) for m in marks]
    assert all(i >= 0 for i in at), dict(zip(marks, at))
    assert at == sorted(at), "the guard's order: the lock, the tree, other jobs, the game check, the last run"
    assert '"state":"running"' in guard and '"state":"done"' in guard and "exit 2" in guard


def test_its_own_job_is_not_another_sessions(tmp_path):
    """The host starts the run as a job; the run's job_list sees it running. The prompt names that label."""
    spec = {}
    Q.bind(root=tmp_path, jobs_dir=tmp_path / "jobs", start_job=lambda s: spec.update(s) or {"job": "j"},
           job_state=lambda j: {}, running_jobs=lambda: [], open_sessions=lambda r: [], read_key=lambda n: "k",
           find_claude=lambda: "claude", game_check=lambda: "", setting=lambda n, d="": d,
           now=lambda: datetime(2026, 12, 15, 12, 0).timestamp())     # noon: in the quiet hours a start waits, and this ran at night too
    (tmp_path / "scripts" / "queue").mkdir(parents=True)
    (tmp_path / Q.PROMPT).write_text(PROMPT, encoding="utf-8")
    assert Q.start()["started"]
    own = re.match(r"[A-Za-z ]+", spec["label"]).group(0).strip()
    assert own == "OpenFist queue run" and f'"{own}"' in PROMPT
    assert '"OpenFist queue: <what>"' in PROMPT


def test_it_starts_no_other_claude_work():
    assert "never call `queue_start`" in PROMPT and "no subagents" in PROMPT and "D3R" in PROMPT


def test_python_goes_through_the_door_and_nothing_names_a_place():
    runs = re.findall(r"python -B (\S+)", PROMPT)
    assert runs and set(runs) <= {"scripts/pyruntime.py", "host-control-agent/openfist_client.py"}, runs
    assert not re.search(r"\b[A-Za-z]:[\\/]", PROMPT), "no drive paths: the prompt runs in any install"
    assert "/app/" not in PROMPT and not re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", PROMPT.replace("127.0.0.1", ""))
    assert Q.DEFAULT_QUIET in PROMPT


def test_the_shipping_rules_the_owner_set():
    for rule in ("Co-Authored-By", "Claude-Session", "Generated", "commit-msg hook", "Never amend a pushed commit",
                 "git add -- <explicit files>", "release gate", "sync.py", "agent_restart", "LAST act", "self-tuning"):
        assert rule in PROMPT, rule


@pytest.mark.parametrize("message,refused", [
    ("10bf: a change\n\nWhy it was made.\n", False),
    ("10bf: a change\n\nCo-Authored-By: Jane Doe <jane@example.com>\n", False),
    ("10bf: a change\n# Co-Authored-By: Claude (a comment git strips)\n", False),
    ("10bf: a change\n\nCo-Authored-By: Claude Opus <noreply@example.com>\n", True),
    ("10bf: a change\n\nco-authored-by: claude <x@example.com>\n", True),
    ("10bf: a change\n\nClaude-Session: https://example.com/session\n", True),
    ("10bf: a change\n\n\U0001f916 Generated with [Claude Code](https://example.com)\n", True),
])
def test_the_commit_msg_hook_refuses_ai_attribution_lines(tmp_path, message, refused):
    sh = shutil.which("sh")
    if not sh:
        pytest.skip("no sh on this machine (git for Windows brings one)")
    msg = tmp_path / "COMMIT_EDITMSG"
    msg.write_bytes(message.encode("utf-8"))
    cp = quiet_run([sh, str(HOOK), str(msg)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    assert (cp.returncode != 0) == refused, (cp.returncode, cp.stderr)
    if refused:
        assert "refused" in cp.stderr


def test_the_hook_runs_no_python():
    """Its mode is held with every hook's and shell script's (tests/test_executable_scripts.py)."""
    assert HOOK.is_file()
    code = [ln for ln in HOOK.read_text(encoding="utf-8").splitlines() if not ln.strip().startswith("#")]
    assert not any("python" in ln for ln in code)   # no interpreter outside the door (tests/test_pyruntime.py)
