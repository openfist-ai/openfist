"""REQUIREMENTS 11fl.1: Piper (GPL-3.0 since 1.3) runs as its own program; OpenFist's voice code never imports it.

The structural guarantee is the import scan: any file in openfist-voice that imports `piper` fails here, so a later
change cannot quietly link it again. The behaviour is checked against a stand-in server started the same way Piper is.
"""
import json
import re
import socket
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
VOICE = REPO / "openfist-voice"
sys.path.insert(0, str(VOICE))

import tts_process  # noqa: E402  (stdlib only)

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("openfist-voice/*.py",)

STAND_IN = r'''
import sys, http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        data = b"RIFF" + body
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def log_message(self, *args):
        pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
'''


def test_no_voice_file_imports_piper():
    importing = re.compile(r"^\s*(from\s+piper[\s.]|import\s+piper\b)", re.M)
    offenders = [p.name for p in VOICE.glob("*.py") if importing.search(p.read_text(encoding="utf-8"))]
    assert offenders == []


def test_the_image_installs_piper_with_its_server_and_ships_the_process_module():
    reqs = (VOICE / "requirements.txt").read_text(encoding="utf-8")
    assert "piper-tts[http]" in reqs
    assert "COPY tts_process.py /app/tts_process.py" in (VOICE / "Dockerfile").read_text(encoding="utf-8")


def test_piper_listens_on_the_loopback_only_and_finds_voices_by_name(tmp_path):
    (tmp_path / "en_US-test-medium.onnx").write_bytes(b"")
    cmd = tts_process.piper_command(tmp_path, "en_US-test-medium")
    assert cmd[1:3] == ["-m", "piper.http_server"]
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1"
    assert cmd[cmd.index("--model") + 1] == str(tmp_path / "en_US-test-medium.onnx")
    assert cmd[cmd.index("--data-dir") + 1] == str(tmp_path)


def test_a_missing_default_voice_starts_piper_on_a_voice_that_exists(tmp_path):
    (tmp_path / "en_GB-other-medium.onnx").write_bytes(b"")
    assert tts_process.startup_voice(tmp_path, "en_US-gone-medium") == tmp_path / "en_GB-other-medium.onnx"


def test_speed_becomes_piper_length_scale():
    assert tts_process.length_scale_for(2.0) == 0.5
    assert tts_process.length_scale_for(1.0) == 1.0
    assert tts_process.length_scale_for(0.1) == 4.0   # clamped at 0.25x


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_speech_comes_from_the_separate_process_and_a_dead_one_is_restarted(monkeypatch, tmp_path):
    monkeypatch.setattr(tts_process, "PIPER_PORT", _free_port())
    monkeypatch.setattr(tts_process, "START_TIMEOUT_SECONDS", 20.0)
    monkeypatch.setattr(tts_process, "piper_command",
                        lambda voices_dir, default_voice: [sys.executable, "-c", STAND_IN, str(tts_process.PIPER_PORT)])
    monkeypatch.setitem(tts_process.STATE, "starts", 0)
    try:
        wav = tts_process.synthesize_wav("hello", "en_US-test-medium", 2.0, tmp_path, "en_US-test-medium")
        assert wav.startswith(b"RIFF")
        sent = json.loads(wav[4:])
        assert sent == {"text": "hello", "voice": "en_US-test-medium", "length_scale": 0.5}
        assert tts_process.STATE["running"] and tts_process.STATE["starts"] == 1

        tts_process._proc.kill()          # Piper died
        tts_process._proc.wait(timeout=10)
        wav = tts_process.synthesize_wav("again", "en_US-test-medium", 1.0, tmp_path, "en_US-test-medium")
        assert json.loads(wav[4:])["text"] == "again"
        assert tts_process.STATE["starts"] == 2
    finally:
        tts_process.stop()


def test_a_piper_that_cannot_start_is_reported_not_hidden(monkeypatch, tmp_path):
    monkeypatch.setattr(tts_process, "PIPER_PORT", _free_port())
    monkeypatch.setattr(tts_process, "piper_command",
                        lambda voices_dir, default_voice: [sys.executable, "-c", "import sys; sys.exit(3)"])
    try:
        with pytest.raises(tts_process.TtsUnavailable, match="exited with code 3"):
            tts_process.ensure_running(tmp_path, "en_US-test-medium")
        assert tts_process.STATE["running"] is False and "code 3" in tts_process.STATE["last_error"]
    finally:
        tts_process.stop()


def test_health_reports_the_speech_process():
    main = (VOICE / "voice_main.py").read_text(encoding="utf-8")
    assert '"tts": dict(tts_process.STATE)' in main
    assert "threading.Thread(target=_warm_tts" in main
