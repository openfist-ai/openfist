"""11bx -- LinkedIn / Indeed in assist mode: OpenFist prepares everything and drives nothing.

What these hold:
  * no browser step is ever issued for a LinkedIn/Indeed link -- not to read it, not to fetch it;
    a link alone asks for the pasted posting;
  * the packet is built from the same answer memory job_apply keeps, plus years-with-X for every
    skill the posting asks years for, and flags a stored answer below the bar the posting names;
  * unknown required answers are asked once (the same phone dialog) and remembered; an essay
    question gets a grounded draft and is used for this packet only;
  * the packet is logged as assist_prepared; "I submitted it" turns it into submitted (assisted)
    so the no-duplicates rule sees it; a second packet for the same link is refused;
  * the clipboard gets the answers only when the host has a clipboard tool.
"""
import asyncio
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import job_assist as jas  # noqa: E402
import job_apply as ja  # noqa: E402

LI = "https://www.linkedin.com/jobs/view/4012345/"
POSTING = """Senior Engineering Manager, Platform
Company: Acme
Acme is hiring a Senior Engineering Manager to lead our cloud platform group.
Requirements: 5+ years with Kubernetes, 8 years of experience leading engineering teams, 3 years in Terraform.
Are you willing to relocate to Austin?
Why do you want to work at Acme?
"""
ME = {"first_name": "Alex", "last_name": "Reed", "email": "alex.doe@example.org", "phone": "206-555-0100",
      "work_authorization": "Yes", "sponsorship": "No", "years:kubernetes": "6", "years:terraform": "2"}
HITS = [{"filename": "Alex Doe SDM Resume.pdf", "source_path": "C:/r/Alex Doe SDM Resume.pdf", "covered": 6,
         "content": "Led the cloud platform team; Kubernetes, Terraform."}]


class Owner:
    def __init__(self, db, answers=None, decision="continue"):
        self.db, self.answers, self.decision, self.entry, self.opened = db, answers or {}, decision, None, []

    def open(self, run_id, **kw):
        self.opened.append(kw); self.entry = kw

    def state(self, run_id):
        if self.entry and self.entry.get("kind") == "job_questions" and self.decision == "continue":
            wanted = {q["key"]: self.answers.get(q["key"], q.get("draft") or "n/a") for q in self.entry["questions"]}
            assert ja.accept_answers(self.db, run_id, self.entry, {"answers": wanted}) == ""
        return self.decision

    def clear(self, run_id):
        self.entry = None


class Host:
    def __init__(self):
        self.calls = []

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, dict(args)))
        return {"ok": True}


def ports_for(db, owner, host, hits=None, chat=None):
    async def _sleep(_s):
        return None
    return types.SimpleNamespace(
        execute_tool=host.execute_tool, unwrap=None, open_pending=owner.open, state=owner.state, clear_pending=owner.clear,
        stopped=lambda r: False, sleep=_sleep, now=lambda: 0.0, timeout_seconds=5, tool_timeout_seconds=30,
        db_path=str(db), search_docs=lambda t: hits if hits is not None else HITS, chat=chat)


def run(coro):
    return asyncio.run(coro)


def seed(db):
    for k, v in ME.items():
        ja.remember_answer(db, k, v)


# --------------------------------------------------------------------------- never on their site
def test_a_board_link_alone_asks_for_the_posting_and_touches_no_browser(tmp_path):
    db = tmp_path / "m.db"
    host = Host()
    r = run(jas.assist(LI, "", run_id="1", ports=ports_for(db, Owner(db), host)))
    assert r["status"] == "need_posting" and r["board"] == "LinkedIn"
    assert "won't drive LinkedIn" in r["message"] and "Paste the posting" in r["message"]
    assert host.calls == []


def test_the_packet_never_issues_a_browser_step(tmp_path):
    db = tmp_path / "m.db"
    seed(db)
    host = Host()
    r = run(jas.assist(LI, POSTING, run_id="1", ports=ports_for(db, Owner(db, {"years:engineering teams": "10",
                                                                              "q:are you willing to relocate to austin": "No"}), host)))
    assert r["ok"] and not any(t.startswith("browser_") for t, _ in host.calls)


def test_an_employer_link_is_sent_to_job_apply_instead(tmp_path):
    db = tmp_path / "m.db"
    r = run(jas.assist("https://job-boards.greenhouse.io/acme/jobs/1", POSTING, run_id="1", ports=ports_for(db, Owner(db), Host())))
    assert r["status"] == "not_a_board" and "apply to <link>" in r["message"]


# --------------------------------------------------------------------------- the packet
def test_skills_with_years_are_read_from_the_posting():
    assert jas.skills_with_years(POSTING) == [("kubernetes", 5), ("engineering teams", 8), ("terraform", 3)]


def test_company_and_title_come_from_the_pasted_text_never_guessed():
    assert jas.parse_posting(POSTING) == {"company": "Acme", "title": "Senior Engineering Manager, Platform"}
    assert jas.parse_posting("Some text with no role and no company mentioned.") == {"company": "", "title": ""}


def test_packet_uses_memory_flags_a_low_years_answer_and_lists_what_is_missing(tmp_path):
    db = tmp_path / "m.db"
    seed(db)
    p = jas.build_packet(db, "LinkedIn", POSTING, "Acme", "Senior Engineering Manager, Platform", LI, HITS, {}, {})
    rows = {r["key"]: r["answer"] for r in p["rows"]}
    assert rows["first_name"] == "Alex" and rows["work_authorization"] == "Yes"
    assert rows["years:kubernetes"] == "6 (asks 5+)"
    assert rows["years:terraform"].startswith("2 (asks 3+)") and "below the bar" in rows["years:terraform"]
    missing = {m["key"]: m for m in p["missing"]}
    assert "years:engineering teams" in missing                       # asked for, unknown -> asked, not guessed
    assert "relocation" in missing                                    # the pasted question resolves to its key
    essay = next(m for m in p["missing"] if m["key"].startswith("q:why do you want"))
    assert essay["long"] is True
    assert p["resume"].endswith("Alex Doe SDM Resume.pdf") and p["score"] > 30
    text = jas.render_packet(p)
    assert "OpenFist does not drive LinkedIn" in text and "Resume to upload: Alex Doe SDM Resume.pdf" in text
    assert "Still needed (3)" in text and "I submitted it" in text


def test_eeo_questions_in_the_pasted_text_default_to_decline(tmp_path):
    db = tmp_path / "m.db"
    seed(db)
    p = jas.build_packet(db, "Indeed", "Title: Analyst\nWhat is your gender?\n", "", "Analyst", "", [], {}, {})
    assert next(r for r in p["rows"] if r["key"] == "eeo_gender")["answer"].startswith("Decline to self-identify")


# --------------------------------------------------------------------------- asked once, remembered, logged
def test_unknowns_are_asked_once_essays_drafted_and_the_packet_logged(tmp_path):
    db = tmp_path / "m.db"
    seed(db)

    async def chat(messages):
        return {"content": "I led the cloud platform team at Contoso, where Kubernetes and Terraform were daily tools."}

    owner = Owner(db, {"years:engineering teams": "10", "relocation": "No"})
    host = Host()
    r = run(jas.assist(LI, POSTING, run_id="7", ports=ports_for(db, owner, host, chat=chat), clipboard=True))
    assert r["ok"] and r["status"] == "prepared" and r["asked"] == 3 and r["missing"] == 0
    asked = owner.opened[0]["questions"]
    essay = next(q for q in asked if q["key"].startswith("q:why"))
    assert essay["draft"].startswith("I led the cloud platform team")          # grounded draft, prefilled
    assert "Years with engineering teams: 10" in r["message"] and "I led the cloud platform team" in r["message"]
    # remembered for next time -- except the essay, which is per company
    answers = ja.get_answers(db)
    assert answers["years:engineering teams"] == "10" and answers["relocation"] == "No"
    assert not any(k.startswith("q:why") for k in answers)
    # copied to the clipboard, and logged
    assert host.calls == [("clipboard_write", {"text": host.calls[0][1]["text"]})] and "Alex" in host.calls[0][1]["text"]
    assert r["copied"] and "on your clipboard" in r["message"]
    assert ja.find_application(db, LI)["status"] == "assist_prepared"


def test_the_second_packet_asks_nothing_and_no_clipboard_without_the_tool(tmp_path):
    db = tmp_path / "m.db"
    seed(db)
    owner = Owner(db, {"years:engineering teams": "10", "relocation": "No"})
    run(jas.assist("https://www.indeed.com/viewjob?jk=1", POSTING, run_id="7", ports=ports_for(db, owner, Host())))
    owner2, host2 = Owner(db), Host()
    r = run(jas.assist("https://www.indeed.com/viewjob?jk=2", POSTING.replace("Why do you want to work at Acme?\n", ""),
                       run_id="8", ports=ports_for(db, owner2, host2), clipboard=False))
    assert r["ok"] and owner2.opened == [] and r["missing"] == 0
    assert host2.calls == [] and r["copied"] is False


def test_i_submitted_it_marks_the_latest_packet_and_blocks_a_repeat(tmp_path):
    db = tmp_path / "m.db"
    seed(db)
    run(jas.assist(LI, POSTING.replace("Why do you want to work at Acme?\n", ""), run_id="7",
                   ports=ports_for(db, Owner(db, {"years:engineering teams": "10", "relocation": "No"}), Host())))
    r = jas.mark_submitted(db)
    assert r["ok"] and "Acme" in r["message"]
    assert ja.find_application(db, LI)["status"] == "submitted (assisted)"
    again = run(jas.assist(LI, POSTING, run_id="9", ports=ports_for(db, Owner(db), Host())))
    assert again["status"] == "duplicate"
    assert jas.mark_submitted(db)["ok"] is False                       # nothing else waiting


def test_declining_the_dialog_still_returns_the_partial_packet(tmp_path):
    db = tmp_path / "m.db"
    seed(db)
    r = run(jas.assist(LI, POSTING, run_id="7", ports=ports_for(db, Owner(db, decision="abort"), Host())))
    assert r["ok"] and r["asked"] == 0 and r["missing"] == 3 and "Still needed (3)" in r["message"]


# --------------------------------------------------------------------------- the request
@pytest.mark.parametrize("goal,action,has_url", [
    ("apply to https://www.linkedin.com/jobs/view/4012345/", "assist", True),
    ("help me apply to https://www.indeed.com/viewjob?jk=abc", "assist", True),
    ("I submitted it", "submitted", False), ("I applied.", "submitted", False), ("I sent the application", "submitted", False),
])
def test_requests_are_recognised(goal, action, has_url):
    r = jas.parse_assist_request(goal)
    assert r["action"] == action and bool(r.get("url")) is has_url


def test_a_pasted_posting_with_help_me_apply_is_an_assist_request():
    r = jas.parse_assist_request("help me apply: " + POSTING)
    assert r["action"] == "assist" and r["url"] == "" and r["posting"].startswith("Senior Engineering Manager")


@pytest.mark.parametrize("goal", ["apply to https://job-boards.greenhouse.io/acme/jobs/1", "apply to approved jobs",
                                  "I sent it", "I applied to Acme last year and they never replied", "restart den-pc",
                                  "what is the capital of France"])
def test_other_goals_are_left_alone(goal):
    assert jas.parse_assist_request(goal) is None


def test_compile_carries_the_clipboard_capability():
    assert jas.compile_job_assist("apply to " + LI, set())["inputs"]["clipboard"] is False
    wf = jas.compile_job_assist("apply to " + LI, {"clipboard_write"})
    assert wf["workflow"] == "job.assist" and wf["terminal"] is True and wf["inputs"]["clipboard"] is True


def test_the_service_routes_board_links_to_assist_before_job_apply():
    mod = pytest.importorskip("openfist_main")
    assert "__job_assist__" in mod.DELEGATED_STEPS and "job.assist" in mod.HOST_WORKFLOW_REGISTRY
    wf = mod.compile_host_fast_path_workflow("apply to " + LI, host_tools_set=set(ja.JOB_TOOLS) | {"clipboard_write"},
                                             capability_preflight={"blocked": False})
    assert wf and wf["workflow"] == "job.assist"
    wf2 = mod.compile_host_fast_path_workflow("apply to https://job-boards.greenhouse.io/acme/jobs/1",
                                              host_tools_set=set(ja.JOB_TOOLS), capability_preflight={"blocked": False})
    assert wf2 and wf2["workflow"] == "job.apply"
