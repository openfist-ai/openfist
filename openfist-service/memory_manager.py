"""Long-term memory manager — taught processes and persistent user knowledge.

Provides CRUD for user-taught processes (named multi-step procedures triggered
by phrases) and user knowledge entries (persistent facts/preferences/rules).
Uses the same SQLite database as the main memory system.
"""

import json
import os
import re
import sqlite3
import sqlite_conn
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# DB path — same database as main memory system
# ---------------------------------------------------------------------------

_DEFAULT_MEMORY_DB = os.getenv("OPENFIST_MEMORY_DB", "/data/openfist.db")


def _get_db_path() -> Path:
    return Path(os.getenv("OPENFIST_MEMORY_DB", _DEFAULT_MEMORY_DB)).resolve()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

def ensure_longterm_tables() -> None:
    """Create taught_processes and user_knowledge tables if they don't exist."""
    db_path = _get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite_conn.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS taught_processes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                name TEXT NOT NULL UNIQUE,
                description TEXT NOT NULL DEFAULT '',
                trigger_phrases TEXT NOT NULL DEFAULT '[]',
                steps TEXT NOT NULL DEFAULT '[]',
                tags TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                version INTEGER NOT NULL DEFAULT 1,
                meta_json TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_taught_processes_name
            ON taught_processes(name)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_taught_processes_enabled
            ON taught_processes(enabled)
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_knowledge (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                category TEXT NOT NULL DEFAULT 'general',
                content TEXT NOT NULL,
                keywords TEXT NOT NULL DEFAULT '',
                priority INTEGER NOT NULL DEFAULT 5,
                enabled INTEGER NOT NULL DEFAULT 1,
                meta_json TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_user_knowledge_category
            ON user_knowledge(category, priority, id)
            """
        )
        conn.commit()


# ---------------------------------------------------------------------------
# Tokenization (lightweight, matches main memory system style)
# ---------------------------------------------------------------------------

_STOP_WORDS = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "then", "when",
    "you", "are", "was", "were", "been", "have", "has", "had", "not",
    "but", "can", "will", "all", "each", "into", "also", "its", "any",
})


def _tokenize(text: str, max_tokens: int = 80) -> List[str]:
    """Extract lowercase alpha-numeric tokens, skipping short/stop words."""
    seen: set = set()
    out: List[str] = []
    for tok in re.findall(r"[a-zA-Z0-9_]+", (text or "").lower()):
        if len(tok) < 3 or tok.isdigit() or tok in seen or tok in _STOP_WORDS:
            continue
        seen.add(tok)
        out.append(tok)
        if len(out) >= max_tokens:
            break
    return out


# ---------------------------------------------------------------------------
# Taught Processes — CRUD
# ---------------------------------------------------------------------------

def _parse_json_list(raw: str) -> list:
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError, json.JSONDecodeError):
        return []


def _parse_json_dict(raw: str) -> dict:
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def _row_to_process(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": int(row["id"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
        "name": str(row["name"]),
        "description": str(row["description"] or ""),
        "trigger_phrases": _parse_json_list(row["trigger_phrases"]),
        "steps": _parse_json_list(row["steps"]),
        "tags": str(row["tags"] or "").split() if row["tags"] else [],
        "enabled": bool(row["enabled"]),
        "version": int(row["version"]),
        "meta": _parse_json_dict(row["meta_json"]),
    }


def _row_to_knowledge(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": int(row["id"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
        "category": str(row["category"] or "general"),
        "content": str(row["content"]),
        "keywords": str(row["keywords"] or "").split() if row["keywords"] else [],
        "priority": int(row["priority"]),
        "enabled": bool(row["enabled"]),
        "meta": _parse_json_dict(row["meta_json"]),
    }


def create_process(
    name: str,
    trigger_phrases: List[str],
    steps: List[Dict[str, Any]],
    description: str = "",
    tags: Optional[List[str]] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Create a new taught process. Raises ValueError if name already exists."""
    safe_name = name.strip().lower()
    if not safe_name:
        raise ValueError("Process name is required")
    if not steps:
        raise ValueError("At least one step is required")

    # Normalize steps: ensure order field
    normalized_steps: List[Dict[str, Any]] = []
    for idx, step in enumerate(steps):
        s = dict(step) if isinstance(step, dict) else {"instruction": str(step)}
        s.setdefault("order", idx + 1)
        normalized_steps.append(s)

    safe_triggers = [t.strip().lower() for t in trigger_phrases if t.strip()]
    if not safe_triggers:
        safe_triggers = [safe_name]

    safe_tags = " ".join(t.strip().lower() for t in (tags or []) if t.strip())
    safe_meta = meta if isinstance(meta, dict) else {}
    now = _utc_now_iso()

    with sqlite_conn.connect(str(_get_db_path())) as conn:
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(
                """
                INSERT INTO taught_processes
                    (created_at, updated_at, name, description, trigger_phrases, steps, tags, enabled, version, meta_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1, ?)
                """,
                (
                    now, now, safe_name, description.strip(),
                    json.dumps(safe_triggers, ensure_ascii=False),
                    json.dumps(normalized_steps, ensure_ascii=False),
                    safe_tags,
                    json.dumps(safe_meta, ensure_ascii=False),
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM taught_processes WHERE name = ?", (safe_name,)
            ).fetchone()
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Process '{safe_name}' already exists") from exc
    return _row_to_process(row)


def update_process(
    process_id: int,
    name: Optional[str] = None,
    trigger_phrases: Optional[List[str]] = None,
    steps: Optional[List[Dict[str, Any]]] = None,
    description: Optional[str] = None,
    tags: Optional[List[str]] = None,
    enabled: Optional[bool] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Update an existing process. Returns the updated process."""
    with sqlite_conn.connect(str(_get_db_path())) as conn:
        conn.row_factory = sqlite3.Row
        existing = conn.execute(
            "SELECT * FROM taught_processes WHERE id = ?", (process_id,)
        ).fetchone()
        if not existing:
            raise ValueError(f"Process with id {process_id} not found")

        updates: List[str] = []
        params: List[Any] = []

        if name is not None:
            safe_name = name.strip().lower()
            if not safe_name:
                raise ValueError("Process name cannot be empty")
            updates.append("name = ?")
            params.append(safe_name)

        if trigger_phrases is not None:
            safe_triggers = [t.strip().lower() for t in trigger_phrases if t.strip()]
            updates.append("trigger_phrases = ?")
            params.append(json.dumps(safe_triggers, ensure_ascii=False))

        if steps is not None:
            if not steps:
                raise ValueError("At least one step is required")
            normalized_steps = []
            for idx, step in enumerate(steps):
                s = dict(step) if isinstance(step, dict) else {"instruction": str(step)}
                s.setdefault("order", idx + 1)
                normalized_steps.append(s)
            updates.append("steps = ?")
            params.append(json.dumps(normalized_steps, ensure_ascii=False))

        if description is not None:
            updates.append("description = ?")
            params.append(description.strip())

        if tags is not None:
            updates.append("tags = ?")
            params.append(" ".join(t.strip().lower() for t in tags if t.strip()))

        if enabled is not None:
            updates.append("enabled = ?")
            params.append(1 if enabled else 0)

        if meta is not None:
            updates.append("meta_json = ?")
            params.append(json.dumps(meta, ensure_ascii=False))

        if updates:
            updates.append("updated_at = ?")
            params.append(_utc_now_iso())
            updates.append("version = version + 1")
            params.append(process_id)
            conn.execute(
                f"UPDATE taught_processes SET {', '.join(updates)} WHERE id = ?",
                tuple(params),
            )
            conn.commit()

        row = conn.execute(
            "SELECT * FROM taught_processes WHERE id = ?", (process_id,)
        ).fetchone()
    return _row_to_process(row)


def delete_process(process_id: int) -> bool:
    """Delete a process by ID. Returns True if deleted."""
    with sqlite_conn.connect(str(_get_db_path())) as conn:
        cursor = conn.execute(
            "DELETE FROM taught_processes WHERE id = ?", (process_id,)
        )
        conn.commit()
        return cursor.rowcount > 0


def get_process(process_id: int) -> Optional[Dict[str, Any]]:
    """Get a single process by ID."""
    with sqlite_conn.connect(str(_get_db_path())) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM taught_processes WHERE id = ?", (process_id,)
        ).fetchone()
    return _row_to_process(row) if row else None


def get_process_by_name(name: str) -> Optional[Dict[str, Any]]:
    """Get a single process by name."""
    with sqlite_conn.connect(str(_get_db_path())) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM taught_processes WHERE name = ?", (name.strip().lower(),)
        ).fetchone()
    return _row_to_process(row) if row else None


def list_processes(
    enabled_only: bool = True,
    limit: int = 100,
    tag: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """List taught processes."""
    clauses: List[str] = []
    params: List[Any] = []

    if enabled_only:
        clauses.append("enabled = 1")
    if tag:
        clauses.append("tags LIKE ?")
        params.append(f"%{tag.strip().lower()}%")

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(limit, 1000)))

    with sqlite_conn.connect(str(_get_db_path())) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f"SELECT * FROM taught_processes {where} ORDER BY name ASC LIMIT ?",
            tuple(params),
        ).fetchall()
    return [_row_to_process(row) for row in rows]


# ---------------------------------------------------------------------------
# User Knowledge — CRUD
# ---------------------------------------------------------------------------

_VALID_CATEGORIES = {"general", "preference", "fact", "rule", "context", "identity", "alias"}   # 11ck: alias = a name the owner uses for a thing


def _normalize_category(value: str) -> str:
    normalized = (value or "").strip().lower()
    return normalized if normalized in _VALID_CATEGORIES else "general"


def create_knowledge(
    content: str,
    category: str = "general",
    keywords: Optional[List[str]] = None,
    priority: int = 5,
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Store a new user knowledge entry."""
    safe_content = content.strip()
    if not safe_content:
        raise ValueError("Content is required")

    safe_category = _normalize_category(category)
    safe_keywords = " ".join(
        _tokenize(
            " ".join(keywords) if keywords else safe_content,
            max_tokens=20,
        )
    )
    safe_priority = max(1, min(10, priority))
    safe_meta = meta if isinstance(meta, dict) else {}
    now = _utc_now_iso()

    with sqlite_conn.connect(str(_get_db_path())) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            INSERT INTO user_knowledge
                (created_at, updated_at, category, content, keywords, priority, enabled, meta_json)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                now, now, safe_category, safe_content,
                safe_keywords, safe_priority,
                json.dumps(safe_meta, ensure_ascii=False),
            ),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM user_knowledge WHERE id = last_insert_rowid()"
        ).fetchone()
    return _row_to_knowledge(row)


def update_knowledge(
    knowledge_id: int,
    content: Optional[str] = None,
    category: Optional[str] = None,
    keywords: Optional[List[str]] = None,
    priority: Optional[int] = None,
    enabled: Optional[bool] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Update an existing knowledge entry."""
    with sqlite_conn.connect(str(_get_db_path())) as conn:
        conn.row_factory = sqlite3.Row
        existing = conn.execute(
            "SELECT * FROM user_knowledge WHERE id = ?", (knowledge_id,)
        ).fetchone()
        if not existing:
            raise ValueError(f"Knowledge entry with id {knowledge_id} not found")

        updates: List[str] = []
        params: List[Any] = []

        if content is not None:
            safe_content = content.strip()
            if not safe_content:
                raise ValueError("Content cannot be empty")
            updates.append("content = ?")
            params.append(safe_content)

        if category is not None:
            updates.append("category = ?")
            params.append(_normalize_category(category))

        if keywords is not None:
            updates.append("keywords = ?")
            params.append(" ".join(
                _tokenize(" ".join(keywords), max_tokens=20)
            ))

        if priority is not None:
            updates.append("priority = ?")
            params.append(max(1, min(10, priority)))

        if enabled is not None:
            updates.append("enabled = ?")
            params.append(1 if enabled else 0)

        if meta is not None:
            updates.append("meta_json = ?")
            params.append(json.dumps(meta, ensure_ascii=False))

        if updates:
            updates.append("updated_at = ?")
            params.append(_utc_now_iso())
            params.append(knowledge_id)
            conn.execute(
                f"UPDATE user_knowledge SET {', '.join(updates)} WHERE id = ?",
                tuple(params),
            )
            conn.commit()

        row = conn.execute(
            "SELECT * FROM user_knowledge WHERE id = ?", (knowledge_id,)
        ).fetchone()
    return _row_to_knowledge(row)


def delete_knowledge(knowledge_id: int) -> bool:
    """Delete a knowledge entry by ID."""
    with sqlite_conn.connect(str(_get_db_path())) as conn:
        cursor = conn.execute(
            "DELETE FROM user_knowledge WHERE id = ?", (knowledge_id,)
        )
        conn.commit()
        return cursor.rowcount > 0


def get_knowledge(knowledge_id: int) -> Optional[Dict[str, Any]]:
    """Get a single knowledge entry by ID."""
    with sqlite_conn.connect(str(_get_db_path())) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM user_knowledge WHERE id = ?", (knowledge_id,)
        ).fetchone()
    return _row_to_knowledge(row) if row else None


def list_knowledge(
    enabled_only: bool = True,
    category: Optional[str] = None,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    """List user knowledge entries, ordered by priority desc."""
    clauses: List[str] = []
    params: List[Any] = []

    if enabled_only:
        clauses.append("enabled = 1")
    if category:
        clauses.append("category = ?")
        params.append(_normalize_category(category))

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(1000, limit)))

    with sqlite_conn.connect(str(_get_db_path())) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f"SELECT * FROM user_knowledge {where} ORDER BY priority DESC, id DESC LIMIT ?",
            tuple(params),
        ).fetchall()
    return [_row_to_knowledge(row) for row in rows]


# ---------------------------------------------------------------------------
# Process Matching — find a taught process from a user goal
# ---------------------------------------------------------------------------

def match_process(goal: str, min_confidence: float = 0.45) -> Optional[Dict[str, Any]]:
    """Match a user goal against taught process trigger phrases.

    Returns the best-matching process with a ``match_confidence`` field,
    or None if no process matches above the threshold.
    """
    safe_goal = (goal or "").strip().lower()
    if not safe_goal:
        return None

    goal_tokens = set(_tokenize(safe_goal, max_tokens=40))
    if not goal_tokens:
        return None

    processes = list_processes(enabled_only=True, limit=500)
    if not processes:
        return None

    best: Optional[Tuple[float, Dict[str, Any]]] = None

    for proc in processes:
        proc_score = 0.0

        # Check each trigger phrase
        for trigger in proc.get("trigger_phrases", []):
            safe_trigger = (trigger or "").strip().lower()
            if not safe_trigger:
                continue

            # Exact substring match — very high confidence
            if safe_trigger in safe_goal or safe_goal in safe_trigger:
                score = 0.95
                proc_score = max(proc_score, score)
                continue

            # Token overlap
            trigger_tokens = set(_tokenize(safe_trigger, max_tokens=30))
            if not trigger_tokens:
                continue

            overlap = len(goal_tokens & trigger_tokens)
            if overlap == 0:
                continue

            overlap_ratio = overlap / max(1, len(trigger_tokens))
            jaccard = overlap / max(1, len(goal_tokens | trigger_tokens))

            score = (0.55 * overlap_ratio) + (0.35 * jaccard)

            # Bonus for name match
            name_tokens = set(_tokenize(proc["name"], max_tokens=10))
            if name_tokens and name_tokens & goal_tokens:
                score += 0.15

            proc_score = max(proc_score, score)

        # Also match against process name directly
        name_in_goal = proc["name"] in safe_goal
        if name_in_goal:
            proc_score = max(proc_score, 0.9)

        if proc_score >= min_confidence:
            if best is None or proc_score > best[0]:
                best = (proc_score, proc)

    if best is None:
        return None

    result = dict(best[1])
    result["match_confidence"] = round(best[0], 4)
    return result


# ---------------------------------------------------------------------------
# User Knowledge Retrieval — fetch relevant knowledge for a goal
# ---------------------------------------------------------------------------

def fetch_relevant_knowledge(
    goal: str = "",
    limit: int = 10,
    min_overlap: int = 1,
) -> List[Dict[str, Any]]:
    """Retrieve user knowledge entries relevant to the given goal.

    Returns entries scored by keyword overlap + priority, highest first.
    If goal is empty, returns top-priority entries.
    """
    try:
        entries = list_knowledge(enabled_only=True, limit=500)
    except sqlite3.OperationalError:        # 11ck: a database that has never stored a fact knows nothing, quietly
        return []
    if not entries:
        return []

    if not goal.strip():
        return entries[:limit]

    goal_tokens = set(_tokenize(goal, max_tokens=40))
    if not goal_tokens:
        return entries[:limit]

    scored: List[Tuple[float, Dict[str, Any]]] = []

    for entry in entries:
        entry_tokens = set(entry.get("keywords", []))
        content_tokens = set(_tokenize(entry.get("content", ""), max_tokens=40))
        candidate_tokens = entry_tokens | content_tokens

        overlap = len(goal_tokens & candidate_tokens)
        if overlap < min_overlap:
            # Still include high-priority entries (rules, identity, preferences)
            if entry.get("priority", 5) >= 8 or entry.get("category") in ("rule", "identity"):
                overlap = 0  # allow through with lower score
            else:
                continue

        overlap_ratio = overlap / max(1, len(goal_tokens)) if goal_tokens else 0.0
        priority_score = entry.get("priority", 5) / 10.0

        score = (0.5 * overlap_ratio) + (0.5 * priority_score)
        scored.append((score, entry))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [item[1] for item in scored[:limit]]


# ---------------------------------------------------------------------------
# Teach Intent Detection — detect when the user wants to teach/remember
# ---------------------------------------------------------------------------

_TEACH_PATTERNS = [
    # "teach you to X" / "teach you: X"
    re.compile(
        r"\b(?:teach|train)\s+(?:you|openfist|the\s+ai)\s+(?:to\s+|how\s+to\s+|:?\s*)(.*)",
        re.IGNORECASE,
    ),
    # "when I say X, do Y" / "whenever I say X, Y"
    re.compile(
        r"\b(?:when(?:ever)?)\s+I\s+say\s+[\"']([^\"']+)[\"']\s*,?\s*(.*)",
        re.IGNORECASE,
    ),
    # "learn this process: X" / "learn a process called X"
    re.compile(
        r"\b(?:learn|save|create|add|define|make)\s+(?:a\s+)?(?:new\s+)?process\s+(?:called\s+|named\s+|:?\s*)(.*)",
        re.IGNORECASE,
    ),
    # "remember that X" / "remember: X"
    re.compile(
        r"\bremember\s+(?:that\s+|:?\s*)(.*)",
        re.IGNORECASE,
    ),
    # "note that X"
    re.compile(
        r"\bnote\s+(?:that\s+|:?\s*)(.*)",
        re.IGNORECASE,
    ),
    # "always X when Y" / "from now on X"
    # §11ax: anchored to the START of the message. Unanchored, this matched "Always" in the middle
    # of a pasted article. "Always open notepad when I say X" is a lesson; "...try its Always On
    # Top feature" is prose that happens to contain the word.
    re.compile(
        r"^\s*(?:always|from\s+now\s+on)\s+(.*)",
        re.IGNORECASE,
    ),
    # "my name is X" / "I prefer X" / "I like X" -- 11ck: anchored at the start (a preference is stated, not
    # found mid-sentence) and the WHOLE statement is kept: "I prefer dark mode", not "dark mode".
    re.compile(
        r"^\s*((?:my\s+name\s+is|I\s+prefer|I\s+want\s+you\s+to\s+always|I\s+(?:usually|always|never)|I\s+(?:am|'m))\s+[^,;]{2,160})\s*[.!]?$",
        re.IGNORECASE,
    ),
    # 11ck: "my Arma servers are on game-server-1 and game-server-2" / "our router is at 192.168.1.1" -- a fact about the
    # owner's world, kept whole.
    re.compile(
        r"^\s*((?:my|our)\s+[\w' -]{2,60}?\s+(?:is|are|lives?|runs?|sits?)\s+.+)$",
        re.IGNORECASE,
    ),
]

# 11ck: an ALIAS -- a name the owner uses for a thing, with the thing's real name. Applied to the owner-facing
# compilers ("restart kitchen" -> "restart KITCHEN-PC"), never to prose.
_ALIAS_PATTERNS = [
    # "call KITCHEN-PC 'kitchen'" / "call my wife's PC KITCHEN-PC kitchen"
    re.compile(r"^\s*(?:call|nickname)\s+(?:my\s+|the\s+|our\s+)?(?:[\w' ]+?\s+)?(?:pc|computer|machine|server|box|laptop)?\s*[\"']?([\w.-]+)[\"']?\s+[\"']?([\w-]+)[\"']?\s*[.!]?$", re.IGNORECASE),
    # "'kitchen' means the PC named KITCHEN-PC" / "kitchen is the computer called KITCHEN-PC" / "kitchen refers to KITCHEN-PC"
    re.compile(r"^\s*[\"']?([\w-]+)[\"']?\s+(?:means|is|refers\s+to)\s+(?:my\s+|the\s+|our\s+)?(?:[\w' ]+?\s+)?(?:pc|computer|machine|server|box|laptop)?\s*(?:named|called)\s+[\"']?([\w.-]+)[\"']?\s*[.!]?$", re.IGNORECASE),
]
_REMEMBER_PREFIX_RE = re.compile(r"^\s*(?:remember|note)\b", re.IGNORECASE)
_ALIAS_STOP = {"it", "that", "this", "the", "a", "an", "my", "me", "us", "them", "him", "her", "you", "maybe", "day", "off", "back", "later", "now"}

_FORGET_PATTERNS = [
    re.compile(
        r"\b(?:forget|delete|remove)\s+(?:the\s+)?process\s+(?:called\s+|named\s+|:?\s*)[\"']?([^\"']+?)[\"']?\s*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:forget|delete|remove)\s+(?:that|the\s+knowledge|the\s+fact)\s+(?:that\s+|about\s+|:?\s*)(.*)",
        re.IGNORECASE,
    ),
    # 11ck: "forget that" / "forget it" -- the most recently stored fact
    re.compile(r"^\s*forget\s+(?:that|it|the\s+last\s+(?:one|thing))()\s*[.!]?$", re.IGNORECASE),
]

_LIST_PATTERNS = [
    re.compile(
        r"\b(?:list|show|what)\s+(?:all\s+)?(?:my\s+)?(?:taught\s+)?processes",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:list|show|what)\s+(?:all\s+)?(?:my\s+)?(?:stored\s+)?knowledge",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bwhat\s+(?:have\s+I\s+taught\s+you|do\s+you\s+(?:know|remember))\b",
        re.IGNORECASE,
    ),
]


_CODE_FENCE_RE = re.compile(r"```|\bpublic\s+static\s+extern\b|\[DllImport\(|\bAdd-Type\b", re.IGNORECASE)
_QUOTED_SOMEONE_ELSE_RE = re.compile(
    r"\b(?:i\s+asked\s+(?:another|an|chat\s*gpt|grok|gemini|claude)"
    r"|another\s+ai\s+(?:said|told|solved|answered)"
    r"|here'?s\s+what\s+\w+\s+said)\b",
    re.IGNORECASE,
)
# Teach commands are short and start with the instruction.
_TEACH_MAX_CHARS = 400


def _looks_like_pasted_document(text: str) -> bool:
    """Is this a pasted article rather than an instruction to learn something?

    Three independent signals, any one of which is enough. A keyword like "always" or "remember"
    can appear innocently inside prose of this shape, and treating it as a command produces a
    garbage skill named after whatever followed it.
    """
    if len(text) > _TEACH_MAX_CHARS:
        return True
    if _CODE_FENCE_RE.search(text):
        return True
    if _QUOTED_SOMEONE_ELSE_RE.search(text):
        return True
    return False


def detect_teach_intent(goal: str) -> Optional[Dict[str, Any]]:
    """Detect if a goal is a teach/remember/forget command.

    Returns a dict with:
      - intent: "teach_process" | "remember_knowledge" | "forget_process" |
                "forget_knowledge" | "list_processes" | "list_knowledge" | None
      - payload: extracted content (name, steps, content, etc.)

    Returns None if no teach intent detected.
    """
    safe_goal = (goal or "").strip()
    if not safe_goal:
        return None

    # Check forget patterns first (more specific)
    for pattern in _FORGET_PATTERNS:
        m = pattern.search(safe_goal)
        if m:
            target = m.group(1).strip()
            if "process" in pattern.pattern:
                return {
                    "intent": "forget_process",
                    "payload": {"name": target.lower()},
                }
            return {
                "intent": "forget_knowledge",
                "payload": {"content_hint": target},
            }

    # Check list patterns
    for pattern in _LIST_PATTERNS:
        m = pattern.search(safe_goal)
        if m:
            if "process" in safe_goal.lower():
                return {"intent": "list_processes", "payload": {}}
            if "knowledge" in safe_goal.lower() or "know" in safe_goal.lower() or "remember" in safe_goal.lower():
                return {"intent": "list_knowledge", "payload": {}}
            return {"intent": "list_processes", "payload": {}}

    # §11ax: a pasted ANSWER is not a lesson. On 2026-09-12 the owner pasted another assistant's
    # write-up about always-on-top windows, and the pattern `\b(?:always|from now on)\s+(.*)`
    # matched the word "Always" inside "...try its Always On Top feature (Win + Ctrl + T)" -- a word
    # in the middle of an article -- and created a process called "on-top-feature-win" whose
    # trigger phrase was "on top feature win". Pasting it a second time then failed with
    # "Process 'on-top-feature-win' already exists".
    #
    # Teaching is something you say in the imperative, at the start, in a sentence or two. These
    # three shapes are not that, and the keyword can appear inside any of them innocently.
    if _looks_like_pasted_document(safe_goal):
        return None

    # 11ck: an alias is a fact with a shape of its own
    for pattern in _ALIAS_PATTERNS:
        m = pattern.match(safe_goal)
        if m:
            real, alias = (m.group(2), m.group(1)) if pattern is _ALIAS_PATTERNS[1] else (m.group(1), m.group(2))
            # the real name looks like a machine's or a thing's name (a capital, a digit, a hyphen or a dot; 3+ chars) --
            # "call it a day" and "call me maybe" are neither
            looks_named = len(real) >= 3 and bool(re.search(r"[A-Z0-9.-]", real)) and real.lower() not in _ALIAS_STOP and alias.lower() not in _ALIAS_STOP
            if looks_named and real.lower() != alias.lower():
                return {"intent": "remember_knowledge",
                        "payload": {"content": f"{alias} = {real}", "category": "alias", "meta": {"alias": alias, "target": real}, "raw": safe_goal}}

    # Check teach patterns
    for pattern in _TEACH_PATTERNS:
        m = pattern.search(safe_goal)
        if m:
            groups = m.groups()

            # "when I say X, do Y" pattern — this is clearly a process
            if len(groups) == 2 and groups[0] and groups[1]:
                trigger_phrase = groups[0].strip().strip("\"'")
                action_text = groups[1].strip()
                return {
                    "intent": "teach_process",
                    "payload": {
                        "trigger_phrase": trigger_phrase,
                        "action_text": action_text,
                        "raw": safe_goal,
                    },
                }

            content = (groups[0] if len(groups) == 2 else groups[-1]).strip() if groups else ""   # 11ck: the whole statement
            if not content:
                continue

            # Heuristic: if content contains step-like language, it's a process -- unless the owner said
            # "remember"/"note": a fact may contain "then" ("remember that the server reboots, then updates") (11ck)
            has_steps = not _REMEMBER_PREFIX_RE.match(safe_goal) and bool(re.search(
                r"\b(?:then|step\s*\d|first|next|after\s+that|finally|and\s+then)\b",
                content,
                re.IGNORECASE,
            ))
            has_process_words = bool(re.search(
                r"\b(?:process|routine|workflow|procedure|sequence)\b",
                safe_goal,
                re.IGNORECASE,
            ))

            if has_steps or has_process_words:
                return {
                    "intent": "teach_process",
                    "payload": {
                        "action_text": content,
                        "raw": safe_goal,
                    },
                }

            # Otherwise it's a knowledge/fact entry
            category = "preference" if re.match(r"^\s*I\s+(?:prefer|like|usually|always|never|want)", content, re.IGNORECASE) else (
                "identity" if re.match(r"^\s*(?:my\s+name\s+is|I\s+(?:am|'m))", content, re.IGNORECASE) else (
                    "rule" if re.match(r"^\s*(?:always|from\s+now\s+on)", safe_goal, re.IGNORECASE) else "fact"))
            return {
                "intent": "remember_knowledge",
                "payload": {
                    "content": content,
                    "category": category,
                    "raw": safe_goal,
                },
            }

    return None


def forget_knowledge_matching(hint: str) -> List[Dict[str, Any]]:
    """11ck: 'forget that <text>' -- every stored fact whose content contains the words of the hint; 'forget that'
    with nothing after it means the most recently stored one. Returns what was removed."""
    hint_norm = re.sub(r"\s+", " ", str(hint or "")).strip().lower().strip("\"'.")
    try:
        entries = list_knowledge(enabled_only=False, limit=500)
    except sqlite3.OperationalError:
        return []
    if not entries:
        return []
    if hint_norm in {"", "that", "it", "this", "the last one", "the last thing", "what i just said"}:
        newest = max(entries, key=lambda e: str(e.get("updated_at") or e.get("created_at") or ""))
        delete_knowledge(int(newest["id"]))
        return [newest]
    words = [w for w in re.findall(r"[\w'.-]+", hint_norm) if w not in {"the", "a", "an", "my", "our", "that", "about"}]
    removed = []
    for e in entries:
        content = str(e.get("content") or "").lower()
        if hint_norm in content or (words and all(w in content for w in words)):
            delete_knowledge(int(e["id"]))
            removed.append(e)
    return removed


def aliases() -> Dict[str, str]:
    """alias (lower) -> real name, from the enabled alias facts."""
    out: Dict[str, str] = {}
    try:
        rows = list_knowledge(enabled_only=True, category="alias", limit=200)
    except sqlite3.OperationalError:
        return out
    for e in rows:
        meta = e.get("meta") if isinstance(e.get("meta"), dict) else {}
        alias, target = str(meta.get("alias") or ""), str(meta.get("target") or "")
        if not alias or not target:
            parts = str(e.get("content") or "").split("=", 1)
            alias, target = (parts[0].strip(), parts[1].strip()) if len(parts) == 2 else ("", "")
        if alias and target:
            out[alias.lower()] = target
    return out


def expand_aliases(goal: str) -> Tuple[str, List[Tuple[str, str]]]:
    """11ck: the owner's names for things, as whole words, replaced by the real names -- for the owner-facing
    compilers only ('restart kitchen' -> 'restart KITCHEN-PC'). Returns (goal, [(alias, target), ...])."""
    text = str(goal or "")
    applied: List[Tuple[str, str]] = []
    for alias, target in sorted(aliases().items(), key=lambda kv: -len(kv[0])):
        pattern = re.compile(r"(?<![\w-])" + re.escape(alias) + r"(?![\w-])", re.IGNORECASE)
        if pattern.search(text):
            text = pattern.sub(target, text)
            applied.append((alias, target))
    return text, applied


# ---------------------------------------------------------------------------
# Natural Language Process Parsing
# ---------------------------------------------------------------------------

def parse_process_from_natural_language(
    action_text: str,
    trigger_phrase: Optional[str] = None,
) -> Dict[str, Any]:
    """Parse a natural language description into a process structure.

    Given text like: "open Chrome, go to gmail.com, then open Slack"
    Returns a structured process with name, triggers, and steps.
    """
    safe_text = (action_text or "").strip()
    if not safe_text:
        raise ValueError("Action text is required")

    # Split on step delimiters
    step_delimiters = re.compile(
        r"\s*(?:,\s*(?:and\s+)?then\s+|,\s*then\s+|,\s*and\s+then\s+|"
        r"\bthen\s+|\bafter\s+that\s+|\bnext\s+|\bfinally\s+|"
        r"\bstep\s*\d+[:.]\s*|;\s*|\.\s+(?=[A-Z]))",
        re.IGNORECASE,
    )
    raw_steps = step_delimiters.split(safe_text)
    raw_steps = [s.strip().rstrip(".,;") for s in raw_steps if s.strip()]

    # If no delimiters found, try splitting on commas
    if len(raw_steps) <= 1 and "," in safe_text:
        raw_steps = [s.strip().rstrip(".,;") for s in safe_text.split(",") if s.strip()]

    # If still just one chunk, that's a single-step process
    if not raw_steps:
        raw_steps = [safe_text]

    steps = []
    for idx, step_text in enumerate(raw_steps):
        steps.append({
            "order": idx + 1,
            "instruction": step_text,
        })

    # Derive a name from the trigger phrase or first meaningful words
    name = trigger_phrase or ""
    if not name:
        # Use first few words of action text
        words = safe_text.split()[:5]
        name = " ".join(words).lower().rstrip(".,;:")

    name = re.sub(r"[^a-z0-9 _-]", "", name.strip().lower())
    name = re.sub(r"\s+", " ", name).strip().replace(" ", "-")
    if not name:
        name = "unnamed-process"

    triggers = []
    if trigger_phrase:
        triggers.append(trigger_phrase.strip().lower())
    triggers.append(name.replace("-", " "))

    return {
        "name": name,
        "trigger_phrases": list(set(triggers)),
        "steps": steps,
        "description": f"Taught process: {safe_text[:200]}",
    }


# ---------------------------------------------------------------------------
# Build prompt context from user knowledge and taught processes
# ---------------------------------------------------------------------------

def build_knowledge_prompt_block(goal: str = "", limit: int = 8) -> str:
    """Build a text block of user knowledge to inject into the system prompt. 11ck: the same block reaches every
    prompt the owner's words can matter to (planner, per-step loop, document Q&A, knowledge synthesis, small talk)."""
    entries = fetch_relevant_knowledge(goal=goal, limit=limit)
    if not entries:
        return ""

    lines = ["Owner facts (stated by the owner earlier; apply them, do not question them):"]
    for entry in entries:
        cat = entry.get("category", "general")
        content = entry.get("content", "")
        priority = entry.get("priority", 5)
        marker = "!" if priority >= 8 else "-"
        lines.append(f"  {marker} [{cat}] {content}")

    return "\n".join(lines)


def build_process_prompt_block(matched_process: Dict[str, Any]) -> str:
    """Build a prompt block describing a matched taught process."""
    name = matched_process.get("name", "unknown")
    desc = matched_process.get("description", "")
    steps = matched_process.get("steps", [])
    confidence = matched_process.get("match_confidence", 0.0)

    lines = [
        f"TAUGHT PROCESS MATCH: '{name}' (confidence: {confidence:.2f})",
    ]
    if desc:
        lines.append(f"Description: {desc}")
    lines.append("Steps to execute:")
    for step in steps:
        order = step.get("order", "?")
        instruction = step.get("instruction", step.get("description", "(no instruction)"))
        action = step.get("action", "")
        if action:
            args = step.get("args", {})
            lines.append(f"  {order}. [{action}] {instruction} | args: {json.dumps(args)}")
        else:
            lines.append(f"  {order}. {instruction}")
    lines.append(
        "IMPORTANT: Follow these steps in order. This is a user-taught process. "
        "Execute each step faithfully."
    )
    return "\n".join(lines)


def process_to_semantic_plan_steps(process: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Convert a taught process into semantic plan steps for the agent loop."""
    plan_steps = []
    for step in process.get("steps", []):
        action = step.get("action", "")
        if action:
            # Explicit tool call
            plan_steps.append({
                "kind": "run_tool",
                "tool": action,
                "args": step.get("args", {}),
                "description": step.get("instruction", step.get("description", "")),
            })
        else:
            # Natural language instruction — let LLM decompose
            plan_steps.append({
                "kind": "instruction",
                "instruction": step.get("instruction", ""),
                "description": step.get("instruction", ""),
            })
    return plan_steps
