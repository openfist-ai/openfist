"""Turn "I can't do that" into "here is what it would take, shall I?".

The owner's framing, 2026-09-05: *"Oh, you want to do something that is currently natively HARD
for me to achieve — enable these (with caution) and I can handle your request easily."* He
had just read a run that ended:

    > **Blocked:** ... no music backend is configured (OPENFIST_MUSIC_API_URL is unset)

Everything in that sentence is true and none of it is useful. It names an environment
variable, which is a symptom; the fact is that music generation is not installed, and the
interesting part is what installing it would cost.

This is the same suggestion route the MCP trust postures already use, pointed at local
capability instead of remote servers. The rules it inherits:

* **Cost before consent.** An offer carries download size, VRAM, cold start and the
  accelerator it needs — the `if_approved` statement — so the answer is informed.
* **Never offer what cannot be done.** If no installer exists, the offer says so plainly
  instead of implying a button. A declared install path that does not exist is the same
  class of lie as a declared `unload_path` that answers 404.
* **Never offer what cannot fit.** CUDA on a Mac, or 4.7 GB on a card that does not have
  it, is not an offer.
* **Manifest-driven.** A capability declares its own goal hints, so adding a capability
  adds its offer with no code change here. The gate never grows a per-modality branch.

The gate still blocks: a run that produced nothing is still not a success. What changes is
what the person reads.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional


def _hint_pattern(hints: List[str]) -> Optional[re.Pattern]:
    words = [re.escape(str(h).strip()) for h in hints if str(h).strip()]
    if not words:
        return None
    return re.compile(r"\b(" + "|".join(words) + r")\b", re.IGNORECASE)


def matches_goal(manifest: Any, goal: str) -> bool:
    """Does this capability claim the goal? Answered by the manifest, not by code here."""
    pattern = _hint_pattern(getattr(manifest, "goal_hints", []) or [])
    return bool(pattern and pattern.search(str(goal or "")))


def _human_bytes(value: int) -> str:
    size = float(max(0, int(value or 0)))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}".replace(".0 ", " ")
        size /= 1024
    return f"{size:.1f} TB"


def feasibility(manifest: Any, accelerator: str, total_vram_mb: int) -> Dict[str, Any]:
    """Could this machine run it at all? An offer to install something that cannot run is noise."""
    wanted = str(getattr(manifest, "accelerator", "any") or "any").lower()
    have = str(accelerator or "").lower()
    if have in ("", "unknown"):
        # "I could not check" is not "it is not there". A GPU reading that has not happened
        # yet must never be rendered as "this machine reports cpu" — measured live on
        # 2026-09-05, a freshly restarted container told the owner his 3090 was a CPU.
        return {"possible": True, "unverified": True,
                "reason": "", "note": "accelerator not measured yet"}
    if wanted not in ("any", have):
        return {"possible": False,
                "reason": f"needs a {wanted} accelerator; this machine reports {have}"}
    load_mb = int(getattr(manifest, "load_mb", 0) or 0)
    total = int(total_vram_mb or 0)
    # Same rule for the card: an unread total is not a small card.
    if load_mb and total and load_mb > total:
        return {"possible": False,
                "reason": (f"needs {load_mb} MB of VRAM and this card has {total} MB in total — "
                           f"it could never be resident, whatever else is unloaded")}
    return {"possible": True, "reason": ""}


def build_offer(manifest: Any, accelerator: str, total_vram_mb: int,
                installer_exists: bool) -> Dict[str, Any]:
    """The offer for one uninstalled capability. Pure data; the caller renders it."""
    weights = dict(getattr(manifest, "weights", {}) or {})
    check = feasibility(manifest, accelerator, total_vram_mb)
    # An exact size when we have one, an approximate size when the manifest only knows
    # roughly. Falling back to the manifest's prose `note` put a developer sentence with a
    # full stop in the middle of a cost line -- true, and unreadable.
    exact = int(weights.get("bytes") or 0)
    approx = int(weights.get("approx_bytes") or 0)
    return {
        "capability": manifest.name,
        "installed": False,
        "enables": list(getattr(manifest, "tools_exposed", []) or []),
        "description": str(getattr(manifest, "description", "") or "").split(" NOT INSTALLED")[0].strip(),
        "possible_here": check["possible"],
        "blocked_because": check["reason"],
        # The if_approved statement: everything the decision needs, before the decision.
        "if_installed": {
            "download": (_human_bytes(exact) if exact else
                         f"~{_human_bytes(approx)}" if approx else
                         "an undeclared download size"),
            "download_note": str(weights.get("note") or ""),
            "source": str(weights.get("repo") or weights.get("source") or ""),
            "vram_mb": int(getattr(manifest, "load_mb", 0) or 0),
            "cold_start_seconds": float(getattr(manifest, "cold_start_seconds", 0) or 0),
            "accelerator": str(getattr(manifest, "accelerator", "any") or "any"),
        },
        # Honest about whether this is one action or a piece of work nobody has done.
        "actionable": bool(installer_exists and check["possible"]),
        "action": ({"label": f"Install {manifest.name}",
                    "endpoint": f"/api/capabilities/install?name={manifest.name}",
                    "method": "POST"} if installer_exists and check["possible"] else None),
        "needs_building": (not installer_exists),
        "entrypoint": str((getattr(manifest, "service", {}) or {}).get("entrypoint") or ""),
    }


def describe(offer: Dict[str, Any]) -> str:
    """One sentence for the person. Leads with the capability, never the env var."""
    name = offer.get("capability", "that capability")
    cost = offer.get("if_installed") or {}
    detail = (f"{cost.get('download')}, {cost.get('vram_mb')} MB VRAM, "
              f"~{cost.get('cold_start_seconds'):.0f}s first load"
              if cost.get("vram_mb") else "cost not declared")

    if not offer.get("possible_here"):
        return (f"{name} generation is not installed, and this machine could not run it: "
                f"{offer.get('blocked_because')}.")
    if offer.get("actionable"):
        return (f"{name} generation is not installed yet — that is the only thing standing in "
                f"the way. Installing it costs {detail}. Say the word and I will.")
    entry = offer.get("entrypoint") or f"a {name} backend"
    return (f"{name} generation is not installed yet, and there is no installer for it on this "
            f"machine — {entry} still has to be built. It would cost {detail}. "
            f"This is buildable work, not a missing setting.")


def offer_for_goal(goal: str, manifests: List[Any], accelerator: str, total_vram_mb: int,
                   installer_exists=lambda _m: False) -> Optional[Dict[str, Any]]:
    """The best offer for this goal, or None when nothing is missing that would help.

    Only UNINSTALLED capabilities produce offers. An installed capability that failed is a
    different problem and must not be dressed up as a missing feature.
    """
    for manifest in manifests:
        service = getattr(manifest, "service", {}) or {}
        if bool(service.get("installed", True)):
            continue
        if not matches_goal(manifest, goal):
            continue
        return build_offer(manifest, accelerator, total_vram_mb, bool(installer_exists(manifest)))
    return None
