"""A9 (REQUIREMENTS 11ek): a warm PowerShell for small sync scripts, opt-in with run_script `warm: true`.

What can be proved without Windows is proved here: who may run warm, the file a warm host runs, and that the pool
never claims a run it cannot do. The parity with the cold path -- every exit code, the output, a timeout, isolation
between scripts -- is proved on a real agent in tests/integration/test_host_agent_live.py (Windows).
"""
from __future__ import annotations

import io
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
AGENT_DIR = REPO / "host-control-agent"
sys.path.insert(0, str(AGENT_DIR))
import script_exec  # noqa: E402
import warm_ps as W  # noqa: E402

HOST = io.open(AGENT_DIR / "host_control_main.py", encoding="utf-8").read()


def test_only_the_owners_powershell_on_windows_runs_warm(monkeypatch):
    monkeypatch.setattr(W, "_windows", lambda: True)
    assert W.eligible("Write-Output 1", "powershell", standard=False) == ""
    assert "standard-user" in W.eligible("Write-Output 1", "powershell", standard=True)
    assert "not pwsh" in W.eligible("Write-Output 1", "pwsh", standard=False)
    assert "not python" in W.eligible("print(1)", "python", standard=False)
    for s in ("$host.UI.RawUI.WindowTitle = 'x'", "$name = Read-Host 'name'", "$host.SetShouldExit(6)",
              "[Console]::ReadLine()", "[console]::ReadKey()"):
        assert "console host" in W.eligible(s, "powershell", standard=False), s
    assert W.eligible("$hostname = hostname; Write-Output $hostname", "powershell", standard=False) == ""   # not $host
    assert "return" in W.eligible("cmd /c exit 3\nreturn", "powershell", standard=False)
    assert W.eligible("$returned = 1; Write-Output $returned", "powershell", standard=False) == ""
    monkeypatch.setattr(W, "_windows", lambda: False)
    assert "Windows" in W.eligible("Write-Output 1", "powershell", standard=False)


def test_the_warm_file_is_the_cold_file_plus_an_explicit_normal_end(tmp_path):
    """Probed 2026-11-28: cold `cmd /c exit 3; Write-Output ok` is exit 0 -- a normal end is 0 whatever a native
    command left in $LASTEXITCODE. A warm host reads $LASTEXITCODE, so the file must end with `exit 0`."""
    p = W.write_warm_script("cmd /c exit 3; Write-Output ok", tmp_path, "run-1")
    raw = p.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")                                              # BOM, as cold (5.1 reads ANSI otherwise)
    text = raw.decode("utf-8-sig")
    cold, _ = script_exec.script_text("powershell", "cmd /c exit 3; Write-Output ok")
    assert text == cold + "\nexit 0\n" and text.index("if (-not $?) { exit 1 }") < text.index("exit 0")


def test_the_host_runs_each_script_as_a_file_in_a_fresh_runspace_and_puts_the_process_back():
    h = W.HOST_PS
    assert "& $__ofScript *>&1" in h                                                    # a file: exit N survives
    assert "CreateRunspace()" in h and "$rs.Dispose()" in h                             # fresh each time
    assert "$pristine" in h and "SetEnvironmentVariable" in h                           # env put back
    assert "[Console]::SetOut($oldOut)" in h and "[Environment]::CurrentDirectory = $startDir" in h
    assert "NamedPipeServerStream" in h and "-in'" in h and "-out'" in h                  # two pipes, not stdio
    assert "'WARNING: '" in h                                                            # as the console prints it
    assert "Parser]::ParseFile" in h and h.index("ParseFile") < h.index("CreateRunspace")  # a parse error runs nothing
    assert "Start-Process" not in h


def test_the_pool_never_claims_a_run_it_cannot_do(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "_windows", lambda: False)
    assert W.Pool(tmp_path, size=2).run(tmp_path / "x.ps1", str(tmp_path), 5, tmp_path / "o", tmp_path / "e") is None
    monkeypatch.setattr(W, "_windows", lambda: True)
    assert W.Pool(tmp_path, size=0).run(tmp_path / "x.ps1", str(tmp_path), 5, tmp_path / "o", tmp_path / "e") is None

    class Broken(W.Host):
        def start(self):
            self.error = "FileNotFoundError: powershell"
            return False
    monkeypatch.setattr(W, "Host", Broken)
    pool = W.Pool(tmp_path, size=1)
    assert pool.run(tmp_path / "x.ps1", str(tmp_path), 5, tmp_path / "o", tmp_path / "e") is None
    assert pool.status()["busy"] == 0 and "powershell" in pool.status()["last_error"]   # the slot is not leaked


def test_run_script_offers_warm_only_on_request_and_says_which_ran():
    body = HOST.split("def handle_run_script", 1)[1].split("\ndef ", 1)[0]
    assert 'want_warm = bool(args.get("warm"))' in body
    assert "warm_ps.eligible(script, lang, standard=standard)" in body                 # a standard-user run stays cold
    assert 'out["warm"] = not warm_note' in body and 'out["warm_note"] = warm_note' in body
    assert "WARM_POOL.close()" in HOST.split("def on_shutdown", 1)[1].split("\ndef ", 1)[0]
