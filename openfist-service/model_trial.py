"""model_trial.py -- 11fr SI5: a newer open model gets a bench night before it replaces anything.

The owner, 2026-12-06 (REQUIREMENTS 11fr, PLAN 10au SI5): "a newer open model found by the catalog refresh gets a bench
night before it replaces anything". The catalog (model-catalog.json: his file, kept true by "refresh the model list"
(11de) and grown by releases) is where a newer model is found; the night's bench is what decides.

A candidate for the main model is a catalog entry that
  * has the "main" role;
  * is newer than the main model: the same family line one generation on (the family's name with its version number
    taken out is the line: gemma4 -> gemma5, qwen3.5 -> qwen3.6, qwen2.5-coder -> qwen3-coder), or it names the main
    model or its family in `supersedes` (a release can say so across lines);
  * is a like-for-like size: SIZE_MIN..SIZE_MAX times the main model's size, so it fits where the main fits and the
    brain does not shrink to half on a short bench;
  * is not disabled (OPENFIST_MODELS_DISABLED) and was never tried by a night (the ledger: a model is not tried twice).
An INSTALLED candidate is tried by the night like a setting: the knob is OLLAMA_MODEL (self_improve.MODEL_KNOB, on the
trial surface but never proposed from a failure), the gate is self_improve.gate_model (nothing that passed now fails on
either set, not more than 1.25x the bench's time, and a task newly passing or 15 % faster). Kept = OLLAMA_MODEL in the
.env block, so "undo the last self change" and the real-runs probation work as for any setting. A candidate not on this
PC is never downloaded by the night (10-20 GB is his call): the night names it and a tray note says how to get it.

PLAN 10bd GW4, the owner 2026-12-10: model switches have two modes, "automatic and user approves ... What I want is
automatic". OPENFIST_MODEL_SWITCH=auto (the default) keeps a winner by itself, as above; =ask holds a winner for his OK:
the night records the win but keeps nothing, and a tray note says how to switch (or how to let it switch by itself).

No web framework here: the host's night driver (scripts/selfimprove/loop.py, Python 3.9) imports this module.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

KNOB = "OLLAMA_MODEL"
SWITCH_KEY = "OPENFIST_MODEL_SWITCH"
_ASK_WORDS = {"ask", "approve", "approves", "approval", "manual", "user", "user approves", "you approve"}
SIZE_MIN = 0.6
SIZE_MAX = 1.25
_GIB = float(1 << 30)
_LINE_RE = re.compile(r"^(?P<base>[a-z]+(?:-[a-z]+)*?)(?P<ver>\d+(?:\.\d+)*)(?P<rest>(?:-[a-z0-9.]+)*)$")
_OFF = {"0", "false", "no", "off"}


def enabled(value: Any) -> bool:
    """OPENFIST_MODEL_TRIALS: on unless set off (autonomous by default; the night only ever tries a model already here)."""
    return str(value if value is not None else "").strip().lower() not in _OFF


def norm(name: Any) -> str:
    """One spelling per model: lower case, and Ollama's implied ':latest' written out."""
    n = str(name or "").strip().lower()
    return n if ":" in n or not n else n + ":latest"


def line_of(family: Any) -> Optional[Tuple[str, Tuple[int, ...]]]:
    """(the family line, its generation) -- gemma4 -> ('gemma*', (4,)); qwen3.6 -> ('qwen*', (3, 6));
    qwen2.5-coder -> ('qwen*-coder', (2, 5)). A family with no version number (mistral-small, gpt-oss) has no line."""
    m = _LINE_RE.match(str(family or "").strip().lower())
    if not m:
        return None
    return m.group("base") + "*" + m.group("rest"), tuple(int(x) for x in m.group("ver").split("."))


def _family(entry: Dict[str, Any]) -> str:
    return str(entry.get("family") or str(entry.get("name") or "").split(":", 1)[0]).strip().lower()


def _supersedes(entry: Dict[str, Any]) -> List[str]:
    raw = entry.get("supersedes") or []
    return [str(x).strip().lower() for x in ([raw] if isinstance(raw, str) else raw) if str(x).strip()]


def tried(entries: Iterable[Dict[str, Any]]) -> set:
    """Every model a night has tried, kept or not: a model is benched once (the bench does not change between nights)."""
    out: set = set()
    for entry in entries or []:
        for p in entry.get("proposals") or []:
            if str(p.get("knob") or "") == KNOB and p.get("to"):
                out.add(norm(p["to"]))
    return out


def plan(catalog: Sequence[Dict[str, Any]], main: str, installed: Optional[Dict[str, int]], *,
         disabled: Iterable[str] = (), tried_models: Iterable[str] = ()) -> Dict[str, Any]:
    """What the night does about the main model. `installed` is {name: size in bytes} from the model runtime, or None
    when it could not be asked. Returns {main, try, waiting, candidates, why}: `try` is the one installed candidate the
    night benches (newest first), `waiting` the newer ones not on this PC."""
    main_n = norm(main)
    out: Dict[str, Any] = {"main": main_n, "try": None, "waiting": [], "candidates": [], "why": ""}
    if not main_n:
        out["why"] = "no main model is set"
        return out
    models = [m for m in catalog or [] if isinstance(m, dict) and m.get("name")]
    mine = next((m for m in models if norm(m["name"]) == main_n), None)
    main_family = _family(mine) if mine else main_n.split(":", 1)[0]
    main_line = line_of(main_family)
    main_size = float((installed or {}).get(main_n) or (mine or {}).get("size") or 0)
    off = {norm(d) for d in disabled or [] if str(d).strip()}
    done = {norm(t) for t in tried_models or []}
    found = []
    for m in models:
        name = norm(m["name"])
        if name == main_n or "main" not in (m.get("roles") or []):
            continue
        line = line_of(_family(m))
        named = main_n in {norm(s) for s in _supersedes(m)} or main_family in _supersedes(m)
        newer = bool(main_line and line and line[0] == main_line[0] and line[1] > main_line[1])
        if not (named or newer):
            continue
        size = float((installed or {}).get(name) or m.get("size") or 0)
        if main_size and size and not (SIZE_MIN * main_size <= size <= SIZE_MAX * main_size):
            continue
        if name in off or name in done:
            continue
        found.append({"name": name, "size_gib": round(size / _GIB, 1) if size else None,
                      "installed": installed is not None and name in installed, "gen": line[1] if line else (),
                      "why": "named as its successor" if named else f"{_family(m)} is newer than {main_family}"})
    found.sort(key=lambda c: c["gen"], reverse=True)
    for c in found:
        c.pop("gen", None)
    out["candidates"] = found
    if not found:
        out["why"] = (f"{main_n} is the newest main model of its line in the catalog" if main_line or mine else
                      f"{main_n} is not in the catalog and no entry names it, so nothing is newer by the catalog's word")
        return out
    if installed is None:
        out["why"] = "the model runtime could not be asked which models are on this PC, so nothing is tried tonight"
        return out
    ready = [c for c in found if c["installed"]]
    out["waiting"] = [c for c in found if not c["installed"]]
    if ready:
        out["try"] = ready[0]["name"]
        out["why"] = f"{ready[0]['name']} is on this PC and {ready[0]['why']}: it gets tonight's bench"
    else:
        w = out["waiting"][0]
        out["why"] = f"{w['name']} ({w['why']}) is in the catalog but not on this PC"
    return out


def proposal(p: Dict[str, Any]) -> Dict[str, Any]:
    """The night's one change on a model night, in the ledger's proposal shape."""
    return {"knob": KNOB, "from": p["main"], "to": p["try"], "category": "model", "task": "",
            "because": f"a newer model in the catalog gets a bench night before it replaces anything: {p['why']}"}


def installed_from_tags(payload: Any) -> Dict[str, int]:
    """Ollama's /api/tags answer -> {name: size}."""
    out: Dict[str, int] = {}
    for m in (payload or {}).get("models") or []:
        if isinstance(m, dict) and m.get("name"):
            out[norm(m["name"])] = int(m.get("size") or 0)
    return out


def read_catalog(text: str) -> List[Dict[str, Any]]:
    try:
        data = json.loads(text or "{}")
    except ValueError:
        return []
    models = data.get("models") if isinstance(data, dict) else data
    return [m for m in models or [] if isinstance(m, dict)]


def switch_mode(value: Any) -> str:
    """10bd GW4: "ask" when he chose to approve model switches, else "auto" (his choice, and the default)."""
    return "ask" if str(value if value is not None else "").strip().lower() in _ASK_WORDS else "auto"


def held_for_ok(verdict: Dict[str, Any], mode: str) -> Dict[str, Any]:
    """10bd GW4: the gate's verdict on a model night, as the switch mode lets it stand. In "ask" mode a winner is not
    kept: the verdict says it won and waits for his OK (`awaiting_ok`); a loser, or "auto" mode, is unchanged."""
    if mode != "ask" or not verdict.get("keep"):
        return verdict
    return {**verdict, "keep": False, "awaiting_ok": True,
            "reason": f"won the bench ({verdict.get('reason') or 'kept by the gate'}); waiting for your OK ({SWITCH_KEY}=ask)"}


def awaiting_text(result: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """10bd GW4: (title, detail) of the tray note for a model that won a night and waits for his OK, or None."""
    verdict = result.get("verdict") if isinstance(result, dict) else None
    model = result.get("model") if isinstance(result, dict) else None
    if not isinstance(verdict, dict) or not verdict.get("awaiting_ok") or not isinstance(model, dict) or not model.get("try"):
        return None
    to, main = str(model.get("try")), str(model.get("main") or "the main model")
    return ("A newer model won last night's bench and waits for your OK",
            f"{to} passed everything {main} passed on the night's bench and was not slower. You chose to approve model "
            f"switches ({SWITCH_KEY}=ask), so nothing changed: to switch, make {to} the main model in Settings -> Models. "
            f"To let me keep a winner by myself, set {SWITCH_KEY}=auto.")


def tray_text(p: Dict[str, Any]) -> Optional[Tuple[str, str, str]]:
    """(tag, title, detail) for the first newer model that waits for a download, or None."""
    waiting = [w for w in p.get("waiting") or [] if isinstance(w, dict) and w.get("name")]
    if not waiting:
        return None
    w = waiting[0]
    size = f" (about {w['size_gib']:g} GB)" if w.get("size_gib") else ""
    return (str(w["name"]), "A newer model is in the catalog",
            f"{w['name']}{size} is newer than {p.get('main')}. Download it in Settings -> Models (type its name in the "
            "download box) and the next night benches it before it replaces anything; nothing changes until it wins.")
