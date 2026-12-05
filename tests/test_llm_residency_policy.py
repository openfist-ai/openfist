"""The LLM's residency policy must be stated once, and the same way everywhere.

Until 2026-09-05 three files disagreed: docker-compose.yml said OLLAMA_KEEP_ALIVE=-1 (never
unload), .env said OPENFIST_LLM_KEEP_ALIVE=30m, and capabilities/llm.json said
`pinned: true`. Only one of them was in effect -- the per-request value, 30m -- and it sat
under a comment saying the whole point was to stop the model unloading. Nobody reading any
one of those files would have learned what actually happens.

Resolved deliberately: 30m everywhere, unpinned, protected by the broker instead. gemma4
holds 10,100 MB; pinning it on a card the desktop already uses 11 GB of means SDXL's 7,000 MB
can never be resident beside it. These tests exist so the three cannot drift apart again.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _llm_manifest() -> dict:
    return json.loads((REPO / "capabilities" / "llm.json").read_text(encoding="utf-8"))


def _env_keep_alive() -> str:
    """The owner's .env when this checkout has one and sets it, else the shipped defaults in .env.example (11eu: a
    fresh clone has no .env, and what a stranger starts with must agree too)."""
    for name in (".env", ".env.example"):
        path = REPO / name
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("OPENFIST_LLM_KEEP_ALIVE="):
                return line.split("=", 1)[1].strip()
    raise AssertionError("OPENFIST_LLM_KEEP_ALIVE is set in neither .env nor .env.example")


def test_the_shipped_defaults_agree_with_the_server_too():
    """11eu: .env.example is what a fresh install starts from."""
    for line in (REPO / ".env.example").read_text(encoding="utf-8").splitlines():
        if line.startswith("OPENFIST_LLM_KEEP_ALIVE="):
            assert line.split("=", 1)[1].strip() == _compose_keep_alive()
            return
    raise AssertionError("OPENFIST_LLM_KEEP_ALIVE is not in .env.example")


def _compose_keep_alive() -> str:
    text = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    match = re.search(r"OLLAMA_KEEP_ALIVE:\s*\$\{OLLAMA_KEEP_ALIVE:-([^}]*)\}", text)
    assert match, "docker-compose.yml no longer sets OLLAMA_KEEP_ALIVE"
    return match.group(1).strip()


def test_the_server_default_and_the_per_request_value_agree():
    """The per-request value wins. They are kept equal so reading either one is not a lie."""
    assert _compose_keep_alive() == _env_keep_alive()


def test_the_manifest_is_not_pinned_while_the_keep_alive_says_it_unloads():
    """`pinned: true` next to a 30m keep-alive describes a system that does not exist."""
    vram = _llm_manifest()["vram"]
    keep_alive = _env_keep_alive()
    if keep_alive in ("-1", "-1s", "0"):
        assert vram["pinned"] is True, "keep_alive says never unload, so the manifest must pin"
    else:
        assert vram["pinned"] is False, (
            f"keep_alive is {keep_alive}, so the model DOES unload; a manifest that claims "
            f"pinned makes every broker explanation wrong")


def test_an_unpinned_llm_can_actually_be_unloaded():
    """capability_registry refuses an evictable pack with no unload_path, and it is right to."""
    manifest = _llm_manifest()
    if manifest["vram"]["pinned"]:
        return
    assert manifest["service"]["unload_path"], "an evictable LLM needs a way to be unloaded"
    assert manifest["api"]["shape"] == "ollama", (
        "the unload is Ollama-shaped (keep_alive: 0), so the shape is what selects it")


def test_the_reasoning_model_is_protected_by_a_recency_floor_not_a_pin():
    vram = _llm_manifest()["vram"]
    if vram["pinned"]:
        return
    assert vram.get("min_idle_seconds", 0) >= 60, (
        "without a floor, idle/cold_start can evict the reasoning model one second after an "
        "agent step used it, and the next step pays a 15-115 s reload")


def test_the_manifest_says_why_it_is_not_pinned():
    """A decision this consequential should not have to be rediscovered from a diff."""
    vram = _llm_manifest()["vram"]
    key = "why_pinned" if vram["pinned"] else "why_not_pinned"
    assert vram.get(key), f"llm.json must carry {key}"
