"""The local image backend must have exactly one door, and the broker must be behind it.

On 2026-09-05 the VRAM broker's own docstring said "every heavy call goes through here",
and it was not true: three code paths reached ``sd_webui_txt2img`` -- the agent's
``__image_generate__`` step, the ``/api/image/generate`` HTTP endpoint, and the MCP
``image_generate`` tool -- and only the MCP one asked the broker first. Nothing was
broken that day; it would have broken the first time someone added the fourth.

So this is a structural guarantee rather than an audit. "I checked all N call sites" is
worth nothing the moment someone adds site N+1; this test IS site N+1's alarm.
"""
from __future__ import annotations

import ast
import pathlib

SERVICE = pathlib.Path(__file__).resolve().parents[1] / "openfist-service" / "openfist_main.py"

DOOR = "generate_image_locally"
GPU_CALL = "sd_webui_txt2img"


def _tree() -> ast.Module:
    return ast.parse(SERVICE.read_text(encoding="utf-8"))


def _callers_of(name: str) -> list[str]:
    """Every function whose body contains a call to `name`, by enclosing function name."""
    tree = _tree()
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        if called != name:
            continue
        walker: ast.AST | None = node
        enclosing = "<module>"
        while walker is not None:
            if isinstance(walker, (ast.FunctionDef, ast.AsyncFunctionDef)):
                enclosing = walker.name
                break
            walker = parents.get(walker)
        found.append(enclosing)
    return found


def test_the_gpu_image_call_has_exactly_one_caller():
    callers = _callers_of(GPU_CALL)
    assert callers == [DOOR], (
        f"{GPU_CALL} is called from {callers!r}. It may only be called from {DOOR}(), "
        f"which asks the VRAM broker for admission first. A new call site here is a path "
        f"that can load a 7 GB model onto a card the broker believes is full."
    )


def test_the_door_asks_the_broker_before_it_touches_the_card():
    """Order matters: admission has to be decided before the model is asked to run."""
    tree = _tree()
    door = next(
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == DOOR
    )
    calls = [
        (n.func.id if isinstance(n.func, ast.Name) else getattr(n.func, "attr", ""))
        for n in ast.walk(door) if isinstance(n, ast.Call)
    ]
    assert "broker_acquire" in calls, f"{DOOR} does not ask the broker at all"
    assert "reconcile_broker_residency" in calls, (
        f"{DOOR} must reconcile residency first, or the broker decides against a table "
        f"that does not know Ollama loaded the reasoning model outside of it"
    )
    assert calls.index("broker_acquire") < calls.index(GPU_CALL), (
        "the broker is consulted after the GPU call, which is not a decision, it is a receipt"
    )


def test_the_http_endpoint_prefers_the_local_backend():
    """A local-first system whose image button only knows about hosted providers is not local-first."""
    source = SERVICE.read_text(encoding="utf-8")
    endpoint = source.split('@app.post("/api/image/generate")', 1)[1].split("\n@app.", 1)[0]
    assert "IMAGE_API_URL" in endpoint and DOOR in endpoint, (
        "/api/image/generate must try the local image backend before falling through to a "
        "hosted provider; on 2026-09-05 it answered 'No image model is configured' on a "
        "machine where SDXL-Turbo was loaded and generating in 13 seconds"
    )
