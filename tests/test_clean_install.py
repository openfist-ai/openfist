"""11bd — what the installer does on a machine that has never seen OpenFist.

2026-09-13. The install had only ever been run on desk-pc, so "one command on a fresh PC or Mac"
(REQUIREMENTS.md 11) was an intention, not a measurement. Running it end to end on a clean
Ubuntu 24.04 box with a docker CLI, no daemon, no GPU and no prior state found three things, and
all three were about what the installer SAYS rather than what it does:

  1. Three minutes of complete silence. `docker_daemon_ready(timeout=180)` probed every 5 s and
     printed nothing at all, so on the very common "docker installed, daemon not running" box the
     one-command install sat mute for three minutes and then failed. Nobody waits that out. The
     first impression the project makes was a hang.

  2. The remediation named the wrong operating system. "Start Docker Desktop" on Linux, where
     there is no Docker Desktop -- it is Docker Engine under systemd. The one instruction given
     was one the user could not follow.

  3. `--verify-only` returned 0 no matter what it found. On a box where NOTHING was running it
     printed four warnings and exited successfully. That is the same shape as the Rebuild button
     reporting success from the container it was replacing: a check that cannot fail is not a
     check, and the exit code is the part a script actually reads.

The install itself was sound -- it continued past the Docker failure, built the host agent venv,
installed Playwright's Chromium, started the agent on :8091 and exited 1 with an honest summary.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("openfist_install_11bd", REPO / "scripts" / "install.py")
assert SPEC and SPEC.loader
install = importlib.util.module_from_spec(SPEC)
sys.modules["openfist_install_11bd"] = install
SPEC.loader.exec_module(install)

SOURCE = (REPO / "scripts" / "install.py").read_text(encoding="utf-8")


def _uncommented(text: str) -> str:
    """Strip comments and docstrings so an assertion cannot match my own explanation of the bug."""
    import ast
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
            if (node.body and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Constant)
                    and isinstance(node.body[0].value.value, str)):
                node.body[0].value.value = ""
    return ast.unparse(tree)


# --------------------------------------------------------------------------- the OS it is on

def test_the_hint_names_this_operating_system(monkeypatch):
    monkeypatch.setattr(install, "IS_WINDOWS", False)
    monkeypatch.setattr(install, "IS_MAC", False)
    assert "systemctl" in install.docker_start_hint()

    monkeypatch.setattr(install, "IS_MAC", True)
    assert "Docker Desktop" in install.docker_start_hint()

    monkeypatch.setattr(install, "IS_MAC", False)
    monkeypatch.setattr(install, "IS_WINDOWS", True)
    hint = install.docker_start_hint()
    assert "Docker Desktop" in hint or "Rancher" in hint


def test_a_linux_user_is_never_told_to_start_docker_desktop(monkeypatch):
    monkeypatch.setattr(install, "IS_WINDOWS", False)
    monkeypatch.setattr(install, "IS_MAC", False)
    assert "Desktop" not in install.docker_start_hint()


def test_no_hardcoded_docker_desktop_instruction_survives():
    # The bug was a single platform's remedy written as if it were everyone's.
    body = _uncommented(SOURCE)
    assert "Start Docker Desktop and " not in body


def test_the_failure_message_is_built_from_the_hint():
    body = _uncommented(SOURCE)
    start = body.index("def install_stack")
    end = body.index("def ", start + 10)
    assert "docker_start_hint()" in body[start:end]


# --------------------------------------------------------------------------- the silence

def test_the_daemon_wait_announces_itself_before_waiting():
    body = _uncommented(SOURCE)
    start = body.index("def docker_daemon_ready")
    end = body.index("def docker_gpu_runtime")
    fn = body[start:end]
    assert "say(" in fn, "three minutes of silence was the bug; the wait has to speak"
    assert fn.index("say(") < fn.index("while "), "it must speak BEFORE spending the time"


def test_the_daemon_wait_still_waits_for_a_starting_daemon():
    # Failing on the first probe would break the install-then-start-Docker order people use.
    body = _uncommented(SOURCE)
    start = body.index("def docker_daemon_ready")
    fn = body[start:body.index("def docker_gpu_runtime")]
    assert "while time.time() < deadline" in fn


def test_the_daemon_wait_ticks_while_it_waits(monkeypatch, capsys):
    monkeypatch.setattr(install.shutil, "which", lambda name: "/usr/bin/docker")

    class Failed:
        returncode = 1

    monkeypatch.setattr(install, "quiet_run", lambda *a, **k: Failed())
    monkeypatch.setattr(install.time, "sleep", lambda _s: None)
    assert install.docker_daemon_ready(timeout=31) is False
    printed = capsys.readouterr().out
    assert "not answering yet" in printed
    assert "still waiting" in printed


def test_a_daemon_that_comes_up_is_reported(monkeypatch, capsys):
    monkeypatch.setattr(install.shutil, "which", lambda name: "/usr/bin/docker")
    calls = {"n": 0}

    class Result:
        def __init__(self, code):
            self.returncode = code

    def fake_run(*_a, **_k):
        calls["n"] += 1
        return Result(0 if calls["n"] > 2 else 1)

    monkeypatch.setattr(install, "quiet_run", fake_run)
    monkeypatch.setattr(install.time, "sleep", lambda _s: None)
    assert install.docker_daemon_ready(timeout=60) is True
    assert "came up after" in capsys.readouterr().out


def test_no_docker_binary_is_still_an_immediate_no(monkeypatch):
    monkeypatch.setattr(install.shutil, "which", lambda name: None)
    assert install.docker_daemon_ready(timeout=999) is False


# --------------------------------------------------------------------------- a check that can fail

def test_verify_only_fails_when_the_service_is_not_answering(monkeypatch):
    monkeypatch.setattr(install, "http_get", lambda *a, **k: (0, ""))
    report = install.Report()
    install.verify({}, report, strict=True)
    failed = [component for component, _, _ in report.failed]
    assert "openfist service" in failed


def test_a_normal_install_still_treats_a_pending_service_as_a_warning(monkeypatch):
    # Mid-install a service that has not started yet is genuinely just a warning.
    monkeypatch.setattr(install, "http_get", lambda *a, **k: (0, ""))
    report = install.Report()
    install.verify({}, report, strict=False)
    assert not report.failed


def test_strict_verify_does_not_fail_on_the_optional_pieces(monkeypatch):
    def only_service_up(url, **_k):
        return (200, '{"status":"ok"}') if "8080" in url else (0, "")

    monkeypatch.setattr(install, "http_get", only_service_up)
    report = install.Report()
    install.verify({}, report, strict=True)
    assert not report.failed, "the image daemon and host agent are optional; the service is not"


def test_verify_only_returns_nonzero_when_nothing_is_running(monkeypatch, tmp_path):
    monkeypatch.setattr(install, "http_get", lambda *a, **k: (0, ""))
    monkeypatch.setattr(install, "REPO", tmp_path)          # no .env, nothing installed
    monkeypatch.setattr(install, "TLS_CA_PATH", tmp_path / "nope.crt")
    assert install.main(["--verify-only"]) == 1


def test_verify_only_returns_zero_when_the_service_answers(monkeypatch, tmp_path):
    def service_up(url, **_k):
        return (200, '{"status":"ok"}') if "8080" in url else (0, "")

    monkeypatch.setattr(install, "http_get", service_up)
    monkeypatch.setattr(install, "REPO", tmp_path)
    monkeypatch.setattr(install, "TLS_CA_PATH", tmp_path / "nope.crt")
    assert install.main(["--verify-only"]) == 0


def test_verify_strict_is_only_reached_through_verify_only():
    body = _uncommented(SOURCE)
    assert "verify(env, report, strict=True)" in body
