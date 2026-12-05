"""11et.7 (H7 live check 3, run 486): "Sure you can. Use my web browser." went to the look-up, whose first search held
its connection for 30 s; the timeout ended the workflow although the step was optional, and the planner then launched
Chrome and PowerShell on the owner's desktop and clicked at (0, 0). Now an optional step that times out is skipped
like one that fails, Bing goes first, and a look-up is terminal: when it fails it says so and nothing else runs."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import fast_path_stage  # noqa: E402
import fresh_facts as FF  # noqa: E402
import openfist_main as mod  # noqa: E402


def _flow(optional):
    return {"workflow": "research.web", "steps": [
        {"tool": "browser_navigate", "args": {"session_id": "s", "url": "https://slow.example/"}, "optional": optional},
        {"tool": "browser_close", "args": {"session_id": "s"}, "optional": True}]}


def test_an_optional_step_that_times_out_is_skipped_and_a_required_one_still_stops(monkeypatch):
    seen = []

    async def fake_tool(tool, args, timeout_seconds):
        seen.append(tool)
        if tool == "browser_navigate":
            raise asyncio.TimeoutError()
        return {"ok": True, "result": {"ok": True, "result": {"ok": True}}}

    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    out = asyncio.run(mod.execute_host_fast_path_workflow(_flow(True), tool_timeout_seconds=5))
    assert seen == ["browser_navigate", "browser_close"] and not out.get("error")
    seen.clear()
    out = asyncio.run(mod.execute_host_fast_path_workflow(_flow(False), tool_timeout_seconds=5))
    assert seen == ["browser_navigate"] and out["ok"] is False and "did not finish within 5s" in out["error"]


def test_a_look_up_searches_bing_first_and_is_terminal():
    wf = FF.lookup_workflow("cheapest MacBook Pro M4 max 64gb 1tb", lambda q: q)
    first = [s for s in wf["steps"] if s["tool"] == "browser_navigate"][0]
    assert "bing.com" in first["args"]["url"] and wf["terminal"] is True and "{error}" in wf["on_failure"]


def test_a_failed_look_up_is_the_answer_never_a_hand_off_to_the_planner():
    wf = FF.lookup_workflow("cheapest MacBook Pro M4 max 64gb 1tb", lambda q: q)

    async def execute(_wf):
        return {"ok": False, "error": "browser_navigate did not finish within 30s -- the browser was busy.", "context": {},
                "failure_tool": "browser_navigate", "failure_step": 2}

    ports = SimpleNamespace(execute=execute, preview=lambda t, n=200: str(t)[:n], metrics=lambda *a: None,
                            record_skill_outcome=lambda *a: None, evaluate_postconditions=None, record_learned_outcome=None)
    out = asyncio.run(fast_path_stage.run_stage(wf, ports, []))
    assert out.kind == "declined"                                     # the planner never gets it
    assert out.final_response.startswith("I couldn't look that up just now (browser_navigate did not finish within 30s")
    assert "I didn't try anything else on your PC" in out.final_response



def test_a_look_up_s_answer_carries_no_blocked_lines_from_the_follow_up_s_own_words():
    """Run 494: "Sure you can. Use my web browser." was answered with a verified price, then "> Blocked: Execute requested
    desktop action ..." -- criteria made from the follow-up's words, not the question the look-up answered."""
    wf = FF.lookup_workflow("cheapest MacBook Pro M4 max 64gb 1tb", lambda q: q)
    assert FF.is_lookup(wf) and not FF.is_lookup({"workflow": "research.web", "inputs": {"question": "how do I fix X"}})
    main = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "{} if fresh_facts.is_lookup(host_fast_path_workflow) else completion_criteria_mapping," in main
