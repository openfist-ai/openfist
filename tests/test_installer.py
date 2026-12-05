"""Tests for the zero-manual-step installer (REQUIREMENTS.md section 11).

These test the decisions that are expensive to get wrong on a fresh machine: the .env merge
must never lose a value he already set, the torch wheel must match the accelerator, and the
Python discovery must survive a `py` launcher that registers nothing.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("openfist_install", REPO / "scripts" / "install.py")
assert SPEC and SPEC.loader
install = importlib.util.module_from_spec(SPEC)
sys.modules["openfist_install"] = install
SPEC.loader.exec_module(install)


# --------------------------------------------------------------------------- env merging

def test_merge_env_preserves_existing_values_and_comments():
    existing = "# my notes\nOPENFIST_PORT=9090\nOLLAMA_MODEL=gemma4\n"
    example = "OPENFIST_PORT=8080\nOLLAMA_MODEL=gemma4\nNEW_SETTING=42\n"
    merged = install.merge_env(existing, example, {})
    values = install.parse_env(merged)
    assert values["OPENFIST_PORT"] == "9090", "an installer must never reset a port he chose"
    assert values["NEW_SETTING"] == "42", "settings this build knows about have to arrive"
    assert "# my notes" in merged


def test_merge_env_is_idempotent():
    existing = "OPENFIST_PORT=8080\n"
    example = "OPENFIST_PORT=8080\nNEW_SETTING=42\n"
    once = install.merge_env(existing, example, {})
    twice = install.merge_env(once, example, {})
    assert once == twice, "re-running the installer must not keep appending to .env"


def test_merge_env_updates_replace_in_place_not_duplicate():
    existing = "OPENFIST_HOST_CONTROL_API_KEY=\nOPENFIST_PORT=8080\n"
    merged = install.merge_env(existing, "", {"OPENFIST_HOST_CONTROL_API_KEY": "generated"})
    assert merged.count("OPENFIST_HOST_CONTROL_API_KEY=") == 1
    assert install.parse_env(merged)["OPENFIST_HOST_CONTROL_API_KEY"] == "generated"


def test_parse_env_ignores_comments_and_blanks():
    values = install.parse_env("# c\n\nA=1\n  B = 2 \nnot a pair\n")
    assert values == {"A": "1", "B": "2"}


# --------------------------------------------------------------------------- torch selection

def test_torch_wheel_matches_accelerator():
    windows_gpu = {"os": "windows", "nvidia": True}
    assert "cu121" in " ".join(install.torch_install_args(windows_gpu)), (
        "a plain `pip install torch` on Windows is CPU-only, and SDXL on CPU is minutes per image"
    )

    mac = {"os": "macos", "nvidia": False}
    args = install.torch_install_args(mac)
    assert "--index-url" not in args, "the default macOS wheel already carries MPS"

    linux_cpu = {"os": "linux", "nvidia": False}
    assert "cpu" in " ".join(install.torch_install_args(linux_cpu))


def test_image_api_url_addresses_the_host_not_the_container():
    url = install.image_api_url({"os": "windows"}, 7860)
    assert "host.docker.internal" in url and "127.0.0.1" not in url, (
        "the service runs in a container, where 127.0.0.1 is the container"
    )


# --------------------------------------------------------------------------- python discovery

def test_candidate_pythons_includes_the_running_interpreter():
    assert str(Path(sys.executable)) in install.candidate_pythons()


def test_find_python_accepts_the_running_interpreter():
    found = install.find_python()
    assert found, "the installer must find the Python it is currently running under"
    assert install._python_version(found)[:2] >= install.MIN_PYTHON


# --------------------------------------------------------------------------- honesty

def test_report_counts_failures_and_does_not_call_them_success():
    report = install.Report()
    report.add("a", install.Report.OK, "")
    report.add("b", install.Report.FAIL, "no health check answer")
    assert len(report.failed) == 1
    assert "fail=1" in report.summary()


def test_report_skip_is_not_ok():
    report = install.Report()
    report.add("image backend", install.Report.SKIP, "no GPU")
    assert not report.failed
    assert "ok=" not in report.summary(), "a skipped component must not be reported as installed"


# --------------------------------------------------------------------------- image daemon device

def test_imaged_selects_mps_on_apple_silicon_and_refuses_cpu_by_default(monkeypatch):
    spec = importlib.util.spec_from_file_location("openfist_imaged", REPO / "image-backend" / "imaged.py")
    assert spec and spec.loader
    imaged = importlib.util.module_from_spec(spec)
    sys.modules["openfist_imaged"] = imaged
    spec.loader.exec_module(imaged)

    class _Backends:
        class mps:  # noqa: N801
            @staticmethod
            def is_available() -> bool:
                return True

    class _Cuda:
        @staticmethod
        def is_available() -> bool:
            return False

    class _Torch:
        cuda = _Cuda
        backends = _Backends
        float16 = "fp16"
        float32 = "fp32"

    monkeypatch.setattr(imaged, "ALLOW_CPU", False)
    monkeypatch.delenv("OPENFIST_IMAGE_DEVICE", raising=False)
    assert imaged.select_device(_Torch) == "mps"
    assert imaged.dtype_for(_Torch, "mps") == "fp32", "SDXL in fp16 on MPS produces black images"

    class _NoGpu(_Torch):
        class backends:  # noqa: N801
            mps = None

    assert imaged.select_device(_NoGpu) == "", "CPU must be refused rather than silently 200x slower"

    monkeypatch.setattr(imaged, "ALLOW_CPU", True)
    assert imaged.select_device(_NoGpu) == "cpu", "an explicit opt-in must still work"


# --------------------------------------------------------------------------- gpu passthrough

def test_the_installer_merges_the_gpu_override():
    """Without a device reservation the llm container has no GPU and Ollama silently
    falls back to CPU. Measured on the real box on 2026-09-05: ollama's own startup
    line read `inference compute id=cpu library=cpu` on a machine with an idle
    RTX 3090, because the installer ran plain `docker compose up` and never merged
    an override."""
    files = install.compose_files("nvidia")
    assert "docker-compose.gpu.yml" in files
    assert files.index("docker-compose.yml") < files.index("docker-compose.gpu.yml"), (
        "override order matters: the GPU file must come after the base"
    )


def test_the_two_gpu_overrides_are_mutually_exclusive():
    """They describe two different mechanisms and merging them breaks the stack.

    docker-compose.gpu.yml needs the nvidia container runtime; the WSL2 file maps
    /dev/dxg instead. On the 3090 box `docker info` lists only runc, so the nvidia
    reservation would fail with "could not select device driver" even though the
    card is perfectly reachable through /dev/dxg.
    """
    wsl = install.compose_files("wsl2")
    assert "docker-compose.wsl2-gpu.yml" in wsl
    assert "docker-compose.gpu.yml" not in wsl, (
        "the nvidia device reservation fails on a runc-only host and takes the stack down"
    )

    nvidia = install.compose_files("nvidia")
    assert "docker-compose.wsl2-gpu.yml" not in nvidia


def test_no_gpu_means_base_compose_only():
    # Pin the TLS front: with no env it is platform-dependent (native on Windows/macOS, container
    # on Linux), so the bare call asserted "no GPU" on one OS and "no GPU and no container TLS"
    # on another -- green on the 3090 box, red everywhere else.
    assert install.compose_files("", {"OPENFIST_TLS_FRONT": "native"}) == ["-f", "docker-compose.yml"]


def test_the_container_tls_front_adds_its_profile_and_nothing_else():
    assert install.compose_files("", {"OPENFIST_TLS_FRONT": "container"}) == [
        "-f", "docker-compose.yml", "--profile", "tls-container",
    ]


def test_the_installer_reports_whether_the_llm_is_on_the_gpu(monkeypatch):
    """A stack that is "healthy" can still be 15x slower than it should be.

    Measured on the 3090 box, same prompt, back to back:
        CPU-only   19 tokens/sec
        GPU       288 tokens/sec

    Nothing reported the difference, so the regression survived a full install.
    """
    class _Done:
        def __init__(self, out): self.stdout = out; self.stderr = ""; self.returncode = 0

    monkeypatch.setattr(install.shutil, "which", lambda _n: "/usr/bin/docker")

    monkeypatch.setattr(install, "run", lambda *a, **k: _Done(
        "NAME        ID    SIZE    PROCESSOR    CONTEXT\nqwen3:1.7b  abc   3.6 GB  100% CPU     32768\n"))
    report = install.Report()
    install.report_llm_placement(report)
    assert report.rows[0][1] == install.Report.WARN, "running on the CPU must not be reported as ok"
    assert "15x" in report.rows[0][2]

    monkeypatch.setattr(install, "run", lambda *a, **k: _Done(
        "NAME        ID    SIZE    PROCESSOR    CONTEXT\nqwen3:1.7b  abc   3.6 GB  100% GPU     32768\n"))
    report = install.Report()
    install.report_llm_placement(report)
    assert report.rows[0][1] == install.Report.OK


# --------------------------------------------------------------------------- allow-lists
def test_the_installer_refreshes_stale_host_tool_allowlists():
    """Four allow-lists sit between the agent and a host tool, and .env beats the
    compose default. A list written months ago silently disables every tool added
    since — and the symptom is not an error, it is a capability reporting
    "unavailable". On 2026-09-05 gpu_status was released, allowed by the trust
    profile and in the compose defaults, and the broker still saw 0 MB free on a
    card with 10.8 GB free, because .env pinned an older list.
    """
    report = install.Report()
    env = {"OPENFIST_ALLOWED_HOST_TOOLS": "screenshot,app_launch"}
    updates = install.reconcile_host_tool_allowlists(env, report)
    assert "OPENFIST_ALLOWED_HOST_TOOLS" in updates
    tools = updates["OPENFIST_ALLOWED_HOST_TOOLS"].split(",")
    assert tools[:2] == ["screenshot", "app_launch"], "existing order is preserved"
    assert "gpu_status" in tools


def test_an_unset_allowlist_is_left_alone():
    """Unset means the compose default applies, which is already current."""
    report = install.Report()
    assert install.reconcile_host_tool_allowlists({}, report) == {}


def test_the_released_tool_list_is_read_from_the_runner():
    tools = install.released_host_tools()
    assert "gpu_status" in tools and "screenshot" in tools


# ---------------------------------------------------------------------------
# Native services are supervised, and the start scripts do not fight the supervisor.
# 2026-09-06: the host agent, the image daemon and ACE-Step all died together at 05:45 UTC
# when the terminal that started them ended. Nothing supervised the native side.
# ---------------------------------------------------------------------------
import pathlib as _pl

_ROOT = _pl.Path(__file__).resolve().parents[1]


def test_native_services_have_a_supervisor_installer():
    src = (_ROOT / "scripts" / "install-services.ps1").read_text(encoding="utf-8")
    for name in ("OpenFist Host Control", "OpenFist Image Backend", "OpenFist Music Backend"):
        assert name in src
    assert "Register-ScheduledTask" in src
    assert "-RestartCount" in src, "a supervisor that does not restart is a launcher"
    assert "ExecutionTimeLimit ([TimeSpan]::Zero)" in src, "a time limit would kill a healthy service"


def test_host_control_runs_elevated_and_says_why():
    """Least privilege was tried first and the Docker pipe refused it. The reason lives next
    to the setting, or the next person 'fixes' it back to Limited and breaks the Rebuild button."""
    src = (_ROOT / "scripts" / "install-services.ps1").read_text(encoding="utf-8")
    host = src.split('Name = "OpenFist Host Control"', 1)[1].split("\n", 1)[0]
    assert "Elevated = $true" in host
    assert "docker_engine" in src


def test_image_and_music_do_not_run_elevated():
    src = (_ROOT / "scripts" / "install-services.ps1").read_text(encoding="utf-8")
    for name in ("OpenFist Image Backend", "OpenFist Music Backend"):
        line = src.split(f'Name = "{name}"', 1)[1].split("\n", 1)[0]
        assert "Elevated = $false" in line, name


def test_the_supervisor_runs_services_in_the_interactive_session():
    """The host agent drives the real desktop. SYSTEM cannot see it."""
    src = (_ROOT / "scripts" / "install-services.ps1").read_text(encoding="utf-8")
    assert "-LogonType Interactive" in src
    assert "-AtLogOn" in src


def test_start_stack_prefers_the_supervisor_over_a_hidden_child():
    """A hidden child and a supervised task on the same port take turns killing each other."""
    src = (_ROOT / "scripts" / "start-stack.ps1").read_text(encoding="utf-8")
    fn = src.split("function Start-HostControlAgentInBackground", 1)[1].split("\nfunction ", 1)[0]
    assert "Get-ScheduledTask" in fn and "Start-ScheduledTask" in fn
    assert fn.index("Get-ScheduledTask") < fn.index("Start-Process"), "check for the task BEFORE spawning a child"
