"""10bg CAP4 N4 (REQUIREMENTS 11ge): everyday work on his pictures and PDFs. The worker is run for real on files in a temp folder."""
import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))
sys.path.insert(0, str(ROOT / "scripts" / "bench"))

import named_files as N  # noqa: E402
import own_media as M  # noqa: E402
import task_gen  # noqa: E402
import run_bench as B  # noqa: E402

Image = pytest.importorskip("PIL.Image")
pypdf = pytest.importorskip("pypdf")
TOOLS = {"folder_scan", "file_move", "file_fetch", "run_script", "office_read", "file_read", "file_create", "file_update", "office_write", "file_search"}
Q = ["red", "green", "blue", "yellow"]


class Host:
    """run_script runs the worker for real, as the host does."""

    def __init__(self, env=None):
        self.calls, self.env = [], env

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, args))
        if tool == "folder_scan":
            return {"ok": True, "result": {"ok": True, "folder": args["folder"], "entries": []}}
        assert tool == "run_script" and args["language"] == "python" and args["timeout"] <= 300
        got = subprocess.run([sys.executable, "-c", args["script"]], capture_output=True, text=True, timeout=120)
        return {"ok": True, "result": {"ok": True, "stdout": got.stdout, "stderr": got.stderr}}


def do(goal, host=None):
    flow = M.compile_goal(goal, TOOLS, "windows" if sys.platform == "win32" else "linux")
    assert flow, goal
    assert flow["terminal"]
    return asyncio.run(M.run_step(flow["steps"][0], flow, run_id="1", ports=host or Host()))


def pic(path, w=60, h=40, **k):
    path.parent.mkdir(parents=True, exist_ok=True)
    B.make_picture(path, w, h, **k)
    return path


def pdf(path, *words):
    path.write_bytes(B.pdf_pages([[f"about {w}"] for w in words]))
    return path


def says(path, **k):
    ok, why = B.picture_says(path, k)
    assert ok, why


def told(path):
    return [(p.extract_text() or "").split()[-1] for p in pypdf.PdfReader(str(path)).pages]


# --------------------------------------------------------------------------------------------- what is read
A, C_, DIR = "C:\\u\\a.png", "C:\\u\\c.png", "C:\\u\\pics"


@pytest.mark.parametrize("goal,want", [
    (f"Convert {A} to a JPG", {"op": "convert", "format": "jpg", "paths": [A]}),
    (f"Can you turn {A} into a webp picture?", {"op": "convert", "format": "webp"}),
    (f"Convert {A} to C:\\u\\a.jpg", {"op": "convert", "format": "jpg", "to": "C:\\u\\a.jpg"}),
    (f"Convert all the png files in {DIR} to jpg", {"op": "convert", "folder": DIR, "exts": ["png"]}),
    (f"Convert the pictures in {DIR} to png and put them in C:\\u\\out", {"op": "convert", "folder": DIR, "to": "C:\\u\\out"}),
    (f"Resize {A} to 800 pixels wide", {"op": "resize", "width": 800}),
    (f"Make {A} 800 px wide and save it as {C_}", {"op": "resize", "width": 800, "to": C_}),
    (f"Resize the photo {A} to 1024x768", {"op": "resize", "box": [1024, 768]}),
    (f"Make {A} half the size", {"op": "resize", "percent": 50}),
    (f"Shrink {A} to 25%", {"op": "resize", "percent": 25}),
    (f"Scale the images in {DIR} to 1200 pixels on the longest side", {"op": "resize", "longest": 1200}),
    (f"Make {A} smaller", {"op": "resize", "percent": 50}),
    (f"Make a copy of {A} that is under 200 KB and call it {C_}", {"op": "weight", "bytes": 204800, "to": C_}),
    (f"Compress {A} to less than 1.5 MB", {"op": "weight", "bytes": 1572864}),
    (f"Shrink {A} so it's under 500kb", {"op": "weight", "bytes": 512000}),
    (f"Rotate {A} 90 degrees clockwise", {"op": "turn", "degrees": 90}),
    (f"Rotate {A} to the left", {"op": "turn", "degrees": 270}),
    (f"Turn {A} upside down", {"op": "turn", "degrees": 180}),
    ("Rotate page 2 of C:\\u\\a.pdf to the right", {"op": "turn_pdf", "degrees": 90, "pages": [[2, 2]]}),
    (f"Mirror {A}", {"op": "flip", "down": False}),
    (f"Crop {A} to a square and save it as {C_}", {"op": "crop", "shape": [1, 1], "to": C_}),
    (f"Crop {A} to 16:9", {"op": "crop", "shape": [16, 9], "exact": False}),
    (f"Make {A} black and white", {"op": "grey"}),
    (f"Remove the location data from {A}", {"op": "clean"}),
    (f"What are the dimensions of the picture {A}?", {"op": "about"}),
    (f"How big is {A}?", {"op": "about"}),
    (f"When was {A} taken?", {"op": "about"}),
    (f"Put {A} and {C_} together in one PDF called C:\\u\\x.pdf", {"op": "join", "paths": [A, C_], "to": "C:\\u\\x.pdf"}),
    (f"Make a PDF from the pictures in {DIR}", {"op": "join", "folder": DIR}),
    ("Merge C:\\u\\a.pdf, C:\\u\\b.pdf and C:\\u\\c.pdf into C:\\u\\x.pdf", {"op": "join", "paths": ["C:\\u\\a.pdf", "C:\\u\\b.pdf", "C:\\u\\c.pdf"]}),
    ("Merge C:\\u\\a.pdf and C:\\u\\b.pdf into one PDF", {"op": "join"}),
    ("Combine all the PDFs in C:\\u\\in into C:\\u\\x.pdf", {"op": "join", "folder": "C:\\u\\in", "exts": ["pdf"]}),
    ("Save pages 2 to 3 of C:\\u\\a.pdf as C:\\u\\x.pdf", {"op": "take", "pages": [[2, 3]], "to": "C:\\u\\x.pdf"}),
    ("Extract page 1, 3 and 5-7 from C:\\u\\a.pdf", {"op": "take", "pages": [[1, 1], [3, 3], [5, 7]]}),
    ("Take the first two pages out of C:\\u\\a.pdf", {"op": "take", "first": 2}),
    ("Remove page 2 from C:\\u\\a.pdf and save the result as C:\\u\\x.pdf", {"op": "drop", "pages": [[2, 2]]}),
    ("Delete the last page of C:\\u\\a.pdf", {"op": "drop", "last": 1}),
    ("Split C:\\u\\a.pdf into one PDF per page", {"op": "split"}),
    ("Split C:\\u\\a.pdf into single pages and put them in the folder C:\\u\\out", {"op": "split", "to": "C:\\u\\out"}),
    # the same said otherwise
    (f"Reduce the size of {A} by half", {"op": "resize", "percent": 50}),
    (f"Reduce the size of {A} to 300 KB", {"op": "weight", "bytes": 307200}),
    (f"Make {A} small enough to email, under 1 MB", {"op": "weight", "bytes": 1048576}),
    (f"Resize {A} so it is 640 pixels wide", {"op": "resize", "width": 640}),
    (f"Resize {A} to a height of 640 pixels", {"op": "resize", "height": 640}),
    (f"Rotate {A} clockwise by 90 degrees", {"op": "turn", "degrees": 90}),
    (f"Make a black and white version of {A}", {"op": "grey"}),
    (f"I need {A} as a jpg", {"op": "convert", "format": "jpg"}),
    (f"Turn all my photos in {DIR} into jpgs", {"op": "convert", "exts": ["png", "gif", "webp", "bmp", "tif", "tiff"]}),
    ("Merge these PDFs: C:\\u\\a.pdf, C:\\u\\b.pdf", {"op": "join", "paths": ["C:\\u\\a.pdf", "C:\\u\\b.pdf"]}),
    ("Add C:\\u\\b.pdf to the end of C:\\u\\a.pdf", {"op": "join", "paths": ["C:\\u\\a.pdf", "C:\\u\\b.pdf"]}),
    ("Combine C:\\u\\a.pdf with C:\\u\\b.pdf and save as C:\\u\\x.pdf", {"op": "join", "to": "C:\\u\\x.pdf"}),
    ("Split the PDF C:\\u\\a.pdf into individual files, one per page", {"op": "split"}),
    ("Rotate all pages of C:\\u\\a.pdf 90 degrees", {"op": "turn_pdf", "degrees": 90}),
])
def test_read_whole(goal, want):
    got = M.parse(goal)
    assert got and {k: got.get(k) for k in want} == want, got


@pytest.mark.parametrize("goal", [
    f"Convert {A} to a JPG and e-mail it to Ann", f"Resize {A} to 800 pixels wide and set it as my wallpaper", f"Open {A}", f"Delete {A}", f"What is in the picture {A}?",
    f"Who is on {A}?", "Turn C:\\u\\a.docx into a pdf", "How many pages does C:\\u\\a.pdf have?", "What does C:\\u\\a.pdf say about pets?", "Convert C:\\u\\a.pdf to a jpg",
    "Resize the window to 800 pixels wide", "Rotate the screen", f"Convert {A}", "Merge C:\\u\\a.pdf", f"Combine {A} and C:\\u\\n.txt into C:\\u\\x.pdf", "Convert C:\\u\\n.csv to xlsx",
    f"Rename {A} to c.png", f"Copy {A} to C:\\u\\out", "Move the pictures in C:\\u\\in to C:\\u\\out", f"Resize {A} to 0 pixels wide", "Zip the folder C:\\u\\in into C:\\u\\x.zip",
    f"Turn {A} to C:\\u\\x.docx", "Put C:\\u\\a.txt and C:\\u\\b.txt together in C:\\u\\c.txt",
])
def test_left_to_others(goal):
    assert M.parse(goal) is None


def test_needs_the_hosts_tools():
    assert M.compile_goal(f"Convert {A} to a JPG", {"run_script"}) is None


# --------------------------------------------------------------------------------------------- what is made
def test_convert_keeps_the_original_and_writes_over_nothing(tmp_path):
    a = pic(tmp_path / "a.png")
    before = a.read_bytes()
    got = do(f'Convert "{a}" to a JPG')
    assert got["ok"] and str(tmp_path / "a.jpg") in got["summary"], got
    says(tmp_path / "a.jpg", format="JPEG", size=[60, 40], quarters=Q)
    first = (tmp_path / "a.jpg").read_bytes()
    again = do(f'Convert "{a}" to a JPG')
    assert not again["ok"] and "already there" in again["summary"]
    assert (tmp_path / "a.jpg").read_bytes() == first and a.read_bytes() == before


def test_a_clear_background_turns_white_and_not_black(tmp_path):
    Image.new("RGBA", (20, 20), (0, 0, 0, 0)).save(tmp_path / "logo.png")
    assert do(f'Convert "{tmp_path / "logo.png"}" to a jpg')["ok"]
    assert min(Image.open(tmp_path / "logo.jpg").getpixel((10, 10))) > 250


def test_resize_turn_crop_flip_grey(tmp_path):
    a = pic(tmp_path / "a.png", 120, 60)
    for goal, name, want in ((f'Resize "{a}" to 60 pixels wide', "a-60.png", {"size": [60, 30], "quarters": Q}),
                             (f'Resize "{a}" to 60x60', "a-60x60.png", {"size": [60, 30]}),
                             (f'Rotate "{a}" 90 degrees clockwise', "a-turned.png", {"size": [60, 120], "quarters": ["blue", "red", "yellow", "green"]}),
                             (f'Crop "{a}" to a square', "a-square.png", {"size": [60, 60], "quarters": Q}),
                             (f'Mirror "{a}"', "a-flipped.png", {"size": [120, 60], "quarters": ["green", "red", "yellow", "blue"]}),
                             (f'Make "{a}" black and white', "a-grey.png", {"size": [120, 60]})):
        got = do(goal)
        assert got["ok"], got
        says(tmp_path / name, **want)
    assert Image.open(tmp_path / "a-grey.png").mode == "L"


def _phone(path):
    """A photo as a phone keeps it: lying down with a note to turn it, its place, its date and its camera."""
    B.make_picture(path, 80, 40)
    img = Image.open(path)
    exif = Image.Exif()
    exif[0x0112], exif[0x010F], exif[0x0110] = 6, "Acme", "P1"
    exif.get_ifd(0x8769)[0x9003] = "2026:05:04 10:11:12"
    gps = exif.get_ifd(0x8825)
    gps[1], gps[2], gps[3], gps[4] = "N", (52.0, 30.0, 0.0), "W", (13.0, 15.0, 0.0)
    img.load()
    img.save(path, exif=exif)


def test_a_phones_photo_is_upright_and_its_notes_are_told_kept_or_taken_out(tmp_path):
    a = tmp_path / "p.jpg"
    _phone(a)
    about = do(f'When was "{a}" taken?')["summary"]
    assert "40 x 80 pixels" in about and "2026-05-04 10:11" in about and "Acme P1" in about and "52.5, -13.25" in about
    assert do(f'Resize "{a}" to 20 pixels wide')["ok"]
    small = Image.open(tmp_path / "p-20.jpg")
    assert small.size == (20, 40) and small.getexif().get(0x0110) == "P1" and 0x0112 not in small.getexif()
    assert do(f'Remove the location from "{a}"')["ok"]
    clean = Image.open(tmp_path / "p-clean.jpg")
    assert clean.size == (40, 80) and not len(clean.getexif())


def test_under_a_size(tmp_path):
    a = pic(tmp_path / "big.jpg", 1200, 800, noise=True)
    assert a.stat().st_size > 200 * 1024
    got = do(f'Make a copy of "{a}" that is under 60 KB')
    assert got["ok"] and (tmp_path / "big-small.jpg").stat().st_size <= 60 * 1024
    says(tmp_path / "big-small.jpg", quarters=Q)


def test_a_folder_of_pictures(tmp_path):
    for n in ("one", "two", "three"):
        pic(tmp_path / "in" / f"{n}.png")
    (tmp_path / "in" / "bad.png").write_bytes(b"no picture")
    got = do(f'Convert all the png files in "{tmp_path / "in"}" to jpg')
    assert got["ok"] and "3 pictures" in got["summary"] and "bad.png" in got["summary"]
    assert sorted(p.name for p in (tmp_path / "in").glob("*.jpg")) == ["one.jpg", "three.jpg", "two.jpg"]
    (tmp_path / "in" / "one.jpg").unlink()
    assert not do(f'Convert all the png files in "{tmp_path / "in"}" to jpg')["ok"]
    assert not (tmp_path / "in" / "one.jpg").exists()                # one name taken: nothing is made


def test_pictures_into_a_pdf_in_their_order(tmp_path):
    for n in ("page10", "page2", "page1"):
        pic(tmp_path / "in" / f"{n}.png")
    got = do(f'Put the pictures in "{tmp_path / "in"}" into one PDF')
    assert got["ok"] and len(told_pages := pypdf.PdfReader(str(tmp_path / "in" / "in.pdf")).pages) == 3 and told_pages
    assert got["summary"].index("page1.png") < got["summary"].index("page2.png") < got["summary"].index("page10.png")


def test_pdfs_joined_taken_apart_and_turned(tmp_path):
    a, b = pdf(tmp_path / "a.pdf", "apples", "bread", "cedar"), pdf(tmp_path / "b.pdf", "dunes")
    x = tmp_path / "x.pdf"
    assert do(f'Merge "{a}" and "{b}" into "{x}"')["ok"] and told(x) == ["apples", "bread", "cedar", "dunes"]
    assert do(f'Save pages 2 to 3 of "{a}"')["ok"] and told(tmp_path / "a-pages-2to3.pdf") == ["bread", "cedar"]
    assert do(f'Remove page 2 from "{a}"')["ok"] and told(tmp_path / "a-without-2.pdf") == ["apples", "cedar"]
    got = do(f'Take the last page out of "{a}"')
    assert got["ok"] and told(tmp_path / "a-pages-3.pdf") == ["cedar"]
    assert do(f'Split "{a}" into one PDF per page')["ok"]
    assert [told(p) for p in sorted((tmp_path / "a pages").iterdir())] == [["apples"], ["bread"], ["cedar"]]
    assert do(f'Rotate page 2 of "{a}" to the right')["ok"]
    assert [p.rotation for p in pypdf.PdfReader(str(tmp_path / "a-turned.pdf")).pages] == [0, 90, 0]
    assert told(a) == ["apples", "bread", "cedar"]


@pytest.mark.parametrize("goal,why", [('Save page 9 of "{a}"', "only 3 pages"), ('Remove pages 1 to 3 from "{a}"', "nothing would be left"), ('Merge "{a}" and "{d}no.pdf" into "{d}x.pdf"', "no file"),
                                      ('Merge "{a}" and "{b}" into "{a2}"', "already there"), ('Split "{b}" into pages', "only one page"), ('Save page 1 of "{locked}"', "locked with a password")])
def test_what_cannot_be_done_is_said_and_makes_nothing(tmp_path, goal, why):
    import os
    a, b, a2, locked = pdf(tmp_path / "a.pdf", "x", "y", "z"), pdf(tmp_path / "b.pdf", "x"), pdf(tmp_path / "a2.pdf", "q"), tmp_path / "l.pdf"
    w = pypdf.PdfWriter()
    w.append(str(a))
    w.encrypt("secret", algorithm="RC4-128")
    w.write(str(locked))
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    got = do(goal.format(a=a, b=b, a2=a2, locked=locked, d=str(tmp_path) + os.sep))
    assert not got["ok"] and why in got["summary"], got
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_a_python_without_the_packages_hands_over_to_openfists_own(tmp_path):
    """The host's `python` is whatever is on the owner's PATH; OPENFIST_PYTHON names the one that has them."""
    import os
    a = pic(tmp_path / "a.png")
    script = tmp_path / "w.py"
    script.write_text(M.worker_script(M.parse(f'How big is "{a}"?')), encoding="utf-8")
    bare = [sys.executable, "-c", "import sys,runpy;sys.modules['PIL']=None;runpy.run_path(sys.argv[1],run_name='__main__')", str(script)]
    env = {k: v for k, v in os.environ.items() if not k.startswith("OPENFIST_")}
    assert "no Pillow" in subprocess.run(bare, capture_output=True, text=True, env=env, timeout=60).stdout
    assert '"size": [60, 40]' in subprocess.run(bare, capture_output=True, text=True, env={**env, "OPENFIST_PYTHON": sys.executable}, timeout=60).stdout


def test_the_worker_is_plain_text_the_hosts_guard_can_read():
    ask = M.parse(f"Convert {A} to a JPG")
    script = M.worker_script(ask)
    compile(script, "worker", "exec")
    assert script.isascii() and json.dumps(A)[1:-1].replace("\\", "\\\\") in script


# --------------------------------------------------------------------------------------------- by name, and its seams
def test_by_name():
    flow = N.compile_goal("Resize beachday.png to 800 pixels wide", TOOLS, "windows")
    assert flow and flow["workflow"] == N.WORKFLOW


def test_the_bench_holds_the_twelve():
    tasks = {t["id"]: t for t in json.loads((ROOT / "scripts" / "bench" / "tasks.json").read_text(encoding="utf-8"))["tasks"]}
    mine = [t for i, t in tasks.items() if i.startswith(("files.pic_", "files.pdf_"))]
    assert len(mine) == 12 and not [c for t in mine for c in t["checks"] if c["type"] not in task_gen.CHECK_VOCAB]
    for t in mine:
        assert M.parse(t["goal"].replace("{bench_dir}", "C:\\b")), t["goal"]


def test_wired_in():
    src = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "own_media.STEP: own_media.run_step" in src and "own_media.compile_goal(_route_goal" in src and "own_media.taken_short(wf, _route_goal" in src


def test_a_bare_name_for_the_new_file_stands_beside_the_first():
    flow = N.compile_goal(f"Resize {A} to 800 pixels wide and save it as small.png", TOOLS, "windows")
    host = Host()
    got = asyncio.run(N.run_step(flow["steps"][0], flow, run_id="1", ports=host))
    assert [c[0] for c in host.calls] == ["run_script"] and "small.png" in host.calls[0][1]["script"], got
    assert "C:\\\\\\\\u\\\\\\\\small.png" in host.calls[0][1]["script"]


def test_a_photo_told_by_its_words():
    assert N.compile_goal("When was the beach picnic photo taken?", TOOLS, "windows")
    assert N.compile_goal("Make the photo smaller", TOOLS, "windows") is None


def test_every_script_of_his_files_tells_the_host_how_long_it_may_take():
    """The host ends a script after 30 s by default: a big zip or a long Word file stopped there."""
    import own_docs as D
    import own_files as F
    host = Host()

    async def seen(tool, args, timeout_seconds):
        host.calls.append((tool, args))
        return {"ok": True, "result": {"ok": True, "stdout": "x"}}
    host.execute_tool = seen
    asyncio.run(F._zip({"folder": "C:\\u\\in", "to": "C:\\u\\x.zip"}, host))
    asyncio.run(D._script(host, "x", True, 900))
    asyncio.run(D._script(host, "x", True, 60))
    assert [a["timeout"] for _t, a in host.calls] == [300, 300, 60]


@pytest.mark.parametrize("goal", ["Rotate beachday.png to the left", "Crop beachday.png to a square", "Resize the beach photo", "Shrink beachday.png"])
def test_an_order_about_a_picture_is_no_small_talk(goal):
    import conversation_context as C
    assert not C.detect_conversational_goal(goal)


def test_the_file_whose_whole_name_he_said_comes_first():
    s = {"words": ["beach", "day"], "start": 0}
    rows = [{"path": f"C:\\u\\{n}", "name": n} for n in ("beach-day-small.jpg", "Beach_Day.jpg")]
    assert [x["path"] for x in N.matching(s, "", rows)] == ["C:\\u\\Beach_Day.jpg"]
    assert len(N.matching({**s, "words": ["beach"]}, "", rows)) == 2


def test_a_page_of_a_pdf_is_no_question_about_it():
    flow = N.compile_goal("Give me just page 2 of beachday.pdf", TOOLS, "windows")
    assert N._read("Give me just page 2 of C:\\u\\a.pdf", TOOLS, "windows")[0] == "media" and flow
    src = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert src.index("own_media.compile_goal(_route_goal") < src.index("own_docs.compile_goal(_route_goal")


@pytest.mark.parametrize("goal,want", [
    (f"Make a copy of {A} that is under 200 KB and call it {C_}", None), ("Make a smaller version of C:\\u\\story.jpg", None), ("Make summary.pdf smaller", None),
    ('Give me just page 2 of "C:\\u\\my letters\\a.pdf"', None),
    ("Write copy for our spring sale", "text"), ("Write a story about C:\\u\\a.png", "text"), ("Write a summary of C:\\u\\a.txt", "text"), ("Draft a reply to Ann", "text"),
])
def test_a_copy_of_a_file_is_no_text_to_write(goal, want):
    """Run 2485: the guard against unrequested acts refused the script, for "this request asks for text back"."""
    import deliverable
    assert deliverable.kind(goal) == want


def test_none_of_the_twelve_is_held_as_a_text():
    import deliverable
    for t in json.loads((ROOT / "scripts" / "bench" / "tasks.json").read_text(encoding="utf-8"))["tasks"]:
        if t["id"].startswith("files."):
            assert not deliverable.unrequested_act("run_script", {}, t["goal"].replace("{bench_dir}", "C:\\b")), t["goal"]
