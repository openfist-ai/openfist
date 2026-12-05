"""Model management: choose, download, enable, disable, swap and delete models — from Settings.

REQUIREMENTS.md section 11p (stated 2026-09-07): "we need the ability to swap out models via
setting and pull them down from Ollama" and "expand openfist's ability to swap out
download/enable/disable/swap-out/delete AI models".

Design, in one place so it can be tested without a running Ollama:

* A **role** is a job a model holds: ``main`` (the model every call defaults to), ``planning``
  (the planner), ``fast`` (cheap calls: verifier votes, summaries, cascade drafts) and ``final``
  (the answer synthesis). Each role is one ``.env`` key, read by the service at call time, so a
  role change applies the moment the environment is updated — no container recreate.
* **Disabled** is state OpenFist keeps (``OPENFIST_MODELS_DISABLED``), not something Ollama knows.
  A disabled model stays on disk and is invisible to every chooser: it cannot hold a role and it
  is dropped from the fallback chain (``filter_enabled`` is the one door the choosers go through).
* ``set_role`` is the only code path that changes a role, and it refuses a name that is not on
  disk or is disabled. ``delete_check`` refuses to delete a model that holds a role.
* A **pull** is a job that lives in the service, not in the browser tab: progress is Ollama's own
  stream (status, layer digest, completed/total), the UI re-attaches by polling, and the outcome
  is what Ollama said — an error is an error, never "done". Pulling reaches registry.ollama.ai:
  it is an outbound path (section "Data locality"), so it only happens on an explicit request and
  every pull is logged with its destination.
* VRAM honesty: ``fit`` compares a model's on-disk size against free VRAM now and against free
  VRAM after Ollama swaps out what it has resident. Sizes are Ollama's numbers, not guesses.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

LOGGER = logging.getLogger("openfist.models")
EGRESS_LOGGER = logging.getLogger("openfist.egress")

ROLE_KEYS: Dict[str, str] = {
    "main": "OLLAMA_MODEL",
    "planning": "OPENFIST_AGENT_PLANNING_MODEL",
    "fast": "OPENFIST_AGENT_FAST_MODEL",
    "final": "OPENFIST_AGENT_FINAL_MODEL",
}
ROLE_HELP: Dict[str, str] = {
    "main": "Every call defaults to this model; the planner, final answer and chat use it unless a role below overrides.",
    "planning": "Decides each step of a task. Empty means: use the main model.",
    "fast": "Cheap calls: verifier votes, search summaries, first drafts. A small model (1-4B) that stays resident. Empty means: use the main model.",
    "final": "Writes the final answer from the evidence. Empty means: use the main model.",
}
DISABLED_KEY = "OPENFIST_MODELS_DISABLED"
PULL_REGISTRY = "registry.ollama.ai"


# ----------------------------------------------------------------------------- names

def normalise(name: str) -> str:
    """Ollama treats ``gemma4`` and ``gemma4:latest`` as the same model; so do we."""
    name = (name or "").strip()
    if name.endswith(":latest"):
        name = name[: -len(":latest")]
    return name.lower()


def same_model(a: str, b: str) -> bool:
    return bool(a) and bool(b) and normalise(a) == normalise(b)


def parse_csv(value: str) -> List[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]


# ----------------------------------------------------------------------------- state from env

def disabled_models(env: Mapping[str, str]) -> List[str]:
    return parse_csv(env.get(DISABLED_KEY, ""))


def is_disabled(name: str, env: Mapping[str, str]) -> bool:
    return any(same_model(name, d) for d in disabled_models(env))


def roles_from_env(env: Mapping[str, str], default_main: str = "gemma4") -> Dict[str, str]:
    roles = {role: (env.get(key, "") or "").strip() for role, key in ROLE_KEYS.items()}
    if not roles["main"]:
        roles["main"] = default_main
    return roles


def roles_held_by(name: str, roles: Mapping[str, str]) -> List[str]:
    return [role for role, holder in roles.items() if same_model(name, holder)]


def filter_enabled(candidates: Iterable[str], env: Mapping[str, str]) -> List[str]:
    """The one door every chooser goes through: a disabled model is never a candidate."""
    disabled = disabled_models(env)
    return [c for c in candidates if c and not any(same_model(c, d) for d in disabled)]


def enabled_or(name: str, fallback: str, env: Mapping[str, str]) -> str:
    """A role whose holder was disabled falls back rather than failing every call."""
    if name and is_disabled(name, env):
        return fallback
    return name


# ----------------------------------------------------------------------------- decisions

def set_role(role: str, name: str, on_disk: Iterable[str], env: Mapping[str, str]) -> Dict[str, str]:
    """Return the ``.env`` change that gives ``role`` to ``name``. Raises ValueError with the
    reason otherwise. ``name`` may be empty for the non-main roles (meaning: use the main model)."""
    if role not in ROLE_KEYS:
        raise ValueError(f"unknown role {role!r}; roles are {', '.join(ROLE_KEYS)}")
    name = (name or "").strip()
    if not name:
        if role == "main":
            raise ValueError("the main role cannot be empty")
        return {ROLE_KEYS[role]: ""}
    disk = list(on_disk)
    match = next((m for m in disk if same_model(m, name)), None)
    if match is None:
        raise ValueError(f"{name} is not on disk; pull it first (Ollama has: {', '.join(disk) or 'nothing'})")
    if is_disabled(match, env):
        raise ValueError(f"{match} is disabled; enable it before giving it a role")
    return {ROLE_KEYS[role]: match}


def disable_check(name: str, env: Mapping[str, str], default_main: str = "gemma4") -> Tuple[bool, str]:
    held = roles_held_by(name, roles_from_env(env, default_main))
    if held:
        return False, f"{name} holds the {', '.join(held)} role{'s' if len(held) > 1 else ''}; give the role to another model first"
    return True, ""


def disabled_after(name: str, env: Mapping[str, str], disable: bool) -> Dict[str, str]:
    current = disabled_models(env)
    if disable:
        if not any(same_model(name, d) for d in current):
            current.append(name.strip())
    else:
        current = [d for d in current if not same_model(name, d)]
    return {DISABLED_KEY: ",".join(current)}


def delete_check(name: str, env: Mapping[str, str], default_main: str = "gemma4") -> Tuple[bool, str]:
    held = roles_held_by(name, roles_from_env(env, default_main))
    if held:
        return False, f"{name} holds the {', '.join(held)} role{'s' if len(held) > 1 else ''}; it cannot be deleted until another model takes it"
    return True, ""


# ----------------------------------------------------------------------------- VRAM honesty

def fit(size_bytes: int, gpu: Mapping[str, Any], resident: Iterable[Mapping[str, Any]],
        already_resident: bool, headroom_mb: int = 512) -> Dict[str, Any]:
    """Will this model load? Uses the broker's free number and Ollama's own resident sizes."""
    size_mb = int((size_bytes or 0) / (1024 * 1024))
    if already_resident:
        return {"size_mb": size_mb, "now": True, "after_swap": True, "reason": "resident on the GPU now"}
    if not gpu.get("available"):
        return {"size_mb": size_mb, "now": None, "after_swap": None,
                "reason": "no GPU reading" + (f": {gpu.get('detail')}" if gpu.get("detail") else "")}
    free_mb = int(gpu.get("mb") or 0)
    swappable_mb = sum(int((m.get("size_vram") or m.get("size") or 0) / (1024 * 1024)) for m in resident)
    now = size_mb + headroom_mb <= free_mb
    after = size_mb + headroom_mb <= free_mb + swappable_mb
    if now:
        reason = f"fits now: {size_mb:,} MB into {free_mb:,} MB free"
    elif after:
        reason = f"fits after Ollama unloads what is resident ({swappable_mb:,} MB): needs {size_mb:,} MB, {free_mb:,} MB free now"
    else:
        total = int(gpu.get("total_mb") or 0)
        reason = (f"does not fit: needs {size_mb:,} MB, {free_mb:,} MB free even after unloading "
                  f"({swappable_mb:,} MB resident" + (f", {total:,} MB card" if total else "") + ")")
    return {"size_mb": size_mb, "now": now, "after_swap": after, "reason": reason}


def catalog(tags: Iterable[Mapping[str, Any]], resident: Iterable[Mapping[str, Any]], gpu: Mapping[str, Any],
            env: Mapping[str, str], default_main: str = "gemma4") -> Dict[str, Any]:
    """Everything Settings shows, computed once: rows, roles, disabled, and whether each fits."""
    resident = list(resident)
    roles = roles_from_env(env, default_main)
    rows: List[Dict[str, Any]] = []
    for m in tags:
        name = str(m.get("name") or m.get("model") or "")
        details = m.get("details") or {}
        here = next((r for r in resident if same_model(str(r.get("name") or r.get("model") or ""), name)), None)
        rows.append({
            "name": name,
            "size": int(m.get("size") or 0),
            "family": details.get("family") or "",
            "parameter_size": details.get("parameter_size") or "",
            "quantization": details.get("quantization_level") or "",
            "modified_at": m.get("modified_at") or "",
            "resident": here is not None,
            "resident_vram_mb": int((here.get("size_vram") or 0) / (1024 * 1024)) if here else 0,
            "roles": roles_held_by(name, roles),
            "disabled": is_disabled(name, env),
            "fit": fit(int(m.get("size") or 0), gpu, resident, here is not None),
        })
    rows.sort(key=lambda r: (not r["roles"], r["disabled"], r["name"]))
    missing = {role: holder for role, holder in roles.items()
               if holder and not any(same_model(holder, r["name"]) for r in rows)}
    return {
        "models": rows,
        "roles": roles,
        "role_keys": dict(ROLE_KEYS),
        "role_help": dict(ROLE_HELP),
        "roles_missing_on_disk": missing,   # a role pointing at a model Ollama does not have: say so
        "disabled": disabled_models(env),
        "gpu": {"available": bool(gpu.get("available")), "free_mb": int(gpu.get("mb") or 0),
                "total_mb": int(gpu.get("total_mb") or 0), "detail": gpu.get("detail") or ""},
    }


# ----------------------------------------------------------------------------- pull jobs

class PullJobs:
    """Pulls run in the service and outlive the page. One job per model name at a time."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._clock = clock

    def start(self, name: str, requested_by: str = "settings") -> Dict[str, Any]:
        key = normalise(name)
        with self._lock:
            existing = self._jobs.get(key)
            if existing and existing["state"] == "running":
                return existing
            job = {
                "name": name.strip(), "state": "running", "status": "starting",
                "completed": 0, "total": 0, "percent": 0, "digest": "",
                "error": "", "started_at": self._clock(), "finished_at": None,
                "egress": {"destination": PULL_REGISTRY, "why": f"explicit pull from {requested_by}"},
            }
            self._jobs[key] = job
        EGRESS_LOGGER.info("egress: ollama pull %s -> %s (%s)", name.strip(), PULL_REGISTRY, job["egress"]["why"])
        return job

    def progress(self, name: str, event: Mapping[str, Any]) -> None:
        job = self._jobs.get(normalise(name))
        if not job:
            return
        if event.get("error"):
            job.update({"state": "failed", "error": explain_pull_error(str(event["error"])), "finished_at": self._clock()})
            return
        status = str(event.get("status") or "")
        if status:
            job["status"] = status
        if event.get("digest"):
            job["digest"] = str(event["digest"])
        total = int(event.get("total") or 0)
        completed = int(event.get("completed") or 0)
        if total:
            job["total"] = total
            job["completed"] = completed
            job["percent"] = int(min(100, max(0, completed * 100 // total)))

    def finish(self, name: str, ok: bool, error: str = "") -> None:
        job = self._jobs.get(normalise(name))
        if not job:
            return
        if job["state"] != "running":
            return   # already failed from a progress event; keep Ollama's own message
        job.update({
            "state": "done" if ok else "failed",
            "error": "" if ok else (error or "pull ended without success"),
            "finished_at": self._clock(),
        })
        if ok:
            job["percent"] = 100
            job["status"] = "success"

    def get(self, name: str) -> Optional[Dict[str, Any]]:
        return self._jobs.get(normalise(name))

    def all(self) -> List[Dict[str, Any]]:
        return sorted(self._jobs.values(), key=lambda j: j["started_at"], reverse=True)

    def forget(self, name: str) -> None:
        with self._lock:
            self._jobs.pop(normalise(name), None)


def explain_pull_error(error: str) -> str:
    """11dg: Ollama's own words, plus the one sentence that says what to do when the words alone do not. The registry
    answers 412 "requires a newer version of Ollama" for a model newer than the runtime (gemma4:12b on 0.20.2)."""
    text = str(error or "").strip()
    if "newer version of ollama" in text.lower():
        return ("This model needs a newer Ollama than the one OpenFist runs. The version is pinned in llm/Dockerfile "
                "(OLLAMA_VERSION); raise it, restart the stack, and download again. Ollama said: "
                + " ".join(text.split())[:200])
    return text


def pull_succeeded(final_event: Optional[Mapping[str, Any]]) -> bool:
    """Ollama ends a good pull with {"status": "success"}. Anything else is not success."""
    return bool(final_event) and str(final_event.get("status") or "").lower() == "success" and not final_event.get("error")


# ----------------------------------------------------------------------------- the downloadable catalog (11an)
# Stated 2026-09-10: "I want an AI models list function to be able to type the first few letters of a
# model and the download link is selectable."
#
# The list is a FILE in the repo (`model-catalog.json`), mounted read-only, and typing filters it
# here in the service. No keystroke reaches the network: the registry has no search API worth
# depending on, and per-keystroke egress would break "local by default" for a convenience feature.
# It is a suggestion list, never a whitelist -- `pull` does not consult it, so any tag Ollama
# accepts can still be typed. Sizes are the published download size of the default tag, so every
# suggestion carries `size_source: "catalog"`: approximate until the model is on disk, at which
# point Ollama's own number takes over.
import json  # noqa: E402  (kept next to the code that uses it)
import re  # noqa: E402
from pathlib import Path  # noqa: E402

CATALOG_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*(:[a-z0-9][a-z0-9._-]*)?$")
CATALOG_SUGGESTION_LIMIT = 8
_PARAM_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([bm])", re.IGNORECASE)


class CatalogError(ValueError):
    """A catalog entry that could not work, or could mislead."""


def parameter_billions(parameter_size: str) -> float:
    """'8B' -> 8.0, '137M' -> 0.137, '30B-A3B' -> 30.0. Used to order a family sensibly (a plain
    name sort puts 14b before 4b, which is exactly wrong when you are choosing by size)."""
    match = _PARAM_RE.match(str(parameter_size or ""))
    if not match:
        return 0.0
    value = float(match.group(1))
    return value / 1000.0 if match.group(2).lower() == "m" else value


def validate_catalog_entry(entry: Any, where: str = "<entry>") -> Dict[str, Any]:
    """Refuse an entry that could not be pulled, or that would lie about what it is."""
    if not isinstance(entry, dict):
        raise CatalogError(f"{where}: every model must be an object")
    name = str(entry.get("name") or "").strip()
    if not CATALOG_NAME_RE.match(name):
        raise CatalogError(f"{where}: 'name' must be an ollama tag like 'qwen3:8b' (got {name!r})")
    family = str(entry.get("family") or "").strip()
    if not family:
        raise CatalogError(f"{where}: 'family' is required (it is what a search matches first)")
    try:
        size = int(entry.get("size") or 0)
    except (TypeError, ValueError) as exc:
        raise CatalogError(f"{where}: 'size' must be a byte count") from exc
    if size <= 0:
        raise CatalogError(f"{where}: 'size' must be a positive byte count -- a suggestion with no "
                           f"size cannot be judged against the card before it is downloaded")
    purpose = str(entry.get("purpose") or "").strip()
    if len(purpose) < 12:
        raise CatalogError(f"{where}: 'purpose' is required -- a name alone does not say what to pick")
    tags = entry.get("tags")
    if not isinstance(tags, list) or not tags or not all(isinstance(t, str) and t.strip() for t in tags):
        raise CatalogError(f"{where}: 'tags' must be a non-empty list of strings")
    roles = entry.get("roles") or []
    if not isinstance(roles, list) or any(r not in ROLE_KEYS for r in roles):
        raise CatalogError(f"{where}: 'roles' may only name roles that exist {sorted(ROLE_KEYS)}")
    return {
        "name": name,
        "family": family,
        "parameter_size": str(entry.get("parameter_size") or "").strip(),
        "quantization": str(entry.get("quantization") or "").strip(),
        "size": size,
        "purpose": purpose,
        "tags": [t.strip().lower() for t in tags],
        "roles": list(roles),
    }


def load_catalog(path: Any) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    """Read the catalog file. A bad entry is reported and skipped, never fatal: a broken suggestion
    list must not take the Models panel down with it."""
    entries: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    file = Path(path)
    if not file.is_file():
        return entries, errors
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return entries, [{"entry": file.name, "error": str(exc)}]
    raw = data.get("models") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        return entries, [{"entry": file.name, "error": "'models' must be a list"}]
    seen: Dict[str, str] = {}
    for index, item in enumerate(raw):
        where = f"{file.name}[{index}]"
        try:
            entry = validate_catalog_entry(item, where)
        except CatalogError as exc:
            errors.append({"entry": where, "error": str(exc)})
            continue
        key = normalise(entry["name"])
        if key in seen:
            errors.append({"entry": where, "error": f"duplicate model {entry['name']!r}"})
            continue
        seen[key] = entry["name"]
        entries.append(entry)
    return entries, errors


def _match_rank(query: str, entry: Mapping[str, Any]) -> Optional[int]:
    """How well this entry answers what was typed. Lower is better; None means no match.

    Deliberately ordered the way someone types: the first few letters of a NAME come first (that is
    the stated behaviour), then the family, then a tag, then anything in the text."""
    name = entry["name"].lower()
    family = str(entry.get("family") or "").lower()
    tags = [t.lower() for t in entry.get("tags") or []]
    if name == query or family == query:
        return 0
    if name.startswith(query):
        return 1
    if family.startswith(query) or any(t.startswith(query) for t in tags):
        return 2
    if query in name:
        return 3
    if query in str(entry.get("purpose") or "").lower() or any(query in t for t in tags):
        return 4
    return None


def search_catalog(query: str, entries: Iterable[Mapping[str, Any]], *,
                   on_disk: Iterable[Mapping[str, Any]] = (), resident: Iterable[Mapping[str, Any]] = (),
                   gpu: Optional[Mapping[str, Any]] = None, env: Optional[Mapping[str, str]] = None,
                   limit: int = CATALOG_SUGGESTION_LIMIT) -> List[Dict[str, Any]]:
    """Rank the catalog against what was typed, and say for each one what it would cost.

    Every row carries the same fit judgement the model table uses (`fit`), computed against the
    card's free VRAM right now -- so "does not fit" is visible BEFORE the download, not after
    (11p: the suggested list is honest about VRAM). A model already on disk is marked and is not
    offered for download again."""
    query = (query or "").strip().lower()
    gpu = gpu or {}
    env = env or {}
    resident = list(resident)
    disk = [str(d.get("name") or d.get("model") or "") for d in on_disk]
    scored: List[Tuple[Tuple[int, str, float, str], Dict[str, Any]]] = []
    for entry in entries:
        rank = 0 if not query else _match_rank(query, entry)
        if rank is None:
            continue
        here = next((d for d in disk if same_model(d, entry["name"])), None)
        row = dict(entry)
        row["on_disk"] = here is not None
        row["disabled"] = is_disabled(entry["name"], env) if here else False
        row["size_source"] = "on_disk" if here else "catalog"
        row["fit"] = fit(int(entry["size"]), gpu, resident,
                         any(same_model(str(r.get("name") or r.get("model") or ""), entry["name"]) for r in resident))
        billions = parameter_billions(entry.get("parameter_size", ""))
        if query:
            # Within one rank: something that can actually run on this card first, then a model this
            # system has a use for. Typing "code" put codellama above qwen2.5-coder before this, and
            # a 32B that cannot load sat beside one that can.
            key = (rank, 0 if row["fit"].get("after_swap") is not False else 1,
                   0 if entry.get("roles") else 1, str(entry.get("family") or ""), billions, entry["name"])
        else:
            # Nothing typed yet: lead with what would work right now on this card.
            key = (0 if row["fit"].get("now") else 1, "" if entry.get("roles") else "z",
                   billions, entry["name"])
        scored.append((key, row))
    scored.sort(key=lambda pair: pair[0])
    return [row for _, row in scored[: max(1, int(limit))]]
