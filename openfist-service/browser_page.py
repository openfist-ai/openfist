"""The page a browser session is on, read from the run's own trace (10bg CAP2 C3b).

Run 1075 (bench browser.click_link): `browser_click` reported `url_after` .../links/10/7, then
`browser_extract` (summary) ended the run early and the answer was built from the extract alone,
which carries no address, so "tell me the address of the page that opens" was answered without it.
Every answer built from a browser read goes through `extract_answer`, which names the page's address
whenever any earlier browser step in the run reported one.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

# The keys a browser tool's result names the page it ended on with, newest meaning first.
_URL_KEYS = ("url_after", "current_url", "url")
# A session closed after the last address: the address is no longer the page anyone is on.
_CLOSING_TOOLS = {"browser_close", "browser_session_close"}


def _payload(tool_result: Any) -> Dict[str, Any]:
    """The innermost result dict of a runner/host tool result ({'result': {'result': {...}}})."""
    cur = tool_result if isinstance(tool_result, dict) else {}
    for _ in range(4):
        inner = cur.get("result")
        if isinstance(inner, dict):
            cur = inner
        else:
            break
    return cur


def _url_of(payload: Dict[str, Any]) -> str:
    for key in _URL_KEYS:
        value = str(payload.get(key) or "").strip()
        if value.startswith(("http://", "https://", "file://")):
            return value
    return ""


def page_address(trace: List[Dict[str, Any]]) -> str:
    """The address the browser is on, from the newest browser step that reported one; '' when none did."""
    for entry in reversed(trace or []):
        if not isinstance(entry, dict) or entry.get("action") != "run_tool":
            continue
        tool = str(entry.get("tool") or "")
        if not tool.startswith("browser_"):
            continue
        if tool in _CLOSING_TOOLS:
            return ""
        result = entry.get("tool_result")
        if not isinstance(result, dict) or result.get("ok") is False:
            continue
        payload = _payload(result)
        if payload.get("ok") is False:
            continue
        url = _url_of(payload)
        if url:
            return url
    return ""


def _cap(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: max(0, limit - 3)].rstrip() + "..."


def extract_answer(extract: Dict[str, Any], trace: List[Dict[str, Any]], fallback: str, limit: int = 1500) -> str:
    """The answer for a run that ends on a browser read: the page's address, its title and what was read."""
    extract = extract if isinstance(extract, dict) else {}
    doc = extract.get("document") if isinstance(extract.get("document"), dict) else {}
    title = str(extract.get("title") or doc.get("title") or "").strip()
    value = extract.get("value")
    if isinstance(value, str):
        value_text = value
    elif value:
        value_text = json.dumps(value, ensure_ascii=False)
    else:
        value_text = ""
    text = str(extract.get("text") or extract.get("content") or value_text or doc.get("text") or "").strip()
    url = _url_of(extract) or page_address(trace)
    parts: List[str] = []
    if url:
        parts.append(f"Page address: {url}")
    if title:
        parts.append(f"Page title: {title}")
    if text:
        parts.append(_cap(text, limit))
    return "\n\n".join(parts) if parts else fallback



# 10bg CAP2 C5 (run 956): after `browser_navigate` the service's check was `observe_state`, which reads window
# titles, never the page, so a page's content never reached the evidence ("cannot verify"). A browser page step
# on a session is checked by reading that session's page; every other acting tool keeps its desktop check.
BROWSER_PAGE_STEPS = frozenset({"browser_navigate", "browser_click", "browser_type", "browser_select_option"})
CHECK_TOOLS = frozenset({"screenshot", "observe_state", "ui_tree", "browser_extract"})
_CHECK_PREFIX = "Auto-check: verify that "


def after_action_check(tool_name: str, tool_args: Any, host_tools: Any, vision: bool = False,
                       vision_max_width: int = 1280) -> Dict[str, Any]:
    """The plan step the service inserts to check an acting tool's result (the only place it is chosen)."""
    args = tool_args if isinstance(tool_args, dict) else {}
    session_id = str(args.get("session_id") or "").strip()
    tools = set(host_tools or ())
    if tool_name in BROWSER_PAGE_STEPS and session_id and "browser_extract" in tools:
        return {"kind": "run_tool", "tool": "browser_extract", "args": {"session_id": session_id, "mode": "readable"},
                "objective": f"{_CHECK_PREFIX}{tool_name} succeeded by reading the page"}
    if vision:
        tool, check_args = "screenshot", {"return_base64": True, "save_to_disk": False, "max_width": vision_max_width}
    elif "ui_tree" in tools and tool_name not in BROWSER_PAGE_STEPS:
        tool, check_args = "ui_tree", {"max_nodes": 120}
    else:
        tool, check_args = "observe_state", {"include_targets": False, "include_text": True, "limit": 12}
    return {"kind": "run_tool", "tool": tool, "args": check_args,
            "objective": f"{_CHECK_PREFIX}{tool_name} succeeded by observing current screen state"}


def is_after_action_check(tool_name: str, reason: Any) -> bool:
    """True when this step is the service's own check, not an act the plan chose (it never ends a run early)."""
    return tool_name in CHECK_TOOLS and str(reason or "").startswith(_CHECK_PREFIX)
