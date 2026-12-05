"""The artifact gate must cover every kind of artifact, not just screenshots and images.

2026-09-05, reported from a real run:

    goal:  "Can you generate a song with minor notes and major resolve?"
    plan:  one step, kind=respond, asking the user which format they'd prefer
    files: none
    report: "Results: 2/2 criteria met
             - Create requested artifact under /workspace and provide resulting path"

Fifth time this project reported success without evidence. The two existing rules
matched the goal text for screenshots and pictures; a song matched neither, so
nothing checked whether the promised file existed.

The fix stops pattern-matching the goal and checks the criterion the system itself
wrote: if a criterion says a file was created, a file has to exist.
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as mod  # noqa: E402


ARTIFACT_CRITERION = {
    "mappings": [
        {"criterion": "Create requested artifact under /workspace and provide resulting path"},
        {"criterion": "Goal satisfied: generate a song with minor notes and major resolve"},
    ]
}


def test_the_song_run_that_started_this_is_now_blocked():
    trace = [{"step": 1, "action": "respond",
              "response": "Please confirm if you would prefer ABC notation..."}]
    unmet = mod.check_required_artifacts(
        "Can you generate a song with minor notes and major resolve?", [], trace, ARTIFACT_CRITERION)
    assert unmet, "a criterion promised a file, none was produced, and this must not pass"
    assert "no file" in unmet[0]


def test_a_run_that_really_made_the_file_passes():
    trace = [{"step": 1, "action": "workspace_write", "ok": True, "path": "minor_to_major.mid"}]
    assert mod.check_required_artifacts("write me a song", [], trace, ARTIFACT_CRITERION) == []


def test_artifacts_block_on_a_tool_result_counts_as_evidence():
    trace = [{"step": 1, "action": "run_tool", "tool": "file_create",
              "tool_result": {"ok": True, "artifacts": {"created": ["song.mid"], "count": 1}}}]
    assert mod.artifacts_created_in_trace(trace) == ["song.mid"]
    assert mod.check_required_artifacts("song please", [], trace, ARTIFACT_CRITERION) == []


def test_a_nested_result_path_counts_too():
    trace = [{"step": 1, "action": "run_tool",
              "tool_result": {"ok": True, "result": {"ok": True, "path": "/workspace/out.png"}}}]
    assert "/workspace/out.png" in mod.artifacts_created_in_trace(trace)


def test_a_failed_write_is_not_evidence():
    trace = [{"step": 1, "action": "workspace_write", "ok": False, "path": "nope.mid"}]
    assert mod.artifacts_created_in_trace(trace) == []
    assert mod.check_required_artifacts("song", [], trace, ARTIFACT_CRITERION) != []


def test_no_artifact_promise_means_no_demand():
    """A question or a lookup must not be forced to produce a file."""
    mapping = {"mappings": [{"criterion": "Answer the user's question about chord theory"}]}
    assert mod.criteria_promising_an_artifact(mapping) == []
    assert mod.check_required_artifacts("what is a picardy third?", [], [], mapping) == []


@pytest.mark.parametrize("text", [
    "Create requested artifact under /workspace and provide resulting path",
    "Generate an audio file of the melody",
    "Save the report to disk",
    "Produce a spreadsheet of the results",
    "Write the MIDI file",
])
def test_criteria_that_promise_a_file_are_recognised(text):
    assert mod.criteria_promising_an_artifact({"mappings": [{"criterion": text}]}) == [text]


@pytest.mark.parametrize("text", [
    "Summarise the findings for the user",
    "Answer the question accurately",
    "Explain the chord progression",
])
def test_criteria_that_promise_nothing_are_left_alone(text):
    assert mod.criteria_promising_an_artifact({"mappings": [{"criterion": text}]}) == []


def test_the_gate_is_still_backwards_compatible():
    """Old two-argument callers must keep working."""
    assert mod.check_required_artifacts("hello", []) == []
    assert mod.check_required_artifacts("show me a screenshot of amazon.com", []) != []


@pytest.fixture
def real_capability_manifests(monkeypatch):
    """The gate builds its offer from the real manifests, so the test needs them.

    Without this the manifest dict is empty (the container path does not exist on a dev
    box), the offer comes back None, and the message silently loses the sentence that
    matters — which is how the first version of this change looked green while getting
    worse.
    """
    from capability_registry import load_manifests
    manifests = {m.name: m for m in load_manifests(REPO / "capabilities")}
    # Force music UNINSTALLED for these tests. They are about what an uninstalled capability
    # says for itself, not about whether music happens to be installed on this box today —
    # it was installed on 2026-09-05 and these went red for the right reason.
    music = manifests.get("music")
    if music is not None:
        music.service = dict(music.service)
        music.service["installed"] = False
    monkeypatch.setattr(mod, "CAPABILITY_MANIFESTS", manifests)
    monkeypatch.setattr(mod, "_GPU_FREE_CACHE",
                        {"available": True, "mb": 8000, "total_mb": 24576})
    return manifests


def test_an_audio_goal_offers_the_missing_capability_instead_of_naming_an_env_var(
        real_capability_manifests):
    """His rule sharpened, 2026-09-05 (REQUIREMENTS §11b): saying what is missing is not
    enough if what you say is a variable name. Name the capability and state the cost."""
    trace = [{"step": 1, "action": "respond", "response": "which format would you prefer?"}]
    unmet = mod.check_required_artifacts(
        "generate a song with minor notes and major resolve", [], trace, ARTIFACT_CRITERION)
    assert "music" in unmet[0].lower()
    import json as _json
    load_mb = _json.loads((REPO / "capabilities" / "music.json").read_text(encoding="utf-8"))["vram"]["load_mb"]
    assert f"{load_mb} MB VRAM" in unmet[0], "the offer must carry its cost"
    assert "OPENFIST_MUSIC_API_URL" not in unmet[0]
    assert "unset" not in unmet[0]


def test_a_non_audio_goal_does_not_blame_the_music_backend():
    trace = [{"step": 1, "action": "respond", "response": "..."}]
    unmet = mod.check_required_artifacts(
        "write me a budget spreadsheet", [], trace, ARTIFACT_CRITERION)
    assert unmet and "music backend" not in unmet[0]


# --------------------------------------------------------------------------- leg (b): the goal
#
# The criteria check alone was not enough. On the RETRY of the song run:
#
#     goal:     "Retry the last song generation with minor notes and major resolve."
#     class:    goal_type=general (confidence 0.58)   <- not artifact_generation
#     criteria: ["Provide a direct, verifiable response aligned to the user objective"]
#     result:   "Please provide the specific song details..."   -> 1/1 criteria met
#
# No criterion promised a file, so leg (a) had nothing to check. A gate that trusts
# the planner to declare an artifact is only as honest as the classifier.

GENERAL_CRITERION = {"mappings": [
    {"criterion": "Provide a direct, verifiable response aligned to the user objective"}]}


def test_the_retry_run_is_blocked_even_though_no_criterion_promised_a_file(
        real_capability_manifests):
    trace = [{"step": 1, "action": "respond",
              "response": "Please provide the specific song details or context to proceed."}]
    unmet = mod.check_required_artifacts(
        "Retry the last song generation with minor notes and major resolve.",
        [], trace, GENERAL_CRITERION)
    assert unmet, "the goal asks for a song; a request for details is not a song"
    assert "music" in unmet[0].lower(), (
        "the retry path must reach the same offer as the original run — this is the run "
        "Alex pasted back, and an env var name is what he read")


def test_a_creation_goal_is_caught_with_no_criteria_at_all():
    trace = [{"step": 1, "action": "respond", "response": "here is how you would do it"}]
    for goal in ("generate a song with minor notes",
                 "make me a picture of a fox",
                 "write a report on Q3",
                 "produce a spreadsheet of the results",
                 "compose a short melody",
                 "render a diagram of the architecture"):
        assert mod.check_required_artifacts(goal, [], trace, None), goal


def test_questions_and_actions_are_not_forced_to_produce_files():
    """The broad regex must not turn every request into a file demand."""
    trace = [{"step": 1, "action": "respond", "response": "answered"}]
    for goal in ("what is a picardy third?",
                 "open notepad and type hello",
                 "what is 17 times 23",
                 "close chrome",
                 "summarise the meeting notes I pasted",
                 "how do I write a song in a minor key?"):
        assert mod.check_required_artifacts(goal, [], trace, None) == [], goal


def test_a_creation_goal_that_really_produced_something_passes():
    trace = [{"step": 1, "action": "workspace_write", "ok": True, "path": "melody.mid"}]
    assert mod.check_required_artifacts(
        "Retry the last song generation with minor notes and major resolve.",
        [], trace, GENERAL_CRITERION) == []


def test_the_two_legs_are_independent():
    """Either one alone must be able to fire."""
    trace = [{"step": 1, "action": "respond", "response": "..."}]
    # (a) criteria promise, goal is vague
    assert mod.check_required_artifacts("do the thing", [], trace, ARTIFACT_CRITERION)
    # (b) goal is a creation request, criteria promise nothing
    assert mod.check_required_artifacts("make me a chart", [], trace, GENERAL_CRITERION)


@pytest.mark.parametrize("goal", [
    "how do I write a song in a minor key?",
    "how to make a chart in excel",
    "what is the best way to compose a melody",
    "explain how to generate an image with diffusion",
    "describe how you would build a report",
    "teach me to draw a logo",
])
def test_asking_about_making_a_thing_is_not_asking_for_one(goal):
    """A teaching question must not be forced to emit a file."""
    trace = [{"step": 1, "action": "respond", "response": "here is how..."}]
    assert mod.check_required_artifacts(goal, [], trace, None) == [], goal


@pytest.mark.parametrize("goal", [
    "write me a song in a minor key",
    "Can you generate a song with minor notes and major resolve?",
    "make a chart of the results",
])
def test_actually_asking_for_the_thing_still_fires(goal):
    trace = [{"step": 1, "action": "respond", "response": "which format?"}]
    assert mod.check_required_artifacts(goal, [], trace, None), goal


def test_a_passing_quality_verdict_counts_as_evidence():
    """You cannot inspect the contents of a file that was never written."""
    trace = [{"action": "artifact_quality", "ok": True, "detail": "120 drawing elements"}]
    assert mod.artifacts_created_in_trace(trace)
    assert mod.check_required_artifacts("generate an image of a wolf", [], trace, None) == []


def test_a_failing_quality_verdict_is_not_evidence_of_a_good_artifact():
    trace = [{"action": "artifact_quality", "ok": False, "detail": "only 3 elements"}]
    unmet = mod.check_required_artifacts("generate an image of a wolf", [], trace, None)
    assert unmet, "a stub SVG must not satisfy an image goal"


def test_the_user_is_told_why_it_was_blocked():
    """0/1 criteria met with no reason is not "say what is missing"."""
    text = mod.compose_evidence_backed_response(
        "Please provide the specific song details.",
        {"mappings": [{"criterion": "Provide a direct, verifiable response", "satisfied": False}],
         "unmet": ["no music backend is configured (OPENFIST_MUSIC_API_URL is unset)"]},
        [],
    )
    assert "Blocked:" in text
    assert "OPENFIST_MUSIC_API_URL" in text, "the reason must reach the user, not just the trace"


def test_a_clean_run_says_nothing_about_being_blocked():
    text = mod.compose_evidence_backed_response(
        "Done.", {"mappings": [{"criterion": "x", "satisfied": True}], "unmet": []}, [])
    assert "Blocked:" not in text
