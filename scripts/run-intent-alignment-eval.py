#!/usr/bin/env python3
import argparse
import importlib.util
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


def load_openfist_module(repo_root: Path):
    module_path = repo_root / "openfist-service" / "openfist_main.py"
    service_dir = str(repo_root / "openfist-service")
    if service_dir not in sys.path:
        sys.path.insert(0, service_dir)
    spec = importlib.util.spec_from_file_location("openfist_intent_eval_module", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load module spec from {module_path}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except ModuleNotFoundError as exc:
        missing_name = str(getattr(exc, "name", "") or exc).strip()
        requirements_path = repo_root / "openfist-service" / "requirements.txt"
        raise RuntimeError(
            "Unable to run the intent-alignment harness because a service dependency is missing "
            f"({missing_name}). Install the service requirements first, for example: "
            f"python -m pip install -r {requirements_path}"
        ) from exc
    return module


def build_stub_runner_snapshot() -> Dict[str, Any]:
    return {
        "status": "ok",
        "host_control": {"enabled": True, "status": "ok"},
        "allowed_host_tools": [
            "browser_open",
            "keyboard_type",
            "keyboard_hotkey",
            "screen_capture",
            "app_launch",
            "app_close",
            "window_list",
            "window_focus",
            "window_wait",
            "window_bounds",
            "process_list",
            "clipboard_read",
            "clipboard_write",
            "notification_send",
            "text_insert",
            "active_window_read",
            "file_create",
            "file_read",
            "file_update",
            "file_delete",
            "folder_list",
            "folder_create",
            "browser_session_open",
            "browser_navigate",
            "browser_wait",
            "browser_extract",
            "target_discover",
            "observe_state",
            "browser_close",
            "mouse_move",
            "mouse_click",
            "screenshot",
        ],
        "allowed_commands": ["python", "python3", "node", "npm", "git", "curl"],
        "capability_status": {
            "runner_service": True,
            "llm_service": True,
            "host_control_enabled": True,
            "host_control_reachable": True,
            "desktop_tools_available": True,
            "web_lookup_path": True,
            "local_lookup_path": True,
            "workspace_write_access": True,
            "host_window_management": True,
            "clipboard_roundtrip": True,
            "host_file_crud": True,
            "browser_session_workflows": True,
            "target_discovery": True,
            "world_state_observation": True,
        },
    }


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def infer_run_url() -> str:
    server_url = str(os.getenv("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
    repository = str(os.getenv("GITHUB_REPOSITORY") or "").strip().strip("/")
    run_id = str(os.getenv("GITHUB_RUN_ID") or "").strip()
    if repository and run_id:
        return f"{server_url}/{repository}/actions/runs/{run_id}"
    return ""


def safe_ratio(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round(numerator / denominator, 4)


def percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    sorted_values = sorted(float(item) for item in values)
    if len(sorted_values) == 1:
        return round(sorted_values[0], 4)
    bounded_pct = max(0.0, min(100.0, float(pct)))
    rank = (bounded_pct / 100.0) * (len(sorted_values) - 1)
    lower_index = int(rank)
    upper_index = min(lower_index + 1, len(sorted_values) - 1)
    lower_value = sorted_values[lower_index]
    upper_value = sorted_values[upper_index]
    fraction = rank - lower_index
    return round(lower_value + ((upper_value - lower_value) * fraction), 4)


def normalize_release_label(raw_value: Optional[str]) -> str:
    value = str(raw_value or "").strip()
    if value:
        return value
    return str(os.getenv("GITHUB_REF_NAME") or "local").strip() or "local"


def normalize_commit_sha(raw_value: Optional[str]) -> str:
    value = str(raw_value or "").strip()
    if value:
        return value
    return str(os.getenv("GITHUB_SHA") or "").strip()


def host_benchmark_default(name: str, fallback: float) -> float:
    raw = str(os.getenv(name) or "").strip()
    if not raw:
        return float(fallback)
    try:
        return float(raw)
    except ValueError:
        return float(fallback)


def summarize_goal_type_breakdown(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    buckets: Dict[str, Dict[str, Any]] = {}
    for item in results:
        if not isinstance(item, dict):
            continue
        contract = item.get("contract") if isinstance(item.get("contract"), dict) else {}
        goal_type = str(contract.get("goal_type") or "unknown").strip().lower() or "unknown"
        bucket = buckets.setdefault(goal_type, {"goal_type": goal_type, "total": 0, "passed": 0, "failed": 0})
        bucket["total"] += 1
        if bool(item.get("passed", False)):
            bucket["passed"] += 1
        else:
            bucket["failed"] += 1

    output: List[Dict[str, Any]] = []
    for goal_type in sorted(buckets):
        bucket = dict(buckets[goal_type])
        bucket["pass_rate"] = safe_ratio(int(bucket["passed"]), int(bucket["total"]))
        output.append(bucket)
    return output


def summarize_failed_scenarios(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    failed_items: List[Dict[str, Any]] = []
    for item in results:
        if not isinstance(item, dict) or bool(item.get("passed", False)):
            continue
        checks = item.get("checks") if isinstance(item.get("checks"), dict) else {}
        failed_checks = [key for key, value in checks.items() if not bool(value)]
        failed_items.append(
            {
                "id": str(item.get("id") or "").strip(),
                "goal": str(item.get("goal") or "").strip(),
                "failed_checks": failed_checks,
                "missing_intake_field": item.get("missing_intake_field"),
                "preflight_blocked": bool((item.get("preflight") or {}).get("blocked", False))
                if isinstance(item.get("preflight"), dict)
                else False,
            }
        )
    return failed_items


def build_host_manipulation_release_gate(
    results: List[Dict[str, Any]],
    *,
    p50_ms_threshold: float,
    p95_ms_threshold: float,
    min_pass_rate: float,
    min_workflow_hit_rate: float,
) -> Dict[str, Any]:
    benchmark_candidates: List[Dict[str, Any]] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        benchmark = item.get("benchmark") if isinstance(item.get("benchmark"), dict) else {}
        if str(benchmark.get("family") or "").strip().lower() != "host_manipulation":
            continue
        benchmark_candidates.append(item)

    durations = [float(item.get("evaluation_duration_ms", 0.0) or 0.0) for item in benchmark_candidates]
    passed = len([item for item in benchmark_candidates if bool(item.get("passed", False))])
    pass_rate = safe_ratio(passed, len(benchmark_candidates))

    workflow_hit_total = 0
    workflow_hit_passed = 0
    scenario_rows: List[Dict[str, Any]] = []
    for item in benchmark_candidates:
        benchmark = item.get("benchmark") if isinstance(item.get("benchmark"), dict) else {}
        expected = item.get("expected") if isinstance(item.get("expected"), dict) else {}
        required_workflow = str(expected.get("fast_path_workflow") or "").strip()
        actual_workflow = str(((item.get("fast_path_workflow") or {}).get("workflow") if isinstance(item.get("fast_path_workflow"), dict) else "") or "").strip()
        requires_fast_path = bool(benchmark.get("requires_fast_path", False) or required_workflow)
        workflow_hit = (not requires_fast_path) or (required_workflow and actual_workflow == required_workflow)
        if requires_fast_path:
            workflow_hit_total += 1
            if workflow_hit:
                workflow_hit_passed += 1
        scenario_rows.append(
            {
                "id": str(item.get("id") or "").strip(),
                "passed": bool(item.get("passed", False)),
                "evaluation_duration_ms": round(float(item.get("evaluation_duration_ms", 0.0) or 0.0), 4),
                "required_fast_path": required_workflow,
                "actual_fast_path": actual_workflow,
                "workflow_hit": workflow_hit,
            }
        )

    workflow_hit_rate = safe_ratio(workflow_hit_passed, workflow_hit_total) if workflow_hit_total > 0 else 1.0
    p50_ms = percentile(durations, 50.0)
    p95_ms = percentile(durations, 95.0)

    passed_gate = (
        bool(benchmark_candidates)
        and pass_rate >= float(min_pass_rate)
        and workflow_hit_rate >= float(min_workflow_hit_rate)
        and p50_ms <= float(p50_ms_threshold)
        and p95_ms <= float(p95_ms_threshold)
    )

    return {
        "implemented": True,
        "released_by_default": False,
        "gate_scope": "control_plane_benchmark_only",
        "measured_surface": "request intake + intent alignment + preflight + fast-path compilation",
        "scenario_count": len(benchmark_candidates),
        "pass_rate": pass_rate,
        "workflow_hit_rate": round(workflow_hit_rate, 4),
        "p50_ms": p50_ms,
        "p95_ms": p95_ms,
        "thresholds": {
            "p50_ms": float(p50_ms_threshold),
            "p95_ms": float(p95_ms_threshold),
            "min_pass_rate": float(min_pass_rate),
            "min_workflow_hit_rate": float(min_workflow_hit_rate),
        },
        "passed": passed_gate,
        "scenarios": scenario_rows,
        "notes": [
            "This gate measures Open Fist control-plane latency in the regression harness.",
            "It does not claim to measure full end-to-end host UI execution latency on the operator machine.",
        ],
    }


def build_evaluation_summary(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(results)
    passed = len([item for item in results if bool(item.get("passed", False))])
    failed = total - passed

    intent_aligned = 0
    contract_present = 0
    evidence_signature_matched = 0
    preflight_blocked = 0
    supersession_total = 0
    supersession_hits = 0
    correction_total = 0
    correction_hits = 0
    memory_hygiene_total = 0
    memory_hygiene_hits = 0
    generic_operator_total = 0
    generic_operator_hits = 0
    target_resolution_total = 0
    target_resolution_hits = 0

    for item in results:
        if not isinstance(item, dict):
            continue
        intent_match = item.get("intent_match") if isinstance(item.get("intent_match"), dict) else {}
        contract = item.get("contract") if isinstance(item.get("contract"), dict) else {}
        checks = item.get("checks") if isinstance(item.get("checks"), dict) else {}
        preflight = item.get("preflight") if isinstance(item.get("preflight"), dict) else {}
        expected = item.get("expected") if isinstance(item.get("expected"), dict) else {}

        if bool(intent_match.get("aligned", False)):
            intent_aligned += 1
        if bool(contract.get("contract_id")) and bool(contract.get("primary_objective")):
            contract_present += 1
        if bool(checks.get("expected_evidence_signature_match", False)):
            evidence_signature_matched += 1
        if bool(preflight.get("blocked", False)):
            preflight_blocked += 1

        if "supersedes_previous_goal" in expected:
            supersession_total += 1
            if bool(checks.get("expected_supersedes_previous_goal_match", False)):
                supersession_hits += 1
        if str(expected.get("turn_classification_label") or "").strip().lower() == "correction":
            correction_total += 1
            if bool(checks.get("expected_turn_classification_match", False)):
                correction_hits += 1
        if any(
            key in checks
            for key in {
                "expected_memory_bucket_includes_match",
                "expected_memory_bucket_excludes_match",
                "expected_memory_turn_type_match",
                "expected_memory_blocked_terms_match",
            }
        ):
            memory_hygiene_total += 1
            if all(
                bool(checks.get(key, True))
                for key in [
                    "expected_memory_bucket_includes_match",
                    "expected_memory_bucket_excludes_match",
                    "expected_memory_turn_type_match",
                    "expected_memory_blocked_terms_match",
                ]
                if key in checks
            ):
                memory_hygiene_hits += 1
        if "generic_operator_plan_present" in expected or "expected_generic_operator_plan_match" in checks:
            generic_operator_total += 1
            generic_ok = bool(checks.get("expected_generic_operator_plan_match", False))
            if "expected_generic_operator_sequence_match" in checks:
                generic_ok = generic_ok and bool(checks.get("expected_generic_operator_sequence_match", False))
            if generic_ok:
                generic_operator_hits += 1
        if "resolved_target_candidate_min_count" in expected or "selected_target_label_contains" in expected:
            target_resolution_total += 1
            target_ok = True
            if "expected_target_candidate_count_match" in checks:
                target_ok = target_ok and bool(checks.get("expected_target_candidate_count_match", False))
            if "expected_selected_target_match" in checks:
                target_ok = target_ok and bool(checks.get("expected_selected_target_match", False))
            if target_ok:
                target_resolution_hits += 1

    return {
        "total": total,
        "passed": passed,
        "failed": failed,
        "pass_rate": safe_ratio(passed, total),
        "intent_match_rate": safe_ratio(intent_aligned, total),
        "contract_coverage_rate": safe_ratio(contract_present, total),
        "evidence_signature_rate": safe_ratio(evidence_signature_matched, total),
        "preflight_block_rate": safe_ratio(preflight_blocked, total),
        "goal_supersession_accuracy": safe_ratio(supersession_hits, supersession_total),
        "correction_handling_success_rate": safe_ratio(correction_hits, correction_total),
        "memory_hygiene_match_rate": safe_ratio(memory_hygiene_hits, memory_hygiene_total),
        "generic_operator_plan_rate": safe_ratio(generic_operator_hits, generic_operator_total),
        "target_resolution_match_rate": safe_ratio(target_resolution_hits, target_resolution_total),
        "goal_type_breakdown": summarize_goal_type_breakdown(results),
        "failed_scenarios": summarize_failed_scenarios(results),
    }


def load_history_entries(history_path: Path) -> List[Dict[str, Any]]:
    if not history_path.exists() or not history_path.is_file():
        return []

    try:
        payload = json.loads(history_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return []

    if isinstance(payload, dict):
        entries = payload.get("history")
        if isinstance(entries, list):
            return [item for item in entries if isinstance(item, dict)]
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []


def build_history_entry(
    *,
    summary: Dict[str, Any],
    host_release_gate: Dict[str, Any],
    scenario_file: str,
    release_label: str,
    commit_sha: str,
    run_url: str,
) -> Dict[str, Any]:
    return {
        "generated_at": utc_now_iso(),
        "release_label": release_label,
        "commit_sha": commit_sha,
        "run_url": run_url,
        "scenario_file": scenario_file,
        "summary": {
            "total": int(summary.get("total", 0) or 0),
            "passed": int(summary.get("passed", 0) or 0),
            "failed": int(summary.get("failed", 0) or 0),
            "pass_rate": float(summary.get("pass_rate", 0.0) or 0.0),
            "intent_match_rate": float(summary.get("intent_match_rate", 0.0) or 0.0),
            "contract_coverage_rate": float(summary.get("contract_coverage_rate", 0.0) or 0.0),
            "evidence_signature_rate": float(summary.get("evidence_signature_rate", 0.0) or 0.0),
            "preflight_block_rate": float(summary.get("preflight_block_rate", 0.0) or 0.0),
            "host_release_gate_passed": bool(host_release_gate.get("passed", False)),
            "host_release_gate_p95_ms": float(host_release_gate.get("p95_ms", 0.0) or 0.0),
            "host_release_gate_workflow_hit_rate": float(host_release_gate.get("workflow_hit_rate", 0.0) or 0.0),
        },
        "failed_scenarios": summary.get("failed_scenarios") if isinstance(summary.get("failed_scenarios"), list) else [],
    }


def build_trend_summary(
    current_summary: Dict[str, Any],
    current_host_release_gate: Dict[str, Any],
    previous_entry: Optional[Dict[str, Any]],
    history_entries: List[Dict[str, Any]],
) -> Dict[str, Any]:
    previous_summary = previous_entry.get("summary") if isinstance(previous_entry, dict) else {}

    def delta(metric_name: str) -> Optional[float]:
        if not isinstance(previous_summary, dict) or metric_name not in previous_summary:
            return None
        return round(
            float(current_summary.get(metric_name, 0.0) or 0.0) - float(previous_summary.get(metric_name, 0.0) or 0.0),
            4,
        )

    def gate_delta(metric_name: str, current_value: float) -> Optional[float]:
        if not isinstance(previous_summary, dict) or metric_name not in previous_summary:
            return None
        return round(float(current_value) - float(previous_summary.get(metric_name, 0.0) or 0.0), 4)

    return {
        "has_previous": bool(previous_entry),
        "previous_release_label": str(previous_entry.get("release_label") or "").strip() if isinstance(previous_entry, dict) else "",
        "previous_generated_at": str(previous_entry.get("generated_at") or "").strip() if isinstance(previous_entry, dict) else "",
        "delta_pass_rate": delta("pass_rate"),
        "delta_intent_match_rate": delta("intent_match_rate"),
        "delta_contract_coverage_rate": delta("contract_coverage_rate"),
        "delta_evidence_signature_rate": delta("evidence_signature_rate"),
        "delta_host_release_gate_p95_ms": gate_delta(
            "host_release_gate_p95_ms",
            float(current_host_release_gate.get("p95_ms", 0.0) or 0.0),
        ),
        "delta_host_release_gate_workflow_hit_rate": gate_delta(
            "host_release_gate_workflow_hit_rate",
            float(current_host_release_gate.get("workflow_hit_rate", 0.0) or 0.0),
        ),
        "history": history_entries[-10:],
    }


def format_delta(value: Optional[float]) -> str:
    if value is None:
        return "n/a"
    prefix = "+" if value > 0 else ""
    return f"{prefix}{value:.4f}"


def render_dashboard_markdown(
    *,
    scenario_file: str,
    release_label: str,
    commit_sha: str,
    run_url: str,
    summary: Dict[str, Any],
    host_release_gate: Dict[str, Any],
    trend: Dict[str, Any],
) -> str:
    lines: List[str] = [
        "# Intent Alignment KPI Dashboard",
        "",
        f"- Generated: {utc_now_iso()}",
        f"- Release label: {release_label}",
        f"- Commit SHA: {commit_sha or 'n/a'}",
        f"- Scenario file: `{scenario_file}`",
    ]
    if run_url:
        lines.append(f"- Workflow run: {run_url}")

    lines.extend(
        [
            "",
            "## KPI snapshot",
            "",
            "| KPI | Value |",
            "| --- | ---: |",
            f"| Scenario pass rate | {float(summary.get('pass_rate', 0.0) or 0.0):.4f} |",
            f"| Intent match rate | {float(summary.get('intent_match_rate', 0.0) or 0.0):.4f} |",
            f"| Contract coverage rate | {float(summary.get('contract_coverage_rate', 0.0) or 0.0):.4f} |",
            f"| Evidence signature rate | {float(summary.get('evidence_signature_rate', 0.0) or 0.0):.4f} |",
            f"| Preflight block rate | {float(summary.get('preflight_block_rate', 0.0) or 0.0):.4f} |",
            f"| Goal supersession accuracy | {float(summary.get('goal_supersession_accuracy', 0.0) or 0.0):.4f} |",
            f"| Correction handling success rate | {float(summary.get('correction_handling_success_rate', 0.0) or 0.0):.4f} |",
            f"| Memory hygiene match rate | {float(summary.get('memory_hygiene_match_rate', 0.0) or 0.0):.4f} |",
            f"| Generic operator plan rate | {float(summary.get('generic_operator_plan_rate', 0.0) or 0.0):.4f} |",
            f"| Target resolution match rate | {float(summary.get('target_resolution_match_rate', 0.0) or 0.0):.4f} |",
            "",
            "## Host-manipulation release gate",
            "",
            "| Metric | Value |",
            "| --- | ---: |",
            f"| Gate passed | {str(bool(host_release_gate.get('passed', False))).lower()} |",
            f"| Scenario count | {int(host_release_gate.get('scenario_count', 0) or 0)} |",
            f"| Host pass rate | {float(host_release_gate.get('pass_rate', 0.0) or 0.0):.4f} |",
            f"| Workflow hit rate | {float(host_release_gate.get('workflow_hit_rate', 0.0) or 0.0):.4f} |",
            f"| p50 control-plane ms | {float(host_release_gate.get('p50_ms', 0.0) or 0.0):.4f} |",
            f"| p95 control-plane ms | {float(host_release_gate.get('p95_ms', 0.0) or 0.0):.4f} |",
            "",
            "## Trend vs previous run",
            "",
            "| KPI | Delta |",
            "| --- | ---: |",
            f"| Scenario pass rate | {format_delta(trend.get('delta_pass_rate'))} |",
            f"| Intent match rate | {format_delta(trend.get('delta_intent_match_rate'))} |",
            f"| Contract coverage rate | {format_delta(trend.get('delta_contract_coverage_rate'))} |",
            f"| Evidence signature rate | {format_delta(trend.get('delta_evidence_signature_rate'))} |",
            f"| Host release gate p95 ms | {format_delta(trend.get('delta_host_release_gate_p95_ms'))} |",
            f"| Host workflow hit rate | {format_delta(trend.get('delta_host_release_gate_workflow_hit_rate'))} |",
        ]
    )

    goal_type_breakdown = summary.get("goal_type_breakdown") if isinstance(summary.get("goal_type_breakdown"), list) else []
    if goal_type_breakdown:
        lines.extend(
            [
                "",
                "## Goal-type breakdown",
                "",
                "| Goal type | Total | Passed | Failed | Pass rate |",
                "| --- | ---: | ---: | ---: | ---: |",
            ]
        )
        for item in goal_type_breakdown:
            if not isinstance(item, dict):
                continue
            lines.append(
                "| {goal_type} | {total} | {passed} | {failed} | {pass_rate:.4f} |".format(
                    goal_type=str(item.get("goal_type") or "unknown"),
                    total=int(item.get("total", 0) or 0),
                    passed=int(item.get("passed", 0) or 0),
                    failed=int(item.get("failed", 0) or 0),
                    pass_rate=float(item.get("pass_rate", 0.0) or 0.0),
                )
            )

    failed_scenarios = summary.get("failed_scenarios") if isinstance(summary.get("failed_scenarios"), list) else []
    lines.extend(["", "## Failed scenarios", ""])
    if failed_scenarios:
        for item in failed_scenarios:
            if not isinstance(item, dict):
                continue
            failed_checks = ", ".join(str(check) for check in (item.get("failed_checks") or []) if str(check).strip()) or "(unknown)"
            lines.append(f"- `{str(item.get('id') or '').strip()}` — {failed_checks}")
    else:
        lines.append("- None. All scenarios passed.")

    history_entries = trend.get("history") if isinstance(trend.get("history"), list) else []
    if history_entries:
        lines.extend(
            [
                "",
                "## Recent history",
                "",
                "| Generated at | Release | Pass rate | Intent match | Failed |",
                "| --- | --- | ---: | ---: | ---: |",
            ]
        )
        for item in history_entries:
            if not isinstance(item, dict):
                continue
            item_summary = item.get("summary") if isinstance(item.get("summary"), dict) else {}
            lines.append(
                "| {generated_at} | {release_label} | {pass_rate:.4f} | {intent_match_rate:.4f} | {failed} |".format(
                    generated_at=str(item.get("generated_at") or ""),
                    release_label=str(item.get("release_label") or ""),
                    pass_rate=float(item_summary.get("pass_rate", 0.0) or 0.0),
                    intent_match_rate=float(item_summary.get("intent_match_rate", 0.0) or 0.0),
                    failed=int(item_summary.get("failed", 0) or 0),
                )
            )

    return "\n".join(lines).strip() + "\n"


def write_json_file(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run OpenFist intent-alignment scenario evaluation")
    parser.add_argument(
        "--repo-root",
        default=str(Path(__file__).resolve().parents[1]),
        help="Path to the openfist repo root",
    )
    parser.add_argument(
        "--scenario-file",
        default=None,
        help="Optional scenario file override",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Maximum number of scenarios to evaluate",
    )
    parser.add_argument(
        "--output-json",
        default=None,
        help="Optional path to write the evaluation result as JSON",
    )
    parser.add_argument(
        "--history-json",
        default=None,
        help="Optional path to read/write KPI trend history JSON",
    )
    parser.add_argument(
        "--history-limit",
        type=int,
        default=40,
        help="Maximum number of history entries to retain",
    )
    parser.add_argument(
        "--dashboard-markdown",
        default=None,
        help="Optional path to write a markdown KPI dashboard summary",
    )
    parser.add_argument(
        "--release-label",
        default=None,
        help="Optional release label (defaults to GITHUB_REF_NAME or local)",
    )
    parser.add_argument(
        "--commit-sha",
        default=None,
        help="Optional commit SHA (defaults to GITHUB_SHA)",
    )
    parser.add_argument(
        "--run-url",
        default=None,
        help="Optional workflow run URL",
    )
    parser.add_argument(
        "--host-benchmark-p50-ms",
        type=float,
        default=host_benchmark_default("OPENFIST_HOST_BENCHMARK_P50_MS", 75.0),
        help="Release-gate threshold for host-manipulation control-plane p50 latency in milliseconds",
    )
    parser.add_argument(
        "--host-benchmark-p95-ms",
        type=float,
        default=host_benchmark_default("OPENFIST_HOST_BENCHMARK_P95_MS", 150.0),
        help="Release-gate threshold for host-manipulation control-plane p95 latency in milliseconds",
    )
    parser.add_argument(
        "--host-benchmark-min-pass-rate",
        type=float,
        default=host_benchmark_default("OPENFIST_HOST_BENCHMARK_MIN_PASS_RATE", 1.0),
        help="Minimum passing rate for host-manipulation regression scenarios",
    )
    parser.add_argument(
        "--host-benchmark-min-workflow-hit-rate",
        type=float,
        default=host_benchmark_default("OPENFIST_HOST_BENCHMARK_MIN_WORKFLOW_HIT_RATE", 1.0),
        help="Minimum workflow-hit rate for host-manipulation fast-path scenarios",
    )
    parser.add_argument(
        "--enforce-host-release-gate",
        action="store_true",
        default=str(os.getenv("OPENFIST_HOST_RELEASE_GATE_ENFORCED", "false")).strip().lower() in {"1", "true", "yes", "on"},
        help="Fail the harness if the host-manipulation release gate is not satisfied",
    )
    args = parser.parse_args()

    repo_root = Path(args.repo_root).resolve()
    module = load_openfist_module(repo_root)
    scenario_file = args.scenario_file or str(repo_root / "openfist-service" / "evaluation" / "intent_alignment_scenarios.json")
    scenarios: List[Dict[str, Any]] = module.load_intent_alignment_scenarios(scenario_file, args.limit)
    runner_snapshot = build_stub_runner_snapshot()
    host_tools_set = {
        "browser_open",
        "keyboard_type",
        "keyboard_hotkey",
        "screen_capture",
        "app_launch",
        "app_close",
        "window_list",
        "window_focus",
        "window_wait",
        "window_bounds",
        "process_list",
        "clipboard_read",
        "clipboard_write",
        "notification_send",
        "text_insert",
        "active_window_read",
        "file_create",
        "file_read",
        "file_update",
        "file_delete",
        "folder_list",
        "folder_create",
        "browser_session_open",
        "browser_navigate",
        "browser_wait",
        "browser_extract",
            "target_discover",
            "observe_state",
        "browser_close",
        "mouse_move",
        "mouse_click",
        "screenshot",
    }

    results: List[Dict[str, Any]] = []
    for item in scenarios:
        started = time.perf_counter()
        result = module.evaluate_intent_alignment_scenario(
            scenario=item,
            host_tools_set=host_tools_set,
            runner_health=runner_snapshot,
        )
        result["benchmark"] = item.get("benchmark") if isinstance(item.get("benchmark"), dict) else {}
        result["expected"] = item.get("expected") if isinstance(item.get("expected"), dict) else {}
        result["evaluation_duration_ms"] = round((time.perf_counter() - started) * 1000.0, 4)
        results.append(result)

    summary = build_evaluation_summary(results)
    host_release_gate = build_host_manipulation_release_gate(
        results,
        p50_ms_threshold=args.host_benchmark_p50_ms,
        p95_ms_threshold=args.host_benchmark_p95_ms,
        min_pass_rate=args.host_benchmark_min_pass_rate,
        min_workflow_hit_rate=args.host_benchmark_min_workflow_hit_rate,
    )
    release_label = normalize_release_label(args.release_label)
    commit_sha = normalize_commit_sha(args.commit_sha)
    run_url = str(args.run_url or infer_run_url()).strip()

    history_entries: List[Dict[str, Any]] = []
    previous_entry: Optional[Dict[str, Any]] = None
    if args.history_json:
        history_path = Path(args.history_json).resolve()
        history_entries = load_history_entries(history_path)
        previous_entry = history_entries[-1] if history_entries else None
        current_entry = build_history_entry(
            summary=summary,
            host_release_gate=host_release_gate,
            scenario_file=scenario_file,
            release_label=release_label,
            commit_sha=commit_sha,
            run_url=run_url,
        )
        history_entries = (history_entries + [current_entry])[-max(1, int(args.history_limit)) :]
        write_json_file(history_path, {"history": history_entries})

    trend = build_trend_summary(summary, host_release_gate, previous_entry, history_entries)
    payload = {
        "scenario_file": scenario_file,
        "generated_at": utc_now_iso(),
        "release": {
            "label": release_label,
            "commit_sha": commit_sha,
            "run_url": run_url,
        },
        "summary": summary,
        "host_manipulation_release_gate": host_release_gate,
        "trend": trend,
        "results": results,
    }

    output_json = args.output_json
    if output_json:
        write_json_file(Path(output_json).resolve(), payload)

    if args.dashboard_markdown:
        dashboard_path = Path(args.dashboard_markdown).resolve()
        dashboard_path.parent.mkdir(parents=True, exist_ok=True)
        dashboard_path.write_text(
            render_dashboard_markdown(
                scenario_file=scenario_file,
                release_label=release_label,
                commit_sha=commit_sha,
                run_url=run_url,
                summary=summary,
                host_release_gate=host_release_gate,
                trend=trend,
            ),
            encoding="utf-8",
        )

    print(json.dumps(payload, indent=2))
    if int(summary.get("failed", 0) or 0) != 0:
        return 1
    if args.enforce_host_release_gate and not bool(host_release_gate.get("passed", False)):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())