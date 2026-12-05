"""11bm — a wedged Rancher Desktop is restarted, not reported.

2026-09-17, on desk-pc:

    [warn] Docker daemon is not reachable. Attempting to start Rancher Desktop...
    Status: no changes necessary.
    [startup] Docker daemon not ready yet (0s/180s)...
    ... (173s/180s)...
    [diag] Rancher Desktop process is running (PID: 4860, 6544, 7452).
    [diag] Last docker probe output: ... open //./pipe/docker_engine: The system cannot find the file specified.
    [next] Open Rancher Desktop GUI once and ensure setup/permissions dialogs are completed.

`rdctl start` said "no changes necessary" -- Rancher BELIEVED it was up -- while the docker_engine
pipe never appeared. That is a wedged engine (its GUI processes alive, moby not serving), the
usual aftermath of a Windows or WSL update. The script had every fact it needed to know that, and
its answer was three minutes of waiting followed by an instruction to go and click on a window.
REQUIREMENTS.md section 11: no manual steps, ever.

So the script climbs a ladder before giving up: `rdctl shutdown` + `start`, then `wsl --shutdown`
+ `start`, each followed by the same wait -- and when it does give up, it copies the Rancher
Desktop logs and WSL state into the repo's gitignored _diag\\ folder, so the next step is reading
the reason rather than guessing at it.

PowerShell does not run in this sandbox, so these pin the script's structure.
"""
import io
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = io.open(REPO / "scripts" / "start-stack.ps1", encoding="utf-8-sig").read()


def _uncommented(text: str) -> str:
    return "\n".join(ln for ln in text.splitlines() if not ln.strip().startswith("#"))


def _daemon_section() -> str:
    start = SCRIPT.index('Write-Host "[step] Waiting for Rancher Desktop Docker daemon to become ready..."')
    end = SCRIPT.index("Docker daemon is still unavailable after three attempts", start)
    return _uncommented(SCRIPT[start:end])


# --------------------------------------------------------------------------- the ladder

def test_a_wedged_rancher_is_restarted_before_the_script_gives_up():
    section = _daemon_section()
    assert "Restart-RancherEngine -RdctlPath $rdctlPath" in section
    assert 'Wait-ForDockerDaemon -TimeoutSeconds $rungTimeout -Label "restart"' in section


def test_the_second_rung_resets_wsl():
    section = _daemon_section()
    assert "Restart-RancherEngine -RdctlPath $rdctlPath -ResetWsl" in section
    assert 'Label "wsl-reset"' in section
    body = _uncommented(SCRIPT[SCRIPT.index("function Restart-RancherEngine"):SCRIPT.index("function Wait-ForDockerDaemon")])
    assert "wsl.exe --shutdown" in body


def test_the_rungs_are_in_order_gentle_first():
    section = _daemon_section()
    assert section.index('Label "restart"') < section.index('Label "wsl-reset"')


def test_a_permission_denied_pipe_is_not_restarted_through():
    # A pipe that exists but refuses this shell is a different problem with its own guidance;
    # restarting Rancher over it would destroy a working engine to fix an ACL.
    section = _daemon_section()
    for line in section.splitlines():
        if "Restart-RancherEngine" in line and "function" not in line:
            continue
        if "Restart-RancherEngine -RdctlPath" in line:
            pass
    guards = re.findall(r"if \(-not \$startupCheck\.Ready -and -not \$startupCheck\.Fatal -and \$rdctlPath\)", section)
    assert len(guards) == 2, "both rungs must be gated on not-Fatal"


def test_the_restart_uses_the_same_engine_flags_as_the_first_start():
    # 11bv.1: one argument array, used by both starts -- the flags cannot drift apart any more.
    body = SCRIPT[SCRIPT.index("function Restart-RancherEngine"):SCRIPT.index("function Wait-ForDockerDaemon")]
    assert "$script:RdctlStartArgs" in body
    first_start = SCRIPT[SCRIPT.index("Attempting to start Rancher Desktop"):]
    assert "$script:RdctlStartArgs" in first_start[:first_start.index("Try-UseRancherDesktopContext")]
    decl = SCRIPT[SCRIPT.index("$script:RdctlStartArgs = @("):SCRIPT.index("function Invoke-RdctlDetached")]
    for flag in ("--container-engine.name=moby", "--kubernetes.enabled=false", "--no-modal-dialogs"):
        assert flag in decl


# --------------------------------------------------------------------------- the evidence

def test_giving_up_copies_the_rancher_logs_where_they_can_be_read():
    section = _daemon_section()
    assert "Collect-RancherDiagnostics" in section
    body = _uncommented(SCRIPT[SCRIPT.index("function Collect-RancherDiagnostics"):SCRIPT.index("function Restart-RancherEngine")])
    assert 'rancher-desktop\\logs' in body
    assert "_diag" in body
    assert "wsl.exe -l -v" in body
    assert "list-settings" in body


def test_the_diag_folder_is_gitignored():
    # Ask git, not the file: a pattern that LOOKS like it covers _diag/ may not (the first version
    # of this test matched `_*.tgz` and called it covered). check-ignore evaluates the patterns
    # against a path that need not exist, so nothing is written into the repo to find out.
    import os
    import subprocess
    rc = subprocess.run(["git", "check-ignore", "-q", "_diag/rancher-20260917-000000/background.log"],
                        cwd=str(REPO), env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
                        capture_output=True).returncode
    assert rc == 0, "the diagnostics folder would be committed"


def test_the_final_message_no_longer_leads_with_a_manual_step():
    start = SCRIPT.index('Write-Host "[next] Rancher Desktop was restarted twice')
    tail = _uncommented(SCRIPT[start:start + 900])
    first_next = next(ln for ln in tail.splitlines() if "[next]" in ln)
    assert "restarted twice" in first_next, first_next


def test_the_throw_names_what_was_tried():
    assert "three attempts (start, restart, WSL reset)" in SCRIPT
