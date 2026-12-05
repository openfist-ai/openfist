"""Workflow context helpers: templating, dotted-path lookups, runner payload unwrapping.

Extracted from openfist_main.py in 11bs (the seventh seam). Pure functions, no imports back.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Mapping


def render_workflow_template(value: Any, context: Dict[str, Any]) -> Any:
    if isinstance(value, str):
        rendered = value
        for key, replacement in context.items():
            rendered = rendered.replace(f"{{{{{key}}}}}", str(replacement))
        return rendered
    if isinstance(value, list):
        return [render_workflow_template(item, context) for item in value]
    if isinstance(value, dict):
        return {str(key): render_workflow_template(item, context) for key, item in value.items()}
    return value


def extract_quoted_text(goal: str) -> str:
    for pattern in [r'"([^"]+)"', r"'([^']+)'", r"`([^`]+)`"]:
        match = re.search(pattern, goal)
        if match:
            return str(match.group(1) or "").strip()
    return ""


def unwrap_runner_tool_payload(run_result: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(run_result, dict):
        return {}
    nested = run_result.get("result")
    if isinstance(nested, dict):
        nested_result = nested.get("result")
        if isinstance(nested_result, dict):
            return nested_result
        return nested
    return {}


def context_path_is_empty(context: Mapping[str, Any], dotted: str) -> bool:
    """Is this dotted path in the workflow context missing or empty? (Fallback steps hang off this.)"""
    node: Any = context
    for part in str(dotted).split("."):
        if isinstance(node, dict):
            node = node.get(part)
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            return True
        if node is None:
            return True
    if isinstance(node, (list, dict, str)):
        return len(node) == 0
    return False
