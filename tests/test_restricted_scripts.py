"""11cp -- the AI's scripts run as a standard user; the owner's word elevates.

11ce.1's run_script guard is a deny-list of paths. This is the operating system's own answer: a script that
arrives from the runner (the AI's path) and names nothing the owner named runs under a SAFER "normal user"
token at medium integrity -- Administrators deny-only, privileges stripped -- so a system location refuses
the write the way it refuses any standard user. The owner's request ("as admin", or a protected location he
named himself) keeps the agent's level; a direct caller (the UI, an operator's deploy script) is untouched.
"""
import ast
import contextvars
import io
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import restricted_runner as RR  # noqa: E402

HOST = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
RUNNER = io.open(REPO / "openfist-runner" / "runner_main.py", encoding="utf-8").read()


def _lift(file_root="D:\\openfist\\host-control-agent\\host-files", install_root="D:\\openfist", allowed=("D:\\openfist",)):
    """script_wants_elevation / run_as_standard_user out of the agent source, with fake roots and a fake restricted_runner."""
    tree = ast.parse(HOST)
    names = {"_SCRIPT_MUTATING_RE", "_SCRIPT_PROTECTED_RE", "_SCRIPT_FORBIDDEN_RE", "_SCRIPT_TEMP_OK_RE", "_SCRIPT_ABS_PATH_RE", "_ELEVATION_WORDS_RE",
             "_norm_script_path", "script_write_roots", "script_write_guard", "OWNER_REQUEST", "OWNER_REQUEST_ARG", "owner_named",
             "_split_elsewhere", "REQUEST_VIA", "script_wants_elevation", "run_as_standard_user", "CURRENT_KEY"}   # W2.5: the key decides too
    body = [n for n in tree.body if (isinstance(n, (ast.FunctionDef, ast.Assign, ast.AnnAssign)) and
            (getattr(n, "name", None) in names or getattr(getattr(n, "target", None), "id", None) in names or
             any(getattr(t, "id", None) in names for t in getattr(n, "targets", []))))]
    from typing import List, Optional

    class _FakeRR:
        elevated = True

        def available(self):
            return self.elevated
    import key_store
    from typing import Any
    ns = {"re": re, "Path": Path, "List": List, "Optional": Optional, "Any": Any, "key_store": key_store, "contextvars": contextvars,
          "restricted_runner": _FakeRR(),
          "HOST_FILE_ROOT": Path(file_root), "_INSTALL_ROOT": Path(install_root), "HOST_ALLOWED_ABSOLUTE_PATHS": [Path(a) for a in allowed]}
    exec(compile(ast.Module(body=body, type_ignores=[]), "<agent>", "exec"), ns, ns)
    return ns


@pytest.mark.parametrize("owner,script,elevates", [
    ("show me how much disk space is free", "Get-PSDrive C | Select-Object Free", False),
    ("clean up the temp folder", "Remove-Item $env:TEMP\\*.tmp -Force", False),
    ("write hello to D:\\openfist\\host-control-agent\\host-files\\x.txt", "Set-Content D:\\openfist\\host-control-agent\\host-files\\x.txt hello", False),
    # the owner's word
    ("restart the print spooler as admin", "Restart-Service spooler", True),
    ("run it elevated: flush the dns cache", "ipconfig /flushdns", True),
    ("with administrator rights, list the scheduled tasks", "Get-ScheduledTask", True),
    ("this needs admin", "sc query", True),
    # a protected location or an outside path the owner named (the guard let it through only for that reason)
    ("remove the adobe lines from C:\\Windows\\System32\\drivers\\etc\\hosts", "(Get-Content 'C:\\Windows\\System32\\drivers\\etc\\hosts') | Where-Object { $_ -notmatch 'adobe' } | Set-Content 'C:\\Windows\\System32\\drivers\\etc\\hosts'", True),
    ("delete C:\\Users\\alex\\Desktop\\old.log", "Remove-Item C:\\Users\\alex\\Desktop\\old.log", True),
    # temp paths are not "outside"
    ("make a scratch file", "Set-Content C:\\Users\\alex\\AppData\\Local\\Temp\\x.txt 1", False),
])
def test_the_owners_word_or_a_place_he_named_keeps_the_agents_level_everything_else_is_a_standard_users_job(owner, script, elevates):
    ns = _lift()
    ns["OWNER_REQUEST"].set(owner)
    try:
        assert ns["script_wants_elevation"](script) is elevates, (owner, script)
    finally:
        ns["OWNER_REQUEST"].set("")


def test_only_the_runners_scripts_are_de_elevated_and_only_on_an_elevated_agent():
    ns = _lift()
    ns["OWNER_REQUEST"].set("how much disk space is free")
    script = "Get-PSDrive C"
    try:
        ns["REQUEST_VIA"].set("runner")
        assert ns["run_as_standard_user"](script) is True
        ns["REQUEST_VIA"].set("")                              # the UI, an operator's deploy script: untouched
        assert ns["run_as_standard_user"](script) is False
        ns["REQUEST_VIA"].set("runner")
        ns["restricted_runner"].elevated = False               # nothing to drop on a standard-user agent
        assert ns["run_as_standard_user"](script) is False
        ns["restricted_runner"].elevated = True
        ns["OWNER_REQUEST"].set("do it as admin")
        assert ns["run_as_standard_user"](script) is False
    finally:
        ns["OWNER_REQUEST"].set("")
        ns["REQUEST_VIA"].set("")


def test_the_runner_marks_its_path_and_the_host_reads_it_before_dispatch():
    assert 'headers: Dict[str, str] = {"x-openfist-via": "runner"}' in RUNNER
    i = HOST.index("@app.post(\"/control\")")
    body = HOST[i:i + 1200]
    assert "x_openfist_via: Optional[str] = Header(default=None)" in body
    assert 'REQUEST_VIA.set(str(x_openfist_via or "").strip().lower())' in body and body.index("REQUEST_VIA.set(") < body.index("dispatch_tool(tool, payload.args)")


def test_run_script_takes_the_restricted_road_on_both_shapes_and_never_falls_back_to_elevated():
    i = HOST.index("def handle_run_script(")
    handler = HOST[i:HOST.index("\ndef ", i + 10)]
    j = HOST.index("def _start_detached_job(")
    detached = HOST[j:HOST.index("\ndef ", HOST.index("def _start_detached_spawn(") + 10)]   # 11fj.6: the spawn half is its own function
    # the guard first, then the token decision, on the detached shape and the synchronous one
    assert handler.index("guard = script_write_guard(script)") < handler.index("return _start_detached_job(") < handler.index("standard = run_as_standard_user(script)")
    # W2.2: the decision may be made earlier (job_start, in the caller's context) and handed in; never skipped
    assert "as_standard = run_as_standard_user(script) if standard is None else bool(standard)" in detached
    assert "if as_standard:" in detached
    assert "restricted_runner.start_detached(command, cwd, str(job_log), extra_flags=priority_flag)" in detached
    # W1 (F7/F8): the synchronous shape runs the same script FILE as the elevated one, in a tree, output to files
    assert "restricted_runner.run_to_files(argv, cwd, timeout, str(out_path), str(err_path))" in handler
    assert handler.index("argv = script_exec.command_for(lang, script_path)") < handler.index("if standard:")
    # a restricted start that fails is a 500 that says so -- never a quiet run at the agent's level
    assert (handler + detached).count("not run elevated") == 2
    assert 'out["as"] = "standard user"' in handler and 'out["hint"] = restricted_runner.ACCESS_DENIED_HINT' in handler
    # one argv builder for both shapes: no -Command left in the agent's run_script path
    assert "def _script_argv(" not in HOST and '"-Command", script]' not in handler


def test_the_token_is_a_safer_normal_user_at_medium_integrity_and_nothing_here_asks_for_a_password():
    src = io.open(REPO / "host-control-agent" / "restricted_runner.py", encoding="utf-8").read()
    assert "SAFER_LEVELID_NORMALUSER = 0x20000" in src and 'MEDIUM_INTEGRITY_SID = "S-1-16-8192"' in src and "TOKEN_INTEGRITY_LEVEL = 25" in src
    assert "SaferComputeTokenFromLevel" in src and "CreateProcessAsUserW" in src and "CREATE_NO_WINDOW" in src
    assert "password" not in src.lower().replace("no password", "") and "LogonUser" not in src
    assert RR.looks_like_access_denied("copy: Access is denied.") and not RR.looks_like_access_denied("1 file(s) copied")
    assert RR.looks_like_access_denied("Restart-Service : Service 'Print Spooler (spooler)' cannot be stopped due to the following error: Cannot open spooler service on computer '.'.")
    assert "as admin" in RR.ACCESS_DENIED_HINT


@pytest.mark.skipif(not RR.available(), reason="needs an elevated Windows process to have anything to drop")
def test_on_an_elevated_windows_process_the_restricted_child_is_a_standard_user(open_tmp_path):
    tmp_path = open_tmp_path          # the standard-user child must enter it (private on 3.12.4+)
    import os
    # the Windows whoami by full path: inside git's pre-push hook, Git's own Unix whoami is first on PATH ("extra operand /groups")
    whoami = os.path.join(os.environ.get("SystemRoot", ""), "System32", "whoami.exe")
    out = RR.run(["cmd", "/c", f"{whoami} /groups"], timeout_seconds=60)
    if out.returncode != 0 or "deny only" not in out.stdout.lower():
        # a failure here is only ever seen in the pre-push hook's run: leave the evidence where the next session can read it
        (REPO / "evaluation" / "restricted-test-diag.txt").write_text(
            f"returncode={out.returncode}\nstdout={out.stdout[:2000]!r}\nstderr={out.stderr[:500]!r}\ncwd={os.getcwd()}\nenv_keys={sorted(k for k in os.environ if k.startswith(('GIT', 'OPENFIST', 'PYTEST')))}\n",
            encoding="utf-8")
    assert out.returncode == 0, out.stdout[:400]
    assert "deny only" in out.stdout.lower() and "medium mandatory level" in out.stdout.lower(), out.stdout[:400]
    # a write into the bench folder still works; the detached shape writes its log
    target = tmp_path / "ok.txt"
    done = RR.run(["powershell", "-NoProfile", "-Command", f"Set-Content -Path '{target}' -Value hi"], timeout_seconds=60)
    assert done.returncode == 0 and target.read_text().strip() == "hi", done.stdout
    log = tmp_path / "job.log"
    pid = RR.start_detached(["cmd", "/c", f"{whoami} /groups"], None, str(log))
    assert pid > 0
    import time
    for _ in range(150):                                     # a loaded machine (the full suite) starts a child slowly
        if log.exists() and "deny only" in log.read_text(errors="replace").lower():
            break
        time.sleep(0.2)
    assert "deny only" in log.read_text(errors="replace").lower()
    with pytest.raises(TimeoutError):
        RR.run(["cmd", "/c", "ping -n 60 127.0.0.1 > nul"], timeout_seconds=2)


def test_a_scoped_key_that_may_not_elevate_runs_every_script_as_a_standard_user():
    """W2.5: not the headers, not the owner's words -- the key decides."""
    import key_store
    ns = _lift()
    ns["REQUEST_VIA"].set("")                                  # a direct caller, which would normally keep the agent's level
    ns["OWNER_REQUEST"].set("do it as admin")
    scoped = key_store.Identity(id="abc123", name="outside agent", master=False, tools=["run_script"], roots=[], elevate=False)
    ns["CURRENT_KEY"].set(scoped)
    assert ns["run_as_standard_user"]("Remove-Item C:\\Windows\\Temp\\x") is True
    ns["CURRENT_KEY"].set(key_store.MASTER)
    assert ns["run_as_standard_user"]("Get-Date") is False
