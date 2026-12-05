"""11fj.4.1 -- wishlist B5's overlap: a task step reads while its test suite runs.

B5's measurement (11fj.4) said one slot wins on this card, so the overlap comes from the work, not from a second slot:
`code_test {"background": true}` starts the suite and returns at once; the task keeps reading (code_read, code_grep,
code_map); the first code step after the suite ends carries its results. Asking for code_test again waits for the
running suite instead of starting a second one; results for code from before a later edit say so and do not count as
green for the code as it is now.
"""
import asyncio
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import code_worker as C  # noqa: E402


def run(coro):
    return asyncio.run(coro)


class Host:
    def __init__(self):
        self.done, self.calls, self.started = False, [], 0

    async def __call__(self, tool, args, timeout=60):
        self.calls.append(tool)
        if tool == "job_start":
            self.started += 1
            return {"ok": True, "job": f"j{self.started}"}
        if tool == "job_wait":
            if not self.done:
                return {"ok": True, "running": True, "exit_code": None, "text": "", "next_offset": 0}
            return {"ok": True, "running": False, "exit_code": 0, "text": "2 passed", "next_offset": 8, "more": False}
        if tool == "test_parse":
            return {"ok": True, "failures": [], "summary": {"passed": 2, "failed": 0, "skipped": 0}}
        return {"ok": True}


P = {"folder": "C:/code/lamp", "name": "lamp", "id": 1, "commands": '{"test": "python -m pytest -q"}'}


def _task():
    return {"id": 9, "goal": "work on lamp", "state": {}}


def test_background_tests_start_at_once_and_arrive_with_a_later_step(monkeypatch):
    async def fake_read(call, t, p, args):
        return True, "1: def brightness(level):"
    monkeypatch.setitem(C.HANDLERS, "code_read", fake_read)
    monkeypatch.setattr(C.projects, "commands", lambda p: {"test": "python -m pytest -q"})
    host, t = Host(), _task()
    ok, text = run(C.dispatch("code_test", host, t, P, {"background": True}))
    assert ok and text.startswith("Tests started in the background (job j1)") and host.calls.count("job_wait") == 0
    ok, text = run(C.dispatch("code_read", host, t, P, {"path": "src/lamp.py"}))
    assert ok and text == "1: def brightness(level):", "still running: the step goes on without it"
    host.done = True
    ok, text = run(C.dispatch("code_read", host, t, P, {"path": "src/lamp.py"}))
    assert text.startswith("BACKGROUND TESTS FINISHED: Tests GREEN (exit code 0; 2 passed, 0 failed, 0 skipped).")
    assert text.endswith("1: def brightness(level):") and "background" not in C.state(t["state"])
    assert C.state(t["state"])["last_test"]["green"] and host.started == 1


def test_asking_again_waits_for_the_running_suite(monkeypatch):
    monkeypatch.setattr(C.projects, "commands", lambda p: {"test": "python -m pytest -q"})
    host, t = Host(), _task()
    run(C.dispatch("code_test", host, t, P, {"background": True}))
    host.done = True
    ok, text = run(C.dispatch("code_test", host, t, P, {}))
    assert ok and text.startswith("Tests GREEN") and host.started == 1, "no second suite"


def test_results_from_before_an_edit_are_not_green_for_now(monkeypatch):
    async def fake_edit(call, t, p, args):
        C.state(t["state"])["edits"] += 1
        return True, "edited"
    monkeypatch.setitem(C.HANDLERS, "code_edit", fake_edit)
    monkeypatch.setattr(C.projects, "commands", lambda p: {"test": "python -m pytest -q"})
    host, t = Host(), _task()
    run(C.dispatch("code_test", host, t, P, {"background": True}))
    run(C.dispatch("code_edit", host, t, P, {"path": "a.py", "old": "x", "new": "y"}))
    host.done = True
    ok, text = run(C.dispatch("code_edit", host, t, P, {"path": "a.py", "old": "y", "new": "z"}))
    assert "These ran on the code from before your last 1 edit(s)" in text
    last = C.state(t["state"])["last_test"]
    assert last["green"] and last["edits"] == 0 and C.state(t["state"])["edits"] == 2, "green for the code it tested, not for now"


def test_the_task_engine_routes_every_code_action_through_dispatch():
    src = (REPO / "openfist-service" / "task_tools.py").read_text(encoding="utf-8")
    assert "code_worker.dispatch(name, call, t," in src and "code_worker.HANDLERS[name](" not in src
    assert '{"background": true}' in " ".join(C.CODE_TOOL_LINES) and "background" in C.CODE_GUIDE
