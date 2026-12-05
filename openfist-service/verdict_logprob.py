"""verdict_logprob.py -- P6 / G2 (REQUIREMENTS 11fj.3): one verdict call that reads the probability of PASS.

The verifier asked the model three times at temperature 0.7 and took the majority (§11db; ~0.9 s a call). Measured on
the owner's PC 2026-11-30: Ollama 0.40.6 returns token log-probabilities (`logprobs`, `top_logprobs`) -- the reason the wishlist
gave for a second runtime (G2) is already in the one we have. So: one call at temperature 0 with the top alternatives
of each token, and the verdict word's position read as P(PASS) = mass of PASS / (mass of PASS + mass of FAIL). The
confidence is a real number instead of a vote count.

OPENFIST_AGENT_VERDICT_MODE = logprob (the default since 11fj.3.2: on 40 recorded runs the one call agreed with the
three votes' majority on 40, unreadable on none, 0.14 s against 1.28 s) | votes. A runtime or model that gives no
log-probabilities answers None here and the three votes run as before.
"""
import math
import os
from typing import Any, Awaitable, Callable, Dict, List, Optional

CLEAN = 0.85          # below this a PASS is not a clean pass: the critique runs, as it does for a split vote
TOP = 5


def enabled() -> bool:
    return os.getenv("OPENFIST_AGENT_VERDICT_MODE", "logprob").strip().lower() != "votes"


def _word(tok: Any) -> str:
    return str(tok or "").strip().strip('"\'{}:,').strip().upper()


def pass_probability(logprobs: Any) -> Optional[float]:
    """P(PASS) at the first generated token that starts the verdict word (PASS or FAIL), from its top alternatives.
    None when no such token is there (the model said something else), so the caller falls back to votes."""
    for entry in logprobs or []:
        if not isinstance(entry, dict):
            continue
        alts = entry.get("top_logprobs") or [{"token": entry.get("token"), "logprob": entry.get("logprob", 0.0)}]
        # the verdict word is the chosen token -- or, when a grammar forced another token there (Ollama with a JSON
        # schema reports one entry: "{" chosen, the model's own PASS/FAIL among the alternatives; measured 2026-11-30)
        if not (_word(entry.get("token")).startswith(("P", "F")) or any(_word(a.get("token"))[:4] in ("PASS", "FAIL") for a in alts)):
            continue
        mass = {"P": 0.0, "F": 0.0}
        for alt in alts:
            w = _word(alt.get("token"))
            key = "P" if "PASS".startswith(w[:4]) and w[:1] == "P" else ("F" if "FAIL".startswith(w[:4]) and w[:1] == "F" else "")
            if key:
                try:
                    mass[key] += math.exp(float(alt.get("logprob")))
                except (TypeError, ValueError, OverflowError):
                    continue
        total = mass["P"] + mass["F"]
        if total <= 0:
            continue
        return mass["P"] / total
    return None


async def one_call(chat: Callable[..., Awaitable[Dict[str, Any]]], messages: List[Dict[str, str]], model: str,
                   options: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """{"vote": PASS|FAIL, "p_pass": float} from one call, or None (the caller then takes the three votes)."""
    opts = dict(options)
    opts.update(temperature=0.0, _logprobs=TOP)
    opts.pop("seed", None)
    opts.pop("_format", None)         # one plain word: a JSON grammar puts "{" where the verdict's probabilities are
    try:
        data = await chat(messages=messages, model=model, options_override=opts)
    except Exception:  # noqa: BLE001 -- the votes are the fallback, never a failed run
        return None
    p = pass_probability((data or {}).get("logprobs"))
    if p is None:
        return None
    return {"vote": "PASS" if p >= 0.5 else "FAIL", "p_pass": round(p, 4)}
