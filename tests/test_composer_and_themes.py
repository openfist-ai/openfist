"""§11av — the composer hands its text over once. §11aw — themes are profiles, like a terminal's.

Stated 2026-09-12:

    "When I send text, I think we should clear the text field. As it is today, I send the message
     and it stays in the field, so I need to select all and type a new message."

    "We have light and dark, which is great, but the settings are spread out. It would be awesome
     to get some single click themes that are by default, very popular, similar to customizing the
     terminal on a Mac."

Measured headless (Chromium) after the change: all 14 presets clear WCAG AA (4.5:1) on the page
text, the composer, the primary button and the transcript — the worst pair is 4.7:1.
"""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HTML = (REPO / "openfist-service" / "static" / "index.html").read_text(encoding="utf-8")
JS = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")


def _fn(name, end):
    """The body of a JS function, for asserting on what it actually does."""
    start = JS.index(name)
    return JS[start:JS.index(end, start)]


# ---------------------------------------------------------------------------
# §11av — one hand-off point
# ---------------------------------------------------------------------------

def test_every_sender_goes_through_the_one_hand_off():
    # FOUR buttons read #goal -- Run Agent, Quick Ask, Search, Image -- and not one cleared it.
    # Clearing in four places is how three of them do it and the fourth quietly does not.
    assert "function takeGoalFromComposer()" in JS
    senders = JS.count("takeGoalFromComposer()")
    assert senders >= 5, "the definition plus all four senders"
    # No sender may go back to reading the box directly and skipping the clear.
    for leftover in (
        "var goal = (document.getElementById('goal') || {}).value || '';",
        "var q = (document.getElementById('goal') || {}).value || '';",
    ):
        assert leftover not in JS, leftover


def test_the_box_is_cleared_and_put_back_to_one_line():
    body = _fn("function takeGoalFromComposer()", "function restoreComposerText")
    assert "el.value = '';" in body
    assert "lastSentGoal = text;" in body
    assert "window.__ofResetComposer" in body, "the box must shrink back and the arrow become a mic"


def test_the_reset_hook_regrows_the_box_and_reverts_the_send_arrow():
    hook = _fn("window.__ofResetComposer = function ()", "};")
    assert "autoGrow();" in hook
    assert "syncSend()" in hook


def test_words_are_not_lost_when_the_send_fails_before_the_transcript():
    # Clearing at read time means an attachment upload that throws would swallow what he typed.
    body = _fn("async function runAgent()", "addChatMessage('user'")
    assert "try {" in body and "uploadPendingFiles()" in body
    assert "restoreComposerText(goal);" in body


def test_the_last_message_is_one_keystroke_away():
    # Clearing the box is only safe if the last message can be recalled, the way a shell recalls
    # the last command.
    block = JS[JS.index("event.key !== 'ArrowUp'"):]
    block = block[:block.index("});")]
    assert "goalBox.value.length || !lastSentGoal" in block, "only recall into an EMPTY box"
    assert "restoreComposerText(lastSentGoal);" in block


# ---------------------------------------------------------------------------
# §11aw — a preset is seed colours, not a hand-written token sheet
# ---------------------------------------------------------------------------

PRESETS = JS[JS.index("const THEME_PRESETS = ["):JS.index("function themePresetById")]
SEED_KEYS = ("id", "name", "base", "bg", "panel", "text", "muted", "accent", "success", "warn", "danger")


def _preset_ids():
    return re.findall(r"\{\s*id:\s*'([a-z0-9-]+)'", PRESETS)


def test_the_popular_ones_are_there():
    ids = _preset_ids()
    for wanted in ("dracula", "nord", "solarized-dark", "solarized-light", "gruvbox-dark",
                   "monokai", "one-dark", "tokyo-night", "catppuccin", "homebrew", "github-light"):
        assert wanted in ids, wanted
    assert len(ids) == len(set(ids)), "duplicate preset id"
    assert len(ids) >= 12


def test_every_preset_is_complete():
    # A preset missing one seed would derive a token from `undefined` and paint something black.
    entries = re.findall(r"\{\s*id:.*?\}", PRESETS, re.S)
    assert len(entries) == len(_preset_ids())
    for entry in entries:
        for key in SEED_KEYS:
            assert re.search(r"\b%s:" % key, entry), (entry[:60], key)
        assert re.search(r"base:\s*'(dark|light)'", entry)


def test_both_bases_are_offered():
    bases = re.findall(r"base:\s*'(dark|light)'", PRESETS)
    assert bases.count("dark") >= 6 and bases.count("light") >= 3


# ---------------------------------------------------------------------------
# The structural guarantee: no token can be forgotten
# ---------------------------------------------------------------------------
# A theme is 7 seeds and one derivation, precisely so that a new token cannot be added to :root
# and left out of eleven hand-written theme blocks -- where the one you forget is invisible until
# someone opens the panel it belongs to.

# Tokens that carry no theme colour. Everything else in :root must be derived.
NON_COLOUR_TOKENS = {
    "--radius-sm", "--radius", "--radius-lg", "--radius-pill",
    "--shadow-sm", "--shadow", "--shadow-lg",
    "--font-sans", "--font-mono", "--speed", "--ease",
}


def test_every_colour_token_in_root_is_derived_from_the_seeds():
    root = HTML[HTML.index(":root {"):]
    root = root[:root.index("\n    }")]
    declared = set(re.findall(r"^\s*(--[a-z0-9-]+)\s*:", root, re.M))

    derive = JS[JS.index("function deriveThemeTokens(preset) {"):JS.index("// The six chat colours")]
    chat = JS[JS.index("function deriveThemeChatColors(preset)"):JS.index("function applyThemePresetTokens")]
    derived = set(re.findall(r"'(--[a-z0-9-]+)':", derive))
    # deriveThemeChatColors returns the six by their settings names; map them to their tokens.
    derived |= {"--chat-user-bg", "--chat-user-color", "--chat-reasoning-bg",
                "--chat-reasoning-color", "--chat-result-bg", "--chat-result-color"}
    assert "userGoalBg" in chat and "aiResultColor" in chat

    missing = sorted(declared - derived - NON_COLOUR_TOKENS)
    assert not missing, (
        "these :root colour tokens are not produced by deriveThemeTokens(), so every preset "
        "would fall back to the default theme's value for them: %s" % missing
    )


# ---------------------------------------------------------------------------
# The two traps this actually walked into
# ---------------------------------------------------------------------------

def test_tokens_land_on_body_as_well_as_root():
    # The stylesheet carries `body[data-theme="light"] { --bg: … }`. For anything inside body that
    # block is a NEARER ancestor than :root, so a light preset set only on :root was overruled and
    # every light theme rendered in Open Fist Light's greys.
    assert 'body[data-theme="light"] {' in HTML, "if this block goes, the reason for the next line goes with it"
    apply_tokens = _fn("function applyThemePresetTokens(presetId)", "\n}")
    assert "document.body" in apply_tokens and "document.documentElement" in apply_tokens
    apply_ui = JS[JS.index("const chatVars = {"):]
    apply_ui = apply_ui[:apply_ui.index("});")]
    assert "document.body" in apply_ui


def test_direction_is_named_explicitly_not_inferred():
    # The first derivation had one helper meaning "toward the foreground", which on a light theme
    # means toward black -- so --input-bg came out dark grey and Solarized Light rendered a
    # mud-brown composer.
    derive = JS[JS.index("function deriveThemeTokens(preset) {"):JS.index("// The six chat colours")]
    assert "var lighten = function" in derive and "var darken = function" in derive
    assert "'--input-bg': dark ? darken(preset.panel" in derive
    assert "lighten(preset.panel, 0.6)" in derive, "an input sits ABOVE the panel on a light theme"


def test_the_primary_button_is_readable_on_any_accent():
    # It was a hardcoded `color: #fff`. Fine while the accent was always indigo; white on
    # Dracula's lilac, Nord's cyan or Homebrew's green is about 1.4:1.
    assert "color: var(--button-text);" in HTML
    assert "background: var(--button-bg);" in HTML
    block = HTML[HTML.index("button.btn-primary {"):]
    block = block[:block.index("}")]
    block = re.sub(r"/\*.*?\*/", "", block, flags=re.S)   # the comment names the old #fff on purpose
    assert "#fff" not in block

    pair = _fn("function accessibleButtonPair(accent)", "\n}")
    assert "contrastRatio(fg, bg) < 4.5" in pair, "walk the background until the pair is readable"
    # A threshold guess on perceived luminance is not enough: a mid-tone accent is exactly where
    # NEITHER black nor white clears 4.5:1, which is what happened on Solarized's #268bd2.
    assert "function relativeLuminance(hex)" in JS
    assert "Math.pow((v + 0.055) / 1.055, 2.4)" in JS, "the real WCAG curve, not BT.601"


def test_the_accent_itself_is_left_alone():
    # Only the BUTTON background is nudged for contrast; borders, rings and links keep the
    # theme's real colour.
    derive = JS[JS.index("function deriveThemeTokens(preset) {"):JS.index("// The six chat colours")]
    assert "'--accent': preset.accent," in derive


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------

def test_a_preset_styles_the_transcript_too():
    # Picking "Dracula" and keeping the old green result bubbles would not be Dracula.
    apply_preset = _fn("function applyThemePreset(presetId)", "\n}")
    assert "uiSettings.chat = deriveThemeChatColors(preset);" in apply_preset


def test_the_choice_survives_a_reload():
    assert "themePreset: 'openfist-dark'," in JS
    merge = JS[JS.index("function mergeUiSettings(raw)"):]
    merge = merge[:merge.index("if (raw.chat")]
    assert "themePresetById(raw.themePreset)" in merge, "an unknown id must not be restored"


def test_the_base_mode_select_and_the_gallery_cannot_disagree():
    setting = _fn("function applyThemeSetting(theme)", "\n}")
    assert "applyThemePreset(" in setting


def test_the_gallery_swatch_shows_the_theme_rather_than_describing_it():
    gallery = _fn("function renderThemePresetGallery()", "\n}")
    assert "btn.style.background = preset.bg;" in gallery
    assert "preset.accent" in gallery and "preset.danger" in gallery
    assert "is-active" in gallery
    assert 'id="themePresetGallery"' in HTML
    assert ".theme-swatch" in HTML
