"""10bg CAP4 N1 (REQUIREMENTS 11ge): everyday work on the files he names. On 2026-12-23 three of twelve everyday requests
passed: one question about his spreadsheet was searched for on the web, one request wrote over the file it was to read."""
import asyncio
import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))
sys.path.insert(0, str(ROOT / "host-control-agent"))
sys.path.insert(0, str(ROOT / "scripts" / "bench"))

import content_find  # noqa: E402
import fast_path_stage  # noqa: E402
import file_requests  # noqa: E402
import office_files  # noqa: E402
import own_files as O  # noqa: E402
import run_bench as RB  # noqa: E402
import table_ask as T  # noqa: E402

TOOLS = {"folder_scan", "file_move", "file_read", "file_create", "file_update", "run_script", "office_read", "office_write", "file_contains"}
BS = "\\"


class Host:
    """The host's tools over real files (tmp_path only), with the host's own refusals; every call is kept."""

    def __init__(self, replies=()):
        self.calls, self.replies, self.asked = [], list(replies), []

    async def chat_json(self, messages, schema):
        self.asked.append((messages, schema))
        return {"message": {"content": json.dumps(self.replies.pop(0))}}

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, args))
        try:
            return {"ok": True, "result": {"ok": True, **getattr(self, tool)(args)}}
        except FileNotFoundError:
            return {"ok": False, "result": {"detail": f"{tool} target does not exist"}}
        except FileExistsError:
            return {"ok": False, "result": {"detail": "file already exists; pass overwrite=true to replace it"}}

    def folder_scan(self, a):
        p = Path(a["folder"])
        if not p.is_dir():
            raise FileNotFoundError
        return {"folder": str(p), "truncated": False, "entries": [
            {"name": e.name, "path": str(e), "is_dir": e.is_dir(), "size": e.stat().st_size, "mtime": f"2026-01-0{min(9, len(e.name))}T00:00:00Z",
             "ext": e.suffix.lower().lstrip(".") if e.is_file() else ""} for e in sorted(p.iterdir())]}

    def file_move(self, a):
        src, dst = Path(a["src"]), Path(a["dst"])
        if dst.exists():
            raise FileExistsError
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return {"src": str(src), "dst": str(dst), "dst_exists": dst.exists(), "src_gone": not src.exists()}

    def file_read(self, a):
        return {"path": a["path"], "content": Path(a["path"]).read_text(encoding="utf-8")}

    def file_create(self, a):
        if Path(a["path"]).exists() and not a.get("overwrite"):
            raise FileExistsError
        Path(a["path"]).write_text(a["content"], encoding="utf-8")
        return {"path": a["path"]}

    def file_update(self, a):
        assert a["mode"] == "replace"
        Path(a["path"]).write_text(a["content"], encoding="utf-8")
        return {"path": a["path"]}

    def office_read(self, a):
        return office_files.read_office(Path(a["path"]))

    def office_write(self, a):
        if Path(a["path"]).exists():
            raise FileExistsError
        Path(a["path"]).write_bytes(office_files.xlsx_bytes(a["sheets"]))
        return {"path": a["path"]}

    def run_script(self, a):
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", a["script"]] if a["language"] == "powershell" else ["bash", "-c", a["script"]]
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        return {"stdout": done.stdout, "stderr": done.stderr}


def do(goal, host):
    wf = O.compile_goal(goal, TOOLS, "Windows" if sys.platform == "win32" else "Linux")
    assert wf is not None, goal
    assert O.untouched(wf, goal) == []
    return asyncio.run(O.run_step(wf["steps"][0], wf, run_id="1", ports=host))


def make(folder, **files):
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name.replace("__", ".")).write_text(text, encoding="utf-8")
    return folder


def names(folder):
    return sorted(p.name for p in folder.iterdir())


# ----------------------------------------------------------------------------- the rule for every route
SHEET = r"D:\work\sales.xlsx"


@pytest.mark.parametrize("name", ["research.web", "llm.knowledge_synthesis"])
def test_what_is_in_his_file_is_never_asked_of_the_web_or_of_memory(name):
    goal = f"Which item has the highest amount in the spreadsheet {SHEET}, and how much is it?"
    wf = {"workflow": name, "inputs": {"question": goal}, "steps": [{"tool": "browser_navigate", "args": {"url": goal}}]}
    assert O.untouched(wf, goal) == [SHEET]
    assert O.untouched(wf, "which laptop has the highest rating?") == []


def test_a_route_that_does_not_touch_his_folder_is_passed_over():
    goal = r"What is the largest file in the folder D:\work\big?"
    home = {"workflow": "skill.largest_files", "inputs": {"goal": goal}, "steps": [{"tool": "run_script", "args": {"script": "Get-ChildItem -Path $HOME -Recurse"}}]}
    there = {"workflow": "skill.folder_size", "steps": [{"tool": "run_script", "args": {"script": "Get-ChildItem -LiteralPath 'd:/work/BIG'"}}]}
    assert O.untouched(home, goal) == [r"D:\work\big"] and O.untouched(there, goal) == []


def test_the_router_takes_the_work_when_a_route_is_passed_over():
    goal = r"What is the largest file in the folder D:\work\big?"
    trace = []
    ports = fast_path_stage.RoutePorts(compile_regex=lambda: {"workflow": "research.web", "steps": []}, uncovered=lambda wf: O.untouched(wf, goal),
                                       compile_clauses=lambda: O.compile_goal(goal, TOOLS, "Windows"))
    got = asyncio.run(fast_path_stage.route_workflow(ports, trace))
    assert got.workflow["workflow"] == O.WORKFLOW and got.lane == "clauses"
    assert trace[0]["action"] == "fast_path_partial" and trace[0]["undone"] == [r"D:\work\big"]


def test_main_asks_the_rule_of_every_route_and_the_net_of_every_call():
    main = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "uncovered=lambda wf: own_files.untouched(wf, _route_goal) or" in main and "own_files.compile_goal(_route_goal, host_tools_set, _host_platform) or" in main
    assert "own_files.STEP: own_files.run_step" in main
    door = main[main.index("async def runner_execute_tool("):]
    assert door.index("own_files.private_args(") < door.index("cache_key = ")


@pytest.mark.parametrize("url", [
    r"https://www.bing.com/search?q=highest+amount+in+the+spreadsheet+D%3A%5Cwork%5Csales.xlsx+how+much",
    r"https://html.duckduckgo.com/html/?q=highest+amount+in+%22D%3A%5Cmy+work%5Csales.xlsx%22",
    "https://www.google.com/search?q=what+is+in+%2Fhome%2Fsam%2Fsales.xlsx"])
def test_no_address_that_leaves_carries_a_path_of_this_pc(url):
    got = O.private_args({"session_id": "s", "url": url})
    assert "sales" not in got["url"] and "work" not in got["url"] and got["url"].startswith(url.split("?")[0]) and got["session_id"] == "s"


@pytest.mark.parametrize("url", ["https://www.bing.com/search?q=used+drum+kit&x=1", "http://192.168.1.9/view?path=D%3A%5Cwork%5Ca.txt", "http://openfist-search:8080/search?q=D%3A%5Ca%5Cb.txt",
                                 "https://example.com/a?next=/home", "file:///D:/work/a.html", "https://example.com/?u=https%3A%2F%2Fx.org%2Fhome%2Fa"])
def test_every_other_address_is_as_it_was(url):
    args = {"url": url}
    assert O.private_args(args) is args


# ----------------------------------------------------------------------------- a rule for one file takes no goal about several
def test_putting_two_files_together_never_writes_over_the_first():
    goal = r"Put the contents of D:\work\p1.txt and D:\work\p2.txt together, in that order, in D:\work\both.txt"
    assert file_requests.parse_host_file_crud_goal(goal) is None                              # run 1750 wrote p1.txt
    for g in (r"Read D:\work\a.txt and D:\work\b.txt", r"Create D:\work\c.txt from D:\work\a.txt"):
        assert file_requests.parse_host_file_crud_goal(g) is None, g


def test_a_path_inside_the_text_he_gives_is_text():
    flow = file_requests.parse_host_file_crud_goal(r"Create a file D:\work\a.txt containing the line: the log is in D:\logs\x.log")
    assert flow["path"] == r"D:\work\a.txt" and flow["initial_content"] == r"the log is in D:\logs\x.log"
    flow = file_requests.parse_host_file_crud_goal(r"Save this line to D:\work\a.txt, exactly as written: hello there")
    assert flow["initial_content"] == "hello there"


# ----------------------------------------------------------------------------- the words: whole or not at all
P = r"D:\work"


@pytest.mark.parametrize("goal,op", [
    (rf"Move all the PDF files in {P}\inbox into {P}\inbox\pdfs and leave the other files where they are", "move"),
    ("Move the pictures in my Downloads folder into a folder called Pics", "move"),
    (rf"please move every .log file in {P} to {P}\old", "move"),
    (rf"Rename every .txt file in {P}\trip so its name starts with 2026-", "rename"),
    (rf'Add "holiday-" to the front of the names of all the photos in {P}\trip', "rename"),
    (rf'Replace "IMG" with "Rome" in the names of the pictures in {P}\trip', "rename"),
    (rf"Combine {P}\a.txt, {P}\b.txt and {P}\c.txt into one file {P}\all.txt", "join"),
    (rf"In {P}\letter.txt change every March to April", "replace"),
    (rf'Replace "Mr. Bob" with "Mr. Rob" in {P}\letter.txt', "replace"),
    (rf"Zip the folder {P}\trip into {P}\trip.zip", "zip"),
    (rf"What is the largest file in the folder {P}\big?", "most"),
    ("What are the 5 newest PDFs in my Downloads folder?", "most"),
    (rf"Turn {P}\items.csv into an Excel spreadsheet at {P}\items.xlsx", "convert"),
    (rf"Convert {P}\items.xlsx to CSV", "convert"),
    (rf"How many rows in {P}\sales.xlsx have South as the Region?", "ask"),
    (rf"Open {P}\sales.csv and tell me the average Amount in March", "ask"),
])
def test_everyday_words_are_read(goal, op):
    assert (O.parse(goal) or {}).get("op") == op


@pytest.mark.parametrize("goal", [
    rf"Move all the PDF files in {P}\inbox into {P}\pdfs and email them to Bob",
    rf"Move the PDF files in {P}\inbox that are older than a year into {P}\pdfs",
    rf"Rename the files in {P}\trip to something sensible",
    rf"Rename every .txt file in {P}\trip so its name starts with the date it was made",
    rf"Combine {P}\a.docx and {P}\b.docx into {P}\c.docx",
    rf"Combine {P}\a.txt and {P}\b.txt into {P}\a.txt",
    rf"In {P}\letter.txt change every March to April and send it to Bob",
    rf"In {P}\main.py change every foo to bar",
    rf"Zip the folder {P}\trip",
    rf"What is the total Amount in {P}\sales.xlsx, and write it to {P}\out.txt?",
    rf"Make a chart of the amounts in {P}\sales.xlsx",
    "What is the largest file on my PC?", "Move the couch to the garage", "What is the total of the sales?",
    rf"Compare {P}\sales.xlsx with https://example.com/prices",
])
def test_words_left_over_are_the_planners(goal):
    assert O.parse(goal) is None


def test_it_compiles_only_with_the_tools_it_needs():
    goal = rf"Zip the folder {P}\trip into {P}\trip.zip"
    assert O.compile_goal(goal, TOOLS - {"run_script"}) is None and O.compile_goal(goal, TOOLS)["steps"][0]["tool"] == O.STEP


def test_which_file_in_a_folder_he_names_mentions_a_word():
    got = content_find.parse(r"Which file in the folder D:\work\notes mentions the boiler?")
    assert got["roots"] == [r"D:\work\notes"] and "boiler" in got["phrase"]
    assert content_find.parse("Which files in my Legal folder mention Acme?")["folder_hint"] == "legal"


# ----------------------------------------------------------------------------- the work, on real files
def test_moving_a_kind(tmp_path):
    box = make(tmp_path / "in", bill__pdf="a", plan__PDF="b", todo__txt="c")
    got = do(f"Move all the PDF files in {box} into {box / 'pdfs'} and leave the other files where they are", Host())
    assert got["ok"] and names(box) == ["pdfs", "todo.txt"] and names(box / "pdfs") == ["bill.pdf", "plan.PDF"]
    assert "Moved 2 files" in got["summary"] and "1 other file stayed" in got["summary"]


def test_a_move_that_would_meet_a_file_of_that_name_moves_nothing(tmp_path):
    box, to = make(tmp_path / "in", a__pdf="new", b__pdf="b"), make(tmp_path / "to", a__pdf="old")
    got = do(f"Move the pdf files in {box} to {to}", Host())
    assert names(box) == ["a.pdf", "b.pdf"] and (to / "a.pdf").read_text() == "old" and "Nothing was moved" in got["summary"]


def test_a_move_that_stops_says_how_far_it_got(tmp_path):
    box = make(tmp_path / "in", a__pdf="a", b__pdf="b")
    host = Host()
    real, host.file_move = host.file_move, lambda a: (_ for _ in ()).throw(FileNotFoundError()) if a["src"].endswith("b.pdf") else real(a)
    got = do(f"Move the pdf files in {box} to {tmp_path / 'to'}", host)
    assert got["ok"] and "Moved 1 file " in got["summary"] and "stopped at b.pdf" in got["summary"]      # said, never planned again


def test_renaming_many(tmp_path):
    trip = make(tmp_path / "trip", rome__txt="a", oslo__txt="b", map__png="c")
    got = do(f"Rename every .txt file in {trip} so its name starts with 2026-", Host())
    assert got["ok"] and names(trip) == ["2026-oslo.txt", "2026-rome.txt", "map.png"]
    assert "already" in do(f"Rename every .txt file in {trip} so its name starts with 2026-", Host())["summary"]
    do(f'Replace "2026-" with "trip " in the names of the .txt files in {trip}', Host())
    assert names(trip) == ["map.png", "trip oslo.txt", "trip rome.txt"]
    do(f"Rename the text files in {trip} so their names end with -old", Host())
    assert names(trip) == ["map.png", "trip oslo-old.txt", "trip rome-old.txt"]


def test_a_rename_onto_a_name_that_is_taken_renames_nothing(tmp_path):
    trip = make(tmp_path / "trip", a__txt="1", b__txt="2")
    (trip / "x-a.txt").write_text("3")
    host = Host()
    got = do(f"Rename the .txt files in {trip} so their names start with x-", host)
    assert "Nothing was renamed" in got["summary"] and names(trip) == ["a.txt", "b.txt", "x-a.txt"]
    assert not any(t == "file_move" for t, _ in host.calls)


def test_joining_files(tmp_path):
    make(tmp_path, p1__txt="first part", p2__txt="second part\n")
    goal = f"Put the contents of {tmp_path / 'p1.txt'} and {tmp_path / 'p2.txt'} together, in that order, in {tmp_path / 'both.txt'}"
    assert do(goal, Host())["ok"] and (tmp_path / "both.txt").read_text() == "first part\nsecond part\n"
    assert (tmp_path / "p1.txt").read_text() == "first part"
    (tmp_path / "both.txt").write_text("mine")
    assert "didn't write" in do(goal, Host())["summary"] and (tmp_path / "both.txt").read_text() == "mine"


def test_replacing_a_word(tmp_path):
    make(tmp_path, l__txt="We meet on 3 March.\nMarching on. The MARCH list, the March invoice.\n")
    got = do(f"In {tmp_path / 'l.txt'} change every March to April", Host())
    assert (tmp_path / "l.txt").read_text() == "We meet on 3 April.\nMarching on. The MARCH list, the April invoice.\n"
    assert "2 places" in got["summary"] and "1 place with other capitals was left alone" in got["summary"]
    host = Host()
    assert "nothing was changed" in do(f"In {tmp_path / 'l.txt'} change every July to June", host)["summary"]
    assert [t for t, _ in host.calls] == ["file_read"]


def test_zipping_a_folder(tmp_path):
    if sys.platform != "win32" and not (shutil.which("zip") and shutil.which("unzip")):
        pytest.skip("no zip here")
    trip = make(tmp_path / "it's a trip", rome__txt="a", oslo__txt="b")
    make(trip / "sub", x__txt="c")
    goal = f'Zip the folder "{trip}" into "{tmp_path / "trip.zip"}"'
    got = do(goal, Host())
    assert got["ok"] and "3 files" in got["summary"], got
    with zipfile.ZipFile(tmp_path / "trip.zip") as z:
        assert len([n for n in z.namelist() if not n.endswith("/")]) == 3
    assert "already there" in do(goal, Host())["summary"]
    host = Host()
    assert "inside the folder" in do(f'Zip the folder "{trip}" into "{trip / "t.zip"}"', host)["summary"] and not host.calls


def test_the_largest_and_the_newest(tmp_path):
    big = make(tmp_path / "big", one__log="x" * 300, two__log="x" * 9000, three__log="x" * 1200, a__txt="x" * 99999)
    (big / "deep").mkdir()
    got = do(f"What is the largest log file in the folder {big}?", Host())
    assert "**two.log**: 8.8 KB" in got["summary"] and "Not looked into: its 1 folder" in got["summary"]
    assert [n for n in re.findall(r"\*\*(\S+)\*\*", do(f"Show me the two smallest files in {big}", Host())["summary"])] == ["one.log", "three.log"]


def test_a_csv_as_a_spreadsheet_and_back(tmp_path):
    make(tmp_path, items__csv='Item,Price,Code\nRope,12.5,0042\n"Tape, wide",3,7\n')
    assert do(f"Turn {tmp_path / 'items.csv'} into an Excel spreadsheet at {tmp_path / 'items.xlsx'}", Host())["ok"]
    read = office_files.read_office(tmp_path / "items.xlsx")
    assert "Tape, wide\t3\t7" in read["text"] and "Rope\t12.5\t0042" in read["text"]
    assert [c["sum"] for c in read["columns"] if c["column"] == "Price"] == [15.5]                      # numbers, not text
    assert do(f"Convert {tmp_path / 'items.xlsx'} to CSV at {tmp_path / 'again.csv'}", Host())["ok"]
    assert T.csv_lines((tmp_path / "again.csv").read_text()) == T.csv_lines((tmp_path / "items.csv").read_text())


# ----------------------------------------------------------------------------- a question about a table
SALES = [["Date", "Region", "Item", "Amount"], ["2026-01-04", "North", "Desk", 210.5], ["2026-01-09", "South", "Lamp", 45], ["2026-02-02", "North", "Chair", 89.25],
         ["2026-02-11", "East", "Desk", 199], ["2026-03-01", "South", "Shelf", 120.75], ["2026-03-15", "North", "Lamp", 40]]


@pytest.fixture
def sales(tmp_path):
    (tmp_path / "sales.xlsx").write_bytes(RB.xlsx_minimal(SALES))
    return tmp_path / "sales.xlsx"


def q(figure, column="", where=(), by="", fits=True):
    return {"fits": fits, "figure": figure, "column": column, "where": [dict(zip(("column", "op", "value"), w)) for w in where], "group_by": by}


@pytest.mark.parametrize("words,query,says", [
    ("What is the total Amount for the North region in {f}?", q("sum", "Amount", [("Region", "is", "north")]), ["**339.75**", "3 rows", "Region is north"]),
    ("Which item has the highest amount in the spreadsheet {f}, and how much is it?", q("max", "Amount"), ["**210.5**", "Item: Desk"]),
    ("How many rows in {f} have South as the Region?", q("count", "", [("Region", "is", "South")]), ["**2** rows", "of 6"]),
    ("Give me the total Amount per Region in {f}", q("sum", "Amount", by="Region"), ["- North: **339.75** (3 rows)", "- East: **199** (1 row)", "- South: **165.75**"]),
    ("What was the average amount in February 2026 in {f}?", q("average", "Amount", [("Date", "at_least", "2026-02-01"), ("Date", "at_most", "2026-02-28")]), ["**144.125**", "2 rows"]),
    ("List the rows in {f} with an amount over 150", q("rows", "", [("Amount", "more_than", "150")]), ["2 rows", "| 2026-02-11 | East | Desk | 199 |"]),
    ("What is the total Amount for the West region in {f}?", q("sum", "Amount", [("Region", "is", "West")]), ["**None** of the 6 rows"]),
])
def test_the_figure_is_worked_out_from_the_cells(sales, words, query, says):
    got = do(words.format(f=sales), Host([query]))
    assert got["ok"], got
    for s in says:
        assert s in got["summary"], got["summary"]


def test_a_reading_that_leaves_out_what_he_said_is_asked_again_then_given_up(sales):
    goal = f"What is the total Amount for the North region in {sales}?"
    host = Host([q("sum", "Amount"), q("sum", "Amount", [("Region", "is", "North")])])
    assert "**339.75**" in do(goal, host)["summary"] and "'North'" in host.asked[1][0][-1]["content"]
    got = do(goal, Host([q("sum", "Amount"), q("sum", "Amount")]))
    assert not got["ok"] and "840" not in got["summary"] and "704.5" not in got["summary"]


def test_a_reading_that_makes_something_up_is_not_worked_out(sales):
    goal = f"What is the total Amount in {sales} for the good customers?"
    made_up = q("sum", "Amount", [("Region", "is", "Good regions")])
    assert not do(goal, Host([made_up, made_up]))["ok"]
    assert not do(goal, Host([q("sum", "Region"), q("sum", "Region")]))["ok"]
    assert not do(goal, Host([q("sum", "Amount", fits=False)]))["ok"]


def test_the_model_sees_the_columns_never_the_path_and_can_name_no_other_column(sales):
    host = Host([q("count")])
    do(f"How many rows are there in {sales}?", host)
    messages, schema = host.asked[0]
    assert str(sales) not in json.dumps(messages) and '"Region" (text, 3 different)' in messages[1]["content"]
    assert schema["properties"]["column"]["enum"] == ["", "Amount"] and schema["properties"]["group_by"]["enum"] == ["", "Date", "Region", "Item", "Amount"]


def test_a_total_row_is_not_counted_and_a_sheet_read_wrong_is_not_answered(tmp_path):
    f = tmp_path / "t.xlsx"
    f.write_bytes(RB.xlsx_minimal([["Budget 2026"], ["Item", "Amount"], ["Rope", 2], ["Tape", 3], ["Total", 5]]))
    assert "**3**" in do(f"What is the highest amount in {f}?", Host([q("max", "Amount")]))["summary"]
    host = Host([q("max", "Amount")])
    host.office_read = lambda a: {**office_files.read_office(Path(a["path"])), "text": "## Sheet1\nItem\tAmount\nRope\t2"}
    got = do(f"What is the highest amount in {f}?", host)
    assert not got["ok"] and not host.asked


def test_a_csv_with_money_in_it(tmp_path):
    make(tmp_path, s__csv='Who;Paid\nAnn;$1,200.50\nBob;(45.00)\nAnn;12\n')
    got = do(f"How much did Ann pay in {tmp_path / 's.csv'}?", Host([q("sum", "Paid", [("Who", "is", "Ann")])]))
    assert "**1212.5**" in got["summary"]
    assert [str(T.money(x)) for x in ("(45.00)", "0042", "2026-01-04", "", "555-1234", "-3", "€9")] == ["-45.00", "None", "None", "None", "None", "-3", "9"]


def _table():
    return T.table_of([[str(c) for c in row] for row in SALES], T.cell_number)


@pytest.mark.parametrize("words,read,done", [
    ("How many sales were over 100 in this table", q("count", "", [("Amount", "at_least", "100")]), q("count", "", [("Amount", "more_than", "100")])),
    ("How many sales were at least $100 in this table", q("count", "", [("Amount", "more_than", "100")]), q("count", "", [("Amount", "at_least", "100")])),
    ("Which region sold the most", q("max", "Amount", by="Region"), q("sum", "Amount", by="Region")),
    ("Which item has the highest amount", q("max", "Amount", by="Item"), q("max", "Amount")),
    ("The highest amount per item", q("max", "Amount", by="Item"), q("max", "Amount", by="Item")),
    ("What was the total amount in the North", q("sum", "Amount", [("Region", "is", "North")], by="Date"), q("sum", "Amount", [("Region", "is", "North")])),
])
def test_what_his_words_decide_is_not_left_to_the_reading(words, read, done):
    assert T.settled(_table(), read, words) == done


@pytest.mark.parametrize("words", ["What percentage of the total came from the North in @", "What is the median Amount in @", "How many different items are in @", "What is the difference between North and South in @",
                                   "How much did sales grow from January to February in @", "Why did the North sell more in @"])
def test_a_question_one_query_cannot_answer_is_not_taken(words):
    assert not T.is_question(words) and T.is_question("On which date was the Shelf sold in @")


def test_the_question_the_model_reads_is_a_whole_sentence(sales):
    """With the path cut out ("... for the North region in") the model took it for unfinished: 3 of 15 read right, then 15 of 15."""
    host = Host([q("sum", "Amount", [("Region", "is", "North")])])
    do(f"What is the total Amount for the North region in {sales}?", host)
    messages, schema = host.asked[0]
    assert messages[1]["content"].endswith("The question: What is the total Amount for the North region in this table")
    assert list(schema["properties"])[-1] == "fits"                                          # asked first, it was a guess


# ----------------------------------------------------------------------------- shipped and measured
def test_the_image_has_the_modules_and_the_bench_has_the_tasks():
    docker = (ROOT / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY own_files.py" in docker and "COPY table_ask.py" in docker
    import self_improve
    import task_gen
    tasks = [t for t in json.loads((ROOT / "scripts/bench/tasks.json").read_text(encoding="utf-8"))["tasks"] if t["id"].startswith("files.own_")]
    assert len(tasks) == 12
    for t in tasks:
        assert task_gen.validate_task(t) == [] and task_gen.harmless_problems(t) == [], t["id"]
        goal = RB.sub(t["goal"], Path(r"D:\bench\x"))
        assert O.parse(goal) or content_find.parse(goal), goal
    assert "files.*" in self_improve.BENCH_HANDS_OFF
