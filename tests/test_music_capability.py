"""Music became a real capability on 2026-09-05. These pin what that cost and what it promises.

The whole arc: `music_generate` returned "declared as a capability but not installed" for
weeks; the offer made that honest; installing it made the offer actionable. The numbers below
are MEASURED on the target RTX 3090, not copied from upstream — twice now, an estimate in this
manifest has been wrong by a factor of two or more.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "openfist-service"))

MUSIC = json.loads((REPO / "capabilities" / "music.json").read_text(encoding="utf-8"))


def test_the_figures_are_measured_not_borrowed():
    """4.7 GB, then ~10 GB, then the truth: 23.41 GB on disk."""
    assert "measured" in MUSIC["weights"]["figures_source"].lower()
    assert MUSIC["vram"]["measured"]


def test_the_install_size_includes_the_lazy_second_download():
    """`acestep-download` says "Download complete!" after ~9.6 GB, and then the FIRST
    generation pulls another ~8.4 GB of LM shards. Complete is not ready."""
    assert MUSIC["weights"]["approx_bytes"] > 20_000_000_000
    assert "not 'ready to generate'" in MUSIC["weights"]["note"]


def test_music_and_the_reasoning_model_cannot_both_be_resident():
    """14,400 + 10,100 = 24,500 on a 24,576 MB card, beside a desktop. This is the exact
    situation the broker exists for, and the manifest should say so out loud."""
    llm = json.loads((REPO / "capabilities" / "llm.json").read_text(encoding="utf-8"))
    assert MUSIC["vram"]["load_mb"] + llm["vram"]["load_mb"] > 24_000
    assert "broker" in MUSIC["vram"]["coexistence_note"]


def test_music_generation_has_one_door_and_the_broker_is_behind_it():
    """Same structural rule as the image path: the GPU call has exactly one caller."""
    import ast
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    callers = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        called = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        if called != "acestep_generate":
            continue
        walker = node
        while walker is not None:
            if isinstance(walker, (ast.FunctionDef, ast.AsyncFunctionDef)):
                callers.append(walker.name)
                break
            walker = parents.get(walker)
    assert callers == ["generate_music_locally"], callers


def test_the_door_asks_the_broker_first():
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    door = source.split("async def generate_music_locally", 1)[1].split("\nasync def ", 1)[0]
    assert "broker_acquire" in door
    assert door.index("broker_acquire") < door.index("acestep_generate")


def test_no_audio_is_not_reported_as_success():
    """The oldest lesson in this project, applied to a new modality."""
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    fn = source.split("async def acestep_generate", 1)[1].split("\nasync def ", 1)[0]
    assert "returned no audio" in fn
    assert "empty audio file" in fn


def test_a_timeout_says_how_long_it_waited_and_why():
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    fn = source.split("async def acestep_generate", 1)[1].split("\nasync def ", 1)[0]
    assert "did not finish within" in fn
    assert "FIRST request after a" in fn


def test_the_mcp_tool_returns_audio_not_a_description_of_audio():
    """Returning a text block saying "here is your song" would be the fabricated-success
    pattern in a machine-readable wrapper."""
    from mcp_server import tool_audio_result
    result = tool_audio_result("QUJD", "note")
    assert result["content"][0]["type"] == "audio"
    assert result["content"][0]["mimeType"] == "audio/mpeg"
    assert result["isError"] is False


def test_music_is_now_advertised_because_it_is_installed():
    assert MUSIC["service"]["installed"] is True
    assert "music_generate" in MUSIC["api"]["tools_exposed"]


def test_the_async_contract_is_written_down():
    """It is not the a1111 shape the image backend uses, and the next person will assume it is."""
    assert "release_task" in MUSIC["api"]["contract"]
    assert "query_result" in MUSIC["api"]["contract"]


def test_the_broker_is_told_when_ace_step_is_already_resident():
    """Measured live 2026-09-05: the first real music_generate was REFUSED — "short by
    9,627 MB" — while ACE-Step was already loaded and holding ~14,400 MB of the card. The
    broker had never been told, because ACE-Step loads on first request like Ollama and the
    image daemon do. Third time this exact shape has bitten; the reconcile is the cure."""
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    reconcile = source.split("async def reconcile_broker_residency", 1)[1].split("\nasync def ", 1)[0]
    assert "MUSIC_API_URL" in reconcile
    assert 'VRAM_BROKER.observe("music"' in reconcile
    assert "models_initialized" in reconcile, "ACE-Step's health reports it under data.models_initialized"


def test_every_gpu_capability_with_a_service_is_reconciled():
    """A capability the broker cannot observe is a capability whose residency it invents."""
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    reconcile = source.split("async def reconcile_broker_residency", 1)[1].split("\nasync def ", 1)[0]
    for name in ("llm", "image", "music"):
        assert f'observe("{name}"' in reconcile, name


# --------------------------------------------------------------------------- the agent path
import openfist_main as mod  # noqa: E402


def test_a_song_request_routes_to_music_not_to_a_picture_or_a_paragraph():
    """Before this, "write me a song" reached a `respond` step asking which format he
    preferred — the original fabricated-success run, five times over."""
    assert mod.MUSIC_GOAL_REGEX.search("write me a song about the sea")
    assert mod.MUSIC_GOAL_REGEX.search("Retry the last song generation with minor notes and major resolve.")
    assert mod.MUSIC_GOAL_REGEX.search("compose a short melody")


def test_a_question_about_music_is_not_a_request_to_make_music():
    """The capability's goal_hints are broad on purpose — they only answer "which capability
    would help". This regex decides whether to spend the card, so it has to be narrower."""
    for goal in ("what key is this song in",
                 "explain how a minor chord resolves",
                 "who wrote this track"):
        assert not mod.MUSIC_GOAL_REGEX.search(goal), goal


def test_the_retry_phrasing_is_stripped_before_it_reaches_the_model():
    """ACE-Step must be handed a musical description, not an instruction about retrying —
    the same mistake the image path made sending "save it to the workspace" to SDXL."""
    subject = mod.music_subject_from_goal(
        "Retry the last song generation with minor notes and major resolve.")
    assert "retry" not in subject.lower()
    assert "minor notes and major resolve" in subject


def test_the_request_scaffolding_is_stripped_but_the_description_survives():
    assert mod.music_subject_from_goal("write me a song about the sea") == "song about the sea"
    assert "save" not in mod.music_subject_from_goal(
        "make a jingle for the shop and save it as jingle.mp3").lower()


def test_the_subject_is_never_empty():
    """An empty prompt to a generative model is a wasted GPU minute and a garbage result."""
    assert mod.music_subject_from_goal("retry the last song generation")


def test_the_song_lands_in_the_workspace():
    """His standing requirement: anything generated without a named destination shows up
    under Your Files. Every modality, not just images."""
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    handler = source.split('if tool_name == "__music_generate__":', 1)[1].split("\n        if tool_name ==", 1)[0]
    assert "workspace/write" in handler
    assert "api_artifact_download_path" in handler


def test_the_agent_step_goes_through_the_broker_door():
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    handler = source.split('if tool_name == "__music_generate__":', 1)[1].split("\n        if tool_name ==", 1)[0]
    assert "generate_music_locally" in handler
    assert "acestep_generate" not in handler, "the agent path must not bypass the one door"


def test_a_leftover_preposition_is_not_the_prompt():
    """"Retry the last song generation with minor notes" left "with minor notes and major
    resolve" — a fragment to a person and noise to the model."""
    subject = mod.music_subject_from_goal(
        "Retry the last song generation with minor notes and major resolve.")
    assert subject == "minor notes and major resolve", subject


def test_the_response_names_the_file_not_the_workflow():
    """It said "Executed deterministic workflow artifact.generate_music successfully" — true,
    and it tells him nothing about the thing he asked for."""
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    branch = source.split('if workflow_name == "artifact.generate_music":', 1)[1].split("\n    if workflow_name", 1)[0]
    assert "Your Files" in branch
    assert "could not be generated" in branch, "a failure must say so, not fall through to success"
