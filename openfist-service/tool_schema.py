"""10bh LU1 (2026-12-18): a planner or step answer cannot name a tool that does not exist.

The planner and the step decoded under Ollama's plain `"format": "json"` (any JSON object), so a wrong tool name was
caught only after the model had written it: CAP2 C3 (`plan_step_tools.admit_plan_step`) drops such a plan step, the
loop refuses such a step decision (`invalid_tool_name`), each one a lost call. Here the call's `format` is a JSON schema
built from the tools THIS run may use: the tool field is an enum of them, so the decoder cannot write another name, and
each action carries the fields the loop's parse expects (`is_valid_step_decision`, `decision_from_semantic_plan_step`).

One chokepoint: `options(kind, tools)` gives the call's `_format` (merged into `llm_call_options`), or nothing when
the switch is off, JSON mode is off, the kind is not a planner or step, or the run has no tools. The switch is
`OPENFIST_LLM_TOOL_SCHEMA` (default off until the bench says it is better: a 2026 study, arxiv 2606.25605, found a
schema can suppress tool calls in some open models).
"""

import os
from typing import Any, Dict, Iterable, List

_OFF = {"0", "false", "no", "off", ""}

# The loop's actions (openfist_main.STEP_DECISION_ACTIONS); "analyze" is accepted there but no prompt offers it.
_FREE_OBJECT: Dict[str, Any] = {"type": "object"}
_EXPECT: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "window_title_contains": {"type": "string"},
        "text_visible": {"type": "string"},
        "process_running": {"type": "string"},
        "process_not_running": {"type": "string"},
        "file_contains": {"type": "object", "properties": {"path": {"type": "string"}, "text": {"type": "string"}}},
    },
}


def enabled() -> bool:
    if os.getenv("OPENFIST_LLM_JSON_MODE", "true").strip().lower() in _OFF - {""}:
        return False
    return os.getenv("OPENFIST_LLM_TOOL_SCHEMA", "false").strip().lower() not in _OFF


def tool_names(tools: Iterable[Any]) -> List[str]:
    """The run's tool names, lower-cased, de-duplicated, sorted (a stable schema keeps Ollama's grammar cache warm)."""
    return sorted({str(t).strip().lower() for t in (tools or []) if str(t or "").strip()})


def _call(names: List[str]) -> Dict[str, Any]:
    return {"type": "object", "properties": {"tool": {"type": "string", "enum": names}, "args": _FREE_OBJECT},
            "required": ["tool", "args"]}


def step_schema(tools: Iterable[Any]) -> Dict[str, Any]:
    """One step decision, as the step prompt's choices: run_tool (a listed tool), run_command, respond, or parallel."""
    names = tool_names(tools)
    reason = {"type": "string"}
    return {"anyOf": [
        {"type": "object", "properties": {
            "action": {"const": "run_tool"}, "tool": {"type": "string", "enum": names}, "args": _FREE_OBJECT,
            "reason": reason, "confidence": {"type": "number"}, "expect": _EXPECT},
         "required": ["action", "tool", "args", "reason"]},
        {"type": "object", "properties": {"action": {"const": "run_command"}, "command": {"type": "string"}, "reason": reason},
         "required": ["action", "command"]},
        {"type": "object", "properties": {"action": {"const": "respond"}, "response": {"type": "string"}},
         "required": ["action", "response"]},
        {"type": "object", "properties": {"action": {"const": "run_tools_parallel"},
                                          "tool_calls": {"type": "array", "items": _call(names), "minItems": 2},
                                          "reason": reason},
         "required": ["action", "tool_calls"]},
    ]}


def plan_schema(tools: Iterable[Any]) -> Dict[str, Any]:
    """The Stage-1 plan and the replan: the planner prompt's shape, a run_tool step's tool one of the run's tools."""
    names = tool_names(tools)
    text = {"type": "string"}

    # Field order is the planner prompt's template order, and the template's own fields are required: Ollama's grammar
    # writes required fields first, and a plan whose fields came in another order, or with its header skipped, was
    # closed after one step (2 of 3 web plans, 2026-12-18; the template's order: 6, 5 and 6 steps).
    def step(kind: Dict[str, Any], fields: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
        props = {"id": {"type": "integer"}, "kind": kind, "objective": text, **fields, "expect": _EXPECT}
        return {"type": "object", "properties": props, "required": ["id", "kind", "objective", *required]}

    item = {"anyOf": [
        step({"const": "run_tool"}, {"tool": {"type": "string", "enum": names}, "args": _FREE_OBJECT}, ["tool", "args"]),
        step({"const": "run_tools_parallel"}, {"parallel_tool_calls": {"type": "array", "items": _call(names)}},
             ["parallel_tool_calls"]),
        step({"const": "run_command"}, {"command": text}, ["command"]),
        step({"const": "respond"}, {"response": text}, ["response"]),
        step({"const": "analyze"}, {}, []),
    ]}
    return {"type": "object", "properties": {
        "intent": text, "assumptions": {"type": "array", "items": text}, "completion_criteria": text,
        "plan_steps": {"type": "array", "items": item}},
        "required": ["intent", "assumptions", "completion_criteria", "plan_steps"]}


def options(kind: str, tools: Iterable[Any]) -> Dict[str, Any]:
    """Extra call options for `llm_call_options(kind, **options(kind, tools))`: `_format` = the schema, or {}."""
    if kind not in ("planner", "step") or not enabled():
        return {}
    names = tool_names(tools)
    if not names:
        return {}
    return {"_format": plan_schema(names) if kind == "planner" else step_schema(names)}
