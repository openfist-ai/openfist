"""Unloading a capability by stopping its process — the mechanism ACE-Step forced.

ACE-Step 1.5's api_server has no endpoint that frees VRAM (its routes are /release_task,
/query_result, /create_random_sample, /format_input, /v1/models, /v1/audio and /health —
checked against the source before writing code). So for that class of capability, stopping
the process IS the unload.

The danger is obvious and specific: on this machine .venv-image, .venv-music, the stack venv
and pyenv itself all run the same `python.exe`. A generic match would not unload a
capability, it would kill something at random on Alex's desktop. So the mechanism refuses
before it acts, and it verifies after — an unload that did not happen is never reported as
room made.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "openfist-service"))

import openfist_main as m  # noqa: E402


class FakeManifest:
    def __init__(self, match, name="music"):
        self.process_match = match
        self.name = name


def _run(monkeypatch, match, output):
    """Drive _process_unload with a canned host-agent response."""
    monkeypatch.setattr(m, "runner_execute_tool", None, raising=False)
    monkeypatch.setattr(m, "unwrap_runner_tool_payload", lambda _r: output)

    async def fake_tool(*_a, **_k):
        return {"stdout": output}
    monkeypatch.setattr(m, "runner_execute_tool", fake_tool)
    return m._process_unload(FakeManifest(match))


# --------------------------------------------------------------------------- refuse first
@pytest.mark.parametrize("match", ["python", "python.exe", "node", "uv", "cmd", "docker"])
def test_a_generic_match_is_refused_before_anything_is_stopped(match, monkeypatch):
    called = {"ran": False}

    async def must_not_run(*_a, **_k):
        called["ran"] = True
        return {}
    monkeypatch.setattr(m, "runner_execute_tool", must_not_run)
    assert m._process_unload(FakeManifest(match)) is False
    assert not called["ran"], f"{match!r} reached the machine before being refused"


def test_a_short_match_is_refused():
    assert m._process_unload(FakeManifest("ace")) is False


def test_an_empty_match_is_refused():
    assert m._process_unload(FakeManifest("")) is False


def test_matching_too_many_processes_is_refused_by_the_script_itself():
    """A match that hits five processes is not a service, it is a pattern."""
    script = m._process_unload_command("acestep")
    assert f"-gt {m._PROCESS_UNLOAD_MAX_MATCHES}" in script
    assert "refused=too_many" in script


def test_the_refusal_from_the_machine_is_honoured(monkeypatch):
    assert _run(monkeypatch, "acestep", "matched=9\nrefused=too_many") is False


# --------------------------------------------------------------------------- verify after
def test_only_nothing_left_running_counts_as_room_made(monkeypatch):
    assert _run(monkeypatch, "acestep", "matched=1\nremaining=0") is True


def test_a_survivor_means_the_unload_did_not_happen(monkeypatch):
    """The broker must not be told room was made while the model is still resident."""
    assert _run(monkeypatch, "acestep", "matched=2\nremaining=1") is False


def test_no_readback_at_all_is_not_success(monkeypatch):
    assert _run(monkeypatch, "acestep", "") is False


def test_a_host_agent_failure_is_not_success(monkeypatch):
    async def boom(*_a, **_k):
        raise RuntimeError("host agent unreachable")
    monkeypatch.setattr(m, "runner_execute_tool", boom)
    assert m._process_unload(FakeManifest("acestep")) is False


# --------------------------------------------------------------------------- how it matches
def test_the_match_is_against_the_command_line_not_the_executable_name():
    """Four services on this box share one python.exe; the name identifies none of them."""
    script = m._process_unload_command("acestep")
    assert "CommandLine" in script
    assert "-Name" not in script


def test_the_script_never_stops_itself():
    script = m._process_unload_command("acestep")
    assert "$_.ProcessId -ne $PID" in script


def test_a_quote_in_the_match_cannot_break_out_of_the_string():
    script = m._process_unload_command("ace'step")
    assert "ace''step" in script


def test_the_broker_routes_process_style_capabilities_here():
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    unload = source.split("def _broker_unload", 1)[1].split("\ndef ", 1)[0]
    assert 'style == "process"' in unload and "_process_unload(manifest)" in unload


def test_process_unload_needs_no_new_host_privilege():
    """process_kill stays unreleased. This runs through run_script, which the runner already
    releases — a capability unload must not widen what OpenFist can do to his machine."""
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    fn = source.split("def _process_unload(", 1)[1].split("\ndef ", 1)[0]
    assert '"run_script"' in fn
    assert "process_kill" not in fn


# --------------------------------------------------------------------------- can it run at all
def test_a_process_unload_is_refused_when_run_script_is_not_permitted(monkeypatch):
    """Measured live 2026-09-05: 403 Forbidden from the runner, because .env's
    OPENFIST_ALLOWED_HOST_TOOLS pins a 51-tool list without `run_script` — and the .env
    override BEATS the compose default, which lists it, and the runner, which releases it.
    The same four-allow-list trap that made gpu_status read 0 MB free on a card with 10.8 GB."""
    monkeypatch.setenv("OPENFIST_ALLOWED_HOST_TOOLS", "screenshot,window_list,file_read")
    called = {"ran": False}

    async def must_not_run(*_a, **_k):
        called["ran"] = True
        return {}
    monkeypatch.setattr(m, "runner_execute_tool", must_not_run)
    assert m._process_unload(FakeManifest("acestep")) is False
    assert not called["ran"], "it should refuse before spending a call it cannot make"


def test_the_refusal_names_the_setting_and_says_which_layer_wins():
    """An alarm nobody can act on is not an alarm. The reason must name the env var AND
    the fact that .env beats compose, or someone will 'fix' the compose default and wonder
    why nothing changed."""
    import os
    old = os.environ.get("OPENFIST_ALLOWED_HOST_TOOLS")
    os.environ["OPENFIST_ALLOWED_HOST_TOOLS"] = "screenshot,window_list"
    try:
        gate = m.process_unload_requirements(FakeManifest("acestep"))
    finally:
        if old is None:
            os.environ.pop("OPENFIST_ALLOWED_HOST_TOOLS", None)
        else:
            os.environ["OPENFIST_ALLOWED_HOST_TOOLS"] = old
    assert gate["ready"] is False
    assert "OPENFIST_ALLOWED_HOST_TOOLS" in gate["detail"]
    assert "run_script" in gate["detail"]
    assert "overrides the compose default" in gate["detail"]


def test_it_proceeds_when_the_tool_is_permitted(monkeypatch):
    monkeypatch.setenv("OPENFIST_ALLOWED_HOST_TOOLS", "screenshot,run_script")
    assert m.process_unload_requirements(FakeManifest("acestep"))["ready"] is True


def test_no_allow_list_at_all_is_not_a_block(monkeypatch):
    """An unset list means nothing is restricted, not that everything is."""
    monkeypatch.delenv("OPENFIST_ALLOWED_HOST_TOOLS", raising=False)
    assert m.process_unload_requirements(FakeManifest("acestep"))["ready"] is True


def test_the_gap_is_reported_where_capabilities_are_listed():
    """Not only in a log line nobody greps."""
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert '"unload_readiness"' in source
