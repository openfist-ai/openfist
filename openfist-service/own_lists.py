"""own_lists.py -- 10bg CAP4 N3: his own lists (shopping, to-do, packing), kept in the memory database by code.

"Add milk and eggs to my shopping list" went looking for a file, then for a shell that would search the disk (run 1916, 50 s,
17 model calls, nothing kept). A list is a few words under a name: add, show, take off, clear, and which there are. The answer
shows the list as it is afterwards, read back. What is taken off keeps its row with the time, so nothing is ever lost.

Nothing here imports openfist_main; the database is the one the ports name."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import own_files
import sqlite_conn

WORKFLOW, STEP = "lists.manage", "__own_lists__"
_SCHEMA = ("CREATE TABLE IF NOT EXISTS list_items (id INTEGER PRIMARY KEY AUTOINCREMENT, list TEXT NOT NULL, item TEXT NOT NULL, "
           "added_at TEXT NOT NULL, removed_at TEXT DEFAULT '')")
MAX_ITEMS = 60

_COMMON = r"(?:shopping|grocery|groceries|to[- ]?do|packing|gift|wish|guest|reading|errands?|chores?|birthday|christmas)"
# lists that are something else in OpenFist or on his PC
_NOT_MINE = re.compile(r"\b(?:allow(?:ed)?|deny|denied|block(?:ed)?|white|black|watch|play|mailing|price|permissions?|ignore|trusted|friends?|jobs?|applications?|tasks?|servers?|"
                       r"schedules?|devices?|apps?|process(?:es)?|mods?|members?|models?|skills?|projects?|files?|folders?|contacts?|drop[- ]?down|sorted|linked|numbered|bulleted|python|"
                       r"spreadsheet|document|excel|word|to|from|on|in|and|of)\b", re.I)
_WHOSE = r"(?:(?P<my>my|our)\s+(?P<list>[\w'&-]+(?:\s+[\w'&-]+){0,2})|(?:the|a|an)\s+(?P<list2>" + _COMMON + r"))\s+list"
_ADD_RE = re.compile(r"^(?:add|put|write|stick)\s+(?P<items>.+)\s+(?:to|on(?:to)?|in(?:to)?)\s+" + _WHOSE + r"(?:\s+please)?$", re.I)
_START_RE = re.compile(r"^(?:make|start|create|begin)\s+(?:me\s+)?(?:a\s+)?(?:new\s+)?(?P<list>[\w'&-]+(?:\s+[\w'&-]+)?)\s+list\s*:\s*(?P<items>.+)$", re.I)
_OFF_RE = re.compile(r"^(?:take|remove|delete|cross|tick|check|strike|scratch|drop)\s+(?:off\s+)?(?P<items>.+?)\s+(?:off(?:\s+of)?|from|out\s+of|on)\s+" + _WHOSE + "$", re.I)
_CLEAR_RE = re.compile(r"^(?:clear|empty|wipe|delete|start\s+over|remove\s+everything\s+(?:from|on)|take\s+everything\s+off)\s+" + _WHOSE + "$", re.I)
_SHOW_RE = re.compile(r"^(?:(?:what(?:'s|\s+is|\s+do\s+i\s+have|\s+have\s+i\s+got|\s+else\s+is)|tell\s+me\s+what(?:'s|\s+is))\s+(?:still\s+|left\s+)?(?:on|in)|show(?:\s+me)?(?:\s+(?:what(?:'s|\s+is)|everything)\s+on)?|"
                      r"read(?:\s+me)?(?:\s+out)?|see|view)\s+" + _WHOSE + "$", re.I)
_HAS_RE = re.compile(r"^(?:is|are|do\s+i\s+have|did\s+i\s+(?:put|add))\s+(?:there\s+)?(?P<items>.+?)\s+(?:already\s+)?(?:on|in|to)\s+" + _WHOSE + "$", re.I)
_WHICH_RE = re.compile(r"^(?:(?:what|which)\s+lists\s+do\s+i\s+have|(?:show|list)(?:\s+me)?\s+(?:all\s+)?(?:of\s+)?my\s+lists)$", re.I)


def list_name(words: str) -> str:
    n = re.sub(r"\s+", " ", words.strip().lower())
    return {"todo": "to-do", "to do": "to-do", "groceries": "grocery"}.get(n, n)


def split_items(text: str, name: str = "") -> List[str]:
    """"milk, eggs and rye bread" is three. A to-do is a sentence: its "and" stays; what he put in quotes stays whole."""
    quoted = re.findall(r"[\"“]([^\"”]+)[\"”]", text)
    text = re.sub(r"[\"“][^\"”]+[\"”]", "\x00", text)
    parts = re.split(r"\s*[,;]\s*(?:and\s+)?" if name in ("to-do", "errand", "errands", "chore", "chores") else r"\s*[,;]\s*(?:and\s+)?|\s+and\s+(?!a\s+half\b)", text)
    out: List[str] = []
    for p in parts:
        p = re.sub(r"^(?:some|also)\s+", "", re.sub("\x00", lambda _m: quoted.pop(0), p).strip(" .\"“”"), flags=re.I)
        if p and p.lower() not in [x.lower() for x in out]:
            out.append(p[:200])
    return out


def parse(goal: Any) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 900 or own_files.local_paths(text) or re.search(r"https?://", text, re.I):
        return None
    text = text[own_files._LEAD_RE.match(text).end():].rstrip(" .!?")
    if _WHICH_RE.match(text):
        return {"op": "which"}
    for op, rx in (("add", _START_RE), ("clear", _CLEAR_RE), ("show", _SHOW_RE), ("has", _HAS_RE), ("add", _ADD_RE), ("off", _OFF_RE)):
        m = rx.match(text)
        if not m:
            continue
        g = m.groupdict()
        name = list_name(g.get("list") or g.get("list2") or "")
        if not name or _NOT_MINE.search(re.sub(r"^to-do$", "", name)):
            return None
        out: Dict[str, Any] = {"op": op, "list": name}
        if g.get("items"):
            out["items"] = split_items(g["items"], name)
            if not out["items"] or len(out["items"]) > MAX_ITEMS or re.fullmatch(r"(?:it|this|that|these|those|them)", g["items"].strip(), re.I):
                return None                                    # "add it to my shopping list": the chat knows what, this does not
        return out
    return None


def compile_goal(goal: Any) -> Optional[Dict[str, Any]]:
    ask = parse(goal)
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": ask, "steps": [{"tool": STEP, "args": ask}]} if ask else None


# ============================================================================================ the work
def _conn(db: str) -> Any:
    conn = sqlite_conn.connect(str(db), timeout=10)
    conn.execute(_SCHEMA)
    return conn


def items_of(conn: Any, name: str) -> List[Any]:
    return conn.execute("SELECT id, item FROM list_items WHERE list=? AND removed_at='' ORDER BY id", (name,)).fetchall()


def _bare(item: str) -> str:
    return re.sub(r"^(?:the|a|an|some|my)\s+", "", re.sub(r"\s+", " ", item.strip().lower()))


def pick(rows: List[Any], said: str) -> List[Any]:
    """The rows he means: that very item, or the ones that have all his words."""
    same = [r for r in rows if _bare(r[1]) == _bare(said)]
    words = _bare(said).split()
    return same or [r for r in rows if words and all(re.search(r"\b" + re.escape(w.rstrip("s") or w), r[1].lower()) for w in words)]


def _shown(name: str, rows: List[Any]) -> str:
    return f"Your {name} list ({len(rows)}):\n" + "\n".join(f"- {r[1]}" for r in rows) if rows else f"Your {name} list is empty."


def do(ask: Dict[str, Any], db: str) -> Dict[str, Any]:
    now, op, name = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), ask["op"], ask.get("list", "")
    with _conn(db) as conn:
        def said(ok: bool, words: str) -> Dict[str, Any]:
            public = {"op": op, "list": name}
            return {"key": "own_lists", "ok": ok, "result": public, "public": public, "summary": words}
        if op == "which":
            have = conn.execute("SELECT list, COUNT(*) FROM list_items WHERE removed_at='' GROUP BY list ORDER BY list").fetchall()
            return said(True, "Your lists: " + ", ".join(f"{n} ({c})" for n, c in have) + "." if have else "You have no lists yet. Say \"add milk to my shopping list\" to start one.")
        rows = items_of(conn, name)
        if op == "add":
            old = {_bare(r[1]) for r in rows}
            fresh = [i for i in ask["items"] if _bare(i) not in old]
            conn.executemany("INSERT INTO list_items(list, item, added_at) VALUES(?,?,?)", [(name, i, now) for i in fresh])
            there = [i for i in ask["items"] if i not in fresh]
            lead = (f"Added {', '.join(fresh)}. " if fresh else "") + (f"Already on it: {', '.join(there)}. " if there else "")
            return said(True, lead.strip() + "\n\n" + _shown(name, items_of(conn, name)))
        if op == "show":
            return said(True, _shown(name, rows))
        if op == "has":
            on = {i: pick(rows, i) for i in ask["items"]}
            return said(True, " ".join(f"{'Yes' if r else 'No'}: {', '.join(x[1] for x in r) if r else i} {'is' if len(r) < 2 else 'are'}{'' if r else ' not'} on your {name} list." for i, r in on.items()))
        if op == "clear":
            conn.execute("UPDATE list_items SET removed_at=? WHERE list=? AND removed_at=''", (now, name))
            return said(True, f"Cleared your {name} list: " + ", ".join(r[1] for r in rows) + "." if rows else f"Your {name} list was empty already.")
        gone, unclear, missing = [], [], []
        for i in ask["items"]:
            hit = pick(rows, i)
            if len(hit) == 1:
                gone.append(hit[0])
            else:
                (unclear if hit else missing).append(i)
        conn.executemany("UPDATE list_items SET removed_at=? WHERE id=?", [(now, r[0]) for r in gone])
        lead = (f"Took off {', '.join(r[1] for r in gone)}. " if gone else "") + (f"Not on it: {', '.join(missing)}. " if missing else "") \
            + (f"More than one fits {', '.join(unclear)}: say it in full. " if unclear else "")
        return said(bool(gone), lead.strip() + "\n\n" + _shown(name, items_of(conn, name)))


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    db = str(getattr(ports, "db_path", "") or "")
    if not db:
        return {"key": "own_lists", "ok": False, "result": {}, "public": {}, "summary": "No memory database is configured."}
    return do(dict(raw_step.get("args") or {}), db)
