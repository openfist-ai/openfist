"""The reasoning model asks the VRAM broker for room, and runs survive a restart (§11ab).

2026-09-09, from the logs: after one picture, SDXL stayed resident (11.5 GB reserved), ACE-Step
held its share and the desktop the rest. Ollama then loaded gemma4 with 355 MiB free — on the
CPU. The verifier's call ran 4 x 120 s into a timeout, the run said "All model candidates
failed for /api/chat", and a one-second picture took nine minutes. The broker's own plan said
"fits after evicting image, music" the whole time; the LLM path never asked it.

The same day: run ids started from 0 in every process, so each restart overwrote the previous
run's row and emptied the in-memory history a phone re-attaches through.
"""
from __future__ import annotations

import ast
import asyncio
import json
import os
import sqlite3
import sqlite_conn
import sys
import tempfile
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parents[1]
SERVICE = REPO / "openfist-service" / "openfist_main.py"
SOURCE = SERVICE.read_text(encoding="utf-8")
sys.path.insert(0, str(REPO / "openfist-service"))

import openfist_main as m  # noqa: E402


# ---------------------------------------------------------------- structural: the one door
def _async_functions_posting_to(path_fragment: str):
    tree = ast.parse(SOURCE)
    hits = []
    # Module-level coroutines only: an inner `do_request` belongs to the function around it.
    for node in tree.body:
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        posts = [
            call for call in ast.walk(node)
            if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "post"
            and any(path_fragment in (getattr(v, "value", "") or "")
                    for arg in call.args if isinstance(arg, ast.JoinedStr) for v in arg.values
                    if isinstance(v, ast.Constant))
        ]
        if posts:
            hits.append(node)
    return hits


def _awaits(node, name: str) -> bool:
    return any(
        isinstance(n, ast.Await) and isinstance(n.value, ast.Call)
        and getattr(n.value.func, "id", "") == name
        for n in ast.walk(node)
    )


@pytest.mark.parametrize("path", ["/api/chat", "/api/generate"])
def test_every_inference_call_asks_for_room_first(path):
    """A future call site that posts to Ollama without asking the broker fails the build."""
    funcs = _async_functions_posting_to(path)
    assert funcs, f"no async function posts to {path}"
    for func in funcs:
        assert _awaits(func, "ensure_llm_room"), (
            f"{func.name} posts to {path} without `await ensure_llm_room(...)` — the reasoning "
            f"model would load wherever Ollama can put it, which on a full card is the CPU")


# ---------------------------------------------------------------- behaviour
class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _FakeClient:
    def __init__(self, models):
        self.models = models
        self.calls = 0

    async def get(self, url, timeout=None):
        self.calls += 1
        assert url.endswith("/api/ps")
        return _FakeResponse({"models": self.models})


def _reset_room():
    m.LLM_ROOM.update({"confirmed_at": 0.0, "model": "", "last_repair_at": 0.0, "last": {}})


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def wired(monkeypatch):
    """A fake Ollama, a fake broker door, a fake GPU reading, a recording unload."""
    _reset_room()
    state = {"models": [], "acquire": [], "unloads": [], "gpu": {"available": True, "mb": 400, "total_mb": 24576}}
    client = _FakeClient(state["models"])

    async def fake_client():
        client.models = state["models"]
        return client

    async def fake_acquire(name):
        state["acquire"].append(name)
        return {"admitted": True, "evicted": ["image", "music"], "reason": "fits after evicting image, music"}

    async def fake_reconcile(max_age=0.0):
        return None

    async def fake_gpu(force=False):
        return dict(state["gpu"])

    def fake_unload(base, sync_client):
        state["unloads"].append(base)
        return True

    monkeypatch.setattr(m, "get_shared_http_client", fake_client)
    monkeypatch.setattr(m, "broker_acquire", fake_acquire)
    monkeypatch.setattr(m, "reconcile_broker_residency", fake_reconcile)
    monkeypatch.setattr(m, "read_gpu_free_mb", fake_gpu)
    monkeypatch.setattr(m, "_ollama_unload", fake_unload)
    state["client"] = client
    return state


def test_a_model_on_the_card_needs_nothing(wired):
    wired["models"] = [{"model": "gemma4:latest", "size_vram": 10_586_274_688}]
    out = _run(m.ensure_llm_room("gemma4"))
    assert out["resident"] is True and out["on_gpu"] is True
    assert wired["acquire"] == [], "asked the broker for room the model already has"
    assert wired["unloads"] == []


def test_a_confirmed_model_is_not_probed_again_within_the_ttl(wired):
    wired["models"] = [{"model": "gemma4:latest", "size_vram": 10_586_274_688}]
    _run(m.ensure_llm_room("gemma4"))
    probes = wired["client"].calls
    out = _run(m.ensure_llm_room("gemma4"))
    assert out.get("cached") is True
    assert wired["client"].calls == probes, "an agent run's burst of calls must cost one probe, not one each"


def test_a_model_that_is_not_loaded_asks_the_broker(wired):
    wired["models"] = []
    out = _run(m.ensure_llm_room("gemma4"))
    assert wired["acquire"] == ["llm"]
    assert out["admission"]["evicted"] == ["image", "music"]
    assert m.LLM_ROOM["confirmed_at"] == 0.0, "an eviction must not leave a stale confirmation"


def test_a_model_on_the_cpu_with_a_card_present_is_unloaded_and_readmitted(wired):
    """size_vram == 0 on a loaded model is the 15x slowdown; with free VRAM available it is repairable."""
    wired["models"] = [{"model": "gemma4:latest", "size_vram": 0}]
    out = _run(m.ensure_llm_room("gemma4"))
    assert out["on_gpu"] is False
    assert out["unloaded_from_cpu"] is True
    assert wired["unloads"], "the CPU copy was never unloaded, so the reload could not land on the card"
    assert wired["acquire"] == ["llm"]


def test_the_cpu_repair_is_not_retried_on_every_call(wired):
    """A card that genuinely cannot fit the model must not pay an unload/reload per call."""
    wired["models"] = [{"model": "gemma4:latest", "size_vram": 0}]
    _run(m.ensure_llm_room("gemma4"))
    out = _run(m.ensure_llm_room("gemma4"))
    assert len(wired["unloads"]) == 1
    assert "recently attempted" in str(out.get("repair"))


def test_no_gpu_reported_is_not_treated_as_a_residency_problem(wired):
    """Missing passthrough: evicting the image daemon would free nothing the LLM can use."""
    wired["models"] = [{"model": "gemma4:latest", "size_vram": 0}]
    wired["gpu"] = {"available": False, "mb": 0}
    out = _run(m.ensure_llm_room("gemma4"))
    assert wired["unloads"] == [] and wired["acquire"] == []
    assert "no GPU" in out["repair"]


def test_only_the_named_model_counts(wired):
    """qwen3 on the card and gemma4 on the CPU are both 'loaded'; only the second is the problem."""
    wired["models"] = [{"model": "qwen3:4b", "size_vram": 2_000_000_000},
                       {"model": "gemma4:latest", "size_vram": 0}]
    out = _run(m.ensure_llm_room("gemma4"))
    assert out["on_gpu"] is False and wired["unloads"]


def test_a_failed_probe_never_blocks_the_call(monkeypatch):
    _reset_room()

    async def broken():
        raise httpx.ConnectError("llm is down")

    monkeypatch.setattr(m, "get_shared_http_client", broken)
    out = _run(m.ensure_llm_room("gemma4"))
    assert out["resident"] is False and "probe_error" in out


def test_a_refused_admission_still_lets_the_call_go_ahead(wired, caplog, monkeypatch):
    """A slow answer beats no answer — but it must be said out loud, not swallowed."""
    async def refuse(name):
        return {"admitted": False, "evicted": [], "reason": "short by 4000 MB"}

    wired["models"] = []
    import logging
    caplog.set_level(logging.WARNING, logger="openfist")
    monkeypatch.setattr(m, "broker_acquire", refuse)
    out = _run(m.ensure_llm_room("gemma4"))
    assert out["admission"]["admitted"] is False
    assert any("no room for gemma4" in rec.getMessage() for rec in caplog.records)


def test_evicting_the_llm_for_another_capability_forgets_the_confirmation(monkeypatch):
    """After image evicts the LLM, the next LLM call must look at the card, not trust a 5 s-old yes."""
    m.LLM_ROOM.update({"confirmed_at": 10**12, "model": "gemma4"})

    class _Plan:
        admitted = True
        already_resident = False
        evict = ["llm"]
        free_mb_before = 1
        required_mb = 1
        shortfall_mb = 0
        reason = "fits after evicting llm"

    async def fake_gpu(force=False):
        return {"available": True, "mb": 1}

    monkeypatch.setattr(m, "read_gpu_free_mb", fake_gpu)
    monkeypatch.setattr(m.VRAM_BROKER, "acquire", lambda name, owner_now=False: _Plan())
    _run(m.broker_acquire("image"))
    assert m.LLM_ROOM["confirmed_at"] == 0.0


# ---------------------------------------------------------------- the words
def test_a_timeout_is_not_described_as_unreachable():
    """'could not be reached' sent the reader to the network; the model was on the CPU."""
    text = m.describe_upstream_error("the model service", httpx.ReadTimeout("timed out"))
    assert "did not answer in time" in text
    assert "could not be reached" not in text


def test_the_cpu_placement_report_says_the_card_was_full_when_a_card_exists():
    m.LLM_PLACEMENT.update({"on_gpu": False, "models": ["gemma4:latest"]})
    saved = dict(m._GPU_FREE_CACHE)
    try:
        m._GPU_FREE_CACHE.update({"available": True, "mb": 355, "total_mb": 24576})
        detail = m.llm_placement_report()["detail"]
        assert "355 MB" in detail and "broker" in detail
        m._GPU_FREE_CACHE.update({"available": False, "mb": 0})
        assert "docker-compose.wsl2-gpu.yml" in m.llm_placement_report()["detail"]
    finally:
        m._GPU_FREE_CACHE.clear()
        m._GPU_FREE_CACHE.update(saved)
        m.LLM_PLACEMENT.update({"on_gpu": None, "models": []})


# ---------------------------------------------------------------- runs survive a restart
@pytest.fixture
def temp_db(monkeypatch):
    tmp = tempfile.TemporaryDirectory()
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(Path(tmp.name) / "t.db"))
    m.ensure_memory_db()
    with m.AGENT_ACTIVITY_LOCK:
        m.AGENT_RUN_HISTORY.clear()
    with m.AGENT_STATE_LOCK:
        m.AGENT_RUN_SEQUENCE = 0
    yield Path(tmp.name)
    with m.AGENT_ACTIVITY_LOCK:
        m.AGENT_RUN_HISTORY.clear()
    with m.AGENT_STATE_LOCK:
        m.AGENT_RUN_SEQUENCE = 0
    tmp.cleanup()


def test_run_ids_continue_from_the_database_after_a_restart(temp_db):
    m.save_agent_run_state(run_id=7, goal="older run", status="completed", payload={"run_id": 7})
    m.hydrate_agent_runs_from_db()
    assert m.begin_agent_run() == 8, "a restart must never hand out a run id that overwrites a stored run"
    m.finish_agent_run(8)


def test_finished_runs_come_back_after_a_restart(temp_db):
    m.finalize_agent_activity(run_id=3, goal="make a picture", status="running", cancelled=False,
                              max_steps=12, trace=[{"action": "respond"}],
                              final_response="Generated the picture.", error=None)
    with m.AGENT_ACTIVITY_LOCK:
        m.AGENT_RUN_HISTORY.clear()          # the process died
    with m.AGENT_STATE_LOCK:
        m.AGENT_RUN_SEQUENCE = 0
    result = m.hydrate_agent_runs_from_db()
    assert result["history"] == 1 and result["sequence"] == 3
    runs = m.get_agents_snapshot(limit=5)["agents"][0]["recent_runs"]
    assert runs and runs[0]["run_id"] == 3 and runs[0]["final_response"] == "Generated the picture."
    assert m.get_agents_snapshot()["agents"][0]["last_run_id"] == 3


def test_history_keeps_only_the_newest_runs(temp_db):
    for i in range(1, m.AGENT_RUN_HISTORY_LIMIT + 6):
        m.persist_agent_run_history({"run_id": i, "goal": f"g{i}", "status": "completed",
                                     "finished_at": m.utc_now_iso()})
    with sqlite_conn.connect(m.get_memory_db_path()) as conn:
        count = conn.execute("SELECT COUNT(*) FROM agent_run_history").fetchone()[0]
        oldest = conn.execute("SELECT MIN(run_id) FROM agent_run_history").fetchone()[0]
    assert count == m.AGENT_RUN_HISTORY_LIMIT and oldest == 6


def test_startup_hydrates_before_the_first_run():
    tree = ast.parse(SOURCE)
    startup = next(n for n in ast.walk(tree)
                   if isinstance(n, ast.AsyncFunctionDef) and n.name == "on_startup")
    names = [getattr(getattr(s, "value", None), "func", None) for s in startup.body]
    called = [getattr(f, "id", "") for f in names if f is not None]
    assert "hydrate_agent_runs_from_db" in called


# ---------------------------------------------------------------- the wire and the page
def test_the_stream_sends_a_heartbeat_while_the_model_thinks():
    tree = ast.parse(SOURCE)
    func = next(n for n in ast.walk(tree)
                if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_agent_stream")
    yields = [n.value for n in ast.walk(func) if isinstance(n, ast.Yield)]
    assert any(isinstance(y, ast.Constant) and str(y.value).startswith(":") for y in yields), (
        "no SSE comment heartbeat: a long model call sends nothing, and that silence is when a "
        "phone drops the connection")


UI = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")


def test_the_page_treats_a_stream_that_ends_without_final_as_a_drop():
    assert "sawTerminalEvent" in UI
    assert "connection closed before the run finished" in UI


def test_the_page_surfaces_a_run_it_never_saw_finish():
    assert "surfaceUnshownRun" in UI
    assert "if (list.length) surfaceUnshownRun(list[0]);" in UI


def test_one_send_creates_one_conversation():
    """Saves are serialized so the first creates the conversation and the rest join it."""
    assert "_saveMessageChain" in UI
    assert "function _saveMessageToServerNow" in UI


def test_the_page_stops_waiting_for_a_run_the_server_does_not_have():
    assert "idleSince" in UI and "20000" in UI
