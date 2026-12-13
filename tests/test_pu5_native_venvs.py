"""10bc PU5 part 3 (REQUIREMENTS 11ga): the launcher's native venvs on OpenFist's own Python.

.venv-service and .venv-runner (start-stack's native fallback, 11bn/11bo) made from the PC's Python are made again on the
interpreter of the environment the agent runs on, from the host lock of its minor (scripts/pyvenvs.py): the old one moved
aside first and put back on anything red, kept a week after a green move, never touched while a program runs from it.
The night moves the ones behind (loop.py python); start-stack's venv base walks the one ladder after its pointer. All on
fakes in a temporary folder: no pip, no venv, no download, nothing real touched.
"""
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
import pyruntime  # noqa: E402
import pyvenvs  # noqa: E402


class Fake:
    """A fake `run` on a POSIX layout: `-m venv DIR` makes DIR with bin/python and a pyvenv.cfg on the base's folder;
    pip install / pip check / the import check answer from `fail`; `ps` answers `procs` (None = it fails)."""

    def __init__(self, version="3.13.15", fail=(), procs=""):
        self.calls, self.version, self.fail, self.procs = [], version, set(fail), procs

    def __call__(self, cmd, **kw):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        if cmd[:1] == ["ps"]:
            return SimpleNamespace(returncode=1 if self.procs is None else 0, stdout=self.procs or "", stderr="")
        if cmd[1:3] == ["-m", "venv"]:
            if "venv" in self.fail:
                return SimpleNamespace(returncode=1, stdout="", stderr="venv broke")
            d = Path(cmd[3])
            (d / "bin").mkdir(parents=True)
            (d / "bin" / "python").write_text("")
            (d / "pyvenv.cfg").write_text("home = %s\ninclude-system-site-packages = false\nversion = %s\n"
                                          % (Path(cmd[0]).parent, self.version))
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        step = "install" if cmd[1:4] == ["-m", "pip", "install"] else "check" if cmd[1:4] == ["-m", "pip", "check"] else \
            "import" if cmd[1:2] == ["-c"] else "other"
        if step in self.fail:
            return SimpleNamespace(returncode=1, stdout="", stderr=f"{step} said no")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def steps(self):
        return [c[1:4] for c in self.calls if c[:1] != ["ps"]]


@pytest.fixture
def where(tmp_path):
    repo, root = tmp_path / "repo", tmp_path / "repo" / ".openfist-python"
    (repo / "locks").mkdir(parents=True)
    (repo / "locks" / "host-py3.13.txt").write_text("fastapi==0.116.1\n")
    for req in pyvenvs.NATIVE.values():
        f = repo / req["requirements"]
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("fastapi==0.116.1\n")
    interp = root / "python" / "cpython-3.13" / "bin" / "python3"
    interp.parent.mkdir(parents=True)
    interp.write_text("")
    env_py = pyruntime.env_python(root / "envs" / "host-3.13.15")
    env_py.parent.mkdir(parents=True)
    env_py.write_text("")
    pyruntime.save(root, {"envs": {"host-3.13.15": {"python": env_py.as_posix(), "interpreter": interp.as_posix(),
                                                     "version": "3.13.15"}}, "active": "host-3.13.15"})
    return SimpleNamespace(repo=repo, root=root, interp=interp, pc=tmp_path / "pc" / "python3.9")


def pc_venv(w, name=".venv-service", version="3.9.6", home=None):
    d = w.repo / name
    (d / "bin").mkdir(parents=True)
    (d / "bin" / "python").write_text("")
    (d / "pyvenv.cfg").write_text("home = %s\nversion = %s\n" % (home or w.pc.parent, version))
    (d / "marker").write_text("the old one")
    return d


def move(w, fake, name=None, **kw):
    return pyvenvs.move(name, w.repo, w.root, fake, windows=False, **kw)


def egress_lines(w):
    try:
        return [json.loads(x) for x in (w.root / "egress.jsonl").read_text().splitlines()]
    except OSError:
        return []


# --------------------------------------------------------------------------- the move
def test_a_venv_made_from_the_pcs_python_is_made_again_on_openfists_from_the_lock(where):
    d = pc_venv(where)
    fake = Fake()
    out = move(where, fake, ".venv-service")
    assert out["state"] == "moved", out
    item = out["venvs"][".venv-service"]
    assert (item["from"], item["to"]) == ("3.9.6", "3.13.15") and "PC's Python" in item["behind"]
    cfg = pyvenvs.cfg(d)
    assert cfg["version"] == "3.13.15" and pyruntime._inside(cfg["home"], where.root), "made from OpenFist's interpreter"
    assert Path(fake.calls[1][0]) == where.interp and fake.calls[1][1:3] == ["-m", "venv"]
    install = [c for c in fake.calls if c[1:4] == ["-m", "pip", "install"]][0]
    req = where.repo / "openfist-service" / "requirements.txt"
    assert install[-4:] == ["-r", str(req), "-c", str(where.repo / "locks" / "host-py3.13.txt")], "from the minor's lock"
    assert [s for s in fake.steps()][-3:] == [["-m", "pip", "install"], ["-m", "pip", "check"], ["-c", pyvenvs.NATIVE[".venv-service"]["check"]]]
    kept = where.root / pyvenvs.KEPT / item["kept"]
    assert (kept / "marker").read_text() == "the old one" and item["kept"].startswith("venv-service-3.9.6-")
    rec = pyruntime.load(where.root)["native"][".venv-service"]
    assert rec["from"] == "3.9.6" and rec["to"] == "3.13.15" and rec["kept"] == item["kept"] and rec["failed"] is None


def test_every_download_host_gets_its_egress_line_before_pip_and_the_result_carries_them(where):
    pc_venv(where)
    seen = []

    class Watch(Fake):
        def __call__(self, cmd, **kw):
            if [str(c) for c in cmd][1:4] == ["-m", "pip", "install"]:
                seen.append(len(egress_lines(where)))
            return super().__call__(cmd, **kw)
    out = move(where, Watch(), ".venv-service")
    assert seen == [len(pyruntime.PACKAGE_HOSTS)], "the lines are written before anything comes down"
    assert {e["host"] for e in out["egress"]} == set(pyruntime.PACKAGE_HOSTS)
    assert all(e["credentials"] is False and e["opt_in"] == pyruntime.OPT_IN for e in out["egress"])


@pytest.mark.parametrize("step", ["venv", "install", "check", "import"])
def test_anything_red_puts_the_old_one_back_and_leaves_nothing_half_made(where, step):
    d = pc_venv(where)
    out = move(where, Fake(fail={step}), ".venv-service")
    item = out["venvs"][".venv-service"]
    assert out["state"] == "failed" and item["put_back"] is True, out
    assert (d / "marker").read_text() == "the old one" and pyvenvs.version_of(d) == "3.9.6"
    assert not [p for p in (where.root / pyvenvs.KEPT).iterdir()], "neither the half-made one nor a copy is left"
    assert pyruntime.load(where.root)["native"][".venv-service"]["failed"]["to"] == "3.13.15"


def test_a_venv_a_program_runs_from_is_never_moved(where):
    d = pc_venv(where)
    fake = Fake(procs="/usr/bin/bash\n%s/bin/python openfist_main.py\n" % d)
    out = move(where, fake, ".venv-service")
    assert out["state"] == "waiting" and "runs from it" in out["venvs"][".venv-service"]["why"]
    assert (d / "marker").exists() and fake.steps() == [] and egress_lines(where) == []


def test_when_the_running_programs_cannot_be_read_nothing_is_moved(where):
    d = pc_venv(where)
    out = move(where, Fake(procs=None), ".venv-service")
    assert out["state"] == "waiting" and "could not read" in out["venvs"][".venv-service"]["why"]
    assert (d / "marker").exists()


def test_a_venv_on_openfists_python_and_minor_is_left_alone(where):
    d = pc_venv(where, version="3.13.15", home=where.interp.parent)
    fake = Fake()
    out = move(where, fake, ".venv-service")
    assert out["state"] == "current" and fake.calls == [] and (d / "marker").exists()


def test_on_openfists_python_but_another_minor_is_behind(where):
    other = where.root / "python" / "cpython-3.12" / "bin"
    other.mkdir(parents=True)
    pc_venv(where, version="3.12.9", home=other)
    out = move(where, Fake(), ".venv-service", dry_run=True)
    item = out["venvs"][".venv-service"]
    assert out["state"] == "dry_run" and "3.12.9" in item["behind"] and item["to"] == "3.13.15"


def test_a_dry_run_moves_and_writes_nothing(where):
    d = pc_venv(where)
    fake = Fake()
    out = move(where, fake, dry_run=True)
    assert out["state"] == "dry_run" and fake.calls == [] and (d / "marker").exists()
    assert out["venvs"][".venv-runner"]["state"] == "absent" and egress_lines(where) == []


def test_where_openfists_python_was_never_installed_nothing_is_moved(where):
    (where.root / pyruntime.RECORD).unlink()
    d = pc_venv(where)
    fake = Fake()
    out = move(where, fake)
    assert out["state"] == "skipped" and "never installed" in out["summary"] and fake.calls == [] and (d / "marker").exists()


def test_no_lock_for_the_minor_nothing_is_moved(where):
    (where.repo / "locks" / "host-py3.13.txt").unlink()
    pc_venv(where)
    fake = Fake()
    out = move(where, fake, ".venv-service")
    assert out["venvs"][".venv-service"]["state"] == "skipped" and "no lock" in out["venvs"][".venv-service"]["why"]
    assert fake.calls == []


def test_the_image_venv_and_the_old_agent_venv_are_reported_never_moved_here(where):
    pc_venv(where, ".venv-image")
    pc_venv(where, ".venv-host")
    for name in (".venv-image", ".venv-host"):
        out = pyvenvs.move_one(name, where.repo, where.root, Fake(), windows=False)
        assert out["state"] == "refused" and out["why"] == pyvenvs.REPORTED[name]
    st = pyvenvs.status(where.repo, where.root)
    assert st["venvs"][".venv-image"]["not_moved_here"] and st["venvs"][".venv-image"]["version"] == "3.9.6"
    assert st["venvs"][".venv-service"] == {"there": False} and st["target"]["minor"] == "3.13"


def test_both_native_venvs_move_and_the_worst_state_is_the_result(where):
    pc_venv(where, ".venv-service")
    pc_venv(where, ".venv-runner")

    class RunnerRed(Fake):
        def __call__(self, cmd, **kw):
            cmd = [str(c) for c in cmd]
            if cmd[1:4] == ["-m", "pip", "install"] and "openfist-runner" in " ".join(cmd):
                return SimpleNamespace(returncode=1, stdout="", stderr="no wheel")
            return super().__call__(cmd, **kw)
    out = move(where, RunnerRed())
    assert out["venvs"][".venv-service"]["state"] == "moved" and out["venvs"][".venv-runner"]["state"] == "failed"
    assert out["state"] == "failed" and ".venv-runner: failed" in out["summary"]


# --------------------------------------------------------------------------- the one before, kept a week
def kept_dir(w, name, days_ago):
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(time.time() - days_ago * 86400))
    d = w.root / pyvenvs.KEPT / f"{name}-3.9.6-{stamp}"
    (d / "bin").mkdir(parents=True)
    (d / "bin" / "python").write_text("")
    return d


def test_the_one_before_goes_after_a_week_and_not_before(where):
    old, new = kept_dir(where, "venv-service", 8), kept_dir(where, "venv-runner", 2)
    out = pyvenvs.prune(where.repo, where.root, Fake(), windows=False)
    assert out["removed"] == [old.name] and not old.exists() and new.exists()


def test_a_kept_one_a_program_runs_from_stays(where):
    old = kept_dir(where, "venv-service", 9)
    out = pyvenvs.prune(where.repo, where.root, Fake(procs="%s/bin/python x.py\n" % old), windows=False)
    assert out["removed"] == [] and "runs from it" in out["kept"][old.name] and old.exists()
    out = pyvenvs.prune(where.repo, where.root, Fake(procs=None), windows=False)
    assert out["removed"] == [] and old.exists()


def test_the_nights_step_moves_then_prunes(where):
    pc_venv(where)
    old = kept_dir(where, "venv-runner", 10)
    out = pyvenvs.night_step(where.repo, where.root, Fake(), windows=False)
    assert out["command"] == "native" and out["state"] == "moved" and out["pruned"]["removed"] == [old.name]


# --------------------------------------------------------------------------- guards
def test_a_test_never_moves_the_checkouts_own_venvs():
    with pytest.raises(RuntimeError):
        pyvenvs.writable(pyvenvs.REPO)
    src = (REPO / "scripts" / "pyvenvs.py").read_text(encoding="utf-8")
    body = src[src.index("def move_one("):src.index("def prune(")]
    assert body.index("writable(repo)") < body.index("os.replace(") and body.index("pr.writable(root)") < body.index("os.replace(")


def test_what_moves_the_native_venvs_is_out_of_the_nights_and_si4s_reach():
    sys.path.insert(0, str(REPO / "openfist-service"))
    import self_improve  # noqa: E402
    assert self_improve.is_protected("scripts/pyvenvs.py")


def test_the_nights_python_step_runs_the_native_step_and_reports_its_egress():
    src = (REPO / "scripts" / "selfimprove" / "loop.py").read_text(encoding="utf-8")
    body = src[src.index("def cmd_python("):src.index("# ----", src.index("def cmd_python("))]
    assert "native_step(log" in body and body.index("packages_step(") < body.index("native_step(log")
    assert 'state["native"]' in body and "egress +=" in body[body.index("native_step(log"):]
    step = src[src.index("def native_step("):]
    assert "_pyvenvs().night_step(" in step[:2000]


def test_the_floors_name_what_keeps_the_native_venvs_at_them():
    """The 3.9 floor waited for this move; PU5 part 4b lifted it, and the reason now names the launcher's and the
    installer's check that keeps a native venv at it (tests/test_pu5_native_floor.py)."""
    from test_py39_compat import FLOORS
    assert "ensure_native_venv" in FLOORS["openfist-service"][1] and "NATIVE_FLOOR" in FLOORS["openfist-service"][1]
    assert "PU5 part 4b" in FLOORS["openfist-runner"][1]


# --------------------------------------------------------------------------- start-stack's venv base walks the ladder
def test_both_start_stacks_ask_the_ladder_after_their_pointer_and_before_the_pcs_python():
    ps1 = (REPO / "scripts" / "start-stack.ps1").read_text(encoding="utf-8-sig")
    sh = (REPO / "scripts" / "start-stack.sh").read_text(encoding="utf-8")
    body = ps1[ps1.index("function Find-BasePython"):ps1.index("function Get-LockArgs")]
    assert body.index("agent-python.txt") < body.index("choose --no-heal 2>$null") < body.index("foreach ($name in")
    assert "=== openfist python chosen: " in body and body.count("sys._base_executable") == 2
    body = sh[sh.index("find_base_python() {"):sh.index("lock_for() {")]
    assert body.index("agent-python.txt") < body.index("choose --no-heal 2>/dev/null") < body.index("sys.version_info[0]")
    assert "=== openfist python chosen: " in body and body.count("sys._base_executable") == 2


def _fake_py(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path


@pytest.mark.skipif(os.name == "nt" or not Path("/bin/bash").exists(), reason="runs start-stack.sh's functions with fakes")
@pytest.mark.parametrize("case", ["ladder", "nothing"])
def test_the_shell_venv_base_takes_the_ladders_choice_when_the_pointer_is_gone(tmp_path, case):
    sh = (REPO / "scripts" / "start-stack.sh").read_text(encoding="utf-8")
    funcs = sh[sh.index("find_base_python() {"):sh.index("lock_for() {")]
    root = tmp_path / "root"
    (root / ".openfist-python").mkdir(parents=True)
    (root / ".openfist-python" / "agent-python.txt").write_text(str(tmp_path / "gone" / "python") + "\n")
    base = _fake_py(tmp_path / "base" / "python3.13", "exit 0\n")
    env_py = _fake_py(tmp_path / "env" / "bin" / "python", 'echo "%s"\n' % base)   # sys._base_executable
    chosen = 'echo "[python] skipped pointer"; echo "=== openfist python chosen: %s"' % env_py if case == "ladder" else "exit 3"
    pc = _fake_py(tmp_path / "bin" / "python3",
                  'case "$*" in *pyruntime.py\\ choose\\ --no-heal*) %s;; *version_info*) echo 3;; esac\nexit 0\n' % chosen)
    script = tmp_path / "t.sh"
    script.write_text("set -euo pipefail\nROOT_DIR=%s\n%s\nfind_base_python\n" % (root, funcs))
    r = subprocess.run(["/bin/bash", str(script)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                       env={"PATH": "%s:/usr/bin:/bin" % pc.parent})
    assert r.returncode == 0, r.stdout
    assert r.stdout.strip().splitlines()[-1] == (str(base) if case == "ladder" else str(pc)), r.stdout
