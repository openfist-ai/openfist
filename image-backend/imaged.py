"""OpenFist image daemon — a real image generator on the 3090, speaking the API OpenFist already uses.

Why this exists rather than "go install AUTOMATIC1111": the owner should not have to assemble a second
project to get a picture out of his own agent. This is one file, one venv, one model, and it exposes
exactly the two endpoints openfist_main.py already calls:

    GET  /sdapi/v1/sd-models    what is loaded
    POST /sdapi/v1/txt2img      {prompt, negative_prompt, steps, width, height, batch_size} -> base64 PNGs

That is the A1111 shape, so a full WebUI can replace this later with no change on the OpenFist side.

Default model is SDXL-Turbo: 1-4 steps instead of 25-30, which on a 3090 is roughly a second an
image rather than half a minute. Turbo is distilled for low step counts and wants guidance_scale 0 —
passing the usual 7.5 makes it produce mush, which is the single most common way to "prove" a local
image model does not work.
"""
from __future__ import annotations

import base64
import io
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
import uvicorn

HERE = Path(__file__).resolve().parent
MODEL_DIR = Path(os.getenv("OPENFIST_IMAGE_MODEL_DIR", str(HERE / "models")))
MODEL_FILE = os.getenv("OPENFIST_IMAGE_MODEL_FILE", "sd_xl_turbo_1.0_fp16.safetensors")
HOST = os.getenv("OPENFIST_IMAGE_HOST", "0.0.0.0")
PORT = int(os.getenv("OPENFIST_IMAGE_PORT", "7860") or 7860)
# Turbo models are distilled for very few steps and NO classifier-free guidance.
IS_TURBO = "turbo" in MODEL_FILE.lower()
DEFAULT_STEPS = int(os.getenv("OPENFIST_IMAGE_DEFAULT_STEPS", "4" if IS_TURBO else "28") or 4)
# CUDA on a PC, Metal on an Apple Silicon Mac. CPU is refused by default: an SDXL image on CPU is
# minutes, and a silent 200x slowdown reads as a hang. OPENFIST_IMAGE_ALLOW_CPU=1 overrides.
ALLOW_CPU = (os.getenv("OPENFIST_IMAGE_ALLOW_CPU", "") or "").strip().lower() in {"1", "true", "yes", "on"}
_DEVICE: str = ""


def select_device(torch_module: Any) -> str:
    """Pick the accelerator this machine actually has. Returns '' when there is none usable."""
    forced = (os.getenv("OPENFIST_IMAGE_DEVICE", "") or "").strip().lower()
    if forced:
        return forced
    if getattr(torch_module, "cuda", None) is not None and torch_module.cuda.is_available():
        return "cuda"
    backends = getattr(torch_module, "backends", None)
    mps = getattr(backends, "mps", None) if backends is not None else None
    if mps is not None and mps.is_available():
        return "mps"
    return "cpu" if ALLOW_CPU else ""


def dtype_for(torch_module: Any, device: str) -> Any:
    """fp16 on CUDA; MPS is happier in fp32 for SDXL (fp16 there produces black images on some
    macOS/torch combinations), and CPU cannot do fp16 at all."""
    if device == "cuda":
        return torch_module.float16
    return torch_module.float32

app = FastAPI(title="OpenFist Image Daemon", version="1.0.0")

_PIPE: Optional[Any] = None
_PIPE_LOCK = threading.Lock()
_LOAD_ERROR: str = ""


def model_path() -> Path:
    return MODEL_DIR / MODEL_FILE


def _load_pipeline() -> Any:
    """Load once, keep resident. A 3090 holds SDXL in VRAM comfortably."""
    global _PIPE, _LOAD_ERROR  # noqa: PLW0603
    if _PIPE is not None:
        return _PIPE
    with _PIPE_LOCK:
        if _PIPE is not None:
            return _PIPE
        try:
            import torch
            from diffusers import AutoPipelineForText2Image, StableDiffusionXLPipeline
        except ImportError as exc:
            _LOAD_ERROR = (f"the image dependencies are not installed ({exc}). "
                           f"Run scripts\\start-image-backend.ps1, which builds the venv.")
            raise HTTPException(status_code=503, detail=_LOAD_ERROR) from exc

        path = model_path()
        if not path.is_file():
            _LOAD_ERROR = (f"no model at {path}. Put a .safetensors checkpoint there, or set "
                           f"OPENFIST_IMAGE_MODEL_FILE to one that is present.")
            raise HTTPException(status_code=503, detail=_LOAD_ERROR)

        global _DEVICE  # noqa: PLW0603
        device = select_device(torch)
        if not device:
            _LOAD_ERROR = ("no GPU is available to this Python: torch reports neither CUDA (PC) nor "
                           "MPS (Apple Silicon). On a PC this usually means the CPU-only torch wheel "
                           "got installed — re-run the installer, which selects the CUDA wheel. Set "
                           "OPENFIST_IMAGE_ALLOW_CPU=1 to generate on CPU anyway (minutes per image).")
            raise HTTPException(status_code=503, detail=_LOAD_ERROR)
        _DEVICE = device

        started = time.time()
        loader = StableDiffusionXLPipeline if "xl" in MODEL_FILE.lower() else AutoPipelineForText2Image
        dtype = dtype_for(torch, device)
        kwargs: Dict[str, Any] = {"torch_dtype": dtype, "use_safetensors": True}
        if device == "cuda":
            kwargs["variant"] = "fp16"      # the fp16 weights only exist for the CUDA path
        pipe = loader.from_single_file(str(path), **kwargs)
        pipe = pipe.to(device)
        pipe.set_progress_bar_config(disable=True)
        try:
            pipe.enable_vae_slicing()      # a little VRAM back, no quality cost
        except Exception:  # pylint: disable=broad-except
            pass
        _PIPE = pipe
        print(f"[imaged] loaded {MODEL_FILE} on {device} in {time.time() - started:.1f}s "
              f"(turbo={IS_TURBO}, default steps={DEFAULT_STEPS})", flush=True)
        return _PIPE


class Txt2ImgRequest(BaseModel):
    prompt: str = ""
    negative_prompt: str = ""
    steps: int = Field(default=0, description="0 means use the model-appropriate default")
    width: int = 1024
    height: int = 1024
    batch_size: int = 1
    cfg_scale: float = -1.0
    sampler_name: str = ""
    seed: int = -1


@app.get("/health")
def health() -> Dict[str, Any]:
    return {
        "service": "openfist-imaged",
        "status": "ok",
        "model_file": MODEL_FILE,
        "model_present": model_path().is_file(),
        "model_loaded": _PIPE is not None,
        "device": _DEVICE,
        "turbo": IS_TURBO,
        "last_error": _LOAD_ERROR,
    }


@app.get("/sdapi/v1/sd-models")
def sd_models() -> List[Dict[str, str]]:
    """A1111 shape. OpenFist probes this to decide whether a real backend exists."""
    if not model_path().is_file():
        return []
    return [{"title": MODEL_FILE, "model_name": Path(MODEL_FILE).stem, "filename": str(model_path())}]


@app.post("/sdapi/v1/txt2img")
def txt2img(payload: Txt2ImgRequest) -> Dict[str, Any]:
    prompt = (payload.prompt or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="prompt is required")

    pipe = _load_pipeline()
    import torch

    steps = int(payload.steps or 0) or DEFAULT_STEPS
    if IS_TURBO:
        steps = max(1, min(steps, 8))       # more steps do not help a distilled model
        guidance = 0.0                      # the mush-maker if left at 7.5
    else:
        guidance = payload.cfg_scale if payload.cfg_scale >= 0 else 7.0

    # SDXL is trained at 1024; asking for 512 gives soft, badly-composed output.
    width = max(256, (int(payload.width) // 8) * 8)
    height = max(256, (int(payload.height) // 8) * 8)
    count = max(1, min(int(payload.batch_size or 1), 4))

    generator = None
    if int(payload.seed) >= 0:
        generator = torch.Generator(device=_DEVICE or "cpu").manual_seed(int(payload.seed))

    started = time.time()
    result = pipe(
        prompt=prompt,
        negative_prompt=(payload.negative_prompt or None) if not IS_TURBO else None,
        num_inference_steps=steps,
        guidance_scale=guidance,
        width=width,
        height=height,
        num_images_per_prompt=count,
        generator=generator,
    )
    encoded: List[str] = []
    for image in result.images:
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        encoded.append(base64.b64encode(buffer.getvalue()).decode("ascii"))
    took = time.time() - started
    print(f"[imaged] {count} image(s) {width}x{height} in {took:.1f}s "
          f"({steps} steps) :: {prompt[:70]}", flush=True)
    return {"images": encoded, "info": {"steps": steps, "width": width, "height": height,
                                        "seconds": round(took, 2), "model": MODEL_FILE}}


@app.post("/unload")
def unload() -> Dict[str, Any]:
    """Let go of the card so something else can use it.

    A capability the broker may evict has to expose a way to be evicted. Without
    this the broker plans an eviction that silently never happens, and then loads a
    second model into memory that was never freed -- the hardware version of
    claiming success without evidence.
    """
    global _PIPE  # noqa: PLW0603
    with _PIPE_LOCK:
        if _PIPE is None:
            return {"ok": True, "was_loaded": False, "detail": "already unloaded"}
        try:
            _PIPE.to("cpu")
        except Exception:  # pylint: disable=broad-except
            pass
        _PIPE = None
        freed = False
        try:
            import gc
            import torch
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                torch.cuda.ipc_collect()
                freed = True
        except Exception:  # pylint: disable=broad-except
            pass
        print("[imaged] unloaded on request (cache emptied=%s)" % freed, flush=True)
        return {"ok": True, "was_loaded": True, "cache_emptied": freed}


@app.get("/vram")
def vram() -> Dict[str, Any]:
    """What this process is holding, for the broker's own accounting."""
    payload: Dict[str, Any] = {"model_loaded": _PIPE is not None, "device": _DEVICE}
    try:
        import torch
        if torch.cuda.is_available():
            payload["allocated_mb"] = round(torch.cuda.memory_allocated() / 1048576)
            payload["reserved_mb"] = round(torch.cuda.memory_reserved() / 1048576)
    except Exception:  # pylint: disable=broad-except
        pass
    return payload


if __name__ == "__main__":
    print(f"[imaged] serving on http://{HOST}:{PORT} — model dir {MODEL_DIR}", flush=True)
    uvicorn.run(app, host=HOST, port=PORT)
