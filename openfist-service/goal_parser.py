"""Goal parsing module — extracted from openfist_main.py (Phase 7.1).

Provides goal decomposition, fast-path pattern matching, and app alias
resolution for the Open Fist agent pipeline.
"""

import platform
import re
from typing import Any, Dict, List, Optional


# ---------------------------------------------------------------------------
# Platform detection
# ---------------------------------------------------------------------------

def _current_platform() -> str:
    """Return 'windows', 'macos', or 'linux'."""
    system = platform.system().lower()
    if system == "darwin":
        return "macos"
    if system == "windows":
        return "windows"
    return "linux"


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Platform-aware app alias catalog.  Each entry maps a canonical name to a dict
# keyed by platform ('windows', 'macos', 'linux') with the app metadata for
# that OS.  resolve_app_alias() picks the right one at runtime.

_APP_ALIAS_CATALOG_XPLAT: Dict[str, Dict[str, Dict[str, str]]] = {
    "notepad": {
        "windows": {"app_id": "notepad", "process": "notepad", "title_hint": "Notepad"},
        "macos":   {"app_id": "TextEdit", "process": "TextEdit", "title_hint": "TextEdit"},
        "linux":   {"app_id": "gedit", "process": "gedit", "title_hint": "gedit"},
    },
    "calculator": {
        "windows": {"app_id": "calculator", "process": "", "title_hint": "Calculator"},
        "macos":   {"app_id": "Calculator", "process": "Calculator", "title_hint": "Calculator"},
        "linux":   {"app_id": "gnome-calculator", "process": "gnome-calculator", "title_hint": "Calculator"},
    },
    "calc": {
        "windows": {"app_id": "calculator", "process": "", "title_hint": "Calculator"},
        "macos":   {"app_id": "Calculator", "process": "Calculator", "title_hint": "Calculator"},
        "linux":   {"app_id": "gnome-calculator", "process": "gnome-calculator", "title_hint": "Calculator"},
    },
    "chrome": {
        "windows": {"app_id": "chrome", "process": "chrome", "title_hint": "Chrome"},
        "macos":   {"app_id": "Google Chrome", "process": "Google Chrome", "title_hint": "Chrome"},
        "linux":   {"app_id": "google-chrome", "process": "chrome", "title_hint": "Chrome"},
    },
    "edge": {
        "windows": {"app_id": "edge", "process": "msedge", "title_hint": "Edge"},
        "macos":   {"app_id": "Microsoft Edge", "process": "Microsoft Edge", "title_hint": "Edge"},
        "linux":   {"app_id": "microsoft-edge", "process": "msedge", "title_hint": "Edge"},
    },
    "firefox": {
        "windows": {"app_id": "firefox", "process": "firefox", "title_hint": "Firefox"},
        "macos":   {"app_id": "Firefox", "process": "firefox", "title_hint": "Firefox"},
        "linux":   {"app_id": "firefox", "process": "firefox", "title_hint": "Firefox"},
    },
    "excel": {
        "windows": {"app_id": "excel", "process": "excel", "title_hint": "Excel"},
        "macos":   {"app_id": "Microsoft Excel", "process": "Microsoft Excel", "title_hint": "Excel"},
        "linux":   {"app_id": "libreoffice", "process": "soffice", "title_hint": "Calc"},
    },
    "powershell": {
        "windows": {"app_id": "powershell", "process": "powershell", "title_hint": "PowerShell"},
        "macos":   {"app_id": "pwsh", "process": "pwsh", "title_hint": "PowerShell"},
        "linux":   {"app_id": "pwsh", "process": "pwsh", "title_hint": "PowerShell"},
    },
    "cmd": {
        "windows": {"app_id": "cmd", "process": "cmd", "title_hint": "Command Prompt"},
        "macos":   {"app_id": "Terminal", "process": "Terminal", "title_hint": "Terminal"},
        "linux":   {"app_id": "bash", "process": "bash", "title_hint": "Terminal"},
    },
    "command prompt": {
        "windows": {"app_id": "cmd", "process": "cmd", "title_hint": "Command Prompt"},
        "macos":   {"app_id": "Terminal", "process": "Terminal", "title_hint": "Terminal"},
        "linux":   {"app_id": "bash", "process": "bash", "title_hint": "Terminal"},
    },
    "terminal": {
        "windows": {"app_id": "cmd", "process": "cmd", "title_hint": "Command Prompt"},
        "macos":   {"app_id": "Terminal", "process": "Terminal", "title_hint": "Terminal"},
        "linux":   {"app_id": "gnome-terminal", "process": "gnome-terminal", "title_hint": "Terminal"},
    },
    "windows terminal": {
        "windows": {"app_id": "wt", "process": "WindowsTerminal", "title_hint": "Terminal"},
        "macos":   {"app_id": "Terminal", "process": "Terminal", "title_hint": "Terminal"},
        "linux":   {"app_id": "gnome-terminal", "process": "gnome-terminal", "title_hint": "Terminal"},
    },
    "wt": {
        "windows": {"app_id": "wt", "process": "WindowsTerminal", "title_hint": "Terminal"},
        "macos":   {"app_id": "Terminal", "process": "Terminal", "title_hint": "Terminal"},
        "linux":   {"app_id": "gnome-terminal", "process": "gnome-terminal", "title_hint": "Terminal"},
    },
    "file_manager": {
        "windows": {"app_id": "explorer", "process": "explorer", "title_hint": "Explorer"},
        "macos":   {"app_id": "Finder", "process": "Finder", "title_hint": "Finder"},
        "linux":   {"app_id": "nautilus", "process": "nautilus", "title_hint": "Files"},
    },
    "text_editor": {
        "windows": {"app_id": "notepad", "process": "notepad", "title_hint": "Notepad"},
        "macos":   {"app_id": "TextEdit", "process": "TextEdit", "title_hint": "TextEdit"},
        "linux":   {"app_id": "gedit", "process": "gedit", "title_hint": "gedit"},
    },
}


def _build_flat_alias_catalog(plat: str) -> Dict[str, Dict[str, str]]:
    """Flatten the cross-platform catalog for a single platform."""
    flat: Dict[str, Dict[str, str]] = {}
    for alias, per_platform in _APP_ALIAS_CATALOG_XPLAT.items():
        entry = per_platform.get(plat) or per_platform.get("windows", {})
        if entry:
            flat[alias] = dict(entry)
    return flat


# Build the flat catalog for the current platform at import time.
# This keeps backward compatibility — everything that reads APP_ALIAS_CATALOG
# still works without modification.
APP_ALIAS_CATALOG: Dict[str, Dict[str, str]] = _build_flat_alias_catalog(_current_platform())

BUILTIN_TEXT_SNIPPETS: Dict[str, str] = {
    "cte": "WITH cte_sales AS (\n    SELECT 1 AS order_id, 'openfist' AS customer_name\n)\nSELECT order_id, customer_name\nFROM cte_sales;",
    "sql": "SELECT project_name, status\nFROM deployments\nWHERE owner = 'openfist'\nORDER BY updated_at DESC;",
    "shopping list": "Open Fist shopping list\n- coffee beans\n- hdmi cable\n- wireless mouse",
}

_GENERATE_CONTENT_VERBS = {"generate", "create", "make", "compose", "draft", "write"}
_LAUNCH_VERBS_SET = {"open", "launch", "run", "start", "focus"}

_COMPOUND_SPLIT_RE = re.compile(
    r"\b(?:and\s+then|then|,\s*(?:and\s+)?(?:then\s+)?)\b",
    flags=re.IGNORECASE,
)

_GENERATE_FOR_APP_RE = re.compile(
    r"^(?:please\s+)?(?:open|launch|run|start|focus)\s+(?P<app>[a-zA-Z0-9 _.-]+?)"
    r"(?:\s*,\s*|\s+and\s+|\s+then\s+|\s+)"
    r"(?:in\s+(?:the\s+)?(?:notepad|editor|app|application|window)[,;]?\s*)?"
    r"(?:generate|create|make|compose|draft|write)\s+(?P<content>.+)$",
    flags=re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def extract_quoted_text(goal: str) -> str:
    for pattern in [r'"([^"]+)"', r"'([^']+)'", r"`([^`]+)`"]:
        match = re.search(pattern, goal)
        if match:
            return str(match.group(1) or "").strip()
    return ""


# ---------------------------------------------------------------------------
# App alias resolution
# ---------------------------------------------------------------------------

def resolve_app_alias(raw_app_name: str) -> Optional[Dict[str, str]]:
    normalized = str(raw_app_name or "").strip().lower()
    normalized = re.sub(r"\.(?:exe|app)$", "", normalized)
    trailing_noise_patterns = [
        r"\b(?:local\s+)?desktop\s+application$",
        r"\b(?:local\s+)?desktop\s+app$",
        r"\blocal\s+desktop$",
        r"\blocal\s+application$",
        r"\blocal\s+app$",
        r"\bapplication$",
        r"\bapp$",
        r"\blocal$",
        r"\bdesktop$",
        r"\bonly$",
        r"\b(?:in|on)\s+windows$",
        r"\b(?:on|from)\s+(?:my\s+)?desktop$",
        r"\b(?:on|from)\s+(?:my\s+)?(?:pc|computer)$",
    ]
    leading_noise_patterns = [
        r"^(?:the|a|an|my|this|that)\s+",
        r"^(?:windows|win|win32|linux|mac|macos)\s+",
        r"^(?:local|native|host|desktop)\s+",
        r"^(?:application|app|program|process)\s+",
    ]
    previous_normalized = ""
    while normalized and normalized != previous_normalized:
        previous_normalized = normalized
        for pattern in trailing_noise_patterns:
            normalized = re.sub(pattern, "", normalized).strip(" .")
        for pattern in leading_noise_patterns:
            normalized = re.sub(pattern, "", normalized).strip(" .")
    if not normalized:
        return None
    if normalized in APP_ALIAS_CATALOG:
        return dict(APP_ALIAS_CATALOG[normalized])
    for key, value in APP_ALIAS_CATALOG.items():
        candidates = {
            str(key or "").strip().lower(),
            str(value.get("app_id") or "").strip().lower(),
            str(value.get("process") or "").strip().lower(),
        }
        candidates = {
            re.sub(r"\.(?:exe|app)$", "", item).strip(" .")
            for item in candidates
            if item
        }
        if normalized in candidates:
            return dict(value)
    for key, value in APP_ALIAS_CATALOG.items():
        if re.search(r"\b" + re.escape(key) + r"\b", normalized):
            return dict(value)
    return None


# ---------------------------------------------------------------------------
# Goal decomposition (Phase 1.1)
# ---------------------------------------------------------------------------

class SubGoal:
    __slots__ = ("text", "action_type", "target_app", "content_hint", "depends_on_previous")

    def __init__(
        self,
        text: str,
        action_type: str = "general",
        target_app: str = "",
        content_hint: str = "",
        depends_on_previous: bool = False,
    ):
        self.text = text
        self.action_type = action_type
        self.target_app = target_app
        self.content_hint = content_hint
        self.depends_on_previous = depends_on_previous

    def to_dict(self) -> Dict[str, Any]:
        return {
            "text": self.text,
            "action_type": self.action_type,
            "target_app": self.target_app,
            "content_hint": self.content_hint,
            "depends_on_previous": self.depends_on_previous,
        }


def decompose_goal(goal: str) -> List[SubGoal]:
    """Split a compound user goal into ordered sub-goals."""
    safe_goal = str(goal or "").strip()
    if not safe_goal:
        return [SubGoal(text="")]

    gen_match = _GENERATE_FOR_APP_RE.match(safe_goal)
    if gen_match:
        app_raw = gen_match.group("app").strip()
        content_raw = gen_match.group("content").strip().rstrip(".")
        alias = resolve_app_alias(app_raw)
        app_id = str((alias or {}).get("app_id") or app_raw).strip()
        return [
            SubGoal(
                text=f"open {app_id}",
                action_type="app_launch",
                target_app=app_id,
            ),
            SubGoal(
                text=f"generate {content_raw} and type it into {app_id}",
                action_type="generate_then_insert",
                target_app=app_id,
                content_hint=content_raw,
                depends_on_previous=True,
            ),
        ]

    parts = _COMPOUND_SPLIT_RE.split(safe_goal)
    parts = [p.strip().rstrip(".") for p in parts if p.strip()]

    if len(parts) <= 1:
        return [SubGoal(text=safe_goal)]

    sub_goals: List[SubGoal] = []
    for idx, part in enumerate(parts):
        lowered = part.lower()
        action_type = "general"
        target_app = ""
        content_hint = ""

        if any(v in lowered for v in _LAUNCH_VERBS_SET):
            action_type = "app_launch"
            alias_match = re.search(
                r"\b(?:open|launch|run|start|focus)\s+([a-zA-Z0-9 _.-]+)",
                part, flags=re.IGNORECASE,
            )
            if alias_match:
                resolved = resolve_app_alias(alias_match.group(1))
                target_app = str((resolved or {}).get("app_id") or alias_match.group(1)).strip()
        if any(v in lowered for v in _GENERATE_CONTENT_VERBS):
            gen_content = re.search(
                r"\b(?:generate|create|make|compose|draft|write)\s+(.+)$",
                part, flags=re.IGNORECASE,
            )
            if gen_content:
                content_hint = gen_content.group(1).strip().rstrip(".")
                action_type = "generate_then_insert" if target_app or (idx > 0 and sub_goals) else "generate_content"

        if not target_app and idx > 0 and sub_goals:
            target_app = sub_goals[-1].target_app

        sub_goals.append(SubGoal(
            text=part,
            action_type=action_type,
            target_app=target_app,
            content_hint=content_hint,
            depends_on_previous=idx > 0,
        ))

    return sub_goals


# ---------------------------------------------------------------------------
# Fast-path goal parsers
# ---------------------------------------------------------------------------

def infer_builtin_desktop_text(goal: str) -> str:
    lowered = str(goal or "").strip().lower()
    explicit = extract_quoted_text(goal)
    if explicit:
        return explicit
    for token, snippet in BUILTIN_TEXT_SNIPPETS.items():
        if token in lowered:
            return snippet
    tail_match = re.search(r"\btype\s+(.+)$", goal, flags=re.IGNORECASE)
    if tail_match:
        candidate = str(tail_match.group(1) or "").strip(" .")
        if candidate and len(candidate) <= 400:
            return candidate
    write_match = re.search(r"\b(?:write|add|put|insert|generate|create|make|compose|draft)\s+(.+)$", goal, flags=re.IGNORECASE)
    if write_match:
        candidate = str(write_match.group(1) or "").strip(" .")
        if candidate and len(candidate) <= 400:
            return candidate
    return "Open Fist deterministic desktop entry"


def infer_desktop_target_query(goal: str) -> str:
    explicit = extract_quoted_text(goal)
    if explicit:
        return explicit
    patterns = [
        r"\bopen\s+([a-zA-Z0-9_. -]+?)(?:\s+and\b|\s+then\b|$)",
        r"\bclose\s+([a-zA-Z0-9_. -]+?)(?:\s+and\b|\s+then\b|$)",
        r"\bfocus\s+([a-zA-Z0-9_. -]+?)(?:\s+and\b|\s+then\b|$)",
    ]
    for pattern in patterns:
        match = re.search(pattern, goal, flags=re.IGNORECASE)
        if match:
            return str(match.group(1) or "").strip(" .")
    alias = resolve_app_alias(goal)
    if alias:
        return str(alias.get("app_id") or alias.get("process") or "").strip()
    return ""


def parse_desktop_open_and_type_goal(goal: str) -> Optional[Dict[str, Any]]:
    lowered = str(goal or "").strip().lower()
    launch_verbs = ("open", "launch", "run", "start", "focus")
    open_and_write_verbs = ("type", "paste", "add", "insert", "write", "put", "generate", "create", "make", "compose", "draft")
    if not any(verb in lowered for verb in launch_verbs) or not any(verb in lowered for verb in open_and_write_verbs):
        return None
    app_match = re.search(
        r"\b(?:open|launch|run|start|focus)\s+([a-zA-Z0-9 _.-]+?)(?:\s+and)?\s+(?:type|paste|add|insert|write|put|generate|create|make|compose|draft)\b",
        goal,
        flags=re.IGNORECASE,
    )
    alias = resolve_app_alias(app_match.group(1)) if app_match else None
    if not alias:
        fallback_match = re.search(
            r"\b(?:open|launch|run|start|focus)\s+([a-zA-Z0-9 _.-]+?)\s*[,;.]",
            goal,
            flags=re.IGNORECASE,
        )
        if fallback_match:
            alias = resolve_app_alias(fallback_match.group(1))
    if not alias:
        return None
    text = infer_builtin_desktop_text(goal)
    return {
        "workflow": "desktop.open_and_type",
        "app": alias,
        "text": text,
        "mode": "paste",
    }


def parse_app_launch_goal(goal: str) -> Optional[Dict[str, Any]]:
    lowered = str(goal or "").strip().lower()
    if not re.search(r"\b(?:open|launch|run|start|focus)\b", lowered):
        return None
    if any(token in lowered for token in {" type ", " paste ", " search ", " create ", " update ", " delete ", " read "}):
        return None
    match = re.search(
        r"\b(?:open|launch|run|start|focus)\s+([a-zA-Z0-9 _.-]+?)(?:\s+(?:only|please))?[.!?]*$",
        goal.strip(),
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    alias = resolve_app_alias(match.group(1))
    if not alias:
        return None
    return {"workflow": "desktop.launch_and_verify", "app": alias}


def parse_host_file_crud_goal(goal: str) -> Optional[Dict[str, Any]]:
    lowered = str(goal or "").strip().lower()
    if "file" not in lowered:
        return None
    operation_tokens = [token for token in ["create", "update", "read", "delete"] if token in lowered]
    if not operation_tokens:
        return None
    if "/workspace" in lowered:
        return None
    explicit_host_cues = any(token in lowered for token in {"host", "desktop", "on my pc", "on my computer", "local file"})
    if len(operation_tokens) < 2 and not explicit_host_cues:
        return None
    name_match = re.search(r"(?:named|called)\s+([A-Za-z0-9._/-]+)", goal, flags=re.IGNORECASE)
    if not name_match:
        name_match = re.search(r"file\s+([A-Za-z0-9._/-]+)", goal, flags=re.IGNORECASE)
    relative_path = str(name_match.group(1) or "workflow-note.txt").strip() if name_match else "workflow-note.txt"
    content = extract_quoted_text(goal) or "Open Fist host file CRUD artifact"
    steps: List[Dict[str, Any]] = []
    if "create" in lowered:
        steps.append({"tool": "file_create", "args": {"path": relative_path, "content": content, "overwrite": True}, "capture": {"created_path": relative_path}})
    if "update" in lowered:
        updated_content = f"{content}\nupdated_by_openfist=true"
        steps.append({"tool": "file_update", "args": {"path": relative_path, "content": updated_content, "mode": "replace"}})
    if "read" in lowered:
        steps.append({"tool": "file_read", "args": {"path": relative_path}, "capture": {"read_back_key": "file_content"}})
    if "delete" in lowered:
        steps.append({"tool": "file_delete", "args": {"path": relative_path}})
    if not steps:
        return None
    return {"workflow": "filesystem.create_update_read_delete", "path": relative_path, "steps": steps, "initial_content": content}
