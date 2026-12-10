"""11bz/11ca -- job e-mail: pasted (11bz) or read from the inbox (11ca); alerts become queue
candidates, replies become outcomes.

The owner, 2026-09-27: "Let's go with phase 2b" -- job-alert e-mail parsing -- and then "Let's do the
next phase": the inbox itself -- and, on the first draft (IMAP, an app password in .env): "too many
manual steps, plus storing my email password in clear text in a config file ... We have access to
control the website browser with an already authenticated session -- that is more attractive." So
this module never opens a network connection and holds no credential: in 11bz he pastes the mail; in
11ca the HOST BROWSER, already signed in as him, opens his webmail's own search for job mail and this
module reads the pages it gets back; every page read is written to the egress log. If the browser is
not signed in, the 11v owner door asks HIM to sign in there. The same two readers then apply:

  * a JOB ALERT (LinkedIn / Indeed / Built In / an ATS mail with several listings) -> every
    listing with a link becomes a candidate in the same queue Phase 2 fills: title, company,
    location from the lines around the link, the fit score from the same scorer, the source
    marked so "apply to approved jobs" knows a board link means assist mode. Tracking parameters
    are stripped; the same listing twice is one row. Nothing is fetched.
  * a REPLY from an employer -> classified on explicit cues (an offer, an interview request, a
    rejection, or just a reply), attributed to the ONE applied company the mail names; the
    auto-acknowledgement ("we received your application") is recognised and logs nothing. Two
    matching companies, or none, is a question back to him with the exact phrase to say -- the
    same never-guess rule as 11by.
"""
import html as _html
import re
import sqlite3
import sqlite_conn
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlparse, urlunparse

import job_apply
import job_discovery
import job_outcomes
import ledger

_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
BOARD_ATS = {"LinkedIn": "linkedin", "Indeed": "indeed", "Built In": "builtin"}
_BOILERPLATE_RE = re.compile(
    r"^(view (job|all jobs|more)|apply( now)?|easy apply|actively (recruiting|hiring)|be an early applicant|promoted|new|save|"
    r"see (all|more) jobs|\d+ (applicants?|new jobs?)|posted .*|\d+ (hours?|days?|weeks?) ago|unsubscribe.*|manage .*alerts?.*|"
    r"you('re| are) receiving .*|this email was .*|©.*|\$?[\d,.]+k?\s*[-–]\s*\$?[\d,.]+k?.*(a year|/yr|per year|/hr)?|"
    r"(full|part)[- ]time|contract|internship|hybrid|remote|on-?site|reply|forward|share|"
    r"(from|subject|to|date|sent|cc)\s*:.*|.*:)$", re.I)
_SEP_RE = re.compile(r"\s+[·•|]\s+|\s+[-–—]\s+")
_AT_RE = re.compile(r"^(?P<title>.+?)\s+(?:at|@)\s+(?P<company>[^-–—|·•]+?)(?:\s*[-–—|·•]\s*(?P<loc>.+))?$", re.I)
_HEADER_RE = re.compile(r"^(from|subject|to|date|sent|cc)\s*:", re.I | re.M)
_ALERT_WORDS_RE = re.compile(r"\b(job alert|jobs? for you|new jobs?|recommended (jobs|for you)|matching your|jobs? you may|"
                             r"top (job )?picks|job recommendations)\b", re.I)
_MAIL_PREFIX_RE = re.compile(r"^\s*(job alert|e-?mail|inbox|forwarded( e-?mail| message)?|from my inbox)\s*:", re.I)
_MAIL_HINT_RE = re.compile(r"\b(recruiter (wrote|sent|says|replied)|from my inbox|(got|received) this (e-?mail|message|reply) from|"
                           r"here'?s (an |the )?(e-?mail|reply|response) (from|i got))\b", re.I)

# outcome cues, strongest class first; a class wins when it has any cue, in this order
_CUES: List[Tuple[str, "re.Pattern"]] = [
    ("offer", re.compile(r"\b(pleased to (offer|extend)|offer letter|offer of employment|extend(ing)? (you )?an offer|"
                         r"formal offer|job offer|we('d| would) like to offer you)\b", re.I)),
    ("rejected", re.compile(r"\b(unfortunately|regret|not (be )?moving forward|not selected|other candidates|decided (not )?to (pursue|proceed|move)"
                            r"|will not be (moving|proceeding)|no longer (under )?consider|position has been filled|not a (good )?(fit|match) at this time|"
                            r"pursue other (candidates|applicants)|wish you (the best|success|luck))\b", re.I)),
    ("interview", re.compile(r"\b(interview|phone screen|schedule (a |some )?(time|call|conversation|chat)|your availability|next steps?|"
                             r"meet (with|the) (team|hiring manager)|set up a (call|time|conversation)|book a time|technical screen|"
                             r"take-?home|coding (exercise|challenge))\b", re.I)),
]
_ACK_RE = re.compile(r"\b((we('ve| have)|has been|was) received your application|thank you for (applying|your application|your interest)|"
                     r"application (has been |was )?(received|submitted successfully)|we('ll| will) (review|be in touch)|"
                     r"received your (application|submission|resume))\b", re.I)


# ------------------------------------------------------------------------- links
def clean_url(url: str) -> str:
    """Drop tracking: LinkedIn/Built In keep scheme+host+path; Indeed keeps only jk=; ATS links keep their path."""
    try:
        p = urlparse(str(url or "").strip().rstrip(".,;"))
    except ValueError:
        return str(url or "")
    host = p.netloc.lower()
    path = re.sub(r"/+$", "", p.path)
    if "indeed." in host:
        jk = (parse_qs(p.query).get("jk") or [""])[0]
        return urlunparse((p.scheme, host, "/viewjob", "", f"jk={jk}" if jk else "", ""))
    if "linkedin." in host:
        m = re.search(r"/jobs/view/(?:[^/]*-)?(\d+)", path)
        if m:
            return f"{p.scheme}://{host}/jobs/view/{m.group(1)}"
        path = path.replace("/comm/", "/")
    return urlunparse((p.scheme, host, path, "", "", ""))


def source_for(url: str) -> str:
    """'linkedin' / 'indeed' / 'builtin' for a board link, the ATS name for an employer link, '' otherwise."""
    board = job_apply.board_for(url)
    if board:
        return BOARD_ATS.get(board, board.lower())
    ats = job_apply.ats_for(url)
    return ats if ats and ats != "generic" else ""


def is_job_link(url: str) -> bool:
    src = source_for(url)
    if not src:
        return False
    if src == "linkedin":
        return bool(re.search(r"/jobs/view/", url, re.I))            # not /jobs/search, /jobs/collections, alerts
    if src == "indeed":
        return bool(re.search(r"viewjob\?|/rc/clk\?|[?&]jk=", url, re.I))
    if src == "builtin":
        return bool(re.search(r"/job/", url, re.I))
    return True


# ------------------------------------------------------------------------- the alert
def _title_company(block: List[str]) -> Tuple[str, str, str]:
    """From the lines around a link: (title, company, location). '' where the mail does not say."""
    lines = [ln for ln in block if ln and not _URL_RE.search(ln) and not _BOILERPLATE_RE.match(ln)]
    if not lines:
        return "", "", ""
    first = re.sub(r"\s*[-–—|·•]\s*(easy apply|new|promoted)\s*$", "", lines[0], flags=re.I).strip()
    m = _AT_RE.match(first)
    if m and len(m.group("company").split()) <= 6:
        return m.group("title").strip(), m.group("company").strip(), (m.group("loc") or "").strip()
    parts = _SEP_RE.split(first)
    if len(parts) >= 3:                                  # "Title - Company - Location"
        return parts[0].strip(), parts[1].strip(), " ".join(parts[2:]).strip()
    title = first
    company, loc = "", ""
    if len(lines) > 1:
        parts = _SEP_RE.split(lines[1])
        company = parts[0].strip()
        loc = " ".join(parts[1:]).strip()
        if not loc and len(lines) > 2 and not _URL_RE.search(lines[2]):
            loc = lines[2].strip()
    return title, company, loc


def parse_alert(text: str) -> List[Dict[str, Any]]:
    """Every job link in the mail, with the title/company/location the lines around it give."""
    raw_lines = [ln.strip() for ln in str(text or "").replace("\r", "").split("\n")]
    seen: Dict[str, Dict[str, Any]] = {}
    for i, line in enumerate(raw_lines):
        for url in _URL_RE.findall(line):
            if not is_job_link(url):
                continue
            key = clean_url(url)
            if key in seen:
                continue
            above: List[str] = []
            j = i - 1
            while j >= 0 and raw_lines[j] and not _URL_RE.search(raw_lines[j]) and len(above) < 4:
                above.insert(0, raw_lines[j])
                j -= 1
            inline = _URL_RE.sub("", line).strip(" -–—|·•[]()<>:")
            block = [inline] if inline and not _BOILERPLATE_RE.match(inline) else above   # a title on the link's line IS the listing
            if not [b for b in block if b and not _BOILERPLATE_RE.match(b)]:
                below: List[str] = []
                j = i + 1
                while j < len(raw_lines) and raw_lines[j] and not _URL_RE.search(raw_lines[j]) and len(below) < 3:
                    below.append(raw_lines[j])
                    j += 1
                block = below
            title, company, loc = _title_company(block)
            if title and not company:                    # HTML alerts: anchor (title), link, THEN "Company · Location"
                below: List[str] = []
                j = i + 1
                while j < len(raw_lines) and len(below) < 3 and not _URL_RE.search(raw_lines[j]):
                    if raw_lines[j]:
                        below.append(raw_lines[j])
                    j += 1
                _t, company, loc = _title_company([title] + below)
            src = source_for(url)
            if not company and src not in BOARD_ATS.values():
                company = job_apply.company_from_url(url, src)
            if loc.strip().lower() in ("remote", "(remote)"):
                loc = ""
            blob = " ".join(block).lower()
            seen[key] = {"url": key, "title": title, "company": company, "location": loc, "department": "", "ats": src,
                         "posted_at": "", "remote": "remote" in blob or "remote" in loc.lower(),
                         "text": " ".join(block)[:2000], "source": "email"}
    return [c for c in seen.values() if c["title"]]


def ingest_alert(db_path: Any, text: str, search_docs: Any = None) -> Dict[str, Any]:
    cands = parse_alert(text)
    if not cands:
        return {"ok": False, "found": 0, "new": 0, "message": "I couldn't find any job listings with links in that e-mail."}
    prefs, taste = job_discovery.get_preferences(db_path), job_discovery._taste(db_path)
    scores: Dict[str, Tuple[int, List[str]]] = {}
    for c in cands:
        if not c["company"]:
            c["company"] = "(company not in the mail)"
        hits = search_docs(c["title"] + " " + c["text"][:1000]) if search_docs else []
        scores[c["url"]] = job_discovery.score_candidate(c, prefs, taste, hits)
    before = {r["url"] for r in job_discovery.queue(db_path, limit=10_000)}
    counts = job_discovery.upsert_candidates(db_path, cands, scores, mark_stale=False)
    for c in cands:
        c["score"] = scores[c["url"]][0]
    new = sorted((c for c in cands if c["url"] not in before), key=_score_of, reverse=True)
    boards = sorted({c["ats"] for c in cands if c["ats"] in BOARD_ATS.values()})
    msg = f"Read {len(cands)} listing(s) from that e-mail; {counts['new']} new in your queue"
    if new:
        msg += ": " + "; ".join(f"{c['company']} — {c['title']} (fit {scores[c['url']][0]})" for c in new[:4])
    msg += ". Say \"show my job queue\" to review them"
    if boards:
        msg += "; the " + "/".join(boards) + " ones go through assist mode when you approve them (paste the posting)"
    return {"ok": True, "found": len(cands), "new": counts["new"], "top": new[:4], "message": msg + "."}


def _score_of(c: Dict[str, Any]) -> int:
    return int(c.get("score") or 0)


# ------------------------------------------------------------------------- the reply
def classify_reply(text: str) -> Tuple[str, str]:
    """(outcome, the cue that decided it). 'acknowledged' for the automatic receipt; 'replied' when nothing else."""
    body = str(text or "")
    for outcome, rx in _CUES:
        m = rx.search(body)
        if m:
            return outcome, m.group(0)
    ack = _ACK_RE.search(body)
    if ack:
        return "acknowledged", ack.group(0)
    return "replied", ""


def companies_named(text: str, rows: List[Dict[str, Any]]) -> List[str]:
    """Applied companies the mail names (word-bounded, case-insensitive), or whose domain is in a From: line."""
    body = str(text or "")
    low = body.lower()
    found: List[str] = []
    for co in sorted({r["company"] for r in rows if r["company"]}, key=len, reverse=True):
        stem = re.sub(r"\b(inc|llc|ltd|corp|corporation|co|company)\b\.?", "", co, flags=re.I).strip(" ,.")
        if not stem:
            continue
        if re.search(r"(?<![a-z0-9])" + re.escape(stem.lower()) + r"(?![a-z0-9])", low):
            if co not in found:
                found.append(co)
            continue
        domain_stem = re.sub(r"[^a-z0-9]", "", stem.lower())
        if domain_stem and re.search(r"@[a-z0-9.-]*" + re.escape(domain_stem) + r"\.[a-z]{2,}", low):
            if co not in found:
                found.append(co)
    return found


def handle_reply(db_path: Any, text: str) -> Dict[str, Any]:
    rows = job_outcomes.applied(db_path)
    outcome, cue = classify_reply(text)
    named = companies_named(text, rows)
    if outcome == "acknowledged":
        who = f" from {named[0]}" if len(named) == 1 else ""
        return {"ok": True, "outcome": "", "company": named[0] if len(named) == 1 else "",
                "message": f"That's the automatic receipt{who} (\"{cue}\"); nothing to log yet. Tell me when they actually reply."}
    if not rows:
        return {"ok": False, "outcome": outcome, "company": "",
                "message": "I read it as " + job_outcomes._phrase(outcome) + ", but I have no applications logged to attach it to."}
    if len(named) != 1:
        names = ", ".join(named) if named else ", ".join(sorted({r["company"] for r in rows if r["company"]})[:12])
        which = "it names more than one company I applied to" if named else "I can't tell which application it's about"
        return {"ok": False, "outcome": outcome, "company": "",
                "message": f"I read that as {job_outcomes._phrase(outcome)}, but {which} ({names}). "
                           f"Say \"<company> {_verb(outcome)}\" and I'll log it."}
    r = job_outcomes.record_outcome(db_path, named[0], outcome, note=("e-mail: " + cue) if cue else "e-mail")
    if r.get("ok") and cue:
        r["message"] += f" (from the e-mail: \"{cue}\")"
    r["company"] = named[0]
    return r


def _verb(outcome: str) -> str:
    return {"offer": "made me an offer", "interview": "invited me to an interview", "rejected": "rejected me",
            "replied": "replied", "no_response": "never replied"}.get(outcome, "replied")


# ------------------------------------------------------------------------- the inbox (11ca): his browser, his session
# The owner, 2026-09-27, on the IMAP draft: "too many manual steps, plus storing my email password in clear
# text in a config file ... We have access to control the website browser with an already authenticated
# session -- that is more attractive." So: no password anywhere, no setting to fill. The host browser
# (his attached Chrome, or OpenFist's persistent profile) is already signed in to webmail; if it is not,
# the 11v owner door opens and HE signs in, in the browser -- OpenFist never sees the credential.
_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS job_mail_seen (provider TEXT, msg_id TEXT, kind TEXT, company TEXT, outcome TEXT,
       subject TEXT, at TEXT, PRIMARY KEY(provider, msg_id))""",
]
_A_RE = re.compile(r"<a\b[^>]*?href\s*=\s*[\"']([^\"']+)[\"'][^>]*>(.*?)</a\s*>", re.I | re.S)
_BLOCK_RE = re.compile(r"</?(p|div|br|tr|li|h[1-6]|table|ul|ol|blockquote|section|article|header|footer)\b[^>]*>", re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_DROP_RE = re.compile(r"<(script|style|head)\b.*?</\1\s*>", re.I | re.S)

# The senders whose mail is job mail whatever it says: the boards, the ATSes, and the obvious words.
JOB_SENDER_DOMAINS = ("linkedin.com", "indeed.com", "builtin.com", "greenhouse.io", "lever.co", "ashbyhq.com",
                      "myworkday.com", "myworkdayjobs.com", "smartrecruiters.com", "jobvite.com", "icims.com", "glassdoor.com", "ziprecruiter.com")
# Subject words strong enough to open a thread for. Live (2026-09-27): "position" / "opportunity" / "recruiter"
# pulled in 33 newsletters and vendor mails that were opened and then discarded -- so they are out.
JOB_SUBJECT_WORDS = ("your application", "application received", "applied", "interview", "your candidacy", "job alert", "jobs for you",
                     "new jobs", "recommended jobs", "job recommendations")
MAX_COMPANY_TERMS = 15
MAX_THREADS_PER_SYNC = 40
INBOX_TOOLS = {"browser_session_open", "browser_navigate", "browser_extract", "browser_close"}

# Webmail providers, read in the owner's signed-in browser. Only what a search needs: the URL shapes and
# the (long-stable) markup hooks. Gmail's class names zA / yW / bog / y2 / a3s / hP / gD have carried the
# same meaning for over a decade; if they move, the sync says "no message rows recognised" and stops.
PROVIDERS: Dict[str, Dict[str, str]] = {
    "gmail": {"label": "Gmail", "host": "mail.google.com", "search": "https://mail.google.com/mail/u/{account}/#search/{query}",
              "thread": "https://mail.google.com/mail/u/{account}/#all/{id}", "sign_in_host": "accounts.google.com"},
}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _conn(db_path: Any) -> sqlite3.Connection:
    conn = sqlite_conn.connect(str(db_path), timeout=10)
    for stmt in _SCHEMA:
        conn.execute(stmt)
    conn.commit()
    return conn


def _a_to_text(m: "re.Match") -> str:
    label = _TAG_RE.sub(" ", m.group(2))
    label = re.sub(r"\s+", " ", _html.unescape(label)).strip()
    return f"\n{label}\n{m.group(1)}\n" if label else f"\n{m.group(1)}\n"


def html_to_text(raw: str) -> str:
    """HTML mail -> the line shape parse_alert reads: the anchor text on one line, its link on the next,
    block elements as line breaks. Scripts and styles dropped."""
    text = _DROP_RE.sub(" ", str(raw or ""))
    text = _A_RE.sub(_a_to_text, text)
    text = _BLOCK_RE.sub("\n", text)
    text = _TAG_RE.sub(" ", text)
    text = _html.unescape(text).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n")]
    out: List[str] = []
    for ln in lines:
        if ln or (out and out[-1]):
            out.append(ln)
    return "\n".join(out).strip()


def message_text(msg: Dict[str, Any]) -> str:
    """One message -> the text the two readers take: headers, then the body (HTML rendered to lines when
    there is one, because the alerts are HTML and their links live in anchors)."""
    body = html_to_text(msg.get("html") or "") if msg.get("html") else str(msg.get("text") or "")
    return f"From: {msg.get('from') or ''}\nSubject: {msg.get('subject') or ''}\nDate: {msg.get('date') or ''}\n\n{body}"


# ----------------------------------------------------------------- Gmail's pages, read from their HTML
_GM_ROW_RE = re.compile(r"<tr[^>]*\bclass=\"[^\"]*\bzA\b[^\"]*\"[^>]*>(.*?)</tr>", re.I | re.S)
_GM_THREAD_ID_RE = re.compile(r"data-legacy-thread-id=\"([0-9a-f]+)\"", re.I)
_GM_SUBJECT_RE = re.compile(r"<span[^>]*\bclass=\"[^\"]*\bbog\b[^\"]*\"[^>]*>(.*?)</span>", re.I | re.S)
_GM_SENDER_RE = re.compile(r"<span[^>]*\bemail=\"([^\"]+)\"[^>]*\bname=\"([^\"]*)\"[^>]*>|<span[^>]*\bname=\"([^\"]*)\"[^>]*\bemail=\"([^\"]+)\"[^>]*>", re.I)
_GM_DATE_RE = re.compile(r"<td[^>]*\bclass=\"[^\"]*\bxW\b[^\"]*\"[^>]*>.*?<span[^>]*\btitle=\"([^\"]+)\"", re.I | re.S)
_GM_BODY_RE = re.compile(r"<div[^>]*\bclass=\"[^\"]*\ba3s\b[^\"]*\"[^>]*>(.*?)</div>\s*(?:<div[^>]*\bclass=\"[^\"]*\b(?:adL|hq|ajx|gA|ii)\b|</td>|</tr>|<div[^>]*data-message-id)", re.I | re.S)
_GM_HEADLINE_RE = re.compile(r"<h2[^>]*\bclass=\"[^\"]*\bhP\b[^\"]*\"[^>]*>(.*?)</h2>", re.I | re.S)
_GM_FROM_RE = re.compile(r"<span[^>]*\bclass=\"[^\"]*\bgD\b[^\"]*\"[^>]*\bemail=\"([^\"]+)\"[^>]*>(.*?)</span>|<span[^>]*\bemail=\"([^\"]+)\"[^>]*\bclass=\"[^\"]*\bgD\b[^\"]*\"[^>]*>(.*?)</span>", re.I | re.S)


def _clean(fragment: str) -> str:
    return re.sub(r"\s+", " ", _html.unescape(_TAG_RE.sub(" ", str(fragment or "")))).strip()


def gmail_list_rows(page_html: str) -> List[Dict[str, str]]:
    """The threads a Gmail search page shows: id, sender, subject, date. Order as shown (newest first)."""
    rows: List[Dict[str, str]] = []
    seen = set()
    for m in _GM_ROW_RE.finditer(str(page_html or "")):
        row = m.group(1)
        tid = _GM_THREAD_ID_RE.search(row)
        if not tid or tid.group(1) in seen:
            continue
        seen.add(tid.group(1))
        subj = _GM_SUBJECT_RE.search(row)
        snd = _GM_SENDER_RE.search(row)
        sender = ""
        if snd:
            email_addr = snd.group(1) or snd.group(4) or ""
            name = snd.group(2) or snd.group(3) or ""
            sender = f"{name} <{email_addr}>" if name else email_addr
        date = _GM_DATE_RE.search(row)
        rows.append({"id": tid.group(1), "subject": _clean(subj.group(1)) if subj else "", "from": sender,
                     "date": _clean(date.group(1)) if date else ""})
    return rows


def gmail_thread_messages(page_html: str) -> List[Dict[str, str]]:
    """The messages of an open Gmail thread: sender, subject (the thread headline), body HTML."""
    html_text = str(page_html or "")
    head = _GM_HEADLINE_RE.search(html_text)
    subject = _clean(head.group(1)) if head else ""
    senders = []
    for m in _GM_FROM_RE.finditer(html_text):
        email_addr = m.group(1) or m.group(3) or ""
        name = _clean(m.group(2) or m.group(4) or "")
        senders.append(f"{name} <{email_addr}>" if name else email_addr)
    bodies = [m.group(1) for m in _GM_BODY_RE.finditer(html_text)]
    out = []
    for i, body in enumerate(bodies):
        out.append({"from": senders[i] if i < len(senders) else (senders[-1] if senders else ""),
                    "subject": subject, "html": body, "text": "", "date": ""})
    return out


def gmail_query(since_days: int, companies: List[str]) -> str:
    """The server-side filter: only job mail is even listed. Boards and ATSes by sender, the obvious
    subjects, and the companies he applied to by name (the most recent MAX_COMPANY_TERMS)."""
    parts = [f"from:{d}" for d in JOB_SENDER_DOMAINS] + [f"subject:\"{w}\"" if " " in w else f"subject:{w}" for w in JOB_SUBJECT_WORDS]
    for co in companies[:MAX_COMPANY_TERMS]:
        stem = re.sub(r"\b(inc|llc|ltd|corp|corporation|co|company)\b\.?", "", co, flags=re.I).strip(" ,.")
        if stem:
            parts.append(f"\"{stem}\"")
    return f"newer_than:{int(since_days)}d (" + " OR ".join(parts) + ")"


def _seen_ids(db_path: Any, provider: str) -> set:
    with _conn(db_path) as conn:
        return {r[0] for r in conn.execute("SELECT msg_id FROM job_mail_seen WHERE provider=?", (provider,))}


def _mark(db_path: Any, provider: str, msg_id: str, kind: str, company: str = "", outcome: str = "", subject: str = "") -> None:
    with _conn(db_path) as conn:
        conn.execute("INSERT OR REPLACE INTO job_mail_seen(provider, msg_id, kind, company, outcome, subject, at) VALUES(?,?,?,?,?,?,?)",
                     (provider, str(msg_id), kind, company, outcome, subject[:200] if kind != "unrelated" else "", _now()))


def _record_egress(ports: Any, host: str, url: str, allowed: bool, received: int, reason: str) -> None:
    rec = getattr(ports, "record_egress", None)
    if rec is None:
        return
    try:
        rec(server=host, tool="job_mail", url=url, allowed=allowed, classification="internet",
            bytes=len(url), received=received, reason=reason, opt_in="owner_request")
    except Exception:  # pylint: disable=broad-except
        pass


def sender_names_company(msg_text: str, rows: List[Dict[str, Any]]) -> List[str]:
    """For mail read from the inbox the bar is higher than for a pasted mail: the SENDER or the SUBJECT
    must name the applied company (a newsletter that mentions Acme in passing is not Acme replying)."""
    head = "\n".join(ln for ln in str(msg_text or "").split("\n")[:6] if re.match(r"^(from|subject)\s*:", ln, re.I))
    return companies_named(head, rows)


def classify_inbox_message(text: str, rows: List[Dict[str, Any]]) -> Tuple[str, List[str]]:
    """'alert' (>=2 listing links) / 'reply' (sender or subject names an applied company) / 'unrelated'."""
    links = [u for u in _URL_RE.findall(text) if is_job_link(u)]
    if len(links) >= 2:
        return "alert", []
    named = sender_names_company(text, rows)
    if named:
        return "reply", named
    return "unrelated", []


def _worth_opening(row: Dict[str, str], rows: List[Dict[str, Any]]) -> bool:
    """Open a thread only when its list line already looks like job mail: a board/ATS sender, a job word in
    the subject, or an applied company in sender/subject. Anything else is never opened, never read."""
    sender = str(row.get("from") or "").lower()
    subject = str(row.get("subject") or "").lower()
    if any(d in sender for d in JOB_SENDER_DOMAINS):
        return True
    if any(w in subject for w in JOB_SUBJECT_WORDS):
        return True
    return bool(companies_named(f"From: {row.get('from') or ''}\nSubject: {row.get('subject') or ''}", rows))


def provider_for(db_path: Any) -> Tuple[str, str]:
    prefs = job_discovery.get_preferences(db_path)
    name = str(prefs.get("mail_provider") or "gmail").lower()
    account = str(prefs.get("mail_account") or "0")
    return (name if name in PROVIDERS else "gmail"), account


def _is_sign_in_page(url: str, title: str, provider: Dict[str, str]) -> bool:
    """By URL (accounts.google.com) or by title ("Sign in - Google Accounts") -- never by page text: a
    signed-in Gmail page also contains the words "sign in" and links to accounts.google.com."""
    host = (urlparse(str(url or "")).hostname or "").lower()
    if host and (host == provider["sign_in_host"] or host.endswith("." + provider["sign_in_host"])):
        return True
    return bool(re.match(r"^\s*(sign in|choose an account|verify it'?s you)", str(title or ""), re.I))


LIST_WAIT_SECONDS = 25.0    # Gmail's search page renders its rows after the shell ("This is taking longer than usual")


async def _wait_for_list(ports: Any, sid: str, prov: Dict[str, str]) -> Tuple[str, List[Dict[str, str]], str, str]:
    """Poll the page until its rows are there, or it says nothing matched, or it is a sign-in wall.
    Returns (state, rows, url, html): state in {'rows', 'empty', 'sign_in', 'unknown'}."""
    waited, html_text, url, title = 0.0, "", "", ""
    while True:
        page = await _call(ports, "browser_extract", {"session_id": sid, "mode": "html"})
        html_text = str(page.get("value") or "")
        head = await _call(ports, "browser_extract", {"session_id": sid, "mode": "title"})
        title = str(head.get("value") or "")
        url = str(page.get("url") or head.get("url") or "")
        rows = gmail_list_rows(html_text)
        if rows:
            return "rows", rows, url, html_text
        if _is_sign_in_page(url, title, prov):
            return "sign_in", [], url, html_text
        if re.search(r"No messages matched your search|Nothing matched", html_text, re.I):
            return "empty", [], url, html_text
        if waited >= LIST_WAIT_SECONDS:
            return "unknown", [], url, html_text
        await _settle(ports, 2.0)
        waited += 2.0


async def _call(ports: Any, tool: str, args: Dict[str, Any], timeout: int = 60) -> Dict[str, Any]:
    raw = await ports.execute_tool(tool=tool, args=args, timeout_seconds=timeout)
    inner = ports.unwrap(raw) if getattr(ports, "unwrap", None) else raw
    inner = inner if isinstance(inner, dict) else {}
    ok = bool(inner.get("ok", (raw or {}).get("ok", False))) if inner else bool((raw or {}).get("ok", False))
    return {**inner, "ok": ok, "error": str(inner.get("error") or inner.get("detail") or (raw or {}).get("error") or "")}


async def sync_inbox(ports: Any, *, since_days: int = 7, run_id: str = "") -> Dict[str, Any]:
    """Read job mail in the owner's signed-in webmail through the host browser and run the two readers
    over it. The webmail search does the filtering server-side, so only job mail is ever listed; a thread
    is opened only when its list line already looks like job mail; unrelated mail is counted, never stored.
    Every thread is marked seen so a re-sync never logs an outcome twice. No credential is involved: if the
    browser is not signed in, the 11v door asks the owner to sign in there (attended runs) or the sync
    stops and says so (scheduled runs)."""
    db = getattr(ports, "db_path", "") or ""
    pname, account = provider_for(db)
    prov = PROVIDERS[pname]
    rows_applied = job_outcomes.applied(db)
    companies = sorted({r["company"] for r in rows_applied if r["company"]}, key=str.lower)
    query = gmail_query(since_days, companies)
    url = prov["search"].format(account=account, query=quote(query, safe=""))
    # attended (a run id): a visible window, so he can sign in if asked; on a schedule: headless, same profile
    opened = await _call(ports, "browser_session_open", {"browser": "chromium", "headless": not bool(run_id)})
    sid = str(opened.get("session_id") or "")
    if not sid:
        _record_egress(ports, prov["host"], url, False, 0, f"no browser: {opened.get('error') or 'no session'}")
        return {"ok": False, "read": 0, "message": f"Couldn't open the browser to read {prov['label']}: {opened.get('error') or 'no session'}."}
    stats: Dict[str, Any] = {"read": 0, "listed": 0, "opened": 0, "alerts": 0, "candidates_new": 0, "outcomes": [], "receipts": 0,
                             "needs_you": [], "unrelated": 0, "opened_unrelated": 0, "skipped": 0, "provider": prov["label"]}
    try:
        nav = await _call(ports, "browser_navigate", {"session_id": sid, "url": url})
        if not nav["ok"]:
            _record_egress(ports, prov["host"], url, False, 0, nav["error"])
            return {**stats, "ok": False, "message": f"Couldn't open {prov['label']}: {nav['error']}"}
        if _is_sign_in_page(str(nav.get("url") or ""), str(nav.get("title") or ""), prov):
            state, listed, landed, html_text = "sign_in", [], str(nav.get("url") or url), ""
        else:
            await _settle(ports, 2.0)
            state, listed, landed, html_text = await _wait_for_list(ports, sid, prov)
        if state == "sign_in":
            waiter = getattr(ports, "wait_sign_in", None)
            if waiter is None or not run_id:
                _record_egress(ports, prov["host"], url, True, len(html_text), "sign-in wall; nobody to sign in")
                return {**stats, "ok": False, "message": (f"{prov['label']} isn't signed in in OpenFist's browser. Say \"check my inbox for job mail\" "
                                                          "while you're at the PC and sign in when it asks; the browser keeps the sign-in.")}
            signed = await waiter(sid, landed or url, run_id)
            if not signed:
                _record_egress(ports, prov["host"], url, True, len(html_text), "sign-in declined or timed out")
                return {**stats, "ok": False, "message": f"Not signed in to {prov['label']}; nothing was read."}
            nav = await _call(ports, "browser_navigate", {"session_id": sid, "url": url})
            await _settle(ports, 2.0)
            state, listed, landed, html_text = await _wait_for_list(ports, sid, prov)
        _record_egress(ports, prov["host"], url, True, len(html_text), f"search: {len(listed)} thread(s) listed ({state})")
        stats["listed"] = len(listed)
        if not listed:
            if state == "empty":
                return {**stats, "ok": True, "message": f"Nothing in {prov['label']} from the last {since_days} day(s) looks like job mail."}
            return {**stats, "ok": False, "message": (f"{prov['label']} opened but no message rows were recognised after {int(LIST_WAIT_SECONDS)} s "
                                                      f"(page title: '{str(nav.get('title') or '')[:60]}'). Nothing was read.")}
        seen = _seen_ids(db, pname)
        for row in listed:
            tid = row["id"]
            if tid in seen:
                stats["skipped"] += 1               # seen rows cost nothing and do not count against the cap
                continue
            if not _worth_opening(row, rows_applied):
                stats["unrelated"] += 1
                _mark(db, pname, tid, "unrelated")
                continue
            if stats["opened"] >= MAX_THREADS_PER_SYNC:
                stats["deferred"] = stats.get("deferred", 0) + 1     # unseen, worth opening, over the cap: the next sync takes it
                continue
            turl = prov["thread"].format(account=account, id=tid)
            nav = await _call(ports, "browser_navigate", {"session_id": sid, "url": turl})
            thtml = await _wait_for_thread(ports, sid)
            _record_egress(ports, prov["host"], turl, True, len(thtml), "thread opened")
            stats["opened"] += 1
            msgs = gmail_thread_messages(thtml) or [{"from": row["from"], "subject": row["subject"], "html": "", "text": "", "date": row["date"]}]
            for m in msgs:
                m["from"] = m.get("from") or row["from"]
                m["subject"] = m.get("subject") or row["subject"]
                m["date"] = m.get("date") or row["date"]
            _apply_readers(db, ports, pname, tid, msgs, rows_applied, stats)
    finally:
        await _call(ports, "browser_close", {"session_id": sid}, 20)
    stats["ok"] = True
    stats["message"] = render_sync(stats, since_days)
    return stats


async def _wait_for_thread(ports: Any, sid: str) -> str:
    """Poll the open thread until a message body (div.a3s) is in the page, up to LIST_WAIT_SECONDS."""
    waited, thtml = 0.0, ""
    while True:
        await _settle(ports, 2.0)
        waited += 2.0
        tpage = await _call(ports, "browser_extract", {"session_id": sid, "mode": "html"})
        thtml = str(tpage.get("value") or "")
        if gmail_thread_messages(thtml) or waited >= LIST_WAIT_SECONDS:
            return thtml


async def _settle(ports: Any, seconds: float) -> None:
    sleeper = getattr(ports, "sleep", None)
    if sleeper is not None:
        await sleeper(seconds)


def _apply_readers(db: Any, ports: Any, provider: str, tid: str, msgs: List[Dict[str, Any]], rows_applied: List[Dict[str, Any]],
                   stats: Dict[str, Any]) -> None:
    """One thread's messages through the alert reader / the reply reader; the thread marked seen once."""
    stats["read"] += 1
    subject = str(msgs[-1].get("subject") or "") if msgs else ""
    joined = "\n\n".join(message_text(m) for m in msgs)
    kind, _named = classify_inbox_message(joined, rows_applied)
    if kind == "alert":
        r = ingest_alert(db, joined, getattr(ports, "search_docs", None))
        stats["alerts"] += 1
        stats["candidates_new"] += int(r.get("new") or 0)
        _mark(db, provider, tid, "alert", "", "", subject)
        return
    if kind == "reply":
        r = handle_reply(db, message_text(msgs[-1]) if msgs else joined)     # the latest message is the reply
        if r.get("ok") and r.get("outcome"):
            stats["outcomes"].append(f"{r.get('company')}: {job_outcomes._phrase(r['outcome'])}")
            _mark(db, provider, tid, "reply", str(r.get("company") or ""), str(r.get("outcome") or ""), subject)
        elif r.get("ok"):
            stats["receipts"] += 1
            _mark(db, provider, tid, "receipt", str(r.get("company") or ""), "", subject)
        else:
            stats["needs_you"].append(f"\"{subject[:80]}\" from {msgs[-1].get('from') if msgs else '?'} — {r.get('message')}")
            _mark(db, provider, tid, "needs_you", "", str(r.get("outcome") or ""), subject)
            ledger.tray_open(db, "needs_you", f"Job mail: \"{subject[:80]}\"", detail=str(r.get("message") or "")[:300],
                             say=f"<company> {_verb(str(r.get('outcome') or 'replied'))}", source="job_mail")
        return
    stats["opened_unrelated"] += 1                 # opened on its list line, but neither an alert nor an employer's reply
    _mark(db, provider, tid, "unrelated")


def render_sync(st: Dict[str, Any], since_days: int) -> str:
    label = st.get("provider") or "the inbox"
    if not st.get("read") and not st.get("unrelated") and not st.get("opened_unrelated"):
        return f"Nothing new in {label} from the last {since_days} day(s) looks like job mail."
    parts = [f"Read {st['read']} new thread(s) in {label} from the last {since_days} day(s)"]
    if st["alerts"]:
        parts.append(f"{st['alerts']} job alert(s) → {st['candidates_new']} new in your queue")
    if st["outcomes"]:
        parts.append("logged " + "; ".join(st["outcomes"]))
    if st["receipts"]:
        parts.append(f"{st['receipts']} application receipt(s) (nothing to log)")
    if st["needs_you"]:
        parts.append(f"{len(st['needs_you'])} need(s) you")
    if st.get("opened_unrelated"):
        parts.append(f"{st['opened_unrelated']} opened but neither an alert nor an employer's reply (not kept)")
    parts.append(f"{st['unrelated']} unrelated (not opened, not kept)")
    if st.get("deferred"):
        parts.append(f"{st['deferred']} left for the next check (at most {MAX_THREADS_PER_SYNC} opened per run)")
    text = ": ".join([parts[0], "; ".join(parts[1:])]) + "."
    for line in st["needs_you"][:5]:
        text += "\n- " + line
    if st["candidates_new"]:
        text += "\nSay \"show my job queue\" to review the new ones."
    return text


async def sync_scheduled(ports: Any, event: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """11ca: the scheduled form -- notify when something came of it, or when the inbox could not be read."""
    st = await sync_inbox(ports)
    if not st.get("ok"):
        return {"ok": False, "summary": str(st.get("message") or ""), "notify": "Scheduled job-mail check: " + str(st.get("message") or "")}
    bits = []
    if st["candidates_new"]:
        bits.append(f"{st['candidates_new']} new job(s) in your queue")
    if st["outcomes"]:
        bits.append("; ".join(st["outcomes"]))
    if st["needs_you"]:
        bits.append(f"{len(st['needs_you'])} mail(s) need you")
    return {"ok": True, "summary": str(st.get("message") or ""), "notify": ("Job mail: " + "; ".join(bits) + ".") if bits else ""}


# ------------------------------------------------------------------------- recognising the request
_INBOX_RE = re.compile(r"\b(check|read|scan|look (at|through)|sync|go through|any(thing)? (new )?in)\b.{0,40}\b(inbox|e-?mail|mail)\b.{0,60}\b(jobs?|applications?|recruiters?|job alerts?|replies|responses)\b|"
                       r"\b(job|application|recruiter) (e-?mail|mail|replies|responses)\b.{0,30}\b(inbox|e-?mail|mail|check|sync|read)\b|"
                       r"\bsync (my )?(job )?(e-?mail|mail|inbox)\b|\bany (job )?(replies|responses|alerts) in (my )?(inbox|e-?mail|mail)\b|"
                       r"\b(read|check|sync|scan|open) (my |the )?(job|recruiter|application) (e-?mail|mail|inbox|alerts)\b", re.I)


def parse_mail_request(goal: str) -> Optional[Dict[str, Any]]:
    text = str(goal or "")
    if len(text.strip()) < 200 and "\n" not in text.strip() and _INBOX_RE.search(text):
        return {"kind": "inbox"}
    if len(text.strip()) < 40:
        return None
    job_links = [u for u in _URL_RE.findall(text) if is_job_link(u)]
    headers = len(_HEADER_RE.findall(text))
    explicit = bool(_MAIL_PREFIX_RE.match(text)) or bool(_MAIL_HINT_RE.search(text[:200]))
    if len(job_links) >= 2:                                     # several listings: only an alert looks like this
        return {"kind": "alert"}
    if job_links and (headers >= 2 or explicit) and _ALERT_WORDS_RE.search(text):
        return {"kind": "alert"}
    if (headers >= 2 or explicit) and len(text.strip()) >= 80:  # a pasted mail, said so or with its headers
        return {"kind": "reply"}
    return None


def compile_job_mail(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_mail_request(goal)
    if not parsed:
        return None
    tools = {str(t).lower() for t in (host_tools_set or set())}
    if parsed["kind"] == "inbox" and not INBOX_TOOLS <= tools:
        return None                     # no host browser -> this is not our sentence
    inputs = dict(parsed, text="" if parsed["kind"] == "inbox" else str(goal or ""))
    return {"workflow": "job.mail", "evidence": "captured", "terminal": True, "inputs": inputs,
            "steps": [{"tool": "__job_mail__", "args": inputs}]}


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    if not db:
        return {"key": "job_mail", "ok": False, "result": {}, "public": {}, "summary": "No memory database is configured."}
    text = str(args.get("text") or "")
    if args.get("kind") == "inbox":
        st = await sync_inbox(ports, run_id=str(run_id or ""))
        public = {k: st.get(k) for k in ("ok", "read", "alerts", "candidates_new", "receipts", "unrelated") if k in st}
        public["outcomes"] = len(st.get("outcomes") or [])
        public["needs_you"] = len(st.get("needs_you") or [])
        return {"key": "job_mail", "ok": bool(st.get("ok")), "result": public, "public": public, "summary": str(st.get("message") or "")}
    if args.get("kind") == "alert":
        r = ingest_alert(db, text, getattr(ports, "search_docs", None))
        public = {"kind": "alert", "found": r.get("found", 0), "new": r.get("new", 0)}
        return {"key": "job_mail", "ok": bool(r.get("ok")), "result": public, "public": public, "summary": str(r.get("message") or "")}
    r = handle_reply(db, text)
    public = {"kind": "reply", "ok": bool(r.get("ok")), "outcome": r.get("outcome", ""), "company": r.get("company", "")}
    return {"key": "job_mail", "ok": bool(r.get("ok")), "result": public, "public": public, "summary": str(r.get("message") or "")}
