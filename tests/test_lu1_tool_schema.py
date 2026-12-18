"""10bh LU1: the planner's and the step's tool names by schema (openfist-service/tool_schema.py)."""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "openfist-service"))

import tool_schema as ts  # noqa: E402

TOOLS = {"app_launch", "Keyboard_Type", "browser_open", "browser_click", "ui_tree"}


def ok(schema, value):
    """A small validator for the subset tool_schema uses (anyOf, const, enum, type, properties, required, items)."""
    if "anyOf" in schema:
        return any(ok(s, value) for s in schema["anyOf"])
    if "const" in schema and value != schema["const"]:
        return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(value, dict) or any(k not in value for k in schema.get("required", [])):
            return False
        props = schema.get("properties")
        if props is None:
            return True
        return all(k in props and ok(props[k], v) for k, v in value.items())
    if kind == "array":
        return isinstance(value, list) and len(value) >= schema.get("minItems", 0) and all(ok(schema["items"], v) for v in value)
    if kind == "string":
        return isinstance(value, str)
    if kind == "integer":
        return isinstance(value, int)
    if kind == "number":
        return isinstance(value, (int, float))
    return True


def on(monkeypatch):
    monkeypatch.setenv("OPENFIST_LLM_TOOL_SCHEMA", "true")
    monkeypatch.delenv("OPENFIST_LLM_JSON_MODE", raising=False)


def test_off_by_default_and_with_json_mode_off(monkeypatch):
    monkeypatch.delenv("OPENFIST_LLM_TOOL_SCHEMA", raising=False)
    assert ts.options("step", TOOLS) == {}
    on(monkeypatch)
    monkeypatch.setenv("OPENFIST_LLM_JSON_MODE", "false")
    assert ts.options("planner", TOOLS) == {}


def test_only_planner_and_step_and_only_with_tools(monkeypatch):
    on(monkeypatch)
    assert ts.options("verifier", TOOLS) == {} and ts.options("step", []) == {} and ts.options("step", None) == {}
    assert set(ts.options("planner", TOOLS)) == {"_format"} and set(ts.options("step", TOOLS)) == {"_format"}


def test_the_step_takes_a_listed_tool_and_refuses_an_invented_one(monkeypatch):
    on(monkeypatch)
    schema = ts.options("step", TOOLS)["_format"]
    good = {"action": "run_tool", "tool": "keyboard_type", "args": {"text": "hi"}, "reason": "type", "confidence": 0.9}
    assert ok(schema, good)
    # the names the run records show invented (CAP2 C3: runs 1008, 970, 950) and the tool-as-action shape
    for name in ("computer_control", "browser_action", "click_element", "ui_wait"):
        assert not ok(schema, {**good, "tool": name})
    assert not ok(schema, {"action": "keyboard_type", "args": {"text": "hi"}})
    assert ok(schema, {"action": "respond", "response": "done"})
    assert not ok(schema, {"action": "respond", "response": 3})
    assert ok(schema, {"action": "run_command", "command": "dir", "reason": "list"})
    assert ok(schema, {"action": "run_tools_parallel", "tool_calls": [{"tool": "ui_tree", "args": {}},
                                                                       {"tool": "app_launch", "args": {}}]})
    assert not ok(schema, {"action": "run_tools_parallel", "tool_calls": [{"tool": "nope", "args": {}},
                                                                           {"tool": "app_launch", "args": {}}]})


def test_the_plan_keeps_the_prompts_shape_and_refuses_an_invented_tool(monkeypatch):
    on(monkeypatch)
    schema = ts.options("planner", TOOLS)["_format"]
    plan = {"intent": "x", "assumptions": [], "completion_criteria": "y", "plan_steps": [
        {"id": 1, "kind": "run_tool", "objective": "open", "tool": "browser_open", "args": {"url": "u"},
         "expect": {"window_title_contains": "u"}},
        {"id": 2, "kind": "respond", "objective": "answer", "response": "z"},
        {"id": 3, "kind": "analyze", "objective": "think"}]}
    assert ok(schema, plan)
    plan["plan_steps"][0]["tool"] = "ui_wait"
    assert not ok(schema, plan)
    # field order is the prompt template's (12-18: another order closed 2 of 3 web plans after one step)
    step = next(s for s in schema["properties"]["plan_steps"]["items"]["anyOf"] if s["properties"]["kind"] == {"const": "run_tool"})
    assert list(step["properties"])[:5] == ["id", "kind", "objective", "tool", "args"]
    assert schema["required"] == ["intent", "assumptions", "completion_criteria", "plan_steps"]


def test_the_enum_is_the_runs_tools_lower_cased_and_stable():
    assert ts.tool_names(TOOLS) == ["app_launch", "browser_click", "browser_open", "keyboard_type", "ui_tree"]
    assert ts.step_schema(TOOLS) == ts.step_schema(list(reversed(sorted(TOOLS))))


def test_every_planner_and_step_call_in_the_agent_loop_goes_through_the_chokepoint():
    main = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    calls = re.findall(r'llm_call_options\("(planner|step)"([^)]*)\)', main)
    planner = [rest for kind, rest in calls if kind == "planner"]
    assert planner and all("tool_schema.options(\"planner\"" in rest for rest in planner)
    # the two step calls in run_agent (the draft and the decision); the skill router and the slot fill have other shapes
    assert sum("tool_schema.options(\"step\"" in rest for kind, rest in calls if kind == "step") == 2
    assert "COPY tool_schema.py /app/tool_schema.py" in (ROOT / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")
