"""11bf — a knowledge answer that stops when it is answered.

PLAN.md 10d left this open: *"a knowledge answer costs ~52 s of gemma4 generation. Correct, but
worth a length cap."*

The cause was a special case wearing the shape of a default. `__llm_generate__` passed
`options_override=None` for every workflow except `artifact.generate_svg`, so everything else fell
through to the global `num_predict` of 2048 — and 2048 tokens at gemma4's rate on the 3090 is the
52 seconds. Nothing had decided a knowledge answer should be 2048 tokens long; it just never had
a budget of its own.

The trap in fixing it: a cap on its own is a WORSE bug than the wait. An answer truncated
mid-sentence is not a shorter answer, it is a broken one, and it would look exactly like the model
failing. So every budget here is paired with a prompt that asks for something that fits in it, and
the budgets differ by what the workflow actually produces — prose can be short, a runnable script
cannot be cut off at all.
"""
import ast
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SERVICE = REPO / "openfist-service"
sys.path.insert(0, str(SERVICE))
import openfist_main as mod  # noqa: E402

SVC = io.open(SERVICE / "openfist_main.py", encoding="utf-8").read()


def _strip_docstrings(text: str) -> str:
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
            if (node.body and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Constant)
                    and isinstance(node.body[0].value.value, str)):
                node.body[0].value.value = ""
    return ast.unparse(tree)


# --------------------------------------------------------------------------- the budget exists

def test_knowledge_synthesis_has_a_budget():
    options = mod.workflow_generation_options("llm.knowledge_synthesis")
    assert options and options["num_predict"] < 2048


def test_the_budget_is_big_enough_for_a_real_answer():
    # ~900 tokens is a thorough answer. Anything much smaller trades one bug for another.
    assert mod.workflow_generation_options("llm.knowledge_synthesis")["num_predict"] >= 700


def test_a_researched_answer_keeps_room_for_its_script():
    research = mod.workflow_generation_options("research.web")
    knowledge = mod.workflow_generation_options("llm.knowledge_synthesis")
    assert research["num_predict"] > knowledge["num_predict"], (
        "a researched answer leads with a runnable script; a truncated script is worthless")


def test_svg_generation_keeps_its_large_budget():
    # The one workflow that already had a considered budget must not be levelled down.
    assert mod.workflow_generation_options("artifact.generate_svg")["num_predict"] == 16384


def test_an_unlisted_workflow_still_gets_the_global_default():
    assert mod.workflow_generation_options("desktop.open_and_type") is None
    assert mod.workflow_generation_options("") is None
    assert mod.workflow_generation_options(None) is None


def test_the_options_are_copied_not_shared():
    first = mod.workflow_generation_options("research.web")
    first["num_predict"] = 1
    assert mod.workflow_generation_options("research.web")["num_predict"] != 1


# --------------------------------------------------------------------------- the cap is asked for

def test_the_knowledge_prompt_asks_for_an_answer_that_fits():
    body = _strip_docstrings(SVC)
    assert "_LENGTH_RULE" in body
    start = body.index("_LENGTH_RULE = ")
    rule = body[start:start + 700]
    assert "under 400 words" in rule
    assert "cut off is a failure" in rule, "the model has to know truncation is the failure mode"


def test_the_length_rule_reaches_the_knowledge_prompt():
    # Anchor on the step that captures the knowledge answer, not on the first mention of the
    # workflow name -- that is now the budget table.
    body = _strip_docstrings(SVC)
    start = body.index("'generated_text': 'knowledge_answer'")
    window = body[max(0, start - 1200):start]
    assert "_LENGTH_RULE" in window


def test_the_special_case_became_a_table():
    # The bug's shape was one workflow hardcoded inline and every other one defaulting by accident.
    body = _strip_docstrings(SVC)
    assert 'if _wf_name == "artifact.generate_svg"' not in body
    assert "options_override=workflow_generation_options(_wf_name)" in body


def test_every_budget_names_a_real_workflow():
    for name in mod.WORKFLOW_GENERATION_OPTIONS:
        assert name in mod.HOST_WORKFLOW_REGISTRY, name


def test_every_budget_sets_both_knobs():
    for name, options in mod.WORKFLOW_GENERATION_OPTIONS.items():
        assert "num_predict" in options, name
        assert "temperature" in options, name
