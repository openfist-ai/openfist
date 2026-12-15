"""PLAN 10bd GW3 (REQUIREMENTS 11gb): heavy work waits for his games.

On 2026-12-10 the queue's builds, full test runs and a service rebuild ran through his evening while a game of his was on
the card, with nothing asking whether he was playing. What these tests hold, on fakes:
  * one game check (`busy_guard.why_playing`): the card lent by the courtesy, a program he named running, or one of his
    programs using the card by the courtesy's own rule (one copy of the rule in the service, held equal to the host
    agent's backstop by test_gw1); a look that fails blocks, it never says "clear";
  * a quick look first and the full look only when the card is busy, in the service (gpu_courtesy.why_playing_now) and
    on the host (busy_guard.game_check), never carrying the courtesy's beat;
  * the night's start gate, a self change's guards and the scheduled bench wait while he plays; the cycle gives up a
    trial while he plays and never holds a restore on a game; the ship gate checks his games;
  * `loop.py playing`, the check the scheduled queue runs at its guard: exit 0 clear, 1 his game, 2 could not tell.
"""
import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
for sub in ("openfist-service", "scripts/selfimprove", "scripts/bench", "host-control-agent"):
    sys.path.insert(0, str(REPO / sub))
import busy_guard as BG  # noqa: E402
import gpu_backstop as GB  # noqa: E402
import gpu_courtesy as G  # noqa: E402
import ledger  # noqa: E402
import model_residency as MR  # noqa: E402
import reliability as R  # noqa: E402
import self_change as SC  # noqa: E402
import self_loop as S  # noqa: E402
import loop as L  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("openfist-service/*.py",)

QUIET = {"ok": True, "quick": True, "gpu": {"util": 3.0, "mem_used_mb": 2100.0, "mem_total_mb": 24576.0}, "running": []}
BUSY = {"ok": True, "quick": True, "gpu": {"util": 71.0, "mem_used_mb": 21000.0, "mem_total_mb": 24576.0}, "running": []}
GAME = {"ok": True, "source": "windows counters", "processes": [
    {"pid": 1, "name": "BigGame", "three_d": 62.0, "compute": 0.0, "vram_gb": 9.1},
    {"pid": 2, "name": "dwm", "three_d": 3.0, "compute": 0.0, "vram_gb": 3.5},
    {"pid": 3, "name": "vmmem", "three_d": 0.0, "compute": 40.0, "vram_gb": 18.0}]}
MINE = {"ok": True, "source": "windows counters", "processes": [
    {"pid": 3, "name": "vmmem", "three_d": 0.0, "compute": 90.0, "vram_gb": 18.0},
    {"pid": 2, "name": "dwm", "three_d": 4.0, "compute": 0.0, "vram_gb": 3.5}]}
NOW = datetime(2026, 12, 10, 10, 40, tzinfo=timezone.utc)
SVC = REPO / "openfist-service"


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.delenv("OPENFIST_GPU_COURTESY_3D_PERCENT", raising=False)
    monkeypatch.delenv("OPENFIST_GPU_COURTESY", raising=False)
    monkeypatch.setattr(L, "_beat_state", lambda: {})       # never the live beat file
    MR.COURTESY.update(lent_to="", since=0.0, keep_alive="2m")
    G.STATE.update(manual=False, apps=[])
    yield
    MR.COURTESY.update(lent_to="", since=0.0)


class Host:
    """The host agent as the service reaches it (the runner's envelope): the two looks, jobs, presence, run_script."""

    def __init__(self, db="", quick=None, full=None, fail=False):
        self.db_path = str(db)
        self.quick, self.full, self.fail = quick or QUIET, full or GAME, fail
        self.calls = []

    async def execute_tool(self, tool, args, timeout_seconds=None):
        self.calls.append((tool, dict(args)))
        if tool == "gpu_users":
            if self.fail:
                raise ConnectionError("the host could not be reached")
            return {"ok": True, "tool": tool, "result": self.quick if args.get("quick") else self.full}
        if tool == "job_list":
            return {"ok": True, "result": {"ok": True, "jobs": [], "queue": []}}
        if tool == "owner_presence":
            return {"ok": True, "result": {"ok": True, "level": "away", "idle_seconds": 9000, "playing": False}}
        if tool == "run_script":
            return {"ok": True, "result": {"ok": True, "detached": True, "pid": 9, "log": "bench.log"}}
        raise AssertionError(tool)

    async def execute_owner_tool(self, tool, args, timeout_seconds=None):
        self.calls.append(("owner", tool))
        return {"ok": True, "result": {"ok": True, "installed": True, "version": "2.0"}}

    def looks(self):
        return [a for t, a in self.calls if t == "gpu_users"]


def run(coro):
    return asyncio.run(coro)


# ============================================================================== one rule, one check
def test_the_courtesys_rule_is_busy_guards_one_copy():
    procs = GAME["processes"] + MINE["processes"] + [{"name": "chrome", "three_d": 80.0}, {"name": "Godot.exe", "three_d": 1.0}]
    assert G.IGNORE is BG.IGNORE and (G.APP_VRAM_GB, G.APP_VRAM_3D, G.BUSY_UTIL) == (BG.APP_VRAM_GB, BG.APP_VRAM_3D, BG.BUSY_UTIL)
    assert G.owner_apps(procs, ["godot"]) == BG.owner_apps(procs, ["godot"], G.app_3d_percent())
    assert [a["name"] for a in BG.owner_apps(procs, ["godot"], 25.0)] == ["BigGame", "Godot"]
    assert [a["name"] for a in GB.owner_apps(procs, ["godot"], 25.0)] == ["BigGame", "Godot"], "the host agent's backstop agrees"
    src = (SVC / "gpu_courtesy.py").read_text(encoding="utf-8")
    body = src.split("def owner_apps(", 1)[1].split("\ndef ", 1)[0]
    assert "busy_guard.owner_apps(" in body and "three_d" not in body, "the courtesy delegates; it keeps no rule of its own"
    rules = sorted(p.name for p in SVC.glob("*.py") if "IGNORE = frozenset(" in p.read_text(encoding="utf-8")
                   or "IGNORE = {" in p.read_text(encoding="utf-8"))
    assert rules == ["busy_guard.py"], f"one copy of the never-his-program list in the service: {rules}"


@pytest.mark.parametrize("lent,quick,full,want", [
    ("BigGame", None, None, "the card is lent to BigGame"),
    ("", None, None, BG.LOOK_FAILED),
    ("", {"ok": False, "error": "x"}, None, BG.LOOK_FAILED),
    ("", {**QUIET, "running": ["godot"]}, None, "godot is running"),
    ("", QUIET, None, ""),
    ("", {"ok": True, "quick": True, "gpu": None, "running": []}, None, ""),     # no totals: quiet, as the courtesy reads it
    ("", BUSY, GAME, "BigGame is using the graphics card (62% of the 3D engine)"),
    ("", BUSY, MINE, ""),                                                         # busy with OpenFist's own model
    ("", BUSY, {"ok": False, "error": "counters"}, BG.LOOK_FAILED),
    ("", BUSY, None, BG.LOOK_FAILED),
])
def test_why_playing_in_his_words(lent, quick, full, want):
    got = BG.why_playing(lent, quick, full, ["godot"], 25.0)
    assert got.startswith(want) if want else got == ""
    assert BG.unknown(got) == want.startswith(BG.LOOK_FAILED)


def test_a_quick_look_first_and_the_full_look_only_when_the_card_is_busy():
    def caller(quick, full):
        seen = []

        def call(tool, args):
            seen.append(dict(args))
            return quick if args.get("quick") else full
        return seen, call

    seen, call = caller(QUIET, GAME)
    assert BG.game_check(call, "", ["godot"], 25.0) == "" and seen == [{"quick": True, "names": ["godot"]}]
    seen, call = caller(BUSY, GAME)
    assert "BigGame" in BG.game_check(call) and seen == [{"quick": True, "names": []}, {}]
    seen, call = caller(None, None)                       # the host could not be asked
    assert BG.unknown(BG.game_check(call)) and len(seen) == 1
    seen, call = caller(QUIET, GAME)
    assert BG.game_check(call, lent="one of your programs").startswith("the card is lent") and seen == [], "lent: no look"


def test_the_beat_says_lent_only_while_it_is_fresh():
    beat = {"courtesy": "on", "lent": "manual", "every": 20.0, "names": ["Godot"], "pct": 30.0, "at": 1000.0}
    assert BG.beat_view(beat, 1060.0) == ('you (you said "free the GPU")', ["Godot"], 30.0)
    assert BG.beat_view({**beat, "lent": "auto"}, 1060.0)[0] == "one of your programs"
    assert BG.beat_view(beat, 1000.0 + 121.0)[0] == "", "a stopped service never holds heavy work forever"
    assert BG.beat_view({**beat, "courtesy": "off"}, 1060.0)[0] == ""
    assert BG.beat_view({}, 1060.0) == ("", [], BG.DEFAULT_3D_PERCENT)
    assert BG.BEAT_STALE_S == GB.WINDOW_SECONDS, "stale when the backstop calls it stale"


# ============================================================================== the service: the night, a self change, the bench
def test_the_services_check_looks_twice_at_most_and_never_carries_the_beat(tmp_path):
    db = tmp_path / "m.db"
    host = Host(db)
    assert run(G.why_playing_now(db, host)) == "" and len(host.looks()) == 1
    host = Host(db, quick=BUSY)
    token = G._BEAT.set({"beat": {"courtesy": "on"}, "sent": False})     # even inside a round of the loop
    try:
        assert "BigGame" in run(G.why_playing_now(db, host))
    finally:
        G._BEAT.reset(token)
    assert [("beat" in a) for a in host.looks()] == [False, False]
    assert BG.unknown(run(G.why_playing_now(db, Host(db, fail=True)))), "a host that cannot be asked is not 'clear'"
    MR.COURTESY.update(lent_to="BigGame")
    host = Host(db)
    assert run(G.why_playing_now(db, host)) == "the card is lent to BigGame" and host.looks() == []


def test_the_night_waits_for_his_game_in_every_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(S.reliability, "running_run", lambda db: None)
    monkeypatch.setitem(S._STATE, "asked", 0.0)
    db = tmp_path / "m.db"
    for mode in ("night", "asked", "ship"):
        why = run(S._not_ready(db, Host(db, quick=BUSY), mode, NOW))
        assert why.startswith("BigGame is using the graphics card"), (mode, why)
    monkeypatch.setitem(S._STATE, "asked", 0.0)
    assert run(S._not_ready(db, Host(db), "night", NOW)) == "", "a quiet card and nobody home: the night starts"


def test_a_self_change_waits_for_his_game(tmp_path, monkeypatch):
    db = tmp_path / "m.db"
    checks, _ = run(SC.guards(db, Host(db, quick=BUSY), NOW, stop_at_first=False))
    last = checks[-1]
    assert last["guard"] == "his games" and not last["ok"] and "BigGame" in last["said"]
    checks, _ = run(SC.guards(db, Host(db), NOW, stop_at_first=False))
    assert checks[-1] == {"guard": "his games", "ok": True, "said": "no program of yours is using the graphics card"}


def test_the_scheduled_bench_waits_for_his_game_and_his_own_ask_does_not(tmp_path):
    db = tmp_path / "m.db"
    host = Host(db, quick=BUSY)
    out = run(R.bench_scheduled(host))
    assert out["ok"] and out["summary"].startswith("Skipped the scheduled bench: BigGame")
    assert not [c for c in host.calls if c[0] == "run_script"], "nothing started"
    assert any(e["action"] == "bench.start" and "skipped" in e["summary"] for e in ledger.recent(str(db), limit=5))
    host = Host(db)
    assert run(R.bench_scheduled(host))["ok"] and [c for c in host.calls if c[0] == "run_script"]
    src = (SVC / "reliability.py").read_text(encoding="utf-8")
    assert "why_playing_now" not in src.split("async def start(", 1)[1].split("\nasync def ", 1)[0], \
        "a bench he asks for is his word: only the scheduled one waits"


# ============================================================================== the host: the cycle, the ship gate, the queue
def test_the_cycle_gives_up_a_trial_while_he_plays_and_never_holds_a_restore(monkeypatch):
    logs = []
    with pytest.raises(L.Yielded) as e:
        L.wait_for_quiet(logs.append, 120, listing=lambda: {"jobs": []}, sleep=lambda s: None,
                         game=lambda: "BigGame is using the graphics card (62% of the 3D engine)")
    assert "BigGame" in str(e.value) and any("BigGame" in m for m in logs)

    def never():
        raise AssertionError("a restore never asks about games")
    L.wait_for_quiet(logs.append, None, listing=lambda: {"jobs": []}, sleep=lambda s: None, game=never)
    L.wait_for_quiet(logs.append, 120, listing=lambda: {"jobs": []}, sleep=lambda s: None, game=lambda: "")


def _host(quick, full):
    def call(tool, args):
        assert tool == "gpu_users"
        return quick if args.get("quick") else full
    return call


@pytest.mark.parametrize("quick,full,beat,code,word", [
    (QUIET, GAME, {}, 0, "clear"),
    (BUSY, MINE, {}, 0, "clear"),
    (BUSY, GAME, {}, 1, "in use: BigGame"),
    ({**QUIET, "running": ["godot"]}, None, {"names": ["Godot"]}, 1, "in use: godot"),
    (QUIET, GAME, "lent", 1, "in use: the card is lent"),
    (None, None, {}, 2, "unknown: "),
    (BUSY, None, {}, 2, "unknown: "),
])
def test_loop_playing_is_the_queues_check(monkeypatch, capsys, quick, full, beat, code, word):
    import time
    if beat == "lent":
        beat = {"courtesy": "on", "lent": "auto", "every": 20.0, "names": [], "pct": 25.0, "at": time.time()}
    monkeypatch.setattr(L, "_host_call", _host(quick, full))
    monkeypatch.setattr(L, "_beat_state", lambda: beat)
    assert L.main(["playing"]) == code
    assert capsys.readouterr().out.startswith(word)


def test_the_host_side_reads_the_beat_where_the_agent_writes_it(tmp_path, monkeypatch):
    monkeypatch.undo()
    jobs = tmp_path / "evaluation" / "detached"
    jobs.mkdir(parents=True)
    (jobs.parent / "gpu-backstop.json").write_text('{"courtesy": "on", "lent": "manual", "at": 1.0}', encoding="utf-8")
    monkeypatch.setenv("OPENFIST_HOST_JOBS_DIR", str(jobs))
    assert L._beat_state()["lent"] == "manual"
    host = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    assert 'JOBS_DIR.parent / "gpu-backstop.json"' in host and 'os.getenv("OPENFIST_HOST_JOBS_DIR"' in host


def test_every_heavy_start_reads_the_one_game_check():
    def body(path, name):
        src = (REPO / path).read_text(encoding="utf-8")
        return src.split(name, 1)[1].split("\ndef ", 1)[0].split("\nasync def ", 1)[0]
    assert "gpu_courtesy.why_playing_now(" in body("openfist-service/self_loop.py", "async def _not_ready(")
    assert "gpu_courtesy.why_playing_now(" in body("openfist-service/self_change.py", "async def guards(")
    assert "gpu_courtesy.why_playing_now(" in body("openfist-service/reliability.py", "async def bench_scheduled(")
    for fn in ("def wait_for_quiet(", "def cmd_ship_change(", "def cmd_playing("):
        assert "host_game_check" in body("scripts/selfimprove/loop.py", fn), fn
    deciders = sorted(p.name for p in SVC.glob("*.py") if "busy_guard.why_playing(" in p.read_text(encoding="utf-8"))
    assert deciders == ["gpu_courtesy.py"], "the service decides 'playing' in one place"
