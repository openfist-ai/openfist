"""Wishlist W2.7 (REQUIREMENTS 11ei): the host agent's MCP face (B8). Protocol level here; the whole outside-agent loop
through MCP with a folder-scoped key is tests/integration/test_host_agent_live.py::test_w2_done_means_*."""
import io
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import mcp_face as M  # noqa: E402

HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
TOOLS = [{"name": "job_wait", "description": "wait", "read_only": True, "input_schema": {"type": "object", "properties": {"id": {"type": "string"}}}},
         {"name": "image_fetch", "description": "pics", "read_only": True, "input_schema": {"type": "object"}}]


def face(call=None):
    return M.McpFace(list_tools=lambda: TOOLS, call=call or (lambda n, a: (True, {"ok": True, "result": {"echo": a}})), version="v1")


def test_initialize_answers_in_the_clients_revision_and_discover_in_the_newest():
    f = face()
    assert f.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})["result"]["protocolVersion"] == "2025-03-26"
    assert f.handle({"jsonrpc": "2.0", "id": 2, "method": "server/discover"})["result"]["protocolVersion"] == M.PROTOCOL_VERSION
    assert f.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert f.handle({"jsonrpc": "1.0", "id": 3, "method": "ping"})["error"]["code"] == M.INVALID_REQUEST


def test_tools_list_is_the_registry_with_schemas_and_hints():
    tools = face().handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    assert tools[0] == {"name": "job_wait", "description": "wait", "inputSchema": TOOLS[0]["input_schema"],
                        "annotations": {"readOnlyHint": True, "title": "job wait"}}


def test_a_call_returns_structured_content_a_refusal_is_iserror_and_an_unknown_tool_lists_what_exists():
    ok = face().handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "job_wait", "arguments": {"id": "x"}}})["result"]
    assert ok["isError"] is False and ok["structuredContent"] == {"echo": {"id": "x"}} and json.loads(ok["content"][0]["text"]) == {"echo": {"id": "x"}}
    refused = face(lambda n, a: (False, (403, "key abc123 may not call job_wait"))).handle(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "job_wait", "arguments": {}}})["result"]
    assert refused["isError"] is True and "403" in refused["content"][0]["text"] and "abc123" in refused["content"][0]["text"]
    unknown = face().handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "run_everything"}})
    assert unknown["error"]["code"] == M.INVALID_PARAMS and unknown["error"]["data"]["available"] == ["image_fetch", "job_wait"]


def test_pictures_come_back_as_image_blocks():
    out = face(lambda n, a: (True, {"result": {"images": [{"path": "a.png", "jpeg_base64": "QUJD", "sha256": "f" * 64}], "matched": 1}})).handle(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "image_fetch", "arguments": {}}})["result"]
    assert out["content"][1] == {"type": "image", "data": "QUJD", "mimeType": "image/jpeg"}
    assert "jpeg_base64" not in out["content"][0]["text"] and "a.png" in out["content"][0]["text"]


def test_a_batch_and_the_agent_routes_calls_through_its_own_chokepoint():
    replies = face().handle_payload([{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/x"}])
    assert replies == [{"jsonrpc": "2.0", "id": 1, "result": {}}]
    mcp = HOST[HOST.index("def mcp_endpoint("):HOST.index("def mcp_endpoint(") + 1500]
    assert "control(ControlRequest(tool=name" in mcp and "tools_listing(request)" in mcp
