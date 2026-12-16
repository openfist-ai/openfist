"""OpenFist as an MCP server — this machine's GPU, offered as skills.

The competitive point
--------------------
Everyone is building agents. Very few are offering *a local graphics card* as
something another agent can call. OpenFist already knows what this machine can do,
what each capability costs in VRAM, and who is resident right now; MCP is the wire
format the industry settled on for exposing exactly that. So instead of competing
with every other agent on agent-ness, OpenFist can also be the local capability layer
they plug into — while still being a complete agent on its own.

Protocol
--------
Built for the **2026-07-28** specification, which is stateless: no `initialize`
handshake, no `Mcp-Session-Id`, each request self-describing and free to land on any
instance. `server/discover` is optional rather than required. The legacy
`initialize` / `notifications/initialized` pair is still answered, because a server
that only speaks the newest revision is a server half the clients cannot use.

Honesty rules that apply here as much as anywhere
-------------------------------------------------
* **A capability that is not installed is not advertised.** A tool that is listed and
  always fails is a lie told in a machine-readable format.
* **A call that could not run says why, with the number.** "Short by 7768 MB" is
  actionable; "error" is not.
* Nothing here reports success it did not verify.
"""
from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Dict, List, Optional

PROTOCOL_VERSION = "2026-07-28"
SUPPORTED_PROTOCOL_VERSIONS = ("2026-07-28", "2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
# 10bf QR1 part 3 (found live, the host agent's MCP face): `initialize` is the pre-2026-07-28 handshake; a client that
# falls back to it supports only older revisions there, so it is never answered "2026-07-28".
LEGACY_PROTOCOL_VERSIONS = tuple(v for v in SUPPORTED_PROTOCOL_VERSIONS if v < "2026-07-28")
LEGACY_FALLBACK = "2025-06-18"
SERVER_NAME = "openfist"
SERVER_TITLE = "OpenFist — local GPU capabilities"

# JSON-RPC 2.0
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

# tools/list may be cached by clients; capabilities change when a manifest changes or
# a model loads, so this is short rather than aggressive.
TOOLS_CACHE_TTL_MS = 30_000


def _text(content: str) -> Dict[str, Any]:
    return {"type": "text", "text": content}


def _image(base64_data: str, mime_type: str = "image/png") -> Dict[str, Any]:
    return {"type": "image", "data": base64_data, "mimeType": mime_type}


def error_response(request_id: Any, code: int, message: str,
                   data: Optional[Any] = None) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        payload["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": payload}


def result_response(request_id: Any, result: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


# --------------------------------------------------------------------------- tools

CORE_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "gpu_status",
        "description": (
            "What this machine's GPU has free right now, and which models are resident. "
            "Call this before asking for anything heavy: capability here is bounded by "
            "free VRAM, not by how many models are installed."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "capability_plan",
        "description": (
            "Dry run: could this machine run a capability right now, and what would have "
            "to be evicted first? Answers 'why not' with a number instead of a shrug."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"capability": {"type": "string", "description": "capability name"}},
            "required": ["capability"],
            "additionalProperties": False,
        },
    },
]

# What each capability's declared tool looks like on the wire. Keyed by the tool name
# a manifest exposes, so adding a capability adds its tools without touching this file
# beyond a schema entry.
TOOL_SCHEMAS: Dict[str, Dict[str, Any]] = {
    "image_generate": {
        "description": (
            "Generate an image on this machine's GPU and return it. Runs SDXL-Turbo "
            "locally; roughly 3 seconds for 1024x1024 on an RTX 3090. Nothing leaves "
            "the machine."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "what to draw"},
                "negative_prompt": {"type": "string", "description": "what to avoid"},
                "width": {"type": "integer", "default": 1024},
                "height": {"type": "integer", "default": 1024},
                "steps": {"type": "integer", "description": "0 uses the model default"},
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
    "music_generate": {
        "description": "Generate music on this machine's GPU from a text description.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string"},
                "seconds": {"type": "integer", "default": 30},
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
    "speech_to_text": {
        "description": "Transcribe audio on this machine.",
        "inputSchema": {
            "type": "object",
            "properties": {"audio_base64": {"type": "string"}},
            "required": ["audio_base64"],
            "additionalProperties": False,
        },
    },
    "text_to_speech": {
        "description": "Speak text on this machine and return the audio.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}, "voice": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
    },
}


def build_tool_list(manifests: Dict[str, Any], extra_tools: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Core tools plus the tools of every capability that is actually installed.

    A capability declared but not installed (music, today) is deliberately absent:
    advertising a tool that can only fail is a lie in a machine-readable format.
    `extra_tools` are fully-formed specs from elsewhere (§11af skill packs) -- every enabled
    skill is an MCP tool with no per-skill code here.
    """
    tools: List[Dict[str, Any]] = [dict(t) for t in CORE_TOOLS]
    for spec in (extra_tools or []):
        if isinstance(spec, dict) and spec.get("name"):
            tools.append(dict(spec))
    for name in sorted(manifests):
        manifest = manifests[name]
        installed = bool(getattr(manifest, "service", {}).get("installed", True))
        if not installed:
            continue
        for tool_name in getattr(manifest, "tools_exposed", []):
            schema = TOOL_SCHEMAS.get(tool_name)
            if not schema:
                continue
            tools.append({
                "name": tool_name,
                "description": schema["description"],
                "inputSchema": schema["inputSchema"],
                "_meta": {
                    "openfist/capability": name,
                    "openfist/vram_mb": getattr(manifest, "load_mb", 0),
                    "openfist/cold_start_seconds": getattr(manifest, "cold_start_seconds", 0),
                },
            })
    return tools


def server_info(manifests: Dict[str, Any]) -> Dict[str, Any]:
    installed = [n for n, m in manifests.items()
                 if bool(getattr(m, "service", {}).get("installed", True))]
    return {
        "name": SERVER_NAME,
        "title": SERVER_TITLE,
        "version": "1.0.0",
        "_meta": {"openfist/capabilities": sorted(installed)},
    }


def discover_payload(manifests: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": server_info(manifests),
        "instructions": (
            "These tools run on a single local machine with one GPU. Call gpu_status "
            "first for anything heavy — a request that does not fit is refused with the "
            "shortfall in MB rather than queued indefinitely."
        ),
    }


def negotiate_protocol(requested: Optional[str], method: str = "server/discover") -> str:
    """Answer in a revision the client can read. Newest supported wins on no request; initialize, the legacy
    handshake, only ever answers a legacy revision."""
    if method == "initialize":
        return requested if requested in LEGACY_PROTOCOL_VERSIONS else LEGACY_FALLBACK
    if requested and requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested
    return PROTOCOL_VERSION


# --------------------------------------------------------------------------- dispatch

class McpServer:
    """JSON-RPC dispatch. All side effects are injected, so this is testable offline."""

    def __init__(
        self,
        manifests_provider: Callable[[], Dict[str, Any]],
        call_tool: Callable[[str, Dict[str, Any]], Awaitable[Dict[str, Any]]],
        extra_tools_provider: Optional[Callable[[], List[Dict[str, Any]]]] = None,
    ) -> None:
        self._manifests = manifests_provider
        self._call_tool = call_tool
        self._extra_tools = extra_tools_provider or (lambda: [])

    def _tools(self, manifests: Dict[str, Any]) -> List[Dict[str, Any]]:
        try:
            extra = self._extra_tools()
        except Exception:  # pylint: disable=broad-except
            extra = []
        return build_tool_list(manifests, extra)

    async def handle(self, message: Any) -> Optional[Dict[str, Any]]:
        """One JSON-RPC message in, one response out (None for notifications)."""
        if not isinstance(message, dict):
            return error_response(None, INVALID_REQUEST, "expected a JSON-RPC object")
        if message.get("jsonrpc") != "2.0":
            return error_response(message.get("id"), INVALID_REQUEST,
                                  "only JSON-RPC 2.0 is supported")

        method = str(message.get("method") or "")
        request_id = message.get("id")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        is_notification = "id" not in message

        # Notifications get no response, by the spec. The legacy initialized notice is
        # accepted so 2024/2025-era clients complete their handshake.
        if is_notification:
            return None

        manifests = self._manifests()

        if method == "ping":
            return result_response(request_id, {})

        if method in ("server/discover", "initialize"):
            payload = discover_payload(manifests)
            # Legacy initialize echoes back the version the client asked for when we
            # can speak it; a mismatch here is what makes old clients hang up.
            payload["protocolVersion"] = negotiate_protocol(params.get("protocolVersion"), method)
            return result_response(request_id, payload)

        if method == "tools/list":
            return result_response(request_id, {
                "tools": self._tools(manifests),
                # 2026-07-28 cache metadata: capabilities change when a manifest changes
                # or a model loads, so keep it short.
                "ttlMs": TOOLS_CACHE_TTL_MS,
                "cacheScope": "server",
            })

        if method == "tools/call":
            name = str(params.get("name") or "")
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if not name:
                return error_response(request_id, INVALID_PARAMS, "tools/call needs a tool name")
            known = {t["name"] for t in self._tools(manifests)}
            if name not in known:
                # Say what IS available rather than only what is not.
                return error_response(
                    request_id, INVALID_PARAMS,
                    f"unknown tool {name!r}",
                    {"available": sorted(known)},
                )
            try:
                outcome = await self._call_tool(name, arguments)
            except Exception as exc:  # pylint: disable=broad-except
                # A tool error is reported IN the result with isError, not as a
                # protocol error: the call was well formed, the work failed.
                return result_response(request_id, {
                    "content": [_text(f"{name} failed: {exc}")],
                    "isError": True,
                })
            return result_response(request_id, outcome)

        return error_response(request_id, METHOD_NOT_FOUND, f"unknown method {method!r}")

    async def handle_payload(self, raw: Any) -> Any:
        """A single message or a batch. Returns None when everything was a notification."""
        if isinstance(raw, list):
            if not raw:
                return error_response(None, INVALID_REQUEST, "empty batch")
            replies = [r for r in [await self.handle(item) for item in raw] if r is not None]
            return replies or None
        return await self.handle(raw)


# --------------------------------------------------------------------------- results

def tool_text_result(text: str, is_error: bool = False) -> Dict[str, Any]:
    return {"content": [_text(text)], "isError": bool(is_error)}


def tool_image_result(base64_png: str, note: str = "") -> Dict[str, Any]:
    content: List[Dict[str, Any]] = [_image(base64_png)]
    if note:
        content.append(_text(note))
    return {"content": content, "isError": False}


def tool_audio_result(base64_audio: str, note: str = "",
                      mime_type: str = "audio/mpeg") -> Dict[str, Any]:
    """An audio content block. MCP carries audio the same shape as images, with its own type.

    Added when ACE-Step became a real capability (2026-09-05): returning a song as a text
    block saying "here is your song" would have been the fabricated-success pattern in a
    machine-readable wrapper.
    """
    content: List[Dict[str, Any]] = [
        {"type": "audio", "data": base64_audio, "mimeType": mime_type}
    ]
    if note:
        content.append(_text(note))
    return {"content": content, "isError": False}


def tool_json_result(payload: Any, note: str = "") -> Dict[str, Any]:
    body = json.dumps(payload, indent=2, default=str)
    content = [_text(body)]
    if note:
        content.insert(0, _text(note))
    return {"content": content, "isError": False, "structuredContent": payload}
