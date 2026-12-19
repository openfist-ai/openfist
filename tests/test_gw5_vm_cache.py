"""PLAN 10bd GW5 part 2 (REQUIREMENTS 11gb): while the card is lent, OpenFist's Docker VM gives its file cache back.

On fakes (no WSL, no GPU, no service): the backstop's look drops the VM's cache only while the last fresh beat says the
card is lent, at most every five minutes, only when there is cache worth dropping, never on a stale beat or with the
setting off, logs one line with the before and after, and a failing VM never stops the backstop's own look. The
service never learns a generic tool (ffmpeg, python, powershell...) as "a program of his".
"""
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "host-control-agent"))
import gpu_backstop as B  # noqa: E402
import gpu_courtesy as G  # noqa: E402
import vm_cache as V  # noqa: E402

BIG = "MemAvailable:   9000000 kB\nCached:        19000000 kB\n"
SMALL = "MemAvailable:  29000000 kB\nCached:          600000 kB\n"


class _Clock:
    def __init__(self, t=50_000.0):
        self.t = t

    def __call__(self):
        return self.t


def _cache(clock, env=None, before=BIG, fail=False):
    c = V.VmCache()
    calls, lines = [], []

    def run(script):
        calls.append("drop" if "drop_caches" in script else "read")
        if fail:
            return None
        return SMALL if "drop_caches" in script else before

    c.run, c.log, c.clock = run, lines.append, clock
    c.env = lambda name, default="": (env or {}).get(name, default)
    return c, calls, lines


def _backstop(tmp_path, clock, cache, lent="auto", courtesy="on"):
    b = B.Backstop().bind(tmp_path / "gb.json", env=lambda n, d="": d, users=lambda a: {"ok": True, "running": []},
                          ps=lambda: [], unload=lambda n: (n, []), log=lambda l: None, clock=clock)
    b.cache = cache
    b.beat({"courtesy": courtesy, "lent": lent, "every": 20, "names": [], "pct": 25})
    return b


def test_lent_drops_once_per_interval_with_a_log_line(tmp_path):
    clock = _Clock()
    cache, calls, lines = _cache(clock)
    b = _backstop(tmp_path, clock, cache)
    b.tick()
    assert b.cache_last == "dropped" and calls == ["read", "drop"]
    assert len(lines) == 1 and "18.1 GB -> 0.6 GB" in lines[0] and "card lent" in lines[0]
    clock.t += 60
    b.beat({"courtesy": "on", "lent": "auto", "every": 20})
    b.tick()
    assert b.cache_last == "dropped recently" and calls == ["read", "drop"]
    clock.t += V.EVERY_SECONDS
    b.beat({"courtesy": "on", "lent": "manual", "every": 20})
    b.tick()
    assert b.cache_last == "dropped" and calls.count("drop") == 2
    assert b.status()["vm_cache"] == "dropped"


def test_not_lent_stale_or_off_never_drops(tmp_path):
    clock = _Clock()
    for lent, courtesy in (("", "on"), ("auto", "off")):
        cache, calls, _ = _cache(clock)
        _backstop(tmp_path, clock, cache, lent=lent, courtesy=courtesy).tick()
        assert calls == []
    cache, calls, _ = _cache(clock)
    b = _backstop(tmp_path, clock, cache)
    clock.t += B.WINDOW_SECONDS + 1          # the beat went stale: it proves nothing about the game
    b.tick()
    assert calls == [] and b.cache_last == "not lent"
    cache, calls, _ = _cache(clock, env={"OPENFIST_VM_CACHE_DROP": "off"})
    b = _backstop(tmp_path, clock, cache)
    b.tick()
    assert calls == [] and b.cache_last == "off"


def test_little_cache_is_left_and_waits_the_interval(tmp_path):
    clock = _Clock()
    cache, calls, lines = _cache(clock, before=SMALL)
    b = _backstop(tmp_path, clock, cache)
    b.tick()
    assert b.cache_last == "little cache" and calls == ["read"] and lines == []
    clock.t += 30
    b.beat({"courtesy": "on", "lent": "auto", "every": 20})
    b.tick()
    assert calls == ["read"]


def test_no_vm_is_asked_rarely_and_never_breaks_the_backstop(tmp_path):
    clock = _Clock()
    cache, calls, _ = _cache(clock, fail=True)
    b = _backstop(tmp_path, clock, cache)
    assert b.tick() == "fresh" and b.cache_last == "no vm" and calls == ["read"]
    clock.t += 60
    b.beat({"courtesy": "on", "lent": "auto", "every": 20})
    b.tick()
    assert calls == ["read"]

    class Boom:
        def maybe_drop(self, lent):
            raise RuntimeError("wsl went away")

    b.cache = Boom()
    assert b.tick() == "fresh" and b.cache_last.startswith("failed")


def test_the_setting_is_declared():
    text = (REPO / ".env.example").read_text(encoding="utf-8")
    assert "OPENFIST_VM_CACHE_DROP=" in text and "OPENFIST_VM_DISTRO=" in text


def test_generic_tools_are_never_learned(tmp_path):
    db = tmp_path / "c.db"
    sqlite3.connect(str(db)).close()
    G._learn(str(db), [{"name": "ffmpeg.exe"}, {"name": "python"}, {"name": "powershell"}, {"name": "node"},
                       {"name": "SomeGame.exe"}])
    assert G.learned_apps(str(db)) == ["SomeGame"]
    G._set(str(db), "learned", '["ffmpeg", "OtherGame"]')      # a list written before this rule
    assert G.learned_apps(str(db)) == ["OtherGame"]
