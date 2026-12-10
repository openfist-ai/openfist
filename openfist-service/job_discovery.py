"""11bw -- find the jobs, score them, learn what the owner wants, queue them for a phone review.

Phase 2 of the job work (11bv was "apply to <link>"). Four more patterns, all local:

  * the WATCHLIST -- companies the owner names, each a board on one of the three ATSs that publish
    an official public job-board API (Greenhouse, Lever, Ashby). Adding a company IS the opt-in for
    that one destination, the way approving one MCP server does not open the internet (11bw keeps
    the data-locality shape: a fetch to any host but those three official API hosts is refused
    before it happens, and every fetch is written to the same egress log as MCP calls);
  * the FIT -- every posting is scored 0-100 with reasons: how well the indexed resumes cover it,
    the owner's stated prefer/avoid words and remote wish, recency, and
  * the LEARNED TASTE -- every approve and skip teaches term weights (title, department, location,
    remote), so the queue sorts more like the owner with each decision;
  * the QUEUE -- new postings wait in `job_candidates` until reviewed; "approve 1 3" / "skip 2";
    "apply to approved jobs" hands each one to job_apply, which still confirms before Submit.

Network: this module opens no socket. The fetch rides the host browser (browser_navigate +
browser_extract html), the same path research.web already uses -- so the service's two network
call sites stay two. Nothing personal is sent: a GET for public postings.
"""
import html as _html
import json
import re
import sqlite3
import sqlite_conn
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import campaigns
import job_apply

# ------------------------------------------------------------------------- the three official APIs
API_HOSTS = {"greenhouse": "boards-api.greenhouse.io", "lever": "api.lever.co", "ashby": "api.ashbyhq.com"}
ALLOWED_API_HOSTS = frozenset(API_HOSTS.values())
BOARD_HOSTS = {
    "job-boards.greenhouse.io": "greenhouse", "boards.greenhouse.io": "greenhouse", "boards-api.greenhouse.io": "greenhouse",
    "jobs.lever.co": "lever", "api.lever.co": "lever",
    "jobs.ashbyhq.com": "ashby", "api.ashbyhq.com": "ashby",
}
QUEUE_SIZE = 12
RECENT_DAYS = 7
DISCOVER_TOOLS = {"browser_session_open", "browser_navigate", "browser_extract", "browser_close"}


def api_url(ats: str, board: str) -> str:
    if ats == "greenhouse":
        return f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"
    if ats == "lever":
        return f"https://api.lever.co/v0/postings/{board}?mode=json"
    if ats == "ashby":
        return f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true"
    return ""


def host_is_allowed(url: str) -> bool:
    """Fail-closed: only the three official API hosts, exactly."""
    return (urlparse(str(url or "")).hostname or "").lower() in ALLOWED_API_HOSTS


def parse_board_url(url: str) -> Optional[Dict[str, str]]:
    """A board or listing link -> {ats, board}. 'https://jobs.lever.co/acme/1b2c' -> lever/acme."""
    p = urlparse(str(url or "").strip())
    host = (p.hostname or "").lower().removeprefix("www.")
    ats = BOARD_HOSTS.get(host)
    if not ats:
        return None
    parts = [s for s in (p.path or "").split("/") if s]
    if ats == "greenhouse" and host == "boards-api.greenhouse.io":
        parts = parts[2:3] if len(parts) >= 3 and parts[0] == "v1" else []
    if ats == "lever" and host == "api.lever.co":
        parts = parts[2:3] if len(parts) >= 3 and parts[0] == "v0" else []
    if ats == "ashby" and host == "api.ashbyhq.com":
        parts = parts[2:3] if len(parts) >= 3 and parts[0] == "posting-api" else []
    if not parts or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}", parts[0]):
        return None
    return {"ats": ats, "board": parts[0]}


def _strip_tags(text: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", str(text or ""), flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", _html.unescape(text)).strip()


def json_from_page_html(page_html: str) -> Any:
    """Chromium shows a JSON response as <pre>…</pre>; take that, else the largest JSON span."""
    raw = str(page_html or "")
    m = re.search(r"<pre[^>]*>(.*?)</pre>", raw, flags=re.S | re.I)
    body = _html.unescape(m.group(1)) if m else _html.unescape(re.sub(r"<[^>]+>", "", raw))
    body = body.strip()
    try:
        return json.loads(body)
    except ValueError:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        a, b = body.find(opener), body.rfind(closer)
        if a != -1 and b > a:
            try:
                return json.loads(body[a:b + 1])
            except ValueError:
                continue
    return None


def _iso(value: Any) -> str:
    if isinstance(value, (int, float)):
        secs = float(value) / (1000.0 if value > 10_000_000_000 else 1.0)
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(secs))
    return str(value or "")[:20]


def normalize_postings(ats: str, company: str, payload: Any) -> List[Dict[str, Any]]:
    """The three shapes -> one: url, title, location, department, posted_at, remote, text."""
    out: List[Dict[str, Any]] = []
    if ats == "greenhouse":
        for j in (payload or {}).get("jobs", []) if isinstance(payload, dict) else []:
            out.append({
                "url": str(j.get("absolute_url") or ""), "title": str(j.get("title") or ""),
                "location": str(((j.get("location") or {}).get("name")) or ""),
                "department": ", ".join(str(d.get("name") or "") for d in (j.get("departments") or []) if isinstance(d, dict)),
                "posted_at": _iso(j.get("updated_at") or j.get("first_published")),
                "remote": "remote" in str(((j.get("location") or {}).get("name")) or "").lower(),
                "text": _strip_tags(j.get("content") or "")[:6000],
            })
    elif ats == "lever":
        for j in payload if isinstance(payload, list) else []:
            cats = j.get("categories") or {}
            out.append({
                "url": str(j.get("hostedUrl") or j.get("applyUrl") or ""), "title": str(j.get("text") or ""),
                "location": str(cats.get("location") or ""),
                "department": ", ".join(str(cats.get(k) or "") for k in ("team", "department") if cats.get(k)),
                "posted_at": _iso(j.get("createdAt")),
                "remote": "remote" in (str(cats.get("location") or "") + " " + str(j.get("workplaceType") or "")).lower(),
                "text": str(j.get("descriptionPlain") or _strip_tags(j.get("description") or ""))[:6000],
            })
    elif ats == "ashby":
        for j in (payload or {}).get("jobs", []) if isinstance(payload, dict) else []:
            out.append({
                "url": str(j.get("jobUrl") or j.get("applyUrl") or ""), "title": str(j.get("title") or ""),
                "location": str(j.get("location") or ""),
                "department": ", ".join(str(j.get(k) or "") for k in ("department", "team") if j.get(k)),
                "posted_at": _iso(j.get("publishedAt")),
                "remote": bool(j.get("isRemote")) or "remote" in str(j.get("location") or "").lower(),
                "text": str(j.get("descriptionPlain") or _strip_tags(j.get("descriptionHtml") or ""))[:6000],
            })
    for c in out:
        c["company"] = company
        c["ats"] = ats
    return [c for c in out if c["url"] and c["title"]]


# ------------------------------------------------------------------------- local memory
_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS job_watchlist (id INTEGER PRIMARY KEY AUTOINCREMENT, ats TEXT, board TEXT,
       company TEXT, added_at TEXT, last_checked TEXT, last_count INTEGER, UNIQUE(ats, board))""",
    # job_candidates is a view over campaign_items (kind='job') since 11ch -- see campaigns.py
    "CREATE TABLE IF NOT EXISTS job_preferences (key TEXT PRIMARY KEY, value TEXT)",
    "CREATE TABLE IF NOT EXISTS job_taste (term TEXT PRIMARY KEY, approvals INTEGER DEFAULT 0, skips INTEGER DEFAULT 0)",
]


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=10)
    campaigns.ensure(conn)                   # the generic tables and the job views over them, first
    for stmt in _SCHEMA:
        conn.execute(stmt)
    return conn


def _norm_url(url: str) -> str:
    return job_apply.normalize_url(url)     # one key per job across the queue and the application log


def add_watch(db_path: Any, ats: str, board: str, company: str = "") -> Dict[str, Any]:
    company = company or board.replace("-", " ").title()
    with _conn(db_path) as conn:
        conn.execute("INSERT INTO job_watchlist(ats, board, company, added_at) VALUES(?,?,?,?) "
                     "ON CONFLICT(ats, board) DO UPDATE SET company=excluded.company", (ats, board, company, _now()))
    return {"ats": ats, "board": board, "company": company}


def remove_watch(db_path: Any, board: str) -> int:
    with _conn(db_path) as conn:
        return conn.execute("DELETE FROM job_watchlist WHERE board=? OR lower(company)=lower(?)", (board, board)).rowcount


def list_watch(db_path: Any) -> List[Dict[str, Any]]:
    with _conn(db_path) as conn:
        rows = conn.execute("SELECT ats, board, company, last_checked, last_count FROM job_watchlist ORDER BY company").fetchall()
    return [dict(zip(("ats", "board", "company", "last_checked", "last_count"), r)) for r in rows]


def get_preferences(db_path: Any) -> Dict[str, str]:
    with _conn(db_path) as conn:
        return {k: v for k, v in conn.execute("SELECT key, value FROM job_preferences")}


def set_preference(db_path: Any, key: str, value: str) -> None:
    with _conn(db_path) as conn:
        conn.execute("INSERT INTO job_preferences(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, str(value)))


def _taste(db_path: Any) -> Dict[str, Tuple[int, int]]:
    with _conn(db_path) as conn:
        return {t: (int(a), int(s)) for t, a, s in conn.execute("SELECT term, approvals, skips FROM job_taste")}


_STOP = {"and", "the", "of", "for", "to", "in", "a", "an", "or", "with", "at", "on", "senior", "sr", "ii", "iii", "us", "usa"}


def taste_terms(candidate: Dict[str, Any]) -> List[str]:
    words = re.findall(r"[a-z][a-z0-9+#.-]{1,}", (str(candidate.get("title") or "") + " " + str(candidate.get("department") or "")).lower())
    terms = sorted({w for w in words if w not in _STOP})
    loc = re.sub(r"[^a-z ]", "", str(candidate.get("location") or "").lower()).strip()
    if loc:
        terms.append("loc:" + loc[:40])
    terms.append("remote:yes" if candidate.get("remote") else "remote:no")
    return terms


def learn(db_path: Any, candidate: Dict[str, Any], approved: bool) -> None:
    learn_terms(db_path, taste_terms(candidate), 1 if approved else -1)


def learn_terms(db_path: Any, terms: List[str], weight: int) -> None:
    """11by: move the taste weights by |weight| -- positive counts as approvals, negative as skips.
    Outcomes (a reply, an interview, an offer, a rejection) use this so the queue learns from what
    actually came back, not only from what he clicked."""
    if not weight or not terms:
        return
    col = "approvals" if weight > 0 else "skips"
    n = abs(int(weight))
    with _conn(db_path) as conn:
        for term in terms:
            conn.execute(f"INSERT INTO job_taste(term, {col}) VALUES(?,?) ON CONFLICT(term) DO UPDATE SET {col}={col}+?", (term, n, n))


# ------------------------------------------------------------------------- scoring, with reasons
def _terms_from(text: str) -> List[str]:
    return [t.strip().lower() for t in re.split(r"[,;/]| and ", str(text or "")) if t.strip()]


def _days_ago(iso: str) -> Optional[float]:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(iso or ""))
    if not m:
        return None
    try:
        then = time.mktime((int(m.group(1)), int(m.group(2)), int(m.group(3)), 0, 0, 0, 0, 0, -1))
    except (OverflowError, ValueError):
        return None
    return max(0.0, (time.time() - then) / 86400.0)


def score_candidate(candidate: Dict[str, Any], prefs: Dict[str, str], taste: Dict[str, Tuple[int, int]],
                    resume_hits: List[Dict[str, Any]]) -> Tuple[int, List[str]]:
    """0-100 and the reasons, in the order they mattered. Deterministic; no model."""
    score, reasons = 30, []
    title = str(candidate.get("title") or "").lower()
    covered = 0
    files = set()
    for h in resume_hits or []:
        name = str(h.get("filename") or h.get("source_path") or "")
        if re.search(r"resume|\bcv\b", name, re.I):
            covered += int(h.get("covered") or 0)
            files.add(name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1])
    if covered:
        gain = min(35, covered * 3)
        score += gain
        reasons.append(f"your resume covers {covered} of its terms (+{gain})")
    for t in _terms_from(prefs.get("prefer", "")):
        if t and t in title:
            score += 20
            reasons.append(f"title has '{t}' (+20)")
            break
    for t in _terms_from(prefs.get("avoid", "")):
        if t and t in title:
            score -= 40
            reasons.append(f"title has '{t}', which you avoid (-40)")
            break
    wants_remote = prefs.get("remote", "").lower() in ("yes", "true", "remote", "prefer")
    if wants_remote and candidate.get("remote"):
        score += 10
        reasons.append("remote (+10)")
    elif wants_remote and not candidate.get("remote"):
        score -= 5
        reasons.append("not remote (-5)")
    for loc in _terms_from(prefs.get("locations", "")):
        if loc and loc in str(candidate.get("location") or "").lower():
            score += 10
            reasons.append(f"in {loc} (+10)")
            break
    learned = 0.0
    for term in taste_terms(candidate):
        a, s = taste.get(term, (0, 0))
        if a + s:
            learned += 6.0 * (a - s) / (a + s + 2)
    learned = max(-20.0, min(20.0, learned))
    if abs(learned) >= 1:
        score += int(round(learned))
        reasons.append(f"like jobs you {'approved' if learned > 0 else 'skipped'} before ({int(round(learned)):+d})")
    days = _days_ago(candidate.get("posted_at", ""))
    if days is not None and days <= RECENT_DAYS:
        score += 5
        reasons.append("posted this week (+5)")
    return max(0, min(100, score)), reasons


def upsert_candidates(db_path: Any, candidates: List[Dict[str, Any]], scores: Dict[str, Tuple[int, List[str]]],
                      mark_stale: bool = True) -> Dict[str, int]:
    """New postings become status=new; known ones keep their status but refresh score and last_seen.
    Postings a board no longer lists are marked stale (never deleted: the log stays honest) -- only when the
    candidates ARE a board's full list; a pasted e-mail (11bz) is a sample, so it passes mark_stale=False."""
    seen_norms, new, updated = set(), 0, 0
    with _conn(db_path) as conn:
        for c in candidates:
            norm = _norm_url(c["url"])
            seen_norms.add((c["ats"], norm))
            sc, reasons = scores.get(c["url"], (0, []))
            row = conn.execute("SELECT id, status FROM job_candidates WHERE url_norm=?", (norm,)).fetchone()
            if row:
                conn.execute("UPDATE job_candidates SET score=?, reasons_json=?, last_seen=?, title=?, location=?, text=?, "
                             "status=CASE WHEN status='stale' THEN 'new' ELSE status END WHERE id=?",
                             (sc, json.dumps(reasons), _now(), c["title"], c["location"], c["text"], row[0]))
                updated += 1
            else:
                conn.execute("INSERT INTO job_candidates(url, url_norm, company, title, location, department, ats, posted_at, "
                             "remote, text, score, reasons_json, status, first_seen, last_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'new',?,?)",
                             (c["url"], norm, c["company"], c["title"], c["location"], c["department"], c["ats"], c["posted_at"],
                              1 if c.get("remote") else 0, c["text"], sc, json.dumps(reasons), _now(), _now()))
                new += 1
        for ats in ({c["ats"] for c in candidates} if mark_stale else set()):
            company_set = {c["company"] for c in candidates if c["ats"] == ats}
            rows = conn.execute("SELECT id, url_norm FROM job_candidates WHERE ats=? AND status='new' AND company IN (%s)"
                                % ",".join("?" * len(company_set)), (ats, *company_set)).fetchall()
            for cid, norm in rows:
                if (ats, norm) not in seen_norms:
                    conn.execute("UPDATE job_candidates SET status='stale' WHERE id=?", (cid,))
    return {"new": new, "updated": updated}


def queue(db_path: Any, limit: int = QUEUE_SIZE, status: str = "new") -> List[Dict[str, Any]]:
    with _conn(db_path) as conn:
        rows = conn.execute("SELECT id, url, company, title, location, department, ats, posted_at, remote, score, reasons_json, status "
                            "FROM job_candidates WHERE status=? ORDER BY score DESC, first_seen DESC LIMIT ?", (status, int(limit))).fetchall()
    cols = ("id", "url", "company", "title", "location", "department", "ats", "posted_at", "remote", "score", "reasons_json", "status")
    out = []
    for r in rows:
        d = dict(zip(cols, r))
        try:
            d["reasons"] = json.loads(d.pop("reasons_json") or "[]")
        except ValueError:
            d["reasons"] = []
        out.append(d)
    return out


def decide(db_path: Any, positions: List[int], approved: bool) -> List[Dict[str, Any]]:
    """Positions are the numbers shown in the last queue rendering (1-based, same ordering)."""
    shown = queue(db_path, limit=QUEUE_SIZE)
    picked = [shown[i - 1] for i in positions if 1 <= i <= len(shown)]
    with _conn(db_path) as conn:
        for c in picked:
            conn.execute("UPDATE job_candidates SET status=?, decided_at=? WHERE id=?",
                         ("approved" if approved else "skipped", _now(), c["id"]))
    for c in picked:
        learn(db_path, c, approved)
    return picked


def mark_applied(db_path: Any, url: str, status: str) -> None:
    with _conn(db_path) as conn:
        conn.execute("UPDATE job_candidates SET status=?, decided_at=? WHERE url_norm=?", (status, _now(), _norm_url(url)))


# ------------------------------------------------------------------------- rendering for a phone
def render_queue(items: List[Dict[str, Any]], watch_count: int) -> str:
    if not items:
        if not watch_count:
            return ("Your job queue is empty and you are not watching any companies yet. Say "
                    "\"watch jobs at <a Greenhouse, Lever or Ashby board link>\" to add one, then \"find new jobs\".")
        return "Nothing new in your job queue. Say \"find new jobs\" to check the boards you watch."
    lines = [f"{len(items)} job(s) waiting for your review (say \"approve job 1 3\" or \"skip job 2\"):"]
    for i, c in enumerate(items, 1):
        where = ", ".join(x for x in (c.get("location"), "remote" if c.get("remote") else "") if x)
        why = "; ".join(c.get("reasons") or [])[:160]
        lines.append(f"{i}. {c['company']} — {c['title']}" + (f" ({where})" if where else "") + f" — fit {c['score']}/100"
                     + (f". {why}" if why else ""))
    return "\n".join(lines)


def render_discovery(summary: Dict[str, Any]) -> str:
    boards = summary.get("boards") or []
    if not boards:
        return "You are not watching any companies yet. Say \"watch jobs at <board link>\" first."
    parts = []
    for b in boards:
        if b.get("error"):
            parts.append(f"{b['company']}: {b['error']}")
        else:
            parts.append(f"{b['company']}: {b['count']} posting(s), {b['new']} new")
    head = f"Checked {len(boards)} board(s): " + "; ".join(parts) + "."
    top = summary.get("top") or []
    if top:
        head += " Best new fits: " + "; ".join(f"{c['company']} — {c['title']} ({c['score']})" for c in top[:3]) + ". Say \"show my job queue\"."
    return head


# ------------------------------------------------------------------------- the run
async def _call(ports: Any, tool: str, args: Dict[str, Any], timeout: Optional[int] = None) -> Dict[str, Any]:
    raw = await ports.execute_tool(tool=tool, args=args, timeout_seconds=int(timeout or ports.tool_timeout_seconds))
    inner = ports.unwrap(raw) if getattr(ports, "unwrap", None) else raw
    inner = inner if isinstance(inner, dict) else {}
    ok = bool(inner.get("ok", (raw or {}).get("ok", False))) if inner else bool((raw or {}).get("ok", False))
    return {**inner, "ok": ok, "error": str(inner.get("error") or inner.get("detail") or (raw or {}).get("error") or "")}


async def fetch_board(ports: Any, sid: str, ats: str, board: str) -> Tuple[Any, str, int]:
    """(payload, error, bytes) -- through the host browser, only to an official API host, logged."""
    url = api_url(ats, board)
    if not url or not host_is_allowed(url):
        return None, f"refused: {url or ats} is not one of the official job-board APIs", 0
    nav = await _call(ports, "browser_navigate", {"session_id": sid, "url": url}, 60)
    if not nav["ok"]:
        _record(ports, url, False, 0, nav["error"])
        return None, f"could not reach the board ({nav['error'] or 'navigation failed'})", 0
    page = await _call(ports, "browser_extract", {"session_id": sid, "mode": "html"})
    raw = str(page.get("value") or "")
    _record(ports, url, True, len(raw), "")
    payload = json_from_page_html(raw)
    if payload is None:
        return None, "the board answered but not with job data (moved, renamed, or blocked)", len(raw)
    return payload, "", len(raw)


def _record(ports: Any, url: str, allowed: bool, received: int, reason: str) -> None:
    rec = getattr(ports, "record_egress", None)
    if rec is None:
        return
    try:
        rec(server=(urlparse(url).hostname or ""), tool="job_discovery", url=url, allowed=allowed,
            classification="internet", bytes=len(url), received=received, reason=reason, opt_in="watchlist")
    except Exception:  # pylint: disable=broad-except
        pass


async def discover(ports: Any) -> Dict[str, Any]:
    db = getattr(ports, "db_path", "") or ""
    watch = list_watch(db)
    if not watch:
        return {"ok": False, "boards": [], "message": render_discovery({"boards": []})}
    prefs, taste = get_preferences(db), _taste(db)
    opened = await _call(ports, "browser_session_open", {"browser": "chromium", "headless": True})
    sid = str(opened.get("session_id") or "")
    if not sid:
        return {"ok": False, "boards": [], "message": f"Couldn't open the browser to check the boards: {opened.get('error') or 'no session'}."}
    boards, all_new = [], []
    try:
        for w in watch:
            payload, err, _n = await fetch_board(ports, sid, w["ats"], w["board"])
            if err:
                boards.append({"company": w["company"], "error": err})
                continue
            cands = normalize_postings(w["ats"], w["company"], payload)
            scores: Dict[str, Tuple[int, List[str]]] = {}
            for c in cands:
                hits = ports.search_docs(c["title"] + " " + c["text"][:1500]) if getattr(ports, "search_docs", None) else []
                scores[c["url"]] = score_candidate(c, prefs, taste, hits)
            before = {r["url"] for r in queue(db, limit=10_000)}
            counts = upsert_candidates(db, cands, scores)
            with _conn(db) as conn:
                conn.execute("UPDATE job_watchlist SET last_checked=?, last_count=? WHERE ats=? AND board=?",
                             (_now(), len(cands), w["ats"], w["board"]))
            boards.append({"company": w["company"], "count": len(cands), "new": counts["new"]})
            all_new += [{"company": w["company"], "title": c["title"], "score": scores[c["url"]][0]}
                        for c in cands if c["url"] not in before and _norm_url(c["url"]) not in {_norm_url(u) for u in before}]
    finally:
        await _call(ports, "browser_close", {"session_id": sid}, 20)
    all_new.sort(key=_score_key, reverse=True)
    summary = {"ok": True, "boards": boards, "top": all_new[:5], "new_total": len(all_new)}
    summary["message"] = render_discovery(summary)
    return summary


def _score_key(item: Dict[str, Any]) -> int:
    return int(item.get("score") or 0)


async def discover_scheduled(ports: Any, event: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """11bz: the scheduled form of discover(). Same fetch, same log; the result carries what to tell the
    owner without him asking: new fits, or that a check could not run. Silence when nothing is new."""
    out = await discover(ports)
    boards = out.get("boards") or []
    errors = [b for b in boards if b.get("error")]
    if not out.get("ok"):
        return {"ok": False, "summary": str(out.get("message") or ""), "notify": "Scheduled job check: " + str(out.get("message") or "")}
    new_total = int(out.get("new_total") or 0)
    notify = ""
    if new_total:
        tops = "; ".join(f"{c['company']} — {c['title']} ({c['score']})" for c in (out.get("top") or [])[:3])
        notify = f"{new_total} new job(s) in your queue: {tops}. Say 'show my job queue'."
    if errors and len(errors) == len(boards):
        return {"ok": False, "summary": str(out.get("message") or ""), "notify": "Scheduled job check: every board failed -- " + str(out.get("message") or "")[:200]}
    return {"ok": True, "summary": str(out.get("message") or ""), "notify": notify}


# ------------------------------------------------------------------------- recognising the request
_URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.I)
_WATCH_RE = re.compile(r"\b(watch|follow|track|monitor)\b.*\b(jobs?|openings|roles|postings|careers)\b|\b(add|put)\b.*\b(watch ?list)\b", re.I)
_UNWATCH_RE = re.compile(r"\b(stop watching|unwatch)\b|\bremove\b.*\b(jobs?|watch ?list|board)\b", re.I)
_DISCOVER_RE = re.compile(r"\b(find|check( for)?|look for|search for|fetch|pull|refresh|any)\b.*\bnew\b.*\bjobs?\b|\bnew jobs?\b|\bcheck the (job )?boards?\b|\brefresh (my )?job queue\b", re.I)
_QUEUE_RE = re.compile(r"\b(show|review|open|see|what'?s in|list)\b.*\bjob (queue|list)\b|\bjob queue\b|\bjobs? (to|for) review\b|\breview (my )?jobs\b", re.I)
_DECIDE_RE = re.compile(r"\b(approve|skip|reject|pass on|decline)\b\s*(the\s+)?(jobs?\s*)?(#?\s*\d+(?:\s*(?:,|and|&)?\s*#?\d+)*)", re.I)
_APPLY_APPROVED_RE = re.compile(r"\bapply\b.*\bapproved\b|\bapproved\b.*\bapply\b", re.I)
_PREFS_RE = re.compile(r"\bjob preferences?\b|\b(prefer|avoid)\b.*\b(roles?|jobs?|titles?)\b|\bi (want|prefer) (remote|hybrid|on-?site)\b", re.I)
_WATCHLIST_SHOW_RE = re.compile(r"\b(show|list|what|which)\b.*\b(watch ?list|(companies|boards) (i|am i|i am|i'm) watching|am i watching)\b", re.I)


def parse_preferences(goal: str) -> Dict[str, str]:
    text = str(goal or "")
    out: Dict[str, str] = {}
    m = re.search(r"\bprefer(?:red)?\b[:\s]+(.+?)(?=[;.]|\bavoid\b|$)", text, re.I)
    if m and not re.fullmatch(r"(remote|hybrid|on-?site)\b.*", m.group(1).strip(), re.I):
        out["prefer"] = m.group(1).strip().rstrip(",")
    m = re.search(r"\bavoid\b[:\s]+(.+?)(?=[;.]|\bprefer\b|$)", text, re.I)
    if m:
        out["avoid"] = m.group(1).strip().rstrip(",")
    if re.search(r"\b(remote)\b", text, re.I) and not re.search(r"\b(no|not|avoid) remote\b", text, re.I):
        out["remote"] = "yes"
    m = re.search(r"\b(?:in|near|around|location[s]?:?)\s+([A-Z][A-Za-z .]+(?:,\s*[A-Z]{2})?)", text)
    if m:
        out["locations"] = m.group(1).strip()
    return out


def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = str(goal or "").strip()
    if not text:
        return None
    urls = _URL_RE.findall(text)
    if _UNWATCH_RE.search(text):
        m = re.search(r"\b(?:watching|remove|unwatch)\s+([A-Za-z0-9][\w.-]{1,60})", text, re.I)
        return {"action": "unwatch", "board": (parse_board_url(urls[0]) or {}).get("board") if urls else (m.group(1) if m else "")}
    if urls and _WATCH_RE.search(text):
        b = parse_board_url(urls[0])
        return {"action": "watch", **b} if b else {"action": "watch_unsupported", "url": urls[0]}
    if _APPLY_APPROVED_RE.search(text):
        return {"action": "apply_approved"}
    m = _DECIDE_RE.search(text)
    if m and re.search(r"\bjobs?\b", text, re.I):
        nums = [int(n) for n in re.findall(r"\d+", m.group(4))]
        return {"action": "decide", "approved": m.group(1).lower() == "approve", "positions": nums}
    if _WATCHLIST_SHOW_RE.search(text):
        return {"action": "watchlist"}
    if _DISCOVER_RE.search(text):
        return {"action": "discover"}
    if _QUEUE_RE.search(text):
        return {"action": "queue"}
    if _PREFS_RE.search(text):
        prefs = parse_preferences(text)
        return {"action": "preferences", "prefs": prefs} if prefs else None
    return None


def compile_job_queue(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    tools = {str(t).lower() for t in (host_tools_set or set())}
    if parsed["action"] == "discover" and not DISCOVER_TOOLS <= tools:
        return None
    return {"workflow": "job.queue", "evidence": "captured", "terminal": True, "inputs": dict(parsed),
            "steps": [{"tool": "__job_queue__", "args": dict(parsed)}]}


# ------------------------------------------------------------------------- the delegated step
async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any,
                   apply_one: Any = None) -> Dict[str, Any]:
    """One entry point for every queue action. `apply_one(url, run_id=, ports=)` is job_apply's
    apply_to_job, injected so this module never imports it (the step table wires them)."""
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    action = str(args.get("action") or "queue")
    db = getattr(ports, "db_path", "") or ""
    public: Dict[str, Any] = {"action": action}
    ok, summary = True, ""
    if action == "watch":
        w = add_watch(db, args["ats"], args["board"])
        summary = (f"Watching {w['company']} on {w['ats'].title()}. Say \"find new jobs\" to check it now; "
                   f"adding a company is what allows OpenFist to fetch that one board (its official public API, nothing about you is sent).")
        public.update(w)
    elif action == "watch_unsupported":
        ok, summary = False, ("I can watch Greenhouse, Lever and Ashby boards (their official public job APIs). That link is on "
                              f"{urlparse(str(args.get('url') or '')).hostname or 'another site'}; send the company's careers page on one of those.")
    elif action == "unwatch":
        n = remove_watch(db, str(args.get("board") or ""))
        ok, summary = n > 0, (f"Stopped watching {args.get('board')}." if n else f"I wasn't watching '{args.get('board')}'.")
    elif action == "watchlist":
        items = list_watch(db)
        summary = ("Not watching any companies yet." if not items else
                   "Watching: " + "; ".join(f"{w['company']} ({w['ats']}" + (f", {w['last_count']} postings" if w.get("last_count") is not None else "") + ")" for w in items))
    elif action == "preferences":
        for k, v in (args.get("prefs") or {}).items():
            set_preference(db, k, v)
        p = get_preferences(db)
        summary = "Job preferences saved: " + "; ".join(f"{k}: {v}" for k, v in p.items()) + ". New postings are scored with them."
    elif action == "discover":
        result = await discover(ports)
        ok, summary = bool(result.get("ok")), result["message"]
        public.update({"boards": len(result.get("boards") or []), "new": result.get("new_total", 0)})
    elif action == "queue":
        summary = render_queue(queue(db), len(list_watch(db)))
    elif action == "decide":
        picked = decide(db, list(args.get("positions") or []), bool(args.get("approved")))
        verb = "Approved" if args.get("approved") else "Skipped"
        summary = (f"{verb}: " + "; ".join(f"{c['company']} — {c['title']}" for c in picked) +
                   (". Say \"apply to approved jobs\" when you're ready." if args.get("approved") and picked else "")
                   if picked else "Those numbers don't match anything in the current queue; say \"show my job queue\" to see it.")
        ok = bool(picked)
        public["count"] = len(picked)
    elif action == "apply_approved":
        approved = queue(db, limit=50, status="approved")
        if not approved or apply_one is None:
            ok, summary = False, "No approved jobs waiting. Approve some from \"show my job queue\" first."
        else:
            lines = []
            for c in approved:
                r = await apply_one(c["url"], run_id=str(run_id), ports=ports)
                mark_applied(db, c["url"], "applied" if r.get("status") == "submitted" else ("approved" if r.get("status") in ("aborted",) else r.get("status", "failed")))
                lines.append(f"{c['company']} — {c['title']}: {r.get('message')}")
                if r.get("status") in ("aborted",) and "stopped" in str(r.get("message", "")).lower():
                    break
            summary = "\n".join(lines)
            ok = any("Applied" in ln for ln in lines)
            public["count"] = len(lines)
    return {"key": "job_queue", "ok": ok, "result": public, "public": public, "summary": summary}
