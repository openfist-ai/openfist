"""10bf QR1 part 4: the service notes each queue run's cost once (tray note, ledger, provider totals), never in the
day's cloud allowance, and only ever reads the host's queue_status."""
from __future__ import annotations

import asyncio
import re
import sqlite3
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SERVICE = REPO / "openfist-service"
sys.path.insert(0, str(SERVICE))

import cloud_lane  # noqa: E402
import ledger  # noqa: E402
import queue_notes as N  # noqa: E402

NOW = 1797432990.0
GREEN = {"id": "qr-20261215-225532-6b21", "done": True, "green": True, "cost_usd": 5.788, "api_key_source": "ANTHROPIC_API_KEY",
         "mcp": {"openfist": "connected"}, "num_turns": 88, "ended": NOW - 3600, "model": "claude-opus-5-5"}
RED = {"id": "qr-20261216-065630-c50c", "done": True, "green": False, "cost_usd": 15.0, "api_key_source": "ANTHROPIC_API_KEY",
       "ended": NOW - 60, "by": "schedule"}
RUNNING = {"id": "qr-20261216-095630-aaaa", "budget_usd": 15.0, "started": NOW - 30}


def _db(tmp_path):
    return str(tmp_path / "of.db")


def _tray(db):
    return [i for i in ledger.tray_items(db) if i.get("source") == N.SOURCE]


def test_each_ended_run_noted_once(tmp_path):
    db = _db(tmp_path)
    assert N.note_runs(db, [GREEN, RED, RUNNING], NOW) == 2
    assert N.note_runs(db, [GREEN, RED, RUNNING], NOW + 10) == 0          # never twice
    titles = sorted(i["title"] for i in _tray(db))
    assert titles == ["Queue run green, $5.79: the run left no report", "Queue run red, $15.00: the run left no report"]   # QR2
    detail = " ".join(str(i.get("detail")) for i in _tray(db))
    assert "ANTHROPIC_API_KEY" in detail and "88 turns" in detail and "MCP connected" in detail


def test_cost_in_provider_totals_not_the_daily_allowance(tmp_path):
    db = _db(tmp_path)
    N.note_runs(db, [GREEN], NOW)
    assert cloud_lane.spent_today_usd(db) == 0.0                          # his chat's allowance is untouched
    assert cloud_lane.state(db)["anthropic"]["calls"] == 1


def test_old_runs_marked_without_a_note(tmp_path):
    db = _db(tmp_path)
    old = dict(GREEN, ended=NOW - (N.NOTE_DAYS + 1) * 86400)
    assert N.note_runs(db, [old], NOW) == 0
    assert not _tray(db)
    assert N.note_runs(db, [old], NOW) == 0


class Ports:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    async def execute_owner_tool(self, tool, args, timeout_seconds=60):
        self.calls.append(tool)
        if isinstance(self.reply, Exception):
            raise self.reply
        return {"ok": True, "result": self.reply}


def test_tick_reads_queue_status_at_most_every_check(tmp_path):
    db = _db(tmp_path)
    N._STATE["last"] = 0.0
    ports = Ports({"ok": True, "runs": [GREEN]})
    assert asyncio.run(N.tick(db, ports, NOW)) == 1
    assert asyncio.run(N.tick(db, ports, NOW + 60)) == 0
    assert ports.calls == ["queue_status"]
    assert asyncio.run(N.tick(db, ports, NOW + N.CHECK_SECONDS + 1)) == 0
    assert ports.calls == ["queue_status", "queue_status"]


def test_tick_unwraps_every_hop(tmp_path):
    """Live 2026-12-16: the runner and the host each wrap the reply; one level of unwrapping saw no runs."""
    N._STATE["last"] = 0.0

    class Wrapped(Ports):
        async def execute_owner_tool(self, tool, args, timeout_seconds=60):
            self.calls.append(tool)
            return {"ok": True, "result": {"ok": True, "tool": tool, "result": {"ok": True, "runs": [GREEN]}}}

    assert asyncio.run(N.tick(_db(tmp_path), Wrapped(None), NOW)) == 1


def test_tick_survives_the_host_down(tmp_path):
    N._STATE["last"] = 0.0
    assert asyncio.run(N.tick(_db(tmp_path), Ports(RuntimeError("down")), NOW)) == 0


def test_only_ever_reads():
    """Starting a run stays the host's (its schedule and the typed tool): this module only calls queue_status."""
    text = (SERVICE / "queue_notes.py").read_text(encoding="utf-8")
    assert set(re.findall(r'tool="(\w+)"', text)) == {"queue_status"}
    assert "queue_start" not in text and "claude_code_run" not in text


def test_wired_through_runner_owner_lane_and_image():
    assert "queue_notes.tick" in (SERVICE / "scheduler.py").read_text(encoding="utf-8")
    assert re.search(r'OWNER_LANE_HOST_TOOLS \|= \{"queue_status"\}', (REPO / "openfist-runner" / "runner_main.py").read_text(encoding="utf-8"))
    assert '"queue_status"}' in (SERVICE / "openfist_main.py").read_text(encoding="utf-8")
    assert "COPY queue_notes.py /app/queue_notes.py" in (SERVICE / "Dockerfile").read_text(encoding="utf-8")
