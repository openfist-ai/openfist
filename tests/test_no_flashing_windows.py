"""REQUIREMENTS.md section 11r: nothing OpenFist runs flashes a window on the desktop.

Stated 2026-09-07: "Whatever scripts openfist runs, please make sure they run minimized across
the system instead of brief pop-up windows."

On Windows a console child spawned with no flags gets a console WINDOW. The agent polls the GPU,
docker and the desktop constantly, so that is a black rectangle blinking on his screen all day.
The fix is CREATE_NO_WINDOW -- and the guarantee is structural: one spawn helper, and this test
fails if any code calls subprocess.run/Popen directly, so call site N+1 cannot bring it back.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "host-control-agent"))

import quiet_spawn  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("host-control-agent/*.py",)

# Files that spawn processes ON THE OWNER'S DESKTOP. The service and runner are Linux containers
# with no desktop to flash at, so they are not in scope.
GUARDED = [
    REPO / "host-control-agent" / "host_control_main.py",
    REPO / "host-control-agent" / "ui_automation.py",
    REPO / "host-control-agent" / "net_probe.py",       # 11ds
    REPO / "host-control-agent" / "log_reads.py",       # 11dt
    REPO / "host-control-agent" / "host_jobs.py",       # 11du
    REPO / "host-control-agent" / "gpu_users.py",       # 11dv
    REPO / "host-control-agent" / "proc_tree.py",       # W1 (F8)
    REPO / "host-control-agent" / "script_exec.py",     # W1 (F6/F7/F8)
    REPO / "host-control-agent" / "job_wrapper.py",     # W1 (F1)
    REPO / "host-control-agent" / "job_tools.py",       # W2.2
    REPO / "host-control-agent" / "holds.py",           # W2.3
    REPO / "host-control-agent" / "owner_presence.py",  # W2.3
    REPO / "host-control-agent" / "file_tools.py",      # W2.4 (git, rg through quiet_run)
    REPO / "host-control-agent" / "key_store.py",       # W2.5
    REPO / "host-control-agent" / "signing.py",         # W2.6
    REPO / "host-control-agent" / "openfist_client.py", # W2.6
    REPO / "host-control-agent" / "mcp_face.py",        # W2.7
    REPO / "host-control-agent" / "warm_ps.py",         # A9
    REPO / "host-control-agent" / "changesets.py",      # W3.0
    REPO / "host-control-agent" / "trash.py",           # W3.1
    REPO / "host-control-agent" / "services.py",        # W3.2
    REPO / "host-control-agent" / "looks.py",           # W3.3
    REPO / "host-control-agent" / "code_tools.py",      # W3.4 (ctags through quiet_run)
    REPO / "host-control-agent" / "shells.py",          # W3.5
    REPO / "host-control-agent" / "platform_backends" / "windows_backend.py",
    REPO / "host-control-agent" / "platform_backends" / "linux_backend.py",
    REPO / "host-control-agent" / "platform_backends" / "macos_backend.py",
    REPO / "scripts" / "install.py",
    REPO / "scripts" / "engines.py",                    # 10bh LU3: llama-server and nvidia-smi through quiet_popen/quiet_run
    REPO / "scripts" / "selfimprove" / "loop.py",       # 11fr: the night cycle runs the bench and docker compose on the desktop
    REPO / "tests" / "conftest.py",                     # P4-E5: it hashes the tree with git on every full run
]
# 10aw: the list above was an audit -- secret_vault (icacls), fleet_beacon (getmac), cloud_keys and content_search were
# missing from it and spawned directly. Every module of the agent is guarded now, so module N+1 is in by being there.
_AGENT = REPO / "host-control-agent"
GUARDED += [p for p in sorted(list(_AGENT.glob("*.py")) + list((_AGENT / "platform_backends").glob("*.py")))
            if p.name != "quiet_spawn.py" and p not in GUARDED]
# The two helpers are the only places allowed to call subprocess directly.
ALLOWED_FUNCTIONS = {"quiet_run", "quiet_popen"}


def direct_spawn_calls(path: Path):
    """(function, line) for every subprocess.run/Popen call outside the helpers."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    enclosing = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                enclosing[child] = node.name
            else:
                enclosing[child] = enclosing.get(node, "<module>")
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr in {"run", "Popen"}):
            continue
        value = func.value
        if not (isinstance(value, ast.Name) and value.id in {"subprocess", "_subprocess"}):
            continue
        where = enclosing.get(node, "<module>")
        if where in ALLOWED_FUNCTIONS:
            continue
        hits.append((where, node.lineno))
    return hits


@pytest.mark.parametrize("path", GUARDED, ids=lambda p: p.name)
def test_nothing_spawns_a_process_outside_the_quiet_helpers(path):
    hits = direct_spawn_calls(path)
    assert not hits, (
        f"{path.name} calls subprocess directly at {hits}: use quiet_run/quiet_popen so the "
        "child never flashes a console window (11r)")


def test_the_guard_would_catch_a_new_offender(tmp_path):
    offender = tmp_path / "offender.py"
    offender.write_text("import subprocess\ndef go():\n    subprocess.run(['x'])\n", encoding="utf-8")
    assert direct_spawn_calls(offender) == [("go", 3)], "the guard itself must actually detect one"


def test_quiet_flags_suppress_the_window_on_windows(monkeypatch):
    monkeypatch.setattr(quiet_spawn, "IS_WINDOWS", True)
    assert quiet_spawn.quiet_creationflags(0) & quiet_spawn.CREATE_NO_WINDOW


def test_a_detached_child_is_quiet_and_still_outlives_us(monkeypatch):
    monkeypatch.setattr(quiet_spawn, "IS_WINDOWS", True)
    flags = quiet_spawn.quiet_creationflags(quiet_spawn.DETACHED_PROCESS)
    # DETACHED_PROCESS makes Windows ignore CREATE_NO_WINDOW, so it is swapped for the quiet
    # equivalent rather than left to flash.
    assert not flags & quiet_spawn.DETACHED_PROCESS
    assert flags & quiet_spawn.CREATE_NO_WINDOW and flags & quiet_spawn.CREATE_NEW_PROCESS_GROUP


def test_a_deliberately_visible_launch_is_left_alone(monkeypatch):
    """app_launch opening Notepad for the owner is a window he asked for."""
    monkeypatch.setattr(quiet_spawn, "IS_WINDOWS", True)
    flags = quiet_spawn.quiet_creationflags(quiet_spawn.CREATE_NEW_CONSOLE)
    assert flags == quiet_spawn.CREATE_NEW_CONSOLE
    assert not flags & quiet_spawn.CREATE_NO_WINDOW


def test_no_creationflags_are_passed_off_windows(monkeypatch):
    monkeypatch.setattr(quiet_spawn, "IS_WINDOWS", False)
    assert "creationflags" not in quiet_spawn.quiet_kwargs({"cwd": "/tmp"})
    assert quiet_spawn.quiet_creationflags(0) == 0


def test_powershell_launches_in_scripts_are_hidden():
    """The scheduled tasks and any script-spawned PowerShell run hidden, not in a visible shell."""
    services = (REPO / "scripts" / "install-services.ps1").read_text(encoding="utf-8")
    assert "-WindowStyle Hidden" in services, "the supervised services start hidden"
    for name in ("start-host-control.ps1", "start-tls-front.ps1", "start-image-backend.ps1"):
        path = REPO / "scripts" / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for line_no, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or "Start-Process" not in stripped:
                continue
            assert ("-WindowStyle Hidden" in stripped or "-WindowStyle Minimized" in stripped
                    or "-NoNewWindow" in stripped), f"{name}:{line_no} starts a visible window: {stripped[:90]}"


# --------------------------------------------------------------------------- long jobs stay quiet too
# Restated 2026-09-07: "when Openfist runs commands in windows, I still see them popping / flashing up
# on the screen. I'd rather they run as minimized." The agent's own spawns were already quiet; what
# flashed was long jobs launched with PowerShell's Start-Process, which spawns OUTSIDE quiet_spawn.

def test_run_script_can_detach_without_start_process():
    agent = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    body = agent[agent.index("def handle_run_script("):agent.index("def handle_run_script(") + 1800]
    body += agent[agent.index("def _start_detached_job("):agent.index("def _start_detached_spawn(") + 5000]   # W1 / 11fj.6: its own two functions
    assert 'args.get("detached"' in body, "a long job needs a supported quiet way to outlive the request"
    assert "quiet_popen(" in body, "it must go through the one door, not Start-Process"
    assert "CREATE_NEW_PROCESS_GROUP" in body
    # DETACHED_PROCESS would make Windows ignore CREATE_NO_WINDOW -- the whole point
    assert "DETACHED_PROCESS" not in body


def test_the_detached_job_reports_a_log_to_read():
    """A detached job that returns nothing readable is why callers reached for Start-Process + a
    hand-rolled log file in the first place."""
    agent = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    body = agent[agent.index("def _start_detached_job("):agent.index("def _start_detached_spawn(") + 5000]   # W1 / 11fj.6: its own two functions
    assert '"log":' in body and '"pid":' in body
    assert "def _detached_script_command(" in agent
