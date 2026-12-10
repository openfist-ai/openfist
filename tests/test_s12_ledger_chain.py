"""11fd -- wishlist S12: the ledger is hash-chained, so the record can't be changed quietly.

The wishlist's stance: security protects the owner from tampering with the record of what OpenFist did, and "no
security that a test cannot prove": every attack below is shown failing. Each row carries the hash of the row before
it; changing, deleting or reordering any row breaks the chain from there on, and "check the ledger" says where.
Rows written before the chain existed are chained once, in order, when a new build first opens the db.
"""
import asyncio
import sqlite3
import sqlite_conn
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import ledger as L  # noqa: E402


def _db(tmp_path, n=5):
    db = str(tmp_path / "m.db")
    for i in range(n):
        L.record(db, source="run", action=f"file_create", target=f"D:/x/{i}.txt", ok=True, summary=f"row {i}", run_id=str(i))
    return db


def test_every_row_chains_to_the_one_before(tmp_path):
    db = _db(tmp_path)
    v = L.verify_chain(db)
    assert v["ok"] and v["rows"] == 5 and v["broken_at"] is None
    with sqlite_conn.connect(db) as c:
        rows = c.execute("SELECT prev_hash, row_hash FROM ledger ORDER BY id").fetchall()
    assert rows[0][0] == L.GENESIS and all(rows[i][0] == rows[i - 1][1] for i in range(1, 5))


def test_a_changed_row_is_found(tmp_path):
    db = _db(tmp_path)
    with sqlite_conn.connect(db) as c:
        c.execute("UPDATE ledger SET summary='nothing happened' WHERE id=3")
    v = L.verify_chain(db)
    assert not v["ok"] and v["broken_at"] == 3 and "changed after it was written" in v["reason"]


def test_a_deleted_row_is_found(tmp_path):
    db = _db(tmp_path)
    with sqlite_conn.connect(db) as c:
        c.execute("DELETE FROM ledger WHERE id=2")
    v = L.verify_chain(db)
    assert not v["ok"] and v["broken_at"] == 3 and "changed, removed or moved" in v["reason"]


def test_a_rewritten_hash_does_not_hide_an_edit(tmp_path):
    """Editing a row AND recomputing its own hash still breaks the next row's link."""
    db = _db(tmp_path)
    with sqlite_conn.connect(db) as c:
        prev = c.execute("SELECT row_hash FROM ledger WHERE id=1").fetchone()[0]
        row = c.execute("SELECT at, run_id, source, action, target, ok, summary, detail_json FROM ledger WHERE id=2").fetchone()
        forged = (row[0], row[1], row[2], row[3], row[4], row[5], "forged", row[7])
        c.execute("UPDATE ledger SET summary='forged', row_hash=? WHERE id=2", (L._row_hash(prev, forged),))
    v = L.verify_chain(db)
    assert not v["ok"] and v["broken_at"] == 3


def test_rows_from_before_the_chain_are_chained_once(tmp_path):
    db = str(tmp_path / "old.db")
    with sqlite_conn.connect(db) as c:
        c.execute("""CREATE TABLE ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, run_id TEXT, source TEXT,
                     action TEXT, target TEXT, ok INTEGER, summary TEXT, detail_json TEXT)""")
        for i in range(3):
            c.execute("INSERT INTO ledger(at, run_id, source, action, target, ok, summary, detail_json) VALUES(?,?,?,?,?,?,?,?)",
                      (f"2026-09-0{i + 1}T00:00:00Z", "", "run", "a", "", 1, f"old {i}", "{}"))
    L._CHAINED.discard(db)
    L.record(db, source="run", action="b", ok=True, summary="new")
    v = L.verify_chain(db)
    assert v["ok"] and v["rows"] == 4


def test_the_owners_words():
    assert L.parse_ledger_request("check the ledger") == {"action": "verify"}
    assert L.parse_ledger_request("has the ledger been tampered with?") == {"action": "verify"}
    assert L.parse_ledger_request("is the ledger intact") == {"action": "verify"}
    assert L.parse_ledger_request("show me the ledger")["action"] == "ledger"


def test_the_answer(tmp_path):
    db = _db(tmp_path, 3)

    class Ports:
        db_path = db
    ok = asyncio.run(L.run_step({"args": {"action": "verify"}}, {}, run_id="1", ports=Ports()))
    assert ok["summary"].startswith("The ledger is intact: all 3 rows")
    with sqlite_conn.connect(db) as c:
        c.execute("UPDATE ledger SET ok=0 WHERE id=2")
    bad = asyncio.run(L.run_step({"args": {"action": "verify"}}, {}, run_id="1", ports=Ports()))
    assert bad["summary"].startswith("The ledger has been changed: row 2 does not match")
