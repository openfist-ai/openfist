"""Capability packs — a capability is a JSON file plus a service, not new code.

The point of this format is repeatability. Someone installs OpenFist on a fresh PC or
Mac and gets everything; adding a new local model should not mean editing the installer,
the broker and the tool router. So each capability declares, in one file:

  * where its weights come from and how big they are    -> the installer can fetch them
  * what runtime it needs and on which accelerator      -> the installer can build a venv
  * how to start it and how to know it is healthy       -> the installer can verify it
  * what it costs in VRAM and how slow it is to reload  -> the broker can schedule it
  * what API shape it speaks and what tools it exposes  -> the router and MCP can publish it

Nothing here loads a model or talks to a GPU. It reads manifests and answers questions
about them, which is what makes it testable and what keeps the format honest: if a field
cannot be validated here, it does not belong in the manifest.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

VALID_ACCELERATORS = {"cuda", "mps", "cpu", "any"}
VALID_API_SHAPES = {"a1111", "openai", "acestep", "ollama", "custom", "none"}
# How a capability can be made to let go of the card.
#   endpoint — POST the declared unload_path (imaged.py's /unload)
#   ollama   — no unload endpoint exists; a request with keep_alive: 0 releases it
#   process  — the upstream server cannot unload at all, so stopping it is the unload
VALID_UNLOAD_STYLES = {"endpoint", "ollama", "process"}


class ManifestError(ValueError):
    """A manifest that cannot be trusted. Raised with the file name and the field."""


@dataclass
class CapabilityManifest:
    name: str
    description: str = ""
    weights: Dict[str, Any] = field(default_factory=dict)
    runtime: Dict[str, Any] = field(default_factory=dict)
    service: Dict[str, Any] = field(default_factory=dict)
    vram: Dict[str, Any] = field(default_factory=dict)
    api: Dict[str, Any] = field(default_factory=dict)
    source_path: str = ""

    # ---- the fields the broker needs, with sane fallbacks -------------------
    @property
    def load_mb(self) -> int:
        return int(self.vram.get("load_mb") or 0)

    @property
    def cold_start_seconds(self) -> float:
        return float(self.vram.get("cold_start_seconds") or 5.0)

    @property
    def evictable(self) -> bool:
        return bool(self.vram.get("evictable", True))

    @property
    def pinned(self) -> bool:
        return bool(self.vram.get("pinned", False))

    @property
    def accelerator(self) -> str:
        return str(self.runtime.get("accelerator") or "any").lower()

    @property
    def port(self) -> int:
        return int(self.service.get("port") or 0)

    @property
    def health_path(self) -> str:
        return str(self.service.get("health_path") or "/health")

    @property
    def unload_path(self) -> str:
        """Empty means "this capability cannot be told to let go of the card"."""
        return str(self.service.get("unload_path") or "")

    @property
    def unload_style(self) -> str:
        """How this capability is made to let go: "endpoint", "ollama" or "process".

        Not every upstream server has an unload endpoint, and pretending otherwise is how
        a capability ends up claiming to be evictable while answering 404 (image.json did
        exactly that). ACE-Step 1.5 is the case that forced this: its api_server defines
        /release_task, /query_result, /v1/models, /v1/audio and /health, and nothing that
        frees VRAM — checked before writing any code.

        "process" means the honest unload is stopping the process that holds the model.
        It costs a full cold start to bring back, which is why cold_start_seconds has to
        be measured rather than guessed for these.
        """
        declared = str(self.service.get("unload_style") or "").strip().lower()
        if declared:
            return declared
        return "endpoint" if self.unload_path else ""

    @property
    def installer(self) -> str:
        """The script that installs this capability, relative to the repo root.

        Separate from `entrypoint` on purpose: the entrypoint is what RUNS, and for a
        capability whose upstream ships its own server (ACE-Step) that binary does not
        exist until the installer has run. Asking "is the entrypoint on disk?" therefore
        answers "no installer" forever, which is exactly the wrong offer.
        """
        return str(self.service.get("installer") or "")

    @property
    def process_match(self) -> str:
        """Substring identifying this capability's process, for unload_style "process".

        Matched against the command line, never against the executable name alone: on this
        box every venv runs the same pyenv python.exe, so "python.exe" identifies four
        different services and killing by it would take down the wrong one.
        """
        return str(self.service.get("process_match") or "")

    @property
    def min_idle_seconds(self) -> float:
        """Do not evict this capability if it was used less than this many seconds ago.

        Eviction ranks by `idle / cold_start`, which is the right POLICY and still lets a
        model that was used one second ago be evicted if nothing else is resident. For the
        reasoning model that means the agent pays a reload between two of its own steps.
        This is the floor under the policy: recency beats arithmetic.
        """
        return max(0.0, float(self.vram.get("min_idle_seconds") or 0.0))

    @property
    def goal_hints(self) -> List[str]:
        """Words in a goal that mean "this capability is the one you want".

        Declared by the capability, not matched by a branch in the gate — so adding a
        capability adds its own offer with no code change anywhere else.
        """
        return [str(h) for h in (self.api.get("goal_hints") or []) if str(h).strip()]

    @property
    def installed(self) -> bool:
        return bool(self.service.get("installed", True))

    @property
    def url_env(self) -> str:
        """Env var holding this service's base URL, when the port alone cannot find it.

        The LLM lives in a sibling container reachable as http://llm:11434; guessing
        host.docker.internal:11434 reaches the Windows host, where nothing is listening.
        """
        return str(self.service.get("url_env") or "")

    @property
    def tools_exposed(self) -> List[str]:
        return [str(t) for t in (self.api.get("tools_exposed") or [])]

    def base_url(self, host: str = "127.0.0.1") -> str:
        return f"http://{host}:{self.port}" if self.port else ""

    def resolved_base_url(self, host: str = "127.0.0.1",
                          env: Optional[Dict[str, str]] = None) -> str:
        """The URL this service is actually reachable at. `url_env` wins over host+port."""
        source = os.environ if env is None else env
        if self.url_env:
            value = str(source.get(self.url_env) or "").strip().rstrip("/")
            if value:
                return value
        return self.base_url(host)

    def runs_on(self, accelerator: str) -> bool:
        """Is this pack eligible on a machine with this accelerator?"""
        want = self.accelerator
        return want in ("any", str(accelerator or "").lower())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "accelerator": self.accelerator,
            "port": self.port,
            "vram": {
                "load_mb": self.load_mb,
                "cold_start_seconds": self.cold_start_seconds,
                "evictable": self.evictable,
                "pinned": self.pinned,
            },
            "api": {"shape": self.api.get("shape", "custom"), "tools_exposed": self.tools_exposed},
            "can_unload": bool(self.unload_style),
            "unload_style": self.unload_style,
            "min_idle_seconds": self.min_idle_seconds,
            "goal_hints": self.goal_hints,
            "source": self.source_path,
        }


def parse_manifest(data: Dict[str, Any], source: str = "") -> CapabilityManifest:
    """Validate loudly. A manifest that is wrong should fail here, not at 3 a.m."""
    if not isinstance(data, dict):
        raise ManifestError(f"{source or 'manifest'}: expected a JSON object")

    name = str(data.get("name") or "").strip()
    if not name:
        raise ManifestError(f"{source or 'manifest'}: 'name' is required")
    if not name.replace("_", "").replace("-", "").isalnum():
        raise ManifestError(f"{source}: name {name!r} must be alphanumeric, - or _")

    manifest = CapabilityManifest(
        name=name,
        description=str(data.get("description") or ""),
        weights=dict(data.get("weights") or {}),
        runtime=dict(data.get("runtime") or {}),
        service=dict(data.get("service") or {}),
        vram=dict(data.get("vram") or {}),
        api=dict(data.get("api") or {}),
        source_path=source,
    )

    if manifest.accelerator not in VALID_ACCELERATORS:
        raise ManifestError(
            f"{source}: accelerator {manifest.accelerator!r} must be one of "
            f"{sorted(VALID_ACCELERATORS)}")

    shape = str(manifest.api.get("shape") or "custom").lower()
    if shape not in VALID_API_SHAPES:
        raise ManifestError(f"{source}: api.shape {shape!r} must be one of {sorted(VALID_API_SHAPES)}")

    if manifest.load_mb < 0:
        raise ManifestError(f"{source}: vram.load_mb cannot be negative")

    if not manifest.installed and not manifest.goal_hints:
        # An uninstalled capability with no hints can never offer itself, so the person
        # only ever sees the refusal. Declaring the hints is how it gets to speak up.
        raise ManifestError(
            f"{source}: {name} is not installed and declares no api.goal_hints — nothing "
            f"would ever suggest it, so a user asking for exactly this feature would only "
            f"be told no. Add the words that mean 'you want this'.")

    if manifest.min_idle_seconds and (manifest.pinned or not manifest.evictable):
        # A floor under an eviction that can never happen is a comment pretending to be a
        # setting. Say so at load time rather than letting someone tune a dead number.
        raise ManifestError(
            f"{source}: {name} sets vram.min_idle_seconds but is pinned/not evictable — "
            f"it is never a candidate for eviction, so the floor means nothing.")

    # A capability the broker may evict has to expose a way to be evicted, or the
    # broker will plan an eviction that silently does not happen -- which is how a
    # scheduler ends up loading into memory that was never freed.
    if manifest.evictable and not manifest.pinned and manifest.load_mb > 0:
        style = manifest.unload_style
        if not style:
            raise ManifestError(
                f"{source}: {name} claims vram.load_mb={manifest.load_mb} and is evictable, but "
                f"declares no service.unload_path and no service.unload_style — the broker cannot "
                f"free what it cannot unload. Add one, or set vram.evictable=false and say why.")
        if style not in VALID_UNLOAD_STYLES:
            raise ManifestError(
                f"{source}: unload_style {style!r} must be one of {sorted(VALID_UNLOAD_STYLES)}")
        if style == "process" and not manifest.process_match:
            # "Stop the process" with nothing identifying the process is an instruction to
            # kill something. On this box four services share one python.exe.
            raise ManifestError(
                f"{source}: {name} unloads by stopping its process but declares no "
                f"service.process_match — without it the broker cannot tell this process from "
                f"any other, and every venv here runs the same python.exe.")
        if style == "endpoint" and not manifest.unload_path:
            raise ManifestError(
                f"{source}: {name} unloads by endpoint but declares no service.unload_path")

    return manifest


def load_manifests(directory: str | os.PathLike) -> List[CapabilityManifest]:
    """Every *.json in the directory, sorted by name. Bad files raise, they do not vanish."""
    root = Path(directory)
    if not root.is_dir():
        return []
    found: List[CapabilityManifest] = []
    for path in sorted(root.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ManifestError(f"{path.name}: not valid JSON ({exc})") from exc
        found.append(parse_manifest(data, source=path.name))
    names = [m.name for m in found]
    duplicates = {n for n in names if names.count(n) > 1}
    if duplicates:
        raise ManifestError(f"duplicate capability names across manifests: {sorted(duplicates)}")
    return found


def eligible(manifests: List[CapabilityManifest], accelerator: str) -> List[CapabilityManifest]:
    """The packs this machine can actually run.

    An 8 GB card, a 24 GB card and an Apple Silicon Mac get different working sets from
    the same install command. That is the point: same install, honest about what it chose.
    """
    return [m for m in manifests if m.runs_on(accelerator)]


def fits_on(manifests: List[CapabilityManifest], total_vram_mb: int) -> List[CapabilityManifest]:
    """Packs whose model could ever be resident on a card this size, ignoring who else
    is using it. A pack that cannot fit alone can never fit at all."""
    return [m for m in manifests if m.load_mb <= max(0, int(total_vram_mb))]
