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

import re
from typing import Any, Dict, Optional, Tuple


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


_PSEUDO_TOOL_SYNONYMS = {
    "screenshot_tool": "screenshot", "take_screenshot": "screenshot", "capture_screen": "screenshot",
    "screen_shot": "screenshot", "screencapture": "screen_capture", "browser_screenshot_tool": "browser_screenshot",
    "open_browser": "browser_open", "open_url": "browser_open", "navigate": "browser_navigate",
    "type_text": "keyboard_type", "click": "mouse_click", "launch_app": "app_launch", "open_app": "app_launch",
    # 10bg CAP2 C3: the replanner's names for reading the window's elements (runs 950, 969)
    "get_ui_tree": "ui_tree", "observe_ui_tree": "ui_tree", "read_ui_tree": "ui_tree",
}


# 10at row E (2026-12-08): the planner's invented names from the run records (runs 345-570: run_command x26, read_file
# x7, python, git, ls ...), each mapped to the real tool that does the same job, with its arguments renamed. ONE table,
# read at the one place a tool name is checked, so a new invention is a row here and a test, not a new branch.
_INVENTED_TOOLS = {
    "read_file": "file_read", "readfile": "file_read", "file_reader": "file_read", "cat": "file_read", "view_file": "file_read",
    "write_file": "file_create", "create_file": "file_create", "save_file": "file_create",
    "list_files": "folder_list", "list_directory": "folder_list", "list_dir": "folder_list", "ls": "folder_list", "dir": "folder_list",
    "run_command": "run_script", "execute_command": "run_script", "run_shell": "run_script", "shell": "run_script",
    "terminal": "run_script", "bash": "run_script", "powershell": "run_script", "cmd": "run_script", "exec": "run_script",
    "execute": "run_script", "python": "run_script", "run_python": "run_script", "git": "run_script",
}
_PATH_ALIASES = ("path", "file", "filename", "file_path", "filepath", "folder", "directory", "dir", "target", "location")
_SCRIPT_ALIASES = ("script", "command", "cmd", "code", "commands", "shell_command", "input", "args")
# Names for "search the web": the loop runs the web lane for these (see invented_search_query).
INVENTED_SEARCH_TOOLS = frozenset({"web_search", "search", "search_web", "internet_search", "google", "google_search",
                                   "bing_search", "web_browser", "browser_get", "browse", "web_lookup", "lookup"})
# Names for writing the answer itself, which is the model's own job (generate_outline, run 560).
_WRITING_TOOL_RE = re.compile(r"^(?:generate|write|compose|draft|format|summari[sz]e|text|create)_?"
                              r"(?:outline|announcement|response|reply|text|summary|post|message|answer|analy[sz]e|content)?$|"
                              r"^(?:text_analy[sz]e|format_response|generate_\w+|summari[sz]e_\w+)$")


def _invented_args(name: str, real: str, tool_args: Any) -> Dict[str, Any]:
    args = dict(tool_args) if isinstance(tool_args, dict) else ({"script": str(tool_args)} if tool_args else {})
    if real in ("file_read", "file_create", "folder_list") and not args.get("path"):
        for key in _PATH_ALIASES:
            if args.get(key):
                args["path"] = args.pop(key)
                break
        if real == "file_create" and not args.get("content"):
            for key in ("text", "data", "body", "contents"):
                if args.get(key):
                    args["content"] = args.pop(key)
                    break
    if real == "run_script":
        script = args.get("script")
        if not script:
            for key in _SCRIPT_ALIASES:
                if args.get(key):
                    script = args.pop(key)
                    break
        if isinstance(script, (list, tuple)):
            script = " ".join(str(part) for part in script)
        script = str(script or "").strip()
        if name == "git" and script and not script.lower().startswith("git "):
            script = "git " + script
        args = {k: v for k, v in args.items() if k in ("cwd", "timeout", "language")}
        args["script"] = script
        if name in ("python", "run_python"):
            args["language"] = "python"
    return args


def invented_search_query(tool_name: str, tool_args: Any) -> str:
    """The query when the planner asked for a web search under an invented name, else ''."""
    if str(tool_name or "").strip().lower() not in INVENTED_SEARCH_TOOLS:
        return ""
    args = tool_args if isinstance(tool_args, dict) else {"query": str(tool_args or "")}
    for key in ("query", "q", "search", "search_query", "term", "text", "keywords", "url", "topic"):
        if str(args.get(key) or "").strip():
            return str(args[key]).strip()[:300]
    return ""


def invented_writing_tool(tool_name: str) -> bool:
    return bool(_WRITING_TOOL_RE.match(str(tool_name or "").strip().lower()))


def resolve_pseudo_tool(tool_name: str, tool_args: Any, host_tools_set: set) -> Optional[Tuple[str, Dict[str, Any]]]:
    """'browser' + args.action 'click' -> ('browser_click', args without action). None when the
    name is real or nothing matches."""
    name = str(tool_name or "").strip().lower()
    if not name or name in host_tools_set:
        return None
    real = _INVENTED_TOOLS.get(name)
    if real and real in host_tools_set:
        args = _invented_args(name, real, tool_args)
        if real != "run_script" or (args.get("script") and "/workspace" not in args["script"]):
            return real, args          # a /workspace command belongs to the runner's sandbox, not the host shell
    # The fallback planner wrote screenshot_tool / take_screenshot on 2026-09-07 and each cost a
    # step of "does not exist". A name that is one real tool with decoration is that tool.
    for synonym, real in _PSEUDO_TOOL_SYNONYMS.items():
        if name == synonym and real in host_tools_set:
            return real, (dict(tool_args) if isinstance(tool_args, dict) else {})
    if not isinstance(tool_args, dict):
        return None
    action = str(tool_args.get("action") or tool_args.get("operation") or tool_args.get("command") or "").strip().lower()
    if not action:
        return None
    for candidate in (f"{name}_{action}", action if action.startswith(name + "_") else ""):
        if candidate and candidate in host_tools_set:
            args = {k: v for k, v in tool_args.items() if k not in {"action", "operation", "command"}}
            if candidate == "browser_navigate" and "url" not in args:
                for key in ("target", "link", "href", "address", "page", "website"):
                    if args.get(key):
                        args["url"] = args.pop(key)
                        break
            return candidate, args
    return None
