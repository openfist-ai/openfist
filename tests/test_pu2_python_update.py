"""10bc PU2 (REQUIREMENTS 11ga item 2): OpenFist's own Python moves to a new patch by itself, at night.

What these hold, on fakes in a temporary folder (no download, no uv, no host, the PC's own Python never touched):
  * scripts/pyruntime.py `update`: the newest patch uv knows, built beside the running one in a folder of its own (a patch
    installed in the running one's folder would move it, unproven: uv points an environment at the minor's link), proven
    by the pre-push suite, switched to only on green (the one before kept, the Release Sync task registered again); a red
    one is removed with its folder and waits RED_WAIT_DAYS; a network failure is tried the next night; an environment that
    is or was active is never removed; a dry run downloads nothing;
  * OpenFist's own uv (tools/) is brought up to date first and preferred: uv's list of builds is compiled into uv;
  * no uv environment anywhere in the repo installs outside its folder (no ~/.local/bin link, no registry entry), and the
    egress line names the host uv's own list says the build comes from;
  * scripts/selfimprove/loop.py `python`: the night's guards (his games, other jobs, uncommitted tracked files), one
    result line;
  * the service arms it after the night's cycle and its ship gate, once a night, only while he is away; a switch, a red
    patch and a failure each get one tray note.
"""
import asyncio
import base64
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "scripts" / "selfimprove"))
sys.path.insert(0, str(REPO / "scripts" / "bench"))

import pyruntime as P  # noqa: E402
import ledger  # noqa: E402
import loop as L  # noqa: E402
import self_loop as S  # noqa: E402

EXE = "python.exe" if os.name == "nt" else "bin/python3"
URL = "https://releases.example.test/python-build-standalone/cpython-{v}-install_only.tar.gz"


def _item(version, variant="default", impl="cpython"):
    return {"key": f"{impl}-{version}-x-none", "version": version, "url": URL.format(v=version), "variant": variant,
            "implementation": impl}


class Fake:
    """uv, pip, the suite and schtasks as far as `update` can see them. Each interpreter says the version its folder names."""

    def __init__(self, root, listing=("3.13.16",), suite_green=True, fail=None, missing="", have="3.13.15"):
        self.root, self.suite_green, self.fail, self.missing, self.have = root, suite_green, fail, missing, have
        self.listing = [v if isinstance(v, dict) else _item(v) for v in listing]
        self.calls = []

    def _version_of(self, path):
        for part in Path(path).parts:
            if part.startswith("python-") and P._parts(part[len("python-"):]):
                return part[len("python-"):]
        return self.have

    def __call__(self, cmd, **kw):
        cmd = [str(c) for c in cmd]
        self.calls.append((cmd, kw))
        joined = " ".join(cmd)
        ok = SimpleNamespace(returncode=0, stdout="", stderr="")
        if self.fail and self.fail in joined:
            return SimpleNamespace(returncode=1, stdout="", stderr="boom: " + self.fail)
        if cmd[1:3] == ["python", "list"]:
            want = cmd[3]
            hits = [i for i in self.listing if i["version"] == want or i["version"].startswith(want + ".")]
            return SimpleNamespace(returncode=0, stdout=json.dumps(hits), stderr="")
        if cmd[1:3] in (["python", "install"], ["python", "find"]):
            exe = Path(kw["env"]["UV_PYTHON_INSTALL_DIR"]) / "cpython-3.13-x" / EXE
            if cmd[2] == "install":
                exe.parent.mkdir(parents=True, exist_ok=True)
                exe.write_text("")
                return ok
            return SimpleNamespace(returncode=0, stdout=str(exe) + "\n", stderr="")
        if "sys.version_info" in joined:
            return SimpleNamespace(returncode=0, stdout=self._version_of(cmd[0]) + "\n", stderr="")
        if cmd[1:2] == ["venv"]:
            py = P.env_python(Path(cmd[-1]))
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text("")
            return ok
        if "deps_check.py" in joined:
            return SimpleNamespace(returncode=1 if self.missing else 0, stdout=self.missing, stderr="")
        if "pytest" in cmd:
            if self.suite_green:
                return SimpleNamespace(returncode=0, stdout="5561 passed, 23 skipped in 780s\n", stderr="")
            return SimpleNamespace(returncode=1, stdout="FAILED tests/test_x.py::test_y - boom\n1 failed, 9 passed\n", stderr="")
        return ok

    def ran(self, *words):
        return [c for c, _ in self.calls if all(w in c for w in words)]


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "find_uv", lambda r=None: "uv")
    r = tmp_path / ".openfist-python"
    assert P.build(r, Fake(r, listing=("3.13.15",)))["state"] == "built"
    assert P.activate(r)["env"] == "host-3.13.15"
    return r


def _red_at(root, version, at):
    rec = P.load(root)
    rec.setdefault("red", {})[version] = {"at": at, "why": "the suite was red", "failed": []}
    P.save(root, rec)


# --------------------------------------------------------------------------- pyruntime.update
def test_a_newer_patch_is_built_beside_proven_and_switched_to_and_the_one_before_is_kept(root):
    fake = Fake(root)
    out = P.update(root, fake)
    assert out["state"] == "switched" and out["env"] == "host-3.13.16" and out["previous"] == "host-3.13.15", out
    assert (root / "agent-python.txt").read_text().strip() == P.load(root)["envs"]["host-3.13.16"]["python"]
    assert P.env_python(root / "envs" / "host-3.13.15").is_file(), "the one before stays for rollback"
    installs = [(c, kw) for c, kw in fake.calls if c[1:3] == ["python", "install"]]
    assert [c[3] for c, _ in installs] == ["3.13.16"], "exactly the patch, never --upgrade on the running minor"
    assert installs[0][1]["env"]["UV_PYTHON_INSTALL_DIR"] == str(root / "python-3.13.16"), "its own folder, never python/"
    assert "pytest" in fake.ran("pytest")[0] and fake.ran("pytest")[0][0].replace("\\", "/").endswith(
        P.env_python(Path("envs/host-3.13.16")).as_posix()), "the suite ran on the candidate"
    assert "suite" in out and "release_sync" in out and "rollback" in out["summary"]
    assert P.rollback(root)["to"] == "host-3.13.15"


def test_installing_a_patch_never_touches_the_running_environments_folder(root):
    before = sorted(p.relative_to(root).as_posix() for p in (root / "python").rglob("*"))
    P.update(root, Fake(root))
    assert sorted(p.relative_to(root).as_posix() for p in (root / "python").rglob("*")) == before


def test_nothing_newer_is_current_and_builds_nothing(root):
    fake = Fake(root, listing=("3.13.15",))
    out = P.update(root, fake)
    assert out["state"] == "current" and not fake.ran("install", "3.13.15") and not fake.ran("pytest")


def test_the_newest_is_a_released_default_cpython_of_the_minor():
    items = [_item("3.13.9"), _item("3.13.16"), _item("3.13.17", variant="freethreaded"), _item("3.13.18rc1"),
             _item("3.13.19", impl="pypy"), _item("3.13.10")]
    run = lambda cmd, **kw: SimpleNamespace(returncode=0, stdout=json.dumps(items), stderr="")  # noqa: E731
    got = P.downloads(Path("."), run, "uv", "3.13")
    assert [i["version"] for i in got] == ["3.13.16", "3.13.10", "3.13.9"]
    assert P.download_host(got) == "releases.example.test" and P.download_host([]) == "github.com"


def test_a_red_suite_removes_the_candidate_and_its_folder_and_keeps_the_running_one(root):
    out = P.update(root, Fake(root, suite_green=False))
    assert out["state"] == "red" and out["failed"] == ["FAILED tests/test_x.py::test_y - boom"]
    assert not (root / "envs" / "host-3.13.16").exists() and not (root / "python-3.13.16").exists()
    rec = P.load(root)
    assert rec["active"] == "host-3.13.15" and "host-3.13.16" not in rec["envs"] and rec["red"]["3.13.16"]["at"]
    assert (root / "staging-python.txt").read_text() == (root / "agent-python.txt").read_text(), "staging back on the active"
    assert (root / "python").is_dir() and P.env_python(root / "envs" / "host-3.13.15").is_file()


def test_a_red_patch_waits_a_week_then_is_tried_again(root):
    P.update(root, Fake(root, suite_green=False))
    fake = Fake(root)
    assert P.update(root, fake)["state"] == "waiting" and not fake.ran("pytest")
    _red_at(root, "3.13.16", (datetime.now(timezone.utc) - timedelta(days=P.RED_WAIT_DAYS + 1)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert P.update(root, Fake(root))["state"] == "switched"


def test_packages_that_do_not_work_on_it_are_red_and_a_failed_download_is_tried_tomorrow(root):
    out = P.update(root, Fake(root, missing="pydantic-core\n"))
    assert out["state"] == "red" and "3.13.16" in P.load(root)["red"]
    root2 = root   # same running one; a fresh patch
    out = P.update(root2, Fake(root2, listing=("3.13.17",), fail="install 3.13.17"))
    assert out["state"] == "failed" and "3.13.17" not in P.load(root2)["red"], "the network's fault is not the patch's"
    assert not (root2 / "python-3.13.17").exists() and P.load(root2)["active"] == "host-3.13.15"


def test_an_environment_that_is_or_was_active_is_never_removed(root):
    P.update(root, Fake(root))                                  # 3.13.16 active, 3.13.15 previous
    P.update(root, Fake(root, listing=("3.13.17",), have="3.13.16"))   # 3.13.17 active, 3.13.16 previous
    assert P.discard(root, "host-3.13.15", "test")["removed"] is False, "was active once"
    assert P.discard(root, "host-3.13.16", "test")["removed"] is False
    assert P.discard(root, "host-3.13.17", "test")["removed"] is False
    assert all(P.env_python(root / "envs" / n).is_file() for n in ("host-3.13.15", "host-3.13.16", "host-3.13.17"))


def test_a_dry_run_downloads_and_changes_nothing(root):
    fake = Fake(root)
    before = (root / "runtime.json").read_text()
    out = P.update(root, fake, dry_run=True)
    assert out["state"] == "dry_run" and "3.13.16" in out["summary"]
    assert not fake.ran("install") and not fake.ran("pytest") and (root / "runtime.json").read_text() == before


def test_a_dry_run_without_a_uv_says_what_a_real_run_would_do_first(root, monkeypatch):
    monkeypatch.setattr(P, "find_uv", lambda r=None: None)
    fake = Fake(root)
    out = P.update(root, fake, dry_run=True)
    assert out["state"] == "dry_run" and "OpenFist's own" in out["summary"] and fake.calls == []


def test_nothing_active_is_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "find_uv", lambda r=None: "uv")
    r = tmp_path / ".openfist-python"
    fake = Fake(r)
    assert P.update(r, fake)["state"] == "skipped" and fake.calls == []


# --------------------------------------------------------------------------- OpenFist's own uv
def test_its_own_uv_is_brought_up_to_date_in_its_folder_after_egress_lines(root):
    fake = Fake(root)
    lines_before = (root / "egress.jsonl").read_text().count("\n")
    P.update(root, fake)
    pip = fake.calls[0]
    assert pip[0][:6] == [sys.executable, "-m", "pip", "install", "--quiet", "--upgrade"] and pip[0][-1] == "uv"
    assert pip[0][pip[0].index("--target") + 1] == str(root / "tools") and pip[1]["env"]["PIP_CACHE_DIR"].startswith(str(root))
    hosts = [json.loads(x)["host"] for x in (root / "egress.jsonl").read_text().splitlines()[lines_before:lines_before + 2]]
    assert hosts == list(P.PACKAGE_HOSTS), "written before pip asks the index"


def test_when_uv_cannot_be_updated_the_one_found_is_used_and_said(root):
    out = P.update(root, Fake(root, fail="--target"))
    assert out["state"] == "switched" and "could not bring uv up to date" in out["uv_note"]


def test_its_own_uv_comes_first(tmp_path, monkeypatch):
    own = tmp_path / "tools" / "bin" / ("uv.exe" if os.name == "nt" else "uv")
    own.parent.mkdir(parents=True)
    own.write_text("")
    monkeypatch.setattr(P.shutil, "which", lambda name: str(tmp_path / "elsewhere" / "uv"))
    assert P.find_uv(tmp_path) == str(own)


# --------------------------------------------------------------------------- nothing outside the folder; honest egress
def test_every_uv_call_keeps_its_installs_inside_the_folder(root):
    fake = Fake(root)
    P.update(root, fake)
    for cmd, kw in fake.calls:
        if cmd[0] == "uv":
            env = kw["env"]
            assert env["UV_PYTHON_INSTALL_BIN"] == "0" and env["UV_PYTHON_INSTALL_REGISTRY"] == "0"
            assert Path(env["UV_PYTHON_BIN_DIR"]) == root / "bin"


def test_no_uv_environment_in_the_repo_links_into_his_home_or_registers_a_python():
    """One rule for every place OpenFist hands uv an install folder: pyruntime's contained() and the trainer's own."""
    bad = []
    for top in ("scripts", "openfist-service", "host-control-agent"):
        for path in (REPO / top).rglob("*"):
            if path.suffix not in (".py", ".ps1", ".sh") or "__pycache__" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if "UV_PYTHON_INSTALL_DIR" in text and not ("UV_PYTHON_INSTALL_BIN" in text and "UV_PYTHON_INSTALL_REGISTRY" in text):
                bad.append(str(path.relative_to(REPO)))
    assert bad == [], f"a uv environment without the bin and registry settings: {bad}"


def test_the_egress_line_names_the_host_uvs_own_list_gives_before_the_download(root):
    seen = []
    fake = Fake(root)

    def run(cmd, **kw):
        if [str(c) for c in cmd][1:3] == ["python", "install"]:
            seen.append([json.loads(x)["host"] for x in (root / "egress.jsonl").read_text().splitlines()][-1])
        return fake(cmd, **kw)

    P.update(root, run)
    assert seen == ["releases.example.test"]


# --------------------------------------------------------------------------- the Release Sync task follows a switch
def test_the_release_sync_task_is_registered_again_only_where_it_exists(tmp_path):
    calls = []

    def run(cmd, **kw):
        calls.append([str(c) for c in cmd])
        return SimpleNamespace(returncode=0 if cmd[0] != "schtasks" or exists else 1, stdout="", stderr="")

    exists = True
    assert P.release_sync(run, "E:/env/python.exe", windows=True) == "registered again from the new environment"
    assert calls[-1][:2] == ["E:/env/python.exe", str(REPO / "scripts" / "release" / "sync.py")] and calls[-1][-1] == "--install"
    exists, calls[:] = False, []
    assert P.release_sync(run, "E:/env/python.exe", windows=True) == "no task here" and len(calls) == 1
    assert P.release_sync(run, "E:/env/python.exe", windows=False) == "no task on this system"


# --------------------------------------------------------------------------- loop.py python: the night's guards
@pytest.fixture
def night(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(L, "STATE_DIR", tmp_path / "evaluation" / "self-improve")
    seen = {"updates": [], "quiet": []}
    monkeypatch.setattr(L, "host_game_check", lambda *a, **k: "")
    monkeypatch.setattr(L, "wait_for_quiet", lambda log, give_up_s=None, **k: seen["quiet"].append(give_up_s))
    monkeypatch.setattr(L, "dirty_files", lambda: [])

    class FakeRuntime:
        @staticmethod
        def update(dry_run=False):
            seen["updates"].append(dry_run)
            return {"state": "switched", "summary": "Python 3.13.15 -> 3.13.16"}
    monkeypatch.setattr(L, "_pyruntime", lambda: FakeRuntime)

    def go(*argv):
        code = L.main(["python", *argv])
        line = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith(L.RESULT_MARK)][-1]
        return code, json.loads(line[len(L.RESULT_MARK):])
    seen["go"] = go
    return seen


def test_the_step_runs_update_after_the_guards_and_reports_one_line(night, tmp_path):
    code, out = night["go"]()
    assert code == 0 and out["state"] == "switched" and night["updates"] == [False] and night["quiet"] == [L.QUIET_GIVE_UP_S]
    assert json.loads((tmp_path / "evaluation" / "self-improve" / L.PY_STATE).read_text())["state"] == "switched"


def test_a_game_or_a_tree_mid_edit_yields_with_nothing_changed(night, monkeypatch):
    monkeypatch.setattr(L, "host_game_check", lambda *a, **k: "a game of yours is using the graphics card")
    assert night["go"]()[1]["state"] == "yielded" and night["updates"] == []
    monkeypatch.setattr(L, "host_game_check", lambda *a, **k: "")
    monkeypatch.setattr(L, "dirty_files", lambda: ["openfist-service/x.py"])
    _code, out = night["go"]()
    assert out["state"] == "yielded" and "uncommitted" in out["summary"] and night["updates"] == []


def test_other_work_that_does_not_end_yields(night, monkeypatch):
    def busy(log, give_up_s=None, **k):
        raise L.Yielded("a job of another session is running")
    monkeypatch.setattr(L, "wait_for_quiet", busy)
    assert night["go"]()[1]["state"] == "yielded" and night["updates"] == []


def test_the_dry_run_skips_the_waits(night, monkeypatch):
    monkeypatch.setattr(L, "wait_for_quiet", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no wait in a dry run")))
    assert night["go"]("--dry-run")[1]["state"] == "switched" and night["updates"] == [True]


def test_the_step_reaches_its_python_through_the_protected_door():
    src = (REPO / "scripts" / "selfimprove" / "loop.py").read_text(encoding="utf-8")
    assert "import pyruntime" in src and "def _pyruntime(" in src
    assert "scripts/pyruntime.py" in S.self_improve.PROTECTED_PATHS, \
        "pyruntime stays a protected path: nothing the night or SI4 builds can change it"


# --------------------------------------------------------------------------- the service arms it after the night
NIGHT = datetime(2026, 12, 9, 12, 30, tzinfo=timezone.utc)   # 04:30 in Los Angeles
DAY = datetime(2026, 12, 9, 20, 0, tzinfo=timezone.utc)      # 12:00 in Los Angeles


class Ports:
    def __init__(self, db, presence="away"):
        self.db_path, self.calls, self.presence, self.log_text = str(db), [], presence, ""

    async def execute_tool(self, tool, args, timeout_seconds=None):
        self.calls.append((tool, dict(args)))
        if tool == "job_list":
            return {"ok": True, "result": {"ok": True, "jobs": [], "queue": []}}
        if tool == "job_start":
            return {"ok": True, "result": {"ok": True, "detached": True, "pid": 7, "log": "L"}}
        if tool == "file_fetch":
            return {"ok": True, "result": {"ok": True, "content_base64": base64.b64encode(self.log_text.encode()).decode()}}
        if tool == "owner_presence":
            return {"ok": True, "result": {"ok": True, "level": self.presence}}
        if tool == "gpu_users":
            return {"ok": True, "result": {"ok": True, "quick": True, "gpu": {"util": 3.0}, "running": []}}
        raise AssertionError(f"unexpected host tool {tool}")


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENFIST_TIMEZONE", "America/Los_Angeles")
    for name in ("OPENFIST_SELF_IMPROVE", "OPENFIST_PYTHON_UPDATE", "OPENFIST_SELF_CHANGE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(S.self_change, "ship_target", lambda db, now=None: None)   # no green self change waiting
    return tmp_path / "of.db"


def night_done(db, at):
    row = S.arm(db, mode="night", now=at - timedelta(hours=1))
    S._set(db, row["id"], status="nothing_to_try", started_at=S._iso(at - timedelta(hours=1)), finished_at=S._iso(at))


def test_the_step_arms_once_a_night_after_the_cycle_and_never_in_the_day(db):
    assert not S.python_due(db, NIGHT), "tonight's cycle has not finished"
    night_done(db, NIGHT - timedelta(minutes=30))
    assert S.python_due(db, NIGHT) and not S.python_due(db, DAY)
    row = S.arm(db, mode="python", now=NIGHT)
    assert not S.python_due(db, NIGHT), "one is armed"
    S._set(db, row["id"], status="yielded", finished_at=S._iso(NIGHT))
    assert not S.python_due(db, NIGHT + timedelta(minutes=5)), "one a night: a yield waits for the next night"


@pytest.mark.parametrize("name", ["OPENFIST_PYTHON_UPDATE", "OPENFIST_SELF_IMPROVE"])
def test_off_means_off(db, monkeypatch, name):
    night_done(db, NIGHT - timedelta(minutes=30))
    monkeypatch.setenv(name, "false")
    assert not S.python_due(db, NIGHT)


def test_the_ship_gate_goes_first(db, monkeypatch):
    night_done(db, NIGHT - timedelta(minutes=30))
    monkeypatch.setattr(S, "ship_due", lambda db, now=None: True)
    monkeypatch.setattr(S, "launch", lambda db, ports, row, **k: asyncio.sleep(0, result={"state": "running"}))
    monkeypatch.setattr(S, "_not_ready", lambda db, ports, mode, now: asyncio.sleep(0, result=""))
    asyncio.run(S.tick(db, Ports(db), NIGHT))
    assert S.current(db)["mode"] == "ship"


def test_the_step_starts_detached_under_the_nights_hold_on_openfists_own_python(db):
    row = S.arm(db, mode="python", now=NIGHT)
    ports = Ports(db)
    assert asyncio.run(S.launch(db, ports, row, now=NIGHT))["state"] == "running"
    (_tool, args), = [c for c in ports.calls if c[0] == "job_start"]
    assert args["script"] == "python -B scripts/pyruntime.py run scripts/selfimprove/loop.py python"
    assert args["label"] == S.busy_guard.NIGHT_LABEL and args["holds"] == [S.busy_guard.NIGHT_HOLD]


def test_the_step_waits_while_he_is_at_the_pc(db, monkeypatch):
    monkeypatch.setattr(S.model_residency, "lent_to", lambda: "")
    monkeypatch.setattr(S.reliability, "running_run", lambda db: None)
    S._STATE["asked"] = 0.0
    assert "at the PC" in asyncio.run(S._not_ready(db, Ports(db, presence="present"), "python", NIGHT))


@pytest.mark.parametrize("state,note", [("switched", "newer Python"), ("red", "failed OpenFist's tests"),
                                        ("failed", "could not run"), ("current", None), ("waiting", None), ("yielded", None)])
def test_its_result_is_kept_and_only_news_reaches_the_tray(db, state, note):
    row = S.arm(db, mode="python", now=NIGHT)
    S._set(db, row["id"], status="running", started_at=S._iso(NIGHT), log="L")
    ports = Ports(db)
    ports.log_text = S.RESULT_MARK + json.dumps({"state": state, "summary": f"python step: {state}"}) + "\n"
    out = asyncio.run(S.collect(db, ports, S.current(db), now=NIGHT + timedelta(minutes=30)))
    assert out["state"] == state and S._rows(db, "WHERE id=?", (row["id"],), 1)[0]["status"] == state
    titles = [str(t.get("title") or "") for t in ledger.tray_items(db)]
    assert (any(note in t for t in titles) if note else titles == []), titles


def test_the_scheduler_ticks_when_the_step_is_due():
    src = (REPO / "openfist-service" / "scheduler.py").read_text(encoding="utf-8")
    assert "self_loop.ship_due(db_path) or self_loop.python_due(db_path)" in src


def test_the_setting_is_declared_for_a_fresh_install():
    assert "#OPENFIST_PYTHON_UPDATE=true" in (REPO / ".env.example").read_text(encoding="utf-8")
