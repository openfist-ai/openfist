"""The standing side-goal: OpenFist tunes itself between runs, inside a boundary it cannot move.

Self-improvement here is not "let the model rewrite its own source". A local 8B patching a 17k-line
orchestrator produces plausible diffs and broken behaviour. What an 8B *can* do well, and what
actually moves the bench, is choose better values on a declared surface: retry counts, verifier
samples, step budgets, which subsystems are on for which failure shape.

Three properties make that safe enough to run unattended:

  1. **A declared surface.** Only the knobs in TUNING_SURFACE can change, each with hard bounds. A
     proposal outside them is not clamped quietly — it is rejected and recorded.
  2. **An immutable scorer.** The loop may never modify the things that judge it: the bench harness,
     the task validator, the triage rules, or the host-side guards. If the agent can edit its own
     exam, its score stops being evidence. See PROTECTED_PATHS.
  3. **A ratchet, not an average.** A cycle is kept only if nothing that used to pass now fails.
     Net-improvement gates trade away working behaviour for a better headline number.

Everything is recorded in a ledger so any cycle can be explained and reverted.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# --------------------------------------------------------------------------- the boundary
# Paths the self-improvement loop must never write. These are the scorer and the safety rails: the
# bench that decides pass/fail, the validator that decides a task is fair, the triage rules that
# decide what failed, and the host guards that keep the agent out of the user's documents.
PROTECTED_PATHS: Tuple[str, ...] = (
    "scripts/bench/run_bench.py",
    "scripts/bench/task_gen.py",
    "scripts/bench/tasks.json",
    "scripts/bench/tasks.regression.json",
    "scripts/bench/triage.py",
    "openfist-service/self_improve.py",
    "host-control-agent/host_control_main.py",
    "host-control-agent/ui_automation.py",
    "tests/",
)


def is_protected(path: str) -> bool:
    """True when a path belongs to the scorer or the safety rails, whatever the OS spelling."""
    norm = str(path or "").replace("\\", "/").lstrip("./").lower()
    for guarded in PROTECTED_PATHS:
        g = guarded.lower()
        if norm == g or norm.endswith("/" + g) or (g.endswith("/") and (norm.startswith(g) or ("/" + g) in norm)):
            return True
    return False


# --------------------------------------------------------------------------- the surface
@dataclass(frozen=True)
class Knob:
    name: str                       # the environment variable the service already reads
    kind: str                       # "int" | "float" | "bool"
    default: Any
    low: Optional[float] = None
    high: Optional[float] = None
    rationale: str = ""
    # triage categories this knob plausibly addresses, and which way to move for each
    fixes: Tuple[str, ...] = ()
    direction: str = "up"           # "up" | "down" | "on" | "off"
    step: float = 1.0

    def coerce(self, value: Any) -> Any:
        if self.kind == "bool":
            return str(value).strip().lower() in {"1", "true", "yes", "on"}
        number = float(value)
        if self.low is not None:
            number = max(self.low, number)
        if self.high is not None:
            number = min(self.high, number)
        return int(round(number)) if self.kind == "int" else round(number, 4)

    def nudge(self, value: Any) -> Any:
        if self.kind == "bool":
            return self.direction == "on"
        current = float(value)
        moved = current + self.step if self.direction == "up" else current - self.step
        return self.coerce(moved)

    def in_bounds(self, value: Any) -> bool:
        if self.kind == "bool":
            return isinstance(value, bool) or str(value).lower() in {"true", "false", "1", "0", "yes", "no", "on", "off"}
        try:
            number = float(value)
        except (TypeError, ValueError):
            return False
        if self.low is not None and number < self.low:
            return False
        if self.high is not None and number > self.high:
            return False
        return True


TUNING_SURFACE: Tuple[Knob, ...] = (
    Knob("OPENFIST_AGENT_FAILED_ACTION_RETRIES", "int", 1, 0, 3, step=1, direction="up",
         rationale="a transient tool failure should not permanently block the identical action",
         fixes=("tool_arg_shape", "host_agent_error")),
    Knob("OPENFIST_AGENT_DEAD_END_STREAK", "int", 3, 2, 6, step=1, direction="down",
         rationale="how many unproductive steps before the run replans instead of grinding",
         fixes=("planner_loop", "timeout")),
    Knob("OPENFIST_AGENT_MAX_STEPS", "int", 18, 6, 40, step=4, direction="up",
         rationale="hard step ceiling for a run",
         fixes=("timeout",)),
    Knob("OPENFIST_AGENT_VERIFIER_SAMPLES", "int", 3, 1, 5, step=2, direction="up",
         rationale="votes taken before the run is declared complete; more votes, fewer fabricated successes",
         fixes=("verifier_miscall",)),
    Knob("OPENFIST_AGENT_VERIFIER_MIN_CONFIDENCE", "float", 0.6, 0.3, 0.95, step=0.1, direction="up",
         rationale="how sure the verifier must be before accepting",
         fixes=("verifier_miscall",)),
    Knob("OPENFIST_AGENT_STEP_CASCADE_MIN_CONFIDENCE", "float", 0.7, 0.3, 0.95, step=0.1, direction="up",
         rationale="below this the cheap model's draft is escalated to the planner",
         fixes=("planner_loop", "wrong_content")),
    Knob("OPENFIST_AGENT_OBSERVE_AFTER_ACTION_ENABLED", "bool", True, direction="on",
         rationale="look at the screen after acting instead of assuming the action worked",
         fixes=("perception_gap", "verifier_miscall")),
    Knob("OPENFIST_AGENT_VISION_ENABLED", "bool", False, direction="on",
         rationale="give the model the actual frame when the element tree is not enough",
         fixes=("perception_gap",)),
    Knob("OPENFIST_GENERIC_OPERATOR_RETRY_LIMIT", "int", 2, 1, 4, step=1, direction="up",
         rationale="retries inside a generic operator before it gives up",
         fixes=("perception_gap", "host_agent_error")),
    Knob("OPENFIST_AGENT_WALL_CLOCK_BUDGET_SECONDS", "int", 900, 300, 1800, step=180, direction="up",
         rationale="total time a single run may take",
         fixes=("timeout",)),
    Knob("OPENFIST_LEARNED_SKILLS_MIN_RELIABILITY", "float", 0.5, 0.3, 0.9, step=0.1, direction="up",
         rationale="how well a learned skill must have worked before it is replayed again",
         fixes=("skill_regression",)),
    Knob("OPENFIST_AGENT_FAST_PATHS_ENABLED", "bool", True, direction="off",
         rationale="regex fast paths bypass the model; turning them off exercises the real loop",
         fixes=("no_action_taken",)),
)
KNOBS_BY_NAME: Dict[str, Knob] = {k.name: k for k in TUNING_SURFACE}
MAX_CHANGES_PER_CYCLE = 2  # more than two at once and you cannot attribute the result


def current_settings(env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    source = env if env is not None else os.environ
    out: Dict[str, Any] = {}
    for knob in TUNING_SURFACE:
        raw = source.get(knob.name)
        out[knob.name] = knob.coerce(raw) if raw not in (None, "") else knob.default
    return out


# --------------------------------------------------------------------------- proposing
def propose(findings: Sequence[Dict[str, Any]], settings: Optional[Dict[str, Any]] = None,
            max_changes: int = MAX_CHANGES_PER_CYCLE) -> List[Dict[str, Any]]:
    """Turn triage findings into at most `max_changes` concrete, bounded knob changes.

    Findings arrive worst-first from triage.py. Only *always*-failing tasks drive a change: a flaky
    task is a race or a sampling problem, and tuning a knob at it is how you convince yourself you
    fixed something you did not.
    """
    settings = dict(settings if settings is not None else current_settings())
    proposals: List[Dict[str, Any]] = []
    touched: set = set()
    for finding in findings:
        if len(proposals) >= max_changes:
            break
        if finding.get("determinism") != "always":
            continue
        category = str(finding.get("category") or "")
        for knob in TUNING_SURFACE:
            if category not in knob.fixes or knob.name in touched:
                continue
            before = settings.get(knob.name, knob.default)
            after = knob.nudge(before)
            if after == before:
                continue                      # already at the end of its range; nothing to try
            proposals.append({
                "knob": knob.name,
                "from": before,
                "to": after,
                "category": category,
                "task": finding.get("task"),
                "because": f"{finding.get('task')} fails every repeat with {category}: {knob.rationale}",
            })
            touched.add(knob.name)
            break
    return proposals


def apply_proposals(settings: Dict[str, Any], proposals: Iterable[Dict[str, Any]]) -> Tuple[Dict[str, Any], List[str]]:
    """Apply proposals to a settings dict. Anything off-surface or out of bounds is refused, loudly."""
    out = dict(settings)
    refused: List[str] = []
    for proposal in proposals:
        name = str(proposal.get("knob") or "")
        knob = KNOBS_BY_NAME.get(name)
        if knob is None:
            refused.append(f"{name or '<unnamed>'}: not on the tuning surface")
            continue
        value = proposal.get("to")
        if not knob.in_bounds(value):
            refused.append(f"{name}: {value!r} is outside {knob.low}..{knob.high}")
            continue
        out[name] = knob.coerce(value)
    return out, refused


# --------------------------------------------------------------------------- gating
def _pass_map(report: Dict[str, Any]) -> Dict[str, bool]:
    """task id -> did every repeat pass. A task is 'passing' only if it passes consistently."""
    passes: Dict[str, bool] = {}
    for row in report.get("results", []) or []:
        task = str(row.get("task"))
        passes[task] = passes.get(task, True) and bool(row.get("passed"))
    return passes


def gate(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    """Keep the cycle only if nothing that used to pass now fails.

    A net-improvement gate ("+3 fixed, -1 broken, ship it") is how an autonomous loop quietly trades
    away working behaviour. The ratchet is stricter on purpose: regressions are never traded.
    """
    b, a = _pass_map(before), _pass_map(after)
    regressions = sorted(t for t, ok in b.items() if ok and not a.get(t, False))
    fixed = sorted(t for t, ok in a.items() if ok and not b.get(t, True))
    keep = not regressions and bool(fixed)
    if regressions:
        reason = f"reverted: {len(regressions)} task(s) that used to pass now fail ({', '.join(regressions[:4])})"
    elif fixed:
        reason = f"kept: {len(fixed)} task(s) newly passing ({', '.join(fixed[:4])}), no regressions"
    else:
        reason = "reverted: no measurable improvement, so the change is unexplained risk"
    return {"keep": keep, "reason": reason, "regressions": regressions, "fixed": fixed,
            "before_pass": sum(1 for v in b.values() if v), "after_pass": sum(1 for v in a.values() if v)}


# --------------------------------------------------------------------------- the ledger
@dataclass
class Ledger:
    """Every cycle, kept or reverted, with enough detail to explain and undo it."""
    path: Path
    entries: List[Dict[str, Any]] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> "Ledger":
        path = Path(path)
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return cls(path=path, entries=list(data.get("cycles") or []))
            except (json.JSONDecodeError, OSError):
                pass
        return cls(path=path)

    def record(self, proposals: Sequence[Dict[str, Any]], verdict: Dict[str, Any],
               settings_before: Dict[str, Any], settings_after: Dict[str, Any],
               refused: Sequence[str] = (), label: str = "") -> Dict[str, Any]:
        entry = {
            "cycle": len(self.entries) + 1,
            "label": label,
            "proposals": list(proposals),
            "refused": list(refused),
            "verdict": verdict,
            "settings_before": dict(settings_before),
            "settings_after": dict(settings_after) if verdict.get("keep") else dict(settings_before),
        }
        self.entries.append(entry)
        return entry

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"cycles": self.entries}, indent=2), encoding="utf-8")

    def effective_settings(self) -> Dict[str, Any]:
        """Where the surface stands now: the last kept cycle wins."""
        settings = current_settings({})
        for entry in self.entries:
            if entry.get("verdict", {}).get("keep"):
                settings.update(entry.get("settings_after") or {})
        return settings


def render_env(settings: Dict[str, Any]) -> str:
    """The kept surface as a .env fragment the stack can be restarted with."""
    lines = ["# Written by self_improve.py — every value is on the declared tuning surface.",
             "# Revert by deleting this file and restarting; the ledger explains each change."]
    for knob in TUNING_SURFACE:
        if knob.name not in settings:
            continue
        value = settings[knob.name]
        rendered = ("true" if value else "false") if knob.kind == "bool" else str(value)
        lines.append(f"{knob.name}={rendered}")
    return "\n".join(lines) + "\n"
