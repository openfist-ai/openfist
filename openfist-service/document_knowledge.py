"""Learn a folder: extract text from the owner's documents, index it, answer from it.

11bt, 2026-09-18 (the owner: "Is this something we can do with openfist?" after "Train yourself on
all of the data at: C:\\Users\\alex\\Documents\\Job_Search\\"). "Train yourself on" a
folder of one's own documents does not mean fine-tuning a 4B model on twenty PDFs -- hours on the
GPU for a model that still cannot quote a file. It means putting the documents where every later
question is answered FROM them, with the file named. The RAG store existed (SQLite FTS5 behind
/api/rag/ingest) but took only text files through an upload form, could not read PDF or Word, and
the agent loop never consulted it.

This module is pure with respect to openfist_main (no import back). It owns:
  * goal_asks_to_learn_folder() / parse_learn_request(): the sentence -> the folder.
  * extract_text(): PDF (pypdf), DOCX (python-docx), and the text-ish extensions.
  * index_document() / search_documents(): the store, keyed by source path (re-ingest replaces).
  * compile_learn_folder(): the deterministic workflow (host file_search over the folder, then the
    __ingest_documents__ step); render_learn_answer(): what the owner reads.
  * documents_context_for(): retrieved chunks for a question, formatted for a prompt.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import sqlite3
import sqlite_conn
import base64
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import semantic_index   # 11cl: meaning beside words, when the embedding model is on this machine
from own_machine import asks_about_this_pc   # 11fj.1: a question about this PC is the PC's, not the documents

try:  # the service image installs both; the test sandbox may not
    from pypdf import PdfReader
except Exception:  # pragma: no cover
    PdfReader = None  # type: ignore[assignment]
try:
    import docx  # python-docx
except Exception:  # pragma: no cover
    docx = None  # type: ignore[assignment]

LEARN_VERB_REGEX = re.compile(
    r"^\s*(?:please\s+)?(?:train\s+(?:yourself|on)|learn\s+(?:from|about|everything\s+(?:in|about)|the\s+(?:files|documents|contents))?|"
    r"ingest|index|study|read\s+and\s+remember|memori[sz]e|absorb|"
    r"(?:add|load|import)\s+.*?\b(?:to|into)\s+(?:your\s+)?(?:knowledge|memory|index)|"
    r"remember\s+(?:everything|all)\s+(?:in|from|about))\b",
    re.IGNORECASE,
)
_ABS_PATH_REGEX = re.compile(r"(?P<p>(?:[a-zA-Z]:\\|/)[^\s\"'<>|]*)")
_QUOTED_REGEX = re.compile(r"[\"“']([^\"”']{2,})[\"”']")
_STANDARD_FOLDER_REGEX = re.compile(r"\b(?:my\s+)?(documents|downloads|desktop|pictures|videos|music)\b", re.IGNORECASE)

TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".log",
    ".html", ".htm", ".xml", ".rtf", ".py", ".js", ".ts", ".ps1", ".sh", ".bat", ".sql", ".tex",
}
BINARY_EXTENSIONS = {".pdf", ".docx"}
SUPPORTED_EXTENSIONS = sorted(TEXT_EXTENSIONS | BINARY_EXTENSIONS)
MAX_DOCUMENT_BYTES = 25 * 1024 * 1024
INDEX_VERSION = 2   # bump when what goes into the index changes; older documents are re-read on the next learn
CHUNK_WORDS = 350
CHUNK_OVERLAP = 60


# --------------------------------------------------------------------------- the sentence

def goal_asks_to_learn_folder(goal: str) -> bool:
    text = str(goal or "").strip()
    if not text or "?" in text:
        return False
    return bool(LEARN_VERB_REGEX.search(text))


def parse_learn_request(goal: str) -> Dict[str, Any]:
    """The folder to learn: an absolute path, a quoted name, or a standard folder."""
    text = str(goal or "").strip()
    folder = ""
    m = _ABS_PATH_REGEX.search(text)
    if m:
        folder = m.group("p").rstrip(".,;:!)")
    else:
        q = _QUOTED_REGEX.search(text)
        if q:
            folder = q.group(1).strip()
        else:
            sf = _STANDARD_FOLDER_REGEX.search(text)
            if sf:
                folder = sf.group(1).lower()
    return {"folder": folder, "extensions": [e.lstrip(".") for e in SUPPORTED_EXTENSIONS]}


# 11bt.1: "Remind me how my last interview with globex went" is a question without a question
# mark or a wh-word. Recall verbs count; so does "in/from my notes|documents|files".
DOCUMENT_QUESTION_REGEX = re.compile(
    r"^\s*(?:what|which|who|whom|whose|when|where|how|why|did|do|does|is|are|was|were|have|has|"
    r"tell\s+me|summari[sz]e|list|describe|give\s+me|explain|according\s+to|"
    r"remind\s+me|recall|do\s+you\s+remember|what\s+do\s+you\s+know|look\s+up|check\s+my|"
    r"(?:please\s+)?(?:pull|bring)\s+up)\b|\?\s*$|\b(?:in|from)\s+my\s+(?:notes|documents|files|resume|cv)\b",
    re.IGNORECASE,
)


def goal_is_document_question(goal: str, action_patterns: Tuple[Any, ...] = (), is_find_request: Optional[Callable[[str], bool]] = None) -> bool:
    """A question, not an order: the shape that may be answered from indexed documents. The caller
    hands over its action-intent patterns so an order ("open my resume") is never sent to the
    synthesizer because a chunk happened to match."""
    text = str(goal or "").strip()
    if not text or goal_asks_to_learn_folder(text) or (is_find_request and is_find_request(text)):
        return False
    if any(p.search(text) for p in action_patterns if p is not None):
        return False
    if asks_about_this_pc(text):     # 11fj.1 (runs 513, 515): the PC answers questions about itself, not his notes
        return False
    return bool(DOCUMENT_QUESTION_REGEX.search(text))


def compile_learn_folder(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    if not goal_asks_to_learn_folder(goal):
        return None
    if "file_search" not in host_tools_set or "file_fetch" not in host_tools_set:
        return None
    parsed = parse_learn_request(goal)
    if not parsed["folder"]:
        return None
    return {
        "workflow": "knowledge.learn_folder",
        "evidence": "captured",
        "inputs": parsed,
        "steps": [
            {
                "tool": "file_search",
                "args": {"query": "", "roots": [parsed["folder"]], "extensions": parsed["extensions"], "max_results": 2000},
                "capture": {"read_back_key": "file_search"},
            },
            {
                "tool": "__ingest_documents__",
                "args": {"from_context": "file_search"},
                "when": {"context_present": "file_search.matches"},
            },
        ],
    }


# --------------------------------------------------------------------------- the text

def extract_text(name: str, data: bytes) -> Tuple[str, str]:
    """(text, note). note is '' on success or says why there is no text."""
    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    if len(data) > MAX_DOCUMENT_BYTES:
        return "", f"skipped: {len(data)} bytes is over the {MAX_DOCUMENT_BYTES} cap"
    if ext == ".pdf":
        if PdfReader is None:
            return "", "skipped: pypdf is not installed in the service"
        try:
            reader = PdfReader(io.BytesIO(data))
            pages = [(page.extract_text() or "") for page in reader.pages]
        except Exception as exc:  # pylint: disable=broad-except
            return "", f"skipped: could not read PDF ({exc.__class__.__name__})"
        text = "\n\n".join(p.strip() for p in pages if p.strip())
        return (text, "") if text.strip() else ("", "skipped: PDF has no extractable text (scanned?)")
    if ext == ".docx":
        if docx is None:
            return "", "skipped: python-docx is not installed in the service"
        try:
            document = docx.Document(io.BytesIO(data))
            parts = [p.text for p in document.paragraphs if p.text.strip()]
            for table in document.tables:
                for row in table.rows:
                    cells = [c.text.strip() for c in row.cells if c.text.strip()]
                    if cells:
                        parts.append(" | ".join(cells))
        except Exception as exc:  # pylint: disable=broad-except
            return "", f"skipped: could not read DOCX ({exc.__class__.__name__})"
        text = "\n".join(parts)
        return (text, "") if text.strip() else ("", "skipped: DOCX has no text")
    if ext in TEXT_EXTENSIONS:
        text = data.decode("utf-8", errors="replace")
        if ext in {".html", ".htm", ".xml"}:
            text = re.sub(r"<[^>]+>", " ", text)
        return (text, "") if text.strip() else ("", "skipped: empty")
    return "", f"skipped: {ext or 'no extension'} is not a supported document type"


def chunk_text(text: str, chunk_words: int = CHUNK_WORDS, overlap: int = CHUNK_OVERLAP) -> List[str]:
    words = str(text or "").split()
    if not words:
        return []
    chunks: List[str] = []
    i = 0
    step = max(1, chunk_words - overlap)
    while i < len(words):
        chunks.append(" ".join(words[i:i + chunk_words]))
        i += step
    return chunks


# --------------------------------------------------------------------------- the store

def ensure_document_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS rag_documents (
        id TEXT PRIMARY KEY, filename TEXT NOT NULL, content_type TEXT DEFAULT 'text/plain',
        chunk_count INTEGER DEFAULT 0, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, metadata_json TEXT DEFAULT '{}')""")
    conn.execute("""CREATE TABLE IF NOT EXISTS rag_chunks (
        id INTEGER PRIMARY KEY AUTOINCREMENT, document_id TEXT NOT NULL REFERENCES rag_documents(id) ON DELETE CASCADE,
        chunk_index INTEGER NOT NULL, content TEXT NOT NULL, tokens_approx INTEGER DEFAULT 0)""")
    conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS rag_fts USING fts5(content, document_id UNINDEXED, chunk_id UNINDEXED)")


_PATH_HEADER = "§ "


def _path_header(source_path: str) -> str:
    """The folder and file name, as words, prepended to every passage in the FTS index so that
    "globex" finds the files that live in the Globex folder even when the text never says
    the company's name. Stripped again on read."""
    words = re.sub(r"[\\/_.\-]+", " ", str(source_path or "")).strip()
    return f"{_PATH_HEADER}{words}\n" if words else ""


def _strip_path_header(content: str) -> str:
    text = str(content or "")
    if text.startswith(_PATH_HEADER):
        return text.split("\n", 1)[1] if "\n" in text else ""
    return text


def _document_id_for(source_path: str) -> str:
    # Stable per source path, so learning the same folder twice replaces rather than duplicates.
    return "src-" + hashlib.sha256(str(source_path).lower().encode("utf-8")).hexdigest()[:24]


def document_is_current(db_path: Any, source_path: str, modified: str, size: int) -> bool:
    """Already indexed from this exact version of the file (same mtime and size)? Then learning the
    folder again costs nothing for it -- 500 files must not mean 500 fetches every time."""
    if not modified:
        return False
    try:
        with sqlite_conn.connect(str(db_path)) as conn:
            ensure_document_schema(conn)
            row = conn.execute("SELECT metadata_json FROM rag_documents WHERE id = ?", (_document_id_for(source_path),)).fetchone()
    except sqlite3.Error:
        return False
    if not row:
        return False
    try:
        meta = json.loads(row[0] or "{}")
    except Exception:
        return False
    return (str(meta.get("modified") or "") == str(modified) and int(meta.get("size") or -1) == int(size)
            and int(meta.get("index_version") or 0) == INDEX_VERSION)


def index_document(db_path: Any, source_path: str, name: str, text: str, mime_type: str = "", now_iso: str = "",
                   modified: str = "", size: int = 0) -> Dict[str, Any]:
    chunks = chunk_text(text)
    doc_id = _document_id_for(source_path)
    meta = {"source_path": source_path, "chars": len(text), "modified": modified, "size": int(size), "index_version": INDEX_VERSION}
    header = _path_header(source_path)
    with sqlite_conn.connect(str(db_path)) as conn:
        ensure_document_schema(conn)
        conn.execute("DELETE FROM rag_fts WHERE document_id = ?", (doc_id,))
        conn.execute("DELETE FROM rag_chunks WHERE document_id = ?", (doc_id,))
        conn.execute("DELETE FROM rag_documents WHERE id = ?", (doc_id,))
        conn.execute(
            "INSERT INTO rag_documents (id, filename, content_type, chunk_count, created_at, metadata_json) VALUES (?, ?, ?, ?, ?, ?)",
            (doc_id, name, mime_type or "text/plain", len(chunks), now_iso or "", json.dumps(meta)),
        )
        for idx, chunk in enumerate(chunks):
            conn.execute("INSERT INTO rag_chunks (document_id, chunk_index, content, tokens_approx) VALUES (?, ?, ?, ?)",
                         (doc_id, idx, chunk, len(chunk.split())))
            conn.execute("INSERT INTO rag_fts (content, document_id, chunk_id) VALUES (?, ?, ?)", (header + chunk, doc_id, idx))
        conn.commit()
    return {"id": doc_id, "name": name, "source_path": source_path, "chunks": len(chunks), "chars": len(text)}


_FTS_TOKEN_REGEX = re.compile(r"[A-Za-z0-9][A-Za-z0-9_'-]*")
_QUESTION_STOP = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "is", "are", "was", "were", "be", "my", "me", "i",
    "you", "your", "what", "which", "who", "when", "where", "how", "why", "did", "do", "does", "have", "has", "had",
    "tell", "about", "with", "from", "that", "this", "it", "at", "by", "as", "all", "any", "list", "show", "give",
    "summarize", "summarise", "please", "can", "could", "would", "should", "there", "their", "them", "they", "we",
}


_RECALL_STOP = _QUESTION_STOP | {"remind", "recall", "remember", "last", "went", "went", "recent", "latest", "again", "know", "notes"}


def search_documents(db_path: Any, question: str, top_k: int = 6) -> List[Dict[str, Any]]:
    """FTS5 over the indexed chunks, re-ranked by how many of the question's words a passage (or
    its file's path) contains. 11bt.1: plain bm25 over an OR query put six generic "interview"
    templates above the three Globex files for "how did my last interview with globex go" --
    the rare word has to count for more than the common one, and the folder name is evidence too.
    [] when nothing is indexed or nothing matches."""
    tokens = [t for t in _FTS_TOKEN_REGEX.findall(str(question or "")) if t.lower() not in _RECALL_STOP and len(t) > 1]
    if not tokens:
        return []
    wanted = {t.lower() for t in tokens[:20]}
    fts_query = " OR ".join('"' + t.replace('"', '') + '"' for t in tokens[:20])
    try:
        with sqlite_conn.connect(str(db_path)) as conn:
            ensure_document_schema(conn)
            rows = conn.execute(
                """SELECT rag_fts.content, rag_fts.document_id, rag_fts.chunk_id, rag_documents.filename,
                          rag_documents.metadata_json, bm25(rag_fts) AS score
                   FROM rag_fts JOIN rag_documents ON rag_documents.id = rag_fts.document_id
                   WHERE rag_fts MATCH ? ORDER BY score LIMIT ?""",
                (fts_query, int(top_k) * 8),
            ).fetchall()
    except sqlite3.Error:
        return []
    out: List[Dict[str, Any]] = []
    for content, doc_id, chunk_id, filename, meta_json, score in rows:
        try:
            meta = json.loads(meta_json or "{}")
        except Exception:
            meta = {}
        source_path = str(meta.get("source_path") or "")
        content = _strip_path_header(content)
        haystack = (str(content) + " " + filename + " " + source_path).lower()
        covered = sum(1 for w in wanted if w in haystack)
        # 11bt.2: a question word in the FILE NAME ("1Interview - Chad...") outranks the same word
        # repeated in a body -- the job description mentioned "interview" too, and won on bm25.
        in_name = sum(1 for w in wanted if w in filename.lower())
        out.append({"content": content, "document_id": doc_id, "chunk_index": chunk_id, "filename": filename,
                    "source_path": source_path, "score": float(score), "covered": covered, "in_name": in_name})
    out.sort(key=lambda h: (-h["covered"], -h["in_name"], h["score"]))
    return out[:int(top_k)]


# 11ce.3 (2026-09-28, the first nightly bench): "hi there, how are you today?" and "which programs are running
# right now" were answered "the documents do not contain the answer" -- an OR query over 483 documents finds a
# chunk for almost any word ("today", "programs"), so the lane claimed every question. A question is the
# documents' to answer only when it NAMES them ("in my notes", "my resume") or shares a DISTINCTIVE word with
# the passage that answers it -- one that occurs in few chunks (Globex, Initech, a person's name), not one
# that occurs everywhere. Document frequency is the measure; the corpus decides, not a word list.
RARE_TERM_FRACTION = 0.03
RARE_TERM_MIN_CHARS = 4
_NAMES_DOCUMENTS_RE = re.compile(r"\b(?:in|from|per|according\s+to)\s+(?:my|the|those|these)\s+(?:notes|documents|docs|files|resume|cv|"
                                 r"folder|pdfs?|letters?|contracts?|records)\b|\bmy\s+(?:resume|cv|notes|documents|docs|contract|lease)\b|"
                                 r"\bwhat\s+do\s+you\s+know\s+about\b|\bdo\s+you\s+remember\b|\bremind\s+me\b", re.IGNORECASE)


def distinctive_terms(db_path: Any, question: str) -> List[str]:
    """The question's content words that are rare in the index (in at most RARE_TERM_FRACTION of the chunks)."""
    tokens = [t for t in _FTS_TOKEN_REGEX.findall(str(question or "")) if t.lower() not in _RECALL_STOP and len(t) >= RARE_TERM_MIN_CHARS]
    if not tokens:
        return []
    out: List[str] = []
    try:
        with sqlite_conn.connect(str(db_path)) as conn:
            ensure_document_schema(conn)
            total = int(conn.execute("SELECT COUNT(*) FROM rag_fts").fetchone()[0] or 0)
            if not total:
                return []
            ceiling = max(3, int(total * RARE_TERM_FRACTION))
            for t in dict.fromkeys(x.lower() for x in tokens[:20]):
                df = int(conn.execute("SELECT COUNT(*) FROM rag_fts WHERE rag_fts MATCH ?", ('"' + t.replace('"', "") + '"',)).fetchone()[0] or 0)
                if 0 < df <= ceiling:
                    out.append(t)
    except sqlite3.Error:
        return []
    return out


def question_is_grounded(db_path: Any, question: str, hits: List[Dict[str, Any]]) -> bool:
    """May the documents claim this question? Yes when it names them, or when the best passage carries one
    of the question's distinctive words."""
    if not hits:
        return False
    if _NAMES_DOCUMENTS_RE.search(str(question or "")):
        return True
    rare = distinctive_terms(db_path, question)
    if not rare:
        return False
    top = hits[0]
    haystack = (str(top.get("content") or "") + " " + str(top.get("filename") or "") + " " + str(top.get("source_path") or "")).lower()
    return any(t in haystack for t in rare)


def documents_context_for(db_path: Any, question: str, top_k: int = 6, max_chars: int = 6000) -> str:
    """The retrieved chunks as a prompt block, or '' when the store has nothing for this question -- or when the
    question is not the documents' to answer (11ce.3: it neither names them nor shares a distinctive word)."""
    hits = search_documents(db_path, question, top_k=top_k)
    if semantic_index.available():                                  # 11cl: the passages nearest by meaning join the words' list
        sem = semantic_index.similar_chunks(db_path, question, top_k=int(top_k) * 2)
        if hits and sem:
            hits = semantic_index.fuse(hits, sem, top_k=top_k)
        elif sem and not hits and _NAMES_DOCUMENTS_RE.search(str(question or "")):
            hits = sem[: int(top_k)]                                  # named documents, found by meaning alone: grounded (11ce.3 kept otherwise)
    if not hits or not question_is_grounded(db_path, question, hits):
        return ""
    lines: List[str] = []
    used = 0
    for h in hits:
        body = str(h["content"]).strip()
        if used + len(body) > max_chars:
            body = body[: max(0, max_chars - used)].rstrip()
        if not body:
            break
        lines.append(f"[{h['filename']}]\n{body}")
        used += len(body)
    return "\n\n".join(lines)


async def ingest_matches(search: Any, *, execute_tool: Callable[..., Awaitable[Dict[str, Any]]],
                         unwrap: Callable[[Dict[str, Any]], Dict[str, Any]], db_path: Any, now_iso: str,
                         describe_error: Callable[[str, BaseException], str]) -> Dict[str, Any]:
    """Every file a file_search listing found -> host file_fetch -> text -> the index.
    Returns {"indexed": [...], "skipped": [{"name", "reason"}]}; nothing raises past a file."""
    search = search if isinstance(search, dict) else {}
    matches = search.get("matches") if isinstance(search.get("matches"), list) else []
    indexed: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    unchanged: List[Dict[str, Any]] = []
    for m in matches:
        if not isinstance(m, dict):
            continue
        path = str(m.get("path") or "")
        name = str(m.get("name") or path.replace("/", "\\").rsplit("\\", 1)[-1])
        modified, size = str(m.get("modified") or ""), int(m.get("bytes") or 0)
        if document_is_current(db_path, path, modified, size):
            unchanged.append({"name": name, "source_path": path})
            continue
        try:
            raw = await execute_tool(tool="file_fetch", args={"path": path}, timeout_seconds=90)
        except Exception as exc:  # pylint: disable=broad-except
            skipped.append({"name": name, "reason": describe_error("file_fetch", exc)})
            continue
        payload = unwrap(raw)
        b64 = str(payload.get("content_base64") or "")
        if raw.get("ok", False) and payload.get("ok", False) and not b64:
            skipped.append({"name": name, "reason": "skipped: empty file (0 bytes)"})
            continue
        if not raw.get("ok", False) or not b64:
            skipped.append({"name": name, "reason": str(raw.get("error") or payload.get("error") or "file_fetch failed")})
            continue
        try:
            data = base64.b64decode(b64, validate=False)
        except Exception:  # pylint: disable=broad-except
            skipped.append({"name": name, "reason": "bad base64 from file_fetch"})
            continue
        text, note = extract_text(name, data)
        if not text:
            skipped.append({"name": name, "reason": note})
            continue
        indexed.append(index_document(db_path, path, name, text, str(payload.get("mime_type") or ""), now_iso,
                                      modified=modified, size=size))
    return {"indexed": indexed, "skipped": skipped, "unchanged": unchanged}


# --------------------------------------------------------------------------- the answer

def render_learn_answer(workflow: Dict[str, Any], context: Dict[str, Any]) -> str:
    inputs = workflow.get("inputs") if isinstance(workflow.get("inputs"), dict) else {}
    search = context.get("file_search") if isinstance(context.get("file_search"), dict) else {}
    ingest = context.get("ingest") if isinstance(context.get("ingest"), dict) else {}
    folder = str(inputs.get("folder") or "")
    matches = search.get("matches") if isinstance(search.get("matches"), list) else []
    if not matches:
        return (f"**Nothing to learn under `{folder}`** — no supported documents there "
                f"({', '.join(e.lstrip('.') for e in SUPPORTED_EXTENSIONS[:8])}, …). "
                "I only read the standard folders and `OPENFIST_HOST_READABLE_ROOTS`.")
    indexed = ingest.get("indexed") if isinstance(ingest.get("indexed"), list) else []
    skipped = ingest.get("skipped") if isinstance(ingest.get("skipped"), list) else []
    unchanged = ingest.get("unchanged") if isinstance(ingest.get("unchanged"), list) else []
    total_chunks = sum(int(d.get("chunks") or 0) for d in indexed)
    lines = [f"**Learned {len(indexed)} document{'s' if len(indexed) != 1 else ''} from `{folder}`** "
             f"({total_chunks} passages indexed"
             + (f"; {len(unchanged)} already known and unchanged" if unchanged else "")
             + "). Ask me anything about them and I will answer from the files and name the source.", ""]
    for d in indexed[:40]:
        lines.append(f"- `{d.get('name')}` — {int(d.get('chunks') or 0)} passages, {int(d.get('chars') or 0):,} characters")
    if len(indexed) > 40:
        lines.append(f"- … and {len(indexed) - 40} more")
    if skipped:
        lines.append("")
        lines.append(f"Skipped {len(skipped)}:")
        for s in skipped[:15]:
            lines.append(f"- `{s.get('name')}` — {s.get('reason')}")
        if len(skipped) > 15:
            lines.append(f"- … and {len(skipped) - 15} more")
    if search.get("truncated"):
        lines.append("")
        lines.append("(The folder has more files than one pass lists; the newest were read first.)")
    semantic = semantic_index.status_line(context.get("db_path") or "") if context.get("db_path") else ""
    if semantic:
        lines.append("")
        lines.append(semantic)
    return "\n".join(lines)


# ----------------------------------------------------------------------------- 11dd: the documents are a source, not a wall
# Live 2026-10-02: "How much tax does Devin's take as the winner of Big Brother with $810,000?" shared one distinctive
# word with an indexed passage, went to the documents lane, and the whole answer was "The owner's documents do not
# contain the answer." -- a true sentence and a useless reply, scored 2/2. When the documents say they have nothing,
# the question goes to the model's own knowledge, labelled as such.
_BLANK_RE = re.compile(
    r"\b(?:do(?:es)?\s+not|don'?t|doesn'?t|did\s+not|didn'?t|cannot|can'?t)\s+(?:contain|include|cover|mention|have|provide|address|answer)\b"
    r"|\bnot\s+(?:found|present|covered|mentioned|available|addressed)\s+in\s+(?:the\s+|your\s+|any\s+)?(?:owner'?s?\s+)?(?:provided\s+)?documents?\b"
    r"|\bno\s+(?:information|answer|mention|data|reference)\b[^.]{0,80}\bdocuments?\b"
    r"|\bdocuments?\b[^.]{0,80}\b(?:no|not|nothing)\b[^.]{0,40}\b(?:answer|information|mention)\b",
    re.IGNORECASE,
)


def answer_is_blank(text: str) -> bool:
    """True when a documents-lane answer is only 'the documents do not have it' -- short and saying so."""
    t = str(text or "").strip()
    return bool(t) and len(t) <= 400 and bool(_BLANK_RE.search(t))


async def answer_from_general_knowledge(blank_answer: str, question: str,
                                        chat: Callable[[List[Dict[str, str]]], Awaitable[Dict[str, Any]]], length_rule: str) -> str:
    """The same question, asked of the model's own knowledge, labelled as such. Falls back to the blank answer if the
    model gives nothing."""
    q = str(question or "").strip()
    if not q:
        return blank_answer
    prompt = ("The owner's indexed documents do not cover this question, so answer it from your general knowledge. "
              "Answer directly; if a figure is approximate or depends on something (a year, a place, a rate), say so in one clause. "
              "Do not mention documents.\n\n"
              f"The user asked: {q}\n\n{length_rule}")
    try:
        data = await chat([{"role": "system", "content": "You are a knowledgeable assistant. Answer the question directly."},
                           {"role": "user", "content": prompt}])
    except Exception:  # noqa: BLE001
        return blank_answer
    text = str((data or {}).get("content") or ((data or {}).get("message") or {}).get("content") or "").strip()
    if not text:
        return blank_answer
    return text   # 11df: just the answer (the documents lane's "they don't cover this" is not the reply)
