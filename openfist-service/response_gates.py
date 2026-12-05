"""Ground-truth gates on the final answer: the deterministic last word after the verifier.

Extracted from run_agent in 11bt.1 (the ninth seam). A model verdict is a judgement about a
trace; each gate here is a fact about it, and facts outrank verdicts (the rule the project runs
on since the amazon.com screenshot that never existed). Order matters and is pinned by tests:
  1. evidence  -- a lookup that consulted nothing, or a placeholder path, is a guess (11bs)
  2. urls      -- a URL nothing in the run visited, returned or asked about is invented (11bt.1)
  3. echo      -- repeating the request is not answering it (11br)
Each gate appends to `gaps`; run_agent then applies the landing gate (needs its own browser
helpers) and, if any gap stands, refuses the verdict and removes a refuted completion claim.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Sequence, Tuple

from conversation_context import response_echoes_goal, user_turns_only
from document_knowledge import answer_is_blank
from local_files import lookup_evidence_gate, url_gate


# H7.5 (11et.2): OpenFist searches the web, reads pages and drives the owner's browser. An answer that says it cannot
# (run 461, 2026-11-28: "I cannot look up real-time pricing or provide direct links") is false, not modest.
_CANT_RE = re.compile(
    r"\bI\s+(?:can(?:no|')?t|cannot|am\s+(?:not\s+able|unable)\s+to|(?:do\s+not|don'?t)\s+have\s+(?:the\s+ability|access))\s+(?:to\s+)?"
    r"(?:browse(?:\s+the\s+(?:web|internet))?|search\s+(?:the\s+)?(?:web|internet|online)|access\s+(?:the\s+)?(?:internet|web|real[\s-]?time)|"
    r"look\s+(?:things\s+|that\s+|it\s+|them\s+)?up|(?:look\s+up|check|provide|give\s+you|fetch|get)\s+(?:real[\s-]?time|current|live|up[\s-]?to[\s-]?date)|"
    r"provide\s+(?:you\s+with\s+)?(?:direct\s+|live\s+)?links|open\s+(?:a\s+|your\s+)?(?:web\s+)?browser)",
    re.I)
CANT_REPLACEMENT = ("I can look that up: I search the web, read the pages and send you what I found with the links. Say "
                    "\"look it up\" (or name the sites to check) and I'll do it now.")


def says_it_cannot_browse(text: str) -> bool:
    return bool(_CANT_RE.search(str(text or "")))


def apply_response_gates(final_response: str, *, goal: str, goal_type: str, trace: List[Dict[str, Any]],
                         recent_turns: Sequence[Dict[str, str]], fast_path_used: bool, step_for: Callable[[], int],
                         metric: Callable[[str, int], Any], fast_path_is_pure_recall: bool = False,
                         web_available: bool = True) -> Tuple[str, List[str]]:
    """(final_response after the gates, the gaps they found). Appends the gate records to `trace`."""
    gaps: List[str] = []
    name, gap, replacement = lookup_evidence_gate(final_response, goal_type, trace, fast_path_used)
    if name:
        gaps.append(gap)
        final_response = replacement or final_response
        trace.append({"step": step_for(), "action": name})
        metric(f"agent_{name}_blocks_total", 1)
    # 11bt.2: the URL gate runs on every path but pure recall (a knowledge answer may cite docs it
    # knows). A document-backed answer's evidence is the documents in its own trace; an earlier
    # ASSISTANT answer is never evidence -- that is exactly where the invented URL came from.
    if not fast_path_is_pure_recall:
        evidence = json.dumps(trace, default=str) + " " + str(goal or "") + " " + json.dumps(user_turns_only(list(recent_turns or [])))
        final_response, url_gap, made_up = url_gate(final_response, evidence)
        if url_gap:
            gaps.append(url_gap)
            trace.append({"step": step_for(), "action": "url_gate", "urls": made_up})
            metric("agent_url_gate_blocks_total", 1)
    if answer_is_blank(final_response):   # 11dd: "the documents do not contain the answer" is a true sentence and no answer -- never "goal satisfied"
        gaps.append("the answer only says the documents have nothing; the question was not answered")
        trace.append({"step": step_for(), "action": "blank_gate", "detail": "the documents lane answered nothing and no other source was asked"})
        metric("agent_blank_gate_blocks_total", 1)
    if web_available and says_it_cannot_browse(final_response):   # H7.5: never "I can't look that up" while the web lane exists
        gaps.append("the answer says OpenFist cannot look things up on the web; it can")
        final_response = CANT_REPLACEMENT
        trace.append({"step": step_for(), "action": "cant_gate", "detail": "a false 'I cannot browse / look it up'"})
        metric("agent_cant_gate_blocks_total", 1)
    if response_echoes_goal(final_response, goal):
        gaps.append("the answer repeats the request instead of answering it")
        final_response = "I only repeated your words back, which is not an answer. Tell me what you would like done with that and I will do it."
        trace.append({"step": step_for(), "action": "echo_gate", "detail": "response echoed the goal"})
        metric("agent_echo_gate_blocks_total", 1)
    return final_response, gaps
