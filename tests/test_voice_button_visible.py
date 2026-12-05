"""11cz -- Alex, 2026-09-30: "the voice on button is like barely visible. It would be cool to make it more visible."
The pill is a real button when off (accent border, the text colour, a tint) and, when on, carries a live level meter
fed by every capture buffer -- so "on" and "hearing you" both show. Static checks: the rules and the wiring exist.
"""
import io
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
INDEX = io.open(REPO / "openfist-service" / "static" / "index.html", encoding="utf-8").read()
UI = io.open(REPO / "openfist-service" / "static" / "main-ui.js", encoding="utf-8").read()


def _rule(selector: str) -> str:
    i = INDEX.index(selector + " {")
    return INDEX[i:INDEX.index("}", i)]


def test_the_off_state_is_a_visible_button():
    off = _rule(".voice-mic-btn.voice-mode-btn")
    assert "color: var(--text)" in off and "border-color: var(--accent" in off and "background: color-mix(" in off
    # two classes beat the 44px circle rule's one, wherever it sits (the 2026-09-06 specificity lesson)
    assert "width: auto; min-width: 0; height: 44px;" in off


def test_the_on_state_carries_a_level_meter_fed_by_the_capture_buffer():
    assert '<span class="voice-level" aria-hidden="true"><i></i><i></i><i></i></span>' in INDEX
    assert 'data-level="0"' in INDEX[INDEX.index('id="voiceModeBtn"'):INDEX.index('id="voiceModeBtn"') + 300]
    assert '.voice-mic-btn.voice-mode-btn[aria-pressed="true"] .voice-level { display:inline-flex; }' in INDEX
    assert "var(--lvl, 0)" in _rule(".voice-level i")
    assert "window.renderVoiceLevel = function(peak)" in UI
    cb = UI[UI.index("processor.onaudioprocess = function(e)"):UI.index("processor.onaudioprocess = function(e)") + 700]
    assert "window.renderVoiceLevel(peak)" in cb and "getChannelData(0)" in cb
    assert "requestAnimationFrame" in UI[UI.index("window.renderVoiceLevel = function(peak)"):UI.index("window.renderVoiceLevel = function(peak)") + 1200]
    # off again: the meter rests
    assert "voiceModeBtn.dataset.level = '0'; voiceModeBtn.style.setProperty('--lvl', '0')" in UI


def test_the_idle_pulse_says_on_even_when_quiet():
    assert re.search(r'\[data-level="0"\] \.voice-level i \{ animation: voiceIdleBar', INDEX)
