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

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("scripts/*", "openfist-service/*", "host-control-agent/*")

EXE = "python.exe" if os.name == "nt" else "bin/python3"
URL = "https://releases.example.test/python-build-standalone/cpython-{v}-install_only.tar.gz"


RED_OUTPUT = ("=================================== FAILURES ===================================\n"
              "_________________________________ test_y _________________________________\n"
              "tests/test_x.py:3: in test_y\n    assert look_done\nE   assert False\n"
              "=========================== short test summary info ============================\n"
              "FAILED tests/test_x.py::test_y - boom\n1 failed, 9 passed\n")


def _item(version, variant="default", impl="cpython"):
    return {"key": f"{impl}-{version}-x-none", "version": version, "url": URL.format(v=version), "variant": variant,
            "implementation": impl}


class Fake:
    """uv, pip, the suite and schtasks as far as `update` can see them. Each interpreter says the version its folder names."""

    def __init__(self, root, listing=("3.13.16",), suite_green=True, fail=None, missing="", have="3.13.15"):
        # suite_green: True; False = red on the candidate only (the patch's fault); "flaky" = the first whole run red, every
        # run after green; "everywhere" = red on the running environment too (the code's tests, not the patch)
        self.root, self.suite_green, self.fail, self.missing, self.have = root, suite_green, fail, missing, have
        self.suite_runs = 0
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
            whole = "tests/" in cmd
            self.suite_runs += 1 if whole else 0
            on_active = ("host-" + self.have) in cmd[0].replace("\\", "/")
            red = ((self.suite_green is False and not on_active) or self.suite_green == "everywhere"
                   or (self.suite_green == "flaky" and whole and self.suite_runs == 1))
            if not red:
                return SimpleNamespace(returncode=0, stdout="5561 passed, 23 skipped in 780s\n", stderr="")
            return SimpleNamespace(returncode=1, stdout=RED_OUTPUT, stderr="")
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


# --------------------------------------------------------------------------- the proof: evidence kept, a red checked first
def test_a_red_proof_keeps_the_whole_output_and_the_first_failures_traceback(root):
    out = P.update(root, Fake(root, suite_green=False))
    assert out["state"] == "red" and out["log"].startswith("proofs/") and (root / out["log"]).is_file(), out
    assert "E   assert False" in out["tail"] and "short test summary" not in out["tail"], out["tail"]
    assert out["on_active"] == {"env": "host-3.13.15", "green": True}, "blamed only after it passed on the running one"


def test_a_test_that_passes_on_a_rerun_is_flaky_and_the_whole_suite_runs_again(root):
    fake = Fake(root, suite_green="flaky")
    out = P.update(root, fake)
    assert out["state"] == "switched" and out["flaky"] == ["tests/test_x.py::test_y"], out
    assert fake.suite_runs == 2 and "flaky test" in out["summary"] and "3.13.16" not in (P.load(root).get("red") or {})
    reruns = [c for c in fake.ran("pytest") if "tests/test_x.py::test_y" in c]
    assert len(reruns) == 1 and "host-3.13.16" in reruns[0][0].replace("\\", "/"), "the failed test again, on the candidate"
    suite = P.load(root)["envs"]["host-3.13.16"]["suite"]
    assert suite["first"]["failed"] == ["FAILED tests/test_x.py::test_y - boom"] and (root / suite["first"]["log"]).is_file()


def test_a_flaky_test_that_is_red_again_on_the_second_run_is_red():
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        whole = "tests/" in cmd
        return SimpleNamespace(returncode=1 if whole else 0, stdout=RED_OUTPUT if whole else "1 passed\n", stderr="")

    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        r = Path(tmp) / ".openfist-python"
        py = r / "envs" / "host-3.13.16" / "python.exe"
        py.parent.mkdir(parents=True)
        py.write_text("")
        P.save(r, {"envs": {"host-3.13.16": {"python": str(py), "version": "3.13.16"}}, "candidate": "host-3.13.16"})
        out = P.prove(r, run)
    assert out["state"] == "red" and out["flaky"] == ["tests/test_x.py::test_y"] and sum("tests/" in c for c in calls) == 2


def test_tests_red_on_the_running_python_too_are_the_codes_and_wait_for_the_code_to_change(root, monkeypatch):
    monkeypatch.setattr(P, "head", lambda run=None: "a" * 40)
    out = P.update(root, Fake(root, suite_green="everywhere"))
    assert out["state"] == "red_head" and out["on_active"] == {"env": "host-3.13.15", "green": False}, out
    rec = P.load(root)
    assert "3.13.16" not in (rec.get("red") or {}), "never blamed on the patch"
    assert rec["head_red"]["version"] == "3.13.16" and rec["head_red"]["head"] == "a" * 40
    assert "host-3.13.16" not in rec["envs"] and rec["active"] == "host-3.13.15"
    fake = Fake(root)
    out = P.update(root, fake)
    assert out["state"] == "waiting" and "code changes" in out["summary"] and not fake.ran("pytest")
    monkeypatch.setattr(P, "head", lambda run=None: "b" * 40)
    assert P.update(root, Fake(root))["state"] == "switched", "a new commit: tried again"


def test_the_proofs_kept_are_the_newest_few(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "PROOFS_KEEP", 3)
    names = [P.keep_proof(tmp_path, "host-3.13.16", f"suite{i}", SimpleNamespace(stdout=f"run {i}", stderr=""))
             for i in range(5)]
    assert sorted(p.name for p in (tmp_path / "proofs").iterdir()) == [Path(n).name for n in names[-3:]]


def test_the_first_failure_is_read_from_real_pytest_output():
    text = ("....F\n=================================== FAILURES ===================================\n"
            "_______________ test_a_look_whose_server_never_comes_up _______________\n"
            "tests/integration/test_host_agent_live.py:825: in test_a_look\n    assert d.get('ok') is False\n"
            "E   AssertionError: {'done': False}\n"
            "_______________ test_two _______________\nother\n"
            "=========================== short test summary info ============================\n"
            "FAILED tests/integration/test_host_agent_live.py::test_a_look - AssertionError\n")
    got = P.first_failure(text)
    assert got.startswith("____") and got.endswith("E   AssertionError: {'done': False}") and "other" not in got
    assert P.first_failure("5 passed\n") == "" and P.failed_tests(["FAILED a.py::t - x", "ERROR b.py::u", "x"]) == ["a.py::t", "b.py::u"]


def test_the_suite_on_a_candidate_is_run_in_one_place():
    """The proof's checks hold only if every suite run on a candidate goes through pyruntime._pytest."""
    hits = []
    for path in (REPO / "scripts").rglob("*.py"):
        src = path.read_text(encoding="utf-8", errors="replace")
        n = src.count('"pytest"')
        if n and not (path.name == "pyruntime.py" and n == 1 and '"-m", "pytest", *args' in src):
            hits.append(f"{path.relative_to(REPO).as_posix()} ({n})")
    assert not hits, "run the suite on a candidate through pyruntime.prove / _pytest: " + "; ".join(hits)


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

    class FakeLocks:   # PU3 part 2: the package step that follows an unmoved interpreter is the night's too, never the real one
        @staticmethod
        def night_step(dry_run=False):
            return {"command": "packages", "state": "current", "summary": "every pin is the newest", "egress": []}
    monkeypatch.setattr(L, "_pylocks", lambda: FakeLocks)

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
                                        ("red_head", "own tests failed on the Python it runs now"),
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


# --------------------------------------------------------------------------- PU2b: one egress view; old environments go
def _hosts(lines):
    return sorted({str(x.get("host")) for x in lines})


def test_the_step_reports_the_egress_lines_it_wrote_and_none_from_before(root):
    before = (root / "egress.jsonl").read_text(encoding="utf-8").count("\n")
    assert before, "the fixture's build wrote lines of its own"
    out = P.update(root, Fake(root))
    assert out["state"] == "switched"
    assert _hosts(out["egress"]) == ["files.pythonhosted.org", "pypi.org", "releases.example.test"], out["egress"]
    assert len(out["egress"]) == (root / "egress.jsonl").read_text(encoding="utf-8").count("\n") - before
    assert all(x["credentials"] is False and x["opt_in"] == P.OPT_IN for x in out["egress"])
    current = P.update(root, Fake(root, listing=("3.13.16",), have="3.13.16"))
    assert current["state"] == "current" and _hosts(current["egress"]) == ["files.pythonhosted.org", "pypi.org"], \
        "its own uv brought up to date is a download too"


def test_a_step_cut_short_still_reports_what_it_downloaded(root, monkeypatch):
    def broken(*a, **k):
        P.egress(root, "releases.example.test")
        raise OSError("disk full")
    monkeypatch.setattr(P, "_update", broken)
    out = P.update(root, Fake(root))
    assert out["state"] == "failed" and "disk full" in out["summary"]
    assert _hosts(out["egress"]) == ["releases.example.test"]


def test_the_night_step_puts_the_egress_lines_at_the_top_of_its_result(night, monkeypatch):
    class Runtime:
        @staticmethod
        def update(dry_run=False):
            return {"state": "current", "summary": "Python 3.13.16 is the newest", "egress": [{"host": "pypi.org"}]}
    monkeypatch.setattr(L, "_pyruntime", lambda: Runtime)
    _code, out = night["go"]()
    assert out["egress"] == [{"host": "pypi.org"}] and "egress" not in out["python"]


class EgressPorts(Ports):
    def __init__(self, db):
        super().__init__(db)
        self.egress = []

    def record_egress(self, **fields):
        self.egress.append(fields)


def test_the_service_puts_every_egress_line_a_step_reports_in_its_own_egress_log(db):
    row = S.arm(db, mode="python", now=NIGHT)
    S._set(db, row["id"], status="running", started_at=S._iso(NIGHT), log="L")
    ports = EgressPorts(db)
    lines = [{"at": "2026-12-09T12:40:00Z", "host": "releases.astral.sh", "tool": "pyruntime", "opt_in": "python:runtime",
              "reason": "the owner's words", "credentials": False}, {"host": ""}, "junk", {"host": "pypi.org"}]
    ports.log_text = S.RESULT_MARK + json.dumps({"state": "switched", "summary": "3.13.15 -> 3.13.16", "egress": lines}) + "\n"
    asyncio.run(S.collect(db, ports, S.current(db), now=NIGHT + timedelta(minutes=30)))
    assert [e["server"] for e in ports.egress] == ["releases.astral.sh", "pypi.org"]
    first = ports.egress[0]
    assert first["allowed"] is True and first["classification"] == "internet" and first["tool"] == "pyruntime"
    assert first["opt_in"] == "python:runtime" and first["at"] == datetime(2026, 12, 9, 12, 40, tzinfo=timezone.utc).timestamp()
    assert "at" not in ports.egress[1], "a line with no time is logged as now"
    assert S.host_egress(Ports(db), {"egress": lines}) == 0, "ports without an egress log: nothing, no error"
    assert S.host_egress(ports, {"egress": "not a list"}) == 0


def test_the_service_records_a_steps_egress_whatever_the_mode():
    src = (REPO / "openfist-service" / "self_loop.py").read_text(encoding="utf-8")
    body = src[src.index("async def collect("):src.index("def host_egress(")]
    call = body.index("host_egress(ports, result)")
    assert body[body.rindex("\n", 0, call) + 1:call] == "    ", "one door for every mode, not inside a mode's branch"


def _with_programs(fake, text, code=0):
    def run(cmd, **kw):
        if str(cmd[0]) in ("ps", "powershell"):
            return SimpleNamespace(returncode=code, stdout=text, stderr="")
        return fake(cmd, **kw)
    return run


@pytest.fixture
def aged(root, tmp_path):
    """host-3.13.15 (in python/), then 16, 17 and 18 switched to by the night: 18 active, 17 the one before, 15 and 16
    older; 18 has run eight days."""
    for v in ("3.13.16", "3.13.17", "3.13.18"):
        assert P.update(root, Fake(root, listing=(v,)))["state"] == "switched"
    rec = P.load(root)
    rec["activated"] = (datetime.now(timezone.utc) - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
    P.save(root, rec)
    kw = {"windows": False, "install_root": tmp_path / "install", "context_db": tmp_path / "no-repos.sqlite"}
    (tmp_path / "install").mkdir()
    return root, kw


def test_environments_older_than_the_one_before_go_after_a_green_week_with_their_patch_folders(aged):
    root, kw = aged
    out = P.prune(root, Fake(root), **kw)
    assert out["removed"] == ["host-3.13.15", "host-3.13.16"] and out["kept"] == {}, out
    rec = P.load(root)
    assert sorted(rec["envs"]) == ["host-3.13.17", "host-3.13.18"] and rec["active"] == "host-3.13.18"
    assert sorted(rec["removed"]) == ["host-3.13.15", "host-3.13.16"]
    assert not (root / "envs" / "host-3.13.15").exists() and not (root / "python-3.13.16").exists()
    assert (root / "python").is_dir(), "python/ (the first minor's link, the installer's venvs may name it) never goes"
    assert P.env_python(root / "envs" / "host-3.13.17").is_file() and (root / "python-3.13.17").is_dir()
    assert P.rollback(root)["to"] == "host-3.13.17", "the one before still rolls back"


def test_nothing_goes_before_the_active_one_has_run_a_green_week(aged):
    root, kw = aged
    rec = P.load(root)
    rec["activated"] = P._now()
    P.save(root, rec)
    out = P.prune(root, Fake(root), **kw)
    assert out["removed"] == [] and "green week" in out["kept"]["host-3.13.15"]
    rec = P.load(root)
    rec["activated"], rec["rolled_back"] = "2026-01-01T00:00:00Z", P._now()
    P.save(root, rec)
    assert P.prune(root, Fake(root), **kw)["removed"] == [], "a rollback inside the week starts it again"
    rec = P.load(root)
    rec["rolled_back"] = None
    rec["envs"]["host-3.13.18"]["suite"]["green"] = False
    P.save(root, rec)
    assert P.prune(root, Fake(root), **kw)["removed"] == [], "a red suite is no green week"


def test_an_environment_a_connected_repos_claude_code_hook_names_is_kept_and_said(aged, tmp_path):
    import contextlib
    import sqlite3
    root, kw = aged
    settings = tmp_path / "repo" / ".claude" / "settings.local.json"
    settings.parent.mkdir(parents=True)
    exe = str(P.env_python(root / "envs" / "host-3.13.16")).replace("/", "\\")
    settings.write_text(json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": f'"{exe}" client.py'}]}]}}),
                        encoding="utf-8")
    with contextlib.closing(sqlite3.connect(str(kw["context_db"]))) as conn:
        conn.execute("CREATE TABLE repos (root TEXT, settings TEXT, mcp TEXT)")
        conn.execute("INSERT INTO repos VALUES (?,?,?)", ("D:/repo", str(settings), str(tmp_path / "missing.json") + " (local scope for D:/repo)"))
        conn.commit()
    out = P.prune(root, Fake(root), **kw)
    assert out["removed"] == ["host-3.13.15"] and "D:/repo's Claude Code settings" in out["kept"]["host-3.13.16"], out
    assert (root / "envs" / "host-3.13.16").is_dir() and (root / "python-3.13.16").is_dir()


def test_one_the_installers_venv_or_a_running_program_names_is_kept(aged, tmp_path):
    root, kw = aged
    cfg = kw["install_root"] / ".venv-service" / "pyvenv.cfg"
    cfg.parent.mkdir()
    cfg.write_text("home = " + str(root / "python-3.13.16" / "cpython-3.13-x") + "\n", encoding="utf-8")
    running = str(P.env_python(root / "envs" / "host-3.13.15")) + " host_control_main.py\n"
    out = P.prune(root, _with_programs(Fake(root), running), **kw)
    assert out["removed"] == [], out
    assert "running program" in out["kept"]["host-3.13.15"] and ".venv-service" in out["kept"]["host-3.13.16"]


def test_when_who_names_them_cannot_be_read_nothing_goes(aged, tmp_path):
    root, kw = aged
    out = P.prune(root, _with_programs(Fake(root), "", code=1), **kw)
    assert out["removed"] == [] and "running programs" in out["kept"]["host-3.13.15"]
    kw["context_db"].write_text("not a database", encoding="utf-8")
    out = P.prune(root, Fake(root), **kw)
    assert out["removed"] == [] and "connected" in out["kept"]["host-3.13.15"]


def test_on_windows_a_folder_windows_will_not_move_is_in_use_and_kept(aged, monkeypatch):
    root, kw = aged
    kw["windows"] = True
    def refuse(src, dst):
        raise PermissionError("in use")
    monkeypatch.setattr(P.os, "replace", refuse)
    out = P.prune(root, Fake(root), **kw)
    assert out["removed"] == [] and out["kept"]["host-3.13.15"].startswith("in use"), out
    assert (root / "envs" / "host-3.13.15").is_dir()


def test_a_dry_run_says_what_would_go_and_removes_nothing(aged):
    root, kw = aged
    out = P.prune(root, Fake(root), dry_run=True, **kw)
    assert out["would_remove"] == ["host-3.13.15", "host-3.13.16"] and out["removed"] == []
    assert sorted(P.load(root)["envs"]) == ["host-3.13.15", "host-3.13.16", "host-3.13.17", "host-3.13.18"]


def test_the_night_step_prunes_after_its_update_and_says_so(aged, monkeypatch):
    root, kw = aged
    real = P.prune
    monkeypatch.setattr(P, "prune", lambda r, run, dry_run=False, windows=False: real(r, run, dry_run=dry_run, **kw))
    out = P.update(root, Fake(root, listing=("3.13.18",)))
    assert out["state"] == "current" and out["pruned"]["removed"] == ["host-3.13.15", "host-3.13.16"], out
    assert "removed host-3.13.15, host-3.13.16 (older than the one before)" in out["summary"]
