"""intent_alignment.py -- does the plan still match what he asked (the 2026-12-08 line-cap seam, out of
openfist_main.py the same way tool_dispatch.py, run_render.py and fast_path_stage.py were).

What lives here: the goal's entities, the intent hypotheses and the pick between them, the capability preflight, the
plan-contract alignment score, the action context-leak check and the "open it in the browser" test -- plus the two
helpers every one of them leans on (the goal-type normaliser and the stop-word tokenizer, which memory recall shares).
Pure functions of strings and dicts: nothing here reads state, talks to a model or touches the PC. The execution
guard that also reads the app catalog and the tool table stays in openfist_main.py.

Every name is re-exported from openfist_main, so call sites and tests reach them as before (tests/test_module_split.py).
"""
import re
from typing import Any, Dict, List, Optional

# Words that carry no retrieval signal. Without this list, "the"/"and"/"with" alone were enough
# for an old goal to match a new one and be injected into the planner prompt (goal bleed-through).
MEMORY_STOP_WORDS = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "then", "when", "you", "are", "was", "were",
    "been", "have", "has", "had", "not", "but", "can", "will", "all", "each", "into", "also", "its", "any",
    "please", "want", "need", "like", "some", "them", "they", "your", "our", "what", "which",
    "there", "here", "about", "after", "before", "should", "would", "could", "make", "made", "use", "using",
    "user", "agent", "goal", "task", "tool", "tools", "result", "results", "step", "steps", "run", "ran",
    "true", "false", "none", "null", "ok", "okay", "yes", "now", "new", "get", "got", "let", "set",
})


def tokenize_memory_text(value: str, max_tokens: int = 120) -> List[str]:
    seen: set[str] = set()
    output: List[str] = []
    for token in re.findall(r"[a-zA-Z0-9_]+", str(value or "").lower()):
        if len(token) < 3 or token.isdigit() or token in seen or token in MEMORY_STOP_WORDS:
            continue
        seen.add(token)
        output.append(token)
        if len(output) >= max_tokens:
            break
    return output


def infer_goal_type(task_class: str) -> str:
    normalized = str(task_class or "").strip().lower()
    allowed = {
        "information_lookup",
        "desktop_control",
        "artifact_generation",
        "automation_workflow",
        "general",
    }
    return normalized if normalized in allowed else "general"


def extract_goal_entity_grounding(goal: str) -> Dict[str, Any]:
    text = str(goal or "").strip()
    lowered = text.lower()
    raw_urls = re.findall(r"https?://[^\s\"'<>]+", text)
    raw_domain_references = re.findall(
        r"\b(?:[a-zA-Z0-9-]+\.)+[A-Za-z]{2,}(?:/[^\s\"'<>]*)?\b",
        text,
    )
    ignored_domain_suffixes = {
        "md", "txt", "json", "yaml", "yml", "toml", "ini", "cfg", "conf",
        "png", "jpg", "jpeg", "gif", "svg", "webp", "ico", "pdf",
        "py", "ps1", "sh", "bat", "cmd", "rs", "js", "ts", "tsx", "html", "css",
    }
    urls: List[str] = []
    seen_urls: set[str] = set()
    for candidate in raw_urls + raw_domain_references:
        normalized_candidate = str(candidate or "").strip().strip(".,;:!?()[]{}")
        if not normalized_candidate:
            continue
        host_fragment = normalized_candidate.split("/", 1)[0].lower()
        suffix = host_fragment.rsplit(".", 1)[-1] if "." in host_fragment else ""
        if suffix in ignored_domain_suffixes:
            continue
        key = normalized_candidate.lower()
        if key in seen_urls:
            continue
        seen_urls.add(key)
        urls.append(normalized_candidate)

    person_candidates: List[str] = []
    if re.search(r"\b(me|myself|my)\b", lowered):
        person_candidates.append("self")

    _entity_ignore_words = {
        "open", "windows", "start", "menu", "find", "the", "this", "that",
        "search", "get", "set", "run", "use", "let", "make", "take", "give",
        "show", "help", "look", "put", "try", "ask", "add", "move", "play",
        "turn", "keep", "begin", "seem", "call", "need", "become", "leave",
        "feel", "since", "because", "when", "where", "what", "which", "who",
        "how", "but", "not", "all", "been", "will", "more", "some", "time",
        "very", "just", "know", "also", "back", "after", "year", "our",
        "about", "over", "such", "here", "than", "only", "other", "new",
        "now", "click", "type", "close", "stop", "down", "file", "next",
        "last", "most", "first", "browser", "session", "navigate", "page",
        "tool", "goal", "action", "step", "plan", "must", "should", "could",
        "would", "can", "may", "might", "shall", "using", "because",
        "however", "therefore", "current", "previous", "following", "recent",
    }
    for match in re.findall(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\b", text):
        normalized = match.strip()
        if normalized.lower() in _entity_ignore_words:
            continue
        person_candidates.append(normalized)

    organizations = re.findall(
        r"\b([A-Z][a-zA-Z0-9&.-]+\s+(?:Inc|LLC|Corp|Corporation|Company|Ltd))\b",
        text,
    )
    locations = re.findall(r"\b(?:in|at|near)\s+([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)?)\b", text)
    date_ranges = re.findall(r"\b(20\d{2}|19\d{2}|last\s+\d+\s+(?:days|weeks|months))\b", lowered)

    dedup_people: List[str] = []
    seen_people: set[str] = set()
    for candidate in person_candidates:
        key = candidate.lower()
        if key in seen_people:
            continue
        seen_people.add(key)
        dedup_people.append(candidate)

    # Every proper name in the goal is in scope. Capping at three dropped "Amazon" from "Log into
    # my Gmail and write ... a screenshot of my Amazon orders history" (self, Log, Gmail took the
    # slots) and the guard then called the Amazon step a context leak (2026-09-07, 11v).
    emails = re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", text)
    primary_entities = dedup_people[:10] + organizations[:3] + locations[:3] + emails[:3]
    if urls:
        primary_entities.extend(urls[:3])

    return {
        "people": dedup_people[:10],
        "organizations": organizations[:4],
        "locations": locations[:4],
        "date_ranges": date_ranges[:4],
        "urls": urls[:6],
        "emails": emails[:4],
        "primary_entities": primary_entities[:16],
    }


def build_intent_hypotheses(
    contract: Dict[str, Any],
    entity_grounding: Dict[str, Any],
) -> List[Dict[str, Any]]:
    goal_type = str(contract.get("goal_type") or "general").strip().lower()
    source_scope = str(contract.get("source_scope") or "not_applicable").strip().lower()
    required_outputs = contract.get("required_outputs") if isinstance(contract.get("required_outputs"), list) else []
    hypotheses: List[Dict[str, Any]] = []

    if goal_type == "information_lookup":
        scope_scores = {
            "local_files": 0.52,
            "web": 0.52,
            "both": 0.6,
        }
        if source_scope in scope_scores:
            scope_scores[source_scope] = max(scope_scores[source_scope], 0.83)
        for scope, confidence in scope_scores.items():
            hypotheses.append(
                {
                    "intent": "information_lookup",
                    "source_scope": scope,
                    "confidence": round(confidence, 3),
                    "rationale": f"lookup scope candidate={scope}",
                }
            )
    elif goal_type == "desktop_control":
        target_app = "unknown"
        lowered_goal = str(contract.get("user_goal_raw") or "").lower()
        for app_name in ["notepad", "calculator", "chrome", "edge", "firefox", "terminal", "powershell", "start menu"]:
            if app_name in lowered_goal:
                target_app = app_name
                break
        hypotheses.append(
            {
                "intent": "desktop_control",
                "target_app": target_app,
                "source_scope": "not_applicable",
                "execution_surface": "host_desktop",
                "confidence": 0.82 if target_app != "unknown" else 0.64,
                "rationale": "desktop action inferred from goal phrasing",
            }
        )
    elif goal_type == "artifact_generation":
        artifact_target = str(required_outputs[0]) if required_outputs else "create artifact"
        artifact_target_scope = "host" if "host-local artifact" in artifact_target.lower() else "workspace"
        hypotheses.append(
            {
                "intent": "artifact_generation",
                "artifact_target": artifact_target,
                "artifact_target_scope": artifact_target_scope,
                "source_scope": "not_applicable",
                "confidence": 0.88,
                "rationale": "artifact request inferred from create/generate keywords",
            }
        )
    elif goal_type == "automation_workflow":
        hypotheses.append(
            {
                "intent": "automation_workflow",
                "source_scope": "not_applicable",
                "execution_surface": "workspace",
                "confidence": 0.78,
                "rationale": "workflow/deployment language detected",
            }
        )
    else:
        hypotheses.append(
            {
                "intent": "general",
                "source_scope": "mixed",
                "confidence": 0.58,
                "rationale": "fallback hypothesis",
            }
        )

    if entity_grounding.get("primary_entities"):
        for item in hypotheses:
            item["entities"] = list(entity_grounding.get("primary_entities") or [])[:16]
    return hypotheses


def select_intent_hypothesis(hypotheses: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(hypotheses, list) or not hypotheses:
        return {
            "intent": "general",
            "source_scope": "mixed",
            "confidence": 0.0,
            "rationale": "no hypotheses available",
        }

    ranked = sorted(
        [item for item in hypotheses if isinstance(item, dict)],
        key=lambda item: float(item.get("confidence", 0.0) or 0.0),
        reverse=True,
    )
    return dict(ranked[0]) if ranked else {
        "intent": "general",
        "source_scope": "mixed",
        "confidence": 0.0,
        "rationale": "no valid hypotheses",
    }


def evaluate_intent_match(
    contract: Dict[str, Any],
    selected_intent: Dict[str, Any],
    semantic_plan: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    safe_contract = contract if isinstance(contract, dict) else {}
    safe_intent = selected_intent if isinstance(selected_intent, dict) else {}
    safe_plan = semantic_plan if isinstance(semantic_plan, dict) else {}

    expected_goal_type = infer_goal_type(str(safe_contract.get("goal_type") or "general"))
    selected_intent_name = str(safe_intent.get("intent") or "general").strip().lower() or "general"
    plan_intent_name = str(safe_plan.get("intent") or "").strip().lower()

    match_reasons: List[str] = []
    mismatches: List[str] = []
    if selected_intent_name == expected_goal_type:
        match_reasons.append("selected_intent_matches_goal_type")
    else:
        mismatches.append("selected_intent_mismatch")

    if plan_intent_name:
        if expected_goal_type in plan_intent_name or selected_intent_name in plan_intent_name:
            match_reasons.append("plan_intent_matches")
        else:
            mismatches.append("plan_intent_mismatch")

    expected_scope = str(safe_contract.get("source_scope") or "not_applicable").strip().lower()
    selected_scope = str(safe_intent.get("source_scope") or "").strip().lower()
    if expected_scope not in {"", "not_applicable"}:
        if not selected_scope:
            mismatches.append("missing_selected_scope")
        elif selected_scope == expected_scope:
            match_reasons.append("source_scope_matches")
        elif expected_scope == "both" and selected_scope in {"local_files", "web", "both"}:
            match_reasons.append("source_scope_partial_match")
        else:
            mismatches.append("source_scope_mismatch")

    confidence = max(0.0, min(1.0, float(safe_intent.get("confidence", 0.0) or 0.0)))
    aligned = not mismatches
    return {
        "aligned": aligned,
        "expected_goal_type": expected_goal_type,
        "selected_intent": selected_intent_name,
        "expected_source_scope": expected_scope,
        "selected_source_scope": selected_scope,
        "confidence": confidence,
        "match_reasons": match_reasons,
        "mismatches": mismatches,
    }


def build_capability_preflight_matrix(
    contract: Dict[str, Any],
    selected_intent: Dict[str, Any],
    host_tools_set: set[str],
    runner_health: Dict[str, Any],
) -> Dict[str, Any]:
    safe_contract = contract if isinstance(contract, dict) else {}
    safe_intent = selected_intent if isinstance(selected_intent, dict) else {}
    safe_health = runner_health if isinstance(runner_health, dict) else {}
    goal_type = infer_goal_type(str(safe_contract.get("goal_type") or "general"))

    required_capabilities: List[Dict[str, Any]] = [
        {"name": "llm_service", "required": True},
        {"name": "runner_service", "required": True},
    ]

    if goal_type == "desktop_control":
        required_capabilities.extend(
            [
                {"name": "host_control_enabled", "required": True},
                {"name": "host_control_reachable", "required": True},
                {"name": "desktop_tools_available", "required": True},
            ]
        )
    elif goal_type == "artifact_generation":
        required_capabilities.append({"name": "workspace_write_access", "required": True})
    elif goal_type == "information_lookup":
        scope = str(safe_intent.get("source_scope") or safe_contract.get("source_scope") or "both").strip().lower()
        if scope in {"web", "both"}:
            required_capabilities.append({"name": "web_lookup_path", "required": True})
        if scope in {"local_files", "both"}:
            required_capabilities.append({"name": "local_lookup_path", "required": True})

    host_control = safe_health.get("host_control") if isinstance(safe_health.get("host_control"), dict) else {}
    health_capability_status = (
        safe_health.get("capability_status") if isinstance(safe_health.get("capability_status"), dict) else {}
    )
    host_control_enabled = bool(host_control.get("enabled", True))
    host_control_ok = str(host_control.get("status") or "").strip().lower() == "ok"
    available_host_tools = set(
        str(tool).strip().lower() for tool in (safe_health.get("allowed_host_tools") or []) if str(tool).strip()
    )
    if not available_host_tools:
        available_host_tools = set(host_tools_set)

    runner_service_ok = bool(
        health_capability_status.get(
            "runner_service",
            str(safe_health.get("status") or "ok").strip().lower() == "ok",
        )
    )
    llm_service_ok = bool(health_capability_status.get("llm_service", True))

    capability_status: Dict[str, bool] = {
        "llm_service": llm_service_ok,
        "runner_service": runner_service_ok,
        "host_control_enabled": host_control_enabled,
        "host_control_reachable": host_control_ok,
        "desktop_tools_available": bool(
            health_capability_status.get("desktop_tools_available", bool(available_host_tools & host_tools_set))
        ),
        "workspace_write_access": bool(health_capability_status.get("workspace_write_access", True)),
        "web_lookup_path": bool(
            health_capability_status.get(
                "web_lookup_path",
                host_control_enabled and host_control_ok and bool({"browser_open", "browser_session_open"} & available_host_tools),
            )
        ),
        "local_lookup_path": bool(health_capability_status.get("local_lookup_path", True)),
    }

    missing_required: List[str] = []
    for item in required_capabilities:
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        if bool(item.get("required", False)) and not bool(capability_status.get(name, False)):
            missing_required.append(name)

    pivot_strategy: List[str] = []
    if "host_control_enabled" in missing_required or "host_control_reachable" in missing_required:
        pivot_strategy.append("Pivot to constrained local-only mode when possible")
        pivot_strategy.append("Provide specific setup guidance: start host-control-agent and set OPENFIST_HOST_CONTROL_ENABLED=true")
    if "web_lookup_path" in missing_required:
        pivot_strategy.append("Use local_files scope only and report web lookup unavailable")
    if "workspace_write_access" in missing_required:
        pivot_strategy.append("Use response-only mode and return exact artifact command for manual execution")

    return {
        "goal_type": goal_type,
        "required_capabilities": required_capabilities,
        "capability_status": capability_status,
        "missing_required": missing_required,
        "pivot_strategy": pivot_strategy,
        "blocked": bool(missing_required),
    }


def evaluate_plan_contract_alignment(
    contract: Dict[str, Any],
    semantic_plan: Dict[str, Any],
    plan_steps: List[Dict[str, Any]],
) -> Dict[str, Any]:
    safe_contract = contract if isinstance(contract, dict) else {}
    safe_plan = semantic_plan if isinstance(semantic_plan, dict) else {}
    safe_steps = [item for item in (plan_steps or []) if isinstance(item, dict)]

    objective = str(safe_contract.get("primary_objective") or "").strip()
    success_test = str(safe_contract.get("success_test") or "").strip()
    required_outputs = [
        str(item).strip()
        for item in (safe_contract.get("required_outputs") if isinstance(safe_contract.get("required_outputs"), list) else [])
        if str(item).strip()
    ]
    completion_criteria = str(safe_plan.get("completion_criteria") or "").strip()

    issues: List[Dict[str, Any]] = []
    objective_tokens = set(tokenize_memory_text(objective, 24))
    plan_corpus = " ".join(
        [
            str(safe_plan.get("intent") or ""),
            completion_criteria,
            " ".join(str(step.get("objective") or "") for step in safe_steps),
        ]
    )
    plan_tokens = set(tokenize_memory_text(plan_corpus, 120))

    objective_overlap = len(objective_tokens & plan_tokens)
    if objective_tokens and objective_overlap <= 0:
        issues.append(
            {
                "code": "objective_not_mapped",
                "detail": "No semantic overlap between contract primary objective and semantic plan",
            }
        )

    missing_outputs: List[str] = []
    for output in required_outputs:
        output_tokens = set(tokenize_memory_text(output, 20))
        if not output_tokens:
            continue
        if len(output_tokens & plan_tokens) <= 0:
            missing_outputs.append(output)
    if missing_outputs:
        issues.append(
            {
                "code": "required_outputs_not_covered",
                "detail": "Required outputs missing from plan",
                "missing_outputs": missing_outputs,
            }
        )

    success_tokens = set(tokenize_memory_text(success_test, 20))
    completion_tokens = set(tokenize_memory_text(completion_criteria, 60))
    if success_tokens and len(success_tokens & completion_tokens) <= 0:
        issues.append(
            {
                "code": "success_test_not_reflected",
                "detail": "Plan completion criteria does not map to intake success_test",
            }
        )

    if safe_steps:
        final_step = safe_steps[-1]
        final_kind = str(final_step.get("kind") or "").strip().lower()
        if final_kind not in {"respond", "analyze", "run_command", "run_tool"}:
            issues.append(
                {
                    "code": "invalid_final_step",
                    "detail": f"Unexpected final step kind: {final_kind}",
                }
            )
    else:
        issues.append(
            {
                "code": "empty_plan_steps",
                "detail": "Semantic plan has no executable steps",
            }
        )

    return {
        "issues": issues,
        "has_blocking_issues": bool(issues),
        "objective_overlap": objective_overlap,
        "required_outputs_count": len(required_outputs),
    }


def detect_action_context_leak(action_text: str, allowed_entities: List[str]) -> Dict[str, Any]:
    grounded = extract_goal_entity_grounding(action_text)
    observed_entities = [str(item).strip().lower() for item in (grounded.get("primary_entities") or []) if str(item).strip()]
    allowed = {str(item).strip().lower() for item in (allowed_entities or []) if str(item).strip()}
    if not observed_entities or not allowed:
        return {
            "leak_detected": False,
            "observed_entities": observed_entities,
            "allowed_entities": sorted(allowed),
            "out_of_scope_entities": [],
        }

    out_of_scope = [item for item in observed_entities if item not in allowed]
    leak_detected = bool(out_of_scope and not any(item in allowed for item in observed_entities))
    return {
        "leak_detected": leak_detected,
        "observed_entities": observed_entities,
        "allowed_entities": sorted(allowed),
        "out_of_scope_entities": out_of_scope,
    }


_BROWSER_OPEN_INTENT_RE = re.compile(
    r"\b(?:open|launch|pull\s+up|bring\s+up|go\s+to|visit|browse\s+to|navigate\s+to|"
    r"load\s+(?:up\s+)?(?:the\s+)?(?:page|site|website|url)|"
    r"show\s+(?:me\s+)?(?:the\s+)?(?:page|site|website|tab)|"
    r"in\s+(?:my|the|a)\s+browser|on\s+(?:my\s+)?screen)\b",
    re.IGNORECASE,
)


def goal_requests_browser_open(goal: str) -> bool:
    """Did the owner ask for a page to be PUT ON THEIR SCREEN?

    browser_open hands a URL to the owner's DEFAULT browser and returns nothing readable -- no page
    text, no title, no HTTP status. It is a launch tool, not a read tool, so it can never answer a
    lookup. This is the owner's own complaint, verbatim: "It tries to use the default web browser,
    and then cannot connect to make a search. Then it opens a new web browser and nothing... just a
    blank page." Only a goal that literally asks for something to be opened or shown may use it;
    everything else must go through browser_navigate, which is session-backed and returns content.
    """
    return bool(_BROWSER_OPEN_INTENT_RE.search(str(goal or "")))
