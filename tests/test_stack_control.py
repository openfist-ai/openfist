"""Restarting the stack from inside the app — the piece that makes "apply a new feature" self-service.

Why it lives in the host agent and not the service: recreating the container the service runs in
kills the process answering the request. The host agent runs natively on Windows, outside Docker, so
it survives the restart. The other option — mounting the Docker socket into the service — hands root
on the host to anything that can reach the web UI.
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "host-control-agent"))
sys.path.insert(0, str(ROOT / "openfist-service"))

import host_control_main as h  # noqa: E402


# --------------------------------------------------------------------------- what it refuses
@pytest.mark.parametrize("action", ["down", "rm", "prune", "kill", "volume", "system"])
def test_it_never_offers_the_actions_that_destroy_the_volumes(action):
    """`down -v` means re-pulling 8 GB of weights. That is not a self-heal."""
    with pytest.raises(h.HTTPException) as exc:
        h.handle_stack_control({"action": action, "service": "llm"})
    assert exc.value.status_code == 400
    assert "never available" in exc.value.detail


def test_an_unknown_action_is_refused_rather_than_passed_to_docker():
    with pytest.raises(h.HTTPException) as exc:
        h.handle_stack_control({"action": "exec", "service": "llm"})
    assert "must be one of" in exc.value.detail


def test_only_known_compose_services_can_be_targeted():
    """There are no free-form docker arguments anywhere in this tool."""
    with pytest.raises(h.HTTPException) as exc:
        h.handle_stack_control({"action": "restart", "service": "../../etc"})
    assert exc.value.status_code == 400
    assert "must be one of" in exc.value.detail


def test_restart_requires_a_service_at_all():
    with pytest.raises(h.HTTPException):
        h.handle_stack_control({"action": "restart"})


# --------------------------------------------------------------------------- what it builds
def test_recreate_applies_settings_and_rebuild_applies_code():
    recreate = h._compose_command("recreate", "openfist")
    rebuild = h._compose_command("rebuild", "openfist")
    assert recreate[:2] == ["docker", "compose"]
    assert "--force-recreate" in recreate and "--build" not in recreate
    assert "--build" in rebuild and "--force-recreate" in rebuild
    assert "--no-deps" in recreate and "--no-deps" in rebuild   # never restart the whole stack for one service


def test_the_self_improvement_overrides_are_picked_up_when_they_exist(monkeypatch, tmp_path):
    """A kept tuning cycle writes .env.selfimprove; a restart has to actually apply it."""
    (tmp_path / "docker-compose.yml").write_text("services: {}", encoding="utf-8")
    (tmp_path / ".env").write_text("A=1", encoding="utf-8")
    (tmp_path / ".env.selfimprove").write_text("B=2", encoding="utf-8")
    monkeypatch.setenv("OPENFIST_REPO_ROOT", str(tmp_path))
    args = h._compose_env_args()
    assert args.count("--env-file") == 2
    assert str(tmp_path / ".env.selfimprove") in args


def test_env_files_that_do_not_exist_are_not_passed(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENFIST_REPO_ROOT", str(tmp_path))
    assert h._compose_env_args() == []


# --------------------------------------------------------------------------- how it answers
def test_a_restart_answers_before_it_kills_the_caller(monkeypatch):
    """The response has to be on the wire before the container is replaced, or there is no response."""
    started = {}
    class FakeThread:
        def __init__(self, target=None, args=(), daemon=None):
            started["args"] = args
        def start(self):
            started["started"] = True
    monkeypatch.setattr(h.threading, "Thread", FakeThread)
    result = h.handle_stack_control({"action": "recreate", "service": "openfist"})
    assert result["ok"] and result["detached"] and result["self_restart"]
    assert result["job_id"].startswith("stack-")
    assert "stop answering for a moment" in result["note"]
    assert started["started"]


def test_restarting_something_else_is_not_flagged_as_a_self_restart(monkeypatch):
    monkeypatch.setattr(h.threading, "Thread", lambda **kw: type("T", (), {"start": lambda s: None})())
    result = h.handle_stack_control({"action": "restart", "service": "llm"})
    assert result["self_restart"] is False


def test_a_long_rebuild_is_pollable_by_job_id(monkeypatch):
    monkeypatch.setattr(h.threading, "Thread", lambda **kw: type("T", (), {"start": lambda s: None})())
    job_id = h.handle_stack_control({"action": "rebuild", "service": "openfist"})["job_id"]
    status = h.handle_stack_control({"action": "job_status", "job_id": job_id})
    assert status["state"] == "running" and status["action"] == "rebuild"


def test_an_unknown_job_id_is_a_404_not_a_pretend_result():
    with pytest.raises(h.HTTPException) as exc:
        h.handle_stack_control({"action": "job_status", "job_id": "nope"})
    assert exc.value.status_code == 404


# --------------------------------------------------------------------------- who may call it
def test_it_is_gated_behind_the_api_key_like_the_other_dangerous_tools():
    assert "stack_control" in h.UNAUTHENTICATED_BLOCKED_TOOLS


def test_the_model_cannot_choose_to_rebuild_the_stack_mid_task():
    """The runner may forward it (the UI and the nightly loop need it); the agent's tool list must
    not contain it, or a planner could decide to recreate the container it is running in."""
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8", errors="replace")
    allowed = [ln for ln in compose.splitlines() if "OPENFIST_ALLOWED_HOST_TOOLS" in ln]
    agent = [ln for ln in compose.splitlines() if "OPENFIST_AGENT_HOST_TOOLS" in ln]
    assert allowed and "stack_control" in allowed[0]
    assert agent and "stack_control" not in agent[0]


def test_the_service_exposes_it_as_an_explicit_endpoint():
    source = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    assert '@app.post("/api/stack/control")' in source
    assert 'runner_execute_tool("stack_control"' in source


def test_the_page_waits_for_a_NEW_build_not_merely_for_a_live_service():
    """11ba, 2026-09-13. This test used to pin `waitForServiceBack`, which asked only whether
    /health answered -- and for a rebuild the OLD container answers it two seconds after the
    click, because `--build` builds first and swaps the container last. So the check this test
    was protecting was the bug: every rebuild reported success from the container it was about
    to replace. What has to be true is that the page waits for the build FINGERPRINT to move."""
    js = (ROOT / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8", errors="replace")
    assert "async function waitForServiceBack(" not in js
    assert "async function waitForNewBuild(" in js
    assert "before.loadedAt !== after.loadedAt" in js
    assert "window.location.reload()" in js


# --------------------------------------------------------------------------- a wedged browser profile
def test_a_wedged_browser_profile_does_not_become_a_permanent_500():
    """2026-09-05: every browser_session_open answered HTTP 500 forever. The log said
    "TargetClosedError: Target page, context or browser has been closed" immediately after
    "<launched> pid=..." — Chromium refuses to share a user-data-dir, and a lock left by a process
    that was killed rather than closed wedges it. Nothing ever tried anything else."""
    source = (ROOT / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8", errors="replace")
    assert "def _clear_stale_profile_locks(" in source
    assert "SingletonLock" in source and "lockfile" in source
    # three attempts, in this order: as-is, locks cleared, sibling profile
    assert source.index("except Exception as first_error") < source.index("cleared = _clear_stale_profile_locks")
    assert source.index("cleared = _clear_stale_profile_locks") < source.index('"-recovery"')


def test_the_recovery_profile_is_announced_rather_than_substituted_silently():
    """The saved logins are not in it. Quietly swapping profiles would look like being logged out."""
    source = (ROOT / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8", errors="replace")
    assert "saved logins are NOT in this one" in source
    assert "falling back to a recovery profile at" in source


# ---------------------------------------------------------------------------
# Whole-stack restart and shutdown from inside the app (REQUIREMENTS 11d, 2026-09-06).
# ---------------------------------------------------------------------------
import pathlib as _pl2

_AGENT_SRC = (_pl2.Path(__file__).resolve().parents[1] / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
_UI_SRC = (_pl2.Path(__file__).resolve().parents[1] / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
_HTML_SRC = (_pl2.Path(__file__).resolve().parents[1] / "openfist-service" / "static" / "index.html").read_text(encoding="utf-8")


def test_whole_stack_actions_exist_and_down_stays_forbidden():
    assert '"restart_all"' in _AGENT_SRC and '"shutdown"' in _AGENT_SRC and '"native_status"' in _AGENT_SRC
    assert '"down"' in _AGENT_SRC.split("STACK_FORBIDDEN = ", 1)[1].split("\n", 1)[0], (
        "shutdown must be `compose stop`, never `down`: down -v is the model volume")


def test_whole_stack_actions_drive_the_supervisor_not_the_processes():
    """Stop-Process on a supervised service is undone a minute later by its own supervisor.
    Stopping the TASK is what 'shut down' means now."""
    block = _AGENT_SRC.split('if action in {"restart_all", "shutdown"}:', 1)[1].split("\n    if action in", 1)[0]
    assert "Stop-ScheduledTask" in block and "Start-ScheduledTask" in block
    assert "Stop-Process" not in block


def test_whole_stack_actions_run_detached_because_they_stop_the_agent_itself():
    block = _AGENT_SRC.split('if action in {"restart_all", "shutdown"}:', 1)[1].split("\n    if action in", 1)[0]
    # Spawned through the quiet chokepoint (11r) -- which turns DETACHED_PROCESS into
    # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP, because Windows ignores CREATE_NO_WINDOW when
    # DETACHED_PROCESS is set. Same "outlives the agent", without a console window flashing.
    assert "quiet_popen" in block and "DETACHED_PROCESS" in block
    assert "subprocess.Popen" not in block, "spawns go through quiet_popen so they never flash a window"
    assert "Start-Sleep" in block, "the answer must leave before the agent goes down"


def test_the_agents_own_task_is_stopped_last_and_started_first():
    """It is the thing doing the stopping, and the thing everything else is reached through."""
    block = _AGENT_SRC.split('if action in {"restart_all", "shutdown"}:', 1)[1].split("\n    if action in", 1)[0]
    assert 'others + ["OpenFist Host Control"]' in block
    assert '["OpenFist Host Control"] + others' in block


def test_shutdown_uses_compose_stop_not_down():
    block = _AGENT_SRC.split('if action in {"restart_all", "shutdown"}:', 1)[1].split("\n    if action in", 1)[0]
    assert "compose {compose} stop" in block
    # Only the compose invocations matter; the user-facing note says "going down" in English.
    import re as _re
    assert not _re.search(r"docker compose[^\n]* down", block), "compose down would remove containers"


def test_the_ui_has_both_buttons_and_shutdown_asks_first():
    assert 'id="stackRestartAllBtn"' in _HTML_SRC and 'id="stackShutdownBtn"' in _HTML_SRC
    assert "'restart_all'" in _UI_SRC
    shutdown = _UI_SRC.split("stackShutdownBtn", 2)[-1][:800]
    assert "window.confirm" in shutdown, "nothing inside the app can undo a shutdown; it must ask"
    assert "Nothing restarts on its own" in shutdown
