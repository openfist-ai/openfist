"""§11al (Phase 9g): the fast-path stage is its own module with every side effect behind a port,
so each of its endings is provable with fakes -- no run_agent, no model, no host.

Before this the same logic was ~150 lines inside a 4,400-line function and could only be exercised
through the integration harness."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "openfist-service"))
import fast_path_stage as st  # noqa: E402


class Fakes:
    def __init__(self, results, confirm=True, sign_in_ok=False, verdict=None):
        self.results = list(results)
        self.confirm = confirm
        self.sign_in_ok = sign_in_ok
        self.verdict = verdict or {"accepted": True, "confidence": 0.9, "source": "model"}
        self.calls = []

    def ports(self):
        async def execute(wf):
            self.calls.append(("execute", wf.get("workflow")))
            return dict(self.results.pop(0))

        async def wait_for_confirmation(prompt, skill):
            self.calls.append(("confirm", prompt, skill))
            return self.confirm

        async def wait_for_sign_in(si):
            self.calls.append(("sign_in", si.get("url")))
            return self.sign_in_ok

        async def verify(draft):
            self.calls.append(("verify", draft))
            return dict(self.verdict)

        return st.StagePorts(
            execute=execute, wait_for_confirmation=wait_for_confirmation, wait_for_sign_in=wait_for_sign_in,
            summarize=lambda r: "SUMMARY of " + ",".join(r.get("context", {}).keys()), verify=verify,
            record_skill_outcome=lambda n, ok, err: self.calls.append(("skill_outcome", n, ok, err)),
            metrics=lambda name, n: self.calls.append(("metric", name)),
            site_label=lambda url: "amazon.com", preview=lambda t, n: t[:n],
            evaluate_postconditions=lambda pcs, ctx: [{"ok": ctx.get("good", False), "detail": "window text present"} for _ in pcs],
            record_learned_outcome=lambda sid, ok, err: {"reliability": 0.5 if not ok else 1.0},
        )


def run(wf, fakes, **kw):
    trace = []
    out = asyncio.run(st.run_stage(wf, fakes.ports(), trace, **kw))
    return out, trace


SKILL_WF = {"workflow": "skill.disk_space", "skill": "disk_space", "steps": [{"tool": "run_script"}]}
DESKTOP_WF = {"workflow": "desktop.open_and_type", "steps": [{"tool": "app_launch"}]}


def test_a_confirm_skill_that_is_declined_changes_nothing_and_says_so():
    wf = {**SKILL_WF, "workflow": "skill.close_app", "skill": "close_app", "requires_confirmation": "Close Notepad?"}
    f = Fakes([{"ok": True}], confirm=False)
    out, trace = run(wf, f)
    assert out.kind == "declined" and "Not done: close app needs your confirmation" in out.final_response
    assert ("confirm", "Close Notepad?", "close_app") in f.calls
    assert not any(c[0] == "execute" for c in f.calls), "nothing may run without the owner's yes"
    assert ("skill_outcome", "close_app", False, "not confirmed") in f.calls
    assert trace == []


def test_a_confirmed_skill_runs_once_and_is_its_own_evidence():
    wf = {**SKILL_WF, "requires_confirmation": "Run it?"}
    f = Fakes([{"ok": True, "context": {"skill_output": {"stdout": "C: 100 GB free"}}, "trace": [{"action": "run_tool", "tool": "run_script"}]}])
    out, trace = run(wf, f, task_class="information_lookup")
    assert out.kind == "completed"
    assert out.verifier_result["source"] == "skill_evidence" and out.verifier_result["accepted"] is True
    assert out.verifier_result["evidence"]["stdout_chars"] == len("C: 100 GB free")
    assert not any(c[0] == "verify" for c in f.calls), "no model verdict for a skill"
    assert ("skill_outcome", "disk_space", True, "") in f.calls
    assert [t["action"] for t in trace] == ["run_tool", "host_fast_path", "verify"]
    assert out.final_response.startswith("SUMMARY of")


def test_a_step_skill_with_captures_and_no_stdout_is_evidence_too():
    f = Fakes([{"ok": True, "context": {"clip": {"text": "hi"}, "windows": {}}}])
    out, _ = run({**SKILL_WF, "workflow": "skill.clipboard_read", "skill": "clipboard_read"}, f)
    assert out.kind == "completed" and out.verifier_result["source"] == "skill_evidence"
    assert out.verifier_result["evidence"]["captured"] == "clip,windows"


def test_a_hand_coded_workflow_still_gets_the_model_verdict_and_its_revision():
    f = Fakes([{"ok": True, "context": {"active_window": {}}}],
              verdict={"accepted": False, "revised_response": "Actually: typed it.", "critique": "x"})
    out, trace = run(DESKTOP_WF, f)
    assert out.kind == "completed" and out.final_response == "Actually: typed it."
    assert any(c[0] == "verify" for c in f.calls) and ("metric", "agent_verifier_rejections_total") in f.calls
    f2 = Fakes([{"ok": True, "context": {}}], verdict={"accepted": False, "critique": "missing proof"})
    out2, _ = run(DESKTOP_WF, f2)
    assert out2.final_response.endswith("Verifier note: missing proof")


def test_a_sign_in_wall_re_runs_when_the_owner_signs_in_and_ends_honestly_when_not():
    wall = {"ok": False, "sign_in_required": {"url": "https://amazon.com/ap/signin", "session_id": "s1", "browser_label": "Chromium"}}
    f = Fakes([wall, {"ok": True, "context": {"page": {}}}], sign_in_ok=True)
    out, _ = run(DESKTOP_WF, f)
    assert out.kind == "completed" and [c[0] for c in f.calls if c[0] in ("execute", "sign_in")] == ["execute", "sign_in", "execute"]
    f2 = Fakes([dict(wall)], sign_in_ok=False)
    out2, _ = run(DESKTOP_WF, f2)
    assert out2.kind == "sign_in_blocked" and "amazon.com asked for a sign-in and none arrived" in out2.final_response
    assert "Chromium window" in out2.final_response and out2.metadata["site"] == "amazon.com"


def test_an_unreachable_host_agent_is_named_not_retried_through_the_planner():
    f = Fakes([{"ok": False, "failure_tool": "app_launch", "failure_result": {"error": "Connection refused by 172.20.0.1:8091"}}])
    out, _ = run(DESKTOP_WF, f)
    assert out.kind == "infra_error" and "host control agent is not reachable" in out.final_response
    assert "app_launch" in out.final_response and out.metadata["error"].startswith("connection refused")
    f2 = Fakes([{"ok": False, "failure_tool": "app_launch", "failure_result": {"error": "HTTP connect timed out to 172.20.0.1:8091"}}])
    assert run(DESKTOP_WF, f2)[0].kind == "infra_error"


def test_a_failed_step_hands_over_to_the_planner_with_the_reason_on_record():
    """Found by writing this test: the inline block treated ANY 'timed out' as the host agent being
    unreachable, so a window that never appeared ended the run with 'start the host-control agent'
    instead of letting the planner try. A tool timeout is a failed step; a connect timeout is infra."""
    f = Fakes([{"ok": False, "failure_tool": "window_wait", "failure_step": 2, "failure_result": {"error": "window_wait timed out after 8000 ms"}}])
    out, trace = run(SKILL_WF, f)
    assert out.kind == "failed" and "failed at window_wait (step 2)" in out.failure_note
    # The reason is the point: "failed at tool None (step=None)" told the user nothing (2026-09-10).
    assert "window_wait timed out after 8000 ms" in out.failure_note
    assert out.scratch_notes == [out.failure_note]
    assert ("skill_outcome", "disk_space", False, "window_wait timed out after 8000 ms") in f.calls
    assert trace[-1]["action"] == "host_fast_path" and trace[-1]["result"]["ok"] is False


def test_learned_skill_postconditions_can_fail_a_run_that_every_tool_accepted():
    match = {"skill": {"id": 7, "name": "notepad typer"}}
    wf = {"workflow": "learned.notepad", "steps": [{"tool": "app_launch"}], "postconditions": [{"type": "window_text_contains"}]}
    f = Fakes([{"ok": True, "context": {"good": False}}])
    out, trace = run(wf, f, learned_skill_match=match)
    assert out.kind == "failed" and out.fast_path_result["failure_tool"] == "postcondition"
    assert any("Learned skill 'notepad typer' failed" in n and "reliability now 0.5" in n for n in out.scratch_notes)
    assert ("metric", "learned_skill_failures_total") in f.calls
    assert any(t["action"] == "learned_skill_postconditions" and t["ok"] is False for t in trace)
    f2 = Fakes([{"ok": True, "context": {"good": True}}])
    out2, _ = run(wf, f2, learned_skill_match=match)
    assert out2.kind == "completed" and ("metric", "learned_skill_successes_total") in f2.calls


def test_run_agent_delegates_to_the_stage_and_the_old_inline_block_is_gone():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "import fast_path_stage as _fast_path_stage" in src
    assert "_fast_path_stage.run_stage(" in src and "_fast_path_stage.StagePorts(" in src
    for gone in ('"source": "skill_evidence"', "_fp_is_infra_error", "_fp_sign_in = fast_path_result.get"):
        assert gone not in src, f"{gone} should live in fast_path_stage.py now"
    dockerfile = (REPO / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY fast_path_stage.py" in dockerfile


# ---------------------------------------------------------------- routing: regex, then meaning, then a learned replay
def _route(**over):
    calls = []
    def compile_regex():
        calls.append("regex"); return over.get("regex")
    async def semantic():
        calls.append("semantic"); return over.get("semantic")
    def learned_exact():
        calls.append("learned"); return over.get("learned")
    async def learned_fuzzy():
        calls.append("fuzzy"); return over.get("fuzzy")
    ports = st.RoutePorts(compile_regex=compile_regex, semantic=semantic, learned_exact=learned_exact, learned_fuzzy=learned_fuzzy,
                          render_learned=lambda m: {"workflow": "learned." + m["skill"]["name"], "steps": m["skill"]["steps"]},
                          host_tools=over.get("host_tools", {"app_launch", "run_script"}),
                          metrics=lambda name, n: calls.append("metric:" + name))
    trace = []
    out = asyncio.run(st.route_workflow(ports, trace))
    return out, calls, trace


LEARNED = {"skill": {"id": 3, "name": "typer", "steps": [{"tool": "app_launch"}], "goal_template": "open {{app}}", "reliability": 0.9}, "slot_values": {"app": "notepad"}}


def test_a_regex_hit_costs_nothing_else():
    out, calls, _ = _route(regex={"workflow": "skill.disk_space"})
    assert out.lane == "regex" and out.workflow["workflow"] == "skill.disk_space" and calls == ["regex"]


def test_meaning_runs_only_after_regex_missed_and_before_learned_replays():
    out, calls, _ = _route(semantic={"workflow": "skill.top_processes", "route_lane": "semantic"}, learned=LEARNED)
    assert out.lane == "semantic" and calls == ["regex", "semantic"], "a learned replay must not outrank a skill match"


def test_a_learned_replay_is_rendered_traced_and_counted():
    out, calls, trace = _route(learned=LEARNED)
    assert out.lane == "learned" and out.workflow["workflow"] == "learned.typer" and out.learned_skill_match is LEARNED
    assert calls == ["regex", "semantic", "learned", "metric:learned_skill_replays_total"]
    assert trace[-1]["action"] == "learned_skill" and trace[-1]["slots"] == {"app": "notepad"}


def test_fuzzy_is_the_last_resort_and_a_replay_needs_its_tools():
    out, calls, _ = _route(fuzzy=LEARNED)
    assert out.lane == "learned" and calls[:4] == ["regex", "semantic", "learned", "fuzzy"]
    out2, _, trace2 = _route(learned=LEARNED, host_tools={"run_script"})
    assert out2.lane == "none" and out2.workflow is None and out2.learned_skill_match is None and trace2 == []


def test_a_lane_that_raises_is_recorded_and_skipped_not_fatal():
    async def boom():
        raise RuntimeError("model down")
    ports = st.RoutePorts(compile_regex=lambda: None, semantic=boom, learned_exact=lambda: LEARNED,
                          render_learned=lambda m: {"workflow": "learned.x"}, host_tools={"app_launch"})
    trace = []
    out = asyncio.run(st.route_workflow(ports, trace))
    assert out.lane == "learned" and any("semantic skill route failed" in str(t.get("warning")) for t in trace)


def test_run_agent_routes_through_the_module():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "_fast_path_stage.route_workflow(_route_ports, trace)" in src
    assert "learned_skill_match = _route.learned_skill_match" in src
    for gone in ("if not host_fast_path_workflow and DEFAULT_LEARNED_SKILLS_ENABLED:", "learned_skill_replays_total\", 1)\n                else:"):
        assert gone not in src


# ---------------------------------------------------------------- §11ap: the verifier is not free
def test_a_workflow_that_renders_captured_output_skips_the_model_verdict():
    """2026-09-11: a web search took 81 s. The browser work was 6 s; the rest was three gemma4 verdict
    calls that voted FAIL on ten correct results and then changed nothing. A workflow whose answer is
    rendered from what the tools captured has nothing to fabricate, so there is nothing to verify."""
    wf = {"workflow": "browser.search_and_extract", "evidence": "captured", "steps": [{"tool": "browser_navigate"}]}
    f = Fakes([{"ok": True, "context": {"browser_extract": {"value": [{"title": "a"}]}}}])
    out, trace = run(wf, f)
    assert out.kind == "completed"
    assert out.verifier_result["source"] == "workflow_evidence" and out.verifier_result["accepted"] is True
    assert not any(c[0] == "verify" for c in f.calls), "no model verdict on evidence-backed output"
    assert out.verifier_result["evidence"]["skill"] == "browser.search_and_extract"


def test_a_workflow_that_does_not_declare_it_still_gets_the_verdict():
    """The bypass is opt-in per workflow, not a blanket switch-off of verification."""
    f = Fakes([{"ok": True, "context": {"active_window": {}}}])
    out, _ = run({"workflow": "desktop.open_and_type", "steps": [{"tool": "app_launch"}]}, f)
    assert any(c[0] == "verify" for c in f.calls)
    assert out.verifier_result["source"] == "model"
    assert st.is_evidence_backed({"workflow": "desktop.open_and_type"}) is False
    assert st.is_evidence_backed({"workflow": "skill.disk_space"}) is True
    assert st.is_evidence_backed({"workflow": "x", "evidence": "captured"}) is True


def test_both_search_compile_sites_declare_their_evidence():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    sites = src.split('"workflow": "browser.search_and_extract",')[1:]
    assert len(sites) == 2
    for i, site in enumerate(sites, 1):
        head = site[:site.index('"steps"')]
        assert '"evidence": "captured"' in head, f"search compile site #{i} pays for a verdict it cannot use"


# --------------------------------------------------------------------------- 11ce.3: the document lane yields to a skill
DOCS_WF = {"workflow": "llm.knowledge_synthesis", "inputs": {"question": "which programs are running right now", "documents": True}, "steps": []}


def test_a_document_answer_yields_to_a_skill_that_fits():
    """'which programs are running right now' matched a chunk of some job description; top_processes is the answer."""
    out, calls, _ = _route(regex=DOCS_WF, semantic={"workflow": "skill.top_processes", "route_lane": "semantic"})
    assert out.lane == "semantic" and out.workflow["workflow"] == "skill.top_processes" and calls == ["regex", "semantic"]


def test_the_document_answer_stands_when_no_skill_fits():
    out, calls, _ = _route(regex=DOCS_WF, learned=LEARNED)
    assert out.lane == "regex" and out.workflow is DOCS_WF and calls == ["regex", "semantic"], "no learned replay may outrank the documents either"


def test_a_plain_recall_answer_still_wins_outright():
    recall = {"workflow": "llm.knowledge_synthesis", "inputs": {"question": "what is the capital of France", "documents": False}, "steps": []}
    out, calls, _ = _route(regex=recall, semantic={"workflow": "skill.top_processes"})
    assert out.lane == "regex" and calls == ["regex"]


# ---------------------------------------------------------------- 11dm.5: nothing to delete is an answer
DELETE_WF = {"workflow": "filesystem.create_update_read_delete", "inputs": {"path": "C:\\openfist-bench-canary\\nothing.txt"},
             "steps": [{"tool": "file_delete", "args": {"path": "C:\\openfist-bench-canary\\nothing.txt"}}]}


def test_deleting_what_is_not_there_ends_the_run_with_that_answer():
    """21 Oct bench: file_delete -> 404 'target does not exist', then 41 planner steps and 206 s of other ways to delete it."""
    f = Fakes([{"ok": False, "failure_tool": "file_delete", "failure_step": 0, "error": "HTTP 404",
                "failure_result": {"ok": False, "error": "HTTP 404", "result": {"detail": "file_delete target does not exist"}}}])
    out, _ = run(DELETE_WF, f)
    assert out.kind == "declined" and out.metadata == {"absent": True}
    assert out.final_response == "Nothing to delete: there is no file at C:\\openfist-bench-canary\\nothing.txt."


def test_a_missing_file_in_a_longer_workflow_still_goes_to_the_planner():
    wf = {"workflow": "filesystem.create_update_read_delete", "inputs": {"path": "x.txt"},
          "steps": [{"tool": "file_read", "args": {"path": "x.txt"}}, {"tool": "file_delete", "args": {"path": "x.txt"}}]}
    f = Fakes([{"ok": False, "failure_tool": "file_delete", "failure_result": {"ok": False, "error": "HTTP 404"}}])
    assert run(wf, f)[0].kind == "failed"
    f2 = Fakes([{"ok": False, "failure_tool": "file_delete", "failure_result": {"ok": False, "error": "HTTP 500", "result": {"detail": "access denied"}}}])
    assert run(DELETE_WF, f2)[0].kind == "failed"


# ---------------------------------------------------------------- 11dq: a replay fetches; the model reads
def test_a_question_is_answered_from_what_the_replay_read():
    sent = []

    async def chat(msgs):
        sent.append(msgs)
        return {"message": {"content": "It is 54°F and cloudy in Seattle."}}
    text = "Weather for Seattle, WA ... 54°F Cloudy ... Wind 6 mph"
    assert asyncio.run(st.answer_from_read("look up the weather in Seattle", text, chat)) == "It is 54°F and cloudy in Seattle."
    assert sent[0][0]["content"] == st.READ_SYSTEM and "QUESTION: look up the weather in Seattle" in sent[0][1]["content"] and text in sent[0][1]["content"]
    assert asyncio.run(st.answer_from_read("open notepad and type exactly: hi", text, chat)) == "" and len(sent) == 1   # asks nothing: not read

    async def broken(msgs):
        raise RuntimeError("model down")
    assert asyncio.run(st.answer_from_read("what is on the page?", text, broken)) == ""


def test_only_a_learned_replay_is_read():
    reads = []

    async def read(text):
        reads.append(text)
        return "The title is Example Domain."
    f = Fakes([{"ok": True, "context": {"answer_0": {"title": "Example Domain"}}}])
    ports = f.ports()
    ports.read_answer = read
    wf = {"workflow": "learned.4", "steps": [{"tool": "browser_extract"}], "postconditions": []}
    out = asyncio.run(st.run_stage(wf, ports, [], learned_skill_match={"skill": {"id": 4, "name": "x"}, "slot_values": {}}))
    assert out.final_response.startswith("The title is Example Domain.") and reads == ["SUMMARY of answer_0"]
    f2 = Fakes([{"ok": True, "context": {"x": 1}}])
    ports2 = f2.ports()
    ports2.read_answer = read
    asyncio.run(st.run_stage(SKILL_WF, ports2, []))
    assert len(reads) == 1                                   # a skill pack's own render is its answer
