"""Minimizing the client must not fail the run — it reattaches to the session in progress (§11ac).

2026-09-09, [stated] "when I minimize the client, the client just fails… the client should reattach
to the session in progress." Two root causes, proven from a real disconnect:

1. The run was an asyncio task held ONLY by a local var in the streaming generator. A phone that
   backgrounds the tab makes the browser drop the connection; Starlette cancels the generator, that
   reference drops, and asyncio only weakly references tasks — so the in-flight run could be
   garbage-collected and cancelled, leaving nothing to reattach to. A disconnect probe left run 45
   stuck at status "running", never finalized into history.
2. The client's reattach only looked at FINISHED runs, so a run still executing when the phone came
   back was never picked up — it just showed an error.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SERVICE_SRC = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
UI = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as m  # noqa: E402


# ---------------------------------------------------------------- server: the run is pinned
def test_the_run_task_is_pinned_in_a_strong_reference():
    """A strong module-level set outlives the request, so a disconnect cannot GC the run."""
    assert isinstance(m._INFLIGHT_RUN_TASKS, set)
    assert hasattr(m, "_pin_run_task")


def test_the_stream_endpoint_pins_the_run_task():
    tree = ast.parse(SERVICE_SRC)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_agent_stream")
    # create_task(...) is assigned to run_task, and _pin_run_task(run_task) is called on it.
    calls = [c for c in ast.walk(fn) if isinstance(c, ast.Call) and getattr(c.func, "id", "") == "_pin_run_task"]
    assert calls, "run_agent_stream does not pin the run task — a disconnect can abandon the run"


def test_the_run_task_starts_before_the_generator_body():
    """Pinned before the first yielded event, so a disconnect during startup cannot orphan it."""
    tree = ast.parse(SERVICE_SRC)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_agent_stream")
    # The create_task assignment must be a direct statement of run_agent_stream, not nested in the
    # inner generator function.
    top_level_assigns = [s for s in fn.body if isinstance(s, ast.Assign)]
    made_here = any(
        isinstance(s.value, ast.Call) and getattr(s.value.func, "attr", "") == "create_task"
        for s in top_level_assigns
    )
    assert made_here, "the run task is created inside the generator, so it dies with the request"


def test_done_callback_unpins_the_task():
    """The set must not grow forever; a finished run drops out of it."""
    fn_src = SERVICE_SRC[SERVICE_SRC.index("def _pin_run_task"):]
    assert "add_done_callback" in fn_src[:400]
    assert "_INFLIGHT_RUN_TASKS.discard" in fn_src[:400]


# ---------------------------------------------------------------- client: reattach through a live run
def test_reattach_waits_through_a_still_running_matching_run():
    """The whole point: a run still executing when the phone returns is waited out, not abandoned."""
    block = UI[UI.index("async function reattachToRun"):UI.index("async function runAgent")]
    assert "'running'" in block and "'stopping'" in block
    assert "sawActive" in block, "reattach has no notion of an active run to wait through"
    # It must NOT immediately fall into the idle-giveup branch while a run is active.
    assert "still working on the server" in block


def test_reattach_still_returns_a_finished_run():
    block = UI[UI.index("async function reattachToRun"):UI.index("async function runAgent")]
    assert "recent_runs" in block and "noteRunShown(match.run_id)" in block


def test_foreground_aborts_the_frozen_stream():
    assert "abortActiveStream" in UI
    assert "visibilitychange" in UI
    assert "AbortController" in UI
    # pageshow covers iOS bfcache restores that skip visibilitychange.
    assert "pageshow" in UI


def test_a_server_error_is_not_treated_as_a_dropped_connection():
    """A real agent failure must show, not silently trigger a reattach."""
    assert "_openfistServerError" in UI
    drop = UI[UI.index("function isStreamDropError"):UI.index("async function reattachToRun")]
    assert "_openfistServerError) return false" in drop


def test_an_abort_error_counts_as_a_drop():
    drop = UI[UI.index("function isStreamDropError"):UI.index("async function reattachToRun")]
    assert "AbortError" in drop or "abort" in drop
