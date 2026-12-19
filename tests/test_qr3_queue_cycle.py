"""10bf QR3 (REQUIREMENTS 11gd, PLAN 10bf): the queue stays within the owner's monthly API credit.

The owner, 2026-12-19, shown his credit ($200 a month, renewed on the 25th): "Stay within $200". Done means: the
queue's cap counts the credit's cycle (OPENFIST_QUEUE_CYCLE_DAY), not the calendar month; the service's own cloud
spend counts in the same cycle; a start without an explicit budget is paced (by day N it may bring the spend to
cap x N / days, a missed day's share carries forward, its budget is what fits) and never blocks a cycle's first run;
a run open at the boundary belongs to the cycle it started in; the service sends its spend on the read it already
makes, and a host before QR3 is asked again without it. All on fakes.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

pytest.importorskip("pydantic")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import queue_runs as Q  # noqa: E402
from test_qr1_queue_runs import Fake  # noqa: E402


def ts(*a) -> float:
    return datetime(*a).timestamp()


@pytest.fixture
def fake(tmp_path):
    f = Fake(tmp_path, now=ts(2026, 12, 26, 12, 0))
    f.settings.update(OPENFIST_QUEUE_CYCLE_DAY="25", OPENFIST_QUEUE_MONTHLY_BUDGET_USD="195")
    return f


def run(rid: str, started: float, cost=None, budget: float = 15.0) -> None:
    Q._append({"id": rid, "started": started, "budget_usd": budget})
    if cost is not None:
        Q._append({"id": rid, "ended": started + 3600, "cost_usd": cost})


def test_the_cycle_runs_from_the_credit_day_to_the_next(fake):
    assert Q.cycle(ts(2026, 12, 26, 12)) == (ts(2026, 12, 25), ts(2027, 1, 25))
    assert Q.cycle(ts(2027, 1, 24, 23, 59)) == (ts(2026, 12, 25), ts(2027, 1, 25))
    assert Q.cycle(ts(2026, 12, 24, 23, 59)) == (ts(2026, 11, 25), ts(2026, 12, 25))
    assert Q.cycle(ts(2027, 1, 25, 0, 0)) == (ts(2027, 1, 25), ts(2027, 2, 25))
    for bad in ("", "0", "29", "x"):
        fake.settings["OPENFIST_QUEUE_CYCLE_DAY"] = bad
        assert Q.cycle(ts(2026, 12, 19, 12)) == (ts(2026, 12, 1), ts(2027, 1, 1))     # the calendar month


def test_a_run_open_at_the_boundary_belongs_to_the_cycle_it_started_in(fake):
    run("qr-20261224-230000-aaaa", ts(2026, 12, 24, 23))                    # still open on the 25th
    run("qr-20261224-100000-bbbb", ts(2026, 12, 24, 10), cost=6.0)
    fake.now = ts(2026, 12, 25, 0, 30)
    assert Q.month_spend(Q.read_runs(), fake.now) == 0.0
    assert Q.month_spend(Q.read_runs(), ts(2026, 12, 24, 23, 30)) == 21.0
    c = Q.cycle_status(fake.now, 15.0, False)
    assert c["first_run"] and c["budget_usd"] == 15.0 and c["why"] == ""     # a cycle's first run is never held


def test_a_paced_start_gets_what_fits_and_waits_when_the_day_is_spent(fake):
    run("qr-20261225-100000-aaaa", ts(2026, 12, 25, 10), cost=5.0)
    c = Q.cycle_status(fake.now, 15.0, False)                                # day 2 of 31: 195 x 2 / 31 = 12.58
    assert (c["day"], c["days"], c["share_by_today_usd"], c["daily_share_usd"]) == (2, 31, 12.58, 6.29)
    out = Q.start()
    assert out["started"] and out["budget_usd"] == 7.58 and "'7.58'" in fake.started[0]["script"]
    Q._append({"id": out["id"], "ended": fake.now + 60, "cost_usd": 7.0})
    out = Q.start()
    assert not out["started"] and "today's share is spent: $12.00 of $12.58 by day 2 of 31" in out["waits"]
    assert "the next share opens 2026-12-27" in out["waits"] and len(fake.started) == 1
    assert Q.status()["waits"] == out["waits"]


def test_a_missed_day_leaves_its_share_for_later_days(fake):
    run("qr-20261225-100000-aaaa", ts(2026, 12, 25, 10), cost=12.0)
    fake.now = ts(2026, 12, 30, 9)                                           # day 6: 37.74 by today
    out = Q.start()
    assert out["started"] and out["budget_usd"] == 15.0


def test_an_explicit_budget_by_hand_checks_the_cap_only(fake):
    run("qr-20261225-100000-aaaa", ts(2026, 12, 25, 10), cost=12.0)
    assert Q.start(dry_run=True)["waits"].startswith("today's share is spent")
    assert Q.start(budget_usd=15.0, dry_run=True)["waits"] == ""
    run("qr-20261226-080000-bbbb", ts(2026, 12, 26, 8), cost=170.0)
    out = Q.start(budget_usd=15.0)
    assert not out["started"] and "this cycle's queue spend is $182.00 of $195.00" in out["waits"]


def test_near_the_cap_a_paced_run_shrinks_then_waits(fake):
    run("qr-20261225-100000-aaaa", ts(2026, 12, 25, 10), cost=190.0)
    fake.now = ts(2027, 1, 24, 12)                                           # the last day: the whole cap by today
    out = Q.start(dry_run=True)
    assert out["waits"] == "" and out["budget_usd"] == 5.0
    run("qr-20270124-100000-bbbb", ts(2027, 1, 24, 10), cost=3.5)
    out = Q.start(dry_run=True)
    assert "under $2.00 is left (OPENFIST_QUEUE_MONTHLY_BUDGET_USD)" in out["waits"]


def test_the_services_own_cloud_spend_counts_in_the_same_cycle(fake):
    run("qr-20261225-100000-aaaa", ts(2026, 12, 25, 10), cost=5.0)
    st = Q.status({"2026-12-26": 3.0, "2026-12-25": 1.5, "2026-12-20": 50.0, "not-a-day": 9.0, "2026-12-24": "x"})
    cyc = st["cycle"]
    assert (cyc["queue_usd"], cyc["service_usd"], cyc["spent_usd"]) == (5.0, 4.5, 9.5)    # the 20th is last cycle's
    assert st["month_spend_usd"] == 9.5 and cyc["start"] == "2026-12-25" and cyc["end"] == "2027-01-25"
    kept = json.loads((fake.root / Q.SERVICE_SPEND_FILE).read_text(encoding="utf-8"))["days"]
    assert sorted(kept) == ["2026-12-20", "2026-12-25", "2026-12-26"]
    assert Q.start()["budget_usd"] == 3.08                                     # 12.58 by today - 9.50
    Q.status()                                                                 # a read without the argument keeps the last send
    assert Q.status()["cycle"]["service_usd"] == 4.5


def test_the_status_tool_takes_the_services_spend():
    a = Q.QueueStatusArgs(service_spend={"2026-12-26": 1.25})
    assert a.service_spend == {"2026-12-26": 1.25} and Q.QueueStatusArgs().service_spend == {}


# --------------------------------------------------------------------------- the service's half
sys.path.insert(0, str(REPO / "openfist-service"))
import queue_notes as N  # noqa: E402
import sqlite_conn  # noqa: E402
import ledger  # noqa: E402

CYCLE = {"start": "2026-12-25", "spent_usd": 9.5, "cap_usd": 195.0, "share_by_today_usd": 12.58, "daily_share_usd": 6.29}
GREEN = {"id": "qr-20261226-100000-6b21", "done": True, "green": True, "cost_usd": 5.0, "ended": 0, "report": "Built X"}


class Ports:
    def __init__(self, refuse_args: bool = False):
        self.calls, self.refuse_args = [], refuse_args

    async def execute_owner_tool(self, tool, args, timeout_seconds=60):
        self.calls.append(dict(args))
        if args and self.refuse_args:
            raise RuntimeError("422 service_spend: not an argument of this tool")
        return {"ok": True, "result": {"ok": True, "runs": [dict(GREEN, ended=self.now - 60)], "cycle": CYCLE}}


def _db_with_spend(tmp_path):
    db = str(tmp_path / "of.db")
    with sqlite_conn.connect(db) as conn:
        conn.execute("CREATE TABLE cloud_spend (day TEXT PRIMARY KEY, usd REAL DEFAULT 0, calls INTEGER DEFAULT 0)")
        conn.executemany("INSERT INTO cloud_spend VALUES(?,?,1)", [("2026-12-26", 3.0), ("2026-12-25", 1.5)])
    return db


@pytest.mark.parametrize("refuse", [False, True])
def test_the_tick_sends_its_spend_and_notes_the_cycle(tmp_path, refuse):
    db, ports = _db_with_spend(tmp_path), Ports(refuse)
    ports.now = N_NOW = 1798300000.0
    N._STATE["last"] = 0.0
    assert asyncio.run(N.tick(db, ports, N_NOW)) == 1
    assert ports.calls[0] == {"service_spend": {"2026-12-26": 3.0, "2026-12-25": 1.5}}
    assert ports.calls[1:] == ([{}] if refuse else [])                        # a host before QR3: asked again without it
    detail = " ".join(str(i.get("detail")) for i in ledger.tray_items(db) if i.get("source") == N.SOURCE)
    assert "This cycle (since 2026-12-25): $9.50 of $195.00 spent, $12.58 by today at an even $6.29 a day." in detail


def test_no_spend_table_sends_none(tmp_path):
    assert N.cloud_days(str(tmp_path / "empty.db")) == {}
    assert N.cycle_line(None) == "" and N.cycle_line({"x": 1}) == ""
