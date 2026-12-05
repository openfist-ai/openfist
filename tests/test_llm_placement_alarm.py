"""The LLM silently falling to the CPU must be loud, not merely detectable.

History: on 2026-09-05 the reasoning model ran on the CPU at 19 tok/s instead of 288 — a
15x slowdown on the hot path of every agent step — and every health check passed the entire
time, because a CPU-served model is a perfectly healthy model. It recurred the same day when
a `docker compose up -d --force-recreate llm` was run WITHOUT docker-compose.wsl2-gpu.yml.

The detector was never missing. `get_ollama_runtime_snapshot()` has computed `gpu_active`
from `size_vram` all along and /health has published it. It read `false` and nobody looked.
These tests are about the reading, not the detecting.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "openfist-service"))

import openfist_main as m  # noqa: E402


def _reset():
    m.LLM_PLACEMENT.update({"on_gpu": None, "checked_at": 0.0, "models": [], "warned": False})


def test_a_loaded_model_holding_no_vram_is_reported_as_cpu():
    _reset()
    m._note_llm_placement(on_gpu=False, models=["gemma4:latest"])
    report = m.llm_placement_report()
    assert report["on_gpu"] is False
    assert report["state"] == "cpu"


def test_the_cpu_report_names_the_command_that_fixes_it():
    """A warning that says 'it is slow' and stops is a complaint, not an alarm."""
    _reset()
    m._note_llm_placement(on_gpu=False, models=["gemma4:latest"])
    detail = m.llm_placement_report()["detail"]
    assert "docker-compose.wsl2-gpu.yml" in detail
    assert "15x" in detail


def test_nothing_loaded_is_not_reported_as_a_cpu_fallback():
    """"I could not check" and "it is on the CPU" are different claims."""
    _reset()
    m._note_llm_placement(on_gpu=None, models=[])
    report = m.llm_placement_report()
    assert report["on_gpu"] is None
    assert report["state"] == "no model loaded"


def test_a_model_on_the_gpu_reports_clean():
    _reset()
    m._note_llm_placement(on_gpu=True, models=["gemma4:latest"])
    assert m.llm_placement_report()["state"] == "gpu"


def test_the_warning_fires_on_the_transition_not_every_poll(caplog):
    """/health reconciles on every call; a per-poll warning is log spam nobody reads either."""
    _reset()
    import logging
    with caplog.at_level(logging.WARNING):
        for _ in range(5):
            m._note_llm_placement(on_gpu=False, models=["gemma4:latest"])
    fired = [r for r in caplog.records if "LLM PLACEMENT" in r.getMessage()]
    assert len(fired) == 1, f"warned {len(fired)} times, expected once per transition"


def test_falling_back_to_cpu_after_being_on_the_gpu_warns_again(caplog):
    """The case that matters most: it was fine, and just broke.

    The first version of the guard read `previous is not True`, which suppressed exactly
    this transition — it would have warned about a cold start on CPU and stayed silent when
    a working GPU setup fell over.
    """
    _reset()
    import logging
    m._note_llm_placement(on_gpu=True, models=["gemma4:latest"])
    with caplog.at_level(logging.WARNING):
        m._note_llm_placement(on_gpu=False, models=["gemma4:latest"])
    assert any("LLM PLACEMENT" in r.getMessage() for r in caplog.records)


def test_a_cpu_served_model_is_not_counted_as_resident_on_the_card():
    """It holds no VRAM, so it is not the broker's business — and counting it would make the
    broker refuse an image it actually has room for."""
    source = (Path(__file__).resolve().parents[1] / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    reconcile = source.split("async def reconcile_broker_residency", 1)[1].split("\nasync def ", 1)[0]
    assert 'VRAM_BROKER.observe("llm", vram_mb > 0' in reconcile


def test_placement_is_published_where_health_is_already_read():
    source = (Path(__file__).resolve().parents[1] / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert source.count("llm_placement_report()") >= 2, (
        "placement must appear in BOTH /health and /api/capabilities; a signal in a place "
        "nobody opens is how the last one hid for weeks")
