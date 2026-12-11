r"""The trainer (11fr SI5): CUDA PyTorch and the Hugging Face training libraries in a folder of their own, for
distilling specialists on this PC's NVIDIA card.

Installed only on the owner's word: "install the trainer" in OpenFist (the service starts this script as a host job
and writes each download host in its egress log), or `python scripts/train/trainer.py install` by hand. It is a
multi-GB download from the Python package index and PyTorch's own index, with no credentials. Everything goes in one
git-ignored folder, .venv-trainer:

    python/   the trainer's own Python (uv-managed; the host's Python and the service are never changed)
    env/      the environment: torch from PyTorch's CUDA index, then LIBRARIES from the Python package index
    cache/    uv's download cache, emptied after a good install
    openfist-trainer.json   what was installed, and the card check

Deleting .venv-trainer removes the trainer. Commands:

    python scripts/train/trainer.py install     # download, check on the card, print one result line
    python scripts/train/trainer.py status      # what is installed (reads the record; no download)

The check proves the whole stack on the card without downloading a model: a two-layer GPT-2 built from a config, a
LoRA adapter on it, one forward and backward pass on CUDA.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "host-control-agent"))
from quiet_spawn import quiet_run  # noqa: E402  -- 11r: nothing OpenFist runs flashes a window

ROOT = REPO / ".venv-trainer"
MANIFEST = "openfist-trainer.json"
RESULT_MARK = "=== openfist trainer: "
PYTHON = "3.12"
TORCH_INDEX = "https://download.pytorch.org/whl/cu128"   # CUDA 12.8: Turing to Blackwell cards, driver 570 or newer
MIN_DRIVER = 570
MIN_FREE_GB = 20
# Installed after torch, from the Python package index; they leave that torch in place. What was actually installed
# is recorded in .venv-trainer/openfist-trainer.json.
LIBRARIES = ("transformers>=4.46", "peft>=0.13", "trl>=0.12", "datasets>=3.0", "accelerate>=1.0")

CHECK = r"""
import json, time
out = {}
import torch, transformers, peft, trl, datasets, accelerate
out["packages"] = {m.__name__: str(m.__version__) for m in (torch, transformers, peft, trl, datasets, accelerate)}
out["cuda"] = str(torch.version.cuda or "")
out["cuda_ok"] = bool(torch.cuda.is_available())
if out["cuda_ok"]:
    out["gpu"] = torch.cuda.get_device_name(0)
    try:
        dev = torch.device("cuda")
        cfg = transformers.GPT2Config(n_layer=2, n_head=2, n_embd=64, vocab_size=512, n_positions=64)
        model = transformers.GPT2LMHeadModel(cfg).to(dev)
        lora = peft.LoraConfig(r=4, lora_alpha=8, target_modules=["c_attn"], fan_in_fan_out=True, task_type="CAUSAL_LM")
        model = peft.get_peft_model(model, lora)
        ids = torch.randint(0, 512, (2, 32), device=dev)
        t0 = time.time()
        loss = model(input_ids=ids, labels=ids).loss
        loss.backward()
        torch.cuda.synchronize()
        out["lora_step"] = {"ok": True, "loss": round(float(loss), 3), "seconds": round(time.time() - t0, 2),
                            "trainable": int(sum(p.numel() for p in model.parameters() if p.requires_grad))}
    except Exception as exc:
        out["lora_step"] = {"ok": False, "error": (type(exc).__name__ + ": " + str(exc))[:300]}
print(json.dumps(out))
"""

Run = Callable[..., Any]


def env_python(root: Path = ROOT) -> Path:
    return root / "env" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def ready(root: Path = ROOT) -> Optional[Dict[str, Any]]:
    """The install record when the trainer is installed and its card check passed; None otherwise (reads only)."""
    try:
        rec = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec if rec.get("state") == "installed" and env_python(root).is_file() else None


def _say(text: str) -> None:
    print(f"[trainer] {text}", flush=True)


def gpu(run: Run = quiet_run) -> Optional[Dict[str, Any]]:
    """The first NVIDIA card (name, driver, memory), or None when there is no nvidia-smi or no card."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        res = run([exe, "--query-gpu=name,driver_version,memory.total", "--format=csv,noheader,nounits"],
                  capture_output=True, text=True, timeout=30)
    except Exception:  # noqa: BLE001
        return None
    line = (getattr(res, "stdout", "") or "").strip().splitlines()
    parts = [p.strip() for p in line[0].split(",")] if line else []
    if len(parts) < 3:
        return None
    try:
        major = int(parts[1].split(".")[0])
    except ValueError:
        major = 0
    return {"name": parts[0], "driver": parts[1], "driver_major": major, "memory_mb": parts[2]}


def find_uv() -> Optional[str]:
    here = Path(sys.executable).parent
    for cand in (shutil.which("uv"), here / "Scripts" / "uv.exe", here / "uv.exe", here / "uv", ROOT / "tools" / "bin" / "uv.exe",
                 ROOT / "tools" / "bin" / "uv"):
        if cand and Path(str(cand)).is_file():
            return str(cand)
    return None


def uv_env(root: Path = ROOT) -> Dict[str, str]:
    """uv keeps its Python and its cache inside the trainer's folder, and only ever uses the Python it installed. 10bc
    PU2: and puts nothing outside it -- no python3.x.exe linked into the owner's ~/.local/bin, no Windows registry entry
    (uv's defaults; scripts/pyruntime.py's contained() is the same rule, and a test holds every uv environment to it)."""
    env = dict(os.environ)
    env.update({"UV_PYTHON_INSTALL_DIR": str(root / "python"), "UV_CACHE_DIR": str(root / "cache"),
                "UV_PYTHON_PREFERENCE": "only-managed", "UV_NO_PROGRESS": "1",
                "UV_PYTHON_INSTALL_BIN": "0", "UV_PYTHON_INSTALL_REGISTRY": "0", "UV_PYTHON_BIN_DIR": str(root / "bin")})
    return env


def plan(uv: str, root: Path = ROOT, torch_index: str = TORCH_INDEX) -> List[Dict[str, Any]]:
    """The install, in order. Each step names the host it downloads from (the service logs those before it starts)."""
    py = str(env_python(root))
    steps: List[Dict[str, Any]] = []
    if not env_python(root).is_file():
        # 10bc PU2: uv 0.12 downloads its Python builds through releases.astral.sh (its own list's URLs), not only GitHub
        steps.append({"step": f"Python {PYTHON} for the trainer", "hosts": ["releases.astral.sh", "github.com"],
                      "cmd": [uv, "venv", "--python", PYTHON, str(root / "env")]})
    steps.append({"step": "PyTorch with CUDA", "hosts": ["download.pytorch.org"],
                  "cmd": [uv, "pip", "install", "--python", py, "--index-url", torch_index, "torch"]})
    steps.append({"step": "the training libraries", "hosts": ["pypi.org", "files.pythonhosted.org"],
                  "cmd": [uv, "pip", "install", "--python", py, *LIBRARIES]})
    return steps


def folder_bytes(root: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(str(root)):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                pass
    return total


def _tail(res: Any) -> str:
    text = ((getattr(res, "stderr", "") or "") + "\n" + (getattr(res, "stdout", "") or "")).strip()
    return " | ".join(text.splitlines()[-3:])[:400]


def check(root: Path = ROOT, run: Run = quiet_run) -> Dict[str, Any]:
    try:
        res = run([str(env_python(root)), "-c", CHECK], capture_output=True, text=True, timeout=900)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
    lines = [ln for ln in (getattr(res, "stdout", "") or "").splitlines() if ln.strip().startswith("{")]
    if getattr(res, "returncode", 1) != 0 or not lines:
        return {"ok": False, "error": _tail(res) or f"exit {getattr(res, 'returncode', '?')}"}
    out = json.loads(lines[-1])
    out["ok"] = bool(out.get("cuda_ok")) and bool((out.get("lora_step") or {}).get("ok"))
    if not out["ok"]:
        out["error"] = ("PyTorch does not see the card (CUDA unavailable)" if not out.get("cuda_ok") else
                        "the LoRA step failed: " + str((out.get("lora_step") or {}).get("error") or ""))
    return out


def install(root: Path = ROOT, run: Run = quiet_run, torch_index: str = TORCH_INDEX,
            card: Optional[Dict[str, Any]] = None, free_gb: Optional[float] = None) -> Dict[str, Any]:
    t0 = time.time()
    base = {"folder": root.name, "torch_index": torch_index}
    card = card if card is not None else gpu(run)
    if not card:
        return {**base, "state": "refused", "why": "training needs an NVIDIA card, and nvidia-smi found none on this PC"}
    base["gpu"] = card
    if torch_index == TORCH_INDEX and card.get("driver_major", 0) < MIN_DRIVER:
        return {**base, "state": "refused", "why": f"the NVIDIA driver is {card.get('driver')}; CUDA 12.8 needs {MIN_DRIVER} or newer "
                "(update the driver, or pass --torch-index for an older CUDA build)"}
    root.mkdir(parents=True, exist_ok=True)
    free = free_gb if free_gb is not None else shutil.disk_usage(str(root)).free / 1e9
    if free < MIN_FREE_GB:
        return {**base, "state": "refused", "why": f"{free:.0f} GB free where the trainer goes; it needs {MIN_FREE_GB}"}
    uv = find_uv()
    if not uv:   # uv itself, into the trainer's folder: the host's own Python gains nothing
        _say("getting uv (the installer) from the Python package index")
        res = run([sys.executable, "-m", "pip", "install", "--quiet", "--target", str(root / "tools"), "uv"],
                  capture_output=True, text=True, timeout=900)
        uv = find_uv()
        if getattr(res, "returncode", 1) != 0 or not uv:
            return {**base, "state": "failed", "why": "could not get uv: " + _tail(res)}
    env = uv_env(root)
    if (root / "env").is_dir() and not env_python(root).is_file():
        shutil.rmtree(str(root / "env"), ignore_errors=True)   # a half-made environment from a cut-off install: its own folder
    for step in plan(uv, root, torch_index):
        _say(step["step"] + " (from " + ", ".join(step["hosts"]) + ")")
        res = run(step["cmd"], capture_output=True, text=True, timeout=3600, env=env)
        if getattr(res, "returncode", 1) != 0:
            return {**base, "state": "failed", "why": f"{step['step']}: " + _tail(res), "seconds": round(time.time() - t0)}
    _say("checking it on the card (a LoRA step on a tiny model, nothing downloaded)")
    got = check(root, run)
    if not got.get("ok"):
        return {**base, "state": "failed", "why": "the check failed: " + str(got.get("error") or "")[:300], "check": got,
                "seconds": round(time.time() - t0)}
    run([uv, "cache", "clean"], capture_output=True, text=True, timeout=600, env=env)
    rec = {**base, "state": "installed", "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "python": PYTHON,
           "packages": got.get("packages") or {}, "cuda": got.get("cuda"), "card": got.get("gpu"), "check": got.get("lora_step"),
           "size_bytes": folder_bytes(root), "seconds": round(time.time() - t0)}
    (root / MANIFEST).write_text(json.dumps(rec, indent=1), encoding="utf-8")
    return rec


def status(root: Path = ROOT) -> Dict[str, Any]:
    rec = ready(root)
    if rec:
        return rec
    return {"state": "not_installed", "folder": root.name, "why": "say \"install the trainer\" in OpenFist, or run "
            "python scripts/train/trainer.py install"}


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="The trainer: CUDA PyTorch and the training libraries, in .venv-trainer")
    ap.add_argument("command", choices=["install", "status"])
    ap.add_argument("--torch-index", default=TORCH_INDEX, help="PyTorch's wheel index (default: CUDA 12.8)")
    a = ap.parse_args(list(argv) if argv is not None else None)
    out = install(torch_index=a.torch_index) if a.command == "install" else status()
    print(RESULT_MARK + json.dumps(out), flush=True)
    return 0 if out.get("state") in ("installed",) else (0 if a.command == "status" else 1)


if __name__ == "__main__":
    sys.exit(main())
