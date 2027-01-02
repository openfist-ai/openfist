"""10bp TL0: a program the request names is the one that is stopped, never another by its id (run 1670)."""
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import named_process as N  # noqa: E402

ROWS = [{"pid": 24360, "name": "notepad++", "title": "notes.txt - Notepad++"}, {"pid": 50, "name": "Notepad", "title": "Untitled"},
        {"pid": 60, "name": "Discord", "title": "Discord"}, {"pid": 61, "name": "DiscordOverlay", "title": ""},
        {"pid": 70, "name": "CalculatorApp", "title": "Calculator"}, {"pid": 80, "name": "node", "title": ""}]
ALIASES = {"notepad": ["notepad"], "calculator": ["calculatorapp"]}
ASK = "End task on all notepad.exe processes. There are a bunch of tests left over."


def refusal(script="", words=ASK, tool="run_script", args=None, rows=ROWS, **kw):
    return N.refusal(tool, args if args is not None else {"script": script}, words, lambda: rows, ALIASES, **kw)


def test_the_run_that_stopped_another_program_is_refused_and_told_which():
    said = refusal("Stop-Process -Id 24360 -Force")
    assert said.startswith("refused: process 24360 is notepad++") and "notepad" in said and "nothing was stopped" in said
    for script in ("Stop-Process -Force -Id 50,24360", "taskkill /F /PID 24360", "taskkill /PID 50 /PID 24360 /F", "kill -9 24360",
                   "Stop-Process 24360", "Stop-Process -Name *notepad* -Force", "taskkill /F /IM notepad*"):
        assert refusal(script), script
    assert refusal(tool="process_kill", args={"pid": 24360}) and refusal(tool="app_close", args={"pid": "24360"})
    assert refusal("Stop-Process -Id 24360", words="end task on notepad")      # a plain word: his other program has a window


def test_what_he_named_still_stops():
    for script in ("Stop-Process -Id 50 -Force", "taskkill /F /IM notepad.exe", "Stop-Process -Name notepad", "Get-Process *notepad*",
                   "Stop-Process -Id 999"):
        assert refusal(script) == "", script
    assert refusal("Stop-Process -Id 24360", words="kill notepad++") == ""
    assert refusal("Stop-Process -Id 24360", words="kill process 24360, not notepad.exe") == ""
    assert refusal("Stop-Process -Id 70", words="close calculator") == ""      # its process has another name
    assert refusal("Stop-Process -Id 61", words="close discord") == ""         # its helper, no window of its own


def test_an_open_choice_or_no_name_is_the_runs_own():
    for words in ("stop whatever is using port 8080, maybe notepad.exe", "close everything slow", "free up some memory", "",
                  "how many notepad.exe are there?"):
        assert refusal("Stop-Process -Id 24360", words=words) == "", words
    assert refusal("Stop-Process -Id 24360", own=lambda pid: pid == 24360) == ""   # what OpenFist started itself


def test_the_process_list_is_read_only_when_a_stop_is_asked():
    def never():
        raise AssertionError("read for nothing")
    assert N.refusal("run_script", {"script": "Get-Date"}, ASK, never, ALIASES) == ""
    assert N.refusal("file_read", {"path": "a"}, ASK, never, ALIASES) == ""
    assert N.refusal("run_script", None, ASK, never, ALIASES) == ""


def test_the_hosts_one_dispatch_asks_it_before_any_tool_runs():
    main = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
    body = main[main.index("\ndef dispatch_tool("):main.index("\ndef _dispatch_tool_unlocked(")]
    assert body.index("OWNER_REQUEST.set(") < body.index("named_process.refusal(tool, args, OWNER_REQUEST.get(), list_processes") < body.index("_dispatch_tool_unlocked(tool, args)")
