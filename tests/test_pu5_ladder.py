"""10bc PU5 part 2 (REQUIREMENTS 11ga): the fallbacks need no 3.9.

One ladder, `pyruntime.choose`, says which Python the host agent starts on (after the start scripts' own pointer) and
which one the door (`pyruntime.py run`: the pre-push suite, the night's scripts) runs: the pointer, runtime.json's
previous, any other environment under envs/ (newest first), each when it passes the start check; the PC's python only at
or above HOST_FLOOR; below it, or when it cannot import the agent's packages, OpenFist's Python is built again (the heal)
where it was installed before. A rung per test, on fakes in a temporary folder: no download, no uv, nothing real touched.
"""
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "tests"))
import pyruntime  # noqa: E402

OK = SimpleNamespace(returncode=0, stdout="", stderr="")
VERSION_CODE = "import sys; print('%d.%d.%d' % sys.version_info[:3])"


class Ladder:
    """A fake `run`: START_CHECK passes for the Pythons in `good`; each Python says its version from `versions` (3.13.9
    by default); the heal's uv, venv, pip and check steps behave as uv's would (the files they would make are made)."""

    def __init__(self, root, good=(), versions=None, fail=None):
        self.root, self.good, self.versions, self.fail = root, {pyruntime._norm(str(g)) for g in good}, versions or {}, fail
        self.interp = root / "python" / "cpython-3.13" / ("python.exe" if os.name == "nt" else "bin/python3")
        self.calls = []

    def __call__(self, cmd, **kw):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        joined = " ".join(cmd)
        if self.fail and self.fail in joined:
            return SimpleNamespace(returncode=1, stdout="", stderr="boom: " + self.fail)
        if cmd[1:] == ["-c", pyruntime.START_CHECK]:
            return SimpleNamespace(returncode=0 if pyruntime._norm(cmd[0]) in self.good else 1, stdout="", stderr="")
        if "sys.version_info" in joined:
            return SimpleNamespace(returncode=0, stdout=self.versions.get(cmd[0], "3.13.9") + "\n", stderr="")
        if cmd[1:3] == ["python", "install"]:
            self.interp.parent.mkdir(parents=True, exist_ok=True)
            self.interp.write_text("")
        if cmd[1:3] == ["python", "find"]:
            return SimpleNamespace(returncode=0, stdout=str(self.interp) + "\n", stderr="")
        if cmd[1:2] == ["venv"]:
            py = pyruntime.env_python(Path(cmd[-1]))
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text("")
            self.good.add(pyruntime._norm(str(py)))   # a fresh environment from the lock starts
        return OK

    def asked(self, python):
        return [c for c in self.calls if c[0] == str(python) and c[1:] == ["-c", pyruntime.START_CHECK]]


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(pyruntime, "find_uv", lambda r=None: "uv")
    monkeypatch.setattr(pyruntime, "LOCKS_DIR", tmp_path / "no-locks")
    return tmp_path / ".openfist-python"


@pytest.fixture
def PC(tmp_path):
    """The PC's own Python (the one asking): a file that is there."""
    py = tmp_path / "pc" / "python"
    py.parent.mkdir()
    py.write_text("")
    return str(py)


def env(root, name, version=None, record=True):
    py = pyruntime.env_python(root / "envs" / name)
    py.parent.mkdir(parents=True, exist_ok=True)
    py.write_text("")
    if record:
        rec = pyruntime.load(root)
        rec["envs"][name] = {"python": py.as_posix(), "version": version or name.split("-")[1], "check": {"ok": True}}
        pyruntime.save(root, rec)
    return py


def point(root, py, name="agent-python.txt"):
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(Path(py).as_posix() + "\r\n", encoding="utf-8")


# --------------------------------------------------------------------------- the rungs, in order

def test_the_pointer_first_and_nothing_else_asked(root, PC):
    py = env(root, "host-3.13.15")
    point(root, py)
    run = Ladder(root, good=[py])
    out = pyruntime.choose(root, run, pc=PC)
    assert (out["state"], out["rung"], out["skipped"]) == ("chosen", "pointer", [])
    assert pyruntime._norm(out["python"]) == pyruntime._norm(str(py))
    assert run.calls == [[py.as_posix(), "-c", pyruntime.START_CHECK]], "the start scripts' own check, nothing more"


def test_a_broken_pointer_falls_to_the_one_before(root, PC):
    old, new = env(root, "host-3.13.15"), env(root, "host-3.13.18")
    rec = pyruntime.load(root)
    rec.update(active="host-3.13.18", previous="host-3.13.15")
    pyruntime.save(root, rec)
    point(root, new)
    run = Ladder(root, good=[old])
    out = pyruntime.choose(root, run, pc=PC)
    assert out["rung"] == "previous" and pyruntime._norm(out["python"]) == pyruntime._norm(str(old))
    assert out["skipped"] == [{"rung": "pointer", "python": new.as_posix(), "why": "cannot import the agent's packages"}]
    assert not [c for c in run.calls if c[0] == PC], "the PC's python is not asked while an environment of OpenFist's starts"


def test_then_any_environment_newest_first_tried_once_each(root, PC):
    gone = root / "envs" / "host-3.13.20" / "Scripts" / "python.exe"
    point(root, gone)
    a, b, c = env(root, "host-3.13.9"), env(root, "host-3.13.15-1a2b3c4d", "3.13.15"), env(root, "host-3.13.12", record=False)
    run = Ladder(root, good=[a, c])
    out = pyruntime.choose(root, run, pc=PC)
    assert out["rung"] == "env:host-3.13.12", out
    assert out["skipped"][0] == {"rung": "pointer", "python": gone.as_posix(), "why": "not there"}
    assert out["skipped"][1]["rung"] == "env:host-3.13.15-1a2b3c4d"
    assert run.asked(a) == [], "an older one is not asked once a newer one starts"


def test_the_pcs_python_at_or_above_the_floor_when_nothing_of_openfists_starts(root, monkeypatch, PC):
    monkeypatch.setattr(pyruntime, "HOST_FLOOR", (3, 9))
    point(root, env(root, "host-3.13.15"))
    run = Ladder(root, good=[PC], versions={PC: "3.9.6"})
    out = pyruntime.choose(root, run, pc=PC)
    assert (out["state"], out["rung"], out["python"]) == ("chosen", "pc", PC)
    assert not [c for c in run.calls if c[:3] == ["uv", "python", "install"]], "nothing built while the PC's python loads it"


def test_below_the_floor_the_pcs_python_is_never_started_and_openfists_is_built_again(root, monkeypatch, PC):
    monkeypatch.setattr(pyruntime, "HOST_FLOOR", (3, 13))
    broken = env(root, "host-3.13.9")
    rec = pyruntime.load(root)
    rec["active"] = "host-3.13.9"
    pyruntime.save(root, rec)
    point(root, broken)
    run = Ladder(root, good=[PC], versions={PC: "3.9.6"})
    out = pyruntime.choose(root, run, pc=PC)
    assert out["state"] == "healed" and out["rung"] == "healed", out
    assert run.asked(PC) == [], "a Python below the floor is not even asked to import the agent's packages"
    assert out["skipped"][-1] == {"rung": "pc", "python": Path(PC).as_posix(), "why": "Python 3.9.6 is below 3.13, the oldest the agent loads"}
    healed = out["heal"]
    assert healed["env"] == "host-3.13.9-healed", "the broken one of the same name is neither removed nor reused"
    assert broken.is_file()
    rec = pyruntime.load(root)
    assert rec["active"] == "host-3.13.9-healed" and rec["previous"] == "host-3.13.9" and rec["heal"]["state"] == "healed"
    assert (root / "agent-python.txt").read_text().strip() == healed["python"] == out["python"]
    assert [c for c in run.calls if c[0] == PC] == [[PC, "-c", VERSION_CODE]], "the PC's python gains nothing (uv was OpenFist's own)"


def test_a_pcs_python_that_cannot_import_the_packages_heals_where_openfists_python_was_installed(root, PC):
    point(root, env(root, "host-3.13.9"))
    run = Ladder(root, versions={PC: "%d.%d.6" % pyruntime.HOST_FLOOR})   # at the floor, without the agent's packages
    out = pyruntime.choose(root, run, pc=PC)
    assert out["state"] == "healed" and out["skipped"][-1]["why"] == "cannot import the agent's packages"
    egress = [json.loads(x)["host"] for x in (root / "egress.jsonl").read_text().splitlines()]
    install = run.calls.index(["uv", "python", "install", "3.13"])
    pip = next(i for i, c in enumerate(run.calls) if c[1:3] == ["pip", "install"])
    assert install < pip and set(pyruntime.PACKAGE_HOSTS) <= set(egress), "every download host written down"


def test_where_openfists_python_was_never_installed_nothing_is_downloaded(root, PC):
    run = Ladder(root, versions={PC: "%d.%d.12" % pyruntime.HOST_FLOOR})   # loads the agent's code, lacks its packages
    out = pyruntime.choose(root, run, pc=PC)
    assert (out["state"], out["python"]) == ("last_resort", PC)
    assert "never installed here" in out["why"] and not root.exists()
    assert run.calls == [[PC, "-c", VERSION_CODE], [PC, "-c", pyruntime.START_CHECK]]


def test_staging_tries_its_own_pointer_first_and_never_heals(root, PC):
    prod, cand = env(root, "host-3.13.15"), env(root, "host-3.13.18")
    point(root, prod)
    point(root, cand, "staging-python.txt")
    out = pyruntime.choose(root, Ladder(root, good=[cand, prod]), staging=True, pc=PC)
    assert out["rung"] == "staging"
    out = pyruntime.choose(root, Ladder(root, good=[prod]), staging=True, pc=PC)
    assert out["rung"] == "pointer"
    run = Ladder(root, versions={PC: "3.9.6"})
    out = pyruntime.choose(root, run, staging=True, pc=PC)
    assert out["state"] == "last_resort" and "staging never heals" in out["why"]
    assert not [c for c in run.calls if c[:1] == ["uv"]]


def test_a_failed_heal_answers_with_the_last_resort_and_waits_before_the_next_try(root, PC):
    point(root, env(root, "host-3.13.9"))
    run = Ladder(root, versions={PC: "3.9.6"}, fail="python install")
    out = pyruntime.choose(root, run, pc=PC)
    assert (out["state"], out["python"]) == ("last_resort", PC) and out["heal"]["state"] == "failed"
    assert pyruntime.load(root)["heal"]["state"] == "failed"
    run2 = Ladder(root, versions={PC: "3.9.6"})
    again = pyruntime.choose(root, run2, pc=PC)
    assert again["heal"]["state"] == "waiting" and not [c for c in run2.calls if c[:1] == ["uv"]], \
        "each start does not wait on a download that just failed"
    assert pyruntime.heal(root, run2, force=True)["state"] == "healed", "the command heals now"


def test_one_heal_at_a_time(root, PC):
    point(root, env(root, "host-3.13.9"))
    (root / pyruntime.HEAL_LOCK).write_text("{}")
    out = pyruntime.choose(root, Ladder(root, versions={PC: "3.9.6"}), pc=PC)
    assert out["state"] == "last_resort" and out["heal"]["state"] == "busy"
    old = time.time() - pyruntime.HEAL_LOCK_STALE_S - 60
    os.utime(str(root / pyruntime.HEAL_LOCK), (old, old))
    out = pyruntime.choose(root, Ladder(root, versions={PC: "3.9.6"}), pc=PC)
    assert out["state"] == "healed" and not (root / pyruntime.HEAL_LOCK).exists(), "a dead heal's lock is taken over, then let go"


def test_the_heal_never_touches_the_real_folder_under_a_test(monkeypatch):
    monkeypatch.setattr(pyruntime, "find_uv", lambda r=None: "uv")
    with pytest.raises(RuntimeError):
        pyruntime.heal(pyruntime.ROOT, Ladder(pyruntime.ROOT))


# --------------------------------------------------------------------------- the door and the command line

def test_the_door_says_each_rung_it_passed_over_before_the_python_it_runs(root):
    old, new = env(root, "host-3.13.15"), env(root, "host-3.13.18")
    rec = pyruntime.load(root)
    rec["previous"] = "host-3.13.15"
    pyruntime.save(root, rec)
    point(root, new)
    started, sink = [], io.BytesIO()

    def popen(cmd, **kw):
        started.append(cmd)
        return SimpleNamespace(stdout=io.BytesIO(b"ok\n"), wait=lambda: 0)

    assert pyruntime.run_on_own(["-m", "pytest"], root, run=Ladder(root, good=[old]), popen=popen, sink=sink) == 0
    assert pyruntime._norm(started[0][0]) == pyruntime._norm(str(old))
    lines = sink.getvalue().decode().splitlines()
    assert lines == [f"[python] skipped pointer ({new.as_posix()}): cannot import the agent's packages",
                     "[python] " + old.as_posix(), "ok"]
    assert pyruntime.own_python(root, Ladder(root, good=[old])) == old.as_posix()


def test_choose_on_the_command_line_names_its_choice_on_one_line():
    r = subprocess.run([sys.executable, "-B", str(REPO / "scripts" / "pyruntime.py"), "choose", "--no-heal"],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=str(REPO))
    out = r.stdout.decode("utf-8", "replace").splitlines()
    assert r.returncode == 0, out
    chosen = [ln for ln in out if ln.startswith(pyruntime.CHOSEN_MARK)]
    result = json.loads([ln for ln in out if ln.startswith(pyruntime.RESULT_MARK)][-1][len(pyruntime.RESULT_MARK):])
    assert len(chosen) == 1 and chosen[0][len(pyruntime.CHOSEN_MARK):] == Path(result["python"]).as_posix()
    assert result["command"] == "choose" and "heal" not in result


# --------------------------------------------------------------------------- the start scripts ask the same ladder

PS1 = (REPO / "scripts" / "start-host-control.ps1").read_text(encoding="utf-8-sig")
SH = (REPO / "scripts" / "start-host-control.sh").read_text(encoding="utf-8")


def test_both_start_scripts_ask_choose_after_their_pointer_and_read_its_line():
    for text, ask, check in ((PS1, '"choose")', "& $named -c"), (SH, '/pyruntime.py" choose', '"${NAMED}" -c')):
        assert pyruntime.CHOSEN_MARK in text and ask in text and "--staging" in text
        assert text.index(check) < text.index(ask), "the pointer is the fast path: no other Python needed when it starts"
    assert 'foreach ($launcher in @("python", $named))' in PS1, "the PC's python asks first, the pointer's own when none"
    assert 'for LAUNCHER in python python3 "${NAMED}"; do' in SH
    assert "$chooseSaid" in PS1[PS1.index('"[start] python: $py"'):], "why not the pointer reaches the agent's log"


def _choose_block(sh):
    start = sh.index("# 11ga PU1")
    end = sh.index('echo "[info] Python: ${PY}"', start) + len('echo "[info] Python: ${PY}"')
    return sh[start:end]


@pytest.mark.skipif(os.name == "nt" or not Path("/bin/bash").exists(), reason="runs the shell script's choice with fake Pythons")
@pytest.mark.parametrize("case", ["good", "broken", "staging", "no-pc-python", "nobody-answers"])
def test_the_shell_choice_runs_the_pointer_then_asks_the_ladder(tmp_path, case):
    runtime, bin_dir, scripts = tmp_path / ".openfist-python", tmp_path / "bin", tmp_path / "scripts"
    for d in (runtime, bin_dir, scripts):
        d.mkdir()
    for tool in ("head", "tr", "sed", "tail", "grep", "basename"):   # the block's own tools, and no python on PATH
        for where in ("/usr/bin", "/bin"):
            if Path(where, tool).exists():
                (bin_dir / tool).symlink_to(Path(where, tool))
                break
    log = tmp_path / "asked.txt"

    def fake(path, check_code, says):
        path.write_text('#!/bin/sh\necho "$(basename "$0") $*" >> "%s"\ncase "$*" in *pyruntime.py*choose*) %s ;; esac\nexit %d\n'
                        % (log, says, check_code))
        path.chmod(0o755)
        return path

    named = fake(tmp_path / "named", 0 if case == "good" else 1, "exit 0" if case != "no-pc-python" else
                 'echo "[python] skipped pointer: x"; echo "=== openfist python chosen: /from/named"; echo "=== openfist python: {}"; exit 0')
    if case != "no-pc-python":
        fake(bin_dir / "python", 0, "exit 0" if case == "nobody-answers"
             else 'echo "=== openfist python chosen: /from/ladder"; exit 0')
    (runtime / "agent-python.txt").write_text(str(named) + "\r\n")
    if case == "staging":
        (runtime / "staging-python.txt").write_text(str(named) + "\n")
    script = tmp_path / "choose.sh"
    script.write_text('set -euo pipefail\nROOT_DIR=%s\nSCRIPT_DIR=%s\nSTAGING=%s\n%s\necho "CHOSE=${PY}"\n'
                      % (tmp_path, scripts, "true" if case == "staging" else "false", _choose_block(SH)))
    r = subprocess.run(["/bin/bash", str(script)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                       env={"PATH": str(bin_dir)})
    assert r.returncode == 0, r.stdout
    chose = r.stdout.strip().splitlines()[-1].split("=", 1)[1]
    asked = log.read_text().splitlines() if log.exists() else []
    want = {"good": str(named), "broken": "/from/ladder", "staging": "/from/ladder", "no-pc-python": "/from/named",
            "nobody-answers": "python"}[case]
    assert chose == want, r.stdout
    if case == "good":
        assert asked == ["named -c import fastapi, uvicorn, pydantic"], "nothing else asked when the pointer starts"
    if case in ("broken", "staging"):
        flag = " --staging" if case == "staging" else ""
        assert ("python -B %s/pyruntime.py choose%s" % (scripts, flag)) in asked, asked
    if case == "no-pc-python":
        assert "[python] skipped pointer: x" in r.stdout and "=== openfist python: " not in r.stdout


# --------------------------------------------------------------------------- the floor the ladder holds is the trees'

def test_the_ladders_floor_is_the_floor_of_what_the_agent_and_the_suite_load():
    import test_py39_compat as compat
    assert set(pyruntime.HOST_TREES) <= set(compat.FLOORS)
    assert pyruntime.HOST_FLOOR == max(compat.FLOORS[t][0] for t in pyruntime.HOST_TREES), \
        "lift pyruntime.HOST_FLOOR with FLOORS (PU5 part 4): the PC's python must never run code above its floor"
    others = set(compat.FLOORS) - set(pyruntime.HOST_TREES)
    assert others == {"openfist-service", "openfist-runner", "image-backend"}, "a new tree: does the agent or the suite load it?"
