"""LLM client module — extracted from openfist_main.py (Phase 7.3).

Provides LLM interaction, JSON extraction, semantic plan normalization,
and plan step conversion for the Open Fist agent pipeline.

NOTE: This module depends on infrastructure helpers from openfist_main
(get_shared_http_client, get_llm_api, observe_span, etc.) which are
imported at call time to avoid circular imports during the decomposition
transition period.
"""

import json
import time
from typing import Any, Dict, List, Optional

import httpx


# ---------------------------------------------------------------------------
# JSON extraction
# ---------------------------------------------------------------------------

def extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    candidate_texts = [text.strip()]

    if "```" in text:
        parts = text.split("```")
        for idx in range(1, len(parts), 2):
            candidate_texts.append(parts[idx].strip().removeprefix("json").strip())

    for candidate in candidate_texts:
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    raw = text
    for start in range(len(raw)):
        if raw[start] != "{":
            continue
        depth = 0
        for end in range(start, len(raw)):
            ch = raw[end]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    snippet = raw[start : end + 1]
                    try:
                        parsed = json.loads(snippet)
                        if isinstance(parsed, dict):
                            return parsed
                    except json.JSONDecodeError:
                        break
    return None


# ---------------------------------------------------------------------------
# Parallel tool call normalization
# ---------------------------------------------------------------------------

def normalize_parallel_tool_calls(raw_calls: Any, max_calls: int) -> List[Dict[str, Any]]:
    if not isinstance(raw_calls, list):
        return []

    normalized: List[Dict[str, Any]] = []
    for raw_call in raw_calls[: max(1, int(max_calls))]:
        if not isinstance(raw_call, dict):
            continue
        tool_name = str(raw_call.get("tool", "")).strip()
        if not tool_name:
            continue
        args = raw_call.get("args")
        normalized.append(
            {
                "tool": tool_name,
                "args": args if isinstance(args, dict) else {},
            }
        )
    return normalized


# ---------------------------------------------------------------------------
# Semantic plan step → decision conversion
# ---------------------------------------------------------------------------

def decision_from_semantic_plan_step(
    plan_step: Dict[str, Any],
    max_parallel_tool_calls: int,
) -> Optional[Dict[str, Any]]:
    if not isinstance(plan_step, dict):
        return None

    kind = str(plan_step.get("kind") or "").strip().lower()
    reason = str(plan_step.get("objective") or "").strip() or "Speculative semantic plan step"

    if kind == "run_command":
        command = str(plan_step.get("command") or "").strip()
        if command:
            return {
                "action": "run_command",
                "command": command,
                "reason": reason,
            }
        return None

    if kind in {"run_tool", "run_tools_parallel"}:
        parallel_calls = normalize_parallel_tool_calls(
            plan_step.get("parallel_tool_calls") or plan_step.get("tool_calls") or [],
            max_parallel_tool_calls,
        )
        if kind == "run_tools_parallel" or len(parallel_calls) >= 2:
            if len(parallel_calls) >= 2:
                return {
                    "action": "run_tools_parallel",
                    "tool_calls": parallel_calls,
                    "reason": reason,
                }

        tool_name = str(plan_step.get("tool") or "").strip()
        if tool_name:
            args = plan_step.get("args")
            return {
                "action": "run_tool",
                "tool": tool_name,
                "args": args if isinstance(args, dict) else {},
                "reason": reason,
            }
        return None

    if kind == "respond":
        response = str(plan_step.get("response") or "").strip()
        if response:
            return {
                "action": "respond",
                "response": response,
            }

    return None


# ---------------------------------------------------------------------------
# Semantic plan normalization
# ---------------------------------------------------------------------------

def normalize_semantic_plan(
    plan_data: Optional[Dict[str, Any]],
    goal: str,
    max_steps: int,
    default_parallel_max: int = 5,
) -> Dict[str, Any]:
    normalized: Dict[str, Any] = {
        "intent": goal,
        "assumptions": [],
        "completion_criteria": f"Goal satisfied: {goal}",
        "plan_steps": [],
    }

    if not isinstance(plan_data, dict):
        return normalized

    intent = str(plan_data.get("intent", "")).strip()
    if intent:
        normalized["intent"] = intent

    completion_criteria = str(plan_data.get("completion_criteria", "")).strip()
    if completion_criteria:
        normalized["completion_criteria"] = completion_criteria

    raw_assumptions = plan_data.get("assumptions")
    if isinstance(raw_assumptions, list):
        normalized["assumptions"] = [
            str(item).strip() for item in raw_assumptions if str(item).strip()
        ][:8]

    raw_steps = (
        plan_data.get("plan_steps")
        or plan_data.get("plan")
        or plan_data.get("steps")
        or []
    )
    if not isinstance(raw_steps, list):
        raw_steps = []

    plan_steps: List[Dict[str, Any]] = []
    for index, raw_step in enumerate(raw_steps[:max_steps]):
        if not isinstance(raw_step, dict):
            continue

        kind = str(raw_step.get("kind") or raw_step.get("action") or "").strip().lower()
        if kind not in {"run_command", "run_tool", "run_tools_parallel", "respond", "analyze"}:
            if "command" in raw_step:
                kind = "run_command"
            elif isinstance(raw_step.get("parallel_tool_calls"), list) or isinstance(raw_step.get("tool_calls"), list):
                kind = "run_tools_parallel"
            elif "tool" in raw_step:
                kind = "run_tool"
            else:
                kind = "analyze"

        step: Dict[str, Any] = {
            "id": int(raw_step.get("id") or index + 1),
            "kind": kind,
            "objective": str(raw_step.get("objective") or raw_step.get("reason") or "").strip(),
        }

        if kind == "run_command":
            command = str(raw_step.get("command", "")).strip()
            if command:
                step["command"] = command
        elif kind == "run_tool":
            tool_name = str(raw_step.get("tool", "")).strip()
            if tool_name:
                step["tool"] = tool_name
            raw_args = raw_step.get("args")
            step["args"] = raw_args if isinstance(raw_args, dict) else {}
            parallel_calls = normalize_parallel_tool_calls(
                raw_step.get("parallel_tool_calls") or raw_step.get("tool_calls") or [],
                max_calls=default_parallel_max,
            )
            if len(parallel_calls) >= 2:
                step["parallel_tool_calls"] = parallel_calls
        elif kind == "run_tools_parallel":
            parallel_calls = normalize_parallel_tool_calls(
                raw_step.get("parallel_tool_calls") or raw_step.get("tool_calls") or [],
                max_calls=default_parallel_max,
            )
            if len(parallel_calls) >= 2:
                step["parallel_tool_calls"] = parallel_calls
            else:
                kind = "analyze"
                step["kind"] = "analyze"
        elif kind == "respond":
            response_text = str(
                raw_step.get("response")
                or raw_step.get("response_template")
                or raw_step.get("message")
                or ""
            ).strip()
            if response_text:
                step["response"] = response_text

        plan_steps.append(step)

    normalized["plan_steps"] = plan_steps
    return normalized
