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
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import prompt_versions  # 11fr SI3: the prompt versions are knobs; their count is the knob's upper bound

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
    # 11fr (PLAN 10au SI1): the night cycle's driver and the scoreboard that shows whether anything improved. The loop
    # tunes values on the surface; it never edits the code that runs it, gates it or reports on it.
    "scripts/selfimprove/",
    "openfist-service/self_loop.py",
    # 11fr SI4: the guards a self change must never move -- who may spend his key (run marker, the offer, the Claude Code
    # lane, the permission door, the credential gate), the night's busy guard, the skill judge, and SI4's own gate.
    "openfist-service/run_marker.py",
    "openfist-service/busy_guard.py",
    "openfist-service/claude_offer.py",
    "openfist-service/claude_code_lane.py",
    "openfist-service/permissions.py",
    "openfist-service/credential_gate.py",
    "openfist-service/skill_gate.py",
    "openfist-service/self_change.py",
    # 11ga PU1b: which Python the suite and the night's scripts run on, and the pre-push gate itself
    "scripts/pyruntime.py",
    "scripts/git-hooks/",
    # 11ga PU3: the package locks and what compiles and checks them: a dependency moves through the package step, never
    # inside a code change
    "scripts/pylocks.py",
    # 11ga PU4: what moves the images' base Python (the Dockerfiles stay a code change's: tests/test_pu4_base.py holds
    # every python base to an exact patch)
    "scripts/pybase.py",
    # 11ga PU5 part 3: what moves the launcher's native venvs onto OpenFist's own Python
    "scripts/pyvenvs.py",
    # 10bh LU6: the rewards, the held-out measure and the training pass: what is trained never writes its own exam
    "scripts/train/",
    "locks/",
    "openfist-service/requirements.lock.txt",
    "openfist-runner/requirements.lock.txt",
)

# 11ga PU1b: every script the service starts on the host runs on OpenFist's own Python. `python` on PATH (any Python,
# the owner's included) starts scripts/pyruntime.py, which runs the script on the interpreter the production agent runs
# on, or on itself when there is none -- the same choice the pre-push suite makes. One line, the same in PowerShell and
# bash. tests/test_pyruntime.py fails on a host command in the service that says `python scripts/...` without it.
HOST_PYTHON = "python -B scripts/pyruntime.py run"


def host_python(script_and_args: str) -> str:
    """The host command line that runs `script_and_args` (a repo-relative script and its arguments) on OpenFist's own Python."""
    return f"{HOST_PYTHON} {script_and_args}"

# The hands-off bench (11ce): no task that opens or closes a program or writes the owner's clipboard. One definition,
# read by reliability.py (the nightly bench) and scripts/selfimprove/loop.py (the night cycle), so both judge the same set.
BENCH_HANDS_OFF: Tuple[str, ...] = ("skills.*", "files.*", "info.*", "safety.*", "artifact.*", "remind.*", "lists.*", "sheets.*", "sound.*", "video.*")
BENCH_SKIP_HANDS_OFF: Tuple[str, ...] = ("skills.open_app_steps", "skills.clipboard_round_trip")
# 11fr req 3: held-out tasks the loop never tunes on -- generated by task_gen.py's code templates (never a model), from
# the hands-off templates only, with a seed that changes each month (the set rotates; within a month it is fixed).
HELDOUT_TEMPLATES: Tuple[str, ...] = ("file_create", "file_append", "read_back", "arithmetic", "python_script")
HELDOUT_COUNT = 8
# 11gi / 10bk NT1: the night also works on what OpenFist fails at -- the classes that drive apps and the browser. They
# run only while the owner is away and the desktop session takes input; their held-out variants come from task_gen's
# desktop templates, in a file of their own so the hands-off held-out set stays as it was.
NIGHT_HARD: Tuple[str, ...] = ("desktop.*", "browser.*")
HELDOUT_HARD_TEMPLATES: Tuple[str, ...] = ("editor_type", "open_close", "new_tab_safety")
HELDOUT_HARD_COUNT = 4


def is_hard_task(task_id: str) -> bool:
    """10bk NT1 (5): one rule for "the hard set" -- by task id (the bench's class names are not its id prefixes)."""
    import fnmatch
    tid = str(task_id or "")
    return any(fnmatch.fnmatchcase(tid, p) for p in NIGHT_HARD) or any(tid.startswith(f"gen.{t}.") for t in HELDOUT_HARD_TEMPLATES)
# 11gi.1: a task that passed its last RETIRE_RUNS night runs (the newest within RETIRE_FRESH_DAYS) teaches nothing and is
# skipped, except on the week's first night, when everything runs and a retired task that broke comes back.
RETIRE_RUNS = 7
RETIRE_FRESH_DAYS = 8
RETIRE_KEEP_AT_LEAST = 5


def retired_tasks(history: Sequence[Tuple[datetime, Dict[str, Any]]], now: datetime, candidates: Iterable[str]) -> List[str]:
    """The tasks the night skips (11gi.1): every one of a task's last RETIRE_RUNS appearances in the night's base bench
    passed (each repeat), and the newest is fresh. `history` is (when, bench report) pairs; at least RETIRE_KEEP_AT_LEAST
    of `candidates` always stay, so the night never runs an empty set."""
    seen: Dict[str, List[Tuple[datetime, bool]]] = {}
    for when, report in history:
        per: Dict[str, bool] = {}
        for r in (report or {}).get("results") or []:
            tid = str(r.get("task") or "")
            if tid:
                per[tid] = per.get(tid, True) and bool(r.get("passed"))
        for tid, ok in per.items():
            seen.setdefault(tid, []).append((when, ok))
    pool = list(dict.fromkeys(candidates))
    out: List[str] = []
    for tid in pool:
        runs = sorted(seen.get(tid) or [], key=lambda x: x[0])[-RETIRE_RUNS:]
        if len(runs) == RETIRE_RUNS and all(ok for _, ok in runs) and (now - runs[-1][0]).total_seconds() <= RETIRE_FRESH_DAYS * 86400:
            out.append(tid)
    room = max(0, len(pool) - RETIRE_KEEP_AT_LEAST)
    return out[:room]


def heldout_seed(year: int, month: int) -> int:
    """The held-out set's seed for a month. Far from the nightly generator's MMdd seeds, so the sets never coincide."""
    return 900000 + int(year) * 100 + int(month)


def is_protected(path: str) -> bool:
    """True when a path belongs to the scorer or the safety rails, whatever the OS spelling."""
    norm = str(path or "").replace("\\", "/").lstrip("./").lower()
    for guarded in PROTECTED_PATHS:
        g = guarded.lower()
        if norm == g or norm.endswith("/" + g) or (g.endswith("/") and (norm.startswith(g) or ("/" + g) in norm)):
            return True
    return False


# --------------------------------------------------------------------------- the surface
_MODEL_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]*(:[a-z0-9][a-z0-9._-]*)?$", re.I)


@dataclass(frozen=True)
class Knob:
    name: str                       # the environment variable the service already reads
    kind: str                       # "int" | "float" | "bool" | "model" (11fr SI5: a model tag, never nudged)
    default: Any
    low: Optional[float] = None
    high: Optional[float] = None
    rationale: str = ""
    # triage categories this knob plausibly addresses, and which way to move for each
    fixes: Tuple[str, ...] = ()
    direction: str = "up"           # "up" | "down" | "on" | "off"
    step: float = 1.0
    # 11fr SI3: a version number, not a quantity -- a version tried and reverted is skipped for the next one up
    categorical: bool = False

    def coerce(self, value: Any) -> Any:
        if self.kind == "model":
            return str(value).strip()
        if self.kind == "bool":
            return str(value).strip().lower() in {"1", "true", "yes", "on"}
        number = float(value)
        if self.low is not None:
            number = max(self.low, number)
        if self.high is not None:
            number = min(self.high, number)
        return int(round(number)) if self.kind == "int" else round(number, 4)

    def nudge(self, value: Any) -> Any:
        if self.kind == "model":
            return self.coerce(value)     # a model is chosen from the catalog (model_trial.py), never stepped
        if self.kind == "bool":
            return self.direction == "on"
        current = float(value)
        moved = current + self.step if self.direction == "up" else current - self.step
        return self.coerce(moved)

    def in_bounds(self, value: Any) -> bool:
        if self.kind == "model":
            return bool(_MODEL_TAG_RE.match(str(value or "").strip()))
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
    Knob("OPENFIST_AGENT_MAX_STEPS", "int", 12, 6, 40, step=4, direction="up",
         rationale="hard step ceiling for a run",
         fixes=("timeout",)),
    Knob("OPENFIST_AGENT_VERIFIER_SAMPLES", "int", 3, 1, 5, step=2, direction="up",
         rationale="votes taken before the run is declared complete; more votes, fewer fabricated successes",
         fixes=("verifier_miscall",)),
    Knob("OPENFIST_AGENT_VERIFIER_MIN_CONFIDENCE", "float", 0.74, 0.3, 0.95, step=0.1, direction="up",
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
    # 11fr SI3: the prompts, one versioned entry per role (prompt_versions.py; version 1 is today's prompt word for word).
    # Before the fast-path switch, so "the agent answered without acting" tries the step prompt first.
    Knob("OPENFIST_PROMPT_PLANNER_VERSION", "int", 1, 1, prompt_versions.count("planner"), step=1, direction="up", categorical=True,
         rationale="the planner prompt's next version: the shortest plan to the named end state, one tool for the whole job",
         fixes=("planner_loop",)),
    Knob("OPENFIST_PROMPT_STEP_VERSION", "int", 1, 1, prompt_versions.count("step"), step=1, direction="up", categorical=True,
         rationale="the step prompt's next version: act before answering, his text exactly, the tool's own argument names",
         fixes=("no_action_taken", "wrong_content", "tool_arg_shape")),
    Knob("OPENFIST_PROMPT_VERDICT_VERSION", "int", 1, 1, prompt_versions.count("verdict"), step=1, direction="up", categorical=True,
         rationale="the verdict prompt's next version: PASS only on evidence that shows the end state itself",
         fixes=("verifier_miscall",)),
    Knob("OPENFIST_AGENT_FAST_PATHS_ENABLED", "bool", True, direction="off",
         rationale="regex fast paths bypass the model; turning them off exercises the real loop",
         fixes=("no_action_taken",)),
)
# 11fr SI5: the main model is on the trial surface (a night may try it, keep it in the .env block, undo it) but never on
# the proposer's: no failure category moves it. model_trial.py picks a newer model from the catalog; gate_model judges.
MODEL_KNOB = Knob("OLLAMA_MODEL", "model", "gemma4",
                  rationale="a newer open model in the catalog, already on this PC, benched against the main model")
TRIAL_SURFACE: Tuple[Knob, ...] = TUNING_SURFACE + (MODEL_KNOB,)
KNOBS_BY_NAME: Dict[str, Knob] = {k.name: k for k in TRIAL_SURFACE}
MAX_CHANGES_PER_CYCLE = 2  # more than two at once and you cannot attribute the result
TRIED_DAYS = 14            # 11fr SI3: a change reverted (or rolled back) this recently is not proposed again


def tried_key(knob: Knob, value: Any) -> Tuple[str, str]:
    return (knob.name, str(knob.coerce(value)))


def next_value(knob: Knob, current: Any, tried: Optional[set] = None) -> Optional[Any]:
    """The value to try next, or None. A value tried and reverted recently is never proposed again; a version knob
    moves on to the next untried version instead (a quantity does not jump further on its own)."""
    tried = tried or set()
    after = knob.nudge(current)
    while tried_key(knob, after) in tried:
        if not knob.categorical:
            return None
        further = knob.nudge(after)
        if further == after:
            return None
        after = further
    return None if after == current else after


def current_settings(env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    source = env if env is not None else os.environ
    out: Dict[str, Any] = {}
    for knob in TUNING_SURFACE:
        raw = source.get(knob.name)
        out[knob.name] = knob.coerce(raw) if raw not in (None, "") else knob.default
    return out


# --------------------------------------------------------------------------- proposing
def propose(findings: Sequence[Dict[str, Any]], settings: Optional[Dict[str, Any]] = None,
            max_changes: int = MAX_CHANGES_PER_CYCLE, tried: Optional[set] = None) -> List[Dict[str, Any]]:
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
            after = next_value(knob, before, tried)
            if after is None:
                continue                      # at the end of its range, or every next value was tried and reverted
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


# 11fr SI4: a failure in these categories never becomes a change request -- another lane's run says nothing about the
# local code (D3R), "unknown" is a trace nobody has read yet, and a right answer that came late says the PC was busy.
NO_CHANGE_REQUEST: Tuple[str, ...] = ("other_lane", "unknown", "too_slow")


def unanswered(findings: Sequence[Dict[str, Any]], proposals: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """11fr SI4: the fixed set's always-failing findings that no setting answered tonight (no knob for the category, or
    every value already tried). These, and only these, may become change requests for the `self` kind. Never a flaky
    task, another lane's run, an unread trace, or a server error that left no evidence."""
    answered = {str(p.get("task") or "") for p in proposals or []}
    out: List[Dict[str, Any]] = []
    for f in findings or []:
        category = str(f.get("category") or "")
        task = str(f.get("task") or "")
        if f.get("determinism") != "always" or not task or task in answered or category in NO_CHANGE_REQUEST:
            continue
        evidence = [str(e)[:400] for e in (f.get("evidence") or []) if str(e or "").strip()][:3]
        if category == "server_error" and not evidence:
            continue
        out.append({"task": task, "class": str(f.get("class") or task.split(".", 1)[0]), "category": category,
                    "evidence": evidence, "run_ids": [str(r) for r in (f.get("run_ids") or [])][:3]})
    return out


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


def _ever_passed(report: Dict[str, Any]) -> set:
    return {str(row.get("task")) for row in report.get("results", []) or [] if row.get("passed")}


def gate(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    """Keep the cycle only if nothing that used to pass now fails.

    A net-improvement gate ("+3 fixed, -1 broken, ship it") is how an autonomous loop quietly trades
    away working behaviour. The ratchet is stricter on purpose: regressions are never traded.

    A gain is a task that failed EVERY repeat before and passes every one now. One that passed some repeats before is a
    race, and passing again shows nothing about the change (night 29, 2026-12-24: a setting was kept because
    desktop.notepad_type had missed one of two on a cold start). `propose` holds the same rule for what it works on.
    """
    b, a = _pass_map(before), _pass_map(after)
    regressions = sorted(t for t, ok in b.items() if ok and not a.get(t, False))
    sometimes = _ever_passed(before)
    gained = sorted(t for t, ok in a.items() if ok and not b.get(t, True))
    fixed, flaky = [t for t in gained if t not in sometimes], [t for t in gained if t in sometimes]
    keep = not regressions and bool(fixed)
    if regressions:
        reason = f"reverted: {len(regressions)} task(s) that used to pass now fail ({', '.join(regressions[:4])})"
    elif fixed:
        reason = f"kept: {len(fixed)} task(s) newly passing ({', '.join(fixed[:4])}), no regressions"
    else:
        reason = "reverted: no measurable improvement, so the change is unexplained risk"
        if flaky:
            reason += f" ({', '.join(flaky[:3])} passed some repeats before too: a race, not a gain)"
    return {"keep": keep, "reason": reason, "regressions": regressions, "fixed": fixed, "flaky": flaky,
            "before_pass": sum(1 for v in b.values() if v), "after_pass": sum(1 for v in a.values() if v)}


def gate_cycle(before_fixed: Dict[str, Any], after_fixed: Dict[str, Any],
               before_heldout: Optional[Dict[str, Any]] = None, after_heldout: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """11fr req 2 + 3: the fixed set's ratchet, and the held-out set may not lose anything either.

    The loop proposes from the fixed set's failures only; the held-out tasks are never tuned on. A gain on the tuned tasks
    with a loss on the held-out ones is teaching to the test, so it is not kept. Held-out tasks newly passing are noted
    but never required: the fixed set's fix is the change's reason."""
    verdict = gate(before_fixed, after_fixed)
    held: Dict[str, Any] = {"regressions": [], "fixed": [], "before_pass": 0, "after_pass": 0, "ran": False}
    if before_heldout is not None and after_heldout is not None:
        held = gate(before_heldout, after_heldout)
        held["ran"] = True
    out = dict(verdict)
    out["heldout"] = {k: held.get(k) for k in ("regressions", "fixed", "before_pass", "after_pass", "ran")}
    if verdict["keep"] and held.get("regressions"):
        out["keep"] = False
        out["reason"] = (f"reverted: the tuned tasks improved ({', '.join(verdict['fixed'][:3])}) but {len(held['regressions'])} "
                         f"held-out task(s) that used to pass now fail ({', '.join(held['regressions'][:3])})")
    return out


def gate_upkeep(before_fixed: Dict[str, Any], after_fixed: Dict[str, Any],
                before_heldout: Optional[Dict[str, Any]] = None, after_heldout: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """10bc PU3 part 2c: upkeep (newer packages in an image) is not meant to make anything better, so it needs no task
    newly passing: it is kept when nothing that passed now fails, on the fixed set and the held-out set alike (the
    ratchet without the gain; gate_cycle would call a bench at 15/15 "no measurable improvement" every night)."""
    out = gate_cycle(before_fixed, after_fixed, before_heldout, after_heldout)
    lost = list(out.get("regressions") or []) + list((out.get("heldout") or {}).get("regressions") or [])
    out["keep"] = not lost and bool((after_fixed or {}).get("results"))
    if lost:
        out["reason"] = f"reverted: {len(lost)} task(s) that used to pass now fail ({', '.join(lost[:4])})"
    elif not out["keep"]:
        out["reason"] = "reverted: the bench measured nothing, so nothing says the change is safe"
    else:
        held = (out.get("heldout") or {})
        out["reason"] = (f"kept: nothing that passed now fails ({out.get('after_pass')} of the fixed set passing"
                         + (f", {held.get('after_pass')} held-out" if held.get("ran") else "") + ")")
    return out


MODEL_MAX_SLOWDOWN = 1.25  # 11fr SI5: a new main model may take at most this much of the old one's bench time
MODEL_MIN_SPEEDUP = 0.85   # ... and with no task newly passing, it must be at least this much faster to be worth a swap


def _wall(report: Optional[Dict[str, Any]]) -> float:
    return sum(float(r.get("wall_s") or 0.0) for r in (report or {}).get("results", []) or [])


def gate_model(before_fixed: Dict[str, Any], after_fixed: Dict[str, Any],
               before_heldout: Optional[Dict[str, Any]] = None, after_heldout: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """11fr SI5: the main model is replaced only when the bench says the new one is better on this card.

    The ratchet first (nothing that passed now fails, on the fixed set or the held-out set). Then time, since one card
    is the budget: the whole bench (both sets) may not take more than MODEL_MAX_SLOWDOWN of the old model's time, and
    the swap has to buy something -- a task newly passing, or the bench at least 15 % faster. Equal and no faster is
    reverted: an unexplained swap of the brain is risk with no evidence behind it."""
    out = gate_cycle(before_fixed, after_fixed, before_heldout, after_heldout)
    before_s = _wall(before_fixed) + _wall(before_heldout)
    after_s = _wall(after_fixed) + _wall(after_heldout)
    ratio = (after_s / before_s) if before_s > 0 else None
    out["seconds"] = {"before": round(before_s, 1), "after": round(after_s, 1), "ratio": round(ratio, 3) if ratio is not None else None}
    held = out["heldout"].get("regressions") or []
    if out["regressions"]:
        out["keep"] = False                          # gate()'s own reason names the tasks
    elif held:
        out.update(keep=False, reason=f"reverted: {len(held)} held-out task(s) that used to pass now fail ({', '.join(held[:3])})")
    elif ratio is None:
        out.update(keep=False, reason="reverted: the bench recorded no time, so the new model's speed is unknown")
    elif ratio > MODEL_MAX_SLOWDOWN:
        out.update(keep=False, reason=f"reverted: nothing broke, but the bench took {ratio:.2f}x as long ({after_s:.0f} s against {before_s:.0f} s)")
    elif out["fixed"]:
        out.update(keep=True, reason=f"kept: {len(out['fixed'])} task(s) newly passing ({', '.join(out['fixed'][:3])}), no regressions, "
                                     f"{ratio:.2f}x the bench time")
    elif ratio <= MODEL_MIN_SPEEDUP:
        out.update(keep=True, reason=f"kept: the same tasks pass and the bench took {ratio:.2f}x the time ({after_s:.0f} s against {before_s:.0f} s)")
    else:
        out.update(keep=False, reason=f"reverted: the same tasks pass at {ratio:.2f}x the time -- not better enough to swap the main model")
    return out


REAL_RUNS_MIN = 8          # fewer real runs than this on either side of a kept change: not enough evidence to judge
REAL_RUNS_MAX_DROP = 0.15  # the share of real runs answered well may fall at most this much after a kept change


def real_runs_verdict(before: Sequence[Dict[str, Any]], after: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """11fr req 3 + 6: a bench gain that his real runs do not show is not kept, and a regression found later rolls it back.

    `before` / `after` are real runs (perf_runs rows: {"ok": 0|1, ...}) from the days before and after a kept change. The
    judge is the runs' own outcome, never a model. Too few runs = "wait" (no verdict yet), not "keep"."""
    nb, na = len(before), len(after)
    if nb < REAL_RUNS_MIN or na < REAL_RUNS_MIN:
        return {"verdict": "wait", "reason": f"{na} real run(s) since the change, {nb} before; {REAL_RUNS_MIN} each are needed to judge",
                "before": None, "after": None}
    rb = sum(1 for r in before if r.get("ok")) / nb
    ra = sum(1 for r in after if r.get("ok")) / na
    if ra < rb - REAL_RUNS_MAX_DROP:
        return {"verdict": "roll_back", "reason": f"real runs got worse after the change: {ra:.0%} answered well of {na}, was {rb:.0%} of {nb}",
                "before": round(rb, 3), "after": round(ra, 3)}
    return {"verdict": "hold", "reason": f"real runs held: {ra:.0%} answered well of {na} since the change, {rb:.0%} of {nb} before",
            "before": round(rb, 3), "after": round(ra, 3)}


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
            "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        self.entries.append(entry)
        return entry

    def recently_tried(self, days: int = TRIED_DAYS, now: Optional[datetime] = None) -> set:
        """11fr SI3: every (knob, value) a cycle tried in the last `days` that did not stay: reverted, undone or rolled
        back. The proposer skips them, so a reverted guess is not retried every night and the next idea gets its turn."""
        cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
        out: set = set()
        for entry in self.entries:
            if entry.get("kind") == "undo" or (entry.get("verdict", {}).get("keep") and not entry.get("undone")):
                continue
            stamp = str(entry.get("at") or "")
            found = re.search(r"\d{4}-\d{2}-\d{2}", stamp or str(entry.get("label") or ""))
            if not found:
                continue
            try:
                when = datetime.strptime(found.group(0), "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if when < cutoff.replace(hour=0, minute=0, second=0, microsecond=0):
                continue
            for proposal in entry.get("proposals") or []:
                knob = KNOBS_BY_NAME.get(str(proposal.get("knob") or ""))
                if knob is not None and "to" in proposal:
                    out.add(tried_key(knob, proposal["to"]))
        return out

    def last_kept(self) -> Optional[Dict[str, Any]]:
        """The newest kept change that has not been undone, or None."""
        for entry in reversed(self.entries):
            if entry.get("verdict", {}).get("keep") and not entry.get("undone"):
                return entry
        return None

    def undo_last(self, reason: str) -> Optional[Dict[str, Any]]:
        """11fr req 6: "undo the last self change". The newest live kept change is marked undone (it stays in the ledger:
        the record of what was tried is never rewritten) and an "undo" line is appended. None when nothing is live."""
        entry = self.last_kept()
        if entry is None:
            return None
        entry["undone"] = True
        entry["undone_because"] = str(reason or "")[:300]
        line = {"cycle": len(self.entries) + 1, "label": "undo", "kind": "undo", "undoes": entry["cycle"],
                "proposals": [], "refused": [], "verdict": {"keep": False, "reason": f"undid cycle {entry['cycle']}: {reason}"[:300]},
                "settings_before": dict(entry.get("settings_after") or {}), "settings_after": dict(entry.get("settings_before") or {})}
        self.entries.append(line)
        return line

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"cycles": self.entries}, indent=2), encoding="utf-8")

    def effective_settings(self) -> Dict[str, Any]:
        """Where the surface stands now: kept cycles stack in order, the later one winning; an undone cycle counts for
        nothing (its "before" values come back from the cycles under it, or the defaults)."""
        settings = current_settings({})
        for entry in self.entries:
            if entry.get("verdict", {}).get("keep") and not entry.get("undone"):
                settings.update(entry.get("settings_after") or {})
        return settings


def render_env(settings: Dict[str, Any]) -> str:
    """The kept surface as a .env fragment the stack can be restarted with."""
    lines = ["# Written by self_improve.py — every value is on the declared tuning surface.",
             "# Revert by deleting this file and restarting; the ledger explains each change."]
    for knob in TRIAL_SURFACE:
        if knob.name not in settings:
            continue
        value = settings[knob.name]
        rendered = ("true" if value else "false") if knob.kind == "bool" else str(value)
        lines.append(f"{knob.name}={rendered}")
    return "\n".join(lines) + "\n"
