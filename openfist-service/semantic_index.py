"""semantic_index.py -- meaning, not just words, over the owner's documents (11cl, roadmap item 7).

The knowledge index (document_knowledge.py) is FTS5: it finds passages that share WORDS with the question,
re-ranked by rare words and file names (11bt.1, 11ce.3). It cannot find "the letter about the roof leak"
when the letter says "water ingress through the shingles". This module adds the other half: every chunk
gets an embedding from a small local model through the same Ollama the chat models run on (no egress --
the model host is internal), and a question is matched by cosine similarity as well as by words. The two
lists are fused (reciprocal rank), so a passage strong in either wins and one strong in both wins most.

Posture, in order:
  * nothing here fetches anything from the internet. The embedding model (`OPENFIST_EMBED_MODEL`, default
    nomic-embed-text, 274 MB) is pulled only on the owner's word -- "turn on semantic search" -- through
    the same logged pull the Settings page uses (11an). Until it is resident, everything below is a no-op
    and FTS answers alone, exactly as before;
  * the backfill runs on the scheduler's tick, one batch at a time, so 483 documents become searchable by
    meaning in the background without a request waiting on it; new documents join the queue when indexed;
  * grounding (11ce.3) is not loosened: similarity RE-RANKS and ADDS passages; a question the documents
    may claim is still one that names them or shares a distinctive word. The one addition: when the
    owner names his documents, a passage found by meaning alone counts.
  * pure Python, no numpy: vectors are float32 arrays; a 5 000-chunk scan is well under a second.
"""
import json
import math
import os
import re
import sqlite3
import sqlite_conn
import time
from array import array
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

DEFAULT_EMBED_MODEL = "nomic-embed-text"
EMBED_MODEL = os.getenv("OPENFIST_EMBED_MODEL", DEFAULT_EMBED_MODEL).strip() or DEFAULT_EMBED_MODEL
EMBED_MODEL_SIZE_BYTES = 274_000_000
BACKFILL_BATCH = 48
MAX_SCAN_CHUNKS = 20_000
MIN_SIMILARITY = 0.45              # below this a passage is not "about" the question, whatever the words say
WORKFLOW = "knowledge.semantic"

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS rag_embeddings (chunk_id INTEGER PRIMARY KEY, document_id TEXT, model TEXT NOT NULL,
       dim INTEGER NOT NULL, vector BLOB NOT NULL, embedded_at TEXT)""",
    "CREATE INDEX IF NOT EXISTS rag_embeddings_model ON rag_embeddings(model)",
    "CREATE TABLE IF NOT EXISTS rag_embed_state (key TEXT PRIMARY KEY, value TEXT)",
)

# Set once by the service at start-up (configure): how to embed, and whether the model is on the card's host.
_EMBED: Optional[Callable[[List[str]], List[List[float]]]] = None
_RESIDENT: Optional[Callable[[], bool]] = None
_STATE: Dict[str, Any] = {"resident": None, "checked_at": 0.0, "last_error": ""}
RESIDENT_RECHECK_SECONDS = 120.0


def configure(embed: Optional[Callable[[List[str]], List[List[float]]]], resident: Optional[Callable[[], bool]]) -> None:
    """The service hands in the two things this module must not own: the HTTP call to Ollama, and the model list."""
    global _EMBED, _RESIDENT
    _EMBED, _RESIDENT = embed, resident
    _STATE.update({"resident": None, "checked_at": 0.0})


def available() -> bool:
    """Embeddings can be made right now: configured, and the model is resident (re-checked every two minutes)."""
    if _EMBED is None or _RESIDENT is None:
        return False
    now = time.time()
    if _STATE["resident"] is None or now - float(_STATE["checked_at"]) > RESIDENT_RECHECK_SECONDS:
        try:
            _STATE["resident"] = bool(_RESIDENT())
            _STATE["last_error"] = ""
        except Exception as exc:  # noqa: BLE001 - the model host not answering means "not now", not a crash
            _STATE["resident"] = False
            _STATE["last_error"] = f"{type(exc).__name__}: {exc}"[:160]
        _STATE["checked_at"] = now
    return bool(_STATE["resident"])


def model_in_tags(tags: Any, model: str = EMBED_MODEL) -> bool:
    """Is the embedding model among Ollama's /api/tags models? 'nomic-embed-text' matches 'nomic-embed-text:latest'."""
    rows = tags.get("models") if isinstance(tags, dict) else tags
    want = model.lower().split(":")[0]
    for row in rows or []:
        name = str((row.get("name") if isinstance(row, dict) else row) or "").lower()
        if name == model.lower() or name.split(":")[0] == want:
            return True
    return False


# --------------------------------------------------------------------------- vectors
def pack(vec: Sequence[float]) -> bytes:
    a = array("f", [float(x) for x in vec])
    norm = math.sqrt(sum(x * x for x in a)) or 1.0
    return array("f", [x / norm for x in a]).tobytes()          # stored unit-length: cosine is then a dot product


def unpack(blob: bytes) -> array:
    a = array("f")
    a.frombytes(bytes(blob))
    return a


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _neg_first(item: Any) -> float:
    return -float(item[0])


def _neg_second(item: Any) -> float:
    return -float(item[1])


def _ensure(conn: sqlite3.Connection) -> None:
    for stmt in _SCHEMA:
        conn.execute(stmt)


# --------------------------------------------------------------------------- the backfill
def pending_chunks(db_path: Any, limit: int = BACKFILL_BATCH, model: str = EMBED_MODEL) -> List[Tuple[int, str, str]]:
    """Chunks with no embedding for this model: (chunk_id, document_id, content), oldest first."""
    try:
        with sqlite_conn.connect(str(db_path)) as conn:
            _ensure(conn)
            rows = conn.execute(
                "SELECT c.id, c.document_id, c.content FROM rag_chunks c LEFT JOIN rag_embeddings e ON e.chunk_id = c.id AND e.model = ? "
                "WHERE e.chunk_id IS NULL ORDER BY c.id LIMIT ?", (model, int(limit))).fetchall()
    except sqlite3.Error:
        return []
    return [(int(r[0]), str(r[1] or ""), str(r[2] or "")) for r in rows]


def counts(db_path: Any, model: str = EMBED_MODEL) -> Dict[str, int]:
    try:
        with sqlite_conn.connect(str(db_path)) as conn:
            _ensure(conn)
            total = int(conn.execute("SELECT COUNT(*) FROM rag_chunks").fetchone()[0])
            done = int(conn.execute("SELECT COUNT(*) FROM rag_embeddings e JOIN rag_chunks c ON c.id = e.chunk_id WHERE e.model = ?", (model,)).fetchone()[0])
            stale = int(conn.execute("SELECT COUNT(*) FROM rag_embeddings e LEFT JOIN rag_chunks c ON c.id = e.chunk_id WHERE c.id IS NULL").fetchone()[0])
    except sqlite3.Error:
        return {"chunks": 0, "embedded": 0, "pending": 0, "stale": 0}
    return {"chunks": total, "embedded": done, "pending": max(0, total - done), "stale": stale}


def backfill_once(db_path: Any, embed: Optional[Callable[[List[str]], List[List[float]]]] = None, batch: int = BACKFILL_BATCH,
                  model: str = EMBED_MODEL) -> Dict[str, Any]:
    """One batch: embed the oldest chunks that have no vector; drop vectors whose chunk is gone. Never raises."""
    embed = embed or _EMBED
    if embed is None:
        return {"ok": False, "embedded": 0, "reason": "no embedder configured"}
    todo = pending_chunks(db_path, limit=batch, model=model)
    if not todo:
        try:
            with sqlite_conn.connect(str(db_path)) as conn:
                _ensure(conn)
                conn.execute("DELETE FROM rag_embeddings WHERE chunk_id NOT IN (SELECT id FROM rag_chunks)")
        except sqlite3.Error:
            pass
        return {"ok": True, "embedded": 0, "remaining": 0}
    try:
        vectors = embed([t for _, _, t in todo])
    except Exception as exc:  # noqa: BLE001
        _STATE["last_error"] = f"{type(exc).__name__}: {exc}"[:160]
        return {"ok": False, "embedded": 0, "reason": _STATE["last_error"]}
    if not isinstance(vectors, list) or len(vectors) != len(todo):
        return {"ok": False, "embedded": 0, "reason": f"embedder returned {len(vectors) if isinstance(vectors, list) else 'no'} vectors for {len(todo)} chunks"}
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with sqlite_conn.connect(str(db_path)) as conn:
        _ensure(conn)
        for (chunk_id, doc_id, _), vec in zip(todo, vectors):
            if not vec:
                continue
            conn.execute("INSERT OR REPLACE INTO rag_embeddings(chunk_id, document_id, model, dim, vector, embedded_at) VALUES(?,?,?,?,?,?)",
                         (chunk_id, doc_id, model, len(vec), pack(vec), now))
        conn.execute("INSERT OR REPLACE INTO rag_embed_state(key, value) VALUES('last_backfill', ?)", (now,))
    remaining = counts(db_path, model)["pending"]
    return {"ok": True, "embedded": len(todo), "remaining": remaining}


def tick(db_path: Any) -> Dict[str, Any]:
    """The scheduler's tick calls this: one batch when the model is resident and something is pending; else nothing."""
    if not available():
        return {"ok": True, "embedded": 0, "skipped": "model not resident"}
    if not pending_chunks(db_path, limit=1):
        return {"ok": True, "embedded": 0, "remaining": 0}
    return backfill_once(db_path)


# --------------------------------------------------------------------------- the search
def similar_chunks(db_path: Any, question: str, top_k: int = 12, embed: Optional[Callable[[List[str]], List[List[float]]]] = None,
                   model: str = EMBED_MODEL) -> List[Dict[str, Any]]:
    """The chunks nearest the question by cosine, with their document and file name. [] when off or empty."""
    embed = embed or _EMBED
    text = re.sub(r"\s+", " ", str(question or "")).strip()
    if embed is None or not text:
        return []
    try:
        q = embed([text])
    except Exception as exc:  # noqa: BLE001
        _STATE["last_error"] = f"{type(exc).__name__}: {exc}"[:160]
        return []
    if not q or not q[0]:
        return []
    qv = unpack(pack(q[0]))
    try:
        with sqlite_conn.connect(str(db_path)) as conn:
            _ensure(conn)
            rows = conn.execute(
                "SELECT e.chunk_id, e.document_id, e.vector, c.content, c.chunk_index, d.filename, d.metadata_json "
                "FROM rag_embeddings e JOIN rag_chunks c ON c.id = e.chunk_id JOIN rag_documents d ON d.id = c.document_id "
                "WHERE e.model = ? AND e.dim = ? LIMIT ?", (model, len(qv), MAX_SCAN_CHUNKS)).fetchall()
    except sqlite3.Error:
        return []
    scored: List[Tuple[float, Any]] = []
    for row in rows:
        v = unpack(row[2])
        if len(v) != len(qv):
            continue
        scored.append((dot(qv, v), row))
    scored.sort(key=_neg_first)
    out: List[Dict[str, Any]] = []
    for sim, row in scored[: int(top_k)]:
        if sim < MIN_SIMILARITY:
            break
        try:
            meta = json.loads(row[6] or "{}")
        except Exception:  # noqa: BLE001
            meta = {}
        content = str(row[3] or "")
        if content.startswith("§ "):
            content = content.split("\n", 1)[1] if "\n" in content else ""
        out.append({"content": content, "document_id": row[1], "chunk_index": row[4], "filename": str(row[5] or ""),
                    "source_path": str(meta.get("source_path") or ""), "similarity": round(float(sim), 4), "chunk_id": int(row[0])})
    return out


def fuse(fts_hits: List[Dict[str, Any]], sem_hits: List[Dict[str, Any]], top_k: int = 6, k: float = 20.0) -> List[Dict[str, Any]]:
    """Reciprocal-rank fusion of the two lists, keyed by (document, chunk). A passage in both lists wins most."""
    scores: Dict[Tuple[Any, Any], float] = {}
    rows: Dict[Tuple[Any, Any], Dict[str, Any]] = {}
    for rank, h in enumerate(fts_hits):
        key = (h.get("document_id"), h.get("chunk_index"))
        scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
        rows.setdefault(key, dict(h))
    for rank, h in enumerate(sem_hits):
        key = (h.get("document_id"), h.get("chunk_index"))
        scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
        row = rows.setdefault(key, dict(h))
        row["similarity"] = h.get("similarity")
    ordered = sorted(scores.items(), key=_neg_second)
    out = []
    for key, score in ordered[: int(top_k)]:
        row = dict(rows[key])
        row["fused"] = round(score, 5)
        out.append(row)
    return out


def status_line(db_path: Any) -> str:
    """One sentence for the brief / the learn answer."""
    c = counts(db_path)
    if _EMBED is None:
        return ""
    if not available():
        err = f" ({_STATE['last_error']})" if _STATE.get("last_error") else ""
        return f"Semantic search: off -- the embedding model {EMBED_MODEL} is not on this machine{err}. Say \"turn on semantic search\" to pull it once (about {EMBED_MODEL_SIZE_BYTES // 1_000_000} MB)."
    if c["pending"]:
        return f"Semantic search: on, indexing {c['embedded']} of {c['chunks']} passages so far ({c['pending']} to go)."
    return f"Semantic search: on, {c['embedded']} passages indexed by meaning."


# --------------------------------------------------------------------------- the owner's word: turning it on
_ON_RE = re.compile(r"^(?:please\s+)?(?:turn on|enable|switch on|set up|start)\s+(?:the\s+)?(?:semantic|meaning|vector|embedding)s?\s*(?:search|index|retrieval)?"
                    r"|^(?:please\s+)?(?:pull|download|get|install)\s+(?:the\s+)?embedding\s+model\b", re.I)
_STATUS_RE = re.compile(r"^(?:is\s+(?:the\s+)?semantic\s+search\s+(?:on|working|enabled)|how\s+(?:is|goes)\s+the\s+(?:semantic|embedding)\s+(?:index|search)|semantic\s+search\s+status)\??$", re.I)


def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip().rstrip(".!")
    if not text or len(text) > 120:
        return None
    if _ON_RE.match(text):
        return {"action": "enable"}
    if _STATUS_RE.match(text):
        return {"action": "status"}
    return None


def compile_semantic(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed,
            "steps": [{"tool": "__semantic__", "args": parsed}]}


def _out(ok: bool, public: Dict[str, Any], summary: str) -> Dict[str, Any]:
    return {"key": "semantic", "ok": ok, "result": public, "public": public, "summary": summary}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    what = args.get("action")
    if what == "status":
        line = status_line(db) if db else "No memory database is configured."
        return _out(True, counts(db) if db else {}, line or "Semantic search is not configured on this service.")
    if what == "enable":
        if available():
            c = counts(db) if db else {}
            return _out(True, {"already": True, **c}, "Semantic search is already on. " + (status_line(db) if db else ""))
        start_pull = getattr(ports, "start_model_pull", None)
        if start_pull is None:
            return _out(False, {}, "This service cannot start a model pull.")
        try:
            started = start_pull(EMBED_MODEL)
        except Exception as exc:  # noqa: BLE001
            return _out(False, {}, f"The pull could not start: {exc}")
        _STATE.update({"resident": None, "checked_at": 0.0})
        return _out(True, {"pull": EMBED_MODEL, "started": bool(started)},
                    f"Pulling the embedding model {EMBED_MODEL} (about {EMBED_MODEL_SIZE_BYTES // 1_000_000} MB, once, from the Ollama registry -- "
                    "the only thing this leaves the machine for). When it lands, your documents are indexed by meaning in the background; "
                    "ask \"is semantic search on\" to see the progress.")
    return _out(False, {}, "I didn't understand that request.")
