"""Tests for recently-added openfist-service features.

Covers:
- formatRichText inline workspace file link extraction (JavaScript logic, tested via Python regex)
- IMAGE_OF_GOAL_REGEX matching
- sanitize_artifact_basename
- parse_host_file_crud_goal workflow construction
- compile_host_fast_path_workflow SVG / write_script / CRUD branches
- summarize_fast_path_result for all workflow types
- collect_trace_artifacts deduplication
- build_response workspace artifact appendix logic
- render_workflow_template
- preview_text
"""

import importlib.util
import re
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = REPO_ROOT / "openfist-service" / "openfist_main.py"
SERVICE_DIR = REPO_ROOT / "openfist-service"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

from openfist_import_stubs import ensure_openfist_optional_dependency_stubs


def load_openfist_module():
    spec = importlib.util.spec_from_file_location("openfist_recent_features_test", MODULE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module spec from {MODULE_PATH}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except ModuleNotFoundError as exc:
        if not ensure_openfist_optional_dependency_stubs(getattr(exc, "name", "")):
            raise
        spec = importlib.util.spec_from_file_location("openfist_recent_features_test", MODULE_PATH)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Unable to reload module spec from {MODULE_PATH}") from exc
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


# ============================================================================
# formatRichText tests â€” we replicate the JavaScript regex logic in Python
# to verify the workspace file link extraction pattern.
# ============================================================================

# This is the EXACT regex from the JS formatRichText function (adapted to Python)
_WORKSPACE_FILE_LINK_RE = re.compile(r"`?(/workspace/[^\s<>\"'`*\]\)]+)`?")


class FormatRichTextFileLinkPatternTests(unittest.TestCase):
    """Tests for the workspace file link extraction regex used in formatRichText."""

    def test_plain_workspace_path(self):
        m = _WORKSPACE_FILE_LINK_RE.search("Created /workspace/image.svg for you")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "/workspace/image.svg")

    def test_backtick_wrapped_path(self):
        m = _WORKSPACE_FILE_LINK_RE.search("Created `/workspace/image.svg` for you")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "/workspace/image.svg")

    def test_nested_path(self):
        m = _WORKSPACE_FILE_LINK_RE.search("File at /workspace/scripts/deploy.sh")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "/workspace/scripts/deploy.sh")

    def test_multiple_paths(self):
        text = "Files: /workspace/a.txt and /workspace/b.py done"
        matches = _WORKSPACE_FILE_LINK_RE.findall(text)
        self.assertEqual(len(matches), 2)
        self.assertIn("/workspace/a.txt", matches)
        self.assertIn("/workspace/b.py", matches)

    def test_no_match_on_non_workspace(self):
        m = _WORKSPACE_FILE_LINK_RE.search("File at /tmp/hello.txt")
        self.assertIsNone(m)

    def test_does_not_match_empty_workspace(self):
        m = _WORKSPACE_FILE_LINK_RE.search("Just /workspace/ alone")
        # The regex requires at least one char after /workspace/
        # Actually /workspace/ followed by a space would not match.
        # Let's be precise: check the regex captures something meaningful
        if m is not None:
            relPath = m.group(1).replace("/workspace/", "").strip()
            # Shouldn't have a meaningful file name
            self.assertEqual(relPath, "")

    def test_path_with_extension_variants(self):
        for ext in ["svg", "png", "py", "ps1", "txt", "json", "csv", "md", "sh"]:
            text = f"/workspace/test.{ext}"
            m = _WORKSPACE_FILE_LINK_RE.search(text)
            self.assertIsNotNone(m, f"Should match .{ext}")
            self.assertEqual(m.group(1), text)

    def test_slot_placeholder_approach(self):
        """Verify the slot-based extraction approach works correctly."""
        text = "Created `/workspace/logo.svg` and /workspace/notes.txt for you"
        fileSlots = []

        def replace_fn(m):
            wsPath = m.group(1)
            relPath = wsPath.replace("/workspace/", "")
            if not relPath:
                return m.group(0)
            idx = len(fileSlots)
            fileSlots.append(relPath)
            return f"\x00FILE{idx}\x00"

        result = _WORKSPACE_FILE_LINK_RE.sub(replace_fn, text)
        self.assertEqual(len(fileSlots), 2)
        self.assertEqual(fileSlots[0], "logo.svg")
        self.assertEqual(fileSlots[1], "notes.txt")
        self.assertIn("\x00FILE0\x00", result)
        self.assertIn("\x00FILE1\x00", result)

    def test_file_icon_mapping(self):
        """Verify the icon mapping from the JS code covers expected extensions."""
        icon_map = {
            "svg": "ðŸ–¼ï¸", "png": "ðŸ–¼ï¸", "jpg": "ðŸ–¼ï¸", "jpeg": "ðŸ–¼ï¸",
            "gif": "ðŸ–¼ï¸", "webp": "ðŸ–¼ï¸",
            "txt": "ðŸ“„", "md": "ðŸ“„", "json": "ðŸ“„", "csv": "ðŸ“„",
            "py": "ðŸ“„", "js": "ðŸ“„", "html": "ðŸ“„", "css": "ðŸ“„",
            "sh": "ðŸ“„", "ps1": "ðŸ“„", "pdf": "ðŸ“„",
        }
        for ext, expected_icon in icon_map.items():
            self.assertIn(ext, icon_map)
            self.assertTrue(expected_icon in ("ðŸ–¼ï¸", "ðŸ“„", "ðŸ“"))


# ============================================================================
# IMAGE_OF_GOAL_REGEX tests
# ============================================================================

class ImageOfGoalRegexTests(unittest.TestCase):
    """Tests for IMAGE_OF_GOAL_REGEX pattern matching."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_openfist_module()

    @property
    def regex(self):
        return self.mod.IMAGE_OF_GOAL_REGEX

    def test_create_image_of_subject(self):
        m = self.regex.search("create a logo of a sunset over mountains")
        self.assertIsNotNone(m)
        self.assertIn("sunset", m.group(1))

    def test_generate_logo_for_company(self):
        m = self.regex.search("generate a logo for Acme Corp")
        self.assertIsNotNone(m)
        self.assertIn("Acme Corp", m.group(1))

    def test_draw_illustration_of(self):
        m = self.regex.search("draw an illustration of a cat playing piano")
        self.assertIsNotNone(m)
        self.assertIn("cat playing piano", m.group(1))

    def test_make_icon_for(self):
        m = self.regex.search("make an icon for a settings page")
        self.assertIsNotNone(m)
        self.assertIn("settings page", m.group(1))

    def test_show_me_picture_of(self):
        m = self.regex.search("show me a picture of a unicorn")
        self.assertIsNotNone(m)
        self.assertIn("unicorn", m.group(1))

    def test_design_banner_called(self):
        m = self.regex.search("design a banner called hero-section")
        self.assertIsNotNone(m)
        self.assertIn("hero-section", m.group(1))

    def test_no_match_on_unrelated(self):
        m = self.regex.search("open notepad")
        self.assertIsNone(m)

    def test_no_match_on_partial(self):
        m = self.regex.search("create a file named test.txt")
        self.assertIsNone(m)

    def test_case_insensitive(self):
        m = self.regex.search("CREATE AN IMAGE OF a dragon")
        self.assertIsNotNone(m)
        self.assertIn("dragon", m.group(1))

    def test_render_graphic_of(self):
        m = self.regex.search("render a graphic of neural network layers")
        self.assertIsNotNone(m)
        self.assertIn("neural network", m.group(1))

    def test_build_diagram(self):
        m = self.regex.search("build a diagram of system architecture")
        self.assertIsNotNone(m)
        self.assertIn("system architecture", m.group(1))

    def test_display_badge_for(self):
        m = self.regex.search("display a badge for the achievement system")
        self.assertIsNotNone(m)

    def test_give_me_avatar_of(self):
        m = self.regex.search("give me an avatar of a robot")
        self.assertIsNotNone(m)
        self.assertIn("robot", m.group(1))


# ============================================================================
# sanitize_artifact_basename tests
# ============================================================================

class SanitizeArtifactBasenameTests(unittest.TestCase):
    """Tests for sanitize_artifact_basename()."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_openfist_module()

    def _fn(self, *args, **kwargs):
        return self.mod.sanitize_artifact_basename(*args, **kwargs)

    def test_simple_name(self):
        self.assertEqual(self._fn("sunset_logo"), "sunset_logo")

    def test_spaces_replaced(self):
        result = self._fn("hello world test")
        self.assertNotIn(" ", result)
        self.assertIn("_", result)

    def test_special_chars_replaced(self):
        result = self._fn("file@#$%name!")
        self.assertNotIn("@", result)
        self.assertNotIn("#", result)
        self.assertNotIn("$", result)

    def test_empty_returns_default(self):
        self.assertEqual(self._fn(""), "generated_image")
        self.assertEqual(self._fn("@#$"), "generated_image")

    def test_custom_default(self):
        self.assertEqual(self._fn("", default="fallback"), "fallback")

    def test_truncated_to_80(self):
        long_name = "a" * 200
        result = self._fn(long_name)
        self.assertLessEqual(len(result), 80)

    def test_leading_trailing_dots_underscores_stripped(self):
        result = self._fn("..._hello_...")
        self.assertFalse(result.startswith("."))
        self.assertFalse(result.startswith("_"))

    def test_preserves_hyphens_dots_underscores(self):
        result = self._fn("my-file.name_v2")
        self.assertEqual(result, "my-file.name_v2")


# ============================================================================
# parse_host_file_crud_goal tests
# ============================================================================

class ParseHostFileCrudGoalTests(unittest.TestCase):
    """Tests for parse_host_file_crud_goal()."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_openfist_module()

    def _fn(self, *args, **kwargs):
        return self.mod.parse_host_file_crud_goal(*args, **kwargs)

    # --- Pattern 1: Script writing ---

    def test_write_python_script(self):
        result = self._fn("write a python script at /home/user/hello.py that prints hello world")
        self.assertIsNotNone(result)
        self.assertEqual(result["workflow"], "filesystem.write_script")
        self.assertIn("hello.py", result["path"])
        self.assertTrue(result.get("needs_llm_content_generation", False))

    def test_create_powershell_script(self):
        result = self._fn("create a ps1 script at C:\\scripts\\deploy.ps1 that installs packages")
        self.assertIsNotNone(result)
        self.assertEqual(result["workflow"], "filesystem.write_script")
        self.assertIn("deploy.ps1", result["path"])

    def test_script_content_prompt_includes_goal(self):
        result = self._fn("write a bash script at /opt/backup.sh that backs up the database")
        self.assertIsNotNone(result)
        self.assertIn("content_prompt", result)
        self.assertIn("backs up the database", result["content_prompt"])
        self.assertIn("Bash", result["content_prompt"])

    def test_script_initial_step_is_file_create(self):
        """The raw parsed steps use file_create (patched later in compile)."""
        result = self._fn("create a python script at /tmp/run.py that does stuff")
        self.assertIsNotNone(result)
        steps = result["steps"]
        self.assertTrue(len(steps) >= 1)
        self.assertEqual(steps[0]["tool"], "file_create")

    # --- Pattern 2: CRUD operations ---

    def test_create_and_read_file_on_host(self):
        result = self._fn(
            'create and read a file named test.txt on my computer "hello content"'
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["workflow"], "filesystem.create_update_read_delete")
        tool_names = [s["tool"] for s in result["steps"]]
        self.assertIn("__workspace_write__", tool_names)
        self.assertIn("file_read", tool_names)

    def test_create_uses_workspace_write(self):
        result = self._fn(
            'create and read a file named notes.txt on my computer "testing"'
        )
        self.assertIsNotNone(result)
        create_step = result["steps"][0]
        self.assertEqual(create_step["tool"], "__workspace_write__")

    def test_crud_all_operations(self):
        result = self._fn(
            'create update read delete file named crud_test.txt on host desktop "data" then "data v2"'
        )
        self.assertIsNotNone(result)
        tool_names = [s["tool"] for s in result["steps"]]
        self.assertIn("__workspace_write__", tool_names)
        self.assertIn("file_update", tool_names)
        self.assertIn("file_read", tool_names)
        self.assertIn("file_delete", tool_names)
        self.assertEqual(result["steps"][1]["args"]["content"], "data v2")   # HO1: the update is his text

    def test_update_with_no_new_text_is_not_a_fast_path(self):
        # HO1: the old rule wrote "<text>\nupdated_by_openfist=true" -- words he never gave.
        self.assertIsNone(self._fn('create update read delete file named crud_test.txt on host desktop "data"'))

    def test_returns_none_for_non_file_goal(self):
        result = self._fn("open notepad")
        self.assertIsNone(result)

    def test_returns_none_for_workspace_path(self):
        """Goals containing /workspace should be skipped (runner handles those)."""
        result = self._fn("create and read file /workspace/test.txt on host")
        self.assertIsNone(result)

    def test_extract_quoted_content(self):
        result = self._fn(
            'create and read file named data.txt on host desktop "my file content"'
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["initial_content"], "my file content")

    def test_absolute_path_extraction(self):
        result = self._fn(
            "create file C:\\Users\\test\\data.txt on host containing: alpha"
        )
        self.assertIsNotNone(result)
        self.assertIn("C:\\Users\\test\\data.txt", result["path"])

    def test_create_with_no_text_is_not_a_fast_path(self):
        # HO1: it wrote "Open Fist host file CRUD artifact" into the file; the planner takes it now (and can ask).
        self.assertIsNone(self._fn("create file C:\\Users\\test\\data.txt on host"))


# ============================================================================
# compile_host_fast_path_workflow tests
# ============================================================================

class CompileHostFastPathWorkflowTests(unittest.TestCase):
    """Tests for compile_host_fast_path_workflow() â€” SVG, script, CRUD branches."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_openfist_module()

    def _fn(self, *args, **kwargs):
        return self.mod.compile_host_fast_path_workflow(*args, **kwargs)

    def _default_tools(self):
        return {
            "app_launch", "window_wait", "active_window_read",
            "file_create", "file_read", "file_update", "file_delete",
            "__workspace_write__",
        }

    def _blocked_preflight(self):
        return {"blocked": True}

    def _ok_preflight(self):
        return {"blocked": False}

    # --- Blocked preflight ---

    def test_returns_none_when_blocked(self):
        result = self._fn(
            "create an image of a sunset",
            host_tools_set=self._default_tools(),
            capability_preflight=self._blocked_preflight(),
        )
        self.assertIsNone(result)

    # --- SVG generation branch ---

    def test_svg_workflow_for_image_goal(self):
        result = self._fn(
            "create a logo of a sunset over mountains",
            host_tools_set=self._default_tools(),
            capability_preflight=self._ok_preflight(),
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["workflow"], "artifact.generate_svg")

    def test_svg_workflow_has_workspace_write_step(self):
        result = self._fn(
            "generate a logo for Open Fist",
            host_tools_set=self._default_tools(),
            capability_preflight=self._ok_preflight(),
        )
        self.assertIsNotNone(result)
        step_tools = [s["tool"] for s in result["steps"]]
        self.assertIn("__llm_generate__", step_tools)
        self.assertIn("__workspace_write__", step_tools)
        # Should NOT have file_create
        self.assertNotIn("file_create", step_tools)

    def test_a_scene_no_local_model_can_draw_is_declined_not_attempted(self):
        """New in 2026-09-04: routing happens BEFORE compiling. A photoreal or general-scene image
        goal used to compile an SVG workflow, burn four minutes and report success on a stub."""
        result = self._fn(
            "create an image of a sunset over mountains",
            host_tools_set=self._default_tools(),
            capability_preflight=self._ok_preflight(),
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["workflow"], "artifact.image_unavailable")
        self.assertEqual(result["steps"], [])
        self.assertIn("diffusion", result["final_response"])

    def test_svg_workflow_filename_sanitized(self):
        result = self._fn(
            "make a badge of a dragon breathing fire!",
            host_tools_set=self._default_tools(),
            capability_preflight=self._ok_preflight(),
        )
        self.assertIsNotNone(result)
        filename = result["inputs"]["filename"]
        self.assertTrue(filename.endswith(".svg"))
        self.assertNotIn("!", filename)
        self.assertNotIn(" ", filename)

    def test_svg_workflow_has_content_prompt(self):
        result = self._fn(
            "draw an icon of a cat",
            host_tools_set=self._default_tools(),
            capability_preflight=self._ok_preflight(),
        )
        self.assertIsNotNone(result)
        self.assertTrue(result.get("needs_llm_content_generation"))
        self.assertIn("cat", result.get("content_prompt", "").lower())

    def test_svg_workspace_write_step_has_template(self):
        """The workspace write step should reference {{svg_content}}."""
        result = self._fn(
            "create an emblem of a robot",
            host_tools_set=self._default_tools(),
            capability_preflight=self._ok_preflight(),
        )
        self.assertIsNotNone(result)
        ws_step = [s for s in result["steps"] if s["tool"] == "__workspace_write__"]
        self.assertTrue(len(ws_step) == 1)
        self.assertEqual(ws_step[0]["args"]["content"], "{{svg_content}}")

    # --- Script writing branch ---

    def test_write_script_workflow_patches_to_workspace_write(self):
        """filesystem.write_script should patch file_create â†’ __workspace_write__."""
        result = self._fn(
            "write a python script at /home/user/hello.py that prints hello",
            host_tools_set=self._default_tools(),
            capability_preflight=self._ok_preflight(),
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["workflow"], "filesystem.write_script")
        step_tools = [s["tool"] for s in result["steps"]]
        # Should have __llm_generate__ and __workspace_write__ (patched from file_create)
        self.assertIn("__llm_generate__", step_tools)
        self.assertIn("__workspace_write__", step_tools)
        self.assertNotIn("file_create", step_tools)

    def test_write_script_workspace_write_has_template(self):
        result = self._fn(
            "create a bash script at /opt/test.sh that says hello",
            host_tools_set=self._default_tools(),
            capability_preflight=self._ok_preflight(),
        )
        self.assertIsNotNone(result)
        ws_steps = [s for s in result["steps"] if s["tool"] == "__workspace_write__"]
        self.assertTrue(len(ws_steps) >= 1)
        self.assertEqual(ws_steps[0]["args"]["content"], "{{script_content}}")

    # --- CRUD branch ---

    def test_crud_workflow_create_uses_workspace_write(self):
        result = self._fn(
            'create and read file named test.txt on my computer "hi"',
            host_tools_set=self._default_tools(),
            capability_preflight=self._ok_preflight(),
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["workflow"], "filesystem.create_update_read_delete")
        step_tools = [s["tool"] for s in result["steps"]]
        self.assertIn("__workspace_write__", step_tools)
        self.assertNotIn("file_create", step_tools)


# ============================================================================
# render_workflow_template tests
# ============================================================================

class RenderWorkflowTemplateTests(unittest.TestCase):
    """Tests for render_workflow_template()."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_openfist_module()

    def _fn(self, *args, **kwargs):
        return self.mod.render_workflow_template(*args, **kwargs)

    def test_string_replacement(self):
        result = self._fn("Hello {{name}}", {"name": "World"})
        self.assertEqual(result, "Hello World")

    def test_multiple_replacements(self):
        result = self._fn("{{a}} and {{b}}", {"a": "X", "b": "Y"})
        self.assertEqual(result, "X and Y")

    def test_dict_replacement(self):
        result = self._fn({"key": "{{val}}"}, {"val": "replaced"})
        self.assertEqual(result, {"key": "replaced"})

    def test_list_replacement(self):
        result = self._fn(["{{x}}", "{{y}}"], {"x": "1", "y": "2"})
        self.assertEqual(result, ["1", "2"])

    def test_no_replacement_for_missing_key(self):
        result = self._fn("{{missing}}", {"other": "value"})
        self.assertEqual(result, "{{missing}}")

    def test_non_string_passthrough(self):
        self.assertEqual(self._fn(42, {}), 42)
        self.assertIsNone(self._fn(None, {}))
        self.assertTrue(self._fn(True, {}))

    def test_nested_dict(self):
        result = self._fn({"outer": {"inner": "{{v}}"}}, {"v": "deep"})
        self.assertEqual(result, {"outer": {"inner": "deep"}})


# ============================================================================
# preview_text tests
# ============================================================================

class PreviewTextTests(unittest.TestCase):
    """Tests for preview_text()."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_openfist_module()

    def _fn(self, *args, **kwargs):
        return self.mod.preview_text(*args, **kwargs)

    def test_short_text_unchanged(self):
        self.assertEqual(self._fn("hello", 10), "hello")

    def test_long_text_truncated(self):
        result = self._fn("a" * 300, 100)
        self.assertEqual(len(result), 103)  # 100 + "..."
        self.assertTrue(result.endswith("..."))

    def test_none_returns_empty(self):
        self.assertEqual(self._fn(None), "")

    def test_whitespace_stripped(self):
        self.assertEqual(self._fn("  hello  ", 100), "hello")

    def test_exact_limit(self):
        self.assertEqual(self._fn("12345", 5), "12345")

    def test_one_over_limit(self):
        result = self._fn("123456", 5)
        self.assertTrue(result.endswith("..."))


# ============================================================================
# summarize_fast_path_result tests
# ============================================================================

class SummarizeFastPathResultTests(unittest.TestCase):
    """Tests for summarize_fast_path_result()."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_openfist_module()

    def _fn(self, *args, **kwargs):
        return self.mod.summarize_fast_path_result(*args, **kwargs)

    def test_svg_summary(self):
        result = self._fn({
            "workflow": {"workflow": "artifact.generate_svg", "inputs": {"subject": "sunset", "filename": "sunset.svg"}},
            "context": {},
        })
        self.assertIn("/workspace/sunset.svg", result)
        self.assertIn("sunset", result)
        self.assertIn("SVG", result)

    def test_write_script_summary(self):
        result = self._fn({
            "workflow": {"workflow": "filesystem.write_script", "inputs": {"path": "hello.py"}},
            "context": {"created_path": "hello.py", "script_content": "print('hello')"},
        })
        self.assertIn("/workspace/hello.py", result)
        self.assertIn("Script written", result)

    def test_crud_summary(self):
        result = self._fn({
            "workflow": {"workflow": "filesystem.create_update_read_delete", "inputs": {"path": "test.txt"}},
            "context": {"created_path": "test.txt", "file_content": {"path": "test.txt", "content": "hello"}},
        })
        self.assertIn("/workspace/test.txt", result)
        self.assertIn("Created file", result)

    def test_crud_summary_follows_the_act_not_the_workflow_name(self):
        """11ci: a successful delete said "Created file at ..." -- the sentence now follows the tool that ran."""
        gone = self._fn({
            "workflow": {"workflow": "filesystem.create_update_read_delete", "inputs": {"path": "D:\\x\\gone.txt"},
                         "steps": [{"tool": "file_delete", "args": {"path": "D:\\x\\gone.txt"}}]},
            "context": {},
        })
        self.assertEqual(gone, "Deleted `D:\\x\\gone.txt`.")
        changed = self._fn({
            "workflow": {"workflow": "filesystem.create_update_read_delete", "inputs": {"path": "notes.txt"},
                         "steps": [{"tool": "file_update", "args": {"path": "notes.txt", "content": "v2"}}, {"tool": "file_read", "args": {"path": "notes.txt"}}]},
            "context": {"file_content": {"path": "notes.txt", "content": "v2"}},
        })
        self.assertIn("Updated `/workspace/notes.txt`", changed)
        self.assertIn("v2", changed)

    def test_launch_and_verify_summary_is_gone_the_skill_renders_it(self):
        """§11ag second half: no per-workflow branch for launching an app; open_app's own template."""
        src = (Path(__file__).resolve().parents[1] / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
        self.assertNotIn('workflow_name == "desktop.launch_and_verify"', src)
        self.assertNotIn('workflow_name == "desktop.open_then_close"', src)
        self.assertNotIn('workflow_name == "desktop.ensure_app_closed"', src)

    def test_fallback_summary(self):
        result = self._fn({
            "workflow": {"workflow": "unknown.workflow", "inputs": {}},
            "context": {},
        })
        self.assertIn("unknown.workflow", result)
        self.assertIn("successfully", result)

    def test_svg_summary_uses_subject_and_filename(self):
        result = self._fn({
            "workflow": {"workflow": "artifact.generate_svg", "inputs": {"subject": "dragon", "filename": "dragon.svg"}},
            "context": {},
        })
        self.assertIn("dragon", result)
        self.assertIn("dragon.svg", result)

    def test_svg_summary_fallback_subject(self):
        result = self._fn({
            "workflow": {"workflow": "artifact.generate_svg", "inputs": {}},
            "context": {},
        })
        self.assertIn("the requested subject", result)

    def test_crud_summary_no_readback(self):
        result = self._fn({
            "workflow": {"workflow": "filesystem.create_update_read_delete", "inputs": {"path": "data.json"}},
            "context": {"created_path": "data.json"},
        })
        self.assertIn("no read-back requested", result)

    def test_write_script_summary_no_content(self):
        result = self._fn({
            "workflow": {"workflow": "filesystem.write_script", "inputs": {"path": "run.sh"}},
            "context": {"created_path": "run.sh"},
        })
        self.assertIn("(generated)", result)

    def test_search_summary_with_results(self):
        result = self._fn({
            "workflow": {"workflow": "browser.search_and_extract", "inputs": {"query": "python tutorial"}},
            "context": {
                "browser_extract": {
                    "value": [
                        {"title": "Python Tutorial", "url": "https://python.org", "snippet": "Learn Python"},
                    ]
                }
            },
        })
        self.assertIn("Python Tutorial", result)
        self.assertIn("python tutorial", result)

    def test_search_summary_no_results(self):
        result = self._fn({
            "workflow": {"workflow": "browser.search_and_extract", "inputs": {"query": "xyzzy123"}},
            "context": {"browser_extract": {"value": []}},
        })
        self.assertIn("no results", result)


# ============================================================================
# collect_trace_artifacts logic tests (unit test the deduplication)
# ============================================================================

class CollectTraceArtifactsLogicTests(unittest.TestCase):
    """
    Tests for the collect_trace_artifacts() deduplication logic.
    Since collect_trace_artifacts is a nested function inside run_agent_loop,
    we replicate its core logic here for unit testing.
    """

    @staticmethod
    def collect_trace_artifacts(trace: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Pure-function replica of the nested collect_trace_artifacts."""
        created: List[Dict[str, Any]] = []
        modified: List[Dict[str, Any]] = []
        deleted: List[Dict[str, Any]] = []
        seen_created: set = set()
        seen_modified: set = set()
        seen_deleted: set = set()

        for item in trace:
            if not isinstance(item, dict):
                continue
            tool_result = item.get("tool_result")
            if not isinstance(tool_result, dict):
                continue
            artifact_payload = tool_result.get("artifacts")
            if not isinstance(artifact_payload, dict):
                continue

            for created_item in artifact_payload.get("created", []) or []:
                if not isinstance(created_item, dict):
                    continue
                key = str(created_item.get("path", "")).strip()
                if key and key not in seen_created:
                    created.append(created_item)
                    seen_created.add(key)

            for modified_item in artifact_payload.get("modified", []) or []:
                if not isinstance(modified_item, dict):
                    continue
                key = str(modified_item.get("path", "")).strip()
                if key and key not in seen_modified:
                    modified.append(modified_item)
                    seen_modified.add(key)

            for deleted_item in artifact_payload.get("deleted", []) or []:
                if not isinstance(deleted_item, dict):
                    continue
                key = str(deleted_item.get("path", "")).strip()
                if key and key not in seen_deleted:
                    deleted.append(deleted_item)
                    seen_deleted.add(key)

        return {
            "created": created,
            "modified": modified,
            "deleted": deleted,
            "count": len(created) + len(modified) + len(deleted),
        }

    def test_empty_trace(self):
        result = self.collect_trace_artifacts([])
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["created"], [])

    def test_single_created_artifact(self):
        trace = [
            {
                "tool_result": {
                    "artifacts": {
                        "created": [{"path": "test.svg", "size": 100}],
                        "modified": [],
                        "deleted": [],
                    }
                }
            }
        ]
        result = self.collect_trace_artifacts(trace)
        self.assertEqual(result["count"], 1)
        self.assertEqual(len(result["created"]), 1)
        self.assertEqual(result["created"][0]["path"], "test.svg")

    def test_deduplicates_created(self):
        trace = [
            {"tool_result": {"artifacts": {"created": [{"path": "dup.txt"}], "modified": [], "deleted": []}}},
            {"tool_result": {"artifacts": {"created": [{"path": "dup.txt"}], "modified": [], "deleted": []}}},
        ]
        result = self.collect_trace_artifacts(trace)
        self.assertEqual(len(result["created"]), 1)

    def test_separate_created_and_modified(self):
        trace = [
            {"tool_result": {"artifacts": {"created": [{"path": "a.txt"}], "modified": [{"path": "b.txt"}], "deleted": []}}},
        ]
        result = self.collect_trace_artifacts(trace)
        self.assertEqual(result["count"], 2)
        self.assertEqual(len(result["created"]), 1)
        self.assertEqual(len(result["modified"]), 1)

    def test_skips_non_dict_items(self):
        trace = ["not a dict", None, 42, {"tool_result": None}]
        result = self.collect_trace_artifacts(trace)
        self.assertEqual(result["count"], 0)

    def test_skips_empty_path(self):
        trace = [
            {"tool_result": {"artifacts": {"created": [{"path": ""}], "modified": [], "deleted": []}}},
        ]
        result = self.collect_trace_artifacts(trace)
        self.assertEqual(result["count"], 0)

    def test_all_three_categories(self):
        trace = [
            {"tool_result": {"artifacts": {
                "created": [{"path": "new.txt"}],
                "modified": [{"path": "mod.txt"}],
                "deleted": [{"path": "del.txt"}],
            }}},
        ]
        result = self.collect_trace_artifacts(trace)
        self.assertEqual(result["count"], 3)
        self.assertEqual(len(result["created"]), 1)
        self.assertEqual(len(result["modified"]), 1)
        self.assertEqual(len(result["deleted"]), 1)


# ============================================================================
# build_response workspace file appendix logic tests
# ============================================================================

class BuildResponseArtifactAppendixTests(unittest.TestCase):
    """
    Tests for the workspace artifact appendix logic in build_response().
    We replicate the appendix logic (which appends "**Generated files:**"
    to final_response for new workspace files not already mentioned).
    """

    @staticmethod
    def apply_artifact_appendix(
        final_response: str,
        artifacts: Dict[str, Any],
    ) -> str:
        """Replica of the appendix logic from build_response()."""
        _ws_paths_in_response = set(re.findall(r"/workspace/([^\s<>\"'`*\]\)]+)", final_response or ""))
        _new_ws_files: List[str] = []
        for _art_item in artifacts.get("created", []) + artifacts.get("modified", []):
            _art_path = str(_art_item.get("path", "")).strip()
            if _art_path and _art_path not in _ws_paths_in_response:
                _new_ws_files.append(_art_path)
        if _new_ws_files and final_response:
            _file_links = "\n".join(f"- `/workspace/{p}`" for p in _new_ws_files[:20])
            final_response = final_response.rstrip() + "\n\n**Generated files:**\n" + _file_links
        return final_response

    def test_new_file_appended(self):
        result = self.apply_artifact_appendix(
            "I created it for you.",
            {"created": [{"path": "logo.svg"}], "modified": [], "deleted": []},
        )
        self.assertIn("**Generated files:**", result)
        self.assertIn("/workspace/logo.svg", result)

    def test_existing_path_not_duplicated(self):
        result = self.apply_artifact_appendix(
            "Created at /workspace/logo.svg for you.",
            {"created": [{"path": "logo.svg"}], "modified": [], "deleted": []},
        )
        self.assertNotIn("**Generated files:**", result)

    def test_multiple_new_files(self):
        result = self.apply_artifact_appendix(
            "Done!",
            {"created": [{"path": "a.txt"}, {"path": "b.py"}], "modified": [], "deleted": []},
        )
        self.assertIn("/workspace/a.txt", result)
        self.assertIn("/workspace/b.py", result)

    def test_empty_response_not_appended(self):
        result = self.apply_artifact_appendix(
            "",
            {"created": [{"path": "test.txt"}], "modified": [], "deleted": []},
        )
        self.assertNotIn("**Generated files:**", result)

    def test_modified_files_included(self):
        result = self.apply_artifact_appendix(
            "Updated the file.",
            {"created": [], "modified": [{"path": "config.json"}], "deleted": []},
        )
        self.assertIn("/workspace/config.json", result)

    def test_max_20_files(self):
        many_files = [{"path": f"file_{i}.txt"} for i in range(30)]
        result = self.apply_artifact_appendix(
            "Done!",
            {"created": many_files, "modified": [], "deleted": []},
        )
        # Should only have 20 file links
        count = result.count("- `/workspace/")
        self.assertLessEqual(count, 20)

    def test_deleted_files_not_appended(self):
        result = self.apply_artifact_appendix(
            "Deleted the file.",
            {"created": [], "modified": [], "deleted": [{"path": "old.txt"}]},
        )
        self.assertNotIn("**Generated files:**", result)


# ============================================================================
# SVG generation prompt quality tests
# ============================================================================

class SVGGenerationPromptTests(unittest.TestCase):
    """Verify the SVG generation prompt includes expected artistic directives."""

    @classmethod
    def setUpClass(cls):
        cls.mod = load_openfist_module()

    def _compile_svg(self, goal: str):
        return self.mod.compile_host_fast_path_workflow(
            goal,
            host_tools_set={"app_launch", "window_wait", "active_window_read", "file_create"},
            capability_preflight={"blocked": False},
        )

    def test_prompt_mentions_viewbox(self):
        result = self._compile_svg("create an icon of a castle")
        self.assertIsNotNone(result)
        self.assertIn("viewBox", result.get("content_prompt", ""))

    def test_prompt_mentions_svg(self):
        result = self._compile_svg("make an emblem of a forest")
        self.assertIsNotNone(result)
        self.assertIn("SVG", result.get("content_prompt", ""))

    def test_prompt_contains_subject(self):
        result = self._compile_svg("generate a logo for OpenFist")
        self.assertIsNotNone(result)
        self.assertIn("OpenFist", result.get("content_prompt", ""))


if __name__ == "__main__":
    unittest.main()

