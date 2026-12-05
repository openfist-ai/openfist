"""Voice: the loop existed and worked; what was missing was speed and honesty.

2026-09-06. Alex asked whether he could talk to the agent and hear it answer. He could —
push-to-talk, continuous VAD over a WebSocket, spoken replies, five local Piper voices tagged
by gender. TTS -> Whisper round-tripped "Voice check, one, two, three." perfectly.

It did not FEEL fluid because Whisper ran on the CPU: 4.6 s to transcribe 2 s of speech, in a
python:3.11-slim image with no CUDA, outside the GPU overlay. And `speech_to_text` /
`text_to_speech` were advertised over MCP while always answering "not installed" — the exact
lie the MCP server's own design forbids.
"""
from __future__ import annotations

import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SERVICE = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
VOICE = (REPO / "openfist-voice" / "voice_main.py").read_text(encoding="utf-8")
OVERLAY = (REPO / "docker-compose.wsl2-gpu.yml").read_text(encoding="utf-8")
DOCKERFILE = (REPO / "openfist-voice" / "Dockerfile").read_text(encoding="utf-8")


def test_the_gpu_overlay_passes_the_card_to_the_voice_container():
    """Whisper on the CPU is the entire reason voice was not fluid."""
    assert "openfist-voice:" in OVERLAY
    assert "/dev/dxg" in OVERLAY.split("openfist-voice:", 1)[1]
    assert "WHISPER_DEVICE" in OVERLAY.split("openfist-voice:", 1)[1]


def test_the_voice_image_carries_the_cuda_libraries_ctranslate2_needs():
    assert "nvidia-cublas-cu12" in DOCKERFILE and "nvidia-cudnn-cu12" in DOCKERFILE
    assert "LD_LIBRARY_PATH" in DOCKERFILE


def test_a_cuda_fallback_to_cpu_is_loud_not_silent():
    """A silent fall-back is a 15-20x slowdown that passes every health check — the LLM's
    exact failure mode, and the reason 'fluid' was not fluid for as long as it wasn't."""
    assert "WHISPER PLACEMENT" in VOICE
    assert '"fell_back": True' in VOICE
    health = VOICE.split('@app.get("/health")', 1)[1].split("\n@app.", 1)[0]
    assert "WHISPER_PLACEMENT" in health, "the fallback must be visible on /health, not only in a log"


def test_a_cpu_request_that_fails_still_raises():
    """Falling back is for 'cuda was asked for and is unusable', not for hiding every error."""
    fn = VOICE.split("def get_whisper", 1)[1].split("\ndef ", 1)[0]
    assert 'if device == "cpu":' in fn and "raise" in fn


def test_speech_tools_are_wired_not_placeholders():
    """They were advertised over MCP and always answered 'not installed' while the service worked."""
    tool = SERVICE.split("async def mcp_call_tool", 1)[1].split("\n@app.", 1)[0]
    assert 'if name == "text_to_speech":' in tool
    assert 'if name == "speech_to_text":' in tool
    assert "declared as a capability but not installed" not in tool.split('if name == "text_to_speech"')[1].split('if name == "speech_to_text"')[0]
    assert "/api/voice/synthesize" in tool and "/api/voice/transcribe" in tool


def test_tts_over_mcp_returns_audio_not_a_description():
    tool = SERVICE.split('if name == "text_to_speech":', 1)[1].split("\n    if name ==", 1)[0]
    assert "tool_audio_result" in tool
    assert 'mime_type="audio/wav"' in tool
    assert "returned no audio" in tool, "no audio is not a success"


def test_the_voice_picker_groups_by_gender_and_can_be_heard():
    ui = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    html = (REPO / "openfist-service" / "static" / "index.html").read_text(encoding="utf-8")
    assert "optgroup" in ui and "Female voices" in ui and "Male voices" in ui
    assert 'id="voicePreviewBtn"' in html
    assert "previewSelectedVoice" in ui


def test_speech_manifest_is_honest_about_what_is_unmeasured():
    """The GPU build was written but the host agent went down before it could be measured.
    Saying so beats inventing a number — every invented VRAM figure in this repo has been wrong."""
    speech = json.loads((REPO / "capabilities" / "speech.json").read_text(encoding="utf-8"))
    assert "UNMEASURED" in speech["vram"]["why"] or "measured" in speech["vram"]["why"].lower()
    assert speech["vram"]["evictable"] is False and speech["vram"].get("why_not_evictable")


def test_voice_mode_is_a_visible_toggle_not_a_settings_page():
    """REQUIREMENTS 11e: a control he can flip to talk instead of type. The mic button existed
    but was display:none until voice was enabled in Settings — which is the settings page."""
    html = (REPO / "openfist-service" / "static" / "index.html").read_text(encoding="utf-8")
    ui = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    assert 'id="voiceModeBtn"' in html
    btn_tag = html.split('id="voiceModeBtn"', 1)[1].split(">", 1)[0]
    assert "display:none" not in btn_tag, "the toggle must be visible before voice is on"
    assert "function setVoiceMode" in ui


def test_flipping_voice_mode_on_means_listen_and_speak_back():
    ui = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    fn = ui.split("async function setVoiceMode", 1)[1].split("\n  if (voiceModeBtn)", 1)[0]
    assert "inputMode = 'continuous'" in fn
    assert "speakResponses = true" in fn
    assert "startListening" in fn and "stopListening" in fn
    assert "saveUiSettings" in fn, "the flip must persist, or a reload silently turns it off"


def test_voice_mode_reads_the_same_settings_the_settings_panel_writes():
    """Two switches for one state drift. The toggle edits uiSettings.voice, nothing private."""
    ui = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    fn = ui.split("async function setVoiceMode", 1)[1].split("\n  if (voiceModeBtn)", 1)[0]
    assert "uiSettings.voice.enabled" in fn


def test_a_phone_on_plain_http_is_told_why_voice_cannot_work():
    """2026-09-06: on the phone at http://192.168.1.10:8080 the browser withholds the
    microphone entirely (insecure origin).  The UI said "Microphone access denied" -- wrong
    diagnosis -- and said it again on every tap, fourteen times.  Voice mode must refuse to
    turn on there, name the real reason once, and never stack the same notice."""
    ui = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    assert "function voiceUnavailableReason" in ui
    assert "isSecureContext === false" in ui
    assert "over plain http" in ui
    # the generic message is gone; the caught error's own reason is what gets shown
    assert "Microphone access denied. Please allow mic access" not in ui
    assert "{ once: true }" in ui
    # the reason is shown under the button, not buried in the folded Thinking block
    assert "function showVoiceNote" in ui and "'Voice needs https'" in ui
    # a tap must not toggle twice (touchstart + synthesized mousedown)
    assert "lastTouchAt" in ui


def test_the_vad_model_ships_in_the_image_and_is_never_fetched_at_first_use():
    """2026-09-06, from the voice log: every /ws/voice connection ended with
    'Failed to load VAD: EOF when reading a line' -- torch.hub.load() was cloning GitHub at
    runtime and, with no egress, prompting on stdin. He spoke from his phone and heard
    nothing. The silero-vad package bundles the weights; the service must use it."""
    src = (REPO / "openfist-voice" / "voice_main.py").read_text(encoding="utf-8")
    code = "\n".join(line for line in src.splitlines() if not line.strip().startswith("#"))
    assert "torch.hub.load(" not in code
    assert "from silero_vad import load_silero_vad" in code
    reqs = (REPO / "openfist-voice" / "requirements.txt").read_text(encoding="utf-8")
    assert "silero-vad" in reqs


def test_a_voice_service_error_stops_the_reconnect_loop_and_is_shown_to_the_user():
    """The service sent {"type":"error"} on every connection; the page logged it to the console
    and reconnected every 2 s. An alarm nobody reads is not an alarm."""
    ui = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    handler = ui[ui.index("msg.type === 'error'"):ui.index("msg.type === 'error'") + 900]
    assert "stopListening()" in handler and "showVoiceNote" in handler
    assert "!lastServerError" in ui[ui.index("Auto-reconnect"):ui.index("Auto-reconnect") + 300]
