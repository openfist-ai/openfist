"""10bg CAP4 N3b: closing what OpenFist opened closes that and nothing else, and says so when it did not (the night of
2026-12-24: "Start notepad and shut it down again" closed nothing, 8 of 8; the bench took a refused close for a closed window)."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for p in ("host-control-agent", "scripts/bench", "openfist-service"):
    sys.path.insert(0, str(ROOT / p))

import app_windows as aw  # noqa: E402
import reliability  # noqa: E402
import run_bench as RB  # noqa: E402
import self_improve as si  # noqa: E402


def win(handle, pid, process="Notepad", title="Untitled - Notepad"):
    return {"window_handle": handle, "pid": pid, "process": process, "title": title}


class PC:
    """A desktop: windows, live pids, and what each window does when it is asked to close."""
    def __init__(self, *rows, alive=(), stubborn=(), refused=(), prompts=()):
        self.rows, self.pids = list(rows), set(alive)
        self.stubborn, self.refused, self.prompts = set(stubborn), set(refused), set(prompts)
        self.asked, self.stopped, self.dismissed, self.t = [], [], [], 0.0

    def post(self, handle):
        self.asked.append(handle)
        if handle in self.refused:
            return False
        if handle not in self.stubborn | self.prompts:
            self.rows = [r for r in self.rows if r["window_handle"] != handle]
        return True

    def dismiss(self, pid):
        self.dismissed.append(pid)
        self.rows = [r for r in self.rows if not (r["pid"] == pid and r["window_handle"] in self.prompts)]

    def machine(self):
        def sleep(s):
            self.t += s
        return aw.Machine(windows=lambda: list(self.rows), post_close=self.post, alive=lambda pid: pid in self.pids,
                          stop=self.stopped.append, dismiss=self.dismiss, clock=lambda: self.t, sleep=sleep)


@pytest.fixture(autouse=True)
def _no_launches():
    aw._LAUNCHES.clear()
    yield
    aw._LAUNCHES.clear()


def test_a_starter_that_handed_over_is_closed_by_the_window_that_came_up():
    his = win(1, 900, title="taxes.txt - Notepad")
    aw.note(51248, ["notepad"], {1})
    pc = PC(his, win(2, 25880))                         # run 2374: started as 51248, the window belongs to 25880
    got = aw.close_launch(51248, pc.machine())
    assert got["ok"] and got["windows_closed"] == ["Untitled - Notepad"]
    assert pc.rows == [his] and pc.asked == [2] and pc.stopped == [], "his Notepad was not asked"


def test_what_opened_inside_his_window_is_left_open_and_said():
    aw.note(7, ["notepad"], {1})
    pc = PC(win(1, 900, title="taxes.txt - Notepad"))
    with pytest.raises(aw.StillOpen, match="already there"):
        aw.close_launch(7, pc.machine())
    assert pc.asked == []


def test_two_new_windows_of_other_processes_are_not_guessed_between():
    aw.note(7, ["notepad"], set())
    pc = PC(win(2, 20), win(3, 30, title="new - Notepad"))
    with pytest.raises(aw.StillOpen, match="more than one"):
        aw.close_launch(7, pc.machine())
    assert pc.asked == []


def test_a_program_that_shows_its_own_windows_closes_with_all_of_them_and_is_ended_if_it_hides():
    aw.note(7, ["paint"], {1})
    pc = PC(win(2, 7, "mspaint", "Untitled - Paint"), win(3, 7, "mspaint", "Colours"), alive={7})
    assert aw.close_launch(7, pc.machine())["ok"] and pc.asked == [2, 3] and pc.stopped == [7]


def test_the_save_question_is_answered_for_its_own_document_and_never_in_a_program_that_has_his():
    aw.note(7, ["wordpad"], set())
    pc = PC(win(2, 7, "wordpad", "Document"), prompts={2})
    assert aw.close_launch(7, pc.machine())["ok"] and pc.dismissed == [7]
    aw.note(8, ["wordpad"], {1})
    pc = PC(win(1, 9, "wordpad", "his"), win(2, 9, "wordpad", "Document"), prompts={2})
    with pytest.raises(aw.StillOpen, match="did not close"):
        aw.close_launch(8, pc.machine())
    assert pc.dismissed == []


def test_an_unknown_launch_or_one_with_no_window_yet_goes_the_old_way():
    assert aw.close_launch(4, PC().machine()) is None
    aw.note(5, ["tool"], set())
    assert aw.close_launch(5, PC(alive={5}).machine()) is None
    assert aw.close_launch(5, PC().machine())["note"] == "it had already ended"
    aw.note(6, ["tool"], None)
    assert 6 not in aw._LAUNCHES
    for n in range(1, aw.KEEP + 50):
        aw.note(n, ["x"], set())
    assert len(aw._LAUNCHES) == aw.KEEP


def test_one_window_by_its_handle_and_what_its_program_asks():
    pc = PC(win(5, 40, "EXCEL", "benchopen.xlsx - Excel"))
    assert aw.close_window(5, pc.machine())["closed"] is True
    assert aw.close_window(5, pc.machine())["closed"] is False
    pc = PC(win(5, 40, "EXCEL", "benchopen.xlsx - Excel"), win(6, 40, "EXCEL", "Microsoft Excel"), stubborn={5})
    with pytest.raises(aw.StillOpen, match="did not close; its program also shows 'Microsoft Excel'"):
        aw.close_window(5, pc.machine())
    with pytest.raises(aw.StillOpen, match="refused"):
        aw.close_window(5, PC(win(5, 40), refused={5}).machine())


def test_the_agent_notes_a_launch_before_it_starts_and_says_a_close_that_failed():
    src = (ROOT / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    launch = src[src.index("def handle_app_launch("):src.index("def _windows_now(")]
    assert launch.index("windows_before = _windows_now()") < launch.index("quiet_popen(command") < launch.index("app_windows.note(")
    close = src[src.index("def handle_app_close("):src.index("def handle_window_list(")]
    assert close.index("app_windows.close_launch(") < close.index("Stop-Process") and "status_code=409" in close
    assert reliability._pc_app_close({}, {"ok": True, "window_handle": 5, "closed": True}) == reliability._verified("the window is closed")
    assert reliability._pc_app_close({}, {"ok": True, "closed": False, "note": "that window is not open"})["outcome"] == "contradicted"


# ---------------------------------------------------------------- the bench: refused is not gone
def test_a_refused_close_is_left_behind_never_gone(monkeypatch):
    row = win(7, 54056, "EXCEL", "benchopen.xlsx - Excel")
    monkeypatch.setattr(RB.time, "sleep", lambda s: None)
    monkeypatch.setattr(RB, "window_rows", lambda: [row])
    monkeypatch.setattr(RB, "_post_close", lambda hwnd: False)
    rules = [{"process": "excel", "title_contains": "benchopen"}]
    assert RB.close_until_gone(set(), rules, wait_s=0) == ([], ["excel:benchopen.xlsx - Excel"])
    assert RB.close_until_gone({7}, rules, wait_s=0) == ([], [])


def test_a_window_the_bench_may_not_close_is_closed_by_the_agent(monkeypatch):
    asked = []
    monkeypatch.setattr(RB.os, "name", "nt")
    ctypes = pytest.importorskip("ctypes")
    monkeypatch.setattr(ctypes, "windll", type("W", (), {"user32": type("U", (), {"PostMessageW": staticmethod(lambda *a: 0)})}), raising=False)
    monkeypatch.setattr(RB, "host_tool", lambda tool, args, timeout=0: asked.append((tool, args)) or {"ok": True})
    assert RB._post_close(7) is True and asked == [("app_close", {"window_handle": 7})]

    def refuse(*a, **k):
        raise RuntimeError("HTTP 409")
    monkeypatch.setattr(RB, "host_tool", refuse)
    assert RB._post_close(7) is False


def test_the_typed_text_is_compared_whole(monkeypatch, tmp_path):
    monkeypatch.setattr(RB, "active_window_text", lambda: "text exactly as written: seventeen magpies\n")
    check = {"type": "active_window_text_contains", "text": "seventeen magpies"}
    assert RB.run_check(check, tmp_path, {})[0] is True and RB.run_check({**check, "exact": True}, tmp_path, {})[0] is False
    monkeypatch.setattr(RB, "active_window_text", lambda: "seventeen magpies\n")
    assert RB.run_check({**check, "exact": True}, tmp_path, {})[0] is True


def test_a_word_count_task_expects_what_its_own_text_holds():
    tasks = json.loads((ROOT / "scripts" / "bench" / "tasks.json").read_text(encoding="utf-8"))["tasks"]
    t = next(t for t in tasks if t["id"] == "files.name_count")
    assert str(len(t["pre"][0]["text"].split())) in t["checks"][0]["pattern"]


# ---------------------------------------------------------------- the night: a race is not a gain
def _report(**tasks):
    return {"results": [{"task": k, "passed": bool(v)} for k, seq in tasks.items() for v in seq]}


def test_a_task_that_passed_some_repeats_before_is_no_reason_to_keep_a_change():
    before, after = _report(race=[0, 1], other=[1, 1]), _report(race=[1, 1], other=[1, 1])
    got = si.gate(before, after)
    assert not got["keep"] and got["fixed"] == [] and got["flaky"] == ["race"] and "race, not a gain" in got["reason"]
    got = si.gate(_report(broken=[0, 0], race=[0, 1]), _report(broken=[1, 1], race=[1, 1]))
    assert got["keep"] and got["fixed"] == ["broken"]
    assert si.gate_upkeep(before, after)["keep"], "upkeep needs no gain"


def test_a_notepad_that_was_there_before_the_task_is_not_the_tasks_to_close(monkeypatch):
    """12-25: one Notepad left open made gen.open_close fail in every bench of the night, whatever OpenFist did."""
    check = {"type": "process_not_running", "name": "notepad"}
    before = {"_before": {"processes": {7: "notepad"}, "windows": {70}}}
    rows, pids = [win(70, 7)], {7: "notepad"}
    monkeypatch.setattr(RB, "_tasklist", lambda: dict(pids))
    monkeypatch.setattr(RB, "window_rows", lambda: list(rows))
    assert RB.run_check(check, Path("."), before)[0]
    rows.append(win(71, 7))                                   # its own window, in the process that was there
    assert not RB.run_check(check, Path("."), before)[0]
    rows.pop()
    pids[8] = "notepad"
    assert not RB.run_check(check, Path("."), before)[0]


def test_a_new_program_with_a_dead_ones_number_is_still_the_benchs(monkeypatch):
    """12-25: a PowerPoint the bench had opened stayed open for hours, and that task was skipped from then on."""
    ended = []
    monkeypatch.setattr(RB.os, "name", "nt")
    monkeypatch.setattr(RB, "_tasklist", lambda: {5: "powerpnt", 6: "powerpnt"})
    monkeypatch.setattr(RB.leftovers, "_kill", lambda pid: ended.append(pid) or True)
    RB.kill_new_processes({5: "conhost", 6: "powerpnt"}, only=("powerpnt",))
    assert ended == [5]
