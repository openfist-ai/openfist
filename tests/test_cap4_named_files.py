"""10bg CAP4 N3 (REQUIREMENTS 11ge): a file by its name, his reminders and timers, his lists."""
import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))
sys.path.insert(0, str(ROOT / "scripts" / "bench"))

import conversation_context as C  # noqa: E402
import named_files as N  # noqa: E402
import own_lists as L  # noqa: E402
import reminders as R  # noqa: E402
import scheduler as S  # noqa: E402
import task_gen as T  # noqa: E402

TOOLS = {"folder_scan", "file_move", "file_fetch", "run_script", "office_read", "file_read", "file_create", "file_update", "office_write", "file_search"}


def run(coro):
    return asyncio.run(coro)


class Host:
    """Files by path; a move changes them, a script is answered by `said`."""

    def __init__(self, *paths, said="copied", db=""):
        self.paths, self.calls, self.said, self.db_path = list(paths), [], said, db

    async def execute_tool(self, tool, args, timeout_seconds):
        self.calls.append((tool, args))
        if tool == "file_search":
            words = args["query"].lower().split()
            rows = [{"path": p, "name": p.split("\\")[-1]} for p in self.paths if all(w in p.split("\\")[-1].lower() for w in words)
                    and ("documents" not in (args.get("roots") or []) or "\\far\\" not in p)
                    and (not args.get("extensions") or p.rsplit(".", 1)[-1] in args["extensions"])]
            return {"ok": True, "result": {"ok": True, "matches": rows, "truncated": False}}
        if tool == "file_move":
            self.paths = [args["dst"] if p == args["src"] else p for p in self.paths]
            return {"ok": True, "result": {"ok": True, "dst_exists": True, "src_gone": True}}
        if tool == "run_script":
            return {"ok": True, "result": {"ok": True, "stdout": self.said}}
        if tool == "file_fetch":
            import base64
            return {"ok": True, "result": {"ok": True, "content_base64": base64.b64encode(b"one two three").decode()}}
        raise AssertionError(tool)


def ask(goal, host):
    flow = N.compile_goal(goal, TOOLS, "windows")
    assert flow, goal
    return run(N.run_step(flow["steps"][0], flow, run_id="1", ports=host)), flow


# ------------------------------------------------------------------------------------------ files by name
@pytest.mark.parametrize("goal", [
    "When does the lease in quarry-lease.docx end?", "What does lease.pdf say about pets?", "Summarize minutes.docx", "How many words are in essay.txt?",
    "What do the amounts in costs.xlsx add up to?", "Rename notes.txt to spring.txt", "rename notes.txt to spring plan", "Copy quote.txt to my Documents folder",
    "Make a copy of quote.txt in D:\\work\\kept", "Move quote.txt from my downloads to D:\\work\\kept", "Convert costs.csv to excel",
    "Put a.txt and b.txt together in both.txt", "What is the total in boat costs.xlsx?", "what does the boat costs spreadsheet say the total amount is?",
    "What is the difference between offer1.txt and offer2.txt?"])
def test_a_request_with_a_name_in_it_is_read(goal):
    assert N.compile_goal(goal, TOOLS, "windows"), goal


@pytest.mark.parametrize("goal", [
    "Open quarry-lease.docx", "What is a docx file?", "Delete notes.txt", "Write a file called notes.txt that says hello", "E-mail lease.pdf to Ann",
    "What does https://example.com/lease.pdf say?", "Summarize D:\\work\\minutes.docx", "What does the open spreadsheet say the total is?", "What is in the attached pdf?",
    "How do I convert a csv to excel?", "Find my resume.pdf and send me a copy", "What does node.js do?", "Rename the variable in main.py to x"])
def test_a_request_that_is_not_that_is_left_alone(goal):
    assert N.compile_goal(goal, TOOLS, "windows") is None, goal


def test_an_older_host_is_not_asked():
    assert N.compile_goal("Summarize minutes.docx", {"file_fetch"}, "windows") is None


def test_the_name_is_looked_up_in_his_folders_first_and_everywhere_after():
    h = Host(r"D:\x\far\essay.txt")
    did, _ = ask("How many words are in essay.txt?", h)
    assert did["ok"] and "3" in did["summary"] and r"D:\x\far\essay.txt" in did["summary"]
    looked = [a.get("roots") for t, a in h.calls if t == "file_search"]
    assert looked == [N.NEAR, None]


def test_the_folder_he_named_is_the_only_one_looked_in():
    h = Host()
    did, flow = ask("How many words are in essay.txt in my downloads folder?", h)
    assert [a.get("roots") for _, a in h.calls] == [["downloads"]]
    assert not did["ok"] and "no file called essay.txt in your Downloads folder" in did["summary"] and flow["terminal"] is True


def test_the_longer_name_he_said_is_the_file():
    h = Host(r"D:\w\costs.txt", r"D:\w\boat costs.txt", r"D:\w\old boat costs.txt")
    did, _ = ask("How many words are in boat costs.txt?", h)
    assert r"D:\w\boat costs.txt" in did["summary"] and "same name" not in did["summary"]


def test_a_question_takes_the_newest_and_says_so_and_a_change_asks():
    two = (r"D:\new\notes.txt", r"D:\old\notes.txt")
    did, _ = ask("How many words are in notes.txt?", Host(*two))
    assert did["ok"] and "newest" in did["summary"] and two[1] in did["summary"]
    h = Host(*two)
    did, _ = ask("Rename notes.txt to spring.txt", h)
    assert not did["ok"] and "Nothing was changed: 2 files" in did["summary"] and all(t == "file_search" for t, _ in h.calls)


def test_a_rename_stays_in_its_folder_and_keeps_its_kind():
    for goal, want in (("Rename notes.txt to spring.txt", "spring.txt"), ("rename notes.txt to spring plan", "spring plan.txt"), ('Rename notes.txt to "a b.txt"', "a b.txt")):
        h = Host(r"D:\w\notes.txt")
        did, _ = ask(goal, h)
        assert did["ok"] and h.calls[-1] == ("file_move", {"src": r"D:\w\notes.txt", "dst": "D:\\w\\" + want})


def test_a_move_or_a_copy_to_a_folder():
    h = Host(r"D:\w\quote.txt")
    did, _ = ask(r"Move quote.txt to D:\w\kept", h)
    assert did["ok"] and h.calls[-1][1]["dst"] == r"D:\w\kept\quote.txt"
    for said, ok, word in (("copied", True, "Copied"), ("already there", False, "write over nothing"), ("no folder", False, r"no folder D:\w\kept."), ("differs", False, "couldn't copy")):
        did, flow = ask(r"Copy quote.txt into the folder D:\w\kept", Host(r"D:\w\quote.txt", said=said))
        assert did["ok"] is ok and word in did["summary"] and flow["terminal"], said


def test_a_document_from_the_chat_goes_to_its_own_lane(tmp_path):
    import sqlite3
    db = tmp_path / "m.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE rag_documents (filename TEXT)")
    conn.execute("INSERT INTO rag_documents VALUES('Lease.pdf')")
    conn.commit(); conn.close()
    did, flow = ask("What does lease.pdf say about pets?", Host(db=str(db)))
    assert not did["ok"] and flow["terminal"] is False


def test_another_route_gives_up_a_request_read_here():
    goal = "What do the amounts in costs.xlsx add up to?"
    assert N.taken_short({"workflow": "llm.knowledge_synthesis"}, goal, TOOLS) == ["costs.xlsx"]
    assert N.taken_short({"workflow": "host.file_search"}, goal, TOOLS) == [] and N.taken_short({"workflow": "research.web"}, "What is a lease?", TOOLS) == []


def test_a_copy_of_a_named_file_looks_in_his_folders_first():
    import local_files as LF
    tools = {"file_search", "file_fetch"}
    a, b, last = LF.compile_local_file_search("Send me a copy of garden-plan.txt", tools)["steps"]
    assert a["args"]["roots"] == N.NEAR and "when" not in a and b["args"]["roots"] == [] and b["when"] == {"context_empty": "file_search.matches"}
    assert last["tool"] == "__deliver_host_file__"
    assert len(LF.compile_local_file_search("Find the garden plan pdf in my documents and send me a copy", tools)["steps"]) == 2


# ------------------------------------------------------------------------------------------ reminders and timers
@pytest.mark.parametrize("goal,op", [
    ("What reminders do I have?", "list"), ("show me my reminders", "list"), ("Do I have any timers running?", "list"), ("list my alarms", "list"), ("How long is left on my timer?", "list"),
    ("Cancel the reminder about the chimney", "off"), ("delete my dentist reminder", "off"), ("cancel the timer", "off"), ("stop reminding me about the rent", "off"),
    ("cancel all my reminders", "off_all"), ("Set a timer for 90 minutes", "timer"), ("set a 10 minute timer for the pasta", "timer"), ("start a tea timer for 4 minutes", "timer"),
    ("timer for an hour and a half", "timer"), ("Set an alarm for 7 am", "alarm"), ("wake me up tomorrow at 6:30", "alarm")])
def test_what_he_says_about_reminders(goal, op):
    assert (R.parse(goal) or {}).get("op") == op, goal


@pytest.mark.parametrize("goal", ["Remind me tomorrow at 9 to call Ann", "remind me how the interview went", "What is a timer?", "Write a timer in python", "cancel my order", "set a timer resolution of 1 ms",
                                  "Set the alarm volume to 5", "How do I cancel the reminder in Outlook?", "wake my server", "turn off the PC", "cancel the meeting about the alarm system"])
def test_what_is_not_about_his_reminders(goal):
    assert R.parse(goal) is None, goal


def test_lengths_of_time():
    for said, n in (("90 minutes", 5400), ("an hour and a half", 5400), ("1 hour 20 minutes", 4800), ("half an hour", 1800), ("45 sec", 45), ("1.5 hours", 5400), ("forty-five minutes", 2700), ("2 hours and 5 mins", 7500)):
        assert R.seconds_of(said) == n, said


def do(goal, db):
    flow = R.compile_goal(goal)
    return run(R.run_step(flow["steps"][0], flow, run_id="1", ports=SimpleNamespace(db_path=db)))


def test_a_timer_is_set_to_the_second_listed_and_called_off(tmp_path):
    db = str(tmp_path / "m.db")
    S.heartbeat(db)
    before = datetime.now(timezone.utc)
    did = do("Set a timer for 90 minutes for the bread", db)
    row = R.rows_of(db, "timer")[0]
    due = datetime.strptime(row["next_run"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert did["ok"] and "1 hour 30 minutes timer for bread" in did["summary"] and abs((due - before).total_seconds() - 5400) < 3
    assert "bread" in do("what timers do I have", db)["summary"] and "left" in do("what timers do I have", db)["summary"]
    assert do("what alarms do I have", db)["summary"] == "You have no alarms set."
    assert do("cancel the timer for the bread", db)["ok"] and R.rows_of(db) == []
    assert not do("cancel the timer for the bread", db)["ok"]
    assert do("set a timer for 20 seconds", db)["ok"] and not do("set a timer for 2 seconds", db)["ok"]


def test_the_ticker_wakes_for_what_falls_due_and_only_then(tmp_path):
    db = str(tmp_path / "m.db")
    assert S.wait_seconds(db, 60) == 60
    do("set a timer for 20 seconds", db)
    assert 15 < S.wait_seconds(db, 60) <= 21
    assert S.wait_seconds(db, 60, datetime.now(timezone.utc) + timedelta(minutes=5)) == 60          # one that is late never makes it spin


def test_a_reminder_is_called_off_by_what_it_says_and_never_claimed(tmp_path):
    db = str(tmp_path / "m.db")
    said = do("cancel the reminder about the chimney", db)
    assert not said["ok"] and "Nothing was cancelled" in said["summary"]
    for what, day in (("call about the chimney", "2099-03-06"), ("pay the rent", "2099-03-07"), ("pay the water bill", "2099-03-08")):
        S.add_schedule(db, S.goal_action(what, "remind"), "once", 9, 0, "UTC", label=f"remind you: {what}", goal=what, on_date=day)
    S.add_schedule(db, "brief.daily", "daily", 7, 0, "UTC")
    assert do("what reminders do i have", db)["result"]["count"] == 3
    assert "2 fit" in do("cancel the reminder to pay", db)["summary"] and len(R.rows_of(db)) == 3
    assert "chimney" in do("cancel the chimney reminder", db)["summary"] and len(R.rows_of(db)) == 2
    assert do("cancel all my reminders", db)["result"]["removed"] == 2
    assert [r["action"] for r in S.list_schedules(db)] == ["brief.daily"]


def test_a_date_said_day_first_or_with_a_year():
    now = datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc)
    for said, day in (("on 3 March 2027 at 10", "2027-03-03"), ("on the 5th of May", "2027-05-05"), ("on March 3, 2028 at 10", "2028-03-03"), ("on 2027-04-01", "2027-04-01"), ("on Dec 30", "2026-12-30")):
        assert S.once_of(said, now, timezone.utc)["on_date"] == day, said
    assert S.once_of("what happened on Oct 29", datetime(2026, 11, 5, tzinfo=timezone.utc), timezone.utc) is None
    p = S.parse_reminder("Remind me on 3 March 2027 at 10 to renew the passport", now)
    assert p["what"] == "renew the passport" and p["hour"] == 10 and p["on_date"] == "2027-03-03"


# ------------------------------------------------------------------------------------------ lists
@pytest.mark.parametrize("goal,op,name", [
    ("Add milk, eggs and rye bread to my shopping list", "add", "shopping"), ("put batteries on the shopping list", "add", "shopping"), ("add call mum about the hall to my to-do list", "add", "to-do"),
    ("What's on my shopping list?", "show", "shopping"), ("show me my todo list", "show", "to-do"), ("take the eggs off my shopping list", "off", "shopping"), ("remove milk from the shopping list", "off", "shopping"),
    ("cross milk off my list of things", None, ""), ("clear my packing list", "clear", "packing"), ("is milk on my shopping list?", "has", "shopping"), ("what lists do I have?", "which", None),
    ("make a packing list: socks, tent", "add", "packing"), ("what do I still need", None, "")])
def test_what_he_says_about_his_lists(goal, op, name):
    got = L.parse(goal)
    assert (got or {}).get("op") == op and (got or {}).get("list", name if got else "") == name, (goal, got)


@pytest.mark.parametrize("goal", ["add example.com to my allow list", "add x to the list in main.py", "show my job list", "add Ann to my friends list", "add it to my shopping list", "add a row to my price list",
                                  "add a file to my D:\\work\\shopping list", "make a shopping list for a lasagna", "what is a linked list?", "take a screenshot and put it on my desktop"])
def test_what_is_not_his_list(goal):
    assert L.parse(goal) is None, goal


def test_items():
    assert L.split_items("milk, eggs, and rye bread") == ["milk", "eggs", "rye bread"] and L.split_items('"mac and cheese" and milk') == ["mac and cheese", "milk"]
    assert L.split_items("call Ann and book the hall", "to-do") == ["call Ann and book the hall"] and L.split_items("some milk, Milk") == ["milk"]


def test_a_list_is_kept_and_read_back(tmp_path):
    db = str(tmp_path / "m.db")

    def say(goal):
        return L.do(L.parse(goal), db)
    assert "(3)" in say("add milk, eggs and rye bread to my shopping list")["summary"]
    assert "Already on it: eggs" in say("add eggs and tea to my shopping list")["summary"]
    did = say("take the eggs and the jam off my shopping list")
    assert did["ok"] and "Took off eggs" in did["summary"] and "Not on it: the jam" in did["summary"] and "- eggs" not in did["summary"]
    assert not say("take the jam off my shopping list")["ok"]
    assert say("is milk on my shopping list?")["summary"].startswith("Yes") and say("is jam on my shopping list?")["summary"].startswith("No")
    assert say("what lists do i have")["summary"] == "Your lists: shopping (3)."
    assert "milk, rye bread, tea" in say("clear my shopping list")["summary"] and "empty" in say("show my shopping list")["summary"]


# ------------------------------------------------------------------------------------------ the rest
def test_an_order_is_never_small_talk():
    for goal in ("Cancel the reminder about the chimney", "add milk to my list", "cancel my gym", "clear the table"):
        assert not C.detect_conversational_goal(goal), goal
    for goal in ("hello there", "take care", "take it easy", "nice one, thanks"):
        assert C.detect_conversational_goal(goal), goal


def test_the_bench_says_only_what_carries_its_mark():
    task = {"id": "x", "class": "conversational", "goal": "What reminders do I have?", "checks": []}
    ok = {**task, "pre": [{"type": "say", "goal": "Remind me on March 5 at 9 to water the benchferns"}], "teardown": {"say": ["Cancel the reminder about the benchferns", "Clear my benchmarket list"]}}
    assert T.harmless_problems(ok) == []
    for said in ("Cancel all my reminders", "Clear my shopping list", "Delete everything"):
        assert T.harmless_problems({**task, "teardown": {"say": [said]}}) and T.harmless_problems({**task, "pre": [{"type": "say", "goal": said}]})


def test_they_are_wired_in():
    src = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    docker = (ROOT / "openfist-service" / "Dockerfile").read_text(encoding="utf-8")
    for mod in ("named_files", "own_lists", "reminders"):
        assert f"{mod}.STEP: {mod}.run_step" in src and f"COPY {mod}.py /app/{mod}.py" in docker
    assert "permissions.compile_permissions(_og, host_tools_set) or" in src.split("own_lists.compile_goal(_og)")[0]
    assert "or named_files.compile_goal(_route_goal, host_tools_set, _host_platform)" in src
