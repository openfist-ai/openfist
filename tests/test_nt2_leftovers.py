"""10bk NT2: no test leaves a window or a tab behind, and OpenFist sweeps what a cut-off run left (REQUIREMENTS 11gi.5).
All on fakes: no real process, no real Notepad folder."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts" / "bench"))
sys.path.insert(0, str(REPO / "openfist-service"))

import leftovers  # noqa: E402
import run_bench as RB  # noqa: E402

T0 = 1_000_000.0


class FakeMachine(leftovers.Machine):
    def __init__(self, procs: List[Dict[str, Any]], items: Dict[str, Dict[str, float]], now: float):
        super().__init__(state_dir=Path("unused"), processes=lambda: list(self.procs), kill=self._kill, now=lambda: self.clock)
        self.procs, self.store, self.clock, self.killed = procs, items, now, []

    def _kill(self, pid: int) -> None:
        self.killed.append(pid)
        self.procs = [p for p in self.procs if p["pid"] != pid]

    def items(self, kind: str) -> Dict[str, float]:
        return dict(self.store.get(kind, {}))

    def discard(self, kind: str, ident: str) -> bool:
        self.store.get(kind, {}).pop(ident, None)
        return True


def _his() -> FakeMachine:
    return FakeMachine([{"pid": 10, "name": "explorer", "started": 1.0}],
                       {"TabState": {"his-tab": 5.0}, "WindowState": {"his-win": 5.0}}, T0)


def test_teardown_closes_its_notepad_and_discards_only_its_tabs(tmp_path):
    m = _his()
    led = leftovers.Ledger(tmp_path / "l.json", m)
    mark = led.begin("desktop.notepad_type", window_s=300)
    m.clock = T0 + 30
    m.procs.append({"pid": 77, "name": "notepad", "started": T0 + 3})
    m.store["TabState"]["test-tab"] = T0 + 4
    m.store["WindowState"]["test-win"] = T0 + 4
    assert led.end(mark) == []
    assert m.killed == [77]
    assert m.store == {"TabState": {"his-tab": 5.0}, "WindowState": {"his-win": 5.0}}, "his tab and window stay"
    assert "open" not in json.loads((tmp_path / "l.json").read_text(encoding="utf-8"))


def test_his_running_notepad_is_never_closed_and_the_tab_waits_for_the_sweep(tmp_path):
    m = _his()
    m.procs.append({"pid": 50, "name": "notepad", "started": 2.0})     # his, open before the task
    led = leftovers.Ledger(tmp_path / "l.json", m)
    mark = led.begin("desktop.notepad_type")
    m.store["TabState"]["test-tab"] = T0 + 4
    m.clock = T0 + 30
    left = led.end(mark)
    assert left == ["TabState:test-tab"], "a leak is reported, so the bench fails the task"
    assert m.killed == [] and "test-tab" in m.store["TabState"]
    assert leftovers.Ledger(tmp_path / "l.json", m).sweep() == [], "nothing deleted while a Notepad runs"
    m.procs = [p for p in m.procs if p["pid"] != 50]                     # he closed it
    assert leftovers.Ledger(tmp_path / "l.json", m).sweep() == ["TabState:test-tab"]
    assert m.store["TabState"] == {"his-tab": 5.0}
    assert json.loads((tmp_path / "l.json").read_text(encoding="utf-8"))["pending"] == []


def test_sweep_disposes_what_a_cut_off_run_left_and_nothing_after_its_window(tmp_path):
    m = _his()
    led = leftovers.Ledger(tmp_path / "l.json", m)
    led.begin("desktop.two_apps", window_s=300)                          # the run is terminated: no end()
    m.procs += [{"pid": 77, "name": "notepad", "started": T0 + 10},       # the test's
                {"pid": 88, "name": "notepad", "started": T0 + 4000}]     # his, opened later
    m.store["TabState"].update({"test-tab": T0 + 12, "later-tab": T0 + 4001})
    m.clock = T0 + 5000
    done = leftovers.sweep(tmp_path / "l.json", m)
    assert done == ["notepad:77"], "his later Notepad keeps its tabs until it closes"
    assert m.killed == [77]
    m.procs = [p for p in m.procs if p["pid"] != 88]
    assert leftovers.sweep(tmp_path / "l.json", m) == ["TabState:test-tab"]
    assert set(m.store["TabState"]) == {"his-tab", "later-tab"}


def test_a_sweep_with_nothing_of_the_bench_reads_nothing_and_writes_nothing(tmp_path):
    def boom():
        raise AssertionError("no process read")
    m = leftovers.Machine(state_dir=tmp_path, processes=boom)
    assert leftovers.sweep(tmp_path / "l.json", m) == []
    assert not (tmp_path / "l.json").exists()


def test_notepad_items_are_read_and_discarded_by_id_on_disk(tmp_path):
    tabs = tmp_path / "TabState"
    tabs.mkdir()
    for name in ("aaa.bin", "aaa.0.bin", "aaa.1.bin", "aaab.bin"):
        (tabs / name).write_bytes(b"x")
    m = leftovers.Machine(state_dir=tmp_path, processes=lambda: [])
    assert set(m.items("TabState")) == {"aaa", "aaab"}
    assert m.discard("TabState", "aaa")
    assert sorted(p.name for p in tabs.iterdir()) == ["aaab.bin"], "a longer id sharing the prefix is not touched"


def test_the_suite_tests_never_reach_the_real_machine():
    assert leftovers._ps_processes() == [] and leftovers.LEDGER.name == "bench-leftovers.json"
    assert "Packages" not in str(leftovers.notepad_state_dir()), "conftest points Notepad's folder at a temp one"


def test_a_leak_fails_the_task(monkeypatch, tmp_path):
    monkeypatch.setattr(RB, "run_agent", lambda *a, **k: ({"status": "completed", "trace": []}, 1.0, False))
    monkeypatch.setattr(RB, "_tasklist", lambda: {})
    monkeypatch.setattr(RB, "fetch_usage", lambda run_id: {})
    monkeypatch.setattr(RB, "BENCH_DIR", tmp_path)
    monkeypatch.setattr(RB.time, "sleep", lambda s: None)
    monkeypatch.setattr(leftovers.Ledger, "end", lambda self, mark, close=True: ["TabState:test-tab"])
    report = RB.run_suite([{"id": "desktop.x", "class": "desktop_control", "goal": "Open Notepad", "checks": []}], 1, 10, "t")
    row = report["results"][0]
    assert row["passed"] is False and row["left_behind"] == ["TabState:test-tab"]
    assert any("left behind" in c["detail"] for c in row["checks"])


def test_every_bench_and_the_night_sweep_first_and_after_a_yield():
    bench = (REPO / "scripts" / "bench" / "run_bench.py").read_text(encoding="utf-8")
    suite = bench[bench.index("def run_suite("):]
    assert suite.index("leftovers.sweep()") < suite.index("for task in tasks:")
    assert suite.index("ledger.begin(") < suite.index("run_agent(goal") < suite.index("ledger.end(mark")
    loop = (REPO / "scripts" / "selfimprove" / "loop.py").read_text(encoding="utf-8")
    cycle = loop[loop.index("def cmd_cycle("):]
    assert cycle.index("sweep_leftovers(log)") < cycle.index('run_bench("si-base"')
    yielded = loop[loop.index("def run_bench("):loop.index("def _health(")]
    assert yielded.index("proc.terminate()") < yielded.index("sweep_leftovers(log)") < yielded.index("raise Yielded(watch.why)")


def test_where_windows_refuses_the_kill_the_host_agent_closes_it(monkeypatch):
    """12-22: the night runs as a standard user, the agent's Notepad does not; every taskkill was refused, unseen."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("leftovers_real", str(REPO / "scripts" / "bench" / "leftovers.py"))
    real = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(real)
    monkeypatch.setattr(real.os, "name", "nt")
    asked = []
    for refused, host_ok, ended, host_asked in ((False, True, True, []), (True, True, True, [77]), (True, False, False, [77])):
        asked.clear()
        monkeypatch.setattr(real, "_taskkill", lambda pid, r=refused: not r)
        monkeypatch.setattr(real, "_host_kill", lambda pid, ok=host_ok: asked.append(pid) or ok)
        assert real._kill(77) is ended and asked == host_asked


def test_only_what_ended_is_called_killed(monkeypatch):
    monkeypatch.setattr(RB.os, "name", "nt")
    monkeypatch.setattr(RB, "_tasklist", lambda: {1: "notepad", 2: "notepad", 3: "explorer"})
    monkeypatch.setattr(leftovers, "_kill", lambda pid: pid == 2)
    assert RB.kill_new_processes({}) == ["notepad:2"]
    bench = (REPO / "scripts" / "bench" / "run_bench.py").read_text(encoding="utf-8")
    assert '["taskkill"' not in bench, "one door ends a process: leftovers._kill"
