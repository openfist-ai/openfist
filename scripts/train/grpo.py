r"""LU6 (b) (PLAN 10bh, REQUIREMENTS 11gf, 11gi.3): the training pass -- a LoRA adapter on a small model, taught by code only.

This is the worker. It runs on the trainer's own Python (.venv-trainer), started by the night's step
(scripts/selfimprove/train_night.py), which owns every guard: the night window, his games, his return, the card. The
prompts and the reward are LU6 (a)'s (`rewards.py`): nothing here scores an answer with a model.

    grpo.py --data <dir with train.jsonl, holdout.jsonl> --model <dir> --out <dir> [--minutes 60] [--generations 8]
    grpo.py ... --smoke       # the whole path on the CPU: a tiny random model with the real tokenizer, two steps
    grpo.py ... --smoke --card    # the same on the card (a few hundred MB, under a minute)

Two ways to learn (--method):
  labels (the night's)  the verdict prompts, whose right answer the code knows: the model is moved straight toward that
                        word, PASS and FAIL in equal turns. Seconds a step, and it stops once it has learned them.
  grpo                  several sampled answers a prompt, moved toward the better scored. It learns only where one prompt's
                        answers differ, and measured 12-28 none did (`--probe`: 66 prompts asked 8 times, 0 split; the
                        untrained model says PASS to every file task). Kept for LU6 (d), where no right answer is known.

One run: the base model's greedy answers on the held-out prompts are scored, then the training until its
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
TEMPERATURE = 1.0
LORA = {"r": 16, "lora_alpha": 32, "lora_dropout": 0.0, "task_type": "CAUSAL_LM",
        "target_modules": ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]}
METHODS = ("labels", "grpo")
LABEL_STEPS = 40                # set before any held-out score was seen, and not tuned on them: the gate judges with those
LABEL_PROMPTS = 8               # prompts a step
LABEL_RATE = 1e-4
LABEL_LEARNED = 0.02            # the training loss (mean of 3 steps) at which a round is done: more only memorises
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


def probe_id(model: str, format_reward: float, temperature: float, answers: int) -> str:
    """What a kept probe was measured with: another model, reward, temperature or number of answers asks again."""
    return hashlib.sha256(json.dumps([model, format_reward, temperature, answers, MAX_ANSWER_TOKENS]).encode("utf-8")).hexdigest()[:16]


def read_probe(path: Path, pid: str) -> Dict[str, List[float]]:
    """"<prompt key>:<right answer>" -> the untrained model's scores. A line cut off by a stop is skipped."""
    got: Dict[str, List[float]] = {}
    if not Path(path).is_file():
        return got
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(line)
            if e["id"] == pid:
                got[e["key"]] = [float(x) for x in e["scores"]]
        except (ValueError, KeyError, TypeError):
            continue
    return got


def probe_key(row: Dict[str, Any]) -> str:
    return f"{row['key']}:{row['reference']}"


def probe(rows: Sequence[Dict[str, Any]], path: Path, pid: str, sample: Callable[[Dict[str, Any]], List[float]],
          until: float, clock: Callable[[], float] = time.time) -> Dict[str, List[float]]:
    """The untrained model's scores on each prompt, asked once ever: it never changes, so what a night measured is kept,
    a prompt at a time (his game may stop it anywhere). Stops asking at `until`."""
    known = read_probe(path, pid)
    with open(path, "a", encoding="utf-8") as fh:
        # the quick ones first (a verdict is one word, a second; a plan can be 30): a short pass still learns the most
        for r in sorted(rows, key=lambda r: (r["kind"] != "label", sum(len(str(m["content"])) for m in r["prompt"]))):
            if probe_key(r) in known:
                continue
            if clock() > until:
                break
            known[probe_key(r)] = scores = [float(x) for x in sample(r)]
            fh.write("\n" + json.dumps({"id": pid, "key": probe_key(r), "scores": scores}))
            fh.flush()
    return known


def teaches(scores: Optional[Sequence[float]]) -> bool:
    """GRPO learns from the difference between one prompt's answers: all right, or all wrong, moves nothing."""
    return bool(scores) and max(scores) - min(scores) > 1e-6


def supply_report(rows: Sequence[Dict[str, Any]], known: Dict[str, List[float]]) -> Dict[str, Dict[str, int]]:
    """Per profile and right answer: how many prompts were asked, already always right, never right, and teach."""
    out: Dict[str, Dict[str, int]] = {}
    for r in rows:
        scores = known.get(probe_key(r))
        if not scores:
            continue
        c = out.setdefault(f"{r['profile']}/{r['reference']}", {"asked": 0, "always_right": 0, "never_right": 0, "teach": 0})
        c["asked"] += 1
        c["always_right"] += min(scores) >= 1.0
        c["never_right"] += max(scores) < 1.0
        c["teach"] += teaches(scores)
    return dict(sorted(out.items()))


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


def recipe(model: str, format_reward: float, method: str = "grpo") -> str:
    """What the nights must share for their scores to be pooled (grpo_gate.py). How many answers fit on the card is not in it."""
    parts = [method, model, LORA, LABEL_RATE, LABEL_STEPS, LABEL_PROMPTS, LABEL_LEARNED, MAX_PROMPT_TOKENS] if method == "labels" else [
        method, model, format_reward, LORA, LEARNING_RATE, MAX_STEPS, PROMPTS_PER_STEP, MAX_PROMPT_TOKENS, MAX_ANSWER_TOKENS]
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


def learned(history: Sequence[Dict[str, Any]]) -> bool:
    """Judged by the training loss alone: the held-out prompts are the gate's and never decide when to stop."""
    last = [float(h["loss"]) for h in history[-3:]]
    return len(last) == 3 and sum(last) / 3 < LABEL_LEARNED


def learn_labels(torch: Any, peft: Any, model: Any, tok: Any, ids: Callable[..., Any], order: Sequence[Dict[str, Any]],
                 deadline: float, cuda: bool) -> Tuple[Any, List[Dict[str, Any]]]:
    """The LoRA adapter taught the code's own word for each prompt of `order`, LABEL_PROMPTS a step; stops at `deadline`."""
    model = peft.get_peft_model(model, peft.LoraConfig(**LORA))
    model.enable_input_require_grads()
    model.gradient_checkpointing_enable()
    model.config.use_cache = False
    model.train()
    weights = [p for p in model.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(weights, lr=LABEL_RATE)
    history: List[Dict[str, Any]] = []
    t0 = time.time()
    for at in range(0, len(order), LABEL_PROMPTS):
        if time.time() > deadline or learned(history):
            break
        group, total = order[at:at + LABEL_PROMPTS], 0.0
        for r in group:
            asked = ids(r["prompt"])["input_ids"]
            word = tok(str(r["reference"]) + tok.eos_token, return_tensors="pt", add_special_tokens=False)["input_ids"]
            both, n = torch.cat([asked, word], dim=1).to(model.device), word.shape[1]
            with torch.autocast("cuda" if cuda else "cpu", dtype=torch.bfloat16, enabled=cuda):
                logits = model(input_ids=both, logits_to_keep=n + 1).logits[0, :-1]    # only the word's own places
            loss = torch.nn.functional.cross_entropy(logits.float(), both[0, -n:])
            (loss / len(group)).backward()
            total += float(loss.detach())
        torch.nn.utils.clip_grad_norm_(weights, 1.0)
        opt.step()
        opt.zero_grad(set_to_none=True)
        history.append({"step": len(history) + 1, "loss": round(total / len(group), 4), "seconds": round(time.time() - t0, 1)})
        if len(history) % 10 == 1:
            _say(f"step {len(history)}: loss {history[-1]['loss']}, {history[-1]['seconds']:.0f} s")
    model.gradient_checkpointing_disable()
    model.config.use_cache = True
    return model, history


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
    if a.method == "labels" and not a.probe:    # a step's rewarded action is the main model's own: the gate never judges it
        every_train, every_hold = ([r for r in rows if r["kind"] == "label"] for rows in (every_train, every_hold))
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

    pid = probe_id(Path(a.model).name + ("-smoke" if a.smoke else ""), rewards.FORMAT_REWARD, a.temperature, a.generations)

    def sample(row: Dict[str, Any]) -> List[float]:
        """The answers a training step would draw for this prompt, scored."""
        model.eval()
        enc = ids(row["prompt"]).to(model.device)
        with torch.no_grad():
            got = model.generate(**enc, max_new_tokens=answer_tokens, do_sample=True, temperature=a.temperature, top_p=1.0, top_k=0,
                                 num_return_sequences=a.generations, use_cache=True, pad_token_id=tok.pad_token_id)
        return [rewards.reward(t, row) for t in tok.batch_decode(got[:, enc["input_ids"].shape[1]:], skip_special_tokens=True)]

    torch.manual_seed(a.seed)
    probe_file = Path(a.probe_file or Path(a.out) / "probe.jsonl")
    if a.probe:
        known = probe(train + hold, probe_file, pid, sample, t0 + a.minutes * 60)
        asked = sum(1 for r in train + hold if probe_key(r) in known)
        return {"state": "probed", "asked": asked, "of": len(train) + len(hold), "supply": supply_report(train + hold, known),
                "temperature": a.temperature, "seconds": round(time.time() - t0)}

    t1 = time.time()
    out = Path(a.out)

    def finish(history: List[Dict[str, Any]], done: int, moved: Dict[str, Any], after: Dict[str, Any], trained: float) -> Dict[str, Any]:
        (out / "history.json").write_text(json.dumps(history, indent=1), encoding="utf-8")
        res = {"state": "trained", "method": a.method, "smoke": bool(a.smoke), "base": base, "adapter": after, "training": moved,
               "steps": done, "generations": a.generations, "train_prompts": len(train), "left_out": left_out,
               "recipe": recipe(Path(a.model).name, rewards.FORMAT_REWARD, a.method), "rows": held_out_rows(hold, each_base, each_after),
               "train_seconds": round(trained), "seconds": round(time.time() - t0)}
        if cuda:
            res["peak_gb"] = round(torch.cuda.max_memory_reserved() / 1e9, 1)
        (out / "result.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
        return res

    each_base: List[float] = []
    each_after: List[float] = []
    base = measure(model, each_base)
    judged = time.time() - t1
    _say(f"the base model on {len(hold)} held-out prompt(s): {json.dumps(base)} in {judged:.0f} s")

    deadline = t0 + a.minutes * 60 - 1.5 * judged - 30   # time kept for measuring the adapter the same way
    steps = 2 if a.smoke else a.steps or (LABEL_STEPS if a.method == "labels" else MAX_STEPS)

    class Clock(transformers.TrainerCallback):
        def on_step_end(self, args: Any, state: Any, control: Any, **kw: Any) -> Any:
            if time.time() > deadline and not a.smoke:
                control.should_training_stop = True
            return control

        def on_log(self, args: Any, state: Any, control: Any, logs: Any = None, **kw: Any) -> None:
            if logs and "reward" in logs:
                _say(f"step {state.global_step}: reward {float(logs['reward']):.3f}, {time.time() - t0:.0f} s")

    if a.method == "labels":
        t2 = time.time()
        model, history = learn_labels(torch, peft, model, tok, ids, balanced(train, steps * LABEL_PROMPTS, a.seed), deadline, cuda)
        trained = time.time() - t2
        after = measure(model, each_after)
        _say(f"the adapter on the same prompts: {json.dumps(after)}")
        model.save_pretrained(str(out / "adapter"))
        return finish(history, len(history), {"steps": len(history), "first": history[0]["loss"], "last": history[-1]["loss"]} if history else {"steps": 0}, after, trained)

    order = balanced(train, steps * PROMPTS_PER_STEP, a.seed)
    dataset = Dataset.from_list([{"prompt": [{"role": str(m["role"]), "content": str(m["content"])} for m in r["prompt"]],
                                  "reference": r["reference"], "kind": r["kind"]} for r in order])
    args = trl.GRPOConfig(
        output_dir=str(out / "work"), max_steps=steps, per_device_train_batch_size=a.generations, num_generations=a.generations,
        gradient_accumulation_steps=PROMPTS_PER_STEP, max_completion_length=answer_tokens, learning_rate=LEARNING_RATE,
        lr_scheduler_type="constant", max_grad_norm=0.2, temperature=a.temperature, logging_steps=1, save_strategy="no", report_to="none",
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
    return finish(trainer.state.log_history, int(trainer.state.global_step), trend(trainer.state.log_history), after, trained)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="LU6 (b): one training run (the night's worker)")
    ap.add_argument("--data", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--minutes", type=float, default=60.0)
    ap.add_argument("--steps", type=int, default=0, help="0 = the method's own")
    ap.add_argument("--method", choices=METHODS, default=METHODS[0])
    ap.add_argument("--generations", type=int, default=8)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--temperature", type=float, default=TEMPERATURE)
    ap.add_argument("--probe", action="store_true", help="only ask the untrained model which prompts split its answers; train nothing")
    ap.add_argument("--probe-file", default="", help="where the probe's scores are kept between runs")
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
    return 0 if res["state"] in ("trained", "probed") else 1


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)   # the stdin watcher and the libraries' threads never hold the card after the result
