"""10bc PU5 part 3b (REQUIREMENTS 11ga): .venv-image onto OpenFist's own Python, beside the running one.

`pyvenvs.py image` makes .venv-image.new on OpenFist's Python of install.IMAGE_MINOR with the running venv's own versions
as pins (torch from its index without its dependencies, then the image packages), proves torch sees the device the running
one sees, smokes imaged.py from it on a spare port (one small picture), and only then switches: the image backend's task
stopped, the old venv aside into kept/, the new one into place, the task started, its /health. Anything red puts the old
one back. The game check comes first and again before the smoke and the switch; the night never runs it. All on fakes in
a temporary folder: no pip, no venv, no download, no task, nothing real touched.
"""
import base64
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import pyruntime  # noqa: E402
import pyvenvs  # noqa: E402

FREEZE = "pip==26.0.1\nsetuptools==56.0.0\ntorch==2.5.1+cu121\ndiffusers==0.36.0\nnumpy==2.0.2\n-e git+https://x/y#egg=z\n"
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 64).decode("ascii")
INFO = {"os": "windows", "nvidia": True, "accelerator": "cuda"}


class Fake:
    """`run` on either layout: venv, pip freeze / install / check, the device check, the running programs, schtasks."""

    def __init__(self, repo, windows=False, new_version="3.12.13", old_device="cuda", new_device="cuda", fail=(),
                 running=False, task=True, procs_ok=True):
        self.repo, self.windows, self.calls, self.tasks = repo, windows, [], []
        self.new_version, self.old_device, self.new_device, self.fail = new_version, old_device, new_device, set(fail)
        self.running, self.task, self.procs_ok, self.end_stops = running, task, procs_ok, True

    def procs(self):
        exe = "Scripts\\python.exe" if self.windows else "bin/python"
        return (str(self.repo / ".venv-image") + ("\\" if self.windows else "/") + exe) if self.running else "other"

    def __call__(self, cmd, **kw):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        ok = SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[0] in ("ps", "powershell"):
            return SimpleNamespace(returncode=0 if self.procs_ok else 1, stdout=self.procs(), stderr="")
        if cmd[0] == "schtasks":
            self.tasks.append(cmd[1])
            if cmd[1] == "/query":
                return ok if self.task else SimpleNamespace(returncode=1, stdout="", stderr="no such task")
            if cmd[1] == "/end" and self.end_stops:
                self.running = False
            if cmd[1] == "/run":
                self.running = True
            return ok
        if cmd[1:3] == ["-m", "venv"]:
            if "venv" in self.fail:
                return SimpleNamespace(returncode=1, stdout="", stderr="venv broke")
            d = Path(cmd[3])
            py = pyvenvs.venv_python(d, self.windows)
            py.parent.mkdir(parents=True)
            py.write_text("")
            (d / "pyvenv.cfg").write_text("home = %s\nversion = %s\n" % (Path(cmd[0]).parent, self.new_version))
            return ok
        if cmd[1:4] == ["-m", "pip", "freeze"]:
            return SimpleNamespace(returncode=0, stdout=FREEZE, stderr="")
        if cmd[1:4] == ["-m", "pip", "install"]:
            step = "torch" if "--no-deps" in cmd else "packages"
            return SimpleNamespace(returncode=1, stdout="", stderr=f"{step} said no") if step in self.fail else ok
        if cmd[1:4] == ["-m", "pip", "check"]:
            return SimpleNamespace(returncode=1, stdout="", stderr="check said no") if "check" in self.fail else ok
        if cmd[1:3] == ["-c", pyvenvs.IMAGE_CHECK]:
            dev = self.new_device if pyvenvs.IMAGE_NEW in cmd[0] else self.old_device
            return SimpleNamespace(returncode=0 if dev else 1, stdout=(dev or "") + "\n", stderr="")
        return ok

    def pip_installs(self):
        return [c for c in self.calls if c[1:4] == ["-m", "pip", "install"]]


class Backend:
    """The fake HTTP side: the smoke's imaged.py and the production backend."""

    def __init__(self, fake=None, smoke_health=True, picture=True, prod_health=True):
        self.fake, self.smoke_health, self.picture, self.prod_health, self.calls = fake, smoke_health, picture, prod_health, []

    def __call__(self, url, body=None, timeout=10):
        self.calls.append((url, body))
        if url.endswith("/unload"):
            return {"ok": True}
        if ":18999/" in url:
            if url.endswith("/health"):
                return {"status": "ok", "device": "cuda"} if self.smoke_health else None
            return {"images": [PNG]} if self.picture else {"images": []}
        if url.endswith("/health"):
            return {"status": "ok"} if self.prod_health and (self.fake is None or self.fake.running) else None
        return None


class Proc:
    def __init__(self):
        self.rc, self.terminated = None, False

    def poll(self):
        return self.rc

    def terminate(self):
        self.terminated, self.rc = True, 0

    def wait(self, timeout=None):
        return self.rc

    def kill(self):
        self.rc = -9


@pytest.fixture
def where(tmp_path, monkeypatch):
    repo, root = tmp_path / "repo", tmp_path / "repo" / ".openfist-python"
    root.mkdir(parents=True)
    (repo / "image-backend").mkdir()
    pyruntime.save(root, {"envs": {}, "active": None})
    interp = root / "python" / "cpython-3.12" / "python"
    interp.parent.mkdir(parents=True)
    interp.write_text("")
    monkeypatch.setattr(pyruntime, "interpreter", lambda root_, run, minor: {
        "state": "ready", "interpreter": interp.as_posix(), "version": "3.12.13"})
    monkeypatch.setattr(pyvenvs._install(), "detect_platform", lambda: dict(INFO))
    monkeypatch.delenv("OPENFIST_IMAGE_PORT", raising=False)
    return SimpleNamespace(repo=repo, root=root, interp=interp)


def old_venv(w, windows=False, version="3.9.6", home=None):
    d = w.repo / ".venv-image"
    home = home or (w.repo.parent / "pc" / "python3.9")
    py = pyvenvs.venv_python(d, windows)
    py.parent.mkdir(parents=True)
    py.write_text("")
    (d / "pyvenv.cfg").write_text("home = %s\nversion = %s\n" % (home, version))
    (d / "marker").write_text("the old one")
    return d


def go(w, fake, backend=None, game=lambda: "", windows=False, procs=None, **kw):
    procs = procs if procs is not None else []
    popen = lambda cmd, **k: (procs.append((cmd, k, Proc())), procs[-1][2])[1]  # noqa: E731
    return pyvenvs.move_image(w.repo, w.root, fake, popen, windows=windows, game=game,
                              http=backend or Backend(fake), sleep=lambda s: None, smoke_port=18999, **kw)


# --------------------------------------------------------------------------- what it says before it does anything
def test_dry_run_current_skipped_and_absent_touch_nothing(where):
    fake = Fake(where.repo)
    assert go(where, fake)["state"] == "absent"
    old_venv(where)
    out = go(where, fake, dry_run=True)
    assert out["state"] == "dry_run" and out["from"] == "3.9.6" and "PC's Python" in out["behind"] and fake.calls == []
    (where.root / pyruntime.RECORD).unlink()
    assert go(where, fake)["state"] == "skipped" and fake.calls == []
    pyruntime.save(where.root, {"envs": {}, "active": None})
    cfg = where.repo / ".venv-image" / "pyvenv.cfg"
    cfg.write_text("home = %s\nversion = 3.12.13\n" % where.interp.parent)
    assert go(where, fake)["state"] == "current" and fake.calls == []
    st = pyvenvs.status(where.repo, where.root)["venvs"][".venv-image"]
    assert st["behind"] == "" and st["not_moved_here"]


def test_a_game_on_the_card_stops_it_before_anything_is_made(where):
    old_venv(where)
    fake = Fake(where.repo)
    out = go(where, fake, game=lambda: "in use: SomeGame.exe")
    assert out["state"] == "waiting" and "SomeGame" in out["why"] and fake.calls == []
    assert not (where.repo / pyvenvs.IMAGE_NEW).exists()


# --------------------------------------------------------------------------- the green path
def test_made_beside_with_the_running_ones_pins_smoked_then_switched(where):
    d = old_venv(where)
    fake, backend, procs = Fake(where.repo), None, []
    backend = Backend(fake)
    out = go(where, fake, backend, procs=procs)
    assert out["state"] == "moved", out
    assert (out["from"], out["to"], out["restarted"]) == ("3.9.6", "3.12.13", False)
    assert pyvenvs.version_of(d) == "3.12.13" and pyruntime._inside(pyvenvs.cfg(d)["home"], where.root)
    kept = where.root / pyvenvs.KEPT / out["kept"]
    assert (kept / "marker").read_text() == "the old one" and out["kept"].startswith("venv-image-3.9.6-")
    assert not (where.repo / pyvenvs.IMAGE_NEW).exists()
    # the pins: the running one's versions, less pip's own tools and anything not name==version
    assert (d / pyvenvs.PINS_FILE).read_text().split() == ["torch==2.5.1+cu121", "diffusers==0.36.0", "numpy==2.0.2"]
    torch_step, packages = fake.pip_installs()
    pin_arg = ["-c", str(where.repo / pyvenvs.IMAGE_NEW / pyvenvs.PINS_FILE)]
    assert "--no-deps" in torch_step and "--index-url" in torch_step and torch_step[-2:] == pin_arg
    assert "--index-url" not in packages and packages[-2:] == pin_arg
    assert {"torch", "diffusers", "uvicorn", "pillow"} <= set(packages)
    # the smoke: the production backend let go of the card first, then /health and one small picture on the spare port
    urls = [u for u, _ in backend.calls]
    assert urls[0] == "http://127.0.0.1:7860/unload"
    assert "http://127.0.0.1:18999/sdapi/v1/txt2img" in urls
    cmd, kw, proc = procs[0]
    assert cmd[0].endswith(str(Path(pyvenvs.IMAGE_NEW) / "bin" / "python")) and cmd[-1] == "imaged.py"
    assert kw["env"]["OPENFIST_IMAGE_HOST"] == "127.0.0.1" and kw["env"]["OPENFIST_IMAGE_PORT"] == "18999"
    assert proc.terminated, "the smoke's imaged.py is stopped"
    assert out["smoke"]["ok"] and out["smoke"]["bytes"] > 8
    rec = pyruntime.load(where.root)["native"][".venv-image"]
    assert rec["from"] == "3.9.6" and rec["to"] == "3.12.13" and rec["kept"] == out["kept"] and rec["failed"] is None


def test_every_download_host_gets_its_egress_line_before_pip(where):
    old_venv(where)
    seen = []

    class Watch(Fake):
        def __call__(self, cmd, **kw):
            if [str(c) for c in cmd][1:4] == ["-m", "pip", "install"]:
                lines = (where.root / "egress.jsonl").read_text().splitlines()
                seen.append({json.loads(x)["host"] for x in lines})
            return super().__call__(cmd, **kw)

    out = go(where, Watch(where.repo))
    hosts = {pyvenvs.TORCH_HOST, "pypi.org", "files.pythonhosted.org"}
    assert out["state"] == "moved" and seen and all(hosts <= s for s in seen)
    assert hosts <= {e["host"] for e in out["egress"]}


def test_the_running_backend_is_stopped_by_its_task_and_started_again_from_the_new_venv(where):
    d = old_venv(where, windows=True)
    fake = Fake(where.repo, windows=True, running=True)
    out = go(where, fake, windows=True)
    assert out["state"] == "moved" and out["restarted"] is True, out
    assert fake.tasks == ["/query", "/end", "/run"] and fake.running
    assert pyvenvs.version_of(d) == "3.12.13"
    assert all(c[3] == pyvenvs.IMAGE_TASK for c in fake.calls if c[0] == "schtasks")


def test_a_new_venv_left_beside_by_a_try_that_waited_is_used_again(where):
    old_venv(where)
    games = iter(["", "", "in use: SomeGame.exe"])
    first = go(where, Fake(where.repo), game=lambda: next(games))
    assert first["state"] == "waiting" and (where.repo / pyvenvs.IMAGE_NEW).is_dir(), "kept for the next try"
    fake = Fake(where.repo)
    out = go(where, fake)
    assert out["state"] == "moved" and out["built"]["reused"] is True
    assert fake.pip_installs() == [] and not [c for c in fake.calls if c[1:3] == ["-m", "venv"]]


# --------------------------------------------------------------------------- red puts the old one back
@pytest.mark.parametrize("fail,said", [("venv", "could not make the venv"), ("torch", "torch from its index"),
                                       ("packages", "image packages"), ("check", "pip check")])
def test_a_red_build_removes_the_new_one_and_leaves_the_old_one_alone(where, fail, said):
    d = old_venv(where)
    out = go(where, Fake(where.repo, fail=[fail]))
    assert out["state"] == "failed" and said in out["why"]
    assert (d / "marker").read_text() == "the old one" and pyvenvs.version_of(d) == "3.9.6"
    assert not (where.repo / pyvenvs.IMAGE_NEW).exists()
    assert pyruntime.load(where.root)["native"][".venv-image"]["failed"]["to"] == "3.12.13"


def test_torch_that_sees_another_device_than_the_running_one_is_red(where):
    d = old_venv(where)
    out = go(where, Fake(where.repo, new_device="cpu"))
    assert out["state"] == "failed" and "sees cpu" in out["why"] and "running one sees cuda" in out["why"]
    assert (d / "marker").is_file() and not (where.repo / pyvenvs.IMAGE_NEW).exists()


@pytest.mark.parametrize("health,picture", [(False, True), (True, False)])
def test_a_red_smoke_switches_nothing(where, health, picture):
    d = old_venv(where)
    fake, procs = Fake(where.repo), []
    out = go(where, fake, Backend(fake, smoke_health=health, picture=picture), procs=procs)
    assert out["state"] == "failed" and "new venv" in out["why"]
    assert (d / "marker").is_file() and not (where.repo / pyvenvs.IMAGE_NEW).exists()
    assert procs[0][2].terminated


def test_a_backend_that_runs_without_its_task_is_never_stopped_by_hand(where):
    d = old_venv(where, windows=True)
    fake = Fake(where.repo, windows=True, running=True, task=False)
    out = go(where, fake, windows=True)
    assert out["state"] == "waiting" and pyvenvs.IMAGE_TASK in out["why"]
    assert fake.tasks == ["/query"] and (d / "marker").is_file() and (where.repo / pyvenvs.IMAGE_NEW).is_dir()


def test_a_backend_that_does_not_stop_is_started_again_and_nothing_moves(where):
    d = old_venv(where, windows=True)
    fake = Fake(where.repo, windows=True, running=True)
    fake.end_stops = False
    out = go(where, fake, windows=True)
    assert out["state"] == "waiting" and "did not stop" in out["why"]
    assert fake.tasks == ["/query", "/end", "/run"] and (d / "marker").is_file()


def test_a_new_venv_the_backend_cannot_answer_from_puts_the_old_one_back_and_starts_it(where):
    d = old_venv(where, windows=True)
    fake = Fake(where.repo, windows=True, running=True)

    class NoAnswer(Backend):
        def __call__(self, url, body=None, timeout=10):
            if ":7860/health" in url:
                self.calls.append((url, body))
                return None
            return super().__call__(url, body, timeout)

    out = go(where, fake, NoAnswer(fake), windows=True)
    assert out["state"] == "failed" and out["put_back"] is True and "old one is back" in out["why"]
    assert (d / "marker").read_text() == "the old one" and pyvenvs.version_of(d) == "3.9.6"
    assert fake.tasks == ["/query", "/end", "/run", "/end", "/run"] and fake.running
    assert not (where.repo / pyvenvs.IMAGE_NEW).exists()


def test_unreadable_running_programs_wait(where):
    d = old_venv(where)
    out = go(where, Fake(where.repo, procs_ok=False))
    assert out["state"] == "waiting" and "running programs" in out["why"] and (d / "marker").is_file()


# --------------------------------------------------------------------------- what never runs it
def test_the_night_and_move_never_touch_the_image_venv(where):
    d = old_venv(where)
    fake = Fake(where.repo)
    out = pyvenvs.night_step(where.repo, where.root, fake, windows=False)
    assert ".venv-image" not in out.get("venvs", {}) and (d / "marker").is_file()
    assert pyvenvs.move_one(".venv-image", where.repo, where.root, fake, windows=False)["state"] == "refused"
    assert not [c for c in fake.calls if pyvenvs.IMAGE in " ".join(c)]


def test_the_game_check_is_loop_py_playing_and_any_answer_but_clear_is_a_wait():
    seen = []

    def run(cmd, **kw):
        seen.append([str(c) for c in cmd])
        return SimpleNamespace(returncode=rc, stdout=out, stderr="")

    rc, out = 0, "clear: no program of yours is using the graphics card\n"
    assert pyvenvs.game_check(run) == ""
    assert seen[0][-2:] == [str(REPO / "scripts" / "selfimprove" / "loop.py"), "playing"]
    rc, out = 1, "in use: SomeGame.exe\n"
    assert pyvenvs.game_check(run) == "in use: SomeGame.exe"
    rc, out = 2, ""
    assert pyvenvs.game_check(run).startswith("unknown")


def test_the_image_minor_and_packages_come_from_the_installer():
    inst = pyvenvs._install()
    assert inst.IMAGE_MINOR == "3.12" and "diffusers" in inst.IMAGE_PACKAGES
    assert pyvenvs.IMAGE_TASK.endswith("OpenFist Image Backend")
    text = (REPO / "scripts" / "install-services.ps1").read_text(encoding="utf-8", errors="replace")
    assert 'Name = "OpenFist Image Backend"' in text and '$taskPath = "\\OpenFist\\"' in text
