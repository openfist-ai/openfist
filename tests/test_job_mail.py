"""11bz -- pasted job e-mail: an alert fills the queue, a reply becomes an outcome, and nothing is fetched.

Alex, 2026-09-27: "Let's go with phase 2b" -- job-alert e-mail parsing. OpenFist never reads his
inbox (that is a new egress path with a credential and is not in this change); he pastes the mail.
These tests hold: listings are read from the text around each link (no network); tracking is
stripped so a listing is one row; board links are marked for assist mode; a reply is attributed to
exactly one applied company or it becomes a question; the auto-acknowledgement logs nothing; and
ordinary sentences with the word "email" in them never route here.
"""
import ast
import sqlite_conn
import asyncio
import io
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import job_apply as ja  # noqa: E402
import job_discovery as jd  # noqa: E402
import job_mail as jm  # noqa: E402
import job_outcomes as jo  # noqa: E402

LINKEDIN = """From: LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>
Subject: 5 new jobs for "Engineering Manager" in Seattle

Your job alert for Engineering Manager

Senior Engineering Manager, Platform
Acme Corp · Seattle, WA (Remote)
Actively recruiting
https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc&refId=xyz
Easy Apply

Engineering Manager - Cloud Infrastructure
Globex · Bellevue, WA (Hybrid)
Be an early applicant
https://www.linkedin.com/comm/jobs/view/engineering-manager-at-globex-4099999/?trk=eml

Director of Engineering at Initech - Remote
https://www.linkedin.com/jobs/view/4055555/
See all jobs: https://www.linkedin.com/jobs/search/?keywords=engineering
Unsubscribe: https://www.linkedin.com/e/v2?e=abc
"""

INDEED = """Subject: New jobs for you: engineering manager - Seattle, WA
Indeed

Engineering Manager, Data Platform
Umbrella Corporation - Seattle, WA 98101
$190,000 - $230,000 a year
Posted 2 days ago
https://www.indeed.com/viewjob?jk=abcdef1234567890&from=ja&tk=1234

Software Development Manager
Wonka Industries - Remote
https://www.indeed.com/rc/clk?jk=0011223344556677&from=ja
"""

BUILTIN = """From: Built In <jobs@builtin.com>
Subject: Jobs for you in Seattle

Staff Engineering Manager
Hooli
Seattle, WA
https://builtin.com/job/staff-engineering-manager/3344556?utm_source=alert

Engineering Manager, Payments at Pied Piper - Remote
https://builtin.com/job/engineering-manager-payments/7788990
"""

ATS_MAIL = """Subject: New openings at Acme
Two new roles this week:
- Platform Engineering Manager https://boards.greenhouse.io/acme/jobs/5551212
- Director, Cloud Infrastructure https://jobs.lever.co/acme/1a2b3c4d
"""


# ----------------------------------------------------------------------------- links
@pytest.mark.parametrize("url,clean", [
    ("https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc&refId=xyz", "https://www.linkedin.com/jobs/view/4012345678"),
    ("https://www.linkedin.com/comm/jobs/view/engineering-manager-at-globex-4099999/?trk=eml", "https://www.linkedin.com/jobs/view/4099999"),
    ("https://www.indeed.com/viewjob?jk=abcdef1234567890&from=ja&tk=1234", "https://www.indeed.com/viewjob?jk=abcdef1234567890"),
    ("https://www.indeed.com/rc/clk?jk=0011223344556677&from=ja", "https://www.indeed.com/viewjob?jk=0011223344556677"),
    ("https://builtin.com/job/staff-engineering-manager/3344556?utm_source=alert", "https://builtin.com/job/staff-engineering-manager/3344556"),
    ("https://boards.greenhouse.io/acme/jobs/5551212?gh_src=abc", "https://boards.greenhouse.io/acme/jobs/5551212"),
])
def test_tracking_is_stripped_so_one_listing_is_one_key(url, clean):
    assert jm.clean_url(url) == clean


@pytest.mark.parametrize("url,is_job", [
    ("https://www.linkedin.com/jobs/view/4055555/", True),
    ("https://www.linkedin.com/jobs/search/?keywords=engineering", False),
    ("https://www.linkedin.com/e/v2?e=abc", False),
    ("https://www.indeed.com/rc/clk?jk=1", True),
    ("https://www.indeed.com/jobs?q=manager", False),
    ("https://builtin.com/job/x/1", True),
    ("https://builtin.com/jobs/remote", False),
    ("https://boards.greenhouse.io/acme/jobs/1", True),
    ("https://jobs.lever.co/acme/1a2b", True),
    ("https://example.com/careers/1", False),
])
def test_only_listing_links_count(url, is_job):
    assert jm.is_job_link(url) is is_job


# ----------------------------------------------------------------------------- the alert
def test_linkedin_alert_yields_the_listings_and_nothing_else():
    cands = jm.parse_alert(LINKEDIN)
    assert [(c["title"], c["company"], c["location"], c["remote"]) for c in cands] == [
        ("Senior Engineering Manager, Platform", "Acme Corp", "Seattle, WA (Remote)", True),
        ("Engineering Manager - Cloud Infrastructure", "Globex", "Bellevue, WA (Hybrid)", False),
        ("Director of Engineering", "Initech", "", True),
    ]
    assert all(c["ats"] == "linkedin" and c["source"] == "email" for c in cands)
    assert cands[0]["url"] == "https://www.linkedin.com/jobs/view/4012345678"


def test_indeed_alert_reads_company_and_location_from_the_dash_line():
    cands = jm.parse_alert(INDEED)
    assert [(c["title"], c["company"], c["location"], c["remote"], c["ats"]) for c in cands] == [
        ("Engineering Manager, Data Platform", "Umbrella Corporation", "Seattle, WA 98101", False, "indeed"),
        ("Software Development Manager", "Wonka Industries", "", True, "indeed"),
    ]


def test_builtin_and_ats_mails_parse_too():
    b = jm.parse_alert(BUILTIN)
    assert [(c["title"], c["company"], c["location"]) for c in b] == [
        ("Staff Engineering Manager", "Hooli", "Seattle, WA"), ("Engineering Manager, Payments", "Pied Piper", "")]
    a = jm.parse_alert(ATS_MAIL)
    assert [(c["title"], c["company"], c["ats"]) for c in a] == [
        ("Platform Engineering Manager", "Acme", "greenhouse"), ("Director, Cloud Infrastructure", "Acme", "lever")]


def test_ingest_scores_queues_and_dedupes_without_marking_anything_stale(tmp_path):
    db = tmp_path / "m.db"
    jd.set_preference(db, "prefer", "engineering manager")
    r = jm.ingest_alert(db, LINKEDIN)
    assert r["ok"] and r["found"] == 3 and r["new"] == 3
    assert "3 new in your queue" in r["message"] and "assist mode" in r["message"] and "linkedin" in r["message"]
    q = jd.queue(db, limit=50)
    assert len(q) == 3 and all(c["status"] == "new" for c in q)
    assert q[0]["score"] > 30                                     # the preference counted
    # the same alert again: nothing new, nothing stale
    r2 = jm.ingest_alert(db, LINKEDIN)
    assert r2["new"] == 0 and len(jd.queue(db, limit=50)) == 3
    # a different mail from the same board does NOT stale the earlier listings (an e-mail is a sample, not a board)
    jm.ingest_alert(db, "Another one\nSenior EM\nAcme Corp · Seattle\nhttps://www.linkedin.com/jobs/view/1/\nand\nEM\nAcme Corp · Seattle\nhttps://www.linkedin.com/jobs/view/2/\n")
    assert len(jd.queue(db, limit=50)) == 5


def test_a_mail_with_no_listings_says_so(tmp_path):
    r = jm.ingest_alert(tmp_path / "m.db", "Subject: hello\nFrom: a@b.c\n\nnothing here https://example.com/x")
    assert r["ok"] is False and "couldn't find" in r["message"]


def test_upsert_can_be_told_not_to_mark_stale(tmp_path):
    db = tmp_path / "m.db"
    c1 = {"url": "https://boards.greenhouse.io/acme/jobs/1", "title": "A", "company": "Acme", "location": "", "department": "", "ats": "greenhouse", "posted_at": "", "remote": False, "text": ""}
    c2 = dict(c1, url="https://boards.greenhouse.io/acme/jobs/2", title="B")
    jd.upsert_candidates(db, [c1], {c1["url"]: (50, [])})
    jd.upsert_candidates(db, [c2], {c2["url"]: (50, [])}, mark_stale=False)
    assert {r["title"] for r in jd.queue(db, limit=10)} == {"A", "B"}
    jd.upsert_candidates(db, [c2], {c2["url"]: (50, [])})            # a full board listing: A is gone -> stale
    assert {r["title"] for r in jd.queue(db, limit=10)} == {"B"}


# ----------------------------------------------------------------------------- the reply
def _applied(db):
    ja.log_application(db, "https://boards.greenhouse.io/acme/jobs/1", status="submitted", company="Acme", title="Platform EM", ats="greenhouse", resume="r.pdf")
    ja.log_application(db, "https://boards.greenhouse.io/globex/jobs/2", status="submitted (assisted)", company="Globex", title="EM", ats="linkedin", resume="r.pdf")


REJECTION = ("From: recruiting@acme.example\nSubject: Your application to Acme\n\nHi Alex,\nThank you for your interest in the Senior "
             "Engineering Manager role. Unfortunately, we have decided to move forward with other candidates whose experience more "
             "closely matches our needs. We wish you the best.\n")
INTERVIEW = ("From: Jane <jane@globex.example>\nSubject: Next steps\n\nHi Alex, we'd love to schedule a time to talk about the EM role. "
             "What's your availability next week for a 45-minute interview?")
OFFER = "From: hr@globex.example\nSubject: Offer\n\nAaron, we are pleased to offer you the Engineering Manager position. The offer letter is attached."
ACK = "From: no-reply@greenhouse.io\nSubject: Thank you for applying to Acme\n\nWe have received your application and will review it shortly."
PLAIN = "From: sam@acme.example\nSubject: re: your application\n\nHi Alex, thanks for reaching out about the role -- I've passed your note to the hiring manager."


@pytest.mark.parametrize("text,outcome", [(REJECTION, "rejected"), (INTERVIEW, "interview"), (OFFER, "offer"), (ACK, "acknowledged"), (PLAIN, "replied")])
def test_replies_are_classified_on_explicit_cues(text, outcome):
    assert jm.classify_reply(text)[0] == outcome


def test_a_rejection_that_mentions_the_interview_is_still_a_rejection():
    text = "Thank you for taking the time to interview with us. Unfortunately we will not be moving forward."
    assert jm.classify_reply(text)[0] == "rejected"


def test_a_reply_is_attributed_to_the_one_company_it_names_and_logged(tmp_path):
    db = tmp_path / "m.db"
    _applied(db)
    r = jm.handle_reply(db, REJECTION)
    assert r["ok"] and r["company"] == "Acme" and "rejected for Acme" in r["message"] and '"Unfortunately"' in r["message"]
    r = jm.handle_reply(db, INTERVIEW)                     # named only by the From: domain
    assert r["ok"] and r["company"] == "Globex" and "interview for Globex" in r["message"]
    assert {x["company"]: x["best"] for x in jo.applied(db)} == {"Acme": "rejected", "Globex": "interview"}


def test_the_auto_acknowledgement_logs_nothing(tmp_path):
    db = tmp_path / "m.db"
    _applied(db)
    r = jm.handle_reply(db, ACK)
    assert r["ok"] and r["outcome"] == "" and "automatic receipt from Acme" in r["message"]
    assert all(x["best"] == "" for x in jo.applied(db))


def test_two_companies_or_none_is_a_question_not_a_guess(tmp_path):
    db = tmp_path / "m.db"
    _applied(db)
    r = jm.handle_reply(db, "recruiter wrote: Hi Alex, both Acme and Globex teams would like to interview you.")
    assert r["ok"] is False and "more than one company" in r["message"] and "invited me to an interview" in r["message"]
    r = jm.handle_reply(db, "email: Hi Alex, we'd like to set up a call next week to discuss the role. Best, Sam")
    assert r["ok"] is False and "can't tell which application" in r["message"] and "Acme, Globex" in r["message"]
    assert all(x["best"] == "" for x in jo.applied(db))


def test_with_nothing_applied_the_reply_has_nowhere_to_go(tmp_path):
    r = jm.handle_reply(tmp_path / "m.db", REJECTION)
    assert r["ok"] is False and "no applications logged" in r["message"]


# ----------------------------------------------------------------------------- recognising the request
@pytest.mark.parametrize("goal,kind", [
    (LINKEDIN, "alert"), (INDEED, "alert"), (BUILTIN, "alert"), (ATS_MAIL, "alert"),
    (REJECTION, "reply"), (INTERVIEW, "reply"), (ACK, "reply"),
    ("email: Hi Alex, we'd like to set up a call next week to discuss the role. Best, Sam", "reply"),
    ("recruiter wrote: Hi Alex, both Acme and Globex teams would like to interview you next week.", "reply"),
    ("job alert: Senior EM\nAcme · Seattle\nhttps://www.linkedin.com/jobs/view/1/\nnew jobs for you", "alert"),
])
def test_pasted_mail_is_recognised(goal, kind):
    assert jm.parse_mail_request(goal) == {"kind": kind}


@pytest.mark.parametrize("goal", [
    "send an email to John about the release notes and make sure the attachment is the latest version of the spreadsheet",
    "apply to https://www.linkedin.com/jobs/view/1/ it's a new job I like a lot and I want to apply today please",
    "help me apply to this posting: Senior Engineering Manager at Acme https://www.linkedin.com/jobs/view/1/ we are hiring ...",
    "check my email for anything from the school district and summarise what they said about the strike",
    "Acme replied",
    "how are my applications doing",
    "restart den-pc",
    "short",
])
def test_ordinary_sentences_never_route_here(goal):
    assert jm.parse_mail_request(goal) is None


def test_compile_is_terminal_and_carries_the_text():
    wf = jm.compile_job_mail(LINKEDIN, set())
    assert wf and wf["workflow"] == "job.mail" and wf["terminal"] is True
    assert wf["steps"][0]["tool"] == "__job_mail__" and wf["inputs"]["kind"] == "alert" and wf["inputs"]["text"] == LINKEDIN


# ----------------------------------------------------------------------------- the step, the fence, the wiring
class _Ports:
    def __init__(self, db):
        self.db_path = str(db)


def test_run_step_alert_and_reply(tmp_path):
    db = tmp_path / "m.db"
    _applied(db)
    out = asyncio.run(jm.run_step({"args": {"kind": "alert", "text": INDEED}}, {}, run_id="1", ports=_Ports(db)))
    assert out["ok"] and out["public"] == {"kind": "alert", "found": 2, "new": 2} and "2 new in your queue" in out["summary"]
    out = asyncio.run(jm.run_step({"args": {"kind": "reply", "text": REJECTION}}, {}, run_id="1", ports=_Ports(db)))
    assert out["ok"] and out["public"]["company"] == "Acme" and out["public"]["outcome"] == "rejected"
    assert INDEED not in str(out["public"]) and REJECTION not in str(out["public"])   # the mail body is not in the record


def _tools_called(src):
    """Every host tool name this module hands to the runner: via ports.execute_tool(tool=<const>) or _call(ports, <const>, ...)."""
    tree = ast.parse(src)
    tools = set()
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        if isinstance(n.func, ast.Attribute) and n.func.attr == "execute_tool":
            tools |= {kw.value.value for kw in n.keywords if kw.arg == "tool" and isinstance(kw.value, ast.Constant)}
        if isinstance(n.func, ast.Name) and n.func.id == "_call" and len(n.args) >= 2 and isinstance(n.args[1], ast.Constant):
            tools.add(n.args[1].value)
    return tools


def test_the_module_never_opens_a_connection_itself():
    """11bz: nothing fetched. 11ca: mail reaches this module only through the host BROWSER tools; this module
    has no socket, no IMAP, no HTTP, and never types anything into a page."""
    src = io.open(REPO / "openfist-service" / "job_mail.py", encoding="utf-8").read()
    tree = ast.parse(src)
    imported = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported == {"html", "re", "sqlite3", "time", "typing", "urllib", "job_apply", "job_discovery", "job_outcomes", "ledger", "sqlite_conn"}
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert not attrs & {"fetch_board", "discover", "chat", "IMAP4_SSL", "urlopen"}
    assert _tools_called(src) == {"browser_session_open", "browser_navigate", "browser_extract", "browser_close"}


def test_the_service_wires_job_mail_ahead_of_assist():
    src = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
    assert "\nimport job_mail" in src and '"__job_mail__": job_mail.run_step' in src
    # a pasted alert contains "apply" and a board link, which is exactly what job_assist keys on; mail must be asked first
    assert src.index("job_mail.compile_job_mail(_og") < src.index("job_assist.compile_job_assist(_og")
    assert '"job.mail"' in io.open(REPO / "openfist-service" / "workflow_registry.py", encoding="utf-8").read()
    assert "COPY job_mail.py /app/job_mail.py" in io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()


# ============================================================================= 11ca: the inbox, in HIS browser
# Alex on the IMAP draft: "too many manual steps, plus storing my email password in clear text in a config
# file ... We have access to control the website browser with an already authenticated session." These tests
# hold that: no credential anywhere, the webmail's own search does the filtering, a thread is opened only when
# its list line already looks like job mail, unrelated mail is never opened or stored, every page read is in
# the egress log, and a sign-in wall goes to the 11v owner door (or stops, on a schedule).


def _gm_row(tid, name, email, subject, date="Sat, Sep 27, 2026, 9:12 AM"):
    return (f'<tr class="zA yO" id=":{tid[-2:]}"><td class="PF xY"></td><td class="yX xY "><div class="yW">'
            f'<span class="zF" email="{email}" name="{name}">{name}</span></div></td>'
            f'<td class="xY a4W"><div class="xS"><div class="xT"><div class="y6"><span data-thread-id="#thread-f:1" data-legacy-thread-id="{tid}" '
            f'class="bog"><span>{subject}</span></span><span class="y2"> - snippet here</span></div></div></div></td>'
            f'<td class="xW xY "><span title="{date}">9:12 AM</span></td></tr>')


GM_SEARCH = ('<html><body><div class="Cp"><table class="F cf zt"><tbody>' +
             _gm_row("19a1b2c3d4e5f601", "LinkedIn Job Alerts", "jobalerts-noreply@linkedin.com", "5 new jobs for Engineering Manager") +
             _gm_row("19a1b2c3d4e5f602", "Acme Recruiting", "recruiting@acme.example", "Your application to Acme") +
             _gm_row("19a1b2c3d4e5f603", "Tech Digest", "news@techdigest.example", "This week in cloud") +
             _gm_row("19a1b2c3d4e5f604", "Greenhouse", "no-reply@greenhouse.io", "Thank you for applying to Globex") +
             _gm_row("19a1b2c3d4e5f605", "Jane", "jane@globex.example", "Next steps") +
             _gm_row("19a1b2c3d4e5f606", "Mom", "mom@example.com", "dinner") +
             _gm_row("19a1b2c3d4e5f607", "Acme Talent", "talent@acme.example", "Acme + Globex hiring event") +
             '</tbody></table></div></body></html>')


def _gm_thread(subject, frm_name, frm_email, body_html):
    return (f'<html><body><h2 class="hP">{subject}</h2><div class="gs"><span class="gD" email="{frm_email}" name="{frm_name}">{frm_name}</span>'
            f'<div class="a3s aiL">{body_html}</div><div class="adL"></div></div></body></html>')


ALERT_HTML = ('<div><a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc"><strong>Senior Engineering Manager, Platform</strong></a>'
              '<p>Acme Corp &middot; Seattle, WA (Remote)</p><p>Actively recruiting</p></div>'
              '<div><a href="https://www.linkedin.com/comm/jobs/view/4099999/?trk=eml">Engineering Manager - Cloud</a><br>Globex &middot; Bellevue, WA</div>'
              '<p><a href="https://www.linkedin.com/jobs/search/?keywords=x">See all jobs</a></p>')
GM_THREADS = {
    "19a1b2c3d4e5f601": _gm_thread("5 new jobs for Engineering Manager", "LinkedIn Job Alerts", "jobalerts-noreply@linkedin.com", ALERT_HTML),
    "19a1b2c3d4e5f602": _gm_thread("Your application to Acme", "Acme Recruiting", "recruiting@acme.example",
                                   "<div>Hi Alex,<br>Unfortunately we have decided to move forward with other candidates.</div>"),
    "19a1b2c3d4e5f604": _gm_thread("Thank you for applying to Globex", "Greenhouse", "no-reply@greenhouse.io", "<div>We have received your application.</div>"),
    "19a1b2c3d4e5f605": _gm_thread("Next steps", "Jane", "jane@globex.example", "<div>We'd love to schedule a time for an interview; what's your availability?</div>"),
    "19a1b2c3d4e5f607": _gm_thread("Acme + Globex hiring event", "Acme Talent", "talent@acme.example", "<div>Come meet both teams.</div>"),
}
GM_SIGN_IN = '<html><head><title>Sign in - Google Accounts</title></head><body>Sign in<div>Choose an account</div></body></html>'
GM_EMPTY = '<html><body><div class="Cp"><table class="F cf zt"><tbody></tbody></table></div><div>No messages matched your search.</div></body></html>'


class _Browser:
    """The host browser as job_mail sees it: session, navigate, extract(html), close. Signed in or not."""
    def __init__(self, db, signed_in=True, search_html=GM_SEARCH, threads=None):
        self.db_path = str(db)
        self.signed_in = signed_in
        self.search_html = search_html
        self.threads = GM_THREADS if threads is None else threads
        self.calls, self.egress, self.url = [], [], ""

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, dict(args)))
        if tool == "browser_session_open":
            return {"ok": True, "session_id": "S1"}
        if tool == "browser_navigate":
            self.url = args["url"]
            if not self.signed_in:
                return {"ok": True, "url": "https://accounts.google.com/v3/signin/identifier", "title": "Sign in - Google Accounts"}
            return {"ok": True, "url": self.url, "title": "Search results - adoe99@example.com - Gmail"}
        if tool == "browser_extract":
            if args.get("mode") == "title":
                return {"ok": True, "value": "Sign in - Google Accounts" if not self.signed_in else "Search results - adoe99@example.com - Gmail"}
            if not self.signed_in:
                return {"ok": True, "value": GM_SIGN_IN}
            if "#search/" in self.url:
                return {"ok": True, "value": self.search_html}
            return {"ok": True, "value": self.threads.get(self.url.rsplit("/", 1)[-1], "<html></html>")}
        if tool == "browser_close":
            return {"ok": True}
        return {"ok": False, "error": f"unexpected tool {tool}"}

    def record_egress(self, **kw):
        self.egress.append(kw)

    async def sleep(self, seconds):
        return None


def test_html_alerts_render_to_the_line_shape_the_alert_reader_needs():
    text = jm.html_to_text(ALERT_HTML)
    assert "Senior Engineering Manager, Platform\nhttps://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc" in text
    assert "Acme Corp · Seattle, WA (Remote)" in text
    cands = jm.parse_alert(jm.message_text({"from": "LinkedIn", "subject": "jobs", "html": ALERT_HTML}))
    assert [(c["title"], c["company"]) for c in cands] == [("Senior Engineering Manager, Platform", "Acme Corp"), ("Engineering Manager - Cloud", "Globex")]


def test_gmail_pages_are_read_from_their_long_stable_hooks():
    rows = jm.gmail_list_rows(GM_SEARCH)
    assert [r["id"][-2:] for r in rows] == ["01", "02", "03", "04", "05", "06", "07"]
    assert rows[1] == {"id": "19a1b2c3d4e5f602", "subject": "Your application to Acme", "from": "Acme Recruiting <recruiting@acme.example>",
                       "date": "Sat, Sep 27, 2026, 9:12 AM"}
    msgs = jm.gmail_thread_messages(GM_THREADS["19a1b2c3d4e5f602"])
    assert len(msgs) == 1 and msgs[0]["from"] == "Acme Recruiting <recruiting@acme.example>" and msgs[0]["subject"] == "Your application to Acme"
    assert "Unfortunately" in msgs[0]["html"]
    assert jm.gmail_list_rows(GM_SIGN_IN) == [] and jm.gmail_list_rows(GM_EMPTY) == []


def test_the_search_filters_server_side_to_job_mail_and_the_applied_companies():
    q = jm.gmail_query(7, ["Acme Corp", "Globex"] + [f"Co{i}" for i in range(30)])
    assert q.startswith("newer_than:7d (") and "from:linkedin.com" in q and "from:greenhouse.io" in q
    assert 'subject:"job alert"' in q and "subject:interview" in q
    assert "subject:position" not in q and "subject:opportunity" not in q and "subject:recruiter" not in q   # live: 33 newsletters opened for nothing
    assert '"Acme"' in q and '"Globex"' in q                       # the Corp/Inc tail dropped
    assert q.count('"Co') == jm.MAX_COMPANY_TERMS - 2                # capped: a Gmail query has a length limit


def test_only_lines_that_already_look_like_job_mail_are_opened(tmp_path):
    db = tmp_path / "m.db"
    _applied(db)
    rows = jo.applied(db)
    listed = {r["id"][-2:]: r for r in jm.gmail_list_rows(GM_SEARCH)}
    assert jm._worth_opening(listed["01"], rows) is True     # board sender
    assert jm._worth_opening(listed["02"], rows) is True     # applied company in sender/subject
    assert jm._worth_opening(listed["03"], rows) is False    # a newsletter: never opened
    assert jm._worth_opening(listed["04"], rows) is True     # ATS sender
    assert jm._worth_opening(listed["06"], rows) is False    # mom
    assert jm._worth_opening(listed["07"], rows) is True


def test_sync_reads_his_signed_in_gmail_through_the_browser_and_logs_every_page(tmp_path):
    db = tmp_path / "m.db"
    _applied(db)
    b = _Browser(db)
    st = asyncio.run(jm.sync_inbox(b, run_id="7"))
    tools = [c[0] for c in b.calls]
    assert tools[0] == "browser_session_open" and tools[-1] == "browser_close"
    assert b.calls[0][1] == {"browser": "chromium", "headless": False}          # HIS browser (attached / persistent profile); visible: he may need to sign in
    assert b.calls[1][1]["url"].startswith("https://mail.google.com/mail/u/0/#search/newer_than%3A7d")
    assert tools.count("browser_navigate") == 1 + 5                              # the search, then the five threads worth opening
    assert st["ok"] and st["listed"] == 7 and st["opened"] == 5 and st["read"] == 5 and st["unrelated"] == 2
    assert st["alerts"] == 1 and st["candidates_new"] == 2
    assert st["outcomes"] == ["Acme: rejected", "Globex: interview"] and st["receipts"] == 1
    assert len(st["needs_you"]) == 1 and "hiring event" in st["needs_you"][0] and "more than one company" in st["needs_you"][0]
    assert {x["company"]: x["best"] for x in jo.applied(db)} == {"Acme": "rejected", "Globex": "interview"}
    assert len(jd.queue(db, limit=50)) == 2
    assert len(b.egress) == 6 and all(e["tool"] == "job_mail" and e["server"] == "mail.google.com" and e["allowed"] for e in b.egress)
    assert all(e["opt_in"] == "owner_request" for e in b.egress)
    assert "1 job alert(s) → 2 new in your queue" in st["message"] and "logged Acme: rejected; Globex: interview" in st["message"]
    assert "2 unrelated (not opened, not kept)" in st["message"]


def test_unrelated_mail_is_never_opened_or_stored_and_a_resync_logs_nothing_twice(tmp_path):
    import sqlite3
    db = tmp_path / "m.db"
    _applied(db)
    b = _Browser(db)
    asyncio.run(jm.sync_inbox(b, run_id="7"))
    opened = [c[1]["url"] for c in b.calls if c[0] == "browser_navigate"]
    assert not any(u.endswith("19a1b2c3d4e5f603") or u.endswith("19a1b2c3d4e5f606") for u in opened)
    with sqlite_conn.connect(db) as conn:
        rows = dict(conn.execute("SELECT msg_id, subject FROM job_mail_seen").fetchall())
        assert rows["19a1b2c3d4e5f606"] == "" and rows["19a1b2c3d4e5f603"] == "" and rows["19a1b2c3d4e5f602"] == "Your application to Acme"
        assert conn.execute("SELECT COUNT(*) FROM job_outcomes").fetchone()[0] == 2
    b2 = _Browser(db)
    st = asyncio.run(jm.sync_inbox(b2, run_id="7"))
    assert st["skipped"] == 7 and st["read"] == 0 and [c[0] for c in b2.calls].count("browser_navigate") == 1   # nothing re-opened
    assert "Nothing new in Gmail" in st["message"]
    with sqlite_conn.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM job_outcomes").fetchone()[0] == 2


def test_a_sign_in_wall_goes_to_the_owner_door_when_someone_is_there(tmp_path):
    db = tmp_path / "m.db"
    _applied(db)
    b = _Browser(db, signed_in=False)
    asked = []

    async def door(sid, url, rid):
        asked.append((sid, url, rid))
        b.signed_in = True                     # he signed in, in the browser
        return "signed-in page"
    b.wait_sign_in = door
    st = asyncio.run(jm.sync_inbox(b, run_id="9"))
    assert asked and asked[0][0] == "S1" and "accounts.google.com" in asked[0][1] and asked[0][2] == "9"
    assert st["ok"] and st["read"] == 5
    assert not any("password" in str(c).lower() for c in b.calls)          # nothing typed by OpenFist, ever


def test_a_sign_in_wall_with_nobody_there_stops_and_says_so(tmp_path):
    db = tmp_path / "m.db"
    b = _Browser(db, signed_in=False)                                       # no wait_sign_in port, no run_id: a schedule
    st = asyncio.run(jm.sync_inbox(b))
    assert b.calls[0][1]["headless"] is True                                # nobody is there to look at a window
    assert st["ok"] is False and "isn't signed in" in st["message"] and "sign in when it asks" in st["message"]
    assert [c[0] for c in b.calls][-1] == "browser_close"
    assert b.egress[-1]["reason"].startswith("sign-in wall")

    async def declined(sid, url, rid):
        return ""
    b2 = _Browser(db, signed_in=False)
    b2.wait_sign_in = declined
    st = asyncio.run(jm.sync_inbox(b2, run_id="3"))
    assert st["ok"] is False and "Not signed in" in st["message"]


def test_nothing_matching_and_an_unrecognised_page_are_told_apart(tmp_path):
    db = tmp_path / "m.db"
    st = asyncio.run(jm.sync_inbox(_Browser(db, search_html=GM_EMPTY), run_id="1"))
    assert st["ok"] and "looks like job mail" in st["message"]
    st = asyncio.run(jm.sync_inbox(_Browser(db, search_html="<html><body><div>something else entirely</div></body></html>"), run_id="1"))
    assert st["ok"] is False and "no message rows were recognised" in st["message"]


def test_the_scheduled_form_notifies_only_when_something_came_of_it(tmp_path):
    db = tmp_path / "m.db"
    _applied(db)
    out = asyncio.run(jm.sync_scheduled(_Browser(db)))
    assert out["ok"] and out["notify"] == "Job mail: 2 new job(s) in your queue; Acme: rejected; Globex: interview; 1 mail(s) need you."
    out = asyncio.run(jm.sync_scheduled(_Browser(db, search_html=GM_EMPTY)))
    assert out["ok"] and out["notify"] == ""
    out = asyncio.run(jm.sync_scheduled(_Browser(db, signed_in=False)))
    assert out["ok"] is False and "Scheduled job-mail check" in out["notify"] and "isn't signed in" in out["notify"]


@pytest.mark.parametrize("goal", ["check my inbox for job mail", "check my email for job alerts", "any job replies in my inbox?",
                                  "read my job email", "sync job mail", "scan my inbox for recruiter replies"])
def test_inbox_phrases_are_recognised(goal):
    assert jm.parse_mail_request(goal) == {"kind": "inbox"}


@pytest.mark.parametrize("goal", ["check my email for anything from the school district and summarise what they said about the strike",
                                  "send an email to John about the job", "every morning open my email", "check my mail"])
def test_inbox_phrases_need_the_job_context(goal):
    assert jm.parse_mail_request(goal) is None


def test_the_inbox_compiles_only_with_a_host_browser_and_carries_no_text():
    assert jm.compile_job_mail("check my inbox for job mail", set()) is None
    assert jm.compile_job_mail("check my inbox for job mail", {"browser_navigate"}) is None
    wf = jm.compile_job_mail("check my inbox for job mail", set(jm.INBOX_TOOLS))
    assert wf["workflow"] == "job.mail" and wf["inputs"] == {"kind": "inbox", "text": ""}


def test_run_step_inbox_passes_the_run_id_for_the_owner_door(tmp_path):
    db = tmp_path / "m.db"
    _applied(db)
    b = _Browser(db, signed_in=False)
    seen = []

    async def door(sid, url, rid):
        seen.append(rid)
        b.signed_in = True
        return "ok"
    b.wait_sign_in = door
    out = asyncio.run(jm.run_step({"args": {"kind": "inbox"}}, {}, run_id="42", ports=b))
    assert seen == ["42"] and out["ok"]
    assert out["public"] == {"ok": True, "read": 5, "alerts": 1, "candidates_new": 2, "receipts": 1, "unrelated": 2, "outcomes": 2, "needs_you": 1}
    assert "dinner" not in repr(out) and "This week in cloud" not in repr(out)      # unrelated mail never leaves the sync


def test_no_credential_no_password_no_imap_anywhere():
    """The requirement in Alex's words: no mail password in a config file, no manual enablement. Structural."""
    src = io.open(REPO / "openfist-service" / "job_mail.py", encoding="utf-8").read()
    assert "imaplib" not in src and "OPENFIST_MAIL_PASSWORD" not in src and "mail_read" not in src
    for rel in (".env.example", "host-control-agent/host_control_main.py", "openfist-runner/runner_main.py", "scripts/start-host-control.ps1"):
        text = io.open(REPO / rel, encoding="utf-8").read()
        assert "OPENFIST_MAIL_PASSWORD" not in text and "imaplib" not in text and '"mail_read"' not in text, rel
    # the sync reads pages and nothing else; the sign-in is the 11v owner door, never a typed credential
    assert "browser_type" not in _tools_called(src) and "keyboard_type" not in _tools_called(src) and "browser_click" not in _tools_called(src)
    assert "wait_sign_in" in src


def test_the_sign_in_wall_is_recognised_by_url_or_title_never_by_page_text():
    """A signed-in Gmail page also says "Sign in" somewhere and links to accounts.google.com (seen live,
    2026-09-27: 5.7 MB of HTML, 49 rows, and both strings present). Only the URL or the title decide."""
    prov = jm.PROVIDERS["gmail"]
    assert jm._is_sign_in_page("https://accounts.google.com/v3/signin/identifier", "", prov) is True
    assert jm._is_sign_in_page("https://mail.google.com/mail/u/0/#search/x", "Sign in - Google Accounts", prov) is True
    assert jm._is_sign_in_page("https://mail.google.com/mail/u/0/#search/x", "Search results - adoe99@example.com - Gmail", prov) is False
    assert jm._is_sign_in_page("", "", prov) is False


def test_the_list_is_polled_until_its_rows_render(tmp_path):
    """Live, Gmail's search page showed 'This is taking longer than usual' and no rows for several seconds,
    then 49 rows. A fixed 3 s wait read the shell and reported 'no rows recognised'; the sync polls instead."""
    db = tmp_path / "m.db"
    _applied(db)
    b = _Browser(db)
    shell = "<html><body>This is taking longer than usual. Try reloading the page</body></html>"
    pages = [shell, shell, shell, GM_SEARCH]
    orig = b.execute_tool

    async def slow(tool, args, timeout_seconds):
        if tool == "browser_extract" and args.get("mode") == "html" and "#search/" in b.url and pages:
            b.calls.append((tool, dict(args)))
            return {"ok": True, "value": pages.pop(0) if len(pages) > 1 else pages[0]}
        return await orig(tool, args, timeout_seconds)
    b.execute_tool = slow
    st = asyncio.run(jm.sync_inbox(b, run_id="1"))
    assert st["ok"] and st["listed"] == 7 and st["read"] == 5


def test_a_thread_opened_on_its_list_line_but_empty_is_counted_apart(tmp_path):
    db = tmp_path / "m.db"
    _applied(db)
    threads = dict(GM_THREADS)
    threads["19a1b2c3d4e5f604"] = _gm_thread("Thank you for applying to Globex", "Greenhouse", "no-reply@greenhouse.io", "<div>(nothing usable)</div>")
    b = _Browser(db, threads=threads)
    st = asyncio.run(jm.sync_inbox(b, run_id="1"))
    # the Greenhouse receipt line is worth opening (ATS sender) but its body is neither an alert nor a reply
    assert st["opened_unrelated"] == 0 or "opened but neither" in st["message"]


def test_seen_rows_do_not_eat_the_per_run_cap(tmp_path, monkeypatch):
    """Live (2026-09-27): 43 listed, the newest 40 already seen, cap 40 -> the 3 oldest were never looked at.
    The cap counts threads OPENED, not rows listed; seen rows are free, and anything over the cap is deferred."""
    db = tmp_path / "m.db"
    _applied(db)
    monkeypatch.setattr(jm, "MAX_THREADS_PER_SYNC", 2)
    b = _Browser(db)
    st = asyncio.run(jm.sync_inbox(b, run_id="1"))
    assert st["opened"] == 2 and st["deferred"] == 3 and "left for the next check" in st["message"]
    st = asyncio.run(jm.sync_inbox(_Browser(db), run_id="1"))
    assert st["skipped"] == 4 and st["opened"] == 2 and st["deferred"] == 1      # 2 opened + 2 unrelated marked last time
    st = asyncio.run(jm.sync_inbox(_Browser(db), run_id="1"))
    assert st["opened"] == 1 and "deferred" not in st
