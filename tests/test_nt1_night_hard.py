"""PLAN 10bk NT1 (REQUIREMENTS 11gi): the night tests what OpenFist fails at.

The night's set is one choice (scripts/selfimprove/loop.py's night_selection) read by every bench of the night: the
hard classes join when the desktop takes input, tasks that passed every recent night retire (except on the week's first
night), the hard benches run --away-only, a bench he interrupted is a yield, and the bench never writes into his chat.
"""
from __future__ import annotations

import json
import re
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "scripts" / "selfimprove"))
sys.path.insert(0, str(REPO / "scripts" / "bench"))

import loop as L  # noqa: E402
import self_improve as si  # noqa: E402

WED = datetime(2026, 12, 23, 10, 30, tzinfo=timezone.utc)
MON = datetime(2026, 12, 21, 10, 30, tzinfo=timezone.utc)


def report(passed):
    return {"results": [{"task": t, "passed": ok} for t, oks in passed.items() for ok in (oks if isinstance(oks, list) else [oks])]}


def nights(n, passed, end=WED):
    return [(end - timedelta(days=n - i), report(passed)) for i in range(n)]


# --------------------------------------------------------------------------- retirement (11gi.1)
def test_a_task_that_passed_its_last_seven_nights_retires_and_one_failure_keeps_it():
    pool = [f"t{i}" for i in range(10)]
    hist = nights(7, {t: True for t in pool})
    hist[3][1]["results"].append({"task": "t1", "passed": False})     # one failed repeat on one night
    out = si.retired_tasks(hist, WED, pool)
    assert "t1" not in out and "t0" in out
    assert len(out) <= len(pool) - si.RETIRE_KEEP_AT_LEAST, "the night never runs fewer than RETIRE_KEEP_AT_LEAST tasks"


def test_six_nights_or_a_stale_streak_retire_nothing():
    pool = [f"t{i}" for i in range(10)]
    assert si.retired_tasks(nights(6, {t: True for t in pool}), WED, pool) == []
    stale = nights(7, {t: True for t in pool}, end=WED - timedelta(days=si.RETIRE_FRESH_DAYS + 2))
    assert si.retired_tasks(stale, WED, pool) == []


def test_a_retired_task_that_breaks_on_the_full_night_comes_back():
    pool = [f"t{i}" for i in range(10)]
    hist = nights(7, {t: True for t in pool}, end=MON - timedelta(days=1))
    assert "t0" in si.retired_tasks(hist, MON, pool)
    hist.append((MON, report({"t0": False})))                         # the week's full night ran it, and it failed
    assert "t0" not in si.retired_tasks(hist, WED, pool)


# --------------------------------------------------------------------------- the night's set
def test_the_hard_classes_join_only_when_the_desktop_takes_input():
    on = L.night_selection(now=WED, interactive=lambda: True, history=[])
    off = L.night_selection(now=WED, interactive=lambda: False, history=[])
    assert set(si.NIGHT_HARD) <= set(on.only()) and not set(si.NIGHT_HARD) & set(off.only())
    assert set(si.BENCH_HANDS_OFF) <= set(off.only()) and off.why
    ids = L.bench_task_ids(on.only(), on.skip())
    assert any(i.startswith("desktop.") for i in ids) and any(i.startswith("browser.") for i in ids)


def test_the_weeks_first_night_runs_everything_and_other_nights_skip_the_retired():
    pool = L.bench_task_ids(list(si.BENCH_HANDS_OFF), si.BENCH_SKIP_HANDS_OFF)
    mon = L.night_selection(now=MON, interactive=lambda: False, history=nights(7, {t: True for t in pool}, end=MON))
    wed = L.night_selection(now=WED, interactive=lambda: False, history=nights(7, {t: True for t in pool}))
    assert mon.full_week_night and mon.retired == []
    assert wed.retired and set(wed.retired) <= set(wed.skip())
    assert len(L.bench_task_ids(wed.only(), wed.skip())) >= si.RETIRE_KEEP_AT_LEAST


def test_one_night_judges_one_set_across_processes(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "STATE_DIR", tmp_path)
    monkeypatch.setattr(L, "_SELECTION", None)
    monkeypatch.setattr(L, "_desktop_takes_input", lambda: True)
    monkeypatch.setattr(L, "base_history", lambda *a, **k: [])
    first = L.night_selection()
    monkeypatch.setattr(L, "_SELECTION", None)                         # a later step of the night: a new process
    monkeypatch.setattr(L, "_desktop_takes_input", lambda: False)
    again = L.night_selection()
    assert first.hard and again.hard and again.retired == first.retired


def test_the_hard_held_out_set_is_its_own_file_with_desktop_variants(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "STATE_DIR", tmp_path)
    plain = L.heldout_file(WED, hard=False)
    hard = L.heldout_file(WED, hard=True)
    assert plain != hard and "hard" in hard.name
    a = json.loads(plain.read_text())["tasks"]
    b = json.loads(hard.read_text())["tasks"]
    assert {t["template"] for t in a} <= set(si.HELDOUT_TEMPLATES)
    assert {t["template"] for t in b} & set(si.HELDOUT_HARD_TEMPLATES)
    assert len({t["id"] for t in b}) == len(b) == si.HELDOUT_COUNT + si.HELDOUT_HARD_COUNT


# --------------------------------------------------------------------------- the bench itself
class FakeProc:
    def __init__(self, text):
        self.stdout = iter(text.splitlines(keepends=True))

    def poll(self):
        return 0


def bench_with(monkeypatch, sel, text):
    seen = {}

    def popen(cmd, **kw):
        seen["cmd"] = cmd
        return FakeProc(text)
    monkeypatch.setattr(L, "_SELECTION", sel)
    monkeypatch.setattr(L, "quiet_popen", popen)
    return seen


def test_a_hard_night_runs_away_only_and_a_hands_off_one_does_not(monkeypatch, tmp_path):
    out = tmp_path / "r.json"
    out.write_text(json.dumps(report({"a": True})))
    seen = bench_with(monkeypatch, L.NightSelection(True, retired=["files.x"]), f"Saved {out}\n")
    L.run_bench("si-base", 1, None, None, lambda m: None)
    assert "--away-only" in seen["cmd"] and "desktop.*" in seen["cmd"] and "files.x" in seen["cmd"]
    seen = bench_with(monkeypatch, L.NightSelection(False), f"Saved {out}\n")
    L.run_bench("si-base", 1, None, None, lambda m: None)
    assert "--away-only" not in seen["cmd"] and "desktop.*" not in seen["cmd"]


@pytest.mark.parametrize("text", [
    "Not started: the owner is at the PC (--away-only).\n",
    "Stopped before desktop.notepad #2: the owner used the keyboard or mouse since the last task. The results so far are kept.\nSaved x.json\n",
])
def test_a_bench_he_interrupted_is_a_yield_never_a_result(monkeypatch, text):
    bench_with(monkeypatch, L.NightSelection(True), text)
    with pytest.raises(L.Yielded):
        L.run_bench("si-base", 1, None, None, lambda m: None)


def test_the_bench_never_writes_into_his_chat():
    """11gi.4: a bench run carries no conversation, so it never lands in a chat of his."""
    src = (REPO / "scripts" / "bench" / "run_bench.py").read_text(encoding="utf-8")
    posts = re.findall(r"httpx\.post\([^\n]*?/api/agent\"[^\n]*", src)
    assert posts and not any("conversation" in p for p in posts)
    assert "conversation_id" not in src


def test_the_benchs_own_typing_never_reads_as_him_coming_back():
    """10bk NT1, the first hard night (12-21): the watcher saw the bench's own desktop input as 'present' twice and
    stopped the night after two minutes. On a hard night only `playing` stops it mid-task; the bench's own
    --away-only rule (input newer than its last act) decides between tasks."""
    w = L.PresenceWatch(lambda: {"level": "present"})
    assert not w.back(own_input=True) and not w.back(own_input=True) and not w.back(own_input=True)
    assert L.PresenceWatch(lambda: {"level": "playing"}).back(own_input=True)
    w = L.PresenceWatch(lambda: {"level": "present"})
    assert not w.back() and w.back()


class SlowProc(FakeProc):
    def __init__(self, text, polls):
        super().__init__(text)
        self.polls = polls

    def poll(self):
        self.polls -= 1
        return None if self.polls > 0 else 0

    def terminate(self):
        self.polls = 0

    def wait(self, timeout=None):
        return 0


@pytest.mark.parametrize("hard,yields", [(True, False), (False, True)])
def test_a_hard_bench_runs_on_through_its_own_input(monkeypatch, tmp_path, hard, yields):
    out = tmp_path / "r.json"
    out.write_text(json.dumps(report({"a": True})))
    monkeypatch.setattr(L, "_SELECTION", L.NightSelection(hard))
    monkeypatch.setattr(L, "quiet_popen", lambda cmd, **kw: SlowProc(f"Saved {out}\n", 4))
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    watch = L.PresenceWatch(lambda: {"level": "present"})
    if yields:
        with pytest.raises(L.Yielded):
            L.run_bench("si-base", 1, None, watch, lambda m: None, poll_s=0.0)
    else:
        assert L.run_bench("si-base", 1, None, watch, lambda m: None, poll_s=0.0)["_saved"] == str(out)


def test_the_nights_summary_counts_the_hard_set_by_task_id():
    rows = [{"task": "desktop.a", "class": "office", "passed": False}, {"task": "browser.b", "class": "browser", "passed": True},
            {"task": "gen.open_close.002", "class": "desktop_control", "passed": True},
            {"task": "artifact.c", "class": "artifact_generation", "passed": True}]
    assert L.bench_summary({"results": rows})["hard"] == [2, 3]


def test_the_next_bench_is_told_when_the_last_one_acted(monkeypatch, tmp_path):
    """12-22: the held-out bench read the base bench's last click as the owner, and the night ended with 11 failures."""
    out = tmp_path / "r.json"
    out.write_text(json.dumps({**report({"a": True}), "quiet_at": 1234.5}))
    seen = bench_with(monkeypatch, L.NightSelection(True), f"Saved {out}\n")
    L.run_bench("si-base", 1, None, None, lambda m: None)
    assert "--quiet-since" not in seen["cmd"], "the night's first bench has nothing of its own to excuse"
    L.run_bench("si-heldout", 1, None, None, lambda m: None)
    assert seen["cmd"][seen["cmd"].index("--quiet-since") + 1] == "1234.5"


def test_only_input_newer_than_the_last_bench_is_him():
    import run_bench as RB
    present, now = (lambda idle: {"level": "present", "idle_seconds": idle}), 1000.0
    assert RB.owner_here(present(3.0), None, now) == "the owner is at the PC"
    assert RB.owner_here(present(3.0), now - 2.0, now) == "", "the input is the last bench's own"
    assert "since the last task" in RB.owner_here(present(3.0), now - 60.0, now)
    assert RB.owner_here({"level": "away", "idle_seconds": 700.0}, now - 900.0, now) == ""
    assert RB.owner_here({"level": "playing", "idle_seconds": 700.0}, now - 1.0, now) == "the owner is playing"
    assert RB.owner_here({}, now - 1.0, now), "a presence that cannot be read is a no"
