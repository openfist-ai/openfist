"""run_marker.py -- 10au D3R: unattended work never reaches Claude Code or the cloud on OpenFist's own say.

The owner, 2026-12-08 (REQUIREMENTS 11fy): "my vision for How open fist will use Claude code are for one off ideas in
building things that open fist struggles with." 11fr item 7: night loop work stays local.

Found live 2026-12-09 (runs 661/662, 703-708, 728): his Claude permission is "always", and nothing told the service a
request came from the bench, so the first real night's bench started four Claude Code builds and sent five runs to the
cloud lane on his key. One marker, one rule, one chokepoint:

  * The marker (`kind`): "bench" (the fixed bench, the held-out set, the hard projects, every night's bench: the bench
    sends it on /api/agent), "schedule" (anything the ticker starts), "task" (a background task's steps and the
    requests it hands to the agent). A run that is none of these is a person at the window.
  * The rule (`refusal`): a marked run never reaches `cloud_complete` or `claude_code_run`. Two exceptions, both his:
    a task whose own words named Claude (`cloud_why` is TASK_WORDS: his yes for that task, 11fs), and the SI4 `self`
    change (`self_change`, Claude Code only), the one sanctioned unattended Claude Code use (11fr.1, 11fz guards).
  * The chokepoint: `runner_execute_tool` asks `refusal` before any owner-lane tool leaves (the net), and the offer
    (`claude_offer`) and the Claude Code lane ask it before they choose a lane (the policy), so a marked run stays
    local instead of failing on the net.

Pure: no I/O, never imports openfist_main.
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterator, Optional

KINDS = ("bench", "schedule", "task")
SPEND_TOOLS = frozenset({"cloud_complete", "claude_code_run"})   # the two tools that send his work out on his key
TASK_WORDS = "his words for the task"                            # claude_offer's lane reason for a task he made with Claude words
_KIND: ContextVar[str] = ContextVar("openfist_unattended", default="")
# 11fr SI4: set only by self_change.start, around its one claude_code_run; a planner never holds it
_SELF_CHANGE: ContextVar[bool] = ContextVar("openfist_self_change", default=False)
_TASK_RUN_RE = re.compile(r"^task-\d+$")


def normalize(value: Any) -> str:
    """'' for a person at the window; else one of KINDS ("unattended" for any other truthy marker)."""
    if value is None or value is False:
        return ""
    text = str(value).strip().lower()
    if text in ("", "0", "false", "no", "none"):
        return ""
    return text if text in KINDS else "unattended"


def kind(ctx: Optional[Dict[str, Any]] = None) -> str:
    """The run's marker: the context's own field, a task's fields (its owner words or its `task-<id>` run id), else
    whatever scope the code is running in (the ticker's)."""
    c = ctx or {}
    explicit = normalize(c.get("unattended"))
    if explicit:
        return explicit
    if c.get("task_owner_request") or _TASK_RUN_RE.match(str(c.get("run_id") or "")):
        return "task"
    return _KIND.get()


@contextmanager
def marked(value: str) -> Iterator[str]:
    """Everything awaited inside (and every asyncio task started inside) carries the marker."""
    token = _KIND.set(normalize(value) or "unattended")
    try:
        yield _KIND.get()
    finally:
        _KIND.reset(token)


@contextmanager
def self_change_scope() -> Iterator[bool]:
    """11fr SI4: the self change's one Claude Code run starts inside this (self_change.start). Nothing else opens it."""
    token = _SELF_CHANGE.set(True)
    try:
        yield True
    finally:
        _SELF_CHANGE.reset(token)


def in_self_change(ctx: Optional[Dict[str, Any]] = None) -> bool:
    return bool((ctx or {}).get("self_change")) or _SELF_CHANGE.get()


def his_words_for_task(ctx: Optional[Dict[str, Any]]) -> bool:
    return str((ctx or {}).get("cloud_why") or "") == TASK_WORDS


def refusal(ctx: Optional[Dict[str, Any]], tool: str) -> str:
    """'' when this call may leave; else why not, in words (the run's answer and the log line)."""
    name = str(tool or "").strip().lower()
    if name not in SPEND_TOOLS:
        return ""
    k = kind(ctx)
    if not k:
        return ""
    if name == "claude_code_run" and in_self_change(ctx):
        return ""                                 # SI4: the one sanctioned unattended Claude Code use
    if k == "task" and his_words_for_task(ctx):
        return ""                                 # his own words for this task named Claude (11fs)
    what = "Claude Code" if name == "claude_code_run" else "the cloud"
    return (f"refused: unattended work ({k}) stays local: it never reaches {what} on OpenFist's own say "
            "(10au D3R; a request of his that names Claude still can)")


def offer_allowed(ctx: Optional[Dict[str, Any]]) -> bool:
    """OpenFist offers Claude only to a person at the window: never on the bench, a schedule or a task."""
    return not kind(ctx)
