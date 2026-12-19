"""model_residency.py -- 11db: never load a model to save a token (the owner, 2026-10-02: "reimagine the performance ...
without sacrificing quality").

Logs first. 2,240 model calls of telemetry on 2026-10-02 said where the time went, and it was not prefill (8,100
tok/s), decode (105 tok/s) or the tools (most under 100 ms): it was LOADING. A typical six-call run spent 75-85 s of
80 s in `load_ms`. Every verification asked the fast model (qwen3:4b) three times for a one-word verdict it never
gave in eight tokens (it reasons in plain text first, think:false or not -- 150 of 150 votes UNCLEAR), escalated to
the main model three times, and the two swapped each other off the card between the vote and the step, so a run paid
two model loads per verification and a cold 60-85 s load of the main model after any eviction.

Three rules, all here, each measured by tests/test_model_residency.py:
  * RESIDENT FIRST: a short call (a verdict, a critique, a cascade draft) goes to the model that is already on the
    card. The fast model is used when it is loaded; when only the main model is, the main model answers -- a one-token
    answer from a 10 GB resident model is 200 ms; loading a 2.5 GB model to give the same answer is seconds, and it
    evicts the prompt cache the next step would have reused. Never a load for a short call.
  * A VERDICT IS A VERDICT: the vote is asked as a structured output -- {"verdict": "PASS"|"FAIL"} by JSON schema with
    an enum -- so a model that likes to explain first cannot: the grammar admits only the two words.
  * THE MAIN MODEL STAYS: it is sent keep_alive -1 (a number, never the string "-1": 2026-09-05) so an idle half hour
    does not cost the next request a cold load; the VRAM broker still evicts it explicitly (keep_alive 0) when the
    image or music backend needs the card. The other models keep the configured keep_alive. On start, the main and the
    fast model are warmed in the background so the first request after a restart does not pay the load either.
11dv: while the card is LENT to the owner's own program (gpu_courtesy.py: a game, an editor, a render), nothing is
pinned -- every call gets a short keep_alive (OPENFIST_GPU_COURTESY_KEEP_ALIVE, 2m) so a question asked mid-game is
answered and the memory given back two minutes later -- and the warm-up does not load anything.
"""
import asyncio
import os
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import model_management

RESIDENT_TTL_SECONDS = 5.0
VERDICT_FORMAT: Dict[str, Any] = {"type": "object", "properties": {"verdict": {"type": "string", "enum": ["PASS", "FAIL"]}}, "required": ["verdict"]}
_PS: Dict[str, Any] = {"at": 0.0, "models": [], "error": ""}
_WARM: Dict[str, Any] = {"started_at": 0.0, "done": [], "errors": {}}
COURTESY: Dict[str, Any] = {"lent_to": "", "since": 0.0, "keep_alive": "2m"}   # 11dv: set by gpu_courtesy.py only


def lent_to() -> str:
    """The owner's program the card is lent to right now ('' when it is OpenFist's)."""
    return str(COURTESY.get("lent_to") or "")


def _flag(name: str, default: str = "true") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def resident_first_enabled() -> bool:
    return _flag("OPENFIST_LLM_RESIDENT_FIRST")


def pin_enabled() -> bool:
    return _flag("OPENFIST_LLM_PIN_MAIN_MODEL")


def warm_enabled() -> bool:
    return _flag("OPENFIST_LLM_WARM_ON_START")


# ----------------------------------------------------------------------------- what is on the card
async def resident(get_client: Callable[[], Awaitable[Any]], llm_api: str, force: bool = False) -> List[Dict[str, Any]]:
    """The models Ollama has loaded ON THE GPU right now (/api/ps, size_vram > 0), cached for a few seconds so a run's
    burst of short calls costs one probe. A failed probe answers the last known list, never an exception."""
    now = time.time()
    if not force and (now - float(_PS["at"])) < RESIDENT_TTL_SECONDS:
        return list(_PS["models"])
    try:
        client = await get_client()
        response = await client.get(f"{llm_api}/api/ps", timeout=5.0)
        response.raise_for_status()
        models = [m for m in (response.json().get("models") or []) if isinstance(m, dict) and int(m.get("size_vram") or 0) > 0]
        _PS.update({"at": now, "models": models, "error": ""})
    except Exception as exc:  # pylint: disable=broad-except
        _PS.update({"at": now, "error": str(exc)[:160]})
    return list(_PS["models"])


def is_resident(models: List[Dict[str, Any]], name: str) -> bool:
    return any(model_management.same_model(str(name or ""), str(m.get("model") or m.get("name") or "")) for m in models)


def resident_names(models: List[Dict[str, Any]]) -> List[str]:
    return [str(m.get("model") or m.get("name") or "") for m in models]


async def pick(preferred: str, fallback: str, get_client: Callable[[], Awaitable[Any]], llm_api: str) -> Tuple[str, str]:
    """The model for a SHORT call: `preferred` (the fast one) when it is on the card, `fallback` (the main one) when only
    it is, `preferred` when neither is or the rule is off. Returns (model, why)."""
    p, f = str(preferred or "").strip(), str(fallback or "").strip()
    if not p:
        return f, "no fast model configured"
    if not resident_first_enabled() or not f or model_management.same_model(p, f):
        return p, "as configured"
    models = await resident(get_client, llm_api)
    if is_resident(models, p):
        return p, "resident"
    if is_resident(models, f):
        return f, f"resident-first: {p} is not on the card and {f} is; a short call never pays a model load"
    return p, "neither loaded; as configured"


# ----------------------------------------------------------------------------- the main model stays
def keep_alive_for(model: str, main_model: str, default: Any) -> Any:
    """-1 (the JSON number: Ollama's 'never unload') for the main model when pinning is on; the default otherwise.
    While the card is lent (11dv), the short courtesy keep_alive for every model."""
    if lent_to():
        return COURTESY.get("keep_alive") or "2m"
    if pin_enabled() and model_management.same_model(str(model or ""), str(main_model or "")):
        return -1
    return default


# 11dy: a side model (the fallback, the fast model, a verdict) at the main model's 32 k context is mostly KV cache --
# qwen3:1.7b ~1.3 GB of weights and ~1.9 GB of context at 32 k -- and beside gemma4:26b (~19.6 GB) it fills a 24 GB card
# and pushes the main model off. A side model gets OPENFIST_LLM_SIDE_MODEL_CTX (8192) unless the prompt needs more.
def side_ctx() -> int:
    try:
        return max(2048, int(os.getenv("OPENFIST_LLM_SIDE_MODEL_CTX", "8192") or 8192))
    except ValueError:
        return 8192


def options_for(model: str, main_model: str, options: Optional[Dict[str, Any]], prompt_chars: int = 0) -> Dict[str, Any]:
    """The runner options for one call: the main model's as configured; a side model's context capped at side_ctx()
    when the prompt and the answer fit in it (about 3.2 characters a token, with a tenth to spare)."""
    opts = dict(options or {})
    ctx = int(opts.get("num_ctx") or 0)
    if not main_model or model_management.same_model(str(model or ""), str(main_model)) or ctx <= side_ctx():
        return opts
    need = int(prompt_chars / 3.2) + int(opts.get("num_predict") or 512)
    if need <= int(side_ctx() * 0.9):
        opts["num_ctx"] = side_ctx()
    return opts


# 11dl (2026-10-21, after the switch to gemma4:26b at 32k): the first question after a start took 59.6 s -- one planning
# call of 3,102 prompt tokens spent 44.7 s in prefill and 12 s on nine output tokens; the next question took 5.1 s end to
# end. Whatever the first real-sized prompt costs after a load (allocation, a card still settling), the warm-up pays it.
PRIME_PROMPT = ("You are warming up. " + " ".join(["The owner's request, the plan, the tools, the results and the notes."] * 180)
                + "\nAnswer with one word: ready")


async def warm_on_start(get_client: Callable[[], Awaitable[Any]], llm_api: str, models: List[str], keep_alive: Callable[[str], Any],
                        ensure_room: Optional[Callable[[str], Awaitable[Any]]] = None, delay_seconds: float = 5.0,
                        sleep: Optional[Callable[[float], Awaitable[None]]] = None, options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Load the named models (main first, then the fast one) with an empty prompt so the first request after a start
    does not pay the cold load. Background, best effort, in order; a failure is noted, never raised.
    `options` must be the SAME runner options the real calls send (num_ctx, num_gpu): Ollama reloads a model whose
    loaded context size differs from the request's -- seen live 2026-10-02, a warm-up without them loaded gemma4 at
    32k context and the first real call (8k) paid the 10 GB load again."""
    _WARM.update({"started_at": time.time(), "done": [], "errors": {}})
    _WARM.pop("skipped", None)
    if not warm_enabled():
        _WARM["skipped"] = "OPENFIST_LLM_WARM_ON_START is off"
        return dict(_WARM)
    if sleep is not None and delay_seconds > 0:
        await sleep(float(delay_seconds))
    waited = 0.0
    while COURTESY.get("looking") and waited < 30.0:      # 11dv: gpu courtesy's first look decides whether the card is free
        await (sleep or asyncio.sleep)(0.5)
        waited += 0.5
    if lent_to():
        _WARM["skipped"] = f"the GPU is lent to {lent_to()}"
        return dict(_WARM)
    seen: List[str] = []
    for name in [str(m or "").strip() for m in models]:
        if not name or any(model_management.same_model(name, s) for s in seen):
            continue
        if lent_to():                  # 10bd GW5: lent while an earlier model loaded: nothing more goes on the card
            _WARM["skipped"] = f"the GPU is lent to {lent_to()}"
            break
        seen.append(name)
        try:
            if ensure_room is not None:
                await ensure_room(name)
            client = await get_client()
            body: Dict[str, Any] = {"model": name, "keep_alive": keep_alive(name)}
            if options:
                body["options"] = options_for(name, seen[0], options)    # 11dy: a side model warms at the context it will run at
            response = await client.post(f"{llm_api}/api/generate", json=body, timeout=600.0)
            response.raise_for_status()
            if len(seen) == 1 and lent_to():   # 10bd GW5: no real-sized prompt onto a card his program just took
                _WARM["skipped"] = f"the GPU is lent to {lent_to()}"
                _WARM["done"].append(name)
                break
            if len(seen) == 1:   # 11dl: the main model also reads one real-sized prompt before the owner's first question does
                prime = {"model": name, "keep_alive": keep_alive(name), "prompt": PRIME_PROMPT, "stream": False,
                         "options": {**dict(options or {}), "num_predict": 1}}
                started = time.time()
                response = await client.post(f"{llm_api}/api/generate", json=prime, timeout=600.0)
                response.raise_for_status()
                _WARM["primed_seconds"] = round(time.time() - started, 1)
            _WARM["done"].append(name)
        except Exception as exc:  # pylint: disable=broad-except
            _WARM["errors"][name] = str(exc)[:160]
    _PS["at"] = 0.0   # the next pick sees what the warm-up loaded
    return dict(_WARM)


def report() -> Dict[str, Any]:
    """For /api/metrics: the rules in force, what the last probe saw, what the warm-up did."""
    return {"resident_first": resident_first_enabled(), "pin_main_model": pin_enabled(), "warm_on_start": warm_enabled(),
            "resident": resident_names(_PS["models"]), "probed_at": _PS["at"], "probe_error": _PS["error"], "warm": dict(_WARM),
            "gpu_lent_to": lent_to()}
