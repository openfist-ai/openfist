"""PLAN 10bd GW1 (REQUIREMENTS 11gb): the host agent is the game check's backstop.

On 2026-12-10 the service's GPU courtesy loop stopped calling the host agent for three hours while the owner played and
nothing noticed. What these tests hold, on fakes (no Ollama, no GPU, no service):
  * every round of the courtesy loop carries a beat to the host (on its look, else on a quick look of its own); a look the
    owner asked for carries none;
  * with the service's path to the agent cut and a game on the card, the agent unloads every model once the beats have
    been silent for the window (two minutes, or three of the loop's intervals), logs a line and keeps a note;
  * it stays out of the way when the beats are fresh, nothing is loaded, the card is quiet, the courtesy is off, the card
    was lent by hand, the setting is off, or no beat ever came; an agent restart gives the loop a full window first;
  * the next beat takes the note back: the service writes a `gpu.backstop` ledger line and lends the card;
  * the agent's rule for "his program" is the service's rule.
"""
import asyncio
import json
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "host-control-agent"))
import gpu_backstop as B  # noqa: E402
import gpu_courtesy as G  # noqa: E402
import gpu_users as U  # noqa: E402
import ledger as L  # noqa: E402
import model_residency as MR  # noqa: E402

HOST = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
GAME = [{"pid": 7, "name": "ArmaReforgerSteam", "title": "", "three_d": 88.0, "compute": 0.0, "vram_gb": 6.1},
        {"pid": 8, "name": "vmwp", "title": "", "three_d": 0.0, "compute": 1.0, "vram_gb": 18.5},
        {"pid": 9, "name": "dwm", "title": "", "three_d": 3.0, "compute": 0.0, "vram_gb": 0.9}]
QUIET = [GAME[1], GAME[2]]


class _Clock:
    def __init__(self, t=10_000.0):
        self.t = t

    def __call__(self):
        return self.t


class _Host:
    """The PC as the backstop sees it: Ollama's loaded models, the card's load, the programs on it."""
    def __init__(self, models=("gemma4:26b",), util=92.0, procs=GAME, running=()):
        self.models, self.util, self.procs, self.running = list(models), util, list(procs), list(running)
        self.looks, self.unloads, self.lines = [], [], []

    def users(self, args):
        self.looks.append("quick" if args.get("quick") else "full")
        if args.get("quick"):
            names = [str(n).lower() for n in args.get("names") or []]
            return {"ok": True, "quick": True, "gpu": {"util": self.util},
                    "running": [n for n in names if any(r.lower().startswith(n) for r in self.running)]}
        return {"ok": True, "gpu": {"util": self.util}, "processes": list(self.procs)}

    def ps(self):
        return list(self.models)

    def unload(self, names):
        self.unloads.append(list(names))
        self.models = []
        return list(names), []


def _bound(tmp_path, host, clock, env=None):
    env = dict(env or {})
    return B.Backstop().bind(tmp_path / "gpu-backstop.json", env=lambda name, default="": env.get(name, default),
                             users=host.users, ps=host.ps, unload=host.unload, log=host.lines.append, clock=clock)


BEAT = {"courtesy": "on", "lent": "", "every": 20, "names": [], "pct": 25}


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    for k in ("OPENFIST_GPU_COURTESY", "OPENFIST_GPU_COURTESY_3D_PERCENT", "OPENFIST_GPU_COURTESY_POLL_SECONDS"):
        monkeypatch.delenv(k, raising=False)
    MR.COURTESY.update(lent_to="", since=0.0, keep_alive="2m")
    G.STATE.update(busy=0, clear=0, last_full=0.0, apps=[], manual=False, last="", lent_at=0.0, first=False, rewarm_at=0.0)
    G._CFG.update(get_client=None, api=None, rewarm=None)
    del G._NOTES[:]
    yield
    MR.COURTESY.update(lent_to="", since=0.0)
    del G._NOTES[:]


# ============================================================================== the rule is the service's rule
def test_the_agents_rule_for_his_program_is_the_services_rule():
    assert B.IGNORE == frozenset(G.IGNORE)
    assert (B.APP_VRAM_GB, B.APP_VRAM_3D, B.BUSY_UTIL) == (G.APP_VRAM_GB, G.APP_VRAM_3D, G.BUSY_UTIL)
    procs = GAME + [{"name": "chrome", "three_d": 70.0, "vram_gb": 1.0}, {"name": "Godot_v4.7", "three_d": 0.0, "vram_gb": 0.2},
                    {"name": "blender", "three_d": 6.0, "vram_gb": 2.0}]
    for named in ([], ["godot"], ["chrome.exe"]):
        assert [a["name"] for a in B.owner_apps(procs, named, 25.0)] == [a["name"] for a in G.owner_apps(procs, named)]


# ============================================================================== the backstop acts
def test_the_path_cut_and_a_game_on_the_card_the_models_are_unloaded_within_the_window(tmp_path):
    clock, host = _Clock(), _Host()
    bs = _bound(tmp_path, host, clock)
    clock.t += 30
    assert bs.beat(dict(BEAT)) == []
    clock.t += 100                                     # 100 s of silence: inside the window
    assert bs.tick() == "fresh" and host.looks == [] and host.unloads == []
    clock.t += 25                                      # 125 s: past it
    assert bs.tick() == "unloaded"
    assert host.unloads == [["gemma4:26b"]] and host.looks == ["quick", "full"]
    assert len(host.lines) == 1 and "ArmaReforgerSteam" in host.lines[0] and "gemma4:26b" in host.lines[0]
    saved = json.loads((tmp_path / "gpu-backstop.json").read_text(encoding="utf-8"))
    assert saved["notes"][0]["apps"] == ["ArmaReforgerSteam"] and saved["notes"][0]["silent_s"] == 125
    clock.t += 20                                      # nothing left on the card: no look, no second unload
    assert bs.tick() == "nothing loaded" and host.unloads == [["gemma4:26b"]]


def test_a_program_he_named_is_enough_without_the_counters(tmp_path):
    clock, host = _Clock(), _Host(util=3.0, procs=QUIET, running=["Godot_v4.7.2-stable_mono_win64"])
    bs = _bound(tmp_path, host, clock)
    bs.beat({**BEAT, "names": ["Godot"]})
    clock.t += 130
    assert bs.tick() == "unloaded" and host.looks == ["quick"]


def test_a_slow_loop_gets_three_of_its_intervals(tmp_path):
    clock, host = _Clock(), _Host()
    bs = _bound(tmp_path, host, clock)
    bs.beat({**BEAT, "every": 60})
    clock.t += 170
    assert bs.tick() == "fresh"
    clock.t += 15
    assert bs.tick() == "unloaded"


# ============================================================================== ... and stays out of the way
@pytest.mark.parametrize("beat,env,want", [
    (dict(BEAT, courtesy="off"), {}, "courtesy off"),           # "keep your model loaded"
    (dict(BEAT, lent="manual"), {}, "lent by hand"),            # "free the GPU": questions may load and answer meanwhile
    (dict(BEAT), {"OPENFIST_GPU_BACKSTOP": "off"}, "off"),       # the setting
    (None, {}, "no beat yet"),                                  # this agent serves no stack (a staging agent)
])
def test_it_does_nothing_when_it_should_not(tmp_path, beat, env, want):
    clock, host = _Clock(), _Host()
    bs = _bound(tmp_path, host, clock, env)
    if beat is not None:
        bs.beat(beat)
    clock.t += 3600
    assert bs.tick() == want and host.looks == [] and host.unloads == []


def test_nothing_loaded_costs_no_look_and_a_quiet_card_no_full_look(tmp_path):
    clock = _Clock()
    empty = _Host(models=())
    bs = _bound(tmp_path, empty, clock)
    bs.beat(dict(BEAT))
    clock.t += 300
    assert bs.tick() == "nothing loaded" and empty.looks == []
    quiet = _Host(util=4.0, procs=QUIET)
    bs = _bound(tmp_path / "q", quiet, clock)
    bs.beat(dict(BEAT))
    clock.t += 300
    assert bs.tick() == "card free" and quiet.looks == ["quick"] and quiet.unloads == []


def test_only_its_own_programs_on_a_busy_card_is_not_a_game(tmp_path):
    clock, host = _Clock(), _Host(util=95.0, procs=QUIET)        # the model answering a question: vmwp, not his program
    bs = _bound(tmp_path, host, clock)
    bs.beat(dict(BEAT))
    clock.t += 300
    assert bs.tick() == "card free" and host.looks == ["quick", "full"] and host.unloads == []
    clock.t += 20                                               # the full look waits a minute
    assert bs.tick() == "card free" and host.looks == ["quick", "full", "quick"]


def test_an_agent_restart_keeps_the_last_beat_and_gives_the_loop_a_full_window_first(tmp_path):
    clock, host = _Clock(), _Host()
    bs = _bound(tmp_path, host, clock)
    bs.beat(dict(BEAT))                                         # the first beat is written down
    clock.t += 3 * 3600                                         # the loop died hours ago; the agent restarts now
    again = _bound(tmp_path, host, clock)
    assert again.state["courtesy"] == "on"
    assert again.tick() == "fresh"
    clock.t += 121
    assert again.tick() == "unloaded"


# ============================================================================== the note goes back on the next beat
def test_the_next_beat_takes_the_note_back_once(tmp_path):
    clock, host = _Clock(), _Host()
    bs = _bound(tmp_path, host, clock)
    bs.beat(dict(BEAT))
    clock.t += 200
    assert bs.tick() == "unloaded"
    run = lambda argv, timeout: "5, 2000, 24576\n"            # noqa: E731 -- nvidia-smi's totals
    first = U.users({"quick": True, "names": [], "beat": dict(BEAT)}, run=run, backstop=bs)
    assert first["ok"] and first["beat"] is True and first["backstop"][0]["unloaded"] == ["gemma4:26b"]
    again = U.users({"quick": True, "names": [], "beat": dict(BEAT)}, run=run, backstop=bs)
    assert again["beat"] is True and "backstop" not in again
    plain = U.users({"quick": True, "names": []}, run=run, backstop=bs)      # not a beat: an ordinary look
    assert "beat" not in plain and "backstop" not in plain
    assert "beat" not in U.users({"quick": True, "beat": dict(BEAT)}, run=run)  # no backstop given (a scoped key)


def test_a_look_that_fails_after_its_beat_gives_the_notes_back(tmp_path):
    clock, host = _Clock(), _Host()
    bs = _bound(tmp_path, host, clock)
    bs.beat(dict(BEAT))
    clock.t += 200
    bs.tick()

    def boom(argv, timeout):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        U.users({"quick": True, "beat": dict(BEAT)}, run=boom, backstop=bs)
    assert len(bs.beat(dict(BEAT))) == 1


def test_only_the_master_keys_beat_counts_and_the_agent_starts_the_backstop():
    assert "gpu_users.users(args, backstop=gpu_backstop.BACKSTOP if CURRENT_KEY.get().master else None)" in HOST
    start = HOST[HOST.index("def on_startup"):HOST.index("_UPKEEP_STOP = threading.Event()")]
    assert 'gpu_backstop.BACKSTOP.bind(JOBS_DIR.parent / "gpu-backstop.json"' in start and "start_in_background(_GPU_BACKSTOP_STOP)" in start
    stop = HOST[HOST.index("def on_shutdown"):HOST.index("def public_health")]
    assert "_GPU_BACKSTOP_STOP.set()" in stop


def test_the_loop_survives_a_failing_look_and_stops_when_asked(tmp_path):
    clock, host = _Clock(), _Host()
    bs = _bound(tmp_path, host, clock)
    bs.ps = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    bs.beat(dict(BEAT))
    clock.t += 300
    stop = threading.Event()
    old = B.TICK_SECONDS
    B.TICK_SECONDS = 0.01
    try:
        t = threading.Thread(target=bs.run_forever, args=(stop,), daemon=True)
        t.start()
        threading.Event().wait(0.1)
        stop.set()
        t.join(2)
    finally:
        B.TICK_SECONDS = old
    assert not t.is_alive() and len(host.lines) == 1 and "look failed" in host.lines[0]


# ============================================================================== the service's half
class _Ollama:
    def __init__(self, models=("gemma4:26b",)):
        self.models = list(models)

    async def get(self, url, timeout=None):
        models = [{"model": m, "name": m, "size_vram": 18 * 2 ** 30} for m in self.models]
        return type("R", (), {"json": lambda _s: {"models": models}, "raise_for_status": lambda _s: None})()

    async def post(self, url, json=None, timeout=None):
        if json.get("keep_alive") == 0 and json["model"] in self.models:
            self.models.remove(json["model"])
        return type("R", (), {"json": lambda _s: {}, "raise_for_status": lambda _s: None})()


class _AgentPorts:
    """The service's path to a real agent: its gpu_users with the backstop (the agent's own fakes behind it)."""
    def __init__(self, bs, util=5.0, running=()):
        self.bs, self.util, self.running = bs, util, list(running)
        self.sent = []

    async def execute_tool(self, tool, args, timeout_seconds):
        assert tool == "gpu_users"
        self.sent.append(dict(args))

        def run(argv, timeout):
            if argv[0] == "nvidia-smi":
                return f"{self.util}, 20000, 24576\n"
            return "".join(f'"{r}.exe","1","Console","1","1 K"\n' for r in self.running)
        return {"ok": True, "result": U.users(args, run=run, backstop=self.bs)}

    def unwrap(self, raw):
        return raw.get("result")


def _configure(models):
    ollama = _Ollama(models)

    async def get_client():
        return ollama

    async def rewarm():
        return None

    G.configure(get_client, lambda: "http://llm:11434", rewarm)
    MR._PS["at"] = 0.0
    return ollama


def test_every_round_carries_a_beat_and_a_look_he_asked_for_does_not(tmp_path):
    db = tmp_path / "m.db"
    clock, host = _Clock(), _Host()
    bs = _bound(tmp_path, host, clock)
    _configure(("gemma4:26b",))
    ports = _AgentPorts(bs)
    assert asyncio.run(G.one_round(db, ports)) == "quiet"            # the round's own look carries the beat
    assert [("beat" in a, a.get("quick")) for a in ports.sent] == [(True, True)]
    assert bs.state["courtesy"] == "on" and bs.state["every"] == 20.0
    _configure(())                                                    # nothing loaded: the round looks at nothing...
    MR._PS["at"] = 0.0
    assert asyncio.run(G.one_round(db, ports)) == "nothing on the card"
    assert ports.sent[-1] == {"quick": True, "names": [], "beat": G.beat_args(db)}   # ...so it beats on a quick look
    asyncio.run(G._tool(ports, {}, 45))                               # "what's using my GPU": no beat
    assert "beat" not in ports.sent[-1]
    G.STATE["manual"] = True
    MR.COURTESY.update(lent_to="you")
    assert G.beat_args(db)["lent"] == "manual"


def test_when_the_service_is_back_the_ledger_says_so_and_the_card_stays_lent(tmp_path):
    db = tmp_path / "m.db"
    clock, host = _Clock(), _Host()
    bs = _bound(tmp_path, host, clock)
    bs.beat(dict(BEAT))
    clock.t += 3 * 3600                         # the service was silent while he played; the agent stepped in
    assert bs.tick() == "unloaded"
    _configure(())
    ports = _AgentPorts(bs, util=90.0, running=["ArmaReforgerSteam"])
    asyncio.run(G.one_round(db, ports))
    with L._conn(str(db)) as conn:
        rows = conn.execute("SELECT action, target, summary FROM ledger WHERE source='gpu_courtesy' ORDER BY id").fetchall()
    assert [r[0] for r in rows] == ["gpu.backstop", "gpu.lend"]
    assert rows[0][1] == "ArmaReforgerSteam" and "stalled" in rows[0][2] and "gemma4:26b" in rows[0][2]
    assert MR.lent_to() == "ArmaReforgerSteam"
    asyncio.run(G.one_round(db, ports))         # the note was delivered once
    with L._conn(str(db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ledger WHERE action='gpu.backstop'").fetchone()[0] == 1


def test_a_round_that_cannot_reach_the_host_still_ends(tmp_path):
    class _Down:
        async def execute_tool(self, tool, args, timeout_seconds):
            raise ConnectionError("no host")

    _configure(())
    assert asyncio.run(G.one_round(tmp_path / "m.db", _Down())) == "nothing on the card"


def test_the_setting_is_declared():
    assert "OPENFIST_GPU_BACKSTOP=on" in (REPO / ".env.example").read_text(encoding="utf-8")
