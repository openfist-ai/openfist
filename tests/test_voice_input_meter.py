"""11ct -- "voice control is no longer functioning" (2026-09-29).

The voice log had four "Voice WebSocket connected" lines and nothing after them; the same server transcribed a
synthesised sentence perfectly through the same proxy. A connected socket receiving no audio, or silence, was
indistinguishable from one nobody spoke into -- and nobody was told. These pin the four guarantees added:
  1. the server meters what arrives (first frame, then every window: seconds, peak, silent?) -- logged and sent;
  2. the client shows "hearing nothing" on screen, once, and clears it when audio arrives;
  3. the client's TTS mute cannot stick across sessions or forever (reset on start/stop, safety cap);
  4. the client resamples when the browser refuses a 16 kHz capture context (iOS), instead of sending 48 kHz
     audio labelled 16 kHz;
plus §11i: the Whisper loader runs offline in the container (no huggingface.co call at load).
"""
import array
import io
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
VOICE_DIR = REPO / "openfist-voice"
sys.path.insert(0, str(VOICE_DIR))
import input_meter as IM  # noqa: E402

VOICE_MAIN = io.open(VOICE_DIR / "voice_main.py", encoding="utf-8").read()
DOCKERFILE = io.open(VOICE_DIR / "Dockerfile", encoding="utf-8").read()
COMPOSE = io.open(REPO / "docker-compose.yml", encoding="utf-8").read()
UI = io.open(REPO / "openfist-service" / "static" / "main-ui.js", encoding="utf-8").read()


def _pcm(peak: int, n: int = 1024) -> bytes:
    a = array.array("h", [0] * n)
    for i in range(0, n, 2):
        a[i] = peak if (i // 2) % 2 == 0 else -peak
    return a.tobytes()


class _Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def test_peak_reads_int16_and_ignores_a_dangling_byte():
    assert IM.peak_of(b"") == 0.0 and IM.peak_of(b"\x01") == 0.0
    assert abs(IM.peak_of(_pcm(16384)) - 0.5) < 1e-6
    assert IM.peak_of(_pcm(0)) == 0.0
    assert abs(IM.peak_of(_pcm(32767) + b"\x7f") - 0.99997) < 1e-4


def test_the_meter_reports_the_first_frame_then_every_window_and_calls_silence_silence():
    clock = _Clock()
    m = IM.InputMeter(report_every=10.0, now=clock)
    first = m.add(_pcm(0))
    assert first and first["first"] and first["frames"] == 1 and first["silent"] is False
    assert IM.describe(first).startswith("First audio frame")
    for _ in range(50):                                   # 3.3 s of zeros, inside the window
        assert m.add(_pcm(0)) is None
    clock.t += 10.0
    rep = m.add(_pcm(0))
    assert rep and rep["silent"] is True and rep["silent_windows"] == 1 and rep["peak"] == 0.0
    assert "SILENCE" in IM.describe(rep) and "delivers nothing" in IM.describe(rep)
    clock.t += 10.0
    rep2 = m.add(_pcm(0))
    assert rep2["silent_windows"] == 2
    # speech arrives: the next window is not silent and the streak resets
    m.add(_pcm(3000))
    clock.t += 10.0
    rep3 = m.add(_pcm(0))
    assert rep3["silent"] is False and rep3["silent_windows"] == 0 and rep3["peak"] > 0.09
    assert IM.describe(rep3).startswith("Hearing audio")
    assert m.frames == 55 and "55 frame(s)" in m.summary()


def test_a_quiet_but_real_signal_is_not_silence():
    clock = _Clock()
    m = IM.InputMeter(report_every=1.0, now=clock)
    m.add(_pcm(200))                                      # 0.006 of full scale: a quiet room with a live mic
    clock.t += 1.5
    rep = m.add(_pcm(200))
    assert rep["silent"] is False


# ----------------------------------------------------------------------------- wired into the server and the page
def test_the_server_meters_every_audio_frame_and_tells_the_client():
    assert "from input_meter import InputMeter, describe" in VOICE_MAIN
    assert "meter = InputMeter()" in VOICE_MAIN
    assert 'report = meter.add(message["bytes"])' in VOICE_MAIN
    assert "await ws.send_json(report)" in VOICE_MAIN
    assert 'log.info("Voice WebSocket session ended: %s", meter.summary())' in VOICE_MAIN
    assert "COPY input_meter.py /app/input_meter.py" in DOCKERFILE


def test_the_client_says_hearing_nothing_once_and_clears_it_when_audio_arrives():
    assert "msg.type === 'input_level'" in UI
    assert "hearing nothing" in UI.lower() or "delivering silence" in UI.lower()
    assert "silenceNoteShown" in UI


def test_the_client_mute_cannot_stick_across_sessions_or_forever():
    start = UI[UI.index("async function startListening()"):UI.index("function stopListening()")]
    assert "isTtsPlaying = false;" in start and "micMutedUntil = 0;" in start
    assert "MIC_MUTE_SAFETY_MS" in UI and "ttsPlayingSince" in UI
    mute = UI[UI.index("function micIsMuted()"):UI.index("function tellServerTtsPlaying")]
    assert "MIC_MUTE_SAFETY_MS" in mute


def test_the_client_resamples_when_the_browser_refuses_16k():
    cap = UI[UI.index("async function startMicCapture()"):UI.index("function stopMicCapture()")]
    assert "audioContext.sampleRate" in cap and "16000" in cap
    assert "resample" in cap.lower()


def test_whisper_loads_offline_in_the_container():
    voice_block = COMPOSE.split("\n  openfist-voice:\n", 1)[1].split("\nvolumes:", 1)[0]
    assert re.search(r'HF_HUB_OFFLINE:\s*"1"', voice_block), "the model ships in the image (11i); the loader must not phone huggingface.co"
