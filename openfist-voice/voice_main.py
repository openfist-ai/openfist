"""
Open Fist Voice Service — STT (faster-whisper) + TTS (Piper) + VAD (Silero)

Provides:
  POST /api/voice/transcribe   — audio blob → text
  POST /api/voice/synthesize   — text → WAV audio
  GET  /api/voice/voices       — list available TTS voices
  GET  /api/voice/settings     — current voice settings
  POST /api/voice/settings     — update voice settings
  WS   /ws/voice               — real-time bidirectional voice stream
  GET  /health                 — health check

All free, open-source models. No API keys required.
"""

import asyncio
import io
import json
import logging
import os
import struct
import tempfile
import time
import wave
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import soundfile as sf
import torch
import uvicorn
from fastapi import FastAPI, File, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from transcript_filter import accept_transcript, is_duplicate
from input_meter import InputMeter, describe   # 11ct: what actually arrived, as facts
import tts_process   # 11fl.1: Piper runs as its own program; nothing here imports it

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
VOICE_HOST = os.getenv("VOICE_HOST", "0.0.0.0")
VOICE_PORT = int(os.getenv("VOICE_PORT", "8095"))
VOICES_DIR = Path(os.getenv("VOICES_DIR", "/app/voices"))
WHISPER_MODEL_SIZE = os.getenv("WHISPER_MODEL_SIZE", "small")
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cpu")
WHISPER_COMPUTE_TYPE = os.getenv("WHISPER_COMPUTE_TYPE", "int8")
DEFAULT_VOICE = os.getenv("DEFAULT_VOICE", "en_US-lessac-medium")
DEFAULT_SPEED = float(os.getenv("DEFAULT_VOICE_SPEED", "1.0"))
# VAD thresholds
VAD_THRESHOLD = float(os.getenv("VAD_THRESHOLD", "0.5"))
VAD_SILENCE_DURATION_MS = int(os.getenv("VAD_SILENCE_DURATION_MS", "1200"))
VAD_MIN_SPEECH_DURATION_MS = int(os.getenv("VAD_MIN_SPEECH_DURATION_MS", "250"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("openfist-voice")

app = FastAPI(title="Open Fist Voice Service", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Global model holders (lazy-loaded)
# ---------------------------------------------------------------------------
_whisper_model = None
_vad_model = None
_vad_utils = None


# What Whisper is ACTUALLY running on, as opposed to what was asked for. Exposed on /health
# because a silent fall-back to CPU is a 15-20x slowdown that passes every health check --
# the same failure the LLM had for weeks, and the reason "fluid" voice was not fluid.
WHISPER_PLACEMENT = {"requested": WHISPER_DEVICE, "effective": None, "compute": WHISPER_COMPUTE_TYPE,
                     "fell_back": False, "detail": ""}


def get_whisper():
    """Lazy-load faster-whisper. If CUDA was asked for and is not usable, fall back LOUDLY."""
    global _whisper_model
    if _whisper_model is None:
        from faster_whisper import WhisperModel
        device, compute = WHISPER_DEVICE, WHISPER_COMPUTE_TYPE
        try:
            log.info("Loading Whisper model: %s (device=%s, compute=%s)", WHISPER_MODEL_SIZE, device, compute)
            _whisper_model = WhisperModel(WHISPER_MODEL_SIZE, device=device, compute_type=compute)
            WHISPER_PLACEMENT.update({"effective": device, "compute": compute, "fell_back": False, "detail": ""})
        except Exception as exc:  # pylint: disable=broad-except
            if device == "cpu":
                raise
            # Do not die, and do not pretend: transcription still works on the CPU, but the
            # difference is 4.6 s vs ~0.2 s for two seconds of speech, and the person is
            # waiting on it in a conversation.
            log.warning("WHISPER PLACEMENT: could not load on %s (%s); falling back to cpu/int8. "
                        "Voice will work but will not feel fluid.", device, exc)
            _whisper_model = WhisperModel(WHISPER_MODEL_SIZE, device="cpu", compute_type="int8")
            WHISPER_PLACEMENT.update({"effective": "cpu", "compute": "int8", "fell_back": True,
                                      "detail": f"{device} requested but unusable: {exc}"})
        log.info("Whisper model loaded on %s.", WHISPER_PLACEMENT["effective"])
    return _whisper_model


def require_voice(voice_name: str) -> None:
    """A voice the service does not have is a 404, as before; Piper itself would quietly use its default."""
    if not (VOICES_DIR / f"{voice_name}.onnx").exists():
        raise HTTPException(status_code=404, detail=f"Voice model not found: {voice_name}")


def speak_wav(text: str, voice_name: str, speed: float) -> bytes:
    """WAV bytes from Piper's own process (tts_process); blocking, so callers run it in a thread."""
    return tts_process.synthesize_wav(text, voice_name, speed, VOICES_DIR, DEFAULT_VOICE)


def get_vad():
    """Lazy-load Silero VAD model."""
    global _vad_model, _vad_utils
    if _vad_model is None:
        log.info("Loading Silero VAD model...")
        # From the installed silero-vad package, which ships the weights. torch.hub.load()
        # cloned GitHub at runtime instead: with no egress it prompted on stdin and every voice
        # WebSocket died with "Failed to load VAD: EOF when reading a line" (2026-09-06 -- he
        # spoke from his phone and heard nothing back). A model the service depends on is part
        # of the image, never a download at first use.
        from silero_vad import load_silero_vad  # pylint: disable=import-outside-toplevel
        _vad_model = load_silero_vad(onnx=False)
        _vad_utils = None
        log.info("Silero VAD loaded from the bundled package.")
    return _vad_model, _vad_utils


# ---------------------------------------------------------------------------
# Voice catalog
# ---------------------------------------------------------------------------
def list_available_voices() -> List[Dict]:
    """Scan voices directory for available Piper models."""
    voices = []
    if not VOICES_DIR.exists():
        return voices
    for onnx_file in sorted(VOICES_DIR.glob("*.onnx")):
        name = onnx_file.stem
        config_path = onnx_file.with_suffix(".onnx.json")
        meta = {}
        if config_path.exists():
            try:
                with open(config_path, "r") as f:
                    meta = json.load(f)
            except Exception:
                pass
        # Extract friendly info
        parts = name.split("-")
        lang = parts[0] if parts else "en_US"
        speaker = parts[1] if len(parts) > 1 else name
        quality = parts[2] if len(parts) > 2 else "medium"
        # Determine gender from known voices
        female_speakers = {"lessac", "amy", "alba", "jenny", "ljspeech"}
        gender = "female" if speaker.lower() in female_speakers else "male"
        voices.append({
            "id": name,
            "name": f"{speaker.title()} ({lang.replace('_', '-')})",
            "language": lang.replace("_", "-"),
            "gender": gender,
            "quality": quality,
            "sample_rate": meta.get("audio", {}).get("sample_rate", 22050),
        })
    return voices


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------
class SynthesizeRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=5000)
    voice: str = Field(default="")
    speed: float = Field(default=1.0, ge=0.25, le=4.0)


class VoiceSettingsRequest(BaseModel):
    voice: Optional[str] = None
    speed: Optional[float] = Field(default=None, ge=0.25, le=4.0)
    vad_threshold: Optional[float] = Field(default=None, ge=0.1, le=0.95)
    vad_silence_ms: Optional[int] = Field(default=None, ge=300, le=5000)
    auto_send: Optional[bool] = None
    voice_enabled: Optional[bool] = None


# In-memory settings (persisted client-side, this is server defaults)
_current_settings = {
    "voice": DEFAULT_VOICE,
    "speed": DEFAULT_SPEED,
    "vad_threshold": VAD_THRESHOLD,
    "vad_silence_ms": VAD_SILENCE_DURATION_MS,
    "auto_send": True,
    "voice_enabled": True,
}


# ---------------------------------------------------------------------------
# Audio helpers
# ---------------------------------------------------------------------------
def audio_bytes_to_numpy(audio_data: bytes, sample_rate: int = 16000) -> np.ndarray:
    """Convert raw audio bytes (WAV/webm/ogg) to 16kHz mono float32 numpy array."""
    try:
        buf = io.BytesIO(audio_data)
        audio_np, sr = sf.read(buf, dtype="float32")
    except Exception:
        # Try as raw PCM 16-bit LE
        audio_np = np.frombuffer(audio_data, dtype=np.int16).astype(np.float32) / 32768.0
        sr = sample_rate

    # Convert stereo to mono
    if audio_np.ndim > 1:
        audio_np = audio_np.mean(axis=1)

    # Resample to 16kHz if needed (simple decimation for speed)
    if sr != 16000 and sr > 0:
        import torchaudio
        waveform = torch.from_numpy(audio_np).unsqueeze(0)
        resampled = torchaudio.functional.resample(waveform, orig_freq=sr, new_freq=16000)
        audio_np = resampled.squeeze(0).numpy()

    return audio_np


def numpy_to_wav_bytes(audio_np: np.ndarray, sample_rate: int = 22050) -> bytes:
    """Convert float32 numpy array to WAV bytes."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        pcm = (audio_np * 32767).astype(np.int16)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


# ---------------------------------------------------------------------------
# REST endpoints
# ---------------------------------------------------------------------------
@app.get("/health")
async def health():
    return {
        "status": "ok",
        "service": "openfist-voice",
        "whisper": {
            "model": WHISPER_MODEL_SIZE,
            "loaded": _whisper_model is not None,
            **WHISPER_PLACEMENT,
        },
        "tts": dict(tts_process.STATE),
    }


@app.get("/api/voice/voices")
async def get_voices():
    """List all available TTS voices."""
    return {"voices": list_available_voices(), "default": _current_settings["voice"]}


@app.get("/api/voice/settings")
async def get_settings():
    """Get current voice settings."""
    return _current_settings.copy()


@app.post("/api/voice/settings")
async def update_settings(req: VoiceSettingsRequest):
    """Update voice settings."""
    if req.voice is not None:
        # Validate voice exists
        available = [v["id"] for v in list_available_voices()]
        if req.voice not in available:
            raise HTTPException(status_code=400, detail=f"Unknown voice: {req.voice}. Available: {available}")
        _current_settings["voice"] = req.voice
    if req.speed is not None:
        _current_settings["speed"] = req.speed
    if req.vad_threshold is not None:
        _current_settings["vad_threshold"] = req.vad_threshold
    if req.vad_silence_ms is not None:
        _current_settings["vad_silence_ms"] = req.vad_silence_ms
    if req.auto_send is not None:
        _current_settings["auto_send"] = req.auto_send
    if req.voice_enabled is not None:
        _current_settings["voice_enabled"] = req.voice_enabled
    return _current_settings.copy()


@app.post("/api/voice/transcribe")
async def transcribe(file: UploadFile = File(...), language: str = Query(default="en")):
    """
    Transcribe an audio file to text using faster-whisper.
    Accepts WAV, WebM, OGG, MP3, or raw PCM.
    """
    audio_data = await file.read()
    if len(audio_data) == 0:
        raise HTTPException(status_code=400, detail="Empty audio data")
    if len(audio_data) > 25 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Audio too large (max 25MB)")

    # Write to temp file for faster-whisper
    suffix = ".wav"
    if file.content_type:
        ct = file.content_type.lower()
        if "webm" in ct:
            suffix = ".webm"
        elif "ogg" in ct:
            suffix = ".ogg"
        elif "mp3" in ct or "mpeg" in ct:
            suffix = ".mp3"

    with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as tmp:
        tmp.write(audio_data)
        tmp.flush()

        model = get_whisper()
        segments, info = model.transcribe(
            tmp.name,
            language=language if language else None,
            beam_size=5,
            vad_filter=True,
            vad_parameters=dict(
                min_silence_duration_ms=500,
                speech_pad_ms=200,
            ),
        )
        text_parts = []
        for seg in segments:
            text_parts.append(seg.text.strip())

    full_text = " ".join(text_parts).strip()
    return {
        "text": full_text,
        "language": info.language if info else language,
        "duration": info.duration if info else 0,
    }


@app.post("/api/voice/synthesize")
async def synthesize(req: SynthesizeRequest):
    """
    Synthesize text to speech using Piper TTS.
    Returns WAV audio.
    """
    voice_name = req.voice or _current_settings["voice"]
    require_voice(voice_name)
    try:
        wav_bytes = await asyncio.to_thread(speak_wav, req.text, voice_name, req.speed)
    except tts_process.TtsUnavailable as exc:
        raise HTTPException(status_code=503, detail=f"Text to speech is unavailable: {exc}")

    return Response(
        content=wav_bytes,
        media_type="audio/wav",
        headers={
            "Content-Disposition": "inline; filename=speech.wav",
            "X-Voice": voice_name,
        },
    )


# ---------------------------------------------------------------------------
# WebSocket real-time voice pipeline
# ---------------------------------------------------------------------------
@app.websocket("/ws/voice")
async def websocket_voice(ws: WebSocket):
    """
    Real-time bidirectional voice WebSocket.

    Client sends:
      - Binary frames: raw audio chunks (16kHz, 16-bit PCM or WebM chunks)
      - JSON text frames: {"type": "config", ...} for runtime config
      - JSON text frames: {"type": "end_turn"} to force end of speech

    Server sends:
      - JSON text: {"type": "transcript", "text": "...", "final": bool}
      - JSON text: {"type": "vad", "speaking": bool}
      - Binary frames: TTS audio WAV chunks
      - JSON text: {"type": "tts_start"}, {"type": "tts_end"}
      - JSON text: {"type": "ready"}
      - JSON text: {"type": "transcript_dropped", "text": "...", "reason": "..."}  (11br)
      - JSON text: {"type": "error", "detail": "..."}
    Client -> server, 11br: {"type": "tts_playing", "playing": bool} -- mic input is ignored while
    the reply plays and for a short tail after, so the speaker never becomes the next goal.
    """
    await ws.accept()
    log.info("Voice WebSocket connected")
    meter = InputMeter()   # 11ct: "connected" is not "hearing"; the log and the client get what arrived

    # Per-connection state
    audio_buffer = bytearray()
    is_speaking = False
    silence_start = 0
    speech_start = 0
    session_settings = _current_settings.copy()
    # 11br: while the client is playing our reply, and for a tail after, the mic hears the speaker.
    # Nothing captured then is the user. The client says when (tts_playing true/false); the server
    # keeps its own timer too so a lost "false" cannot mute forever.
    muted_until = 0.0
    TTS_TAIL_SECONDS = 0.8
    MUTE_SAFETY_SECONDS = 120.0
    last_transcript_text = ""
    last_transcript_at = 0.0

    # Pre-load VAD
    try:
        vad_model, vad_utils = get_vad()
    except Exception as e:
        log.error("Failed to load VAD: %s", e)
        await ws.send_json({"type": "error", "detail": f"VAD load failed: {e}"})
        await ws.close()
        return

    await ws.send_json({"type": "ready"})

    # VAD processing state
    vad_sample_rate = 16000
    vad_chunk_samples = 512  # 32ms at 16kHz (Silero expects 512 samples)

    async def process_vad_and_transcribe(audio_chunk: bytes):
        """Process audio through VAD, accumulate speech, transcribe on silence."""
        nonlocal audio_buffer, is_speaking, silence_start, speech_start

        try:
            # Convert to float32 numpy
            if len(audio_chunk) < 2:
                return
            pcm = np.frombuffer(audio_chunk, dtype=np.int16).astype(np.float32) / 32768.0

            if time.time() < muted_until:
                # Speaker output, not the user (11br). Drop it and any speech in progress.
                if is_speaking:
                    is_speaking = False
                    audio_buffer = bytearray()
                    await ws.send_json({"type": "vad", "speaking": False})
                return

            # Process in VAD-sized chunks
            for i in range(0, len(pcm) - vad_chunk_samples + 1, vad_chunk_samples):
                chunk = pcm[i:i + vad_chunk_samples]
                if len(chunk) < vad_chunk_samples:
                    break

                chunk_tensor = torch.from_numpy(chunk)
                speech_prob = vad_model(chunk_tensor, vad_sample_rate).item()
                now = time.time() * 1000  # ms

                if speech_prob >= session_settings["vad_threshold"]:
                    if not is_speaking:
                        is_speaking = True
                        speech_start = now
                        audio_buffer = bytearray()
                        await ws.send_json({"type": "vad", "speaking": True})
                    silence_start = 0
                    # Accumulate audio
                    audio_buffer.extend(chunk.tobytes())
                else:
                    if is_speaking:
                        audio_buffer.extend(chunk.tobytes())
                        if silence_start == 0:
                            silence_start = now
                        elif (now - silence_start) >= session_settings["vad_silence_ms"]:
                            # Speech ended — check minimum duration
                            speech_duration = now - speech_start
                            if speech_duration >= VAD_MIN_SPEECH_DURATION_MS and len(audio_buffer) > 0:
                                is_speaking = False
                                await ws.send_json({"type": "vad", "speaking": False})
                                # Transcribe accumulated audio
                                await transcribe_buffer(bytes(audio_buffer))
                                audio_buffer = bytearray()
                            else:
                                # Too short, discard
                                is_speaking = False
                                audio_buffer = bytearray()
                                await ws.send_json({"type": "vad", "speaking": False})
                            silence_start = 0
        except Exception as e:
            log.error("VAD processing error: %s", e)

    async def transcribe_buffer(raw_audio: bytes):
        """Transcribe accumulated speech audio and send result."""
        nonlocal last_transcript_text, last_transcript_at
        try:
            # Convert raw float32 back to int16 for whisper
            float_audio = np.frombuffer(raw_audio, dtype=np.float32)
            if len(float_audio) < 1600:  # < 100ms
                return

            # Write temp WAV
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=True) as tmp:
                with wave.open(tmp.name, "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(16000)
                    pcm16 = (float_audio * 32767).astype(np.int16)
                    wf.writeframes(pcm16.tobytes())

                model = get_whisper()
                segments, info = model.transcribe(
                    tmp.name,
                    language="en",
                    beam_size=5,
                    vad_filter=False,
                )
                segments = list(segments)
                text = " ".join(seg.text.strip() for seg in segments).strip()

            duration = len(float_audio) / 16000
            # 11br: is this speech worth acting on? Whisper's own confidence, its known
            # hallucinations, a duration floor, and "the same words 4 s ago" all say no.
            accepted, reason = accept_transcript(text, segments, duration)
            now = time.time()
            if accepted and is_duplicate(text, last_transcript_text, last_transcript_at, now):
                accepted, reason = False, "duplicate of the previous transcript"
            if accepted:
                last_transcript_text, last_transcript_at = text, now
                await ws.send_json({
                    "type": "transcript",
                    "text": text,
                    "final": True,
                    "duration": duration,
                })
            else:
                log.info("Transcript dropped (%s): %r [%.2fs]", reason, text[:80], duration)
                await ws.send_json({
                    "type": "transcript_dropped",
                    "text": text,
                    "reason": reason,
                    "duration": duration,
                })
        except Exception as e:
            log.error("Transcription error: %s", e)
            await ws.send_json({"type": "error", "detail": f"Transcription failed: {e}"})

    async def synthesize_and_send(text: str):
        """Synthesize text and send audio back over WebSocket."""
        try:
            voice_name = session_settings.get("voice", DEFAULT_VOICE)
            speed = session_settings.get("speed", DEFAULT_SPEED)
            require_voice(voice_name)
            wav_bytes = await asyncio.to_thread(speak_wav, text, voice_name, speed)

            await ws.send_json({"type": "tts_start", "text_length": len(text)})

            # Send in chunks for streaming playback
            chunk_size = 16384
            for i in range(0, len(wav_bytes), chunk_size):
                await ws.send_bytes(wav_bytes[i:i + chunk_size])
                await asyncio.sleep(0)  # yield

            await ws.send_json({"type": "tts_end"})
        except Exception as e:
            log.error("TTS error: %s", e)
            await ws.send_json({"type": "error", "detail": f"TTS failed: {e}"})

    try:
        while True:
            message = await ws.receive()

            if message["type"] == "websocket.disconnect":
                break

            if "text" in message:
                try:
                    data = json.loads(message["text"])
                    msg_type = data.get("type", "")

                    if msg_type == "config":
                        # Update session settings
                        for key in ("voice", "speed", "vad_threshold", "vad_silence_ms"):
                            if key in data:
                                session_settings[key] = data[key]
                        await ws.send_json({"type": "config_ack", "settings": session_settings})

                    elif msg_type == "tts_playing":
                        # 11br: the client is (or has stopped) playing our reply through the speaker.
                        if bool(data.get("playing")):
                            muted_until = time.time() + MUTE_SAFETY_SECONDS
                            if is_speaking:
                                is_speaking = False
                                audio_buffer = bytearray()
                                await ws.send_json({"type": "vad", "speaking": False})
                        else:
                            muted_until = time.time() + TTS_TAIL_SECONDS

                    elif msg_type == "end_turn":
                        # Force end of speech turn
                        if is_speaking and len(audio_buffer) > 0:
                            is_speaking = False
                            await ws.send_json({"type": "vad", "speaking": False})
                            await transcribe_buffer(bytes(audio_buffer))
                            audio_buffer = bytearray()

                    elif msg_type == "synthesize":
                        # Client requests TTS
                        text = data.get("text", "").strip()
                        if text:
                            await synthesize_and_send(text)

                except json.JSONDecodeError:
                    pass

            elif "bytes" in message:
                # Raw audio data
                report = meter.add(message["bytes"])
                if report:
                    (log.warning if report.get("silent") else log.info)(describe(report))
                    await ws.send_json(report)
                await process_vad_and_transcribe(message["bytes"])

    except WebSocketDisconnect:
        log.info("Voice WebSocket disconnected")
    except Exception as e:
        log.error("Voice WebSocket error: %s", e)
    finally:
        log.info("Voice WebSocket session ended: %s", meter.summary())


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------
def _warm_tts() -> None:
    """Start Piper beside the service so the first reply does not wait for it."""
    try:
        tts_process.ensure_running(VOICES_DIR, DEFAULT_VOICE)
    except tts_process.TtsUnavailable as exc:
        log.error("TTS is unavailable at start: %s (the next reply tries again)", exc)


if __name__ == "__main__":
    log.info("Starting Open Fist Voice Service on %s:%d", VOICE_HOST, VOICE_PORT)
    import threading
    threading.Thread(target=_warm_tts, name="tts-warm", daemon=True).start()
    uvicorn.run(app, host=VOICE_HOST, port=VOICE_PORT, log_level="info")
