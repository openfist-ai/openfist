"""PLAN 10bh LU6 (c), REQUIREMENTS 11gi.3 -- a trained model is kept only by the gate, and the gate cannot be fooled by a
model that memorised the tests, always says one answer, or only beats its untrained self."""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.append(str(REPO / "scripts" / "train"))
import grpo_gate as G  # noqa: E402


def rows(kind="desktop", n=12, live=(1.0, 0.0), base=(1.0, 0.0), adapter=(1.0, 1.0), tests=4):
    """n PASS and n FAIL verdicts; each model's score is (on PASS, on FAIL)."""
    return [{"key": f"{kind}-{a}-{i}", "task": f"{kind}.t{i % tests}", "kind": "label", "reference": a, "live": live[j],
             "base": base[j], "adapter": adapter[j]} for j, a in enumerate(G.ANSWERS) for i in range(n)]


def judged(got):
    return G.judge(G.record({}, "r", 0, "s", "20261222-030000", got))


def test_right_where_the_main_model_is_wrong_passes():
    v = judged(rows())
    assert v["state"] == "passed" and (v["wins"], v["losses"]) == (12, 0), v


def test_one_night_with_one_fail_decides_nothing():
    v = judged(rows()[:13])
    assert v["state"] == "collecting" and "1 FAIL from 1 test(s)" in v["why"], v


def test_a_kind_of_test_that_gives_the_answer_away_never_counts():
    """The live records of 2026-12-21: every scored skills run failed, every other kind passed."""
    away = [r for r in rows("skills", 40) if r["reference"] == "FAIL"] + [r for r in rows("files", 40) if r["reference"] == "PASS"]
    v = judged(away)
    assert v["state"] == "collecting" and v["left_out"] == 80 and v["counts"] == {"PASS": 0, "FAIL": 0}
    assert judged(away + rows())["left_out"] == 80


def test_a_run_without_a_test_name_never_counts():
    assert judged([{**r, "task": ""} for r in rows()])["left_out"] == 24


def test_many_runs_of_two_tests_are_not_enough():
    assert judged(rows(n=40, tests=2))["state"] == "collecting"


def test_always_one_answer_fails():
    v = judged(rows(live=(1.0, 0.5), base=(0.0, 1.0), adapter=(0.0, 1.0)))
    assert v["state"] == "failed" and "the main model on PASS" in v["why"]


def test_beating_only_its_untrained_self_is_not_enough():
    v = judged(rows(live=(1.0, 1.0), base=(0.0, 0.0), adapter=(1.0, 1.0)))
    assert v["state"] == "failed" and "luck" in v["why"]


def test_a_few_better_answers_could_be_luck():
    got = rows(live=(1.0, 1.0))
    for r in [r for r in got if r["reference"] == "FAIL"][:4]:
        r["live"] = 0.0
    assert judged(got)["state"] == "failed"
    [r for r in got if r["reference"] == "FAIL"][4]["live"] = 0.0
    assert judged(got)["state"] == "passed"          # five to nothing: 1 in 32


def test_the_nights_take_turns_and_a_changed_recipe_starts_again():
    ev = {}
    for n in range(6):
        fold = G.fold_order(ev)[0]
        assert fold == n % G.FOLDS
        ev = G.record(ev, "r", fold, "s", f"2026122{n}-030000", rows(n=1)[:1])
    assert len(ev["rows"]) == 1 and ev["rows"]["desktop-PASS-0"]["run"] == "20261225-030000"    # the newer night's
    assert G.record(ev, "other", 0, "s", "20261227-030000", [])["rows"] == {}


def test_a_step_is_never_evidence():
    assert not G.record({}, "r", 0, "s", "x", [{**r, "kind": "action"} for r in rows()])["rows"]


def test_the_words_say_where_it_stands():
    assert "not judged yet" in G.render(judged([])) and "try on the bench" in G.render(judged(rows()))
