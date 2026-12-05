"""11db -- never load a model to save a token. Alex, 2026-10-02: "reimagined the performance to increase local
performance and efficiency on executing actions ... without sacrificing quality."

Logs first: 2,240 model calls said 95% of a typical run's model time was LOADING (verdict votes on a fast model that
never answered in eight tokens, escalation to the main model, the two evicting each other, cold 60-85 s loads).
"""
import asyncio
import io
import json
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import model_residency as MR  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()


class _Resp:
    def __init__(self, data, status=200):
        self._data, self.status_code = data, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._data


class _Client:
    def __init__(self, loaded, fail=False):
        self.loaded, self.fail, self.gets, self.posts = loaded, fail, 0, []

    async def get(self, url, timeout=None):
        self.gets += 1
        if self.fail:
            raise ConnectionError("down")
        return _Resp({"models": [{"model": m, "size_vram": vram} for m, vram in self.loaded]})

    async def post(self, url, json=None, timeout=None):
        self.posts.append((url, json))
        if self.fail:
            raise ConnectionError("down")
        return _Resp({"done": True})


def _get(client):
    async def get_client():
        return client
    return get_client


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    MR._PS.update({"at": 0.0, "models": [], "error": ""})
    MR._WARM.update({"started_at": 0.0, "done": [], "errors": {}})
    MR._WARM.pop("skipped", None)
    for k in ("OPENFIST_LLM_RESIDENT_FIRST", "OPENFIST_LLM_PIN_MAIN_MODEL", "OPENFIST_LLM_WARM_ON_START"):
        monkeypatch.delenv(k, raising=False)
    yield


# ----------------------------------------------------------------------------- resident first
def test_a_short_call_goes_to_the_model_on_the_card_and_never_pays_a_load():
    both = _Client([("gemma4:latest", 10_000_000_000), ("qwen3:4b", 3_700_000_000)])
    assert asyncio.run(MR.pick("qwen3:4b", "gemma4", _get(both), "http://llm:11434")) == ("qwen3:4b", "resident")
    only_main = _Client([("gemma4:latest", 10_000_000_000)])
    MR._PS["at"] = 0.0
    model, why = asyncio.run(MR.pick("qwen3:4b", "gemma4", _get(only_main), "http://llm:11434"))
    assert model == "gemma4" and "resident-first" in why and "never pays a model load" in why
    # on the CPU is not on the card
    cpu = _Client([("gemma4:latest", 10_000_000_000), ("qwen3:4b", 0)])
    MR._PS["at"] = 0.0
    assert asyncio.run(MR.pick("qwen3:4b", "gemma4", _get(cpu), "http://llm:11434"))[0] == "gemma4"
    # neither loaded: as configured (the fast one is the cheaper load)
    nothing = _Client([])
    MR._PS["at"] = 0.0
    assert asyncio.run(MR.pick("qwen3:4b", "gemma4", _get(nothing), "http://llm:11434")) == ("qwen3:4b", "neither loaded; as configured")
    # no fast model: the main one, no probe
    assert asyncio.run(MR.pick("", "gemma4", _get(nothing), "x")) == ("gemma4", "no fast model configured")
    assert asyncio.run(MR.pick("gemma4", "gemma4:latest", _get(nothing), "x")) == ("gemma4", "as configured")


def test_the_probe_is_cached_for_a_burst_and_a_failed_probe_answers_the_last_known_list(monkeypatch):
    c = _Client([("gemma4:latest", 1)])
    for _ in range(5):
        asyncio.run(MR.pick("qwen3:4b", "gemma4", _get(c), "x"))
    assert c.gets == 1
    down = _Client([], fail=True)
    MR._PS["at"] = 0.0
    model, _ = asyncio.run(MR.pick("qwen3:4b", "gemma4", _get(down), "x"))
    assert model == "gemma4" and MR._PS["error"] == "down"   # the last known list (gemma4 resident) still answers
    monkeypatch.setenv("OPENFIST_LLM_RESIDENT_FIRST", "false")
    assert asyncio.run(MR.pick("qwen3:4b", "gemma4", _get(c), "x")) == ("qwen3:4b", "as configured")


# ----------------------------------------------------------------------------- the main model stays
def test_the_main_model_is_pinned_with_the_number_minus_one_and_the_others_keep_the_default(monkeypatch):
    assert MR.keep_alive_for("gemma4:latest", "gemma4", "30m") == -1
    assert isinstance(MR.keep_alive_for("gemma4", "gemma4", "30m"), int)   # a JSON number, never the string "-1" (2026-09-05)
    assert MR.keep_alive_for("qwen3:4b", "gemma4", "30m") == "30m"
    assert MR.keep_alive_for("", "gemma4", "30m") == "30m"
    monkeypatch.setenv("OPENFIST_LLM_PIN_MAIN_MODEL", "false")
    assert MR.keep_alive_for("gemma4", "gemma4", "30m") == "30m"


def test_warm_on_start_loads_main_then_fast_through_the_room_check_and_never_raises(monkeypatch):
    c = _Client([])
    room, slept = [], []

    async def ensure_room(name):
        room.append(name)

    async def sleep(s):
        slept.append(s)
    out = asyncio.run(MR.warm_on_start(_get(c), "http://llm:11434", ["gemma4", "qwen3:4b", "gemma4:latest", ""], lambda m: -1 if m == "gemma4" else "30m", ensure_room, sleep=sleep,
                                       options={"num_ctx": 8192, "num_gpu": 999}))
    assert out["done"] == ["gemma4", "qwen3:4b"] and out["errors"] == {} and room == ["gemma4", "qwen3:4b"] and slept == [5.0]
    # the SAME runner options as the real calls: a model loaded at another context size is reloaded by Ollama (live 2026-10-02)
    # 11dl: and the main model reads one real-sized prompt (num_predict 1, same options) before the owner's first question does
    prime = {"model": "gemma4", "keep_alive": -1, "prompt": MR.PRIME_PROMPT, "stream": False, "options": {"num_ctx": 8192, "num_gpu": 999, "num_predict": 1}}
    assert c.posts == [("http://llm:11434/api/generate", {"model": "gemma4", "keep_alive": -1, "options": {"num_ctx": 8192, "num_gpu": 999}}),
                       ("http://llm:11434/api/generate", prime),
                       ("http://llm:11434/api/generate", {"model": "qwen3:4b", "keep_alive": "30m", "options": {"num_ctx": 8192, "num_gpu": 999}})]
    assert len(MR.PRIME_PROMPT) > 5000 and out["primed_seconds"] >= 0
    assert MR._PS["at"] == 0.0   # the next pick probes afresh
    down = _Client([], fail=True)
    out = asyncio.run(MR.warm_on_start(_get(down), "x", ["gemma4"], lambda m: -1, None, delay_seconds=0))
    assert out["done"] == [] and out["errors"] == {"gemma4": "down"}
    monkeypatch.setenv("OPENFIST_LLM_WARM_ON_START", "0")
    out = asyncio.run(MR.warm_on_start(_get(c), "x", ["gemma4"], lambda m: -1))
    assert "skipped" in out and len(c.posts) == 3
    rep = MR.report()
    assert set(rep) == {"resident_first", "pin_main_model", "warm_on_start", "resident", "probed_at", "probe_error", "warm", "gpu_lent_to"} and rep["warm_on_start"] is False


# ----------------------------------------------------------------------------- a verdict is a verdict
def test_the_verdict_is_a_structured_output_the_reader_still_understands():
    assert MR.VERDICT_FORMAT["properties"]["verdict"]["enum"] == ["PASS", "FAIL"] and MR.VERDICT_FORMAT["required"] == ["verdict"]
    assert re.search(r"\b(PASS|FAIL)\b", json.dumps({"verdict": "PASS"})).group(1) == "PASS"   # read_verdict_word's regex
    assert '"_format": model_residency.VERDICT_FORMAT' in MAIN and '"verdict":        {"num_predict": 16' in MAIN


# ----------------------------------------------------------------------------- wired at the right places
def test_the_service_applies_the_three_rules_where_the_time_was_going():
    assert "import model_residency\n" in MAIN
    # the verdict picks the resident model BEFORE the votes, with the escalation model known
    v = MAIN[MAIN.index("async def verify_agent_completion("):]
    v = v[:v.index("pass_votes = votes.count")]
    assert v.index("verifier_model, _why = await model_residency.pick(verifier_model, escalation_model, get_shared_http_client, get_llm_api())") < v.index("for _sample_index in range(samples):")
    assert v.count("escalation_model = str(os.getenv(\"OPENFIST_AGENT_PLANNING_MODEL\"") == 1
    # the cascade draft never comes from a model that is not on the card
    assert "_draft_model = (await model_residency.pick(fast_model, planning_model, get_shared_http_client, get_llm_api()))[0] if fast_model else \"\"" in MAIN
    assert "if fast_model and _draft_model == fast_model and DEFAULT_AGENT_STEP_CASCADE" in MAIN
    # the one keep_alive door names the model, and every inference body passes it
    assert "def llm_keep_alive_marking_use(model: str = \"\") -> Any:" in MAIN
    assert "return model_residency.keep_alive_for(model, get_model(None), parse_keep_alive(os.getenv(\"OPENFIST_LLM_KEEP_ALIVE\", \"30m\")))" in MAIN
    assert MAIN.count('"keep_alive": llm_keep_alive_marking_use(candidate_model)') == 2 and '"keep_alive": llm_keep_alive_marking_use(name)' in MAIN
    # warmed on start, in the background, through the room check; the rules on the metrics page
    assert "asyncio.create_task(model_residency.warm_on_start(get_shared_http_client, get_llm_api(), [get_model(None), get_agent_model_roles(get_model(None)).get(\"fast_model\", \"\")], llm_keep_alive_marking_use, ensure_llm_room, sleep=asyncio.sleep, options=get_effective_ollama_options()))" in MAIN
    assert '"keep_alive": llm_keep_alive_marking_use(name), "options": model_residency.options_for(name, get_model(None), get_effective_ollama_options())' in MAIN   # the older warm route too
    assert '"model_residency": model_residency.report()' in MAIN
    assert "COPY model_residency.py" in io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()
    compose = io.open(REPO / "docker-compose.yml", encoding="utf-8").read()
    assert "OLLAMA_MAX_LOADED_MODELS: ${OLLAMA_MAX_LOADED_MODELS:-3}" in compose
    env = io.open(REPO / ".env.example", encoding="utf-8").read()
    for key in ("OPENFIST_LLM_RESIDENT_FIRST", "OPENFIST_LLM_PIN_MAIN_MODEL", "OPENFIST_LLM_WARM_ON_START"):
        assert key in env, key
