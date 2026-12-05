"""A host-OS shell command runs on the host, not the Linux sandbox (§11ae).

2026-09-10, [stated] "This system is still incredibly basic…" for "how much disk space is on my
system". The model chose the right commands (wmic, fsutil, systeminfo) but run_command executes in
the LINUX runner container, where those Windows binaries do not exist -- every attempt returned
exit_code=-1 (the runner 500'd on an uncaught FileNotFoundError) and the agent looped launching cmd.
Two structural fixes: route host-OS commands to the run_script host tool, and make the sandbox report
a missing command legibly (127) instead of an opaque 500 -> -1.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as m  # noqa: E402

HOST_TOOLS = {"run_script", "app_launch", "browser_open"}


def _cmd(command):
    return {"action": "run_command", "command": command, "reason": "check the machine"}


def test_windows_system_commands_route_to_run_script_on_the_host():
    for command in ("wmic logicaldisk get size,freespace,caption",
                    "systeminfo",
                    "fsutil volume diskfree C:",
                    "ipconfig /all",
                    "tasklist"):
        out = m.maybe_route_host_system_command(_cmd(command), HOST_TOOLS)
        assert out is not None, f"{command!r} was not routed to the host"
        assert out["action"] == "run_tool" and out["tool"] == "run_script"
        assert out["args"]["script"] == command
        assert out["args"]["language"] == "auto", "let the host agent pick its native shell"


def test_macos_system_commands_route_too():
    for command in ("diskutil info /", "system_profiler SPStorageDataType", "sw_vers"):
        out = m.maybe_route_host_system_command(_cmd(command), HOST_TOOLS)
        assert out is not None and out["tool"] == "run_script", command


def test_a_command_exe_suffix_is_recognized():
    out = m.maybe_route_host_system_command(_cmd("wmic.exe cpu get name"), HOST_TOOLS)
    assert out is not None and out["tool"] == "run_script"


def test_workspace_commands_are_left_alone():
    # These are legitimate sandbox commands (or ambiguous) and MUST NOT be hijacked to the host.
    for command in ("python script.py", "ls -la", "echo hi", "cat file.txt",
                    "pip install requests", "df -h", "uname -a", "node build.js"):
        assert m.maybe_route_host_system_command(_cmd(command), HOST_TOOLS) is None, command


def test_routing_requires_run_script_to_be_available():
    # If run_script is not in the agent's host tools, do not synthesize a call it cannot dispatch.
    assert m.maybe_route_host_system_command(_cmd("wmic logicaldisk get size"), {"app_launch"}) is None


def test_only_run_command_envelopes_are_considered():
    assert m.maybe_route_host_system_command(
        {"action": "run_tool", "tool": "run_script", "command": "wmic"}, HOST_TOOLS) is None
    assert m.maybe_route_host_system_command(
        {"action": "respond", "response": "wmic"}, HOST_TOOLS) is None


def test_the_dispatch_loop_actually_calls_the_router_before_running_a_command():
    """Structural: the coercion must run at the dispatch chokepoint, before run_command executes."""
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    call = src.index("maybe_route_host_system_command(decision, host_tools_set)")
    run_block = src.index('if action == "run_command":', call)
    assert call < run_block, "the host-command router must run before the run_command execution block"


def test_the_runner_reports_a_missing_command_legibly_not_as_an_opaque_500():
    """The Linux sandbox must answer 'command not found' (127), not raise a 500 the service maps to -1."""
    runner_src = (REPO / "openfist-runner" / "runner_main.py").read_text(encoding="utf-8")
    run_fn = runner_src[runner_src.index('@app.post("/run")'):runner_src.index('@app.post("/tool")')]
    assert "FileNotFoundError" in run_fn, "a missing binary is not caught -> uncaught 500 -> opaque -1"
    assert "127" in run_fn
    assert "command not found" in run_fn


# --- the disk-space fast path is now a skill pack (§11af) ---------------------
# The hand-coded parse_disk_space_goal / system.disk_space branch lived in the monolith for a few
# hours on 2026-09-10 and was replaced by skill-packs/disk_space.json. These tests prove the FILE
# supersedes the code: the goal still routes, still runs one host command, and there is no
# per-feature code left behind for it.
import skill_packs as sp  # noqa: E402

SKILL_DIR = REPO / "skill-packs"


def _packs():
    skills, errors = sp.load_skill_packs(SKILL_DIR)
    assert not errors, errors
    return skills


def _compile(goal, shell, tools=None, platform=""):
    return m.compile_host_fast_path_workflow(
        goal,
        host_tools_set=tools if tools is not None else {"run_script"},
        capability_preflight={"blocked": False},
        host_native_shell=shell,
        host_platform=platform,
    )


def test_the_hand_coded_disk_path_is_gone_from_the_monolith():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "def parse_disk_space_goal" not in src
    assert '"system.disk_space"' not in src, "the registry/synthesis branch should have been retired with the skill"


def test_disk_space_is_answered_by_the_skill_pack_on_a_windows_host(monkeypatch):
    monkeypatch.setattr(m, "SKILL_PACKS", _packs())
    wf = _compile("how much disk space is on my system", "powershell")
    assert wf is not None and wf["workflow"] == "skill.disk_space"
    step = wf["steps"][0]
    assert step["tool"] == "run_script"
    assert "Win32_LogicalDisk" in step["args"]["script"]
    assert step["args"]["language"] == "powershell"
    assert step["capture"]["read_back_key"] == "skill_output"


def test_disk_space_uses_df_on_a_unix_host(monkeypatch):
    monkeypatch.setattr(m, "SKILL_PACKS", _packs())
    wf = _compile("how much disk space is on my system", "bash", platform="Darwin")
    assert wf["workflow"] == "skill.disk_space"
    assert wf["steps"][0]["args"]["script"].startswith("df")


def test_skill_fast_path_needs_run_script_available(monkeypatch):
    monkeypatch.setattr(m, "SKILL_PACKS", _packs())
    assert _compile("how much disk space is on my system", "powershell", tools={"app_launch"}) is None


def test_the_skill_answer_shows_the_numbers_not_just_success(monkeypatch):
    """One generic renderer, driven by the skill's template -- never 'workflow succeeded'."""
    packs = _packs()
    monkeypatch.setattr(m, "SKILL_PACKS", packs)
    wf = _compile("how much disk space is on my system", "powershell")
    ctx = {"skill_output": {"stdout": "C: 99.0 GB free of 930.1 GB (11% free)", "exit_code": 0}}
    text = sp.render_skill_result(packs["disk_space"], ctx, wf)
    assert "99.0 GB free" in text and "Disk space" in text
    assert "succeeded" not in text.lower()
