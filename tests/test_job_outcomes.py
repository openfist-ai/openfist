"""11by -- outcome learning: the loop from "I applied" to "what actually worked" closes here.

Alex, 2026-09-27: "Let's go with phase 4". Phases 1-3 log every application; this one records
what came back (reply / interview / offer / rejection / silence), attributes it to the right
application without guessing, reports the funnel per resume, board and fit bucket with
deterministic recommendations, and feeds the two earlier phases: the resume pick and the queue's
taste. Memory-only -- these tests also prove it never needs a host tool or the network.
"""
import asyncio
import io
import sqlite3
import sqlite_conn
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import job_apply as ja  # noqa: E402
import job_discovery as jd  # noqa: E402
import job_outcomes as jo  # noqa: E402

OUT_SRC = io.open(REPO / "openfist-service" / "job_outcomes.py", encoding="utf-8").read()


def _seed(db, rows):
    """rows: (company, resume basename, status, title)."""
    ids = []
    for i, (co, res, st, title) in enumerate(rows):
        ids.append(ja.log_application(db, f"https://boards.greenhouse.io/{co.lower().replace(' ', '')}/jobs/{i}", status=st,
                                      company=co, title=title, ats="greenhouse", resume=("C:\\Users\\a\\Documents\\" + res) if res else None))
    return ids


SIX = [("Acme", "resume_a.pdf", "submitted", "Senior Platform Engineer"),
       ("Beta Corp", "resume_b.pdf", "submitted (assisted)", "Data Engineer"),
       ("Gamma", "resume_a.pdf", "submitted", "Platform Engineer"),
       ("Delta", "resume_b.pdf", "submitted", "Site Reliability Engineer"),
       ("Acme", "resume_a.pdf", "aborted", "Staff Engineer"),          # never sent -> invisible to outcomes
       ("Epsilon", "resume_a.pdf", "submitted", "Cloud Platform Engineer"),
       ("Zeta", "resume_b.pdf", "submitted", "Backend Engineer")]


# ----------------------------------------------------------------------------- recognising what he says
@pytest.mark.parametrize("goal,outcome,hint", [
    ("Acme replied", "replied", "Acme"),
    ("Acme replied about the role", "replied", "Acme"),
    ("I heard back from Epsilon", "replied", "Epsilon"),
    ("heard from the Acme recruiter", "replied", "Acme recruiter"),
    ("got an interview at Gamma", "interview", "Gamma"),
    ("interview with Gamma next week", "interview", "Gamma"),
    ("Gamma invited me to an interview", "interview", "Gamma"),
    ("I got an offer from Acme", "offer", "Acme"),
    ("offer from Nowhere Inc", "offer", "Nowhere Inc"),
    ("Beta Corp rejected me", "rejected", "Beta Corp"),
    ("Acme rejected me for the platform job", "rejected", "Acme"),
    ("rejected by Beta", "rejected", "Beta"),
    ("Beta turned down my application", "rejected", "Beta"),
    ("no response from Delta", "no_response", "Delta"),
    ("never heard back from Delta", "no_response", "Delta"),
    ("I haven't heard anything back from Delta", "no_response", "Delta"),
    ("didn't hear back from Delta", "no_response", "Delta"),
    ("still no reply from Delta.", "no_response", "Delta"),
    ("Acme ghosted me", "no_response", "Acme"),
])
def test_an_outcome_phrase_is_recognised_with_the_company(goal, outcome, hint):
    assert jo.parse_outcome_request(goal) == {"action": "outcome", "outcome": outcome, "hint": hint}


@pytest.mark.parametrize("goal,lists", [
    ("how are my applications doing", False), ("how is my job search going?", False),
    ("which resume works best?", False), ("job application report", False),
    ("what have I applied to", True), ("show me my job applications", True),
])
def test_a_report_request_is_recognised(goal, lists):
    assert jo.parse_outcome_request(goal) == {"action": "report", "list": lists}


@pytest.mark.parametrize("goal", [
    "they replied",                      # a pronoun is not a company
    "no response",                       # nothing to attach it to
    "from Delta",
    "I applied to Acme",                 # that is Phase 1/3's sentence, not an outcome
    "I submitted it",
    "find new jobs",
    "apply to https://boards.greenhouse.io/x/jobs/1",
    "restart den-pc",
    "what's the weather",
    "",
    "Acme replied " + "x" * 200,         # an essay is not an outcome
])
def test_everything_else_is_left_to_the_other_paths(goal):
    assert jo.parse_outcome_request(goal) is None


def test_compile_is_memory_only_so_it_needs_no_host_tool():
    wf = jo.compile_job_outcomes("Acme replied", set())
    assert wf and wf["workflow"] == "job.outcomes" and wf["terminal"] is True
    assert wf["steps"][0]["tool"] == "__job_outcomes__"
    assert jo.compile_job_outcomes("restart den-pc", {"remote_restart"}) is None


# ----------------------------------------------------------------------------- recording and attributing
def test_an_outcome_goes_to_the_most_recent_applied_row_for_that_company(tmp_path):
    db = tmp_path / "m.db"
    ids = _seed(db, SIX)
    r = jo.record_outcome(db, "acme", "replied")
    assert r["ok"] and r["app_id"] == ids[0] and r["resume"] == "resume_a.pdf"     # the aborted Acme row is skipped
    assert "Acme" in r["message"] and "they replied" in r["message"]
    rows = jo.applied(db)
    assert len(rows) == 6 and all(x["status"] != "aborted" for x in rows)
    acme = next(x for x in rows if x["company"] == "Acme")
    assert acme["best"] == "replied" and acme["latest"] == "replied"


def test_the_ladder_keeps_the_best_rung_but_records_every_event(tmp_path):
    db = tmp_path / "m.db"
    _seed(db, SIX)
    jo.record_outcome(db, "Gamma", "replied")
    jo.record_outcome(db, "Gamma", "interview")
    jo.record_outcome(db, "Gamma", "rejected")   # rejected after an interview: still reached an interview
    g = next(x for x in jo.applied(db) if x["company"] == "Gamma")
    assert [e["outcome"] for e in g["events"]] == ["replied", "interview", "rejected"]
    assert g["best"] == "interview" and g["latest"] == "rejected"


def test_a_hint_that_matches_nothing_is_a_question_not_a_guess(tmp_path):
    db = tmp_path / "m.db"
    _seed(db, SIX)
    r = jo.record_outcome(db, "Nowhere Inc", "offer")
    assert r["ok"] is False and "couldn't match" in r["message"] and "Acme" in r["message"]
    with sqlite_conn.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM job_outcomes").fetchone()[0] == 0


def test_a_trailing_phrase_still_finds_the_company(tmp_path):
    db = tmp_path / "m.db"
    _seed(db, SIX)
    assert jo.record_outcome(db, "Acme recruiter", "replied")["company"] == "Acme"
    assert jo.record_outcome(db, "site reliability", "interview")["company"] == "Delta"   # by title


def test_with_nothing_applied_the_answer_says_so(tmp_path):
    db = tmp_path / "m.db"
    r = jo.record_outcome(db, "Acme", "replied")
    assert r["ok"] is False and "no applications" in r["message"]
    assert "haven't applied" in jo.render_report(jo.report(db))


def test_an_unknown_outcome_is_refused():
    assert jo.record_outcome(":memory:", "Acme", "maybe")["ok"] is False


# ----------------------------------------------------------------------------- the report
def _six_with_outcomes(db):
    _seed(db, SIX)
    jo.record_outcome(db, "Acme", "replied")
    jo.record_outcome(db, "Gamma", "interview")
    jo.record_outcome(db, "Epsilon", "replied")
    jo.record_outcome(db, "Beta Corp", "rejected")


def test_the_report_counts_the_funnel_and_the_reply_rate_per_resume(tmp_path):
    db = tmp_path / "m.db"
    _six_with_outcomes(db)
    rep = jo.report(db)
    assert rep["total"] == 6 and rep["waiting"] == 2
    assert rep["funnel"] == {"no_response": 0, "rejected": 1, "replied": 2, "interview": 1, "offer": 0}
    assert rep["reply_rate"] == pytest.approx(0.5)
    assert rep["by_resume"]["resume_a.pdf"]["rate"] == 1.0 and rep["by_resume"]["resume_b.pdf"]["rate"] == 0.0
    text = jo.render_report(rep)
    assert "6 application(s): 3 got a reply (50%)" in text
    assert "Lead with resume_a.pdf: 100% reply rate over 3 applications, vs 0% for resume_b.pdf" in text


def test_the_resume_recommendation_waits_for_enough_applications(tmp_path):
    db = tmp_path / "m.db"
    _seed(db, SIX[:2])
    jo.record_outcome(db, "Acme", "replied")
    recs = jo.report(db)["recommendations"]
    assert any("Too few" in r for r in recs)
    assert not any("Lead with" in r for r in recs)


def test_no_clear_winner_is_said_plainly(tmp_path):
    db = tmp_path / "m.db"
    _seed(db, SIX)
    jo.record_outcome(db, "Acme", "replied")
    jo.record_outcome(db, "Beta Corp", "replied")
    recs = jo.report(db)["recommendations"]
    assert any("No resume is clearly beating" in r for r in recs)


def test_silence_past_the_bar_earns_a_nudge_and_the_list_shows_every_application(tmp_path):
    db = tmp_path / "m.db"
    _six_with_outcomes(db)
    with sqlite_conn.connect(db) as conn:      # Delta applied 20 days ago, Zeta yesterday
        conn.execute("UPDATE job_applications SET created_at='2026-09-01T00:00:00Z' WHERE company='Delta'")
    rep = jo.report(db)
    assert [r["company"] for r in rep["silent"]] == ["Delta"]
    text = jo.render_report(rep, list_all=True)
    assert 'No word from Delta (Site Reliability Engineer) in' in text and '"no response from Delta"' in text
    assert "Applications:" in text and "Zeta — Backend Engineer [resume_b.pdf]: waiting" in text
    assert "Staff Engineer" not in text                       # the aborted one is not an application


def test_the_fit_bucket_comes_from_the_discovery_score(tmp_path):
    db = tmp_path / "m.db"
    _six_with_outcomes(db)
    with sqlite_conn.connect(db) as conn:
        for co, score in (("acme", 85), ("gamma", 90), ("epsilon", 75), ("betacorp", 40), ("delta", 30), ("zeta", 35)):
            url = conn.execute("SELECT url_norm FROM job_applications WHERE url_norm LIKE ? AND status LIKE 'submitted%'", (f"%/{co}/%",)).fetchone()[0]
            conn.execute("INSERT INTO job_candidates(url, url_norm, company, title, score, status) VALUES(?,?,?,?,?,?)", (url, url, co, "x", score, "applied"))
    rep = jo.report(db)
    assert rep["by_fit"]["strong fit"]["apps"] == 3 and rep["by_fit"]["strong fit"]["rate"] == 1.0
    assert rep["by_fit"]["weaker fit"]["apps"] == 3 and rep["by_fit"]["weaker fit"]["rate"] == 0.0
    assert any("fit score is earning its keep" in r for r in rep["recommendations"])


# ----------------------------------------------------------------------------- feedback into phases 1-3
def test_resume_priors_favor_the_resume_that_gets_replies_only_once_both_have_enough(tmp_path):
    db = tmp_path / "m.db"
    assert jo.resume_priors(db) == {}
    _six_with_outcomes(db)
    priors = jo.resume_priors(db)
    assert priors["resume_a.pdf"] > 0 > priors["resume_b.pdf"]
    assert priors["resume_a.pdf"] == pytest.approx(1.5) and priors["resume_b.pdf"] == pytest.approx(-1.5)


def test_choose_resume_lets_the_prior_settle_a_close_call_but_not_override_coverage():
    hits = [{"source_path": "C:/x/resume_a.pdf", "filename": "resume_a.pdf", "covered": 3},
            {"source_path": "C:/x/resume_b.pdf", "filename": "resume_b.pdf", "covered": 3}]
    assert ja.choose_resume(hits, "", {"resume_a.pdf": 1.5, "resume_b.pdf": -1.5}) == "C:/x/resume_a.pdf"
    assert ja.choose_resume(hits, "", {"resume_a.pdf": -1.5, "resume_b.pdf": 1.5}) == "C:/x/resume_b.pdf"
    assert ja.choose_resume(hits, "") in ("C:/x/resume_a.pdf", "C:/x/resume_b.pdf")     # no priors: unchanged
    far = [{"source_path": "C:/x/resume_a.pdf", "filename": "resume_a.pdf", "covered": 1},
           {"source_path": "C:/x/resume_b.pdf", "filename": "resume_b.pdf", "covered": 9}]
    assert ja.choose_resume(far, "", {"resume_a.pdf": 1.5, "resume_b.pdf": -1.5}) == "C:/x/resume_b.pdf"


def test_outcomes_move_the_taste_weights_by_title_words_only(tmp_path):
    db = tmp_path / "m.db"
    _seed(db, SIX)
    jo.record_outcome(db, "Acme", "replied")        # +1 platform, engineer, senior? (senior is a stop word)
    jo.record_outcome(db, "Gamma", "interview")     # +2 platform, engineer
    jo.record_outcome(db, "Beta Corp", "rejected")  # -1 data, engineer
    taste = jd._taste(db)
    assert taste["platform"] == (3, 0) and taste["engineer"] == (3, 1) and taste["data"] == (0, 1)
    assert not any(t.startswith(("remote:", "loc:")) for t in taste)   # an application's title says nothing about location


def test_learn_terms_is_what_learn_uses_too(tmp_path):
    db = tmp_path / "m.db"
    jd.learn(db, {"title": "Platform Engineer", "remote": True}, approved=True)
    jd.learn_terms(db, ["platform"], -2)
    jd.learn_terms(db, ["platform"], 0)             # no-op
    assert jd._taste(db)["platform"] == (1, 2) and jd._taste(db)["remote:yes"] == (1, 0)


# ----------------------------------------------------------------------------- the step, and the wiring
class _Ports:
    def __init__(self, db):
        self.db_path = str(db)


def test_run_step_reports_and_records(tmp_path):
    db = tmp_path / "m.db"
    _six_with_outcomes(db)
    out = asyncio.run(jo.run_step({"args": {"action": "report", "list": True}}, {}, run_id="1", ports=_Ports(db)))
    assert out["ok"] and out["key"] == "job_outcomes" and "6 application(s)" in out["summary"] and "Applications:" in out["summary"]
    assert set(out["public"]) == {"total", "waiting", "funnel", "reply_rate", "recommendations"}
    out = asyncio.run(jo.run_step({"args": {"action": "outcome", "outcome": "offer", "hint": "zeta"}}, {}, run_id="1", ports=_Ports(db)))
    assert out["ok"] and out["public"]["company"] == "Zeta" and "offer for Zeta" in out["summary"]
    out = asyncio.run(jo.run_step({"args": {"action": "outcome", "outcome": "offer", "hint": "nowhere"}}, {}, run_id="1", ports=_Ports(db)))
    assert out["ok"] is False and "couldn't match" in out["summary"]


def test_run_step_without_a_database_says_so():
    class NoDb:
        pass
    out = asyncio.run(jo.run_step({"args": {"action": "report"}}, {}, run_id="1", ports=NoDb()))
    assert out["ok"] is False and "database" in out["summary"]


def test_the_module_is_memory_only():
    """No host tool, no network: the only module-level imports are stdlib + the two job siblings, and
    nothing reaches for ports.execute_tool. Outcomes are the owner's words and the memory DB."""
    import ast
    tree = ast.parse(OUT_SRC)
    imported = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
    assert imported == {"re", "sqlite3", "time", "typing", "job_apply", "job_discovery"}
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert "execute_tool" not in attrs and "chat" not in attrs and "search_docs" not in attrs


def test_the_service_wires_the_fourth_phase():
    src = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
    assert "\nimport job_outcomes" in src
    assert '"__job_outcomes__": job_outcomes.run_step' in src
    assert "job_outcomes.compile_job_outcomes(_og, host_tools_set)" in src
    assert "resume_priors=lambda: job_outcomes.resume_priors(get_memory_db_path())" in src
    assert "job_outcomes.resume_priors(db_path)" in io.open(REPO / "openfist-service" / "job_assist.py", encoding="utf-8").read()
    reg = io.open(REPO / "openfist-service" / "workflow_registry.py", encoding="utf-8").read()
    assert '"job.outcomes"' in reg
    assert "COPY job_outcomes.py /app/job_outcomes.py" in io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()
