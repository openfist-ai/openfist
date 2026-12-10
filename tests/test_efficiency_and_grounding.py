"""
Tests for the single-GPU efficiency / grounding changes:

- LLM call profiles (JSON mode, tight num_predict, low temperature) and the _format -> top-level split
- Planner prompt no longer contains literal backslash-n sequences
- compact_tool_result strips base64 blobs and summarises observe_state
- Memory retrieval: stop words + hard relevance floor; trajectory rows rendered as summaries, not old goals
- llm_calls telemetry table + per-run summary
"""
import importlib.util
import json
import os
import sqlite3
import sqlite_conn
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "openfist-service" / "openfist_main.py"
SERVICE_DIR = REPO_ROOT / "openfist-service"
for p in (REPO_ROOT, SERVICE_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from openfist_import_stubs import ensure_openfist_optional_dependency_stubs  # noqa: E402


def load_module():
    spec = importlib.util.spec_from_file_location("openfist_efficiency_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except ModuleNotFoundError as exc:
        if not ensure_openfist_optional_dependency_stubs(getattr(exc, "name", "")):
            raise
        spec = importlib.util.spec_from_file_location("openfist_efficiency_test", MODULE_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class EfficiencyAndGroundingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls._prev_db_env = os.environ.get("OPENFIST_MEMORY_DB")
        os.environ["OPENFIST_MEMORY_DB"] = str(Path(cls.tmp.name) / "test.db")
        cls.mod = load_module()

    @classmethod
    def tearDownClass(cls):
        if cls._prev_db_env is None:
            os.environ.pop("OPENFIST_MEMORY_DB", None)
        else:
            os.environ["OPENFIST_MEMORY_DB"] = cls._prev_db_env
        cls.tmp.cleanup()

    # --- LLM call profiles -------------------------------------------------
    def test_structured_profiles_use_json_mode_and_tight_caps(self):
        # Caps are tight but must hold a real answer: a five-step plan is ~450-650 tokens and the
        # old 400 cut three plans mid-JSON on 2026-09-07 (REQUIREMENTS 11o addendum 2).
        caps = {"planner": 1200, "step": 512, "verifier": 160}
        for kind in ("planner", "step", "verifier"):
            opts = self.mod.llm_call_options(kind)
            self.assertEqual(opts.get("_format"), "json", kind)
            self.assertLessEqual(opts["num_predict"], caps[kind], kind)
            self.assertLessEqual(opts["temperature"], 0.1, kind)
            self.assertEqual(opts.get("repeat_penalty"), 1.0, f"{kind}: a repeat penalty derails structured output")
        self.assertNotIn("_format", self.mod.llm_call_options("synthesis"))
        self.assertNotIn("_format", self.mod.llm_call_options("conversational"))

    def test_format_is_split_out_of_sampling_options(self):
        opts, top = self.mod._split_llm_options({"num_predict": 10, "_format": "json", "temperature": 0.0})
        self.assertEqual(top, {"format": "json"})
        self.assertNotIn("_format", opts)
        self.assertEqual(opts["num_predict"], 10)

    def test_base_options_pin_num_ctx(self):
        opts = self.mod.build_ollama_options_from_acceleration({"gpu_enabled": True, "gpu_usage_percent": 100, "gpu_max_layers": 999})
        self.assertIn("num_ctx", opts)
        self.assertGreaterEqual(opts["num_gpu"], 999)

    def test_env_override_of_num_predict(self):
        os.environ["OPENFIST_LLM_STEP_NUM_PREDICT"] = "77"
        try:
            self.assertEqual(self.mod.llm_call_options("step")["num_predict"], 77)
        finally:
            del os.environ["OPENFIST_LLM_STEP_NUM_PREDICT"]

    # --- prompt hygiene ------------------------------------------------------
    def test_planner_prompt_source_has_no_literal_backslash_n(self):
        src = MODULE_PATH.read_text(encoding="utf-8")
        start = src.index("planner_user_prompt = (")
        block = src[start:start + 2500]
        self.assertNotIn('\\\\n', block, "planner user prompt still contains an escaped backslash-n")
        self.assertIn('f"Goal:\\n{', block)

    # --- tool result compaction ---------------------------------------------
    def test_compact_tool_result_strips_base64_blobs(self):
        blob = "A" * 5000
        out = self.mod.compact_tool_result("screenshot", {"ok": True, "image_base64": blob, "path": "x.png"})
        self.assertNotIn(blob[:100], out)
        self.assertIn("base64 omitted", out)
        self.assertEqual(self.mod.extract_screenshot_b64({"ok": True, "image_base64": blob}), blob)

    def test_compact_tool_result_summarises_observe_state(self):
        payload = {
            "ok": True,
            "active_window": {"title": "Untitled - Notepad", "process_name": "notepad.exe", "pid": 42, "hwnd": 999},
            "visible_windows": [{"title": f"Win {i}", "process_name": "p.exe"} for i in range(30)],
            "running_processes": [{"name": f"proc{i}"} for i in range(200)],
            "active_window_readback": {"ok": True, "text": "hello " * 500},
            "clipboard": {"available": False},
            "discovered_targets": [{"name": "x"}] * 50,
            "browser_sessions": [],
        }
        out = self.mod.compact_tool_result("observe_state", payload)
        data = json.loads(out)
        self.assertEqual(data["active_window"]["title"], "Untitled - Notepad")
        self.assertEqual(len(data["visible_windows"]), 8)
        self.assertNotIn("running_processes", data)
        self.assertLessEqual(len(data["active_window_text"]), 600)
        self.assertLess(len(out), 1500)

    # --- memory retrieval --------------------------------------------------
    def test_stop_words_are_not_retrieval_tokens(self):
        toks = self.mod.tokenize_memory_text("please open the file with that and this")
        self.assertIn("open", toks)
        self.assertIn("file", toks)
        for sw in ("please", "the", "with", "that", "this", "and"):
            self.assertNotIn(sw, toks)

    def test_unrelated_memory_is_not_retrieved_on_bonuses_alone(self):
        mod = self.mod
        mod.ensure_memory_db()
        mod.clear_memory()
        # High-quality, recent, promoted-skill row about something unrelated
        mod.append_memory(
            "agent_successful_trajectory",
            json.dumps({"goal": "compose an email to bob about the quarterly budget", "task_family": "general", "trace": []}),
            memory_type="plan_outcome",
            meta={"bucket": "promoted_skills", "quality": 0.99},
        )
        results = mod.fetch_memory(query="open notepad and type hello", limit=5)
        self.assertEqual([r for r in results if "quarterly" in str(r.get("content"))], [])

    def test_trajectory_memory_rendered_as_summary_not_old_goal(self):
        content = json.dumps({
            "goal": "open calculator and compute 2+2",
            "task_family": "desktop_control", "target_surface": "calculator", "action_type": "launch",
            "trace": [{"action": "run_tool", "tool": "app_launch"}, {"action": "run_tool", "tool": "window_wait"}],
            "final_response": "Calculator is open.",
        })
        rendered = self.mod.render_memory_content_for_prompt("agent_successful_trajectory", content, 320)
        self.assertNotIn("compute 2+2", rendered)
        self.assertIn("app_launch", rendered)
        self.assertIn("succeeded", rendered)

    # --- telemetry -------------------------------------------------------------
    def test_llm_calls_are_persisted_and_summarised(self):
        mod = self.mod
        mod.ensure_memory_db()
        mod.set_observability_context_fields(run_id="run-telemetry-1", step=2, phase="agent_step")
        t0 = time.perf_counter()
        mod.observe_span("ollama_chat", t0, status="ok", metadata={"model_used": "gemma4", "prompt_tokens": 1200, "completion_tokens": 80, "decode_ms": 2000})
        mod.observe_span("ollama_generate", t0, status="ok", metadata={"model_used": "gemma4", "prompt_tokens": 300, "completion_tokens": 20, "decode_ms": 500})
        mod.observe_span("runner_execute", t0, status="ok")  # not an LLM span; must not be recorded
        mod.clear_observability_context()
        summary = mod.summarize_llm_usage("run-telemetry-1", 0)
        self.assertEqual(len(summary["runs"]), 1)
        totals = summary["runs"][0]["totals"]
        self.assertEqual(totals["calls"], 2)
        self.assertEqual(totals["prompt_tokens"], 1500)
        self.assertEqual(totals["completion_tokens"], 100)
        self.assertEqual(totals["tokens_per_s_decode"], 40.0)
        with sqlite_conn.connect(mod.get_memory_db_path()) as conn:
            n = conn.execute("SELECT COUNT(*) FROM llm_calls WHERE run_id='run-telemetry-1'").fetchone()[0]
        self.assertEqual(n, 2)


if __name__ == "__main__":
    unittest.main()


class VerifierAndStateDiffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls._prev_db_env = os.environ.get("OPENFIST_MEMORY_DB")
        os.environ["OPENFIST_MEMORY_DB"] = str(Path(cls.tmp.name) / "test.db")
        cls._prev_verdict = os.environ.get("OPENFIST_AGENT_VERDICT_MODE")
        os.environ["OPENFIST_AGENT_VERDICT_MODE"] = "votes"     # 11fj.3.2: these pin the three-vote verifier
        cls.mod = load_module()

    @classmethod
    def tearDownClass(cls):
        if cls._prev_verdict is None:
            os.environ.pop("OPENFIST_AGENT_VERDICT_MODE", None)
        else:
            os.environ["OPENFIST_AGENT_VERDICT_MODE"] = cls._prev_verdict
        if cls._prev_db_env is None:
            os.environ.pop("OPENFIST_MEMORY_DB", None)
        else:
            os.environ["OPENFIST_MEMORY_DB"] = cls._prev_db_env
        cls.tmp.cleanup()

    def _run_verifier(self, replies, trace):
        import asyncio
        mod = self.mod
        calls = []

        async def fake_chat(messages, model, options_override=None):
            calls.append((messages, options_override))
            reply = replies[min(len(calls) - 1, len(replies) - 1)]
            return {"message": {"role": "assistant", "content": reply}}

        original = mod.provider_chat
        mod.provider_chat = fake_chat
        try:
            result = asyncio.run(mod.verify_agent_completion(
                goal="open notepad", completion_criteria="notepad is open", final_response="Notepad is open.",
                trace=trace, verifier_model="fake", task_class="desktop_control"))
        finally:
            mod.provider_chat = original
        return result, calls

    def test_desktop_goal_is_no_longer_auto_accepted_on_ok_true(self):
        trace = [{"step": 1, "action": "run_tool", "tool": "app_launch", "args": {"app_id": "notepad"}, "tool_result": {"ok": True, "pid": 5}}]
        result, calls = self._run_verifier(["PASS", "PASS", "PASS"], trace)
        self.assertEqual(result["source"], "model")
        self.assertTrue(result["accepted"])
        self.assertEqual(result["votes"], ["PASS", "PASS", "PASS"])
        self.assertEqual(len(calls), 3)  # three one-token votes, no critique call on a clean pass
        self.assertEqual(calls[0][1]["num_predict"], 16)   # room for {"verdict": "PASS"} (11db, 2026-10-02)
        # evidence (tool name + result) reaches the verifier
        self.assertIn("app_launch", calls[0][0][1]["content"])
        self.assertIn('"pid": 5', calls[0][0][1]["content"])
        # no persona in the verifier system prompt
        self.assertNotIn("NEVER", calls[0][0][0]["content"])

    def test_fail_votes_trigger_critique_and_reject(self):
        trace = [{"step": 1, "action": "run_tool", "tool": "app_launch", "args": {}, "tool_result": {"ok": True}}]
        critique = json.dumps({"accepted": False, "confidence": 0.2, "completion_criteria_met": False,
                               "critique": "no window evidence", "revised_response": "I launched notepad but could not confirm it opened."})
        result, calls = self._run_verifier(["FAIL", "FAIL", "PASS", critique], trace)
        self.assertFalse(result["accepted"])
        self.assertEqual(len(calls), 4)
        self.assertEqual(result["critique"], "no window evidence")
        self.assertIn("could not confirm", result["revised_response"])

    def test_chat_answer_without_tools_skips_verifier(self):
        trace = [{"step": 1, "action": "respond", "response": "17 x 23 = 391"}]
        import asyncio
        result = asyncio.run(self.mod.verify_agent_completion(
            goal="what is 17*23", completion_criteria="answer", final_response="391", trace=trace,
            verifier_model="fake", task_class="general"))
        self.assertEqual(result["source"], "heuristic")

    def test_state_snapshot_and_delta(self):
        mod = self.mod
        before = mod.extract_world_snapshot("observe_state", {"ok": True, "active_window": {"title": "Desktop", "process_name": "explorer"},
                                                             "visible_windows": [{"title": "Desktop"}], "active_window_readback": {"text": ""}})
        after = mod.extract_world_snapshot("observe_state", {"ok": True, "active_window": {"title": "Untitled - Notepad", "process_name": "notepad"},
                                                            "visible_windows": [{"title": "Desktop"}, {"title": "Untitled - Notepad"}], "active_window_readback": {"text": "hello"}})
        delta = mod.describe_state_delta(before, after)
        self.assertIn("active window 'Desktop' -> 'Untitled - Notepad'", delta)
        self.assertIn("opened: 'Untitled - Notepad'", delta)
        self.assertEqual(mod.describe_state_delta(after, after), "no observable change")
        self.assertEqual(mod.describe_state_delta(None, after), "")
        t1 = mod.extract_world_snapshot("ui_tree", {"ok": True, "result": {"ok": True, "tree_hash": "aaa", "window": {"title": "Dlg"}, "nodes": [{"id": 1, "type": "Edit", "name": "Name", "value": "", "focused": True}]}})
        t2 = mod.extract_world_snapshot("ui_tree", {"ok": True, "result": {"ok": True, "tree_hash": "bbb", "window": {"title": "Dlg"}, "nodes": [{"id": 1, "type": "Edit", "name": "Name", "value": "Alex"}]}})
        d = mod.describe_state_delta(t1, t2)
        self.assertIn("ui tree changed", d); self.assertIn("values changed: 'Name'", d)
        self.assertIsNone(mod.extract_world_snapshot("file_read", {"ok": True, "content": "x"}))


class CascadeAndBudgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls._prev_db_env = os.environ.get("OPENFIST_MEMORY_DB")
        os.environ["OPENFIST_MEMORY_DB"] = str(Path(cls.tmp.name) / "test.db")
        cls.mod = load_module()

    @classmethod
    def tearDownClass(cls):
        if cls._prev_db_env is None:
            os.environ.pop("OPENFIST_MEMORY_DB", None)
        else:
            os.environ["OPENFIST_MEMORY_DB"] = cls._prev_db_env
        cls.tmp.cleanup()

    def test_fast_model_is_a_tier_not_the_planner(self):
        os.environ["OPENFIST_AGENT_FAST_MODEL"] = "qwen3:1.7b"
        try:
            roles = self.mod.get_agent_model_roles("gemma4")
        finally:
            del os.environ["OPENFIST_AGENT_FAST_MODEL"]
        self.assertEqual(roles["planning_model"], "gemma4")
        self.assertEqual(roles["fast_model"], "qwen3:1.7b")
        self.assertEqual(roles["verifier_model"], "qwen3:1.7b")
        roles = self.mod.get_agent_model_roles("gemma4")
        self.assertEqual(roles["verifier_model"], "gemma4")

    def test_step_decision_validity(self):
        ok = self.mod.is_valid_step_decision
        tools = {"app_launch", "ui_click"}
        self.assertTrue(ok({"action": "run_tool", "tool": "app_launch", "args": {"app_id": "notepad"}}, tools))
        self.assertTrue(ok({"action": "respond", "response": "done"}, tools))
        self.assertFalse(ok({"action": "run_tool", "tool": "mouse_click", "args": {}}, tools))  # not allowed
        self.assertFalse(ok({"action": "run_tool", "tool": "app_launch", "args": "notepad"}, tools))  # args not dict
        self.assertFalse(ok({"action": "fly"}, tools))
        self.assertFalse(ok({"action": "respond", "response": ""}, tools))
        self.assertFalse(ok(None, tools))

    def test_desktop_summary_is_evidence_only(self):
        trace = [
            {"step": 1, "action": "run_tool", "tool": "app_launch", "tool_result": {"ok": True}},
            {"step": 2, "action": "run_tool", "tool": "ui_tree", "tool_result": {"ok": True}},
            {"step": 2, "action": "state_delta", "detail": "opened: 'Untitled - Notepad'"},
            {"step": 3, "action": "run_tool", "tool": "ui_set_value", "tool_result": {"ok": False}},
        ]
        out = self.mod.render_desktop_summary("open notepad and type hi", trace, [{"ok": True}])
        self.assertIn("app_launch (ok)", out)
        self.assertIn("ui_set_value (failed)", out)
        self.assertNotIn("ui_tree", out)
        self.assertIn("opened: 'Untitled - Notepad'", out)
