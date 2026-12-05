"""11bn — Docker is an optimisation, not a dependency.

2026-09-17: Rancher Desktop wedged and every container went with it -- service, runner, llm. The
four native services (host agent, image, music, TLS front) were fine, because they never depended
on the daemon. One Docker daemon was the whole product's single point of failure.

The pieces, in the order they have to be true:

  * install.py builds .venv-service and .venv-runner AT INSTALL TIME. A fallback that has to
    pip-install thirty packages while Docker is down is not a fallback, it is a second install.
  * start-stack.ps1's Start-NativeStack starts a native Ollama (if installed), the runner and
    the service from those venvs, on the same ports, with the env overrides that point them at
    each other and at data\\native -- and says NATIVE in every line so the degraded shape is
    never mistaken for the normal one. (11bq folded the separate launcher into start-stack.ps1:
    ONE command a human runs, whichever shape results.)
  * start-stack.ps1 falls back to it when the Docker ladder (11bm) fails, unless -NoNativeFallback;
    and -Native chooses it outright.

PowerShell does not run in this sandbox; the .ps1 tests pin structure.
"""
import io
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))

STACK = io.open(REPO / "scripts" / "start-stack.ps1", encoding="utf-8-sig").read()
# 11bq: the native launcher lives inside start-stack.ps1 now, between these two banners.
_NATIVE_START = STACK.index("# ====")
_NATIVE_END = STACK.index("end native shape")
NATIVE = STACK[_NATIVE_START:_NATIVE_END]
INSTALL = io.open(REPO / "scripts" / "install.py", encoding="utf-8").read()


def _code(text: str) -> str:
    return "\n".join(ln for ln in text.splitlines() if not ln.strip().startswith("#"))


# --------------------------------------------------------------------------- built before needed

def test_install_builds_the_native_venvs():
    assert "def install_native_fallback_venvs" in INSTALL
    assert '".venv-service"' in INSTALL and '".venv-runner"' in INSTALL


def test_install_builds_them_by_default_and_can_be_told_not_to():
    assert "--skip-native-fallback" in INSTALL
    assert "if not args.skip_native_fallback:" in INSTALL


def test_install_reports_whether_a_native_ollama_exists():
    assert "def native_ollama_path" in INSTALL
    assert "native ollama" in INSTALL


def test_native_ollama_lookup_checks_path_then_the_usual_install_dirs():
    import importlib.util
    spec = importlib.util.spec_from_file_location("openfist_install_11bn", REPO / "scripts" / "install.py")
    inst = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(inst)
    inst.shutil.which = lambda name: "/usr/local/bin/ollama" if name == "ollama" else None
    assert inst.native_ollama_path() == "/usr/local/bin/ollama"
    inst.shutil.which = lambda name: None
    assert inst.native_ollama_path() in ("", "/usr/local/bin/ollama", "/usr/bin/ollama")


# --------------------------------------------------------------------------- the native launcher

def test_the_native_launcher_builds_its_venvs_when_install_was_skipped():
    # 11bo: "you pulled and did not re-run the installer" is exactly the day the fallback is
    # needed. It builds the venvs itself -- once, out loud -- rather than refusing.
    code = _code(NATIVE)
    assert "function Ensure-NativeVenv" in code
    assert "function Find-BasePython" in code
    assert "-m venv $VenvDir" in code
    assert "pip install --quiet -r $Requirements" in code
    assert '[FAIL] native fallback is not installed' in code, "and it still refuses plainly when it cannot build them"


def test_find_base_python_rejects_the_store_alias():
    # The Microsoft Store alias answers to "python" and runs nothing (VEIN project, 2026-08).
    code = _code(NATIVE)
    assert "sys.version_info[0]" in code


def test_the_native_service_is_given_what_compose_would_have_mounted():
    code = _code(NATIVE)
    for key in ("OPENFIST_CAPABILITY_DIR", "OPENFIST_SKILL_PACK_DIR", "OPENFIST_MODEL_CATALOG", "OPENFIST_CAPABILITY_REPO_ROOT"):
        assert f'$serviceEnv["{key}"]' in code, key


def test_the_native_launcher_loads_dotenv_the_way_compose_would():
    assert "function Read-DotEnv" in NATIVE
    code = _code(NATIVE)
    assert "$dotenv = Read-DotEnv" in code


def test_the_native_service_is_pointed_at_native_ollama_and_native_runner():
    code = _code(NATIVE)
    assert '$serviceEnv["OPENFIST_LLM_API"] = $ollamaUrl' in code
    assert '$serviceEnv["OPENFIST_TOOL_RUNNER_URL"] = "http://127.0.0.1:$RunnerPort"' in code
    assert '$serviceEnv["OPENFIST_RUNTIME_MODE"] = "native"' in code
    assert '$serviceEnv["OPENFIST_ENV_FILE"]' in code
    assert '$serviceEnv["OPENFIST_MEMORY_DB"]' in code


def test_the_native_runner_gets_a_workspace_and_the_host_agent():
    code = _code(NATIVE)
    assert '$runnerEnv["WORKSPACE_ROOT"]' in code
    assert '$runnerEnv["OPENFIST_HOST_CONTROL_URL"] = "http://127.0.0.1:8091"' in code
    assert '$runnerEnv["OPENFIST_RUNTIME_MODE"] = "native"' in code


def test_the_native_launcher_binds_loopback_only():
    # Natively there is no compose network; the TLS front is what faces the LAN.
    code = _code(NATIVE)
    assert '$serviceEnv["OPENFIST_HOST"] = "127.0.0.1"' in code
    assert '$runnerEnv["RUNNER_HOST"] = "127.0.0.1"' in code


def test_the_native_launcher_says_native_out_loud():
    assert "NATIVE mode" in NATIVE
    assert "not in a sandbox" in NATIVE


def test_the_native_launcher_is_idempotent_per_service():
    code = _code(NATIVE)
    for port_var in ("$OllamaPort", "$RunnerPort", "$ServicePort"):
        assert f"already answering on :{port_var}" in code, port_var


def test_native_children_are_hidden_and_logged():
    code = _code(NATIVE)
    assert "-WindowStyle Hidden" in code
    assert "-RedirectStandardOutput" in code and "-RedirectStandardError" in code
    assert 'LogName "native-service"' in code and 'LogName "native-runner"' in code


# --------------------------------------------------------------------------- start-stack hands off

def test_start_stack_has_both_switches():
    assert "[switch]$Native," in STACK
    assert "[switch]$NoNativeFallback" in STACK


def test_native_switch_skips_docker_entirely():
    code = _code(STACK)
    start = code.index("if ($Native) {")
    block = code[start:start + 400]
    assert "Start-NativeStack" in block
    assert "exit 0" in block
    assert code.index("if ($Native) {") < code.index('Write-Host "[step] Validating Docker daemon availability..."')


def test_native_fallback_comes_before_the_rancher_restart_ladder():
    # 11bo: fail over FIRST. The first version ran three full daemon waits -- nine minutes --
    # before considering the native stack that takes thirty seconds to come up.
    code = _code(STACK)
    fallback = code.index('Start-NativeStack -Because "Docker daemon did not answer within')
    first_rung = code.index('Label "restart"')
    assert fallback < first_rung


def test_the_fallback_is_gated_only_on_not_fatal_and_not_refused():
    code = _code(STACK)
    assert "if (-not $startupCheck.Ready -and -not $startupCheck.Fatal -and -not $NoNativeFallback) {" in code


def test_the_fallback_still_starts_the_host_agent_first():
    code = _code(STACK)
    start = code.index("if (-not $startupCheck.Ready -and -not $startupCheck.Fatal -and -not $NoNativeFallback) {")
    tail = code[start:start + 900]
    assert tail.index("Ensure-HostControlAgent") < tail.index("Start-NativeStack")


def test_a_successful_fallback_stops_touching_docker_this_run():
    # compose coming up under a native :8080 would only collide; the run ends once native is up.
    code = _code(STACK)
    start = code.index('Start-NativeStack -Because "Docker daemon did not answer within')
    block = code[start:start + 600]
    assert "exit 0" in block
    assert "re-run this script to return to containers" in block


def test_the_restart_rungs_are_short():
    code = _code(STACK)
    assert "$rungTimeout = [Math]::Min(60, $DaemonTimeoutSeconds)" in code
    assert 'Wait-ForDockerDaemon -TimeoutSeconds $rungTimeout -Label "restart"' in code
    assert 'Wait-ForDockerDaemon -TimeoutSeconds $rungTimeout -Label "wsl-reset"' in code


def test_rdctl_stderr_is_not_mistaken_for_failure():
    # rdctl writes its "About to launch ..." INFO line to stderr. Merging streams under
    # ErrorActionPreference=Stop threw on every successful launch and printed "rdctl start failed".
    body = _code(STACK[STACK.index("function Restart-RancherEngine"):STACK.index("function Wait-ForDockerDaemon")])
    assert "2>&1" not in body
    assert '$ErrorActionPreference = "Continue"' in body
    # 11bv.1: success is still rdctl's EXIT CODE, never its stderr -- now read from the process
    # object, because rdctl runs detached (Invoke-RdctlDetached) so Rancher cannot hold our output.
    assert "Invoke-RdctlDetached" in body and "$code -ne 0" in body


def test_diagnostics_collection_cannot_be_emptied_by_a_stderr_line():
    body = _code(STACK[STACK.index("function Collect-RancherDiagnostics"):STACK.index("function Restart-RancherEngine")])
    assert '$ErrorActionPreference = "Continue"' in body
    assert "finally" in body


def test_the_fallback_is_labelled_as_a_fallback():
    assert '[fallback]' in STACK
    assert "Starting OpenFist in NATIVE mode (no containers)" in STACK


def test_ensure_host_control_agent_is_called_without_parameters_it_does_not_take():
    # StrictMode: a parameter the function does not declare is an error, not a no-op.
    for line in STACK.splitlines():
        if "Ensure-HostControlAgent" in line and "function" not in line:
            assert line.strip() == "Ensure-HostControlAgent", line


# --------------------------------------------------------------------------- the service side

def test_the_service_can_tell_which_shape_it_is_in():
    import openfist_main as mod
    assert callable(mod.runtime_mode)
    assert mod.runtime_mode() in ("container", "native")


# --------------------------------------------------------------------------- 11bq: redeployable

def test_the_native_launcher_records_what_it_starts():
    code = _code(NATIVE)
    assert "-PassThru" in code, "without the process object there is no pid to record"
    assert "Record-NativePid -Name $LogName -Process $proc -Exe $Exe" in code
    assert 'data\\native\\pids.json' in code


def test_the_native_launcher_stops_only_by_recorded_pid_never_by_image_name():
    code = _code(NATIVE)
    assert "Stop-Process -Id $entry.pid" in code
    assert "taskkill" not in code.lower()
    assert "Stop-Process -Name" not in code
    assert "Get-Process -Name" not in code and "Get-Process python" not in code


def test_a_reused_pid_is_not_stopped():
    code = _code(NATIVE)
    assert "$proc.Path -ne $entry.exe" in code
    assert "not stopping it" in code


def test_an_unrecorded_native_service_is_found_by_its_port_and_stopped_only_if_it_is_our_python():
    # The service desk-pc was running when 11bq shipped was started by the 11bo launcher and had
    # no record. "Reboot to redeploy" is a manual step; the listener on the port is the process,
    # provided it is the venv's python and not whatever else might be holding :8080.
    code = _code(NATIVE)
    assert "Get-NetTCPConnection -LocalPort $Port -State Listen" in code
    assert "$owner.Path -eq $Exe" in code
    assert "leaving it" in code
    for call in ('-Name "native-service"', '-Name "native-runner"'):
        for line in code.splitlines():
            if call in line:
                assert "-Port $" in line and "-Exe $" in line, line


def test_stopping_waits_for_the_port_to_free():
    code = _code(NATIVE)
    idx = code.index("function Stop-NativeChild")
    body = code[idx:idx + 2500]
    assert "Test-Http -Url $Url" in body and "Start-Sleep" in body


def test_start_stack_has_one_extra_switch_for_native_and_no_second_launcher():
    # 11bq: the user runs start-stack.ps1 and nothing else. -Restart forces a native restart;
    # a stale native build restarts without it. There is no start-native-stack.ps1 to know about.
    assert "[switch]$Restart" in STACK
    assert "[switch]$NoRestart" not in STACK
    assert not (REPO / "scripts" / "start-native-stack.ps1").exists()
    assert "start-native-stack" not in STACK
    assert "function Start-NativeStack" in STACK and "function Stop-NativeStack" in STACK


def test_a_stale_native_service_is_restarted_without_being_asked():
    code = _code(NATIVE)
    assert "function Test-NativeServiceStale" in code
    assert 'which-build.py") --url $Url' in code
    assert "$LASTEXITCODE -eq 1" in code
    assert "elseif (Test-NativeServiceStale -Python $servicePy -Url $serviceUrl)" in code
    assert "the running service is not the code in this checkout" in code


def test_restart_stops_service_and_runner_but_never_ollama():
    code = _code(NATIVE)
    assert 'Stop-NativeChild -Name "native-service"' in code
    assert 'Stop-NativeChild -Name "native-runner"' in code
    assert 'Stop-NativeChild -Name "native-ollama"' not in code


def test_the_restart_decision_comes_before_the_idempotence_checks():
    code = _code(NATIVE)
    assert code.index("if ($Restart)") < code.index("runner already answering")
    assert code.index("if ($Restart)") < code.index("service already answering")


def test_stopping_native_does_not_need_the_venvs():
    # Stop-NativeStack derives the venv python paths itself; it never builds anything.
    code = _code(STACK)
    idx = code.index("function Stop-NativeStack")
    body = code[idx:code.index("function Start-NativeStack")]
    assert "Ensure-NativeVenv" not in body and "Find-BasePython" not in body


def test_start_stack_hands_the_ports_back_before_compose_up():
    # Unconditional and quiet: with no pid record (a service started before 11bq) the port path
    # still applies, and a docker-proxy holding :8080 on a normal day is not worth a warning.
    code = _code(STACK)
    stop = code.index("if (Stop-NativeStack -Quiet)")
    assert stop < code.index("$success = Invoke-ComposeUp")
    assert "-Quiet:$Quiet" in code


def test_stop_stack_stops_both_shapes_native_first():
    stop = _code(io.open(REPO / "scripts" / "stop-stack.ps1", encoding="utf-8-sig").read())
    native = stop.index('Stop-NativeChild -Name "native-service"')
    assert native < stop.index("compose") or native < stop.index("docker compose")
    assert "Get-NetTCPConnection -LocalPort $Port -State Listen" in stop
    assert "$owner.Path -eq $Exe" in stop
    assert "taskkill" not in stop.lower() and "Stop-Process -Name" not in stop
    assert "the native stack is what was running, and it is stopped" in stop


def test_which_build_stale_exit_is_read_under_continue_preference():
    # A python that prints to stderr under Stop would throw before $LASTEXITCODE is read (11bo).
    code = _code(NATIVE)
    idx = code.index("function Test-NativeServiceStale")
    assert '$ErrorActionPreference = "Continue"' in code[idx:idx + 600]


def test_native_state_dir_is_never_committed():
    ignore = io.open(REPO / ".gitignore", encoding="utf-8").read().splitlines()
    assert "data/" in ignore
