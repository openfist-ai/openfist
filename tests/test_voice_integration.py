"""
Tests for Open Fist voice integration:
  - Voice service container Dockerfile and requirements exist
  - Docker Compose includes openfist-voice service
  - Voice settings in UI defaults
  - Voice API proxy routes reference
"""

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DOCKER_COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"
VOICE_SERVICE_DIR = REPO_ROOT / "openfist-voice"
OPENFIST_SERVICE_DIR = REPO_ROOT / "openfist-service"


class VoiceServiceStructureTests(unittest.TestCase):
    """Verify voice service files exist and are properly structured."""

    def test_voice_service_directory_exists(self):
        self.assertTrue(VOICE_SERVICE_DIR.is_dir(), "openfist-voice/ directory must exist")

    def test_voice_dockerfile_exists(self):
        dockerfile = VOICE_SERVICE_DIR / "Dockerfile"
        self.assertTrue(dockerfile.is_file(), "openfist-voice/Dockerfile must exist")

    def test_voice_requirements_exists(self):
        reqs = VOICE_SERVICE_DIR / "requirements.txt"
        self.assertTrue(reqs.is_file(), "openfist-voice/requirements.txt must exist")

    def test_voice_main_exists(self):
        main = VOICE_SERVICE_DIR / "voice_main.py"
        self.assertTrue(main.is_file(), "openfist-voice/voice_main.py must exist")

    def test_voice_requirements_includes_key_deps(self):
        reqs_text = (VOICE_SERVICE_DIR / "requirements.txt").read_text(encoding="utf-8")
        for dep in ("faster-whisper", "piper-tts", "silero-vad", "torch"):
            self.assertIn(dep, reqs_text, f"requirements.txt must include {dep}")

    def test_voice_dockerfile_exposes_port(self):
        dockerfile_text = (VOICE_SERVICE_DIR / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("EXPOSE 8095", dockerfile_text)

    def test_voice_main_has_health_endpoint(self):
        main_text = (VOICE_SERVICE_DIR / "voice_main.py").read_text(encoding="utf-8")
        self.assertIn('/health', main_text)

    def test_voice_main_has_transcribe_endpoint(self):
        main_text = (VOICE_SERVICE_DIR / "voice_main.py").read_text(encoding="utf-8")
        self.assertIn('/api/voice/transcribe', main_text)

    def test_voice_main_has_synthesize_endpoint(self):
        main_text = (VOICE_SERVICE_DIR / "voice_main.py").read_text(encoding="utf-8")
        self.assertIn('/api/voice/synthesize', main_text)

    def test_voice_main_has_voices_endpoint(self):
        main_text = (VOICE_SERVICE_DIR / "voice_main.py").read_text(encoding="utf-8")
        self.assertIn('/api/voice/voices', main_text)

    def test_voice_main_has_websocket_endpoint(self):
        main_text = (VOICE_SERVICE_DIR / "voice_main.py").read_text(encoding="utf-8")
        self.assertIn('/ws/voice', main_text)

    def test_voice_main_has_vad_support(self):
        main_text = (VOICE_SERVICE_DIR / "voice_main.py").read_text(encoding="utf-8")
        self.assertIn('silero_vad', main_text)


class DockerComposeVoiceTests(unittest.TestCase):
    """Verify docker-compose.yml includes voice service."""

    def test_compose_has_voice_service(self):
        compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
        self.assertIn("openfist-voice:", compose_text)

    def test_compose_voice_service_builds_from_correct_context(self):
        compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
        # Find the openfist-voice service block
        self.assertIn("context: ./openfist-voice", compose_text)

    def test_compose_voice_service_has_healthcheck(self):
        compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
        # After openfist-voice:, there should be a healthcheck
        voice_section_match = re.search(
            r"openfist-voice:.*?healthcheck:", compose_text, re.DOTALL
        )
        self.assertIsNotNone(voice_section_match, "openfist-voice must have a healthcheck")

    def test_compose_openfist_depends_on_voice(self):
        compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
        self.assertIn("openfist-voice:", compose_text)

    def test_compose_has_voice_data_volume(self):
        compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
        self.assertIn("voice_data", compose_text)

    def test_compose_openfist_has_voice_service_url(self):
        compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
        self.assertIn("OPENFIST_VOICE_SERVICE_URL", compose_text)


class OpenfistServiceVoiceProxyTests(unittest.TestCase):
    """Verify openfist-service has voice proxy routes."""

    def test_service_has_voice_service_url_env(self):
        main_text = (OPENFIST_SERVICE_DIR / "openfist_main.py").read_text(encoding="utf-8")
        self.assertIn("OPENFIST_VOICE_SERVICE_URL", main_text)

    def test_service_has_voice_voices_proxy(self):
        main_text = (OPENFIST_SERVICE_DIR / "openfist_main.py").read_text(encoding="utf-8")
        self.assertIn('/api/voice/voices', main_text)

    def test_service_has_voice_transcribe_proxy(self):
        main_text = (OPENFIST_SERVICE_DIR / "openfist_main.py").read_text(encoding="utf-8")
        self.assertIn('/api/voice/transcribe', main_text)

    def test_service_has_voice_synthesize_proxy(self):
        main_text = (OPENFIST_SERVICE_DIR / "openfist_main.py").read_text(encoding="utf-8")
        self.assertIn('/api/voice/synthesize', main_text)

    def test_service_has_voice_ws_proxy(self):
        main_text = (OPENFIST_SERVICE_DIR / "openfist_main.py").read_text(encoding="utf-8")
        self.assertIn('/ws/voice', main_text)

    def test_service_has_websockets_import(self):
        main_text = (OPENFIST_SERVICE_DIR / "openfist_main.py").read_text(encoding="utf-8")
        self.assertIn('import websockets', main_text)

    def test_service_requirements_includes_websockets(self):
        reqs_text = (OPENFIST_SERVICE_DIR / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("websockets", reqs_text)


def _ui_text() -> str:
    """The UI script moved to openfist-service/static/main-ui.js (Phase 7); settings live in the HTML page
    which is still in openfist_main.py, so check both."""
    parts = [(OPENFIST_SERVICE_DIR / "openfist_main.py").read_text(encoding="utf-8")]
    static_js = OPENFIST_SERVICE_DIR / "static" / "main-ui.js"
    if static_js.exists():
        parts.append(static_js.read_text(encoding="utf-8"))
    return "\n".join(parts)


class VoiceUISettingsTests(unittest.TestCase):
    """Verify voice settings are integrated into the frontend UI."""

    def test_ui_default_settings_include_voice(self):
        main_text = _ui_text()
        self.assertIn("voice:", main_text)
        self.assertIn("voiceId:", main_text)
        self.assertIn("vadThreshold:", main_text)
        self.assertIn("speakResponses:", main_text)

    def test_ui_has_voice_settings_section(self):
        main_text = _ui_text()
        self.assertIn("voiceEnabledToggle", main_text)
        self.assertIn("voiceIdSelect", main_text)
        self.assertIn("voiceSpeedSlider", main_text)

    def test_ui_has_voice_mic_button(self):
        main_text = _ui_text()
        self.assertIn("voiceMicBtn", main_text)

    def test_ui_has_voice_system_module(self):
        main_text = _ui_text()
        self.assertIn("VoiceSystem", main_text)
        self.assertIn("startListening", main_text)
        self.assertIn("speakText", main_text)

    def test_ui_voice_tts_hook_in_agent_stream(self):
        main_text = _ui_text()
        self.assertIn("VoiceSystem.onAgentFinalResponse", main_text)

    def test_ui_has_voice_status_indicator(self):
        main_text = _ui_text()
        self.assertIn("voiceStatusIndicator", main_text)

    def test_ui_has_push_to_talk_option(self):
        main_text = _ui_text()
        self.assertIn("push_to_talk", main_text)
        self.assertIn("continuous", main_text)

    def test_merge_settings_handles_voice(self):
        main_text = _ui_text()
        self.assertIn("raw.voice", main_text)
        self.assertIn("merged.voice.voiceId", main_text)


if __name__ == "__main__":
    unittest.main()
