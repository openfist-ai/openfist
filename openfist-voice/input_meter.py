"""input_meter.py -- 11ct: what actually reached the voice pipeline, as facts.

2026-09-29: "voice control is no longer functioning". The voice log showed four "Voice WebSocket
connected" lines and nothing after them -- no VAD, no transcript, no error, no disconnect -- while
the same server transcribed a synthesised sentence perfectly through the same proxy. A connected
socket that receives no audio, or receives silence, looked exactly like one nobody spoke into, and
nobody was told. This meter sits where the bytes arrive: it counts frames and seconds, tracks the
peak amplitude per window, and produces a report the server logs and sends to the client -- so
"connected but hearing nothing" is a line in the log and a sentence on the owner's screen.

Stdlib only, so the tests run where torch is not installed.
"""
import array
import time
from typing import Any, Dict, Optional

SAMPLE_RATE = 16000
REPORT_EVERY_SECONDS = 10.0
SILENCE_PEAK = 0.0015         # int16 peak / 32768 below this for a whole window = the mic delivers nothing (a live mic's noise floor is above it)


def peak_of(pcm_bytes: bytes) -> float:
    """Peak absolute amplitude of little-endian int16 PCM, as a fraction of full scale."""
    if len(pcm_bytes) < 2:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm_bytes[: len(pcm_bytes) - (len(pcm_bytes) % 2)])
    peak = 0
    for s in samples:
        a = -s if s < 0 else s
        if a > peak:
            peak = a
    return peak / 32768.0


class InputMeter:
    def __init__(self, report_every: float = REPORT_EVERY_SECONDS, sample_rate: int = SAMPLE_RATE, now: Any = time.time) -> None:
        self.report_every = float(report_every)
        self.sample_rate = int(sample_rate)
        self.now = now
        self.frames = 0
        self.seconds = 0.0
        self.window_frames = 0
        self.window_seconds = 0.0
        self.window_peak = 0.0
        self.window_started: Optional[float] = None
        self.silent_windows = 0

    def add(self, pcm_bytes: bytes) -> Optional[Dict[str, Any]]:
        """Account one frame; return a report at the first frame and at the end of every window."""
        t = float(self.now())
        secs = (len(pcm_bytes) // 2) / float(self.sample_rate)
        first = self.frames == 0
        self.frames += 1
        self.seconds += secs
        self.window_frames += 1
        self.window_seconds += secs
        self.window_peak = max(self.window_peak, peak_of(pcm_bytes))
        if self.window_started is None:
            self.window_started = t
        if not first and t - self.window_started < self.report_every:
            return None
        report = {"type": "input_level", "frames": self.frames, "seconds": round(self.seconds, 1),
                  "window_seconds": round(self.window_seconds, 1), "peak": round(self.window_peak, 4),
                  "silent": (not first) and self.window_peak < SILENCE_PEAK, "first": first}
        if report["silent"]:
            self.silent_windows += 1
        elif not first:
            self.silent_windows = 0
        report["silent_windows"] = self.silent_windows
        if not first:
            self.window_frames, self.window_seconds, self.window_peak, self.window_started = 0, 0.0, 0.0, t
        return report

    def summary(self) -> str:
        return f"{self.frames} frame(s), {self.seconds:.1f} s of audio"


def describe(report: Dict[str, Any]) -> str:
    """The log line."""
    if report.get("first"):
        return f"First audio frame from the client (peak {report['peak']:.3f})"
    if report.get("silent"):
        return f"Audio is SILENCE: {report['window_seconds']} s at peak {report['peak']:.4f} ({report['silent_windows']} window(s) in a row) -- the mic delivers nothing"
    return f"Hearing audio: {report['window_seconds']} s, peak {report['peak']:.3f} ({report['frames']} frames, {report['seconds']} s total)"
