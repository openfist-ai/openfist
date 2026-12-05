"""§11an: type the first few letters of a model and pick it from a list.

Stated 2026-09-10: "I want an ability to interact with downloadable models. I want an AI models list
function to be able to type the first few letters of a model and the download link is selectable."

The list is a FILE (`model-catalog.json`), filtered in the service. Two properties matter more than
the search itself and are pinned here: typing never reaches the network, and the list is a
suggestion, never a whitelist -- an exact Ollama tag that is not listed must still download.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
CATALOG_FILE = REPO / "model-catalog.json"
sys.path.insert(0, str(REPO / "openfist-service"))
import model_management as mm  # noqa: E402

ENTRIES, LOAD_ERRORS = mm.load_catalog(CATALOG_FILE)
GPU_FREE = {"available": True, "mb": 21196, "total_mb": 24576}
GPU_BUSY = {"available": True, "mb": 3000, "total_mb": 24576}   # a card with the desktop on it


# ---------------------------------------------------------------- the file itself
def test_the_shipped_catalog_loads_with_no_errors():
    assert CATALOG_FILE.is_file(), "the model list ships with the repo"
    assert not LOAD_ERRORS, LOAD_ERRORS
    assert len(ENTRIES) >= 30, "a list this short is not worth searching"


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda e: e["name"])
def test_every_entry_says_what_it_is_and_what_it_costs(entry):
    mm.validate_catalog_entry(entry, entry["name"])
    # A size that is wrong by an order of magnitude would make the fit verdict a lie.
    gb = entry["size"] / (1024 ** 3)
    assert 0.1 <= gb <= 100, f"{entry['name']}: {gb:.1f} GB is not a plausible download"
    assert mm.parameter_billions(entry["parameter_size"]) > 0, "parameter size must parse, it orders the family"


def test_no_two_entries_are_the_same_model():
    names = [mm.normalise(e["name"]) for e in ENTRIES]
    assert len(names) == len(set(names)), "duplicate model in the catalog"


def test_the_catalog_covers_the_jobs_this_system_has():
    tags = {t for e in ENTRIES for t in e["tags"]}
    for needed in ("general", "code", "vision", "embedding", "reasoning", "tiny"):
        assert needed in tags, f"nothing in the list is tagged {needed!r}"
    roles = {r for e in ENTRIES for r in e["roles"]}
    assert {"main", "fast", "planning"} <= roles


# ---------------------------------------------------------------- what happens when you type
def test_the_first_few_letters_of_a_name_win():
    """The stated behaviour: type a few letters, get that model."""
    names = [r["name"] for r in mm.search_catalog("qwe", ENTRIES, gpu=GPU_FREE, limit=20)]
    assert names and all(n.startswith("qwen") for n in names[:5])
    assert "qwen3:8b" in [r["name"] for r in mm.search_catalog("qwen3", ENTRIES, gpu=GPU_FREE, limit=20)]
    assert mm.search_catalog("llava", ENTRIES, gpu=GPU_FREE)[0]["name"] == "llava:7b"
    # An exact tag is the first row, not buried under its family.
    assert mm.search_catalog("qwen3:8b", ENTRIES, gpu=GPU_FREE)[0]["name"] == "qwen3:8b"


def test_a_family_is_offered_smallest_first_not_alphabetically():
    """A plain name sort puts 14b above 4b -- exactly backwards when choosing by size."""
    rows = mm.search_catalog("qwen3", ENTRIES, gpu=GPU_FREE, limit=40)
    # 11de: "qwen3" now also finds qwen3.5 / qwen3.6 / qwen3-coder; within each family, smallest first
    by_family = {}
    for r in rows:
        by_family.setdefault(r["family"], []).append(mm.parameter_billions(r["parameter_size"]))
    assert "qwen3" in by_family and by_family["qwen3"] == sorted(by_family["qwen3"]), by_family
    for fam, sizes in by_family.items():
        assert sizes == sorted(sizes), (fam, sizes)


def test_you_can_search_by_what_it_is_for():
    for query, wanted in (("vision", "vision"), ("code", "code"), ("embed", "embedding"), ("reasoning", "reasoning")):
        rows = mm.search_catalog(query, ENTRIES, gpu=GPU_FREE, limit=6)
        assert rows, query
        assert any(wanted in r["tags"] for r in rows), f"{query!r} found nothing tagged {wanted!r}"


def test_nothing_typed_yet_leads_with_what_fits_this_card():
    """Not "everything shown fits" -- with a busy card little does. What must hold is the ORDER:
    something that cannot load never sits above something that can."""
    rows = mm.search_catalog("", ENTRIES, gpu=GPU_BUSY, resident=[], limit=8)
    fits = [bool(r["fit"]["now"]) for r in rows]
    assert fits[0], "lead with a model that can actually load right now"
    assert fits == sorted(fits, reverse=True), fits
    assert all(r["size"] < 8 * 1024 ** 3 for r in rows[:3]), "3 GB free: do not open with a 20 GB model"


def test_a_word_that_matches_nothing_returns_nothing_rather_than_noise():
    assert mm.search_catalog("zzzznotamodel", ENTRIES, gpu=GPU_FREE) == []


# ---------------------------------------------------------------- honesty about the card
def test_every_suggestion_is_judged_against_the_card_before_the_download():
    row = next(r for r in mm.search_catalog("qwen3:32b", ENTRIES, gpu=GPU_BUSY, limit=5))
    assert row["fit"]["now"] is False, "20 GB into 900 MB free is not a fit"
    assert "does not fit" in row["fit"]["reason"] or "fits after" in row["fit"]["reason"]
    assert row["size_source"] == "catalog", "a published size is approximate until the model is on disk"
    free = next(r for r in mm.search_catalog("qwen3:0.6b", ENTRIES, gpu=GPU_BUSY, limit=5))
    assert free["fit"]["now"] is True, "a 0.5 GB model fits 3 GB of free VRAM"
    # The headroom is real: a model that would leave nothing spare is not called a fit.
    tight = mm.fit(int(2.7 * 1024 ** 3), GPU_BUSY, [], False)
    assert tight["now"] is False and "3,000 MB free" in tight["reason"]


def test_a_model_already_on_disk_is_marked_and_not_sold_again():
    rows = mm.search_catalog("qwen3", ENTRIES, on_disk=[{"name": "qwen3:8b"}], gpu=GPU_FREE, limit=20)
    here = next(r for r in rows if r["name"] == "qwen3:8b")
    assert here["on_disk"] is True and here["size_source"] == "on_disk"
    assert all(r["on_disk"] is False for r in rows if r["name"] != "qwen3:8b")
    disabled = mm.search_catalog("qwen3:8b", ENTRIES, on_disk=[{"name": "qwen3:8b"}], gpu=GPU_FREE,
                                 env={mm.DISABLED_KEY: "qwen3:8b"})[0]
    assert disabled["disabled"] is True


def test_the_fit_verdict_is_the_same_function_the_model_table_uses():
    entry = next(e for e in ENTRIES if e["name"] == "qwen3:8b")
    direct = mm.fit(entry["size"], GPU_BUSY, [], False)
    via_search = mm.search_catalog("qwen3:8b", ENTRIES, gpu=GPU_BUSY)[0]["fit"]
    assert via_search == direct, "one fit judgement, not two that can disagree"


# ---------------------------------------------------------------- what the list may not become
def test_the_catalog_is_a_suggestion_not_a_whitelist():
    """A model list that gates the download box would make every unlisted tag unreachable."""
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    pull = src[src.index('@app.post("/api/models/pull")'):]
    pull = pull[:pull.index("\n@app.")]
    for gate in ("load_model_catalog", "search_catalog", "CATALOG"):
        assert gate not in pull, f"the pull path consults the catalog via {gate!r} -- it must not"


def test_typing_never_reaches_the_registry():
    """Suggestions are filtered locally: per-keystroke egress would break local-by-default for a
    convenience feature, and the registry has no search API worth depending on."""
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    endpoint = src[src.index('@app.get("/api/models/catalog")'):]
    endpoint = endpoint[:endpoint.index("\n@app.")]
    for outbound in ("http://", "https://", "registry.ollama.ai/", "httpx", "SHARED_HTTP_CLIENT"):
        assert outbound not in endpoint, f"the search endpoint reaches out via {outbound!r}"
    js = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    block = js[js.index("function wireModelManagement"):]
    block = block[:block.index("// ---------------------------------------------------------------------------")]
    assert "/api/models/catalog" in block
    assert "ollama.ai" not in block and "ollama.com" not in block


def test_a_broken_entry_is_reported_and_skipped_never_fatal(tmp_path):
    good = {"name": "qwen3:8b", "family": "qwen3", "parameter_size": "8B", "size": 5 * 1024 ** 3,
            "purpose": "A general assistant model.", "tags": ["general"], "roles": ["main"]}
    file = tmp_path / "model-catalog.json"
    file.write_text(json.dumps({"models": [
        good,
        {**good, "name": "Not A Tag!"},
        {**good, "name": "a:b", "size": 0},
        {**good, "name": "c:d", "purpose": "short"},
        {**good, "name": "e:f", "roles": ["overlord"]},
        {**good, "name": "g:h", "tags": []},
        dict(good),                                   # duplicate of the first
    ]}), encoding="utf-8")
    entries, errors = mm.load_catalog(file)
    assert [e["name"] for e in entries] == ["qwen3:8b"]
    assert len(errors) == 6
    assert any("duplicate" in e["error"] for e in errors)
    assert mm.load_catalog(tmp_path / "nope.json") == ([], []), "a missing list is empty, not an error page"


def test_parameter_sizes_parse_the_way_a_person_reads_them():
    assert mm.parameter_billions("8B") == 8.0
    assert mm.parameter_billions("0.6B") == 0.6
    assert mm.parameter_billions("137M") == pytest.approx(0.137)
    assert mm.parameter_billions("30B-A3B") == 30.0
    assert mm.parameter_billions("") == 0.0


# ---------------------------------------------------------------- wiring
def test_the_endpoint_is_wired_and_the_file_is_mounted():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert '@app.get("/api/models/catalog")' in src
    loader = src[src.index("def load_model_catalog("):]
    loader = loader[:loader.index("\n@app.")]
    # 11de: the mtime check lives in catalog_refresh.load (the file AND the refresh overlay are re-read when either changes)
    assert "catalog_refresh.load(MODEL_CATALOG_PATH" in loader, "the loader must go through catalog_refresh.load"
    assert "st_mtime" in (REPO / "openfist-service" / "catalog_refresh.py").read_text(encoding="utf-8"), "the file is mounted; editing it must not need a rebuild"
    compose = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    assert "./model-catalog.json:/app/model-catalog.json:ro" in compose


def test_the_box_offers_a_keyboard_selectable_list():
    html = (REPO / "openfist-service" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'id="pullSuggestions"' in html and 'role="listbox"' in html
    assert 'role="combobox"' in html and 'aria-controls="pullSuggestions"' in html
    js = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    block = js[js.index("function wireModelManagement"):]
    block = block[:block.index("// ---------------------------------------------------------------------------")]
    for key in ("ArrowDown", "ArrowUp", "Escape", "Enter"):
        assert key in block, f"{key} does nothing in the suggestion list"
    assert "aria-activedescendant" in block
    # Enter on a highlighted row SELECTS; it must not start a download by itself.
    enter = block[block.index("if (event.key === 'Enter')"):]
    enter = enter[:enter.index("});")]
    assert "select(activeIndex)" in enter and enter.index("select(activeIndex)") < enter.index("startPull()")
    # A row for a model already on disk offers no Download button.
    assert "row.on_disk" in block and "already on disk" in block
