"""sqlite_conn.py -- the one door for a short sqlite connection (PLAN 10bc PU1b part 2).

`with sqlite3.connect(path) as conn:` commits (or rolls back) at the end of the block but never closes the connection.
Up to Python 3.10 the connection died with its last reference; from 3.11 on it sits in a reference cycle (its statement
cache wraps the connection itself), so it lives until the garbage collector runs: the database file stays open, Windows
refuses to delete or replace it, and a busy service holds file handles it no longer uses. Found when the suite moved to
OpenFist's own Python 3.13: 56 tests could not delete their temporary database.

    with sqlite_conn.connect(path) as conn:      # same arguments as sqlite3.connect
        conn.execute(...)
    # committed (or rolled back on an exception) AND closed here

The connection it returns is an ordinary `sqlite3.Connection` whose `with` block also closes it, so a helper that
returns one (`with _conn(db) as conn:`, the commonest shape in the service) closes too, and `conn.close()` still
works. In the service every connection is made here: `tests/test_newer_python.py` fails on a `sqlite3.connect(`
anywhere else in it, and on a `with sqlite3.connect(` or a `with <helper that returns sqlite3.connect(...)>` in any
other tracked file (the host agent, scripts and tests close theirs themselves).
"""
from __future__ import annotations

import sqlite3
from typing import Any


class ClosingConnection(sqlite3.Connection):
    """A connection whose `with` block commits (or rolls back) and then closes it."""

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def connect(database: Any, **kwargs: Any) -> sqlite3.Connection:
    kwargs.setdefault("factory", ClosingConnection)
    return sqlite3.connect(database, **kwargs)
