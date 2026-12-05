"""11cl -- the owner's documents searched by meaning as well as by words (roadmap item 7).

No Ollama here: the embedder is a deterministic fake (a bag of word-hashes), which is enough to prove the
store, the backfill, the cosine ranking, the fusion with FTS, the grounding rule kept, the owner's word
starting the pull, and every wire. Nothing leaves the machine: the module cannot even name a URL.
"""
import asyncio
import hashlib
import io
import math
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import document_knowledge as DK  # noqa: E402
import semantic_index as SI  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
SRC = io.open(REPO / "openfist-service" / "semantic_index.py", encoding="utf-8").read()


def fake_embed(texts):
    """A 64-dim bag of hashed words with a little synonym knowledge, so 'roof leak' is near 'water through the shingles'."""
    syn = {"leak": "water", "leaking": "water", "wet": "water", "roof": "shingles", "shingle": "shingles", "upstairs": "bedroom", "salary": "pay", "compensation": "pay", "wage": "pay"}
    out = []
    for t in texts:
        v = [0.0] * 64
        for w in re.findall(r"[a-z]+", str(t).lower()):
            w = syn.get(w, w)
            h = int(hashlib.md5(w.encode()).hexdigest(), 16)
            v[h % 64] += 1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append([x / n for x in v])
    return out


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    SI.configure(None, None)
    monkeypatch.setattr(SI, "MIN_SIMILARITY", 0.1)        # the fake embedder's overlap is coarse; the mechanics are what is tested
    yield
    SI.configure(None, None)


def _seed(db):
    DK.index_document(db, "C:\\Docs\\Letters\\roof.txt", "roof.txt", "To the landlord: there is water ingress through the shingles above the bedroom, worst when it rains. Please send someone.")
    DK.index_document(db, "C:\\Docs\\Work\\offer.txt", "offer.txt", "Your compensation will be 180,000 per year with a signing bonus. Start date is October 6.")
    DK.index_document(db, "C:\\Docs\\Recipes\\soup.txt", "soup.txt", "Tomato soup: onions, garlic, canned tomatoes, stock, simmer twenty minutes, blend.")


# ----------------------------------------------------------------------------- vectors and the store
def test_vectors_are_stored_unit_length_as_float32_and_the_model_is_recognised_in_tags():
    v = SI.unpack(SI.pack([3.0, 4.0]))
    assert [round(x, 4) for x in v] == [0.6, 0.8] and abs(SI.dot(v, v) - 1.0) < 1e-6
    assert SI.model_in_tags({"models": [{"name": "gemma4:latest"}, {"name": "nomic-embed-text:latest"}]})
    assert not SI.model_in_tags({"models": [{"name": "gemma4:latest"}]}) and not SI.model_in_tags(None)


def test_off_until_configured_and_resident_and_the_check_is_cached():
    assert SI.available() is False
    calls = []
    SI.configure(fake_embed, lambda: calls.append(1) or True)
    assert SI.available() and SI.available() and len(calls) == 1                  # re-checked every two minutes, not every call
    SI.configure(fake_embed, lambda: (_ for _ in ()).throw(RuntimeError("no ollama")))
    assert SI.available() is False and "RuntimeError" in SI._STATE["last_error"]     # a model host not answering is "not now"


def test_the_backfill_embeds_one_batch_at_a_time_and_drops_vectors_of_chunks_that_are_gone(tmp_path):
    db = str(tmp_path / "m.db")
    _seed(db)
    assert SI.counts(db)["chunks"] == 3 and SI.counts(db)["embedded"] == 0
    assert SI.backfill_once(db)["reason"] == "no embedder configured"
    SI.configure(fake_embed, lambda: True)
    first = SI.backfill_once(db, batch=2)
    assert first == {"ok": True, "embedded": 2, "remaining": 1}
    assert SI.backfill_once(db, batch=2) == {"ok": True, "embedded": 1, "remaining": 0}
    assert SI.backfill_once(db) == {"ok": True, "embedded": 0, "remaining": 0}
    # a document re-indexed gets new chunk ids: the old vectors are swept, the new chunks are pending again
    DK.index_document(db, "C:\\Docs\\Recipes\\soup.txt", "soup.txt", "Tomato soup, v2: roast the tomatoes first.")
    c = SI.counts(db)
    assert c["pending"] == 1 and c["stale"] == 1
    assert SI.backfill_once(db)["embedded"] == 1 and SI.counts(db)["stale"] == 1
    assert SI.backfill_once(db)["embedded"] == 0 and SI.counts(db)["stale"] == 0            # swept once nothing is pending
    # a broken embedder is a reason, never a raise
    SI.configure(lambda texts: (_ for _ in ()).throw(RuntimeError("boom")), lambda: True)
    DK.index_document(db, "C:\\Docs\\x.txt", "x.txt", "new text")
    assert SI.backfill_once(db)["reason"].startswith("RuntimeError")


def test_the_tick_does_nothing_unless_the_model_is_resident_and_something_is_pending(tmp_path):
    db = str(tmp_path / "m.db")
    _seed(db)
    assert SI.tick(db)["skipped"] == "model not resident"
    SI.configure(fake_embed, lambda: True)
    assert SI.tick(db)["embedded"] == 3 and SI.tick(db) == {"ok": True, "embedded": 0, "remaining": 0}


# ----------------------------------------------------------------------------- search
def test_meaning_finds_the_letter_the_words_miss_and_fusion_keeps_the_words_strength(tmp_path):
    db = str(tmp_path / "m.db")
    _seed(db)
    SI.configure(fake_embed, lambda: True)
    SI.backfill_once(db)
    sem = SI.similar_chunks(db, "what got wet upstairs", top_k=3)
    assert sem and sem[0]["filename"] == "roof.txt" and sem[0]["similarity"] > 0 and "chunk_id" in sem[0]
    assert all("§" not in h["content"] for h in sem)                                              # the path header is stripped
    assert SI.similar_chunks(db, "   ", top_k=3) == []
    fts = DK.search_documents(db, "compensation signing bonus", top_k=3)
    fused = SI.fuse(fts, SI.similar_chunks(db, "how much do they pay", top_k=3), top_k=3)
    assert fused[0]["filename"] == "offer.txt" and fused[0]["fused"] > 0
    assert SI.fuse([], [], top_k=3) == []


def test_documents_context_fuses_when_on_keeps_grounding_and_answers_named_documents_by_meaning(tmp_path):
    db = str(tmp_path / "m.db")
    _seed(db)
    # off: exactly the FTS behaviour of before
    assert "shingles" in DK.documents_context_for(db, "what did the landlord letter say about the shingles")
    assert DK.documents_context_for(db, "what got wet upstairs") == ""                     # no word in common: FTS finds nothing
    SI.configure(fake_embed, lambda: True)
    SI.backfill_once(db)
    # on: a question that NAMES the documents is answered by meaning alone
    assert "shingles" in DK.documents_context_for(db, "in my notes, what got wet upstairs")
    # on: a question that names nothing and shares no distinctive word is still not the documents' to answer (11ce.3)
    assert DK.documents_context_for(db, "what got wet upstairs") == ""
    assert DK.documents_context_for(db, "hi there, how are you today?") == ""
    # on: words and meaning agree -> the passage is there
    assert "signing bonus" in DK.documents_context_for(db, "what does my offer say about compensation")


# ----------------------------------------------------------------------------- the owner's word
@pytest.mark.parametrize("goal,expected", [
    ("turn on semantic search", {"action": "enable"}),
    ("Enable semantic search.", {"action": "enable"}),
    ("pull the embedding model", {"action": "enable"}),
    ("set up vector search", {"action": "enable"}),
    ("is semantic search on?", {"action": "status"}),
    ("semantic search status", {"action": "status"}),
    ("search my documents for the roof letter", None),
    ("turn on the lights", None),
    ("learn my documents", None),
])
def test_the_phrases(goal, expected):
    assert SI.parse_request(goal) == expected
    if expected:
        wf = SI.compile_semantic(goal, set())
        assert wf["workflow"] == "knowledge.semantic" and wf["terminal"] is True and wf["steps"][0]["tool"] == "__semantic__"


class _Ports:
    def __init__(self, db, pull=None):
        self.db_path = str(db)
        self.pulled = []
        if pull is not False:
            self.start_model_pull = lambda name: self.pulled.append(name) or True


def _run(ports, goal):
    wf = SI.compile_semantic(goal, set())
    return asyncio.run(SI.run_step(wf["steps"][0], wf, run_id="1", ports=ports))


def test_turn_on_pulls_the_model_once_on_the_owners_word_and_status_reports_progress(tmp_path):
    db = str(tmp_path / "m.db")
    _seed(db)
    SI.configure(fake_embed, lambda: False)
    ports = _Ports(db)
    assert "Semantic search: off" in _run(ports, "is semantic search on?")["summary"] and "turn on semantic search" in _run(ports, "is semantic search on?")["summary"]
    out = _run(ports, "turn on semantic search")
    assert out["ok"] and ports.pulled == [SI.EMBED_MODEL] and "once, from the Ollama registry" in out["summary"]
    assert not _run(_Ports(db, pull=False), "turn on semantic search")["ok"]
    SI.configure(fake_embed, lambda: True)
    assert _run(ports, "turn on semantic search")["public"]["already"] is True
    assert "indexing 0 of 3 passages" in _run(ports, "is semantic search on?")["summary"]
    SI.backfill_once(db)
    assert "3 passages indexed by meaning" in _run(ports, "is semantic search on?")["summary"]
    # the learn answer carries the same line
    answer = DK.render_learn_answer({"inputs": {"folder": "C:\\Docs"}}, {"file_search": {"matches": [{"name": "a"}]}, "ingest": {"indexed": [{"name": "a", "chunks": 1, "chars": 10}]}, "db_path": db})
    assert "Semantic search: on" in answer


# ----------------------------------------------------------------------------- the wires, and the posture
def test_nothing_here_names_a_url_and_the_service_wires_it_where_it_belongs():
    assert "http://" not in SRC and "https://" not in SRC and "httpx" not in SRC and "urllib" not in SRC
    assert "semantic_index.configure(_embed_texts, _embed_model_resident)" in MAIN and MAIN.count("\nimport semantic_index") == 1
    k = MAIN.index("def _embed_texts(")
    assert '/api/embed' in MAIN[k:k + 600] and "_llm_api_base()" in MAIN[k:k + 600]           # the internal model host, never the internet
    assert '"__semantic__": semantic_index.run_step' in MAIN and "semantic_index.compile_semantic(_og, host_tools_set)" in MAIN
    assert 'start_model_pull=lambda name: bool(_begin_model_pull(name, requested_by="owner").get("ok"))' in MAIN
    assert 'return _begin_model_pull(model_name, requested_by="settings")' in MAIN             # one place a pull starts from
    assert "render_learn_answer(workflow, {**context, \"db_path\": str(get_memory_db_path())})" in MAIN
    sched = io.open(REPO / "openfist-service" / "scheduler.py", encoding="utf-8").read()
    assert "await asyncio.to_thread(semantic_index.tick, db_path)" in sched
    assert "COPY semantic_index.py /app/semantic_index.py" in io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()
    import json
    catalog = json.loads((REPO / "model-catalog.json").read_text(encoding="utf-8"))
    assert any(m["name"] == "nomic-embed-text" for m in catalog["models"])                       # the Settings page can offer it
