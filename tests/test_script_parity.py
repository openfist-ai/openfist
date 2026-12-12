"""11bq -- start-stack.sh / stop-stack.sh behave like start-stack.ps1 / stop-stack.ps1.

Alex, 2026-09-17: "a reminder on a need for script parity, we need the mac/linux equivalent
of start-stack.sh to behave like start-stack.ps1." A reminder is an audit; this is the net.
Every behaviour the .ps1 gained (11bm-11bq) is listed once, with the marker that proves it in
each script, so a switch or a step added to one side without the other goes red -- and the
switches themselves are held equal by name, so a new [switch] in the .ps1 needs its --flag.

bash is available on the Windows box (Git Bash) and on Mac/Linux; the scripts are also parsed
with `bash -n` whenever it is.
"""
import io
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"

START_PS1 = io.open(SCRIPTS / "start-stack.ps1", encoding="utf-8-sig").read()
START_SH = io.open(SCRIPTS / "start-stack.sh", encoding="utf-8").read()
STOP_PS1 = io.open(SCRIPTS / "stop-stack.ps1", encoding="utf-8-sig").read()
STOP_SH = io.open(SCRIPTS / "stop-stack.sh", encoding="utf-8").read()


def _code(text: str) -> str:
    return "\n".join(ln for ln in text.splitlines() if not ln.strip().startswith("#"))


# --------------------------------------------------------------------------- the switches match

# Every [switch] the .ps1 accepts, and how the .sh spells it (a --flag and/or an env knob).
SWITCHES = {
    "Native": ("--native", "OPENFIST_NATIVE"),
    "NoNativeFallback": ("--no-native-fallback", "OPENFIST_NO_NATIVE_FALLBACK"),
    "Restart": ("--restart", "OPENFIST_RESTART"),
    "NoAutoStart": (None, "OPENFIST_NO_AUTO_START"),
    "InstallHostControlDeps": (None, None),   # Windows-only: the .sh installs deps itself
}


def test_every_ps1_switch_is_in_the_parity_table():
    # Only the script's own param block counts -- inner functions have switches of their own.
    param_block = START_PS1[:START_PS1.index("\n)")]
    declared = set(re.findall(r"\[switch\]\$(\w+)", param_block))
    assert declared == set(SWITCHES), f"switches changed on one side: {declared ^ set(SWITCHES)}"


def test_every_switch_has_its_shell_spelling():
    for name, (flag, env) in SWITCHES.items():
        if flag:
            assert f"{flag})" in START_SH, f"start-stack.sh has no {flag} for -{name}"
        if env:
            assert env in START_SH, f"start-stack.sh has no {env} knob for -{name}"


def test_the_ps1_timeouts_are_the_sh_defaults():
    ps1 = re.search(r"\[int\]\$DaemonTimeoutSeconds = (\d+)", START_PS1).group(1)
    sh = re.search(r'OPENFIST_DAEMON_TIMEOUT_SECONDS="\$\{OPENFIST_DAEMON_TIMEOUT_SECONDS:-(\d+)\}"', START_SH).group(1)
    assert ps1 == sh, f"daemon wait differs: ps1 {ps1}s, sh {sh}s"


# --------------------------------------------------------------------------- the steps match

# One row per behaviour; the marker is what proves the step exists on each side.
STEPS = [
    ("native shape lives inside the one start script", "function Start-NativeStack", "start_native_stack()"),
    ("native shape can be stopped from the start script", "function Stop-NativeStack", "stop_native_stack()"),
    ("the launcher builds missing venvs itself (11bo)", "function Ensure-NativeVenv", "ensure_native_venv()"),
    ("the Store alias / python2 is rejected", "function Find-BasePython", "find_base_python()"),
    ("a venv's base walks the one ladder after the pointer (PU5 part 3)", "choose --no-heal 2>$null", "choose --no-heal 2>/dev/null"),
    ("children are recorded when started", "Record-NativePid", "record_native_pid"),
    ("a stale native build restarts on its own", "function Test-NativeServiceStale", "native_service_stale()"),
    ("staleness is which-build's verdict, exit 1", "which-build.py", "which-build.py"),
    ("an unrecorded service is found by its listening port", "Get-NetTCPConnection -LocalPort", "port_listener_pid"),
    ("only our venv's python is ever stopped", "$owner.Path -eq $Exe", '"${args}" == "${exe}"*'),
    ("a reused pid is not stopped", "not stopping it", "not stopping it"),
    ("compose up hands the ports back first", "if (Stop-NativeStack -Quiet)", "if stop_native_stack; then"),
    ("-Native skips Docker entirely", 'Start-NativeStack -Because "-Native was requested"', 'start_native_stack "--native was requested"'),
    ("a failed daemon falls back to native unless refused", "NoNativeFallback", "OPENFIST_NO_NATIVE_FALLBACK"),
    ("the service is told which shape it is", 'OPENFIST_RUNTIME_MODE"] = "native"', "OPENFIST_RUNTIME_MODE=native"),
    ("native memory lives in data/native", "openfist.db", "data/native/openfist.db"),
    ("the native service gets what compose would have mounted", "OPENFIST_SKILL_PACK_DIR", "OPENFIST_SKILL_PACK_DIR"),
    (".env is read the way compose would", "function Read-DotEnv", "read_dotenv_pairs()"),
    ("the degraded shape is named out loud", "NATIVE mode", "NATIVE mode"),
    ("the one command ends with which-build's verdict, both shapes", "Report-BuildVerdict", "report_build_verdict"),
    # 2026-09-24: rdctl launches Rancher Desktop, which lives on holding whatever output rdctl had.
    ("rdctl never gets our own output (Rancher would hold it open)", "function Invoke-RdctlDetached",
     "--no-modal-dialogs >/dev/null 2>&1"),
    # 2026-09-27: every container healthy, the service unable to reach the runner. Checked from inside, both shapes.
    ("the container mesh is verified from inside the service (11cf.2)", "function Test-ContainerMesh", "test_container_mesh()"),
    ("a dead mesh climbs the rungs: containers, then the engine", "function Ensure-ContainerMesh", "ensure_container_mesh()"),
    # 2026-10-01: the stack's own chat server needs a registration token; an upgrade gets one here, never by hand (11cw).
    ("stack secrets the installer would have made are generated on an upgrade (11cw)", "function Ensure-StackSecrets", "ensure_stack_secrets()"),
    ("every start adds the settings a newer build knows about (11ft)", "function Ensure-EnvSettings", "ensure_env_settings()"),
    # 2026-12-11, 10bc PU3 part 2b: a venv built here is on OpenFist's own interpreter and reads the host lock of its minor
    ("the fallback venv's base is OpenFist's own interpreter first", "print(sys._base_executable)", "print(sys._base_executable)"),
    ("the fallback venvs read the lock of their Python's minor", "function Get-LockArgs", "lock_for()"),
]


def test_env_settings_and_secrets_run_before_the_native_branch_on_both_sides():
    # 11ft: a native start (no Docker) must get the new settings and the secrets too, so both run before the branch.
    ps1, sh = _code(START_PS1), _code(START_SH)
    native_ps1 = ps1.index("if ($Native) {")
    native_sh = sh.index('if is_truthy_flag "${OPENFIST_NATIVE}"; then')
    for marker in ("\nEnsure-EnvSettings\n", "\nEnsure-StackSecrets\n"):
        assert ps1.index(marker) < native_ps1, f"start-stack.ps1 calls {marker.strip()} after the -Native branch"
    for marker in ("\nensure_env_settings\n", "\nensure_stack_secrets\n"):
        assert sh.index(marker) < native_sh, f"start-stack.sh calls {marker.strip()} after the --native branch"


def test_the_verdict_is_printed_on_both_the_container_and_native_paths():
    for text, marker in ((START_PS1, "Report-BuildVerdict"), (START_SH, "report_build_verdict")):
        calls = [m.start() for m in re.finditer(r"^\s*" + marker + r"\s*$", text, re.M)]
        assert len(calls) == 2, f"{marker} should be called at the end of both paths, found {len(calls)}"


@pytest.mark.parametrize("what,ps1_marker,sh_marker", STEPS, ids=[s[0] for s in STEPS])
def test_start_step_exists_on_both_sides(what, ps1_marker, sh_marker):
    assert ps1_marker in START_PS1, f"start-stack.ps1 lost: {what}"
    assert sh_marker in START_SH, f"start-stack.sh is missing: {what}"


STOP_STEPS = [
    ("native is stopped first", 'Stop-NativeChild -Name "native-service"', 'stop_native_child "native-service"'),
    ("never by image/process name", "Stop-Process -Id", "kill "),
    ("only our venv's python", "$owner.Path -eq $Exe", '"${args}" == "${exe}"*'),
    ("Docker down + native stopped is a clean exit", "it is stopped", "it is stopped"),
]


@pytest.mark.parametrize("what,ps1_marker,sh_marker", STOP_STEPS, ids=[s[0] for s in STOP_STEPS])
def test_stop_step_exists_on_both_sides(what, ps1_marker, sh_marker):
    assert ps1_marker in STOP_PS1, f"stop-stack.ps1 lost: {what}"
    assert sh_marker in STOP_SH, f"stop-stack.sh is missing: {what}"


def test_neither_side_ever_kills_by_name():
    for name, text in (("start-stack.ps1", START_PS1), ("start-stack.sh", START_SH),
                       ("stop-stack.ps1", STOP_PS1), ("stop-stack.sh", STOP_SH)):
        code = _code(text).lower()
        for bad in ("taskkill", "stop-process -name", "pkill", "killall"):
            assert bad not in code, f"{name} uses {bad}"


def test_native_comes_before_compose_in_the_sh_too():
    code = _code(START_SH)
    assert code.index("start_native_stack ") < code.index("run_compose_up ")
    assert code.index("if stop_native_stack; then") < code.index('if ! run_compose_up "${COMPOSE_FILE_ARGS[@]}"')


def test_stop_sh_stops_native_before_touching_docker():
    code = _code(STOP_SH)
    assert code.index('stop_native_child "native-service"') < code.index("docker compose")


# --------------------------------------------------------------------------- bash 3.2 (macOS)

def test_the_sh_scripts_stay_bash_3_2_clean():
    # macOS ships bash 3.2: no mapfile/readarray, no associative arrays, no ${var,,}.
    for name, text in (("start-stack.sh", START_SH), ("stop-stack.sh", STOP_SH)):
        code = _code(text)
        for bad in ("mapfile", "readarray", "declare -A", "local -A"):
            assert bad not in code, f"{name} uses {bad}, which macOS's bash 3.2 lacks"


def test_start_sh_does_not_capture_a_background_child_through_a_pipe():
    # `pid="$(... & echo $!)"` hangs: the substitution waits for the child's stdout to close.
    assert re.search(r'\$\(.*nohup.*&\s*echo \$!\)', START_SH) is None
    assert "pid=$!" in START_SH


def _real_bash():
    """A bash that can run scripts. On Windows, `bash` on PATH is often WSL's relay
    (System32\\bash.exe), which fails with "execvpe(/bin/bash) failed" when the default distro
    is Rancher's -- that is not a bash, so prefer Git Bash and prove whichever we find works."""
    candidates = [
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files\Git\usr\bin\bash.exe",
        shutil.which("bash"),
    ]
    for candidate in candidates:
        if not candidate or not Path(candidate).exists():
            continue
        try:
            probe = subprocess.run([candidate, "-c", "echo ok"], capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0 and probe.stdout.strip() == "ok":
            return candidate
    return None


BASH = _real_bash()


@pytest.mark.skipif(BASH is None, reason="no working bash on this box")
@pytest.mark.parametrize("script", ["start-stack.sh", "stop-stack.sh", "start-host-control.sh", "dev-stack.sh"])
def test_the_sh_scripts_parse(script):
    # git keeps them LF (.gitattributes); a Windows checkout may show CRLF, so parse the LF form.
    body = io.open(SCRIPTS / script, encoding="utf-8", newline="").read().replace("\r\n", "\n")
    proc = subprocess.run([BASH, "-n"], input=body, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr


def test_every_rdctl_start_in_the_ps1_goes_through_the_detached_launcher():
    # `& $rdctlPath start` hands rdctl this script's stdout; the Rancher Desktop it launches keeps it
    # open forever, so anything piping start-stack -- the detached deploy log, Tee-Object -- and
    # `& rdctl start | Out-Null` itself never return (2026-09-24: a deploy sat 10+ minutes).
    code = _code(START_PS1)
    assert re.search(r"&\s*\$rdctlpath\s+start", code, re.I) is None
    launcher = code[code.index("function Invoke-RdctlDetached"):code.index("function Restart-RancherEngine")]
    assert "-RedirectStandardOutput" in launcher and "WaitForExit(" in launcher
    assert "$null = $proc.Handle" in launcher      # Windows PowerShell's ExitCode needs the handle


# --------------------------------------------------------------------------- the host agent's launchers (W2.0)
HC_PS1 = io.open(SCRIPTS / "start-host-control.ps1", encoding="utf-8-sig").read()
HC_SH = io.open(SCRIPTS / "start-host-control.sh", encoding="utf-8").read()
HC_SWITCHES = {"InstallDeps": "--install-deps", "Staging": "--staging", "Background": None}   # -Background: Windows-only detach


def test_the_host_agent_launchers_take_the_same_switches():
    param_block = HC_PS1[:HC_PS1.index("\n)")]
    declared = set(re.findall(r"\[switch\]\$(\w+)", param_block))
    assert declared == set(HC_SWITCHES), f"start-host-control switches changed on one side: {declared ^ set(HC_SWITCHES)}"
    for name, flag in HC_SWITCHES.items():
        if flag:
            assert f"{flag})" in HC_SH, f"start-host-control.sh has no {flag} for -{name}"


def test_staging_is_the_same_second_agent_on_both_sides():
    """W2.0: port 8092, its own jobs folder, no beacon, no address note -- on Windows and on Mac/Linux alike."""
    for text in (HC_PS1, HC_SH):
        for marker in ("8092", "OPENFIST_HOST_JOBS_DIR", "OPENFIST_HOST_SYNC_DIR", "OPENFIST_HOST_ADDRESS_NOTE", "OPENFIST_FLEET_ADVERTISE"):
            assert marker in text, marker
