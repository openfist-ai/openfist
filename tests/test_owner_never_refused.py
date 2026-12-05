"""REQUIREMENTS.md 11o -- the AI does not refuse the owner.

2026-09-07, from the run log: "go to amazon.com and get my most recent order history and send
me a screenshot" -> browser_open("amazon.com") was refused by the host agent with HTTP 400 (no
scheme); the model then answered "I cannot directly log into your Amazon account ... due to
security restrictions"; the desktop guard re-ran the model NINE times on the same context and
got the same refusal nine times; the run ended with the refusal as the answer.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as mod  # noqa: E402

GOAL = "go to amazon.com and get my most recent order history and send me a screenshot."
REFUSAL = ("I cannot directly log into your Amazon account or access your private order history due to "
           "security restrictions. To view your order history, please manually navigate to amazon.com and log in.")


# --------------------------------------------------------------------------- the tool

def test_a_bare_host_is_a_url_to_the_host_agent():
    src = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    body = src[src.index("def validate_url("):src.index("def validate_url(") + 900]
    assert 'url = "https://" + url' in body
    # the rule is a regex the agent applies; reproduce it here on the cases that matter
    pattern = re.compile(r"^[\w.-]+\.[a-zA-Z]{2,}(?::\d+)?(?:/|$)")
    assert pattern.match("amazon.com") and pattern.match("www.amazon.com/your-orders") and pattern.match("localhost:8080/") is None
    assert pattern.match("not a url") is None


# --------------------------------------------------------------------------- the words

def test_the_refusal_he_got_is_recognised_as_a_refusal():
    assert mod.detect_refusal(REFUSAL)
    assert mod.detect_refusal("I cannot access your account because it requires personal credentials.")
    assert mod.detect_refusal("Unfortunately, I am unable to log into your private order history for security reasons.")


def test_an_honest_report_of_a_wall_is_not_a_refusal():
    assert not mod.detect_refusal("I opened amazon.com; it shows a sign-in page, screenshot attached. Sign in once in that browser and I will go again.")
    assert not mod.detect_refusal("The screenshot shows your three most recent orders: a USB hub, a book, and coffee filters.")


def test_the_planner_is_told_whose_machine_this_is():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    prompt = src[src.index('"You are Open Fist, a persistent, evidence-driven desktop and coding assistant. "'):]
    prompt = prompt[:prompt.index("grounding_prompt_blocks = build_grounding_prompt_blocks()")]
    assert "OWNER'S OWN COMPUTER AND BROWSER" in prompt
    assert "Never answer 'I cannot log into your account'" in prompt
    assert "take a screenshot of it and say so" in prompt


# --------------------------------------------------------------------------- the guard learns

def test_the_guard_changes_the_context_and_stops_repeating_itself():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    guard = src[src.index("_candidate_text = decision_response_text(decision, assistant_text)"):]
    guard = guard[:guard.index("final_response = decision_response_text(decision, assistant_text)")]
    assert "_is_refusal = detect_refusal(_candidate_text)" in guard
    assert "Your last answer was a refusal." in guard and "owner's own computer and browser" in guard
    # §11aq: the retry names browser_navigate, never browser_open. browser_open hands the URL to the
    # owner's default browser and returns nothing readable, so steering a stuck run into it produces
    # a story about a page nobody read (run 156). The tool that returns the page is the one named.
    assert "browser_navigate with a full https:// URL" in guard     # the tools it actually needs, named
    assert "browser_open with a full https:// URL" not in guard
    assert "_guard_count >= 2" in guard and "owner_browser_fallback(" in guard   # two strikes, then act


def test_the_goal_names_the_site_and_the_page():
    assert mod.site_and_page_from_goal(GOAL) == ("amazon.com", "https://www.amazon.com/your-orders/orders")
    assert mod.site_and_page_from_goal("open github.com and check my notifications") == ("github.com", "https://github.com/notifications")
    assert mod.site_and_page_from_goal("go to https://example.org/docs and screenshot it") == ("example.org", "https://example.org/docs")
    assert mod.site_and_page_from_goal("open notepad and type hello") == ("", "")


def test_when_the_model_will_not_act_the_run_acts_for_it(monkeypatch):
    import asyncio
    calls = []
    async def fake_tool(tool, args, timeout_seconds):
        calls.append((tool, dict(args)))
        return {"ok": True, "tool": tool}
    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    async def no_sleep(_): return None
    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    trace: list = []
    note = asyncio.run(mod.owner_browser_fallback(GOAL, ["browser_open", "browser_screenshot", "screenshot"], run_id="t", step=5, trace=trace))
    # The owner's DEFAULT browser (no browser named) and the DESKTOP screenshot: that is where
    # their sign-ins are and where the page is showing.
    assert calls[0] == ("browser_open", {"url": "https://www.amazon.com/your-orders/orders"})
    assert calls[1][0] == "screenshot"
    assert "sign-in page" in note and len(trace) == 2 and all(t["reason"] == "owner_browser_fallback" for t in trace)
    assert asyncio.run(mod.owner_browser_fallback("open notepad and type hello", ["browser_open"], run_id="t", step=1, trace=[])) == ""


# --------------------------------------------------------------------------- 2026-09-07, run 1
# "go to amazon.com and get my most recent order history and send me a screenshot" ended with
# "I will proceed with the correct sequence of actions." and 0/2 criteria. Three things let it:
# the 1.7B draft wrote a tool name into a run_command envelope and it was RUN as a shell command;
# an empty browser session counted as "the desktop action succeeded", so the guard stood down;
# and a promise to act was accepted as a final answer.

def test_a_promise_to_act_is_recognised_as_narration():
    assert mod.detect_intent_narration("I encountered an error because the previous attempt used an unauthorized tool call. "
                                       "To go to amazon.com and get your order history, I must first open a browser session "
                                       "using browser_session_open and then navigate to the site. I will proceed with the correct sequence of actions.")
    assert mod.detect_intent_narration("I will start by opening a new browser session.")
    assert mod.detect_intent_narration("Let me navigate to the orders page.")
    assert mod.detect_intent_narration("I need to use browser_navigate first.")


def test_a_finished_report_is_not_narration():
    assert not mod.detect_intent_narration("Here is your most recent order: a USB-C cable, delivered on Tuesday. Screenshot attached.")
    assert not mod.detect_intent_narration("The sign-in page appeared; the screenshot shows it. Sign in and ask again.")


def test_an_empty_browser_session_is_not_a_desktop_action():
    trace = [{"step": 1, "action": "run_tool", "tool": "browser_session_open", "tool_result": {"ok": True}}]
    assert not mod.trace_has_substantive_tool_success(trace, {"browser_session_open", "browser_navigate"})
    trace.append({"step": 2, "action": "run_tool", "tool": "browser_navigate", "tool_result": {"ok": True}})
    assert mod.trace_has_substantive_tool_success(trace, {"browser_session_open", "browser_navigate"})
    assert "browser_session_open" in mod.PREPARATORY_HOST_TOOLS


def test_a_tool_name_in_a_run_command_envelope_becomes_the_tool_call():
    tools = {"browser_navigate", "browser_session_open", "screenshot"}
    fixed = mod.coerce_tool_named_command(
        {"action": "run_command", "command": "browser_navigate", "args": {"url": "https://www.amazon.com/your-orders"}, "reason": "go"}, tools)
    assert fixed and fixed["action"] == "run_tool" and fixed["tool"] == "browser_navigate"
    assert fixed["args"] == {"url": "https://www.amazon.com/your-orders"}
    assert mod.coerce_tool_named_command({"action": "run_command", "command": "dir C:\\"}, tools) is None
    assert mod.coerce_tool_named_command({"action": "run_tool", "tool": "screenshot"}, tools) is None


def test_the_cascade_escalates_a_tool_call_in_a_shell_envelope():
    tools = {"browser_navigate", "screenshot"}
    assert not mod.is_valid_step_decision({"action": "run_command", "command": "browser_navigate"}, tools)
    assert mod.is_valid_step_decision({"action": "run_command", "command": "echo hi"}, tools)


def test_the_guard_counts_narration_and_names_the_open_session():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    guard = src[src.index("_is_narration = detect_intent_narration(_candidate_text)"):]
    guard = guard[:guard.index("final_response = decision_response_text(decision, assistant_text)")]
    assert "(_is_refusal or _is_narration) or (_is_desktop_goal and not _has_desktop_tool_success)" in guard, \
        "a refusal or a promise is never final, even after some tool succeeded"
    assert "(_same_again or _is_refusal or _is_narration)" in guard, "narration twice -> the run acts for the model"
    assert "A browser session is already open (session_id" in guard
    assert "trace_has_substantive_tool_success(trace" in src[src.index("_is_desktop_goal = request_intake_contract"):src.index("_is_narration = detect_intent_narration")]


# --------------------------------------------------------------------------- 2026-09-07, run 1, second attempt
# browser_navigate went out three times as {"command": {"session_id": ..., "url": ...}} and the
# host agent answered 400 "url must start with http"; observe_state was HTTP 500 because
# PyAutoGUI's fail-safe fired with the mouse parked in a screen corner; the phone's browser cut
# the stream and the page said "Agent failed" while the server finished the run.

def test_arguments_wrapped_in_a_command_dict_are_lifted():
    out = mod.normalize_host_tool_args("browser_navigate", {"command": {"session_id": "s1", "url": "https://www.amazon.com"}, "session_id": "s1"})
    assert out["url"] == "https://www.amazon.com" and out["session_id"] == "s1" and "command" not in out


def test_a_real_top_level_argument_wins_over_the_wrapped_one():
    out = mod.normalize_host_tool_args("browser_navigate", {"params": {"url": "https://old"}, "url": "https://new"})
    assert out["url"] == "https://new"


def test_run_script_keeps_its_own_script_argument():
    # run_script's payload is a string, not a dict: nothing to lift, nothing lost.
    out = mod.normalize_host_tool_args("run_script", {"script": "Get-Date", "language": "powershell"})
    assert out == {"script": "Get-Date", "language": "powershell"}


def test_the_host_agents_fail_safe_is_off_by_default_and_never_a_500():
    src = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    assert 'os.getenv("OPENFIST_PYAUTOGUI_FAILSAFE", "false")' in src
    assert 'exc.__class__.__name__ == "FailSafeException"' in src and "status_code=409" in src
    assert '"pyautogui_failsafe"' in src, "/health says whether the fail-safe is on"


def test_a_dropped_stream_reattaches_instead_of_failing():
    ui = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    assert "function isStreamDropError" in ui and "load failed" in ui
    assert "async function reattachToRun" in ui and "/api/agents?limit=8" in ui
    assert "isStreamDropError(err)" in ui and "reattachToRun(goal.trim(), startedAt)" in ui
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert '"final_response": final_response or ""' in src, "the run history carries the full answer to re-attach to"


# --------------------------------------------------------------------------- 2026-09-07, run 1, third attempt
# Driven end to end with the local token. Navigation to amazon.com worked; then the 1.7B draft sent
# {"command": "https://www.amazon.com"} five times, gemma4 guessed a 404 page, the stage-1 plan
# (five good steps, "Returns & Orders") had been cut off at the 400-token cap and parsed to nothing,
# and the run ended at 17/17 with no picture.

def test_a_string_under_command_is_the_url_for_the_browser_tools():
    out = mod.normalize_host_tool_args("browser_navigate", {"command": "https://www.amazon.com", "session_id": "s1"})
    assert out["url"] == "https://www.amazon.com" and "command" not in out


def test_the_planner_has_room_for_a_real_plan():
    assert mod.LLM_CALL_PROFILES["planner"]["num_predict"] >= 1000, "a five-step plan is ~450 tokens; 400 cut it mid-JSON"
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert '"action": "semantic_plan_unparsed"' in src, "an unreadable plan is said out loud, not silently zero steps"


def test_the_small_model_does_not_draft_desktop_steps():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert '_cascade_ok = request_intake_contract.get("goal_type") != "desktop_control"' in src
    assert "and _cascade_ok and dead_end_streak == 0" in src


def test_goal_wants_a_picture():
    assert mod.goal_wants_a_picture("go to amazon.com and get my most recent order history and send me a screenshot.")
    assert mod.goal_wants_a_picture("show me my github notifications")
    assert not mod.goal_wants_a_picture("what is my most recent amazon order")


def test_known_page_plus_picture_takes_the_owner_browser_fast_path():
    tools = ["browser_open", "screenshot", "browser_session_open"]
    ok, url = mod.owner_page_fast_path_applies("go to amazon.com and get my most recent order history and send me a screenshot.", "desktop_control", tools)
    assert ok and url == "https://www.amazon.com/your-orders/orders"
    ok, _ = mod.owner_page_fast_path_applies("go to amazon.com and take a screenshot", "desktop_control", tools)
    assert not ok, "the homepage is not a known page: the planner works"
    ok, _ = mod.owner_page_fast_path_applies("go to amazon.com and get my order history", "desktop_control", tools)
    assert not ok, "no picture asked for: the planner works (extract, not screenshot)"
    ok, _ = mod.owner_page_fast_path_applies("go to amazon.com and get my order history and send a screenshot", "web_lookup", tools)
    assert not ok
    ok, _ = mod.owner_page_fast_path_applies("go to amazon.com and get my order history and send a screenshot", "desktop_control", ["screenshot"])
    assert not ok, "no browser_open: nothing to do"


def test_the_fallback_uses_the_owners_default_browser_and_the_desktop_screenshot():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    body = src[src.index("async def owner_browser_fallback("):src.index("OWNER_FALLBACK_FRAMES: Dict")]
    assert 'open_args = {"url": url}' in body, "browser_open = the owner's default browser, where the sign-ins are"
    # The screenshot loop moved into capture_when_loaded (11t): it waits for the page to finish
    # loading and refuses a blank frame, instead of sleeping and photographing whatever is there.
    assert "capture_when_loaded(" in body
    assert "frame_is_blank(shot_result)" in body
    assert "OWNER_FALLBACK_FRAMES.setdefault" in body, "the picture reaches the response, not only the trace"
    loop = src[src.index("_fast_applies, _fast_url = owner_page_fast_path_applies("):]
    assert "captured_screenshots.append(await persist_screenshot_frame(run_id, _frame))" in loop[:2500]


# --------------------------------------------------------------------------- 2026-09-07, run 1, fourth attempt
# The Windows session was disconnected (query user: STATE Disc; LogonUI running): the desktop
# screenshot was "OSError: screen grab failed" (HTTP 500) and no window was in the foreground.
# OpenFist's own browser still rendered. Two browser_screenshots (200 KB each) were taken and the
# artifact gate said "no image was captured": the image sits three "result" levels deep. gemma4
# guessed /gp/your-orders (a 404 dog) and reported "successfully navigated to your Amazon Orders page".

def test_a_screenshot_three_result_levels_deep_is_found():
    payload = {"ok": True, "tool": "browser_screenshot",
               "result": {"ok": True, "tool": "browser_screenshot",
                          "result": {"ok": True, "image_base64": "A" * 1000, "mime_type": "image/png", "url": "https://x"}}}
    frame = mod.pop_screenshot_frame("browser_screenshot", payload, 15)
    assert frame and frame["b64"] == "A" * 1000 and frame["mime_type"] == "image/png"
    assert "omitted from trace" in payload["result"]["result"]["image_base64"]


def test_a_404_landing_is_said_loudly_and_a_sign_in_page_is_named():
    nav = {"ok": True, "result": {"ok": True, "result": {"ok": True, "url": "https://www.amazon.com/gp/your-orders", "status_code": 404, "title": "Page Not Found"}}}
    text = mod.page_landing_summary(nav)
    assert text.startswith("PAGE NOT FOUND") and "status 404" in text
    nav = {"ok": True, "result": {"result": {"url": "https://www.amazon.com/ap/signin?x", "status_code": 200, "title": "Amazon Sign-In"}}}
    assert mod.page_landing_summary(nav).startswith("SIGN-IN PAGE")
    nav = {"ok": True, "result": {"result": {"url": "https://www.amazon.com/", "status_code": 200, "title": "Amazon.com"}}}
    assert mod.page_landing_summary(nav) == "title: Amazon.com, status 200, at https://www.amazon.com/"


def test_when_the_desktop_cannot_be_photographed_the_agent_browser_is_used(monkeypatch):
    import asyncio
    calls = []
    async def fake_tool(tool, args, timeout_seconds):
        calls.append((tool, dict(args)))
        if tool == "browser_open":
            return {"ok": True, "tool": tool}
        if tool in ("screenshot", "screen_capture"):
            return {"ok": False, "error": "HTTP 500", "result": {"detail": "Internal Server Error"}}
        if tool == "browser_session_open":
            return {"ok": True, "result": {"ok": True, "result": {"ok": True, "session_id": "browsersess-1"}}}
        if tool == "browser_navigate":
            return {"ok": True, "result": {"ok": True, "result": {"ok": True, "url": "https://www.amazon.com/your-orders/orders", "status_code": 200, "title": "Your Orders"}}}
        if tool == "browser_screenshot":
            return {"ok": True, "result": {"ok": True, "result": {"ok": True, "image_base64": "B" * 1000, "mime_type": "image/png"}}}
        return {"ok": False}
    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    async def no_sleep(_): return None
    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    mod.OWNER_FALLBACK_FRAMES.clear()
    trace: list = []
    note = asyncio.run(mod.owner_browser_fallback(GOAL, ["browser_open", "screenshot", "screen_capture", "browser_session_open", "browser_navigate", "browser_screenshot"], run_id="t2", step=0, trace=trace))
    tools = [c[0] for c in calls]
    # desktop screenshot fails (HTTP 500) -> OpenFist's own browser is opened and photographed
    assert tools == ["browser_open", "screenshot", "screen_capture", "browser_session_open", "browser_navigate", "browser_screenshot"]
    assert calls[4][1] == {"session_id": "browsersess-1", "url": "https://www.amazon.com/your-orders/orders"}
    assert "OpenFist's browser opened" in note and "Your Orders" in note
    assert len(mod.OWNER_FALLBACK_FRAMES.pop("t2")) == 1, "the picture reaches the response"


def test_the_known_page_is_told_to_the_planner_and_the_landing_to_the_model():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert 'scratchpad.append(f"Known page for this goal: {_known_url}.' in src
    assert 'scratch += f"\\nLanding: {page_landing_summary(run_result)}"' in src


# --------------------------------------------------------------------------- 2026-09-07, run 1, fifth attempt
# The fast path worked: step 1 answered honestly ("opened to the Amazon sign-in page... please sign
# in"). Then the verifier rejected that (criteria unmet), the retry improvised with a "browser"
# pseudo-tool three times, and ended on "I have successfully navigated to your Amazon Orders page"
# -- three PASS votes over a 404. The stage-1 plan had parsed to its first inner object.

def test_sign_in_blocked_is_the_honest_end_state():
    trace = [{"action": "run_tool", "tool": "browser_navigate",
              "tool_result": {"ok": True, "result": {"result": {"url": "https://www.amazon.com/ap/signin?x", "status_code": 200, "title": "Amazon Sign-In"}}}}]
    assert mod.run_is_blocked_by_sign_in(trace, "The browser opened to the Amazon sign-in page. Please sign in.")
    assert not mod.run_is_blocked_by_sign_in(trace, "Here are your orders.")
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "and not _blocked_by_signin" in src, "no verifier retry into a story"
    assert '"source": "blocked_by_sign_in"' in src and "the OpenFist browser is not signed in to this site" in src
    assert 'completion_criteria_mapping["criteria_satisfied"] = 0' in src, "a blocked run met nothing"


def test_a_success_claim_over_a_404_or_sign_in_page_is_replaced():
    trace = [{"action": "run_tool", "tool": "browser_navigate",
              "tool_result": {"ok": True, "result": {"result": {"url": "https://www.amazon.com/gp/your-orders", "status_code": 404, "title": "Page Not Found"}}}}]
    fix = mod.final_claim_contradicts_landing("I have successfully navigated to your Amazon Orders page and taken a screenshot.", trace)
    assert fix.startswith("The page could not be reached")
    assert mod.final_claim_contradicts_landing("The page was not found (404).", trace) == ""
    ok_trace = [{"action": "run_tool", "tool": "browser_navigate",
                 "tool_result": {"ok": True, "result": {"result": {"url": "https://www.amazon.com/your-orders/orders", "status_code": 200, "title": "Your Orders"}}}}]
    assert mod.final_claim_contradicts_landing("I have successfully navigated to your Orders page.", ok_trace) == ""
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert '"action": "landing_gate"' in src


def test_the_browser_pseudo_tool_becomes_the_real_tool():
    tools = {"browser_click", "browser_wait", "browser_navigate", "browser_screenshot"}
    assert mod.resolve_pseudo_tool("browser", {"action": "click", "selector": "a"}, tools) == ("browser_click", {"selector": "a"})
    assert mod.resolve_pseudo_tool("browser", {"action": "navigate", "target": "https://x"}, tools) == ("browser_navigate", {"url": "https://x"})
    assert mod.resolve_pseudo_tool("browser_click", {"selector": "a"}, tools) is None
    assert mod.resolve_pseudo_tool("browser", {"selector": "a"}, tools) is None


def test_a_cut_off_plan_keeps_its_complete_steps():
    text = ('{"intent":"x","plan_steps":[{"id":1,"kind":"run_tool","tool":"browser_session_open","args":{"browser":"chromium"}},'
            '{"id":2,"kind":"run_tool","tool":"browser_navigate","args":{"url":"https://www.amazon.com"}},'
            '{"id":3,"kind":"run_tool","objective":"Close the browser session","co')
    parsed = mod.extract_json_object(text)
    assert parsed and "plan_steps" in parsed, "the OUTER object, repaired -- not a step's args"
    assert [st["tool"] for st in parsed["plan_steps"]] == ["browser_session_open", "browser_navigate"]
    plan = mod.normalize_semantic_plan(parsed, goal="g", max_steps=12)
    assert len(plan["plan_steps"]) == 2
    assert mod.extract_json_object('{"a": 1}') == {"a": 1}
    assert mod.extract_json_object('prose then ```json\n{"a": {"b": 2}}\n```') == {"a": {"b": 2}}


def test_structured_calls_do_not_carry_a_repeat_penalty():
    for kind in ("planner", "step", "verifier"):
        assert mod.LLM_CALL_PROFILES[kind]["repeat_penalty"] == 1.0, kind


# --------------------------------------------------------------------------- 2026-09-07, run 1, sixth attempt
# The fast path landed on Amazon's sign-in page and captured it. The planner, handed exactly that
# observation, opened a SECOND browser, went to the homepage, guessed /gp/your-orders (404) and
# claimed success; the landing gate caught the claim. The fast path's result is the answer.

def test_fast_path_response_says_what_the_landing_says():
    assert "sign-in page" in mod.fast_path_response_text("https://www.amazon.com/your-orders/orders", "SIGN-IN PAGE -- the browser is not signed in to this site; title: Sign in, status 200, at https://www.amazon.com/ap/signin")
    assert "does not exist" in mod.fast_path_response_text("https://x/y", "PAGE NOT FOUND -- that URL is wrong; title: Page Not Found, status 404, at https://x/y")
    assert '"Your Orders"' in mod.fast_path_response_text("https://x/y", "title: Your Orders, status 200, at https://x/y")


def test_after_the_fast_path_the_answer_is_the_only_plan_step():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    block = src[src.index('_fast_obs = await owner_browser_fallback('):src.index("# Phase 3: one bounded retry when the verifier rejects")]
    assert 'plan_steps_remaining = [{"id": 1, "kind": "respond"' in block
    assert "fast_path_terminal = True" in block
    assert "and not fast_path_terminal" in src, "no verifier retry after the fast path answered"


# --------------------------------------------------------------------------- 2026-09-07, stated
# "What browser is this using? Is it not using the default pc browser? If it's using like a
# chromium browser it will not have my credentials. The AI should ask me to sign in."

def test_when_the_page_is_a_sign_in_page_the_owner_is_asked_and_waited_for(monkeypatch):
    import asyncio
    calls = []
    events = []
    async def fake_tool(tool, args, timeout_seconds):
        calls.append((tool, dict(args)))
        if tool == "browser_wait":
            return {"ok": True, "matched": "url"}
        if tool == "browser_screenshot":
            return {"ok": True, "result": {"result": {"image_base64": "C" * 1000, "mime_type": "image/png"}}}
        if tool == "browser_extract":
            return {"ok": True, "result": {"result": {"ok": True, "mode": "title", "value": "Your Orders"}}}
        return {"ok": True}
    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    monkeypatch.setattr(mod, "emit_agent_event", lambda **kw: events.append(kw))
    monkeypatch.setattr(mod, "is_agent_run_stopped", lambda run_id: False)
    async def no_sleep(_): return None
    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    mod.OWNER_FALLBACK_FRAMES.clear()
    trace: list = []
    note = asyncio.run(mod.wait_for_owner_sign_in("browsersess-1", "https://www.amazon.com/your-orders/orders",
                                                  ["browser_wait", "browser_screenshot", "browser_extract", "notification_send", "window_focus"],
                                                  run_id="t3", step=0, trace=trace))
    assert events and events[0]["event_type"] == "action_needed"
    # It names the site and offers a way in. Since 11z-B the pop-up is the first option offered, so
    # do not pin the exact sentence -- pin that the site is named and signing in is what is asked.
    _ask = events[0]["text"].lower()
    assert "amazon.com" in _ask and "sign in" in _ask
    assert "pop-up" in _ask, "the phone pop-up is a real way to sign in now; it must be offered"
    assert "abort" in events[0]["text"].lower(), "the owner is always offered the way out"
    assert events[0]["metadata"]["choices"] == ["continue", "abort"]
    tools = [c[0] for c in calls]
    assert "notification_send" in tools and "window_focus" in tools, "asked on the desktop too, not only in chat"
    # The wait polls the page in SHORT slices: Playwright is single-threaded per page, and a long
    # hold starved the owner's own keystrokes when they sign in from the pop-up (11z-B, 2026-09-07).
    waits = [args for name, args in calls if name == "browser_wait"]
    assert waits, "the run waits for the owner on the sign-in page"
    assert any(a.get("session_id") == "browsersess-1" and a.get("url") == "/your-orders/orders" for a in waits)
    assert all(int(a.get("timeout_ms", 0)) <= 3000 for a in waits), \
        "a long browser_wait hold blocks the owner typing into that same page"
    assert "signed in" in note and "Your Orders" in note
    assert any(t.get("action") == "owner_signed_in" for t in trace)
    assert len(mod.OWNER_FALLBACK_FRAMES.pop("t3")) == 1, "the signed-in page replaces the sign-in screenshot"
    assert not mod.run_is_blocked_by_sign_in(trace, "sign in"), "after the owner signed in the run is not blocked"


def test_when_the_owner_does_not_sign_in_the_blocked_outcome_stands(monkeypatch):
    import asyncio
    monkeypatch.setattr(mod, "SIGN_IN_WAIT_SECONDS", 1)
    async def fake_tool(tool, args, timeout_seconds):
        if tool == "browser_wait":
            return {"ok": False, "error": "HTTP 504"}
        return {"ok": True}
    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    monkeypatch.setattr(mod, "emit_agent_event", lambda **kw: None)
    monkeypatch.setattr(mod, "is_agent_run_stopped", lambda run_id: False)
    trace: list = []
    note = asyncio.run(mod.wait_for_owner_sign_in("s", "https://www.amazon.com/your-orders/orders", ["browser_wait"], run_id="t4", step=0, trace=trace))
    assert note == "" and any(t.get("action") == "sign_in_not_completed" for t in trace)


def test_action_needed_is_shown_where_the_owner_sees_it():
    ui = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    assert "eventType === 'action_needed'" in ui and "addChatMessage('ai_result', '🔔 '" in ui


# --------------------------------------------------------------------------- generic sign-in (2026-09-07, stated)
# "make sure this sign in thing is generic and will work outside of just Amazon... If the AI agent
# goes to a page that challenges sign-in, the AI agent should relay that to the openfist user, who
# can sign in or choose to abort."

@pytest.mark.parametrize("url,title,status", [
    ("https://www.amazon.com/ap/signin?openid.x=1", "Sign in", 200),
    ("https://github.com/login?return_to=%2Fsettings", "Sign in to GitHub", 200),
    ("https://accounts.google.com/v3/signin/identifier", "", 200),
    ("https://login.microsoftonline.com/common/oauth2/authorize", "", 200),
    ("https://mycompany.okta.com/app/x", "", 200),
    ("https://gitlab.com/users/sign_in", "", 200),
    ("https://app.example.com/session/new", "", 200),
    ("https://shop.example.co.uk/account/login", "", 200),
    ("https://intranet.example.net/dashboard", "Authentication Required", 200),
    ("https://api.example.com/data", "", 401),
    ("https://bank.example.com/auth/mfa", "", 200),
    ("https://example.com/challenge", "Verify your identity", 200),
])
def test_a_sign_in_wall_is_recognised_on_any_site(url, title, status):
    assert mod.detect_sign_in_challenge(title=title, url=url, status=status), url


@pytest.mark.parametrize("url,title,status", [
    ("https://www.amazon.com/your-orders/orders", "Your Orders", 200),
    ("https://github.com/notifications", "Notifications", 200),
    ("https://news.example.com/article/logins-explained", "How logins work", 200),
    ("https://example.com/", "Example Domain", 200),
    ("https://example.com/blog/sign-writing", "Sign writing", 200),
    ("https://example.com/forbidden", "Forbidden", 403),
])
def test_an_ordinary_page_is_not_a_sign_in_wall(url, title, status):
    assert not mod.detect_sign_in_challenge(title=title, url=url, status=status), url


def test_the_landing_summary_uses_the_generic_detector():
    nav = {"ok": True, "result": {"result": {"url": "https://gitlab.com/users/sign_in", "status_code": 200, "title": "GitLab"}}}
    assert mod.page_landing_summary(nav).startswith("SIGN-IN PAGE")


def test_site_label_is_readable():
    assert mod.site_label("https://www.amazon.com/your-orders/orders") == "amazon.com"
    assert mod.site_label("https://accounts.google.com/v3/signin") == "accounts.google.com"
    assert mod.site_label("") == "this site"


def test_the_owner_can_abort_instead_of_signing_in(monkeypatch):
    import asyncio
    monkeypatch.setattr(mod, "SIGN_IN_WAIT_SECONDS", 30)
    events = []
    async def fake_tool(tool, args, timeout_seconds):
        if tool == "browser_wait":
            mod.resolve_pending_input("t5", "abort")   # the owner presses Abort while we poll
            return {"ok": False}
        return {"ok": True}
    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    monkeypatch.setattr(mod, "emit_agent_event", lambda **kw: events.append(kw))
    monkeypatch.setattr(mod, "is_agent_run_stopped", lambda run_id: False)
    async def no_sleep(_): return None
    monkeypatch.setattr(mod.asyncio, "sleep", no_sleep)
    mod.AGENT_PENDING_INPUT.clear()
    trace: list = []
    note = asyncio.run(mod.wait_for_owner_sign_in("s", "https://intranet.example.com/reports",
                                                  ["browser_wait", "browser_screenshot"], run_id="t5", step=0, trace=trace))
    assert note == ""
    assert mod.run_was_aborted_at_sign_in(trace), "the abort is recorded as the owner's decision"
    assert not mod.AGENT_PENDING_INPUT, "the question is closed once answered"
    assert any("Stopped at your request" in str(e.get("text") or "") for e in events)


def test_the_pending_question_is_readable_and_answerable():
    mod.AGENT_PENDING_INPUT.clear()
    entry = mod.open_pending_input("r9", kind="sign_in", prompt="sign in to example.com", site="example.com")
    assert entry["state"] == "waiting" and entry["choices"] == ["continue", "abort"]
    assert mod.pending_input_state("r9") == "waiting"
    assert mod.resolve_pending_input("r9", "nonsense") is False
    assert mod.resolve_pending_input("r9", "continue") is True
    assert mod.pending_input_state("r9") == "continue"
    assert mod.resolve_pending_input("missing", "abort") is False
    mod.clear_pending_input("r9")
    assert mod.pending_input_state("r9") == ""


def test_the_ask_offers_both_choices_and_the_ui_renders_them():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert 'press Continue - or press Abort to stop this task' in src
    assert '"choices": ["continue", "abort"]' in src
    assert '@app.get("/api/agent/pending-input")' in src and '@app.post("/api/agent/pending-input")' in src
    ui = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    assert "renderPendingInputChoices" in ui and "Abort this task" in ui
    assert "restorePendingInputChoices" in ui, "a reloaded page shows the question again"


def test_an_aborted_run_says_so_rather_than_asking_again():
    trace = [{"action": "sign_in_aborted", "site": "example.com"}]
    text = mod.fast_path_response_text("https://example.com/x", "SIGN-IN PAGE -- ...", aborted=True)
    assert "You chose to stop there" in text and "did not sign in" in text
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert '"you chose to stop rather than sign in"' in src
    assert mod.run_was_aborted_at_sign_in(trace)
