"""CAP2 C2 (PLAN 10bg): `window_arrange`, the host tool "... side by side ..." goals wait for.

The bench's two_apps_handoff ("Open Calculator and Notepad side by side, work out 1234 times 5678 in Calculator, and
type the answer into Notepad") went to the planner (48 s, 13 model calls, 26,000 tokens, not finished) because the
clause compiler needs this tool. All on fakes: nothing here moves a real window."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "host-control-agent"))

import window_layout as wl  # noqa: E402


# --------------------------------------------------------------------------- the geometry
def test_columns_cut_the_work_area_left_to_right_without_the_taskbar():
    assert wl.columns((0, 0, 1920, 1040), 2) == [(0, 0, 960, 1040), (960, 0, 1920, 1040)]
    # a monitor to the left of the primary, a taskbar on top; the last column takes the odd pixel
    assert wl.columns((-1921, 40, 0, 1080), 2) == [(-1921, 40, -961, 1080), (-961, 40, 0, 1080)]
    three = wl.columns((0, 0, 2560, 1400), 3)
    assert [c[2] - c[0] for c in three] == [853, 853, 854] and three[-1][2] == 2560


def test_columns_refuse_an_area_too_small():
    with pytest.raises(wl.ArrangeError):
        wl.columns((0, 0, 1, 100), 2)
    with pytest.raises(wl.ArrangeError):
        wl.columns((0, 0, 100, 0), 2)


def test_fits_allows_rounding_never_a_window_that_stayed_wide():
    target = (0, 0, 960, 1040)
    assert wl.fits(target, (2, 0, 958, 1040))
    assert not wl.fits(target, (0, 0, 1200, 1040)), "an app that would not shrink to its column is not arranged"
    assert not wl.fits(target, (960, 0, 1920, 1040))


# --------------------------------------------------------------------------- the arguments
def _arrange(handles):
    return {"work_area": [0, 0, 1920, 1040], "windows": [{"window_handle": h} for h in handles]}


def test_two_handles_are_arranged_in_the_order_given():
    out = wl.handle_window_arrange({"window_handles": [77, "88"], "layout": "side_by_side"}, _arrange)
    assert out["ok"] and out["layout"] == "side_by_side" and [w["window_handle"] for w in out["windows"]] == [77, 88]
    assert wl.handle_window_arrange({"window_handles": [1, 2]}, _arrange)["layout"] == "side_by_side"


@pytest.mark.parametrize("args", [
    {}, {"window_handles": 77}, {"window_handles": [77]}, {"window_handles": [77, 77]}, {"window_handles": [77, 0]},
    {"window_handles": [1, 2, 3, 4, 5]}, {"window_handles": ["x", 2]}, {"window_handles": [1, 2], "layout": "grid"},
])
def test_bad_arguments_are_refused_in_plain_words(args):
    called = []
    with pytest.raises(wl.ArrangeError) as exc:
        wl.handle_window_arrange(args, lambda hs: called.append(hs) or {})
    assert str(exc.value) and not called


# --------------------------------------------------------------------------- the wiring
def test_the_host_runs_it_and_a_failure_is_a_refusal_not_a_crash(monkeypatch):
    import host_control_main as h
    from fastapi import HTTPException

    assert "window_arrange" in h.RELEASED_HOST_CONTROL_TOOLS
    assert "window_arrange" in h.TRUST_PROFILE_TOOLSETS["desktop_assist"]
    assert "window_arrange" not in h.TRUST_PROFILE_TOOLSETS["observe_only"], "it moves windows: not observation"
    monkeypatch.setattr(wl, "arrange_side_by_side", _arrange)
    assert h._dispatch_tool_unlocked("window_arrange", {"window_handles": [5, 6]})["ok"]

    def refuse(handles):
        raise wl.ArrangeError("window 6 is not an open, visible window")
    monkeypatch.setattr(wl, "arrange_side_by_side", refuse)
    with pytest.raises(HTTPException) as exc:
        h._dispatch_tool_unlocked("window_arrange", {"window_handles": [5, 6]})
    assert exc.value.status_code == 409 and "not an open, visible window" in exc.value.detail


def test_every_list_of_plannable_host_tools_names_it():
    """The service plans with it, the runner forwards it, the shipped defaults allow it (a list spelled out in an .env
    before the tool existed has to be extended by hand, as `editor_new_document` was)."""
    texts = {
        "runner": (ROOT / "openfist-runner" / "runner_main.py").read_text(encoding="utf-8"),
        "service": (ROOT / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8"),
        "fleet": (ROOT / "openfist-service" / "fleet.py").read_text(encoding="utf-8"),
        "ledger": (ROOT / "openfist-service" / "ledger.py").read_text(encoding="utf-8"),
    }
    for name, text in texts.items():
        assert "window_arrange" in text, name
    for path in (ROOT / ".env.example", ROOT / "docker-compose.yml"):
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines()
                 if "OPENFIST_ALLOWED_HOST_TOOLS" in ln or "OPENFIST_AGENT_HOST_TOOLS" in ln]
        lists = [ln for ln in lines if "editor_new_document" in ln]
        assert len(lists) == 2 and all("window_arrange" in ln for ln in lists), path.name
