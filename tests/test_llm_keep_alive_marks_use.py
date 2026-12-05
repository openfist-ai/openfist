"""Every Ollama call must mark the LLM as used, or unpinning it becomes a bug.

The broker ranks eviction by `idle / cold_start`. The LLM is loaded by Ollama, not by the
broker, so nothing was ever marking it as used -- its idle time only grew. That was harmless
while it was pinned. The moment it stopped being pinned (2026-09-05) it became the difference
between "protected on merit" and "evicted between two steps of the same agent run".

So the keep_alive value and the use marker come from one function, and this test is what
stops a future call site from reading the env var directly and quietly skipping the marker.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

SERVICE = Path(__file__).resolve().parents[1] / "openfist-service" / "openfist_main.py"
SOURCE = SERVICE.read_text(encoding="utf-8")


def test_no_request_body_reads_the_keep_alive_env_var_directly():
    offenders = [
        line.strip()
        for line in SOURCE.splitlines()
        if '"keep_alive"' in line and "OPENFIST_LLM_KEEP_ALIVE" in line
    ]
    assert not offenders, (
        f"these call sites build keep_alive without marking the LLM as used: {offenders}. "
        f"Use llm_keep_alive_marking_use() instead.")


def test_every_ollama_body_gets_keep_alive_from_the_one_function():
    """The one exception is the broker's own unload, which sends a literal 0 to let go."""
    values = [v.strip() for v in re.findall(r'"keep_alive":\s*([^,\n]+)', SOURCE)]
    assert values, "no keep_alive is sent to Ollama at all"
    inference = [v for v in values if not v.startswith("0")]
    assert inference, "no inference call sends keep_alive at all"
    for value in inference:
        assert re.search(r"llm_keep_alive_marking_use\((?:[a-z_]+)?\)", value), value   # 11db: the model may be named, so the main one is pinned


def test_the_function_actually_touches_the_broker():
    tree = ast.parse(SOURCE)
    func = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "llm_keep_alive_marking_use"
    )
    touches = [
        n for n in ast.walk(func)
        if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "touch"
    ]
    assert touches, "llm_keep_alive_marking_use does not mark the LLM as used"
    assert any(
        isinstance(arg, ast.Constant) and arg.value == "llm"
        for call in touches for arg in call.args
    ), "it touches something, but not the llm capability"


def test_marking_use_never_breaks_an_llm_call():
    """A bookkeeping failure must not cost the user their request."""
    func_src = SOURCE.split("def llm_keep_alive_marking_use", 1)[1].split("\ndef ", 1)[0]
    assert "try:" in func_src and "except" in func_src
