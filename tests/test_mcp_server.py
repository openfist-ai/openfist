"""OpenFist as an MCP server: this machine's GPU offered as skills.

Built for the 2026-07-28 specification, which is stateless — no initialize handshake,
no Mcp-Session-Id, each request self-describing. The legacy initialize is still
answered, because a server that only speaks the newest revision is a server half the
clients cannot use.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import mcp_server as mcp  # noqa: E402


def manifest(name, tools, load_mb=0, installed=True, cold=5.0):
    return SimpleNamespace(
        name=name, tools_exposed=tools, load_mb=load_mb,
        cold_start_seconds=cold, service={"installed": installed},
    )


MANIFESTS = {
    "image": manifest("image", ["image_generate"], load_mb=7000, cold=9.0),
    "music": manifest("music", ["music_generate"], load_mb=4700, installed=False),
    "speech": manifest("speech", ["speech_to_text", "text_to_speech"]),
}


def run(coro):
    # A fresh loop per call. get_event_loop() picks up whatever loop an earlier test
    # left behind, which passes in isolation and fails in the suite -- exactly the kind
    # of green-alone/red-together result that teaches nothing.
    return asyncio.run(coro)


def server(call=None):
    async def default_call(name, args):
        return mcp.tool_text_result(f"called {name} with {sorted(args)}")
    return mcp.McpServer(lambda: MANIFESTS, call or default_call)


def req(method, params=None, request_id=1):
    msg = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


# --------------------------------------------------------------------------- protocol
def test_discover_reports_the_current_protocol_and_what_is_installed():
    out = run(server().handle(req("server/discover")))
    result = out["result"]
    assert result["protocolVersion"] == "2026-07-28"
    assert result["serverInfo"]["name"] == "openfist"
    assert result["serverInfo"]["_meta"]["openfist/capabilities"] == ["image", "speech"], (
        "music is declared but not installed, so it is not advertised"
    )


def test_legacy_initialize_is_answered_in_the_clients_own_revision():
    """A server that only speaks the newest revision is one half the clients hang up on."""
    out = run(server().handle(req("initialize", {"protocolVersion": "2025-06-18"})))
    assert out["result"]["protocolVersion"] == "2025-06-18"


def test_an_unknown_requested_version_falls_back_to_ours_rather_than_echoing_it():
    out = run(server().handle(req("server/discover", {"protocolVersion": "1999-01-01"})))
    assert out["result"]["protocolVersion"] == mcp.PROTOCOL_VERSION


def test_legacy_initialize_never_answers_the_stateless_revision():
    """10bf QR1 part 3, found live: a 2026-07-28 client falling back to initialize hangs up on "2026-07-28"."""
    for asked in ("2025-11-25", "2099-01-01", "1999-01-01", None, "2026-07-28"):
        got = run(server().handle(req("initialize", {"protocolVersion": asked} if asked else {})))["result"]["protocolVersion"]
        assert got < "2026-07-28" and got in mcp.LEGACY_PROTOCOL_VERSIONS
    assert run(server().handle(req("initialize", {"protocolVersion": "2025-11-25"})))["result"]["protocolVersion"] == "2025-11-25"


def test_notifications_get_no_response():
    out = run(server().handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
    assert out is None


def test_ping_works():
    assert run(server().handle(req("ping")))["result"] == {}


def test_a_non_2_0_message_is_rejected():
    out = run(server().handle({"jsonrpc": "1.0", "id": 1, "method": "ping"}))
    assert out["error"]["code"] == mcp.INVALID_REQUEST


def test_an_unknown_method_is_a_method_not_found():
    out = run(server().handle(req("tools/nope")))
    assert out["error"]["code"] == mcp.METHOD_NOT_FOUND


# --------------------------------------------------------------------------- tools/list
def test_tools_list_advertises_core_tools_and_installed_capabilities_only():
    result = run(server().handle(req("tools/list")))["result"]
    names = {t["name"] for t in result["tools"]}
    assert {"gpu_status", "capability_plan", "image_generate"} <= names
    assert "speech_to_text" in names
    assert "music_generate" not in names, (
        "advertising a tool that can only fail is a lie in a machine-readable format"
    )


def test_tools_list_carries_the_cache_metadata_the_2026_spec_added():
    result = run(server().handle(req("tools/list")))["result"]
    assert result["ttlMs"] > 0 and result["cacheScope"] == "server"


def test_every_tool_has_a_usable_schema():
    for tool in run(server().handle(req("tools/list")))["result"]["tools"]:
        assert tool["description"].strip()
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        for required in schema.get("required", []):
            assert required in schema["properties"], f"{tool['name']}: {required} not in properties"


def test_a_capability_tool_advertises_what_it_will_cost():
    """A remote agent should be able to see the VRAM price before calling."""
    tools = {t["name"]: t for t in run(server().handle(req("tools/list")))["result"]["tools"]}
    meta = tools["image_generate"]["_meta"]
    assert meta["openfist/vram_mb"] == 7000
    assert meta["openfist/cold_start_seconds"] == 9.0


# --------------------------------------------------------------------------- tools/call
def test_calling_a_tool_passes_the_arguments_through():
    out = run(server().handle(req("tools/call", {"name": "gpu_status", "arguments": {}})))
    assert out["result"]["isError"] is False


def test_an_unknown_tool_says_what_is_available():
    out = run(server().handle(req("tools/call", {"name": "nope", "arguments": {}})))
    assert out["error"]["code"] == mcp.INVALID_PARAMS
    assert "gpu_status" in out["error"]["data"]["available"]


def test_a_tool_that_raises_is_an_error_in_the_result_not_a_protocol_error():
    """The call was well formed; the work failed. Those are different things."""
    async def boom(_name, _args):
        raise RuntimeError("the card is on fire")
    out = run(server(boom).handle(req("tools/call", {"name": "gpu_status", "arguments": {}})))
    assert "error" not in out
    assert out["result"]["isError"] is True
    assert "the card is on fire" in out["result"]["content"][0]["text"]


def test_tools_call_without_a_name_is_invalid_params():
    out = run(server().handle(req("tools/call", {"arguments": {}})))
    assert out["error"]["code"] == mcp.INVALID_PARAMS


# --------------------------------------------------------------------------- batching
def test_a_batch_returns_only_the_replies_that_are_owed():
    batch = [req("ping", request_id=1),
             {"jsonrpc": "2.0", "method": "notifications/initialized"},
             req("tools/list", request_id=2)]
    out = run(server().handle_payload(batch))
    assert [r["id"] for r in out] == [1, 2]


def test_an_all_notification_batch_returns_nothing():
    out = run(server().handle_payload([{"jsonrpc": "2.0", "method": "notifications/initialized"}]))
    assert out is None


def test_an_empty_batch_is_an_invalid_request():
    out = run(server().handle_payload([]))
    assert out["error"]["code"] == mcp.INVALID_REQUEST


# --------------------------------------------------------------------------- results
def test_an_image_result_carries_the_image_not_a_description_of_one():
    result = mcp.tool_image_result("QUJD", note="generated locally")
    assert result["content"][0]["type"] == "image"
    assert result["content"][0]["mimeType"] == "image/png"
    assert result["isError"] is False


def test_a_json_result_is_also_structured_for_clients_that_read_it():
    result = mcp.tool_json_result({"free_mb": 10818})
    assert result["structuredContent"]["free_mb"] == 10818


# --------------------------------------------------------------------------- wiring
def test_the_service_refuses_a_heavy_call_with_a_number_rather_than_thrashing():
    """The MCP image tool must not reach the card without an admission decision.

    This used to assert that ``mcp_call_tool`` itself called the broker. That was true and
    also beside the point: on 2026-09-05 two OTHER paths reached the same GPU without
    asking. The admission check now lives in ``generate_image_locally``, the single door,
    so what this test guards is that the MCP tool goes through that door -- and
    ``tests/test_image_one_door.py`` guards that the door is the only way in.
    """
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(
        encoding="utf-8", errors="replace")
    assert "broker_acquire" in source
    tool = source.split("async def mcp_call_tool", 1)[1].split('\n@app.', 1)[0]
    image_branch = tool.split('if name == "image_generate":', 1)[1]
    assert "generate_image_locally" in image_branch, (
        "the MCP image tool must call the brokered door, not the GPU directly")
    assert "sd_webui_txt2img" not in image_branch
    assert "cannot generate an image right now" in source


def test_no_image_returned_is_not_reported_as_success():
    source = (REPO / "openfist-service" / "openfist_main.py").read_text(
        encoding="utf-8", errors="replace")
    assert "the image backend returned no image" in source


def test_the_mcp_module_is_copied_into_the_image():
    dockerfile = (REPO / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY mcp_server.py" in dockerfile
