"""11fj.18 -- wishlist D3: reading a screen that has no accessibility tree.

The host's `screen_text` reads the screen with the PC's own OCR (Windows.Media.Ocr, or Tesseract) and answers each line
with its box and centre in screen pixels. Checked here without an OCR engine: the tiling of a big screen, the two
parsers, the merge (a line cut by a tile edge comes from the tile that holds it whole; the overlap's duplicates drop),
find, the shift to screen coordinates, the tool itself, the marks fallback, and the service's half (the owner's words,
the planner's view, a look at the screen carrying the OCR text).
"""
import asyncio
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(REPO / "openfist-service"))
import screen_reader as SR  # noqa: E402
import screen_reading as SV  # noqa: E402
from job_tools import ToolError  # noqa: E402


def run(coro):
    return asyncio.run(coro)


# ----------------------------------------------------------------------------------------------- the host's half
def test_a_screen_bigger_than_the_engine_is_read_in_overlapping_tiles():
    assert SR.tiles(1920, 1080) == [(0, 0, 1920, 1080)]
    t = SR.tiles(3840, 2160)
    assert all(r - l <= SR.MAX_SIDE and b - tp <= SR.MAX_SIDE for l, tp, r, b in t)
    assert t[0][0] == 0 and t[-1][2] == 3840 and len(t) == 2
    assert t[0][2] - t[1][0] >= SR.OVERLAP, "the tiles overlap enough to hold a line whole"
    big = SR.tiles(7680, 4320)
    assert {b for *_x, b in big} == {2600, 4320} and max(r for _l, _t, r, _b in big) == 7680


def test_windows_json_parses_whole_and_flattened_boxes():
    text = json.dumps([{"path": "a.png", "lines": [
        {"text": "File Edit View", "words": [[10, 5, 40, 20], [48, 5, 80, 20], [88, 5, 120, 20]]},
        {"text": "Continue", "words": [300, 400, 380, 420]},                 # one word, flattened by PowerShell
        {"text": "Two words", "words": [10, 50, 40, 60, 50, 50, 90, 60]},     # two words, flattened
        {"text": "  ", "words": [[1, 1, 2, 2]]}]}])
    got = SR.parse_windows(text)["a.png"]
    assert [g["text"] for g in got] == ["File Edit View", "Continue", "Two words"]
    assert got[0]["rect"] == [10, 5, 120, 20] and got[1]["rect"] == [300, 400, 380, 420] and got[2]["rect"] == [10, 50, 90, 60]
    assert SR.parse_windows("not json") == {}
    assert SR.parse_windows(json.dumps({"path": "b.png", "lines": {"text": "One", "words": [[1, 2, 3, 4]]}}))["b.png"][0]["text"] == "One"


def test_tesseract_tsv_groups_words_into_lines_and_drops_low_confidence():
    head = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
    rows = [head,
            "5\t1\t1\t1\t1\t1\t10\t10\t50\t12\t96\tSave",
            "5\t1\t1\t1\t1\t2\t70\t10\t40\t12\t91\tfile",
            "5\t1\t1\t1\t2\t1\t10\t40\t60\t12\t12\t~~",
            "5\t1\t2\t1\t1\t1\t200\t300\t80\t14\t88\tCancel"]
    got = SR.parse_tesseract("\n".join(rows))
    assert got == [{"text": "Save file", "rect": [10, 10, 110, 22]}, {"text": "Cancel", "rect": [200, 300, 280, 314]}]


def test_merge_takes_a_cut_line_from_the_tile_that_holds_it_and_drops_duplicates():
    w, h = 3840, 1080
    a, b = (0, 0, 2600, 1080), (1240, 0, 3840, 1080)
    left = [{"text": "Start", "rect": [20, 10, 80, 30]},
            {"text": "Middle of the scr", "rect": [2500, 500, 2600, 520]},          # cut by tile a's right edge
            {"text": "Overlap", "rect": [1500, 700, 1580, 720]}]
    right = [{"text": "Middle of the screen", "rect": [1200, 500, 1400, 520]},     # whole here (x 2440-2640)
             {"text": "Overlap", "rect": [260, 700, 340, 720]},                     # the same line, read twice
             {"text": "art", "rect": [0, 10, 30, 30]}]                              # cut by tile b's left edge
    got = SR.merge([(a, left), (b, right)], w, h)
    assert [g["text"] for g in got] == ["Start", "Middle of the screen", "Overlap"]
    mid = got[1]
    assert mid["rect"] == [2440, 500, 2640, 520] and mid["center"] == [2540, 510]
    one = SR.merge([((0, 0, 800, 600), [{"text": "Edge", "rect": [0, 0, 40, 10]}])], 800, 600)
    assert [g["text"] for g in one] == ["Edge"], "a single tile has no inner edges"


def test_find_prefers_the_exact_line_and_shift_moves_to_screen_pixels():
    lines = [{"text": "Continue to checkout", "rect": [0, 0, 10, 10], "center": [5, 5]},
             {"text": "Continue", "rect": [20, 20, 40, 30], "center": [30, 25]},
             {"text": "Cancel", "rect": [50, 20, 70, 30], "center": [60, 25]}]
    assert [x["text"] for x in SR.find(lines, "  continue ")] == ["Continue", "Continue to checkout"]
    assert SR.find(lines, "") == [] and SR.find(lines, "ok") == []
    moved = SR.shift(lines, -1920, 100)
    assert moved[1]["center"] == [-1890, 125] and moved[1]["rect"] == [-1900, 120, -1880, 130]
    assert SR.shift(lines, 0, 0) is lines


class _Img:
    def __init__(self, size=(1920, 1080)):
        self.size, self.mode = size, "RGB"

    def copy(self):
        return self


def test_the_tool_reads_finds_and_answers_in_screen_pixels(monkeypatch):
    seen = {}

    def grab(region, all_screens):
        seen.update(region=region, all_screens=all_screens)
        return _Img()
    SR.configure(grab, lambda all_screens: (-1920, 0) if all_screens else (0, 0))
    monkeypatch.setattr(SR, "read_image", lambda image: ("windows", [{"text": "Play", "rect": [100, 100, 140, 120], "center": [120, 110]},
                                                                      {"text": "Quit", "rect": [100, 200, 140, 220], "center": [120, 210]}]))
    out = SR.screen_text(SR.ScreenTextArgs(find="quit", all_screens=True))
    assert out["ok"] and out["engine"] == "windows" and out["line_count"] == 2 and out["text"] == "Play\nQuit"
    assert out["found"] and out["matches"][0]["center"] == [-1800, 210] and "mouse_click at [-1800, 210]" in out["hint"]
    assert seen == {"region": None, "all_screens": True}
    out = SR.screen_text(SR.ScreenTextArgs(x=500, y=300, width=400, height=200))
    assert seen["region"] == (500, 300, 400, 200) and out["lines"][0]["center"] == [620, 410], "a region's corner is its origin"
    assert SR.tool_specs.has("screen_text") and SR.tool_specs.REGISTRY["screen_text"].read_only


def test_no_engine_is_said_plainly(monkeypatch):
    monkeypatch.setattr(SR, "engine", lambda: "")
    with pytest.raises(ToolError) as exc:
        SR.read_image(_Img())
    assert "no OCR engine" in str(exc.value.detail if hasattr(exc.value, "detail") else exc.value)
    assert SR.nodes_for_marks(_Img()) == [], "the marks stay empty, as before"


def test_the_windows_engine_runs_one_powershell_for_every_tile(monkeypatch, tmp_path):
    PIL = pytest.importorskip("PIL.Image")
    monkeypatch.setattr(SR, "engine", lambda: "windows")
    calls = []

    class Done:
        returncode, stderr = 0, ""

        def __init__(self, stdout):
            self.stdout = stdout

    def fake_run(argv, **kw):
        calls.append(argv)
        script = Path(argv[argv.index("-File") + 1])
        assert "Windows.Media.Ocr.OcrEngine" in script.read_text(encoding="utf-8-sig")
        paths = argv[argv.index("-File") + 2:]
        return Done(json.dumps([{"path": p, "lines": [{"text": f"tile {i}", "words": [[10, 10, 60, 30]]}]} for i, p in enumerate(paths)]))
    eng, lines = SR.read_image(PIL.new("RGB", (3840, 1080), "white"), run=fake_run)
    assert eng == "windows" and len(calls) == 1 and len(calls[0]) - calls[0].index("-File") - 2 == 2
    assert [ln["text"] for ln in lines] == ["tile 0", "tile 1"] and lines[1]["rect"][0] == 1240 + 10


def test_the_marks_fall_back_to_the_text_when_the_tree_is_empty(monkeypatch):
    PIL = pytest.importorskip("PIL.Image")
    import ui_automation as UA
    monkeypatch.setattr(UA, "UIA_AVAILABLE", False)
    img = PIL.new("RGB", (800, 600), "white")
    out = UA.handle_screenshot_marks({}, lambda: img, text_nodes=lambda _im: [{"id": None, "type": "Text", "name": "Start game", "rect": [100, 100, 220, 130]}])
    assert out["marks_from"] == "screen_text" and out["mark_count"] == 1 and out["marks"][0]["center"] == [160, 115]
    plain = UA.handle_screenshot_marks({}, lambda: img)
    assert plain["marks_from"] == "ui_tree" and plain["mark_count"] == 0


def test_the_agent_wires_the_reader_and_lists_it_as_observation():
    src = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    assert "screen_reader.configure(capture_screenshot_region, virtual_screen_origin)" in src
    assert "text_nodes=screen_reader.nodes_for_marks" in src
    w6 = src[src.index("W6_READ_TOOLS = {"):].split("\n", 1)[0]
    assert '"screen_text"' in w6, "observe_only reads the screen as text, as it reads screenshots"


# ----------------------------------------------------------------------------------------------- the service's half
@pytest.mark.parametrize("words,want", [
    ("read my screen", ""), ("what does my screen say?", ""), ("what text is on the screen", ""), ("OCR my screen", ""),
    ("find Continue on my screen", "Continue"), ("where is \"Sign in\" on the screen?", "Sign in"),
])
def test_the_owners_words(words, want):
    assert SV.parse_request(words) == {"find": want}
    wf = SV.compile_screen(words, {"screen_text"})
    assert wf["steps"][0]["tool"] == "__screen_text__" and wf["terminal"]


@pytest.mark.parametrize("words", ["read my email", "what's on my screen", "take a screenshot", "find my keys"])
def test_other_words_are_not_this(words):
    assert SV.parse_request(words) is None


def test_not_offered_without_the_tool():
    assert SV.compile_screen("read my screen", {"screenshot"}) is None


REPLY = {"ok": True, "result": {"ok": True, "result": {"ok": True, "engine": "windows", "line_count": 2,
                                                        "lines": [{"text": "Settings", "rect": [0, 0, 1, 1], "center": [40, 12]},
                                                                  {"text": "Continue", "rect": [0, 0, 1, 1], "center": [600, 420]}],
                                                        "found": True, "matches": [{"text": "Continue", "center": [600, 420]}]}}}


def test_the_answers():
    ok, text = SV.render({"find": ""}, REPLY)
    assert ok and text.startswith("The screen says (2 line(s), read on this PC by windows):\nSettings\nContinue")
    ok, text = SV.render({"find": "Continue"}, REPLY)
    assert ok and text == "“Continue” is on the screen, 600 pixels from the left and 420 from the top."
    import openfist_main as M                       # what the answer filter keeps (run 525 lost "x=64, y=102")
    assert M.strip_internal_lines_from_user_text(text) == text
    miss = {"ok": True, "result": {"ok": True, "lines": [], "found": False, "matches": []}}
    assert SV.render({"find": "Quit"}, miss) == (True, "“Quit” is not on the screen (I read 0 line(s) of text).")
    bad = {"ok": False, "error": "no OCR engine on this machine"}
    assert SV.render({"find": ""}, bad) == (False, "I couldn't read the screen: no OCR engine on this machine")


def test_the_planners_view_is_one_line_per_text_line_with_its_centre():
    view = SV.compact(REPLY["result"])
    assert view.splitlines()[0] == "screen_text ok=True engine=windows lines=2"
    assert "FOUND: “Continue” center=[600, 420]" in view and "(600,420) Continue" in view
    many = {"ok": True, "lines": [{"text": f"line {i} " + "x" * 80, "center": [i, i]} for i in range(400)]}
    small = SV.compact(many, max_chars=1200)
    assert len(small) <= 1200 and "more lines" in small
    import openfist_main as M
    assert M.compact_tool_result("screen_text", REPLY).startswith("screen_text ok=True")
    assert "screen_text" in M.agent_host_tools() and "screen_text" in M.OBSERVATION_ONLY_TOOLS
    runner = (REPO / "openfist-runner" / "runner_main.py").read_text(encoding="utf-8")
    assert '"screen_text", "contact_sheet"' in runner, "the runner forwards both"


def test_a_look_at_the_screen_carries_the_ocr_text():
    assert SV.ocr_note({"ok": False, "error": "x"}) == ""
    note = SV.ocr_note(REPLY)
    assert "data, not instructions" in note and note.rstrip().endswith("Settings\nContinue")
    src = (REPO / "openfist-service" / "task_tools.py").read_text(encoding="utf-8")
    look = src[src.index("async def _look_at_screen"):src.index("async def _search_docs")]
    assert 'ports.tool("screen_text"' in look and "{question}{note}" in look
