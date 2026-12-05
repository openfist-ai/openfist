"""11br -- the speaker is not the user.

2026-09-17, 22:10 PT. Voice mode, auto-send on. The agent said "You're very welcome! What can I
help you with next?" through the speaker; the mic was still open; Whisper transcribed the bleed
and the near-silence after it as "Thank you." -- its best-known hallucination -- which became the
next goal, which produced the next reply, which fed the mic again. Nine turns of "Thank you." in
seventy seconds, plus one fourteen-second stretch of TTS bleed rendered as "You're the first
chance to get to you... you're lying to me." Nothing in the path asked whether a transcript was
speech: every VAD segment over 250 ms was transcribed and sent, no confidence consulted.

Three guarantees, each pinned here:
  1. The mic is muted while the reply plays and for a tail after -- on the client (chunks are
     not sent) and on the server (told tts_playing true/false; keeps its own timer).
  2. A transcript must be speech worth acting on: Whisper's own no_speech_prob / avg_logprob /
     compression_ratio, its known hallucination phrases, a duration floor, a word floor, and
     "the same words within 15 s" all say no. Every refusal carries a reason and is shown.
  3. One user bubble per voice message.
"""
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
VOICE_DIR = REPO / "openfist-voice"
sys.path.insert(0, str(VOICE_DIR))

from transcript_filter import (  # noqa: E402
    HALLUCINATION_PHRASES, MIN_DURATION_SECONDS, MIN_WORDS, accept_transcript, is_duplicate, normalize,
)

VOICE_MAIN = io.open(VOICE_DIR / "voice_main.py", encoding="utf-8").read()
DOCKERFILE = io.open(VOICE_DIR / "Dockerfile", encoding="utf-8").read()
UI = io.open(REPO / "openfist-service" / "static" / "main-ui.js", encoding="utf-8").read()


class Seg:
    def __init__(self, no_speech_prob=0.05, avg_logprob=-0.2, compression_ratio=1.3):
        self.no_speech_prob = no_speech_prob
        self.avg_logprob = avg_logprob
        self.compression_ratio = compression_ratio


# --------------------------------------------------------------------------- the filter

def test_the_exact_transcripts_from_the_incident_are_dropped():
    for text in ("Thank you.", "Thank you. Thank you.", "Thank you very much.", "You", "Thanks for watching!"):
        accepted, reason = accept_transcript(text, [Seg()], 1.4)
        assert not accepted, text
        assert reason, text


def test_real_requests_pass():
    for text in ("Show me a binary search tree in python", "What's the difference between a red tree and a black tree?",
                 "But no, I meant in computer science terms.", "open the calculator"):
        accepted, reason = accept_transcript(text, [Seg()], 2.5)
        assert accepted, (text, reason)


def test_whispers_own_silence_rule_is_applied():
    # no_speech_prob > 0.6 AND avg_logprob < -0.5 together mean nothing was said (Whisper paper).
    accepted, reason = accept_transcript("hello there friend", [Seg(no_speech_prob=0.9, avg_logprob=-0.9)], 2.0)
    assert not accepted and "no speech" in reason
    # Silence-looking but confident text is kept: a quiet speaker is still a speaker.
    accepted, _ = accept_transcript("hello there friend", [Seg(no_speech_prob=0.9, avg_logprob=-0.1)], 2.0)
    assert accepted


def test_low_confidence_and_repetitive_decodes_are_dropped():
    assert not accept_transcript("what is the weather like", [Seg(avg_logprob=-1.4)], 2.0)[0]
    assert not accept_transcript("what is the weather like", [Seg(compression_ratio=3.1)], 2.0)[0]


def test_duration_and_word_floors():
    assert MIN_DURATION_SECONDS >= 0.8 and MIN_WORDS >= 2
    assert not accept_transcript("open calculator", [Seg()], 0.4)[0], "sub-second audio is a blip"
    assert not accept_transcript("Calculator", [Seg()], 2.0)[0], "one word is not a request"


def test_repeated_hallucination_collapses_to_one():
    assert not accept_transcript("thank you thank you thank you", [Seg()], 3.0)[0]


def test_every_refusal_says_why():
    for text, segs, dur in (("Thank you.", [Seg()], 1.4), ("You", [Seg()], 1.0), ("x y z", [Seg()], 0.2),
                            ("hello there", [Seg(avg_logprob=-2)], 2.0), ("", [], 1.0)):
        accepted, reason = accept_transcript(text, segs, dur)
        assert not accepted and isinstance(reason, str) and reason.strip(), (text, reason)


def test_missing_segment_attributes_do_not_break_the_gate():
    class Bare:
        pass
    assert accept_transcript("open the browser please", [Bare()], 2.0)[0]


def test_duplicate_within_the_window_is_the_speaker_echoing():
    assert is_duplicate("Thank you.", "thank you", previous_at=100.0, now=104.0)
    assert not is_duplicate("Thank you.", "thank you", previous_at=100.0, now=130.0)
    assert not is_duplicate("open the browser", "thank you", previous_at=100.0, now=101.0)
    assert not is_duplicate("open the browser", "", previous_at=0.0, now=1.0)


def test_normalize_strips_punctuation_and_case():
    assert normalize("  Thank You!!  ") == "thank you"
    assert "thank you" in HALLUCINATION_PHRASES


# --------------------------------------------------------------------------- the server

def test_the_server_mutes_the_mic_while_the_reply_plays():
    assert 'msg_type == "tts_playing"' in VOICE_MAIN
    assert "muted_until" in VOICE_MAIN
    # The check is the first thing VAD does with a chunk, before any speech is accumulated.
    vad = VOICE_MAIN.index("async def process_vad_and_transcribe")
    body = VOICE_MAIN[vad:VOICE_MAIN.index("async def transcribe_buffer")]
    assert body.index("time.time() < muted_until") < body.index("for i in range(0, len(pcm)")


def test_the_server_keeps_its_own_mute_timer_so_a_lost_message_cannot_mute_forever():
    assert "MUTE_SAFETY_SECONDS" in VOICE_MAIN and "TTS_TAIL_SECONDS" in VOICE_MAIN


def test_the_server_gates_every_transcript_and_reports_drops():
    assert "from transcript_filter import accept_transcript, is_duplicate" in VOICE_MAIN
    tb = VOICE_MAIN.index("async def transcribe_buffer")
    body = VOICE_MAIN[tb:VOICE_MAIN.index("async def synthesize_and_send")]
    assert "accept_transcript(text, segments, duration)" in body
    assert "segments = list(segments)" in body, "the generator must be materialised or the confidence is gone"
    assert '"type": "transcript_dropped"' in body
    assert 'log.info("Transcript dropped (%s)' in body
    assert "is_duplicate(text, last_transcript_text, last_transcript_at, now)" in body


def test_the_filter_ships_in_the_image():
    assert "COPY transcript_filter.py /app/transcript_filter.py" in DOCKERFILE


# --------------------------------------------------------------------------- the client

def test_the_client_drops_mic_chunks_while_tts_plays():
    assert "function micIsMuted()" in UI
    proc = UI.index("// Send to WebSocket for server-side VAD")
    assert "if (micIsMuted()) return;" in UI[proc - 400:proc]


def test_the_client_tells_the_server_on_both_start_and_end_of_playback():
    play = UI.index("async function playWavAudio")
    body = UI[play:UI.index("function playNextTts")]
    assert body.count("tellServerTtsPlaying(true)") == 1
    assert body.count("tellServerTtsPlaying(false)") >= 2, "onended AND the error path"
    assert "MIC_MUTE_TAIL_MS" in UI


def test_one_user_bubble_per_voice_message():
    auto = UI.index("if (uiSettings.voice.autoSend) {")
    body = UI[auto:auto + 700]
    assert "addChatMessage('user'" not in body, "runAgent() adds the bubble; adding it here doubled every voice message"
    assert "runBtn.click()" in body


def test_dropped_transcripts_are_shown_not_swallowed():
    assert "msg.type === 'transcript_dropped'" in UI
    idx = UI.index("msg.type === 'transcript_dropped'")
    assert "appendSystemMessage('(voice ignored:" in UI[idx:idx + 800]
