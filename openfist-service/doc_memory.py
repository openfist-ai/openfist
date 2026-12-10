"""doc_memory.py -- the plan's open item from §10w (REQUIREMENTS 11fk.4): what OpenFist learned from the owner's files,
and "forget that folder".

"learn my Documents folder" (11bt) indexes passages of his files so his questions are answered from them. Until now he
could not ask what it had learned, nor take a folder back out. Now:

  "what have you learned from my files?" / "which folders have you learned?" / "show the learned documents"
      -> the learned folders, each with how many documents and passages and when, newest first (uploads apart).
  "forget my Legal folder" / "forget what you learned from D:\\contracts" / "unlearn D:\\old" / "forget the file
  lease.docx"
      -> every passage of those documents leaves the index (words, meanings, the documents' records). His files are
         never touched; "learn my <folder> folder" learns them again. A name that matches nothing learned is said so,
         with the folders it does know.
"""
import json
import re
import sqlite3
import sqlite_conn
from typing import Any, Dict, List, Optional

_KINDS = r"(?:folder|directory|documents|docs|files)"
_LIST_RE = re.compile(
    r"^\s*(?:what|which)\s+(?:files|documents|docs|folders)\s+(?:have|did)\s+you\s+(?:learned|learnt|learn|read|indexed|index|studied)(?:\s+from)?\s*[?.!]*\s*$|"
    r"^\s*what\s+(?:have|did)\s+you\s+(?:learned|learnt|learn)\s+from\s+(?:my\s+)?(?:files|documents|docs|folders|computer|pc)\s*[?.!]*\s*$|"
    r"^\s*(?:show|list)\s+(?:me\s+)?(?:the\s+|my\s+|your\s+)?(?:learned|indexed)\s+(?:folders|documents|files|docs)\s*[?.!]*\s*$", re.I)
_FORGET_RES = [
    re.compile(r"^\s*(?:please\s+)?(?:forget|unlearn)\s+(?:everything\s+|what\s+|all\s+)?(?:you\s+(?:learned|learnt|know)\s+(?:from|about|in)\s+)?"
               r"(?:the\s+|my\s+)?(?P<what>[A-Za-z]:[\\/][^?!]*?|~[\\/][^?!]*?|/[^?!]*?|[\w .&'-]{1,60}?)\s+" + _KINDS + r"\s*[.!]*\s*$", re.I),
    re.compile(r"^\s*(?:please\s+)?(?:forget|unlearn)\s+(?:everything\s+|what\s+|all\s+)?you\s+(?:learned|learnt)\s+from\s+(?:the\s+|my\s+)?(?P<what>.+?)\s*[.!]*\s*$", re.I),
    re.compile(r"^\s*(?:please\s+)?unlearn\s+(?:the\s+|my\s+)?(?P<what>.+?)\s*[.!]*\s*$", re.I),
    re.compile(r"^\s*(?:please\s+)?(?:forget|unlearn)\s+(?:the\s+)?(?:file|document)\s+(?P<what>.+?)\s*[.!]*\s*$", re.I),
]


def compile_doc_memory(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    g = str(goal or "")
    if _LIST_RE.match(g):
        args: Dict[str, Any] = {"op": "list"}
    else:
        m = next((r.match(g) for r in _FORGET_RES if r.match(g)), None)
        if not m:
            return None
        what = m.group("what").strip().strip("\"'").rstrip("\\/")
        if not what or what.lower() in ("it", "that", "this", "them"):
            return None
        args = {"op": "forget", "what": what}
    return {"workflow": "knowledge.documents", "evidence": "captured", "terminal": True, "inputs": args,
            "steps": [{"tool": "__doc_memory__", "args": args}]}


def learned(db_path: Any) -> List[Dict[str, Any]]:
    try:
        with sqlite_conn.connect(str(db_path)) as conn:
            rows = conn.execute("SELECT id, filename, chunk_count, created_at, metadata_json FROM rag_documents").fetchall()
    except sqlite3.Error:
        return []
    out = []
    for doc_id, name, chunks, created, meta in rows:
        try:
            m = json.loads(meta or "{}")
        except ValueError:
            m = {}
        out.append({"id": doc_id, "name": str(name or ""), "chunks": int(chunks or 0), "at": str(created or ""),
                    "path": str(m.get("source_path") or "")})
    return out


def _parts(path: str) -> List[str]:
    return [p for p in re.split(r"[\\/]+", path) if p]


def folder_of(path: str) -> str:
    parts = re.split(r"([\\/]+)", path)
    return "".join(parts[:-2]) if len(parts) > 2 else ""


def folders(docs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by: Dict[str, Dict[str, Any]] = {}
    for d in docs:
        key = folder_of(d["path"]) if d["path"] else "(uploaded in the app)"
        f = by.setdefault(key, {"folder": key, "documents": 0, "passages": 0, "latest": ""})
        f["documents"] += 1
        f["passages"] += d["chunks"]
        f["latest"] = max(f["latest"], d["at"])
    return sorted(by.values(), key=lambda f: f["latest"], reverse=True)


def matching(docs: List[Dict[str, Any]], what: str) -> List[Dict[str, Any]]:
    """A path: the documents under it (or that file). A name: documents in a folder of that name, else files of it."""
    w = what.strip().lower().replace("/", "\\")
    if re.match(r"^(?:[a-z]:\\|\\\\|~\\|\\)", w):
        prefix = w.rstrip("\\") + "\\"
        return [d for d in docs if d["path"] and (d["path"].lower().replace("/", "\\") + "\\").startswith(prefix)]
    in_folder = [d for d in docs if d["path"] and any(p.lower() == w for p in _parts(d["path"])[:-1])]
    if in_folder:
        return in_folder
    return [d for d in docs if d["name"].lower() == w or (d["path"] and _parts(d["path"])[-1].lower() == w)]


def forget(db_path: Any, doc_ids: List[str]) -> int:
    """Every trace of those documents in the index; returns how many passages left it. The files are not touched."""
    if not doc_ids:
        return 0
    marks = ",".join("?" for _ in doc_ids)
    with sqlite_conn.connect(str(db_path)) as conn:
        passages = conn.execute(f"SELECT COUNT(*) FROM rag_chunks WHERE document_id IN ({marks})", doc_ids).fetchone()[0]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
        for table in ("rag_embeddings", "rag_fts", "rag_chunks"):
            if table in tables:
                conn.execute(f"DELETE FROM {table} WHERE document_id IN ({marks})", doc_ids)
        conn.execute(f"DELETE FROM rag_documents WHERE id IN ({marks})", doc_ids)
        conn.commit()
    return int(passages or 0)


def render_folders(fs: List[Dict[str, Any]]) -> str:
    if not fs:
        return "I haven't learned from any of your files yet. Say \"learn my Documents folder\" (or any folder) and I'll answer from it."
    total = sum(f["documents"] for f in fs)
    lines = [f"I've learned from {total} document{'s' if total != 1 else ''} in {len(fs)} folder{'s' if len(fs) != 1 else ''} (newest first):"]
    for f in fs[:30]:
        lines.append(f"- {f['folder']} — {f['documents']} document(s), {f['passages']} passage(s)" + (f", last learned {f['latest'][:16].replace('T', ' ')}" if f["latest"] else ""))
    lines.append("Say \"forget the <name> folder\" to take one out; your files stay as they are.")
    return "\n".join(lines)


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = raw_step.get("args") if isinstance(raw_step.get("args"), dict) else {}
    db = getattr(ports, "db_path", "")
    docs = learned(db)
    if args.get("op") == "list":
        fs = folders(docs)
        return {"key": "doc_memory", "ok": True, "result": {"folders": len(fs)}, "public": {"folders": len(fs)}, "summary": render_folders(fs)}
    what = str(args.get("what") or "")
    hit = matching(docs, what)
    if not hit:
        known = ", ".join(f["folder"] for f in folders(docs)[:8]) or "none yet"
        msg = f"I haven't learned anything from \"{what}\", so there was nothing to forget. Folders I've learned: {known}."
        return {"key": "doc_memory", "ok": True, "result": {"forgot": 0}, "public": {"forgot": 0}, "summary": msg}
    passages = forget(db, [d["id"] for d in hit])
    where = sorted({folder_of(d["path"]) or "(uploaded in the app)" for d in hit})
    msg = (f"Forgot {len(hit)} document{'s' if len(hit) != 1 else ''} ({passages} passage{'s' if passages != 1 else ''}) from "
           + ", ".join(where[:5]) + (" …" if len(where) > 5 else "")
           + ". I won't answer from them any more. Your files are untouched; \"learn\" the folder again to bring it back.")
    return {"key": "doc_memory", "ok": True, "result": {"forgot": len(hit), "passages": passages}, "public": {"forgot": len(hit)}, "summary": msg}
