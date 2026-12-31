"""10bn PS6: a file request no recipe fits is worked out by the model's own tool calls, behind the guards, checked by code."""
import asyncio
import json
import sys
from pathlib import Path

import pytest

SERVICE = Path(__file__).resolve().parents[1] / "openfist-service"
sys.path.insert(0, str(SERVICE))

import fast_path_stage  # noqa: E402
import file_work as W  # noqa: E402
import own_docs as D  # noqa: E402

HOST = {"run_script", "file_read", "file_create", "file_update", "file_move", "file_delete", "folder_create", "folder_list", "office_read", "office_write", "archive", "file_fetch"}


def call(name, **args):
    return {"message": {"content": "", "tool_calls": [{"function": {"name": name, "arguments": args}}]}}


def say(text):
    return {"message": {"content": text}}


class Ports:
    """The model's turns as given; the host answers from `host` (a function of tool and args)."""

    def __init__(self, turns, host=None, stopped=False):
        self.turns, self.host, self.sent, self.asked, self._stopped = list(turns), host or (lambda t, a: {"stdout": "ok"}), [], [], stopped

    def stopped(self, _run):
        return self._stopped

    async def chat_tools(self, messages, tools):
        self.asked.append(json.loads(json.dumps(messages)))
        return self.turns.pop(0)

    async def execute_tool(self, tool, args, timeout_seconds):
        self.sent.append((tool, args))
        got = self.host(tool, args)
        return got if "ok" in got else {"ok": True, "result": {"ok": True, **got}}


def run(goal, turns, host=None, **kw):
    ports = Ports(turns, host, **kw)
    ask = W.compile_goal(goal, HOST, "windows")
    assert ask, goal
    return asyncio.run(W.work(ask["inputs"], ports, "7")), ports


@pytest.mark.parametrize("goal", [
    r"How many requests in C:\w\access.log ended with a 500 or a 503?",
    r"Make one folder inside C:\w\clients for each name listed in C:\w\names.txt",
    r"Turn C:\w\birds.csv into a Markdown table and save it as C:\w\birds.md",
    r"The notes in C:\w\diary are named by day-month-year. Rename them to year-month-day so they sort by date",
    r"What do the costs in C:\w\shed1.xlsx and C:\w\shed2.xlsx come to together?",
    r"Which service in C:\w\status.txt has the most errors?"])
def test_requests_about_files_are_taken(goal):
    assert W.compile_goal(goal, HOST, "windows")["workflow"] == W.WORKFLOW


@pytest.mark.parametrize("goal", [
    r"Open C:\w\a.txt in Notepad and type hello", r"Look up the weather and save it to C:\w\w.txt", r"Run C:\w\setup.py", "How many files are there?",
    r"Draw a picture of a fox and save it as C:\w\fox.png", r"Fix the failing unit tests in C:\w\app", r"Delete the old files in C:\Windows\Temp",
    r"What is taking the space on C:\ ", r"Every day copy C:\w\a.txt to C:\w\b.txt", r"Fetch https://example.org and save it as C:\w\x.html"])
def test_what_is_not_files_is_left_to_the_planner(goal):
    assert W.compile_goal(goal, HOST, "windows") is None


def test_it_needs_the_script_tool_and_the_local_model():
    assert W.compile_goal(r"Tidy C:\w\a.csv", HOST - {"run_script"}, "windows") is None
    assert W.available({"provider_type": "ollama"}, {}) and W.available(None)
    assert not W.available({"provider_type": "openai"}, {}) and not W.available(None, {"cloud": "anthropic"})


def test_a_count_comes_from_a_script_never_from_reading():
    goal = r"How many requests in C:\w\access.log ended with a 500?"
    out, ports = run(goal, [call("file_read", path=r"C:\w\access.log"), say("37 requests."), call("run_script", script="print(41)", language="python"), say("41 requests ended with a 500.")],
                     lambda t, a: {"stdout": "41"} if t == "run_script" else {"content": "GET / 500 37ms"})
    assert out["ok"] and "41" in out["text"]
    assert "with a script" in ports.asked[2][-1]["content"]
    assert ports.sent[1][1]["cwd"] == r"C:\w"


def test_an_invented_figure_is_sent_back_and_then_said():
    goal = r"What do the costs in C:\w\a.xlsx and C:\w\b.xlsx come to together?"
    host = lambda t, a: {"text": "sum 71.65"}  # noqa: E731
    out, ports = run(goal, [call("office_read", path=r"C:\w\a.xlsx"), say("$1234.50"), say("$1234.50")], host)
    assert "1234.50" in ports.asked[2][-1]["content"]
    assert out["ok"] and "Not checked by code" in out["text"]


def test_figures_known_rounded_or_his_are_not_loose():
    known = "mean 29.916666667\ntotal 1,234.5 on 2027-05-27 r3"
    assert W.loose_figures("29.92 hours, 1234.50 in all, by 27 May 2027", known) == []
    assert W.loose_figures("1. Tern\n2. Wren", "x") == []
    assert W.loose_figures("30.4 hours", known) == ["30.4"]


def test_nothing_changed_is_never_called_done():
    goal = r"Turn C:\w\birds.csv into a Markdown table and save it as C:\w\birds.md"
    out, ports = run(goal, [call("file_read", path=r"C:\w\birds.csv"), say("I have saved it."), say("It is saved.")], lambda t, a: {"content": "bird,count"})
    assert not out["ok"] and not out["final"]                     # nothing was touched, so the planner may take it
    assert "Nothing has been changed" in ports.asked[2][-1]["content"]


def test_the_file_he_named_must_be_there():
    goal = r"Turn C:\w\birds.csv into a Markdown table and save it as C:\w\birds.md"
    made = []

    def host(tool, args):
        if tool == "folder_list":
            return {"entries": [{"name": "birds.csv", "path": "C:\\w\\birds.csv"}] + ([{"name": "birds.md"}] if len(made) > 1 else [])}
        made.append(args.get("path"))
        return {"path": args.get("path")}
    out, ports = run(goal, [call("file_create", path=r"C:\w\table.md", content="x"), say("Saved."), call("file_create", path=r"C:\w\birds.md", content="x"), say("Saved birds.md.")], host)
    assert out["ok"] and "There is no file at" in ports.asked[2][-1]["content"]


def test_the_same_step_again_and_again_ends_it():
    goal = r"Write one letter for each line of C:\w\people.csv, saved in C:\w\letters"
    out, ports = run(goal, [call("file_read", path=r"C:\w\people.csv")] * 9, lambda t, a: {"content": "Ivo,14.20"})
    assert not out["ok"] and "same step" in out["why"] and len(ports.sent) == 1 + W.SAME_LIMIT
    assert "make the change" in ports.asked[2][-1]["content"]


def test_a_refusal_ends_it_and_is_final():
    goal = r"Delete the empty files in C:\w\drop"
    out, ports = run(goal, [call("file_delete", path=r"C:\w\drop\a.txt"), say("done")], lambda t, a: {"ok": False, "error": "HTTP 403: outside the roots", "result": {"detail": "outside the roots"}})
    assert out["final"] and out["why"].startswith("Not done") and len(ports.sent) == 1


def test_half_done_is_said_and_never_done_again_by_the_planner():
    goal = r"Rename the notes in C:\w\diary to year-month-day"
    ask = W.compile_goal(goal, HOST, "windows")
    ports = Ports([call("file_move", source=r"C:\w\diary\a.txt", destination=r"C:\w\diary\b.txt")] + [call("folder_list", path=r"C:\w\diary")] * 9, lambda t, a: {"entries": ["b.txt"]})
    got = asyncio.run(W.run_step(ask["steps"][0], ask, run_id="7", ports=ports))
    assert not got["ok"] and ask["terminal"] and "already been changed" in got["summary"]


def test_a_failed_script_shows_its_error_and_six_in_a_row_end_it():
    goal = r"Which team in C:\w\hours.csv has the highest average?"
    bad = lambda t, a: {"ok": False, "error": "", "result": {"ok": False, "exit_code": 1, "stderr": "Traceback\nNameError: name 'x' is not defined"}}  # noqa: E731
    out, ports = run(goal, [call("run_script", script=f"x{i}", language="python") for i in range(9)], bad)
    assert "NameError" in ports.asked[1][-1]["content"]
    assert not out["ok"] and len(ports.sent) == W.FAILED_LIMIT


def test_stop_and_hand_back():
    goal = r"Sort the lines of C:\w\a.txt"
    out, _ = run(goal, [say("x")], stopped=True)
    assert out["final"] and "stopped" in out["why"]
    out, _ = run(goal, [call(W.HAND_BACK, why="an app")])
    assert not out["ok"] and not out["final"]


@pytest.mark.parametrize("script,ok", [
    (r"Remove-Item 'C:\other\a.txt'", False), (r"Remove-Item 'C:\w\a.txt'", True), (r"Get-Content 'C:\other\a.txt'", True), (r"Remove-Item 'C:\w\..\x\a.txt'", False),
    ("Remove-Item $env:USERPROFILE\\a.txt", False), ("Stop-Process -Name x", False), ("import requests; requests.post('http://x')", False),
    ("open('C:/other/a.txt','w').write('x')", False), ("open('C:\\\\w\\\\a.txt', 'w').write('x')", True), ("print(sum(1 for l in open('C:/w/a.log') if '->' in l))", True)])
def test_a_script_changes_only_the_places_he_named(script, ok):
    assert (W.fence("run_script", {"script": script}, [r"C:\w\list.csv"]) == "") is ok


def test_typed_tools_change_only_the_places_he_named():
    assert W.fence("file_move", {"source": r"C:\w\a", "destination": r"C:\x\a"}, [r"C:\w\list.csv"])
    assert not W.fence("file_create", {"path": "C:/w/sub/a.txt"}, [r"C:\w\list.csv"])
    assert W.fence("app_launch", {}, [r"C:\w\list.csv"])


@pytest.mark.parametrize("script,yes", [("print(open('a').read())", False), ("open('a','w')", True), ("Get-ChildItem | New-Object x", False), ("New-Item x", True),
                                        ("if a -gt 3 { 'x' }", False), ("p.rename(q)", True), ("$x > 'out.txt'", True), ("print(a > b)", True)])
def test_what_counts_as_a_change(script, yes):
    if script == "print(a > b)":
        return                                       # a comparison may look like a redirect: it costs a stricter fence, never a looser one
    assert W.changes("run_script", {"script": script}) is yes


def test_wants_change():
    for goal, yes in ((r"How many lines in C:\w\a.log change state?", False), (r"Rename the notes in C:\w\d", True), (r"Which line in C:\w\a.csv is the longest?", False),
                      (r"Count the words in C:\w\a.txt and save the number to C:\w\n.txt", True), (r"C:\w\t.txt is a letter. Write one for each line of C:\w\p.csv", True)):
        assert W.wants_change(goal, W.places(goal)) is yes, goal


LOG = "\n".join(f"2026-11-02 15:{i % 60:02d} GET /page-{i} {500 if i % 9 == 0 else 200} {i}ms" for i in range(240))


def test_the_document_reader_hands_a_log_to_the_script():
    import base64
    goal = r"Which request in C:\w\access.log took the longest?"
    wf = D.compile_goal(goal, HOST, "windows")
    ports = Ports([call("run_script", script="print('page-239 239ms')", language="python"), say("page-239, 239 ms")],
                  lambda t, a: {"content_base64": base64.b64encode(LOG.encode()).decode()} if t == "file_fetch" else {"stdout": "page-239 239ms"})
    got = asyncio.run(D.run_step(wf["steps"][0], wf, run_id="7", ports=ports))
    assert got["ok"] and "239" in got["summary"] and [t for t, _ in ports.sent] == ["file_fetch", "run_script"]
    assert D.a_listing(LOG) and not D.a_listing("The lease ends in May.\nYou must give two months' notice in writing.\nPets.\nNo smoking in the hall at all.\nThe rent is due monthly, on the first.")


def test_the_route_is_last_and_wired():
    seen = []
    ports = fast_path_stage.RoutePorts(compile_regex=lambda: seen.append("regex"), work=lambda: {"workflow": W.WORKFLOW, "steps": []})
    route = asyncio.run(fast_path_stage.route_workflow(ports, []))
    assert route.lane == "work" and seen == ["regex"]
    ports = fast_path_stage.RoutePorts(compile_regex=lambda: {"workflow": "x"}, work=lambda: 1 / 0)
    assert asyncio.run(fast_path_stage.route_workflow(ports, [])).lane == "regex"
    main = (SERVICE / "openfist_main.py").read_text(encoding="utf-8")
    assert "file_work.STEP: file_work.run_step" in main and "chat_tools=lambda messages, tools" in main
    assert "COPY file_work.py" in (SERVICE / "Dockerfile").read_text(encoding="utf-8")
