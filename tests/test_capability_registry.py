"""Capability packs: a capability is a JSON file plus a service, not new code."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
from capability_registry import (  # noqa: E402
    CapabilityManifest, ManifestError, eligible, fits_on, load_manifests, parse_manifest,
)

GOOD = {
    "name": "image",
    "description": "d",
    "runtime": {"accelerator": "cuda"},
    "service": {"port": 7860, "health_path": "/health", "unload_path": "/unload"},
    "vram": {"load_mb": 7000, "cold_start_seconds": 9.0},
    "api": {"shape": "a1111", "tools_exposed": ["image_generate"]},
}


def test_the_shipped_manifests_all_parse():
    manifests = load_manifests(REPO / "capabilities")
    names = {m.name for m in manifests}
    assert {"llm", "image", "speech", "music"} <= names


def test_the_llm_manifest_states_its_residency_decision_and_says_why():
    """It was pinned until 2026-09-05; the pin meant SDXL could never sit beside it.

    Either answer is defensible on a different card, so what this asserts is not the value
    but that the file says which one it is AND why -- a residency decision without a reason
    gets reversed by the next person reading the diff.
    """
    llm = next(m for m in load_manifests(REPO / "capabilities") if m.name == "llm")
    assert llm.pinned != llm.evictable, "pinned and evictable must not both be true"
    if llm.pinned:
        assert llm.vram.get("why_pinned")
    else:
        assert llm.vram.get("why_not_pinned")
        assert llm.unload_path, "an evictable model needs a way to be unloaded"
        assert llm.min_idle_seconds >= 60, "unpinned, it needs a floor or it dies mid-run"


def test_an_evictable_capability_must_declare_how_to_unload_it():
    """Otherwise the broker plans an eviction that silently does not happen, and
    loads a model into memory that was never freed."""
    bad = json.loads(json.dumps(GOOD))
    bad["service"]["unload_path"] = ""
    with pytest.raises(ManifestError) as exc:
        parse_manifest(bad, "bad.json")
    assert "cannot free what it cannot unload" in str(exc.value)


def test_a_zero_vram_capability_needs_no_unload_path():
    ok = json.loads(json.dumps(GOOD))
    ok["vram"] = {"load_mb": 0}
    ok["service"]["unload_path"] = ""
    assert parse_manifest(ok, "ok.json").load_mb == 0


def test_a_pinned_capability_needs_no_unload_path():
    ok = json.loads(json.dumps(GOOD))
    ok["vram"] = {"load_mb": 3600, "pinned": True, "evictable": False}
    ok["service"]["unload_path"] = ""
    assert parse_manifest(ok, "ok.json").pinned


@pytest.mark.parametrize("field,value,fragment", [
    ("name", "", "'name' is required"),
    ("name", "bad name!", "must be alphanumeric"),
])
def test_bad_names_are_refused(field, value, fragment):
    bad = json.loads(json.dumps(GOOD))
    bad[field] = value
    with pytest.raises(ManifestError) as exc:
        parse_manifest(bad, "bad.json")
    assert fragment in str(exc.value)


def test_an_unknown_accelerator_is_refused_loudly():
    bad = json.loads(json.dumps(GOOD))
    bad["runtime"]["accelerator"] = "tpu"
    with pytest.raises(ManifestError) as exc:
        parse_manifest(bad, "bad.json")
    assert "accelerator" in str(exc.value)


def test_an_unknown_api_shape_is_refused():
    bad = json.loads(json.dumps(GOOD))
    bad["api"]["shape"] = "magic"
    with pytest.raises(ManifestError):
        parse_manifest(bad, "bad.json")


def test_a_broken_json_file_raises_rather_than_disappearing(tmp_path):
    (tmp_path / "x.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ManifestError) as exc:
        load_manifests(tmp_path)
    assert "not valid JSON" in str(exc.value)


def test_duplicate_names_are_caught(tmp_path):
    for fname in ("a.json", "b.json"):
        (tmp_path / fname).write_text(json.dumps(GOOD), encoding="utf-8")
    with pytest.raises(ManifestError) as exc:
        load_manifests(tmp_path)
    assert "duplicate capability names" in str(exc.value)


def test_a_missing_directory_is_empty_not_an_error(tmp_path):
    assert load_manifests(tmp_path / "nope") == []


# --------------------------------------------------------------------------- per-machine
def test_the_same_install_picks_a_different_working_set_per_machine():
    """An 8 GB card, a 24 GB card and an Apple Silicon Mac get different packs from
    one install command -- honest about what it chose, not silently degraded."""
    manifests = load_manifests(REPO / "capabilities")
    cuda_names = {m.name for m in eligible(manifests, "cuda")}
    mps_names = {m.name for m in eligible(manifests, "mps")}
    assert "image" in cuda_names
    assert "image" not in mps_names, "SDXL declares cuda; an MPS variant is a separate declaration"
    assert "speech" in mps_names, "accelerator 'any' runs everywhere"


def test_a_model_bigger_than_the_card_can_never_fit():
    manifests = [parse_manifest({**GOOD, "name": "xl", "vram": {"load_mb": 20000},
                                 "service": {"port": 1, "unload_path": "/u"}}, "xl.json")]
    assert fits_on(manifests, 8192) == []
    assert len(fits_on(manifests, 24576)) == 1


def test_to_dict_is_what_the_ui_and_mcp_layer_read():
    m = parse_manifest(GOOD, "image.json")
    payload = m.to_dict()
    assert payload["name"] == "image"
    assert payload["vram"]["load_mb"] == 7000
    assert payload["api"]["tools_exposed"] == ["image_generate"]
    assert payload["can_unload"] is True


# ---------------------------------------------------------------------------
# min_idle_seconds and url_env, added 2026-09-05 when the LLM stopped being pinned.
# ---------------------------------------------------------------------------

def _pack(**vram):
    base = {
        "name": "llm",
        "runtime": {"accelerator": "cuda"},
        "service": {"port": 11434, "unload_path": "/api/generate"},
        "vram": {"load_mb": 10100, "cold_start_seconds": 15.0, "evictable": True},
        "api": {"shape": "ollama"},
    }
    base["vram"].update(vram)
    return base


def test_a_recency_floor_on_a_pinned_pack_is_rejected():
    """A floor under an eviction that can never happen is a comment pretending to be a setting."""
    import pytest as _pytest
    with _pytest.raises(ManifestError) as exc:
        parse_manifest(_pack(pinned=True, evictable=False, min_idle_seconds=180.0), source="llm.json")
    assert "min_idle_seconds" in str(exc.value)


def test_a_recency_floor_on_an_evictable_pack_is_kept():
    manifest = parse_manifest(_pack(min_idle_seconds=180.0), source="llm.json")
    assert manifest.min_idle_seconds == 180.0
    assert manifest.to_dict()["min_idle_seconds"] == 180.0


def test_no_floor_means_no_floor():
    assert parse_manifest(_pack(), source="llm.json").min_idle_seconds == 0.0


def test_url_env_beats_guessing_host_and_port():
    """The LLM is a sibling container; host.docker.internal:11434 reaches the Windows host,
    where nothing is listening, and the unload would silently fail."""
    data = _pack()
    data["service"]["url_env"] = "OPENFIST_LLM_API"
    manifest = parse_manifest(data, source="llm.json")
    assert manifest.resolved_base_url("host.docker.internal",
                                      {"OPENFIST_LLM_API": "http://llm:11434"}) == "http://llm:11434"


def test_a_trailing_slash_in_the_env_url_does_not_produce_a_double_slash():
    data = _pack()
    data["service"]["url_env"] = "OPENFIST_LLM_API"
    manifest = parse_manifest(data, source="llm.json")
    assert manifest.resolved_base_url("x", {"OPENFIST_LLM_API": "http://llm:11434/"}) == "http://llm:11434"


def test_an_empty_env_value_falls_back_to_host_and_port():
    data = _pack()
    data["service"]["url_env"] = "OPENFIST_LLM_API"
    manifest = parse_manifest(data, source="llm.json")
    assert manifest.resolved_base_url("host.docker.internal",
                                      {"OPENFIST_LLM_API": ""}) == "http://host.docker.internal:11434"


def test_the_real_llm_manifest_still_validates():
    """It is now evictable, which is exactly the case the loader is strictest about."""
    import json as _json
    from pathlib import Path as _Path
    data = _json.loads((_Path(__file__).resolve().parents[1] / "capabilities" / "llm.json")
                       .read_text(encoding="utf-8"))
    manifest = parse_manifest(data, source="llm.json")
    assert manifest.evictable and not manifest.pinned
    assert manifest.unload_path and manifest.min_idle_seconds >= 60
