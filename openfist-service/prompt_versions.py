"""prompt_versions.py -- 11fr SI3 (PLAN 10au): the planner, step and verdict prompts are versioned entries on the tuning
surface.

The owner, 2026-12-06: "the ability for openfist to recursively optimize and self improve" (11fr req 4: every rung can
change -- settings, skills, PROMPTS, code, small models). A prompt is the cheapest rung after a setting: no weights move,
and a version is one environment value, so the night's existing machinery tries it exactly like a setting. Each role
(the planner, the per-step decision, the completion verdict) has numbered versions. Version 1 is the prompt as it is
today, word for word (an empty addendum); a later version adds a short block aimed at one triage category. The service
reads `OPENFIST_PROMPT_<ROLE>_VERSION` at each call (so a trial restart with `.env.selfimprove` takes effect), and the
night moves it like any knob on `self_improve.TUNING_SURFACE`: tried on the fixed and held-out bench, kept only by the
ratchet (nothing that passed may fail, held-out must hold), recorded in the ledger, undone by "undo the last self
change". The judge (the bench's code checks) never reads these prompts, so a prompt can never grade itself.

Adding a version is adding a string to VERSIONS: the surface's upper bound follows (a test holds them equal), and the
proposer tries an untried version before giving up on that role (self_improve.propose, with the ledger's recent tries).
"""
from __future__ import annotations

import os
from typing import Dict, Mapping, Optional, Tuple

ROLES: Tuple[str, ...] = ("planner", "step", "verdict")
# Spelled out (not built from the role) so a search for a setting finds the code that reads it.
ENV: Dict[str, str] = {"planner": "OPENFIST_PROMPT_PLANNER_VERSION", "step": "OPENFIST_PROMPT_STEP_VERSION",
                       "verdict": "OPENFIST_PROMPT_VERDICT_VERSION"}

# Version 1 of every role is "" (today's prompt, unchanged). Each later version is appended to that role's system prompt.
VERSIONS: Dict[str, Tuple[str, ...]] = {
    # planner_loop: dead ends, repeated identical actions, unmet expectations piling up
    "planner": (
        "",
        "PLAN SHAPE (v2): write the shortest plan that produces the end state the goal names, and name that end state in "
        "the first step's reason. Prefer one tool that does the whole job (file_create for a file at a path, file_update to "
        "add to one, run_script for a fact about this computer) over a chain of window steps. Every step must change "
        "something or read back something a later step needs; never plan the same tool with the same arguments twice. "
        "End with one step that reads the end state back (file_read for a file, active_window_read for a window, "
        "browser_extract for a page).",
    ),
    # no_action_taken, wrong_content, tool_arg_shape: the step answered without acting, changed the words, or misnamed args
    "step": (
        "",
        "BEFORE YOU ANSWER (v2): if the goal asks for something to be done on this computer (a file, an app, a window, a "
        "page) and no result above shows it done, choose run_tool now; a respond action alone does nothing. Text the goal "
        "gives (in quotes, or after a colon) goes into the tool's text or content argument exactly as given, character for "
        "character. Use the argument names the tool lists; if a call failed for a missing or unknown argument, fix the "
        "names and call it again instead of responding. If the latest result already shows the end state, respond with "
        "that evidence.",
    ),
    # verifier_miscall: the verdict disagreed with the bench's code checks (either way)
    "verdict": (
        "",
        "EVIDENCE RULES (v2): PASS needs a tool result in the trace that shows the requested end state itself: the file's "
        "content read back, the window's text, the page's text, or a script's output. When the goal gives exact text, that "
        "exact text must appear in that evidence. A step that only reported ok, or the final response saying it is done, "
        "is not evidence. When the evidence does show the end state, PASS even if the final response is short.",
    ),
}


def count(role: str) -> int:
    return len(VERSIONS.get(role, ("",)))


def version(role: str, env: Optional[Mapping[str, str]] = None) -> int:
    """The version in force for a role: its environment value, clamped to the versions that exist (unknown = 1)."""
    source = env if env is not None else os.environ
    try:
        value = int(str(source.get(ENV.get(role, ""), "") or "1").strip())
    except ValueError:
        value = 1
    return max(1, min(value, count(role)))


def addendum(role: str, env: Optional[Mapping[str, str]] = None) -> str:
    """What to append to the role's system prompt: '' for version 1 (today's prompt, word for word)."""
    text = VERSIONS.get(role, ("",))[version(role, env) - 1]
    return ("\n" + text) if text else ""


def in_force(env: Optional[Mapping[str, str]] = None) -> Dict[str, int]:
    """{role: version} -- for the run record and the scoreboard."""
    return {role: version(role, env) for role in ROLES}
