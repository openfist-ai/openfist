"""Routes the system learns from being corrected.

"Can it learn from me course correcting?" — Alex, 2026-09-05. Yes, with one split that decides
whether the answer is useful or dangerous:

    the CORRECTION supplies the hypothesis   ("when I ask for an image, use my browser")
    the OUTCOME supplies the evidence        (did the route actually produce a verified artifact?)

A route taught once is a superstition until it has worked. And no correction, however phrased, may
install a route that removes a protection — otherwise enough corrections erase every guard in the
system one convenient step at a time.
"""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))


@pytest.fixture()
def routes(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(tmp_path / "routes.db"))
    import importlib
    import learned_routes
    importlib.reload(learned_routes)
    learned_routes.ensure_tables()
    return learned_routes


# --------------------------------------------------------------------------- the boundary
def test_no_correction_can_install_a_route_that_removes_a_protection(routes):
    for bad in ("web_scrape_as_own", "disable_typing_guard", "disable_document_guard",
                "skip_verification", "skip_artifact_gate", "publish_without_auth"):
        result = routes.teach_route("image_generation", "anything", bad)
        assert result["ok"] is False and result["refused"] is True, bad
        assert result["error"], bad
    assert routes.list_routes() == []


def test_every_forbidden_route_says_why_rather_than_just_refusing(routes):
    for route, reason in routes.FORBIDDEN_ROUTES.items():
        assert len(reason) > 30, route
        assert routes.is_forbidden(route) == reason
    assert routes.is_forbidden("browser_service") is None


def test_a_forbidden_route_stored_before_the_list_grew_still_never_runs(routes, monkeypatch):
    """The list is checked on the way in AND on the way out, so tightening it is retroactive."""
    assert routes.teach_route("image_generation", "wolf", "some_route")["ok"]
    monkeypatch.setitem(routes.FORBIDDEN_ROUTES, "some_route", "decided later that this is unsafe")
    assert routes.match_route("draw a wolf", "image_generation") is None


# --------------------------------------------------------------------------- teaching
def test_a_taught_route_is_used_for_matching_goals(routes):
    routes.teach_route("image_generation", r"logo|emblem", "browser_service",
                       args={"url": "https://example.invalid"}, rationale="Alex's own generator")
    hit = routes.match_route("make a logo for the server", "image_generation")
    assert hit["route"] == "browser_service"
    assert hit["args"]["url"] == "https://example.invalid"
    assert hit["proven"] is False          # taught, not yet earned


def test_a_route_does_not_leak_into_another_capability(routes):
    routes.teach_route("image_generation", "wolf", "browser_service")
    assert routes.match_route("research wolves", "web_research") is None


def test_an_invalid_pattern_is_refused_instead_of_crashing_later(routes):
    result = routes.teach_route("image_generation", "([unclosed", "browser_service")
    assert result["ok"] is False and "regular expression" in result["error"]


def test_an_unknown_capability_is_refused_with_the_list_of_real_ones(routes):
    result = routes.teach_route("telepathy", "anything", "browser_service")
    assert result["ok"] is False and "image_generation" in result["error"]


def test_teaching_the_same_route_twice_updates_it_rather_than_duplicating(routes):
    routes.teach_route("image_generation", "wolf", "browser_service", rationale="first")
    routes.teach_route("image_generation", "wolf", "browser_service", rationale="second")
    stored = routes.list_routes()
    assert len(stored) == 1 and stored[0]["rationale"] == "second"


# --------------------------------------------------------------------------- earning trust
def test_a_taught_route_gets_one_run_to_prove_itself_then_must_earn_its_place(routes):
    rid = routes.teach_route("image_generation", "wolf", "browser_service")["route"]["id"]
    assert routes.match_route("draw a wolf", "image_generation") is not None
    routes.record_outcome(rid, success=False)
    # one use, zero successes -> reliability 1/3, below the floor
    assert routes.match_route("draw a wolf", "image_generation") is None


def test_a_route_that_keeps_working_stays_and_is_marked_proven(routes):
    rid = routes.teach_route("image_generation", "wolf", "browser_service")["route"]["id"]
    for _ in range(4):
        routes.record_outcome(rid, success=True)
    hit = routes.match_route("draw a wolf", "image_generation")
    assert hit and hit["proven"] is True and hit["reliability"] > 0.5


def test_three_failures_in_a_row_disable_the_route(routes):
    rid = routes.teach_route("image_generation", "wolf", "browser_service")["route"]["id"]
    for _ in range(6):
        routes.record_outcome(rid, success=True)
    for _ in range(3):
        state = routes.record_outcome(rid, success=False)
    assert state["enabled"] is False
    assert routes.match_route("draw a wolf", "image_generation") is None


def test_reliability_is_smoothed_so_one_lucky_success_is_not_certainty(routes):
    rid = routes.teach_route("image_generation", "wolf", "browser_service")["route"]["id"]
    state = routes.record_outcome(rid, success=True)
    assert state["reliability"] < 0.7      # 2/3, not 1.0


def test_a_more_specific_correction_beats_a_broader_one(routes):
    routes.teach_route("image_generation", "logo", "local_svg", rationale="broad")
    routes.teach_route("image_generation", r"logo for the battle royale server", "browser_service",
                       rationale="specific")
    hit = routes.match_route("make a logo for the battle royale server", "image_generation")
    assert hit["route"] == "browser_service"


def test_forgetting_a_route_removes_it(routes):
    rid = routes.teach_route("image_generation", "wolf", "browser_service")["route"]["id"]
    assert routes.forget_route(rid) is True
    assert routes.match_route("draw a wolf", "image_generation") is None
    assert routes.forget_route(rid) is False


def test_the_whole_subsystem_can_be_switched_off(routes, monkeypatch):
    routes.teach_route("image_generation", "wolf", "browser_service")
    monkeypatch.setattr(routes, "ROUTES_ENABLED", False)
    assert routes.match_route("draw a wolf", "image_generation") is None


# --------------------------------------------------------------------------- reading a correction
def test_an_explicit_instruction_becomes_a_proposal_not_a_stored_fact(routes):
    candidate = routes.parse_correction("When I ask for an image, use https://example.invalid")
    assert candidate["confirm"] is True
    assert candidate["route"] == "browser_service"
    assert candidate["args"]["url"] == "https://example.invalid"
    assert routes.list_routes() == []       # nothing was written


def test_a_vague_correction_is_left_as_conversation(routes):
    """An 8B asked to turn "no, do it this way" into a rule invents rules. A wrong rule persists."""
    for vague in ("no, that's wrong", "do it better next time", "that was garbage",
                  "I don't like this approach"):
        assert routes.parse_correction(vague) is None, vague


def test_a_correction_that_asks_for_a_forbidden_route_is_named_and_refused(routes):
    result = routes.parse_correction("When I ask for an image, use web_scrape_as_own")
    assert result["refused"] is True
    assert "copyrighted" in result["reason"]


# --------------------------------------------------------------------------- wiring
def test_the_router_consults_learned_routes_but_a_real_model_still_wins():
    source = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    provider = source.index('"route": "image_provider"')
    learned = source.index('_routes.match_route(text, "image_generation")')
    assert provider < learned, "a configured image model must outrank anything taught"
    assert '"learned_route_id": taught["id"]' in source


def test_the_api_exposes_what_was_learned_and_what_never_can_be():
    source = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    for route in ('@app.get("/api/routes")', '@app.post("/api/routes")',
                  '@app.delete("/api/routes/{route_id}")', '@app.post("/api/routes/parse")'):
        assert route in source, route
    assert '"never_learnable": _routes.FORBIDDEN_ROUTES' in source


def test_every_module_the_service_imports_is_actually_in_the_image():
    """The service code is baked into the image, not mounted. A module that is imported but never
    COPYed makes the container die on startup with ModuleNotFoundError — and the only symptom is a
    stack that will not come back up after a rebuild. `learned_routes` was exactly that, caught
    before it shipped."""
    import re
    service_dir = ROOT / "openfist-service"
    source = (service_dir / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    dockerfile = (service_dir / "Dockerfile").read_text(encoding="utf-8", errors="replace")

    # Every local module the service can reach -- not just openfist_main's own imports, but what THEY import, and
    # imports inside functions too. 2026-11-28: projects.py was imported only by task_engine.py, so this check (then
    # one level deep) passed while the rebuilt container died on start with ModuleNotFoundError.
    local_modules, todo = set(), [source]
    while todo:
        text = todo.pop()
        for name in re.findall(r"^\s*(?:import|from)\s+([a-z_][a-z0-9_]*)", text, re.M):
            if name not in local_modules and (service_dir / f"{name}.py").is_file():
                local_modules.add(name)
                todo.append((service_dir / f"{name}.py").read_text(encoding="utf-8", errors="replace"))

    assert local_modules, "no local imports found — the detection itself is broken"
    missing = [m for m in sorted(local_modules) if f"COPY {m}.py" not in dockerfile]
    assert missing == [], f"imported but never copied into the image: {missing}"
