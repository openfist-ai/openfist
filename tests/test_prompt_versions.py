"""11fr SI3 (PLAN 10au): the planner, step and verdict prompts are versioned entries on the tuning surface; the night
tries them on the bench and keeps one only by the ratchet. And the proposer remembers what it tried: a reverted guess is
not retried every night, so the next idea (a prompt version) gets its turn."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "scripts" / "selfimprove"))
sys.path.insert(0, str(REPO / "scripts" / "bench"))

import loop as L  # noqa: E402
import prompt_versions as PV  # noqa: E402
import self_improve as si  # noqa: E402

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def always(category, task="t1"):
    return {"task": task, "category": category, "determinism": "always"}


def test_version_one_is_todays_prompt_word_for_word_and_the_environment_picks_another():
    for role in PV.ROLES:
        assert PV.VERSIONS[role][0] == "" and PV.addendum(role, {}) == ""
        assert PV.count(role) >= 2, f"{role}: the night needs at least one other version to try"
        assert PV.addendum(role, {PV.ENV[role]: "2"}) == "\n" + PV.VERSIONS[role][1]
        assert PV.version(role, {PV.ENV[role]: "99"}) == PV.count(role) and PV.version(role, {PV.ENV[role]: "x"}) == 1
    assert PV.in_force({PV.ENV["step"]: "2"}) == {"planner": 1, "step": 2, "verdict": 1}


def test_every_role_is_a_knob_whose_range_is_its_versions():
    for role in PV.ROLES:
        knob = si.KNOBS_BY_NAME[PV.ENV[role]]
        assert knob.categorical and knob.kind == "int" and knob.default == 1
        assert knob.low == 1 and knob.high == PV.count(role)
    # the env scan and the compose test already hold "declared in .env.example" and "listed in compose, same default"
    example = (REPO / ".env.example").read_text(encoding="utf-8")
    assert all(f"#{PV.ENV[r]}=1" in example for r in PV.ROLES)


def test_the_service_appends_each_roles_version_at_its_one_site():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert src.count('planner_system_prompt += prompt_versions.addendum("planner")') == 1
    assert src.count('system_prompt += prompt_versions.addendum("step")') == 1
    assert src.count('+ prompt_versions.addendum("verdict")') == 1
    verdict_site = src[src.index("verifier_rules = ("):src.index('prompt_versions.addendum("verdict")')]
    assert verdict_site.count("\n") < 10, "the verdict version joins the verifier's own rules"
    assert "COPY prompt_versions.py /app/prompt_versions.py" in (REPO / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")


def test_the_judge_never_reads_the_prompts():
    for judge in ("scripts/bench/run_bench.py", "scripts/bench/triage.py", "scripts/bench/task_gen.py"):
        assert "prompt_versions" not in (REPO / judge).read_text(encoding="utf-8"), judge
    assert si.is_protected("openfist-service/self_improve.py") or si.is_protected("scripts/selfimprove/loop.py")


def test_a_failure_the_prompt_answers_proposes_its_next_version():
    settings, tried, seen = si.current_settings({}), set(), []
    for _night in range(4):   # each night the failure persists and the last guess was reverted
        props = si.propose([always("planner_loop")], settings, tried=tried)
        assert props, seen
        seen.append((props[0]["knob"], props[0]["from"], props[0]["to"]))
        tried |= {si.tried_key(si.KNOBS_BY_NAME[p["knob"]], p["to"]) for p in props}
        if seen[-1][0] == "OPENFIST_PROMPT_PLANNER_VERSION":
            break
    assert seen[0][0] != "OPENFIST_PROMPT_PLANNER_VERSION", "the settings first, as before"
    assert seen[-1] == ("OPENFIST_PROMPT_PLANNER_VERSION", 1, 2), seen
    props = si.propose([always("no_action_taken")], si.current_settings({}))
    assert props[0]["knob"] == "OPENFIST_PROMPT_STEP_VERSION" and (props[0]["from"], props[0]["to"]) == (1, 2), \
        "the step prompt is tried before fast paths go off"


def test_a_reverted_guess_is_not_proposed_again_and_the_next_idea_gets_its_turn():
    settings = si.current_settings({})
    first = si.propose([always("planner_loop")], settings, max_changes=1)
    assert first[0]["knob"] == "OPENFIST_AGENT_DEAD_END_STREAK"
    tried = {si.tried_key(si.KNOBS_BY_NAME["OPENFIST_AGENT_DEAD_END_STREAK"], first[0]["to"])}
    nxt = si.propose([always("planner_loop")], settings, max_changes=1, tried=tried)
    assert nxt[0]["knob"] != "OPENFIST_AGENT_DEAD_END_STREAK"
    tried |= {si.tried_key(si.KNOBS_BY_NAME[p["knob"]], p["to"]) for p in nxt}
    rest = si.propose([always("planner_loop")], settings, max_changes=3, tried=tried)
    assert all(si.tried_key(si.KNOBS_BY_NAME[p["knob"]], p["to"]) not in tried for p in rest)


def test_a_version_knob_skips_a_reverted_version_for_the_next_one_up(monkeypatch):
    knob = si.Knob("OPENFIST_PROMPT_STEP_VERSION", "int", 1, 1, 3, step=1, direction="up", categorical=True, fixes=("wrong_content",))
    assert si.next_value(knob, 1) == 2
    assert si.next_value(knob, 1, {si.tried_key(knob, 2)}) == 3
    assert si.next_value(knob, 1, {si.tried_key(knob, 2), si.tried_key(knob, 3)}) is None
    quantity = si.KNOBS_BY_NAME["OPENFIST_AGENT_MAX_STEPS"]
    assert si.next_value(quantity, 12, {si.tried_key(quantity, 16)}) is None, "a quantity does not jump further on its own"


def test_the_ledger_knows_what_was_tried_recently(tmp_path):
    led = si.Ledger(path=tmp_path / "l.json")
    reverted = led.record([{"knob": "OPENFIST_PROMPT_STEP_VERSION", "from": 1, "to": 2}], {"keep": False}, {}, {}, label="night x")
    kept = led.record([{"knob": "OPENFIST_AGENT_VERIFIER_SAMPLES", "from": 3, "to": 5}], {"keep": True}, {}, {}, label="night y")
    old = led.record([{"knob": "OPENFIST_AGENT_MAX_STEPS", "from": 12, "to": 16}], {"keep": False}, {}, {}, label="night 2026-10-01")
    old.pop("at")
    reverted["at"] = (NOW - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    kept["at"] = reverted["at"]
    got = led.recently_tried(now=NOW)
    assert got == {("OPENFIST_PROMPT_STEP_VERSION", "2")}, "a kept change is not 'tried'; one older than the window is forgotten"
    led.undo_last("he said so")
    assert ("OPENFIST_AGENT_VERIFIER_SAMPLES", "5") in led.recently_tried(now=NOW), "an undone change counts as tried"


def test_a_kept_prompt_version_lands_in_the_marked_block_like_a_setting():
    env = "OPENFIST_LOCAL_API_TOKEN=keep-me\nOTHER=1\n"
    compose = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    out = L.apply_env_block(env, {"OPENFIST_PROMPT_STEP_VERSION": "2"})
    assert L.live_settings(out, compose)["OPENFIST_PROMPT_STEP_VERSION"] == 2
    assert L.apply_env_block(out, {}) == env
