"""11bn — the LLM endpoint fails over, and the failover cannot become an egress path.

2026-09-17: Rancher Desktop wedged and every container went with it -- service, runner, llm. The
four native services were fine. One Docker daemon was the whole product's single point of failure.

OPENFIST_LLM_API_FALLBACKS lists alternative Ollama endpoints. get_llm_api() is the ONE function
every Ollama call goes through, so selecting the endpoint there fails all twelve call sites over
without any of them knowing. A connection-class failure in ollama_chat re-resolves and retries once.

The part that has to be true before any of that is allowed: a fallback is an outbound path. It goes
through the same classifier the MCP client uses (loopback or private only; unresolvable is INTERNET
and refused), so no .env value can turn "try the other Ollama" into "send my prompts somewhere".
"""
import asyncio
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as mod  # noqa: E402
import mcp_client as mcpc  # noqa: E402
import llm_endpoints  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch):
    monkeypatch.setitem(mod._LLM_ENDPOINT_STATE, "selected", "")
    monkeypatch.setitem(mod._LLM_ENDPOINT_STATE, "checked_at", 0.0)
    monkeypatch.setitem(mod._LLM_ENDPOINT_STATE, "refused", [])
    monkeypatch.setenv("OPENFIST_LLM_API", "http://llm:11434")
    monkeypatch.delenv("OPENFIST_LLM_API_FALLBACKS", raising=False)
    yield


# --------------------------------------------------------------------------- candidates

def test_primary_alone_when_no_fallbacks_are_configured():
    assert mod.llm_api_candidates() == ["http://llm:11434"]


def test_a_loopback_fallback_is_accepted(monkeypatch):
    monkeypatch.setenv("OPENFIST_LLM_API_FALLBACKS", "http://127.0.0.1:11434")
    assert mod.llm_api_candidates() == ["http://llm:11434", "http://127.0.0.1:11434"]


def test_the_docker_host_alias_is_accepted(monkeypatch):
    monkeypatch.setenv("OPENFIST_LLM_API_FALLBACKS", "http://host.docker.internal:11434/")
    assert "http://host.docker.internal:11434" in mod.llm_api_candidates()


def test_an_internet_fallback_is_refused_and_named(monkeypatch, caplog):
    monkeypatch.setattr(mcpc, "classify_host", lambda url: mcpc.INTERNET)
    monkeypatch.setenv("OPENFIST_LLM_API_FALLBACKS", "http://ollama.example.com:11434")
    with caplog.at_level("WARNING"):
        candidates = mod.llm_api_candidates()
    assert candidates == ["http://llm:11434"]
    assert mod._LLM_ENDPOINT_STATE["refused"] == ["http://ollama.example.com:11434"]
    assert "refused as non-local" in caplog.text


def test_an_unresolvable_fallback_is_refused_fail_closed(monkeypatch):
    # The classifier treats unresolvable as INTERNET; the failover inherits that, and a
    # classifier that raises is treated the same way.
    def boom(url):
        raise RuntimeError("resolver down")
    monkeypatch.setattr(mcpc, "classify_host", boom)
    monkeypatch.setenv("OPENFIST_LLM_API_FALLBACKS", "http://whatever.invalid:11434")
    assert mod.llm_api_candidates() == ["http://llm:11434"]


def test_a_compose_service_name_is_local_without_resolving(monkeypatch):
    monkeypatch.setattr(mcpc, "classify_host", lambda url: mcpc.INTERNET)   # would refuse if consulted
    monkeypatch.setenv("OPENFIST_LLM_API_FALLBACKS", "http://ollama:11434")
    assert "http://ollama:11434" in mod.llm_api_candidates()


def test_the_primary_is_never_gated(monkeypatch):
    monkeypatch.setattr(mcpc, "classify_host", lambda url: mcpc.INTERNET)
    monkeypatch.setenv("OPENFIST_LLM_API", "http://llm-on-the-lan:11434")
    assert mod.llm_api_candidates()[0] == "http://llm-on-the-lan:11434"


def test_duplicates_and_trailing_slashes_collapse(monkeypatch):
    monkeypatch.setenv("OPENFIST_LLM_API_FALLBACKS", "http://llm:11434/, http://127.0.0.1:11434, http://127.0.0.1:11434/")
    assert mod.llm_api_candidates() == ["http://llm:11434", "http://127.0.0.1:11434"]


# --------------------------------------------------------------------------- selection

def test_get_llm_api_is_the_primary_until_a_probe_says_otherwise():
    assert mod.get_llm_api() == "http://llm:11434"


def test_a_selected_endpoint_that_leaves_the_config_is_dropped(monkeypatch):
    mod._LLM_ENDPOINT_STATE["selected"] = "http://127.0.0.1:11434"
    assert mod.get_llm_api() == "http://llm:11434", "a stale selection must not survive a config change"


class _Resp:
    def __init__(self, code):
        self.status_code = code


class _Client:
    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    async def get(self, url, timeout=None):
        self.calls.append(url)
        for prefix, outcome in self.answers.items():
            if url.startswith(prefix):
                if isinstance(outcome, Exception):
                    raise outcome
                return _Resp(outcome)
        raise ConnectionError("no such endpoint")


def _run(coro):
    return asyncio.get_event_loop().run_until_complete(coro) if False else asyncio.run(coro)


def test_resolve_selects_the_first_endpoint_that_answers(monkeypatch):
    monkeypatch.setenv("OPENFIST_LLM_API_FALLBACKS", "http://127.0.0.1:11434")
    client = _Client({"http://llm:11434": ConnectionError("refused"), "http://127.0.0.1:11434": 200})

    async def fake_client():
        return client
    monkeypatch.setattr(mod, "get_shared_http_client", fake_client)
    assert _run(mod.resolve_llm_api(force=True)) == "http://127.0.0.1:11434"
    assert mod.get_llm_api() == "http://127.0.0.1:11434"
    assert mod.llm_endpoint_report()["failed_over"] is True


def test_resolve_prefers_the_primary_when_it_answers(monkeypatch):
    monkeypatch.setenv("OPENFIST_LLM_API_FALLBACKS", "http://127.0.0.1:11434")
    client = _Client({"http://llm:11434": 200, "http://127.0.0.1:11434": 200})

    async def fake_client():
        return client
    monkeypatch.setattr(mod, "get_shared_http_client", fake_client)
    assert _run(mod.resolve_llm_api(force=True)) == "http://llm:11434"
    assert client.calls == ["http://llm:11434/api/tags"], "the fallback must not even be probed"


def test_resolve_keeps_the_primary_when_nothing_answers(monkeypatch):
    monkeypatch.setenv("OPENFIST_LLM_API_FALLBACKS", "http://127.0.0.1:11434")
    client = _Client({})

    async def fake_client():
        return client
    monkeypatch.setattr(mod, "get_shared_http_client", fake_client)
    assert _run(mod.resolve_llm_api(force=True)) == "http://llm:11434"
    assert mod.llm_endpoint_report()["failed_over"] is False


def test_resolve_is_cached_between_probes(monkeypatch):
    client = _Client({"http://llm:11434": 200})

    async def fake_client():
        return client
    monkeypatch.setattr(mod, "get_shared_http_client", fake_client)
    _run(mod.resolve_llm_api(force=True))
    _run(mod.resolve_llm_api())
    _run(mod.resolve_llm_api())
    assert len(client.calls) == 1, "three resolves inside the recheck window must probe once"


def test_a_failover_back_to_primary_happens_on_the_next_forced_probe(monkeypatch):
    monkeypatch.setenv("OPENFIST_LLM_API_FALLBACKS", "http://127.0.0.1:11434")
    down = _Client({"http://llm:11434": ConnectionError("refused"), "http://127.0.0.1:11434": 200})
    up = _Client({"http://llm:11434": 200, "http://127.0.0.1:11434": 200})
    holder = {"c": down}

    async def fake_client():
        return holder["c"]
    monkeypatch.setattr(mod, "get_shared_http_client", fake_client)
    assert _run(mod.resolve_llm_api(force=True)) == "http://127.0.0.1:11434"
    holder["c"] = up
    assert _run(mod.resolve_llm_api(force=True)) == "http://llm:11434", "recovery must return to the primary"


# --------------------------------------------------------------------------- the chat path uses it

def test_every_inference_request_goes_through_get_llm_api():
    """Every /api/chat and /api/generate that carries a PROMPT resolves its endpoint through the
    one selector. The VRAM broker's unload call (`_ollama_unload(base_url, ...)`) addresses the llm
    capability by its manifest URL, not the selector -- that is a known gap under failover (it
    would unload the container's Ollama, not the native one) and is recorded in PLAN.md rather
    than papered over here."""
    import re
    body = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    inference = re.findall(r'client\.post\(f"\{([a-z_()]+)\}/api/(?:chat|generate)", json=body', body)
    assert inference, "no inference posts found; the detection is broken"
    for target in inference:
        assert target == "get_llm_api()", f"an inference call bypasses the selected endpoint: {target}"


def test_both_inference_doors_fail_over():
    body = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    import ast
    tree = ast.parse(body)
    for name in ("ollama_chat", "ollama_generate"):
        fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == name)
        seg = "\n".join(body.split("\n")[fn.lineno - 1:fn.end_lineno])
        assert "_is_connection_failure(exc)" in seg, name
        assert "_openfist_endpoint_failover" in seg, name


def test_ollama_chat_retries_once_on_a_new_endpoint_after_a_connection_failure():
    body = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    start = body.index("async def ollama_chat(")
    fn = body[start:body.index("\nasync def ", start + 10)]
    assert "_is_connection_failure(exc)" in fn
    assert "resolve_llm_api(force=True)" in fn
    assert "_openfist_endpoint_failover" in fn


def test_a_connection_failure_is_recognised_by_type_and_by_text():
    import httpx
    assert mod._is_connection_failure(httpx.ConnectError("x"))
    assert mod._is_connection_failure(RuntimeError("Connection refused by host"))
    assert not mod._is_connection_failure(ValueError("invalid keep_alive duration"))


def test_health_reports_the_endpoint_state():
    body = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    start = body.index("async def health()")
    assert '"llm_endpoint": llm_endpoint_report()' in body[start:start + 6000]


# --------------------------------------------------------------------------- runtime mode

def test_runtime_mode_honours_an_explicit_declaration(monkeypatch):
    monkeypatch.setenv("OPENFIST_RUNTIME_MODE", "native")
    assert mod.runtime_mode() == "native"
    monkeypatch.setenv("OPENFIST_RUNTIME_MODE", "CONTAINER")
    assert mod.runtime_mode() == "container"


def test_runtime_mode_is_detected_from_the_docker_marker(monkeypatch, tmp_path):
    # 11bp: the marker is a module constant pointed at a temp file, not a monkeypatched
    # Path.exists keyed on str(path) -- that comparison is "\\.dockerenv" on Windows.
    monkeypatch.delenv("OPENFIST_RUNTIME_MODE", raising=False)
    marker = tmp_path / ".dockerenv"
    marker.write_text("")
    monkeypatch.setattr(llm_endpoints, "DOCKER_MARKER", marker)
    assert mod.runtime_mode() == "container"


def test_runtime_mode_defaults_to_native_outside_docker(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENFIST_RUNTIME_MODE", raising=False)
    monkeypatch.setattr(llm_endpoints, "DOCKER_MARKER", tmp_path / ".dockerenv")
    assert mod.runtime_mode() == "native"


def test_docker_marker_is_the_real_one(monkeypatch):
    # The constant exists for tests; production must still look at Docker's actual marker.
    assert llm_endpoints.DOCKER_MARKER.as_posix() == "/.dockerenv"


def test_a_bad_declaration_falls_back_to_detection(monkeypatch):
    monkeypatch.setenv("OPENFIST_RUNTIME_MODE", "sideways")
    assert mod.runtime_mode() in ("container", "native")


def test_health_reports_runtime_mode():
    body = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    start = body.index("async def health()")
    assert '"runtime_mode": runtime_mode()' in body[start:start + 6000]
