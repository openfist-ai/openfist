"""Classify bench failures into a taxonomy, deterministically, from the results JSON.

Why this is not an LLM: the same 8B model that produced the failure is a poor judge of it, and its
errors are correlated with the ones we are trying to find. Everything here is rules over evidence the
bench already records — the trace, the failed check text, the server traceback, the verifier verdict.
A second model on top would add confidence, not accuracy.

    python scripts/bench/triage.py scripts/bench/results/<file>.json
    python scripts/bench/triage.py <file>.json --json            # machine-readable, for the nightly loop

Categories are ordered by what they cost to fix and by what blocks what: a server error hides every
other signal in the same run, so it is always reported first.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

# category -> (rank, one-line meaning, where the fix usually lives)
CATEGORIES: Dict[str, Tuple[int, str, str]] = {
    "server_error":        (0, "the service raised an unhandled exception; every other signal in this run is suspect", "openfist_main.py + /api/errors/recent"),
    "other_lane":          (0, "the run went to Claude Code or the cloud, or was refused on its way there; it says nothing about local settings", "run_marker / claude_offer (10au D3R)"),
    "host_agent_error":    (1, "the host agent returned 5xx or died on the tool call", "host-control-agent"),
    "guard_blocked":       (2, "the typing or document guard refused the action (409)", "guard args: target_process / editor_new_document"),
    "tool_arg_shape":      (3, "the model called a real tool with the wrong argument names", "normalize_host_tool_args + tool docs in the prompt"),
    "timeout":             (4, "the run hit the agent timeout or the wall-clock budget", "step budget, tool timeouts, or a loop"),
    "too_slow":            (5, "every answer and every check was right; only the time allowed was passed", "the slow step: disk, a cold model, another job (never a setting)"),
    "planner_loop":        (5, "dead ends, repeated identical actions, or unmet expectations piling up", "planner prompt / expectations / dedup"),
    "perception_gap":      (6, "the agent acted but could not read the result back", "ui_automation: tree types, max_nodes, focus"),
    "verifier_miscall":    (7, "the verifier's verdict disagreed with the programmatic checks", "verify_agent_completion, evidence summary"),
    "skill_regression":    (8, "a learned skill replayed and produced a wrong end state", "learned_skills postconditions / demotion"),
    "no_action_taken":     (9, "the agent answered without using a tool the task needs", "task classification / fast paths"),
    "wrong_content":       (10, "everything ran; the produced text or file content is wrong", "prompt fidelity: verbatim text handling"),
    "unknown":             (99, "no rule matched — read the trace by hand", "-"),
}

_GUARD_RE = re.compile(r"\b409\b|not opened by OpenFist|dirty a document the user has open", re.I)
_ARG_RE = re.compile(r"\b(is required|missing (?:required )?(?:arg|argument|parameter)|unexpected keyword|unknown argument)\b", re.I)
# 10au D3R: a bench run that left the local road (the Claude Code lane's reply, or the unattended net's refusal) is
# never a finding a setting can answer -- the first night proposed turning fast paths off from exactly such a run.
_OTHER_LANE_RE = re.compile(r'"reason":\s*"(?:claude_code|cloud)"|refused: unattended work|Claude Code is working on this', re.I)
_SLOW_RE = re.compile(r"^wall [\d.]+s > expected max ")
_HOST_5XX_RE = re.compile(r"HTTP 5\d\d|Runner unavailable|Connection refused|host agent", re.I)


def _trace_actions(row: Dict[str, Any]) -> List[str]:
    return [str(t.get("action") or "") for t in (row.get("trace") or []) if isinstance(t, dict)]


def _trace_tools(row: Dict[str, Any]) -> List[str]:
    return [str(t.get("tool") or "") for t in (row.get("trace") or []) if isinstance(t, dict) and t.get("tool")]


def _trace_text(row: Dict[str, Any]) -> str:
    try:
        return json.dumps(row.get("trace") or [])
    except (TypeError, ValueError):
        return str(row.get("trace"))


def _failed_checks(row: Dict[str, Any]) -> List[str]:
    return [str(c.get("detail") or "") for c in (row.get("checks") or []) if isinstance(c, dict) and not c.get("ok")]


def classify(row: Dict[str, Any]) -> Dict[str, Any]:
    """One failed bench run -> {category, evidence}. Order matters: the first match wins."""
    failed = _failed_checks(row)
    actions = _trace_actions(row)
    tools = _trace_tools(row)
    blob = _trace_text(row)
    verifier = row.get("verifier") if isinstance(row.get("verifier"), dict) else {}

    if row.get("server_error"):
        return {"category": "server_error", "evidence": str(row["server_error"])[:400]}
    if _OTHER_LANE_RE.search(blob) or _OTHER_LANE_RE.search(str(row.get("final_response") or "")):
        return {"category": "other_lane", "evidence": _first_match(_OTHER_LANE_RE, blob + " " + str(row.get("final_response") or ""))}
    if _HOST_5XX_RE.search(blob):
        return {"category": "host_agent_error", "evidence": _first_match(_HOST_5XX_RE, blob)}
    if _GUARD_RE.search(blob):
        return {"category": "guard_blocked", "evidence": _first_match(_GUARD_RE, blob)}
    if _ARG_RE.search(blob):
        return {"category": "tool_arg_shape", "evidence": _first_match(_ARG_RE, blob)}
    if row.get("timed_out"):
        return {"category": "timeout", "evidence": f"timed out after {row.get('wall_s')}s at {row.get('steps')} steps"}

    # 12-25: a right answer on a busy disk (44 s of 40 allowed) was read as the verifier's mistake, and the night raised a
    # verifier setting for it.
    if failed and all(_SLOW_RE.match(f) for f in failed):
        return {"category": "too_slow", "evidence": "; ".join(failed[:2])}

    dead_ends = actions.count("dead_end_detected")
    unmet = actions.count("expectation_unmet")
    retries = actions.count("action_retry") + actions.count("blocked")
    if dead_ends or unmet >= 2 or retries >= 2:
        return {"category": "planner_loop",
                "evidence": f"dead_end×{dead_ends}, expectation_unmet×{unmet}, retried/blocked×{retries} over {row.get('steps')} steps"}

    if any("learned_skill" in a for a in actions):
        return {"category": "skill_regression", "evidence": "a learned skill replayed and the checks still failed: " + "; ".join(failed[:2])}

    # The agent claims success, the desktop disagrees. That is the expensive failure: it is the one
    # the user cannot detect without checking by hand.
    if verifier.get("accepted") and failed:
        return {"category": "verifier_miscall",
                "evidence": f"verifier accepted (source={verifier.get('source')}, votes={verifier.get('votes')}) but: " + "; ".join(failed[:2])}

    if not tools:
        return {"category": "no_action_taken", "evidence": "no tool call in the trace; " + "; ".join(failed[:2])}

    if any(("active window text contains" in f) or ("unreadable" in f) for f in failed) and tools:
        return {"category": "perception_gap", "evidence": "; ".join(failed[:2])}

    if failed:
        return {"category": "wrong_content", "evidence": "; ".join(failed[:2])}
    return {"category": "unknown", "evidence": f"status={row.get('status')} steps={row.get('steps')} tools={len(tools)}"}


def _first_match(pattern: "re.Pattern[str]", text: str, window: int = 180) -> str:
    m = pattern.search(text)
    if not m:
        return ""
    start = max(0, m.start() - window // 3)
    return text[start:start + window].replace("\\n", " ")


def triage(report: Dict[str, Any]) -> Dict[str, Any]:
    rows = report.get("results") or []
    by_task: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_task[str(row.get("task"))].append(row)

    findings: List[Dict[str, Any]] = []
    for task, runs in sorted(by_task.items()):
        failures = [r for r in runs if not r.get("passed")]
        if not failures:
            continue
        verdicts = [classify(r) for r in failures]
        top = Counter(v["category"] for v in verdicts).most_common(1)[0][0]
        rank, meaning, where = CATEGORIES.get(top, CATEGORIES["unknown"])
        findings.append({
            "task": task,
            "class": str(runs[0].get("class") or ""),
            "failed": len(failures),
            "runs": len(runs),
            # A task that fails every repeat is a defect; one that fails some is a race or a
            # sampling problem, and the two want completely different fixes.
            "determinism": "always" if len(failures) == len(runs) else "flaky",
            "category": top,
            "rank": rank,
            "meaning": meaning,
            "fix_lives_in": where,
            "evidence": [v["evidence"] for v in verdicts if v["evidence"]][:3],
            "median_wall_s": round(statistics.median([float(r.get("wall_s") or 0) for r in failures]), 1),
            "run_ids": [r.get("run_id") for r in failures if r.get("run_id")][:3],
        })

    findings.sort(key=lambda f: (f["rank"], -f["failed"], f["task"]))
    passed = sum(1 for r in rows if r.get("passed"))
    return {
        "label": report.get("label"),
        "timestamp": report.get("timestamp"),
        "total": len(rows),
        "passed": passed,
        "pass_rate": round(100.0 * passed / max(1, len(rows)), 1),
        "categories": dict(Counter(f["category"] for f in findings)),
        "findings": findings,
    }


def render(result: Dict[str, Any]) -> str:
    lines = [
        f"# Triage — {result.get('label')} ({str(result.get('timestamp'))[:19]})",
        "",
        f"**{result['passed']}/{result['total']} passed ({result['pass_rate']}%)** · "
        f"{len(result['findings'])} failing task(s)",
        "",
    ]
    if not result["findings"]:
        lines.append("Nothing to triage.")
        return "\n".join(lines)
    lines += ["| # | task | fails | kind | category | what it means |", "|---|---|---|---|---|---|"]
    for i, f in enumerate(result["findings"], 1):
        lines.append(f"| {i} | `{f['task']}` | {f['failed']}/{f['runs']} | {f['determinism']} | **{f['category']}** | {f['meaning']} |")
    lines += ["", "## Evidence", ""]
    for i, f in enumerate(result["findings"], 1):
        lines.append(f"**{i}. {f['task']}** — fix usually lives in: {f['fix_lives_in']}")
        for ev in f["evidence"]:
            lines.append(f"  - {ev}")
        if f["run_ids"]:
            lines.append(f"  - traces: {', '.join(str(r) for r in f['run_ids'])}")
        lines.append("")
    return "\n".join(lines)


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Classify OpenFist bench failures.")
    parser.add_argument("results", help="path to a scripts/bench/results/*.json file")
    parser.add_argument("--json", action="store_true", help="emit the machine-readable triage instead of markdown")
    parser.add_argument("--out", default=None, help="also write the output to this path")
    args = parser.parse_args(list(argv) if argv is not None else None)

    path = Path(args.results)
    if not path.is_file():
        print(f"no such results file: {path}", file=sys.stderr)
        return 2
    result = triage(json.loads(path.read_text(encoding="utf-8")))
    text = json.dumps(result, indent=2) if args.json else render(result)
    print(text)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
