r"""LU6 (b) (PLAN 10bh, REQUIREMENTS 11gf, 11gi.3): the GRPO pass -- a LoRA adapter on a small model, rewarded by code only.

This is the worker. It runs on the trainer's own Python (.venv-trainer), started by the night's step
(scripts/selfimprove/train_night.py), which owns every guard: the night window, his games, his return, the card. The
prompts and the reward are LU6 (a)'s (`rewards.py`): nothing here scores an answer with a model.

    grpo.py --data <dir with train.jsonl, holdout.jsonl> --model <dir> --out <dir> [--minutes 60] [--generations 8]
    grpo.py ... --smoke       # the whole path on the CPU: a tiny random model with the real tokenizer, two steps
    grpo.py ... --smoke --card    # the same on the card (a few hundred MB, under a minute)

One run: the base model's greedy answers on the held-out prompts are scored, then GRPO on the training prompts until its
steps or its time are used up, then the adapter's answers on the same held-out prompts. The adapter is saved with both
numbers and nothing uses it: LU6 (c)'s gate decides that. It never touches the network (the model is a local folder,
fetched by scripts/engines.py from locks/engines.json; HF_HUB_OFFLINE is set before anything is imported).

It stops at once when its stdin closes: the parent ending, by any path, ends the training and frees the card.
The last line of the output is RESULT_MARK + one JSON object.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

RESULT_MARK = "=== openfist grpo: "
MAX_STEPS = 200
MAX_PROMPT_TOKENS = 5000        # the longest captured prompt is about 3,500 (12-21); longer ones are left out, counted
MAX_ANSWER_TOKENS = 512
PROMPTS_PER_STEP = 2            # gradient accumulation: one prompt's group of answers at a time on the card
LEARNING_RATE = 5e-5
LORA = {"r": 16, "lora_alpha": 32, "lora_dropout": 0.0, "task_type": "CAUSAL_LM",
        "target_modules": ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]}
SPARE_BYTES = 1024 ** 3         # left on the card: past it Windows pages the card's memory to RAM instead of failing


def read_rows(path: Path) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def balanced(rows: Sequence[Dict[str, Any]], n: int, seed: int = 0) -> List[Dict[str, Any]]:
    """`n` training prompts, each (profile, right answer) taking its turn. The supply is lopsided (12-21: 9 of 10
    verdicts are PASS), and trained as it comes, "always say PASS" is the easy win; in turns it earns nothing."""
    rng = random.Random(seed)
    groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault((str(r["profile"]), str(r["reference"])), []).append(r)
    profiles: Dict[str, List[List[Dict[str, Any]]]] = {}
    for (profile, _ref), items in sorted(groups.items()):
        rng.shuffle(items)
        profiles.setdefault(profile, []).append(items)
    out: List[Dict[str, Any]] = []
    turn = 0
    names = sorted(profiles)
    while names and len(out) < n:
        lap, which = divmod(turn, len(names))
        answers = profiles[names[which]]
        deep, pick = divmod(lap, len(answers))
        out.append(answers[pick][deep % len(answers[pick])])
        turn += 1
    return out


def text_of(completion: Any) -> str:
    """TRL hands a conversational answer as [{"role", "content"}]; a plain one as text."""
    if isinstance(completion, list):
        return "".join(str(m.get("content") or "") for m in completion if isinstance(m, dict))
    return str(completion or "")


def reward_function(score: Callable[[Any, Dict[str, Any]], float]) -> Callable[..., List[float]]:
    """`rewards.reward` in the shape GRPOTrainer calls: one number per answer, the row's columns repeated beside it."""
    def code_checked(completions: Sequence[Any], reference: Sequence[str], kind: Sequence[str], **_: Any) -> List[float]:
        return [float(score(text_of(c), {"reference": r, "kind": k})) for c, r, k in zip(completions, reference, kind)]
    return code_checked


def recipe(model: str, format_reward: float) -> str:
    """What the nights must share for their scores to be pooled (grpo_gate.py). How many answers fit on the card is not in it."""
    parts = [model, format_reward, LORA, LEARNING_RATE, MAX_STEPS, PROMPTS_PER_STEP, MAX_PROMPT_TOKENS, MAX_ANSWER_TOKENS]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def held_out_rows(hold: Sequence[Dict[str, Any]], base: Sequence[float], adapter: Sequence[float]) -> List[Dict[str, Any]]:
    """Each held-out prompt's score before and after, without its text: what the gate pools."""
    return [{**{k: r.get(k) for k in ("key", "task", "kind", "profile", "reference", "live")}, "base": b, "adapter": a}
            for r, b, a in zip(hold, base, adapter)]


def trend(history: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """The training reward's first and last quarter (did it move at all?), and `flat`: the share of prompts whose answers
    all scored the same, which teach nothing."""
    got = [float(h["reward"]) for h in history if isinstance(h, dict) and "reward" in h]
    if not got:
        return {"steps": 0}
    q = max(1, len(got) // 4)
    same = [float(h["frac_reward_zero_std"]) for h in history if isinstance(h, dict) and "frac_reward_zero_std" in h]
    return {"steps": len(got), "flat": round(sum(same) / len(same), 2) if same else None, "first": round(sum(got[:q]) / q, 4), "last": round(sum(got[-q:]) / q, 4)}


def _say(text: str) -> None:
    print(f"[grpo] {text}", flush=True)


def _parent_gone() -> Callable[[], Optional[bool]]:
    """Asks whether stdin was closed: True, False, or None when stdin is no pipe (a run by hand: nothing to watch).
    On Windows it peeks and never reads: a thread blocked in a read holds the pipe, and every DLL that looks at the
    standard handles as it loads (PyTorch's do) then waits for that read -- the first smoke run hung there."""
    if os.name != "nt":
        import select

        def ask() -> Optional[bool]:
            ready, _, _ = select.select([0], [], [], 0)
            return bool(ready) and os.read(0, 4096) == b""
        return ask
    import ctypes
    import msvcrt
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    peek = kernel.PeekNamedPipe
    peek.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    handle = msvcrt.get_osfhandle(0)

    def ask_windows() -> Optional[bool]:
        if peek(handle, None, 0, None, None, None):
            return False
        return True if ctypes.get_last_error() == 109 else None   # ERROR_BROKEN_PIPE: the other end is closed
    return ask_windows


def _die_with_parent(every_s: float = 1.0) -> None:
    try:
        gone = _parent_gone()
        if gone() is None:
            return
    except (OSError, ValueError):
        return

    def watch() -> None:
        while not gone():
            time.sleep(every_s)
        os._exit(75)
    threading.Thread(target=watch, daemon=True).start()


def _reward_module() -> Any:
    """LU6 (a)'s rewards, imported after the libraries and with the service's folder taken off the path again: its
    module names are plain words the libraries must never find first."""
    before = list(sys.path)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import rewards
        return rewards
    finally:
        sys.path[:] = before


def run(a: argparse.Namespace) -> Dict[str, Any]:
    t0 = time.time()
    import torch
    import transformers
    import peft
    import trl
    from datasets import Dataset
    rewards = _reward_module()

    cuda = not a.smoke or a.card
    if cuda and not torch.cuda.is_available():
        return {"state": "failed", "why": "PyTorch does not see the card"}
    if cuda:
        free, total = torch.cuda.mem_get_info()
        torch.cuda.set_per_process_memory_fraction(max(0.1, min(1.0, (free - SPARE_BYTES) / total)))
        _say(f"{free / 1e9:.1f} of {total / 1e9:.1f} GB free on the card, {a.generations} answers a prompt")
    tok = transformers.AutoTokenizer.from_pretrained(a.model, local_files_only=True, padding_side="left")
    if a.smoke:
        cfg = transformers.AutoConfig.from_pretrained(a.model, local_files_only=True)
        cfg.update({"hidden_size": 32, "intermediate_size": 64, "num_hidden_layers": 2, "num_attention_heads": 2,
                    "num_key_value_heads": 1, "head_dim": 16, "max_window_layers": 2, "layer_types": ["full_attention"] * 2})
        source = str(Path(a.out) / "tiny")      # saved, then loaded as the real one is: what loading switches on is checked too
        transformers.AutoModelForCausalLM.from_config(cfg).save_pretrained(source)
    else:
        source = a.model
    model = transformers.AutoModelForCausalLM.from_pretrained(source, local_files_only=True,
                                                              dtype=torch.bfloat16 if cuda else torch.float32).to("cuda" if cuda else "cpu")
    answer_tokens = 8 if a.smoke else MAX_ANSWER_TOKENS
    template = {"enable_thinking": False}   # the calls it learns are answered directly, as the main model answers them

    def ids(prompt: List[Dict[str, Any]]) -> Any:
        text = tok.apply_chat_template(prompt, add_generation_prompt=True, tokenize=False, **template)
        return tok(text, return_tensors="pt", add_special_tokens=False)

    def fits(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [r for r in rows if ids(r["prompt"])["input_ids"].shape[1] <= MAX_PROMPT_TOKENS]

    data = Path(a.data)
    every_train, every_hold = read_rows(data / "train.jsonl"), read_rows(data / "holdout.jsonl")
    train, hold = fits(every_train), fits(every_hold)
    left_out = len(every_train) + len(every_hold) - len(train) - len(hold)
    if a.smoke:
        # clipped: on a CPU the trainer scores every prompt token against the whole vocabulary, minutes a step at full length
        train, hold = ([{**r, "prompt": [{**m, "content": str(m["content"])[:200]} for m in r["prompt"]]} for r in rows[:n]]
                       for rows, n in ((train, 4), (hold, 2)))
    if not train or not hold:
        return {"state": "failed", "why": f"{len(train)} training and {len(hold)} held-out prompt(s) fit the model"}

    def measure(m: Any, each: List[float]) -> Dict[str, Any]:
        m.eval()

        def predict(prompt: List[Dict[str, Any]]) -> str:
            enc = ids(prompt).to(m.device)
            with torch.no_grad():
                out = m.generate(**enc, max_new_tokens=answer_tokens, do_sample=False, temperature=None, top_p=None, top_k=None,
                                 use_cache=True, pad_token_id=tok.pad_token_id)
            return tok.decode(out[0, enc["input_ids"].shape[1]:], skip_special_tokens=True)
        return rewards.mean_reward(hold, predict, each)

    t1 = time.time()
    each_base: List[float] = []
    each_after: List[float] = []
    base = measure(model, each_base)
    judged = time.time() - t1
    _say(f"the base model on {len(hold)} held-out prompt(s): {json.dumps(base)} in {judged:.0f} s")

    deadline = t0 + a.minutes * 60 - 1.5 * judged - 30   # time kept for measuring the adapter the same way
    steps = 2 if a.smoke else a.steps

    class Clock(transformers.TrainerCallback):
        def on_step_end(self, args: Any, state: Any, control: Any, **kw: Any) -> Any:
            if time.time() > deadline and not a.smoke:
                control.should_training_stop = True
            return control

        def on_log(self, args: Any, state: Any, control: Any, logs: Any = None, **kw: Any) -> None:
            if logs and "reward" in logs:
                _say(f"step {state.global_step}: reward {float(logs['reward']):.3f}, {time.time() - t0:.0f} s")

    order = balanced(train, steps * PROMPTS_PER_STEP, a.seed)
    dataset = Dataset.from_list([{"prompt": [{"role": str(m["role"]), "content": str(m["content"])} for m in r["prompt"]],
                                  "reference": r["reference"], "kind": r["kind"]} for r in order])
    out = Path(a.out)
    args = trl.GRPOConfig(
        output_dir=str(out / "work"), max_steps=steps, per_device_train_batch_size=a.generations, num_generations=a.generations,
        gradient_accumulation_steps=PROMPTS_PER_STEP, max_completion_length=answer_tokens, learning_rate=LEARNING_RATE,
        lr_scheduler_type="constant", max_grad_norm=0.2, temperature=1.0, logging_steps=1, save_strategy="no", report_to="none",
        bf16=cuda, use_cpu=not cuda, gradient_checkpointing=cuda, seed=a.seed, chat_template_kwargs=template,
        shuffle_dataset=False, disable_tqdm=True)
    trainer = trl.GRPOTrainer(model=model, reward_funcs=reward_function(rewards.reward), args=args, train_dataset=dataset,
                              processing_class=tok, peft_config=peft.LoraConfig(**LORA), callbacks=[Clock()])
    t2 = time.time()
    trainer.train()
    trained = time.time() - t2
    after = measure(trainer.model, each_after)
    _say(f"the adapter on the same prompts: {json.dumps(after)}")
    trainer.save_model(str(out / "adapter"))
    (out / "history.json").write_text(json.dumps(trainer.state.log_history, indent=1), encoding="utf-8")
    res = {"state": "trained", "smoke": bool(a.smoke), "base": base, "adapter": after, "training": trend(trainer.state.log_history),
           "steps": int(trainer.state.global_step), "generations": a.generations, "train_prompts": len(train), "left_out": left_out,
           "recipe": recipe(Path(a.model).name, rewards.FORMAT_REWARD), "rows": held_out_rows(hold, each_base, each_after),
           "train_seconds": round(trained), "seconds": round(time.time() - t0)}
    if cuda:
        res["peak_gb"] = round(torch.cuda.max_memory_reserved() / 1e9, 1)
    (out / "result.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    return res


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="LU6 (b): one GRPO run (the night's worker)")
    ap.add_argument("--data", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--minutes", type=float, default=60.0)
    ap.add_argument("--steps", type=int, default=MAX_STEPS)
    ap.add_argument("--generations", type=int, default=8)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--card", action="store_true", help="with --smoke: the tiny model on the card, as the night runs")
    a = ap.parse_args(list(argv) if argv is not None else None)
    os.environ.update({"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_DATASETS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
                       "TOKENIZERS_PARALLELISM": "false", "PYTHONUTF8": "1",
                       # transformers swaps layers for code fetched from the hub ('kernels') once a model trains on a card:
                       # offline that ended the first night's runs (12-22), and online it would run code nobody pinned
                       "USE_HUB_KERNELS": "NO"})
    if a.smoke and not a.card:
        os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
    _die_with_parent()
    Path(a.out).mkdir(parents=True, exist_ok=True)
    try:
        res = run(a)
    except Exception as exc:  # noqa: BLE001 -- the run must end with a result line
        import traceback
        traceback.print_exc()
        res = {"state": "failed", "why": f"{type(exc).__name__}: {exc}"[:400], "oom": type(exc).__name__ == "OutOfMemoryError"}
    print(RESULT_MARK + json.dumps(res), flush=True)
    return 0 if res["state"] == "trained" else 1


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)   # the stdin watcher and the libraries' threads never hold the card after the result
