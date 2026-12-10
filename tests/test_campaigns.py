"""11ch -- the job tables migrate onto the generic campaign tables, as the zero-diff case.

Alex, 2026-09-28: "migrate the job tables onto the generic campaign tables". Zero-diff is proven here
in the only way that counts: the job modules' own functions run unchanged over a database where
job_candidates / job_applications / job_outcomes are views over campaign_items / campaign_outcomes /
campaign_events, and a database that still holds the OLD tables (with mod rows already in the generic
ones) comes through the migration with every row and every link intact.
"""
import io
import json
import sqlite3
import sqlite_conn
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import campaigns as C  # noqa: E402
import job_apply as ja  # noqa: E402
import job_discovery as jd  # noqa: E402
import job_outcomes as jo  # noqa: E402
import mod_watch as W  # noqa: E402

SERVICE = REPO / "openfist-service"


def _kinds(db):
    with sqlite_conn.connect(db) as conn:
        return {name: typ for name, typ in conn.execute("SELECT name, type FROM sqlite_master WHERE name LIKE 'job_%' OR name LIKE 'campaign_%'")}


# ----------------------------------------------------------------------------- the shape
def test_the_job_tables_are_views_over_the_generic_tables_on_a_fresh_database(tmp_path):
    db = str(tmp_path / "m.db")
    with ja._conn(db):
        pass
    kinds = _kinds(db)
    assert kinds["job_candidates"] == "view" and kinds["job_applications"] == "view" and kinds["job_outcomes"] == "view"
    assert kinds["campaign_items"] == "table" and kinds["campaign_events"] == "table" and kinds["campaign_outcomes"] == "table"
    assert kinds["job_watchlist"] == "table" if "job_watchlist" in kinds else True      # the kind's own sources stay a table
    # and every job module opens it without complaint (their CREATE TABLE IF NOT EXISTS lines are no-ops over a view)
    with jd._conn(db), jo._conn(db), W._conn(db):
        pass
    assert _kinds(db)["job_candidates"] == "view"


def test_an_application_logged_through_the_view_is_a_job_outcome_row_and_keeps_its_id(tmp_path):
    db = str(tmp_path / "m.db")
    a = ja.log_application(db, "https://boards.greenhouse.io/acme/jobs/1", status="submitted", company="Acme", title="EM", ats="greenhouse", resume="r.pdf")
    b = ja.log_application(db, "https://boards.greenhouse.io/acme/jobs/2", status="preparing", company="Acme", ats="greenhouse")
    assert isinstance(a, int) and isinstance(b, int) and b == a + 1                    # ids are real (lastrowid does not survive a view)
    ja.log_application(db, "https://boards.greenhouse.io/acme/jobs/2", status="submitted", app_id=b, title="SRE", resume="r2.pdf")
    rows = ja.list_applications(db)
    assert [(r["id"], r["status"], r["title"], r["resume"]) for r in rows] == [(b, "submitted", "SRE", "r2.pdf"), (a, "submitted", "EM", "r.pdf")]
    assert ja.find_application(db, "https://boards.greenhouse.io/acme/jobs/2")["status"] == "submitted"
    with sqlite_conn.connect(db) as conn:
        kind, source, ref, outcome, ev = conn.execute("SELECT kind, source, ref, outcome, evidence_json FROM campaign_outcomes WHERE id=?", (b,)).fetchone()
    assert (kind, source, outcome) == ("job", "Acme", "submitted") and ref.endswith("/acme/jobs/2") and json.loads(ev)["resume"] == "r2.pdf"


def test_a_posting_may_be_attempted_again_after_a_failure_as_the_old_table_allowed(tmp_path):
    db = str(tmp_path / "m.db")
    first = ja.log_application(db, "https://boards.greenhouse.io/acme/jobs/9", status="failed", company="Acme", ats="greenhouse")
    second = ja.log_application(db, "https://boards.greenhouse.io/acme/jobs/9", status="submitted", company="Acme", ats="greenhouse")
    assert second == first + 1 and len(ja.list_applications(db)) == 2
    # while a server boot (mod) stays one row per (source, ref): INSERT OR IGNORE keeps meaning what it did
    with sqlite_conn.connect(db) as conn:
        for _ in range(2):
            conn.execute("INSERT OR IGNORE INTO campaign_outcomes(kind, source, ref, at, outcome, severity, evidence_json) VALUES('mod','M:/srv','logs_1','2026-09-28T00:00:00Z','clean',0,'{}')")
        assert conn.execute("SELECT COUNT(*) FROM campaign_outcomes WHERE kind='mod'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM campaign_outcomes WHERE kind='job'").fetchone()[0] == 2


def test_the_queue_and_decisions_run_unchanged_over_the_view(tmp_path):
    db = str(tmp_path / "m.db")
    cands = [{"url": f"https://boards.greenhouse.io/acme/jobs/{i}", "company": "Acme", "title": t, "location": "Remote", "department": "Eng",
              "ats": "greenhouse", "posted_at": "2026-09-20", "remote": True, "text": "platform " * 20} for i, t in enumerate(["Platform EM", "Data Eng", "SRE"])]
    scores = {c["url"]: (90 - 10 * i, [f"r{i}"]) for i, c in enumerate(cands)}
    assert jd.upsert_candidates(db, cands, scores) == {"new": 3, "updated": 0}
    assert jd.upsert_candidates(db, cands, scores) == {"new": 0, "updated": 3}         # known rows update through the view
    q = jd.queue(db)
    assert [x["title"] for x in q] == ["Platform EM", "Data Eng", "SRE"]                   # ORDER BY score DESC works on the extracted integer
    assert q[0]["score"] == 90 and q[0]["remote"] == 1 and q[0]["location"] == "Remote" and q[0]["reasons"] == ["r0"]
    with jd._conn(db) as conn:
        conn.execute("UPDATE job_candidates SET status='stale' WHERE id=?", (q[2]["id"],))        # the UPDATE trigger rebuilds detail_json
        conn.execute("UPDATE job_candidates SET status=?, decided_at=? WHERE url_norm=?", ("approved", "2026-09-28T01:00:00Z", jd._norm_url(cands[0]["url"])))
    assert [x["title"] for x in jd.queue(db)] == ["Data Eng"]
    assert [x["title"] for x in jd.queue(db, status="approved")] == ["Platform EM"]
    with sqlite_conn.connect(db) as conn:
        row = conn.execute("SELECT status, changed_at, json_extract(detail_json,'$.text'), json_extract(detail_json,'$.score') FROM campaign_items WHERE kind='job' AND title='SRE'").fetchone()
        assert row[0] == "stale" and row[1] is None and row[2].startswith("platform ") and row[3] == 70
        conn.execute("DELETE FROM job_candidates WHERE title='SRE'")
        assert conn.execute("SELECT COUNT(*) FROM campaign_items WHERE kind='job'").fetchone()[0] == 2


def test_outcomes_are_events_on_the_application_and_the_join_still_works(tmp_path):
    db = str(tmp_path / "m.db")
    app = ja.log_application(db, "https://boards.greenhouse.io/acme/jobs/1", status="submitted", company="Acme", title="EM", ats="greenhouse", resume="r.pdf")
    r = jo.record_outcome(db, "Acme", "interview", note="phone screen")
    assert r["ok"]
    rows = jo.applied(db)
    assert rows[0]["id"] == app and rows[0]["latest"] == "interview" and rows[0]["events"][0]["note"] == "phone screen"
    with sqlite_conn.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM job_outcomes o JOIN job_applications a ON a.id=o.app_id").fetchone()[0] == 1   # CAST keeps the join
        kind, item_key, source, what, new_value, note = conn.execute("SELECT kind, item_key, source, what, new_value, detail_json FROM campaign_events").fetchone()
    assert (kind, item_key, source, what, new_value, note) == ("job", str(app), "Acme", "outcome", "interview", "phone screen")


# ----------------------------------------------------------------------------- the migration
def _legacy(db):
    """A database as 11cf left it: the old job TABLES with rows, mod rows already in the generic tables."""
    with sqlite_conn.connect(db) as conn:
        conn.executescript("""
        CREATE TABLE campaign_items (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, key TEXT NOT NULL, source TEXT, title TEXT,
            version TEXT, first_seen TEXT, changed_at TEXT, seen_at TEXT, status TEXT DEFAULT 'active', detail_json TEXT, UNIQUE(kind, key));
        CREATE TABLE campaign_events (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, item_key TEXT NOT NULL, source TEXT, at TEXT,
            what TEXT, old_value TEXT, new_value TEXT, detail_json TEXT);
        CREATE TABLE campaign_outcomes (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, source TEXT, ref TEXT, at TEXT, outcome TEXT,
            severity INTEGER DEFAULT 0, evidence_json TEXT, UNIQUE(kind, source, ref));
        INSERT INTO campaign_items(kind, key, source, title, version) VALUES('mod','M:/srv|1','M:/srv','Mod One','3');
        INSERT INTO campaign_items(kind, key, source, title, version) VALUES('mod','M:/srv|2','M:/srv','Mod Two','7');
        INSERT INTO campaign_outcomes(kind, source, ref, at, outcome, severity, evidence_json) VALUES('mod','M:/srv','logs_a','2026-09-27T00:00:00Z','clean',0,'{}');
        INSERT INTO campaign_outcomes(kind, source, ref, at, outcome, severity, evidence_json) VALUES('mod','M:/srv','logs_b','2026-09-27T01:00:00Z','errors',2,'{}');
        INSERT INTO campaign_outcomes(kind, source, ref, at, outcome, severity, evidence_json) VALUES('mod','M:/srv','logs_c','2026-09-27T02:00:00Z','clean',0,'{}');
        CREATE TABLE job_candidates (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT, url_norm TEXT UNIQUE, company TEXT, title TEXT, location TEXT,
            department TEXT, ats TEXT, posted_at TEXT, remote INTEGER, text TEXT, score INTEGER, reasons_json TEXT, status TEXT, first_seen TEXT,
            last_seen TEXT, decided_at TEXT);
        CREATE INDEX job_candidates_status ON job_candidates(status, score);
        INSERT INTO job_candidates(url, url_norm, company, title, location, ats, remote, text, score, reasons_json, status, first_seen, last_seen)
            VALUES('https://x/1','https://x/1','Acme','EM','Remote','greenhouse',1,'body',88,'["a"]','new','2026-09-20T00:00:00Z','2026-09-27T00:00:00Z');
        INSERT INTO job_candidates(url, url_norm, company, title, location, ats, remote, text, score, reasons_json, status, first_seen, last_seen)
            VALUES('https://x/2','https://x/2','Beta','SRE','Seattle','lever',0,'body2',61,'[]','approved','2026-09-21T00:00:00Z','2026-09-27T00:00:00Z');
        CREATE TABLE job_applications (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT, url_norm TEXT, company TEXT, title TEXT, ats TEXT, resume TEXT,
            status TEXT, detail_json TEXT, created_at TEXT, updated_at TEXT);
        CREATE INDEX job_applications_url ON job_applications(url_norm);
        INSERT INTO job_applications(url, url_norm, company, title, ats, resume, status, detail_json, created_at, updated_at)
            VALUES('https://x/2','https://x/2','Beta','SRE','lever','r.pdf','submitted','{}','2026-09-22T00:00:00Z','2026-09-22T00:00:00Z');
        INSERT INTO job_applications(url, url_norm, company, title, ats, resume, status, detail_json, created_at, updated_at)
            VALUES('https://x/3','https://x/3','Gamma','Eng','greenhouse','r.pdf','failed','{"error":"x"}','2026-09-23T00:00:00Z','2026-09-23T00:00:00Z');
        INSERT INTO job_applications(url, url_norm, company, title, ats, resume, status, detail_json, created_at, updated_at)
            VALUES('https://x/3','https://x/3','Gamma','Eng','greenhouse','r.pdf','submitted','{}','2026-09-24T00:00:00Z','2026-09-24T00:00:00Z');
        CREATE TABLE job_outcomes (id INTEGER PRIMARY KEY AUTOINCREMENT, app_id INTEGER, outcome TEXT, note TEXT, at TEXT);
        CREATE INDEX job_outcomes_app ON job_outcomes(app_id);
        INSERT INTO job_outcomes(app_id, outcome, note, at) VALUES(1,'replied','mail','2026-09-25T00:00:00Z');
        INSERT INTO job_outcomes(app_id, outcome, note, at) VALUES(3,'interview','','2026-09-26T00:00:00Z');
        """)


def test_an_older_database_migrates_once_with_every_row_and_link_kept(tmp_path):
    db = str(tmp_path / "old.db")
    _legacy(db)
    with sqlite_conn.connect(db) as conn:
        C.ensure(conn)
        moved = C.migrate_job_tables(conn)          # a second call: nothing left to move
    assert moved == {"job_candidates": 0, "job_applications": 0, "job_outcomes": 0}
    kinds = _kinds(db)
    assert kinds["job_candidates"] == "view" and kinds["job_applications"] == "view" and kinds["job_outcomes"] == "view"
    # the job rows sit past the mod rows, and the mod rows are untouched
    with sqlite_conn.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM campaign_items WHERE kind='mod'").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM campaign_outcomes WHERE kind='mod'").fetchone()[0] == 3
        assert [r[0] for r in conn.execute("SELECT title FROM job_candidates ORDER BY score DESC")] == ["EM", "SRE"]
        assert conn.execute("SELECT remote, score, location FROM job_candidates WHERE company='Acme'").fetchone() == (1, 88, "Remote")
        apps = conn.execute("SELECT id, company, status FROM job_applications ORDER BY id").fetchall()
        assert [a[1:] for a in apps] == [("Beta", "submitted"), ("Gamma", "failed"), ("Gamma", "submitted")]     # the repeated attempt survived
        assert apps[0][0] == 4                                                                                     # shifted past the three mod outcomes
        # outcomes followed their applications through the shift
        assert conn.execute("SELECT a.company, o.outcome FROM job_outcomes o JOIN job_applications a ON a.id=o.app_id ORDER BY o.id").fetchall() == [("Beta", "replied"), ("Gamma", "interview")]
        assert conn.execute("SELECT source FROM campaign_events WHERE what='outcome' ORDER BY id").fetchall() == [("Beta",), ("Gamma",)]
        # the inline UNIQUE became the per-kind index; nothing 11cf-shaped is left behind
        assert "UNIQUE" not in conn.execute("SELECT sql FROM sqlite_master WHERE name='campaign_outcomes'").fetchone()[0].upper()
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name LIKE '%11cf%'").fetchone()[0] == 0
        assert "kind IN ('mod')" in conn.execute("SELECT sql FROM sqlite_master WHERE name='campaign_outcomes_one_per_ref'").fetchone()[0]
    # and the job modules read it as before
    rows = jo.applied(db)
    assert {r["company"] for r in rows} == {"Beta", "Gamma"}
    assert jo.report(db)["total"] >= 2


def test_the_migration_is_reached_from_every_job_module_and_from_the_mod_kind(tmp_path):
    for opener in (ja._conn, jd._conn, jo._conn, W._conn):
        db = str(tmp_path / f"{opener.__module__}.db")
        _legacy(db)
        with opener(db):
            pass
        assert _kinds(db)["job_applications"] == "view", opener.__module__
        assert len(ja.list_applications(db)) == 3


def test_overview_counts_every_kind(tmp_path):
    db = str(tmp_path / "old.db")
    _legacy(db)
    view = {r["kind"]: r for r in C.overview(db)}
    assert view["mod"]["items"] == 2 and view["mod"]["outcomes"] == 3
    assert view["job"]["items"] == 1 and view["job"]["outcomes"] == 3 and view["job"]["events"] == 2   # 'approved' is not an open item
    assert view["job"]["last_event"] == "2026-09-26T00:00:00Z"


# ----------------------------------------------------------------------------- structure
def test_the_schema_is_owned_once_and_shipped():
    src = {n: io.open(SERVICE / f"{n}.py", encoding="utf-8").read() for n in ("campaigns", "mod_watch", "job_apply", "job_discovery", "job_outcomes", "brief", "openfist_main")}
    src["Dockerfile"] = io.open(SERVICE / "Dockerfile", encoding="utf-8").read()
    for n in ("mod_watch", "job_apply", "job_discovery", "job_outcomes"):
        assert "CREATE TABLE IF NOT EXISTS campaign_" not in src[n] and "CREATE TABLE IF NOT EXISTS job_candidates" not in src[n]
        assert "CREATE TABLE IF NOT EXISTS job_applications" not in src[n] and "CREATE TABLE IF NOT EXISTS job_outcomes" not in src[n], n
    for n in ("mod_watch", "job_apply", "job_discovery"):
        assert "campaigns.ensure(conn)" in src[n], n
    assert "UNIQUE(kind, source, ref)" not in src["campaigns"].split("_ONE_PER_REF_INDEX")[0].split("SCHEMA = (")[1]
    assert "type IN ('table', 'view')" in src["brief"]                     # the brief counts a view as present
    assert "COPY campaigns.py /app/campaigns.py" in src["Dockerfile"]
    assert src["openfist_main"].count("\nimport campaigns") == 1           # one import line: the build digest sees it
    assert "cur.lastrowid" not in src["job_apply"]                         # a rowid does not survive an INSTEAD OF trigger
