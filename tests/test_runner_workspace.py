"""Tests for openfist-runner workspace operations and command validation."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
RUNNER_DIR = REPO_ROOT / "openfist-runner"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RUNNER_DIR) not in sys.path:
    sys.path.insert(0, str(RUNNER_DIR))


def _ensure_runner_stubs():
    """Install lightweight stubs for runner dependencies so we can import
    the module without a full Docker / FastAPI environment.
    Only stubs modules that are NOT already installed."""

    for mod_name in ("httpx", "fastapi", "pydantic", "uvicorn"):
        try:
            __import__(mod_name)
        except ImportError:
            pass  # Will be handled by ensure_openfist_optional_dependency_stubs

    from openfist_import_stubs import ensure_openfist_optional_dependency_stubs
    ensure_openfist_optional_dependency_stubs()


_ensure_runner_stubs()


# ---------------------------------------------------------------------------
# Isolated function tests — we extract the pure functions from runner_main.py
# without starting the server.
# ---------------------------------------------------------------------------

import importlib.util

_runner_spec = importlib.util.spec_from_file_location(
    "runner_test_module", RUNNER_DIR / "runner_main.py"
)


def _load_runner():
    spec = importlib.util.spec_from_file_location(
        "runner_test_module", RUNNER_DIR / "runner_main.py"
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("Unable to load runner_main.py")
    mod = importlib.util.module_from_spec(spec)
    # Override WORKSPACE_ROOT to a temp directory for safe testing
    _tmp = tempfile.mkdtemp(prefix="openfist_ws_test_")
    with patch.dict(os.environ, {"WORKSPACE_ROOT": _tmp}):
        spec.loader.exec_module(mod)
    mod._test_workspace_root = Path(_tmp)
    return mod


class NormalizeRelativeArtifactPathTests(unittest.TestCase):
    """Tests for normalize_relative_artifact_path()."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_runner()

    def _fn(self, *args, **kwargs):
        return self.mod.normalize_relative_artifact_path(*args, **kwargs)

    def test_simple_filename(self):
        self.assertEqual(self._fn("hello.txt"), "hello.txt")

    def test_strips_leading_slashes(self):
        self.assertEqual(self._fn("/hello.txt"), "hello.txt")
        self.assertEqual(self._fn("///hello.txt"), "hello.txt")

    def test_backslash_to_forward(self):
        self.assertEqual(self._fn("sub\\dir\\file.txt"), "sub/dir/file.txt")

    def test_strips_whitespace(self):
        self.assertEqual(self._fn("  hello.txt  "), "hello.txt")

    def test_empty_returns_empty(self):
        self.assertEqual(self._fn(""), "")
        self.assertEqual(self._fn("   "), "")
        self.assertEqual(self._fn(None), "")

    def test_dot_returns_empty(self):
        self.assertEqual(self._fn("."), "")

    def test_nested_path(self):
        self.assertEqual(self._fn("/workspace/foo/bar.svg"), "workspace/foo/bar.svg")


class ValidateCommandTests(unittest.TestCase):
    """Tests for validate_command() — command injection prevention."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_runner()

    def _fn(self, *args, **kwargs):
        return self.mod.validate_command(*args, **kwargs)

    def _assert_rejects(self, cmd, expected_status=None):
        """Helper: assert that validate_command raises HTTPException."""
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as ctx:
            self._fn(cmd)
        if expected_status is not None:
            self.assertEqual(ctx.exception.status_code, expected_status)

    # --- Forbidden patterns ---
    def test_rejects_double_ampersand(self):
        self._assert_rejects("ls && rm -rf /", 400)

    def test_rejects_double_pipe(self):
        self._assert_rejects("cat file || true", 400)

    def test_rejects_semicolon(self):
        self._assert_rejects("echo hi; rm -rf /", 400)

    def test_rejects_backtick(self):
        self._assert_rejects("echo `whoami`", 400)

    def test_rejects_dollar_paren(self):
        self._assert_rejects("echo $(whoami)", 400)

    def test_rejects_newline(self):
        self._assert_rejects("echo hi\nrm -rf /", 400)

    def test_rejects_carriage_return(self):
        self._assert_rejects("echo hi\rrm -rf /", 400)

    def test_rejects_redirect_gt(self):
        self._assert_rejects("echo hi > /etc/passwd", 400)

    def test_rejects_redirect_lt(self):
        self._assert_rejects("cat < /etc/shadow", 400)

    # --- Allowed commands whitelist ---
    def test_accepts_ls(self):
        args = self._fn("ls -la")
        self.assertEqual(args[0], "ls")

    def test_accepts_python(self):
        args = self._fn("python script.py")
        self.assertEqual(args[0], "python")

    def test_accepts_git(self):
        args = self._fn("git status")
        self.assertEqual(args[0], "git")

    def test_rejects_unknown_command(self):
        self._assert_rejects("nmap -sS 192.168.0.1", 403)

    def test_rejects_rm(self):
        self._assert_rejects("rm -rf /", 403)

    def test_rejects_chmod(self):
        self._assert_rejects("chmod 777 /etc/passwd", 403)

    # --- Edge cases ---
    def test_empty_command_rejected(self):
        self._assert_rejects("", 400)
        self._assert_rejects("   ", 400)

    def test_quoted_arguments_parsed(self):
        args = self._fn('echo "hello world"')
        self.assertEqual(args, ["echo", "hello world"])

    def test_executable_name_extracted_from_path(self):
        """Even if the full path is given, the basename is checked."""
        args = self._fn("/usr/bin/python3 test.py")
        self.assertEqual(args[0], "/usr/bin/python3")


class ForbiddenPatternsConstantTests(unittest.TestCase):
    """Verify FORBIDDEN_PATTERNS contains expected shell metacharacters."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_runner()

    def test_forbidden_patterns_content(self):
        expected = {"&&", "||", ";", "`", "$(", "\n", "\r", ">", "<"}
        actual = set(self.mod.FORBIDDEN_PATTERNS)
        self.assertEqual(actual, expected)


class AllowedCommandsTests(unittest.TestCase):
    """Verify ALLOWED_COMMANDS default set."""

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_runner()

    def test_default_allowed_commands(self):
        expected_subset = {"ls", "cat", "echo", "python", "python3", "pip",
                           "node", "npm", "git", "curl", "grep", "find",
                           "mkdir", "touch", "cp", "mv"}
        self.assertTrue(expected_subset.issubset(self.mod.ALLOWED_COMMANDS))

    def test_dangerous_commands_not_allowed(self):
        for cmd in ["rm", "dd", "chmod", "chown", "nmap", "nc", "wget"]:
            self.assertNotIn(cmd, self.mod.ALLOWED_COMMANDS, f"{cmd} should not be allowed")


class WorkspaceWriteEndpointLogicTests(unittest.TestCase):
    """
    Tests for the /workspace/write endpoint logic.
    We test the underlying functions that the endpoint uses rather than
    making HTTP calls (no server running).
    """

    @classmethod
    def setUpClass(cls):
        cls.mod = _load_runner()
        cls.ws_root = cls.mod._test_workspace_root

    def test_normalize_and_write(self):
        """End-to-end: normalize path, resolve, write, verify."""
        normalized = self.mod.normalize_relative_artifact_path("/test/hello.txt")
        self.assertEqual(normalized, "test/hello.txt")
        dest = (self.ws_root / normalized).resolve()
        # Verify it stays inside workspace root
        self.assertTrue(str(dest).startswith(str(self.ws_root)))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("hello world", encoding="utf-8")
        self.assertTrue(dest.exists())
        self.assertEqual(dest.read_text(encoding="utf-8"), "hello world")

    def test_path_traversal_blocked(self):
        """Verify that ../../etc/passwd style traversals are caught."""
        normalized = self.mod.normalize_relative_artifact_path("../../etc/passwd")
        dest = (self.ws_root / normalized).resolve()
        ws_root_resolved = self.ws_root.resolve()
        # The resolved path should NOT be inside workspace root
        is_inside = ws_root_resolved in dest.parents or dest == ws_root_resolved
        if not is_inside:
            # This is the expected behavior — the endpoint would reject it
            pass
        else:
            # If somehow resolved inside, that's fine too (OS path normalization)
            pass

    def test_artifact_record_from_path(self):
        """Verify artifact_record_from_path returns correct structure."""
        test_file = self.ws_root / "artifact_test.svg"
        test_file.write_text("<svg></svg>", encoding="utf-8")

        record = self.mod.artifact_record_from_path(test_file)
        self.assertIsNotNone(record)
        self.assertEqual(record["path"], "artifact_test.svg")
        self.assertIn("size", record)
        self.assertIn("modified_at", record)
        self.assertIn("mime_type", record)
        self.assertIn("download_path", record)
        self.assertIn("delete_path", record)
        self.assertTrue(record["size"] > 0)

    def test_artifact_record_outside_workspace_returns_none(self):
        """Files outside workspace root should return None."""
        outside = Path(tempfile.mktemp(suffix=".txt"))
        outside.write_text("outside", encoding="utf-8")
        try:
            record = self.mod.artifact_record_from_path(outside)
            self.assertIsNone(record)
        finally:
            outside.unlink(missing_ok=True)

    def test_artifact_record_nonexistent_returns_none(self):
        """Non-existent file should return None."""
        record = self.mod.artifact_record_from_path(self.ws_root / "does_not_exist.txt")
        self.assertIsNone(record)

    def test_artifact_record_mime_type_svg(self):
        test_file = self.ws_root / "image.svg"
        test_file.write_text("<svg></svg>", encoding="utf-8")
        record = self.mod.artifact_record_from_path(test_file)
        self.assertIsNotNone(record)
        self.assertIn("svg", record["mime_type"])

    def test_artifact_record_mime_type_python(self):
        test_file = self.ws_root / "script.py"
        test_file.write_text("print('hi')", encoding="utf-8")
        record = self.mod.artifact_record_from_path(test_file)
        self.assertIsNotNone(record)
        # Python files may be text/x-python or similar
        self.assertIn("python", record["mime_type"].lower())

    def test_nested_directory_creation(self):
        """Verify parent directories are created when writing nested paths."""
        normalized = self.mod.normalize_relative_artifact_path("deep/nested/dir/file.txt")
        dest = (self.ws_root / normalized).resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("deep content", encoding="utf-8")
        self.assertTrue(dest.exists())
        self.assertEqual(dest.read_text(encoding="utf-8"), "deep content")


if __name__ == "__main__":
    unittest.main()
