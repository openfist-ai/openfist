"""11dt/11du -- reading logs as they grow, and knowing what the PC is busy with.

2026-10-21: a deploy had to read log files to learn that a trailer capture held the GPU. 2026-10-29: the game server's
console log said "DS Room Heartbeat fail" for four minutes before it shut itself down, and nothing was reading it."""
import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "host-control-agent"))
import host_jobs as J  # noqa: E402
import log_reads as R  # noqa: E402


# --------------------------------------------------------------------------- jobs
def test_a_job_is_named_by_its_first_comment_or_line():
    assert J.label_of("# V215: the gameplay trailer's footage\nSet-Location E:\\x\n") == "V215: the gameplay trailer's footage"
    assert J.label_of("Set-Location D:\\openfist\ngit push 2>&1") == "git push 2>&1"
    assert J.label_of("", "D:\\openfist") == "openfist" and J.label_of("x", given="deploy 11ds") == "deploy 11ds"
    assert J.holds_of("gpu, desktop, root") == ["gpu", "desktop"] and J.holds_of(["GPU", "gpu"]) == ["gpu"]


class FakeProc:
    def __init__(self):
        self.code = None

    def poll(self):
        return self.code


def test_a_job_record_settles_when_its_process_ends(tmp_path):
    p = FakeProc()
    J.record_start(tmp_path, "20261030-010101-1", pid=4242, label="capture", holds=["gpu"], cwd="E:\\game", language="powershell", proc=p)
    (tmp_path / "job-20261030-010101-1.log").write_text("== fight\nRECORD done\n")
    running = J.running_summary(tmp_path)
    assert running == [{"id": "20261030-010101-1", "label": "capture", "holds": ["gpu"], "minutes": running[0]["minutes"]}]
    p.code = 0
    jobs = J.jobs(tmp_path)
    assert jobs[0]["running"] is False and jobs[0]["exit_code"] == 0 and jobs[0]["log_tail"] == ["== fight", "RECORD done"]
    assert json.loads((tmp_path / "job-20261030-010101-1.json").read_text())["exit_code"] == 0      # written back
    assert J.running_summary(tmp_path) == []


def test_a_job_from_an_earlier_agent_is_judged_by_its_pid(tmp_path, monkeypatch):
    J.record_start(tmp_path, "20261030-020202-2", pid=99999, label="build", holds=[], cwd="", language="powershell")
    monkeypatch.setattr(J, "pid_state", lambda pid: (False, 1))
    assert J.jobs(tmp_path)[0]["exit_code"] == 1
    J.record_start(tmp_path, "20261030-030303-3", pid=12345, label="old", holds=[], cwd="", language="powershell")
    rec = json.loads((tmp_path / "job-20261030-030303-3.json").read_text())
    rec["started"] = time.time() - 3 * 86400
    (tmp_path / "job-20261030-030303-3.json").write_text(json.dumps(rec))
    monkeypatch.setattr(J, "pid_state", lambda pid: (True, None))              # pid reused by something else
    assert J.jobs(tmp_path, running_only=True) == []


# --------------------------------------------------------------------------- logs
def test_tail_reads_whole_lines_and_remembers_where_it_stopped(tmp_path):
    f = tmp_path / "console.log"
    f.write_bytes(b"22:02:23.784 BACKEND   (E): DS Room Heartbeat fail, Timeout to recover=300 sec\n22:02:39.110 BACKEND      : DS Room Heart")   # bytes: no CRLF on Windows
    t = R.tail(f, 0)
    assert t["text"] == "22:02:23.784 BACKEND   (E): DS Room Heartbeat fail, Timeout to recover=300 sec\n"   # the half-written line waits
    with open(f, "ab") as fh:
        fh.write(b"beat, Recovered!\n")
    t2 = R.tail(f, t["next_offset"])
    assert t2["text"] == "22:02:39.110 BACKEND      : DS Room Heartbeat, Recovered!\n" and not t2["rotated"]
    f.write_bytes(b"new boot\n")                                                 # the log was replaced
    t3 = R.tail(f, t2["next_offset"])
    assert t3["rotated"] and t3["text"] == "new boot\n"
    assert R.tail(f, -1)["offset"] == 0
    f.write_bytes(b"a windows log\r\nhalf")                                     # a Windows log's CRLF lines still split
    assert R.tail(f, 0)["text"].splitlines() == ["a windows log"]


def test_newest_file_finds_the_current_boots_log(tmp_path):
    old, new = tmp_path / "logs_2026-10-29_21-24-17", tmp_path / "logs_2026-10-29_23-07-11"
    old.mkdir(), new.mkdir()
    (old / "console.log").write_text("old")
    (new / "console.log").write_text("new")
    os.utime(old / "console.log", (time.time() - 600, time.time() - 600))
    assert R.newest_file(tmp_path, "console.log") == new / "console.log"
    assert R.newest_file(tmp_path, "nothing.log") is None


@pytest.mark.parametrize("since,until,log", [
    ("2026-10-29T22:15:00'; Remove-Item C:\\x; '", "2026-10-29T22:35:00", "System"),
    ("2026-10-29T22:15:00", "2026-10-29T22:35:00", "Security"),
])
def test_the_event_log_takes_only_times_and_two_logs(since, until, log, monkeypatch):
    monkeypatch.setattr(R.os, "name", "nt")
    ran = []
    out = R.event_log(log, since, until, run=lambda argv, t: ran.append(argv) or "[]")
    assert out["ok"] is False and ran == []


def test_the_event_log_is_read_as_json(monkeypatch):
    monkeypatch.setattr(R.os, "name", "nt")
    seen = []
    one = '{"at":"2026-10-29T22:20:10.0000000-07:00","source":"Microsoft-Windows-DNS-Client","id":1014,"level":"Warning","text":"Name resolution for the name x timed out"}'
    out = R.event_log("system", "2026-10-29T22:15:00", "2026-10-29T22:35", run=lambda argv, t: seen.append(argv[-1]) or one)
    assert out["ok"] and out["log"] == "System" and out["events"][0]["id"] == 1014
    assert "StartTime=[datetime]'2026-10-29 22:15:00'" in seen[0] and "LogName='System'" in seen[0]
