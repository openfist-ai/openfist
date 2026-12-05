"""Piper runs as its own program (REQUIREMENTS 11fl.1).

Piper's text to speech is GPL-3.0 since 1.3 (the image installs piper-tts 1.8). OpenFist's own code is under the
PolyForm Noncommercial License, so it must not link Piper. The voice service starts Piper's own HTTP server
(`python -m piper.http_server`, from the piper-tts[http] extra) as a separate process bound to 127.0.0.1 inside the
container, and asks it for speech over HTTP. Nothing in openfist-voice imports `piper`; a test pins that.

Piper's server also has a route that downloads voices from the internet. Nothing here calls it, and the server
listens on the container's loopback only, so no new path leaves the machine.

Stdlib only, so the tests can run it against a stand-in server.
"""
from __future__ import annotations

import atexit
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import List, Optional

log = logging.getLogger("openfist-voice.tts")

PIPER_HOST = "127.0.0.1"
PIPER_PORT = int(os.getenv("OPENFIST_PIPER_PORT", "5055"))
START_TIMEOUT_SECONDS = float(os.getenv("OPENFIST_PIPER_START_TIMEOUT", "60"))
REQUEST_TIMEOUT_SECONDS = float(os.getenv("OPENFIST_PIPER_REQUEST_TIMEOUT", "120"))

_lock = threading.Lock()
_proc: Optional[subprocess.Popen] = None
# What /health reports: a voice that cannot speak must say so, not pass every check.
STATE = {"separate_process": True, "running": False, "pid": None, "starts": 0, "last_error": ""}


class TtsUnavailable(RuntimeError):
    """Piper's process could not be started, reached, or gave no audio."""


def startup_voice(voices_dir: Path, default_voice: str) -> Path:
    """The voice Piper loads first: the default, or the first voice on disk if the default is missing."""
    wanted = Path(voices_dir) / f"{default_voice}.onnx"
    if wanted.exists():
        return wanted
    found = sorted(Path(voices_dir).glob("*.onnx"))
    return found[0] if found else wanted


def piper_command(voices_dir: Path, default_voice: str) -> List[str]:
    """Piper's own program, on the container's loopback, voices looked up by name in the voices folder."""
    return [sys.executable, "-m", "piper.http_server",
            "--host", PIPER_HOST, "--port", str(PIPER_PORT),
            "--model", str(startup_voice(voices_dir, default_voice)),
            "--data-dir", str(voices_dir)]


def length_scale_for(speed: float) -> float:
    """The service's speed (2.0 = twice as fast) as Piper's length scale; slower than 0.25x is clamped."""
    return 1.0 / max(0.25, float(speed))


def _listening() -> bool:
    try:
        with socket.create_connection((PIPER_HOST, PIPER_PORT), timeout=0.5):
            return True
    except OSError:
        return False


def ensure_running(voices_dir: Path, default_voice: str) -> None:
    """Start Piper if it is not running, and wait until it listens."""
    global _proc
    with _lock:
        if _proc is not None and _proc.poll() is None and _listening():
            STATE["running"] = True
            return
        if _proc is None or _proc.poll() is not None:
            cmd = piper_command(voices_dir, default_voice)
            log.info("Starting Piper as its own process: %s", " ".join(cmd))
            _proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL)   # its output goes to the container log
            STATE.update(starts=STATE["starts"] + 1, pid=_proc.pid)
        deadline = time.monotonic() + START_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if _proc.poll() is not None:
                STATE.update(running=False, last_error=f"Piper exited with code {_proc.returncode}")
                log.error("TTS: %s", STATE["last_error"])
                raise TtsUnavailable(STATE["last_error"])
            if _listening():
                STATE.update(running=True, last_error="")
                log.info("Piper is listening on %s:%s (pid %s)", PIPER_HOST, PIPER_PORT, _proc.pid)
                return
            time.sleep(0.2)
        STATE.update(running=False, last_error=f"Piper did not listen within {START_TIMEOUT_SECONDS:.0f} s")
        log.error("TTS: %s", STATE["last_error"])
        raise TtsUnavailable(STATE["last_error"])


def stop() -> None:
    """End Piper's process (service shutdown, or a restart after it stopped answering)."""
    global _proc
    with _lock:
        proc, _proc = _proc, None
        STATE.update(running=False, pid=None)
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


atexit.register(stop)


def _post(payload: dict) -> bytes:
    req = urllib.request.Request(f"http://{PIPER_HOST}:{PIPER_PORT}/synthesize",
                                 data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
        return resp.read()


def synthesize_wav(text: str, voice_name: str, speed: float, voices_dir: Path, default_voice: str) -> bytes:
    """Speech for `text` as WAV bytes. A Piper that stopped answering is restarted once."""
    payload = {"text": text, "voice": voice_name, "length_scale": length_scale_for(speed)}
    for attempt in (1, 2):
        ensure_running(voices_dir, default_voice)
        try:
            wav = _post(payload)
        except urllib.error.HTTPError as exc:   # Piper answered with an error: restarting would not help
            detail = exc.read()[:300].decode("utf-8", "replace")
            raise TtsUnavailable(f"Piper refused the request ({exc.code}): {detail}") from exc
        except (urllib.error.URLError, ConnectionError, socket.timeout) as exc:
            STATE.update(running=False, last_error=f"Piper request failed: {exc}")
            log.warning("TTS: Piper request failed (attempt %d): %s", attempt, exc)
            if attempt == 2:
                raise TtsUnavailable(STATE["last_error"]) from exc
            stop()
            continue
        if not wav.startswith(b"RIFF"):
            raise TtsUnavailable("Piper answered without WAV audio")
        return wav
    raise TtsUnavailable("unreachable")
