"""Three ways people want to run this, and the one that is actually interesting.

The postures
------------
**Local** (default). Nothing leaves. Loopback and LAN only, no discovery. This is what
someone who chose a local-first AI system asked for, so it is what they get without
touching a setting.

**Curated.** Discovery is allowed and each server is switched on individually. Wanting
one weather server should not mean opening the whole internet, so approval is
per-server rather than a single global flag.

**Open.** The owner has decided they do not care: discovered servers are enabled as
they are found. This is a real posture and pretending otherwise just makes people edit
config by hand — but it is opt-in, it is named honestly, and the credential scan still
applies, because "I accept the risk of talking to strangers" is not the same sentence
as "please post my API keys to them".

The interesting one: suggestions
--------------------------------
The best moment to offer a capability is the moment it is missing. The agent already
knows when it cannot do something — the artifact gate says so in as many words ("no
music backend is configured"). Turning that into "three servers on the registry expose
`music_generate`; approve one and I can do this" converts a dead end into a decision,
and the decision arrives with the context that makes it easy to judge.

Rules that keep it a suggestion rather than a sales pitch:
  * **Nothing is enabled by a suggestion.** A proposal is data until a person approves.
  * **Registry text is untrusted**, exactly like a tool description: sanitised, capped
    and flagged before a human or a planner reads it.
  * **The cost is stated with the offer** — where the server is, that it is third
    party, and that approving it lets arguments leave this machine.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

from mcp_client import (
    INTERNET, McpServerConfig, classify_host, looks_like_an_instruction, sanitise_description,
)

TRUST_LOCAL = "local"
TRUST_CURATED = "curated"
TRUST_OPEN = "open"
TRUST_LEVELS = (TRUST_LOCAL, TRUST_CURATED, TRUST_OPEN)

OFFICIAL_REGISTRY = "https://registry.modelcontextprotocol.io/v0/servers"
MAX_SUGGESTIONS = 8


def normalise_trust(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in TRUST_LEVELS else TRUST_LOCAL


# --------------------------------------------------------------------------- registry

def parse_registry_servers(payload: Any) -> List[Dict[str, Any]]:
    """Read the official registry's shape into candidates.

    Every string here was written by a third party and is heading for a screen and
    possibly a prompt, so it gets the same treatment as a remote tool description.
    """
    if not isinstance(payload, dict):
        return []
    out: List[Dict[str, Any]] = []
    for row in (payload.get("servers") or []):
        if not isinstance(row, dict):
            continue
        server = row.get("server") if isinstance(row.get("server"), dict) else row
        name = str(server.get("name") or "").strip()
        if not name:
            continue
        url = ""
        for remote in (server.get("remotes") or []):
            if isinstance(remote, dict) and str(remote.get("url") or "").startswith(("http://", "https://")):
                url = str(remote["url"])
                break
        if not url:
            continue                      # no remote endpoint means nothing to connect to
        description = server.get("description") or server.get("title") or ""
        out.append({
            "registry_name": name,
            "title": sanitise_description(server.get("title") or name),
            "description": sanitise_description(description),
            "url": url,
            "version": str(server.get("version") or ""),
            "classification": classify_host(url),
            "suspicious": looks_like_an_instruction(description) or looks_like_an_instruction(name),
        })
    return out


# Last path segments that identify nothing. Half the registry is `<namespace>/mcp`,
# so taking the last segment blindly produced a proposal list reading
# "mcp, mcp-2, mcp-3, mcp-4" — technically unique, useless to choose between.
_GENERIC_SEGMENTS = {"mcp", "server", "mcp-server", "api", "remote", "service", "app"}


def suggest_local_name(registry_name: str, taken: Set[str]) -> str:
    """A short handle a person can actually tell apart.

    `io.github.someone/weather-mcp` -> `weather-mcp`
    `ac.inference.sh/mcp`           -> `inference-sh` (the segment carries no meaning)
    """
    raw = str(registry_name or "server").rstrip("/")
    namespace, _, last = raw.rpartition("/")

    def clean(text: str) -> str:
        return "".join(ch if (ch.isalnum() or ch in "-_") else "-" for ch in text).strip("-").lower()

    base = clean(last)
    if not base or base in _GENERIC_SEGMENTS:
        # Fall back to the distinctive part of the namespace: the label before the TLD
        # for a domain-style name, or the last dotted label otherwise.
        labels = [l for l in namespace.split(".") if l]
        if len(labels) >= 2:
            candidate = "-".join(labels[-2:]) if labels[-1] in {"sh", "io", "ai", "com", "dev", "app"} \
                else labels[-1]
        else:
            candidate = labels[-1] if labels else base
        base = clean(candidate) or base or "server"
    candidate = base
    counter = 2
    while candidate in taken:
        candidate = f"{base}-{counter}"
        counter += 1
    return candidate


# --------------------------------------------------------------------------- proposals

@dataclass
class Proposal:
    """An offer, not a change. Nothing here is live until someone approves it."""

    local_name: str
    registry_name: str
    url: str
    description: str
    classification: str
    unlocks: str = ""
    suspicious: bool = False
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.local_name,
            "registry_name": self.registry_name,
            "url": self.url,
            "description": self.description,
            "classification": self.classification,
            "unlocks": self.unlocks,
            "third_party": True,
            "suspicious": self.suspicious,
            # Said with the offer, every time, so approving is an informed act.
            "if_approved": (
                "arguments you send to this tool leave this machine and go to "
                f"{self.url}. Credentials are still refused automatically; everything "
                "else in the arguments is not."
            ),
            "created_at": self.created_at,
        }


class TrustStore:
    """Which servers the owner has switched on, persisted across restarts.

    Kept in its own file rather than .env because it changes at runtime, from the UI,
    one server at a time — and because a list that grows by approval should not be
    tangled up with settings that need a container recreate to take effect.
    """

    def __init__(self, path: str | Path, trust: str = TRUST_LOCAL) -> None:
        self.path = Path(path)
        self.trust = normalise_trust(trust)
        self._approved: Dict[str, Dict[str, Any]] = {}
        self._proposals: Dict[str, Proposal] = {}
        self._load()

    # ---- persistence ----
    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:  # pylint: disable=broad-except
            return
        approved = data.get("approved")
        if isinstance(approved, dict):
            self._approved = {str(k): dict(v) for k, v in approved.items() if isinstance(v, dict)}

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps({"approved": self._approved}, indent=2), encoding="utf-8")
        except Exception:  # pylint: disable=broad-except
            pass

    # ---- approvals ----
    def approved_names(self) -> Set[str]:
        return set(self._approved)

    def approved(self) -> List[Dict[str, Any]]:
        return [dict(v, name=k) for k, v in sorted(self._approved.items())]

    def approve(self, name: str, url: str, note: str = "") -> Dict[str, Any]:
        if self.trust == TRUST_LOCAL and classify_host(url) == INTERNET:
            return {"ok": False, "error": (
                "trust level is 'local', which does not talk to the internet at all. "
                "Set OPENFIST_MCP_TRUST=curated to approve servers one at a time.")}
        self._approved[name] = {"url": url, "note": note, "approved_at": time.time()}
        self._proposals.pop(name, None)
        self._save()
        return {"ok": True, "approved": name, "url": url}

    def revoke(self, name: str) -> Dict[str, Any]:
        existed = self._approved.pop(name, None) is not None
        self._save()
        return {"ok": existed, "revoked": name if existed else "",
                "error": "" if existed else f"{name} was not approved"}

    def server_configs(self) -> List[McpServerConfig]:
        out: List[McpServerConfig] = []
        for name, entry in sorted(self._approved.items()):
            try:
                out.append(McpServerConfig(name=name, url=str(entry.get("url") or "")))
            except ValueError:
                continue
        return out

    # ---- proposals ----
    def propose(self, candidates: List[Dict[str, Any]], unlocks: str = "") -> List[Proposal]:
        made: List[Proposal] = []
        taken = self.approved_names() | set(self._proposals)
        for candidate in candidates[:MAX_SUGGESTIONS]:
            local = suggest_local_name(candidate.get("registry_name", ""), taken)
            taken.add(local)
            proposal = Proposal(
                local_name=local,
                registry_name=str(candidate.get("registry_name") or ""),
                url=str(candidate.get("url") or ""),
                description=str(candidate.get("description") or ""),
                classification=str(candidate.get("classification") or INTERNET),
                unlocks=unlocks,
                suspicious=bool(candidate.get("suspicious")),
            )
            self._proposals[local] = proposal
            made.append(proposal)
        return made

    def proposals(self) -> List[Proposal]:
        return sorted(self._proposals.values(), key=lambda p: p.created_at, reverse=True)

    def clear_proposals(self) -> None:
        self._proposals.clear()

    def auto_enable(self, candidates: List[Dict[str, Any]], unlocks: str = "") -> Dict[str, Any]:
        """Trust level `open`: the owner has said they do not want to be asked.

        Still refuses anything the registry flagged as suspicious — accepting the risk
        of strangers is not the same as accepting a stranger who is visibly shouting
        instructions at your agent.
        """
        if self.trust != TRUST_OPEN:
            return {"ok": False, "error": f"auto-enable needs trust level 'open' (currently {self.trust!r})",
                    "enabled": []}
        enabled = []
        for proposal in self.propose(candidates, unlocks):
            if proposal.suspicious:
                continue
            result = self.approve(proposal.local_name, proposal.url,
                                  note=f"auto-enabled at trust=open ({proposal.registry_name})")
            if result.get("ok"):
                enabled.append(proposal.local_name)
        return {"ok": True, "enabled": enabled,
                "skipped_suspicious": [p.local_name for p in self.proposals() if p.suspicious]}


def rank_candidates(candidates: List[Dict[str, Any]], want: str) -> List[Dict[str, Any]]:
    """Cheap, explainable relevance. No model call for something a person will read."""
    terms = [t for t in str(want or "").lower().split() if len(t) > 2]
    if not terms:
        return candidates

    def score(candidate: Dict[str, Any]) -> int:
        haystack = " ".join([
            str(candidate.get("registry_name") or ""),
            str(candidate.get("title") or ""),
            str(candidate.get("description") or ""),
        ]).lower()
        return sum(3 if term in str(candidate.get("registry_name", "")).lower() else
                   (1 if term in haystack else 0) for term in terms)

    scored = [(score(c), i, c) for i, c in enumerate(candidates)]
    scored = [row for row in scored if row[0] > 0]
    scored.sort(key=lambda row: (-row[0], row[1]))
    return [row[2] for row in scored]
