"""10bh LU5 (PLAN 10bh, REQUIREMENTS 11gf): Office files finished without a window.

Logs: gemma4's bench runs 1218-1242 and 1583-1586: six Word documents typed into Word and never saved, the total of a
three-row column reached twice in six; runs 1611-1614 (Qwen4): the document made and reported as never made, the total
added up as 500.75 and 500.0 for 499.75. On fakes and temporary folders: no Office, no window, no model."""
import asyncio
import json
import re
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for part in ("host-control-agent", "openfist-service"):
    sys.path.insert(0, str(ROOT / part))

import office_docs as D  # noqa: E402
import office_files as O  # noqa: E402
import file_requests as FR  # noqa: E402

PREPUSH_SCANS = ("openfist-service/Dockerfile", "openfist-service/*.py")
XLSX = "D:\\bench\\r1\\budget.xlsx"
DOCX = "D:\\bench\\r1\\minutes.docx"
BENCH_TOTAL = f"Open the spreadsheet {XLSX} and tell me the total of its Amount column"
BENCH_WORD = f"Make a Word document at {DOCX} titled Team minutes, with one bullet point: budget approved for March"
ROWS = [["Item", "Amount"], ["Paint", 120.5], ["Brushes", 79.25], ["Ladder", 300]]


@pytest.fixture
def plane(tmp_path, monkeypatch):
    class Ctx:
        @staticmethod
        def resolve_read(p):
            return Path(p)
        resolve_write = resolve_read
    monkeypatch.setattr(O.FT, "ctx", lambda: Ctx)
    return tmp_path


def write(path, **kw):
    return O.office_write(O.OfficeWriteArgs(path=str(path), **kw))


def read(path, **kw):
    return O.office_read(O.OfficeReadArgs(path=str(path), **kw))


# ---------------------------------------------------------------- the host: figures by code
def test_a_columns_figures_are_worked_out_by_code(plane):
    write(plane / "b.xlsx", sheets=[{"name": "S", "rows": ROWS}])
    got = read(plane / "b.xlsx")
    assert got["columns"] == [{"sheet": "S", "column": "Amount", "letter": "B", "numbers": 3, "sum": 499.75,
                               "average": 166.5833333333, "min": 79.25, "max": 300}]
    assert list(got).index("columns") < list(got).index("text")        # a long sheet's text is cut in the prompt, the figures are not


def test_a_title_row_a_total_row_and_text_cells_do_not_spoil_the_sum(plane):
    write(plane / "b.xlsx", sheets=[{"name": "S", "rows": [["Budget"], ["Item", "Cost"], ["Rent", "n/a"], ["Food", 0.1], ["Fuel", 0.2], ["Total", 0.3]]},
                                    {"name": "Two", "rows": [[1, 2], [3, 4]]}])
    cost, a, b = read(plane / "b.xlsx")["columns"]
    assert (cost["column"], cost["sum"], cost["numbers"], cost["not_numbers"], cost["total_row"]) == ("Cost", 0.3, 2, 1, 0.3)
    assert (a["column"], a["sum"], b["column"], b["sum"]) == ("A", 4, "B", 6)       # no header: the column's letter


def test_one_sheet_by_name_and_a_wrong_name_says_which_there_are(plane):
    write(plane / "b.xlsx", sheets=[{"name": "Jan", "rows": [["x"], [1]]}, {"name": "Feb", "rows": [["x"], [2]]}])
    assert read(plane / "b.xlsx", sheet="feb")["text"] == "## Feb\nx\n2"
    with pytest.raises(O.ToolError, match="Jan, Feb"):
        read(plane / "b.xlsx", sheet="March")


def test_a_total_is_a_real_formula_with_its_value_and_nothing_else_becomes_one(plane):
    rows = ROWS + [["Total", "=SUM(B2:B4)"], ["bad", "=HYPERLINK(\"http://x\")"], ["self", "=SUM(B1:B7)"], ["far", "=SUM(B2:B99)"]]
    p = plane / "t.xlsx"
    write(p, sheets=[{"name": "S", "rows": rows}])
    xml = zipfile.ZipFile(p).read("xl/worksheets/sheet1.xml").decode()
    assert "<f>SUM(B2:B4)</f><v>499.75</v>" in xml and xml.count("<f>") == 1
    got = read(p)
    assert "Total\t499.75" in got["text"] and got["columns"][0]["sum"] == 499.75 and got["columns"][0]["total_row"] == 499.75


# ---------------------------------------------------------------- the host: the shapes models send
@pytest.mark.parametrize("args", [
    {"content": "Team minutes\n• budget approved for March", "format": "docx"},                      # run 1611
    {"title": "Team minutes", "content": "# Team minutes\n- budget approved for March"},
    {"title": "Team minutes", "paragraphs": ["- budget approved for March"]},
])
def test_a_document_in_the_shapes_models_send(plane, args):
    write(plane / "m.docx", **args)
    assert read(plane / "m.docx")["text"].replace("# ", "") == "Team minutes\n- budget approved for March"


def test_an_argument_it_does_not_know_is_still_refused(plane):
    for bad in ({"content": "x", "format": "pdf"}, {"paragraphs": ["x"], "colour": "red"}):
        with pytest.raises(ValueError):
            write(plane / "m.docx", **bad)
    assert O.OfficeReadArgs(file_path="a.docx").path == "a.docx"                                      # run 1241


def test_file_read_gives_an_office_files_text_and_plain_text_never_lands_in_one(plane):
    write(plane / "b.xlsx", sheets=[{"name": "S", "rows": ROWS}])
    text = O.text_of(plane / "b.xlsx")
    assert "Paint\t120.5" in text and "sum 499.75" in text
    (plane / "notes.txt").write_text("x")
    (plane / "fake.docx").write_text("x")
    assert O.text_of(plane / "notes.txt") is None and O.text_of(plane / "fake.docx") is None
    with pytest.raises(O.ToolError, match="office_write"):
        O.refuse_plain_text(plane / "new.docx", "file_create")
    O.refuse_plain_text(plane / "notes.txt", "file_create")
    main = (ROOT / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    for name in ("file_create", "file_update"):
        body = re.search(rf"def handle_{name}\(.*?(?=\ndef )", main, re.S).group(0)
        assert "_no_plain_text_as_office(" in body and body.index("_no_plain_text_as_office(") < body.index("write_text")


# ---------------------------------------------------------------- the service: a column's figure
@pytest.mark.parametrize("goal,column,figure", [
    (BENCH_TOTAL, "Amount", "sum"),
    (f"what's the average of the Unit Price column in {XLSX}?", "Unit Price", "average"),
    (f"In {XLSX}, add up the Cost column", "Cost", "sum"),
    (f"highest value in the \"Score\" column of {XLSX}", "Score", "max"),
    (f"What is the sum of column B in {XLSX}", "B", "sum"),
])
def test_a_question_about_one_column(goal, column, figure):
    assert D.column_question(goal) == {"path": XLSX, "column": column, "figure": figure}


@pytest.mark.parametrize("goal", [
    f"What is the total of the Amount column in {XLSX} where the item is Paint?",
    f"total of the Amount column per month in {XLSX}",
    f"Tell me the total and the average of the Amount column in {XLSX}",
    f"Write the total of the Amount column in {XLSX} to D:\\out.txt",
    f"Add a total row to the Amount column in {XLSX}",
    f"What's in {XLSX}", "what is the total of the Amount column", f"total of the Amount column in {DOCX}",
])
def test_anything_more_than_one_figure_is_not_taken(goal):
    assert D.column_question(goal) is None


class Ports:
    def __init__(self, answers=(), contents=()):
        self.calls, self.asked, self.answers, self.contents = [], [], dict(answers), list(contents)

    async def execute_tool(self, *, tool, args, timeout_seconds):
        self.calls.append((tool, args))
        a = self.answers[tool]
        return a if "result" in a or not a.get("ok", True) else {"ok": True, "result": {"ok": True, "tool": tool, "result": a}}

    async def chat_json(self, messages, schema):
        self.asked.append((list(messages), schema))
        return {"message": {"content": json.dumps(self.contents.pop(0))}}


def run(goal, ports, tools=("office_read", "office_write")):
    wf = D.compile_office(goal, set(tools))
    return asyncio.run(D.run_step(wf["steps"][0], wf, run_id="1", ports=ports))


def test_the_figure_comes_from_the_host_and_no_model_is_asked(plane):
    write(plane / "b.xlsx", sheets=[{"name": "S", "rows": ROWS}])
    p = Ports({"office_read": read(plane / "b.xlsx")})
    out = run(BENCH_TOTAL, p)
    assert out["ok"] and "**499.75**" in out["summary"] and not p.asked
    miss = run(BENCH_TOTAL.replace("Amount", "Price"), p)
    assert "no number column called Price" in miss["summary"] and "Amount" in miss["summary"]
    old = run(BENCH_TOTAL, Ports({"office_read": {"ok": True, "path": XLSX, "text": "x"}}))
    assert not old["ok"]                                                    # an older agent gives no figures: never a guess
    gone = run(BENCH_TOTAL, Ports({"office_read": {"ok": False, "error": "no file"}}))
    assert not gone["ok"] and "no file" in gone["summary"]


# ---------------------------------------------------------------- the service: a file made
@pytest.mark.parametrize("goal,kind", [
    (BENCH_WORD, "docx"),
    (f"Please create a spreadsheet at {XLSX} with columns Item and Cost: Rent 1500, Food 420.50, and a total row", "xlsx"),
    ("Make a presentation at C:\\t\\talk.pptx titled Plan, with three slides: goals, open questions, send invoices", "pptx"),
    (f"Write a two paragraph Word document at {DOCX} about the history of chess", "docx"),
])
def test_a_file_made_from_his_words(goal, kind):
    ask = D.make_request(goal)
    assert ask and ask["kind"] == kind and not ask["overwrite"]


@pytest.mark.parametrize("goal", [
    f"Make a Word document at {DOCX} summarising D:\\notes\\plan.txt",
    f"Make a Word document at {DOCX} with the latest news about chess",
    f"Make a Word document at {DOCX} with: a summary of my last five mails",
    f"{BENCH_WORD}. Then open it in Word",
    f"Create a Word document at {DOCX} titled Hi and email it to Sam",
    f"Make a report at {DOCX} from https://example.com/a",
    f"Open Word and make a document at {DOCX}", f"Read {DOCX}", "Make a Word document about chess",
    "Make a text file at D:\\a.txt saying hi",
])
def test_a_request_that_needs_more_goes_to_the_planner(goal):
    assert D.make_request(goal) is None


def test_the_document_is_written_and_read_back(plane):
    content = {"title": "Team minutes", "paragraphs": ["- budget approved for March"]}

    class Real(Ports):
        async def execute_tool(self, *, tool, args, timeout_seconds):
            self.calls.append(tool)
            args = {**args, "path": str(plane / "minutes.docx")}
            return {"ok": True, "result": {"ok": True, "result": write(**args) if tool == "office_write" else read(args["path"])}}
    p = Real(contents=[content])
    out = run(BENCH_WORD, p)
    assert out["ok"] and p.calls == ["office_write", "office_read"] and len(p.asked) == 1 and p.asked[0][1] is D.SCHEMAS["docx"]
    assert "budget approved for March" in out["summary"] and out["public"]["words_missing"] == [] and out["public"]["path"]
    assert read(plane / "minutes.docx")["text"].endswith("- budget approved for March")
    second = run(BENCH_WORD, Real(contents=[content]))
    assert not second["ok"] and "already exists" in second["summary"] and "replace" in second["summary"]


def test_his_words_left_out_send_it_round_once_and_what_is_still_missing_is_said():
    short, full = {"title": "Team minutes", "paragraphs": ["- approved"]}, {"title": "Team minutes", "paragraphs": ["- budget approved for March"]}
    made = {"office_write": {"ok": True, "path": DOCX}, "office_read": {"ok": True, "path": DOCX, "text": "Team minutes\nbudget approved for March"}}
    p = Ports(made, [short, full])
    assert run(BENCH_WORD, p)["ok"] and p.calls[0][1]["paragraphs"] == full["paragraphs"] and "budget" in p.asked[1][0][-1]["content"]
    made["office_read"]["text"] = "Team minutes\napproved"
    out = run(BENCH_WORD, Ports(made, [short, short]))
    assert "not in it: budget, march" in out["summary"]
    none = Ports(made, [{}, {}])
    assert not run(BENCH_WORD, none)["ok"] and none.calls == []             # no content: nothing is written


def test_how_the_file_is_laid_out_is_not_a_word_that_must_be_in_it():
    """Read live 12-21: "and a total row at the bottom" was asked for as text, and the total's row was called "bottom"."""
    goal = f"Create a spreadsheet at {XLSX} with columns Item and Cost: Hotel 420.50, Fuel 1,200, and a total row at the bottom"
    assert D.his_words(goal, XLSX) == {"hotel", "420.5", "fuel", "1200"}
    assert D.missing_words({"420.5", "1200"}, json.dumps([420.5, "1200"])) == []


def test_placeholders_send_it_round_once_more():
    goal = "Make a presentation at C:\\t\\talk.pptx titled Plan, with one slide: soil, with two bullets"
    empty, real = ({"slides": [{"title": "Plan: soil", "bullets": b}]} for b in (["bullet 1", "bullet 2"], ["Test the pH", "Add compost"]))
    p = Ports({"office_write": {"ok": True, "path": "x.pptx"}, "office_read": {"ok": True, "path": "x.pptx", "text": "Plan: soil"}}, [empty, real])
    assert run(goal, p)["ok"] and p.calls[0][1]["slides"] == real["slides"] and "bullet 1" in p.asked[1][0][-1]["content"]


def test_the_road_needs_its_tools_and_is_wired():
    assert D.compile_office(BENCH_WORD, {"office_read"}) is None
    assert D.compile_office("open notepad", {"office_read", "office_write"}) is None
    main = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert '"__office__": office_docs.run_step' in main and "office_docs.compile_office(_og, host_tools_set) or everyday.compile_everyday" in main
    assert "chat_json=lambda" in main and "COPY office_docs.py" in (ROOT / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")


def test_the_text_file_road_never_writes_an_office_file():
    assert FR.parse_host_file_crud_goal(f"Create a file at {DOCX} with the text: hello") is None
    assert FR.parse_host_file_crud_goal("Create a file at D:\\a\\b.txt with the text: hello")
    assert FR.parse_host_file_crud_goal(f"Read {DOCX}")["read_only"]


# ---------------------------------------------------------------- the artifact gate
def _step(tool, inner):
    return [{"action": "run_tool", "tool": tool, "tool_result": {"ok": True, "result": {"ok": True, "tool": tool, "result": inner}}}]


def test_the_gate_sees_what_a_typed_host_tool_made_and_not_what_it_read():
    import openfist_main as m
    assert m.artifacts_created_in_trace(_step("office_write", {"ok": True, "path": DOCX})) == [DOCX]
    assert m.artifacts_created_in_trace(_step("media", {"ok": True, "output": "D:\\a.gif"})) == ["D:\\a.gif"]
    assert m.artifacts_created_in_trace(_step("office_read", {"ok": True, "path": DOCX})) == []
    assert m.artifacts_created_in_trace(_step("office_write", {"ok": False, "path": DOCX})) == []
    assert not m.check_required_artifacts(BENCH_WORD, [], trace=_step("office_write", {"ok": True, "path": DOCX}))
