#!/usr/bin/env python3
"""prefill_probe.py -- G1/P4-E7 and B5/G4 (REQUIREMENTS 11fj.1): what the model runtime reuses between calls, and
what parallel slots give, measured on the machine itself.

Ollama reports `prompt_eval_count` (the prompt tokens it actually computed for a call) and `prompt_eval_duration`.
A cached prefix is not computed again, so the count of the SECOND of two calls that share a prefix says how much of
it was reused. Three shapes, each started from a fresh random salt so one shape never inherits another's cache:

  repeat       the same prompt twice                                  (the ceiling of reuse)
  grow         a task step, then the next step (the same prompt plus one more turn)   (what a task does)
  interleaved  a task step, a side call with a different prefix (a verdict), then the next step
               (what a task does while the chat, the verifier or a plan call runs in between)

`--concurrent N` sends N different generations at once and reports tokens/s per call and in total (B5: what slots
give). Standard library only; talks to the runtime directly (default http://127.0.0.1:11434) with the service's own
context size, so the probe never makes the runtime reload the model with other settings.

    python scripts/bench/prefill_probe.py --model gemma4:26b --ctx 32768 --out evaluation/prefill-<stamp>.json
"""
import argparse
import json
import os
import random
import string
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO = Path(__file__).resolve().parents[2]


CORPUS = [REPO / "REQUIREMENTS.md"]


def corpus(chars: int, offset: int = 0) -> str:
    """Real text of about `chars` characters (the repo's own requirements), so the tokens look like a real prompt."""
    src = CORPUS[0]
    text = src.read_text(encoding="utf-8", errors="replace") if src.exists() else ("lorem ipsum dolor sit amet " * 4000)
    text = " ".join(text.split())
    start = offset % max(1, len(text) - chars - 1)
    return text[start:start + chars]


def salt() -> str:
    return "".join(random.choice(string.ascii_lowercase) for _ in range(12))


class Runtime:
    def __init__(self, api: str, model: str, ctx: int, keep_alive: str = "30m", timeout: float = 600.0):
        self.api, self.model, self.ctx, self.keep_alive, self.timeout = api.rstrip("/"), model, ctx, keep_alive, timeout

    def chat(self, messages: List[Dict[str, str]], predict: int = 8) -> Dict[str, Any]:
        body = {"model": self.model, "messages": messages, "stream": False, "keep_alive": self.keep_alive,
                "options": {"num_ctx": self.ctx, "temperature": 0, "num_predict": predict}}
        req = urllib.request.Request(self.api + "/api/chat", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        t = time.monotonic()
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            out = json.loads(r.read().decode())
        out["_wall_ms"] = (time.monotonic() - t) * 1000
        return out


def measured(r: Dict[str, Any]) -> Dict[str, Any]:
    ns = 1e6
    return {"computed": int(r.get("prompt_eval_count") or 0), "prefill_ms": round((r.get("prompt_eval_duration") or 0) / ns, 1),
            "load_ms": round((r.get("load_duration") or 0) / ns, 1), "decode_tokens": int(r.get("eval_count") or 0),
            "decode_ms": round((r.get("eval_duration") or 0) / ns, 1), "wall_ms": round(r.get("_wall_ms") or 0, 1)}


def step_messages(s: str, stable: str, turns: List[str]) -> List[Dict[str, str]]:
    msgs = [{"role": "system", "content": f"[{s}] You are OpenFist's task worker. " + stable}]
    for i, t in enumerate(turns):
        msgs.append({"role": "user" if i % 2 == 0 else "assistant", "content": t})
    return msgs


def shape(rt: Runtime, name: str, stable: str, t1: str, t2: str, side: str) -> Dict[str, Any]:
    s = salt()
    first = measured(rt.chat(step_messages(s, stable, [t1])))
    if name == "repeat":
        second = measured(rt.chat(step_messages(s, stable, [t1])))
    elif name == "grow":
        second = measured(rt.chat(step_messages(s, stable, [t1, "ok", t2])))
    elif name == "interleaved":
        rt.chat([{"role": "system", "content": f"[{salt()}] Judge PASS or FAIL. " + side}, {"role": "user", "content": "PASS or FAIL?"}])
        second = measured(rt.chat(step_messages(s, stable, [t1, "ok", t2])))
    else:
        raise ValueError(name)
    reused = max(0, first["computed"] - second["computed"]) if name == "repeat" else None
    return {"shape": name, "first": first, "second": second, "reused_tokens": reused}


def concurrent(rt: Runtime, n: int, predict: int = 160) -> Dict[str, Any]:
    results: List[Optional[Dict[str, Any]]] = [None] * n

    def one(i: int) -> None:
        msgs = [{"role": "user", "content": f"[{salt()}] Write {predict} words about the history of the number {i + 7}."}]
        results[i] = measured(rt.chat(msgs, predict=predict))
    t = time.monotonic()
    threads = [threading.Thread(target=one, args=(i,)) for i in range(n)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    wall = time.monotonic() - t
    done = [r for r in results if r]
    tokens = sum(r["decode_tokens"] for r in done)
    per = [round(r["decode_tokens"] / max(0.001, r["decode_ms"] / 1000), 1) for r in done]
    return {"concurrent": n, "wall_s": round(wall, 2), "total_tokens": tokens, "total_tok_s": round(tokens / max(0.001, wall), 1),
            "per_call_tok_s": per}


def vram_mb(api: str) -> Optional[float]:
    try:
        with urllib.request.urlopen(api.rstrip("/") + "/api/ps", timeout=10) as r:
            models = json.loads(r.read().decode()).get("models") or []
        return round(sum(float(m.get("size_vram") or 0) for m in models) / 1e6, 1)
    except Exception:  # noqa: BLE001 -- a probe that cannot read memory still reports its timings
        return None


def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for name in ("repeat", "grow", "interleaved"):
        mine = [r for r in rows if r.get("shape") == name]
        if not mine:
            continue
        out[name] = {
            "first_computed": round(sum(r["first"]["computed"] for r in mine) / len(mine)),
            "second_computed": round(sum(r["second"]["computed"] for r in mine) / len(mine)),
            "second_prefill_ms": round(sum(r["second"]["prefill_ms"] for r in mine) / len(mine), 1),
            "first_prefill_ms": round(sum(r["first"]["prefill_ms"] for r in mine) / len(mine), 1),
        }
    return out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--api", default=os.getenv("OPENFIST_PROBE_API", "http://127.0.0.1:11434"))
    ap.add_argument("--model", default="gemma4:26b")
    ap.add_argument("--ctx", type=int, default=int(os.getenv("OPENFIST_LLM_NUM_CTX", "32768")))
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--concurrent", type=int, default=0, help="also send N generations at once (B5)")
    ap.add_argument("--label", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--corpus", default="", help="a text file to build the prompts from (default: REQUIREMENTS.md)")
    args = ap.parse_args(argv)
    if args.corpus:
        CORPUS[0] = Path(args.corpus)
    rt = Runtime(args.api, args.model, args.ctx)
    stable, t1, t2, side = corpus(13000), corpus(2400, 40000), corpus(1200, 80000), corpus(4800, 120000)
    rt.chat([{"role": "user", "content": "ok"}], predict=1)            # loaded with these settings before timing anything
    rows = [shape(rt, name, stable, t1, t2, side) for _ in range(max(1, args.rounds)) for name in ("repeat", "grow", "interleaved")]
    report = {"label": args.label, "model": args.model, "ctx": args.ctx, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "summary": summarize(rows), "rows": rows, "vram_mb": vram_mb(args.api)}
    if args.concurrent:
        report["concurrent"] = [concurrent(rt, n) for n in sorted({1, args.concurrent})]
    text = json.dumps(report, indent=1)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    brief = {k: report[k] for k in ("label", "summary", "vram_mb")}
    if "concurrent" in report:
        brief["concurrent"] = report["concurrent"]
    print(json.dumps(brief, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
