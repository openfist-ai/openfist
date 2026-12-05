"""11fj.21 -- wishlist A8's spike: GUI work on a second seat, measured.

`second_seat_probe` makes a hidden desktop in the owner's session, starts a small test window there, drives it by
messages and UI Automation, pictures it with PrintWindow, checks the input desktop is still his, and cleans up. Here:
the verdict it gives from the measurements, and its registration and gates (the probe itself runs only on Windows).
"""
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import second_seat as S  # noqa: E402
from job_tools import ToolError  # noqa: E402


def test_the_verdict_reads_the_measurements():
    assert S.verdict({}) == "no second desktop could be made here"
    assert "window was not found" in S.verdict({"desktop": "d", "window_found": False})
    full = {"desktop": "d", "window_found": True, "settext_readback": True, "click_changed_title": True, "uia_children": 3,
            "picture_colours": 40, "input_desktop_is_his": True}
    assert S.verdict(full) == ("Option 1 on this PC: can type by message, press by message, read the UI tree, see it (PrintWindow); "
                               "his desktop kept the input.")
    blind = dict(full, picture_colours=0, uia_children=0)
    assert S.verdict(blind) == "Option 1 on this PC: can type by message, press by message; cannot see it (PrintWindow); his desktop kept the input."
    assert S.verdict(dict(full, input_desktop_is_his=False)).endswith("INPUT MOVED -- not usable.")


@pytest.mark.skipif(sys.platform == "win32", reason="the probe runs for real on Windows")
def test_elsewhere_it_says_it_is_for_windows():
    with pytest.raises(ToolError, match="for Windows"):
        S.second_seat_probe(None)


def test_registered_and_never_without_the_key():
    assert S.tool_specs.has("second_seat_probe") and not S.tool_specs.REGISTRY["second_seat_probe"].read_only
    host = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    blocked = host.split("UNAUTHENTICATED_BLOCKED_TOOLS = ", 1)[1].split("}", 1)[0]
    assert '"second_seat_probe"' in blocked and "import second_seat" in host
    assert '"second_seat_probe"' in host[host.index("W6_ACT_TOOLS = {"):].split("\n", 1)[0]
    assert "TerminateProcess" in (REPO / "host-control-agent" / "second_seat.py").read_text(encoding="utf-8"), "it ends what it started"
