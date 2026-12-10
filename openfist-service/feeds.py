"""feeds.py -- 11cy: the generic feed kind (roadmap item 4; the owner: "generic or not at all").

The owner, 2026-10-01: the next campaign kinds must stay generic and not steer OpenFist toward his work or anyone's
government use cases. So the kind is a FEED: any RSS 2.0, Atom or JSON Feed source the owner names. A procurement
feed, a job board's feed, a housing alert, a price page, a release page, a blog -- every one is a source
the owner adds, never a kind of its own.

The rules every campaign kind keeps (PLAN §10ae, §11cf, §11ch):
  * the opt-in is the owner naming the source: "watch the feed <url>"; the fetch goes to that URL and no other
    host (refused fail-closed), through the host's plain-HTTP browser session, and every fetch is in the egress
    log under the feed's host (opt_in=feed:<host>);
  * items live on the generic campaign tables (kind='feed'): a new entry is a `new` event; a changed title is
    an `update` event; the owner's taste ("prefer <words> in my feeds" / "avoid <words> in my feeds") scores
    every item, and "what's new in my feeds" lists the unread ones best first;
  * polled by the scheduler on the owner's clock ("check my feeds every hour"), with the new ones as the
    notification that reaches the window, the tray and the phone; silence when nothing is new;
  * watch-and-tell only: nothing is bought, applied for or replied to from here. "open feed item 3" opens the
    item's own link in the owner's browser on the owner's word.

Phrases: "watch the feed <url> [as <name>]", "stop watching the feed <name|url>", "what are my feeds",
"check my feeds", "what's new in my feeds", "prefer <words> in my feeds", "avoid <words> in my feeds",
"mark my feeds read", "open feed item <n>".
"""
import html
import json
import re
import sqlite3
import sqlite_conn
import time
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import campaigns

KIND = "feed"
WORKFLOW = "feeds.manage"
ACTION = "feed.poll"
MAX_RAW = 2_000_000           # a feed larger than this is not a feed
MAX_ITEMS_PER_POLL = 100
KEEP_PER_FEED = 500
LIST_LIMIT = 15
NOTIFY_TOP = 3

_URL = r"(?P<url>https?://\S+)"
_WATCH_RE = re.compile(r"^(?:please )?(?:watch|follow|subscribe to|add|track)(?: the| this| my)? (?:(?:rss |atom |json )?feed:? )?" + _URL + r"(?: as (?P<name>.+?))?[.!]?$", re.I)
_UNWATCH_RE = re.compile(r"^(?:please )?(?:stop (?:watching|following)|unwatch|unfollow|unsubscribe from|drop|remove|forget)(?: the| my)? feed:? (?P<what>.+?)[.!]?$|"
                         r"^(?:stop (?:watching|following)|unwatch|unfollow|unsubscribe from) " + _URL + r"[.!]?$", re.I)
_LIST_RE = re.compile(r"^(?:what are my feeds|list my feeds|show my feeds|my feeds|which feeds (?:am i|are you) (?:watching|following)|what feeds (?:am i|are you) (?:watching|following))\??$", re.I)
_NEW_RE = re.compile(r"^(?:what'?s new|what is new|anything new|any news)(?: (?:in|on|from))?(?: my| the)? feeds?(?: today)?\??$|"
                     r"^(?:what'?s new|what is new|anything new)(?: (?:in|on|from)) (?:the )?(?P<name>.+?) feed\??$", re.I)
_CHECK_RE = re.compile(r"^(?:please )?(?:check|poll|refresh|update|fetch)(?: my| the)? feeds?(?: now)?[.!]?$", re.I)
_TASTE_RE = re.compile(r"^(?:please )?(?P<verb>prefer|avoid|like|dislike) (?P<words>.+?) in (?:my |the )?feeds?[.!]?$", re.I)
_READ_RE = re.compile(r"^(?:mark (?:my |the )?feeds? (?:as )?read|clear (?:my |the )?feeds?|i'?ve read (?:my |the )?feeds?)[.!]?$", re.I)
_OPEN_RE = re.compile(r"^(?:open|show|read) (?:the )?feed item (?P<n>\d{1,3})[.!]?$", re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_PUNCT_GAP_RE = re.compile(r"\s+([.,;:!?])")
_ATOM = "{http://www.w3.org/2005/Atom}"

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS feed_sources (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT UNIQUE NOT NULL, host TEXT NOT NULL, name TEXT NOT NULL,
       added_at TEXT, last_checked_at TEXT, last_ok INTEGER, last_error TEXT, items_total INTEGER DEFAULT 0)""",
    "CREATE TABLE IF NOT EXISTS feed_taste (word TEXT PRIMARY KEY, weight INTEGER NOT NULL)",
)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=30)
    campaigns.ensure(conn)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    return conn


def normalise_url(url: str) -> str:
    u = str(url or "").strip().strip("<>\"'").rstrip(".,;)")
    return u


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def default_name(url: str) -> str:
    h = host_of(url)
    return h[4:] if h.startswith("www.") else h


# ---------------------------------------------------------------------------------------- phrases
def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = _WS_RE.sub(" ", str(goal or "")).strip()
    if not text or len(text) > 400:
        return None
    m = _WATCH_RE.match(text)
    if m:
        return {"action": "watch", "url": normalise_url(m.group("url")), "name": (m.group("name") or "").strip()}
    m = _UNWATCH_RE.match(text)
    if m:
        return {"action": "unwatch", "what": (m.group("what") or m.group("url") or "").strip()}
    if _LIST_RE.match(text):
        return {"action": "list"}
    m = _NEW_RE.match(text)
    if m:
        return {"action": "new", "name": (m.groupdict().get("name") or "").strip()}
    if _CHECK_RE.match(text):
        return {"action": "check"}
    m = _TASTE_RE.match(text)
    if m:
        return {"action": "taste", "weight": 3 if m.group("verb").lower() in ("prefer", "like") else -4, "words": m.group("words")}
    if _READ_RE.match(text):
        return {"action": "read"}
    m = _OPEN_RE.match(text)
    if m:
        return {"action": "open", "n": int(m.group("n"))}
    return None


def compile_feeds(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    needs = {"watch": ("browser_navigate",), "check": ("browser_navigate",), "open": ("browser_open",)}.get(str(parsed.get("action")), ())
    missing = [t for t in needs if t not in host_tools_set]
    if missing:
        parsed = {"action": "unavailable", "tools": missing}
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed, "steps": [{"tool": "__feeds__", "args": parsed}]}


# ---------------------------------------------------------------------------------------- sources and taste
def list_sources(db_path: Any) -> List[Dict[str, Any]]:
    cols = ("id", "url", "host", "name", "added_at", "last_checked_at", "last_ok", "last_error", "items_total")
    with _conn(db_path) as conn:
        rows = conn.execute(f"SELECT {', '.join(cols)} FROM feed_sources ORDER BY id").fetchall()
    return [dict(zip(cols, r)) for r in rows]


def add_source(db_path: Any, url: str, name: str = "") -> Dict[str, Any]:
    url = normalise_url(url)
    host = host_of(url)
    if not host or urlparse(url).scheme not in ("http", "https"):
        raise ValueError("that is not a web address")
    name = (name or default_name(url)).strip()[:80]
    with _conn(db_path) as conn:
        conn.execute("INSERT OR IGNORE INTO feed_sources(url, host, name, added_at) VALUES(?,?,?,?)", (url, host, name, _now()))
        row = conn.execute("SELECT id, name FROM feed_sources WHERE url=?", (url,)).fetchone()
    return {"id": int(row[0]), "url": url, "host": host, "name": str(row[1])}


def find_source(db_path: Any, what: str) -> Optional[Dict[str, Any]]:
    w = normalise_url(what).lower()
    for s in list_sources(db_path):
        if w in (s["url"].lower(), s["name"].lower(), s["host"].lower()) or (len(w) >= 3 and w in s["name"].lower()):
            return s
    return None


def remove_source(db_path: Any, source: Dict[str, Any]) -> int:
    with _conn(db_path) as conn:
        gone = conn.execute("DELETE FROM campaign_items WHERE kind=? AND source=?", (KIND, source["name"])).rowcount
        conn.execute("DELETE FROM campaign_events WHERE kind=? AND source=?", (KIND, source["name"]))
        conn.execute("DELETE FROM feed_sources WHERE id=?", (int(source["id"]),))
    return int(gone or 0)


def url_is_watched(db_path: Any, url: str) -> bool:
    """Fail closed: a fetch goes only to a URL the owner added, exactly."""
    u = normalise_url(url)
    return any(s["url"] == u for s in list_sources(db_path))


def taste(db_path: Any) -> Dict[str, int]:
    with _conn(db_path) as conn:
        return {str(w): int(x) for w, x in conn.execute("SELECT word, weight FROM feed_taste ORDER BY word").fetchall()}


def set_taste(db_path: Any, words: str, weight: int) -> List[str]:
    out = []
    with _conn(db_path) as conn:
        for w in re.split(r"\s*(?:,|;| and | or )\s*", str(words or "")):
            w = w.strip().strip("\"'").lower()
            if w:
                conn.execute("INSERT OR REPLACE INTO feed_taste(word, weight) VALUES(?,?)", (w, int(weight)))
                out.append(w)
    return out


def score(title: str, summary: str, words: Dict[str, int]) -> Tuple[int, List[str]]:
    t, s = str(title or "").lower(), str(summary or "").lower()
    total, why = 0, []
    for w, weight in words.items():
        pat = re.compile(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])")
        if pat.search(t):
            total += weight
            why.append(("+" if weight > 0 else "") + f"{weight} {w}")
        elif pat.search(s):
            half = weight // 2 if weight > 0 else weight
            total += half
            why.append(("+" if half > 0 else "") + f"{half} {w} (text)")
    return total, why


# ---------------------------------------------------------------------------------------- parsing
def plain(text: str) -> str:
    """Markup to one line of text: tags become spaces, entities their characters, a gap before punctuation closed."""
    return _PUNCT_GAP_RE.sub(r"\1", _WS_RE.sub(" ", html.unescape(_TAG_RE.sub(" ", str(text or ""))))).strip()


def _text(el: Any) -> str:
    return plain((el.text if el is not None else "") or "")


def _child(el: Any, *names: str) -> Any:
    for n in names:
        found = el.find(n)
        if found is not None:
            return found
    return None


def parse_feed(raw: str) -> Tuple[str, List[Dict[str, str]]]:
    """(format, entries) for RSS 2.0, Atom or JSON Feed; ("", []) when it is none of them. An entry is
    {key, title, link, published, summary, author}; key = id/guid, else link, else the title."""
    text = str(raw or "").strip()
    if not text:
        return "", []
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            return "", []
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return "", []
        out = []
        for it in items[:MAX_ITEMS_PER_POLL]:
            if not isinstance(it, dict):
                continue
            title = _WS_RE.sub(" ", str(it.get("title") or "")).strip()
            link = str(it.get("url") or it.get("external_url") or "").strip()
            summary = plain(str(it.get("summary") or it.get("content_text") or it.get("content_html") or ""))
            out.append({"key": str(it.get("id") or link or title), "title": title or link, "link": link, "published": str(it.get("date_published") or it.get("date_modified") or ""),
                        "summary": summary[:300], "author": str(((it.get("author") or {}).get("name") if isinstance(it.get("author"), dict) else it.get("author")) or "")})
        return "json", [e for e in out if e["title"]]
    try:
        root = ET.fromstring(text.encode("utf-8", "replace") if "encoding=" in text[:100] else text)
    except ET.ParseError:
        return "", []
    tag = root.tag.lower()
    if tag.endswith("rss") or tag.endswith("rdf"):
        channel = root.find("channel") if root.find("channel") is not None else root
        out = []
        for it in channel.iter("item"):
            title, link = _text(_child(it, "title")), _text(_child(it, "link"))
            guid = _text(_child(it, "guid"))
            out.append({"key": guid or link or title, "title": title or link, "link": link, "published": _text(_child(it, "pubDate", "{http://purl.org/dc/elements/1.1/}date")),
                        "summary": _text(_child(it, "description", "{http://purl.org/rss/1.0/modules/content/}encoded"))[:300],
                        "author": _text(_child(it, "author", "{http://purl.org/dc/elements/1.1/}creator"))})
            if len(out) >= MAX_ITEMS_PER_POLL:
                break
        return "rss", [e for e in out if e["title"]]
    if root.tag == _ATOM + "feed" or tag.endswith("feed"):
        ns = _ATOM if root.tag.startswith(_ATOM) else ""
        out = []
        for en in root.iter(ns + "entry"):
            link = ""
            for ln in en.findall(ns + "link"):
                if ln.get("rel") in (None, "alternate"):
                    link = str(ln.get("href") or "")
                    break
            title = _text(_child(en, ns + "title"))
            out.append({"key": _text(_child(en, ns + "id")) or link or title, "title": title or link, "link": link,
                        "published": _text(_child(en, ns + "published", ns + "updated")),
                        "summary": _text(_child(en, ns + "summary", ns + "content"))[:300],
                        "author": _text(_child(_child(en, ns + "author") if _child(en, ns + "author") is not None else en, ns + "name"))})
            if len(out) >= MAX_ITEMS_PER_POLL:
                break
        return "atom", [e for e in out if e["title"]]
    return "", []


# ---------------------------------------------------------------------------------------- items
def ingest(db_path: Any, source: Dict[str, Any], entries: List[Dict[str, str]]) -> Dict[str, Any]:
    """Entries into campaign_items (status 'new' until read); a new key is a `new` event, a changed title an
    `update` event. Returns {new, updated, seen, new_items}."""
    words = taste(db_path)
    now = _now()
    new_items: List[Dict[str, Any]] = []
    updated = seen = 0
    with _conn(db_path) as conn:
        for e in entries:
            key = f"{source['name']}|{e['key']}"[:500]
            sc, why = score(e["title"], e["summary"], words)
            detail = json.dumps({"link": e["link"], "summary": e["summary"], "author": e["author"], "score": sc, "why": why})
            row = conn.execute("SELECT title, status FROM campaign_items WHERE kind=? AND key=?", (KIND, key)).fetchone()
            if row is None:
                conn.execute("INSERT INTO campaign_items(kind, key, source, title, version, first_seen, changed_at, seen_at, status, detail_json) VALUES(?,?,?,?,?,?,?,?,'new',?)",
                             (KIND, key, source["name"], e["title"], e["published"], now, now, now, detail))
                conn.execute("INSERT INTO campaign_events(kind, item_key, source, at, what, old_value, new_value, detail_json) VALUES(?,?,?,?,?,?,?,?)",
                             (KIND, key, source["name"], now, "new", "", e["title"], json.dumps({"link": e["link"], "score": sc})))
                new_items.append({"key": key, "title": e["title"], "link": e["link"], "source": source["name"], "score": sc, "why": why, "published": e["published"]})
            elif str(row[0] or "") != e["title"]:
                conn.execute("UPDATE campaign_items SET title=?, changed_at=?, seen_at=?, detail_json=? WHERE kind=? AND key=?", (e["title"], now, now, detail, KIND, key))
                conn.execute("INSERT INTO campaign_events(kind, item_key, source, at, what, old_value, new_value, detail_json) VALUES(?,?,?,?,?,?,?,?)",
                             (KIND, key, source["name"], now, "update", str(row[0] or ""), e["title"], json.dumps({"link": e["link"]})))
                updated += 1
            else:
                conn.execute("UPDATE campaign_items SET seen_at=?, detail_json=? WHERE kind=? AND key=?", (now, detail, KIND, key))
                seen += 1
        # keep the table bounded: the oldest read items beyond KEEP_PER_FEED go
        conn.execute("DELETE FROM campaign_items WHERE kind=? AND source=? AND status='seen' AND id NOT IN "
                     "(SELECT id FROM campaign_items WHERE kind=? AND source=? ORDER BY id DESC LIMIT ?)", (KIND, source["name"], KIND, source["name"], KEEP_PER_FEED))
        total = conn.execute("SELECT COUNT(*) FROM campaign_items WHERE kind=? AND source=?", (KIND, source["name"])).fetchone()[0]
        conn.execute("UPDATE feed_sources SET last_checked_at=?, last_ok=1, last_error=NULL, items_total=? WHERE id=?", (now, int(total), int(source["id"])))
    new_items.sort(key=_by_score)
    return {"new": len(new_items), "updated": updated, "seen": seen, "new_items": new_items}


def _by_score(item: Dict[str, Any]) -> int:
    """Best first; ties keep the feed's own order (newest first), because published dates come in every format."""
    return -int(item.get("score") or 0)


def _mark_failed(db_path: Any, source: Dict[str, Any], error: str) -> None:
    with _conn(db_path) as conn:
        conn.execute("UPDATE feed_sources SET last_checked_at=?, last_ok=0, last_error=? WHERE id=?", (_now(), str(error)[:200], int(source["id"])))


def unread(db_path: Any, name: str = "", limit: int = LIST_LIMIT) -> List[Dict[str, Any]]:
    """The unread items, best score first then newest."""
    q = "SELECT id, key, source, title, version, first_seen, detail_json FROM campaign_items WHERE kind=? AND status='new'" + (" AND source=?" if name else "")
    with _conn(db_path) as conn:
        rows = conn.execute(q + " ORDER BY id DESC LIMIT 400", (KIND, name) if name else (KIND,)).fetchall()
    out = []
    for r in rows:
        try:
            d = json.loads(r[6] or "{}")
        except ValueError:
            d = {}
        out.append({"id": int(r[0]), "key": r[1], "source": r[2], "title": r[3], "published": r[4] or "", "first_seen": r[5], "link": str(d.get("link") or ""),
                    "summary": str(d.get("summary") or ""), "score": int(d.get("score") or 0), "why": d.get("why") or []})
    out.sort(key=_by_score)
    return out[:limit]


def mark_read(db_path: Any) -> int:
    with _conn(db_path) as conn:
        return int(conn.execute("UPDATE campaign_items SET status='seen' WHERE kind=? AND status='new'", (KIND,)).rowcount or 0)


def item_by_number(db_path: Any, n: int) -> Optional[Dict[str, Any]]:
    """The n-th item of the last "what's new" listing (the same order: unread, best first)."""
    items = unread(db_path, limit=LIST_LIMIT)
    return items[n - 1] if 1 <= n <= len(items) else None


# ---------------------------------------------------------------------------------------- the fetch
async def _call(ports: Any, tool: str, args: Dict[str, Any], timeout: int = 60) -> Dict[str, Any]:
    raw = await ports.execute_tool(tool=tool, args=args, timeout_seconds=int(timeout))
    inner = ports.unwrap(raw) if getattr(ports, "unwrap", None) else raw
    inner = inner if isinstance(inner, dict) else {}
    nested = inner.get("result") if isinstance(inner.get("result"), dict) else None
    if nested and any(k in nested for k in ("ok", "session_id", "value", "error", "detail")):
        inner = nested
    ok = bool(inner.get("ok", (raw or {}).get("ok", False))) if inner else bool((raw or {}).get("ok", False))
    return {**inner, "ok": ok, "error": str(inner.get("error") or inner.get("detail") or (raw or {}).get("error") or "")}


def _record(ports: Any, url: str, allowed: bool, received: int, reason: str) -> None:
    rec = getattr(ports, "record_egress", None)
    if rec is None:
        return
    try:
        rec(server=host_of(url), tool="feeds", url=url, allowed=allowed, classification="internet", bytes=len(url), received=int(received), reason=reason, opt_in=f"feed:{host_of(url)}")
    except Exception:  # pylint: disable=broad-except
        pass


async def fetch_feed(ports: Any, db: str, url: str) -> Tuple[str, str]:
    """(raw, error) -- through the host's plain-HTTP browser session, only to a URL the owner added, logged."""
    if not url_is_watched(db, url):
        return "", f"refused: {url} is not a feed you added"
    opened = await _call(ports, "browser_session_open", {"browser": "http-fetch", "headless": True}, 30)
    sid = str(opened.get("session_id") or "")
    if not sid:
        _record(ports, url, False, 0, opened.get("error") or "no session")
        return "", f"could not open a fetch session ({opened.get('error') or 'no session'})"
    try:
        nav = await _call(ports, "browser_navigate", {"session_id": sid, "url": url}, 60)
        if not nav["ok"]:
            _record(ports, url, False, 0, nav["error"])
            return "", f"could not reach it ({nav['error'] or 'navigation failed'})"
        page = await _call(ports, "browser_extract", {"session_id": sid, "mode": "html"}, 30)
        raw = str(page.get("value") or "")
        _record(ports, url, True, len(raw), "")
        if len(raw) > MAX_RAW:
            return "", f"the answer is {len(raw):,} bytes -- not a feed"
        return raw, ""
    finally:
        try:
            await _call(ports, "browser_close", {"session_id": sid}, 15)
        except Exception:  # pylint: disable=broad-except
            pass


async def poll_all(db: str, ports: Any, only: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    sources = [only] if only else list_sources(db)
    checked, new_items, errors = [], [], []
    for s in sources:
        raw, err = await fetch_feed(ports, db, s["url"])
        if err:
            _mark_failed(db, s, err)
            errors.append(f"{s['name']}: {err}")
            continue
        fmt, entries = parse_feed(raw)
        if not fmt:
            _mark_failed(db, s, "not RSS, Atom or JSON Feed")
            errors.append(f"{s['name']}: the address answers, but not with RSS, Atom or JSON Feed")
            continue
        res = ingest(db, s, entries)
        checked.append({"name": s["name"], "format": fmt, "entries": len(entries), **{k: res[k] for k in ("new", "updated", "seen")}})
        new_items.extend(res["new_items"])
    new_items.sort(key=_by_score)
    return {"ok": not errors or bool(checked), "checked": checked, "new_items": new_items, "errors": errors}


def render_poll(out: Dict[str, Any]) -> str:
    checked, errors, new_items = out.get("checked") or [], out.get("errors") or [], out.get("new_items") or []
    if not checked and not errors:
        return "No feeds to check. Say \"watch the feed <address>\" to add one."
    parts = [f"{c['name']}: {c['entries']} entries, {c['new']} new" for c in checked] + errors
    head = f"Checked {len(checked)} feed(s): " + "; ".join(parts) + "."
    if new_items:
        head += " New: " + "; ".join(_line(i) for i in new_items[:NOTIFY_TOP]) + ". Say \"what's new in my feeds\"."
    return head


def _line(i: Dict[str, Any]) -> str:
    sc = int(i.get("score") or 0)
    return (f"[{sc:+d}] " if sc else "") + f"{i['title']} ({i['source']})"


def render_new(items: List[Dict[str, Any]], name: str = "") -> str:
    where = f"the {name} feed" if name else "your feeds"
    if not items:
        return f"Nothing new in {where}. Say \"check my feeds\" to look now."
    lines = [f"{len(items)} unread in {where}, best first:"]
    for n, i in enumerate(items, 1):
        why = f" -- {', '.join(i['why'])}" if i.get("why") else ""
        lines.append(f"{n}. {_line(i)}{why}" + (f"\n   {i['link']}" if i.get("link") else ""))
    lines.append("Say \"open feed item <n>\", \"prefer <words> in my feeds\", or \"mark my feeds read\".")
    return "\n".join(lines)


def status_line(db: Any) -> str:
    sources = list_sources(db)
    if not sources:
        return "Feeds: none. Say \"watch the feed <address>\" (RSS, Atom or JSON Feed) to add one; it is fetched only when you ask or on a schedule you set."
    bits = []
    for s in sources:
        b = f"{s['name']} ({s['host']}, {int(s['items_total'] or 0)} items"
        if s["last_checked_at"]:
            b += f", checked {s['last_checked_at'][:16].replace('T', ' ')}"
            if not s["last_ok"]:
                b += f", last problem: {s['last_error']}"
        bits.append(b + ")")
    n_unread = len(unread(db, limit=400))
    t = taste(db)
    tail = f" Unread: {n_unread}." + (f" Taste: {', '.join(f'{w} {x:+d}' for w, x in sorted(t.items()))}." if t else "")
    return "Feeds: " + "; ".join(bits) + "." + tail


# ---------------------------------------------------------------------------------------- the owner's step and the scheduled action
def _out(ok: bool, public: Dict[str, Any], summary: str) -> Dict[str, Any]:
    return {"key": "feeds", "ok": ok, "result": public, "public": public, "summary": summary}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    if not db:
        return _out(False, {}, "No memory database is configured.")
    what = args.get("action")
    if what == "unavailable":
        return _out(False, {"unavailable": args.get("tools")}, f"I can't fetch from this host: {', '.join(args.get('tools') or [])} is not available.")
    if what == "watch":
        try:
            src = add_source(db, str(args.get("url") or ""), str(args.get("name") or ""))
        except ValueError as exc:
            return _out(False, {}, f"Not added: {exc}.")
        out = await poll_all(db, ports, only={**src, "items_total": 0})
        if out["errors"]:
            remove_source(db, src)
            return _out(False, {"added": False}, f"Not added -- {out['errors'][0]}.")
        c = out["checked"][0]
        return _out(True, {"added": True, "name": src["name"], "host": src["host"], "format": c["format"], "entries": c["entries"]},
                    f"Watching {src['name']} ({c['format']}, {c['entries']} entries; {c['new']} unread). Only {src['host']} is fetched, only for this feed. "
                    f"Say \"check my feeds every hour\" to poll it on your clock, \"what's new in my feeds\" to read, \"prefer <words> in my feeds\" to rank.")
    if what == "unwatch":
        src = find_source(db, str(args.get("what") or ""))
        if not src:
            return _out(False, {}, f"I'm not watching a feed called {args.get('what')}. " + status_line(db))
        gone = remove_source(db, src)
        return _out(True, {"removed": src["name"], "items": gone}, f"Stopped watching {src['name']}; {gone} item(s) forgotten.")
    if what == "list":
        return _out(True, {"sources": [s["name"] for s in list_sources(db)]}, status_line(db))
    if what == "check":
        out = await poll_all(db, ports)
        return _out(bool(out["ok"]), {"checked": out["checked"], "errors": out["errors"], "new": len(out["new_items"])}, render_poll(out))
    if what == "new":
        name = str(args.get("name") or "")
        src = find_source(db, name) if name else None
        if name and not src:
            return _out(False, {}, f"I'm not watching a feed called {name}. " + status_line(db))
        items = unread(db, src["name"] if src else "")
        return _out(True, {"unread": len(items), "items": [{"n": n, "title": i["title"], "link": i["link"], "score": i["score"]} for n, i in enumerate(items, 1)]},
                    render_new(items, src["name"] if src else ""))
    if what == "taste":
        words = set_taste(db, str(args.get("words") or ""), int(args.get("weight") or 0))
        return _out(True, {"words": words, "weight": int(args.get("weight") or 0)},
                    f"Noted: {', '.join(words)} {'preferred' if int(args.get('weight') or 0) > 0 else 'avoided'} in your feeds. New items are scored as they arrive.")
    if what == "read":
        n = mark_read(db)
        return _out(True, {"read": n}, f"Marked {n} item(s) read.")
    if what == "open":
        item = item_by_number(db, int(args.get("n") or 0))
        if not item or not item.get("link"):
            return _out(False, {}, "There is no such unread item (say \"what's new in my feeds\" for the numbers).")
        res = await _call(ports, "browser_open", {"url": item["link"]}, 30)
        return _out(bool(res["ok"]), {"opened": item["link"]}, f"Opened {item['title']} ({item['link']})." if res["ok"] else f"Couldn't open it: {res['error']}")
    return _out(False, {}, "I didn't understand that feeds request.")


async def poll_scheduled(ports: Any, event: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The scheduler's form (`feed.poll`): same fetch, same log; the new items are the notification, silence otherwise."""
    db = getattr(ports, "db_path", "") or ""
    if not db:
        return {"ok": False, "summary": "No memory database is configured."}
    out = await poll_all(db, ports)
    summary = render_poll(out)
    notify = ""
    if out["new_items"]:
        notify = f"Feeds: {len(out['new_items'])} new -- " + "; ".join(_line(i) for i in out["new_items"][:NOTIFY_TOP])
    elif out["errors"] and not out["checked"]:
        notify = "Feeds: " + "; ".join(out["errors"])[:300]
    return {"ok": bool(out["ok"]), "summary": summary, "notify": notify}


def brief_line(db_path: Any) -> str:
    try:
        sources = list_sources(db_path)
    except sqlite3.Error:
        return ""
    if not sources:
        return ""
    n = len(unread(db_path, limit=400))
    return f"Feeds: {len(sources)} watched, {n} unread." + (" Say \"what's new in my feeds\"." if n else "")
