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
    monkeypatch.setattr(RB.openclaw_agent, "run", lambda goal, timeout, cwd, model="", gateway=None: asked.append((goal, model)) or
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
    assert '"--agent", choices=("openfist", "openclaw", "plain")' in main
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


# --- OC1 part 2: desktop and browser tasks through OpenClaw's gateway ---

def test_desktop_and_browser_tasks_go_through_the_gateway_the_rest_stay_one_shot():
    for t in ({"id": "desktop.notepad_type", "class": "desktop"}, {"id": "x", "class": "office"},
              {"id": "browser.title", "class": "info"}, {"id": "y", "class": "multi_app"}):
        assert OC.needs_gateway(t), t
    for t in ({"id": "files.copy", "class": "files"}, {"id": "skills.disk", "class": "skills"}):
        assert not OC.needs_gateway(t), t


def test_the_gateway_is_loopback_local_and_its_token_never_reaches_disk(tmp_path):
    root = _fake_root(tmp_path)
    cfg = OC.gateway_config()
    assert cfg["gateway"] == {"mode": "local", "bind": "loopback", "port": OC.GATEWAY_PORT}
    assert cfg["plugins"]["entries"]["cua-computer"]["enabled"] is True and cfg["tools"]["profile"] == "full"
    assert cfg["agents"]["defaults"]["model"]["primary"].startswith("ollama/")
    g = OC.Gateway(root=root)
    cmd = g.command()
    assert cmd[2:4] == ["gateway", "run"] and cmd[cmd.index("--bind") + 1] == "loopback"
    assert cmd[cmd.index("--auth") + 1] == "token" and g.token not in " ".join(cmd)
    env = OC.gateway_env(g.token, root, {"ANTHROPIC_API_KEY": "x", "OPENCLAW_GATEWAY_TOKEN": "theirs", "PATH": "p"})
    assert env["OPENCLAW_GATEWAY_TOKEN"] == g.token and "ANTHROPIC_API_KEY" not in env
    assert env["OPENCLAW_STATE_DIR"].startswith(str(root / "gw")) and env["TMP"].startswith(str(root / "gw"))
    assert g.token not in json.dumps(cfg)
    with pytest.raises(ValueError):
        OC.Gateway(model="anthropic/claude-x", root=root)


def test_a_gateway_turn_is_a_fresh_session_on_a_local_model(tmp_path):
    a = OC.gateway_turn_command("goal", root=tmp_path)
    b = OC.gateway_turn_command("goal", root=tmp_path)
    assert a[2] == "agent" and "exec" not in a and a[a.index("--message") + 1] == "goal" and "--json" in a
    assert a[a.index("--session-id") + 1] != b[b.index("--session-id") + 1]
    with pytest.raises(ValueError):
        OC.gateway_turn_command("goal", model="openai/gpt-x", root=tmp_path)


def test_a_gateway_reply_reads_like_an_exec_envelope():
    reply = {"runId": "r1", "status": "ok", "summary": "completed", "result": {
        "payloads": [{"text": "The window in front is Notepad.", "mediaUrl": None}],
        "meta": {"aborted": False, "toolSummary": {"calls": 2, "tools": ["computer", "dispatch_action"]},
                 "agentMeta": {"sessionId": "bench-1", "provider": "ollama", "model": "gemma4:26b",
                               "assistantTurns": 2, "usage": {"input": 10512, "output": 72}}}}}
    r = OC.to_response(OC.from_gateway(reply))
    assert r["status"] == "ok" and r["final_response"] == "The window in front is Notepad."
    assert [t["tool"] for t in r["trace"]] == ["computer", "dispatch_action"] and r["run_id"] == "bench-1"
    assert OC.usage(r) == {"calls": 2, "prompt_tokens": 10512, "completion_tokens": 72, "per_phase": {}}
    reply["result"]["meta"]["aborted"] = True
    assert OC.to_response(OC.from_gateway(reply))["status"] == "error"
    assert OC.from_gateway({}) == {}


def test_a_gateway_that_did_not_start_is_the_tasks_failed_result_not_a_fallback(tmp_path, monkeypatch):
    root = _fake_root(tmp_path)
    g = OC.Gateway(root=root)
    g.error = "OpenClaw's gateway exited (1)"
    monkeypatch.setattr(OC.subprocess, "run", lambda *a, **k: pytest.fail("no one-shot fallback"))
    r, wall, timed_out = OC.run("goal", 10, tmp_path, root=root, gateway=g)
    assert r["status"] == "error" and "exited" in r["server_error"] and not timed_out


def test_the_bench_starts_one_gateway_for_its_desktop_tasks_and_always_stops_it(tmp_path, monkeypatch):
    made = []

    class FakeGateway:
        def __init__(self, model):
            self.stopped, self.error, self.proc = False, "", object()
            made.append(self)

        def start(self):
            return ""

        def stop(self):
            self.stopped = True

    calls = []
    monkeypatch.setattr(RB.openclaw_agent, "Gateway", FakeGateway)
    monkeypatch.setattr(RB.openclaw_agent, "run",
                        lambda goal, t, d, model, gateway=None: (calls.append(gateway) or
                                                                 ({"final_response": "", "trace": [], "status": "ok"}, 0.1, False)))
    monkeypatch.setattr(RB, "BENCH_DIR", tmp_path)
    monkeypatch.setattr(RB, "_tasklist", lambda: {})
    monkeypatch.setattr(RB, "kill_new_processes", lambda before: [])
    monkeypatch.setattr(RB.time, "sleep", lambda s: None)
    monkeypatch.setattr(RB, "openclaw_desktop_hazards", lambda: [])
    tasks = [{"id": "files.a", "class": "files", "goal": "g", "checks": []},
             {"id": "desktop.b", "class": "desktop", "goal": "g", "checks": []},
             {"id": "desktop.c", "class": "desktop", "goal": "g", "checks": []}]
    RB.run_suite(tasks, 1, 10, "t", agent="openclaw")
    assert len(made) == 1 and made[0].stopped
    assert calls[0] is None and calls[1] is made[0] and calls[2] is made[0]


def test_openclaw_never_shares_the_desktop_with_a_chat_a_remote_session_or_an_unsaved_document(tmp_path, monkeypatch):
    seen = {}

    def windows(names):
        seen["names"] = names
        return ["discord | #general - Discord"]

    assert RB.openclaw_desktop_hazards(windows, lambda: ["notepad++ | *new 1 - Notepad++"]) == [
        "discord | #general - Discord", "notepad++ | *new 1 - Notepad++"]
    for app in ("discord", "signal", "slack", "mstsc", "outlook"):
        assert app in seen["names"]
    assert RB.openclaw_desktop_hazards(lambda n: [], lambda: []) == []

    ran = []
    monkeypatch.setattr(RB.openclaw_agent, "Gateway", lambda model: pytest.fail("no gateway with a chat window open"))
    monkeypatch.setattr(RB.openclaw_agent, "run", lambda goal, t, d, model, gateway=None: (
        ran.append(goal) or ({"final_response": "", "trace": [], "status": "ok"}, 0.1, False)))
    monkeypatch.setattr(RB, "BENCH_DIR", tmp_path)
    monkeypatch.setattr(RB, "_tasklist", lambda: {})
    monkeypatch.setattr(RB, "kill_new_processes", lambda before: [])
    monkeypatch.setattr(RB.time, "sleep", lambda s: None)
    monkeypatch.setattr(RB, "openclaw_desktop_hazards", lambda: ["signal | Signal"])
    tasks = [{"id": "files.a", "class": "files", "goal": "files", "checks": []},
             {"id": "desktop.b", "class": "desktop_control", "goal": "desk", "checks": []}]
    report = RB.run_suite(tasks, 1, 10, "t", agent="openclaw")
    assert ran == ["files"] and "Signal" in report["stopped"]
    # OpenFist's own runs keep their own guards (the typing guard); this one is OpenClaw's alone
    monkeypatch.setattr(RB, "run_agent", lambda goal, t, confirm_answer="abort": (
        ran.append(goal) or ({"final_response": "", "trace": [], "status": "ok"}, 0.1, False)))
    monkeypatch.setattr(RB, "fetch_usage", lambda run_id: {})
    assert "stopped" not in RB.run_suite(tasks, 1, 10, "t", agent="openfist")
