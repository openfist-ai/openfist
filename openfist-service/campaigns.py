"""campaigns.py -- the generic campaign tables, and the job kind living on them (11ch).

A campaign (PLAN §10ae) is: a set of SOURCES the owner opted into, ITEMS found there, EVENTS when an item
changes, and OUTCOMES of pursuing an item. §11cf introduced the three generic tables for the first non-job
kind (`mod`); this module owns them now and moves the job kind onto them, as the zero-diff case:

  job_candidates    -> campaign_items     (kind='job'; key = the normalised URL; the fit score, location,
                                           department, ATS, remote flag, posting text and reasons in detail_json)
  job_applications  -> campaign_outcomes  (kind='job'; source = company; ref = the normalised URL; outcome = status)
  job_outcomes      -> campaign_events    (kind='job'; item_key = the application id; what='outcome')

Zero-diff means exactly that: every query the job modules and their tests already make keeps working,
because each old table name is now a VIEW over the generic table with INSTEAD OF triggers for INSERT,
UPDATE and DELETE. A database that still holds the old tables is migrated once, in place, on first open
(rows copied with their ids shifted past the mod rows already there; the old tables dropped). Nothing
is guessed: the job kind's own memory -- job_watchlist (its sources, like mod_servers), job_answers,
job_label_aliases, job_preferences, job_taste, job_mail_seen -- stays per kind, as mod_servers and
mod_alarm_patterns do.

What it buys: one place to ask "what changed across everything I am watching" (`overview`), and the
next kinds (a procurement feed, housing, the hiring side) add a `kind` value, not a schema.
"""
import sqlite3
import sqlite_conn
from typing import Any, Dict, List

KINDS = ("job", "mod", "feed")   # 11cy: feed -- any RSS / Atom / JSON Feed source the owner names

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS campaign_items (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, key TEXT NOT NULL,
       source TEXT, title TEXT, version TEXT, first_seen TEXT, changed_at TEXT, seen_at TEXT, status TEXT DEFAULT 'active',
       detail_json TEXT, UNIQUE(kind, key))""",
    """CREATE TABLE IF NOT EXISTS campaign_events (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, item_key TEXT NOT NULL,
       source TEXT, at TEXT, what TEXT, old_value TEXT, new_value TEXT, detail_json TEXT)""",
    """CREATE TABLE IF NOT EXISTS campaign_outcomes (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, source TEXT,
       ref TEXT, at TEXT, outcome TEXT, severity INTEGER DEFAULT 0, evidence_json TEXT)""",
    "CREATE INDEX IF NOT EXISTS campaign_items_kind_status ON campaign_items(kind, status)",
    "CREATE INDEX IF NOT EXISTS campaign_events_kind_item ON campaign_events(kind, item_key)",
    "CREATE INDEX IF NOT EXISTS campaign_outcomes_kind_ref ON campaign_outcomes(kind, ref)",
)
# Whether one ref may carry only one outcome is the kind's decision: a server boot (mod) is one record and is
# INSERT OR IGNOREd on every poll; a job application is an attempt, and a posting may be attempted again after a
# failure or an abort, exactly as the old job_applications table allowed.
ONE_OUTCOME_PER_REF_KINDS = ("mod",)
_ONE_PER_REF_INDEX = ("CREATE UNIQUE INDEX IF NOT EXISTS campaign_outcomes_one_per_ref ON campaign_outcomes(kind, source, ref) "
                      "WHERE kind IN (%s)" % ", ".join("'%s'" % k for k in ONE_OUTCOME_PER_REF_KINDS))

# The job kind's old table names, as views. Column names and order are the old tables' own.
_CANDIDATE_DETAIL = ("json_object('url', NEW.url, 'location', NEW.location, 'department', NEW.department, 'ats', NEW.ats, "
                     "'remote', NEW.remote, 'text', NEW.text, 'score', NEW.score, 'reasons_json', NEW.reasons_json)")
_APPLICATION_EVIDENCE = ("json_object('url', NEW.url, 'title', NEW.title, 'ats', NEW.ats, 'resume', NEW.resume, "
                         "'detail_json', NEW.detail_json, 'updated_at', NEW.updated_at)")
JOB_VIEWS = (
    """CREATE VIEW IF NOT EXISTS job_candidates AS SELECT id, json_extract(detail_json, '$.url') AS url, key AS url_norm,
       source AS company, title, json_extract(detail_json, '$.location') AS location,
       json_extract(detail_json, '$.department') AS department, json_extract(detail_json, '$.ats') AS ats, version AS posted_at,
       json_extract(detail_json, '$.remote') AS remote, json_extract(detail_json, '$.text') AS text,
       json_extract(detail_json, '$.score') AS score, json_extract(detail_json, '$.reasons_json') AS reasons_json,
       status, first_seen, seen_at AS last_seen, changed_at AS decided_at FROM campaign_items WHERE kind='job'""",
    f"""CREATE TRIGGER IF NOT EXISTS job_candidates_ins INSTEAD OF INSERT ON job_candidates BEGIN
       INSERT INTO campaign_items(kind, key, source, title, version, first_seen, changed_at, seen_at, status, detail_json)
       VALUES('job', NEW.url_norm, NEW.company, NEW.title, NEW.posted_at, NEW.first_seen, NEW.decided_at, NEW.last_seen, NEW.status,
       {_CANDIDATE_DETAIL}); END""",
    f"""CREATE TRIGGER IF NOT EXISTS job_candidates_upd INSTEAD OF UPDATE ON job_candidates BEGIN
       UPDATE campaign_items SET key=NEW.url_norm, source=NEW.company, title=NEW.title, version=NEW.posted_at,
       first_seen=NEW.first_seen, changed_at=NEW.decided_at, seen_at=NEW.last_seen, status=NEW.status,
       detail_json={_CANDIDATE_DETAIL} WHERE id=OLD.id; END""",
    """CREATE TRIGGER IF NOT EXISTS job_candidates_del INSTEAD OF DELETE ON job_candidates BEGIN
       DELETE FROM campaign_items WHERE id=OLD.id; END""",
    """CREATE VIEW IF NOT EXISTS job_applications AS SELECT id, json_extract(evidence_json, '$.url') AS url, ref AS url_norm,
       source AS company, json_extract(evidence_json, '$.title') AS title, json_extract(evidence_json, '$.ats') AS ats,
       json_extract(evidence_json, '$.resume') AS resume, outcome AS status, json_extract(evidence_json, '$.detail_json') AS detail_json,
       at AS created_at, json_extract(evidence_json, '$.updated_at') AS updated_at FROM campaign_outcomes WHERE kind='job'""",
    f"""CREATE TRIGGER IF NOT EXISTS job_applications_ins INSTEAD OF INSERT ON job_applications BEGIN
       INSERT INTO campaign_outcomes(kind, source, ref, at, outcome, severity, evidence_json)
       VALUES('job', NEW.company, NEW.url_norm, NEW.created_at, NEW.status, 0, {_APPLICATION_EVIDENCE}); END""",
    f"""CREATE TRIGGER IF NOT EXISTS job_applications_upd INSTEAD OF UPDATE ON job_applications BEGIN
       UPDATE campaign_outcomes SET source=NEW.company, ref=NEW.url_norm, at=NEW.created_at, outcome=NEW.status,
       evidence_json={_APPLICATION_EVIDENCE} WHERE id=OLD.id; END""",
    """CREATE TRIGGER IF NOT EXISTS job_applications_del INSTEAD OF DELETE ON job_applications BEGIN
       DELETE FROM campaign_outcomes WHERE id=OLD.id; END""",
    """CREATE VIEW IF NOT EXISTS job_outcomes AS SELECT id, CAST(item_key AS INTEGER) AS app_id, new_value AS outcome,
       detail_json AS note, at FROM campaign_events WHERE kind='job' AND what='outcome'""",
    """CREATE TRIGGER IF NOT EXISTS job_outcomes_ins INSTEAD OF INSERT ON job_outcomes BEGIN
       INSERT INTO campaign_events(kind, item_key, source, at, what, old_value, new_value, detail_json)
       VALUES('job', CAST(NEW.app_id AS TEXT), (SELECT source FROM campaign_outcomes WHERE id=NEW.app_id), NEW.at, 'outcome',
       NULL, NEW.outcome, NEW.note); END""",
    """CREATE TRIGGER IF NOT EXISTS job_outcomes_upd INSTEAD OF UPDATE ON job_outcomes BEGIN
       UPDATE campaign_events SET item_key=CAST(NEW.app_id AS TEXT), at=NEW.at, new_value=NEW.outcome, detail_json=NEW.note
       WHERE id=OLD.id; END""",
    """CREATE TRIGGER IF NOT EXISTS job_outcomes_del INSTEAD OF DELETE ON job_outcomes BEGIN
       DELETE FROM campaign_events WHERE id=OLD.id; END""",
)
LEGACY_JOB_TABLES = ("job_candidates", "job_applications", "job_outcomes")


def _kind_of(conn: sqlite3.Connection, name: str) -> str:
    row = conn.execute("SELECT type FROM sqlite_master WHERE name=?", (name,)).fetchone()
    return str(row[0]) if row else ""


def migrate_job_tables(conn: sqlite3.Connection) -> Dict[str, int]:
    """Move a database's old job TABLES onto the generic tables, once, keeping every row and every link
    (job_outcomes.app_id follows job_applications.id through the shift). Returns rows moved per table; all
    zeros when there was nothing to move. Views are created afterwards by ensure()."""
    moved = {name: 0 for name in LEGACY_JOB_TABLES}
    if not any(_kind_of(conn, name) == "table" for name in LEGACY_JOB_TABLES):
        return moved
    app_shift = 0
    if _kind_of(conn, "job_candidates") == "table":
        shift = int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM campaign_items").fetchone()[0])
        moved["job_candidates"] = conn.execute(
            "INSERT INTO campaign_items(id, kind, key, source, title, version, first_seen, changed_at, seen_at, status, detail_json) "
            "SELECT id + ?, 'job', url_norm, company, title, posted_at, first_seen, decided_at, last_seen, status, "
            "json_object('url', url, 'location', location, 'department', department, 'ats', ats, 'remote', remote, 'text', text, "
            "'score', score, 'reasons_json', reasons_json) FROM job_candidates ORDER BY id", (shift,)).rowcount
        conn.execute("DROP TABLE job_candidates")
    if _kind_of(conn, "job_applications") == "table":
        app_shift = int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM campaign_outcomes").fetchone()[0])
        moved["job_applications"] = conn.execute(
            "INSERT INTO campaign_outcomes(id, kind, source, ref, at, outcome, severity, evidence_json) "
            "SELECT id + ?, 'job', company, url_norm, created_at, status, 0, json_object('url', url, 'title', title, 'ats', ats, "
            "'resume', resume, 'detail_json', detail_json, 'updated_at', updated_at) FROM job_applications ORDER BY id", (app_shift,)).rowcount
        conn.execute("DROP TABLE job_applications")
    if _kind_of(conn, "job_outcomes") == "table":
        moved["job_outcomes"] = conn.execute(
            "INSERT INTO campaign_events(kind, item_key, source, at, what, old_value, new_value, detail_json) "
            "SELECT 'job', CAST(app_id + ? AS TEXT), (SELECT source FROM campaign_outcomes WHERE id = app_id + ?), at, 'outcome', "
            "NULL, outcome, note FROM job_outcomes ORDER BY id", (app_shift, app_shift)).rowcount
        conn.execute("DROP TABLE job_outcomes")
    conn.commit()
    return moved


def _outcomes_unique_per_kind(conn: sqlite3.Connection) -> None:
    """11cf's table carried UNIQUE(kind, source, ref) inline; that is now a partial index over the kinds that want
    it. An older table is rebuilt once (SQLite cannot drop an inline constraint); the index follows the kind list."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='campaign_outcomes'").fetchone()
    if row and "UNIQUE" in str(row[0]).upper():
        conn.execute("ALTER TABLE campaign_outcomes RENAME TO campaign_outcomes_11cf")
        conn.execute(SCHEMA[2])
        conn.execute("INSERT INTO campaign_outcomes(id, kind, source, ref, at, outcome, severity, evidence_json) "
                     "SELECT id, kind, source, ref, at, outcome, severity, evidence_json FROM campaign_outcomes_11cf ORDER BY id")
        conn.execute("DROP TABLE campaign_outcomes_11cf")
    idx = conn.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name='campaign_outcomes_one_per_ref'").fetchone()
    if idx and str(idx[0]).replace(" IF NOT EXISTS", "") != _ONE_PER_REF_INDEX.replace(" IF NOT EXISTS", ""):
        conn.execute("DROP INDEX campaign_outcomes_one_per_ref")
    conn.execute(_ONE_PER_REF_INDEX)


def ensure(conn: sqlite3.Connection) -> None:
    """The generic tables, the job views over them, and the one-time migration of an older database.
    Runs before a job module's own CREATE TABLE IF NOT EXISTS statements, which then do nothing."""
    for stmt in SCHEMA:
        conn.execute(stmt)
    _outcomes_unique_per_kind(conn)
    migrate_job_tables(conn)
    for stmt in JOB_VIEWS:
        conn.execute(stmt)


def overview(db_path: Any) -> List[Dict[str, Any]]:
    """Per kind: active items, events and outcomes -- what is being watched, across every campaign."""
    with sqlite_conn.connect(str(db_path), timeout=10) as conn:
        ensure(conn)
        rows = conn.execute(
            "SELECT k.kind, (SELECT COUNT(*) FROM campaign_items i WHERE i.kind=k.kind AND i.status IN ('active','new')), "
            "(SELECT COUNT(*) FROM campaign_events e WHERE e.kind=k.kind), (SELECT COUNT(*) FROM campaign_outcomes o WHERE o.kind=k.kind), "
            "(SELECT MAX(at) FROM campaign_events e WHERE e.kind=k.kind) FROM "
            "(SELECT DISTINCT kind FROM campaign_items UNION SELECT DISTINCT kind FROM campaign_outcomes) k ORDER BY k.kind").fetchall()
    return [{"kind": r[0], "items": int(r[1]), "events": int(r[2]), "outcomes": int(r[3]), "last_event": r[4]} for r in rows]
