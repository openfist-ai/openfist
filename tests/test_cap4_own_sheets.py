"""10bg CAP4 N5 (REQUIREMENTS 11ge): his spreadsheets and Word files changed on request. The worker runs for real on files in
a temp folder, but for Excel and Word themselves, which stand-ins play here (the bench runs those)."""
import asyncio
import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))
sys.path.insert(0, str(ROOT / "scripts" / "bench"))

import named_files as N  # noqa: E402
import own_sheets as S  # noqa: E402
import run_bench as B  # noqa: E402
import table_ask as T  # noqa: E402
import task_gen  # noqa: E402

TOOLS = {"folder_scan", "file_move", "file_fetch", "run_script", "office_read", "file_read", "file_create", "file_update", "office_write", "file_search"}
SALES = [["Date", "Region", "Item", "Amount"], ["2026-01-04", "North", "Desk", "210.5"], ["2026-01-09", "South", "Lamp", "45"],
         ["2026-02-02", "North", "Chair", "89.25"], ["2026-02-11", "East", "Desk", "199"]]


def table(lines=SALES, name="Sheet1"):
    return T.table_of([list(x) for x in lines], T.cell_number, name)


def after(steps, lines=SALES):
    return S.worked_out(table(lines), lines, steps)


class Host:
    """file_read, file_create and run_script (the real worker) on a temp folder; the model answers what it is told to."""

    def __init__(self, tmp, *answers):
        self.env = {**os.environ, "LOCALAPPDATA": str(tmp / "state"), "HOME": str(tmp)}
        self.answers, self.asked, self.scripts = list(answers), [], 0

    async def chat_json(self, messages, schema):
        self.asked.append(messages)
        return {"message": {"content": json.dumps(self.answers.pop(0))}}

    async def execute_tool(self, tool, args, timeout_seconds):
        if tool == "file_read":
            return {"ok": True, "result": {"ok": True, "content": Path(args["path"]).read_bytes().decode("utf-8")}}
        if tool == "file_create":
            Path(args["path"]).write_bytes(args["content"].encode("utf-8"))
            return {"ok": True, "result": {"ok": True, "path": args["path"]}}
        assert tool == "run_script" and args["language"] == "python" and args["timeout"] <= 300
        self.scripts += 1
        got = subprocess.run([sys.executable, "-c", args["script"]], capture_output=True, text=True, timeout=120, env=self.env)
        return {"ok": True, "result": {"ok": True, "stdout": got.stdout, "stderr": got.stderr}}


def do(goal, host):
    ask = S.parse(goal)
    assert ask, goal
    return asyncio.run(S.run_step({"args": ask}, {}, run_id="r", ports=host))


def steps(*s, fits=True):
    return {"steps": list(s), "fits": fits}


X = r"C:\b\sales.xlsx"


# ------------------------------------------------------------------ which requests
@pytest.mark.parametrize("goal, op", [
    (rf"Add a row to {X}: Lamp, 23.75", "change"), (rf"In {X} change the price of the Lamp to 27.50", "change"), (rf"please sort {X} by Amount, highest first", "change"),
    (rf"Remove the rows in {X} where the Status is cancelled", "change"), (rf"Add a bar chart of the Visitors per Month to {X}", "change"),
    (rf"Rename the column Amount in {X} to Cost", "change"), (rf"Delete the Region column from {X}", "change"), (rf"Make a pie chart of Amount by Region in {X}", "change"),
    (rf"Combine {X} and C:\b\two.xlsx into C:\b\three.xlsx", "join"), (rf"undo the change to {X}", "undo"), (rf"put {X} back how it was", "undo"),
    (rf"Keep only the open orders in {X}", "change"), (rf"Remove the duplicate rows from {X} by email", "change"),
    (r"In C:\b\c.docx change every Northwind to Eastgate", "replace"), (r"Add a paragraph at the end of C:\b\l.docx: See you in June.", "append")])
def test_the_requests_it_takes(goal, op):
    assert S.parse(goal)["op"] == op


@pytest.mark.parametrize("goal", [
    rf"What is the total Amount in {X}?", rf"Delete {X}", rf"Remove the file {X}", rf"Open {X} and sort it by Amount", rf"Print {X}", rf"Email the rows of {X} to Ann",
    rf"Turn {X} into a CSV", rf"Make a spreadsheet at {X} with the columns Name and Price", rf"Put a password on {X}", rf"Make the header of {X} bold", rf"Rename {X} to C:\b\costs.xlsx",
    rf"Copy {X} to C:\b\copy.xlsx", r"Add a paragraph at the end of C:\b\notes.txt: hello", rf"Search online for the prices in {X} and add a column", "Sort my socks by colour",
    rf"Add a row to {X} every morning", r"Summarize C:\b\c.docx"])
def test_the_requests_it_leaves(goal):
    assert S.parse(goal) is None


def test_the_source_and_the_result_are_told_apart():
    for goal in (rf"Make a new spreadsheet C:\b\north.xlsx with only the North rows of {X}", rf"Copy only the North rows of {X} into C:\b\north.xlsx",
                 rf"Keep only the North rows of {X} and save it as C:\b\north.xlsx"):
        ask = S.parse(goal)
        assert ask["path"] == X and ask["to"] == r"C:\b\north.xlsx" and "north.xlsx" not in ask["words"], goal
        assert not S.in_place(ask)
    assert S.in_place(S.parse(rf"Sort {X} by Amount"))


def test_his_text_is_kept_letter_for_letter():
    assert S.parse("Add a paragraph at the end of C:\\b\\l.docx: We look forward to it.\nSee you, A.")["text"] == "We look forward to it.\nSee you, A."
    assert S.parse('Add "See you soon." to the end of C:\\b\\l.docx')["text"] == "See you soon."


def test_the_way_on_the_host_and_by_name():
    flow = S.compile_goal(rf"Sort {X} by Amount", TOOLS, "windows")
    assert flow["terminal"] and flow["steps"][0]["tool"] == S.STEP and S.compile_goal(rf"Sort {X} by Amount", {"run_script"}) is None
    assert S.taken_short({"workflow": "office.make"}, rf"Sort {X} by Amount", TOOLS) == [X] and S.taken_short(flow, rf"Sort {X} by Amount", TOOLS) == []
    assert N.compile_goal("Sort sales.xlsx by Amount, highest first", TOOLS, "windows")["workflow"] == N.WORKFLOW
    assert N.compile_goal("Add a row to the boat costs spreadsheet: Rope, 12", TOOLS, "windows")["workflow"] == N.WORKFLOW


# ------------------------------------------------------------------ the reading, checked against his words
def test_a_reading_that_is_not_in_his_words_is_refused():
    t = table()
    north = [{"column": "Region", "op": "is", "value": "North"}]
    assert S.problems(t, [{"do": "remove_rows", "where": north}], "remove the North rows from") == []
    assert S.problems(t, [{"do": "remove_rows", "where": north}], "remove the South rows from")          # another value of the table
    assert S.problems(t, [{"do": "keep_rows", "where": north}], "remove the North rows from")
    assert S.problems(t, [{"do": "remove_rows", "where": north}], "keep only the North rows of")
    assert S.problems(t, [{"do": "add_row", "values": [{"column": "Item", "value": "Sofa"}, {"column": "Amount", "value": "30"}]}], "add a row: Sofa, 31")
    assert S.problems(t, [{"do": "add_row", "values": [{"column": "Amount", "value": "Sofa"}]}], "add a row: Sofa")
    assert S.problems(t, [{"do": "set", "column": "Amount", "value": "50", "where": [{"column": "Item", "op": "is", "value": "Lamp"}]}], "change the Amount of the Lamp to 50") == []
    assert S.problems(t, [{"do": "add_column", "name": "Tax", "left": "Amount", "sign": "*", "right": "20%"}], "add a column Tax that is 20% of Amount") == []
    assert S.problems(t, [{"do": "add_column", "name": "Tax", "left": "Amount", "sign": "*", "right": "0.3"}], "add a column Tax that is 20% of Amount")
    assert S.problems(t, [{"do": "sort", "column": "Price", "descending": True}], "sort by Price") and S.problems(t, [], "sort")


def test_his_words_decide_which_way_it_is_sorted():
    s = [{"do": "sort", "column": "Amount", "descending": False}]
    assert S.settled(s, "sort by Amount, highest first")[0]["descending"] is True
    assert S.settled([{**s[0], "descending": True}], "sort by Amount")[0]["descending"] is False


def test_a_plain_list_needs_no_model():
    def values(words):
        return [(v["column"], v["value"]) for s in S.listed(table(), words) for v in s["values"]]
    assert values("Add a row to this table: 2026-03-02, West, Rug, 1,200") == [("Date", "2026-03-02"), ("Region", "West"), ("Item", "Rug"), ("Amount", "1,200")]
    assert values("Add a row to this table: Rug, 75") == []                          # Region or Item: not ours to guess
    assert values("Add a row to this table: 75, West, Rug, 2026-03-02") == [] and values("Add a row to this table: Item = Rug") == []
    costs = T.table_of([["Item", "Price"], ["Rope", "12.5"]], T.cell_number)
    assert asyncio.run(S.read_steps(costs, "Add a row to this table: Lamp, 23.75", None))[0][0]["values"][1] == {"column": "Price", "value": "23.75"}


def test_his_bounds_and_his_nots_decide():
    """12-25: "copy the rows with an amount over 100" was read as the rows at most 100."""
    over = [{"column": "Amount", "op": "at_most", "value": "100"}]
    words = "Copy the rows of with an amount over 100 into a new file"
    s = S.settled([{"do": "keep_rows", "where": over}], words, table())
    assert s[0]["where"][0]["op"] == "more_than" and S.problems(table(), s, words) == []
    assert S.problems(table(), S.settled([{"do": "remove_rows", "where": over}], words, table()), words)
    north = {"column": "Region", "value": "North"}
    assert S.problems(table(), [{"do": "remove_rows", "where": [{**north, "op": "is"}]}], "remove all rows except the North ones")
    assert S.problems(table(), [{"do": "remove_rows", "where": [{**north, "op": "is_not"}]}], "remove all rows except the North ones") == []
    assert S.problems(table(), [{"do": "remove_rows", "where": [{**north, "op": "is_not"}]}], "remove the North rows")


def test_a_month_and_a_share_are_what_he_said():
    where = [{"column": "Date", "op": "less_than", "value": "2026-02"}]
    assert S.settled([{"do": "remove_rows", "where": where}], "before February 2026", table())[0]["where"][0]["value"] == "2026-02-01"
    assert S._whole_day("more_than", "2028-02") == "2028-02-29" and S._whole_day("at_most", "2026") == "2026-12-31"
    s = S.settled([{"do": "add_column", "name": "VAT", "left": "Amount", "sign": "*", "right": "0.2"}], "a column VAT with 20% of the Amount", table())
    assert s[0]["right"] == "20%" and S.problems(table(), s, "a column VAT with 20% of the Amount") == []


def test_asked_twice_and_then_said():
    class Model:
        n = 0

        async def __call__(self, messages, schema):
            self.n += 1
            return {"content": json.dumps(steps({"do": "sort", "column": "Price", "descending": False}))}
    m = Model()
    got, why = asyncio.run(S.read_steps(table(), "sort this table by Price", m))
    assert got == [] and "Price" in why and m.n == 2


# ------------------------------------------------------------------ worked out before anything is touched
def test_what_the_table_must_hold():
    s = after([{"do": "sort", "column": "Amount", "descending": True}])
    assert [r["Amount"] for r in s.rows] == ["210.5", "199", "89.25", "45"]
    s = after([{"do": "keep_rows", "where": [{"column": "Region", "op": "is", "value": "north"}]}, {"do": "total_row", "columns": []}])
    assert len(s.rows) == 2 and s.sums == {"Amount": Decimal("299.75")} and [a["do"] for a in s.acts] == ["delete", "total"] and s.acts[1]["n"] == 2
    s = after([{"do": "add_column", "name": "Tax", "left": "Amount", "sign": "*", "right": "20%"}])
    assert s.headers[-1] == "Tax" and s.rows[0]["Tax"] == "42.1"
    s = after([{"do": "add_row", "values": [{"column": "Item", "value": "Rug"}, {"column": "Amount", "value": "£1,200"}]}])
    assert s.acts[0]["values"] == {"2": "Rug", "3": 1200} and s.rows[-1]["Date"] is None and "nothing for Date, Region" in s.done[0]
    s = after([{"do": "chart", "kind": "bar", "labels": "Region", "columns": ["Amount"]}])
    assert s.acts[0]["table"] == [["Region", "Amount"], ["North", 299.75], ["South", 45.0], ["East", 199.0]]


def test_equal_rows_keep_their_order_when_sorted_down():
    lines = [["Who", "N"], ["a", "1"], ["b", "2"], ["c", "1"], ["d", "2"], ["e", ""]]
    assert [r["Who"] for r in after([{"do": "sort", "column": "N", "descending": True}], lines).rows] == ["b", "d", "a", "c", "e"]


@pytest.mark.parametrize("step, why", [
    ({"do": "remove_rows", "where": [{"column": "Amount", "op": "more_than", "value": "0"}]}, "every row"), ({"do": "dedupe", "columns": []}, "twice"),
    ({"do": "set", "column": "Item", "value": "x", "where": [{"column": "Item", "op": "is", "value": "Sofa"}]}, "no row")])
def test_what_is_not_done(step, why):
    with pytest.raises(S.No, match=why):
        after([step])


def test_a_total_row_is_not_added_twice_and_a_nameless_column_stops_it():
    with pytest.raises(S.No, match="already"):
        after([{"do": "total_row", "columns": []}], [*SALES, ["Total", "", "", "543.75"]])
    beside = [["Item", "Amount", "", "Note"], ["Desk", "3", "", "x"], ["Lamp", "4", "", "y"]]
    with pytest.raises(S.No, match="no name"):
        after([{"do": "sort", "column": "Amount", "descending": False}], beside)


def test_a_copy_that_reads_differently_is_found():
    s = after([{"do": "total_row", "columns": ["Amount"]}])
    good = [*SALES, ["Total", "", "", "543.75"]]
    assert S.differs(s, table(good), good) == ""
    bad = [*SALES, ["Total", "", "", "500"]]
    assert "total of Amount" in S.differs(s, table(bad), bad)
    assert "rows" in S.differs(s, table(good[:-2]), good) and S.differs(s, None, [])
    moved = [good[0], good[2], good[1], *good[3:]]
    assert "row 1" in S.differs(s, table(moved), moved)
    s = after([{"do": "chart", "kind": "bar", "labels": "Item", "columns": ["Amount"]}])
    assert "chart" in S.differs(s, table(), SALES, 0) and S.differs(s, table(), SALES, 1) == ""


# ------------------------------------------------------------------ a CSV, from the request to the file and back
CSV = "\ufeffItem,Price,Note\r\nRope,12.5,\"red, thick\"\r\nTape,3.2,\r\nRope,12.5,\"red, thick\"\r\n"


def test_a_csv_is_changed_and_goes_back(tmp_path):
    f = tmp_path / "items.csv"
    f.write_bytes(CSV.encode("utf-8"))
    host = Host(tmp_path, steps({"do": "dedupe", "columns": []}))
    got = do(f"Remove the duplicate rows from {f}", host)
    assert got["ok"], got["summary"]
    assert f.read_bytes().decode("utf-8") == "\ufeffItem,Price,Note\r\nRope,12.5,\"red, thick\"\r\nTape,3.2,\r\n"
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == ["items.csv"] and "undo the change to items.csv" in got["summary"]
    got = do(f"undo the change to {f}", host)
    assert got["ok"] and f.read_bytes() == CSV.encode("utf-8")
    assert not do(f"undo the change to {f}", host)["ok"]


def test_an_undo_never_loses_what_came_after(tmp_path):
    f = tmp_path / "items.csv"
    f.write_text("Item,Price\nRope,2\nTape,1\n", encoding="utf-8")
    host = Host(tmp_path, steps({"do": "sort", "column": "Price", "descending": False}))
    assert do(f"Sort {f} by Price", host)["ok"]
    f.write_text(f.read_text(encoding="utf-8") + "Glue,9\n", encoding="utf-8")
    got = do(f"undo the change to {f}", host)
    assert not got["ok"] and "changed after" in got["summary"] and "Glue" in f.read_text(encoding="utf-8")


def test_a_result_with_its_own_name_writes_over_nothing(tmp_path):
    f, to = tmp_path / "s.csv", tmp_path / "north.csv"
    f.write_text("Region,Amount\nNorth,1\nSouth,2\n", encoding="utf-8")
    keep = steps({"do": "keep_rows", "where": [{"column": "Region", "op": "is", "value": "North"}]})
    goal = f"Make a new spreadsheet {to} with only the North rows of {f}"
    assert do(goal, Host(tmp_path, keep))["ok"] and to.read_text(encoding="utf-8") == "Region,Amount\nNorth,1\n" and "South" in f.read_text(encoding="utf-8")
    got = do(goal, Host(tmp_path, keep))
    assert not got["ok"] and "already there" in got["summary"] and len(list(tmp_path.glob("*.csv"))) == 2


def test_csvs_joined_by_column_name(tmp_path):
    a, b, to = tmp_path / "a.csv", tmp_path / "b.csv", tmp_path / "c.csv"
    a.write_text("Day,Cost\nMon,1\n", encoding="utf-8")
    b.write_text("Cost,Day\n2,Tue\n", encoding="utf-8")
    assert do(f"Combine {a} and {b} into {to}", Host(tmp_path))["ok"] and to.read_text(encoding="utf-8") == "Day,Cost\nMon,1\nTue,2\n"
    b.write_text("Cost,Who\n2,Tue\n", encoding="utf-8")
    to.unlink()
    got = do(f"Combine {a} and {b} into {to}", Host(tmp_path))
    assert not got["ok"] and "columns are not the same" in got["summary"] and not to.exists()


def test_a_file_changed_in_between_or_open_elsewhere_is_left_alone(tmp_path):
    f = tmp_path / "s.csv"
    f.write_text("A,B\nx,2\ny,1\n", encoding="utf-8")
    (tmp_path / "~$s.csv").write_text("", encoding="utf-8")
    host = Host(tmp_path, steps({"do": "sort", "column": "B", "descending": False}))
    got = do(f"Sort {f} by B", host)
    assert not got["ok"] and "open in another program" in got["summary"] and f.read_text(encoding="utf-8") == "A,B\nx,2\ny,1\n"
    (tmp_path / "~$s.csv").unlink()
    (tmp_path / "new.csv").write_text("A,B\n", encoding="utf-8")
    got = asyncio.run(S._host(host, "take", path=str(f), temp=str(tmp_path / "new.csv"), was="0" * 64, to=""))
    assert "in the meantime" in got["why"] and f.read_text(encoding="utf-8") == "A,B\nx,2\ny,1\n"


# ------------------------------------------------------------------ Word: what is wanted is known before Word is asked
def test_a_word_changed_everywhere_but_not_inside_another():
    assert S.swapped("The cat and Cat, a category", "cat", "dog") == ("The dog and dog, a category", 2, 1)
    assert S.swapped("a.b aXb", "a.b", "c") == ("c aXb", 1, 0)


def test_the_total_row_of_a_table_object_is_labelled_in_its_cell():
    """Real Excel, 2026-12-26: "Name TotalsRowLabel not found": a ListColumn has no such property, so the row failed."""
    assert "TotalsRowLabel" not in S.WORKER and 'self.table.ShowTotals = True' in S.WORKER


def test_the_worker_is_a_script_python_reads():
    compile(S.worker_script("sheet", {"path": "a'\"\\b"}), "worker", "exec")


# ------------------------------------------------------------------ the bench and the wiring
def test_the_bench_holds_its_tasks():
    tasks = {t["id"]: t for t in json.loads((ROOT / "scripts" / "bench" / "tasks.json").read_text(encoding="utf-8"))["tasks"]}
    mine = [t for i, t in tasks.items() if i.startswith("sheets.")]
    assert len(mine) == 14 and not [c for t in mine for c in t["checks"] if c["type"] not in task_gen.CHECK_VOCAB]
    for t in mine:
        assert S.parse(t["goal"].replace("{bench_dir}", "C:\\b")), t["goal"]


def test_the_bench_reads_cells_by_their_place(tmp_path):
    f = tmp_path / "a.xlsx"
    f.write_bytes(B.xlsx_minimal([["Day", "N"], ["2026-01-04", 2.5]]))
    assert B.sheet_cells(f) == [["Day", "N"], ["2026-01-04", 2.5]]
    assert B.same_rows([["Day", "N"], [46026.0, 2.5]], [["Day", "N"], ["2026-01-04", 2.5]])
    assert not B.same_rows([["Day", "N"], ["2026-01-04", "2.5"]], [["Day", "N"], ["2026-01-04", 2.5]])


def test_wired_in():
    src = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "own_sheets.STEP: own_sheets.run_step" in src and "own_sheets.compile_goal(_route_goal" in src and "own_sheets.taken_short(wf, _route_goal" in src


# ------------------------------------------------------------------ a number changed by an amount
@pytest.mark.parametrize("words, times, plus", [
    ("raise all prices in this table by 10%", "1.1", "0"), ("increase the price of the Lamp in this table by 2.50", "1", "2.5"),
    ("double the price of the Lamp in this table", "2", "0"), ("halve the stock in this table", "0.5", "0"), ("cut the prices in this table in half", "0.5", "0"),
    ("add 5 to every price in this table", "1", "5"), ("take 20 percent off the prices in this table", "0.8", "0"), ("knock $3 off the price of the Desk in this table", "1", "-3"),
    ("put the prices in this table up by 5%", "1.05", "0"), ("reduce the stock of the Lamp in this table by 2", "1", "-2"), ("multiply the prices in this table by 1.2", "1.2", "0"),
    ("mark the prices down by 10% in this table", "0.9", "0"), ("lower the price by 1,000 in this table", "1", "-1000")])
def test_the_amount_is_read_by_code(words, times, plus):
    got = S.amount(words)
    assert got and (got["times"], got["plus"]) == (Decimal(times), Decimal(plus))


@pytest.mark.parametrize("words", [
    "raise the price of the Lamp in this table to 30", "change the price of the Lamp in this table to 27.50", "sort this table by Price", "add 5 to this table",
    "raise the Desk by 10% and the Lamp by 5% in this table", "double check this table", "add a row to this table: Lamp, 23.75", "put 5 rows in this table by hand",
    "drop the rows in this table where Stock is 2", "remove the duplicate rows from this table by email", "double-check the prices in this table"])
def test_what_is_no_amount(words):
    assert S.amount(words) is None


@pytest.mark.parametrize("goal", [rf"double the price of the Lamp in {X}", rf"In {X} raise all prices by 10%", rf"reduce the stock in {X} by 2", rf"take 10% off the prices in {X}"])
def test_a_change_by_an_amount_is_taken(goal):
    assert S.parse(goal)["op"] == "change"


def test_other_double_and_cut_requests_are_left():
    assert S.parse(rf"double check {X}") is None and S.parse(rf"double-click {X}") is None and S.parse(rf"cut {X}") is None and S.parse(rf"reduce the size of {X}") is None


def test_numbers_changed_by_an_amount():
    def work(words, where=(), lines=SALES):
        t = table(lines)
        got = S.settled([{"do": "change_by", "column": "Amount", "where": list(where)}], words, t)
        assert not S.problems(t, got, words), S.problems(t, got, words)
        return S.worked_out(t, lines, got)
    s = work("raise all amounts by 10%")
    assert [r["Amount"] for r in s.rows] == ["231.55", "49.5", "98.18", "218.9"] and "rounded to 2 decimals" in s.done[0]     # 98.175 goes up
    assert s.acts[0]["do"] == "set" and s.acts[0]["values"] == [231.55, 49.5, 98.18, 218.9]
    s = work("double the amount of the Lamp", [{"column": "Item", "op": "is", "value": "Lamp"}])
    assert [r["Amount"] for r in s.rows] == ["210.5", "90", "89.25", "199"] and "Amount doubled in 1 row" in s.done[0]
    s = work("take 20% off every amount", lines=[*SALES, ["2026-03-01", "East", "Rug", ""]])
    assert s.rows[-1]["Amount"] == "" and "1 row left alone" in s.done[0]
    with pytest.raises(S.No, match="below zero"):
        work("lower all amounts by 50")


def test_one_amount_changes_a_number_once():
    """Live 2026-12-27: the model gave the step two and three times, and the price was doubled twice."""
    t, words = table(), "double the amount of the Lamp"
    lamp = {"do": "change_by", "column": "Amount", "where": [{"column": "Item", "op": "is", "value": "Lamp"}]}
    got = S.settled([lamp, dict(lamp), dict(lamp)], words, t)
    assert len(got) == 1 and S.worked_out(t, SALES, got).rows[1]["Amount"] == "90"
    assert "once" in " ".join(S.problems(t, S.settled([lamp, {"do": "change_by", "column": "Amount", "where": []}], words, t), words))


def test_the_rows_and_the_way_he_names_are_held_to():
    t = table()
    def wrong(step, words):
        return " ".join(S.problems(t, S.settled([step], words, t), words))
    assert "Lamp" in wrong({"do": "change_by", "column": "Amount", "where": []}, "double the amount of the Lamp")          # every row would have changed
    assert "one amount" in wrong({"do": "change_by", "column": "Amount", "where": []}, "raise the amounts a little")
    assert "not a number column" in wrong({"do": "change_by", "column": "Item", "where": []}, "double the items")
    assert "change_by" in wrong({"do": "set", "column": "Amount", "value": "10", "where": [{"column": "Item", "op": "is", "value": "Lamp"}]}, "raise the amount of the Lamp by 10")


def test_a_csv_keeps_the_way_its_numbers_are_written(tmp_path):
    f = tmp_path / "items.csv"
    was = 'Item,Price\nDesk,"$1,200.00"\nLamp,$23.75\nRug,$5\n'
    f.write_bytes(was.encode("utf-8"))
    host = Host(tmp_path, steps({"do": "change_by", "column": "Price", "where": []}))
    got = do(f"raise all prices in {f} by 10%", host)
    assert got["ok"], got["summary"]
    assert f.read_bytes().decode("utf-8") == 'Item,Price\nDesk,"$1,320.00"\nLamp,$26.13\nRug,$5.50\n'
    assert do(f"undo the change to {f}", host)["ok"] and f.read_bytes() == was.encode("utf-8")
