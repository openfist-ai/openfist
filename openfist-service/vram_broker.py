"""VRAM broker — the thing that makes many AI capabilities work on one graphics card.

Why this exists
---------------
Measured on the target machine (RTX 3090, 2026-09-05): 24,576 MiB total, 17,618 MiB
already in use, **6,709 MiB free** — and the biggest consumers were the desktop
compositor, a browser, Discord and VS Code, not AI at all. Then the LLM pins the card:
gemma4 Q4_K_M at 8k context with a q8_0 KV cache holds **10,100 MB** (`ollama ps`
size_vram, measured 2026-09-05 -- the manifest said 3,600 for months, which understated
the pin by 3x). The pin itself is correct: a 5-15 s reload on every agent step is worse
than the memory. What is left, on a machine someone is also using, is often under 1 GB.

That is the honest shape of the problem: on 2026-09-05 the real card read 23,827 MB used
and **500 MB free** with the LLM warm, so SDXL could not have loaded no matter what the
broker decided. The broker's job in that state is not to find room that does not exist --
it is to say who is holding the card and by how much it is short.

SDXL wants ~7 GB. ACE-Step's XL music model wants ~20 GB. Neither fits next to the
other, and no amount of downloading more models changes that. **Capability on a single
card is bounded by residency, not by catalogue size** — so something has to decide who
is resident, and that decision has to be made against the real number, not a guess.

Design notes
------------
* **Pure decision logic.** Reading VRAM and unloading models are injected callables,
  so every admission and eviction rule here is testable without a GPU.
* **The measurement is live.** Free VRAM is read at decision time, never cached, because
  the desktop's usage moves constantly on a machine someone is also using.
* **Eviction prefers cheap reloads.** A model that has been idle a while and reloads in
  4 s goes before one idle the same time that costs 90 s. That ratio is the whole
  policy: `idle_seconds / cold_start_seconds`.
* **Pinned means pinned -- and almost nothing should be pinned.** A pin is a decision made
  once, at build time, against a card whose free space moves all day. The LLM was pinned
  until 2026-09-05, and the consequence was that SDXL could never be resident beside it:
  10,100 + 7,000 MB does not fit next to an 11 GB desktop. It is now protected on merit
  instead, which is what the eviction policy is for.
* **A floor under the policy.** `idle / cold_start` is right about which model is cheapest
  to lose and says nothing about *when*. A model used one second ago still scores worst if
  it is the only candidate -- so `min_idle_seconds` refuses to evict anything used more
  recently than that. For the reasoning model this is the guarantee that the broker never
  charges an agent a reload between two steps of its own run. Recency beats arithmetic.
* **It refuses honestly.** When a request cannot fit even with everything evictable
  gone, it says so and names the shortfall rather than thrashing or hanging. That is the
  artifact-gate principle applied to hardware: could-not is not did.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional


@dataclass
class Capability:
    """One model-backed capability and what it costs to have resident."""

    name: str
    load_mb: int = 0
    cold_start_seconds: float = 5.0
    evictable: bool = True
    pinned: bool = False
    min_idle_seconds: float = 0.0  # never evict if it was used more recently than this
    observed_mb: int = 0           # what it is holding RIGHT NOW, when that can be measured
    unload_hint: str = ""          # how the caller would unload it (URL, command, note)

    def __post_init__(self) -> None:
        self.load_mb = max(0, int(self.load_mb or 0))
        self.cold_start_seconds = max(0.1, float(self.cold_start_seconds or 0.1))
        self.min_idle_seconds = max(0.0, float(self.min_idle_seconds or 0.0))
        self.observed_mb = max(0, int(self.observed_mb or 0))
        if self.pinned:
            # A pin that can be evicted is not a pin.
            self.evictable = False

    @property
    def resident_cost_mb(self) -> int:
        """What evicting it would actually give back. Measured if we have it, else the estimate."""
        return self.observed_mb or self.load_mb


@dataclass
class AdmissionPlan:
    """What would have to happen for a capability to become resident."""

    capability: str
    admitted: bool
    already_resident: bool = False
    evict: List[str] = field(default_factory=list)
    free_mb_before: int = 0
    required_mb: int = 0
    shortfall_mb: int = 0
    reason: str = ""

    @property
    def reload_cost_seconds(self) -> float:
        return 0.0


class VramBroker:
    """Decides who is resident on the card, and says why when the answer is no."""

    def __init__(
        self,
        read_free_mb: Callable[[], int],
        unload: Optional[Callable[[str], bool]] = None,
        headroom_mb: int = 768,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        # Headroom is not padding for its own sake: allocators fragment, and a model
        # that fits exactly is a model that fails to fit under load.
        self._read_free_mb = read_free_mb
        self._unload = unload or (lambda _name: False)
        self._headroom_mb = max(0, int(headroom_mb))
        self._now = now
        self._lock = threading.RLock()
        self._caps: Dict[str, Capability] = {}
        self._resident: Dict[str, float] = {}      # name -> last used (monotonic)

    # ---------------------------------------------------------------- registry
    def register(self, capability: Capability) -> None:
        with self._lock:
            self._caps[capability.name] = capability

    def capabilities(self) -> List[Capability]:
        with self._lock:
            return list(self._caps.values())

    def get(self, name: str) -> Optional[Capability]:
        with self._lock:
            return self._caps.get(name)

    # ---------------------------------------------------------------- residency
    def note_resident(self, name: str) -> None:
        """The caller loaded it (or found it already loaded)."""
        with self._lock:
            if name in self._caps:
                self._resident[name] = self._now()

    def note_evicted(self, name: str) -> None:
        with self._lock:
            self._resident.pop(name, None)

    def touch(self, name: str) -> None:
        """Mark recent use, so LRU means what it says."""
        with self._lock:
            if name in self._resident:
                self._resident[name] = self._now()

    def observe(self, name: str, resident: bool, load_mb: Optional[int] = None) -> None:
        """Reconcile the table with what is ACTUALLY on the card.

        The broker used to know only about loads it performed itself. But the LLM is
        loaded by Ollama on first inference, not by us -- so on 2026-09-05 the card held
        10,586 MB of gemma4 while `snapshot()` reported `resident: [], resident_mb: 0`.
        Admission was still safe (it reads free VRAM live), but every explanation the
        broker gave was wrong: it could not say "the LLM is holding 10 GB and is pinned",
        which is the one sentence that makes a refusal actionable.

        `load_mb` lets ground truth correct the manifest: a manifest figure is an estimate
        written before the model was chosen, and the running model is the fact.
        """
        with self._lock:
            cap = self._caps.get(name)
            if cap is None:
                return
            if resident:
                # What it holds now, NOT what it costs to load. These are different numbers
                # and conflating them was a bug: `llm` is a slot, and when the small
                # fallback model was resident, observing it rewrote the capability's load
                # cost from 10,100 MB to 1,900 MB -- so the broker would then have planned a
                # gemma4 load against a 1,900 MB estimate and over-committed the card.
                # The manifest figure is the planning cost and observation never edits it.
                if load_mb is not None and int(load_mb) > 0:
                    cap.observed_mb = max(0, int(load_mb))
                self._resident.setdefault(name, self._now())
            else:
                cap.observed_mb = 0
                self._resident.pop(name, None)

    def is_resident(self, name: str) -> bool:
        with self._lock:
            return name in self._resident

    def resident(self) -> List[str]:
        with self._lock:
            return sorted(self._resident, key=lambda n: self._resident[n])

    def resident_mb(self) -> int:
        with self._lock:
            return sum(self._caps[n].resident_cost_mb for n in self._resident if n in self._caps)

    # ---------------------------------------------------------------- policy
    def _eviction_order(self, protect: str, owner_now: bool = False) -> List[Capability]:
        """Idle and cheap to bring back goes first.

        `idle / cold_start` is the whole policy. A model idle 60 s that reloads in 4 s
        scores 15; one idle 60 s that reloads in 90 s scores 0.67. Evicting the second
        to save the first would be paying 90 seconds to avoid paying 4.
        """
        now = self._now()
        candidates = []
        for name, last_used in self._resident.items():
            cap = self._caps.get(name)
            if cap is None or name == protect:
                continue
            if cap.pinned or not cap.evictable:
                continue
            idle = max(0.0, now - last_used)
            if idle < cap.min_idle_seconds and not owner_now:
                # Recency beats arithmetic. `idle / cold_start` would happily evict the
                # reasoning model one second after an agent step used it, which trades a
                # 15 s reload -- 115 s when the card is under pressure -- for one image.
                continue
            candidates.append((idle / cap.cold_start_seconds, idle, cap))
        candidates.sort(key=lambda row: (-row[0], -row[1], row[2].name))
        return [row[2] for row in candidates]

    def plan(self, name: str, owner_now: bool = False) -> AdmissionPlan:
        """What it would take to make `name` resident. Decides nothing, changes nothing.
        `owner_now` (11eb): the owner asked for this capability directly and nothing in his request needs the others
        next -- a picture he asked for -- so the recency floor does not hold them back. The floor is for a model an
        agent run will call again in a moment; the request that last used it was this one."""
        with self._lock:
            cap = self._caps.get(name)
            if cap is None:
                return AdmissionPlan(capability=name, admitted=False,
                                     reason=f"unknown capability {name!r}")

            if name in self._resident:
                return AdmissionPlan(capability=name, admitted=True, already_resident=True,
                                     required_mb=cap.load_mb, reason="already resident")

            free = max(0, int(self._read_free_mb()))
            required = cap.load_mb + self._headroom_mb
            plan = AdmissionPlan(capability=name, admitted=False,
                                 free_mb_before=free, required_mb=required)

            if free >= required:
                plan.admitted = True
                plan.reason = "fits in free memory"
                return plan

            recovered = 0
            for victim in self._eviction_order(protect=name, owner_now=owner_now):
                plan.evict.append(victim.name)
                # What evicting it gives back is what it HOLDS, not what it would cost to
                # load. Using the estimate here would promise room that is not there.
                recovered += victim.resident_cost_mb
                if free + recovered >= required:
                    plan.admitted = True
                    plan.reason = (
                        f"fits after evicting {', '.join(plan.evict)} "
                        f"(+{recovered} MB)"
                    )
                    return plan

            # Could not fit even with everything evictable gone. Say so plainly and
            # name the number, rather than queueing forever or thrashing.
            plan.evict = []
            plan.shortfall_mb = required - (free + recovered)
            others = recovered
            plan.reason = (
                f"{cap.name} needs {required} MB (model {cap.load_mb} MB + {self._headroom_mb} MB "
                f"headroom); {free} MB is free and only {others} MB can be reclaimed — "
                f"short by {plan.shortfall_mb} MB"
            )
            held = self._held_back(protect=name)
            if held:
                # "Short by 4000 MB" invites a retry. "Short by 4000 MB, and the LLM is
                # holding 10,100 MB but was used 3 s ago" tells you to wait, which is the
                # difference between a refusal you can act on and one you can only resent.
                plan.reason += "; " + ", and ".join(held)
            return plan

    def _held_back(self, protect: str) -> List[str]:
        """Resident capabilities that could have helped and why they did not. For humans."""
        now = self._now()
        notes: List[str] = []
        for name, last_used in sorted(self._resident.items()):
            cap = self._caps.get(name)
            if cap is None or name == protect or cap.resident_cost_mb <= 0:
                continue
            if cap.pinned or not cap.evictable:
                notes.append(f"{name} is holding {cap.resident_cost_mb} MB and is pinned")
                continue
            idle = max(0.0, now - last_used)
            if idle < cap.min_idle_seconds:
                notes.append(
                    f"{name} is holding {cap.resident_cost_mb} MB but was used {idle:.0f}s ago "
                    f"(kept for {cap.min_idle_seconds:.0f}s after use)")
        return notes

    # ---------------------------------------------------------------- action
    def acquire(self, name: str, owner_now: bool = False) -> AdmissionPlan:
        """Make room for `name` and mark it resident. Evicts only what the plan named."""
        with self._lock:
            plan = self.plan(name, owner_now=owner_now)
            if not plan.admitted:
                return plan
            for victim in plan.evict:
                if self._unload(victim):
                    self._resident.pop(victim, None)
                else:
                    # An eviction that did not happen must not be reported as room made.
                    plan.admitted = False
                    plan.reason = (f"could not unload {victim} to make room for {name}; "
                                   f"refusing rather than loading into memory that is not free")
                    return plan
            self._resident[name] = self._now()
            return plan

    def release(self, name: str) -> None:
        """Done using it; it stays resident but becomes an eviction candidate."""
        self.touch(name)

    # ---------------------------------------------------------------- reporting
    def snapshot(self) -> Dict[str, object]:
        with self._lock:
            free = max(0, int(self._read_free_mb()))
            return {
                "free_mb": free,
                "headroom_mb": self._headroom_mb,
                "resident": [
                    {
                        "name": n,
                        "load_mb": self._caps[n].load_mb,
                        "holding_mb": self._caps[n].resident_cost_mb,
                        "idle_seconds": round(max(0.0, self._now() - t), 1),
                        "pinned": self._caps[n].pinned,
                        "evictable": self._caps[n].evictable,
                        "min_idle_seconds": self._caps[n].min_idle_seconds,
                    }
                    for n, t in sorted(self._resident.items(), key=lambda kv: kv[1])
                    if n in self._caps
                ],
                "resident_mb": self.resident_mb(),
                "known": [
                    {
                        "name": c.name,
                        "load_mb": c.load_mb,
                        "cold_start_seconds": c.cold_start_seconds,
                        "pinned": c.pinned,
                        "evictable": c.evictable,
                        "resident": c.name in self._resident,
                    }
                    for c in sorted(self._caps.values(), key=lambda c: c.name)
                ],
            }
