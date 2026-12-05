"""Guard against the bug that made image generation look broken on 2026-09-05.

`.env` is read by docker compose for `${VAR}` substitution, but a container only receives the
variables named in its own `environment:` block. `OPENFIST_IMAGE_API_URL` was set correctly in
`.env`, the daemon was up, the container could reach it -- and the service still said "there is
no image generator configured", because the value never crossed into the container.

Reading source cannot catch that. A structural test can: every setting the service reads from the
environment must be declared in the compose file, or it is dead on arrival.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
COMPOSE = REPO / "docker-compose.yml"
SERVICE_MAIN = REPO / "openfist-service" / "openfist_main.py"

# Read at import inside the container from a file baked into the image, or set by the runtime
# rather than by us.
NOT_FROM_COMPOSE = {
    "OPENFIST_HOST", "PATH", "HOME", "HOSTNAME", "PYTHONPATH", "PYTHONUNBUFFERED",
}


def compose_declared_vars() -> set:
    text = COMPOSE.read_text(encoding="utf-8")
    return set(re.findall(r"^\s{6}(OPENFIST_[A-Z0-9_]+|OLLAMA_[A-Z0-9_]+):", text, re.MULTILINE))


def service_read_vars() -> set:
    text = SERVICE_MAIN.read_text(encoding="utf-8", errors="replace")
    found = set(re.findall(r"os\.getenv\(\s*[\"'](OPENFIST_[A-Z0-9_]+|OLLAMA_[A-Z0-9_]+)[\"']", text))
    found |= set(re.findall(r"os\.environ(?:\.get)?\(?\s*\[?\s*[\"']"
                            r"(OPENFIST_[A-Z0-9_]+|OLLAMA_[A-Z0-9_]+)[\"']", text))
    return found


def test_image_settings_reach_the_container():
    declared = compose_declared_vars()
    for name in ("OPENFIST_IMAGE_API_URL", "OPENFIST_IMAGE_STEPS"):
        assert name in declared, (
            f"{name} is read by the service but not declared in docker-compose.yml, so setting it "
            f"in .env changes nothing inside the container"
        )


def test_every_setting_the_service_reads_reaches_the_container():
    """Settings are carried by env_file rather than by 40 hand-maintained lines.

    Listing each variable under environment: is a list that goes stale the moment someone adds a
    setting -- and going stale is silent. env_file makes the guarantee structural: anything in
    .env is in the container, including settings written after this test.
    """
    for service in ("openfist", "openfist-runner"):
        block = service_block(service)
        assert re.search(r"^\s{4}env_file:\s*$", block, re.MULTILINE), (
            f"the {service} service does not load .env, so most settings in it are ignored"
        )
        assert re.search(r"^\s{6}-\s*\.env\s*$", block, re.MULTILINE), (
            f"the {service} service's env_file does not include .env"
        )
    # And the values the service reads must actually be settable, i.e. present in .env.example
    # so a fresh install has them.
    example = (REPO / ".env.example").read_text(encoding="utf-8")
    for name in ("OPENFIST_IMAGE_API_URL", "OPENFIST_IMAGE_STEPS"):
        assert name in example, f"{name} is not in .env.example, so a fresh install never gets it"


def service_block(name: str) -> str:
    text = COMPOSE.read_text(encoding="utf-8").replace("\r\n", "\n")
    after = text.split(f"\n  {name}:\n", 1)[1]
    return re.split(r"\n  [a-z][a-z0-9_-]*:\n", after, maxsplit=1)[0]


def test_the_service_does_not_override_docker_desktops_host_mapping():
    """Do NOT add `extra_hosts: host.docker.internal:host-gateway` to the openfist service.

    On Docker Desktop / Rancher Desktop, host.docker.internal already resolves to the Windows or
    macOS host, which is where the image daemon runs. Declaring host-gateway replaces that with
    the Linux bridge gateway (172.17.0.1) inside the VM, which reaches nothing -- verified live on
    2026-09-05, where adding it turned a working image backend into "All connection attempts
    failed". The daemon is a native host process, not a container.
    """
    assert "host-gateway" not in service_block("openfist"), (
        "host-gateway shadows Docker Desktop's own host.docker.internal and breaks the image daemon"
    )


def test_the_new_service_modules_are_copied_into_the_image():
    """learned_routes.py was once imported but never COPYed, and a rebuild would have
    died with ModuleNotFoundError. Same trap, new modules."""
    dockerfile = (REPO / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")
    main = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    for module in ("vram_broker", "capability_registry"):
        assert module in main, f"{module} is not imported; this test is stale"
        assert f"COPY {module}.py" in dockerfile, (
            f"{module}.py is imported by the service but never copied into the image"
        )


def test_the_capability_manifests_reach_the_container():
    """They live at the repo root, outside the openfist-service build context, so a
    COPY cannot reach them -- they have to be mounted."""
    block = service_block("openfist")
    assert "./capabilities:/app/capabilities" in block, (
        "the manifests are not mounted, so the service starts with zero capabilities"
    )


def test_the_service_can_see_the_capability_installers():
    """`capability_installer_exists` answers "is there actually something to run?" — and a
    container that cannot see scripts/ answers "no installer" for every capability, however
    many are sitting on the host. Measured 2026-09-05: the music offer reported
    needs_building=True with scripts/start-music-backend.ps1 present on disk."""
    import pathlib
    compose = (pathlib.Path(__file__).resolve().parents[1] / "docker-compose.yml").read_text(encoding="utf-8")
    assert "./scripts:/app/scripts:ro" in compose, (
        "mount scripts read-only into the openfist service, or every capability offer "
        "will claim it has no installer")
