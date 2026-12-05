"""gpu_fit.py -- 11dy: will a model fit on this graphics card, alone and beside the owner's own programs?

The owner, 2026-10-30: "I want an evaluation done to figure out if llms like gemma4:26b are too big for the GPU footprint.
OpenFist to know what will work and what will cause issues." What the evaluation found on his 3090 (24 GB):
  * gemma4:26b at 32 k context takes ~19-20 GB: 17.4 GB of weights, ~0.5 GB of KV cache (only 5 of its 30 layers keep
    the whole context, with 2 KV heads; the other 25 keep a 1,024-token window -- so context is cheap on this model),
    ~1.5 GB of compute buffers and runtime. Alone it fits with ~3-4 GB to spare; beside a modern game (6-10 GB) it
    does not, and Windows does not refuse -- it pages video memory over the bus, so the game drops to 14 fps;
  * a second model at the same 32 k context beside it (the fallback qwen3:1.7b: ~3.3 GB, most of it KV cache) fills
    the card; a small model never needs 32 k (model_residency.options_for caps it);
  * Ollama's own /api/ps reports gemma4:26b's VRAM wrongly on this runtime (0.9 GB) -- the card's real numbers come
    from the host (gpu_users).
So OpenFist estimates every installed model from its own architecture (/api/show: layers, KV heads, key/value
lengths, sliding window, the KV cache type) and file size, checks it against the card's real size and what else is on
it, and says per model: fits beside a game / fits alone / too big. Estimates are within about a gigabyte; the
measurement after a load is what counts, and "what's using my GPU" shows it.
"""
from __future__ import annotations

import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import model_management

WORKFLOW = "gpu.fit"
GIB = 1024 ** 3
KV_BYTES = {"f16": 2.0, "f32": 4.0, "q8_0": 34 / 32, "q4_0": 18 / 32, "q4_1": 20 / 32, "q5_0": 22 / 32, "q5_1": 24 / 32}
RUNTIME_GIB = 0.5           # CUDA context and the runner's own allocations
COMPUTE_GIB_BASE = 0.6      # compute buffers at a small context; grows with it
COMPUTE_GIB_PER_32K = 0.6


def _num(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)) or default)
    except ValueError:
        return default


def game_reserve_gib() -> float:
    """What a modern game at high settings wants of the card (OPENFIST_GPU_GAME_RESERVE_GB, 8)."""
    return max(0.0, _num("OPENFIST_GPU_GAME_RESERVE_GB", 8.0))


def desktop_reserve_gib() -> float:
    """Windows' compositor, the browser, chat apps: what the card holds with no model and no game (1.0)."""
    return max(0.0, _num("OPENFIST_GPU_DESKTOP_RESERVE_GB", 1.0))


def _list(v: Any, n: int, default: float) -> List[float]:
    if isinstance(v, list):
        vals = [float(x) for x in v if isinstance(x, (int, float, bool))]
        return (vals + [vals[-1] if vals else default] * n)[:n]
    if isinstance(v, (int, float)):
        return [float(v)] * n
    return [float(default)] * n


def _keyer(info: Dict[str, Any], arch: str) -> Any:
    return lambda k: info.get(f"{arch}.{k}")


def kv_per_token(info: Dict[str, Any]) -> Tuple[float, float, int]:
    """(elements per token across full-context layers, elements per token across sliding-window layers, window).
    From GGUF metadata as /api/show's model_info gives it; works for llama/qwen/gemma-style keys."""
    arch = str(info.get("general.architecture") or "")
    key = _keyer(info, arch)
    layers = int(key("block_count") or 0)
    if layers <= 0:
        return 0.0, 0.0, 0
    heads = _list(key("attention.head_count"), layers, 1)
    kv_heads = _list(key("attention.head_count_kv") if key("attention.head_count_kv") is not None else key("attention.head_count"), layers, 1)
    emb = float(key("embedding_length") or 0)
    k_len = float(key("attention.key_length") or (emb / heads[0] if heads[0] else 0))
    v_len = float(key("attention.value_length") or k_len)
    k_swa = float(key("attention.key_length_swa") or k_len)
    v_swa = float(key("attention.value_length_swa") or v_len)
    window = int(key("attention.sliding_window") or 0)
    pattern = key("attention.sliding_window_pattern")
    if isinstance(pattern, list):
        swa = [bool(x) for x in pattern][:layers] + [False] * max(0, layers - len(pattern))
    elif isinstance(pattern, int) and pattern > 1 and window:
        swa = [(i + 1) % pattern != 0 for i in range(layers)]          # every Nth layer keeps the whole context
    else:
        swa = [bool(window)] * layers if window and not isinstance(pattern, bool) else [False] * layers
    full = sum(kv_heads[i] * (k_len + v_len) for i in range(layers) if not swa[i])
    sliding = sum(kv_heads[i] * (k_swa + v_swa) for i in range(layers) if swa[i])
    return full, sliding, window


def estimate(size_bytes: float, info: Dict[str, Any], ctx: int, kv_type: str = "f16") -> Dict[str, float]:
    """GiB on the card for one model loaded fully on the GPU at `ctx`."""
    per = KV_BYTES.get(str(kv_type or "f16").lower(), 2.0)
    full, sliding, window = kv_per_token(info)
    cells_swa = min(ctx, window + 512) if window else 0
    kv = (full * ctx + sliding * cells_swa) * per / GIB
    weights = float(size_bytes) / GIB
    compute = COMPUTE_GIB_BASE + COMPUTE_GIB_PER_32K * ctx / 32768.0
    return {"weights": round(weights, 2), "kv": round(kv, 2), "compute": round(compute, 2), "runtime": RUNTIME_GIB,
            "total": round(weights + kv + compute + RUNTIME_GIB, 1)}


def verdict(total_gib: float, card_gib: float, other_gib: float) -> Dict[str, Any]:
    """fits_with_game | fits_alone | too_big, and the room left."""
    room = card_gib - desktop_reserve_gib() - total_gib
    if room >= game_reserve_gib():
        v = "fits_with_game"
    elif room >= 0:
        v = "fits_alone"
    else:
        v = "too_big"
    now_room = card_gib - other_gib - total_gib
    return {"verdict": v, "room": round(room, 1), "room_now": round(now_room, 1)}


WORDS = {"fits_with_game": "fits, with room for a game", "fits_alone": "fits alone, not beside a game",
         "too_big": "too big: it spills into system memory and everything slows"}


def evaluate(models: List[Dict[str, Any]], infos: Dict[str, Dict[str, Any]], *, ctx: int, kv_type: str, card_gib: float,
             other_gib: float, main: str, side_ctx: int) -> List[Dict[str, Any]]:
    """One row per installed model. The main model at the configured context, the others at the side context."""
    rows = []
    for m in models:
        name = str(m.get("name") or m.get("model") or "")
        info = infos.get(name) or {}
        is_main = model_management.same_model(name, main)
        use_ctx = ctx if is_main else min(ctx, side_ctx)
        est = estimate(float(m.get("size") or 0), info, use_ctx, kv_type)
        rows.append({"model": name, "main": is_main, "ctx": use_ctx, **est, **verdict(est["total"], card_gib, other_gib),
                     "params": str((m.get("details") or {}).get("parameter_size") or "")})
    return sorted(rows, key=lambda r: (not r["main"], -r["total"]))


def pair_issue(rows: List[Dict[str, Any]], card_gib: float, side: str) -> Optional[str]:
    """Does the main model plus the configured fallback/fast model fit together?"""
    main = next((r for r in rows if r["main"]), None)
    other = next((r for r in rows if side and model_management.same_model(r["model"], side)), None)
    if not main or not other or main is other:
        return None
    both = main["total"] + other["total"] - RUNTIME_GIB
    if both > card_gib - desktop_reserve_gib():
        return (f"{main['model']} and {other['model']} together need ~{both:.1f} GB, more than the card has: loading "
                f"{other['model']} pushes {main['model']} off the card, and the next question pays a reload.")
    return None


def render(rows: List[Dict[str, Any]], card_gib: float, other_gib: float, kv_type: str, issue: Optional[str]) -> str:
    lines = [f"Your graphics card has {card_gib:.0f} GB. Windows and your apps hold about {other_gib:.1f} GB right now "
             f"(I plan for {desktop_reserve_gib():.0f} GB on a quiet desktop and {game_reserve_gib():.0f} GB for a modern game). "
             f"Estimates are within about a gigabyte."]
    for r in rows:
        tag = " (my main model)" if r["main"] else ""
        lines.append(f"- {r['model']}{tag}, {r['params']} at {r['ctx'] // 1024}k context: ~{r['total']:.1f} GB "
                     f"(weights {r['weights']:.1f}, context {r['kv']:.1f}, working memory {r['compute'] + r['runtime']:.1f}) -> "
                     f"{WORDS[r['verdict']]}" + (f"; {r['room']:.1f} GB left on a quiet desktop" if r["verdict"] != "too_big" else ""))
    main = next((r for r in rows if r["main"]), None)
    if main and main["verdict"] != "fits_with_game":
        fits = [r for r in rows if r["verdict"] == "fits_with_game" and not r["main"]]
        best = max(fits, key=lambda r: r["total"], default=None)
        lines.append("")
        lines.append(f"While you play, {main['model']} can't share the card: GPU courtesy unloads it and my background work waits."
                     + (f" The biggest model here that fits beside a game is {best['model']} (~{best['total']:.1f} GB)." if best else ""))
    if issue:
        lines.append(issue)
    if kv_type.lower() in ("f16", "f32"):
        lines.append("The context cache is at full precision; OLLAMA_KV_CACHE_TYPE=q8_0 (with flash attention) halves it.")
    return "\n".join(lines)


# ============================================================================================ asking
_FIT_RE = re.compile(r"\b(?:will|would|does|do|can)\b.{0,40}\b(?:fit|run)\b.{0,30}\b(?:my |the )?(?:gpu|graphics card|video card|vram)\b"
                     r"|\b(?:which|what) models? (?:fit|will fit|can run|run) (?:on )?(?:my |the )?(?:gpu|graphics card|video card|card)\b"
                     r"|\b(?:is|are) (?:my |your |the )?models? too (?:big|large)\b|\bmodel fit\b|\bgpu (?:fit|footprint)\b"
                     r"|\bcheck (?:the |my )?(?:model|gpu) (?:fit|footprint|sizes?)\b", re.I)


def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 200:
        return None
    return {"action": "fit"} if _FIT_RE.search(text) else None


def compile_fit(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    parsed = parse_request(goal)
    if not parsed:
        return None
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed, "steps": [{"tool": "__gpu_fit__", "args": parsed}]}


_CFG: Dict[str, Any] = {"get_client": None, "api": None, "main": None, "ctx": None, "side": None}


def configure(get_client: Any, api: Any, main: Any, ctx: Any, side: Any) -> None:
    """At start-up: how to reach the runtime, the main model's name, the context it runs at, the fallback/fast model."""
    _CFG.update(get_client=get_client, api=api, main=main, ctx=ctx, side=side)


async def _card(ports: Any) -> Tuple[float, float]:
    """(card GiB, GiB in use by everything else) from the host; (24, desktop reserve) when it can't be read."""
    try:
        raw = await ports.execute_tool(tool="gpu_users", args={"quick": True}, timeout_seconds=20)
        inner = ports.unwrap(raw) if getattr(ports, "unwrap", None) else raw
        inner = inner.get("result") if isinstance(inner, dict) and isinstance(inner.get("result"), dict) else inner
        gpu = (inner or {}).get("gpu") or {}
        total, used = float(gpu.get("mem_total_mb") or 0) / 1024.0, float(gpu.get("mem_used_mb") or 0) / 1024.0
        if total > 0:
            return total, used
    except Exception:  # noqa: BLE001
        pass
    return 0.0, 0.0


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    get_client, api = _CFG.get("get_client"), _CFG.get("api")
    if get_client is None or api is None:
        return {"key": "gpu_fit", "ok": False, "result": {}, "public": {}, "summary": "I can't reach the model runtime from here."}
    client = await get_client()
    base = api()
    tags = (await client.get(f"{base}/api/tags", timeout=10.0)).json().get("models") or []
    ps = (await client.get(f"{base}/api/ps", timeout=10.0)).json().get("models") or []
    infos: Dict[str, Dict[str, Any]] = {}
    for m in tags:
        name = str(m.get("name") or "")
        try:
            infos[name] = (await client.post(f"{base}/api/show", json={"model": name}, timeout=20.0)).json().get("model_info") or {}
        except Exception:  # noqa: BLE001
            infos[name] = {}
    card, used = await _card(ports)
    mine = sum(float(m.get("size") or 0) for m in ps) / GIB if ps else 0.0     # what my loaded models hold, roughly
    other = max(desktop_reserve_gib() if not card else 0.0, used - mine) if card else desktop_reserve_gib()
    card = card or 24.0
    ctx = int(_CFG["ctx"]() if callable(_CFG.get("ctx")) else 8192)
    side_model = str(_CFG["side"]() if callable(_CFG.get("side")) else "")
    from model_residency import side_ctx   # noqa: PLC0415 -- one number, read when asked
    rows = evaluate(tags, infos, ctx=ctx, kv_type=os.getenv("OLLAMA_KV_CACHE_TYPE", "q8_0"), card_gib=card, other_gib=other,
                    main=str(_CFG["main"]() if callable(_CFG.get("main")) else ""), side_ctx=side_ctx())
    issue = pair_issue(rows, card, side_model)
    public = {"card_gib": round(card, 1), "models": [{k: r[k] for k in ("model", "total", "verdict")} for r in rows]}
    return {"key": "gpu_fit", "ok": True, "result": public, "public": public,
            "summary": render(rows, card, other, os.getenv("OLLAMA_KV_CACHE_TYPE", "q8_0"), issue)}


# ============================================================================================ the broker's number
_TAGS_CACHE: Dict[str, Any] = {"at": 0.0, "sizes": {}}


async def resident_llm_mb(client: Any, api: str, loaded: List[Dict[str, Any]]) -> int:
    """11eb: what Ollama's loaded models really hold on the card, in MB, for the VRAM broker.
    /api/ps on this runtime reported gemma4:26b as 0.94 GB (size and size_vram alike) while the card held ~19.6 GB,
    so the broker believed evicting it would free 961 MB and refused every picture while it was warm. A reported size
    under half the model's own file size is not believed: the file size plus working memory is used instead. Zero
    stays zero -- that is Ollama saying the model is on the CPU (_note_llm_placement relies on it)."""
    reported = {str(m.get("model") or m.get("name") or ""): int(m.get("size_vram") or 0) for m in loaded if isinstance(m, dict)}
    if not reported:
        return 0
    sizes: Dict[str, int] = dict(_TAGS_CACHE.get("sizes") or {})
    if any(0 < v for v in reported.values()):
        if time.time() - float(_TAGS_CACHE.get("at") or 0.0) > 300 or not sizes:
            try:
                tags = (await client.get(f"{api}/api/tags", timeout=5.0)).json().get("models") or []
                sizes = {str(t.get("name") or t.get("model") or ""): int(t.get("size") or 0) for t in tags if isinstance(t, dict)}
                _TAGS_CACHE.update(at=time.time(), sizes=sizes)
            except Exception:  # noqa: BLE001 -- the reported number is all there is
                sizes = sizes or {}
    best = 0
    for name, vram in reported.items():
        file_size = next((v for k, v in sizes.items() if model_management.same_model(k, name)), 0)
        if 0 < vram < file_size // 2:
            vram = file_size + int(1.5 * GIB)
        best = max(best, vram)
    return int(best / (1024 * 1024))
