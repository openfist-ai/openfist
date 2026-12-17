"""10bg CAP2 C3 (2026-12-17): a plan step names a tool that exists, or it never takes a step.

The run records (CAP1's baseline and the C1/C2 before-runs) showed the step loop spending whole steps on tool names
nobody has: `computer_control` x25 in one run (1008), `browser_action` x6 (970), `click_element` x4 and `get_ui_tree`
(950), `observe_ui_tree` and `get_text` (969). Every one came from a replan: the first plan is written with the tool
catalog in front of the planner, the replanner's prompt had none, so it guessed. Each guessed step was popped, refused
as "does not exist" and the next guessed step popped after it, one wasted step each. A placeholder coordinate went
further: `click` {"point": [0, 0]} was coerced to `mouse_click` and clicked the corner of the screen (970).

Two guarantees, one place each:
- `replan_system_prompt` gives the replanner the same catalog the step prompt has.
- `admit_plan_step` is asked for every speculative step as it is popped (the one place plan steps become actions):
  a known tool, or a name `tool_dispatch.resolve_pseudo_tool` maps to one, goes on; anything else, or a click or
  move at a placeholder point, is dropped there, so the decision model (which has the catalog) decides that step.
"""

from typing import Any, Dict, Iterable, Optional, Tuple

from tool_dispatch import resolve_pseudo_tool

# Tools whose arguments are a screen point; (0, 0) there is the planner's placeholder, never a target it read.
POINT_TOOLS = frozenset({"mouse_click", "mouse_move", "mouse_double_click", "mouse_drag", "click", "double_click"})


def replan_system_prompt(host_tools_text: str) -> str:
    return (
        "You are Open Fist replanner. Generate a JSON execution plan "
        "with 'plan_steps' array. Each step has 'kind' (run_tool/run_command/respond), "
        "'tool', 'args', and 'description'. Only include steps still needed. "
        f"A run_tool step's 'tool' is exactly one of these names, never another: {host_tools_text or '(none)'}. "
        "A step that needs something you have not read yet (an element id, a screen point) observes first "
        "(ui_tree, ui_find, screenshot); never put a placeholder id or the point [0, 0] in a step."
    )


def _point(args: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    raw = args.get("point") if args.get("point") is not None else args.get("position")
    try:
        if isinstance(raw, (list, tuple)) and len(raw) >= 2:
            return float(raw[0]), float(raw[1])
        if isinstance(raw, dict) and "x" in raw and "y" in raw:
            return float(raw["x"]), float(raw["y"])
        if "x" in args and "y" in args:
            return float(args["x"]), float(args["y"])
    except (TypeError, ValueError):
        return None
    return None


def placeholder_point(tool: str, args: Any) -> bool:
    """A click or move at (0, 0): the planner's 'once its coordinates are identified', not a point it read."""
    if str(tool or "").strip().lower() not in POINT_TOOLS or not isinstance(args, dict):
        return False
    return _point(args) == (0.0, 0.0)


def admit_plan_step(decision: Optional[Dict[str, Any]], host_tools_set: Iterable[str]) -> Tuple[Optional[Dict[str, Any]], str]:
    """(the decision to run, '') or (None, why it was dropped). Only run_tool decisions are judged; the rest pass."""
    if not isinstance(decision, dict) or decision.get("action") != "run_tool":
        return decision, ""
    tools = {str(t).lower() for t in host_tools_set}
    name = str(decision.get("tool") or "").strip()
    args = decision.get("args") if isinstance(decision.get("args"), dict) else {}
    real, real_args = name.lower(), args
    if real not in tools:
        resolved = resolve_pseudo_tool(name, args, tools)
        if resolved is None:
            return None, f"the plan named '{name}', which is not a tool here"
        real, real_args = resolved
    if placeholder_point(real, real_args) or placeholder_point(name, args):
        return None, f"the plan's '{name}' was at the placeholder point (0, 0), not a point anything read"
    return decision, ""
