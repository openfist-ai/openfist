"""Tool dispatch module — extracted from openfist_main.py (Phase 7.4).

Provides runner execution helpers and payload unwrapping for the Open Fist
agent pipeline.

NOTE: The core async functions (runner_execute, runner_execute_tool) remain
in openfist_main.py during the transition period because they depend on
infrastructure helpers (get_shared_http_client, get_tool_runner_url,
retry_async, observe_span, etc.). This module currently extracts only the
stateless, dependency-free helpers. The async functions will be migrated
once the infrastructure layer is fully decoupled.
"""

from typing import Any, Dict


def unwrap_runner_tool_payload(run_result: Dict[str, Any]) -> Dict[str, Any]:
    """Unwrap the nested result envelope from a runner tool execution response."""
    if not isinstance(run_result, dict):
        return {}
    nested = run_result.get("result")
    if isinstance(nested, dict):
        nested_result = nested.get("result")
        if isinstance(nested_result, dict):
            return nested_result
        return nested
    return {}
