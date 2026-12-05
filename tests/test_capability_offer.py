"""A missing capability is an offer, not a refusal.

2026-09-05, from a real run. Alex asked to retry a song generation and read:

    > **Blocked:** ... this is an audio goal and no music backend is configured
      (OPENFIST_MUSIC_API_URL is unset)

Every word true; none of it useful. It names an environment variable — a symptom. The fact
is that music generation is not installed, and what installing it would cost is the part
worth reading. His words for the shape he wanted: *"Oh, you want to do something that is
currently natively HARD for me to achieve — enable this and I can handle your request
easily."* Recorded as REQUIREMENTS §11b.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "openfist-service"))

import capability_offer as offer_mod  # noqa: E402
from capability_registry import ManifestError, load_manifests, parse_manifest  # noqa: E402

MUSIC = json.loads((REPO / "capabilities" / "music.json").read_text(encoding="utf-8"))


def _music():
    """The music manifest as an UNINSTALLED pack — offers only exist for those."""
    data = json.loads(json.dumps(MUSIC))
    data["service"]["installed"] = False
    return parse_manifest(data, source="music.json")


def _offer(installer_exists=False, accelerator="cuda", total_mb=24576):
    return offer_mod.build_offer(_music(), accelerator, total_mb, installer_exists)


# --------------------------------------------------------------------------- matching
def test_the_manifest_claims_the_goal_not_a_branch_in_the_gate():
    """Adding a capability must add its offer with no code change anywhere else."""
    assert offer_mod.matches_goal(_music(), "Retry the last song generation with minor notes")
    assert not offer_mod.matches_goal(_music(), "take a screenshot of the desktop")


def test_an_uninstalled_capability_must_declare_how_to_be_asked_for():
    """Without hints it can never suggest itself, so the user only ever hears no.

    Built explicitly uninstalled rather than leaning on music's real state — music was
    installed on 2026-09-05 and this rule is about the uninstalled case forever after.
    """
    bad = json.loads(json.dumps(MUSIC))
    bad["service"]["installed"] = False
    bad["api"].pop("goal_hints")
    with pytest.raises(ManifestError) as exc:
        parse_manifest(bad, "music.json")
    assert "goal_hints" in str(exc.value)


def test_an_installed_capability_never_offers_itself():
    """An installed capability that failed is a different problem, and dressing it up as a
    missing feature would send someone to reinstall something that is already there."""
    manifests = load_manifests(REPO / "capabilities")
    for goal in ("draw me an image of a cat", "write me a song"):
        # Both image and music are installed now; neither should offer itself.
        assert offer_mod.offer_for_goal(goal, manifests, "cuda", 24576) is None, goal


# --------------------------------------------------------------------------- the cost statement
def test_the_offer_states_the_cost_before_asking():
    # Read from the manifest, not hardcoded: these figures are MEASURED and have already
    # been corrected twice (4,700 -> 14,400 MB when ACE-Step actually ran). A test that
    # pins the number breaks every time the truth improves, which teaches people to stop
    # measuring.
    cost = _offer()["if_installed"]
    assert cost["vram_mb"] == MUSIC["vram"]["load_mb"]
    assert cost["cold_start_seconds"] == MUSIC["vram"]["cold_start_seconds"]
    assert cost["accelerator"] == "cuda"
    assert cost["source"]


def test_the_sentence_leads_with_the_capability_not_the_env_var():
    text = offer_mod.describe(_offer())
    assert "music" in text.lower()
    assert "OPENFIST_MUSIC_API_URL" not in text
    assert "unset" not in text


# --------------------------------------------------------------------------- honesty
def test_no_installer_means_no_button():
    """Offering an action that does not exist is the declared-unload_path bug again."""
    result = _offer(installer_exists=False)
    assert result["actionable"] is False
    assert result["action"] is None
    assert result["needs_building"] is True
    assert "no installer" in offer_mod.describe(result)


def test_an_installer_that_exists_makes_it_one_action():
    result = _offer(installer_exists=True)
    assert result["actionable"] is True
    assert result["action"]["endpoint"].endswith("name=music")
    assert "Say the word" in offer_mod.describe(result)


def test_a_machine_that_cannot_run_it_is_not_offered_it():
    """CUDA on a Mac is not an offer."""
    result = _offer(installer_exists=True, accelerator="mps")
    assert result["possible_here"] is False
    assert result["actionable"] is False
    assert "could not run it" in offer_mod.describe(result)


def test_a_card_too_small_is_named_as_the_reason():
    result = _offer(installer_exists=True, total_mb=4000)
    assert result["possible_here"] is False
    assert str(MUSIC["vram"]["load_mb"]) in result["blocked_because"]
    assert "4000" in result["blocked_because"]
    assert "whatever else is unloaded" in result["blocked_because"]


def test_the_description_does_not_repeat_the_manifests_own_disclaimer():
    """music.json says 'NOT INSTALLED YET — this manifest is the target shape', which is a
    note to developers, not something to read back to the user."""
    assert "NOT INSTALLED" not in _offer()["description"]


# --------------------------------------------------------------------------- wiring
def test_the_gate_asks_for_an_offer_instead_of_naming_an_env_var():
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    gate = source.split("def check_required_artifacts", 1)[1].split("\ndef ", 1)[0]
    assert "capability_offer_for_goal" in gate
    # Comments may quote the old wording — that history is worth keeping. What must not
    # come back is the env var in CODE, i.e. in the string the user reads.
    code = "\n".join(l for l in gate.splitlines() if not l.strip().startswith("#"))
    assert "OPENFIST_MUSIC_API_URL" not in code, (
        "the blocked line must name the capability, not the environment variable")


def test_building_an_offer_never_changes_the_verdict():
    """An offer is a courtesy. A run that produced nothing is still not a success."""
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    helper = source.split("def capability_offer_for_goal", 1)[1].split("\nasync def ", 1)[0]
    assert "except Exception" in helper and "return None" in helper


def test_a_failed_offer_is_logged_not_swallowed():
    """The first version of the helper caught a NameError from a botched rename and
    returned None. The only symptom was that the offer never appeared — a feature quietly
    reporting "nothing to suggest", which is the same shape as a capability quietly
    reporting "unavailable". Broad excepts are fine; silent ones are not."""
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    helper = source.split("def capability_offer_for_goal", 1)[1].split("\nasync def ", 1)[0]
    assert "LOGGER.warning" in helper


def test_the_installer_probe_resolves_against_a_real_root():
    """It answers "is there actually something to run?"; a NameError there answers "no"."""
    import openfist_main as m
    manifest = _music()
    assert m.capability_installer_exists(manifest) in (True, False)


def test_an_unmeasured_accelerator_is_not_reported_as_absent():
    """Measured live 2026-09-05: a freshly restarted container had never called gpu_status,
    the empty cache rendered as "cpu", and the offer told Alex his RTX 3090 could not run
    a CUDA capability. "I could not check" is not "it is not there"."""
    result = _offer(installer_exists=True, accelerator="unknown")
    assert result["possible_here"] is True
    assert "could not run it" not in offer_mod.describe(result)


def test_an_unmeasured_card_size_does_not_read_as_a_small_card():
    result = _offer(installer_exists=True, total_mb=0)
    assert result["possible_here"] is True


def test_a_real_cpu_only_machine_is_still_told_the_truth():
    """The fix must not turn every negative answer into a maybe."""
    result = _offer(installer_exists=True, accelerator="cpu")
    assert result["possible_here"] is False
    assert "cpu" in result["blocked_because"]


def test_the_helper_treats_an_unfilled_gpu_cache_as_unknown():
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    helper = source.split("def capability_offer_for_goal", 1)[1].split("\nasync def ", 1)[0]
    assert 'accelerator = "unknown"' in helper


def test_the_cost_line_is_a_size_not_a_paragraph():
    """It used to fall back to the manifest's prose note, which put a developer sentence
    with a full stop in the middle of the sentence the user reads."""
    cost = _offer()["if_installed"]
    # ~9.3 GB, from the manifest's approx_bytes. That number was 4.7 GB until 2026-09-05,
    # when checking upstream showed the core bundle is ~10 GB and the 4.7 counted only the
    # turbo DiT — the same understatement llm.json made at 3,600 MB.
    assert cost["download"].startswith("~") and cost["download"].endswith(" GB"), cost["download"]
    assert "." not in cost["download"].rstrip("0123456789. GBMKT")
    assert cost["download_note"], "the prose note is still available, just not in the cost line"


# --------------------------------------------------------------------------- the button is real
def test_the_action_the_offer_promises_actually_exists():
    """An offer whose action 404s is the same lie as a declared unload_path that answers 404.

    2026-09-05: the offer went actionable ("Say the word and I will") the moment scripts/
    was mounted into the container — pointing at /api/capabilities/install, which did not
    exist yet. The endpoint had to be built, not the claim softened.
    """
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert '@app.post("/api/capabilities/install")' in source
    assert '@app.get("/api/capabilities/install/status")' in source


def test_the_endpoint_the_offer_names_is_the_endpoint_that_exists():
    """The offer builds its action URL by hand; a rename on either side must not drift."""
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    offer_src = (REPO / "openfist-service" / "capability_offer.py").read_text(encoding="utf-8")
    assert '"endpoint": f"/api/capabilities/install?name={manifest.name}"' in offer_src
    assert '@app.post("/api/capabilities/install")' in source


def test_installing_refuses_when_the_installer_is_not_really_there():
    """Belt and braces: actionable is decided by the offer, but the endpoint checks again —
    the offer is built from a manifest and the endpoint is what actually spends minutes."""
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    fn = source.split('async def install_capability(', 1)[1].split("\n@app.", 1)[0]
    assert "buildable work, not a setting" in fn
    assert "cannot run on this machine" in fn, "must refuse a capability this box cannot run"
    assert "already installed" in fn


def test_the_install_runs_detached_because_it_takes_minutes():
    """run_script caps a subprocess at ~30 s and ACE-Step is ~10 GB. A synchronous install
    would die at the timeout and leave a download running that nobody is watching."""
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    fn = source.split('async def install_capability(', 1)[1].split("\n@app.", 1)[0]
    assert "Start-Process" in fn and "INSTALL_DONE" in fn


def test_install_status_does_not_take_the_logs_word_for_installed():
    """"The installer said DONE" and "the capability is installed" are different claims."""
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    fn = source.split('async def install_capability_status(', 1)[1].split("\n@app.", 1)[0]
    assert "manifest.installed" in fn


def test_the_installer_is_looked_for_where_the_container_can_see_it():
    """capabilities/ was mounted and scripts/ was not, so every offer claimed no installer."""
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    fn = source.split("def capability_installer_exists(", 1)[1].split("\ndef ", 1)[0]
    assert 'service.get("installer")' in fn
    assert "entrypoint" in fn, "fall back to the entrypoint for capabilities that ship one"
