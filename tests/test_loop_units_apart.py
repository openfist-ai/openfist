"""10be NA1: each unit of a long-lived loop's work runs in a context of its own.

Found live 2026-12-14 and 12-15 (the service's `self_improve_nights` rows 10-13): both nights and both Python steps
failed to start with "refused: this script would touch 'scripts/pyruntime.py', a path named by something OpenFist read
(a page, a file, a README, a log), not by you." The ticker (`scheduler.run_forever`) is ONE asyncio task; the
service's chokepoint (`runner_execute_tool`) keeps a run's fields in a context variable (the injection boundary's
untrusted corpus, owner_request, run_id), and nothing opened a scope per unit of the ticker's work. On 12-13
`self_loop.collect` read the Python step's log back ("`python scripts/pyruntime.py rollback` goes back") into the
ticker's one context, so every later night's own command (`python -B scripts/pyruntime.py run ...`) was judged
against it and refused, silently: no tray note, two nights lost.

Done means: `run_marker.apart` is the one door for a unit (a copy of the loop's context, so the unattended marker
holds inside; its changes end with the unit); every long-lived loop the service starts awaits its work through it,
and so does every schedule's and trigger's action (the scans below catch a bypass); the live sequence (a log read in
one tick, the night's command in the next) is not refused, while the same two calls in one context still are (the
control); and a night, a Python step or a ship gate that cannot start opens a tray note.
"""
from __future__ import annotations

import ast
import asyncio
import contextvars
import io
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SERVICE = REPO / "openfist-service"
if str(SERVICE) not in sys.path:
    sys.path.insert(0, str(SERVICE))

import injection_boundary  # noqa: E402
import run_marker  # noqa: E402
import scheduler as sc  # noqa: E402
import self_loop  # noqa: E402
import sqlite_conn  # noqa: E402 -- its `with` block closes the connection

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("openfist-service/*.py",)

# the words the 12-13 Python step's log ended with, as the ticker read them back
LOG_TEXT = ("[2026-12-13T10:45:51Z] Python 3.13.15 -> 3.13.18: the suite was green on it; "
            "`python scripts/pyruntime.py rollback` goes back")


# --------------------------------------------------------------------------------------------- the door itself
def test_a_units_context_ends_with_it_and_the_marker_holds_inside():
    var: contextvars.ContextVar = contextvars.ContextVar("na1_probe", default="clean")

    async def unit():
        var.set("dirty")
        return run_marker.kind({}), var.get()

    async def go():
        with run_marker.marked("schedule"):
            inside = await run_marker.apart(unit())
            return inside, var.get()

    (kind, seen_inside), after = asyncio.run(go())
    assert kind == "schedule" and seen_inside == "dirty"
    assert after == "clean"


def test_a_unit_returns_and_raises_what_its_work_does():
    async def boom():
        raise RuntimeError("host down")

    async def seven():
        return 7

    async def go():
        assert await run_marker.apart(seven()) == 7
        with pytest.raises(RuntimeError, match="host down"):
            await run_marker.apart(boom())
    asyncio.run(go())


def test_a_unit_is_cancelled_with_its_loop():
    started, cancelled = asyncio.Event(), []

    async def forever():
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    async def go():
        outer = asyncio.ensure_future(run_marker.apart(forever()))
        await started.wait()
        outer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await outer
    asyncio.run(go())
    assert cancelled == [True]


# ------------------------------------------------------------------------------------------ the live incident
class _Chokepoint:
    """The service's chokepoint as it keeps a run's fields: a context variable read with a copy and set back
    (`get_observability_context` / `set_observability_context_fields`), the injection boundary asked before a host
    call and every read remembered after it, as `runner_execute_tool` does."""

    def __init__(self):
        self.var: contextvars.ContextVar = contextvars.ContextVar("na1_obs", default={})
        self.calls = []
        self.db_path = ""

    async def execute_tool(self, tool, args=None, timeout_seconds=60):
        ctx = dict(self.var.get())
        refusal = injection_boundary.check(tool, args, ctx.get("untrusted"), ctx.get("owner_request"), ctx.get("owner_scope"))
        self.calls.append((tool, refusal))
        if refusal:
            return injection_boundary.refusal_reply(tool, args, refusal)
        reply = {"ok": True, "content": LOG_TEXT} if tool == "file_fetch" else {"ok": True, "detached": True, "pid": 1, "log": "x.log"}
        if tool in injection_boundary.READ_TOOLS:
            ctx["untrusted"] = injection_boundary.remember(ctx.get("untrusted"), tool, reply)
            self.var.set(ctx)
        return reply


async def _read_the_log(ports):
    """What `self_loop.collect` did on 12-13: the finished step's log, read back through the chokepoint."""
    return await ports.execute_tool(tool="file_fetch", args={"path": "evaluation/detached/job.log"})


async def _start_the_night(ports):
    """What `self_loop.launch` does: the night's own command, through the chokepoint."""
    return await ports.execute_tool(tool="job_start", args={"script": self_loop.loop_command("night"), "language": "auto"})


def test_the_nights_command_names_the_door_the_log_named():
    """The incident's premise, held: the night's command and the step's log name the same path."""
    assert "scripts/pyruntime.py" in self_loop.loop_command("night")
    assert "scripts/pyruntime.py" in self_loop.loop_command("python")


def test_control_in_one_context_the_read_log_refuses_the_nights_command():
    ports = _Chokepoint()

    async def go():
        await _read_the_log(ports)
        return await _start_the_night(ports)
    out = asyncio.run(go())
    assert out.get("ok") is False and "named by something OpenFist read" in str(out)


def _quiet_ticker(monkeypatch, ports, units, stop):
    """The ticker with only `self_loop.tick` live: each tick runs the next unit, the last one stops the loop."""
    monkeypatch.setattr(sc, "paused", lambda db: "")
    monkeypatch.setattr(sc.night_presence, "waiting", lambda *a, **k: [])
    monkeypatch.setattr(sc, "due", lambda *a, **k: [])
    monkeypatch.setattr(sc.triggers, "list_triggers", lambda *a, **k: [])
    monkeypatch.setattr(sc.reliability, "running_run", lambda *a, **k: None)
    monkeypatch.setattr(sc.self_loop, "enabled", lambda: False)
    monkeypatch.setattr(sc.self_loop, "active", lambda db: True)
    monkeypatch.setattr(sc.semantic_index, "available", lambda: False)
    monkeypatch.setattr(sc.activity, "enabled", lambda db: False)

    async def no_queue_notes(*a, **k):   # 10bf QR1 part 4: the ticker's queue_status read, quiet here
        return 0
    monkeypatch.setattr(sc.queue_notes, "tick", no_queue_notes)
    results = []

    async def tick(db, p, now=None):
        unit = units[len(results)]
        results.append(await unit(p))
        if len(results) == len(units):
            stop.set()
        return results[-1]
    monkeypatch.setattr(sc.self_loop, "tick", tick)
    return results


def test_a_log_read_in_one_tick_never_refuses_the_next_nights_command(tmp_path, monkeypatch):
    ports = _Chokepoint()

    async def go():
        stop = asyncio.Event()
        results = _quiet_ticker(monkeypatch, ports, [_read_the_log, _start_the_night], stop)
        await asyncio.wait_for(sc.run_forever(str(tmp_path / "m.db"), {}, lambda: ports, stop, tick_seconds=0), 10)
        return results
    results = asyncio.run(go())
    assert [c[0] for c in ports.calls] == ["file_fetch", "job_start"]
    assert ports.calls[1][1] == "" and results[1].get("ok") is True and results[1].get("detached")


def test_a_schedules_action_reads_apart_from_the_next_action(tmp_path, monkeypatch):
    """Two due schedules in one tick: the first one's read is not the second one's corpus."""
    ports = _Chokepoint()
    db = tmp_path / "m.db"
    sc.add_schedule(db, "job.discover", "daily", 2, 0, "UTC")   # any two registered actions; the fakes below run
    sc.add_schedule(db, "brief.daily", "daily", 2, 0, "UTC")
    order = []

    async def read_it(p):
        order.append("read")
        await _read_the_log(p)
        return {"ok": True, "summary": "read"}

    async def start_it(p):
        order.append("start")
        out = await _start_the_night(p)
        return {"ok": bool(out.get("ok")), "summary": str(out.get("error") or "started")}

    from datetime import datetime, timedelta, timezone
    later = datetime.now(timezone.utc) + timedelta(days=2)
    out = asyncio.run(sc.run_due(db, {"job.discover": read_it, "brief.daily": start_it}, ports, later))
    assert order == ["read", "start"]
    started = [r for r in out if r["action"] == "brief.daily"][0]
    assert started["ok"] is True, started


# ----------------------------------------------------------------------------------- the night that cannot start
def test_a_night_that_cannot_start_opens_a_tray_note(tmp_path):
    db = str(tmp_path / "m.db")
    ports = _Chokepoint()

    async def go(mode):
        await _read_the_log(ports)              # the refused case, in one context: the launch fails as it did live
        row = self_loop.arm(db, mode=mode)
        return await self_loop.launch(db, ports, row)
    out = asyncio.run(go("night"))
    assert out["state"] == "failed" and "named by something OpenFist read" in out["summary"]
    with sqlite_conn.connect(db) as conn:
        rows = conn.execute("SELECT kind, title, detail, source FROM tray WHERE state='open'").fetchall()
    assert rows and rows[-1][0] == "check_failed" and rows[-1][1] == "The self-improvement night could not start"
    assert "could not start: refused" in rows[-1][2] and rows[-1][3] == "self"


def test_only_unattended_modes_get_the_note():
    assert set(self_loop._START_FAILED) == {"night", "python", "ship"}   # an asked run answers in his chat


# ---------------------------------------------------------------------------------------- the scans (bypasses)
_WAITS = ("asyncio.wait_for", "asyncio.sleep", "asyncio.to_thread")


def _is_apart(call: ast.AST) -> bool:
    return isinstance(call, ast.Call) and ((isinstance(call.func, ast.Attribute) and call.func.attr == "apart")
                                           or (isinstance(call.func, ast.Name) and call.func.id == "apart"))


def _awaits(node: ast.AST):
    """Awaits in a loop's own body (not in functions defined inside it)."""
    stack = list(ast.iter_child_nodes(node))
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(n, ast.Await):
            yield n
        stack.extend(ast.iter_child_nodes(n))


def _loops():
    """Every long-lived loop in the service: a `while not <stop>.is_set()` anywhere, and any loop in a run_forever."""
    for path in sorted(SERVICE.glob("*.py")):
        src = io.open(path, encoding="utf-8").read()
        tree = ast.parse(src)
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.AsyncFunctionDef):
                continue
            for node in ast.walk(fn):
                if not isinstance(node, ast.While):
                    continue
                test = ast.get_source_segment(src, node.test) or ""
                if fn.name in ("run_forever", "_run_forever") or test.replace(" ", "").endswith(".is_set()"):
                    yield path.name, fn.name, node, src


def test_every_long_lived_loop_awaits_its_work_apart():
    found, bad = set(), []
    for name, fn, loop, src in _loops():
        found.add(name)
        for aw in _awaits(loop):
            call = aw.value
            text = ast.get_source_segment(src, call) or ""
            if _is_apart(call):
                continue
            if text.startswith(_WAITS) and (not text.startswith("asyncio.wait_for") or ".wait()" in text or "sleep(" in text):
                continue
            bad.append(f"{name}:{aw.lineno} in {fn}: await {text[:90]}")
    assert {"scheduler.py", "gpu_courtesy.py", "channel.py", "community_discord.py", "task_engine.py"} <= found, found
    assert not bad, "a long-lived loop awaits work outside run_marker.apart (10be NA1):\n" + "\n".join(bad)


def test_every_schedules_and_triggers_action_runs_apart():
    bad = []
    for path in sorted(SERVICE.glob("*.py")):
        src = io.open(path, encoding="utf-8").read()
        for aw in (n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Await)):
            if _is_apart(aw.value):
                continue
            for c in ast.walk(aw.value):
                if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id == "action":
                    bad.append(f"{path.name}:{aw.lineno}: await {(ast.get_source_segment(src, aw.value) or '')[:90]}")
    assert not bad, "an action awaited outside run_marker.apart (10be NA1):\n" + "\n".join(bad)
