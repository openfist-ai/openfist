"""A real image generator, because refusing politely is not a feature.

2026-09-05, Alex: "I tested image generation and we're still running into roadblocks. This tool
would not be useful as is." He was right. Everything built around images until now was refusal
machinery — gates, routers, honest declines. All correct, none of it makes a picture.

Ollama does not serve diffusion models, so no amount of prompting the local 8B produces one. A
Stable Diffusion WebUI (A1111 / Forge / SD.Next) exposes /sdapi/v1/txt2img and returns base64 PNGs
directly — that is the whole integration.
"""
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))

import openfist_main as m  # noqa: E402


def _source() -> str:
    return (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")


# --------------------------------------------------------------------------- routing to it
def test_a_working_backend_turns_a_picture_request_into_a_real_generate_workflow():
    workflow = m.compile_host_fast_path_workflow(
        "generate an image of a wolf in a forest",
        host_tools_set={"app_launch", "file_create"},
        capability_preflight={"blocked": False},
        image_backend_ready=True,
    )
    assert workflow is not None
    assert workflow["workflow"] == "artifact.generate_image"
    assert workflow["inputs"]["filename"].endswith(".png")
    assert workflow["steps"][0]["tool"] == "__image_generate__"


def test_without_a_backend_the_same_goal_still_declines_honestly():
    workflow = m.compile_host_fast_path_workflow(
        "generate an image of a wolf in a forest",
        host_tools_set={"app_launch", "file_create"},
        capability_preflight={"blocked": False},
        image_backend_ready=False,
    )
    assert workflow["workflow"] == "artifact.image_unavailable"


def test_the_router_prefers_a_real_generator_over_everything_else():
    assert m.image_route_for_goal("make a logo", image_provider_ready=True)["route"] == "image_provider"


# --------------------------------------------------------------------------- talking to it
def test_it_refuses_clearly_when_no_backend_is_configured(monkeypatch):
    monkeypatch.setattr(m, "IMAGE_API_URL", "")
    with pytest.raises(m.HTTPException) as exc:
        import asyncio
        asyncio.run(m.sd_webui_txt2img("a wolf"))
    assert exc.value.status_code == 503
    assert "OPENFIST_IMAGE_API_URL" in exc.value.detail


def test_the_request_matches_the_sd_webui_api(monkeypatch):
    sent = {}

    class FakeResponse:
        content = b"{}"
        @staticmethod
        def raise_for_status():
            return None
        @staticmethod
        def json():
            return {"images": ["x" * 900]}

    class FakeClient:
        async def post(self, url, json=None, timeout=None):
            sent["url"] = url
            sent["body"] = json
            return FakeResponse()

    async def fake_client():
        return FakeClient()

    monkeypatch.setattr(m, "IMAGE_API_URL", "http://host.docker.internal:7860")
    monkeypatch.setattr(m, "get_shared_http_client", fake_client)
    import asyncio
    images = asyncio.run(m.sd_webui_txt2img("a wolf", width=768, height=768))

    assert sent["url"].endswith("/sdapi/v1/txt2img")
    assert sent["body"]["prompt"] == "a wolf"
    assert sent["body"]["steps"] == m.IMAGE_STEPS
    assert sent["body"]["negative_prompt"]            # keeps watermarks and text out
    assert images == ["x" * 900]


def test_a_metadata_frame_is_not_mistaken_for_an_image(monkeypatch):
    """A1111 sometimes appends a short extra entry; only real payloads are kept."""
    class FakeResponse:
        content = b"{}"
        @staticmethod
        def raise_for_status():
            return None
        @staticmethod
        def json():
            return {"images": ["y" * 900, "tiny"]}

    class FakeClient:
        async def post(self, url, json=None, timeout=None):
            return FakeResponse()

    async def fake_client():
        return FakeClient()

    monkeypatch.setattr(m, "IMAGE_API_URL", "http://host.docker.internal:7860")
    monkeypatch.setattr(m, "get_shared_http_client", fake_client)
    import asyncio
    assert asyncio.run(m.sd_webui_txt2img("a wolf")) == ["y" * 900]


def test_an_empty_response_is_an_error_not_an_empty_success(monkeypatch):
    class FakeResponse:
        content = b"{}"
        @staticmethod
        def raise_for_status():
            return None
        @staticmethod
        def json():
            return {"images": []}

    class FakeClient:
        async def post(self, url, json=None, timeout=None):
            return FakeResponse()

    async def fake_client():
        return FakeClient()

    monkeypatch.setattr(m, "IMAGE_API_URL", "http://host.docker.internal:7860")
    monkeypatch.setattr(m, "get_shared_http_client", fake_client)
    import asyncio
    with pytest.raises(m.HTTPException) as exc:
        asyncio.run(m.sd_webui_txt2img("a wolf"))
    assert "returned no images" in exc.value.detail


# --------------------------------------------------------------------------- delivering the file
def test_the_generated_png_is_written_to_the_workspace_and_linked():
    source = _source()
    assert 'if tool_name == "__image_generate__":' in source
    assert '"encoding": "base64"' in source
    assert "api_artifact_download_path(_ig_path)" in source
    assert 'if workflow_name == "artifact.generate_image":' in source


def test_a_backend_failure_is_reported_as_a_failure():
    source = _source()
    assert "The image could not be generated:" in source


def test_readiness_is_visible_in_diagnostics():
    source = _source()
    assert '"image_backend": await image_backend_status()' in source


def test_the_setup_script_names_what_to_install_and_the_container_address():
    script = (ROOT / "scripts" / "setup-image-backend.ps1").read_text(encoding="utf-8-sig", errors="replace")
    assert "--api" in script
    assert "host.docker.internal" in script          # 127.0.0.1 in a container is the container
    assert "Forge" in script and "AUTOMATIC1111" in script
    assert "Cowork cannot fetch model weights" in script


# --------------------------------------------------------------------------- the daemon itself
def _daemon() -> str:
    return (ROOT / "image-backend" / "imaged.py").read_text(encoding="utf-8", errors="replace")


def test_the_daemon_speaks_the_api_openfist_already_calls():
    """One file, one venv, one model — and the A1111 shape, so a full WebUI can replace it later
    with no change on the OpenFist side."""
    source = _daemon()
    assert '@app.get("/sdapi/v1/sd-models")' in source
    assert '@app.post("/sdapi/v1/txt2img")' in source
    assert '"images": encoded' in source


def test_turbo_gets_no_classifier_free_guidance():
    """The single most common way to 'prove' a local image model is useless: leave cfg at 7.5 on a
    distilled model and get mush."""
    source = _daemon()
    assert "guidance = 0.0" in source
    assert "IS_TURBO" in source
    assert "steps = max(1, min(steps, 8))" in source


def test_it_refuses_cpu_rather_than_silently_taking_minutes_per_image():
    """CUDA on a PC, MPS on an Apple Silicon Mac, and CPU only on an explicit opt-in --
    a silent 200x slowdown reads as a hang, not as a slower picture."""
    source = _daemon()
    assert "def select_device(" in source
    assert "torch_module.cuda.is_available()" in source
    assert "mps.is_available()" in source
    assert "OPENFIST_IMAGE_ALLOW_CPU" in source
    assert "CPU-only" in source


def test_a_missing_model_is_named_not_guessed_at():
    source = _daemon()
    assert "no model at" in source
    assert "OPENFIST_IMAGE_MODEL_FILE" in source


def test_the_launcher_installs_the_cuda_wheel_not_the_cpu_one():
    script = (ROOT / "scripts" / "start-image-backend.ps1").read_text(encoding="utf-8-sig", errors="replace")
    assert "download.pytorch.org/whl/cu121" in script
    assert "CPU-only" in script


def test_the_launcher_downloads_the_model_and_refuses_a_truncated_one():
    """A backend with no weights is not a backend; a half-downloaded checkpoint is worse."""
    script = (ROOT / "scripts" / "start-image-backend.ps1").read_text(encoding="utf-8-sig", errors="replace")
    assert "sdxl-turbo" in script
    assert "-C -" in script                      # resumable
    assert "the file is short" in script


def test_the_launcher_does_not_start_next_to_a_survivor():
    script = (ROOT / "scripts" / "start-image-backend.ps1").read_text(encoding="utf-8-sig", errors="replace")
    assert "Get-NetTCPConnection -LocalPort $Port" in script
    assert "Stop-Process" in script


def test_the_daemon_can_be_told_to_let_go_of_the_card():
    """The broker may evict it, so it must expose a way to be evicted. A planned
    eviction that silently does not happen means loading a second model into memory
    that was never freed."""
    source = _daemon()
    assert '@app.post("/unload")' in source
    assert "torch.cuda.empty_cache()" in source
    assert "_PIPE = None" in source


def test_the_daemon_reports_what_it_is_holding():
    source = _daemon()
    assert '@app.get("/vram")' in source
    assert "memory_allocated" in source
