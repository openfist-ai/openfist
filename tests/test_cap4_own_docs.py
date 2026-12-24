"""10bg CAP4 N2 (REQUIREMENTS 11ge): questions about a document he names, dates, and more work on a folder."""
import asyncio
import base64
import json
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))
sys.path.insert(0, str(ROOT / "host-control-agent"))
sys.path.insert(0, str(ROOT / "scripts" / "bench"))

import date_sums as S  # noqa: E402
import office_files  # noqa: E402
import own_docs as D  # noqa: E402
import own_files as F  # noqa: E402
import run_bench as RB  # noqa: E402

TOOLS = {"folder_scan", "file_move", "file_fetch", "run_script", "office_read"}
DOC, PDF, TXT, DIR = r"D:\work\lease.docx", r"D:\work\bill.pdf", r"D:\work\notes.txt", r"D:\work\pics"


class Host:
    """The host's tools over real files (tmp_path only). `replies`: what the model says, in turn; asked for more, it fails."""

    def __init__(self, replies=(), script=None):
        self.calls, self.replies, self.asked, self.script = [], list(replies), [], script

    async def chat_json(self, messages, schema):
        self.asked.append(messages[-1]["content"])
        return {"message": {"content": json.dumps(self.replies.pop(0))}}

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, args))
        try:
            return {"ok": True, "result": {"ok": True, **getattr(self, tool)(args)}}
        except (FileNotFoundError, FileExistsError) as exc:
            return {"ok": False, "result": {"detail": str(exc) or "refused"}}

    def file_fetch(self, a):
        return {"content_base64": base64.b64encode(Path(a["path"]).read_bytes()).decode()}

    def office_read(self, a):
        return office_files.read_office(Path(a["path"]))

    def folder_scan(self, a):
        p = Path(a["folder"])
        if not p.is_dir():
            raise FileNotFoundError("no such folder")
        return {"folder": str(p), "truncated": False, "entries": [{"name": e.name, "path": str(e), "is_dir": e.is_dir(), "size": e.stat().st_size,
                "ext": e.suffix.lower().lstrip(".") if e.is_file() else ""} for e in sorted(p.iterdir())]}

    def file_move(self, a):
        src, dst = Path(a["src"]), Path(a["dst"])
        if dst.exists():
            raise FileExistsError("already exists")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return {"dst_exists": dst.exists(), "src_gone": not src.exists()}

    def run_script(self, a):
        if self.script is not None:
            return {"stdout": self.script(a["script"])}
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", a["script"]] if a["language"] == "powershell" else ["bash", "-c", a["script"]]
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
        return {"stdout": done.stdout, "stderr": done.stderr}


def do(goal, host):
    wf = D.compile_goal(goal, TOOLS, "Windows" if sys.platform == "win32" else "Linux")
    assert wf is not None, goal
    assert F.untouched(wf, goal) == []
    return asyncio.run(D.run_step(wf["steps"][0], wf, run_id="1", ports=host))


# ----------------------------------------------------------------------------- his words
@pytest.mark.parametrize("goal, op", [
    (f"When does the lease in {DOC} end?", "answer"), (f"What does {DOC} say about pets?", "answer"),
    (f"According to {TXT}, what day is the trash picked up?", "answer"), (f"Open {PDF} and tell me who sent it", "answer"),
    (f"Can you tell me how much the deposit is in {DOC}?", "answer"), (f"In {DOC}, who pays for the boiler?", "answer"),
    (f"Who has to write to the council in {DOC}?", "answer"), (f"In {DOC}, who may open the safe and when?", "answer"), (f"Does {DOC} say who will print the flyers?", "answer"),
    (f"Summarize {DOC} in three sentences", "summary"), (f"Give me a short summary of the document {PDF}", "summary"), (f"What is {DOC} about?", "summary"),
    (f"How many words are there in {TXT}?", "count"), (f"How many pages does {PDF} have?", "count"), (f"Count the lines in {TXT}", "count"),
    (f"List all the email addresses in {TXT}", "pull"), (f"Find every link in {DOC}", "pull"),
    (f"What is the difference between {TXT} and {DOC}?", "differ"), (f"Compare {TXT} with {PDF}", "differ"), (f"Are {TXT} and {DOC} the same?", "differ"),
    (f"What changed between {TXT} and {DOC}?", "differ"),
    (f"Are there any duplicate files in the folder {DIR}?", "twins"), (f"Find duplicate photos in {DIR}", "twins"), ("Do I have any duplicate files in my Downloads folder?", "twins"),
    (f"Sort the files in {DIR} into subfolders by type", "sort"), ("Organize my Downloads folder by file type", "sort"), (f"Sort {DIR} by kind", "sort"),
    (f"Save {DOC} as a PDF", "pdf"), (f"Convert {DOC} to PDF", "pdf"), (f"Turn {DOC} into a pdf called {PDF}", "pdf"),
    (f"How big is the folder {DIR}?", "size"), (f"How much space does {DIR} take up?", "size"),
    (f"How many files are in {DIR}, counting its subfolders, and how much space do they take?", "size")])
def test_what_he_asks_is_read(goal, op):
    assert (D.parse(goal) or {}).get("op") == op


@pytest.mark.parametrize("goal", [
    f"Open {DOC}", f"Read {DOC} and email it to Bob", f"Summarize {DOC} and save it to {TXT}", f"Delete {DOC}", f"Translate {DOC} into French",
    f"What does {DOC} say about pets? Then delete it", f"What is the sum of the figures in {TXT}?", f"Find duplicate files in {DIR} and delete them",
    f"Sort {DIR} by date", f"Save {DOC} as a PDF and send it to Ellen", f"Add a line to {TXT}", f"How many pages does {DOC} have?",
    f"Compare {TXT} with https://example.com/a", "What is the difference between a loan and a lease?", f"Replace the words in {TXT}", f"Save {TXT} as {DOC}",
    f"How do I convert {DOC} to text?", f"What does {DOC} say about pets, and email it to Bob", f"When does {DOC} end? Put it in my calendar", f"Should I delete {DOC}?",
    f"Sort the lines in {TXT} by type", f"Is {DOC} open in Word? If so, close it"])
def test_what_is_more_or_other_than_that_is_the_planners(goal):
    assert D.parse(goal) is None


@pytest.mark.parametrize("goal", [f"Open {TXT} and tell me what is written in it", f"What does {DOC} say?", f"What is in {DOC}?", f"Show me {DOC}", f"What's in the file {TXT}?",
                                  f"Open {TXT} and tell me what it says", f"Read {TXT} and show me its contents"])
def test_reading_it_out_stays_a_read(goal):
    assert D.parse(goal) is None


def test_a_route_that_only_reads_it_out_does_not_answer_a_question_about_it():
    read = {"workflow": "everyday.office_read", "steps": [{"tool": "__everyday__", "args": {"path": DOC}}]}
    assert D.taken_short(read, f"Summarize {DOC}", TOOLS) == [DOC] and D.taken_short(read, f"What does {DOC} say?", TOOLS) == []
    assert D.taken_short({"workflow": "office.make"}, f"Save {DOC} as a PDF", TOOLS) == [DOC] and D.taken_short(read, f"Summarize {DOC}", set()) == []
    assert D.taken_short({"workflow": "skill.janitor"}, "Sort my Downloads folder by type", TOOLS) == []


# ----------------------------------------------------------------------------- an answer rests on the document
def doc(tmp_path, *lines, name="lease.docx"):
    p = tmp_path / name
    p.write_bytes(office_files.docx_bytes(list(lines)) if name.endswith("docx") else RB.pdf_minimal(list(lines)) if name.endswith("pdf") else "\n".join(lines).encode())
    return p


END = "The term ends on 31 August 2027 unless it is renewed."


def test_the_answer_shows_the_words_it_rests_on(tmp_path):
    p = doc(tmp_path, "Lease", END)
    out = do(f"When does the lease in {p} end?", Host([{"in_document": True, "quote": END, "answer": "On 31 August 2027."}]))
    assert out["ok"] and out["summary"].startswith("On 31 August 2027.") and "> " + END in out["summary"]


def test_a_quote_that_is_not_in_the_document_is_asked_for_once_more_and_then_not_believed(tmp_path):
    p = doc(tmp_path, "Lease", END)
    made_up = {"in_document": True, "quote": "Pets are not allowed.", "answer": "No pets."}
    host = Host([made_up, made_up])
    out = do(f"What does {p} say about pets?", host)
    assert len(host.asked) == 2 and "does not say" in out["summary"] and "No pets" not in out["summary"]


def test_a_figure_that_is_nowhere_in_the_document_gives_way_to_its_own_words(tmp_path):
    p = doc(tmp_path, "The rent is 1,150 a month.", name="lease.pdf")
    out = do(f"What does {p} say the rent is?", Host([{"in_document": True, "quote": "The rent is 1,150 a month.", "answer": "13,800 a year."}]))
    assert "13,800" not in out["summary"] and "The rent is 1,150 a month." in out["summary"]
    assert D.strange_figures("1150 on 3 March", "1,150 on 03 March") == [] and D.strange_figures("12.50", "12.60") == ["12.50"]


def test_a_long_document_is_read_to_its_end_the_likeliest_part_first(tmp_path):
    filler = [f"Clause {i}: the parties keep to what was agreed here." for i in range(900)]
    p = doc(tmp_path, *filler, "The heron clause: feed it at dawn.", name="long.txt")
    parts = D.parts_of(p.read_text())
    assert len(parts) > 2 and all(len(x) <= D.PART for x in parts) and all(ln in "\n".join(parts) for ln in filler)
    host = Host([{"in_document": True, "quote": "feed it at dawn", "answer": "At dawn."}])
    assert do(f"When does {p} say to feed the heron?", host)["summary"].startswith("At dawn.")
    assert "heron clause" in host.asked[0]
    nothing = Host([{"in_document": False, "quote": "", "answer": ""}] * len(parts))
    assert "does not say" in do(f"What does {p} say about dragons?", nothing)["summary"] and len(nothing.asked) == len(parts)


def test_a_summary_with_a_made_up_figure_is_asked_for_again(tmp_path):
    p = doc(tmp_path, "The boiler repair costs 2,400.")
    host = Host([{"summary": "The repair costs 2,900."}, {"summary": "The repair costs 2,400."}])
    assert do(f"Summarize {p}", host)["summary"] == "The repair costs 2,400." and "2900" in host.asked[1]


def test_a_missing_file_and_a_scan_are_said(tmp_path):
    assert not do(f"When does {tmp_path / 'none.docx'} end?", Host())["ok"]
    out = do(f"What does {doc(tmp_path, name='scan.pdf')} say about rent?", Host())
    assert not out["ok"] and "scan" in out["summary"]


# ----------------------------------------------------------------------------- code counts
def test_counting_and_addresses_take_no_model(tmp_path):
    p = doc(tmp_path, "Ann: ann@example.com, Bo bo.b@example.org.", "ANN@example.com again", name="c.txt")
    assert "**6 words**" in do(f"How many words are in {p}?", Host())["summary"]
    out = do(f"List the email addresses in {p}", Host())
    assert out["public"]["found"] == 2 and "bo.b@example.org" in out["summary"] and "org." not in out["summary"]
    assert "**1 page**" in do(f"How many pages does {doc(tmp_path, 'x', name='one.pdf')} have?", Host())["summary"]


def test_differences_are_the_lines_that_differ(tmp_path):
    a, b = doc(tmp_path, "Same", "Worktop: 640", "Gone", "Tail", name="a.txt"), doc(tmp_path, "Same", "Worktop: 715", "Tail", "New", name="b.docx")
    said = do(f"What is the difference between {a} and {b}?", Host())["summary"]
    assert "640" in said and "715" in said and 'first: "Gone"' in said and 'second: "New"' in said and "Same" not in said and "Tail" not in said
    assert "say the same" in do(f"Compare {a} and {doc(tmp_path, 'Same', 'Worktop:  640', 'Gone', 'Tail', name='c.txt')}", Host())["summary"]


# ----------------------------------------------------------------------------- folders
def fill(folder, **files):
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name.replace("__", ".")).write_text(text)
    return folder


def test_duplicates_are_told_by_content_and_nothing_is_deleted(tmp_path):
    d = fill(tmp_path / "it's here", a__txt="same", c__txt="else", e__txt="")
    fill(d / "deep", b__txt="same", f__txt="")
    out = do(f'Are there any duplicate files in "{d}"?', Host())
    assert out["public"]["groups"] == 1 and "a.txt" in out["summary"] and "b.txt" in out["summary"] and "c.txt" not in out["summary"]
    assert len([p for p in d.rglob("*") if p.is_file()]) == 5
    assert out["public"]["spare"] == 4 and do(f"Find duplicate pdf files in {tmp_path}", Host())["public"]["groups"] == 0


def test_the_size_of_a_folder_counts_its_subfolders(tmp_path):
    d = fill(tmp_path / "s", a__txt="x" * 1000)
    fill(d / "deep", b__txt="y" * 48)
    out = do(f"How much space does {d} take?", Host())
    assert out["public"] == {"files": 2, "bytes": 1048}
    assert "no folder" in do(f"How big is {tmp_path / 'none'}?", Host())["summary"]


def test_sorting_moves_files_by_kind_and_leaves_shortcuts(tmp_path):
    d = fill(tmp_path / "mess", a__pdf="1", b__jpg="2", c__txt="3", d__lnk="4", desktop__ini="5", e__zzz="6")
    out = do(f"Sort {d} by type", Host())
    assert out["public"]["moved"] == 4 and (d / "PDFs" / "a.pdf").exists() and (d / "Pictures" / "b.jpg").exists() and (d / "ZZZ files" / "e.zzz").exists()
    assert (d / "d.lnk").exists() and (d / "desktop.ini").exists()


def test_sorting_writes_over_nothing_and_checks_before_the_first_move(tmp_path):
    d = fill(tmp_path / "mess", a__pdf="new", b__jpg="2")
    fill(d / "PDFs", a__pdf="old")
    host = Host()
    assert do(f"Sort {d} by type", host)["public"]["moved"] == 0
    assert not [c for c in host.calls if c[0] == "file_move"] and (d / "PDFs" / "a.pdf").read_text() == "old" and (d / "b.jpg").exists()


def test_a_pdf_is_read_back_before_it_is_said(tmp_path):
    src = doc(tmp_path, "The heron is back on the pond.")

    def made(text):
        def script(_s):
            (tmp_path / "lease.pdf").write_bytes(RB.pdf_minimal([text]))
            return "made 900 bytes"
        return script
    assert do(f"Save {src} as a PDF", Host(script=made("The heron is back on the pond.")))["ok"]
    assert not do(f"Save {src} as a PDF", Host(script=made("")))["ok"]
    assert "write over nothing" in do(f"Save {src} as a PDF", Host(script=lambda s: "already there"))["summary"]
    script = D.pdf_script(r"D:\it's\a.docx", r"D:\it's\a.pdf", True)
    assert "D:\\it''s\\a.docx" in script and script.index("'already there'") < script.index("Word.Application") and "$false, $true, $false" in script
    assert "$doc.Close([ref]0)" in script and "$w.Quit([ref]0)" in script and "Quit(0)" not in script      # or a hidden Word stays (run 1817)
    assert D.compile_goal(f"Save {src} as a PDF", TOOLS)["terminal"] is True                              # a failure is said, never handed to typing


# ----------------------------------------------------------------------------- dates
NOW = date(2026, 12, 23)


@pytest.mark.parametrize("goal, has", [
    ("How many days are there from 3 March 2027 to 19 June 2027?", "**108 days**"), ("how many days between March 3rd, 2027 and 2027-06-19", "**108 days**"),
    ("How many days until 14 August?", "**234 days**"), ("How many weeks until 1 January?", "**1 week and 2 days**"), ("how long until Christmas", "**2 days**"),
    ("How many days since 1 December 2026?", "**22 days**"), ("What day of the week is 14 August 2027?", "Saturday, 14 August 2027"),
    ("What day is Christmas?", "Friday, 25 December 2026"), ("What date is 90 days from today?", "Tuesday, 23 March 2027"), ("how many days from 28 February 2028 to 1 March 2028", "**2 days**"),
    ("How many days are there from 20 December to 5 January?", "**16 days**"), ("How many days until 1 May 2026?", "has passed")])
def test_dates_are_worked_out_by_the_calendar(goal, has):
    assert has in (S.answer(goal, NOW) or "")


@pytest.mark.parametrize("goal", ["How many days from 3/4/2027 to 5/6/2027?", "How many days until 31 June 2027?", "How many days until my birthday?", "What day is it?",
                                  "How many days until 3 May 2027, and remind me then", "What day is the meeting on 3 May 2027?", "how long until dinner"])
def test_what_the_calendar_does_not_settle_is_not_guessed(goal):
    assert S.compile_goal(goal) is None and S.answer(goal, NOW) is None


# ----------------------------------------------------------------------------- it is wired, and the bench can score it
def test_the_service_has_both():
    main = (ROOT / "openfist-service/openfist_main.py").read_text(encoding="utf-8")
    assert "own_docs.compile_goal(_route_goal, host_tools_set, _host_platform)" in main and "own_docs.STEP: own_docs.run_step" in main
    owner = main[main.index("def compile_owner_workflow("):]
    assert "date_sums.compile_goal(_og)" in owner[:owner.index("\ndef ")]        # before the documents lane, which searched his files for it (run 1833)
    assert "date_sums.STEP: date_sums.run_step" in main
    docker = (ROOT / "openfist-service/Dockerfile").read_text(encoding="utf-8")
    assert "COPY own_docs.py" in docker and "COPY date_sums.py" in docker


def test_every_new_bench_row_is_taken_by_code():
    tasks = json.loads((ROOT / "scripts/bench/tasks.json").read_text(encoding="utf-8"))["tasks"]
    mine = [t for t in tasks if t["id"].startswith("files.doc_") or t["id"] == "info.days_between"]
    assert len(mine) == 12
    for t in mine:
        goal = t["goal"].replace("{bench_dir}", r"D:\bench")
        assert D.parse(goal) or S.answer(goal, NOW), t["id"]


def test_the_bench_checks_can_fail(tmp_path):
    (tmp_path / "m" / "PDFs").mkdir(parents=True)
    (tmp_path / "m" / "a.pdf").write_bytes(RB.pdf_minimal(["one (two)"]))
    under = {"type": "file_under", "folder": "{bench_dir}/m", "name": "a.pdf"}
    says = {"type": "pdf_text_contains", "path": "{bench_dir}/m/a.pdf", "text": "one (two)"}
    assert not RB.run_check(under, tmp_path, {})[0] and RB.run_check(says, tmp_path, {})[0] and not RB.run_check({**says, "text": "three"}, tmp_path, {})[0]
    shutil.move(str(tmp_path / "m" / "a.pdf"), str(tmp_path / "m" / "PDFs" / "a.pdf"))
    assert RB.run_check(under, tmp_path, {})[0]
    lacks = {"type": "final_response_lacks", "pattern": "hills"}
    assert RB.run_check(lacks, tmp_path, {"final_response": "beach"})[0] and not RB.run_check(lacks, tmp_path, {"final_response": "Hills"})[0]
