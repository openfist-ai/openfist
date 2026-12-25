"""The daily 2:00 task runs start-stack.ps1 with its output sent to a file (`*>`). Docker's normal progress on stderr ended
it there at "Building images", exit 1 (found 2026-12-24); and a full start at that hour would recreate the containers under
OpenFist's own night. The functions under test are cut from the script itself and run by Windows PowerShell against a fake
docker."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "start-stack.ps1"
TEXT = SCRIPT.read_text(encoding="utf-8")
POWERSHELL = shutil.which("powershell.exe") if os.name == "nt" else None
needs_windows = pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell")


def function(name: str) -> str:
    return re.search(r"^function " + re.escape(name) + r" \{\n.*?^\}\n", TEXT, re.S | re.M).group(0)


def run(tmp_path, body: str, docker_exit: int = 0, env_file: str = ""):
    """Run `body` the way the task does: under Stop, every stream redirected to a file. -> (exit code, the log)."""
    (tmp_path / "docker.cmd").write_text(
        "@echo off\necho %*>>\"%~dp0calls.txt\"\necho a line on stdout\necho #1 progress on stderr 1>&2\necho. 1>&2\n"
        f"echo #2 more progress 1>&2\nexit /b {docker_exit}\n", encoding="ascii")
    (tmp_path / ".env").write_text(env_file, encoding="ascii")
    names = ("Get-EnvValueFromFile", "Invoke-Compose", "Test-NightWindow", "Invoke-ComposeBuild", "Invoke-ComposeUp")
    (tmp_path / "part.ps1").write_text(
        "Set-StrictMode -Version Latest\n$ErrorActionPreference = 'Stop'\n"
        f"$rootDir = '{tmp_path}'\n$composeMode = 'plugin'\n"
        "function Get-Command { param($Name, $ErrorAction) $null }\n"     # no docker-compose to retry with
        + "\n".join(function(n) for n in names) + "\n" + body + "\n", encoding="ascii")
    log = tmp_path / "part.log"
    env = dict(os.environ, PATH=f"{tmp_path};{os.environ['PATH']}")
    done = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
                           f"& '{tmp_path / 'part.ps1'}' *> '{log}'"], env=env, capture_output=True, timeout=60)
    raw = log.read_bytes()
    return done.returncode, raw.decode("utf-16" if raw[:2] == b"\xff\xfe" else "utf-8-sig", "replace")


@needs_windows
def test_progress_on_stderr_does_not_end_the_start(tmp_path):
    code, log = run(tmp_path, """
$ok = Invoke-ComposeBuild -FileArgs @('-f', 'docker-compose.yml') -BuildArgs @('build', '--progress=plain')
Write-Host "build: $ok, $($ok.GetType().Name)"
$ok = Invoke-ComposeUp -FileArgs @('-f', 'docker-compose.yml') -UpArgs @('up', '-d')
Write-Host "up: $ok, $($ok.GetType().Name)"
Write-Host "after: $ErrorActionPreference" """)
    assert code == 0, log
    assert "build: True, Boolean" in log and "up: True, Boolean" in log and "after: Stop" in log
    assert "#1 progress on stderr" in log and "#2 more progress" in log and "a line on stdout" in log
    assert "NativeCommandError" not in log and "RemoteException" not in log
    calls = (tmp_path / "calls.txt").read_text().splitlines()
    assert [c.strip() for c in calls] == ["compose -f docker-compose.yml build --progress=plain",
                                          "compose -f docker-compose.yml up -d"]


@needs_windows
def test_a_failed_build_or_start_is_a_failure_even_when_docker_printed_something(tmp_path):
    code, log = run(tmp_path, """
if (-not (Invoke-ComposeBuild -FileArgs @('-f', 'x') -BuildArgs @('build'))) { Write-Host 'the build failed' }
if (-not (Invoke-ComposeUp -FileArgs @('-f', 'x') -UpArgs @('up'))) { Write-Host 'the start failed' }""", docker_exit=17)
    assert code == 0 and "the build failed" in log and "the start failed" in log, log


@needs_windows
@pytest.mark.parametrize("env_file, inside, outside", [
    ("", ["01:30", "02:00", "06:29"], ["01:29", "06:30", "14:00"]),
    ("OPENFIST_QUEUE_QUIET_HOURS=22:00-05:00", ["23:00", "02:00"], ["05:00", "21:59"]),
    ("OPENFIST_QUEUE_QUIET_HOURS=off", [], ["02:00"]),
    ("OPENFIST_QUEUE_QUIET_HOURS=whenever", ["02:00"], ["12:00"]),
])
def test_the_night_window_is_the_queues(tmp_path, env_file, inside, outside):
    body = "\n".join(f"Write-Host \"{t} $(Test-NightWindow -Now ([datetime]'2026-12-25 {t}'))\"" for t in inside + outside)
    code, log = run(tmp_path, body, env_file=env_file)
    assert code == 0, log
    assert [line.strip() for line in log.splitlines() if line.strip()] == \
        [f"{t} True" for t in inside] + [f"{t} False" for t in outside]


def test_the_default_window_is_the_queues_default():
    queue = (SCRIPT.parent.parent / "host-control-agent" / "queue_runs.py").read_text(encoding="utf-8")
    default = re.search(r'DEFAULT_QUIET = "([^"]+)"', queue).group(1)
    assert function("Test-NightWindow").count(f'"{default}"') == 2


def test_a_start_in_the_night_neither_builds_nor_recreates():
    night = TEXT[TEXT.index("$nightStart = (Test-NightWindow) -and -not $Restart"):]
    branch, rest = night.split("} else {", 1)
    assert '"up", "-d", "--no-recreate"' in branch and "Invoke-ComposeBuild" not in branch
    assert "force-recreate" not in branch and "remove-orphans" not in branch
    assert rest.lstrip().startswith("# Build images first") and "Invoke-ComposeBuild" in rest[:300]


def test_compose_builds_and_starts_only_through_the_one_wrapper():
    raw = [line.strip() for line in TEXT.splitlines()
           if re.search(r"docker(-| )compose @FileArgs", line) and " restart 2>&1 " not in line]
    assert raw == []
