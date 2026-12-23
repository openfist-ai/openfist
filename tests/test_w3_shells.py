"""Wishlist W3.5 (REQUIREMENTS 11er): shells that persist between calls -- pipes, decided by a spike on desk-pc.

"Done means" (PLAN 10am.4): a Python REPL keeps a function from one call to the next; an installer's y/n prompt is
answered. These drive real processes (python is everywhere this suite runs).
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("pydantic")
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import host_jobs  # noqa: E402
import job_tools as JT  # noqa: E402
import shells as SH  # noqa: E402
import tool_specs as TS  # noqa: E402


@pytest.fixture()
def ctx(tmp_path):
    who = {"caller": "owner", "may": True}
    logs = []
    SH.bind(SH.Context(caller=lambda: who["caller"], may_open=lambda: who["may"],
                       resolve_cwd=lambda p: Path(p) if p else tmp_path, log=logs.append))
    yield who, tmp_path, logs
    SH.close_all()
    SH.bind(SH.Context())


def call(_tool, **args):
    return TS.REGISTRY[_tool].handler(TS.validate(_tool, args))


def test_a_python_repl_keeps_a_function_from_one_call_to_the_next(ctx):
    sh = call("shell_open", shell="python")
    sid = sh["id"]
    assert sh["alive"] and sh["reason"] in {"quiet", "timeout"}
    call("shell_send", id=sid, text="def f(x):\n    return x * 7\n")
    out = call("shell_send", id=sid, text="", wait_for=r">>> $")                         # end the block
    out = call("shell_send", id=sid, text="print('ANSWER', f(6))", wait_for=r"ANSWER \d+")
    assert out["reason"] == "match" and "ANSWER 42" in out["text"], out
    later = call("shell_send", id=sid, text="print('AGAIN', f(1))", wait_for=r"AGAIN \d+")
    assert "AGAIN 7" in later["text"] and later["next_offset"] > out["next_offset"]


def test_an_installers_question_is_answered(ctx, tmp_path):
    installer = tmp_path / "setup.py"
    installer.write_text("ans = input('Install the thing? [y/n] ')\nprint('INSTALLED' if ans.strip() == 'y' else 'SKIPPED')\n")
    sid = call("shell_open", shell="python")["id"]
    call("shell_send", id=sid, text=f"exec(open({str(installer)!r}).read())", wait_for=r"\[y/n\]")
    out = call("shell_send", id=sid, text="y", wait_for="INSTALLED|SKIPPED")
    assert "INSTALLED" in out["text"], out


def test_quiet_and_timeout_return_on_their_own_and_reading_on_from_an_offset_works(ctx):
    sid = call("shell_open", shell="python")["id"]
    t0 = time.time()
    out = call("shell_send", id=sid, text="x = 41", quiet_ms=200)                      # prints nothing
    assert out["reason"] == "quiet" and time.time() - t0 < 5
    off = call("shell_send", id=sid, text="print(x + 1)", wait_for="42")["next_offset"]
    call("shell_send", id=sid, text="import time; time.sleep(0.3); print('LATE')", quiet_ms=50)
    got = call("shell_read", id=sid, since=off, wait_for="LATE", timeout=10)
    assert got["reason"] == "match" and "LATE" in got["text"] and "42" not in got["text"]
    t0 = time.time()
    none = call("shell_read", id=sid, since=got["next_offset"], wait_for="NEVER", timeout=0.5)
    assert none["reason"] == "timeout" and time.time() - t0 < 3


def test_close_ends_the_shell_and_what_it_started(ctx):
    sid = call("shell_open", shell="python")["id"]
    out = call("shell_send", id=sid, text="import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); print('CHILD', p.pid)",
               wait_for=r"CHILD \d+")
    child = int(out["text"].split("CHILD", 1)[1].split()[0])
    assert call("shell_close", id=sid)["ok"]
    deadline = time.time() + 10
    while time.time() < deadline and host_jobs.pid_state(child)[0]:
        time.sleep(0.2)
    assert not host_jobs.pid_state(child)[0], "the shell's child outlived shell_close"
    with pytest.raises(JT.ToolError) as e:
        call("shell_send", id=sid, text="1")
    assert e.value.status == 404


def test_a_shell_that_exits_says_so(ctx):
    sid = call("shell_open", shell="python")["id"]
    out = call("shell_send", id=sid, text="raise SystemExit(3)", timeout=30, quiet_ms=10000)      # a busy PC takes over the usual 500 ms to end it
    assert out["reason"] == "ended" and out["alive"] is False and out["exit_code"] == 3
    with pytest.raises(JT.ToolError) as e:
        call("shell_send", id=sid, text="1")
    assert e.value.status == 409


def test_idle_shells_are_closed_and_keys_see_only_their_own(ctx, monkeypatch):
    who, _, logs = ctx
    owners = call("shell_open", shell="python")["id"]
    who["caller"] = "k5k5k5"
    assert call("shell_list")["shells"] == []
    with pytest.raises(JT.ToolError) as e:
        call("shell_send", id=owners, text="1")
    assert e.value.status == 404
    who["may"] = False
    with pytest.raises(JT.ToolError) as e:
        call("shell_open", shell="python")
    assert e.value.status == 403                                                       # a key that may not elevate
    who["caller"], who["may"] = "owner", True
    assert SH.expire_idle(now=time.time() + SH.IDLE_SECONDS + 1) == [owners]
    assert any("idle minutes" in line for line in logs)


def test_at_most_eight_shells(ctx, monkeypatch):
    monkeypatch.setattr(SH, "MAX_SHELLS", 2)
    call("shell_open", shell="python")
    call("shell_open", shell="python")
    with pytest.raises(JT.ToolError) as e:
        call("shell_open", shell="python")
    assert e.value.status == 429


@pytest.mark.skipif(os.name != "nt", reason="PowerShell and cmd are Windows shells")
def test_powershell_keeps_its_variables_and_cmd_its_folder(ctx):
    ps = call("shell_open", shell="powershell")["id"]
    call("shell_send", id=ps, text="$x = 41")
    assert "42" in call("shell_send", id=ps, text="$x + 1", wait_for=r"42")["text"]
    assert "got [y]" in call("shell_send", id=ps, text="$a = Read-Host 'Continue? [y/n]'; \"got [$a]\"\ny", wait_for=r"got \[")["text"]
    cmd = call("shell_open", shell="cmd")["id"]
    call("shell_send", id=cmd, text="cd /d C:\\Windows")
    assert "C:\\Windows" in call("shell_send", id=cmd, text="cd", wait_for=r"C:\\Windows")["text"]
