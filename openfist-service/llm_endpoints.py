"""Which Ollama answers, and which shape of stack this is.

Extracted on 2026-09-17 (11bn) -- written into openfist_main.py first, then moved here the same
day when the line-count ratchet in tests/test_module_split.py fired. That is the ratchet doing its
job: new code goes in a module, not the monolith.

Two things live here:

  * the LLM endpoint selector. get_llm_api() is the ONE function every Ollama call goes through,
    so choosing the endpoint there fails every call site over without any of them knowing. A
    fallback is an outbound path, so every fallback is classified by the same fail-closed
    classifier the MCP client uses -- loopback or private only, anything unresolvable is INTERNET
    and refused by name.
  * runtime_mode(): "container" or "native", detected from /.dockerenv or declared by the
    launcher, so no other report is ambiguous about which stack is answering.

Nothing here may import openfist_main; the HTTP client and the metrics hook are passed in.
tests/test_module_split.py enforces the no-back-import rule.
"""
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

import httpx

import mcp_client as _mcpc

LOGGER = logging.getLogger("openfist.llm_endpoints")
DEFAULT_LLM_API = os.getenv("OPENFIST_LLM_API", "http://llm:11434").rstrip("/")


INTERNAL_HOST_NAMES = ("llm", "openfist", "openfist-runner", "openfist-voice", "openfist-tls", "openfist-matrix", "openfist-search", "ollama")


def is_internal_url(url: str) -> bool:
    """True when a URL points at a compose service name the browser can never resolve."""
    text = str(url or "")
    match = re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://([^/:?#]+)", text)
    host = (match.group(1) if match else text.split("/")[0].split(":")[0]).lower()
    return host in INTERNAL_HOST_NAMES


# ---------------------------------------------------------------------------
# 11bn: the LLM endpoint fails over, and the failover cannot become an egress path
# ---------------------------------------------------------------------------
# On 2026-09-17 Rancher Desktop wedged and every container went with it -- the service, the
# runner, the llm. The native services (host agent, image, music, TLS front) were fine. A single
# Docker daemon was the whole product's single point of failure.
#
# This is the first of the redundancy pieces: OPENFIST_LLM_API_FALLBACKS lists alternative Ollama
# endpoints (the native Windows Ollama at host.docker.internal:11434 from inside a container, or
# 127.0.0.1:11434 when the service itself runs natively). get_llm_api() is the ONE function every
# Ollama call goes through, so selecting the endpoint there means all twelve call sites fail over
# without knowing it. A connection-class failure in ollama_chat triggers a re-resolve and one retry.
#
# Data locality (REQUIREMENTS 11, 2026-09-05): a fallback is an outbound path, so it goes through
# the same classifier the MCP client uses -- loopback or private only, anything unresolvable is
# INTERNET and refused. The primary is trusted as configured; only fallbacks are gated, and a
# refused one is logged by name so the refusal is an alarm, not a silence.
_LLM_ENDPOINT_STATE: Dict[str, Any] = {"selected": "", "checked_at": 0.0, "refused": []}
LLM_ENDPOINT_RECHECK_SECONDS = max(5, int(os.getenv("OPENFIST_LLM_ENDPOINT_RECHECK_SECONDS", "20")))
LLM_ENDPOINT_PROBE_TIMEOUT = 2.0


def _fallback_endpoint_is_local(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if host in INTERNAL_HOST_NAMES:
        return True                       # a compose service name: never leaves the network
    try:
        return _mcpc.classify_host(url) in (_mcpc.LOOPBACK, _mcpc.PRIVATE)
    except Exception:  # pylint: disable=broad-except
        return False                      # fail closed


def llm_api_candidates() -> List[str]:
    """Primary first, then every configured fallback that stays on this machine or LAN."""
    primary = os.getenv("OPENFIST_LLM_API", DEFAULT_LLM_API).rstrip("/")
    raw = os.getenv("OPENFIST_LLM_API_FALLBACKS", "")
    candidates = [primary]
    refused: List[str] = []
    for entry in raw.split(","):
        url = entry.strip().rstrip("/")
        if not url or url == primary or url in candidates:
            continue
        if not _fallback_endpoint_is_local(url):
            refused.append(url)
            continue
        candidates.append(url)
    if refused and refused != _LLM_ENDPOINT_STATE.get("refused"):
        LOGGER.warning("LLM fallback endpoint(s) refused as non-local: %s", ", ".join(refused))
        _LLM_ENDPOINT_STATE["refused"] = refused
    return candidates


def get_llm_api() -> str:
    """The endpoint currently selected -- the primary until a probe has chosen otherwise."""
    selected = str(_LLM_ENDPOINT_STATE.get("selected") or "")
    candidates = llm_api_candidates()
    if selected and selected in candidates:
        return selected
    return candidates[0]


async def resolve_llm_api(client: httpx.AsyncClient, force: bool = False,
                          on_failover: Optional[Callable[[str, str], None]] = None) -> str:
    """Probe primary then fallbacks; select the first that answers /api/tags. Cached briefly.

    The HTTP client and the failover hook are injected: this module owns the decision, the
    service owns the client and the metrics.
    """
    now = time.time()
    if (not force and _LLM_ENDPOINT_STATE.get("selected")
            and now - float(_LLM_ENDPOINT_STATE.get("checked_at") or 0) < LLM_ENDPOINT_RECHECK_SECONDS):
        return get_llm_api()
    candidates = llm_api_candidates()
    previous = str(_LLM_ENDPOINT_STATE.get("selected") or "")
    for url in candidates:
        try:
            response = await client.get(f"{url}/api/tags", timeout=LLM_ENDPOINT_PROBE_TIMEOUT)
            if response.status_code == 200:
                _LLM_ENDPOINT_STATE.update({"selected": url, "checked_at": now})
                if previous and previous != url:
                    LOGGER.warning("LLM endpoint failover: %s -> %s", previous, url)
                    if on_failover is not None:
                        try:
                            on_failover(previous, url)
                        except Exception:  # pylint: disable=broad-except
                            pass
                return url
        except Exception:  # pylint: disable=broad-except
            continue
    # Nothing answered. Keep the primary selected so every error names the configured endpoint.
    _LLM_ENDPOINT_STATE.update({"selected": candidates[0], "checked_at": now})
    return candidates[0]


# The marker Docker plants in every container. A module constant rather than a literal inside
# runtime_mode() so tests can point it at a temp file instead of monkeypatching Path.exists --
# a string comparison against "/.dockerenv" reads back as "\\.dockerenv" on Windows and the
# pre-push hook failed on exactly that (11bp).
DOCKER_MARKER = Path("/.dockerenv")


def runtime_mode() -> str:
    """"container" or "native": which kind of stack is answering.

    11bn. Detected, not declared: /.dockerenv exists inside every Docker container and nowhere
    else, and OPENFIST_RUNTIME_MODE lets a launcher say so explicitly (start-stack sets it when it
    starts the service natively). A stack that cannot say which of its two shapes it is running as
    would make every other report ambiguous -- "the llm is unreachable" means something different
    when the llm is a sibling container versus a native process on the same box.
    """
    declared = os.getenv("OPENFIST_RUNTIME_MODE", "").strip().lower()
    if declared in ("container", "native"):
        return declared
    return "container" if DOCKER_MARKER.exists() else "native"


def llm_endpoint_report() -> Dict[str, Any]:
    candidates = llm_api_candidates()
    return {
        "selected": get_llm_api(),
        "primary": candidates[0],
        "fallbacks": candidates[1:],
        "refused_non_local": list(_LLM_ENDPOINT_STATE.get("refused") or []),
        "failed_over": bool(_LLM_ENDPOINT_STATE.get("selected")) and get_llm_api() != candidates[0],
    }


def _is_connection_failure(exc: BaseException) -> bool:
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.NetworkError)):
        return True
    text = str(exc).lower()
    return any(s in text for s in ("connection refused", "name or service not known", "failed to connect",
                                    "cannot connect", "connecterror", "no route to host", "network is unreachable"))


# ------------------------------------------------------------------------- 11fe: what Ollama holds, without hanging /health
# On the owner's Mac (CPU only, 2026-11-29) start-stack's build check timed out reading /health: the service had been
# up 15 s, Ollama was busy loading a model on the CPU, and /health waited on /api/ps (8 s, retried) before its own two
# checks. /health is what the container health check (5 s) and every script read, so the runtime's answer is bounded
# (3 s, one try) and kept for 10 s; a busy runtime is reported as busy, not as a hung service.
RUNTIME_SNAPSHOT_TIMEOUT = float(os.getenv("OPENFIST_RUNTIME_SNAPSHOT_TIMEOUT", "3") or 3)
RUNTIME_SNAPSHOT_TTL = float(os.getenv("OPENFIST_RUNTIME_SNAPSHOT_TTL", "10") or 10)
_RUNTIME_SNAPSHOT: Dict[str, Any] = {"at": 0.0, "api": "", "value": None}


def summarize_runtime(models: Any) -> Dict[str, Any]:
    models = [m for m in (models if isinstance(models, list) else []) if isinstance(m, dict)]
    gpu_active = any((m.get("size_vram", 0) or 0) > 0 for m in models)
    cpu_active = any((m.get("size", 0) or 0) > (m.get("size_vram", 0) or 0) for m in models)
    if not gpu_active and not cpu_active and models:      # legacy responses that name "gpu"/"cpu" in strings
        dump = json.dumps(models).lower()
        gpu_active, cpu_active = "gpu" in dump, "cpu" in dump
    return {"reachable": True, "model_count": len(models), "gpu_active": gpu_active, "cpu_active": cpu_active, "models": models}


async def ollama_runtime_snapshot(client: Any, llm_api: str, timeout: Optional[float] = None, max_age: Optional[float] = None) -> Dict[str, Any]:
    """{"reachable", "model_count", "gpu_active", "cpu_active", "models"} (+ "error", "busy" when it did not answer)."""
    now = time.monotonic()
    age = RUNTIME_SNAPSHOT_TTL if max_age is None else float(max_age)
    cached = _RUNTIME_SNAPSHOT.get("value")
    if cached is not None and age > 0 and _RUNTIME_SNAPSHOT.get("api") == llm_api and now - float(_RUNTIME_SNAPSHOT.get("at") or 0) <= age:   # 0 = ask now (Windows' clock ticks in 16 ms)
        return dict(cached)
    try:
        response = await client.get(f"{llm_api}/api/ps", timeout=RUNTIME_SNAPSHOT_TIMEOUT if timeout is None else float(timeout))
        response.raise_for_status()
        data = response.json() if response.content else {}
        value = summarize_runtime(data.get("models") if isinstance(data, dict) else [])
    except httpx.TimeoutException as exc:
        value = {"reachable": False, "busy": True, "model_count": 0, "gpu_active": False, "cpu_active": False, "models": [],
                 "error": f"the runtime did not answer within {RUNTIME_SNAPSHOT_TIMEOUT:g} s (busy loading a model?): {type(exc).__name__}"}
    except Exception as exc:  # noqa: BLE001 -- the snapshot reports, it never raises
        value = {"reachable": False, "model_count": 0, "gpu_active": False, "cpu_active": False, "models": [], "error": str(exc)}
    _RUNTIME_SNAPSHOT.update(at=now, api=llm_api, value=dict(value))
    return value
