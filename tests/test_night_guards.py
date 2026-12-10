"""11fz (PLAN 10ba): the night waits for other work, never touches a repo someone is working in, keeps accounts apart.

The owner, 2026-12-08: "Will this interfere with long running Claude code instances already running on Claude code
overnight?" -- no, by these rules. Each case here: another session's job, a `$t = 0` chain, an open Claude Code session
in the repo, a dirty working tree, and all clear.
"""
from __future__ import annotations

import asyncio
import importlib.util
import io
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
for sub in ("openfist-service", "scripts/selfimprove", "scripts/bench", "host-control-agent"):
    sys.path.insert(0, str(REPO / sub))
import busy_guard as B  # noqa: E402
import self_loop as S  # noqa: E402
import loop as L  # noqa: E402


def _host(name):
    spec = importlib.util.spec_from_file_location(f"{name}_11fz", REPO / "host-control-agent" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CC = _host("claude_code")
import claude_context as CX  # noqa: E402  -- one copy: it registers its tools on import

SHIP = {"id": "j1", "label": "& .\\build\\cloud\\v1874\\phase1.ps1 *> .\\build\\cloud\\v1874\\phase1.out.txt", "running": True, "holds": []}
CHAIN = {"id": "j2", "label": "$t = 0", "running": True, "holds": []}
OWN = {"id": "j3", "label": "self-improve night", "running": True, "holds": ["name:self-improve"]}
DONE = {"id": "j4", "label": "ship 11fx", "running": False, "holds": []}


# --------------------------------------------------------------------------- NG1: the night waits for other work

def test_another_sessions_job_or_a_waiting_chain_makes_the_night_wait():
    assert "phase1.ps1" in B.why_busy({"jobs": [SHIP, OWN, DONE]})
    assert "$t = 0" in B.why_busy({"jobs": [CHAIN]})
    assert "(and 1 more)" in B.why_busy({"jobs": [SHIP, CHAIN]})
    assert B.why_busy({"jobs": [], "queue": [{"id": "q1", "label": "capture", "position": 1}]})   # queued work counts


def test_all_clear_and_its_own_job_do_not():
    assert B.why_busy({"jobs": [OWN, DONE], "queue": []}) == ""
    assert B.is_own({"label": "python scripts/selfimprove/loop.py cycle"}) and B.is_own({"label": "x", "holds": ["name:self-improve"]})


class _Ports:
    def __init__(self, jobs):
        self.jobs, self.calls = jobs, []

    async def execute_tool(self, tool, args, timeout_seconds=None):
        self.calls.append(tool)
        if tool == "job_list":
            return {"ok": True, "result": {"ok": True, "jobs": self.jobs, "queue": []}}
        if tool == "owner_presence":
            return {"result": {"level": "away", "idle_seconds": 9000, "playing": False}}
        if tool == "gpu_users":   # 10bd GW3: a quiet card unless a test says otherwise
            return {"ok": True, "result": {"ok": True, "quick": True, "gpu": {"util": 3.0}, "running": []}}
        raise AssertionError(tool)


def test_the_service_gate_asks_the_host_and_waits(tmp_path, monkeypatch):
    monkeypatch.setattr(S.model_residency, "lent_to", lambda: "")
    monkeypatch.setitem(S._STATE, "asked", 0.0)
    now = datetime(2026, 12, 9, 10, 40, tzinfo=timezone.utc)
    why = asyncio.run(S._not_ready(tmp_path / "of.db", _Ports([SHIP]), "night", now))
    assert why.startswith("another job is running on the host") and "phase1.ps1" in why
    assert asyncio.run(S._not_ready(tmp_path / "of.db", _Ports([OWN, DONE]), "night", now)) == ""


def test_the_cycle_never_restarts_while_other_work_runs():
    seen, slept, logs = iter([{"jobs": [SHIP]}, {"jobs": [CHAIN]}, {"jobs": [OWN]}]), [], []
    L.wait_for_quiet(logs.append, None, listing=lambda: next(seen), sleep=slept.append)   # a restore: waits it out
    assert len(slept) == 2 and any("phase1.ps1" in m for m in logs)
    with pytest.raises(L.Yielded):                                                     # a trial: gives up, nothing changed
        L.wait_for_quiet(logs.append, 120, listing=lambda: {"jobs": [SHIP]}, sleep=lambda s: None)
    with pytest.raises(L.Yielded):                                                     # unknown blocks a trial ...
        L.wait_for_quiet(logs.append, 60, listing=lambda: None, sleep=lambda s: None)
    L.wait_for_quiet(logs.append, None, listing=lambda: None, sleep=lambda s: None)    # ... never a restore


def test_restart_and_the_trial_both_wait_first():
    src = (REPO / "scripts" / "selfimprove" / "loop.py").read_text(encoding="utf-8")
    body = src.split("def restart(", 1)[1].split("\ndef ", 1)[0]
    assert body.index("wait_for_quiet(") < body.index("quiet_run(")
    trial = src.split("si.apply_proposals(settings, proposals)", 1)[1]
    assert trial.index("wait_for_quiet(") < trial.index("DEFAULT_ENV.write_text(")


# --------------------------------------------------------------------------- NG2: never in a repo someone is working in

@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setitem(CX._CTX, "state", tmp_path / "ctx")
    return tmp_path


def test_a_claude_code_session_is_open_from_start_to_end(store):
    root = str(store / "proj")
    conn = CX._db()
    t0 = time.time()
    CX.note_session(conn, root, "s1", "SessionStart", now=t0)
    conn.commit()
    assert CX.open_sessions(root, now=t0 + 60, conn=conn) == ["s1"]
    assert CX.open_sessions(root + "\\sub", now=t0 + 60, conn=conn) == []          # a session in the repo, not a subfolder ask
    assert CX.open_sessions(root, now=t0 + CX.OPEN_SESSION_HOURS * 3600 + 120, conn=conn) == []   # no end, but long idle
    CX.note_session(conn, root, "s1", "UserPromptSubmit", now=t0 + 600)
    CX.note_session(conn, root, "s1", "SessionEnd", now=t0 + 900)
    conn.commit()
    assert CX.open_sessions(root, now=t0 + 960, conn=conn) == []
    conn.close()


def _cc(monkeypatch, sessions=(), porcelain="", rc=0, jobs=()):
    monkeypatch.setitem(CC._CTX, "open_sessions", lambda root: list(sessions))
    monkeypatch.setitem(CC._CTX, "running_jobs", lambda: list(jobs))
    monkeypatch.setitem(CC._CTX, "run_quiet", lambda argv, timeout: SimpleNamespace(returncode=rc, stdout=porcelain, stderr=""))


def test_a_repo_is_busy_with_an_open_session_a_dirty_tree_or_another_holder(monkeypatch):
    _cc(monkeypatch, sessions=["s1"])
    assert "session is open" in CC.repo_busy("D:\\proj")
    _cc(monkeypatch, porcelain=" M openfist-service/x.py\n")
    assert "uncommitted changes (1 file(s))" in CC.repo_busy("D:\\proj")
    _cc(monkeypatch, jobs=[{"id": "j", "label": "task 4 test: proj", "holds": ["repo:d:/proj"]}])
    assert "another job holds it" in CC.repo_busy("D:\\proj")
    _cc(monkeypatch, rc=128)
    assert CC.repo_busy("D:\\proj")                                                  # a check that cannot run is busy


def test_all_clear_and_untracked_scratch_files_do_not_count(monkeypatch):
    calls = []
    monkeypatch.setitem(CC._CTX, "open_sessions", lambda root: [])
    monkeypatch.setitem(CC._CTX, "running_jobs", lambda: [])
    monkeypatch.setitem(CC._CTX, "run_quiet", lambda argv, timeout: calls.append(argv) or SimpleNamespace(returncode=0, stdout="", stderr=""))
    assert CC.repo_busy("D:\\proj") == ""
    assert "--untracked-files=no" in calls[0]


def test_an_unattended_run_in_a_busy_repo_is_refused_and_takes_the_repo_hold(tmp_path, monkeypatch):
    repo = tmp_path / "proj"
    (repo / ".git").mkdir(parents=True)
    started = []
    CC.bind(lambda spec: started.append(spec) or {"job": "j9"}, tmp_path / "jobs", tmp_path / "wt", lambda p: "k" * 40)
    monkeypatch.setattr(CC, "find_claude", lambda which=None: "claude")
    _cc(monkeypatch, sessions=["s1"])
    with pytest.raises(CC.ClaudeCodeError) as e:
        CC.run({"repo": str(repo), "prompt": "fix", "quiet_only": True})
    assert e.value.status == 423 and "next night" in e.value.detail and not started
    _cc(monkeypatch)
    CC.run({"repo": str(repo), "prompt": "fix", "quiet_only": True})
    assert started[-1]["holds"] == [f"repo:{repo}"]
    CC.run({"repo": str(repo), "prompt": "fix"})                                     # he asked, attended: as before
    assert started[-1]["holds"] == []


def test_the_lane_marks_unattended_runs_quiet_only():
    lane = io.open(REPO / "openfist-service" / "claude_code_lane.py", encoding="utf-8").read()
    answer = lane.split("async def answer", 1)[1].split("\nasync def ", 1)[0].split("\ndef ", 1)[0]
    assert "quiet_only=not claude_offer.attended(ctx)" in answer   # the D3 lane: unattended = quiet only
    launch = lane.split("async def launch", 1)[1].split("\ndef ", 1)[0]
    assert '"quiet_only": bool(quiet_only)' in launch               # the one start passes it to the host (SI4 sets it True)


# --------------------------------------------------------------------------- NG3: accounts stay apart

_FORBIDDEN = re.compile(r"claude\s+(?:auth|login|logout|setup-token)\b|/login\b|\.credentials\.json|oauthAccount|"
                        r"\.claude[\\/]+settings\.json|(?<![\w}])\.claude\.json", re.IGNORECASE)   # not "<run id>.claude.json", its output


def test_openfists_claude_code_runs_never_touch_his_sign_in_or_settings():
    for rel in ("host-control-agent/claude_code.py", "openfist-service/claude_code_lane.py"):
        text = io.open(REPO / rel, encoding="utf-8").read()
        hits = [ln for ln in text.splitlines() if _FORBIDDEN.search(ln)]
        assert not hits, f"{rel}: {hits[:3]}"


def test_the_run_script_carries_no_key_and_no_sign_in_step():
    key = "sk-ant-" + "y" * 40
    for powershell in (True, False):
        script = CC.script_for(repo="D:\\proj", worktree="D:\\wt", branch="openfist/claude-x", prompt_file="p.txt", out_file="o.json",
                               claude="claude", budget_usd=1.0, model="", test_command="pytest -q", label="fix", powershell=powershell)
        assert key not in script and "ANTHROPIC_API_KEY" not in script and not _FORBIDDEN.search(script)
        assert "--bare" in script                                                    # no settings, hooks or plugins of his load
