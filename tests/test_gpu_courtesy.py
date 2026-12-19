"""11dv -- GPU courtesy: OpenFist's model is a guest on the owner's graphics card.

Alex, 2026-10-30: "running openfist pegs my GPU. Running a modern high performance video game + openfist = ~14-15 fps"
(ArmaReforgerWorkbenchSteamDiag.exe). Measured: OpenFist's compute < 1 %, the game 94 % of the 3D engine, OpenFist's
pinned model (in the Docker VM, vmwp) 18.5 GB of 24 GB, the game 2.8 GB. What these tests hold:
  * the measurement reads as "the game is the owner's program; vmwp, dwm and the browser are not";
  * a busy card for two looks -> one full look -> the card is lent: every model unloaded, nothing pinned, tasks and the
    embedding backfill wait; three looks after the game closes it is taken back and the main model warmed;
  * a program the owner named is lent the card the moment it runs; "free the GPU" holds until he takes it back;
  * a quiet card or nothing loaded costs no full look.
"""
import asyncio
import io
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "host-control-agent"))
import gpu_courtesy as G  # noqa: E402
import gpu_users as U  # noqa: E402
import ledger as L  # noqa: E402
import model_residency as MR  # noqa: E402
import task_engine as TE  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()

# The 2026-10-30 measurement, as the host's counters returned it (bytes of dedicated memory).
MEASURED = json.dumps({"gpu": {"util": 44, "mem_used_mb": 23722, "mem_total_mb": 24576}, "processes": [
    {"pid": 1280, "name": "csrss", "title": "", "three_d": 0.1, "compute": 0, "vram": 272404480},
    {"pid": 2896, "name": "dwm", "title": "", "three_d": 0.1, "compute": 0, "vram": 21472526336},
    {"pid": 8552, "name": "vmwp", "title": "", "three_d": 0, "compute": 0, "vram": 19902402560},
    {"pid": 22664, "name": "Discord", "title": "", "three_d": 0, "compute": 0, "vram": 753598464},
    {"pid": 61992, "name": "ArmaReforgerWorkbenchSteamDiag", "title": "World Editor - DemoSurvival/Worlds/DemoEveron.ent",
     "three_d": 36.2, "compute": 0, "vram": 2910650368},
    {"pid": 63820, "name": "DuckDuckGo", "title": "Comparing Godot And UE5 Graphics - DuckDuckGo", "three_d": 0, "compute": 0, "vram": 253341696}]})


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    for k in ("OPENFIST_GPU_COURTESY", "OPENFIST_GPU_COURTESY_3D_PERCENT", "OPENFIST_GPU_COURTESY_KEEP_ALIVE"):
        monkeypatch.delenv(k, raising=False)
    MR.COURTESY.update(lent_to="", since=0.0, keep_alive="2m")
    G.STATE.update(busy=0, clear=0, last_full=0.0, apps=[], manual=False, last="", lent_at=0.0, first=False, rewarm_at=0.0,
                   rewarm_wait=0.0, lends=[])
    MR.COURTESY.pop("looking", None)
    G._CFG.update(get_client=None, api=None, rewarm=None)
    yield
    MR.COURTESY.update(lent_to="", since=0.0)


# ============================================================================== the host's measurement
def test_the_counters_parse_busiest_first_in_gb():
    r = U.parse_windows(MEASURED)
    assert r["ok"] and r["gpu"]["util"] == 44
    assert r["processes"][0]["name"] == "ArmaReforgerWorkbenchSteamDiag" and r["processes"][0]["vram_gb"] == 2.71
    assert {p["name"] for p in r["processes"]} >= {"vmwp", "dwm"}


def test_the_game_is_the_owners_program_and_the_rest_are_not():
    apps = G.owner_apps(U.parse_windows(MEASURED)["processes"], [])
    assert [a["name"] for a in apps] == ["ArmaReforgerWorkbenchSteamDiag"]


def test_a_browser_video_is_not_a_reason_unless_named():
    procs = [{"name": "chrome", "three_d": 60.0, "vram_gb": 1.0}, {"name": "obs64", "three_d": 30.0, "vram_gb": 0.5}]
    assert [a["name"] for a in G.owner_apps(procs, [])] == ["obs64"]
    assert [a["name"] for a in G.owner_apps(procs, ["chrome.exe"])] == ["chrome", "obs64"]


def test_quick_mode_reads_totals_and_named_programs_without_powershell():
    calls = []

    def run(argv, timeout):
        calls.append(argv[0])
        if argv[0] == "nvidia-smi":
            return "97, 23827, 24576\n"
        return '"ArmaReforgerWorkbenchSteamDiag.exe","61992","Console","1","8,087,752 K"\n"Code.exe","1","Console","1","1 K"\n'

    r = U.users({"quick": True, "names": ["ArmaReforgerWorkbenchSteamDiag", "godot"]}, run=run)
    assert r == {"ok": True, "quick": True, "gpu": {"util": 97.0, "mem_used_mb": 23827.0, "mem_total_mb": 24576.0},
                 "running": ["armareforgerworkbenchsteamdiag"]}
    assert "powershell" not in calls


# ============================================================================== the loop
class _Ports:
    def __init__(self, db, util=97.0, running=(), full=MEASURED):
        self.db_path = str(db)
        self.util, self.running, self.full = util, list(running), full
        self.calls = []

    async def execute_tool(self, tool, args, timeout_seconds):
        assert tool == "gpu_users"
        self.calls.append("quick" if args.get("quick") else "full")
        if args.get("quick"):
            names = [n.lower() for n in args.get("names") or []]
            return {"ok": True, "result": {"ok": True, "quick": True, "gpu": {"util": self.util},
                                           "running": [n for n in names if any(r.startswith(n) for r in self.running)]}}
        return {"ok": True, "result": U.parse_windows(self.full)}

    def unwrap(self, raw):
        return raw.get("result")


class _Ollama:
    """/api/ps and keep_alive 0, like Ollama: a model asked to leave is gone at the next /api/ps."""
    def __init__(self, models=("gemma4:26b",)):
        self.models = list(models)
        self.posts = []

    async def get(self, url, timeout=None):
        models = [{"model": m, "name": m, "size_vram": 18 * 2 ** 30} for m in self.models]
        return type("R", (), {"json": lambda _s: {"models": models}, "raise_for_status": lambda _s: None})()

    async def post(self, url, json=None, timeout=None):
        self.posts.append(json)
        if json.get("keep_alive") == 0 and json["model"] in self.models:
            self.models.remove(json["model"])
        return type("R", (), {"json": lambda _s: {}, "raise_for_status": lambda _s: None})()


def _configure(ollama, warmed):
    async def get_client():
        return ollama

    async def rewarm():
        warmed.append(True)
        ollama.models.append("gemma4:26b")

    G.configure(get_client, lambda: "http://llm:11434", rewarm)
    MR._PS["at"] = 0.0


def test_the_game_gets_the_card_after_two_busy_looks_and_it_comes_back_after_it_closes(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_LLM_PIN_MAIN_MODEL", "true")
    db = tmp_path / "m.db"
    ollama, warmed = _Ollama(), []
    _configure(ollama, warmed)
    ports = _Ports(db, util=97.0, running=["armareforgerworkbenchsteamdiag"])
    t = 1000.0
    assert asyncio.run(G.check(db, ports, now=t)) == "busy"
    assert asyncio.run(G.check(db, ports, now=t + 20)) == "lent"
    assert ports.calls == ["quick", "quick", "full"]
    assert MR.lent_to() == "ArmaReforgerWorkbenchSteamDiag"
    assert ollama.models == [] and {"model": "gemma4:26b", "keep_alive": 0} in ollama.posts
    # nothing is pinned while lent: a question asked mid-game loads, answers, and lets go after the courtesy keep-alive
    assert MR.keep_alive_for("gemma4:26b", "gemma4:26b", "30m") == "2m"
    # the game still runs: stays lent; then it closes: three looks and the card is taken back, the main model warmed
    assert asyncio.run(G.check(db, ports, now=t + 40)) == "lent"
    ports.running = []
    assert [asyncio.run(G.check(db, ports, now=t + 60 + 20 * i)) for i in range(3)] == ["lent (closing)", "lent (closing)", "taken back"]
    asyncio.run(asyncio.sleep(0))
    assert MR.lent_to() == "" and MR.keep_alive_for("gemma4:26b", "gemma4:26b", "30m") == -1
    with L._conn(str(db)) as conn:
        acts = [r[0] for r in conn.execute("SELECT action FROM ledger WHERE source='gpu_courtesy' ORDER BY id").fetchall()]
    assert acts == ["gpu.lend", "gpu.take_back"]


def test_at_start_up_one_look_decides_before_the_warm_up_loads_anything(tmp_path):
    """A service restarted mid-game must not load 18 GB onto the card first and give it back a minute later."""
    G.STATE["first"] = True
    _configure(_Ollama(models=()), [])
    ports = _Ports(tmp_path / "m.db", util=95.0)
    seen = []

    async def get_client():
        seen.append(MR.lent_to())
        raise RuntimeError("the warm-up would load here")

    async def go():
        warm = asyncio.ensure_future(MR.warm_on_start(get_client, "http://llm:11434", ["gemma4:26b"], lambda m: -1, sleep=asyncio.sleep, delay_seconds=0.01))
        first = await G.check(tmp_path / "m.db", ports, now=1.0)
        return first, await warm
    first, warm = asyncio.run(go())
    assert first == "lent" and ports.calls == ["quick", "full"]           # no streak needed at start
    assert seen == [] and "lent to ArmaReforgerWorkbenchSteamDiag" in warm["skipped"]


def test_after_a_lend_the_model_waits_until_the_card_has_been_free_for_five_minutes(tmp_path, monkeypatch):
    """Alex's game-dev session runs Godot captures back to back: reloading 18 GB after each would thrash the card."""
    monkeypatch.setenv("OPENFIST_LLM_PIN_MAIN_MODEL", "true")
    db = tmp_path / "m.db"
    ollama, warmed = _Ollama(), []
    _configure(ollama, warmed)
    ports = _Ports(db, util=60.0, running=["godot_v4.7.2-stable_mono_win64"])
    asyncio.run(G.lend(db, [{"name": "Godot_v4.7.2-stable_mono_win64"}]))
    G.STATE["lent_at"] = 1000.0
    ports.running, ports.util = [], 2.0
    assert [asyncio.run(G.check(db, ports, now=1000.0 + 20 * i)) for i in range(1, 4)] == ["lent (closing)", "lent (closing)", "taken back"]
    assert warmed == [] and G.STATE["rewarm_at"] == 1060.0 + 300
    assert asyncio.run(G.check(db, ports, now=1200.0)) == "nothing on the card"
    # another capture starts before the five minutes are up: lent again, and the pending warm-up is dropped
    asyncio.run(G.lend(db, [{"name": "Godot"}]))
    assert G.STATE["rewarm_at"] == 0.0
    asyncio.run(G.take_back(db, "Godot closed", now=2000.0))
    async def at(t):
        out = await G.check(db, ports, now=t)
        await asyncio.sleep(0)
        return out
    # GW5: the second lend within the hour doubles the wait (10 minutes, not 5)
    assert G.STATE["rewarm_at"] == 2600.0
    assert asyncio.run(at(2599.0)) == "nothing on the card"
    ports.util = 70.0
    assert asyncio.run(at(2601.0)) == "waiting to warm" and warmed == []      # the card is busy again: not yet
    ports.util = 2.0
    assert asyncio.run(at(2621.0)) == "warming" and warmed == [True]


def test_take_back_warms_the_main_model_when_pinning_is_on(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_LLM_PIN_MAIN_MODEL", "true")
    ollama, warmed = _Ollama(), []
    _configure(ollama, warmed)

    async def go():
        await G.lend(tmp_path / "m.db", [{"name": "Game"}])
        out = await G.take_back(tmp_path / "m.db", "Game closed", at_once=True)
        await asyncio.sleep(0)
        return out
    out = asyncio.run(go())
    assert out["warming"] and warmed == [True]


def test_openfists_own_work_is_not_a_reason(tmp_path):
    """The card is busy because OpenFist is answering: the full look finds only its own VM."""
    full = json.dumps({"gpu": {"util": 99}, "processes": [{"pid": 8552, "name": "vmwp", "three_d": 0, "compute": 0, "vram": 19 * 2 ** 30}]})
    ports = _Ports(tmp_path / "m.db", util=99.0, full=full)
    assert [asyncio.run(G.check(tmp_path / "m.db", ports, now=1000.0 + 20 * i)) for i in range(3)] == ["busy", "busy (mine)", "busy"]
    assert ports.calls == ["quick", "quick", "full", "quick"]          # at most one full look a minute
    assert MR.lent_to() == ""


def test_a_quiet_card_or_an_empty_card_costs_no_full_look(tmp_path):
    ollama = _Ollama(models=())
    _configure(ollama, [])
    ports = _Ports(tmp_path / "m.db", util=3.0)
    assert asyncio.run(G.check(tmp_path / "m.db", ports, now=1.0)) == "nothing on the card"
    assert ports.calls == []
    G._CFG.update(get_client=None, api=None)
    assert asyncio.run(G.check(tmp_path / "m.db", ports, now=2.0)) == "quiet"
    assert ports.calls == ["quick"]


def test_a_named_program_is_lent_the_card_the_moment_it_runs_even_with_nothing_loaded(tmp_path):
    db = tmp_path / "m.db"
    ollama = _Ollama(models=())
    _configure(ollama, [])
    ports = _Ports(db, util=2.0, running=["godot_v4.3-stable_win64"])
    wf = G.compile_gpu("free the GPU while Godot runs", set())
    r = asyncio.run(G.run_step(wf["steps"][0], wf, run_id="1", ports=ports))
    assert r["result"]["apps"] == ["Godot"] and "It's running now" in r["summary"]
    assert MR.lent_to() == "Godot"
    MR.COURTESY.update(lent_to="")
    assert asyncio.run(G.check(db, ports, now=1.0)) == "lent"           # the loop does the same on its own


def test_free_the_gpu_holds_until_he_takes_it_back(tmp_path):
    db = tmp_path / "m.db"
    ollama = _Ollama()
    _configure(ollama, [])
    ports = _Ports(db)
    run = lambda goal: asyncio.run(G.run_step(*(lambda wf: (wf["steps"][0], wf))(G.compile_gpu(goal, set())), run_id="1", ports=ports))  # noqa: E731
    r = run("free the GPU")
    assert r["result"]["unloaded"] == ["gemma4:26b"] and "the graphics card is yours" in r["summary"]
    assert asyncio.run(G.check(db, ports, now=1.0)) == "lent (until you take it back)"
    r = run("take the GPU back")
    assert MR.lent_to() == "" and r["summary"].startswith("OK, the card is mine again")


def test_keep_your_model_loaded_switches_it_off_and_gives_the_card_back(tmp_path):
    db = tmp_path / "m.db"
    _configure(_Ollama(), [])
    ports = _Ports(db, running=["armareforgerworkbenchsteamdiag"])
    asyncio.run(G.lend(db, [{"name": "ArmaReforgerWorkbenchSteamDiag"}]))
    wf = G.compile_gpu("keep your model loaded", set())
    asyncio.run(G.run_step(wf["steps"][0], wf, run_id="1", ports=ports))
    assert MR.lent_to() == "" and not G.enabled(db)
    assert asyncio.run(G.check(db, ports, now=1.0)) == "off" and ports.calls == []


def test_the_env_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_GPU_COURTESY", "off")
    assert not G.enabled(tmp_path / "m.db")


def test_whats_using_my_gpu_names_the_game_and_openfists_share(tmp_path):
    ports = _Ports(tmp_path / "m.db")
    wf = G.compile_gpu("what's using my GPU?", set())
    r = asyncio.run(G.run_step(wf["steps"][0], wf, run_id="1", ports=ports))
    assert "Your graphics card: 44% busy, 23.2 of 24.0 GB memory in use." in r["summary"]
    assert "- ArmaReforgerWorkbenchSteamDiag (World Editor - DemoSurvival/Worlds/DemoEveron.ent): 36% of the 3D engine, 2.7 GB" in r["summary"]
    assert "- OpenFist's model (held by vmwp): 18.5 GB" in r["summary"]
    assert "dwm" not in r["summary"]


# ============================================================================== what waits while the card is lent
def test_a_task_waits_while_the_card_is_lent(tmp_path, monkeypatch):
    class P:
        db_path = str(tmp_path / "m.db")
        def chat_busy(self):
            return False
        def gpu_lent(self):
            return "ArmaReforgerWorkbenchSteamDiag"
    monkeypatch.setattr(TE, "next_task", lambda db: {"id": 7, "status": "running", "steps": 0})
    events = []
    monkeypatch.setattr(TE, "event", lambda db, tid, kind, text: events.append(text))
    assert asyncio.run(TE.tick(P())) == "busy"
    assert events == ["Pausing while ArmaReforgerWorkbenchSteamDiag uses the graphics card; I'll carry on when it closes."]


def test_the_warm_up_loads_nothing_while_lent():
    MR.COURTESY.update(lent_to="SomeGame")

    async def get_client():
        raise AssertionError("no load while lent")
    out = asyncio.run(MR.warm_on_start(get_client, "http://llm:11434", ["gemma4:26b"], lambda m: -1))
    assert "lent to SomeGame" in out["skipped"]


@pytest.mark.parametrize("goal,action", [
    ("what's using my gpu?", "who"), ("why is my GPU so busy", "who"), ("is openfist using my gpu", "who"),
    ("free the GPU", "free"), ("free up the gpu please", "free"), ("unload your model", "free"), ("give me my GPU back", "free"),
    ("take the GPU back", "back"), ("you can use the GPU again", "back"), ("load your model again", "back"),
    ("keep your model loaded", "off"), ("turn off GPU courtesy", "off"), ("turn on gpu courtesy", "on"),
    ("free the GPU while ArmaReforgerWorkbenchSteamDiag.exe runs", "name"), ("free the gpu whenever Godot is running", "name"),
    ("give the GPU to Blender", "name"), ("stop freeing the GPU for Godot", "forget"), ("is gpu courtesy on", "status"),
])
def test_phrases(goal, action):
    assert (G.parse_request(goal) or {}).get("action") == action


def test_named_program_is_kept_as_said():
    assert G.parse_request("free the GPU while ArmaReforgerWorkbenchSteamDiag.exe runs")["app"] == "ArmaReforgerWorkbenchSteamDiag"
    assert G.parse_request("give the GPU to Blender")["app"] == "Blender"


@pytest.mark.parametrize("goal", ["what gpu do I have", "gpu usage", "how much vram is in use", "free up disk space",
                                  "tell me when the gpu is idle"])
def test_not_these(goal):
    assert G.parse_request(goal) is None


def test_wired():
    assert "import gpu_courtesy" in MAIN and "gpu_courtesy.compile_gpu(_og, host_tools_set)" in MAIN
    assert '"__gpu__": gpu_courtesy.run_step' in MAIN and "gpu_courtesy.run_forever(" in MAIN and "gpu_courtesy.configure(" in MAIN
    assert "COPY gpu_courtesy.py /app/gpu_courtesy.py" in io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()


# ============================================================================== 10bd GW5: programs seen before
def test_a_game_lent_to_once_is_lent_again_on_the_quick_look_when_the_full_look_cannot_finish(tmp_path):
    """2026-12-18 16:40-16:46: every full look (45 s of Windows' counters) timed out on the loaded PC mid-game, so the
    check said "error" each round and the model stayed on the card beside his game."""
    db = tmp_path / "m.db"
    ollama = _Ollama()
    _configure(ollama, [])
    ports = _Ports(db, util=97.0, running=["armareforgerworkbenchsteamdiag"])
    asyncio.run(G.check(db, ports, now=1000.0))
    assert asyncio.run(G.check(db, ports, now=1020.0)) == "lent"
    assert G.learned_apps(db) == ["ArmaReforgerWorkbenchSteamDiag"]
    asyncio.run(G.take_back(db, "closed", at_once=False, now=1100.0))
    ollama.models.append("gemma4:26b")
    MR._PS["at"] = 0.0
    ports.calls.clear()
    ports.full = "this would time out"                           # no full look may be needed
    assert asyncio.run(G.check(db, ports, now=2000.0)) == "lent"
    assert ports.calls == ["quick"] and MR.lent_to() == "ArmaReforgerWorkbenchSteamDiag" and ollama.models == []


def test_a_program_seen_before_on_a_quiet_card_is_not_a_reason(tmp_path):
    db = tmp_path / "m.db"
    _configure(_Ollama(), [])
    G._set(db, "learned", json.dumps(["Godot"]))
    ports = _Ports(db, util=3.0, running=["godot_v4.7.2-stable_mono_win64"])
    assert asyncio.run(G.check(db, ports, now=1000.0)) == "quiet" and MR.lent_to() == ""


def test_the_rewarm_waits_while_a_program_seen_before_still_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_LLM_PIN_MAIN_MODEL", "true")
    db = tmp_path / "m.db"
    ollama, warmed = _Ollama(models=()), []
    _configure(ollama, warmed)
    G._set(db, "learned", json.dumps(["SomeGame"]))
    G.STATE["rewarm_at"] = 500.0
    ports = _Ports(db, util=2.0, running=["somegame"])          # at its menu: the card quiet, the game open
    assert asyncio.run(G.check(db, ports, now=1000.0)) == "waiting to warm" and warmed == []
    ports.running = []
    assert asyncio.run(G.check(db, ports, now=1020.0)) == "warming"


def test_windows_own_and_the_models_holders_are_never_learned(tmp_path):
    db = tmp_path / "m.db"
    G._learn(db, [{"name": "vmwp"}, {"name": "dwm"}, {"name": "SomeGame.exe"}, {"name": "somegame"}])
    assert G.learned_apps(db) == ["SomeGame"]
    for i in range(12):
        G._learn(db, [{"name": f"Game{i}"}])
    assert len(G.learned_apps(db)) == G.LEARNED_MAX and G.learned_apps(db)[0] == "Game11"
    assert len(G.looked_for(db)) <= 20


def test_the_rewarm_window_grows_with_the_hours_lends():
    base = G.rewarm_quiet_seconds()
    G.STATE["lends"] = [1000.0]
    assert G.rewarm_wait(now=1100.0) == base
    G.STATE["lends"] = [1000.0, 1500.0, 2000.0]
    assert G.rewarm_wait(now=2100.0) == 3 * base
    assert G.rewarm_wait(now=4700.0) == 2 * base                 # the first is older than an hour
    assert G.rewarm_wait(now=9000.0) == base                     # none in the hour: the plain window
    G.STATE["lends"] = [float(t) for t in range(20)]
    assert G.rewarm_wait(now=30.0) == G.REWARM_GROWTH_MAX * base


def test_a_lend_during_the_warm_ups_load_skips_its_prime():
    """16:39-16:43 12-18: the warm-up's real-sized prompt ran 4m25s beside his game."""
    posts = []

    class _C:
        async def post(self, url, json=None, timeout=None):
            posts.append(json)
            MR.COURTESY.update(lent_to="SomeGame")               # his game started while the model loaded
            return type("R", (), {"raise_for_status": lambda _s: None})()

    async def get_client():
        return _C()
    out = asyncio.run(MR.warm_on_start(get_client, "http://llm:11434", ["gemma4:26b", "gemma4:e4b"], lambda m: -1))
    assert len(posts) == 1 and "prompt" not in posts[0] and "lent to SomeGame" in out["skipped"]
