"""PLAN 10bd GW2 (REQUIREMENTS 11gb): the game check never goes quiet unnoticed.

On 2026-12-10 every deploy checked `/health`, which answered while the service's game check (its GPU courtesy loop) had
been dead for hours. What these tests hold, on fakes:
  * one round of the loop runs under a hard time limit; a round that runs out of time sends no beat (so the host agent's
    backstop takes over) and the loop goes on;
  * the heartbeat is stamped when the host has heard it; the service's /health carries the game check's state (starting,
    ok, stale, off), and so does the host agent's report (none, waiting after a restart, ok, stale, off);
  * `openfist_client check` has a "game check" line that fails when the game check is stale.
"""
import asyncio
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "host-control-agent"))
import gpu_backstop as B  # noqa: E402
import gpu_courtesy as G  # noqa: E402
import gpu_users as U  # noqa: E402
import model_residency as MR  # noqa: E402
import openfist_client as C  # noqa: E402

MAIN = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
HOST = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
CLIENT = (REPO / "host-control-agent" / "openfist_client.py").read_text(encoding="utf-8")
BEAT = {"courtesy": "on", "lent": "", "every": 20, "names": [], "pct": 25}


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    for k in ("OPENFIST_GPU_COURTESY", "OPENFIST_GPU_COURTESY_POLL_SECONDS"):
        monkeypatch.delenv(k, raising=False)
    MR.COURTESY.update(lent_to="", since=0.0, keep_alive="2m")
    G.STATE.update(busy=0, clear=0, last_full=0.0, apps=[], manual=False, last="", lent_at=0.0, first=False, rewarm_at=0.0,
                   started_at=0.0, beat_at=0.0, round_at=0.0)
    G._CFG.update(get_client=None, api=None, rewarm=None)
    del G._NOTES[:]
    yield
    MR.COURTESY.update(lent_to="", since=0.0)


class _Ports:
    def __init__(self, hang=False):
        self.hang, self.sent = hang, []

    async def execute_tool(self, tool, args, timeout_seconds):
        self.sent.append(dict(args))
        if self.hang:
            await asyncio.sleep(30)
        return {"ok": True, "result": {"ok": True, "quick": True, "gpu": {"util": 3.0}, "running": [], "beat": True}}

    def unwrap(self, raw):
        return raw.get("result")


# ============================================================================== the service's half
def test_a_round_that_hangs_ends_at_its_time_limit_and_sends_no_beat(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "round_seconds", lambda: 0.05)
    ports = _Ports(hang=True)
    assert asyncio.run(G.one_round(tmp_path / "m.db", ports)) == "timed out"
    assert G.STATE["beat_at"] == 0.0 and G.STATE["round_at"] == 0.0
    ports.hang = False                                      # the next round goes on as usual
    asyncio.run(G.one_round(tmp_path / "m.db", ports))
    assert G.STATE["beat_at"] > 0 and G.STATE["round_at"] > 0


def test_the_limit_leaves_room_for_a_full_look_and_a_lend():
    assert G.round_seconds() >= 90 and G.stale_seconds() == 120
    assert G.stale_seconds() == B.WINDOW_SECONDS               # the service calls it stale when the backstop would act


def test_the_services_health_says_starting_ok_stale_or_off(tmp_path, monkeypatch):
    db = tmp_path / "m.db"
    G.STATE["started_at"] = 1000.0
    assert G.health_state(db, now=1010.0)["state"] == "starting"
    assert G.health_state(db, now=1200.0)["state"] == "stale"           # started, never heard
    G.STATE["beat_at"] = 1190.0
    h = G.health_state(db, now=1200.0)
    assert h["state"] == "ok" and h["last_beat_s"] == 10 and h["stale_after_s"] == 120
    assert G.health_state(db, now=1400.0)["state"] == "stale"
    G.STATE["started_at"] = 0.0
    G.STATE["beat_at"] = 0.0
    assert G.health_state(db, now=5.0)["state"] == "stale"              # the loop never started
    monkeypatch.setenv("OPENFIST_GPU_COURTESY", "off")
    assert G.health_state(db, now=5.0)["state"] == "off"


def test_health_carries_it_and_the_loop_stamps_its_start():
    assert '"game_check": gpu_courtesy.health_state(str(get_memory_db_path())),' in MAIN
    src = (REPO / "openfist-service" / "gpu_courtesy.py").read_text(encoding="utf-8")
    loop = src[src.index("async def run_forever"):]
    assert 'STATE["started_at"] = time.time()' in loop and "one_round(" in loop


# ============================================================================== the host agent's half
class _Clock:
    def __init__(self, t=10_000.0):
        self.t = t

    def __call__(self):
        return self.t


def _bound(tmp_path, clock):
    return B.Backstop().bind(tmp_path / "gpu-backstop.json", env=lambda name, default="": default, users=lambda a: {"ok": False},
                             ps=lambda: [], unload=lambda n: (n, []), log=lambda line: None, clock=clock)


def test_the_agent_reports_none_ok_stale_off_and_waiting_after_a_restart(tmp_path):
    clock = _Clock()
    bs = _bound(tmp_path, clock)
    assert bs.status() == {"state": "none", "backstop": "on"}
    bs.beat(dict(BEAT))
    clock.t += 30
    s = bs.status()
    assert s["state"] == "ok" and s["beat_s"] == 30 and s["window_s"] == 120 and s["courtesy"] == "on"
    clock.t += 100
    assert bs.status()["state"] == "stale"
    again = _bound(tmp_path, clock)                     # restarted: a window for the loop to beat first
    assert again.status()["state"] == "waiting"
    clock.t += 121
    assert again.status()["state"] == "stale"
    again.beat(dict(BEAT, courtesy="off"))
    assert again.status()["state"] == "off"


def test_the_agents_report_carries_it():
    detail = HOST[HOST.index("def health_detail()"):]
    assert '"game_check": gpu_backstop.BACKSTOP.status(),' in detail[:detail.index("def ", 10)]


# ============================================================================== `openfist_client check`
def test_check_has_a_game_check_line_that_fails_when_stale():
    assert 'game_check_line(client.request("GET", "/health/detail"))' in CLIENT and 'ck.step("game check", game_check)' in CLIENT
    assert C.game_check_line({"game_check": {"state": "ok", "beat_s": 12, "courtesy": "on", "backstop": "on"}}).startswith("ok: heard 12 s ago")
    assert "no stack" in C.game_check_line({"game_check": {"state": "none", "backstop": "on"}})
    assert "older" in C.game_check_line({"status": "ok"})
    with pytest.raises(AssertionError, match="stale"):
        C.game_check_line({"game_check": {"state": "stale", "beat_s": 400, "window_s": 120, "backstop": "on"}})


def test_a_round_through_the_real_agent_stamps_the_beat_the_agent_heard(tmp_path):
    clock = _Clock()
    bs = _bound(tmp_path, clock)

    class _Agent(_Ports):
        async def execute_tool(self, tool, args, timeout_seconds):
            return {"ok": True, "result": U.users(args, run=lambda argv, timeout: "3, 100, 24576\n", backstop=bs)}

    asyncio.run(G.one_round(tmp_path / "m.db", _Agent()))
    assert bs.status()["state"] == "ok" and G.health_state(tmp_path / "m.db")["state"] == "ok"
