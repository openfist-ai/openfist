"""A screenshot the agent takes has to reach the user.

2026-09-04: "I said to open Amazon.com and take a screenshot. It said it was done, but I don't see
the screenshot." The shot was real - amazon.com, logged in, saved to C:\\...\\screenshots. Nothing
carried it back: the host agent serves no route for saved shots, the service runs in a container and
cannot read C:\\, and the UI writes the agent result with textContent, so even a path could not have
been shown. These tests pin the three halves of the fix.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "openfist-service"))

import openfist_main as m  # noqa: E402


# --------------------------------------------------------------- capture defaults
def test_bare_screenshot_call_asks_for_the_pixels():
    out = m.apply_screenshot_capture_defaults("screenshot", {})
    assert out["return_base64"] is True
    assert out["max_width"] == m.DEFAULT_SCREENSHOT_RETURN_MAX_WIDTH


def test_save_to_disk_is_left_alone():
    """The full-resolution file on the host is still the archive copy; we only add the inline one."""
    out = m.apply_screenshot_capture_defaults("screenshot", {})
    assert "save_to_disk" not in out          # host default (True) survives untouched


def test_explicit_caller_choices_win():
    out = m.apply_screenshot_capture_defaults("screenshot", {"return_base64": False, "save_to_disk": True})
    assert out["return_base64"] is False
    assert "max_width" not in out             # no point downscaling a shot nobody sends back
    out = m.apply_screenshot_capture_defaults("screenshot", {"max_width": 640})
    assert out["max_width"] == 640


def test_non_screenshot_tools_are_untouched():
    args = {"text": "hello"}
    assert m.apply_screenshot_capture_defaults("text_insert", args) == args
    assert m.apply_screenshot_capture_defaults("text_insert", args) is args


def test_screen_capture_and_browser_screenshot_count_too():
    assert m.apply_screenshot_capture_defaults("screen_capture", {})["return_base64"] is True
    assert m.apply_screenshot_capture_defaults("BROWSER_SCREENSHOT", {})["return_base64"] is True


# --------------------------------------------------------------- frame extraction
def _shot_result(b64="A" * 5000, nested=False):
    payload = {"ok": True, "image_base64": b64, "mime_type": "image/jpeg", "path": r"C:\share\shot.jpg"}
    return {"ok": True, "result": payload} if nested else payload


def test_frame_is_lifted_out_of_a_flat_result():
    res = _shot_result()
    frame = m.pop_screenshot_frame("screenshot", res, step=3)
    assert frame["b64"] == "A" * 5000
    assert frame["mime_type"] == "image/jpeg"
    assert frame["path"] == r"C:\share\shot.jpg"
    assert frame["step"] == 3


def test_frame_is_lifted_out_of_a_runner_wrapped_result():
    res = _shot_result(nested=True)
    frame = m.pop_screenshot_frame("screenshot", res, step=1)
    assert frame["b64"] == "A" * 5000


def test_base64_is_stripped_from_the_result_so_the_trace_stays_small():
    """The trace is persisted and replayed into prompts. A megabyte of base64 in it costs tokens."""
    res = _shot_result()
    m.pop_screenshot_frame("screenshot", res, step=0)
    assert "A" * 5000 not in str(res)
    assert "omitted from trace" in res["image_base64"]
    assert res["path"] == r"C:\share\shot.jpg"          # the useful metadata survives


def test_stripping_does_not_corrupt_a_shared_cached_copy():
    """runner_execute_tool caches screenshot payloads with a shallow dict(); the nested result dict
    is shared, so popping the frame must detach it first or the next cache hit returns no image."""
    inner = {"ok": True, "image_base64": "A" * 5000, "mime_type": "image/png"}
    cached = {"ok": True, "result": inner}
    live = dict(cached)
    m.pop_screenshot_frame("screenshot", live, step=0)
    assert cached["result"]["image_base64"] == "A" * 5000


def test_no_frame_when_there_is_no_image():
    assert m.pop_screenshot_frame("screenshot", {"ok": True, "path": "C:\\x.png"}, 0) is None
    assert m.pop_screenshot_frame("text_insert", _shot_result(), 0) is None
    assert m.pop_screenshot_frame("screenshot", None, 0) is None


def test_mime_type_defaults_to_png_when_the_host_omits_it():
    frame = m.pop_screenshot_frame("screenshot", {"ok": True, "image_base64": "A" * 500}, 0)
    assert frame["mime_type"] == "image/png"


# --------------------------------------------------------------- the wiring, in the shipped source
def _service_source() -> str:
    return (Path(__file__).resolve().parent.parent / "openfist-service" / "openfist_main.py").read_text(
        encoding="utf-8", errors="replace"
    )


def test_runner_applies_the_capture_defaults():
    assert "args = apply_screenshot_capture_defaults(safe_tool, args)" in _service_source()


def test_agent_response_and_stream_both_carry_the_frames():
    src = _service_source()
    assert '"screenshots": (' in src                                  # build_response
    assert '"screenshots": response.get("screenshots", []),' in src   # SSE final event


def test_ui_renders_the_frames_as_images():
    """result.textContent can never show an image, so the UI needs real <img> nodes."""
    js = (Path(__file__).resolve().parent.parent / "openfist-service" / "static" / "main-ui.js").read_text(
        encoding="utf-8", errors="replace"
    )
    assert "function renderAgentScreenshots(" in js
    assert "renderAgentScreenshots(data.screenshots)" in js
    assert "'data:' + (shot.mime_type || 'image/png') + ';base64,' + shot.b64" in js
    # frames must not go through addChatMessage: chat history is persisted to localStorage
    start = js.index("function renderAgentScreenshots(")
    assert "addChatMessage" not in js[start:start + 2600]


def test_screenshots_are_not_served_from_the_tool_result_cache():
    """A screenshot is a fresh observation; a cached frame shows what the screen used to look like."""
    src = _service_source()
    assert "cacheable_tools = (set(PARALLEL_SAFE_TOOLS) - SCREENSHOT_TOOLS) if not _machine else set()" in src   # 11da: nor a fleet member's answer


# --------------------------------------------------------------- persistence to the workspace
def _run(coro):
    import asyncio
    return asyncio.run(coro)


def test_frame_is_written_into_the_workspace_and_becomes_a_url(monkeypatch):
    """Inline base64 shows the shot once; a workspace file survives a reload and is downloadable."""
    posted = {}

    class FakeClient:
        async def post(self, url, json=None, timeout=None):
            posted["url"] = url
            posted["json"] = json

            class R:
                @staticmethod
                def raise_for_status():
                    return None

                @staticmethod
                def json():
                    return {"ok": True, "path": json["path"]}

            return R()

    async def fake_client():
        return FakeClient()

    monkeypatch.setattr(m, "get_shared_http_client", fake_client)
    frame = {"step": 2, "tool": "screenshot", "b64": "QUJD", "mime_type": "image/jpeg", "path": r"C:\x.jpg"}
    out = _run(m.persist_screenshot_frame("run-9", frame))

    assert posted["url"].endswith("/workspace/write")
    assert posted["json"]["encoding"] == "base64"
    assert posted["json"]["content"] == "QUJD"
    assert posted["json"]["path"].startswith("screenshots/run-9/step-002-")
    assert posted["json"]["path"].endswith(".jpg")
    assert out["file"] == posted["json"]["path"]
    assert out["url"] == "/api/files/download?path=" + posted["json"]["path"]
    assert "b64" not in out                       # the response stays small
    assert out["path"] == r"C:\x.jpg"             # the host's full-resolution copy is still named


def test_a_runner_failure_degrades_to_the_inline_copy(monkeypatch):
    async def exploding_client():
        raise RuntimeError("runner unavailable")

    monkeypatch.setattr(m, "get_shared_http_client", exploding_client)
    frame = {"step": 0, "tool": "screenshot", "b64": "QUJD", "mime_type": "image/png"}
    out = _run(m.persist_screenshot_frame("run-9", frame))
    assert out["b64"] == "QUJD"                   # showing it inline beats showing nothing
    assert "url" not in out
    assert "runner unavailable" in out["persist_error"]


def test_a_hostile_run_id_cannot_escape_the_screenshot_folder(monkeypatch):
    captured = {}

    class FakeClient:
        async def post(self, url, json=None, timeout=None):
            captured["path"] = json["path"]

            class R:
                @staticmethod
                def raise_for_status():
                    return None

                @staticmethod
                def json():
                    return {"ok": True, "path": json["path"]}

            return R()

    async def fake_client():
        return FakeClient()

    monkeypatch.setattr(m, "get_shared_http_client", fake_client)
    _run(m.persist_screenshot_frame("../../etc/passwd", {"step": 0, "b64": "QUJD", "mime_type": "image/png"}))
    assert captured["path"].startswith("screenshots/")
    assert ".." not in captured["path"] and "/etc/" not in captured["path"]


def test_the_runner_can_write_binary_workspace_files():
    """PNG/JPEG bytes cannot go through write_text; the runner needs an explicit base64 mode."""
    runner = (Path(__file__).resolve().parent.parent / "openfist-runner" / "runner_main.py").read_text(
        encoding="utf-8", errors="replace"
    )
    assert 'encoding: str = Field("utf-8"' in runner
    assert "dest.write_bytes(base64.b64decode(payload.content, validate=False))" in runner


# --------------------------------------------------------------- reaching the UI over the LAN
def _ui_source() -> str:
    return (Path(__file__).resolve().parent.parent / "openfist-service" / "static" / "main-ui.js").read_text(
        encoding="utf-8", errors="replace"
    )


def test_copy_works_on_an_insecure_lan_origin():
    """http://192.168.x.x is not a secure context, so navigator.clipboard is undefined there.

    Every copy button used it and swallowed the failure, so from a phone the buttons did nothing at
    all and said nothing about why."""
    js = _ui_source()
    assert "function copyText(" in js
    assert "document.execCommand('copy')" in js
    assert "navigator.clipboard.writeText(this.parentElement" not in js   # no raw calls left in handlers


def test_the_microphone_failure_says_why_instead_of_throwing_a_type_error():
    js = _ui_source()
    assert "!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia" in js
    assert "Microphone access needs a secure origin" in js


def test_the_page_tells_the_user_which_features_the_origin_costs_them():
    js = _ui_source()
    assert "function secureContextReport(" in js
    assert "withholds a few APIs" in js and "Nothing is broken" in js
