"""11fj.16 -- wishlist T2, nightly: the morning brief replays every correction.

11fg kept each correction as a case ("check my corrections" replays it through the compile step). The brief now does the
same replay each time it is made -- the compile step only, no tool runs -- and names the cases whose words still take the
road he corrected. Silent when there are none, or when every one is fixed.
"""
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import brief  # noqa: E402
import corrections  # noqa: E402


def _case(db, goal, route):
    with corrections._conn(db) as c:
        c.execute("INSERT INTO corrections(at, run_before, goal_before, route_before, answer_before, correction, state) VALUES(?,?,?,?,?,?,?)",
                  ("2026-11-28T10:00:00Z", "r1", goal, route, "answer", "that's not what I wanted", "new"))


def test_silent_without_corrections(tmp_path):
    db = str(tmp_path / "m.db")
    sqlite3.connect(db).close()
    assert brief.corrections_line(db) == ""


def test_names_the_ones_that_still_go_the_old_way(tmp_path, monkeypatch):
    db = str(tmp_path / "m.db")
    _case(db, "what MacBook do I have", "owner.notes")
    _case(db, "how much is a pixel 9", "owner.notes")
    roads = {"what MacBook do I have": "host.system_info", "how much is a pixel 9": "owner.notes"}
    monkeypatch.setitem(corrections._PORTS, "compile_route", lambda g: roads[g])
    line = brief.corrections_line(db)
    assert line.startswith("Corrections: 1 of 2 still take the road you corrected")
    assert "“how much is a pixel 9” still goes to owner.notes" in line and "MacBook" not in line
    assert {c["state"] for c in corrections.cases(db)} == {"fixed", "still"}, "the replay is recorded, as 'check my corrections' does"


def test_all_fixed_is_silent_and_the_brief_carries_the_line(tmp_path, monkeypatch):
    db = str(tmp_path / "m.db")
    _case(db, "what MacBook do I have", "owner.notes")
    monkeypatch.setitem(corrections._PORTS, "compile_route", lambda g: "host.system_info")
    assert brief.corrections_line(db) == ""
    monkeypatch.setitem(corrections._PORTS, "compile_route", lambda g: "owner.notes")
    b = brief.compose(db)
    assert b["corrections"].startswith("Corrections: 1 of 1")
    assert b["corrections"] in brief.render(b)


def test_a_failing_compile_never_breaks_the_brief(tmp_path, monkeypatch):
    db = str(tmp_path / "m.db")
    _case(db, "what MacBook do I have", "owner.notes")

    def boom(_g):
        raise RuntimeError("compile failed")
    monkeypatch.setitem(corrections._PORTS, "compile_route", boom)
    assert brief.corrections_line(db) == ""
