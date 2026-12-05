"""Docker service names must never reach the user as if they were addresses they can visit.

2026-09-04: "internal dns is trying to leverage http://llm:11434/api/generate, which generates a
404." Nothing was wrong with the LAN. OpenFist called Ollama at its compose service name, Ollama
answered 404 because the image model was not pulled, and httpx's exception text — which embeds the
URL — was returned to the browser verbatim. An internal address in a user-facing error reads like a
broken network and costs an evening.
"""
import re
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))

import openfist_main as m  # noqa: E402


# --------------------------------------------------------------------------- recognising them
def test_compose_service_names_are_recognised_as_unreachable_from_a_browser():
    for url in ("http://llm:11434/api/generate", "http://openfist-runner:8090/tool",
                "http://openfist:8080/health", "http://openfist-voice:8095/health",
                "http://ollama:11434/api/tags"):
        assert m.is_internal_url(url), url


def test_addresses_a_user_can_actually_reach_are_not_flagged():
    for url in ("http://localhost:8080/health", "http://192.168.4.7:8080/api/agent",
                "https://api.openai.com/v1/images", "http://127.0.0.1:8091/health",
                "http://host.docker.internal:8091/health"):
        assert not m.is_internal_url(url), url


def test_the_internal_host_list_matches_the_compose_services():
    """A service renamed in compose and not here silently stops being explained."""
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8", errors="replace")
    services = set(re.findall(r"^  ([a-z][a-z0-9-]*):$", compose, re.M))
    assert services <= set(m.INTERNAL_HOST_NAMES), services - set(m.INTERNAL_HOST_NAMES)


# --------------------------------------------------------------------------- explaining them
def _status_error(url, status, body):
    request = httpx.Request("POST", url)
    response = httpx.Response(status, json=body, request=request)
    return httpx.HTTPStatusError("boom", request=request, response=response)


def test_the_upstream_reason_is_what_the_user_is_told_not_the_status_alone():
    """Ollama's 404 body says 'model not found'. The status alone sends you debugging networking."""
    exc = _status_error("http://llm:11434/api/generate", 404, {"error": "model 'sdxl' not found"})
    message = m.describe_upstream_error("The image model", exc)
    assert "model 'sdxl' not found" in message
    assert "HTTP 404" in message


def test_an_internal_address_is_labelled_as_one_so_nobody_debugs_the_wrong_machine():
    exc = _status_error("http://llm:11434/api/generate", 404, {"error": "model 'sdxl' not found"})
    message = m.describe_upstream_error("The image model", exc)
    assert "internal container address" in message
    assert "not a browser or LAN problem" in message


def test_an_external_address_is_reported_plainly_without_the_container_caveat():
    exc = _status_error("https://api.openai.com/v1/images", 401, {"error": "bad key"})
    message = m.describe_upstream_error("The image provider", exc)
    assert "api.openai.com" in message
    assert "internal container address" not in message


def test_a_connection_failure_still_names_the_component_and_the_cause():
    """httpx raises from .request when it was never set, so reading it unguarded turned a connection
    failure into a 500 raised inside the error handler itself."""
    message = m.describe_upstream_error("The tool runner", httpx.ConnectError("Name or service not known"))
    assert "The tool runner could not be reached" in message
    assert "Name or service not known" in message


def test_a_connect_error_that_does_carry_its_request_is_still_labelled_internal():
    exc = httpx.ConnectError("nope", request=httpx.Request("GET", "http://openfist-runner:8090/health"))
    assert "internal container address" in m.describe_upstream_error("The tool runner", exc)


def test_an_unparseable_upstream_body_does_not_break_the_message():
    request = httpx.Request("GET", "http://llm:11434/api/tags")
    response = httpx.Response(500, content=b"\xff\xfe not json", request=request)
    message = m.describe_upstream_error("The model service", httpx.HTTPStatusError("x", request=request, response=response))
    assert "HTTP 500" in message and "internal container address" in message


# --------------------------------------------------------------------------- not leaking them
def _service_source() -> str:
    return (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")


def test_upstream_failures_no_longer_hand_the_raw_exception_to_the_client():
    """httpx exception text embeds the full URL, which is how the container name escaped."""
    source = _service_source()
    for leaked in ('detail=f"Failed to list models: {exc}"',
                   'detail=f"Runner unavailable: {exc}"',
                   'detail=f"Image generation failed: {exc}"',
                   'detail=f"Failed to reach LLM API: {exc}"',
                   'detail=f"Voice service unavailable: {exc}"'):
        assert leaked not in source, leaked
    assert source.count("describe_upstream_error(") >= 12


def test_an_image_url_on_an_internal_host_is_fetched_rather_than_handed_to_the_browser():
    """<img src="http://llm:11434/..."> is a broken image with no explanation."""
    source = _service_source()
    assert "elif img_url and is_internal_url(img_url):" in source
    assert 'base64.b64encode(fetched.content).decode("ascii")' in source


def test_a_missing_image_model_says_so_instead_of_404ing_against_a_container_name():
    source = _service_source()
    assert 'model = image_model or "sdxl"' not in source
    assert "No image model is configured" in source


def test_the_reachability_endpoint_separates_service_reach_from_browser_reach():
    source = _service_source()
    assert '@app.get("/api/diagnostics/reachability")' in source
    for field in ('"internal_only"', '"reachable_from_service"', '"reachable_from_browser"',
                  '"secure_context"', '"browser_origin"'):
        assert field in source, field
