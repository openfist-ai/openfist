"""mcp_face.py -- the host agent's MCP face: OpenFist as an outside agent's hands (wishlist W2.7: B8).

B8 (wishlist, 2026-11-12): "this is the use the owner says he loves: an outside agent (Claude in Cowork or Claude Code)
getting real work done through OpenFist's hands. Today that takes hand-written HTTP and Appendix A." As MCP it is
typed, documented and scoped, and any MCP client can use it.

`POST /mcp` on the agent: JSON-RPC 2.0, the same revisions the stack's own MCP server speaks (stateless 2026-07-28,
plus the legacy `initialize` answered in the client's own revision -- a server that only speaks the newest revision
is one half the clients hang up on). `tools/list` comes from the one tool registry (tool_specs), only the tools the
calling key may use, with their JSON Schemas. `tools/call` goes through the agent's own chokepoint -- the front door,
the key's scope, the CALL line -- exactly as `/control` does; a refusal comes back IN the result (`isError`), because
the call was well formed and the work was refused. `image_fetch` answers with image content blocks a model can see.

Pure protocol: the listing and the call are injected, so this is tested without an agent.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

PROTOCOL_VERSION = "2026-07-28"
SUPPORTED_PROTOCOL_VERSIONS = ("2026-07-28", "2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
# 10bf QR1 part 3 (found live): `initialize` is the pre-2026-07-28 handshake. A 2026-07-28 client that falls back to it
# supports only the older revisions there, so answering it "2026-07-28" made Claude Code 2.1.347 drop OpenFist's MCP
# server ("Server's protocol version is not supported: 2026-07-28"). initialize answers an older revision, always.
LEGACY_PROTOCOL_VERSIONS = tuple(v for v in SUPPORTED_PROTOCOL_VERSIONS if v < "2026-07-28")
LEGACY_FALLBACK = "2025-06-18"
TOOLS_CACHE_TTL_MS = 30000
INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32600, -32601, -32602
TEXT_LIMIT = 200000


def _error(rid: Any, code: int, message: str, data: Any = None) -> Dict[str, Any]:
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": err}


def _result(rid: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def negotiate(requested: Optional[str], method: str = "server/discover") -> str:
    if method == "initialize":
        return requested if requested in LEGACY_PROTOCOL_VERSIONS else LEGACY_FALLBACK
    return requested if requested in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION



def handshake_tag(message: Any) -> str:
    """'initialize:2025-11-25' for a handshake (the method and the revision the client asked for), else ''."""
    if not isinstance(message, dict) or message.get("method") not in ("server/discover", "initialize"):
        return ""
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    asked = re.sub(r"[^0-9A-Za-z._-]", "", str(params.get("protocolVersion") or "-"))[:16] or "-"
    return f"{message['method']}:{asked}"[:40]


def mcp_tool(entry: Dict[str, Any]) -> Dict[str, Any]:
    """A registry listing entry as an MCP tool."""
    return {"name": entry["name"], "description": entry.get("description", ""), "inputSchema": entry.get("input_schema") or {"type": "object"},
            "annotations": {"readOnlyHint": bool(entry.get("read_only")), "title": entry["name"].replace("_", " ")}}


RAW_TEXT_TOOLS = {"claude_context_hook"}   # 11fq: Claude Code reads a hook tool's text as a hook's stdout -- it must be exactly that


def content_for(tool: str, result: Any) -> Dict[str, Any]:
    """A tool's reply as MCP content: pictures as image blocks, everything else as JSON text + structuredContent."""
    payload = result.get("result", result) if isinstance(result, dict) else result
    if tool in RAW_TEXT_TOOLS and isinstance(payload, dict):
        return {"content": [{"type": "text", "text": str(payload.get("text") or "")}], "isError": False}
    content: List[Dict[str, Any]] = []
    if tool == "image_fetch" and isinstance(payload, dict):
        meta = []
        for img in payload.get("images") or []:
            content.append({"type": "image", "data": img.get("jpeg_base64", ""), "mimeType": "image/jpeg"})
            meta.append({k: v for k, v in img.items() if k != "jpeg_base64"})
        text = json.dumps({**{k: v for k, v in payload.items() if k != "images"}, "images": meta}, default=str)
    else:
        text = json.dumps(payload, default=str)
    if len(text) > TEXT_LIMIT:
        text = text[:TEXT_LIMIT] + f"\n… {len(text) - TEXT_LIMIT} characters cut; call the tool with narrower arguments"
    content.insert(0, {"type": "text", "text": text})
    out: Dict[str, Any] = {"content": content, "isError": False}
    if isinstance(payload, dict) and tool != "image_fetch":
        out["structuredContent"] = payload
    return out


def instructions_for(names: List[str]) -> str:
    """The server's instructions, naming only tools this key has (10bb TB4). A client that defers tool definitions
    (Claude Code's tool search) loads these words on every call and searches by them, so they say what the key's tools
    are for -- and never point at a tool the key cannot call."""
    have = set(names or [])
    parts = ["The hands of one Windows/Mac/Linux PC."]
    if have & {"log_digest", "file_digest"}:
        parts.append("Big logs and files: log_digest / file_digest return the numbered lines that matter, so you need not read them whole.")
    if "job_start" in have:
        parts.append("Long work is a job: job_start, then job_wait (it returns when the job ends or its log matches).")
    elif "job_wait" in have:
        parts.append("A long job: job_wait returns when it ends or its log matches -- one call instead of polling.")
    if have & {"patch_apply", "file_put"}:
        parts.append("Change files with patch_apply or file_put, which refuse to overwrite a file that changed since you read it.")
    if "image_fetch" in have:
        parts.append("Pictures: image_fetch.")
    parts.append("Tools you are not given are outside this key's scope.")
    return " ".join(parts)


class McpFace:
    def __init__(self, list_tools: Callable[[], List[Dict[str, Any]]],
                 call: Callable[[str, Dict[str, Any]], Tuple[bool, Any]], server_name: str = "openfist-host-agent",
                 version: str = "") -> None:
        """`call(name, args)` -> (True, result) or (False, (status, detail)) -- a refusal, reported as isError."""
        self.list_tools, self.call, self.server_name, self.version = list_tools, call, server_name, version

    def discover(self) -> Dict[str, Any]:
        try:
            names = [str(t.get("name") or "") for t in self.list_tools()]
        except Exception:  # noqa: BLE001 - instructions never fail the handshake
            names = []
        return {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": self.server_name, "version": self.version or "dev"},
                "instructions": instructions_for(names)}

    def handle(self, message: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(message, dict):
            return _error(None, INVALID_REQUEST, "expected a JSON-RPC object")
        if message.get("jsonrpc") != "2.0":
            return _error(message.get("id"), INVALID_REQUEST, "only JSON-RPC 2.0 is supported")
        if "id" not in message:
            return None                                       # a notification (notifications/initialized and friends)
        rid = message.get("id")
        method = str(message.get("method") or "")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        if method == "ping":
            return _result(rid, {})
        if method in ("server/discover", "initialize"):
            payload = self.discover()
            payload["protocolVersion"] = negotiate(params.get("protocolVersion"), method)
            return _result(rid, payload)
        if method == "tools/list":
            return _result(rid, {"tools": [mcp_tool(t) for t in self.list_tools()], "ttlMs": TOOLS_CACHE_TTL_MS, "cacheScope": "server"})
        if method == "tools/call":
            name = str(params.get("name") or "")
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if not name:
                return _error(rid, INVALID_PARAMS, "tools/call needs a tool name")
            known = {t["name"] for t in self.list_tools()}
            if name not in known:
                return _error(rid, INVALID_PARAMS, f"unknown tool {name!r}", {"available": sorted(known)})
            ok, out = self.call(name, args)
            if not ok:
                status, detail = out
                text = json.dumps({"status": status, "detail": detail}, default=str)
                return _result(rid, {"content": [{"type": "text", "text": f"{name} refused ({status}): {text}"}], "isError": True})
            return _result(rid, content_for(name, out))
        return _error(rid, METHOD_NOT_FOUND, f"unknown method {method!r}")

    def handle_payload(self, raw: Any) -> Any:
        if isinstance(raw, list):
            if not raw:
                return _error(None, INVALID_REQUEST, "empty batch")
            replies = [r for r in (self.handle(m) for m in raw) if r is not None]
            return replies or None
        return self.handle(raw)
