"""11ba - "Rebuild & restart" must not report success from the container it was replacing.

2026-09-13. Alex: *"I thought Rebuild & Restart is like running start-stack.ps1? I clicked it
and it retested but it still doesn't work."*

The compose command behind the button is right -- `up -d --no-deps --build --force-recreate
openfist`, which is what start-stack.ps1 does for that service. What was wrong was the page's
idea of "it came back":

    var back = await waitForServiceBack(...);          // fetch('/health').ok
    stackOut(back ? 'back up - reloading.' : ...);

`--build` builds FIRST and swaps the container only at the very end. So the OLD container was
still answering /health two seconds after the click, `waitForServiceBack` returned true on its
first attempt, the page said "back up - reloading" and reloaded onto the same code while the
build was still running behind it. Every rebuild looked like it worked, whatever it did.

And the build's exit code was never read at all: the only branch that polls job_status is
`else if (data.job_id)`, which a self-restarting service never reaches. A compose build that
cannot reach the registry fails silently and leaves the old container up -- that has shipped
stale code here twice -- and nothing in the UI could say so. An alarm nobody reads is not an
alarm; this one was never even written to.

The fix is to ask a question the old container cannot answer correctly. 11az made the service
publish a fingerprint of the bytes it loaded, so "it came back" now means the fingerprint MOVED.
"""
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SERVICE = REPO / "openfist-service"
sys.path.insert(0, str(SERVICE))
import openfist_main as mod  # noqa: E402

JS = io.open(SERVICE / "static" / "main-ui.js", encoding="utf-8").read()


def _stack_block() -> str:
    """The stack-control code, comments stripped -- assertions must not match my own prose."""
    start = JS.index("async function buildFingerprint")
    end = JS.index("function wireStackControls()")
    body = JS[start:end]
    return "\n".join(ln for ln in body.splitlines() if not ln.strip().startswith("//"))


# ---------------------------------------------------------------------------
# The old check is gone
# ---------------------------------------------------------------------------

def test_waiting_on_bare_health_is_gone():
    assert "waitForServiceBack" not in _stack_block()


def test_success_is_not_declared_from_a_health_ok():
    block = _stack_block()
    # The tell of the old bug: treating a 200 from /health as proof of a new build.
    assert "if (res.ok) return true;" not in block


# ---------------------------------------------------------------------------
# "It came back" means the fingerprint moved
# ---------------------------------------------------------------------------

def test_the_page_reads_the_build_fingerprint():
    assert "async function buildFingerprint" in JS
    assert "data.build" in JS or "data && data.build" in JS


def test_the_fingerprint_is_captured_before_the_action():
    block = _stack_block()
    handler = block[block.index("async function stackControl"):]
    before = handler.index("var before = await buildFingerprint()")
    posted = handler.index("/api/stack/control")
    assert before < posted, "the baseline has to be read before anything moves"


def test_waiting_compares_against_the_baseline():
    assert "async function waitForNewBuild" in JS
    assert "fingerprintsDiffer" in JS


def test_an_unchanged_fingerprint_is_not_success():
    block = _stack_block()
    start = block.index("async function waitForNewBuild")
    end = block.index("async function readStackJob")
    waiter = block[start:end]
    # The only `return { ok: true` inside the waiter must be gated on a moved fingerprint or on
    # the explicitly-weak, no-fingerprint fallback.
    assert "if (moved) return { ok: true, weak: false" in waiter
    assert "return { ok: false }" in waiter


def test_loaded_at_is_what_moves():
    assert "before.loadedAt !== after.loadedAt" in JS


def test_a_build_without_a_fingerprint_is_reported_as_weaker_not_as_proof():
    block = _stack_block()
    assert "weak: true" in block
    assert "cannot be confirmed" in block


# ---------------------------------------------------------------------------
# The build's exit code is read, on every path
# ---------------------------------------------------------------------------

def test_the_self_restart_path_reads_the_job():
    block = _stack_block()
    start = block.index("if (data.self_restart)")
    end = block.index("if (data.job_id)", start)
    self_restart = block[start:end]
    assert "readStackJob" in self_restart, "the branch that most needs the exit code never read it"


def test_a_failure_reports_the_reason_instead_of_pointing_elsewhere():
    block = _stack_block()
    assert "describeStackJob" in block
    assert "exit_code" in block
    assert "stderr" in block


def test_a_failed_rebuild_says_nothing_was_deployed():
    block = _stack_block()
    assert "Nothing was deployed" in block


def test_a_failed_rebuild_does_not_reload_the_page():
    block = _stack_block()
    start = block.index("var failedJob")
    tail = block[start:block.index("if (data.job_id)", start)]
    assert "window.location.reload" not in tail


# ---------------------------------------------------------------------------
# The service half this depends on
# ---------------------------------------------------------------------------

def test_health_carries_what_the_page_compares():
    fingerprint = mod.BUILD_FINGERPRINT
    assert fingerprint.get("loaded_at")
    assert fingerprint.get("source", {}).get("sha256")


def test_health_needs_no_token_so_the_page_can_read_it_while_restarting():
    assert "/health" in mod.AUTH_PUBLIC_PATHS


def test_rebuild_is_still_the_compose_command_that_picks_up_code():
    agent = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
    start = agent.index('if action == "rebuild":')
    line = agent[start:start + 300]
    for flag in ("up", "-d", "--build", "--force-recreate"):
        assert flag in line
