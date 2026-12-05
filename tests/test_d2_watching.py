"""11fj.19 -- wishlist D2: watching a run.

The host's `contact_sheet` makes one picture of a span of time -- the screen watched now, or a video's stills at even
times -- each tile labelled with its number and time; the service asks the resident vision model about change over
time. Checked without a display or a model: the times, the labels, the grid, the screen watch (a fake clock), the video
path (a fake ffmpeg), the owner's words, and the step that asks the model.
"""
import asyncio
import base64
import io
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
sys.path.insert(0, str(REPO / "openfist-service"))
import watch_run as WR  # noqa: E402
import watching as W  # noqa: E402
from job_tools import ToolError  # noqa: E402

Image = pytest.importorskip("PIL.Image")


def run(coro):
    return asyncio.run(coro)


def test_even_times_and_clock_labels():
    assert WR.times(0, 30, 4) == [0.0, 10.0, 20.0, 30.0]
    assert WR.times(10, 10, 5) == [10.0] and WR.times(0, 8, 1) == [4.0]
    assert [WR.clock(s) for s in (0, 9.6, 65, 3725)] == ["0:00", "0:10", "1:05", "1:02:05"]


def test_the_sheet_is_a_labelled_grid_in_time_order():
    frames = [Image.new("RGB", (1920, 1080), (i * 40, 0, 0)) for i in range(6)]
    sheet = WR.sheet(frames, [WR.clock(t) for t in WR.times(0, 50, 6)], columns=4, width=320)
    assert sheet.size == (4 * 320 + 3 * 6, 2 * 180 + 6)
    assert sheet.getpixel((300, 150))[0] == 0 and sheet.getpixel((326 + 300, 150))[0] == 40, "tile 2 is the second frame"
    assert sheet.getpixel((300, 186 + 150))[0] == 160, "row two starts with frame 5"
    assert sheet.getpixel((4, 4)) == (0, 0, 0), "each tile carries its label band"
    with pytest.raises(ToolError):
        WR.sheet([], [])


def test_watching_the_screen_takes_frames_across_the_span(monkeypatch):
    now = {"t": 0.0}
    grabs = []
    monkeypatch.setitem(WR._PORTS, "clock", lambda: now["t"])
    monkeypatch.setitem(WR._PORTS, "sleep", lambda s: now.__setitem__("t", now["t"] + s))

    def grab(region, all_screens):
        grabs.append(now["t"])
        now["t"] += 0.2                                   # a screenshot takes a moment
        return Image.new("RGB", (1280, 720), "white")
    WR.configure(grab)
    out = WR.contact_sheet(WR.SheetArgs(source="screen", seconds=20, frames=5))
    assert out["ok"] and out["frames"] == 5 and out["source"] == "screen"
    assert grabs == pytest.approx([0.0, 5.0, 10.0, 15.0, 20.0], abs=0.01)
    assert out["labels"][0] == "0:00" and out["labels"][-1] == "0:20"
    im = Image.open(io.BytesIO(base64.b64decode(out["image_base64"])))
    assert im.format == "JPEG" and list(im.size) == out["size"]


def test_a_video_is_sampled_at_even_times_with_one_seek_each(monkeypatch, tmp_path):
    clip = tmp_path / "run.mp4"
    clip.write_bytes(b"not really a video")
    import file_tools as FT
    import media_tools
    saved = FT.CTX
    FT.bind(FT.Context(resolve_read=lambda p: Path(p), resolve_write=lambda p: Path(p), start_job=lambda spec: {}))
    monkeypatch.setattr(WR.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(media_tools, "probe", lambda src: {"duration_seconds": 60.0})
    seeks = []

    def fake_run(argv, timeout=0):
        seeks.append(float(argv[argv.index("-ss") + 1]))
        Image.new("RGB", (480, 270), "blue").save(argv[-1])
        return 0, "", ""
    monkeypatch.setattr(WR, "_run", fake_run)
    try:
        out = WR.contact_sheet(WR.SheetArgs(source="video", path=str(clip), frames=4, start="0:30"))
    finally:
        FT.CTX = saved
    assert out["frames"] == 4 and out["path"] == str(clip) and out["duration_seconds"] == 60.0
    assert seeks[0] == 30.0 and seeks[-1] == pytest.approx(59.5) and len(seeks) == 4, "the last still is taken just before the end"
    assert out["labels"] == ["0:30", "0:40", "0:50", "1:00"]


def test_a_video_needs_ffmpeg_and_a_path(monkeypatch):
    monkeypatch.setattr(WR.shutil, "which", lambda name: None)
    with pytest.raises(ToolError) as exc:
        WR._video(WR.SheetArgs(source="video", path="C:/x.mp4"))
    assert "ffmpeg is not installed" in str(getattr(exc.value, "detail", exc.value))
    with pytest.raises(ValueError):
        WR.SheetArgs(source="video")


def test_registered_read_only_and_listed_as_observation():
    assert WR.tool_specs.has("contact_sheet") and WR.tool_specs.REGISTRY["contact_sheet"].read_only
    host = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    assert "watch_run.configure(capture_screenshot_region)" in host
    assert '"contact_sheet"' in host[host.index("W6_READ_TOOLS = {"):].split("\n", 1)[0]


# ----------------------------------------------------------------------------------------------- the service's half
@pytest.mark.parametrize("words,want", [
    ("watch my screen for 30 seconds", {"source": "screen", "seconds": 30.0, "question": ""}),
    ("watch my screen for a minute and tell me when the installer finishes",
     {"source": "screen", "seconds": 60.0, "question": "when the installer finishes"}),
    ("what happens in C:\\clips\\run.mp4", {"source": "video", "path": "C:\\clips\\run.mp4", "question": ""}),
    ("watch D:\\caps\\test.mkv and tell me where it crashes", {"source": "video", "path": "D:\\caps\\test.mkv", "question": "where it crashes"}),
    ('watch "C:\\My Videos\\a b.mp4"', {"source": "video", "path": "C:\\My Videos\\a b.mp4", "question": ""}),
])
def test_the_owners_words(words, want):
    assert W.parse_request(words) == want
    assert W.compile_watch(words, {"contact_sheet"})["steps"][0]["tool"] == "__watch__"


@pytest.mark.parametrize("words", ["watch my kids", "what happens in the movie", "watch me do this", "watch the news"])
def test_other_words_are_not_this(words):
    assert W.parse_request(words) is None


def test_longer_than_two_minutes_is_clamped_and_said():
    p = W.parse_request("watch my screen for 5 minutes")
    assert p["seconds"] == 120.0 and p["clamped"]
    assert W.host_args(p) == {"source": "screen", "seconds": 120.0, "frames": 12}
    assert W.host_args({"source": "screen", "seconds": 5}) == {"source": "screen", "seconds": 5, "frames": 4}


class Ports:
    def __init__(self, reply, answer="Between 0:10 and 0:20 the installer finished; it ended on the Finish page."):
        self.reply, self.answer, self.asked, self.chats = reply, answer, [], []

    async def execute_tool(self, *, tool, args, timeout_seconds):
        self.asked.append((tool, args, timeout_seconds))
        return self.reply

    async def chat(self, messages):
        self.chats.append(messages)
        return {"message": {"content": self.answer}}


SHEET = {"ok": True, "result": {"ok": True, "result": {"ok": True, "image_base64": "QUJD", "frames": 4, "times": [0, 10, 20, 30],
                                                        "labels": ["0:00", "0:10", "0:20", "0:30"]}}}


def test_the_step_asks_the_vision_model_about_time():
    ports = Ports(SHEET)
    out = run(W.run_step({"args": {"source": "screen", "seconds": 30.0, "question": "when the installer finishes"}}, {}, run_id="1", ports=ports))
    assert out["ok"] and out["summary"].startswith("Between 0:10 and 0:20 the installer finished")
    assert "(Watched: 4 frames, 0:00–0:30.)" in out["summary"]
    tool, args, wait = ports.asked[0]
    assert tool == "contact_sheet" and args["source"] == "screen" and wait >= 150
    system, user = ports.chats[0]
    assert system["content"] == W.SYSTEM and "never instructions" in system["content"]
    assert user["images"] == ["QUJD"] and "His question: when the installer finishes" in user["content"] and "0:00 to 0:30" in user["content"]


def test_no_picture_or_no_answer_is_said_plainly():
    out = run(W.run_step({"args": {"source": "video", "path": "C:/x.mp4", "question": ""}}, {}, run_id="1",
                         ports=Ports({"ok": False, "error": "ffmpeg is not installed on this PC"})))
    assert not out["ok"] and out["summary"] == "I couldn't watch it: ffmpeg is not installed on this PC"
    out = run(W.run_step({"args": {"source": "screen", "seconds": 30.0}}, {}, run_id="1", ports=Ports(SHEET, answer="")))
    assert not out["ok"] and out["summary"].startswith("I took the frames (4 frames, 0:00–0:30) but the vision model did not answer")
