"""11bw -- Phase 2 of the job work: find, score, learn, queue.

What these hold:
  * the fetch reaches ONLY the three official job-board API hosts, fail-closed, through the host
    browser (no new network call site in the service), and every fetch lands in the egress log;
  * the three API shapes normalise to one posting shape;
  * scoring is deterministic, explained, and moves with the owner's stated preferences AND with
    what he approved/skipped before (the learned taste);
  * the queue is a phone-sized numbered list; approve/skip by number teaches; a re-check marks
    vanished postings stale rather than deleting them; "apply to approved" hands each to job_apply
    (which still confirms before Submit) and records the outcome;
  * an essay question gets a draft grounded in his documents, prefilled for editing, never stored
    as a reusable answer.
"""
import asyncio
import json
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import job_discovery as jd  # noqa: E402
import job_apply as ja  # noqa: E402

GH = {"jobs": [
    {"id": 1, "title": "Senior Engineering Manager, Platform", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/1",
     "location": {"name": "Seattle, WA (Remote OK)"}, "updated_at": "2026-09-26T10:00:00-04:00",
     "departments": [{"name": "Engineering"}], "content": "<p>Lead a team building Kubernetes platforms on cloud.</p>"},
    {"id": 2, "title": "Contract Recruiter", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/2",
     "location": {"name": "Austin, TX"}, "updated_at": "2026-06-01T10:00:00-04:00", "departments": [{"name": "People"}],
     "content": "<p>Source candidates.</p>"},
]}
LEVER = [{"id": "x", "text": "Director of Engineering", "hostedUrl": "https://jobs.lever.co/globex/x",
          "categories": {"location": "Remote - US", "team": "Infrastructure"}, "createdAt": 1758844800000,
          "descriptionPlain": "Own cloud infrastructure; Terraform, Kubernetes, FedRAMP."}]
ASHBY = {"jobs": [{"id": "y", "title": "Staff Engineer", "jobUrl": "https://jobs.ashbyhq.com/initech/y", "location": "New York",
                   "department": "Core", "publishedAt": "2026-09-25T00:00:00.000Z", "isRemote": True,
                   "descriptionPlain": "Go and Python services."}]}


def pre(obj):
    return "<html><body><pre>" + json.dumps(obj).replace("<", "&lt;") + "</pre></body></html>"


# --------------------------------------------------------------------------- the hosts, the shapes
def test_only_the_three_official_api_hosts_are_ever_fetched():
    assert jd.host_is_allowed(jd.api_url("greenhouse", "acme"))
    assert jd.host_is_allowed(jd.api_url("lever", "globex")) and jd.host_is_allowed(jd.api_url("ashby", "initech"))
    for bad in ("https://boards-api.greenhouse.io.evil.com/x", "https://www.linkedin.com/jobs", "https://greenhouse.io/x", ""):
        assert not jd.host_is_allowed(bad)
    assert jd.api_url("workday", "acme") == ""


@pytest.mark.parametrize("url,ats,board", [
    ("https://job-boards.greenhouse.io/acme", "greenhouse", "acme"),
    ("https://boards.greenhouse.io/acme/jobs/123", "greenhouse", "acme"),
    ("https://boards-api.greenhouse.io/v1/boards/acme/jobs", "greenhouse", "acme"),
    ("https://jobs.lever.co/globex/1b2c/apply", "lever", "globex"),
    ("https://jobs.ashbyhq.com/Initech", "ashby", "Initech"),
])
def test_a_board_or_listing_link_names_its_board(url, ats, board):
    assert jd.parse_board_url(url) == {"ats": ats, "board": board}


def test_a_non_ats_link_is_not_a_board():
    assert jd.parse_board_url("https://www.linkedin.com/company/acme/jobs") is None
    assert jd.parse_board_url("https://careers.acme.com") is None


def test_json_is_read_out_of_the_browser_page():
    assert jd.json_from_page_html(pre(GH)) == GH
    assert jd.json_from_page_html("<html><body>Not Found</body></html>") is None


def test_the_three_shapes_normalise_to_one():
    gh = jd.normalize_postings("greenhouse", "Acme", GH)
    lv = jd.normalize_postings("lever", "Globex", LEVER)
    ab = jd.normalize_postings("ashby", "Initech", ASHBY)
    assert [c["title"] for c in gh] == ["Senior Engineering Manager, Platform", "Contract Recruiter"]
    assert gh[0]["remote"] is True and "Kubernetes" in gh[0]["text"] and "<p>" not in gh[0]["text"]
    assert lv[0]["department"] == "Infrastructure" and lv[0]["remote"] is True and lv[0]["posted_at"].startswith("2025-09-26")
    assert ab[0]["remote"] is True and ab[0]["url"] == "https://jobs.ashbyhq.com/initech/y"
    for c in gh + lv + ab:
        assert set(c) >= {"url", "title", "location", "department", "posted_at", "remote", "text", "company", "ats"}


# --------------------------------------------------------------------------- scoring that moves
RESUME_HITS = [{"filename": "Alex Doe SDM Resume.pdf", "source_path": "C:/r/Alex Doe SDM Resume.pdf", "covered": 6},
               {"filename": "job description.md", "source_path": "C:/r/jd.md", "covered": 50}]


def test_score_is_explained_and_prefers_what_he_said():
    em = jd.normalize_postings("greenhouse", "Acme", GH)[0]
    recruiter = jd.normalize_postings("greenhouse", "Acme", GH)[1]
    prefs = {"prefer": "engineering manager, director", "avoid": "contract, recruiter", "remote": "yes", "locations": "Seattle"}
    s1, r1 = jd.score_candidate(em, prefs, {}, RESUME_HITS)
    s2, r2 = jd.score_candidate(recruiter, prefs, {}, [])
    assert s1 > 80 and s2 < 20
    assert any("resume covers 6" in r for r in r1) and any("'engineering manager'" in r for r in r1)
    assert any("remote" in r for r in r1) and any("Seattle".lower() in r.lower() for r in r1)
    assert any("avoid" in r for r in r2)
    # only resume-named files count as coverage; a job description in the index does not
    assert not any("covers 50" in r for r in r1)


def test_the_learned_taste_moves_the_score(tmp_path):
    db = tmp_path / "m.db"
    em = jd.normalize_postings("greenhouse", "Acme", GH)[0]
    base, _ = jd.score_candidate(em, {}, jd._taste(db), [])
    for _ in range(3):
        jd.learn(db, em, approved=True)
    up, reasons = jd.score_candidate(em, {}, jd._taste(db), [])
    assert up > base and any("approved before" in r for r in reasons)
    for _ in range(6):
        jd.learn(db, em, approved=False)
    down, reasons = jd.score_candidate(em, {}, jd._taste(db), [])
    assert down < base and any("skipped before" in r for r in reasons)


# --------------------------------------------------------------------------- the whole loop, faked
class FakeBrowser:
    def __init__(self, boards):
        self.boards, self.calls, self.url = boards, [], ""

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, dict(args)))
        if tool == "browser_session_open":
            return {"ok": True, "session_id": "S1"}
        if tool == "browser_navigate":
            self.url = args["url"]
            return {"ok": True}
        if tool == "browser_extract":
            for key, payload in self.boards.items():
                if key in self.url:
                    return {"ok": True, "value": pre(payload)}
            return {"ok": True, "value": "<html><body>Not Found</body></html>"}
        return {"ok": True}


def ports_for(browser, db, egress, hits=None, chat=None):
    async def _sleep(_s):
        return None
    return types.SimpleNamespace(
        execute_tool=browser.execute_tool, unwrap=None, open_pending=lambda *a, **k: None, state=lambda r: "continue",
        clear_pending=lambda r: None, stopped=lambda r: False, sleep=_sleep, now=lambda: 0.0, timeout_seconds=5,
        tool_timeout_seconds=30, db_path=str(db), search_docs=lambda text: hits or [], record_egress=egress.append_kw, chat=chat)


class Egress:
    def __init__(self):
        self.rows = []

    def append_kw(self, **fields):
        self.rows.append(fields)


def run(coro):
    return asyncio.run(coro)


def test_discover_fetches_each_watched_board_scores_queues_and_logs_egress(tmp_path):
    db = tmp_path / "m.db"
    jd.add_watch(db, "greenhouse", "acme", "Acme")
    jd.add_watch(db, "lever", "globex", "Globex")
    jd.set_preference(db, "prefer", "engineering manager, director")
    browser, egress = FakeBrowser({"boards/acme": GH, "postings/globex": LEVER}), Egress()
    result = run(jd.discover(ports_for(browser, db, egress, hits=RESUME_HITS)))
    assert result["ok"] and result["new_total"] == 3
    assert "Acme: 2 posting(s), 2 new" in result["message"] and "Globex: 1 posting(s), 1 new" in result["message"]
    # every fetch went to an official host and was logged, with what was received
    fetched = [a["url"] for t, a in browser.calls if t == "browser_navigate"]
    assert all(jd.host_is_allowed(u) for u in fetched) and len(fetched) == 2
    assert len(egress.rows) == 2 and all(r["allowed"] and r["tool"] == "job_discovery" and r["received"] > 0 for r in egress.rows)
    assert browser.calls[-1][0] == "browser_close"
    q = jd.queue(db)
    assert [c["company"] for c in q][:2] == ["Acme", "Globex"] or q[0]["score"] >= q[1]["score"]
    assert q[0]["title"] in ("Senior Engineering Manager, Platform", "Director of Engineering")
    assert q[-1]["title"] == "Contract Recruiter"


def test_a_second_check_adds_nothing_twice_and_marks_vanished_postings_stale(tmp_path):
    db = tmp_path / "m.db"
    jd.add_watch(db, "greenhouse", "acme", "Acme")
    run(jd.discover(ports_for(FakeBrowser({"boards/acme": GH}), db, Egress())))
    smaller = {"jobs": GH["jobs"][:1]}
    result = run(jd.discover(ports_for(FakeBrowser({"boards/acme": smaller}), db, Egress())))
    assert result["new_total"] == 0
    statuses = {c["title"]: c["status"] for c in jd.queue(db, status="new") + jd.queue(db, status="stale")}
    assert statuses["Senior Engineering Manager, Platform"] == "new" and statuses["Contract Recruiter"] == "stale"


def test_a_board_that_stops_answering_is_reported_not_crashed(tmp_path):
    db = tmp_path / "m.db"
    jd.add_watch(db, "ashby", "initech", "Initech")
    result = run(jd.discover(ports_for(FakeBrowser({}), db, Egress())))
    assert result["ok"] and "Initech: the board answered but not with job data" in result["message"]


def test_the_queue_renders_for_a_phone_and_decisions_teach(tmp_path):
    db = tmp_path / "m.db"
    jd.add_watch(db, "greenhouse", "acme", "Acme")
    run(jd.discover(ports_for(FakeBrowser({"boards/acme": GH}), db, Egress())))
    text = jd.render_queue(jd.queue(db), 1)
    assert text.startswith("2 job(s) waiting") and "1. Acme — " in text and "fit " in text and "approve job 1" in text
    picked = jd.decide(db, [1], approved=True)
    assert len(picked) == 1 and jd.queue(db, status="approved")[0]["id"] == picked[0]["id"]
    picked2 = jd.decide(db, [1], approved=False)          # the queue renumbered: the remaining one is now #1
    assert picked2[0]["title"] == "Contract Recruiter"
    taste = jd._taste(db)
    assert taste["engineering"] == (1, 0) and taste["recruiter"] == (0, 1) and taste["remote:no"] == (0, 1)
    assert jd.queue(db) == []
    assert jd.render_queue([], 1).startswith("Nothing new")
    assert jd.render_queue([], 0).startswith("Your job queue is empty and you are not watching")


def test_apply_to_approved_hands_each_to_job_apply_and_records_the_outcome(tmp_path):
    db = tmp_path / "m.db"
    jd.add_watch(db, "greenhouse", "acme", "Acme")
    run(jd.discover(ports_for(FakeBrowser({"boards/acme": GH}), db, Egress())))
    jd.decide(db, [1, 2], approved=True)
    seen = []

    async def fake_apply(url, *, run_id, ports):
        seen.append(url)
        return {"ok": url.endswith("/1"), "status": "submitted" if url.endswith("/1") else "aborted",
                "message": "Applied to Acme." if url.endswith("/1") else "You declined; not submitted."}

    out = run(jd.run_step({"args": {"action": "apply_approved"}}, {}, run_id="7",
                          ports=ports_for(FakeBrowser({}), db, Egress()), apply_one=fake_apply))
    assert len(seen) == 2 and out["ok"] is True
    assert jd.queue(db, status="applied")[0]["url"].endswith("/1")
    assert jd.queue(db, status="approved")[0]["url"].endswith("/2")      # declined stays approved for later
    assert "Applied to Acme." in out["summary"]


def test_run_step_watch_and_preferences_and_unsupported(tmp_path):
    db = tmp_path / "m.db"
    p = ports_for(FakeBrowser({}), db, Egress())
    out = run(jd.run_step({"args": {"action": "watch", "ats": "lever", "board": "globex"}}, {}, run_id="1", ports=p))
    assert out["ok"] and "Watching Globex on Lever" in out["summary"] and jd.list_watch(db)[0]["board"] == "globex"
    out = run(jd.run_step({"args": {"action": "watch_unsupported", "url": "https://www.linkedin.com/company/x/jobs"}}, {}, run_id="1", ports=p))
    assert not out["ok"] and "linkedin.com" in out["summary"] and "Greenhouse, Lever and Ashby" in out["summary"]
    out = run(jd.run_step({"args": {"action": "preferences", "prefs": {"prefer": "director", "remote": "yes"}}}, {}, run_id="1", ports=p))
    assert out["ok"] and jd.get_preferences(db) == {"prefer": "director", "remote": "yes"}
    out = run(jd.run_step({"args": {"action": "unwatch", "board": "globex"}}, {}, run_id="1", ports=p))
    assert out["ok"] and jd.list_watch(db) == []


# --------------------------------------------------------------------------- the request
@pytest.mark.parametrize("goal,action", [
    ("watch jobs at https://job-boards.greenhouse.io/acme", "watch"),
    ("add https://jobs.lever.co/globex/1b2c to my job watchlist", "watch"),
    ("watch jobs at https://www.linkedin.com/company/acme/jobs", "watch_unsupported"),
    ("find new jobs", "discover"), ("any new jobs?", "discover"), ("check the boards", "discover"),
    ("show my job queue", "queue"), ("review my jobs", "queue"),
    ("approve job 1, 3", "decide"), ("skip jobs 2 and 4", "decide"),
    ("apply to approved jobs", "apply_approved"),
    ("stop watching globex", "unwatch"), ("what companies am I watching", "watchlist"),
    ("job preferences: prefer engineering manager; avoid contract; remote", "preferences"),
])
def test_requests_are_recognised(goal, action):
    assert (jd.parse_request(goal) or {}).get("action") == action


@pytest.mark.parametrize("goal", ["what is the capital of France", "apply to https://jobs.lever.co/acme/1b2c",
                                  "restart den-pc", "open notepad and type hello"])
def test_other_goals_are_left_alone(goal):
    assert jd.parse_request(goal) is None


def test_decide_parses_the_numbers_it_was_shown():
    assert jd.parse_request("approve job 1, 3")["positions"] == [1, 3]
    assert jd.parse_request("skip jobs #2 & #4")["positions"] == [2, 4] and jd.parse_request("skip jobs #2 & #4")["approved"] is False


def test_compile_gates_discovery_on_the_browser_tools_only():
    assert jd.compile_job_queue("find new jobs", set()) is None
    wf = jd.compile_job_queue("find new jobs", set(jd.DISCOVER_TOOLS))
    assert wf["workflow"] == "job.queue" and wf["terminal"] is True and wf["inputs"]["action"] == "discover"
    assert jd.compile_job_queue("show my job queue", set())["inputs"]["action"] == "queue"   # no tools needed to read


# --------------------------------------------------------------------------- drafted essay answers (job_apply)
def test_an_essay_question_gets_a_grounded_draft_and_is_not_remembered(tmp_path):
    db = tmp_path / "m.db"
    seen = {}

    async def chat(messages):
        seen["prompt"] = messages[1]["content"]
        return {"content": "I led the cloud platform team at Contoso, where Kubernetes and Terraform were daily tools."}

    hits = [{"filename": "Alex Doe SDM Resume.pdf", "content": "Led the cloud platform team at Contoso; Kubernetes, Terraform."}]
    ports = types.SimpleNamespace(chat=chat, search_docs=lambda t: hits)
    draft = run(ja.draft_answer(ports, "Why do you want to work at Acme?", "Acme", "Engineering Manager", "Kubernetes platform team"))
    assert draft.startswith("I led the cloud platform team")
    assert "Alex Doe SDM Resume.pdf" in seen["prompt"] and "Why do you want to work at Acme?" in seen["prompt"]
    # a placeholder means the model guessed -> no draft
    async def guessy(messages):
        return {"content": "I worked at [Company] for [N] years."}
    assert run(ja.draft_answer(types.SimpleNamespace(chat=guessy, search_docs=lambda t: hits), "q", "c", "t", "l")) == ""
    # no model port -> no draft, no crash
    assert run(ja.draft_answer(types.SimpleNamespace(), "q", "c", "t", "l")) == ""
    # accepted essay answers ride into THIS run only; they are never stored as reusable answers
    q = {"key": "q:why do you want to work at acme", "label": "Why do you want to work at Acme?", "options": [], "long": True}
    assert ja.accept_answers(db, "9", {"ats": "greenhouse", "questions": [q]}, {"answers": {q["key"]: "Because platforms."}}) == ""
    assert q["key"] not in ja.get_answers(db)
    assert ja.take_run_answers("9") == {q["key"]: "Because platforms."} and ja.take_run_answers("9") == {}
    assert ja.resolve_key("Why do you want to work at Acme?", ja._aliases(db)) == q["key"]   # the wording IS remembered


def test_the_service_wires_the_queue_step():
    mod = pytest.importorskip("openfist_main")
    assert "__job_queue__" in mod.DELEGATED_STEPS and "job.queue" in mod.HOST_WORKFLOW_REGISTRY
    ports = mod.owner_ports(30)
    assert ports.chat is not None and ports.record_egress is not None
