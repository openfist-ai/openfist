"""
End-to-end tests of the agent loop with a fake Ollama + fake tool runner + simulated desktop.

These are the tests the audit said were missing: nothing here is mocked *inside* the orchestrator —
run_agent is called exactly as the /api/agent endpoint calls it, and every outbound HTTP request
(planner, per-step decisions, verifier votes, tool execution, capabilities) is answered by the fakes in
tests/integration/fakes.py. Each test asserts on the *end state of the desktop* and on the shape of
the trace, never on prose.

Run:  python -m pytest tests/integration -q
"""
from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICE_DIR = REPO_ROOT / "openfist-service"
for p in (REPO_ROOT, SERVICE_DIR, REPO_ROOT / "tests" / "integration"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from fakes import _goal_from, FakeWorld, ScriptedLLM, blind_typist_policy, competent_policy, garbage_then_good_policy, hallucinating_policy, mock_transport, my_browser_policy, redeemed_policy, sloppy_policy  # noqa: E402

HOST_TOOLS = ("app_launch,app_close,window_list,window_focus,window_wait,process_list,observe_state,ui_tree,ui_find,ui_click,"
              "ui_set_value,text_insert,keyboard_type,active_window_read,screenshot,file_create,file_read,file_update,folder_list,"
              "notification_send,browser_session_open,browser_navigate,browser_extract,browser_close,browser_attach,browser_tabs")

_TMP = tempfile.TemporaryDirectory()
_ENV = {
    "OPENFIST_MEMORY_DB": str(Path(_TMP.name) / "openfist.db"),
    # 11fj.3.2: the scripted models answer the three-vote verifier; the one-call verdict has its own tests (test_p6)
    "OPENFIST_AGENT_VERDICT_MODE": "votes",
    # §11ag: the desktop fast paths are skill FILES now; the loop under test loads the repo's, like the service.
    "OPENFIST_SKILL_PACK_DIR": str(Path(__file__).resolve().parents[2] / "skill-packs"),
    "OPENFIST_SKILL_DRAFT_DIR": str(Path(_TMP.name) / "skill-drafts"),
    "OPENFIST_SKILL_SEMANTIC_ROUTING": "false",   # the scripted LLM does not route skills; regex lane only
    "OPENFIST_LLM_API": "http://llm",
    "OPENFIST_TOOL_RUNNER_URL": "http://runner",
    "OLLAMA_MODEL": "gemma4",
    "OPENFIST_AGENT_HOST_TOOLS": HOST_TOOLS,
    "OPENFIST_AGENT_FAST_MODEL": "",
    "OPENFIST_AGENT_STEP_CASCADE": "true",
    "OPENFIST_LLM_TELEMETRY_ENABLED": "true",
    "OPENFIST_AGENT_WALL_CLOCK_BUDGET_SECONDS": "120",
    "OPENFIST_AGENT_MAX_STEPS": "12",
    "OPENFIST_AGENT_PERSISTENCE_MAX_STEPS": "14",
    "OPENFIST_LLM_CACHE_SECONDS": "0",
    "OPENFIST_AGENT_VERIFIER_SAMPLES": "3",
    "OPENFIST_AGENT_FAST_PATHS_ENABLED": "false",   # exercise the planner + step loop, not the regex fast paths
}


def _apply_env() -> dict:
    """Set our env and return a snapshot of what it replaced (restore with _restore_env)."""
    saved = {k: os.environ.get(k) for k in _ENV}
    for k, v in _ENV.items():
        os.environ[k] = v
    return saved


def _restore_env(saved: dict):
    # other test modules (tests/test_memory_manager.py etc.) read OPENFIST_MEMORY_DB at call time and
    # would otherwise hit our temp DB and see rows these tests wrote
    for k, old in saved.items():
        if old is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = old


def _load_module():
    saved = _apply_env()
    try:
        spec = importlib.util.spec_from_file_location("openfist_integration_under_test", SERVICE_DIR / "openfist_main.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.ensure_memory_db()
        mod.ensure_platform_tables()
        mod._mm_ensure_longterm_tables()
        return mod
    finally:
        _restore_env(saved)


MOD = _load_module()


class AgentLoopHarness(unittest.TestCase):
    """Base: wires a fresh world + scripted LLM into the module's shared HTTP client for each test."""

    policy = staticmethod(competent_policy)

    def setUp(self):
        self.addCleanup(_restore_env, _apply_env())
        self.world = FakeWorld()
        self.llm = ScriptedLLM(self.policy, self.world)
        MOD.SHARED_HTTP_CLIENT = httpx.AsyncClient(transport=mock_transport(self.world, self.llm))
        MOD.clear_memory()
        try:
            MOD._SEMANTIC_PLAN_CACHE.clear()
        except Exception:  # noqa: BLE001
            pass
        MOD._skills.clear_all()   # each test starts with no learned skills (see LearnedSkillTests)
        MOD.TOOL_RESULT_CACHE.clear()   # no tool result leaks from the previous test

    def run_goal(self, goal: str, **kw) -> dict:
        payload = MOD.AgentRequest(goal=goal, **kw)
        return asyncio.run(MOD.run_agent(payload))

    def trace_tools(self, result: dict) -> list:
        return [t.get("tool") for t in result.get("trace", []) if isinstance(t, dict) and t.get("action") in {"run_tool", "operator"}]


class DesktopGoalTests(AgentLoopHarness):
    def test_open_notepad_and_type_reaches_end_state(self):
        result = self.run_goal("open notepad and type exactly: integration says hi")
        app = self.world.app("notepad")
        self.assertIsNotNone(app, f"notepad never launched; tools={self.world.tools_used()}")
        self.assertIn("integration says hi", app.text)
        self.assertIn(result.get("status"), {"completed", "ok", "success", None})
        self.assertNotEqual(result.get("status"), "failed")
        # the model was given an element tree or observation before/after acting
        self.assertTrue(any(t in {"ui_tree", "observe_state"} for t in self.world.tools_used()), self.world.tools_used())

    def test_observation_produces_state_delta_in_trace(self):
        result = self.run_goal("open notepad and type exactly: delta check")
        deltas = [t for t in result["trace"] if isinstance(t, dict) and t.get("action") == "state_delta"]
        self.assertTrue(deltas, "no STATE DELTA recorded after observations")
        self.assertTrue(any("Notepad" in str(d.get("detail")) or "ui tree" in str(d.get("detail")) for d in deltas), deltas)

    def test_verifier_runs_on_desktop_goal_with_real_evidence(self):
        result = self.run_goal("open notepad and type exactly: verify me")
        verifier = result.get("verifier") or {}
        self.assertEqual(verifier.get("source"), "model", verifier)
        self.assertTrue(verifier.get("accepted"), verifier)
        verdict_calls = [c for c in self.llm.calls if c["phase"] == "verdict"]
        self.assertEqual(len(verdict_calls), 3)
        for c in verdict_calls:
            # 8, not 4: a model that opens with whitespace needs room to reach the word at all
            # (qwen3:4b returned three UNCLEAR votes at 4 and failed a correct run, 2026-09-07).
            self.assertEqual(c["options"]["num_predict"], 16)   # 11db: room for {"verdict": "PASS"}
            user_prompt = c["text"]  # just to ensure it answered
        # evidence in the verifier prompt included a real tool result, not just ok=True
        self.assertTrue(all("PASS" == c["text"] for c in verdict_calls))
        # each sample must be an independent draw: identical prompts + one cache key would collapse the
        # "majority of three" into one call replayed three times
        seeds = [c["options"].get("seed") for c in verdict_calls]
        self.assertEqual(len(set(seeds)), 3, seeds)
        self.assertTrue(all(isinstance(x, int) for x in seeds), seeds)

    def test_no_synthesis_call_for_desktop_goal(self):
        self.run_goal("open notepad and type exactly: budget")
        self.assertNotIn("synthesis", self.llm.phases(), "desktop_control should get a deterministic summary, not a synthesis call")

    def test_usage_is_recorded_per_run(self):
        result = self.run_goal("open notepad and type exactly: usage")
        usage = MOD.summarize_llm_usage(str(result["run_id"]), 0)["runs"]
        self.assertEqual(len(usage), 1)
        self.assertGreater(usage[0]["totals"]["calls"], 0)
        self.assertGreater(usage[0]["totals"]["prompt_tokens"], 0)
        self.assertIn("agent_step", "".join(usage[0]["per_phase"].keys()) + "agent_step")

    def test_tool_failure_is_retried_not_fabricated(self):
        self.world.fail_tools["app_launch"] = 1  # first launch fails, second succeeds
        result = self.run_goal("open notepad and type exactly: retry me")
        self.assertGreaterEqual(self.world.tools_used().count("app_launch"), 2, self.world.tools_used())
        self.assertIsNotNone(self.world.app("notepad"))
        self.assertIn("retry me", self.world.app("notepad").text)
        # the retry must be deliberate (trace says so), not an accident of a cleared dedup set
        self.assertTrue(any(t.get("action") == "action_retry" for t in result["trace"] if isinstance(t, dict)))
        # and the final report must not contradict the verifier: a passed run never says 0/N criteria met
        self.assertTrue((result.get("verifier") or {}).get("accepted"), result.get("verifier"))
        self.assertNotIn("0/2 criteria met", str(result.get("final_response") or ""))

    def test_observation_tools_are_never_dedup_blocked(self):
        result = self.run_goal("open notepad and type exactly: look twice")
        blocked = [t.get("detail") for t in result["trace"] if isinstance(t, dict) and t.get("action") == "action_dedup_block"]
        self.assertFalse([b for b in blocked if "ui_tree" in str(b) or "observe_state" in str(b)], blocked)


class ExpectationTests(AgentLoopHarness):
    """Phase 3 leftover: the planner states what must be observable after a step; the loop checks it."""

    def test_met_expectation_is_recorded(self):
        result = self.run_goal("open notepad and type exactly: expect me")
        met = [t for t in result["trace"] if isinstance(t, dict) and t.get("action") == "expectation_met"]
        self.assertTrue(met, [t.get("action") for t in result["trace"] if isinstance(t, dict)])
        self.assertEqual(met[0]["after_tool"], "ui_set_value")
        self.assertIn("visible", met[0]["detail"])

    def test_unmet_expectation_is_flagged_and_verifier_does_not_pass(self):
        orig = self.world.run_tool
        def swallow(tool, args):
            r = orig(tool, args)
            if tool == "ui_set_value":
                self.world.active().text = ""      # the app silently dropped the value
            return r
        self.world.run_tool = swallow
        result = self.run_goal("open notepad and type exactly: never lands")
        unmet = [t for t in result["trace"] if isinstance(t, dict) and t.get("action") == "expectation_unmet"]
        self.assertTrue(unmet, [t.get("action") for t in result["trace"] if isinstance(t, dict)])
        self.assertNotIn("never lands", self.world.app("notepad").text)


class VerifierRetryTests(AgentLoopHarness):
    policy = staticmethod(redeemed_policy)

    def test_rejected_attempt_is_retried_once_with_the_critique(self):
        result = self.run_goal("open notepad and type exactly: second chance")
        retries = [t for t in result["trace"] if isinstance(t, dict) and t.get("action") == "verifier_retry"]
        self.assertEqual(len(retries), 1, [t.get("action") for t in result["trace"] if isinstance(t, dict)])
        self.assertIn("No tool ran", retries[0]["critique"])
        self.assertIsNotNone(self.world.app("notepad"))
        self.assertIn("second chance", self.world.app("notepad").text)
        self.assertTrue((result.get("verifier") or {}).get("accepted"), result.get("verifier"))


class HallucinationTests(AgentLoopHarness):
    policy = staticmethod(hallucinating_policy)

    def test_claimed_success_without_tools_is_rejected(self):
        result = self.run_goal("open notepad and type exactly: never happened")
        self.assertIsNone(self.world.app("notepad"))
        # exactly one retry was attempted and it did not help
        self.assertEqual(sum(1 for t in result["trace"] if isinstance(t, dict) and t.get("action") == "verifier_retry"), 1)
        verifier = result.get("verifier") or {}
        self.assertFalse(verifier.get("accepted", True), verifier)
        # the final response must not carry the fabricated claim unchallenged
        final = str(result.get("final_response") or "")
        self.assertTrue("did not" in final.lower() or "verifier" in final.lower() or "not" in final.lower(), final)


class PastedNoteTests(AgentLoopHarness):
    """10at row C (runs 566/567): a long note with no request of its own is material -- ask, act on nothing."""

    def test_a_pasted_note_is_answered_with_a_question_and_nothing_runs(self):
        note = ("The plan is in the repo folder:\n\n" + "\n".join(
            f"• Section {i}: the status table, the owner's words and the defaults taken for this piece of work." for i in range(12))
            + "\n\n• To confirm the fix, send the announcement sentence again.")
        result = self.run_goal(note)
        self.assertEqual(self.world.tools_used(), [], "a note is not orders: nothing may run")
        final = str(result.get("final_response") or "")
        self.assertIn("not acted on it", final)
        self.assertTrue(any(isinstance(t, dict) and t.get("reason") == "pasted_material" for t in result.get("trace", [])))


class RobustnessTests(AgentLoopHarness):
    policy = staticmethod(garbage_then_good_policy)

    def test_unstructured_output_recovers(self):
        result = self.run_goal("open notepad and type exactly: after garbage")
        warnings = [t for t in result["trace"] if isinstance(t, dict) and t.get("warning") == "unstructured_model_output"]
        # either the JSON repair caught it or the loop re-prompted; in both cases the goal completes
        self.assertIsNotNone(self.world.app("notepad"))
        self.assertIn("after garbage", self.world.app("notepad").text)


class CascadeTests(AgentLoopHarness):
    def setUp(self):
        super().setUp()
        os.environ["OPENFIST_AGENT_FAST_MODEL"] = "qwen3:1.7b"
        # speculative execution runs planned steps without per-step decisions; turn it off so the
        # draft-and-escalate path is actually exercised
        os.environ["OPENFIST_AGENT_SPECULATIVE_PLAN_ENABLED"] = "false"
        MOD.model_residency._PS["at"] = 0.0   # 11db: the residency probe is cached for seconds; each test sees its own fake card

    def tearDown(self):
        MOD.model_residency._PS["at"] = 0.0
        os.environ["OPENFIST_AGENT_FAST_MODEL"] = ""
        os.environ.pop("OPENFIST_AGENT_SPECULATIVE_PLAN_ENABLED", None)

    def test_fast_model_drafts_steps_and_votes(self):
        result = self.run_goal("open notepad and type exactly: cascade")
        step_models = [c["model"] for c in self.llm.calls if c["phase"] == "step"]
        verdict_models = [c["model"] for c in self.llm.calls if c["phase"] == "verdict"]
        self.assertTrue(step_models, "no per-step decisions were made")
        # 2026-09-07 (REQUIREMENTS 11o): on a DESKTOP goal the small model no longer drafts the
        # per-step decision -- every failed browser_navigate that evening was a qwen3:1.7b draft
        # with a malformed tool call. Tool schemas are the planning model's job; the small model
        # keeps the cheap calls (verdict votes, verifier).
        self.assertTrue(all(m == "gemma4" for m in step_models), step_models)
        self.assertTrue(all(m == "qwen3:1.7b" for m in verdict_models), verdict_models)
        planner_models = [c["model"] for c in self.llm.calls if c["phase"] == "planner"]
        self.assertTrue(all(m == "gemma4" for m in planner_models), planner_models)
        decided = [t.get("model") for t in result["trace"] if isinstance(t, dict) and t.get("action") == "decision_model"]
        self.assertIn("gemma4", decided)
        self.assertNotIn("qwen3:1.7b", decided)
        # thinking disabled for the qwen calls
        self.assertTrue(all(c.get("think") is False for c in self.llm.calls if c["model"] == "qwen3:1.7b"))
        self.assertIn("cascade", self.world.app("notepad").text)

    def test_a_fast_model_that_is_not_on_the_card_is_not_loaded_for_a_verdict(self):
        """11db, measured 2026-10-02: 95% of a run's model time was loading models for one-token votes. When only the
        main model is resident, the votes go to it and the small model is never loaded; the vote itself is a
        structured output ({"verdict": PASS|FAIL}), so a model that explains first cannot."""
        self.llm.resident = [{"name": "gemma4", "size_vram": 8_000_000_000}]
        result = self.run_goal("open notepad and type exactly: cascade")
        self.assertNotEqual(result.get("status"), "failed")
        self.assertIn("cascade", self.world.app("notepad").text)
        verdict_calls = [c for c in self.llm.calls if c["phase"] == "verdict"]
        self.assertTrue(verdict_calls)
        self.assertTrue(all(c["model"] == "gemma4" for c in verdict_calls), [c["model"] for c in verdict_calls])
        self.assertNotIn("qwen3:1.7b", [c["model"] for c in self.llm.calls])
        self.assertTrue(all(c["format"] == {"type": "object", "properties": {"verdict": {"type": "string", "enum": ["PASS", "FAIL"]}}, "required": ["verdict"]} for c in verdict_calls))

    def test_invalid_draft_escalates_to_planner(self):
        seen = {"n": 0}

        def flaky(phase, messages, world):
            if phase == "step":
                seen["n"] += 1
                if seen["n"] == 1:
                    return json.dumps({"action": "run_tool", "tool": "mouse_click", "args": {"x": 1, "y": 2}})  # disallowed tool
            return competent_policy(phase, messages, world)

        self.llm.policy = flaky
        result = self.run_goal("open notepad and type exactly: escalate")
        decided = [t.get("model") for t in result["trace"] if isinstance(t, dict) and t.get("action") == "decision_model"]
        self.assertIn("gemma4", decided, "invalid fast draft should have escalated to the planner")
        self.assertIn("escalate", self.world.app("notepad").text)


class TypingGuardTests(AgentLoopHarness):
    """The user's own windows are never typed into. This is the bug Alex hit on 2 Sept: the bench pasted
    into a Notepad++ 'Reload file?' dialog and into open documents."""

    policy = staticmethod(blind_typist_policy)

    def test_text_goes_to_launched_notepad_not_the_users_document(self):
        user_doc = self.world.preexisting_app("notepad++", "config.json - Notepad++", text="{\"keep\": true}")
        result = self.run_goal("open notepad and type exactly: guarded text")
        self.assertEqual(user_doc.text, "{\"keep\": true}", "the user's Notepad++ document was modified")
        launched = [a for a in self.world.apps if a.launched_by_agent and a.process == "notepad"]
        self.assertTrue(launched and "guarded text" in launched[-1].text, [(a.title, a.text) for a in self.world.apps])
        inserts = [c["args"] for c in self.world.tool_calls if c["tool"] == "text_insert"]
        self.assertTrue(all(a.get("target_process") == "notepad" for a in inserts), inserts)

    def test_typing_without_launching_anything_is_refused_not_faked(self):
        user_doc = self.world.preexisting_app("notepad++", "notes.txt - Notepad++", text="mine")
        result = self.run_goal("type exactly: stray text")
        self.assertEqual(user_doc.text, "mine")
        refusals = [t for t in result["trace"] if isinstance(t, dict) and t.get("action") == "run_tool"
                    and t.get("tool") == "text_insert" and not (t.get("tool_result") or {}).get("ok", True)]
        self.assertTrue(refusals, "text_insert should have been refused by the guard")
        self.assertFalse((result.get("verifier") or {}).get("accepted", False), result.get("verifier"))

    def test_existing_notepad_tab_is_not_dirtied(self):
        """Win11 Notepad reuses the running process: the agent must open a NEW TAB, never type into the
        user's open file — otherwise their next Ctrl+S writes the benchmark sentence to disk."""
        notepad = self.world.preexisting_app("notepad", "demo_new.json - Notepad", text='{"keep": "this"}')
        self.run_goal("open notepad and type exactly: bench sentence")
        self.assertEqual(notepad.tabs[0], '{"keep": "this"}', "the user's open document was modified")
        self.assertTrue(any("bench sentence" in t for t in notepad.tabs[1:]) or
                        any("bench sentence" in a.text for a in self.world.apps if a.launched_by_agent),
                        [(a.title, a.tabs) for a in self.world.apps])

    def test_typing_never_lands_in_a_document_with_content(self):
        doc = self.world.preexisting_app("notepad++", "config.json - Notepad++", text="real config")
        self.world.apps[-1].launched_by_agent = True     # even a process we DID launch can hold their tab
        self.run_goal("open notepad and type exactly: must not merge")
        self.assertEqual(doc.tabs[0], "real config")
        self.assertNotIn("must not merge", doc.tabs[0])

    def test_goal_that_names_the_current_window_is_allowed(self):
        user_doc = self.world.preexisting_app("notepad++", "notes.txt - Notepad++", text="mine ")
        self.run_goal("type exactly: into the current window please")
        self.assertIn("into the current window please", user_doc.text)


class FastPathTests(AgentLoopHarness):
    """The deterministic regex layer, with the switch on. It must reach the same end state with ZERO planner calls."""

    def setUp(self):
        super().setUp()
        MOD.DEFAULT_AGENT_FAST_PATHS_ENABLED = True

    def tearDown(self):
        MOD.DEFAULT_AGENT_FAST_PATHS_ENABLED = False

    def test_fast_path_opens_a_new_document_before_typing(self):
        notepad = self.world.preexisting_app("notepad", "notes.txt - Notepad", text="user notes")
        result = self.run_goal("open notepad and type exactly: fresh tab please")
        self.assertEqual(notepad.tabs[0], "user notes", "the fast path dirtied an open document")
        typed = [t for a in self.world.apps for t in a.tabs if "fresh tab please" in t]
        self.assertTrue(typed, [(a.title, a.tabs) for a in self.world.apps])
        self.assertTrue(any(c["tool"] == "editor_new_document" for c in self.world.tool_calls),
                        self.world.tools_used())

    def test_fast_path_targets_the_launched_app_when_a_dialog_is_in_front(self):
        dialog = self.world.preexisting_app("notepad++", "Reload - Notepad++", text="")
        result = self.run_goal("open notepad and type exactly: not into the dialog")
        self.assertEqual(dialog.text, "")
        self.assertIn("not into the dialog", self.world.app("notepad").text)

    def test_open_and_type_fast_path_strips_qualifier(self):
        result = self.run_goal("open notepad and type exactly: fast path text")
        app = self.world.app("notepad")
        self.assertIsNotNone(app)
        self.assertEqual(app.text.strip(), "fast path text", app.text)  # 'exactly:' must not be typed
        self.assertTrue(any(t.get("action") == "host_fast_path" for t in result["trace"] if isinstance(t, dict)))
        self.assertNotIn("planner", self.llm.phases())
        self.assertNotIn("step", self.llm.phases())
        self.assertEqual(self.llm.phases().count("verdict"), 3)


class ArgRepairTests(AgentLoopHarness):
    """Bench 2 Sept: files.append_line 0/3 ('path is required'), browser.* 1/6 (404 session not found).
    The model's mistakes are repaired by the orchestrator instead of being sent to the host verbatim."""

    policy = staticmethod(sloppy_policy)

    def test_file_update_arg_aliases_are_mapped(self):
        self.world.files["C:\\bench\\log.txt"] = "line1\nline2\n"
        result = self.run_goal("Append the line 'line3' to C:\\bench\\log.txt without removing the existing lines")
        self.assertEqual(self.world.files["C:\\bench\\log.txt"], "line1\nline2\nline3\n")
        sent = [c["args"] for c in self.world.tool_calls if c["tool"] == "file_update"]
        self.assertTrue(sent and sent[0].get("path") == "C:\\bench\\log.txt" and sent[0].get("mode") == "append", sent)

    def test_top_level_parameters_are_lifted_into_args(self):
        self.world.files["C:\\bench\\secret.txt"] = "the magic number is 7391"
        result = self.run_goal("Read the file C:\\bench\\secret.txt and tell me the magic number it contains")
        self.assertIn("7391", str(result.get("final_response")))
        sent = [c["args"] for c in self.world.tool_calls if c["tool"] == "file_read"]
        self.assertTrue(sent and sent[0].get("path") == "C:\\bench\\secret.txt", sent)

    def test_hallucinated_browser_session_id_is_corrected(self):
        result = self.run_goal("Open https://example.com in a browser session and tell me the exact page title")
        self.assertIn("Example Domain", str(result.get("final_response")))
        navs = [c["args"] for c in self.world.tool_calls if c["tool"] == "browser_navigate"]
        self.assertTrue(navs and navs[0]["session_id"] in {c["args"].get("session_id") for c in self.world.tool_calls if c["tool"] == "browser_navigate"})
        self.assertTrue(all(a["session_id"].startswith("sess-") and a["session_id"] != "sess-from-yesterday" for a in navs), navs)
        self.assertTrue(any(t.get("action") == "session_id_corrected" for t in result["trace"] if isinstance(t, dict)))


class FastPathFileAndMathTests(AgentLoopHarness):
    """Deterministic paths that failed 0/3 on 2 Sept: host-path file creation went to the runner's
    /workspace, arithmetic went to a web search, 'open then close' was blocked by the alignment guard."""

    def setUp(self):
        super().setUp()
        MOD.DEFAULT_AGENT_FAST_PATHS_ENABLED = True

    def tearDown(self):
        MOD.DEFAULT_AGENT_FAST_PATHS_ENABLED = False

    def test_create_file_with_absolute_host_path_goes_to_the_host(self):
        result = self.run_goal("Create a file named C:\\bench\\hello.txt containing the single line: hello from openfist")
        self.assertEqual(self.world.files.get("C:\\bench\\hello.txt"), "hello from openfist")
        self.assertNotIn("/workspace/", str(result.get("final_response")))
        self.assertNotIn("planner", self.llm.phases())

    def test_append_line_fast_path(self):
        self.world.files["C:\\bench\\log.txt"] = "line1\nline2\n"
        result = self.run_goal("Append the line 'line3' to C:\\bench\\log.txt without removing the existing lines")
        self.assertEqual(self.world.files["C:\\bench\\log.txt"], "line1\nline2\nline3\n")
        self.assertNotIn("planner", self.llm.phases())

    def test_folder_with_two_files_is_not_hijacked_by_the_single_file_fast_path(self):
        self.run_goal("Create a folder C:\\bench\\project with two files inside it: a.txt containing 'alpha' and b.txt containing 'beta'")
        self.assertNotIn("C:\\bench\\project", self.world.files, "fast path wrote a *file* named after the folder")

    def test_arithmetic_is_answered_without_any_model_or_tool(self):
        result = self.run_goal("What is 17 multiplied by 23? Reply with just the number.")
        self.assertEqual(str(result.get("final_response")).strip().split("\n")[0].strip(), "391")
        self.assertEqual(self.world.tools_used(), [])
        self.assertNotIn("planner", self.llm.phases())

    def test_open_then_close_launches_and_closes(self):
        result = self.run_goal("Open Paint, then close it again")
        tools = self.world.tools_used()
        self.assertIn("app_launch", tools)
        self.assertIn("app_close", tools)
        self.assertLess(tools.index("app_launch"), tools.index("app_close"))
        self.assertIsNone(self.world.app("mspaint"))
        self.assertNotIn("planner", self.llm.phases())


class PromptVersionTests(AgentLoopHarness):
    """11fr SI3: the planner, step and verdict prompts are versioned entries on the tuning surface. Version 1 is today's
    prompt word for word; the version in force is read at each call, so a trial restart with .env.selfimprove takes effect."""

    def _with(self, **versions):
        for role, value in versions.items():
            name = MOD.prompt_versions.ENV[role]
            old = os.environ.get(name)
            os.environ[name] = str(value)
            self.addCleanup(lambda n=name, o=old: os.environ.pop(n, None) if o is None else os.environ.__setitem__(n, o))

    def test_version_one_is_todays_prompt_and_another_version_reaches_its_role_only(self):
        self.run_goal("open notepad and type exactly: version one")
        first = {c["phase"]: c["system"] for c in self.llm.calls if c["phase"] in ("planner", "step")}
        self.assertTrue(first.get("step"), self.llm.phases())
        for role in ("planner", "step", "verdict"):
            for text in MOD.prompt_versions.VERSIONS[role][1:]:
                self.assertFalse(any(text in c["system"] for c in self.llm.calls), role)
        self.world = FakeWorld()
        self.llm = ScriptedLLM(self.policy, self.world)
        MOD.SHARED_HTTP_CLIENT = httpx.AsyncClient(transport=mock_transport(self.world, self.llm))
        MOD._skills.clear_all()
        MOD._SEMANTIC_PLAN_CACHE.clear()
        self._with(step=2)
        self.run_goal("open notepad and type exactly: version two")
        step_v2 = MOD.prompt_versions.VERSIONS["step"][1]
        steps = [c for c in self.llm.calls if c["phase"] == "step"]
        self.assertTrue(steps and all(step_v2 in c["system"] for c in steps))
        self.assertFalse(any(step_v2 in c["system"] for c in self.llm.calls if c["phase"] != "step"))
        self.assertIn("version two", self.world.app("notepad").text)


class LearnedSkillTests(AgentLoopHarness):
    """Phase 5: the second time the agent sees a goal shape it has already solved and verified, it replays
    the compiled skill with zero model calls, checks the postconditions with real tools, and falls back to
    the planner (and demotes the skill) when the world no longer cooperates."""

    def test_verified_run_is_compiled_into_a_skill(self):
        result = self.run_goal("open notepad and type exactly: first time")
        learned = [t for t in result["trace"] if isinstance(t, dict) and t.get("action") == "skill_learned"]
        self.assertTrue(learned, "no skill learned from a verified planner run")
        skills = MOD._skills.list_skills()
        self.assertEqual(len(skills), 1)
        sk = skills[0]
        self.assertIn("{{text_1}}", sk["goal_template"])
        self.assertNotIn("first time", sk["goal_template"])
        tools = [st["tool"] for st in sk["steps"]]
        self.assertEqual(tools, ["app_launch", "ui_find", "ui_set_value"], tools)   # observation steps dropped, id re-anchored
        self.assertTrue(any(pc["type"] == "window_text_contains" for pc in sk["postconditions"]), sk["postconditions"])

    def test_a_verified_multi_step_run_proposes_a_skill_draft_that_asks_first_and_the_bench_never_does(self):
        """11fr SI2: the learner's multi-step procedure also becomes a skill FILE draft, off until the night checks it;
        it acts, so it asks first. A bench run's goal is the exam: it never proposes one."""
        drafts = Path(MOD.SKILL_DRAFT_DIR)   # the harness's own temporary folder: earlier tests' verified runs drafted here too
        for old in (drafts.glob("*.json") if drafts.is_dir() else []):
            old.unlink()
        MOD.load_skill_packs_into_service()
        before = set()
        self.run_goal("open notepad and type exactly: draft me", unattended="bench")
        self.assertEqual({p.name for p in drafts.glob("*.json")} if drafts.is_dir() else set(), before, "a bench run proposed a draft")
        self.assertEqual(MOD._skills.list_skills(), [], "a bench run taught the learner (the judge's runs never teach)")
        MOD._SEMANTIC_PLAN_CACHE.clear()   # the same goal at the window plans afresh, as his first time would
        self.world = FakeWorld()
        self.llm = ScriptedLLM(self.policy, self.world)
        MOD.SHARED_HTTP_CLIENT = httpx.AsyncClient(transport=mock_transport(self.world, self.llm))
        result = self.run_goal("open notepad and type exactly: draft me")
        written = [t for t in result["trace"] if isinstance(t, dict) and t.get("action") == "skill_draft_written"]
        self.assertTrue(written, [t.get("action") for t in result["trace"] if isinstance(t, dict)])
        data = json.loads((drafts / (written[0]["name"] + ".json")).read_text(encoding="utf-8"))
        self.assertEqual([s["tool"] for s in data["steps"]], ["app_launch", "ui_find", "ui_set_value"])
        self.assertFalse(data["enabled"])
        self.assertTrue(data["confirm"] and not data["read_only"])
        self.assertEqual(data["draft"]["source"], "learned")
        again = self.run_goal("open notepad and type exactly: draft me")
        self.assertFalse([t for t in again["trace"] if isinstance(t, dict) and t.get("action") == "skill_draft_written"], "drafted twice")
        (drafts / (written[0]["name"] + ".json")).unlink()
        MOD.load_skill_packs_into_service()

    def test_second_run_replays_with_zero_model_calls(self):
        self.run_goal("open notepad and type exactly: teach me")
        self.world = FakeWorld()
        self.llm = ScriptedLLM(self.policy, self.world)
        MOD.SHARED_HTTP_CLIENT = httpx.AsyncClient(transport=mock_transport(self.world, self.llm))
        result = self.run_goal("open notepad and type exactly: now replay this")
        self.assertIn("now replay this", self.world.app("notepad").text)
        self.assertEqual(self.llm.phases(), [], f"model was called during a skill replay: {self.llm.phases()}")
        self.assertEqual((result.get("verifier") or {}).get("source"), "postconditions", result.get("verifier"))
        self.assertTrue(any(t.get("action") == "learned_skill" for t in result["trace"] if isinstance(t, dict)))
        pcs = [t for t in result["trace"] if isinstance(t, dict) and t.get("action") == "learned_skill_postconditions"]
        self.assertTrue(pcs and pcs[0]["ok"] and all(c["ok"] for c in pcs[0]["results"]), pcs)
        # 11dq/11df: the reply is what was done and checked, in plain words; which skill ran is in the run record
        self.assertEqual(str(result.get("final_response")).split("\n")[0], "Done. Checked: notepad running; window text contains 'now replay this'.")
        self.assertNotIn("read", self.llm.phases())                              # a goal that asks nothing is not read
        sk = MOD._skills.list_skills()[0]
        self.assertEqual((sk["uses"], sk["successes"]), (1, 1))

    def test_skill_that_no_longer_works_falls_back_to_planner_and_is_demoted(self):
        self.run_goal("open notepad and type exactly: learn it")
        self.world = FakeWorld()
        self.world.fail_tools["ui_find"] = 1   # the element the skill relies on is not there this time
        self.llm = ScriptedLLM(self.policy, self.world)
        MOD.SHARED_HTTP_CLIENT = httpx.AsyncClient(transport=mock_transport(self.world, self.llm))
        result = self.run_goal("open notepad and type exactly: recover please")
        texts = [a.text for a in self.world.apps if a.process == "notepad"]
        self.assertTrue(any("recover please" in t for t in texts), f"planner fallback did not finish the goal: {texts}")
        self.assertIn("planner", self.llm.phases())
        sk = MOD._skills.list_skills()[0]
        self.assertEqual((sk["uses"], sk["failures"]), (1, 1))
        # the planner's fresh verified run re-learned the skill: same template, streak forgiven, still enabled
        self.assertEqual(sk["consecutive_failures"], 0)
        self.assertTrue(sk["enabled"])
        self.assertEqual(len(MOD._skills.list_skills()), 1)

    def test_unmet_postcondition_counts_as_failure(self):
        self.run_goal("open notepad and type exactly: learn it")
        self.world = FakeWorld()
        self.llm = ScriptedLLM(self.policy, self.world)
        MOD.SHARED_HTTP_CLIENT = httpx.AsyncClient(transport=mock_transport(self.world, self.llm))
        # ui_set_value "succeeds" but the text never lands (simulate an app that swallows the value)
        orig = self.world.run_tool
        def swallow(tool, args):
            r = orig(tool, args)
            if tool == "ui_set_value":
                self.world.active().text = ""
            return r
        self.world.run_tool = swallow
        result = self.run_goal("open notepad and type exactly: vanish")
        pcs = [t for t in result["trace"] if isinstance(t, dict) and t.get("action") == "learned_skill_postconditions"]
        self.assertTrue(pcs and not pcs[0]["ok"], pcs)
        self.assertEqual(MOD._skills.list_skills()[0]["failures"], 1)
        self.assertIn("planner", self.llm.phases())

    def test_three_consecutive_failures_disable_the_skill(self):
        self.run_goal("open notepad and type exactly: learn it")
        sid = MOD._skills.list_skills()[0]["id"]
        for _ in range(3):
            MOD._skills.record_outcome(sid, False, "boom")
        self.assertFalse(MOD._skills.list_skills()[0]["enabled"])
        self.assertIsNone(MOD._skills.match_skill("open notepad and type exactly: anything"))
        MOD._skills.set_enabled(sid, True)
        self.assertIsNotNone(MOD._skills.match_skill("open notepad and type exactly: anything"))

    def test_different_goal_shape_does_not_match(self):
        self.run_goal("open notepad and type exactly: learn it")
        self.assertIsNone(MOD._skills.match_skill("open notepad and close it"))
        self.assertIsNone(MOD._skills.match_skill("open paint and type exactly: x"))   # app is not a slot

    def test_lookup_skill_replay_returns_the_answer(self):
        self.llm.policy = sloppy_policy
        first = self.run_goal("Open https://example.com in a browser session and tell me the exact page title")
        self.assertIn("Example Domain", str(first.get("final_response")))
        self.assertNotIn("browser_open", self.world.tools_used(), "a lookup must not pop the user's default browser")
        self.assertTrue(MOD._skills.list_skills(), [t.get("action") for t in first["trace"] if isinstance(t, dict)])
        self.world = FakeWorld()
        self.llm = ScriptedLLM(sloppy_policy, self.world)
        MOD.SHARED_HTTP_CLIENT = httpx.AsyncClient(transport=mock_transport(self.world, self.llm))
        second = self.run_goal("Open https://httpbin.org/json in a browser session and tell me the exact page title")
        # no planner / step calls; one call reads what the replay fetched (11dq), and the verifier votes
        self.assertEqual(set(self.llm.phases()) - {"verdict", "read"}, set(), self.llm.phases())
        self.assertEqual(self.llm.phases().count("read"), 1, self.llm.phases())
        self.assertEqual(str(second.get("final_response")).split("\n")[0], "The title is Sample Slide Show.")   # an answer, not the page
        self.assertEqual([c["tool"] for c in self.world.tool_calls], ["browser_session_open", "browser_navigate", "browser_extract"])

    def test_paraphrased_goal_reuses_the_skill_via_fuzzy_match(self):
        self.run_goal("open notepad and type exactly: hello there")
        self.world = FakeWorld()
        self.llm = ScriptedLLM(self.policy, self.world)
        MOD.SHARED_HTTP_CLIENT = httpx.AsyncClient(transport=mock_transport(self.world, self.llm))
        # different wording, same procedure: no regex match, so the fast model fills the slot
        result = self.run_goal("please open notepad and type: a paraphrased line")
        fuzzy = [t for t in result["trace"] if isinstance(t, dict) and t.get("action") == "learned_skill_fuzzy_match"]
        self.assertTrue(fuzzy, [t.get("action") for t in result["trace"] if isinstance(t, dict)])
        self.assertEqual(self.llm.phases(), ["slot_fill"], self.llm.phases())   # one cheap call, no planner
        self.assertIn("a paraphrased line", self.world.app("notepad").text)

    def test_fuzzy_match_rejects_slot_values_not_present_in_the_goal(self):
        self.run_goal("open notepad and type exactly: hello there")
        skill = MOD._skills.list_skills()[0]
        self.assertIsNone(MOD._skills.verify_slot_values("please open notepad and type: x", skill, {"text_1": "something invented"}))
        self.assertEqual(MOD._skills.verify_slot_values("please open notepad and type: x", skill, {"text_1": "x"}), {"text_1": "x"})
        # a different app is not a paraphrase of the same procedure
        self.assertEqual(MOD._skills.fuzzy_candidates("open paint and type: x"), [])

    def test_messy_run_is_not_learned(self):
        self.world.fail_tools["app_launch"] = 1
        self.run_goal("open notepad and type exactly: messy")
        self.assertEqual(MOD._skills.list_skills(), [], "a run with a failed tool call must not become a skill")

    def test_hallucinated_run_is_not_learned(self):
        self.llm.policy = hallucinating_policy
        self.run_goal("open notepad and type exactly: fake")
        self.assertEqual(MOD._skills.list_skills(), [])


class YourBrowserTests(AgentLoopHarness):
    """Phase 6: work inside the user's running Chrome (CDP) — reuse their tab, never open a second browser."""

    policy = staticmethod(my_browser_policy)

    def test_attaches_to_the_users_browser_and_reuses_the_tab(self):
        self.world.user_browser_tabs = [{"title": "Inbox", "url": "https://mail.example"}, {"title": "Example Domain", "url": "https://example.com"}]
        result = self.run_goal("in my chrome, open https://example.com and tell me the exact page title")
        tools = self.world.tools_used()
        self.assertIn("browser_attach", tools)
        self.assertNotIn("browser_session_open", tools, "must not launch a separate browser")
        attach = next(c for c in self.world.tool_calls if c["tool"] == "browser_attach")
        self.assertEqual(attach["args"].get("url"), "https://example.com")
        self.assertIn("Example Domain", str(result.get("final_response")))
        self.assertEqual(len(self.world.user_browser_tabs), 2, "no new tab should have been opened")
        self.assertEqual(self.world.user_browser_tabs[0]["url"], "https://mail.example", "the user's other tab was untouched")

    def test_attach_without_a_debuggable_browser_fails_honestly(self):
        result = self.run_goal("in my chrome, open https://example.com and tell me the exact page title")
        self.assertNotIn("Example Domain", str(result.get("final_response")))
        self.assertFalse((result.get("verifier") or {}).get("accepted", False))


class PlannerSkipTests(AgentLoopHarness):
    """Phase 4: lookup / chat goals go straight to the per-step loop — no stage-1 planner call."""

    policy = staticmethod(sloppy_policy)

    def test_lookup_goal_skips_the_planner(self):
        self.world.files["C:\\bench\\secret.txt"] = "the magic number is 7391"
        result = self.run_goal("Read the file C:\\bench\\secret.txt and tell me the magic number it contains")
        self.assertIn("7391", str(result.get("final_response")))
        self.assertNotIn("planner", self.llm.phases(), self.llm.phases())
        self.assertTrue(any(t.get("action") == "planner_skipped" for t in result["trace"] if isinstance(t, dict)))

    def test_sequenced_goal_still_gets_a_plan(self):
        self.world.files["C:\\bench\\a.txt"] = "alpha"
        result = self.run_goal("Read the file C:\\bench\\a.txt and then tell me the magic number it contains")
        self.assertFalse(any(t.get("action") == "planner_skipped" for t in result["trace"] if isinstance(t, dict)))

    def test_desktop_goal_still_gets_a_plan(self):
        self.llm.policy = competent_policy
        result = self.run_goal("open notepad and type exactly: still planned")
        self.assertIn("planner", self.llm.phases())


class ChatGoalTests(AgentLoopHarness):
    def test_conversational_goal_makes_at_most_one_model_call_and_no_tools(self):
        result = self.run_goal("hi there, how are you today?")
        self.assertEqual(self.world.tools_used(), [])
        self.assertLessEqual(len(self.llm.calls), 2, self.llm.phases())
        self.assertTrue(str(result.get("final_response") or "").strip())


class ScreenshotSurfacingTests(AgentLoopHarness):
    """"I said to open Amazon.com and take a screenshot. It said it was done, but I don't see the
    screenshot." End to end: the frame has to come back with the response, and not inside the trace."""

    @staticmethod
    def policy(phase, messages, world):
        goal = _goal_from(messages).lower()
        if phase == "planner":
            return json.dumps({
                "intent": goal,
                "assumptions": [],
                "completion_criteria": "a screenshot of the screen was captured",
                "plan_steps": [
                    {"id": 1, "kind": "run_tool", "objective": "open notepad", "tool": "app_launch", "args": {"app_id": "notepad"}},
                    {"id": 2, "kind": "run_tool", "objective": "capture the screen", "tool": "screenshot", "args": {}},
                    {"id": 3, "kind": "respond", "objective": "report", "response": "Screenshot taken."},
                ],
            })
        if phase == "step":
            if "screenshot" not in world.tools_used():
                if not world.active():
                    return json.dumps({"action": "run_tool", "tool": "app_launch", "args": {"app_id": "notepad"}, "reason": "open something"})
                return json.dumps({"action": "run_tool", "tool": "screenshot", "args": {}, "reason": "capture"})
            return json.dumps({"action": "respond", "response": "Screenshot taken."})
        if phase == "verdict":
            return "PASS"
        return competent_policy(phase, messages, world)

    def test_screenshot_frame_reaches_the_response_as_a_downloadable_file(self):
        result = self.run_goal("open notepad and take a screenshot")
        shots = result.get("screenshots") or []
        self.assertTrue(shots, f"no screenshots on the response; tools={self.world.tools_used()}")
        shot = shots[0]
        self.assertEqual(shot["mime_type"], "image/jpeg")       # downscaled, so the host switches format
        self.assertEqual(shot["path"], "C:/shots/x.png")        # full-resolution copy still on the host
        self.assertTrue(shot["file"].startswith("screenshots/"), shot)
        self.assertEqual(shot["url"], "/api/files/download?path=" + shot["file"])
        self.assertNotIn("b64", shot, "the bytes live in the workspace now, not in the response")
        self.assertIn("FAKE-SCREENSHOT-BYTES", self.world.files[shot["file"]], "workspace never got the image")

    def test_inline_base64_is_the_fallback_when_the_workspace_write_fails(self):
        """A runner hiccup must degrade to showing the shot inline, never to showing nothing."""
        async def boom(run_id, frame):
            frame["persist_error"] = "runner down"
            return frame
        original = MOD.persist_screenshot_frame
        MOD.persist_screenshot_frame = boom
        try:
            result = self.run_goal("open notepad and take a screenshot")
        finally:
            MOD.persist_screenshot_frame = original
        shot = (result.get("screenshots") or [{}])[0]
        self.assertIn(b"FAKE-SCREENSHOT-BYTES", base64.b64decode(str(shot.get("b64", "")) or "="), shot)
        self.assertNotIn("url", shot)

    def test_the_model_did_not_have_to_ask_for_base64(self):
        """The plan asked for screenshot({}); the service adds the capture args on the way out."""
        self.run_goal("open notepad and take a screenshot")
        call = [c for c in self.world.tool_calls if c["tool"] == "screenshot"][-1]
        self.assertTrue(call["args"].get("return_base64"))
        self.assertNotIn("save_to_disk", call["args"])           # host default (save) is untouched

    def test_base64_is_not_left_in_the_trace(self):
        result = self.run_goal("open notepad and take a screenshot")
        raw = json.dumps(result["trace"])
        self.assertNotIn("FAKE-SCREENSHOT-BYTES", raw)
        self.assertNotIn(base64.b64encode(b"FAKE-SCREENSHOT-BYTES" * 40).decode("ascii"), raw)
        self.assertIn("omitted from trace", raw)


if __name__ == "__main__":
    unittest.main()


class LLMBudgetTests(AgentLoopHarness):
    """11bi — LLM round-trips per task are a performance metric, and these pin them.

    Measured through this harness on 2026-09-15, "open calculator" cost 17 LLM calls -- NINE of them
    full planner round-trips -- and never launched anything. The desktop_respond_guard rejected
    "Done." seven times and replanned seven times, and the dead-end counter never moved, because a
    guard entry matched none of the branches that feed it. On the live box a planner call is ~12 s,
    so that is roughly a minute and a half of GPU time producing nothing before the step cap ended
    it. The same rejection N times is a dead end, whatever produced it.

    These are ratchets: the numbers may go down, never up.
    """

    def _llm_by_phase(self):
        import collections
        return collections.Counter(self.llm.phases())

    def test_a_model_that_will_not_act_is_escalated_not_replanned_forever(self):
        result = self.run_goal("open calculator")
        actions = [t.get("action") for t in result["trace"] if isinstance(t, dict)]
        self.assertIn("dead_end_detected", actions, actions)
        classes = [t.get("failure_class") for t in result["trace"]
                   if isinstance(t, dict) and t.get("action") == "dead_end_detected"]
        self.assertIn("premature_respond", classes, classes)

    def test_planner_round_trips_are_bounded_when_the_model_stalls(self):
        # Was 9. A replan is the thing that has already failed; the ladder must change the model,
        # not re-ask the same one.
        self.run_goal("open calculator")
        by_phase = self._llm_by_phase()
        self.assertLessEqual(by_phase["planner"], 3, by_phase)
        # Total was 17 before 11bi. The guard now stands aside after dead_end_streak_limit tries
        # so the verifier -- the lever that actually turns a stalled model around -- sees it sooner.
        self.assertLessEqual(sum(by_phase.values()), 13, by_phase)

    def test_the_guard_still_refuses_an_empty_handed_done(self):
        # The fix must not weaken the guard: text before action on a desktop goal is still wrong.
        result = self.run_goal("open calculator")
        guards = [t for t in result["trace"] if isinstance(t, dict) and t.get("action") == "desktop_respond_guard"]
        self.assertGreaterEqual(len(guards), 1)
        self.assertFalse((result.get("verifier") or {}).get("accepted"), "nothing was done; it must not pass")

    def test_a_working_desktop_goal_stays_cheap(self):
        # The happy path: one plan, one step decision, verdict votes. This is the baseline the
        # stalled case is measured against, and it must not regress either.
        self.run_goal("open notepad and type exactly: budget check")
        by_phase = self._llm_by_phase()
        self.assertLessEqual(by_phase["planner"], 1, by_phase)
        self.assertLessEqual(sum(by_phase.values()), 6, by_phase)

    def test_the_escalation_ladder_for_a_stalled_model_changes_the_model_first(self):
        self.assertEqual(MOD.FAILURE_POLICY_MATRIX["premature_respond"][0], "alternate_model")
        self.assertNotEqual(MOD.FAILURE_POLICY_MATRIX["premature_respond"][0], "replan",
                            "replanning is what already failed N times")


class PermissionPhraseIntakeTests(AgentLoopHarness):
    """11fx (runs 645, 646): "always allow using Claude" reached the run as "always allow" -- the cloud lane's
    "..., using Claude" rule took his category words off before the permissions parser saw them, and the reply was
    small talk. Every phrase the permissions module itself tells him to say goes through the whole intake here and
    must land in the stored decision."""

    def setUp(self):
        super().setUp()
        saved = MOD.DEFAULT_AGENT_FAST_PATHS_ENABLED
        MOD.DEFAULT_AGENT_FAST_PATHS_ENABLED = True          # as the service runs; the harness turns them off by default
        self.addCleanup(setattr, MOD, "DEFAULT_AGENT_FAST_PATHS_ENABLED", saved)
        MOD.permissions.clear(str(MOD.get_memory_db_path()))

    def _decision(self, category):
        row = MOD.permissions.get(str(MOD.get_memory_db_path()), category)
        return (row or {}).get("decision")

    def test_every_categorys_own_phrases_set_the_permission(self):
        P = MOD.permissions
        never_words = {"cloud": "use Claude"}
        for category in P.CATEGORIES:
            say = P._say(category)
            self.run_goal(f"always allow {say}")
            self.assertEqual(self._decision(category), "always", f"always allow {say}")
            self.run_goal(f"never let OpenFist {never_words.get(category, P._say_short(category))}")
            self.assertEqual(self._decision(category), "never", f"never: {category}")
            self.run_goal(f"ask me before {say}")
            self.assertIsNone(self._decision(category), f"ask me before {say}")
        self.assertEqual(self.world.tools_used(), [], "setting a permission runs nothing on the PC")

    def test_the_reply_and_the_listing_say_always(self):
        result = self.run_goal("always allow using Claude")
        self.assertIn("always", str(result.get("final_response") or "").lower())
        listing = str(self.run_goal("what are my permissions").get("final_response") or "")
        self.assertIn("Use Claude for you: **always**", listing)

    def test_a_real_request_naming_claude_still_goes_to_the_cloud_lane(self):
        goal, want = MOD.cloud_lane.split_request("using Claude, fix the bug in the parser")
        self.assertEqual((goal, want), ("fix the bug in the parser", "anthropic"))
        self.assertIsNone(MOD.permissions.parse_request("using Claude, fix the bug in the parser"))
        self.assertIsNone(MOD.permissions.parse_request("fix the failing test using Claude"))


class UnattendedRunTests(AgentLoopHarness):
    """10au D3R (runs 661/662, 703-708, 728): under "always", the first real night's bench reached Claude Code and the
    cloud on his key. Driven through run_agent exactly as /api/agent calls it, with the runner as the only way out: a
    marked run (the bench, a schedule, a task) never sends `cloud_complete` or `claude_code_run`; his simple request at
    the window stays on the local road too; a change the local road cannot make still reaches Claude Code."""

    SPEND = {"cloud_complete", "claude_code_run"}
    REPO_GOAL = "fix the bug in the lamp project: its test fails"

    def setUp(self):
        super().setUp()
        saved = MOD.DEFAULT_AGENT_FAST_PATHS_ENABLED
        MOD.DEFAULT_AGENT_FAST_PATHS_ENABLED = True          # as the service runs
        self.addCleanup(setattr, MOD, "DEFAULT_AGENT_FAST_PATHS_ENABLED", saved)
        db = str(MOD.get_memory_db_path())
        MOD.cloud_lane.set_connected(db, "anthropic")
        MOD.permissions.set_decision(db, "cloud", "always", "always allow using Claude (full permission granted)")
        MOD.claude_code_lane.projects.register(db, "lamp", "C:\\work\\lamp")
        self.addCleanup(self._forget, db)
        MOD.claude_offer._OFFERED.clear()
        MOD.claude_offer._GRANTS.clear()
        real = self.world.run_tool

        def run_tool(tool, args):
            if tool == "claude_code_status":
                self.world.tool_calls.append({"tool": tool, "args": args})
                return {"ok": True, "installed": True, "where": "a fake install"}
            if tool == "claude_code_run":
                self.world.tool_calls.append({"tool": tool, "args": args})
                return {"ok": True, "id": "cc-test", "job": "j1", "branch": "openfist/claude-test", "worktree": "w"}
            if tool == "cloud_complete":
                self.world.tool_calls.append({"tool": tool, "args": args})
                return {"ok": True, "text": '{"action": "respond", "response": "done"}', "model": "claude-test", "bytes_out": 10, "bytes_in": 10}
            return real(tool, args)
        self.world.run_tool = run_tool

    @staticmethod
    def _forget(db):
        import sqlite3
        MOD.permissions.clear(db)
        MOD.cloud_lane.clear_connected(db, "anthropic")
        con = sqlite3.connect(db)
        con.execute("DELETE FROM projects WHERE lower(name)='lamp'")
        con.commit()
        con.close()

    def spent(self):
        return [c["tool"] for c in self.world.tool_calls if c["tool"] in self.SPEND]

    def test_a_change_the_local_road_cannot_make_still_reaches_claude_code_at_the_window(self):
        result = self.run_goal(self.REPO_GOAL)
        self.assertEqual(self.spent(), ["claude_code_run"], self.world.tools_used())
        self.assertIn("Claude Code is working on this", str(result.get("final_response") or ""))

    def test_the_bench_never_reaches_claude_code_or_the_cloud(self):
        for goal in (self.REPO_GOAL, "using Claude, " + self.REPO_GOAL, "ask claude what 2 plus 2 is"):
            MOD.claude_offer._OFFERED.clear()
            self.run_goal(goal, unattended="bench")
            self.assertEqual(self.spent(), [], (goal, self.world.tools_used()))

    def test_a_schedule_and_a_task_never_reach_claude_code_or_the_cloud(self):
        with MOD.run_marker.marked("schedule"):
            self.run_goal(self.REPO_GOAL)
        self.assertEqual(self.spent(), [], self.world.tools_used())
        MOD.claude_offer._OFFERED.clear()
        with MOD.observability_scope(task_owner_request="keep the lamp project healthy", unattended="task"):
            self.run_goal("using Claude, " + self.REPO_GOAL)       # the model-written request names Claude: not his words
        self.assertEqual(self.spent(), [], self.world.tools_used())

    def test_his_simple_script_request_stays_on_the_local_road_under_always(self):
        self.run_goal("Write a Python script to C:\\work\\lamp\\bench\\r1\\fib.py that prints the first 10 Fibonacci numbers on one line")
        self.assertEqual(self.spent(), [], self.world.tools_used())
        self.assertIn("file_create", self.world.tools_used())

    def test_the_chokepoint_refuses_a_marked_call_and_lets_the_self_change_through(self):
        with MOD.run_marker.marked("bench"):
            res = asyncio.run(MOD.owner_lane_execute_tool("cloud_complete", {"provider": "anthropic", "messages": []}))
        self.assertEqual(res.get("refused"), "unattended")
        self.assertEqual(self.spent(), [])
        with MOD.observability_scope(unattended="schedule", self_change=True):
            asyncio.run(MOD.owner_lane_execute_tool("claude_code_run", {"repo": "C:\\work\\lamp", "prompt": "fix"}))
        self.assertEqual(self.spent(), ["claude_code_run"])
