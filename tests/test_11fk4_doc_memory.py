"""11fk.4 -- what OpenFist learned from the owner's files, and "forget that folder" (the plan's open item from §10w).

Learned documents are listed by folder; "forget my Legal folder" / "forget what you learned from D:\\contracts" /
"unlearn ..." / "forget the file lease.docx" takes every passage of those documents out of the index (words, meanings,
records) and never touches the files; a name that matches nothing is said so. Other "forget ..." words keep their owners.
"""
import asyncio
import sqlite3
import sqlite_conn
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import doc_memory as DM  # noqa: E402
import document_knowledge as DK  # noqa: E402


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "m.db")
    for src, text in [("C:\\Users\\alex\\Documents\\Legal\\lease.docx", "binding arbitration in King County " * 40),
                      ("C:\\Users\\alex\\Documents\\Legal\\nda.pdf", "mutual non-disclosure " * 30),
                      ("C:\\Users\\alex\\Documents\\Recipes\\soup.txt", "leek and potato soup"),
                      ("D:\\contracts\\2024\\acme.docx", "Acme master services agreement")]:
        DK.index_document(path, src, src.split("\\")[-1], text, now_iso="2026-11-30T09:00:00")
    with sqlite_conn.connect(path) as conn:          # a meaning row per passage, as semantic search keeps them
        conn.execute("CREATE TABLE rag_embeddings (chunk_id INTEGER PRIMARY KEY, document_id TEXT, model TEXT NOT NULL, vec BLOB)")
        conn.execute("INSERT INTO rag_embeddings (document_id, model, vec) SELECT document_id, 'nomic', x'00' FROM rag_chunks")
    return path


def run(step, db):
    return asyncio.run(DM.run_step(step, {}, run_id="1", ports=types.SimpleNamespace(db_path=db)))


def _count(db, table, doc_like):
    with sqlite_conn.connect(db) as conn:
        if table == "rag_documents":
            return conn.execute("SELECT COUNT(*) FROM rag_documents WHERE metadata_json LIKE ?", (f"%{doc_like}%",)).fetchone()[0]
        return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE document_id IN (SELECT id FROM rag_documents WHERE metadata_json LIKE ?)",
                            (f"%{doc_like}%",)).fetchone()[0]


@pytest.mark.parametrize("goal", ["what have you learned from my files?", "Which folders have you learned?",
                                  "what documents have you read", "show the learned documents"])
def test_the_owner_can_ask_what_was_learned(goal, db):
    wf = DM.compile_doc_memory(goal, set())
    assert wf and wf["inputs"] == {"op": "list"}
    out = run(wf["steps"][0], db)
    assert out["ok"] and out["summary"].startswith("I've learned from 4 documents in 3 folders")
    assert "C:\\Users\\alex\\Documents\\Legal — 2 document(s)" in out["summary"] and "D:\\contracts\\2024" in out["summary"]


@pytest.mark.parametrize("goal,what", [("forget my Legal folder", "Legal"), ("Forget what you learned from D:\\contracts", "D:\\contracts"),
                                       ("unlearn D:\\contracts\\", "D:\\contracts"), ("forget the file lease.docx", "lease.docx"),
                                       ("forget everything you learned from the Recipes folder", "Recipes")])
def test_the_owner_s_ways_of_saying_forget(goal, what):
    wf = DM.compile_doc_memory(goal, set())
    assert wf and wf["inputs"] == {"op": "forget", "what": what}, wf


@pytest.mark.parametrize("goal", ["forget my permissions", "forget that", "forget lesson 3", "forget the machine den-pc",
                                  "forget the cloud key", "learn my Documents folder", "what do you know about me?"])
def test_other_forgets_keep_their_owners(goal):
    assert DM.compile_doc_memory(goal, set()) is None, goal


def test_forgetting_a_folder_takes_every_trace_out_and_leaves_the_rest(db, tmp_path):
    out = run({"args": {"op": "forget", "what": "Legal"}}, db)
    assert out["ok"] and out["summary"].startswith("Forgot 2 documents (") and "C:\\Users\\alex\\Documents\\Legal" in out["summary"]
    for table in ("rag_documents", "rag_chunks", "rag_embeddings"):
        assert _count(db, table, "Legal") == 0, table
    with sqlite_conn.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM rag_fts WHERE rag_fts MATCH 'arbitration'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM rag_fts WHERE rag_fts MATCH 'potato'").fetchone()[0] == 1
    assert not DK.search_documents(db, "binding arbitration")
    assert DK.search_documents(db, "leek potato soup"), "the other folders are still known"


def test_a_path_a_file_and_a_miss(db):
    assert run({"args": {"op": "forget", "what": "D:\\contracts"}}, db)["summary"].startswith("Forgot 1 document (")
    assert run({"args": {"op": "forget", "what": "soup.txt"}}, db)["summary"].startswith("Forgot 1 document (")
    miss = run({"args": {"op": "forget", "what": "Taxes"}}, db)
    assert miss["ok"] and "haven't learned anything from \"Taxes\"" in miss["summary"] and "Legal" in miss["summary"]
    assert DM.matching(DM.learned(db), "C:\\Users\\alex\\Documents\\Leg") == [], "a path prefix is a folder, not a string prefix"


def test_nothing_learned_yet(tmp_path):
    out = run({"args": {"op": "list"}}, str(tmp_path / "empty.db"))
    assert "haven't learned from any of your files yet" in out["summary"]


def test_routed_before_the_learn_and_document_paths():
    import openfist_main as mod
    for goal, op in [("forget my Legal folder", "forget"), ("unlearn D:\\old", "forget"), ("what have you learned from my files?", "list")]:
        wf = mod.compile_host_fast_path_workflow(goal, host_tools_set={"file_search", "file_fetch"}, capability_preflight={"blocked": False})
        assert wf and wf["workflow"] == "knowledge.documents" and wf["inputs"]["op"] == op, (goal, wf and wf.get("workflow"))
