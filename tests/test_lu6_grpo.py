"""PLAN 10bh LU6 (b) -- the night's GRPO pass: every guard says no by itself, the worker ends with its parent, the card
goes back, and nothing uses the adapter. Offline and off the card: the model runtime, the host and the worker are fakes."""
import datetime
import json
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
for p in ("openfist-service", "scripts/selfimprove", "scripts/train", "scripts"):   # the service first: its distill.py, not the CLI
    sys.path.append(str(REPO / p))
import engines  # noqa: E402
import grpo as G  # noqa: E402
import self_improve  # noqa: E402
import self_loop  # noqa: E402
import train_night as T  # noqa: E402
import trainer  # noqa: E402

NIGHT = datetime.datetime(2026, 12, 22, 3, 0)


TRAINED = {"state": "trained", "recipe": "r", "base": {"mean": 0.2, "n": 35}, "adapter": {"mean": 0.4, "n": 35},
           "train_prompts": 109, "train_seconds": 60}


class Yielded(Exception):
    pass


class Watch:
    level = ""

    def __init__(self):
        self.why = "the owner is back at the keyboard"

    def back(self):
        return Watch.level == "back"


def fake_loop(tmp_path, game=lambda: "", quiet=lambda log, give_up_s: None, setting=""):
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    return types.SimpleNamespace(
        STATE_DIR=state, QUIET_GIVE_UP_S=1, Yielded=Yielded, PresenceWatch=Watch, host_game_check=game, wait_for_quiet=quiet,
        busy_guard=types.SimpleNamespace(unknown=lambda w: w.startswith("unknown")), quiet_run=None, quiet_popen=None,
        _dotenv_value=lambda k: setting, _now=lambda: "now", _read_json=lambda p: json.loads(Path(p).read_text(encoding="utf-8")),
        _write_state=lambda s, name: (state / name).write_text(json.dumps(s), encoding="utf-8"))


@pytest.fixture
def ready(tmp_path, monkeypatch):
    """Everything in place for a run; each test takes one thing away."""
    Watch.level = ""
    monkeypatch.delenv(T.KEY, raising=False)
    calls = {"cmds": [], "folds": [], "freed": 0, "back": 0, "answers": [dict(TRAINED) for _ in range(5)]}
    monkeypatch.setattr(T, "HOME", tmp_path / "grpo")
    monkeypatch.setattr(trainer, "ready", lambda *a: {"state": "installed"})
    monkeypatch.setattr(engines, "status", lambda m, h=None: {"models": {T.MODEL: True}})
    monkeypatch.setattr(T, "export_supply", lambda dest, run, fold: calls["folds"].append(fold) or {
        "ok": True, "sha256": f"s1-{fold}", "train": 109, "holdout": 35})

    def free(log):
        calls["freed"] += 1
        return [{"model": "main", "keep": -1}]

    def worker(cmd, log_file, minutes, stop, popen, log):
        calls["cmds"].append(cmd)
        why = stop()
        return {"state": "stopped", "why": why} if why else calls["answers"].pop(0)

    monkeypatch.setattr(engines, "free_card", free)
    monkeypatch.setattr(engines, "give_back", lambda loaded, log: calls.__setitem__("back", calls["back"] + 1))
    monkeypatch.setattr(T, "run_worker", worker)
    return calls


def step(loop, **kw):
    return T.night_step(loop, lambda m: None, now=kw.pop("now", NIGHT), **kw)


def test_a_night_trains_once_on_each_fifth_of_one_supply(tmp_path, ready):
    loop = fake_loop(tmp_path)
    got = step(loop)
    assert got["state"] == "trained" and "5 round(s), 5 min; on 175 prompts" in got["summary"] and "0.2 -> 0.4" in got["summary"]
    assert "nothing uses it" in got["summary"] and ready["folds"] == [0, 1, 2, 3, 4]
    assert ready["freed"] == ready["back"] == 1             # the main model is moved once, not once a round
    assert len({c[c.index("--out") + 1] for c in ready["cmds"]}) == 5
    again = step(loop)
    assert again["state"] == "skipped" and "nothing new" in again["summary"] and len(ready["cmds"]) == 5


def test_a_game_costs_the_round_it_interrupts_and_keeps_the_ones_before(tmp_path, ready):
    """12-28: a game came after 6 steps of one hour-long run, and the night kept nothing."""
    looks = iter(["", "", "", "a game is using the graphics card"])
    got = step(fake_loop(tmp_path, game=lambda: next(looks)))
    assert got["state"] == "trained" and len(got["rounds"]) == 2 and "round 3 stopped: game: a game" in got["summary"]
    assert ready["back"] == 0                               # the game keeps the card
    kept = json.loads((tmp_path / "state" / T.EVIDENCE).read_text(encoding="utf-8"))
    assert sorted(kept["folds"]) == ["0", "1"]              # the third fifth is first another night


def test_a_round_starts_only_with_time_for_it(tmp_path, ready, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(T.time, "monotonic", lambda: clock[0])
    worker = T.run_worker

    def slow(*a):
        clock[0] += 25 * 60
        return worker(*a)
    monkeypatch.setattr(T, "run_worker", slow)
    assert len(step(fake_loop(tmp_path))["rounds"]) == 2    # 60 minutes: after two of 25, 10 are left


def test_the_nights_scores_reach_the_gate_and_its_words_reach_the_note(tmp_path, ready):
    row = {"key": "k", "task": "desktop.a", "kind": "label", "profile": "verdict", "reference": "PASS", "live": 1.0, "base": 0.0, "adapter": 1.0}
    ready["answers"][0].update(recipe="r", rows=[row, {**row, "key": "s", "kind": "action", "live": None}])
    loop = fake_loop(tmp_path)
    got = step(loop)
    kept = json.loads((tmp_path / "state" / T.EVIDENCE).read_text(encoding="utf-8"))
    assert list(kept["rows"]) == ["k"] and kept["folds"]["0"]["supply"] == "s1-0"
    assert got["gate"]["state"] == "collecting" and "rows" not in json.dumps(got["rounds"])
    assert "(PASS 0.0 -> 1.0)" in got["summary"]
    assert "the gate: not judged yet" in got["summary"] and got["summary"].endswith("nothing uses it yet")   # never cut


def test_a_fifth_too_small_to_hold_out_never_blocks_the_others(tmp_path, ready, monkeypatch):
    monkeypatch.setattr(T, "export_supply", lambda dest, run, fold: {"ok": False, "closed": True, "why": "has 1 held-out run"}
                        if fold == 0 else {"ok": True, "sha256": "s", "train": 100, "holdout": 30} if fold == 1 else {"ok": False, "closed": True, "why": "x"})
    loop = fake_loop(tmp_path)
    assert step(loop)["state"] == "trained"
    assert list(json.loads((tmp_path / "state" / T.EVIDENCE).read_text(encoding="utf-8"))["folds"]) == ["1"]


def test_the_fifth_reaches_the_export(tmp_path, monkeypatch):
    import service_db
    monkeypatch.setattr(service_db, "find_db", lambda arg="": None)
    seen = []

    def run(cmd, **kw):
        seen.append(cmd)
        return types.SimpleNamespace(returncode=1, stdout="", stderr="no container")
    assert not T.export_supply(tmp_path / "d", run, 3)["ok"]
    assert seen[0][-2:] == ["--fold", "3"]


@pytest.mark.parametrize("take, words", [
    ("switch", "is off"), ("trainer", "not installed"), ("model", "engines.py fetch"), ("window", "night window"),
    ("late", "night window"), ("supply", "the supply")])
def test_each_guard_alone_skips_and_leaves_the_card(tmp_path, ready, monkeypatch, take, words):
    now = {"window": datetime.datetime(2026, 12, 22, 15, 0), "late": datetime.datetime(2026, 12, 22, 6, 10)}.get(take, NIGHT)
    if take == "trainer":
        monkeypatch.setattr(trainer, "ready", lambda *a: None)
    if take == "model":
        monkeypatch.setattr(engines, "status", lambda m, h=None: {"models": {T.MODEL: False}})
    if take == "supply":
        monkeypatch.setattr(T, "export_supply", lambda d, r, f: {"ok": False, "closed": True, "why": "has 3 prompts"})
    got = step(fake_loop(tmp_path, setting="false" if take == "switch" else ""), now=now)
    assert got["state"] == "skipped" and words in got["summary"]
    assert ready["freed"] == 0 and not ready["cmds"]


def test_a_look_that_failed_never_starts_a_run(tmp_path, ready):
    got = step(fake_loop(tmp_path, game=lambda: "unknown: the host did not answer"))
    assert got["state"] == "yielded" and ready["freed"] == 0


def test_other_work_comes_first(tmp_path, ready):
    def busy(log, give_up_s):
        raise Yielded("a build is running")
    got = step(fake_loop(tmp_path, quiet=busy))
    assert got["state"] == "yielded" and "a build" in got["summary"] and ready["freed"] == 0


def test_his_game_stops_it_and_keeps_the_card(tmp_path, ready):
    looks = iter(["", "a game is using the graphics card"])
    got = step(fake_loop(tmp_path, game=lambda: next(looks)))
    assert got["state"] == "yielded" and ready["freed"] == 1 and ready["back"] == 0
    assert not (tmp_path / "state" / T.STATE).exists()     # the same supply is tried again another night


def test_his_return_stops_it_and_the_main_model_comes_back(tmp_path, ready):
    Watch.level = "back"
    got = step(fake_loop(tmp_path))
    assert got["state"] == "yielded" and ready["back"] == 1


def test_a_crash_still_gives_the_card_back(tmp_path, ready, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(T, "run_worker", boom)
    with pytest.raises(RuntimeError):
        step(fake_loop(tmp_path))
    assert ready["back"] == 1


def test_a_dry_run_touches_nothing(tmp_path, ready):
    got = step(fake_loop(tmp_path), dry_run=True, now=datetime.datetime(2026, 12, 22, 15, 0))
    assert got["state"] == "dry_run" and ready["freed"] == 0 and not ready["cmds"]


def test_the_window_caps_the_run():
    w = engines.NIGHT
    assert T.minutes_left(NIGHT, w) == T.RUN_MINUTES
    assert T.minutes_left(datetime.datetime(2026, 12, 22, 5, 50), w) == 30
    assert T.minutes_left(datetime.datetime(2026, 12, 22, 1, 0), w) == 0


def _child(tmp_path, body):
    f = tmp_path / "w.py"
    f.write_text("import sys, os, time, threading\n" + body, encoding="utf-8")
    return [sys.executable, "-B", str(f)]


def test_the_workers_result_is_read(tmp_path):
    cmd = _child(tmp_path, f"print('[grpo] hi'); print({T.WORKER_MARK!r} + '{{\"state\": \"trained\"}}')")
    said = []
    got = T.run_worker(cmd, tmp_path / "l.log", 1, lambda: "", subprocess.Popen, said.append, look_s=0.2)
    assert got == {"state": "trained"} and said == ["[grpo] hi"]
    assert T.WORKER_MARK == G.RESULT_MARK


def test_the_worker_ends_when_told_to_stop(tmp_path):
    """grpo.py's own watcher: its stdin closes, it is gone (not a kill after the grace)."""
    cmd = _child(tmp_path, f"sys.path.insert(0, {str(REPO / 'scripts' / 'train')!r})\nimport grpo\ngrpo._die_with_parent()\n"
                 "print('[grpo] up', flush=True)\ntime.sleep(60)")
    up, t0 = [], time.monotonic()
    got = T.run_worker(cmd, tmp_path / "l.log", 1, lambda: "his game" if up else "", subprocess.Popen, up.append, look_s=0.2)
    assert got == {"state": "stopped", "why": "his game"} and time.monotonic() - t0 < 9


@pytest.mark.skipif(sys.platform != "win32", reason="Windows holds a pipe while a thread reads it")
def test_the_watcher_never_holds_the_pipe(tmp_path):
    """The first smoke run hung in `import torch`: a DLL asks what stdin is, and waited for the watcher's own read."""
    cmd = _child(tmp_path, f"sys.path.insert(0, {str(REPO / 'scripts' / 'train')!r})\nimport grpo, ctypes\ngrpo._die_with_parent()\ntime.sleep(0.5)\n"
                 "k = ctypes.windll.kernel32; k.GetStdHandle.restype = ctypes.c_void_p; k.GetFileType.argtypes = [ctypes.c_void_p]\n"
                 f"k.GetFileType(k.GetStdHandle(-10))\nprint({T.WORKER_MARK!r} + '{{\"state\": \"trained\"}}', flush=True)")
    t0 = time.monotonic()
    got = T.run_worker(cmd, tmp_path / "l.log", 1, lambda: "hung" if time.monotonic() - t0 > 20 else "", subprocess.Popen, print, look_s=0.2)
    assert got == {"state": "trained"}


def test_only_its_own_old_runs_are_pruned(tmp_path):
    for n in [f"2026120{d}-030000" for d in range(1, T.KEEP_RUNS + 2)] + ["keep-me"]:
        (tmp_path / n).mkdir()
    assert T.prune_runs(tmp_path) == ["20261201-030000"] and (tmp_path / "keep-me").is_dir()


# ---------------------------------------------------------------- the worker's own logic (no torch here)
def _rows():
    return ([{"profile": "verdict", "reference": "PASS", "id": i} for i in range(20)] + [{"profile": "verdict", "reference": "FAIL", "id": 99}]
            + [{"profile": "step", "reference": r, "id": r} for r in ("respond", "file_create")])


def test_the_supply_is_trained_in_turns():
    got = G.balanced(_rows(), 40)
    said = [r["reference"] for r in got if r["profile"] == "verdict"]
    assert len(got) == 40 and said.count("PASS") == said.count("FAIL") == 10
    assert len({r["id"] for r in got if r["reference"] == "PASS"}) == 10       # different ones, not one repeated
    assert G.balanced([], 5) == []


def test_the_reward_reaches_the_trainer_as_code_wrote_it():
    seen = []

    def score(text, row):
        seen.append((text, row))
        return 1
    f = G.reward_function(score)
    assert f(completions=[[{"role": "assistant", "content": "PASS"}], "x"], reference=["PASS", "a"], kind=["label", "action"], prompts=[1, 2]) == [1.0, 1.0]
    assert seen == [("PASS", {"reference": "PASS", "kind": "label"}), ("x", {"reference": "a", "kind": "action"})]


def test_the_trend_reads_the_first_and_last_quarter():
    assert G.trend([{"reward": x} for x in (0, 0, 1, 1)] + [{"frac_reward_zero_std": 0.5}]) == {"steps": 4, "flat": 0.5, "first": 0.0, "last": 1.0}
    assert G.trend([]) == {"steps": 0}


def test_the_night_teaches_the_codes_answer_directly():
    """12-28: 66 prompts asked 8 times each, and not one split the untrained model's answers, so sampled rewards taught nothing."""
    assert G.METHODS[0] == "labels" and G.recipe("m", 0.1, "labels") != G.recipe("m", 0.1, "grpo")
    src = (REPO / "scripts" / "selfimprove" / "train_night.py").read_text(encoding="utf-8")
    assert '"--method"' not in src and '"--probe"' not in src      # the worker's own default


def test_a_round_ends_once_the_training_prompts_are_learned():
    """12-28: the loss was 0.0007 at step 21 and the round went on to 40."""
    def after(*losses):
        return G.learned([{"loss": x} for x in losses])
    assert after(3.5, 0.01, 0.01, 0.01) and not after(0.01, 0.01) and not after(0.5, 0.001, 0.001) and not after()


def test_a_probe_is_asked_once_and_a_stop_keeps_what_it_measured(tmp_path):
    rows = [{"key": k, "reference": "PASS", "profile": "verdict", "kind": kind, "prompt": [{"role": "user", "content": "x" * n}]}
            for k, kind, n in (("plan", "action", 1), ("long", "label", 9), ("short", "label", 2))]
    asked, now = [], [0]

    def sample(r):
        asked.append(r["key"])
        now[0] += 1
        return {"short": [1, 1], "long": [0, 1], "plan": [0.1, 0.1]}[r["key"]]
    f = tmp_path / "p.jsonl"
    G.probe(rows, f, "id", sample, until=1, clock=lambda: now[0])
    assert asked == ["short", "long"]                       # the quick ones first, and the time limit holds
    f.write_text(f.read_text(encoding="utf-8") + '\n{"id": "id", "key": "cut', encoding="utf-8")
    known = G.probe(rows, f, "id", sample, until=99, clock=lambda: now[0])
    assert asked == ["short", "long", "plan"] and len(G.read_probe(f, "id")) == 3 and G.read_probe(f, "other") == {}
    assert G.supply_report(rows, known) == {"verdict/PASS": {"asked": 3, "always_right": 1, "never_right": 1, "teach": 1}}
    assert not G.teaches([]) and not G.teaches([0.1, 0.1]) and G.teaches([0, 1])


def test_a_recipe_is_what_the_nights_share():
    assert G.recipe("m", 0.1) == G.recipe("m", 0.1) != G.recipe("other", 0.1)
    rows = G.held_out_rows([{"key": "k", "task": "t", "prompt": ["his words"], "reference": "PASS", "live": 1.0}], [0.0], [1.0])
    assert rows[0]["base"] == 0.0 and rows[0]["adapter"] == 1.0 and "prompt" not in rows[0]


# ---------------------------------------------------------------- its place in the night
def test_the_night_runs_it_last_and_a_self_change_cannot_touch_it():
    src = (REPO / "scripts" / "selfimprove" / "loop.py").read_text(encoding="utf-8")
    body = src[src.index("def cmd_python("):src.index("def training_step(")]
    assert body.index("native_step(log") < body.index("training_step(log")
    assert "scripts/train/" in self_improve.PROTECTED_PATHS
    assert set(self_loop._TRAIN_NOTES) == {"trained", "failed"}


def test_the_worker_is_offline_and_the_model_is_pinned():
    src = (REPO / "scripts" / "train" / "grpo.py").read_text(encoding="utf-8")
    assert '"HF_HUB_OFFLINE": "1"' in src and src.count("from_pretrained(") == src.count("local_files_only=True")
    assert T.MODEL in engines.load_manifest()["models"]
    assert src.index('"USE_HUB_KERNELS": "NO"') < src.index("res = run(a)"), "no layer is swapped for code from the hub (12-22)"
    assert "from_config(cfg).save_pretrained(source)" in src, "the smoke run loads its model the way the night does"


def test_the_suite_never_trains():
    """12-22: the night's own test run trained on the card twice (the Python step's tests faked all but this). 12-23: the step
    itself refuses under pytest: this file run alone had reached the real one, past a fixture that needed `loop` imported first."""
    import loop
    assert loop.training_step(lambda m: None, False) == {"command": "training", "state": "skipped", "summary": "tests never train"}
