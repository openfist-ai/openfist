"""Wishlist W1 (OPENFIST_WISHLIST_DEEP_PLAN.md, REQUIREMENTS 11ed): stop losing information, lock the door.

Each item's "done means", as a test that shows the old failure failing:
  F1  a job's exit code survives the agent that started it; a reused pid is not the job
  F2  the host log is rotated, not deleted; every line has a time; one CALL line per request, never the arguments
  F5  "what is running" is an index query; the jobs folder stays bounded without deleting anything
  F6  a sync reply keeps the END of the output (head + tail), and says where the rest is
  F7  sync and detached scripts are the same thing: a file
  F8  a timeout ends the whole tree and still returns what was printed
  F13 no deprecated on_event hooks; stderr is not wrapped as errors
  F15 every reply carries the agent's boot; a job running across a restart says so
  S2  no key = this machine only
  S3  constant-time key compare; backoff then a temporary ban; this machine never banned
  S4  /health without the key says alive/version/boot and nothing else
  S5  Host allowlist (names; a literal IP is never a rebinding), browser Origin, JSON bodies; the second door works
"""
from __future__ import annotations

import ast
import gzip
import io
import json
import os
import subprocess
import sys
import textwrap
import time
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
AGENT_DIR = REPO / "host-control-agent"
sys.path.insert(0, str(AGENT_DIR))
import agent_log as AL  # noqa: E402
import front_door as FD  # noqa: E402
import host_jobs as J  # noqa: E402
import proc_tree as PT  # noqa: E402
import script_exec as SE  # noqa: E402

HOST = io.open(AGENT_DIR / "host_control_main.py", encoding="utf-8").read()
START_PS1 = io.open(REPO / "scripts" / "start-host-control.ps1", encoding="utf-8").read()
IS_WINDOWS = os.name == "nt"


def _fn(src: str, name: str) -> str:
    i = src.index(f"def {name}(")
    j = src.find("\ndef ", i + 10)
    k = src.find("\n@app.", i + 10)
    ends = [x for x in (j, k) if x != -1]
    return src[i:min(ends) if ends else len(src)]


def _alive(pid: int) -> bool:
    running, _ = J.pid_state(pid)
    return running


def _wait_gone(pid: int, seconds: float = 5.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.1)
    return not _alive(pid)


# =========================================================================== F1: exit codes that survive
def test_f1_the_exit_file_is_believed_after_the_agent_that_started_the_job_is_gone(tmp_path):
    # the agent restarted: no Popen for this job any more, and the pid is long gone
    J.record_start(tmp_path, "20261128-010101-001", pid=999999, label="build", holds=[], cwd="", language="powershell",
                   created=1.0, wrapped=True)
    (tmp_path / "job-20261128-010101-001.log").write_text("BUILD EXIT 0\nALL DONE\n")
    (tmp_path / "job-20261128-010101-001.exit").write_text(json.dumps({"exit_code": 0, "ended": time.time(), "cpu_s": 4.2, "peak_mb": 310.5}))
    rec = J.jobs(tmp_path)[0]
    assert rec["running"] is False and rec["exit_code"] == 0 and rec["exit_source"] == "exit_file"
    assert rec["cpu_s"] == 4.2 and rec["peak_mb"] == 310.5


def test_f1_a_nonzero_exit_is_kept_too_and_written_back(tmp_path):
    J.record_start(tmp_path, "20261128-010101-002", pid=999998, label="tests", holds=[], cwd="", language="powershell", wrapped=True)
    (tmp_path / "job-20261128-010101-002.exit").write_text(json.dumps({"exit_code": 3, "ended": time.time()}))
    assert J.jobs(tmp_path)[0]["exit_code"] == 3
    assert json.loads((tmp_path / "job-20261128-010101-002.json").read_text())["exit_code"] == 3


def test_f1_the_log_line_is_the_fallback_when_the_exit_file_could_not_be_written(tmp_path):
    J.record_start(tmp_path, "20261128-010101-003", pid=999997, label="x", holds=[], cwd="", language="powershell", wrapped=True)
    (tmp_path / "job-20261128-010101-003.log").write_text("work\n" + J.EXIT_MARK + ' {"exit_code": 7, "ended": 1.0}\n')
    rec = J.jobs(tmp_path)[0]
    assert rec["exit_code"] == 7 and rec["exit_source"] == "log"


def test_f1_a_reused_pid_is_never_the_job(tmp_path, monkeypatch):
    J.record_start(tmp_path, "20261128-010101-004", pid=4242, label="look", holds=[], cwd="", language="powershell", created=1000.0)
    monkeypatch.setattr(J, "pid_state", lambda pid: (True, None))                  # "alive"...
    monkeypatch.setattr(J.proc_tree, "creation_time", lambda pid: 2000.0)          # ...but a different process
    rec = J.jobs(tmp_path)[0]
    assert rec["running"] is False and rec["exit_code"] is None and "another program" in rec["exit_note"]
    assert J.running_summary(tmp_path) == []


def test_f1_the_same_process_is_still_the_job_however_long_it_runs(tmp_path, monkeypatch):
    J.record_start(tmp_path, "20261128-010101-005", pid=4243, label="capture", holds=["gpu"], cwd="", language="powershell", created=1000.0)
    rec = json.loads((tmp_path / "job-20261128-010101-005.json").read_text())
    rec["started"] = time.time() - 3 * 86400                                        # past the old 48 h guess
    (tmp_path / "job-20261128-010101-005.json").write_text(json.dumps(rec))
    monkeypatch.setattr(J, "pid_state", lambda pid: (True, None))
    monkeypatch.setattr(J.proc_tree, "creation_time", lambda pid: 1000.2)
    assert J.running_summary(tmp_path)[0]["id"] == "20261128-010101-005"


def test_f1_the_real_wrapper_writes_the_real_exit_code(tmp_path):
    """job_wrapper.py end to end on this OS: the script's own code lands in the exit file, the log is its output alone."""
    script = tmp_path / "s.py"
    script.write_text("print('hello from the job')\nraise SystemExit(5)\n")
    exit_file, log = tmp_path / "job.exit", tmp_path / "job.log"
    with open(log, "wb") as fh:
        code = subprocess.call([sys.executable, str(AGENT_DIR / "job_wrapper.py"), "--exit", str(exit_file),
                                "--name", PT.job_name(f"test-{os.getpid()}-{int(time.time())}"), "--", sys.executable, str(script)],
                               stdout=fh, stderr=subprocess.STDOUT, timeout=60)
    data = json.loads(exit_file.read_text())
    assert code == 5 and data["exit_code"] == 5 and data["ended"] >= data["started"]
    assert log.read_text().strip() == "hello from the job"                         # nothing of the wrapper's own


def test_f1_the_agent_starts_detached_jobs_through_the_wrapper_and_records_the_creation_time():
    body = _fn(HOST, "_start_detached_job") + _fn(HOST, "_start_detached_spawn")   # 11fj.6: secrets resolved, then the spawn
    assert "JOB_WRAPPER" in body and '"--exit", str(host_jobs.exit_path(base, stamp))' in body
    assert body.count("created=proc_tree.creation_time(") == 2 and body.count("boot=agent_log.BOOT_ID") >= 2


# =========================================================================== F2: the agent's own log
def test_f2_the_start_script_rotates_the_log_and_never_deletes_it():
    assert "Remove-Item $logFile" not in START_PS1
    assert 'Move-Item -Force -LiteralPath $logFile -Destination "$logFile.1"' in START_PS1
    assert "for ($i = 8; $i -ge 1; $i--)" in START_PS1


def test_f2_every_line_gets_a_utc_time_tracebacks_included():
    buf = io.StringIO()
    w = AL.StampedLines(buf)
    w.write("Traceback (most recent call last):\n  File \"x\", line 1\nValueError: boom\n")
    w.write("half a line ")
    w.write("and the rest\n")
    lines = buf.getvalue().splitlines()
    assert len(lines) == 4
    for line in lines:
        assert line[:4].isdigit() and line[10] == "T" and line[23] == "Z", line
    assert lines[3].endswith("half a line and the rest")


def test_f2_one_call_line_names_the_call_and_never_its_arguments():
    line = AL.call_line(req="ab12cd34", key=AL.key_id("secret-key"), src="192.168.1.20", method="POST", path="/control",
                        status=200, ms=1234.4, tool="run_script", job="20261128-010101-001")
    assert line == ("CALL req=ab12cd34 key=" + AL.key_id("secret-key") + " src=192.168.1.20 POST /control tool=run_script "
                    "status=200 ms=1234 job=20261128-010101-001")
    assert "secret-key" not in line and AL.key_id("") == "none"
    assert " " not in AL.call_line(req="x", key="k", src="s", method="GET", path="/a b\nc", status=1, ms=0).split("GET ")[1].split(" status")[0]


def test_f2_the_agent_logs_every_request_and_prints_a_boot_line():
    mw = _fn(HOST, "front_door_middleware")
    assert "agent_log.call_line(" in mw and "agent_log.should_log_call(" in mw   # every request but the stack's /health polls
    assert not AL.should_log_call("GET", "/health", "", 200) and AL.should_log_call("POST", "/control", "run_script", 200)   # 11fm.2: and a healthy bot poll
    assert "payload" not in mw and "args" not in mw.split("agent_log.call_line(")[1]   # never the arguments
    main = HOST[HOST.index('if __name__ == "__main__":\n    args = parse_args()'):]
    assert "agent_log.boot_line(" in main and "access_log=False" in main and "log_config=agent_log.uvicorn_log_config()" in main
    assert HOST.index("agent_log.install_line_stamps()") < HOST.index("import httpx")   # before anything heavy can print


# =========================================================================== F5: an index, and a folder that stays bounded
def test_f5_running_jobs_come_from_the_index_not_a_folder_scan(tmp_path, monkeypatch):
    J.record_start(tmp_path, "20261128-020202-001", pid=0, label="a", holds=[], cwd="", language="powershell", proc=_Proc(None))
    assert J.has_index(tmp_path)

    def no_glob(self, pattern):  # noqa: ARG001
        raise AssertionError("running_summary scanned the folder")
    monkeypatch.setattr(Path, "glob", no_glob)
    assert [j["id"] for j in J.running_summary(tmp_path)] == ["20261128-020202-001"]


def test_f5_records_from_before_the_index_are_indexed_once(tmp_path):
    (tmp_path / "job-20261101-010101-1.json").write_text(json.dumps({"id": "20261101-010101-1", "started": 1.0, "ended": 2.0, "exit_code": 0}))
    assert J.ensure_index(tmp_path) == 1 and J.ensure_index(tmp_path) == 0
    assert J.jobs(tmp_path)[0]["id"] == "20261101-010101-1"


class _Proc:
    def __init__(self, code):
        self.code = code

    def poll(self):
        return self.code


def _old_job(base: Path, stamp: str, days: float, now: float, running: bool = False, pinned: bool = False):
    files = []
    for ext, text in (("ps1", "Write-Output hi"), ("log", "hi\n" * 50), ("json", json.dumps(
            {"id": stamp, "started": now - days * 86400, "ended": None if running else now - days * 86400 + 5,
             "exit_code": None if running else 0, "pinned": pinned, "pid": 0}))):
        p = base / f"job-{stamp}.{ext}"
        p.write_bytes(text.encode("utf-8"))           # bytes: Windows text mode would turn \n into \r\n
        os.utime(p, (now - days * 86400, now - days * 86400))
        files.append(p)
    return files


def test_f5_the_sweep_gzips_old_logs_and_archives_old_jobs_without_deleting_anything(tmp_path):
    now = time.time()
    _old_job(tmp_path, "20261001-010101-001", 40, now)                       # archive
    _old_job(tmp_path, "20261120-010101-001", 5, now)                        # keep, log gzipped
    _old_job(tmp_path, "20261128-010101-001", 0.1, now)                      # keep as is
    _old_job(tmp_path, "20260901-010101-001", 80, now, pinned=True)          # pinned: untouched
    (tmp_path / "job-20260901-020202-9.ps1").write_text("from before job records existed")
    os.utime(tmp_path / "job-20260901-020202-9.ps1", (now - 90 * 86400,) * 2)
    stats = J.sweep(tmp_path, now=now, keep_newest=2)
    assert stats["archived_jobs"] == 2 and stats["gzipped"] == 1 and stats["archives_deleted"] == 0
    assert not (tmp_path / "job-20261001-010101-001.log").exists()
    with zipfile.ZipFile(tmp_path / "archive" / "jobs-2026-10.zip") as z:
        assert sorted(z.namelist()) == ["job-20261001-010101-001.json", "job-20261001-010101-001.log", "job-20261001-010101-001.ps1"]
        assert z.read("job-20261001-010101-001.log") == ("hi\n" * 50).encode()       # moved, byte for byte
    assert (tmp_path / "job-20261120-010101-001.log.gz").exists() and not (tmp_path / "job-20261120-010101-001.log").exists()
    assert gzip.open(tmp_path / "job-20261120-010101-001.log.gz").read() == ("hi\n" * 50).encode()
    assert (tmp_path / "job-20261128-010101-001.log").exists()
    assert (tmp_path / "job-20260901-010101-001.log").exists()                     # pinned
    assert J._tail(tmp_path / "job-20261120-010101-001.log")[-1] == "hi"            # a gzipped log still has a tail


def test_f5_an_interrupted_archive_never_damages_what_was_already_archived(tmp_path, monkeypatch):
    """2026-11-28: the first live sweep was cut off by an agent restart. Appending to a zip in place can leave it
    unreadable -- and with it every job archived before. The month's zip is rebuilt beside the old one and swapped in."""
    now = time.time()
    _old_job(tmp_path, "20261001-010101-001", 40, now)
    J.sweep(tmp_path, now=now, keep_newest=0)
    z = tmp_path / "archive" / "jobs-2026-10.zip"
    before = zipfile.ZipFile(z).namelist()
    _old_job(tmp_path, "20261002-010101-001", 39, now)
    real_write = zipfile.ZipFile.write

    def dies_halfway(self, filename, arcname=None, *a, **kw):
        real_write(self, filename, arcname, *a, **kw)
        raise OSError("the agent restarted mid-sweep")
    monkeypatch.setattr(zipfile.ZipFile, "write", dies_halfway)
    stats = J.sweep(tmp_path, now=now, keep_newest=0)
    monkeypatch.setattr(zipfile.ZipFile, "write", real_write)
    assert stats["archive_errors"] == 1 and stats["archived_jobs"] == 0
    with zipfile.ZipFile(z) as still:
        assert still.testzip() is None and still.namelist() == before          # the old archive is untouched
    assert (tmp_path / "job-20261002-010101-001.log").exists()                # nothing moved, nothing lost
    assert not list((tmp_path / "archive").glob("*.partial"))
    assert J.sweep(tmp_path, now=now, keep_newest=0)["archived_jobs"] == 1      # the next sweep finishes the job
    assert len(zipfile.ZipFile(z).namelist()) == len(before) + 3


def test_f5_a_running_job_is_never_swept_however_old(tmp_path):
    now = time.time()
    _old_job(tmp_path, "20261001-030303-001", 40, now, running=True)
    rec = json.loads((tmp_path / "job-20261001-030303-001.json").read_text())
    J.record_start(tmp_path, "20261001-030303-001", pid=0, label="", holds=[], cwd="", language="", proc=_Proc(None))
    rec_now = json.loads((tmp_path / "job-20261001-030303-001.json").read_text())
    assert rec_now["ended"] is None and rec
    J.sweep(tmp_path, now=now + 60 * 86400, keep_newest=0)
    assert (tmp_path / "job-20261001-030303-001.json").exists()


def test_f5_archives_are_only_deleted_when_the_owner_sets_an_age(tmp_path):
    now = time.time()
    _old_job(tmp_path, "20260801-010101-001", 120, now)
    J.sweep(tmp_path, now=now, keep_newest=0)
    z = tmp_path / "archive" / "jobs-2026-08.zip"
    os.utime(z, (now - 100 * 86400,) * 2)
    assert J.sweep(tmp_path, now=now, keep_newest=0)["archives_deleted"] == 0 and z.exists()
    assert J.sweep(tmp_path, now=now, keep_newest=0, archive_delete_days=90)["archives_deleted"] == 1


def test_f5_the_agent_runs_the_upkeep_in_the_background_with_deletion_off_by_default():
    up = _fn(HOST, "_job_upkeep_once")
    assert "host_jobs.ensure_index(JOBS_DIR)" in up and "host_jobs.sweep(JOBS_DIR, archive_delete_days=delete_days)" in up
    assert 'os.getenv("OPENFIST_JOB_ARCHIVE_DAYS", "0")' in up
    assert 'threading.Thread(target=_job_upkeep_loop' in _fn(HOST, "on_startup")


# =========================================================================== F6: head and tail
def test_f6_the_end_of_a_build_survives_the_cut():
    text = "".join(f"line {i}\n" for i in range(5000)) + "Build FAILED: 3 errors\n"
    clipped, elided = SE.clip(text)
    assert elided > 0 and clipped.startswith("line 0\n") and clipped.endswith("Build FAILED: 3 errors\n")
    assert f"… {elided} characters elided …" in clipped
    assert SE.clip("short") == ("short", 0)


def test_f6_the_reply_names_the_full_output_when_it_was_cut(tmp_path):
    res = SE.Outcome()
    res.stdout, res.stderr = "x" * 20000, "e"
    res.out_path, res.err_path = tmp_path / "run.out", tmp_path / "run.err"
    for p, t in ((res.out_path, res.stdout), (res.err_path, res.stderr)):
        p.write_text(t)
    shaped = SE.shape(res)
    assert shaped["stdout_elided"] == 20000 - SE.HEAD - SE.TAIL and shaped["stdout_path"] == str(res.out_path)
    assert "stderr_path" not in shaped
    SE.discard(res)
    assert res.out_path.exists() and not res.err_path.exists()        # the file the reply points at is kept


# =========================================================================== F7: one execution path
def test_f7_powershell_keeps_the_command_exit_rule_under_file():
    text, enc = SE.script_text("powershell", "git push")
    assert enc == "utf-8-sig" and text.startswith("git push") and text.rstrip().endswith("if (-not $?) { exit 1 }")
    assert SE.command_for("powershell", Path("C:/t/run.ps1"))[-2:] == ["-File", str(Path("C:/t/run.ps1"))]


def test_f7_cmd_runs_with_echo_off_and_python_keeps_the_working_directory_first():
    text, _ = SE.script_text("cmd", "echo a\necho b")
    assert text == "@echo off\r\necho a\r\necho b\r\n"
    argv = SE.command_for("python", Path("/t/run.py"))
    assert SE.os.environ["OPENFIST_PYTHON"] == sys.executable            # CAP4 N4: a script finds the Python that has the packages
    assert argv[1] == "-c" and "runpy.run_path" in argv[2] and argv[3] == str(Path("/t/run.py"))


def test_f7_a_multiline_python_script_with_quotes_runs_from_its_file_in_the_callers_folder(tmp_path):
    (tmp_path / "helper_mod_w1.py").write_text("VALUE = 'from cwd'\n")
    script = 'import helper_mod_w1\nprint("quotes \\"and\\" \'more\'")\nprint(helper_mod_w1.VALUE)\n'
    path = SE.write_script("python", script, tmp_path / "sync", "run-test")
    argv = SE.command_for("python", path)
    argv[0] = sys.executable
    res = SE.run(argv, cwd=str(tmp_path), timeout_seconds=30, out_path=tmp_path / "o", err_path=tmp_path / "e")
    assert res.returncode == 0, res.stderr
    assert res.stdout.splitlines() == ['quotes "and" \'more\'', "from cwd"]


def test_f7_the_agent_runs_every_sync_script_from_a_file():
    body = _fn(HOST, "handle_run_script")
    assert "script_exec.write_script(lang, script, SYNC_DIR, stamp)" in body and "script_exec.command_for(lang, script_path)" in body
    assert "PLATFORM_BACKEND.run_script(" not in body and "[:8000]" not in body


# =========================================================================== F8: the whole tree, and what it printed
GRANDCHILD = textwrap.dedent("""
    import subprocess, sys, time
    kid = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    open(sys.argv[1], "w").write(str(kid.pid))
    print("before the hang", flush=True)
    time.sleep(120)
""")


def test_f8_a_timeout_ends_the_grandchild_too_and_returns_the_partial_output(tmp_path):
    script, pidfile = tmp_path / "hang.py", tmp_path / "kid.pid"
    script.write_text(GRANDCHILD)
    t0 = time.time()
    res = SE.run([sys.executable, str(script), str(pidfile)], cwd=str(tmp_path), timeout_seconds=4,
                 out_path=tmp_path / "o", err_path=tmp_path / "e")
    assert res.timed_out and time.time() - t0 < 30
    assert "before the hang" in res.stdout                                   # what it printed before the timeout
    kid = int(pidfile.read_text())
    assert _wait_gone(kid), f"grandchild {kid} outlived the timeout"
    assert res.killed >= 1 and res.tree
    detail = SE.timeout_detail(res, 4)
    assert "timed out after 4s" in detail and "before the hang" in detail and str(res.out_path) in detail


def test_f8_a_script_that_ends_normally_leaves_what_it_meant_to_leave_running(tmp_path):
    """Kill-on-close is disarmed when the script ends: a server or an app it started on purpose survives."""
    pidfile = tmp_path / "kid.pid"
    code = ("import subprocess, sys\n"
            "kid = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])\n"
            "open(sys.argv[1], 'w').write(str(kid.pid))\n")
    (tmp_path / "leave.py").write_text(code)
    res = SE.run([sys.executable, str(tmp_path / "leave.py"), str(pidfile)], cwd=str(tmp_path), timeout_seconds=30,
                 out_path=tmp_path / "o", err_path=tmp_path / "e")
    assert res.returncode == 0 and not res.timed_out
    kid = int(pidfile.read_text())
    try:
        time.sleep(0.5)
        assert _alive(kid), "a process the script left running on purpose was killed when the script ended"
    finally:
        PT.kill_by_walk(kid)


def test_f8_the_agent_answers_a_timeout_with_its_partial_output():
    body = _fn(HOST, "handle_run_script")
    assert "script_exec.timeout_detail(res, timeout)" in body and "status_code=504" in body


# =========================================================================== F13 / F15
def test_f13_no_deprecated_startup_hooks():
    assert "@app.on_event(" not in HOST and "lifespan=_lifespan" in HOST


def test_f15_every_reply_carries_the_boot_and_jobs_say_when_they_crossed_a_restart(tmp_path):
    ctl = _fn(HOST, "control")
    assert '"agent_boot": agent_log.boot_info()' in ctl
    assert 'response.headers["X-Openfist-Agent-Boot"] = agent_log.BOOT_ID' in _fn(HOST, "front_door_middleware")
    J.record_start(tmp_path, "20261128-030303-001", pid=0, label="look", holds=[], cwd="", language="powershell",
                   proc=_Proc(None), boot="oldboot")
    assert J.running_summary(tmp_path, boot="newboot")[0]["across_restart"] is True
    assert "across_restart" not in J.running_summary(tmp_path, boot="oldboot")[0]


# =========================================================================== S2-S5: the front door
NAMES = FD.known_names(["desk-pc-test"])


def _decide(**kw):
    base = dict(src="192.168.1.20", path="/control", method="POST", host="192.168.1.10:8091", origin=None,
                content_type="application/json", key="right", api_key="right", names=NAMES, gate=FD.Gate())
    base.update(kw)
    return FD.decide(**base)


def test_s2_no_key_means_this_machine_only():
    assert _decide(api_key="", key=None)[0] == 403
    assert _decide(api_key="", key=None, src="127.0.0.1", host="127.0.0.1:8091") is None
    assert FD.bind_host("0.0.0.0", has_key=False)[0] == "127.0.0.1"
    assert FD.bind_host("0.0.0.0", has_key=True) == ("0.0.0.0", "")
    assert "front_door.bind_host(args.host, bool(API_KEY))" in HOST


def test_s3_keys_compare_in_constant_time_and_failures_back_off_then_ban():
    assert FD.keys_match("abc", "abc") and not FD.keys_match("abd", "abc") and not FD.keys_match(None, "abc")
    assert not FD.keys_match("", "")                                       # no key set is never a match
    assert "header_value != API_KEY" not in HOST and "!= API_KEY" not in HOST
    g, t = FD.Gate(backoff_after=3, ban_after=5), 1000.0
    for _ in range(2):
        assert g.failed("10.0.0.9", t) == "fail"
    assert g.failed("10.0.0.9", t) == "backoff" and g.check("10.0.0.9", t)[0] == 429
    assert g.check("10.0.0.9", t + 2) is None                              # the wait passes
    g.failed("10.0.0.9", t + 2)
    assert g.failed("10.0.0.9", t + 3) == "banned" and g.check("10.0.0.9", t + 100)[0] == 403
    assert g.check("10.0.0.9", t + 3 + FD.BAN_SECONDS + 1) is None          # temporary
    for _ in range(50):
        g.failed("127.0.0.1", t)
    assert g.check("127.0.0.1", t) is None                                 # this machine is never shut out
    g2 = FD.Gate(backoff_after=2)
    g2.failed("10.0.0.8", t)
    g2.succeeded("10.0.0.8")
    assert g2.failed("10.0.0.8", t) == "fail"                              # a right key forgives


def test_s3_a_wrong_key_is_a_logged_401_and_counts_against_its_source():
    gate = FD.Gate(backoff_after=2)
    first = _decide(key="wrong", gate=gate)
    assert first[0] == 401 and first[3] == "fail"
    assert _decide(key="wrong", gate=gate)[3] == "backoff"
    assert _decide(key="right", gate=gate)[0] == 429                       # even the right key waits out the backoff
    assert 'print(f"AUTH {verdict[0]} src={src}' in _fn(HOST, "front_door_middleware")


def test_s4_health_without_the_key_tells_nothing_to_plan_with():
    pub = _fn(HOST, "public_health")
    for leak in ("allowed_tools", "repo_root", "host_allowed", "profile_dir", "cdp", "screenshot_dir", "host_file_root", "trust_profile"):
        assert leak not in pub, leak
    h = _fn(HOST, "health")
    assert "if API_KEY and not front_door.keys_match(x_openfist_api_key, API_KEY):\n        return public_health()" in h
    assert "require_master(request, x_openfist_api_key)" in _fn(HOST, "health_detail_endpoint")   # W2.6: the master key, plain or signed
    runner = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()
    assert 'client.get(f"{url}/health", headers=health_headers)' in runner      # the stack still reads the full report


def test_s5_rebinding_csrf_and_the_second_door():
    # a DNS-rebinding page arrives with the attacker's name in Host
    assert _decide(host="evil.example:8091")[0] == 403
    # any literal IP is fine (a browser sends the name it resolved), so are this machine's names and a container's
    for host in ("192.168.1.10:8091", "[::1]:8091", "127.0.0.1:8091", "localhost:8091", "host.docker.internal:8091", "desk-pc-test:8091"):
        assert _decide(host=host) is None, host
    # CSRF: another site's page, a sandboxed page, a text/plain or form body
    assert _decide(origin="https://evil.example")[0] == 403
    assert _decide(origin="null")[0] == 403
    assert _decide(content_type="text/plain;charset=UTF-8")[0] == 415
    assert _decide(content_type="application/x-www-form-urlencoded")[0] == 415
    assert _decide(content_type=None) is None                               # curl -d with no header still works
    # F16, the second door: a browser on this machine, same-origin from http://127.0.0.1:8091/health
    assert _decide(src="127.0.0.1", host="127.0.0.1:8091", origin="http://127.0.0.1:8091") is None
    # /health stays public (S4 decides how much it says)
    assert _decide(path="/health", method="GET", key=None, content_type=None) is None
    assert _decide(path="/frame", method="GET", key=None, content_type=None)[0] == 401


def test_s5_host_parsing():
    assert FD.host_of("Desk-pc:8091") == "desk-pc" and FD.host_of("[::1]:8091") == "::1" and FD.host_of("http://x.y:1/z") == "x.y"
    assert FD.is_loopback("::ffff:127.0.0.1") and FD.is_loopback("localhost") and not FD.is_loopback("192.168.1.10")


def test_the_new_modules_import_nothing_heavy():
    """They are imported by tests on any OS and by the wrapper process: no FastAPI, no pyautogui, no playwright."""
    for name in ("proc_tree.py", "script_exec.py", "job_wrapper.py", "agent_log.py", "front_door.py", "host_jobs.py"):
        tree = ast.parse((AGENT_DIR / name).read_text(encoding="utf-8"))
        mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        mods |= {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        assert not mods & {"fastapi", "pyautogui", "playwright", "uvicorn", "httpx"}, (name, mods)


@pytest.mark.skipif(not IS_WINDOWS, reason="the standard-user token exists only on an elevated Windows agent")
def test_f8_the_standard_user_path_ends_its_tree_on_timeout_too(open_tmp_path):
    tmp_path = open_tmp_path          # the standard-user child must enter it (private on 3.12.4+)
    import restricted_runner as RR
    if not RR.available():
        pytest.skip("not elevated: there is no lower token to run at")
    script, pidfile = tmp_path / "hang.py", tmp_path / "kid.pid"
    script.write_text(GRANDCHILD)
    r = RR.run_to_files([sys.executable, str(script), str(pidfile)], str(tmp_path), 6, str(tmp_path / "o"), str(tmp_path / "e"))
    assert r["timed_out"] and r["tree"] and r["killed"] >= 1
    assert "before the hang" in (tmp_path / "o").read_text(errors="replace")
    assert _wait_gone(int(pidfile.read_text()))


@pytest.mark.skipif(not IS_WINDOWS, reason="Job Objects are Windows")
def test_f8_stopping_a_detached_wrappers_pid_stops_the_whole_tree(tmp_path):
    """A caller's existing habit -- Stop-Process -Id <the job's pid> -- now ends the job's tree, not just its shell."""
    script, pidfile = tmp_path / "hang.py", tmp_path / "kid.pid"
    script.write_text(GRANDCHILD)
    wrapper = subprocess.Popen([sys.executable, str(AGENT_DIR / "job_wrapper.py"), "--exit", str(tmp_path / "x.exit"),
                                "--name", PT.job_name(f"t{os.getpid()}{int(time.time())}"), "--", sys.executable, str(script), str(pidfile)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 30
    while time.time() < deadline and not pidfile.exists():
        time.sleep(0.2)
    kid = int(pidfile.read_text())
    wrapper.kill()                                   # TerminateProcess on the wrapper, as Stop-Process would
    wrapper.wait(10)
    assert _wait_gone(kid, 10), "the grandchild outlived its job's wrapper"
