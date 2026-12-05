"""Unloading the LLM has to be confirmed, and confirming it has to survive a slow release.

Ollama has no /unload endpoint: a model lets go when a request sets keep_alive to 0. The
broker's standing rule is that an unload which did not happen is never reported as room
made -- so the unload is verified by reading /api/ps back.

Measured on the real box 2026-09-05: the read-back immediately after the POST still listed
the model, and the unload reported failure for an unload that had actually worked. One
second later the card was clear. A false negative is the safe direction to fail, but it is
still a wrong answer about the hardware, and it would have made the LLM look unevictable on
the very day it stopped being pinned.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "openfist-service"))

import openfist_main as m  # noqa: E402


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200
        self.text = ""

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class FakeOllama:
    """Lists `model` until `clears_after` read-backs have gone by."""

    def __init__(self, model="gemma4:latest", clears_after=0, never_clears=False):
        self.model = model
        self.clears_after = clears_after
        self.never_clears = never_clears
        self.reads = 0
        self.unload_posts = []

    def get(self, url):
        assert url.endswith("/api/ps")
        self.reads += 1
        loaded = self.never_clears or (self.unload_posts == [] or self.reads <= self.clears_after + 1)
        if self.never_clears:
            loaded = True
        elif self.unload_posts:
            loaded = self.reads <= self.clears_after + 1
        return FakeResponse({"models": [{"model": self.model}] if loaded else []})

    def post(self, url, json=None):
        assert url.endswith("/api/generate")
        assert json["keep_alive"] == 0
        self.unload_posts.append(json["model"])
        return FakeResponse({})


def test_an_already_empty_card_needs_no_unload():
    client = FakeOllama()
    client.get = lambda url: FakeResponse({"models": []})
    assert m._ollama_unload("http://llm:11434", client) is True


def test_a_release_that_takes_a_moment_is_still_a_release():
    """The exact false negative measured on the box: cleared on the second read-back."""
    client = FakeOllama(clears_after=1)
    assert m._ollama_unload("http://llm:11434", client) is True
    assert client.unload_posts == ["gemma4:latest"]


def test_the_unload_is_sent_with_keep_alive_zero():
    client = FakeOllama(clears_after=0)
    m._ollama_unload("http://llm:11434", client)
    assert client.unload_posts == ["gemma4:latest"]


def test_a_model_that_never_lets_go_is_reported_as_a_failure(monkeypatch):
    """The broker must not be told room was made. A refusal beats a corrupt decision."""
    monkeypatch.setattr(m, "OLLAMA_UNLOAD_CONFIRM_SECONDS", 0.4)
    client = FakeOllama(never_clears=True)
    assert m._ollama_unload("http://llm:11434", client) is False


def test_the_confirmation_is_bounded(monkeypatch):
    """An unbounded wait here would hang the broker, and through it every image request."""
    monkeypatch.setattr(m, "OLLAMA_UNLOAD_CONFIRM_SECONDS", 0.3)
    client = FakeOllama(never_clears=True)
    import time as _time
    started = _time.monotonic()
    m._ollama_unload("http://llm:11434", client)
    assert _time.monotonic() - started < 5.0


def test_the_broker_dispatches_ollama_shaped_capabilities_to_this_path():
    """A bare POST to /api/generate with no body does not unload anything."""
    import ast
    source = (Path(__file__).resolve().parents[1] / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    func = next(n for n in ast.walk(ast.parse(source))
                if isinstance(n, ast.FunctionDef) and n.name == "_broker_unload")
    body = ast.get_source_segment(source, func)
    assert "_ollama_unload" in body
    # Selected by the manifest's declared unload_style, not inferred from api.shape.
    # Inferring worked and told a reader nothing; ACE-Step then needed a third style
    # ("process") that no api.shape could have implied.
    assert 'style == "ollama"' in body


def test_after_a_failover_the_llm_is_unloaded_where_it_runs(monkeypatch):
    """11fk.3 (PLAN §10s's open item): the broker unloaded the manifest's endpoint while the model ran on the fallback
    the service had failed over to, so the card was never freed. It now unloads the endpoint in use."""
    import json
    import capability_registry
    llm = capability_registry.parse_manifest(json.loads((Path(__file__).resolve().parents[1] / "capabilities" / "llm.json").read_text(encoding="utf-8")), "llm.json")
    monkeypatch.setattr(m, "CAPABILITY_MANIFESTS", {"llm": llm})
    seen = []
    monkeypatch.setattr(m, "_ollama_unload", lambda base, client: seen.append(base) or True)
    monkeypatch.setattr(m, "get_llm_api", lambda: "http://192.168.1.10:11434")
    assert m._broker_unload("llm") is True and seen == ["http://192.168.1.10:11434"]
    monkeypatch.setattr(m, "get_llm_api", lambda: "")
    m._broker_unload("llm")
    assert seen[-1] and seen[-1] != "", "with no endpoint chosen yet, the manifest's own address"
