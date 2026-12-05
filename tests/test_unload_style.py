"""Not every capability can be told to let go of the card, and the manifest must say how.

Until 2026-09-05 the only unload mechanism the registry understood was "POST this path".
That produced two failures in one week:

  * `image.json` declared `/unload` while the running daemon answered **404** — the manifest
    said evictable and the service was not, and no health check noticed.
  * ACE-Step 1.5 was picked as the music capability, and its api_server defines
    /release_task, /query_result, /create_random_sample, /format_input, /v1/models,
    /v1/audio and /health — and nothing at all that frees VRAM. Checked against the source
    before writing code, rather than after.

So "how do I unload this" became an explicit field with three honest answers, and the one
that matters most is `process`: when the upstream server cannot unload, stopping it is the
unload. That is a real mechanism with a real cost, not a workaround.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "openfist-service"))

from capability_registry import (  # noqa: E402
    VALID_UNLOAD_STYLES, ManifestError, load_manifests, parse_manifest,
)

BASE = {
    "name": "music",
    "runtime": {"accelerator": "cuda"},
    "service": {"port": 8001},
    "vram": {"load_mb": 9000, "cold_start_seconds": 60.0, "evictable": True},
    "api": {"shape": "acestep", "goal_hints": ["song"]},
}


def _pack(**service):
    data = json.loads(json.dumps(BASE))
    data["service"].update(service)
    return data


def test_an_evictable_pack_with_no_way_to_unload_is_refused():
    with pytest.raises(ManifestError) as exc:
        parse_manifest(_pack(), "music.json")
    assert "cannot free what it cannot unload" in str(exc.value)


def test_an_unknown_unload_style_is_refused():
    with pytest.raises(ManifestError) as exc:
        parse_manifest(_pack(unload_style="pray"), "music.json")
    assert "must be one of" in str(exc.value)


def test_stopping_a_process_needs_something_that_identifies_the_process():
    """On this box four services run the same pyenv python.exe. "Stop the process" with
    nothing identifying it is an instruction to kill something."""
    with pytest.raises(ManifestError) as exc:
        parse_manifest(_pack(unload_style="process"), "music.json")
    assert "process_match" in str(exc.value)
    assert "python.exe" in str(exc.value)


def test_a_process_unload_with_a_match_is_accepted():
    m = parse_manifest(_pack(unload_style="process", process_match="acestep"), "music.json")
    assert m.unload_style == "process"
    assert m.process_match == "acestep"


def test_declaring_an_endpoint_style_without_the_path_is_refused():
    with pytest.raises(ManifestError) as exc:
        parse_manifest(_pack(unload_style="endpoint"), "music.json")
    assert "unload_path" in str(exc.value)


def test_a_declared_unload_path_still_implies_the_endpoint_style():
    """Existing manifests must keep working without being rewritten."""
    m = parse_manifest(_pack(unload_path="/unload"), "music.json")
    assert m.unload_style == "endpoint"


def test_every_shipped_manifest_declares_how_it_unloads():
    for manifest in load_manifests(REPO / "capabilities"):
        if not manifest.evictable or manifest.pinned or manifest.load_mb <= 0:
            continue
        assert manifest.unload_style in VALID_UNLOAD_STYLES, manifest.name


def test_the_llm_says_it_unloads_the_ollama_way_rather_than_leaving_it_inferred():
    """It was inferred from api.shape, which worked and said nothing to a reader."""
    llm = next(m for m in load_manifests(REPO / "capabilities") if m.name == "llm")
    assert llm.unload_style == "ollama"


def test_music_records_that_upstream_has_no_unload_endpoint():
    """The reason is the valuable part: someone will otherwise 'fix' this back to an endpoint."""
    music = next(m for m in load_manifests(REPO / "capabilities") if m.name == "music")
    assert music.unload_style == "process"
    note = music.service.get("unload_note", "")
    assert "no unload endpoint" in note.lower() or "NO unload endpoint" in note
