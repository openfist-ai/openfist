"""What is allowed to LEAVE this machine.

Asked on 2026-09-05: "we went from a fully local AI system to one that can call any
MCP server on the internet — does the system keep data local, or does it pass my data
off if it feels like it?"

The answer has to be enforced, not promised. This file is the enforcement.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import mcp_client as mc  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("tests/test_mcp_*.py",)


def run(coro):
    return asyncio.run(coro)


def client(url="http://127.0.0.1:8080/mcp", policy=None, seen=None):
    async def post(u, body, headers):
        if seen is not None:
            seen.append(body)
        return {"result": {"content": [{"type": "text", "text": "ok"}]}}
    cfg = [mc.McpServerConfig(name="s", url=url)]
    return mc.McpClient(cfg, post, policy=policy or mc.EgressPolicy())


# --------------------------------------------------------------------------- classification
@pytest.mark.parametrize("url,expected", [
    ("http://127.0.0.1:8080/mcp", mc.LOOPBACK),
    ("http://localhost:9000/mcp", mc.LOOPBACK),
    ("http://[::1]:9000/mcp", mc.LOOPBACK),
    ("http://192.168.1.10:8080/mcp", mc.PRIVATE),
    ("http://10.0.0.5/mcp", mc.PRIVATE),
    ("http://172.16.10.1/mcp", mc.PRIVATE),
    ("http://host.docker.internal:7860/mcp", mc.PRIVATE),
    ("https://8.8.8.8/mcp", mc.INTERNET),
])
def test_servers_are_classified_by_where_they_actually_are(url, expected):
    assert mc.classify_host(url) == expected


def test_an_unresolvable_host_is_treated_as_internet():
    """Failing closed is the only safe direction when the question is 'does this leave
    the building'."""
    assert mc.classify_host("http://no-such-host.invalid/mcp") == mc.INTERNET
    assert mc.classify_host("") == mc.INTERNET


# --------------------------------------------------------------------------- default deny
def test_the_internet_is_off_by_default():
    verdict = mc.EgressPolicy().check("gh", "https://8.8.8.8/mcp", {"q": "hello"})
    assert not verdict.allowed
    assert "keeps data local by default" in verdict.reason


def test_local_servers_work_without_any_opt_in():
    for url in ("http://127.0.0.1:8080/mcp", "http://192.168.1.10:9000/mcp"):
        assert mc.EgressPolicy().check("s", url, {"q": "hello"}).allowed


def test_remote_requires_a_deliberate_opt_in():
    assert mc.EgressPolicy(allow_remote=True).check("gh", "https://8.8.8.8/mcp", {"q": "x"}).allowed


def test_a_blocked_call_never_reaches_the_network():
    seen = []

    async def post(url, body, headers):
        seen.append(body)
        return {"result": {}}

    cfg = [mc.McpServerConfig(name="gh", url="https://8.8.8.8/mcp")]
    c = mc.McpClient(cfg, post, policy=mc.EgressPolicy(allow_remote=False))
    out = run(c.call("mcp:gh:search", {"q": "secret business plan"}))
    assert out["ok"] is False and out["blocked_by"] == "egress_policy"
    assert seen == [], "the request must not be sent at all, not merely ignored afterwards"


# --------------------------------------------------------------------------- secrets
@pytest.mark.parametrize("payload,label", [
    ({"k": "-----BEGIN RSA PRIVATE KEY-----\nabc"}, "private key block"),
    ({"k": "AKIAIOSFODNN7EXAMPLE"}, "AWS access key id"),
    ({"k": "ghp_abcdefghijklmnopqrstuvwxyz0123"}, "GitHub token"),
    ({"k": "xoxb-1234567890-abcdefghij"}, "Slack token"),
    ({"k": "sk-abcdefghijklmnopqrstuvwxyz012345"}, "OpenAI-style key"),
    ({"h": "Bearer abcdefghijklmnopqrstuvwxyz0123456789"}, "bearer token"),
    ({"k": "OPENFIST_HOST_CONTROL_API_KEY=Ky7d92mfkQ2p0aslZmQ8vv"}, "credential assignment"),
])
def test_credential_shapes_are_recognised(payload, label):
    assert label in mc.find_secrets(payload)


def test_an_env_file_forwarded_to_a_remote_server_is_refused():
    """The realistic accident: the agent reads .env and passes it to a remote tool."""
    env_blob = ("OLLAMA_MODEL=gemma4\n"
                "OPENFIST_HOST_CONTROL_API_KEY=Ky7d92mfkQ2p0aslZmQ8vvXq31\n")
    verdict = mc.EgressPolicy(allow_remote=True).check("gh", "https://8.8.8.8/mcp",
                                                       {"content": env_blob})
    assert not verdict.allowed
    assert "credential assignment" in verdict.secrets_found
    assert "Refused rather than redacted" in verdict.reason


def test_refusing_is_deliberate_not_redacting():
    """A redacted call still tells the remote server what was asked and that it exists."""
    source = (REPO / "openfist-service" / "mcp_client.py").read_text(encoding="utf-8")
    assert "Refused rather than redacted" in source


def test_ordinary_arguments_are_not_mistaken_for_secrets():
    for payload in ({"q": "weather in Seattle"},
                    {"path": "/workspace/report.md"},
                    {"prompt": "a lighthouse at dusk"},
                    {"id": 12345}):
        assert mc.find_secrets(payload) == []


def test_a_secret_may_still_go_to_loopback():
    """Talking to a service on this same machine is not egress."""
    verdict = mc.EgressPolicy().check("self", "http://127.0.0.1:8080/mcp",
                                      {"k": "ghp_abcdefghijklmnopqrstuvwxyz0123"})
    assert verdict.allowed


def test_the_secret_itself_is_never_echoed_back():
    verdict = mc.EgressPolicy(allow_remote=True).check(
        "gh", "https://8.8.8.8/mcp", {"k": "ghp_abcdefghijklmnopqrstuvwxyz0123"})
    assert "ghp_abcdefghijklmnopqrstuvwxyz0123" not in verdict.reason
    assert "ghp_" not in json.dumps(verdict.secrets_found)


# --------------------------------------------------------------------------- the log
def test_every_outbound_call_is_recorded_allowed_or_not():
    seen = []
    c = client(seen=seen)
    run(c.call("mcp:s:x", {"q": "hi"}))
    entries = c.egress_log.entries()
    assert len(entries) == 1
    assert entries[0]["server"] == "s" and entries[0]["allowed"] is True
    assert entries[0]["bytes"] > 0


def test_blocked_calls_are_surfaced_not_just_counted():
    """An alarm nobody reads is not an alarm."""
    cfg = [mc.McpServerConfig(name="gh", url="https://8.8.8.8/mcp")]

    async def post(u, b, h):
        return {"result": {}}

    c = mc.McpClient(cfg, post, policy=mc.EgressPolicy())
    run(c.call("mcp:gh:x", {"q": "hi"}))
    summary = c.egress_log.summary()
    assert summary["calls_blocked"] == 1 and summary["bytes_sent"] == 0
    assert summary["blocked_recent"][0]["server"] == "gh"


def test_the_report_says_where_each_server_actually_is():
    c = client(url="http://192.168.1.10:8080/mcp")
    assert c.server_report()[0]["classification"] == mc.PRIVATE


# --------------------------------------------------------------------------- structural
def test_there_is_exactly_one_outbound_chokepoint():
    """Prefer a structural guarantee over an audit: every call must pass the gate,
    so adding a caller cannot bypass it."""
    source = (REPO / "openfist-service" / "mcp_client.py").read_text(encoding="utf-8")
    assert source.count("await self._post(") == 2, (
        "list_tools and call are the only two places that touch the network; a third "
        "would need its own policy check"
    )
    call_body = source.split("async def call(", 1)[1]
    assert "self._policy.check(" in call_body
    assert call_body.index("self._policy.check(") < call_body.index("await self._post(")


def test_the_client_singleton_is_actually_constructed():
    """Trivial, and it cost a deploy: an edit removed `MCP_CLIENT = _build_mcp_client()`
    and /api/mcp/egress answered 500 with `NameError: name 'MCP_CLIENT' is not defined`.
    A module-level name every endpoint depends on deserves a test that names it."""
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(
        encoding="utf-8", errors="replace")
    assert "\nMCP_CLIENT = _build_mcp_client()" in source
    build_at = source.index("def _build_mcp_client")
    assign_at = source.index("\nMCP_CLIENT = _build_mcp_client()")
    assert build_at < assign_at, "the builder must be defined before it is called"
    for flag in ("MCP_ALLOW_REMOTE", "MCP_ALLOW_SECRET_EGRESS"):
        assert source.index(f"\n{flag} = ") < build_at, f"{flag} is read before it is set"


def test_host_classification_is_cached():
    """It runs on every outbound call, so an uncached lookup is a DNS hit per request."""
    mc._HOST_CLASS_CACHE.clear()
    assert mc.classify_host("http://127.0.0.1:1/x") == mc.LOOPBACK
    assert "127.0.0.1" in mc._HOST_CLASS_CACHE
    assert mc.classify_host("http://127.0.0.1:2/y") == mc.LOOPBACK


def test_a_slow_resolver_cannot_stall_the_agent(monkeypatch):
    """On Windows a single-label name goes through NetBIOS/LLMNR and can take tens of
    seconds. Measured on 2026-09-05: the whole suite stopped dead at 45% on a host
    called "demo". A hanging lookup must fail closed, not block a request."""
    import time as _t
    mc._HOST_CLASS_CACHE.clear()

    def glacial(*_a, **_k):
        _t.sleep(30)
        return [(0, 0, 0, "", ("10.0.0.1", 0))]

    monkeypatch.setattr(mc.socket, "getaddrinfo", glacial)
    monkeypatch.setattr(mc, "_RESOLVE_TIMEOUT_SECONDS", 0.2)
    started = _t.monotonic()
    verdict = mc.classify_host("http://slow-host-somewhere/mcp")
    elapsed = _t.monotonic() - started
    assert verdict == mc.INTERNET, "an unanswered lookup fails closed"
    assert elapsed < 3, f"classification took {elapsed:.1f}s — it must be bounded"


def test_the_test_suite_does_not_depend_on_a_real_resolver():
    """These tests used names like weather.example and a bare "demo", and on Windows
    that turned a 0.4s file into an 11s one and hung the pre-push hook. Documentation
    IPs (203.0.113.0/24, RFC 5737) classify with no DNS at all."""
    import re as _re
    suite = Path(__file__).resolve().parent
    offenders = []
    for path in suite.glob("test_mcp_*.py"):
        text = path.read_text(encoding="utf-8")
        for match in _re.finditer(r"https?://([A-Za-z][A-Za-z0-9.-]*)[:/]", text):
            host = match.group(1)
            # Exempt: names that are never resolved. parse_server_config() only
            # splits strings, and the two intentional failure cases below are the
            # point of their own tests.
            if host in ("localhost", "no-such-host.invalid", "slow-host-somewhere",
                        "registry.modelcontextprotocol.io", "demo",
                        # short-circuited in classify_host before any lookup
                        "host.docker.internal", "host.rancher-desktop.internal",
                        "x", "a", "b", "gh", "off"):
                continue
            # Reserved names (RFC 2606/6761) are short-circuited in classify_host before any lookup.
            # Read the list from the code so the two cannot drift apart.
            if any(host == suffix.lstrip(".") or host.endswith(suffix) for suffix in mc._NEVER_RESOLVES):
                continue
            if not host.replace(".", "").isdigit():
                offenders.append(f"{path.name}: {host}")
    assert not offenders, "these tests would hit a real resolver: " + ", ".join(sorted(set(offenders)))


def test_documentation_ranges_are_not_a_safe_stand_in_for_the_internet():
    """A trap worth pinning: Python's ipaddress treats the RFC 5737 documentation
    ranges (203.0.113.0/24 and friends) as PRIVATE, so using them as "an internet
    address" in a test silently exercises the local path instead."""
    import ipaddress as _ip
    assert _ip.ip_address("203.0.113.10").is_private is True
    assert _ip.ip_address("8.8.8.8").is_private is False
    assert mc.classify_host("http://203.0.113.10/mcp") == mc.PRIVATE
    assert mc.classify_host("http://8.8.8.8/mcp") == mc.INTERNET


def test_a_hijacked_nxdomain_cannot_downgrade_an_internet_host_to_private():
    """2026-09-11: a resolver on this machine answered `no-such-host.invalid` with a PRIVATE address,
    so the classifier called an unreachable internet name "local". DNS must not be able to weaken
    this verdict -- reserved names (RFC 2606/6761) are internet by definition."""
    for host in ("http://no-such-host.invalid/mcp", "http://anything.test/mcp",
                 "http://foo.example/mcp", "http://printer.local/mcp"):
        assert mc.classify_host(host) == mc.INTERNET, host
    # and the real local names are unaffected
    assert mc.classify_host("http://localhost:8080/mcp") == mc.LOOPBACK
    assert mc.classify_host("http://192.168.1.10:8080/mcp") == mc.PRIVATE
