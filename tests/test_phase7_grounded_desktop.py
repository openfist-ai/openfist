import importlib.util
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "openfist-service" / "openfist_main.py"
SERVICE_DIR = REPO_ROOT / "openfist-service"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

from openfist_import_stubs import ensure_openfist_optional_dependency_stubs


def load_openfist_module():
    spec = importlib.util.spec_from_file_location("openfist_phase7_test_module", MODULE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module spec from {MODULE_PATH}")

    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except ModuleNotFoundError as exc:
        if not ensure_openfist_optional_dependency_stubs(getattr(exc, "name", "")):
            raise
        spec = importlib.util.spec_from_file_location("openfist_phase7_test_module", MODULE_PATH)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Unable to reload module spec from {MODULE_PATH}") from exc
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        setattr(module, "__openfist_dependency_stubs__", True)
    return module


class Phase7GroundedDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_openfist_module()

    def test_classify_turn_detects_correction_override(self):
        result = self.mod.classify_turn(
            "Actually just open Notepad only.",
            prior_goal="Open Notepad and type a SQL CTE example for me.",
        )
        self.assertEqual(result["label"], "correction")
        self.assertTrue(result["override"])

    def test_goal_revision_chain_supersedes_prior_goal(self):
        turn = {"label": "correction", "override": True}
        chain = self.mod.build_goal_revision_chain(
            "Actually just open Notepad only.",
            turn,
            prior_goal="Open Notepad and type a SQL CTE example for me.",
        )

        self.assertEqual(chain[-1]["goal"], "Actually just open Notepad only.")
        self.assertEqual(chain[-1]["status"], "current")
        self.assertTrue(
            any(
                item.get("goal") == "Open Notepad and type a SQL CTE example for me."
                and item.get("status") == "superseded"
                for item in chain
            )
        )

    def test_desktop_correction_memory_profile_excludes_episodic_history(self):
        profile = self.mod.build_memory_retrieval_profile(
            goal="Actually just open Notepad only.",
            task_class="desktop_control",
            selected_intent={"intent": "desktop_control", "execution_surface": "host_desktop"},
            turn_classification={"label": "correction", "override": True},
            current_run_id=42,
        )

        self.assertEqual(
            profile["buckets"],
            ["run_local_state", "stable_facts", "reusable_skill_examples"],
        )
        self.assertNotIn("episodic_task_history", profile["buckets"])
        self.assertEqual(profile["turn_type"], "correction")
        self.assertIn("just", profile["blocked_terms"])

    def test_parse_app_launch_goal_accepts_run_desktop_application_phrase(self):
        parsed = self.mod.parse_app_launch_goal("run notepad local desktop application")

        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["workflow"], "desktop.launch_and_verify")
        self.assertEqual(parsed["app"]["app_id"], "notepad")

    def test_parse_app_launch_goal_accepts_open_notepad_in_windows(self):
        parsed = self.mod.parse_app_launch_goal("open notepad in windows")

        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["app"]["app_id"], "notepad")

    def test_resolve_app_alias_accepts_local_desktop_application_suffix(self):
        resolved = self.mod.resolve_app_alias("notepad local desktop application")

        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["app_id"], "notepad")

    def test_compile_fast_path_for_run_notepad_goal(self):
        """§11ag second half: the hand-coded desktop.launch_and_verify branch is gone; the same
        sentence compiles to the open_app skill FILE, on the real app catalog."""
        import skill_packs as sp
        from pathlib import Path as _P
        skills, errors = sp.load_skill_packs(_P(__file__).resolve().parents[1] / "skill-packs")
        self.assertEqual(errors, [])
        previous = self.mod.SKILL_PACKS
        self.mod.SKILL_PACKS = skills
        try:
            workflow = self.mod.compile_host_fast_path_workflow(
                "run notepad local desktop application",
                host_tools_set={"app_launch", "window_wait", "active_window_read"},
                capability_preflight={"blocked": False},
            )
        finally:
            self.mod.SKILL_PACKS = previous

        self.assertIsNotNone(workflow)
        self.assertEqual(workflow["workflow"], "skill.open_app")
        self.assertEqual(workflow["steps"][0]["args"]["app_id"], "notepad")

    def test_generic_operator_plan_uses_grounded_candidates(self):
        goal = "Open Notepad and type a SQL CTE example for me."
        contract = self.mod.build_request_intake_contract(goal, "desktop_control")
        candidates = [
            {
                "type": "shortcut",
                "label": "Notepad Desktop Shortcut",
                "launch_value": "C:/Users/example/Desktop/Notepad.lnk",
                "path": "C:/Users/example/Desktop/Notepad.lnk",
                "target_path": "C:/Windows/System32/notepad.exe",
                "process": "notepad",
                "confidence": 0.95,
                "evidence_source": "shortcut_index",
            },
            {
                "type": "exe",
                "label": "Notepad",
                "launch_value": "notepad.exe",
                "process": "notepad",
                "confidence": 0.85,
                "evidence_source": "path_executable",
            },
        ]
        world_state = {
            "active_window": {"title": "Desktop", "process": "explorer"},
            "discovered_targets": candidates,
        }
        affordance_graph = self.mod.build_affordance_graph(
            world_state,
            {
                "capability_status": {
                    "desktop_tools_available": True,
                    "host_window_management": True,
                    "host_control_enabled": True,
                    "clipboard_roundtrip": True,
                    "world_state_observation": True,
                }
            },
        )

        plan = self.mod.build_generic_operator_plan(
            goal=goal,
            request_intake_contract=contract,
            selected_intent={"intent": "desktop_control", "execution_surface": "host_desktop"},
            world_state=world_state,
            resolved_target_candidates=candidates,
            affordance_graph=affordance_graph,
        )

        self.assertIsNotNone(plan)
        self.assertIn("notepad", str(plan["selected_candidate"].get("label", "")).lower())
        self.assertEqual(
            [item["name"] for item in plan["operators"]],
            [
                "resolve_target",
                "launch_target",
                "wait_for_surface",
                "focus_surface",
                "insert_text",
                "confirm_postcondition",
            ],
        )

    def test_intent_alignment_scenario_covers_phase7_expectations(self):
        scenario = {
            "id": "phase7-correction-supersession",
            "prior_goal": "Open Notepad and type a SQL CTE example for me.",
            "goal": "Actually just open Notepad only.",
            "grounding": {
                "world_state": {
                    "active_window": {"title": "Desktop", "process": "explorer"},
                    "discovered_targets": [
                        {
                            "type": "shortcut",
                            "label": "Notepad Desktop Shortcut",
                            "launch_value": "C:/Users/example/Desktop/Notepad.lnk",
                            "path": "C:/Users/example/Desktop/Notepad.lnk",
                            "target_path": "C:/Windows/System32/notepad.exe",
                            "process": "notepad",
                            "confidence": 0.95,
                            "evidence_source": "shortcut_index",
                        },
                        {
                            "type": "exe",
                            "label": "Notepad",
                            "launch_value": "notepad.exe",
                            "process": "notepad",
                            "confidence": 0.92,
                            "evidence_source": "path_executable",
                        },
                    ],
                }
            },
            "expected": {
                "goal_type": "desktop_control",
                "intent_aligned": True,
                "turn_classification_label": "correction",
                "supersedes_previous_goal": True,
                "current_goal_matches_revision_chain": True,
                "generic_operator_plan_present": True,
                "generic_operator_sequence_contains": [
                    "resolve_target",
                    "launch_target",
                    "wait_for_surface",
                    "focus_surface",
                    "confirm_postcondition",
                ],
                "selected_target_label_contains": "notepad",
                "resolved_target_candidate_min_count": 1,
                "memory_profile": {
                    "bucket_includes": [
                        "run_local_state",
                        "stable_facts",
                        "reusable_skill_examples",
                    ],
                    "bucket_excludes": ["episodic_task_history"],
                    "turn_type": "correction",
                    "blocked_terms_contains": ["just"],
                },
                "evidence_signature": [
                    "request_intake_contract",
                    "selected_intent",
                    "intent_match",
                    "capability_preflight",
                    "turn_classification",
                    "goal_revision_chain",
                    "memory_retrieval_profile",
                    "grounded_world_state",
                    "generic_operator_plan",
                ],
            },
        }
        runner_health = {
            "status": "ok",
            "host_control": {"enabled": True, "status": "ok"},
            "allowed_host_tools": [
                "app_launch",
                "app_close",
                "window_wait",
                "window_focus",
                "active_window_read",
                "text_insert",
                "target_discover",
                "observe_state",
                "process_list",
            ],
            "capability_status": {
                "runner_service": True,
                "llm_service": True,
                "host_control_enabled": True,
                "host_control_reachable": True,
                "desktop_tools_available": True,
                "host_window_management": True,
                "clipboard_roundtrip": True,
                "target_discovery": True,
                "world_state_observation": True,
            },
        }

        result = self.mod.evaluate_intent_alignment_scenario(
            scenario=scenario,
            host_tools_set={tool.lower() for tool in runner_health["allowed_host_tools"]},
            runner_health=runner_health,
        )

        self.assertTrue(result["passed"])
        self.assertTrue(result["checks"]["expected_generic_operator_plan_match"])
        self.assertTrue(result["checks"]["expected_memory_bucket_excludes_match"])
        self.assertTrue(result["checks"]["expected_supersedes_previous_goal_match"])


if __name__ == "__main__":
    unittest.main()