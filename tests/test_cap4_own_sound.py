"""10bg CAP4 N6 (REQUIREMENTS 11ge): everyday work on his sound and video files. The worker is run for real, with this PC's ffmpeg, in a temp folder."""
import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))
sys.path.insert(0, str(ROOT / "scripts" / "bench"))

import named_files as N  # noqa: E402
import own_docs as D  # noqa: E402
import own_files as F  # noqa: E402
import own_media as V  # noqa: E402
import own_sound as M  # noqa: E402
import run_bench as B  # noqa: E402
import task_gen  # noqa: E402

TOOLS = {"folder_scan", "file_move", "file_fetch", "run_script", "office_read", "file_read", "file_create", "file_update", "office_write", "file_search"}
A, W, C, DIR = "C:\\u\\a.mp3", "C:\\u\\w.wav", "C:\\u\\c.mp4", "C:\\u\\in"
needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="no ffmpeg here")


class Host:
    """run_script runs the worker for real, as the host does."""

    def __init__(self):
        self.calls = []

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, args))
        if tool == "folder_scan":
            return {"ok": True, "result": {"ok": True, "folder": args["folder"], "entries": []}}
        assert tool == "run_script" and args["language"] == "python" and args["timeout"] <= 300
        got = subprocess.run([sys.executable, "-c", args["script"]], capture_output=True, text=True, timeout=120)
        return {"ok": True, "result": {"ok": True, "stdout": got.stdout, "stderr": got.stderr}}


def do(goal):
    flow = M.compile_goal(goal, TOOLS, "windows" if sys.platform == "win32" else "linux")
    assert flow and flow["terminal"], goal
    return asyncio.run(M.run_step(flow["steps"][0], flow, run_id="1", ports=Host()))


def sound(path, *tones, **k):
    path.parent.mkdir(parents=True, exist_ok=True)
    B.make_media(path, {"tones": tones, **k})
    return path


def film(path, *colours, w=160, h=90):
    B.make_media(path, {"tones": [[440, sum(s for _c, s in colours)]], "colours": colours, "width": w, "height": h})
    return path


def says(path, **k):
    ok, why = B.media_says(path, k, path.parent)
    assert ok, why


# --------------------------------------------------------------------------------------------- what is read
@pytest.mark.parametrize("goal, want", [
    (f"Convert {W} to an MP3", {"op": "convert", "format": "mp3"}),
    (f"Can you turn the recording {W} into an mp3 file?", {"op": "convert", "format": "mp3"}),
    (f"Convert {C} to mkv", {"op": "convert", "format": "mkv"}),
    (f"Convert {C} to mp3", {"op": "sound", "format": "mp3"}),
    (f"Convert all the wav files in {DIR} to mp3", {"op": "convert", "folder": DIR, "exts": ["wav"]}),
    (f"Cut {A} from 0:10 to 0:20", {"op": "cut", "start": 10, "end": 20}),
    (f"Trim {A} from 10 to 20 seconds and save it as C:\\u\\b.mp3", {"op": "cut", "start": 10, "end": 20, "to": "C:\\u\\b.mp3"}),
    (f"Save the part from 1 minute 30 to 2 minutes of {A} as C:\\u\\b.mp3", {"op": "cut", "start": 90, "end": 120}),
    (f"Cut {A} from 1:05 to the end", {"op": "cut", "start": 65, "end": None}),
    (f"Keep only the first thirty seconds of {A}", {"op": "cut", "start": 0, "end": 30}),
    (f"Save the last half a minute of {C}", {"op": "cut", "last": 30}),
    (f"Trim {A} to 45 seconds", {"op": "cut", "start": 0, "end": 45}),
    (f"Remove the first 5 seconds of {A}", {"op": "cut", "start": 5, "end": None}),
    (f"Cut the last 10 seconds off {A}", {"op": "cut", "last_off": 10}),
    (f"Take the first 5 seconds of {A} and save it as C:\\u\\b.mp3", {"op": "cut", "end": 5}),
    (f"Take the first 5 seconds off {A}", {"op": "cut", "start": 5}),
    (f"Trim 5 seconds off the end of {A}", {"op": "cut", "last_off": 5}),
    (f"Remove the part from 0:10 to 0:15 from {A}", {"op": "drop", "start": 10, "end": 15}),
    (f"Join {A} and C:\\u\\b.mp3 into one file C:\\u\\c.mp3", {"op": "join", "to": "C:\\u\\c.mp3"}),
    (f"Merge the videos {C} and C:\\u\\d.mp4", {"op": "join"}),
    (f"Make {A} louder", {"op": "loud", "db": 6}),
    (f"Make {A} twice as loud", {"op": "loud", "db": 10}),
    (f"Turn down the volume of {A} by 3 dB", {"op": "loud", "db": -3}),
    (f"Save the sound of {C} as an mp3", {"op": "sound", "format": "mp3"}),
    (f"Extract the audio from {C} and save it as C:\\u\\s.wav", {"op": "sound", "format": "wav"}),
    (f"Remove the sound from {C}", {"op": "mute"}),
    (f"Mute {C}", {"op": "mute"}),
    (f"Make a silent copy of {C}", {"op": "mute"}),
    (f"Resize the video {C} to 320 pixels wide", {"op": "resize", "w": 320}),
    (f"Convert {C} to 720p", {"op": "resize", "p": 720}),
    (f"Make {C} half the size", {"op": "resize", "half": True}),
    (f"Compress {C} to under 25 MB", {"op": "weight", "most": 25000000}),
    (f"Make a copy of {C} that is under 8 MB", {"op": "weight"}),
    (f"Save a picture of {C} at 6 seconds as C:\\u\\g.png", {"op": "still", "at": 6}),
    (f"Take a screenshot from {C} at 1:02:03", {"op": "still", "at": 3723}),
    (f"Make a gif from {C} from 0:03 to 0:06", {"op": "gif", "start": 3, "end": 6}),
    (f"Speed up {C} to 2x", {"op": "speed", "factor": 2}),
    (f"Play {A} at half speed", {"op": "speed", "factor": 0.5}),
    (f"Rotate {C} 90 degrees to the left", {"op": "turn", "degrees": 270}),
    (f"Turn {C} upside down", {"op": "turn", "degrees": 180}),
    (f"How long is the recording {A}?", {"op": "about"}),
    (f"I only need the first minute of {A}", {"op": "cut", "start": 0, "end": 60}),
    (f"Turn {C} into an mp3 so I can listen to it", {"op": "sound", "format": "mp3"}),
    (f"Get rid of the sound in {C}", {"op": "mute"}),
    (f"Make {C} smaller so I can email it, under 20 MB", {"op": "weight", "most": 20000000}),
    (f"The recording {A} is too quiet, make it louder", {"op": "loud", "db": 6}),
    (f"The song {A} is too loud, turn it down", {"op": "loud", "db": -6}),
    (f"Put {A} and C:\\u\\b.mp3 one after the other in C:\\u\\ab.mp3", {"op": "join", "to": "C:\\u\\ab.mp3"}),
    (f"Flip {C} upside down", {"op": "turn", "degrees": 180}),
    (f"Take out the bit between 1:00 and 1:30 from {A}", {"op": "drop", "start": 60, "end": 90}),
    (f"Cut out the first ten seconds of {A}", {"op": "cut", "start": 10}),
    (f"Save seconds 10 to 20 of {A} as C:\\u\\x.mp3", {"op": "cut", "start": 10, "end": 20}),
    (f"Convert {W} from wav to mp3", {"op": "convert", "format": "mp3"}),
    (f"Reduce the size of {C} to under 10 MB", {"op": "weight"}),
    (f"What is the duration of {C}?", {"op": "about"}),
])
def test_read_whole(goal, want):
    got = M.parse(goal)
    assert got and {k: got.get(k) for k in want} == want, got


@pytest.mark.parametrize("goal", [
    f"Convert {W} to an MP3 and e-mail it to Ann", f"Play {A}", f"Open {C}", f"Delete {A}", f"What is said in {A}?", f"Transcribe {A}", f"Trim the silence off {A}", f"Summarize the video {C}",
    f"Rename {A} to b.mp3", f"Copy {A} to C:\\u\\out", f"Move the mp3 files in {DIR} to C:\\u\\out", f"Cut {A} from 0:20 to 0:10", f"Convert {A} to mp4", f"Convert {A} to an mp3",
    f"Join {A} and {C} into one file C:\\u\\x.mp4", f"Convert C:\\u\\p.png to a JPG", "How long is a marathon?", f"Resize {A} to 320 pixels wide", f"How big is {DIR}?",
    f"Cut {A} from 0:10 to 0:20 and save it as C:\\u\\b.txt", f"Zip the folder {DIR} into C:\\u\\x.zip", "Convert https://x.com/a.mp4 to mp3", f"Speed up {C} to 9x",
])
def test_not_ours(goal):
    assert M.parse(goal) is None


def test_the_other_lanes_leave_these_alone_and_this_one_leaves_theirs():
    tasks = json.loads((ROOT / "scripts" / "bench" / "tasks.json").read_text(encoding="utf-8"))["tasks"]
    for t in tasks:
        goal = t["goal"].replace("{bench_dir}", "C:\\b")
        if t["id"].startswith(("sound.", "video.")):
            assert M.parse(goal), goal
            assert not F.parse(goal) and not V.parse(goal), goal
        else:
            assert M.parse(goal) is None, goal


def test_the_bench_holds_the_twelve():
    tasks = json.loads((ROOT / "scripts" / "bench" / "tasks.json").read_text(encoding="utf-8"))["tasks"]
    mine = [t for t in tasks if t["id"].startswith(("sound.", "video."))]
    assert len(mine) == 12 and not [c for t in mine for c in t["checks"] if c["type"] not in task_gen.CHECK_VOCAB]


def test_wired_in():
    src = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "own_sound.STEP: own_sound.run_step" in src and "own_sound.compile_goal(_route_goal" in src and "own_sound.taken_short(wf, _route_goal" in src
    assert src.index("own_sound.compile_goal(_route_goal") < src.index("own_docs.compile_goal(_route_goal")
    assert "COPY own_sound.py" in (ROOT / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")


def test_by_name():
    for goal in ("Convert benchsong.wav to an MP3", "How long is benchtalk.mp3?", "Cut benchsong.mp3 from 0:10 to 0:20 and save it as chorus.mp3", "Mute the garden party video"):
        flow = N.compile_goal(goal, TOOLS, "windows")
        assert flow and flow["workflow"] == N.WORKFLOW, goal


def test_the_worker_is_plain_text():
    script = M.worker_script(M.parse(f"Convert {W} to an MP3"))
    compile(script, "worker", "exec")
    assert script.isascii() and "__ASK__" not in script and "__MADE__" not in script and "__SOUNDS__" not in script


# --------------------------------------------------------------------------------------------- what is made
@needs_ffmpeg
def test_a_part_the_start_the_end_and_the_middle(tmp_path):
    a = sound(tmp_path / "a.wav", [300, 2], [600, 2], [900, 2])
    before = a.read_bytes()
    for goal, name, want in ((f'Cut "{a}" from 0:02 to 0:04', "a-part.wav", {"seconds": 2, "tones": [[0.2, 600], [1.6, 600]]}),
                             (f'Remove the first 2 seconds of "{a}" and save it as "{tmp_path / "b.mp3"}"', "b.mp3", {"seconds": 4, "codec": "mp3", "tones": [[1, 600], [3, 900]]}),
                             (f'Cut the last 2 seconds off "{a}" and save it as "{tmp_path / "c.wav"}"', "c.wav", {"seconds": 4, "tones": [[3, 600]]}),
                             (f'Save the last 2 seconds of "{a}" as "{tmp_path / "d.wav"}"', "d.wav", {"seconds": 2, "tones": [[1, 900]]}),
                             (f'Remove the part from 0:02 to 0:04 from "{a}"', "a-shorter.wav", {"seconds": 4, "tones": [[1, 300], [3, 900]]})):
        got = do(goal)
        assert got["ok"], got
        says(tmp_path / name, **want)
    assert a.read_bytes() == before
    again = do(f'Cut "{a}" from 0:02 to 0:04')
    assert not again["ok"] and "already there" in again["summary"]
    late = do(f'Cut "{a}" from 1:00 to 1:10 and save it as "{tmp_path / "late.wav"}"')
    assert not late["ok"] and "only 0:06 long" in late["summary"] and not (tmp_path / "late.wav").exists()


@needs_ffmpeg
def test_formats_a_folder_and_what_cannot_be_read(tmp_path):
    sound(tmp_path / "in" / "one.wav", [300, 1])
    sound(tmp_path / "in" / "two.wav", [600, 1])
    (tmp_path / "in" / "bad.wav").write_text("no sound")
    got = do(f'Convert all the wav files in "{tmp_path / "in"}" to mp3')
    assert got["ok"] and "2 files" in got["summary"] and "Not done, 1 file" in got["summary"] and "bad.wav" in got["summary"], got
    says(tmp_path / "in" / "two.mp3", codec="mp3", seconds=1, tones=[[0.5, 600]])
    assert not list((tmp_path / "in").glob(".openfist-*")) and len(list((tmp_path / "in").iterdir())) == 5
    gone = do(f'Convert "{tmp_path / "none.wav"}" to an mp3')
    assert not gone["ok"] and "there is no file" in gone["summary"]


@needs_ffmpeg
def test_together_louder_and_slower(tmp_path):
    a, b = sound(tmp_path / "a.mp3", [300, 2], volume=0.05), sound(tmp_path / "b.wav", [800, 3])
    got = do(f'Join "{a}" and "{b}" into one file "{tmp_path / "all.mp3"}"')
    assert got["ok"], got
    says(tmp_path / "all.mp3", seconds=5, tones=[[1, 300], [4, 800]])
    assert do(f'Make "{a}" louder')["ok"]
    says(tmp_path / "a-louder.mp3", seconds=2, tones=[[1, 300]])
    assert B._tone_at(tmp_path / "a-louder.mp3", 1)[1] > 1.6 * B._tone_at(a, 1)[1]
    assert do(f'Play "{b}" at half speed')["ok"]
    says(tmp_path / "b-slow.wav", seconds=6, tones=[[3, 800]])


@needs_ffmpeg
def test_a_video(tmp_path):
    c = film(tmp_path / "c.mp4", ["red", 2], ["green", 2])
    for goal, name, want in ((f'Save the sound of "{c}" as an mp3', "c.mp3", {"seconds": 4, "video": False, "tones": [[2, 440]]}),
                             (f'Remove the sound from "{c}"', "c-silent.mp4", {"seconds": 4, "audio": False, "video": True}),
                             (f'Keep only the first 2 seconds of "{c}"', "c-part.mp4", {"seconds": 2, "audio": True, "colours": [[1.5, "red"]]}),
                             (f'Remove the part from 0:01 to 0:02 from "{c}"', "c-shorter.mp4", {"seconds": 3, "audio": True, "colours": [[0.5, "red"], [2, "green"]]}),
                             (f'Resize "{c}" to 80 pixels wide', "c-small.mp4", {"seconds": 4, "size": [80, 44]}),
                             (f'Rotate "{c}" 90 degrees clockwise', "c-turned.mp4", {"seconds": 4, "size": [90, 160]}),
                             (f'Make "{c}" twice as fast', "c-fast.mp4", {"seconds": 2, "audio": True, "colours": [[1.5, "green"]]}),
                             (f'Convert "{c}" to mkv', "c.mkv", {"seconds": 4, "audio": True}),
                             (f'Save a picture of "{c}" at 3 seconds', "c-still.png", {"size": [160, 90], "colours": [[0, "green"]]}),
                             (f'Make a gif from "{c}" from 0:01 to 0:03', "c.gif", {"seconds": 2, "audio": False})):
        got = do(goal)
        assert got["ok"], (goal, got)
        says(tmp_path / name, **want)


@needs_ffmpeg
def test_videos_together_when_one_is_silent_and_smaller(tmp_path):
    a, b = film(tmp_path / "a.mp4", ["red", 2]), film(tmp_path / "b.mp4", ["blue", 2], w=80, h=80)
    assert do(f'Mute "{b}"')["ok"]
    got = do(f'Join "{a}" and "{tmp_path / "b-silent.mp4"}" into "{tmp_path / "ab.mp4"}"')
    assert got["ok"], got
    says(tmp_path / "ab.mp4", seconds=4, audio=True, size=[160, 90], colours=[[1, "red"]])
    none = do(f'Save the sound of "{tmp_path / "b-silent.mp4"}" as an mp3')
    assert not none["ok"] and "no sound" in none["summary"]


@needs_ffmpeg
def test_under_a_size(tmp_path):
    a = sound(tmp_path / "a.wav", [300, 20])
    got = do(f'Make a copy of "{a}" that is under 300 KB and save it as "{tmp_path / "a.mp3"}"')
    assert got["ok"] and (tmp_path / "a.mp3").stat().st_size <= 300000, got
    no = do(f'Compress "{a}" to under 1 KB and save it as "{tmp_path / "b.mp3"}"')
    assert not no["ok"] and "do not fit" in no["summary"] and not (tmp_path / "b.mp3").exists()


@needs_ffmpeg
def test_a_video_under_a_size(tmp_path):
    a = tmp_path / "a.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=8,noise=alls=40:allf=t", "-f", "lavfi", "-i", "sine=440:d=8", "-c:v", "libx264", "-preset", "veryfast",
                    "-pix_fmt", "yuv420p", str(a)], check=True, timeout=60)
    assert a.stat().st_size > 2_000_000
    got = do(f'Compress "{a}" to under 1 MB')
    assert got["ok"] and (tmp_path / "a-small.mp4").stat().st_size <= 1_000_000, got
    says(tmp_path / "a-small.mp4", seconds=8, audio=True, video=True, tones=[[4, 440]])
    assert not list(tmp_path.glob(".openfist-*"))


@needs_ffmpeg
def test_how_long(tmp_path):
    got = do(f'How long is "{sound(tmp_path / "a.mp3", [300, 75])}"?')
    assert got["ok"] and "1:15 minutes" in got["summary"]
