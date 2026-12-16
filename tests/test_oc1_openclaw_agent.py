"""10bg OC1: the bench runs a task through OpenClaw from its own folder, on a local model, with no key of ours.

All on fakes: no OpenClaw, no model, no desktop.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts" / "bench"))

import openclaw_agent as OC  # noqa: E402
import run_bench as RB  # noqa: E402


def _fake_root(tmp_path: Path) -> Path:
    p = OC.paths(tmp_path)
    p["node"].parent.mkdir(parents=True, exist_ok=True)
    p["node"].write_text("", encoding="utf-8")
    p["cli"].parent.mkdir(parents=True, exist_ok=True)
    p["cli"].write_text("", encoding="utf-8")
    return tmp_path


def test_the_child_gets_no_key_or_token_of_ours_and_keeps_its_state_in_its_folder(tmp_path):
    base = {"ANTHROPIC_API_KEY": "x", "OPENAI_API_KEY": "x", "OPENFIST_HOST_CONTROL_API_KEY": "x", "GH_TOKEN": "x",
            "SOME_SECRET": "x", "DB_PASSWORD": "x", "OLLAMA_API_KEY": "real", "PATH": "p", "HOME": "h"}
    env = OC.child_env(tmp_path, base)
    assert not [k for k in base if k not in ("PATH", "HOME", "OLLAMA_API_KEY") and k in env]
    assert env["OLLAMA_API_KEY"] == OC.OLLAMA_PLACEHOLDER          # ours replaced by the documented placeholder
    assert env["OPENCLAW_STATE_DIR"].startswith(str(tmp_path))
    assert env["TMP"].startswith(str(tmp_path)) and env["TEMP"] == env["TMP"]
    assert env["OPENCLAW_NO_AUTO_UPDATE"] == "1" and env["HOME"] == "h"
    assert env["PATH"].startswith(str(OC.paths(tmp_path)["node"].parent))


def test_only_a_local_model_and_only_environment_auth(tmp_path):
    cmd = OC.command("goal", tmp_path / "work", root=tmp_path)
    assert cmd[2:5] == ["agent", "exec", "goal"] and "--auth-env-only" in cmd and "--json" in cmd
    assert cmd[cmd.index("--model") + 1].startswith("ollama/")
    assert cmd[cmd.index("--cwd") + 1] == str(tmp_path / "work")
    for cloud in ("anthropic/claude-x", "openai/gpt-x", "gemma4:26b"):
        with pytest.raises(ValueError):
            OC.command("goal", tmp_path, model=cloud, root=tmp_path)


def test_a_cleanup_failure_after_a_finished_turn_is_the_work_done():
    env = {"ok": False, "status": "error", "final": "391", "usage": {"input": 8196, "output": 4},
           "assistantTurns": 1, "toolSummary": {"calls": 2, "tools": ["read", "write"]}, "sessionId": "s",
           "error": {"message": "Agent exec cleanup failed: EBUSY", "kind": "cleanup"}}
    r = OC.to_response(env)
    assert r["status"] == "ok" and r["final_response"] == "391" and r["openclaw"]["error"] == ""
    assert [t["tool"] for t in r["trace"]] == ["read", "write"] and r["openclaw"]["tool_calls"] == 2
    assert OC.usage(r) == {"calls": 1, "prompt_tokens": 8196, "completion_tokens": 4, "per_phase": {}}
    failed = OC.to_response({"status": "error", "final": "", "error": {"message": "model refused", "kind": "model"}})
    assert failed["status"] == "error" and failed["openclaw"]["error"] == "model refused"


def test_the_envelope_is_found_after_stray_output_and_nothing_parsed_is_an_error():
    assert OC.parse_envelope('warn {not json\n{"status": "ok", "final": "a {b}"}')["final"] == "a {b}"
    assert OC.parse_envelope("") == {}
    r = OC.to_response({}, "node: crashed")
    assert r["status"] == "error" and "crashed" in r["server_error"]


def test_run_never_raises_and_says_what_is_missing(tmp_path, monkeypatch):
    r, wall, timed_out = OC.run("g", 5, tmp_path, root=tmp_path / "none")
    assert r["status"] == "error" and "missing" in r["server_error"] and not timed_out
    root = _fake_root(tmp_path)

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("node", 1)
    monkeypatch.setattr(OC.subprocess, "run", boom)
    r, _, timed_out = OC.run("g", 5, tmp_path, root=root)
    assert timed_out and r["status"] == "timeout"


def test_run_passes_the_isolated_environment_and_reads_the_envelope(tmp_path, monkeypatch):
    root = _fake_root(tmp_path)
    seen = {}

    def fake(cmd, **kw):
        seen.update(kw, cmd=cmd)
        return subprocess.CompletedProcess(cmd, 1, stdout=json.dumps({"status": "ok", "final": "done"}), stderr="")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-pass")
    monkeypatch.setattr(OC.subprocess, "run", fake)
    r, _, _ = OC.run("g", 5, tmp_path / "w", root=root)
    assert r["final_response"] == "done" and "ANTHROPIC_API_KEY" not in seen["env"]
    assert seen["cwd"] == str(tmp_path / "w") and (root / "tmp").is_dir()


def test_the_bench_runs_a_task_through_openclaw_and_never_asks_openfist(monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(RB, "run_agent", lambda *a, **k: pytest.fail("OpenFist's /api/agent was called"))
    monkeypatch.setattr(RB, "fetch_usage", lambda *a, **k: pytest.fail("OpenFist's usage was read"))
    monkeypatch.setattr(RB.openclaw_agent, "run", lambda goal, timeout, cwd, model="": asked.append((goal, model)) or
                        ({"final_response": "42", "trace": [], "status": "ok",
                          "openclaw": {"assistant_turns": 2, "prompt_tokens": 9, "completion_tokens": 1}}, 1.0, False))
    monkeypatch.setattr(RB, "_tasklist", lambda: {})
    monkeypatch.setattr(RB, "BENCH_DIR", tmp_path)
    monkeypatch.setattr(RB.time, "sleep", lambda s: None)
    task = {"id": "info.x", "class": "information_lookup", "goal": "What is 6*7?",
            "checks": [{"type": "response_contains", "value": "42"}]}
    report = RB.run_suite([task], 1, 10, "oc", agent="openclaw", openclaw_model="ollama/m")
    assert asked == [("What is 6*7?", "ollama/m")]
    assert report["agent"] == "openclaw" and report["openclaw_model"] == "ollama/m"
    row = report["results"][0]
    assert row["llm_calls"] == 2 and row["prompt_tokens"] == 9


def test_the_cli_offers_openclaw_and_refuses_to_start_without_its_folder():
    src = (REPO / "scripts" / "bench" / "run_bench.py").read_text(encoding="utf-8")
    main = src[src.index("def main()"):]
    assert '"--agent", choices=("openfist", "openclaw")' in main
    assert main.index("openclaw_agent.available()") < main.index("report = run_suite(")


def test_the_sweep_removes_only_openclaws_one_shot_state_in_its_own_tmp(tmp_path):
    tmp = OC.paths(tmp_path)["tmp"]
    (tmp / "openclaw-agent-exec-abc" / "agents").mkdir(parents=True)
    (tmp / "openclaw-agent-exec-abc" / "agents" / "db.sqlite-shm").write_text("x", encoding="utf-8")
    (tmp / "openclaw").mkdir()
    (tmp / "keep.txt").write_text("x", encoding="utf-8")
    assert OC.sweep(tmp_path) == 1
    assert sorted(p.name for p in tmp.iterdir()) == ["keep.txt", "openclaw"]
    assert OC.sweep(tmp_path / "nowhere") == 0
