"""LU3 (d2): the Ollama-shaped front for a llama-server model (scripts/engines_face.py). Offline: no server, no card."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import engines_face as ef  # noqa: E402

TAG = "lu3-qwen4-35b-a3b-ud-q4_k_m:latest"


class FakeBackend:
    def __init__(self, answer=None):
        self.up = False
        self.starts = 0
        self.stops = 0
        self.bodies = []
        self.answer = answer or {"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
                                 "usage": {"prompt_tokens": 12, "completion_tokens": 3},
                                 "timings": {"prompt_ms": 20.0, "predicted_ms": 30.0}}

    def running(self):
        return self.up

    def start(self):
        self.up = True
        self.starts += 1

    def stop(self):
        self.up = False
        self.stops += 1

    def chat(self, body):
        self.bodies.append(body)
        return self.answer


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def make(card=True, upstream_models=None):
    calls = []
    freed = []

    def upstream(method, path, raw):
        calls.append((method, path, raw))
        if path in ("/api/ps", "/api/tags"):
            return 200, "application/json", json.dumps({"models": upstream_models or []}).encode()
        return 200, "application/json", b'{"from":"ollama"}'

    clock = Clock()
    backend = FakeBackend()
    given = []

    def free():
        freed.append(1)
        return [{"model": "gemma4:26b", "keep": -1}]
    face = ef.Face(TAG, 21_000_000_000, backend, upstream, card_free=lambda: card, free_card=free,
                   log=lambda s: None, idle_seconds=60, clock=clock, give_back=given.extend)
    face.given = given
    return face, backend, calls, freed, clock


def post(face, path, body):
    status, _ctype, data = face.handle("POST", path, json.dumps(body).encode())
    return status, json.loads(data)


def test_chat_for_the_tag_goes_to_llama_server_translated_and_back_in_ollamas_shape():
    face, backend, calls, freed, _ = make()
    status, out = post(face, "/api/chat", {
        "model": "lu3-qwen4-35b-a3b-ud-q4_k_m", "messages": [{"role": "user", "content": "plan"}], "stream": False,
        "options": {"temperature": 0.1, "num_predict": 200, "num_ctx": 16384, "seed": 7},
        "format": {"type": "object"}, "think": False, "keep_alive": "30m"})
    assert status == 200 and calls == [] and freed == [1] and backend.starts == 1
    sent = backend.bodies[0]
    assert sent["messages"] == [{"role": "user", "content": "plan"}] and sent["max_tokens"] == 200
    assert sent["temperature"] == 0.1 and sent["seed"] == 7 and "num_ctx" not in sent
    assert sent["response_format"] == {"type": "json_schema", "json_schema": {"name": "answer", "schema": {"type": "object"}}}
    assert sent["chat_template_kwargs"] == {"enable_thinking": False}
    assert out["message"] == {"role": "assistant", "content": "hi"} and out["done"] is True
    assert out["prompt_eval_count"] == 12 and out["eval_count"] == 3 and out["eval_duration"] == 30_000_000
    assert out["model"] == TAG


def test_generate_becomes_a_system_and_user_message_and_answers_in_response():
    face, backend, _, _, _ = make()
    status, out = post(face, "/api/generate", {"model": TAG, "prompt": "p", "system": "s", "format": "json"})
    assert status == 200 and out["response"] == "hi"
    assert backend.bodies[0]["messages"] == [{"role": "system", "content": "s"}, {"role": "user", "content": "p"}]
    assert backend.bodies[0]["response_format"] == {"type": "json_object"}


def test_logprobs_are_asked_for_and_come_back_as_ollamas_list():
    face, backend, _, _, _ = make()
    backend.answer = {"choices": [{"message": {"content": "PASS"}, "finish_reason": "stop", "logprobs": {"content": [
        {"token": "PASS", "logprob": -0.1, "top_logprobs": [{"token": "PASS", "logprob": -0.1},
                                                             {"token": "FAIL", "logprob": -2.4}]}]}}]}
    _, out = post(face, "/api/chat", {"model": TAG, "messages": [{"role": "user", "content": "v"}],
                                      "logprobs": True, "top_logprobs": 5})
    assert backend.bodies[0]["logprobs"] is True and backend.bodies[0]["top_logprobs"] == 5
    assert out["logprobs"][0]["top_logprobs"][1] == {"token": "FAIL", "logprob": -2.4}


def test_the_card_his_means_503_and_nothing_started():
    face, backend, _, freed, _ = make(card=False)
    status, out = post(face, "/api/chat", {"model": TAG, "messages": [{"role": "user", "content": "x"}]})
    assert status == 503 and backend.starts == 0 and freed == [] and "card" in out["error"]


def test_keep_alive_zero_for_the_tag_stops_llama_server_and_never_starts_it():
    face, backend, _, _, _ = make()
    post(face, "/api/chat", {"model": TAG, "messages": [{"role": "user", "content": "x"}]})
    status, out = post(face, "/api/generate", {"model": TAG, "keep_alive": 0})
    assert status == 200 and out["done_reason"] == "unload" and not backend.up and backend.stops == 1
    post(face, "/api/generate", {"model": TAG, "keep_alive": 0})
    assert backend.starts == 1


def test_another_models_call_stops_llama_server_first_and_passes_through_unchanged():
    face, backend, calls, _, _ = make()
    post(face, "/api/chat", {"model": TAG, "messages": [{"role": "user", "content": "x"}]})
    raw = {"model": "gemma4:26b", "prompt": "hello", "stream": False}
    status, out = post(face, "/api/generate", raw)
    assert status == 200 and out == {"from": "ollama"} and not backend.up
    assert calls == [("POST", "/api/generate", json.dumps(raw).encode())]


def test_an_unload_of_another_model_leaves_llama_server_running():
    face, backend, _, _, _ = make()
    post(face, "/api/chat", {"model": TAG, "messages": [{"role": "user", "content": "x"}]})
    post(face, "/api/generate", {"model": "gemma4:26b", "keep_alive": 0})
    assert backend.up


def test_tags_always_list_the_tag_and_ps_only_while_it_holds_the_card():
    face, backend, _, _, _ = make(upstream_models=[{"name": "gemma4:26b"}])
    tags = json.loads(face.handle("GET", "/api/tags", b"")[2])
    assert [m["name"] for m in tags["models"]] == ["gemma4:26b", TAG]
    assert [m["name"] for m in json.loads(face.handle("GET", "/api/ps", b"")[2])["models"]] == ["gemma4:26b"]
    post(face, "/api/generate", {"model": TAG})   # warm-up: loads, answers nothing
    ps = json.loads(face.handle("GET", "/api/ps", b"")[2])["models"]
    assert ps[-1]["name"] == TAG and ps[-1]["size_vram"] == 21_000_000_000 and backend.bodies == []


def test_idle_stops_it_and_use_keeps_it():
    face, backend, _, _, clock = make()
    post(face, "/api/chat", {"model": TAG, "messages": [{"role": "user", "content": "x"}]})
    clock.t += 30
    face.tick()
    assert backend.up
    clock.t += 61
    face.tick()
    assert not backend.up


def test_a_failed_llama_server_call_is_a_502_the_service_reads():
    face, backend, _, _, _ = make()

    def boom(_body):
        raise OSError("connection reset")
    backend.chat = boom
    status, out = post(face, "/api/chat", {"model": TAG, "messages": [{"role": "user", "content": "x"}]})
    assert status == 502 and "connection reset" in out["error"]


def test_other_paths_pass_through():
    face, _, calls, _, _ = make()
    assert face.handle("POST", "/api/pull", b'{"name":"x"}')[0] == 200
    assert calls == [("POST", "/api/pull", b'{"name":"x"}')]


@pytest.mark.parametrize("url", ["http://192.168.1.5:11434", "http://example.com:11434", "http://llm:11434"])
def test_the_upstream_is_loopback_or_nothing(url):
    with pytest.raises(ValueError):
        ef.loopback_only(url)
    assert ef.loopback_only("http://127.0.0.1:11434/") == "http://127.0.0.1:11434"


def test_same_tag_reads_latest_as_the_bare_name():
    assert ef.same_tag("lu3-x", "lu3-x:latest") and not ef.same_tag("", "lu3-x:latest")
    assert not ef.same_tag("gemma4:26b", "lu3-x:latest")


def test_serve_refuses_a_port_already_in_use(monkeypatch, tmp_path):
    import engines
    monkeypatch.setattr(engines, "status", lambda m, h=None: {"models": {"m": True}})
    manifest = {"engines": {"e": {"version": "1", "server": "s.exe"}},
                "models": {"m": {"engine": "e", "files": [{"path": "m.gguf", "size": 1}]}}}
    monkeypatch.setattr(engines, "engine_dir", lambda home, n, e: tmp_path)
    (tmp_path / "s.exe").write_text("")
    monkeypatch.setattr(engines, "port_taken", lambda p: p == engines.BACKEND_PORT)
    with pytest.raises(engines.EngineError, match="already in use"):
        engines.serve(manifest, "m", home=tmp_path)


def test_what_it_took_goes_back_on_unload_and_idle_but_not_to_make_room_for_another_model():
    face, _, _, _, clock = make()
    post(face, "/api/chat", {"model": TAG, "messages": [{"role": "user", "content": "x"}]})
    post(face, "/api/generate", {"model": TAG, "keep_alive": 0})
    assert face.given == [{"model": "gemma4:26b", "keep": -1}]
    post(face, "/api/chat", {"model": TAG, "messages": [{"role": "user", "content": "x"}]})
    clock.t += 61
    face.tick()
    assert len(face.given) == 2
    post(face, "/api/chat", {"model": TAG, "messages": [{"role": "user", "content": "x"}]})
    post(face, "/api/generate", {"model": "qwen3:4b", "prompt": "hi"})
    assert len(face.given) == 2


def test_a_model_behind_the_front_thinks_only_when_asked():
    assert ef.to_openai("/api/chat", {"messages": []})["chat_template_kwargs"] == {"enable_thinking": False}
    assert "chat_template_kwargs" not in ef.to_openai("/api/chat", {"messages": [], "think": True})
