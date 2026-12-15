"""REQUIREMENTS.md section 11q: the install location is not fixed, and moving it is one command.

Stated 2026-09-07: "I want openfist fully migrated from C:\\work\\openfist to d:\\openfist."
The structural guarantee here is the first test: no tracked source may spell the install path.
Everything else derives its root from where it runs, and the installer re-registers the
supervised tasks from wherever it is run.
"""
from __future__ import annotations

import ast
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("openfist_install_reloc", REPO / "scripts" / "install.py")
assert SPEC and SPEC.loader
install = importlib.util.module_from_spec(SPEC)
sys.modules["openfist_install_reloc"] = install
SPEC.loader.exec_module(install)

# The old path, in every spelling a Windows/WSL/PowerShell/JSON file could use.
OLD_PATH = re.compile(r"(?i)c:[\\/]+share[\\/]+scripts[\\/]+openfist")

SOURCE_GLOBS = (
    "openfist-service/*.py", "openfist-service/static/*.js", "openfist-service/static/*.html",
    "host-control-agent/*.py", "openfist-runner/*.py", "openfist-voice/*.py", "image-backend/*.py",
    "scripts/*.py", "scripts/*.ps1", "scripts/*.sh", "*.ps1", "*.sh", "*.yml", "*.yaml",
    "**/Dockerfile", "tls/Caddyfile", ".env.example", "capabilities/*.json",
)

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = SOURCE_GLOBS


def tracked_sources() -> list[Path]:
    files: list[Path] = []
    for pattern in SOURCE_GLOBS:
        for path in REPO.glob(pattern):
            if any(part in (".venv", ".venv-image", ".venv-host", "vendor", "node_modules", "native")
                   for part in path.relative_to(REPO).parts):
                continue
            if path.name.endswith(".bak") or ".bak-" in path.name:
                continue
            if path.name.startswith("_"):   # root-level `_*` scaffolding is gitignored, never shipped
                continue
            if path.is_file():
                files.append(path)
    assert files, "the glob list found nothing -- the test is looking in the wrong place"
    return files


# --------------------------------------------------------------------------- the guarantee

def test_no_source_spells_the_install_path():
    hits = []
    for path in tracked_sources():
        text = path.read_text(encoding="utf-8", errors="replace")
        for i, line in enumerate(text.splitlines(), 1):
            if OLD_PATH.search(line):
                hits.append(f"{path.relative_to(REPO)}:{i}: {line.strip()[:100]}")
    assert not hits, "the install path is not part of the design (11q):\n" + "\n".join(hits)


def test_scripts_derive_their_root_from_their_own_location():
    for name in ("start-host-control.ps1", "install-services.ps1", "start-tls-front.ps1", "move-install.ps1"):
        text = (REPO / "scripts" / name).read_text(encoding="utf-8")
        assert "MyInvocation.MyCommand.Path" in text or "$PSScriptRoot" in text, name
    assert "Path(__file__).resolve().parent.parent" in (REPO / "scripts" / "install.py").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- host agent

AGENT_SRC = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")


def test_host_agent_reports_its_root_and_runs_scripts_there_by_default():
    assert '"repo_root": str(_repo_root())' in AGENT_SRC, "/health must report where the agent runs from"
    assert 'or str(_repo_root())' in AGENT_SRC, "run_script with no cwd runs at the install root, so callers never spell it"


def test_host_agent_allowed_paths_always_include_its_own_root():
    tree = ast.parse(AGENT_SRC)
    assign = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.AnnAssign) and getattr(n.target, "id", "") == "HOST_ALLOWED_ABSOLUTE_PATHS")
    src = ast.get_source_segment(AGENT_SRC, assign.value) or ""
    assert "_INSTALL_ROOT" in src, "a moved install must still be allowed to write its own workspace"


def test_start_script_default_allowed_paths_use_the_root_not_a_drive_letter():
    text = (REPO / "scripts" / "start-host-control.ps1").read_text(encoding="utf-8")
    block = text[text.index("$defaultPaths = @("):]
    block = block[:block.index(")")]
    assert "$rootDir" in block
    assert not re.search(r'"[A-Za-z]:\\', block), "no literal drive path in the default allow-list"


# --------------------------------------------------------------------------- the service

SERVICE_SRC = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")


def test_service_capability_installer_uses_relative_paths_only():
    start = SERVICE_SRC.index("async def install_capability(")
    end = SERVICE_SRC.index("async def install_capability_status(")
    body = SERVICE_SRC[start:end]
    assert not re.search(r"[A-Za-z]:\\\\", body), "the service must not know where the host install lives"
    assert "cd /d" not in body


# --------------------------------------------------------------------------- the installer

def test_installer_supervises_before_starting_anything_itself():
    src = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")
    main = src[src.index("def main("):]
    assert main.index("supervise_native_services(") < main.index("install_stack("), \
        "tasks are re-registered from this directory before the stack and the front start"
    assert main.index("supervise_native_services(") < main.index("install_host_agent(")
    agent = src[src.index("def install_host_agent("):src.index("def install_image_backend(")]
    assert agent.index("if supervised:") < agent.index("free_port(port)"), \
        "a supervised agent is never killed and replaced by an unsupervised child"


def test_native_tasks_point_here_flags_another_directory(monkeypatch):
    monkeypatch.setattr(install, "IS_WINDOWS", True)
    old = str(install.REPO) + ".moved"
    monkeypatch.setattr(install, "native_task_script_paths",
                        lambda: {"OpenFist Host Control": old + "\\scripts\\start-host-control.ps1"})
    ok, why = install.native_tasks_point_here()
    assert ok is False and "another directory" in why


def test_native_tasks_point_here_accepts_this_directory(monkeypatch):
    monkeypatch.setattr(install, "IS_WINDOWS", True)
    here = str(install.REPO)
    monkeypatch.setattr(install, "native_task_script_paths",
                        lambda: {"OpenFist Host Control": here + "\\scripts\\start-host-control.ps1",
                                 "OpenFist TLS Front": here + "\\scripts\\start-tls-front.ps1"})
    ok, why = install.native_tasks_point_here()
    assert ok is True and "2 tasks" in why


def test_native_tasks_point_here_with_nothing_registered(monkeypatch):
    monkeypatch.setattr(install, "IS_WINDOWS", True)
    monkeypatch.setattr(install, "native_task_script_paths", lambda: {})
    ok, why = install.native_tasks_point_here()
    assert ok is False and "no supervised" in why


def test_supervise_is_not_attempted_off_windows(monkeypatch):
    monkeypatch.setattr(install, "IS_WINDOWS", False)
    report = install.Report()
    assert install.supervise_native_services(report, start=True) is False


def test_supervise_without_elevation_reports_rather_than_pretends(monkeypatch):
    monkeypatch.setattr(install, "IS_WINDOWS", True)
    monkeypatch.setattr(install, "windows_is_elevated", lambda: False)
    monkeypatch.setattr(install, "native_tasks_point_here", lambda: (False, "registered against another directory: x"))
    report = install.Report()
    assert install.supervise_native_services(report, start=True) is False
    entry = [e for e in report.rows if e[0] == "supervision"][0]
    assert entry[1] == install.Report.WARN and "elevated" in entry[2]


# --------------------------------------------------------------------------- the move script

MOVE = (REPO / "scripts" / "move-install.ps1").read_text(encoding="utf-8")


def test_move_script_keeps_volumes_and_never_deletes():
    down_lines = [l for l in MOVE.splitlines() if "compose" in l and " down" in l and not l.strip().startswith("#")]
    assert down_lines, "the stack is taken down so the containers are recreated with the new bind mounts"
    assert all(" -v" not in l and "--volumes" not in l for l in down_lines), "down without -v: the models stay"
    assert "Remove-Item" not in MOVE, "the old directory is renamed, never deleted"
    assert "Rename-Item" in MOVE and ".moved-" in MOVE


def test_move_script_refuses_a_renamed_target_because_of_the_compose_project_name():
    assert "Split-Path -Leaf $to" in MOVE and "compose project" in MOVE


def test_move_script_reinstalls_from_the_new_directory_and_proves_the_agent_moved():
    assert "Push-Location $to" in MOVE
    assert "scripts\\install.py" in MOVE
    assert "repo_root" in MOVE, "the proof is the agent's own /health saying where it runs from"


def test_move_script_parses_as_powershell():
    pwsh = None
    for candidate in ("pwsh", "powershell"):
        try:
            subprocess.run([candidate, "-NoProfile", "-Command", "exit 0"], capture_output=True, timeout=20, check=True)
            pwsh = candidate
            break
        except Exception:  # pylint: disable=broad-except
            continue
    if pwsh is None:
        pytest.skip("no PowerShell here")
    check = ("$t=$null;$e=$null;[System.Management.Automation.Language.Parser]::ParseFile('"
             + str(REPO / "scripts" / "move-install.ps1").replace("'", "''")
             + "',[ref]$t,[ref]$e)|Out-Null; if($e.Count){$e|ForEach-Object{$_.Message}; exit 1}")
    done = subprocess.run([pwsh, "-NoProfile", "-Command", check], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr


# --------------------------------------------------------------------------- start-stack self-heals (2026-09-07)
# Stated: "Is this how we start OpenFist? ... should it be in start-stack.ps1?" -- start-stack.ps1
# is the single entry point; if the supervised tasks are not registered it registers them (when
# elevated) instead of falling back to a hidden child that dies with the window.

def test_start_stack_registers_the_services_when_missing():
    text = (REPO / "scripts" / "start-stack.ps1").read_text(encoding="utf-8")
    block = text[text.index("Start-HostControlAgentInBackground"):]
    assert "install-services.ps1" in block, "start-stack registers the tasks itself"
    assert "IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)" in block
    assert "not elevated" in block, "and says so plainly when it cannot"
