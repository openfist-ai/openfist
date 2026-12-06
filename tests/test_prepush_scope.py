"""11fp -- a pre-push runs the tests a change can reach (the owner, 2026-12-05: "The tests are causing an extreme amount
of token burn somehow"). A hub change, or not knowing what changed, still runs everything."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conftest as C  # noqa: E402


def _tree(tmp_path):
    t = tmp_path / "tests"
    (t / "integration").mkdir(parents=True)
    (t / "test_deliverable.py").write_text("import deliverable as D\n")
    (t / "integration" / "test_workflow_coverage.py").write_text("MOD.deliverable.TEXT_RUN_TOOLS\n")
    (t / "test_other.py").write_text("import scheduler\n# deliverables are not the module\n")
    (t / "test_module_split.py").write_text("")
    return tmp_path


def test_a_module_change_runs_the_tests_that_name_it(tmp_path):
    repo = _tree(tmp_path)
    scope = C.prepush_scope(["openfist-service/deliverable.py", "PLAN.md"], repo)
    assert "tests/test_deliverable.py" in scope and "tests/integration/test_workflow_coverage.py" in scope
    assert "tests/test_other.py" not in scope and "tests/test_module_split.py" in scope


def test_a_hub_or_an_unknown_change_runs_everything(tmp_path):
    repo = _tree(tmp_path)
    assert C.prepush_scope(["openfist-service/openfist_main.py"], repo) is None
    assert C.prepush_scope(["host-control-agent/requirements.txt"], repo) is None
    assert C.prepush_scope(None, repo) is None and C.prepush_scope([], repo) is None


def test_a_changed_test_file_runs_itself(tmp_path):
    repo = _tree(tmp_path)
    assert "tests/test_other.py" in C.prepush_scope(["tests/test_other.py"], repo)
