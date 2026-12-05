"""Decide whether a Whisper transcript is speech worth acting on.

11br, 2026-09-17. Voice mode with auto-send turned into a feedback loop: the mic kept listening
while Piper played the reply, Whisper heard the speaker output plus near-silence and emitted its
canonical hallucination -- "Thank you." -- every four seconds, each one became a new goal, each
reply fed the mic again. Nothing in the path asked whether the transcript was speech at all:
every VAD segment over 250 ms was transcribed and sent, no confidence looked at.

This module is the gate. It is pure (no torch, no whisper) so it is unit-testable, and every
refusal carries a reason so the log says why a transcript was dropped instead of silently
losing real speech. The thresholds are the ones the Whisper paper and faster-whisper use for
their own hallucination suppression (no_speech_prob 0.6, avg_logprob -1.0, compression 2.4).
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Optional, Tuple

# What Whisper says when it hears nothing. Lower-cased, punctuation stripped.
HALLUCINATION_PHRASES = {
    "thank you", "thank you very much", "thanks", "thanks for watching", "thank you for watching",
    "thanks for listening", "you", "bye", "goodbye", "the end", "so", "yeah", "okay", "ok", "hmm",
    "subtitles by the amara org community", "subtitles by amara org", "transcribed by",
    "i'm sorry", "please subscribe", "like and subscribe",
}

NO_SPEECH_PROB_MAX = 0.6       # Whisper's own threshold for "this window is silence"
AVG_LOGPROB_MIN = -1.0         # below this the decoder was guessing
COMPRESSION_RATIO_MAX = 2.4    # above this the text is repetitive garbage
MIN_DURATION_SECONDS = 0.8     # nobody says a goal in less
MIN_WORDS = 2                  # "You" is not a request


def normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9' ]+", " ", (text or "").lower()).strip()


def _collapse_repeats(normalized: str) -> str:
    # "thank you thank you thank you" is one hallucination, not three words of speech.
    words = normalized.split()
    if not words:
        return ""
    out = [words[0]]
    for w in words[1:]:
        if w != out[-1]:
            out.append(w)
    joined = " ".join(out)
    for phrase in sorted(HALLUCINATION_PHRASES, key=len, reverse=True):
        if joined == phrase:
            return phrase
        if phrase and joined == " ".join([phrase] * max(1, joined.count(phrase))):
            return phrase
    return joined


def accept_transcript(text: str, segments: Iterable[Any] = (), duration_seconds: Optional[float] = None) -> Tuple[bool, str]:
    """(accepted, reason). `segments` are faster-whisper Segment objects or anything with
    no_speech_prob / avg_logprob / compression_ratio attributes (missing attributes are ignored)."""
    normalized = normalize(text)
    if not normalized:
        return False, "empty"
    collapsed = _collapse_repeats(normalized)
    if collapsed in HALLUCINATION_PHRASES:
        return False, f"hallucination phrase: {collapsed!r}"
    if len(normalized.split()) < MIN_WORDS:
        return False, f"too short: {normalized!r}"
    if duration_seconds is not None and duration_seconds < MIN_DURATION_SECONDS:
        return False, f"too brief: {duration_seconds:.2f}s"
    worst_no_speech = 0.0
    worst_logprob = 0.0
    worst_compression = 0.0
    total = 0
    for seg in segments:
        total += 1
        worst_no_speech = max(worst_no_speech, float(getattr(seg, "no_speech_prob", 0.0) or 0.0))
        worst_logprob = min(worst_logprob, float(getattr(seg, "avg_logprob", 0.0) or 0.0))
        worst_compression = max(worst_compression, float(getattr(seg, "compression_ratio", 0.0) or 0.0))
    if total and worst_no_speech > NO_SPEECH_PROB_MAX and worst_logprob < -0.5:
        # Whisper's own rule: silence-looking AND low-confidence together mean nothing was said.
        return False, f"no speech: no_speech_prob={worst_no_speech:.2f} avg_logprob={worst_logprob:.2f}"
    if total and worst_logprob < AVG_LOGPROB_MIN:
        return False, f"low confidence: avg_logprob={worst_logprob:.2f}"
    if total and worst_compression > COMPRESSION_RATIO_MAX:
        return False, f"repetitive: compression_ratio={worst_compression:.2f}"
    return True, "ok"


def is_duplicate(text: str, previous_text: str, previous_at: float, now: float, window_seconds: float = 15.0) -> bool:
    """The same words within the window are the speaker echoing, not the user repeating."""
    if not previous_text:
        return False
    return normalize(text) == normalize(previous_text) and (now - previous_at) < window_seconds
