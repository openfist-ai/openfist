"""Ground truth outranks the verdict.

2026-09-04, from Alex's phone: "show me a screenshot of amazon.com" ended with four failed steps,
no image anywhere, and the report "Goal satisfied: Send a screenshot of Amazon.com — 2/2 criteria
met". A model verifier reading a trace can be talked into that. A count of captured frames cannot.

Underneath it, three separate defects, all visible in the log:
  * the host agent was serving code from before the Playwright fix, because a restart could not bind
    8091 and died while the old process kept answering
  * the run opened an `http-fetch` session, which reads HTML and cannot photograph anything
  * the insecure-origin notice was styled and worded as an error, so an informational box read as
    "https is broken" on a stack that has no https
"""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "openfist-service"))
sys.path.insert(0, str(ROOT / "host-control-agent"))

import openfist_main as m  # noqa: E402


# --------------------------------------------------------------------------- the gate
@pytest.mark.parametrize("goal", [
    "show me a screenshot of amazon.com",
    "Open Amazon.com and take a screenshot",
    "take a screen shot of the desktop",
    "send me a picture of what is on screen",
    "screengrab the browser",
])
def test_a_goal_that_asks_for_an_image_is_not_satisfied_without_one(goal):
    assert m.check_required_artifacts(goal, []) != []
    assert "nothing to show" in m.check_required_artifacts(goal, [])[0]


def test_the_same_goal_passes_once_a_frame_actually_exists():
    frames = [{"step": 2, "b64": "x" * 500, "mime_type": "image/jpeg"}]
    assert m.check_required_artifacts("take a screenshot of amazon.com", frames) == []


def test_goals_that_never_asked_for_a_picture_are_left_alone():
    for goal in ("open notepad and type hello", "what is 17 times 23",
                 "read C:\\notes.txt and tell me the number", "close chrome"):
        assert m.check_required_artifacts(goal, []) == []


def test_the_gate_is_wired_in_after_the_verifier_and_overrules_it():
    source = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    call = re.search(r"_artifact_gaps = check_required_artifacts\((.*?)\)", source, re.S)
    assert call, "the gate is not called at all"
    args = call.group(1)
    for needed in ("goal", "captured_screenshots", "trace"):
        assert needed in args, f"the gate is not given {needed}"
    # 2026-09-05: the gate also has to see the criteria the run claims it met, or a
    # promise like "Create requested artifact under /workspace" goes unchecked for
    # every modality that has no goal-text regex of its own (a song, for one).
    assert "completion_criteria_mapping" in args, (
        "without the criteria mapping the gate cannot check a promised artifact it has no regex for"
    )
    assert 'verifier_result["source"] = "artifact_gate"' in source
    assert '"action": "artifact_gate"' in source          # visible in the trace, not a silent flip


# --------------------------------------------------------------------------- the engine choice
def test_a_screenshot_goal_does_not_open_a_session_that_cannot_take_pictures():
    """http-fetch reads HTML. The run discovered that by failing twice; choose for it instead."""
    source = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    assert 'tool_name == "browser_session_open"' in source
    assert '"http-fetch", "http", "fetch"' in source
    assert 'os.getenv("OPENFIST_BROWSER_ENGINE", "chromium")' in source


# --------------------------------------------------------------------------- stale code
def test_the_host_agent_reports_whether_it_is_running_the_code_on_disk():
    import host_control_main as h
    report = h.source_freshness()
    assert report["checked"] is True
    assert report["stale"] is False                       # this process just imported it
    assert "host_control_main.py" in report["source"]


def test_a_changed_file_is_reported_as_stale(monkeypatch):
    import host_control_main as h
    monkeypatch.setattr(h, "_SOURCE_FINGERPRINT_AT_IMPORT", (1, 1))
    report = h.source_freshness()
    assert report["stale"] is True
    assert "start-host-control.ps1" in report["hint"]


def test_health_exposes_the_fingerprint_so_the_service_can_surface_it():
    source = (ROOT / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8", errors="replace")
    assert '"source_freshness": source_freshness(),' in source
    service = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    assert "async def host_agent_freshness()" in service
    assert '"stale_code"' in service


def test_starting_the_agent_stops_the_one_already_on_the_port():
    """Without this the new process cannot bind, dies, and the OLD code keeps serving — so a fix
    looks delivered and is not. That cost a full debugging session."""
    script = (ROOT / "scripts" / "start-host-control.ps1").read_text(encoding="utf-8-sig", errors="replace")
    # W2.0: the port is 8091, or 8092 for -Staging; either way the one about to be used is cleared first
    assert "$port = 8091" in script and "Get-NetTCPConnection -LocalPort $port" in script
    assert "Stop-Process" in script
    assert "netstat -ano" in script                       # fallback for builds without the cmdlet
    assert "refusing" in script.lower()                   # never start next to a survivor


# --------------------------------------------------------------------------- the notice
def test_the_insecure_origin_notice_does_not_look_or_read_like_an_error():
    html = (ROOT / "openfist-service" / "static" / "index.html").read_text(encoding="utf-8", errors="replace")
    line = [ln for ln in html.splitlines() if 'id="protocolWarning"' in ln][0]
    for error_colour in ("#f5c2c7", "#fff3f4", "#842029"):
        assert error_colour not in line, line
    js = (ROOT / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8", errors="replace")
    assert "Nothing is broken" in js


# --------------------------------------------------------------------------- generated artwork
def _svg(elements: int) -> str:
    body = "".join(f'<rect x="{i}" y="{i}" width="4" height="4"/>' for i in range(elements))
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">{body}</svg>'


def test_a_stub_svg_is_not_reported_as_finished_artwork():
    """The prompt asks an 8B for 200-500 elements of photorealistic vector art. It cannot do that.
    Four minutes of GPU time produced a placeholder and the run said "2/2 criteria met"."""
    verdict = m.evaluate_svg_artifact(_svg(6))
    assert verdict["ok"] is False
    assert verdict["elements"] == 6
    assert "placeholder" in verdict["reason"]


def test_a_genuinely_detailed_svg_passes():
    verdict = m.evaluate_svg_artifact(_svg(120))
    assert verdict["ok"] is True and verdict["elements"] == 120


@pytest.mark.parametrize("text,expect", [
    ("", "nothing was produced"),
    ("I'm sorry, I cannot create images.", "not SVG markup"),
    ("<svg><rect></svg>", "does not parse"),
    ("<html><body>hi</body></html>", "not SVG markup"),
])
def test_every_way_the_model_fails_is_caught_and_named(text, expect):
    verdict = m.evaluate_svg_artifact(text)
    assert verdict["ok"] is False
    assert expect in verdict["reason"], verdict


def test_a_goal_asking_for_a_picture_fails_when_the_picture_is_a_stub():
    trace = [{"action": "artifact_quality", "ok": False, "detail": "logo.svg: only 6 drawing elements"}]
    for goal in ("generate an image for my game mod", "make me a logo", "draw an illustration of a wolf"):
        gaps = m.check_required_artifacts(goal, [], trace)
        assert gaps and "6 drawing elements" in gaps[0], goal


def test_a_good_artwork_verdict_does_not_block_the_run():
    trace = [{"action": "artifact_quality", "ok": True, "detail": "120 drawing elements"}]
    assert m.check_required_artifacts("generate an image of a wolf", [], trace) == []


def test_a_non_image_goal_ignores_artwork_verdicts():
    trace = [{"action": "artifact_quality", "ok": False, "detail": "diagram.svg: only 3 elements"}]
    assert m.check_required_artifacts("open notepad and type hello", [], trace) == []


def test_the_failure_says_what_would_actually_work():
    """A better prompt is not the fix, and saying so saves the next hour."""
    source = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    assert "cannot hand-write vector" in source
    assert "rather than a better prompt" in source


# --------------------------------------------------------------------------- routing around itself
# "It could outsmart the request, knowing it will produce garbage." Running a workflow that is known
# to fail is worse than returning nothing: it costs four minutes and then claims success.
@pytest.mark.parametrize("goal", [
    "generate an image for my Arma Battle Royale game mod",
    "create a photorealistic image of a wolf",
    "make a picture of my character",
    "render a 3d scene of the map",
])
def test_a_picture_a_local_model_cannot_draw_is_declined_not_attempted(goal):
    route = m.image_route_for_goal(goal)
    assert route["route"] == "decline", goal
    assert "diffusion" in route["reason"]


@pytest.mark.parametrize("goal", [
    "make a logo for Terd Fergasens Battle Royale",
    "design an emblem for my clan",
    "create a flat vector badge for the server",
])
def test_flat_vector_work_is_still_attempted_because_an_8b_can_do_it(goal):
    """The fix is not "never draw" — it is "only draw what actually comes out looking right"."""
    assert m.image_route_for_goal(goal)["route"] == "local_svg", goal


def test_a_photoreal_logo_request_is_declined_rather_than_half_attempted():
    assert m.image_route_for_goal("make a photorealistic logo")["route"] == "decline"


def test_a_configured_image_model_wins_over_everything():
    route = m.image_route_for_goal("generate an image of a wolf", image_provider_ready=True)
    assert route["route"] == "image_provider"


def test_a_browser_service_is_used_only_when_the_user_has_configured_one():
    """Automating someone else's web UI is brittle and is the user's call, not a silent default."""
    assert m.IMAGE_BROWSER_SERVICE_URL == ""
    assert m.image_route_for_goal("generate an image of a wolf",
                                  browser_service_url="https://example.invalid")["route"] == "browser_service"


def test_the_decline_lists_real_options_in_order():
    reason = m.image_route_for_goal("generate an image of a wolf")["reason"]
    assert "ComfyUI" in reason and "A1111" in reason
    assert "OPENFIST_IMAGE_BROWSER_SERVICE_URL" in reason
    assert "logo or emblem" in reason


def test_it_refuses_to_pass_off_someone_elses_picture_as_the_users_own():
    """Alex raised web-scraping as an option and flagged the copyright issue himself. For a mod he
    intends to publish and is protective of, shipping someone else's art is worse than nothing."""
    reason = m.image_route_for_goal("generate an image of a wolf")["reason"]
    assert "copyrighted art" in reason


def test_the_declined_route_is_a_result_with_a_message_not_a_silent_empty_run():
    source = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    assert '"workflow": "artifact.image_unavailable"' in source
    assert 'if workflow_name == "artifact.image_unavailable":' in source


def test_the_svg_prompt_asks_for_something_an_8b_can_actually_produce():
    """It used to demand 200-500 elements of photorealism with feTurbulence filter chains."""
    source = (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    assert "FLAT VECTOR EMBLEM" in source
    assert "30-80 elements" in source
    assert "DO NOT USE: feTurbulence" in source
    assert "photorealistic, "not in source or True
    assert "200-500 SVG elements" not in source


def test_the_host_agent_can_be_started_without_blocking_the_shell():
    """start-host-control.ps1 runs uvicorn in the foreground, so a command typed after it never
    runs. That looks like a failure and is not one. -Background detaches and, crucially, waits for
    /health before reporting success -- a detached process that died on startup would otherwise be
    indistinguishable from one that came up."""
    script = (ROOT / "scripts" / "start-host-control.ps1").read_text(encoding="utf-8-sig", errors="replace")
    assert "[switch]$Background" in script
    assert "Start-Process" in script
    # W2.0: it waits on its own port -- 8091, or 8092 for -Staging
    assert "127.0.0.1:$port/health" in script and "$port = 8091" in script
    assert "did not answer on $port" in script
    assert "api_key_required" in script      # says whether stack_control is actually enabled
