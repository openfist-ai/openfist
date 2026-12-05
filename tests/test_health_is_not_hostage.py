"""OpenFist's own liveness must not depend on its capabilities being alive.

Found 2026-09-06 because Alex noticed a flood of `GET /health` in the ACE-Step log and
asked what was making them. The answer was mundane — the container health check every 20 s,
reaching ACE-Step through Rancher's host-switch proxy, which is why the source reads
127.0.0.1 rather than a Docker address. The thing it exposed was not mundane:

`/health` had been given an UNBOUNDED `reconcile_broker_residency()` the day before. That
probes three services at 5 s each — up to 15 s — while the Docker health check allows 5 s
and fails the container after enough retries. So a hung image or music daemon would have
made the ORCHESTRATOR look dead and got it restarted for a capability's problem.

A capability being down must never take down the thing whose job is scheduling capabilities.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "openfist-service"))

import openfist_main as m  # noqa: E402

SOURCE = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
COMPOSE = (REPO / "docker-compose.yml").read_text(encoding="utf-8")


def _health_handler() -> str:
    return SOURCE.split("runtime_snapshot = await get_ollama_runtime_snapshot()", 1)[1][:1500]


def test_health_bounds_the_residency_probe():
    handler = _health_handler()
    assert "asyncio.wait_for" in handler, "an unbounded probe on /health is a liveness hazard"


def test_health_tolerates_a_stale_answer():
    """A placement reading a few seconds old is fine for an alarm; a blocked health check
    is not fine for anything."""
    handler = _health_handler()
    assert "max_age=RESIDENCY_MAX_AGE_SECONDS" in handler


def test_a_probe_failure_never_fails_the_health_check():
    handler = _health_handler()
    assert "except Exception" in handler


def test_the_bound_is_inside_what_the_container_health_check_allows():
    """The numbers have to agree, or the guard is decorative."""
    urlopen_timeout = float(re.search(r"urlopen\('http://127\.0\.0\.1:8080/health', timeout=(\d+)\)",
                                      COMPOSE).group(1))
    assert m.RESIDENCY_PROBE_TIMEOUT < urlopen_timeout, (
        f"the residency probe may spend {m.RESIDENCY_PROBE_TIMEOUT}s but the health check "
        f"only allows {urlopen_timeout}s")


def test_every_probe_uses_the_bounded_timeout():
    """Three probes at the old 5s each was the 15s that started this."""
    reconcile = SOURCE.split("async def reconcile_broker_residency", 1)[1].split("\ndef ", 1)[0]
    assert "timeout=5" not in reconcile
    assert reconcile.count("RESIDENCY_PROBE_TIMEOUT") >= 3


def test_admission_decisions_still_measure_now():
    """Reporting may be stale; a decision may not.

    The reconcile lives in the DOORS rather than in broker_acquire, so this checks the doors
    — both of them, and with no max_age, meaning "measure now". A stale residency table is
    the exact bug reconcile exists to fix; accepting a cached one at admission time would
    reintroduce it at the only place it matters.
    """
    for door_name in ("generate_image_locally", "generate_music_locally"):
        door = SOURCE.split(f"async def {door_name}", 1)[1].split("\nasync def ", 1)[0]
        assert "reconcile_broker_residency()" in door, f"{door_name} must measure now"
        assert "max_age" not in door, f"{door_name} must not accept a cached table"
        assert door.index("reconcile_broker_residency") < door.index("broker_acquire"), door_name


def test_the_default_is_measure_now_not_cached():
    """A caller that forgets to think about staleness should get the safe answer."""
    import inspect
    sig = inspect.signature(m.reconcile_broker_residency)
    assert sig.parameters["max_age"].default == 0.0
