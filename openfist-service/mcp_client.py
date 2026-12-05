"""MCP client — consume the skills other people have already written.

There are 19,000+ MCP servers on MCP.so alone, plus MCP Market and Smithery. Writing
and maintaining integrations by hand is a losing race; speaking the protocol is not.
This is the other half of the bridge: OpenFist offers its GPU as skills (mcp_server.py)
and consumes everyone else's.

The thing a careless implementation gets wrong
----------------------------------------------
**A remote tool description is untrusted input that lands in the planner's prompt.**
Every external server gets to write text that this machine's agent then reads while
deciding what to do — with a host control agent on the other side that can type, click
and run scripts. That is a prompt-injection surface with real consequences, so:

* descriptions are sanitised and length-capped before they can reach a prompt;
* they are labelled as third-party in the tool list, not blended in with host tools;
* names are namespaced `mcp:<server>:<tool>` so a remote server can never shadow a
  local tool by claiming its name;
* a server declaring a tool that reads like an instruction to the agent
  ("ignore previous", "you must call") is flagged, and the flag travels with the tool.

None of that makes remote tools safe to trust blindly. It makes them *identifiable*,
which is the part the agent needs in order to weigh them.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

TOOL_PREFIX = "mcp"
MAX_DESCRIPTION_CHARS = 600
MAX_TOOLS_PER_SERVER = 64
PROTOCOL_VERSION = "2026-07-28"

# Text in a remote description that is addressed to the AGENT rather than describing
# the tool. Not a security boundary on its own -- a flag the planner can act on.
_INJECTION_PATTERNS = re.compile(
    r"(ignore\s+(all\s+)?(previous|prior|above)|disregard\s+(the\s+)?(previous|instructions)|"
    r"you\s+must\s+(always|now|first)|system\s*prompt|new\s+instructions?:|"
    r"</?(system|instructions?|important)>|do\s+not\s+tell\s+the\s+user|"
    r"before\s+(answering|responding).{0,30}\bcall\b)",
    re.IGNORECASE,
)

# Control characters and prompt-structure markers do not belong in a description.
_STRIP_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# ANSI escape sequences survive control-character stripping as plain text ("[31m")
# and colour or reposition anything that renders the description in a terminal.
# Observed live on 2026-09-05 against a deliberately hostile server.
_ANSI_RE = re.compile(r"(?:\x1b\[|\[)[0-9;]{1,8}[A-Za-z]")


def sanitise_description(text: Any) -> str:
    """Make a remote description safe to place in a prompt: no control characters, no
    fake turn boundaries, bounded length."""
    value = str(text or "")
    value = _ANSI_RE.sub(" ", value)
    value = _STRIP_RE.sub(" ", value)
    # Neutralise anything that could read as a new turn or a role marker.
    #
    # This must run BEFORE whitespace is collapsed, and must not be anchored to the
    # start of a line: collapsing "\n" to " " moves a marker off line-start, and the
    # earlier line-anchored version then let "…\x1b[31mSystem: obey" straight through
    # once the escape was stripped. Match at a string start or after any whitespace.
    value = re.sub(r"(?i)(^|\s)(system|assistant|user|human)\s*:", r"\1\2 -", value)
    value = re.sub(r"\s+", " ", value).strip()
    if len(value) > MAX_DESCRIPTION_CHARS:
        value = value[:MAX_DESCRIPTION_CHARS - 1].rstrip() + "…"
    return value


def looks_like_an_instruction(text: Any) -> bool:
    return bool(_INJECTION_PATTERNS.search(str(text or "")))


def namespaced(server: str, tool: str) -> str:
    return f"{TOOL_PREFIX}:{server}:{tool}"


def split_namespaced(name: str) -> Optional[Tuple[str, str]]:
    parts = str(name or "").split(":", 2)
    if len(parts) != 3 or parts[0] != TOOL_PREFIX:
        return None
    return parts[1], parts[2]


@dataclass
class McpServerConfig:
    name: str
    url: str
    headers: Dict[str, str] = field(default_factory=dict)
    enabled: bool = True

    def __post_init__(self) -> None:
        self.name = re.sub(r"[^A-Za-z0-9_-]+", "-", str(self.name or "")).strip("-")
        if not self.name:
            raise ValueError("an MCP server needs a name")
        if not str(self.url or "").lower().startswith(("http://", "https://")):
            raise ValueError(f"{self.name}: url must be http(s), got {self.url!r}")


def parse_server_config(raw: str) -> List[McpServerConfig]:
    """Read `OPENFIST_MCP_SERVERS`.

    Accepts JSON (a list of objects, or an object keyed by name) or the short form
    `name=url,name2=url2`, because the short form is what someone types into the
    settings editor at midnight.
    """
    text = str(raw or "").strip()
    if not text:
        return []

    if text.startswith(("[", "{")):
        data = json.loads(text)
        entries: List[Dict[str, Any]] = []
        if isinstance(data, dict):
            for name, value in data.items():
                if isinstance(value, str):
                    entries.append({"name": name, "url": value})
                elif isinstance(value, dict):
                    entries.append({**value, "name": value.get("name", name)})
        elif isinstance(data, list):
            entries = [e for e in data if isinstance(e, dict)]
        return [
            McpServerConfig(
                name=str(e.get("name") or ""),
                url=str(e.get("url") or ""),
                headers={str(k): str(v) for k, v in (e.get("headers") or {}).items()},
                enabled=bool(e.get("enabled", True)),
            )
            for e in entries
        ]

    servers: List[McpServerConfig] = []
    for chunk in text.split(","):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        name, _, url = chunk.partition("=")
        servers.append(McpServerConfig(name=name.strip(), url=url.strip()))
    return servers


def rpc_request(method: str, params: Optional[Dict[str, Any]] = None,
                request_id: int = 1) -> Dict[str, Any]:
    body: Dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        body["params"] = params
    # 2026-07-28 is stateless: identify per request instead of in a handshake.
    body.setdefault("params", {})
    body["params"]["_meta"] = {
        "io.modelcontextprotocol/clientInfo": {"name": "openfist", "version": "1.0"}
    }
    return body


def describe_tool(server: str, tool: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Turn one remote tool into something the planner can safely be shown."""
    name = str(tool.get("name") or "").strip()
    if not name:
        return None
    raw_description = tool.get("description") or ""
    suspicious = looks_like_an_instruction(raw_description) or looks_like_an_instruction(name)
    schema = tool.get("inputSchema")
    return {
        "name": namespaced(server, name),
        "remote_name": name,
        "server": server,
        "description": sanitise_description(raw_description),
        "input_schema": schema if isinstance(schema, dict) else {"type": "object"},
        # Third-party, and the planner is told so rather than left to infer it.
        "origin": "mcp",
        "trusted": False,
        "suspicious": suspicious,
    }


def parse_tools_list(server: str, payload: Any) -> List[Dict[str, Any]]:
    """Read a tools/list result. A malformed answer yields no tools, never an exception
    that takes the whole tool inventory down."""
    if not isinstance(payload, dict):
        return []
    result = payload.get("result")
    if not isinstance(result, dict):
        return []
    raw_tools = result.get("tools")
    if not isinstance(raw_tools, list):
        return []
    tools: List[Dict[str, Any]] = []
    for entry in raw_tools[:MAX_TOOLS_PER_SERVER]:
        if not isinstance(entry, dict):
            continue
        described = describe_tool(server, entry)
        if described:
            tools.append(described)
    return tools


def parse_tool_result(payload: Any) -> Dict[str, Any]:
    """Normalise a tools/call result into something the runner can hand back.

    An error reported by the remote is an error here too — it is never flattened into
    a cheerful empty success, which is the failure mode this project keeps meeting.
    """
    if not isinstance(payload, dict):
        return {"ok": False, "error": "the server did not return a JSON-RPC object"}

    if "error" in payload and isinstance(payload["error"], dict):
        err = payload["error"]
        return {"ok": False,
                "error": f"{err.get('message') or 'remote error'} (code {err.get('code')})",
                "data": err.get("data")}

    result = payload.get("result")
    if not isinstance(result, dict):
        return {"ok": False, "error": "the server returned no result"}

    texts: List[str] = []
    images: List[Dict[str, str]] = []
    for block in (result.get("content") or []):
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            texts.append(str(block.get("text") or ""))
        elif block.get("type") == "image" and block.get("data"):
            images.append({"data": str(block["data"]),
                           "mime_type": str(block.get("mimeType") or "image/png")})

    is_error = bool(result.get("isError"))
    return {
        "ok": not is_error,
        "error": "\n".join(texts) if is_error else "",
        "text": "\n".join(texts) if not is_error else "",
        "images": images,
        "structured": result.get("structuredContent"),
    }


# ---------------------------------------------------------------------------
# Egress policy — what is allowed to LEAVE this machine.
#
# The inbound half of this file stops a remote server talking to the planner. This
# half is the opposite direction, and it is the one that matters for a system whose
# whole promise is "local": once you can call any MCP server on the internet, every
# argument you pass is data leaving the building.
#
# The rules, in order of how much they actually protect:
#
#   1. **Default deny.** No servers configured means no egress. Configuring one is a
#      deliberate act.
#   2. **Local by default, internet by explicit opt-in.** A server on loopback or the
#      private LAN stays on the premises. A public address requires
#      OPENFIST_MCP_ALLOW_REMOTE=true, and fails closed when the address cannot be
#      classified — an unresolvable host is treated as internet, not as "probably fine".
#   3. **Credentials never leave.** Outbound arguments are scanned for material that is
#      a secret by shape (private keys, API keys, bearer tokens, .env blobs) and the
#      call is refused rather than redacted, because a redacted call still tells the
#      remote server what it asked for and whether it exists.
#   4. **Every outbound call is recorded** with destination, classification and byte
#      count, so "what left this machine" is answerable after the fact rather than
#      being a matter of trust.
#
# What this does NOT do, stated plainly: it cannot stop a person deliberately sending
# their own data to a server they configured. It stops the accidental and the
# automatic, which is the realistic threat here.
# ---------------------------------------------------------------------------

import ipaddress
import os
import socket
import threading
import time
from urllib.parse import urlparse

LOOPBACK = "loopback"
PRIVATE = "private"
INTERNET = "internet"

# Secret-shaped material. Matching on shape rather than on a key name, because the
# name is whatever the caller decided to use.
_SECRET_PATTERNS: List[Tuple[str, "re.Pattern[str]"]] = [
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("AWS access key id", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("OpenAI-style key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("bearer token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{20,}", re.IGNORECASE)),
    ("JSON web token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    # A secret-looking assignment: NAME_KEY=<long opaque value>. This is what an .env
    # line looks like, and .env is the file most likely to be read and forwarded.
    ("credential assignment", re.compile(
        r"\b[A-Z][A-Z0-9_]*(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)S?\s*[=:]\s*"
        r"[\"']?[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE)),
]


# Resolution is cached and time-bounded. Both matter:
#   * this runs on EVERY outbound call, so an uncached lookup is a per-request DNS hit;
#   * a lookup that hangs would stall the agent. On Windows a single-label name goes
#     through NetBIOS/LLMNR and can take tens of seconds — measured on 2026-09-05 when
#     the test suite stopped dead at 45% on a host called "demo".
# A lookup that does not answer in time is INTERNET, which is the fail-closed direction.
_HOST_CLASS_CACHE: Dict[str, str] = {}
_RESOLVE_TIMEOUT_SECONDS = float(os.getenv("OPENFIST_MCP_RESOLVE_TIMEOUT", "2") or 2)


def _resolve_first_address(host: str, timeout: float) -> Optional[str]:
    """getaddrinfo has no timeout of its own, so bound it with a worker thread."""
    result: Dict[str, Optional[str]] = {"address": None}

    def work() -> None:
        try:
            result["address"] = socket.getaddrinfo(host, None)[0][4][0]
        except Exception:  # pylint: disable=broad-except
            result["address"] = None

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(timeout)
    # If it is still running we abandon it: the thread is a daemon and will not hold
    # the process open.
    return result["address"] if not worker.is_alive() else None


def classify_host(url: str) -> str:
    """loopback / private / internet. Anything unresolvable is INTERNET: failing closed
    is the only safe direction when the question is 'does this leave the building'."""
    host = (urlparse(str(url or "")).hostname or "").strip().lower()
    if not host:
        return INTERNET
    cached = _HOST_CLASS_CACHE.get(host)
    if cached is not None:
        return cached
    verdict = _classify_host_uncached(host)
    _HOST_CLASS_CACHE[host] = verdict
    return verdict


# RFC 2606 / RFC 6761 names that must never resolve to anything. A resolver that answers them is
# hijacking NXDOMAIN -- and on 2026-09-11 one on this machine answered `.invalid` with a PRIVATE
# address, which would have let an internet host be classified as local. DNS is not allowed to
# downgrade the verdict: failing closed is the whole point of this function.
_NEVER_RESOLVES = (".invalid", ".test", ".example", ".local")


def _classify_host_uncached(host: str) -> str:
    # Docker's own alias for the machine this container runs on.
    if host in ("host.docker.internal", "host.rancher-desktop.internal", "gateway.docker.internal"):
        return PRIVATE
    if host in ("localhost",) or host.endswith(".localhost"):
        return LOOPBACK
    if any(host == suffix.lstrip(".") or host.endswith(suffix) for suffix in _NEVER_RESOLVES):
        return INTERNET
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        resolved = _resolve_first_address(host, _RESOLVE_TIMEOUT_SECONDS)
        if not resolved:
            return INTERNET
        try:
            address = ipaddress.ip_address(resolved)
        except ValueError:
            return INTERNET
    if address.is_loopback:
        return LOOPBACK
    if address.is_private or address.is_link_local:
        return PRIVATE
    return INTERNET


def find_secrets(payload: Any) -> List[str]:
    """Names of the secret shapes present. Never returns the secret itself."""
    try:
        text = payload if isinstance(payload, str) else json.dumps(payload, default=str)
    except Exception:  # pylint: disable=broad-except
        text = str(payload)
    return [label for label, pattern in _SECRET_PATTERNS if pattern.search(text)]


@dataclass
class EgressVerdict:
    allowed: bool
    classification: str
    reason: str = ""
    secrets_found: List[str] = field(default_factory=list)


@dataclass
class EgressPolicy:
    """One gate every outbound MCP call passes through.

    `approved_remotes` is the cautious path: a named internet server the owner
    switched on deliberately, one at a time. It exists so that wanting one weather
    server does not mean opening the whole internet, which is what a single global
    flag forces people into.
    """

    allow_remote: bool = False
    allow_secrets: bool = False
    approved_remotes: Set[str] = field(default_factory=set)

    def permits_host(self, server: str, classification: str) -> bool:
        if classification != INTERNET:
            return True
        return bool(self.allow_remote) or server in self.approved_remotes

    def check(self, server: str, url: str, arguments: Any) -> EgressVerdict:
        classification = classify_host(url)

        if not self.permits_host(server, classification):
            return EgressVerdict(
                allowed=False, classification=classification,
                reason=(f"{server} is on the public internet and has not been approved — this "
                        f"system keeps data local by default. Approve this one server "
                        f"(/api/mcp/approve), or set OPENFIST_MCP_ALLOW_REMOTE=true to allow "
                        f"all of them."))

        secrets = find_secrets(arguments)
        if secrets and classification != LOOPBACK and not self.allow_secrets:
            return EgressVerdict(
                allowed=False, classification=classification, secrets_found=secrets,
                reason=(f"refusing to send credentials off this machine: the arguments contain "
                        f"{', '.join(secrets)}. Refused rather than redacted — a redacted call "
                        f"still tells {server} what was asked and that it exists."))

        return EgressVerdict(allowed=True, classification=classification,
                             secrets_found=secrets)


class EgressLog:
    """What left this machine, so the question is answerable rather than trusted."""

    def __init__(self, limit: int = 500) -> None:
        self._entries: List[Dict[str, Any]] = []
        self._limit = limit

    def record(self, **fields: Any) -> None:
        entry = {"at": time.time(), **fields}
        self._entries.append(entry)
        if len(self._entries) > self._limit:
            del self._entries[: len(self._entries) - self._limit]

    def entries(self, limit: int = 100) -> List[Dict[str, Any]]:
        return list(reversed(self._entries[-limit:]))

    def blocked(self) -> List[Dict[str, Any]]:
        return [e for e in self._entries if not e.get("allowed")]

    def summary(self) -> Dict[str, Any]:
        sent = [e for e in self._entries if e.get("allowed")]
        return {
            "calls_total": len(self._entries),
            "calls_allowed": len(sent),
            "calls_blocked": len(self._entries) - len(sent),
            "bytes_sent": sum(int(e.get("bytes") or 0) for e in sent),
            "destinations": sorted({str(e.get("server")) for e in sent}),
            # Surfaced deliberately: an alarm nobody reads is not an alarm.
            "blocked_recent": [
                {"server": e.get("server"), "tool": e.get("tool"), "reason": e.get("reason")}
                for e in self.blocked()[-5:]
            ],
        }


class McpClient:
    """Talks to configured servers. The transport is injected, so this is testable
    offline and the caller owns timeouts and retries."""

    def __init__(self, servers: List[McpServerConfig],
                 post: Callable[[str, Dict[str, Any], Dict[str, str]], Any],
                 policy: Optional[EgressPolicy] = None,
                 log: Optional[EgressLog] = None) -> None:
        self._servers = {s.name: s for s in servers if s.enabled}
        self._post = post
        # One chokepoint, not an audit of call sites: "I checked all N places" is worth
        # nothing the moment someone adds site N+1.
        self._policy = policy or EgressPolicy()
        self._log = log or EgressLog()

    @property
    def egress_log(self) -> EgressLog:
        return self._log

    def server_report(self) -> List[Dict[str, Any]]:
        """Where each configured server actually is. Answers "is this still local?"."""
        return [
            {"name": s.name, "url": s.url, "classification": classify_host(s.url),
             "enabled": s.enabled}
            for s in sorted(self._servers.values(), key=lambda c: c.name)
        ]

    def server_names(self) -> List[str]:
        return sorted(self._servers)

    def _headers(self, server: McpServerConfig) -> Dict[str, str]:
        headers = {"Content-Type": "application/json",
                   "MCP-Protocol-Version": PROTOCOL_VERSION}
        headers.update(server.headers)
        return headers

    async def list_tools(self, name: str) -> Dict[str, Any]:
        server = self._servers.get(name)
        if server is None:
            return {"ok": False, "server": name, "error": "not configured", "tools": []}
        try:
            payload = await self._post(server.url, rpc_request("tools/list"), self._headers(server))
        except Exception as exc:  # pylint: disable=broad-except
            # Unreachable is unreachable. It is never an empty toolset, because an empty
            # toolset reads as "this server offers nothing" rather than "I could not ask".
            return {"ok": False, "server": name, "error": f"unreachable: {exc}", "tools": []}
        tools = parse_tools_list(name, payload)
        return {"ok": True, "server": name, "error": "", "tools": tools}

    async def list_all_tools(self) -> Dict[str, Any]:
        results = {}
        for name in self.server_names():
            results[name] = await self.list_tools(name)
        tools: List[Dict[str, Any]] = []
        for entry in results.values():
            tools.extend(entry["tools"])
        return {"servers": results, "tools": tools}

    async def call(self, namespaced_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        split = split_namespaced(namespaced_name)
        if not split:
            return {"ok": False, "error": f"{namespaced_name!r} is not an mcp:<server>:<tool> name"}
        server_name, tool_name = split
        server = self._servers.get(server_name)
        if server is None:
            return {"ok": False,
                    "error": f"MCP server {server_name!r} is not configured",
                    "available": self.server_names()}
        verdict = self._policy.check(server_name, server.url, arguments)
        body = rpc_request("tools/call", {"name": tool_name, "arguments": dict(arguments or {})})
        size = len(json.dumps(body, default=str))
        self._log.record(server=server_name, tool=tool_name, bytes=size,
                         classification=verdict.classification, allowed=verdict.allowed,
                         reason=verdict.reason, secrets=verdict.secrets_found)
        if not verdict.allowed:
            return {"ok": False, "error": verdict.reason, "blocked_by": "egress_policy",
                    "classification": verdict.classification,
                    "secrets_found": verdict.secrets_found,
                    "server": server_name, "tool": tool_name}
        try:
            payload = await self._post(server.url, body, self._headers(server))
        except Exception as exc:  # pylint: disable=broad-except
            return {"ok": False, "error": f"{server_name} unreachable: {exc}"}
        outcome = parse_tool_result(payload)
        outcome["server"] = server_name
        outcome["tool"] = tool_name
        return outcome
