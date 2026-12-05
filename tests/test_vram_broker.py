"""The VRAM broker: who gets to be resident on one graphics card.

Grounded in the real numbers measured on the RTX 3090 box (2026-09-05):
24,576 MiB total, 17,618 MiB used by the desktop and apps, 6,709 MiB free, and the
LLM then pins 3.6 GB of what remains. SDXL wants ~7 GB, ACE-Step XL wants ~20 GB.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "openfist-service"))
from vram_broker import AdmissionPlan, Capability, VramBroker  # noqa: E402


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def build(free_mb: int, headroom: int = 768):
    state = {"free": free_mb, "unloaded": []}

    def read_free() -> int:
        return state["free"]

    def unload(name: str) -> bool:
        state["unloaded"].append(name)
        return True

    clock = Clock()
    broker = VramBroker(read_free, unload, headroom_mb=headroom, now=clock)
    return broker, state, clock


LLM = Capability(name="llm", load_mb=3600, cold_start_seconds=12.0, pinned=True)
IMAGE = Capability(name="image", load_mb=7000, cold_start_seconds=9.0)
MUSIC_TURBO = Capability(name="music", load_mb=4700, cold_start_seconds=25.0)
MUSIC_XL = Capability(name="music_xl", load_mb=20000, cold_start_seconds=90.0)
WHISPER = Capability(name="speech", load_mb=1500, cold_start_seconds=4.0)


# --------------------------------------------------------------------------- basics
def test_a_capability_that_fits_is_admitted_without_evicting_anything():
    broker, _, _ = build(free_mb=9000)
    broker.register(IMAGE)
    plan = broker.plan("image")
    assert plan.admitted and plan.evict == []
    assert plan.reason == "fits in free memory"


def test_headroom_is_required_not_just_the_model_size():
    """A model that fits exactly is a model that fails to fit under load."""
    broker, _, _ = build(free_mb=7000, headroom=768)
    broker.register(IMAGE)                      # needs 7000 + 768
    assert not broker.plan("image").admitted


def test_an_unknown_capability_is_refused_by_name():
    broker, _, _ = build(free_mb=99999)
    plan = broker.plan("nope")
    assert not plan.admitted and "unknown capability" in plan.reason


def test_already_resident_costs_nothing():
    broker, _, _ = build(free_mb=0)
    broker.register(IMAGE)
    broker.note_resident("image")
    plan = broker.plan("image")
    assert plan.admitted and plan.already_resident and plan.evict == []


# --------------------------------------------------------------------------- the pin
def test_the_llm_is_never_evicted():
    """It is on the hot path of every agent step; a 12 s reload per step is worse
    than not running the occasional heavy model."""
    broker, state, _ = build(free_mb=500)
    broker.register(LLM)
    broker.register(MUSIC_TURBO)
    broker.note_resident("llm")
    plan = broker.plan("music")
    assert "llm" not in plan.evict
    assert not plan.admitted, "nothing else is resident, so there is nothing to reclaim"


def test_a_pinned_capability_cannot_be_marked_evictable():
    cap = Capability(name="x", load_mb=10, pinned=True, evictable=True)
    assert cap.evictable is False, "a pin that can be evicted is not a pin"


# --------------------------------------------------------------------------- eviction policy
def test_eviction_prefers_the_model_that_is_cheap_to_bring_back():
    """idle / cold_start is the whole policy. Evicting a 90 s reload to save a 9 s
    one would be paying 90 seconds to avoid paying 9."""
    broker, state, clock = build(free_mb=0)
    broker.register(IMAGE)          # 7000 MB, 9 s reload
    broker.register(MUSIC_XL)       # 20000 MB, 90 s reload
    broker.register(WHISPER)        # 1500 MB, 4 s reload
    broker.note_resident("image")
    broker.note_resident("music_xl")
    clock.advance(60)               # both idle the same amount

    plan = broker.plan("speech")
    assert plan.admitted
    assert plan.evict[0] == "image", (
        "image scores 60/9=6.7 against music_xl's 60/90=0.67, so it goes first"
    )


def test_recent_use_protects_a_model():
    broker, _, clock = build(free_mb=0)
    broker.register(IMAGE)
    broker.register(MUSIC_TURBO)
    broker.register(WHISPER)
    broker.note_resident("image")
    broker.note_resident("music")
    clock.advance(120)
    broker.touch("image")           # just used
    plan = broker.plan("speech")
    assert plan.evict and plan.evict[0] == "music", "the idle one goes before the busy one"


def test_it_evicts_only_as_much_as_it_needs():
    broker, _, clock = build(free_mb=0)
    broker.register(IMAGE)          # 7000
    broker.register(MUSIC_TURBO)    # 4700
    broker.register(WHISPER)        # needs 1500 + 768
    broker.note_resident("image")
    broker.note_resident("music")
    clock.advance(60)
    plan = broker.plan("speech")
    assert plan.admitted
    assert len(plan.evict) == 1, "one eviction covers it; do not clear the whole card"


# --------------------------------------------------------------------------- honesty
def test_it_refuses_with_a_number_when_nothing_can_make_it_fit():
    """The real case: the XL music model on a busy desktop. Say what is missing."""
    broker, _, _ = build(free_mb=3000)
    broker.register(LLM)
    broker.register(MUSIC_XL)
    broker.note_resident("llm")
    plan = broker.plan("music_xl")
    assert not plan.admitted
    assert plan.shortfall_mb > 0
    assert "short by" in plan.reason and str(plan.shortfall_mb) in plan.reason
    assert plan.evict == [], "do not evict when it still would not fit"


def test_a_failed_unload_is_not_reported_as_room_made():
    """If the eviction did not happen, the memory is not free, and loading into it
    would be the hardware version of claiming success without evidence."""
    def read_free() -> int:
        return 0

    def unload(_name: str) -> bool:
        return False

    broker = VramBroker(read_free, unload, headroom_mb=0, now=Clock())
    broker.register(IMAGE)
    broker.register(WHISPER)
    broker.note_resident("image")
    plan = broker.acquire("speech")
    assert not plan.admitted
    assert "could not unload" in plan.reason
    assert not broker.is_resident("speech")


# --------------------------------------------------------------------------- acquire
def test_acquire_evicts_marks_and_reports():
    broker, state, clock = build(free_mb=0)
    broker.register(IMAGE)
    broker.register(WHISPER)
    broker.note_resident("image")
    clock.advance(30)
    plan = broker.acquire("speech")
    assert plan.admitted
    assert state["unloaded"] == ["image"]
    assert broker.is_resident("speech") and not broker.is_resident("image")


def test_free_memory_is_read_live_every_time():
    """The desktop's usage moves constantly on a machine someone is also using,
    so a cached number is a wrong number."""
    broker, state, _ = build(free_mb=0)
    broker.register(WHISPER)
    assert not broker.plan("speech").admitted
    state["free"] = 8000
    assert broker.plan("speech").admitted


# --------------------------------------------------------------------------- reporting
def test_the_snapshot_says_what_is_resident_and_what_is_known():
    broker, _, clock = build(free_mb=6709)      # the measured number
    broker.register(LLM)
    broker.register(IMAGE)
    broker.note_resident("llm")
    clock.advance(5)
    snap = broker.snapshot()
    assert snap["free_mb"] == 6709
    assert snap["resident_mb"] == 3600
    assert [r["name"] for r in snap["resident"]] == ["llm"]
    assert {k["name"] for k in snap["known"]} == {"llm", "image"}
    assert next(k for k in snap["known"] if k["name"] == "llm")["pinned"] is True


def test_the_measured_machine_cannot_hold_the_llm_and_sdxl_and_xl_music():
    """The whole argument for the broker, as a test.

    6,709 MB free, LLM pinned at 3,600. SDXL fits only because the LLM's own
    3.6 GB is already counted as used; the 20 GB music model never fits at all.
    """
    broker, state, clock = build(free_mb=6709 - 3600)   # after the LLM pins its share
    for cap in (LLM, IMAGE, MUSIC_XL):
        broker.register(cap)
    broker.note_resident("llm")

    assert not broker.plan("image").admitted, "3.1 GB free cannot hold a 7 GB model"
    xl = broker.plan("music_xl")
    assert not xl.admitted and xl.shortfall_mb > 15000


# --------------------------------------------------------------------------- wiring
def test_the_service_reads_free_vram_from_the_host_agent_not_from_itself():
    """The service container has no nvidia-smi, and the number it needs is what is
    left AFTER the desktop -- on the 3090 the compositor and a browser held more
    than the models did."""
    source = (Path(__file__).resolve().parent.parent
              / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    assert 'runner_execute_tool("gpu_status"' in source
    assert "_broker_free_mb" in source and "_broker_unload" in source


def test_the_host_agent_exposes_gpu_status():
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host-control-agent"))
    import host_control_main as h
    assert "gpu_status" in h.RELEASED_HOST_CONTROL_TOOLS
    result = h.handle_gpu_status({})
    # No GPU in CI: it must say so rather than pretending or raising.
    assert result["ok"] in (True, False)
    if not result["ok"]:
        assert result["available"] is False and result["error"]
    else:
        assert result["free_mb"] >= 0 and result["total_mb"] > 0


def test_a_capability_with_no_unload_path_is_never_planned_for_eviction():
    """The manifest validator refuses this combination, but the broker must not
    depend on the validator having run."""
    broker, _, clock = build(free_mb=0)
    stuck = Capability(name="stuck", load_mb=5000, cold_start_seconds=1.0, evictable=False)
    broker.register(stuck)
    broker.register(WHISPER)
    broker.note_resident("stuck")
    clock.advance(600)
    plan = broker.plan("speech")
    assert plan.evict == [] and not plan.admitted


def test_gpu_status_is_readable_under_the_everyday_trust_profile():
    """It reads nvidia-smi and changes nothing, so gating it behind the destructive
    profile just means the broker schedules against zero. Caught live on 2026-09-05:
    "tool 'gpu_status' is blocked by trust profile 'desktop_assist'"."""
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host-control-agent"))
    import host_control_main as h
    assert "gpu_status" in h.TRUST_PROFILE_TOOLSETS["observe_only"]
    assert "gpu_status" in h.TRUST_PROFILE_TOOLSETS["desktop_assist"]


def test_gpu_status_is_allowed_through_every_layer_between_service_and_host():
    """Three separate allow-lists sit between the service and the host agent, and a
    tool missing from ANY of them fails silently as "no GPU available" — which is how
    the broker ends up scheduling against 0 MB on a machine with 10 GB free.

    Caught live on 2026-09-05: the host agent answered gpu_status correctly while
    /api/capabilities still reported available=false.
    """
    repo = Path(__file__).resolve().parent.parent
    runner = (repo / "openfist-runner" / "runner_main.py").read_text(encoding="utf-8", errors="replace")
    compose = (repo / "docker-compose.yml").read_text(encoding="utf-8", errors="replace")

    assert '"gpu_status"' in runner, "the runner's released-tool list blocks it"
    assert "OPENFIST_ALLOWED_HOST_TOOLS" in compose
    for line in compose.splitlines():
        if "OPENFIST_ALLOWED_HOST_TOOLS" in line or "OPENFIST_AGENT_HOST_TOOLS" in line:
            assert "gpu_status" in line, f"gpu_status missing from {line.split(':')[0].strip()}"


# ---------------------------------------------------------------------------
# Observed residency.
#
# The broker used to know only about loads it performed itself. Measured on the real
# machine 2026-09-05: `ollama ps` reported 10,586 MB of gemma4 resident with 43/43
# layers on the card, while `snapshot()` said `resident: []`, `resident_mb: 0`.
# Admission was still SAFE, because free VRAM is read live -- but every explanation the
# broker gave was wrong, and a refusal you cannot act on is the same class of thing as
# an alarm nobody reads.
# ---------------------------------------------------------------------------

def _observed_broker(free_mb: int) -> VramBroker:
    broker = VramBroker(read_free_mb=lambda: free_mb, headroom_mb=768)
    broker.register(Capability(name="llm", load_mb=3600, cold_start_seconds=12.0, pinned=True))
    broker.register(Capability(name="image", load_mb=7000, cold_start_seconds=9.0))
    return broker


def test_observing_a_load_we_did_not_perform_makes_it_resident():
    broker = _observed_broker(500)
    assert broker.resident() == []
    broker.observe("llm", True)
    assert broker.is_resident("llm")


def test_ground_truth_reports_what_is_held_without_rewriting_the_planning_cost():
    """Two different numbers that were briefly one, and the bug that separated them.

    `llm` is a SLOT, not a model: gemma4 holds 10,100 MB, the qwen3:1.7b fallback holds
    1,900. Observation used to overwrite `load_mb`, so on 2026-09-05 the small fallback
    being resident rewrote the capability's load cost to 1,900 — after which the broker
    would have planned a gemma4 load against a 1,900 MB estimate and over-committed the
    card. What it HOLDS is measured; what it COSTS to load stays the manifest's answer.
    """
    broker = _observed_broker(500)
    broker.observe("llm", True, 1900)
    assert broker.resident_mb() == 1900, "reporting must show what is actually held"
    assert broker.get("llm").load_mb == 3600, "the planning estimate must survive observation"


def test_eviction_gives_back_what_is_held_not_what_it_would_cost_to_load():
    """Promising room from the estimate is promising room that is not there."""
    clock = Clock()
    broker = VramBroker(read_free_mb=lambda: 1000, unload=lambda _n: True,
                        headroom_mb=0, now=clock)
    broker.register(Capability(name="llm", load_mb=10100, cold_start_seconds=15.0,
                               unload_hint="/api/generate"))
    broker.register(Capability(name="image", load_mb=7000, cold_start_seconds=9.0,
                               unload_hint="/unload"))
    broker.observe("llm", True, 1900)          # the small fallback model is what is loaded
    clock.advance(500)
    plan = broker.plan("image")
    # 1000 free + 1900 actually recoverable = 2900, nowhere near 7000.
    assert not plan.admitted
    assert plan.shortfall_mb == 7000 - 2900


def test_an_unobserved_capability_still_uses_its_estimate():
    """No measurement is not zero. Falling back to the manifest is the whole point."""
    broker = _observed_broker(500)
    broker.note_resident("image")
    assert broker.resident_mb() == 7000


def test_leaving_residency_clears_the_measurement():
    """A stale 'holding 1,900 MB' for something no longer loaded is worse than no number."""
    broker = _observed_broker(9000)
    broker.observe("image", True, 6800)
    broker.observe("image", False)
    assert broker.get("image").observed_mb == 0
    assert broker.resident_mb() == 0


def test_observing_an_unload_that_happened_elsewhere_frees_the_slot():
    broker = _observed_broker(9000)
    broker.observe("image", True)
    assert broker.is_resident("image")
    broker.observe("image", False)
    assert not broker.is_resident("image")


def test_observing_an_unknown_capability_is_ignored_not_invented():
    broker = _observed_broker(9000)
    broker.observe("stable-video", True, 12000)
    assert broker.resident() == []


def test_a_zero_size_reading_does_not_erase_a_known_cost():
    """A probe that answers 0 has told us nothing, and must not be believed over the manifest."""
    broker = _observed_broker(500)
    broker.observe("image", True, 0)
    assert broker.get("image").load_mb == 7000


def test_observed_residency_reaches_the_refusal_reason():
    """The point of the whole thing: the refusal now names who is holding the card."""
    broker = _observed_broker(500)
    broker.observe("llm", True, 10100)
    plan = broker.plan("image")
    assert not plan.admitted
    assert "short by" in plan.reason
    assert "llm" in [row["name"] for row in broker.snapshot()["resident"]]


def test_a_pinned_observed_model_is_still_never_evicted():
    broker = _observed_broker(500)
    broker.observe("llm", True, 10100)
    assert "llm" not in broker.plan("image").evict


# ---------------------------------------------------------------------------
# The recency floor.
#
# `idle / cold_start` decides WHICH model is cheapest to lose and says nothing about WHEN.
# A model used one second ago still ranks first if it is the only candidate. That was
# invisible while the LLM was pinned; unpinning it on 2026-09-05 made it the difference
# between protecting the reasoning model on merit and evicting it between two steps of the
# same agent run, charging the next step a 15 s reload (115 s under memory pressure).
# ---------------------------------------------------------------------------

def test_a_capability_used_more_recently_than_its_floor_is_not_evicted():
    clock = Clock()
    broker = VramBroker(read_free_mb=lambda: 500, unload=lambda _n: True,
                        headroom_mb=0, now=clock)
    broker.register(Capability(name="llm", load_mb=10100, cold_start_seconds=15.0,
                               min_idle_seconds=180.0, unload_hint="/api/generate"))
    broker.register(Capability(name="image", load_mb=7000, cold_start_seconds=9.0,
                               unload_hint="/unload"))
    broker.note_resident("llm")
    clock.advance(5)
    plan = broker.plan("image")
    assert not plan.admitted
    assert "llm" not in plan.evict


def test_past_the_floor_the_policy_takes_over_again():
    clock = Clock()
    broker = VramBroker(read_free_mb=lambda: 500, unload=lambda _n: True,
                        headroom_mb=0, now=clock)
    broker.register(Capability(name="llm", load_mb=10100, cold_start_seconds=15.0,
                               min_idle_seconds=180.0, unload_hint="/api/generate"))
    broker.register(Capability(name="image", load_mb=7000, cold_start_seconds=9.0,
                               unload_hint="/unload"))
    broker.note_resident("llm")
    clock.advance(200)
    plan = broker.plan("image")
    assert plan.admitted
    assert plan.evict == ["llm"]


def test_the_refusal_names_who_is_holding_the_card_and_why():
    """"Short by 4000 MB" invites a retry. Saying the LLM was used 5s ago says: wait."""
    clock = Clock()
    broker = VramBroker(read_free_mb=lambda: 500, unload=lambda _n: True,
                        headroom_mb=0, now=clock)
    broker.register(Capability(name="llm", load_mb=10100, cold_start_seconds=15.0,
                               min_idle_seconds=180.0, unload_hint="/api/generate"))
    broker.register(Capability(name="image", load_mb=7000, cold_start_seconds=9.0,
                               unload_hint="/unload"))
    broker.note_resident("llm")
    clock.advance(5)
    reason = broker.plan("image").reason
    assert "short by" in reason
    assert "llm" in reason and "10100 MB" in reason
    assert "5s ago" in reason


def test_a_pinned_capability_is_still_named_in_the_refusal():
    clock = Clock()
    broker = VramBroker(read_free_mb=lambda: 500, unload=lambda _n: True,
                        headroom_mb=0, now=clock)
    broker.register(Capability(name="llm", load_mb=10100, cold_start_seconds=15.0, pinned=True))
    broker.register(Capability(name="image", load_mb=7000, cold_start_seconds=9.0,
                               unload_hint="/unload"))
    broker.note_resident("llm")
    clock.advance(500)
    assert "pinned" in broker.plan("image").reason


def test_touching_a_capability_restarts_its_floor():
    """Use marks use. An agent step at t=190 must re-protect the model, not leave it exposed."""
    clock = Clock()
    broker = VramBroker(read_free_mb=lambda: 500, unload=lambda _n: True,
                        headroom_mb=0, now=clock)
    broker.register(Capability(name="llm", load_mb=10100, cold_start_seconds=15.0,
                               min_idle_seconds=180.0, unload_hint="/api/generate"))
    broker.register(Capability(name="image", load_mb=7000, cold_start_seconds=9.0,
                               unload_hint="/unload"))
    broker.note_resident("llm")
    clock.advance(190)
    broker.touch("llm")
    clock.advance(5)
    assert not broker.plan("image").admitted
