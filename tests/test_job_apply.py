"""11bv -- apply to jobs on the employer's own form, getting better with every application.

Alex, 2026-09-25: "the next feature i want to drive is automating repetitive tasks like applying to
jobs at built in, linkedIn and indeed... i want pattern recognition added."

What these tests hold:
  * the boards' own terms are respected STRUCTURALLY -- a LinkedIn / Indeed / Built In link never
    opens a browser; the run ends with the reason instead of falling through to a planner;
  * pattern recognition -- a label on any form resolves to one key; a question answered once is
    never asked again, including on a different company's form of the same ATS; a wording never seen
    before is asked once and remembered;
  * nothing is guessed -- years-with-X, salary, authorization with no stored answer are ASKED;
    demographic questions default to "decline to self-identify";
  * nothing is sent without him -- the filled form stops at a confirm; a No leaves Submit unclicked;
  * a job is never applied to twice.
"""
import asyncio
import sys
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import job_apply as ja  # noqa: E402
import fast_path_stage as fps  # noqa: E402

GH_URL = "https://job-boards.greenhouse.io/acme/jobs/4012345"
GH_URL_2 = "https://job-boards.greenhouse.io/globex/jobs/777"
ME = {"first_name": "Alex", "last_name": "Reed", "email": "alex.doe@example.org", "phone": "206-555-0100"}


# --------------------------------------------------------------------------- sites and their terms
@pytest.mark.parametrize("url,board", [
    ("https://www.linkedin.com/jobs/view/4012345/", "LinkedIn"),
    ("https://www.indeed.com/viewjob?jk=abc", "Indeed"),
    ("https://builtin.com/job/senior-engineering-manager/123", "Built In"),
    ("https://seattle.builtin.com/job/x/1", "Built In"),
])
def test_job_boards_are_recognised(url, board):
    assert ja.board_for(url) == board


@pytest.mark.parametrize("url,ats", [
    (GH_URL, "greenhouse"), ("https://boards.greenhouse.io/acme/jobs/1", "greenhouse"),
    ("https://jobs.lever.co/acme/1b2c", "lever"), ("https://jobs.ashbyhq.com/acme/uuid", "ashby"),
    ("https://acme.wd5.myworkdayjobs.com/en-US/x/job/1", "workday"), ("https://careers.acme.com/1", "generic"),
])
def test_ats_fingerprint(url, ats):
    assert ja.ats_for(url) == ats
    assert ja.board_for(url) == ""


def test_lever_and_ashby_forms_live_one_step_below_the_listing():
    assert ja.application_url("https://jobs.lever.co/acme/1b2c", "lever") == "https://jobs.lever.co/acme/1b2c/apply"
    assert ja.application_url("https://jobs.ashbyhq.com/acme/u/", "ashby") == "https://jobs.ashbyhq.com/acme/u/application"
    assert ja.application_url(GH_URL, "greenhouse") == GH_URL


def test_the_same_job_is_one_key_however_the_link_was_copied():
    assert ja.normalize_url("https://jobs.lever.co/acme/1b2c/apply?lever-source=LinkedIn") == \
        ja.normalize_url("http://www.jobs.lever.co/acme/1b2c")


# --------------------------------------------------------------------------- field / question keys
@pytest.mark.parametrize("label,key", [
    ("First Name*", "first_name"), ("Legal last name", "last_name"), ("Email", "email"), ("Phone", "phone"),
    ("LinkedIn Profile", "linkedin_url"), ("Website", "portfolio_url"), ("Location (City)", "location"),
    ("Resume/CV", "resume"),
    ("Are you legally authorized to work in the United States?*", "work_authorization"),
    ("Will you now or in the future require sponsorship for employment visa status?", "sponsorship"),
    ("What are your salary expectations?", "salary"),
    ("How many years of experience do you have with Kubernetes?", "years:kubernetes"),
    ("Years of Python experience", "years:python"),
    ("How many years of professional experience do you have?", "years_total"),
    ("Are you willing to relocate to our New York City office?", "relocation"),   # a question, not a city
    ("Gender", "eeo_gender"), ("Are you Hispanic/Latino?", "eeo_hispanic"), ("Veteran Status", "eeo_veteran"),
    ("Disability Status", "eeo_disability"), ("How did you hear about this job?", "how_heard"),
    ("Do you hold an active security clearance?", "clearance"),
    ("I certify that the information I have provided is accurate and complete.", "consent"),
])
def test_labels_resolve_to_one_key(label, key):
    assert ja.canonical_key(label) == key


@pytest.mark.parametrize("label", [
    "How many years of experience do you have managing engineering teams?",   # not the same as total years
    "Why do you want to work at Acme?",
])
def test_an_unknown_question_is_its_own_custom_key_not_a_guess(label):
    assert ja.canonical_key(label) == ""
    assert ja.resolve_key(label, {}).startswith("q:")


# --------------------------------------------------------------------------- the form, and the plan
def greenhouse_form(values=None):
    values = values or {}
    def tb(name, depth=2):
        n = {"role": "textbox", "name": name, "depth": depth}
        if values.get(name):
            n["value"] = values[name]
        return n
    return [
        {"role": "heading", "name": "Senior Engineering Manager", "depth": 1},
        tb("First Name*"), tb("Last Name*"), tb("Email*"), tb("Phone"),
        tb("LinkedIn Profile"),
        {"role": "combobox", "name": "Are you legally authorized to work in the United States?*", "depth": 2},
        {"role": "option", "name": "Yes", "depth": 3}, {"role": "option", "name": "No", "depth": 3},
        {"role": "combobox", "name": "Will you now or in the future require sponsorship?*", "depth": 2},
        {"role": "option", "name": "Yes", "depth": 3}, {"role": "option", "name": "No", "depth": 3},
        tb("How many years of experience do you have with Kubernetes?*"),
        {"role": "combobox", "name": "Gender", "depth": 2},
        {"role": "option", "name": "Male", "depth": 3}, {"role": "option", "name": "Female", "depth": 3},
        {"role": "option", "name": "Decline To Self Identify", "depth": 3},
        {"role": "checkbox", "name": "I certify that the information I have provided is accurate and complete.*", "depth": 2},
        {"role": "button", "name": "Submit application", "depth": 2},
    ]


def test_parse_fields_reads_textboxes_choices_checkboxes_and_the_submit_button():
    fields, submit = ja.parse_fields(greenhouse_form())
    kinds = {f["label"]: (f["kind"], f.get("options")) for f in fields}
    assert kinds["First Name*"][0] == "text"
    assert kinds["Are you legally authorized to work in the United States?*"] == ("choice", ["Yes", "No"])
    assert kinds["Gender"][1] == ["Male", "Female", "Decline To Self Identify"]
    assert kinds["I certify that the information I have provided is accurate and complete.*"][0] == "check"
    assert submit == "Submit application"


def test_plan_never_guesses_and_declines_demographics_by_default():
    fields, _ = ja.parse_fields(greenhouse_form())
    plan = ja.plan_fill(fields, dict(ME), {})
    filled = {a["key"]: a.get("option") or a["answer"] for a in plan["actions"]}
    missing = {m["key"] for m in plan["missing"]}
    assert filled["first_name"] == "Alex" and filled["email"] == ME["email"]
    assert filled["eeo_gender"] == "Decline To Self Identify"          # default: decline
    # no stored answer -> asked, never invented
    assert {"work_authorization", "sponsorship", "years:kubernetes", "consent"} <= missing
    assert "linkedin_url" not in missing                                # optional + unknown -> skipped, not asked
    assert "linkedin_url" not in filled


def test_an_already_filled_field_is_left_alone():
    fields, _ = ja.parse_fields(greenhouse_form({"First Name*": "Alex (from resume)"}))
    plan = ja.plan_fill(fields, dict(ME), {})
    assert "first_name" not in {a["key"] for a in plan["actions"]}


def test_selectors_are_exact_role_matches_and_choices_pick_the_option():
    fields, _ = ja.parse_fields(greenhouse_form())
    answers = dict(ME, work_authorization="Yes")
    plan = ja.plan_fill(fields, answers, {})
    auth = next(a for a in plan["actions"] if a["key"] == "work_authorization")
    tool, args = ja.action_call(auth, "S1")
    assert tool == "browser_select_option" and args["label"] == "Yes"
    assert args["selector"].startswith("role=combobox[name=/^") and args["selector"].endswith("$/i]")
    first = next(a for a in plan["actions"] if a["key"] == "first_name")
    tool, args = ja.action_call(first, "S1")
    assert tool == "browser_type" and args["text"] == "Alex" and args["clear_first"] is True


def test_match_option_handles_yes_no_prefixes_and_refuses_a_weak_match():
    opts = ["Yes, I will require sponsorship", "No, I will not require sponsorship"]
    assert ja.match_option("No", opts) == "No, I will not require sponsorship"
    assert ja.match_option("Yes", ["I am authorized to work for any employer", "I need sponsorship"]) == ""


# --------------------------------------------------------------------------- memory: asked once
def test_answers_and_aliases_are_remembered(tmp_path):
    db = tmp_path / "m.db"
    entry = {"ats": "greenhouse", "questions": [
        {"key": "q:what is your favorite programming paradigm", "label": "What is your favorite programming paradigm?", "options": []},
        {"key": "sponsorship", "variant": "sponsorship::no|yes", "label": "Need sponsorship?*", "options": ["Yes", "No"]},
    ]}
    assert ja.accept_answers(db, "1", entry, {"answers": {}}).startswith("please answer")
    assert "not one of the choices" in ja.accept_answers(
        db, "1", entry, {"answers": {"q:what is your favorite programming paradigm": "Functional", "sponsorship": "Maybe"}})
    assert ja.accept_answers(db, "1", entry, {"answers": {
        "q:what is your favorite programming paradigm": "Functional", "sponsorship": "No"}}) == ""
    answers = ja.get_answers(db)
    assert answers["sponsorship::no|yes"] == "No" and answers["sponsorship"] == "No"
    # the exact wording, and a near-identical one, resolve to the learned key next time
    aliases = ja._aliases(db)
    assert ja.resolve_key("What is your favorite programming paradigm?", aliases) == "q:what is your favorite programming paradigm"
    assert ja.resolve_key("What's your favorite programming paradigm", aliases) == "q:what is your favorite programming paradigm"


def test_a_choice_answer_is_kept_per_option_set_so_forms_do_not_overwrite_each_other(tmp_path):
    db = tmp_path / "m.db"
    ja.remember_answer(db, "work_authorization", "Yes")
    worded = [{"kind": "choice", "control": "select", "role": "combobox", "required": True, "value": "",
               "label": "Work authorization*", "options": ["I am authorized to work for any employer", "I need sponsorship"]}]
    plan = ja.plan_fill(worded, ja.get_answers(db), {})
    assert plan["missing"] and plan["missing"][0]["variant"].startswith("work_authorization::")
    q = plan["missing"][0]
    ja.accept_answers(db, "1", {"questions": [q]}, {"answers": {q["key"]: "I am authorized to work for any employer"}})
    answers = ja.get_answers(db)
    assert answers["work_authorization"] == "Yes"                     # the Yes/No form's answer is untouched
    assert ja.plan_fill(worded, answers, {})["missing"] == []          # and this wording is now known


# --------------------------------------------------------------------------- the resume
def test_choose_resume_takes_the_best_covering_resume_file_only():
    hits = [
        {"source_path": r"C:\Users\alex\Documents\Job_Search\Alex Doe SDM Resume.pdf", "filename": "Alex Doe SDM Resume.pdf", "covered": 5},
        {"source_path": r"C:\Users\alex\Documents\Job_Search\Alex Doe SDM Resume.pdf", "filename": "Alex Doe SDM Resume.pdf", "covered": 4},
        {"source_path": r"C:\Users\alex\Documents\Job_Search\Alex Doe IC Resume.docx", "filename": "Alex Doe IC Resume.docx", "covered": 6},
        {"source_path": r"C:\Users\alex\Documents\Job_Search\Acme job description.md", "filename": "Acme job description.md", "covered": 20},
    ]
    assert ja.choose_resume(hits).endswith("Alex Doe SDM Resume.pdf")
    assert ja.choose_resume([], preferred="C:/x/resume.pdf") == "C:/x/resume.pdf"


# --------------------------------------------------------------------------- the whole run, faked
class FakeBrowser:
    """A Greenhouse-shaped form that remembers what was typed, clicked, and whether Submit happened."""
    def __init__(self, form=greenhouse_form, confirm_text="Thank you for applying to Acme!"):
        self.form_fn, self.values, self.calls, self.submitted = form, {}, [], False
        self.confirm_text = confirm_text

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, dict(args)))
        if tool == "browser_session_open":
            return {"ok": True, "session_id": "S1"}
        if tool == "browser_extract":
            return {"ok": True, "title": "Senior Engineering Manager - Acme",
                    "text": self.confirm_text if self.submitted else "Kubernetes leadership role"}
        if tool == "browser_accessibility":
            return {"ok": True, "nodes": self.form_fn({k: v for k, v in self.values.items()})}
        if tool == "browser_type":
            label = args["selector"].split("name=/^", 1)[1].rsplit("$/i]", 1)[0].replace("\\", "")
            self.values[label] = args["text"]
            return {"ok": True}
        if tool == "browser_click" and "Submit" in args["selector"]:
            self.submitted = True
        return {"ok": True}


class FakeOwner:
    """The pending-input door: answers questions from a script, and says Yes/No at the confirm."""
    def __init__(self, db, answers=None, decision="continue"):
        self.db, self.answers, self.decision = db, answers or {}, decision
        self.opened, self.entry = [], None

    def open(self, run_id, **kw):
        self.opened.append(kw.get("kind"))
        self.entry = kw

    def state(self, run_id):
        if self.entry and self.entry.get("kind") == "job_questions":
            wanted = {q["key"]: self.answers.get(q["key"], "") for q in self.entry["questions"]}
            assert ja.accept_answers(self.db, run_id, self.entry, {"answers": wanted}) == ""
            return "continue"
        return self.decision

    def clear(self, run_id):
        self.entry = None


def ports_for(browser, owner, db, hits=None):
    async def _sleep(_s):
        return None
    return types.SimpleNamespace(
        execute_tool=browser.execute_tool, unwrap=None, open_pending=owner.open, state=owner.state,
        clear_pending=owner.clear, stopped=lambda rid: False, sleep=_sleep, now=lambda: 0.0,
        timeout_seconds=5, tool_timeout_seconds=30, db_path=str(db), search_docs=lambda text: hits or [])


SCRIPTED = {"work_authorization": "Yes", "sponsorship": "No", "years:kubernetes": "6", "consent": "Yes"}


def run(coro):
    return asyncio.run(coro)


def test_first_application_asks_once_fills_confirms_submits_and_logs(tmp_path):
    db = tmp_path / "m.db"
    for k, v in ME.items():
        ja.remember_answer(db, k, v)
    browser, owner = FakeBrowser(), FakeOwner(db, SCRIPTED)
    result = run(ja.apply_to_job(GH_URL, run_id="7", ports=ports_for(browser, owner, db)))
    assert result["status"] == "submitted" and result["ok"] is True
    assert owner.opened == ["job_questions", "confirm"]             # asked once, then confirmed
    assert browser.submitted is True
    assert ja.find_application(db, GH_URL)["status"] == "submitted"
    assert browser.calls[-1][0] == "browser_close"                   # the browser is always closed


def test_the_next_company_on_the_same_ats_asks_nothing(tmp_path):
    db = tmp_path / "m.db"
    for k, v in ME.items():
        ja.remember_answer(db, k, v)
    run(ja.apply_to_job(GH_URL, run_id="7", ports=ports_for(FakeBrowser(), FakeOwner(db, SCRIPTED), db)))
    owner2 = FakeOwner(db, {})
    result = run(ja.apply_to_job(GH_URL_2, run_id="8", ports=ports_for(FakeBrowser(), owner2, db)))
    assert result["status"] == "submitted"
    assert owner2.opened == ["confirm"]                               # pattern memory: no questions this time


def test_saying_no_at_the_confirm_sends_nothing(tmp_path):
    db = tmp_path / "m.db"
    for k, v in ME.items():
        ja.remember_answer(db, k, v)
    browser = FakeBrowser()
    result = run(ja.apply_to_job(GH_URL, run_id="7", ports=ports_for(browser, FakeOwner(db, SCRIPTED, decision="abort"), db)))
    assert result["status"] == "aborted" and browser.submitted is False
    assert not any("Submit" in str(a.get("selector", "")) for t, a in browser.calls if t == "browser_click")
    assert ja.find_application(db, GH_URL)["status"] == "aborted"


def test_a_job_already_applied_to_is_not_applied_to_again(tmp_path):
    db = tmp_path / "m.db"
    for k, v in ME.items():
        ja.remember_answer(db, k, v)
    run(ja.apply_to_job(GH_URL, run_id="7", ports=ports_for(FakeBrowser(), FakeOwner(db, SCRIPTED), db)))
    again = FakeBrowser()
    result = run(ja.apply_to_job(GH_URL + "?gh_src=linkedin", run_id="9", ports=ports_for(again, FakeOwner(db), db)))
    assert result["status"] == "duplicate" and again.calls == []


@pytest.mark.parametrize("url", ["https://www.linkedin.com/jobs/view/1/", "https://www.indeed.com/viewjob?jk=1",
                                 "https://builtin.com/job/x/1"])
def test_a_job_board_link_never_opens_a_browser(tmp_path, url):
    browser = FakeBrowser()
    result = run(ja.apply_to_job(url, run_id="7", ports=ports_for(browser, FakeOwner(tmp_path / "m.db"), tmp_path / "m.db")))
    assert result["status"] == "refused_board" and browser.calls == []
    assert "terms" in result["message"] and "employer" in result["message"]


def test_workday_is_named_not_attempted(tmp_path):
    browser = FakeBrowser()
    result = run(ja.apply_to_job("https://acme.wd5.myworkdayjobs.com/x/job/1", run_id="7",
                                 ports=ports_for(browser, FakeOwner(tmp_path / "m.db"), tmp_path / "m.db")))
    assert result["status"] == "unsupported" and browser.calls == []


def test_an_unconfirmed_submit_is_reported_not_claimed(tmp_path):
    db = tmp_path / "m.db"
    for k, v in ME.items():
        ja.remember_answer(db, k, v)
    browser = FakeBrowser(confirm_text="Please fix the errors below")
    result = run(ja.apply_to_job(GH_URL, run_id="7", ports=ports_for(browser, FakeOwner(db, SCRIPTED), db)))
    assert result["ok"] is False and result["status"] == "submit_unconfirmed"


def test_the_recorded_step_carries_no_personal_answers(tmp_path):
    db = tmp_path / "m.db"
    for k, v in ME.items():
        ja.remember_answer(db, k, v)
    out = run(ja.run_step({"args": {"url": GH_URL}}, {"inputs": {}}, run_id="7",
                          ports=ports_for(FakeBrowser(), FakeOwner(db, SCRIPTED), db)))
    blob = repr(out["public"]) + repr(out["result"])
    for secretish in (ME["email"], ME["phone"], "Kubernetes leadership"):
        assert secretish not in blob


# --------------------------------------------------------------------------- the request, and the end
def test_compile_needs_a_link_an_apply_verb_and_the_browser_tools():
    tools = set(ja.JOB_TOOLS)
    wf = ja.compile_job_apply(f"apply to {GH_URL}", tools)
    assert wf["workflow"] == "job.apply" and wf["terminal"] is True and wf["inputs"]["url"] == GH_URL
    assert ja.compile_job_apply(f"apply to {GH_URL}", tools - {"browser_upload"}) is None
    assert ja.compile_job_apply(f"what is {GH_URL}", tools) is None
    assert ja.compile_job_apply("apply to the acme job", tools) is None


def test_a_terminal_workflow_that_ends_unfinished_is_final_not_handed_to_the_planner():
    wf = {"workflow": "job.apply", "evidence": "captured", "terminal": True, "steps": []}
    refused = {"ok": False, "error": "LinkedIn's terms prohibit automated use of their site",
               "context": {"_delegated_summary": ja.BOARD_MESSAGE.format(board="LinkedIn")}, "trace": []}

    async def execute(_wf):
        return refused

    async def never(*_a, **_k):
        raise AssertionError("not reached")

    ports = fps.StagePorts(execute=execute, wait_for_confirmation=never, wait_for_sign_in=never,
                           summarize=lambda r: "", verify=never)
    outcome = asyncio.run(fps.run_stage(wf, ports, []))
    assert outcome.kind == "declined"                                   # ends the run -- no planner fallback
    assert "LinkedIn's terms" in outcome.final_response


def test_owner_ports_stopped_compares_the_run_id_as_an_int():
    # The bug this pins: the executor hands modules str(run_id), the run registry keys on ints, and
    # "227" != 227 read as "another run took over" -- the restart confirm closed as it opened.
    mod = pytest.importorskip("openfist_main")
    run_id = mod.begin_agent_run()
    try:
        ports = mod.owner_ports(30)
        assert ports.stopped(str(run_id)) is False
        assert ports.stopped("not-a-number") is True
    finally:
        mod.finish_agent_run(run_id)


def test_the_service_wires_both_owner_facing_steps():
    mod = pytest.importorskip("openfist_main")
    assert {"__remote_restart__", "__job_apply__"} <= set(mod.DELEGATED_STEPS)
    assert set(mod.DELEGATED_ANSWERS) == {"remote_restart", "job_questions", "secret"}   # 11cx: the one-time key dialog
    assert "job.apply" in mod.HOST_WORKFLOW_REGISTRY
