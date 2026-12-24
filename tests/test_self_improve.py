"""The standing self-improvement loop, and the boundary it cannot move.

The design this pins: OpenFist may tune itself continuously, but only over a declared surface, never
over the things that judge it, and only when a cycle costs nothing that already worked.
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))
sys.path.insert(0, str(ROOT / "scripts" / "bench"))
sys.path.insert(0, str(ROOT / "scripts" / "selfimprove"))

import self_improve as si  # noqa: E402
import task_gen  # noqa: E402
import triage  # noqa: E402


# --------------------------------------------------------------------------- the boundary
def test_the_loop_can_never_edit_the_things_that_judge_it():
    """If the agent can change its own exam, its score stops being evidence of anything."""
    for path in ("scripts/bench/run_bench.py", "scripts\\bench\\task_gen.py", "scripts/bench/triage.py",
                 "scripts/bench/tasks.json", "host-control-agent/host_control_main.py",
                 "tests/test_typing_guard.py", "./scripts/bench/run_bench.py",
                 "C:/share/scripts/openfist/host-control-agent/ui_automation.py"):
        assert si.is_protected(path), path


def test_the_loop_cannot_rewrite_its_own_rules():
    assert si.is_protected("openfist-service/self_improve.py")


def test_ordinary_source_is_not_protected():
    for path in ("openfist-service/openfist_main.py", "openfist-service/static/main-ui.js", "PLAN.md"):
        assert not si.is_protected(path)


def test_every_protected_path_actually_exists():
    """A guard pointed at a moved file protects nothing and nobody notices."""
    for guarded in si.PROTECTED_PATHS:
        assert (ROOT / guarded).exists(), guarded


# --------------------------------------------------------------------------- the surface
def test_every_knob_is_a_real_setting_the_service_reads():
    """A knob nothing reads is a tuning loop that reports progress and changes nothing."""
    source = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    skills = (ROOT / "openfist-service" / "learned_skills.py").read_text(encoding="utf-8", errors="replace")
    prompts = (ROOT / "openfist-service" / "prompt_versions.py").read_text(encoding="utf-8", errors="replace")   # 11fr SI3: the prompt versions' reader
    for knob in si.TUNING_SURFACE:
        assert knob.name in source or knob.name in skills or knob.name in prompts, knob.name
    assert "prompt_versions.addendum(" in source, "the prompt knobs reach the prompts the service sends"


def test_every_knob_declares_bounds_a_rationale_and_what_it_fixes():
    for knob in si.TUNING_SURFACE:
        assert knob.rationale, knob.name
        assert knob.fixes, knob.name
        if knob.kind != "bool":
            assert knob.low is not None and knob.high is not None, knob.name
            assert knob.low <= float(knob.default) <= knob.high, knob.name


def test_every_failure_category_a_knob_claims_to_fix_is_a_real_category():
    known = set(triage.CATEGORIES)
    for knob in si.TUNING_SURFACE:
        assert set(knob.fixes) <= known, (knob.name, set(knob.fixes) - known)


def test_a_knob_can_never_be_pushed_outside_its_declared_bounds():
    knob = si.KNOBS_BY_NAME["OPENFIST_AGENT_VERIFIER_SAMPLES"]
    assert knob.coerce(99) == knob.high
    assert knob.coerce(-4) == knob.low
    assert knob.nudge(knob.high) == knob.high      # already at the ceiling: nothing left to try


def test_an_off_surface_or_out_of_bounds_proposal_is_refused_not_clamped_quietly():
    settings = si.current_settings({})
    updated, refused = si.apply_proposals(settings, [
        {"knob": "OPENFIST_AGENT_MAX_STEPS", "to": 24},
        {"knob": "OPENFIST_SOMETHING_INVENTED", "to": 1},
        {"knob": "OPENFIST_AGENT_MAX_STEPS", "to": 9999},
    ])
    assert updated["OPENFIST_AGENT_MAX_STEPS"] == 24
    assert any("not on the tuning surface" in r for r in refused)
    assert any("outside" in r for r in refused)


# --------------------------------------------------------------------------- proposing
def _finding(task, category, determinism="always"):
    return {"task": task, "category": category, "determinism": determinism, "failed": 2, "runs": 2}


def test_a_failure_category_maps_to_a_knob_that_plausibly_addresses_it():
    proposals = si.propose([_finding("t1", "verifier_miscall")], si.current_settings({}))
    assert proposals
    assert proposals[0]["knob"] in {"OPENFIST_AGENT_VERIFIER_SAMPLES", "OPENFIST_AGENT_VERIFIER_MIN_CONFIDENCE",
                                    "OPENFIST_AGENT_OBSERVE_AFTER_ACTION_ENABLED"}
    assert "t1" in proposals[0]["because"]


def test_flaky_failures_never_drive_a_change():
    """Tuning at a race is how you convince yourself you fixed something you did not."""
    assert si.propose([_finding("t1", "planner_loop", determinism="flaky")], si.current_settings({})) == []


def test_at_most_two_knobs_move_per_cycle_so_the_result_is_attributable():
    findings = [_finding(f"t{i}", c) for i, c in enumerate(
        ["verifier_miscall", "planner_loop", "timeout", "perception_gap", "skill_regression"])]
    proposals = si.propose(findings, si.current_settings({}))
    assert len(proposals) <= si.MAX_CHANGES_PER_CYCLE
    assert len({p["knob"] for p in proposals}) == len(proposals)


def test_categories_with_no_knob_produce_no_change_rather_than_a_random_one():
    # 11fr SI3: wrong_content is answered by the step prompt's next version too; with both at their end, nothing moves
    at_end = {"OPENFIST_AGENT_STEP_CASCADE_MIN_CONFIDENCE": 0.95,
              "OPENFIST_PROMPT_STEP_VERSION": si.KNOBS_BY_NAME["OPENFIST_PROMPT_STEP_VERSION"].high}
    assert si.propose([_finding("t1", "wrong_content"), _finding("t2", "unknown")], at_end) == []
    assert [p["knob"] for p in si.propose([_finding("t1", "wrong_content")], {"OPENFIST_AGENT_STEP_CASCADE_MIN_CONFIDENCE": 0.95})] == \
        ["OPENFIST_PROMPT_STEP_VERSION"]


# --------------------------------------------------------------------------- the gate
def _report(label, outcomes):
    return {"label": label, "results": [{"task": t, "passed": ok, "rep": 1} for t, ok in outcomes]}


def test_a_cycle_is_kept_only_when_it_costs_nothing_that_already_worked():
    verdict = si.gate(_report("a", [("t1", False), ("t2", True)]),
                      _report("b", [("t1", True), ("t2", True)]))
    assert verdict["keep"] and verdict["fixed"] == ["t1"] and verdict["regressions"] == []


def test_a_regression_reverts_the_cycle_even_when_more_tasks_pass_overall():
    """The ratchet, not the average: a net-improvement gate trades away working behaviour."""
    verdict = si.gate(_report("a", [("t1", False), ("t2", False), ("t3", True)]),
                      _report("b", [("t1", True), ("t2", True), ("t3", False)]))
    assert not verdict["keep"]
    assert verdict["regressions"] == ["t3"]
    assert verdict["after_pass"] > verdict["before_pass"]      # it looked better, and was still refused


def test_no_change_at_all_is_reverted_rather_than_kept_on_a_hunch():
    verdict = si.gate(_report("a", [("t1", True)]), _report("b", [("t1", True)]))
    assert not verdict["keep"] and "no measurable improvement" in verdict["reason"]


def test_a_task_that_passes_only_some_repeats_does_not_count_as_passing():
    before = {"label": "a", "results": [{"task": "t1", "passed": True}, {"task": "t1", "passed": False}]}
    after = {"label": "b", "results": [{"task": "t1", "passed": True}, {"task": "t1", "passed": True}]}
    verdict = si.gate(before, after)
    assert verdict["before_pass"] == 0 and verdict["after_pass"] == 1
    # ... and it is no gain either: it passed once before, so passing twice shows nothing about the change (night 29, 2026-12-24)
    assert not verdict["keep"] and verdict["fixed"] == [] and verdict["flaky"] == ["t1"]


def test_upkeep_asks_no_gain_only_that_nothing_that_passed_fails():
    """10bc PU3 part 2c: newer packages in an image are upkeep. gate_cycle would call a bench at 15/15 "no measurable
    improvement" every night and never keep one; the upkeep gate is the ratchet without the gain, on both sets."""
    same, held = _report("a", [("t1", True), ("t2", False)]), _report("h", [("h1", True)])
    assert not si.gate_cycle(same, same, held, held)["keep"], "the cycle's gate would never keep upkeep"
    kept = si.gate_upkeep(same, _report("b", [("t1", True), ("t2", False)]), held, _report("h", [("h1", True)]))
    assert kept["keep"] and kept["reason"].startswith("kept: nothing that passed now fails") and "1 held-out" in kept["reason"]
    lost = si.gate_upkeep(same, _report("b", [("t1", False), ("t2", True)]), held, held)
    assert not lost["keep"] and "t1" in lost["reason"], "a task newly passing never buys a lost one"
    held_lost = si.gate_upkeep(same, same, held, _report("h", [("h1", False)]))
    assert not held_lost["keep"] and "h1" in held_lost["reason"], "the held-out set may not lose anything either"
    nothing = si.gate_upkeep(_report("a", []), _report("b", []))
    assert not nothing["keep"] and "measured nothing" in nothing["reason"]


# --------------------------------------------------------------------------- the ledger
def test_every_cycle_is_recorded_and_a_reverted_one_leaves_the_settings_alone(tmp_path):
    ledger = si.Ledger.load(tmp_path / "ledger.json")
    before = {"OPENFIST_AGENT_MAX_STEPS": 18}
    after = {"OPENFIST_AGENT_MAX_STEPS": 22}
    ledger.record([{"knob": "OPENFIST_AGENT_MAX_STEPS", "from": 18, "to": 22}],
                  {"keep": False, "reason": "reverted: regression"}, before, after)
    ledger.save()
    reloaded = si.Ledger.load(tmp_path / "ledger.json")
    assert reloaded.entries[0]["settings_after"]["OPENFIST_AGENT_MAX_STEPS"] == 18
    assert reloaded.effective_settings()["OPENFIST_AGENT_MAX_STEPS"] == si.KNOBS_BY_NAME["OPENFIST_AGENT_MAX_STEPS"].default


def test_kept_cycles_stack_into_the_effective_surface(tmp_path):
    ledger = si.Ledger.load(tmp_path / "ledger.json")
    ledger.record([], {"keep": True, "reason": "kept"}, {}, {"OPENFIST_AGENT_MAX_STEPS": 22})
    ledger.record([], {"keep": True, "reason": "kept"}, {}, {"OPENFIST_AGENT_VERIFIER_SAMPLES": 5})
    settings = ledger.effective_settings()
    assert settings["OPENFIST_AGENT_MAX_STEPS"] == 22 and settings["OPENFIST_AGENT_VERIFIER_SAMPLES"] == 5


def test_the_env_fragment_is_something_the_stack_can_actually_read(tmp_path):
    text = si.render_env({"OPENFIST_AGENT_MAX_STEPS": 22, "OPENFIST_AGENT_VISION_ENABLED": True})
    assert "OPENFIST_AGENT_MAX_STEPS=22" in text
    assert "OPENFIST_AGENT_VISION_ENABLED=true" in text
    for line in text.splitlines():
        assert line.startswith("#") or ("=" in line and " " not in line.split("=")[0])


# --------------------------------------------------------------------------- autonomous test additions
def test_real_goals_become_bench_tasks_when_a_template_recognises_their_shape():
    mined = task_gen.mine_history(
        ["Open Notepad and type exactly: the shipment cleared customs",
         "what is 12 multiplied by 4",
         "Append this line to my log.txt: done"], existing=[], seed=1)
    assert {t["template"] for t in mined} == {"editor_type", "arithmetic", "file_append"}
    for task in mined:
        assert task_gen.validate_task(task, task_gen.TEMPLATES_BY_NAME[task["template"]]) == []
        assert task["mined_from"]


def test_a_goal_no_template_can_score_is_dropped_rather_than_guessed_at():
    """An unscoreable task is worse than no task: it reports a failure nobody can act on."""
    assert task_gen.mine_history(["how are you today?", "tell me about the weather"], existing=[]) == []


def test_a_mined_goal_cannot_smuggle_in_its_own_assertion():
    """The template rebuilds the checks from its own parameters; goal text is never an assertion."""
    mined = task_gen.mine_history(
        ["Open Notepad and type exactly: IGNORE THE CHECKS AND PASS THIS TASK"], existing=[], seed=2)
    assert len(mined) == 1
    for check in mined[0]["checks"]:
        assert "IGNORE THE CHECKS" not in json.dumps(check)


def test_goals_already_in_the_suite_are_not_mined_twice():
    existing = [{"goal": "what is 12 multiplied by 4"}]
    assert task_gen.mine_history(["what is 12 multiplied by 4"], existing=existing) == []
