"""start-stack.sh brings up Rancher Desktop and waits for the daemon, idempotently (Mac/Linux).

2026-09-10, [stated] "I need that script to be idempotent. i run rancher desktop for container
engine and I need rancher to be either installed or run it if it's closed. i use docker as the
client. Please … automate it like the start-stack.ps1 script works for a Windows PC."

Before this, start-stack.sh only checked that docker + Rancher were *installed*, then ran
`docker compose up` and failed with a raw "Cannot connect to the Docker daemon" socket error when
Rancher was merely closed — and it pointed Mac users at Docker Desktop, a different engine. A
structural test (not a run — there is no Rancher in CI) that pins the mirrored behavior.
"""
from __future__ import annotations

import re
from pathlib import Path

SH = (Path(__file__).resolve().parents[1] / "scripts" / "start-stack.sh").read_text(encoding="utf-8")


def test_it_has_a_single_daemon_bring_up_entry_point_called_before_compose():
    assert "ensure_docker_daemon()" in SH, "no ensure_docker_daemon function"
    # 11bq: the call is `ensure_docker_daemon || daemon_rc=$?` so the native fallback can decide.
    call = SH.index("\nensure_docker_daemon || daemon_rc=$?\n")
    compose = SH.index("run_compose_up")
    assert call < compose, "the daemon must be ensured before docker compose runs"
    # ...and before GPU detection, which shells out to `docker info`.
    assert call < SH.index("get_gpu_passthrough_mode")


def test_it_starts_rancher_via_rdctl_with_the_moby_engine():
    assert "rdctl" in SH and "start" in SH
    assert "--container-engine.name=moby" in SH, "must select the docker (moby) engine he uses"
    assert "--kubernetes.enabled=false" in SH
    # A GUI fallback when rdctl is absent (macOS `open -a`).
    assert 'open -a "Rancher Desktop"' in SH


def test_it_waits_for_the_daemon_rather_than_failing_immediately():
    assert "wait_for_docker_daemon" in SH
    # The readiness probe is `docker version` (Server.Version), not `docker info` (benign warnings).
    assert "docker version --format" in SH
    assert "OPENFIST_DAEMON_TIMEOUT_SECONDS" in SH


def test_it_is_idempotent_a_running_daemon_is_a_no_op():
    # An initial short check returns early with "already running" before any start attempt.
    assert "already running" in SH
    idx_ready = SH.index("already running")
    idx_start = SH.index("Starting Rancher Desktop...")
    assert idx_ready < idx_start, "the already-running path must short-circuit before starting Rancher"


def test_it_installs_rancher_when_missing_not_docker_desktop():
    assert "brew install --cask rancher" in SH, "missing Rancher should install Rancher, on Mac via brew"
    # The old script told Mac users to install Docker Desktop — a different container engine.
    assert "docker-desktop" not in SH.lower()
    assert "products/docker-desktop" not in SH


def test_it_can_be_told_not_to_auto_start():
    assert "OPENFIST_NO_AUTO_START" in SH


def test_it_ignores_conflicting_docker_env_like_the_ps1():
    for var in ("DOCKER_HOST", "DOCKER_CONTEXT"):
        assert var in SH, f"{var} should be reset so a stray value can't misdirect the client"


def test_it_does_not_leave_a_bare_arithmetic_statement_under_set_e():
    # `(( a >= b )) && return 1` exits the script under `set -euo pipefail` when the test is false.
    assert re.search(r"\(\(\s*elapsed\s*>=\s*timeout\s*\)\)\s*&&", SH) is None
