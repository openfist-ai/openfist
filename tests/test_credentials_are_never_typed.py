"""REQUIREMENTS.md section 11v: the AI never types a credential, and the goal is what it says.

Stated 2026-09-07: "I just don't seem to have the luck testing on my phone and getting openfist to
do things for me..." -- the run "Log into my Gmail and write a simple email to adoe99@mail.invalid
with a screenshot of my Amazon orders history" scored 0/2. The trace (54 events):
  - the goal was classed artifact_generation because "write" is an artifact token; the contract
    then demanded a /workspace file and the guard forbade browser_open;
  - "Amazon" fell off the entity list (capped at 3) and the guard called the Amazon step a leak;
    the model's own reason "Speculative semantic plan step" made "Speculative" a leak too;
  - the canned gmail workflow navigated to accounts.google.com/v3/signin and hunted for Compose;
  - the fallback planner wrote browser_type(input[type="password"], "YOUR_PASSWORD") -- and it
    was executed. It failed only because the field was not there.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as mod  # noqa: E402

HOST_TOOLS = {"browser_session_open", "browser_navigate", "browser_type", "browser_click", "browser_screenshot",
              "browser_open", "screenshot", "screen_capture", "keyboard_type", "mouse_click", "app_launch",
              "text_insert", "ui_set_value", "observe_state"}

GOAL = "Log into my Gmail and write a simple email to adoe99@mail.invalid with a screenshot of my Amazon orders history"


# --------------------------------------------------------------------------- never type a credential

@pytest.mark.parametrize("tool,args", [
    ("browser_type", {"selector": 'input[type="password"]', "text": "hunter2"}),
    ("browser_type", {"selector": "#passwd", "text": "x"}),
    ("browser_type", {"selector": "input[name='otp']", "text": "123456"}),
    ("browser_type", {"selector": "input[aria-label='Verification code']", "text": "123456"}),
    ("ui_set_value", {"id": 7, "label": "Password", "text": "x"}),
    ("browser_type", {"selector": "input[type='email']", "text": "YOUR_EMAIL_ADDRESS"}),
    ("browser_type", {"selector": "input[type='email']", "text": "<your email>"}),
    ("keyboard_type", {"text": "YOUR_PASSWORD"}),
    ("keyboard_type", {"text": "[password here]"}),
    ("text_insert", {"text": "your_username"}),
])
def test_a_credential_field_or_a_placeholder_is_refused(tool, args):
    why = mod.credential_entry_refusal(tool, args)
    assert why and "11v" in why and "owner signs in" in why


@pytest.mark.parametrize("tool,args", [
    ("browser_type", {"selector": "input[name='subjectbox']", "text": "Amazon orders history"}),
    ("browser_type", {"selector": "textarea[name='to']", "text": "adoe99@mail.invalid"}),
    ("browser_type", {"selector": "#twotabsearchtextbox", "text": "usb c cable"}),
    ("keyboard_type", {"text": "Please find the screenshot attached."}),
    ("browser_click", {"selector": 'input[type="password"]'}),      # a click is not typing
    ("browser_navigate", {"url": "https://accounts.google.com/signin"}),
    ("browser_type", {"selector": "div[aria-label='Message Body']", "text": "I reset my password yesterday."}),
])
def test_ordinary_typing_is_not_refused(tool, args):
    assert mod.credential_entry_refusal(tool, args) == ""


def test_the_refusal_is_at_the_one_door_every_host_tool_passes_through(monkeypatch):
    calls = []

    class _Client:
        async def post(self, *a, **k):
            calls.append((a, k))
            raise AssertionError("must not reach the runner")

    async def _client():
        return _Client()

    monkeypatch.setattr(mod, "get_shared_http_client", _client)
    result = asyncio.run(mod.runner_execute_tool(tool="browser_type",
                                                 args={"selector": 'input[type="password"]', "text": "YOUR_PASSWORD"},
                                                 timeout_seconds=10))
    assert result["ok"] is False and result["refused"] == "credential_entry" and result["sign_in_required"] is True
    assert calls == []


def test_the_host_agent_is_the_second_lock_on_the_same_door():
    src = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    body = src[src.index("def handle_browser_type("):src.index("def handle_browser_type(") + 3500]
    assert "11v" in body and 'get_attribute("type"' in body and "status_code=403" in body
    assert body.index("status_code=403") < body.index("locator.fill(")


def test_the_prompt_states_the_boundary():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "You never type a password, a code, or a stand-in such as YOUR_PASSWORD" in src


# --------------------------------------------------------------------------- the goal is what it says

@pytest.mark.parametrize("goal", [
    GOAL,
    "log into gmail and send a quick message to my wife",
    "Sign into amazon.com and add a usb c cable to my cart",
    "open outlook and write a short email to bob@example.com",
    "compose an email in Gmail about the meeting",
    "write a friendly email on gmail to a friend",
])
def test_goals_that_name_a_web_app_or_a_sign_in_are_browser_work(goal):
    assert mod.infer_task_class(goal) == "desktop_control"


@pytest.mark.parametrize("goal", [
    "write a python script that prints hello",
    "generate an image of a red cube",
    "create a document summarizing the meeting notes",
])
def test_goals_that_make_files_still_make_files(goal):
    assert mod.infer_task_class(goal) == "artifact_generation"


def test_every_name_in_the_goal_is_in_scope_including_the_address():
    grounded = mod.extract_goal_entity_grounding(GOAL)
    lowered = [str(e).lower() for e in grounded["primary_entities"]]
    assert "amazon" in lowered and "gmail" in lowered
    assert any("adoe99@mail.invalid" in e for e in lowered)


def test_the_guard_checks_what_an_action_targets_not_how_the_model_narrates_it():
    contract = mod.build_request_intake_contract(GOAL, "desktop_control")
    grounding = mod.extract_goal_entity_grounding(GOAL)
    intent = {"intent": "desktop_control"}
    for decision in [
        {"action": "run_tool", "tool": "browser_open", "args": {"url": "https://mail.google.com/"}, "reason": "Speculative semantic plan step"},
        {"action": "run_tool", "tool": "screenshot", "args": {}, "reason": "Take a screenshot of the Amazon orders history."},
    ]:
        verdict = mod.evaluate_execution_alignment_guard(action="run_tool", decision=decision, contract=contract,
                                                         selected_intent=intent, speculative_plan_step=None,
                                                         entity_grounding=grounding)
        assert "possible_wrong_goal_context_leak" not in verdict["reasons"], verdict
        assert "artifact_generation_disallows_desktop_navigation_tools" not in verdict["reasons"], verdict


# --------------------------------------------------------------------------- hallucinated tool names

@pytest.mark.parametrize("bogus,real", [("screenshot_tool", "screenshot"), ("take_screenshot", "screenshot"),
                                        ("open_browser", "browser_open"), ("launch_app", "app_launch")])
def test_a_decorated_real_tool_name_is_that_tool(bogus, real):
    assert mod.resolve_pseudo_tool(bogus, {"source": "Amazon Orders History"}, HOST_TOOLS) == (real, {"source": "Amazon Orders History"})


def test_a_tool_that_does_not_exist_is_still_nothing():
    assert mod.resolve_pseudo_tool("gmail_api", {"action": "login"}, HOST_TOOLS) is None
    assert mod.resolve_pseudo_tool("amazon_api", {"action": "get_orders_history"}, HOST_TOOLS) is None


# --------------------------------------------------------------------------- a canned workflow at a sign-in wall

def _nav_result(url: str, title: str = "") -> dict:
    return {"ok": True, "tool": "browser_navigate", "result": {"ok": True, "tool": "browser_navigate",
            "result": {"ok": True, "session_id": "s1", "url": url, "title": title, "status": 200}}}


def test_a_fast_path_that_lands_on_a_sign_in_wall_stops_there_and_names_it(monkeypatch):
    seen = []

    async def fake_tool(tool, args, timeout_seconds):
        seen.append(tool)
        if tool == "browser_session_open":
            return {"ok": True, "result": {"ok": True, "result": {"ok": True, "session_id": "s1"}}}
        if tool == "browser_navigate":
            return _nav_result("https://accounts.google.com/v3/signin/identifier?continue=https://mail.google.com/", "Sign in - Google Accounts")
        raise AssertionError(f"{tool} must not run after the wall")

    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    workflow = {"workflow": "browser.gmail_compose", "steps": [
        {"tool": "browser_session_open", "args": {"browser": "chromium"}, "capture": {"session_id": "browser_session_id"}},
        {"tool": "browser_navigate", "args": {"session_id": "{{browser_session_id}}", "url": "https://mail.google.com"}},
        {"tool": "browser_click", "args": {"session_id": "{{browser_session_id}}", "selector": "div[gh='cm']", "text": "Compose"}},
    ]}
    out = asyncio.run(mod.execute_host_fast_path_workflow(workflow, tool_timeout_seconds=10))
    assert out["ok"] is False and out["failure_tool"] == "sign_in_required"
    assert out["sign_in_required"]["session_id"] == "s1" and "accounts.google.com" in out["sign_in_required"]["url"]
    assert seen == ["browser_session_open", "browser_navigate"]
    assert any(t.get("action") == "fast_path_sign_in_wall" for t in out["trace"])


def test_a_refused_credential_inside_a_fast_path_is_a_sign_in_wall_too(monkeypatch):
    async def fake_tool(tool, args, timeout_seconds):
        if tool == "browser_navigate":
            return _nav_result("https://mail.google.com/mail/u/0/#inbox", "Inbox - Gmail")
        return {"ok": False, "refused": "credential_entry", "sign_in_required": True, "error": "refused (11v)"}

    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    workflow = {"workflow": "x", "steps": [
        {"tool": "browser_navigate", "args": {"session_id": "s1", "url": "https://mail.google.com"}},
        {"tool": "browser_type", "args": {"session_id": "s1", "selector": "input[type='password']", "text": "YOUR_PASSWORD"}},
    ]}
    out = asyncio.run(mod.execute_host_fast_path_workflow(workflow, tool_timeout_seconds=10))
    assert out["failure_tool"] == "sign_in_required" and "mail.google.com" in out["sign_in_required"]["url"]


def test_the_run_relays_the_wall_to_the_owner_and_never_falls_back_to_the_planner():
    """§11al: the stage lives in fast_path_stage.py now; the same guarantees, read from there."""
    stage = (REPO / "openfist-service" / "fast_path_stage.py").read_text(encoding="utf-8")
    start = stage.index("result = await ports.execute(workflow)")
    block = stage[start:start + 3000]
    assert "ports.wait_for_sign_in(" in block, "the owner is asked (11s)"
    relay = block.index("ports.wait_for_sign_in(")
    assert "ports.execute(workflow)" in block[relay:], "signed in -> the same workflow runs again, signed in"
    assert "Stopped at your request: not signing in to" in stage
    terminal = stage.index("Stopped at your request: not signing in to")
    fallback = stage.index("falling back to semantic planning.")
    assert terminal < fallback, "a sign-in block returns before the planner can guess at password fields"
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert 'if _outcome.kind == "sign_in_blocked":' in src and "return build_response()" in src[src.index('if _outcome.kind == "sign_in_blocked":'):][:900]


# --------------------------------------------------------------------------- the e-mail the owner asked for

def _gmail_workflow(goal: str) -> dict:
    wf = mod.build_gmail_compose_workflow(goal, "", HOST_TOOLS | {"browser_upload"})
    assert wf["workflow"] == "browser.gmail_compose"
    return wf


def test_attachment_clause_names_the_page_even_without_its_domain():
    clause, site, url = mod.attachment_page_from_goal(GOAL)
    assert clause == "my Amazon orders history" and site == "amazon.com"
    assert url == "https://www.amazon.com/your-orders/orders"
    assert mod.attachment_page_from_goal("write an email to bob@example.com about lunch") == ("", "", "")


def test_the_workflow_carries_the_recipient_subject_and_attachment_from_the_goal():
    wf = _gmail_workflow(GOAL)
    assert wf["inputs"]["to"] == "adoe99@mail.invalid"
    assert wf["inputs"]["subject"] == "My Amazon orders history"
    assert wf["inputs"]["attachment_url"] == "https://www.amazon.com/your-orders/orders"
    assert wf["inputs"]["send"] is False
    tools = [s["tool"] for s in wf["steps"]]
    # the page is photographed FIRST, then compose opens by URL, then the file is attached
    assert tools.index("browser_screenshot") < tools.index("browser_upload")
    navs = [s for s in wf["steps"] if s["tool"] == "browser_navigate"]
    assert navs[0]["args"]["url"] == "https://www.amazon.com/your-orders/orders"
    assert navs[1]["args"]["url"].startswith("https://mail.google.com/mail/?view=cm&fs=1&to=adoe99%40mail.invalid&su=")
    shot = next(s for s in wf["steps"] if s["tool"] == "browser_screenshot" and s["args"].get("save_as"))
    assert shot["capture"]["fields"] == {"attachment_path": "path"}
    upload = next(s for s in wf["steps"] if s["tool"] == "browser_upload")
    assert upload["args"]["path"] == "{{attachment_path}}" and upload["args"]["selector"] == "input[type='file']"
    assert "browser_click" not in tools, "nothing to hunt for: compose opens by URL, and Send is not clicked unless asked"


def test_nothing_in_the_workflow_types_a_credential():
    for step in _gmail_workflow(GOAL)["steps"]:
        assert mod.credential_entry_refusal(step["tool"], step["args"]) == ""


def test_send_is_clicked_only_when_the_goal_says_send():
    wf = _gmail_workflow("log into gmail and send an email to bob@example.com with a screenshot of my amazon orders")
    assert wf["inputs"]["send"] is True
    click = next(s for s in wf["steps"] if s["tool"] == "browser_click")
    assert "Send" in click["args"]["selector"]


def test_the_summary_says_draft_not_sent_and_names_the_attachment():
    wf = _gmail_workflow(GOAL)
    text = mod.summarize_fast_path_result({"workflow": wf, "context": {"attachment_path": "D:/x/evaluation/attachments/my-amazon-orders-history.png"}})
    assert text.startswith("Drafted an e-mail in Gmail to adoe99@mail.invalid")
    assert "my Amazon orders history" in text and "not sent" in text


def test_browser_upload_is_released_everywhere_a_tool_has_to_be():
    assert "browser_upload" in (REPO / "openfist-runner" / "runner_main.py").read_text(encoding="utf-8")
    agent = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    assert agent.count('"browser_upload"') >= 4 and "def handle_browser_upload(" in agent
    assert "resolve_host_file_path(path_value)" in agent[agent.index("def handle_browser_upload("):], "only files inside the allowed roots"
    assert "browser_upload" in mod.DEFAULT_AGENT_HOST_TOOLS
    assert "browser_upload" in (REPO / ".env.example").read_text(encoding="utf-8")


def test_a_saved_screenshot_never_lands_outside_the_install():
    agent = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    body = agent[agent.index("def handle_browser_screenshot("):agent.index("def handle_browser_upload(")]
    assert 'Path(str(args.get("save_as", "")).strip()).name' in body, "a name, never a path"
    assert "resolve_host_file_path(requested_path)" in body, "an explicit path goes through the allow-list"
    assert "Path(requested_path).expanduser().resolve()" not in body


# --------------------------------------------------------------------------- the planning budget is for planning

def test_a_cold_model_is_loaded_before_the_planning_timer_starts(monkeypatch):
    posted = []

    class _Resp:
        status_code = 200
        def json(self):
            return {"models": [{"model": "qwen3:4b"}]}

    class _Client:
        async def get(self, url, timeout=0):
            return _Resp()
        async def post(self, url, json=None, timeout=0):
            posted.append((url, json))
            return _Resp()

    async def _client():
        return _Client()

    monkeypatch.setattr(mod, "get_shared_http_client", _client)
    out = asyncio.run(mod.ensure_model_warm("gemma4"))
    assert out["warmed"] is True and posted and posted[0][0].endswith("/api/generate")
    assert posted[0][1]["model"] == "gemma4" and "prompt" not in posted[0][1], "an empty generate loads, nothing else"
    posted.clear()
    assert asyncio.run(mod.ensure_model_warm("qwen3:4b"))["resident"] is True and posted == []


def test_the_warm_up_sits_right_before_stage_one_planning():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    warm = src.index("_warm = await ensure_model_warm(planning_model)")
    timer = src.index("timeout=planner_timeout_seconds,")
    assert warm < timer < warm + 1200


# --------------------------------------------------------------------------- "signed in" is a fact about the page

def test_signed_in_means_the_page_is_no_longer_a_wall(monkeypatch):
    """browser_wait matched '/your-orders/orders' inside amazon's sign-in URL (openid.return_to=...)
    and the run said 'Signed in' with the title still 'Sign in' (2026-09-07)."""
    wall = ("https://www.amazon.com/ap/signin?openid.return_to=https%3A%2F%2Fwww.amazon.com%2Fyour-orders%2Forders")
    signed = "https://www.amazon.com/your-orders/orders"
    pages = iter([(wall, "Sign in"), (wall, "Sign in"), (signed, "Your Orders")])
    current = {"url": wall, "title": "Sign in"}

    async def fake_tool(tool, args, timeout_seconds):
        if tool == "browser_wait":
            current["url"], current["title"] = next(pages)
            return {"ok": True, "matched": "url"}
        if tool == "browser_screenshot":
            return {"ok": True, "result": {"ok": True, "result": {"ok": True, "url": current["url"], "image_base64": "aGk=", "mime_type": "image/png"}}}
        if tool == "browser_extract":
            return {"ok": True, "result": {"ok": True, "result": {"mode": "title", "value": current["title"]}}}
        return {"ok": True}

    monkeypatch.setattr(mod, "runner_execute_tool", fake_tool)
    monkeypatch.setattr(mod, "SIGN_IN_WAIT_SECONDS", 30)
    monkeypatch.setattr(mod, "pending_input_state", lambda run_id: "")
    monkeypatch.setattr(mod, "is_agent_run_stopped", lambda run_id: False)
    monkeypatch.setattr(mod, "open_pending_input", lambda *a, **k: None)
    monkeypatch.setattr(mod, "clear_pending_input", lambda *a, **k: None)
    monkeypatch.setattr(mod, "emit_agent_event", lambda *a, **k: None)
    monkeypatch.setattr(mod, "pop_screenshot_frame", lambda *a, **k: {"image_base64": "aGk="})
    monkeypatch.setattr(mod.asyncio, "sleep", _no_sleep)
    trace = []
    out = asyncio.run(mod.wait_for_owner_sign_in("s1", signed, ["browser_wait"], run_id="r1", step=3, trace=trace))
    actions = [t["action"] for t in trace]
    assert actions.count("still_sign_in_page") == 2 and actions[-1] == "owner_signed_in"
    assert "Your Orders" in out


async def _no_sleep(*_a, **_k):
    return None


# --------------------------------------------------------------------------- use a browser already on the PC (§11w)

def test_known_sites_get_their_real_page_whatever_the_planner_guessed():
    # The planner wrote all three of these on 2026-09-07; each was a dead end.
    assert mod.canonical_known_url("https://mail.gmail.com") == "https://mail.google.com/mail/u/0/#inbox"
    assert mod.canonical_known_url("https://Gmail.com") == "https://mail.google.com/mail/u/0/#inbox"
    assert mod.canonical_known_url("https://mail.google.com/") == "https://mail.google.com/mail/u/0/#inbox"
    assert mod.canonical_known_url("https://www.amazon.com/account/order-history") == "https://www.amazon.com/your-orders/orders"
    # a page that is already right, and an unrelated URL, are left alone
    assert mod.canonical_known_url("https://mail.google.com/mail/u/0/#inbox") == "https://mail.google.com/mail/u/0/#inbox"
    assert mod.canonical_known_url("https://example.org/thing") == "https://example.org/thing"


def test_the_url_fix_is_applied_where_every_tool_call_is_normalized():
    for url, want in [("https://mail.gmail.com", "https://mail.google.com/mail/u/0/#inbox"),
                      ("https://www.amazon.com/account/order-history", "https://www.amazon.com/your-orders/orders")]:
        out = mod.normalize_host_tool_args("browser_navigate", {"url": url})
        assert out["url"] == want
    # a non-navigation tool is untouched
    assert mod.normalize_host_tool_args("browser_type", {"selector": "#x", "text": "https://Gmail.com"})["text"] == "https://Gmail.com"


def test_the_logged_out_gmail_landing_is_a_sign_in_wall():
    # mail.google.com signed out lands here; three runs hunted for Compose on it.
    assert mod.detect_sign_in_challenge(url="https://workspace.google.com/intl/en-US/gmail/", title="Gmail: Secure, AI-Powered Email for Everyone") is True
    assert mod.detect_sign_in_challenge(url="https://mail.google.com/mail/u/0/#inbox", title="Inbox (3) - me@example.com - Gmail") is False


@pytest.mark.parametrize("addr", ["your_email@example.com", "user@example.com", "me@example.com",
                                  "youremail@example.com", "test@example.org", "your.name@example.org"])
def test_a_placeholder_address_is_not_typed(addr):
    assert mod.credential_entry_refusal("browser_type", {"selector": "#identifierId", "text": addr})


@pytest.mark.parametrize("addr", ["adoe99@mail.invalid", "alex@mail.invalid", "bob@initech.example"])
def test_a_real_address_is_typed(addr):
    # the identifier field is not itself a secret field; a real address goes in
    assert mod.credential_entry_refusal("browser_type", {"selector": "input[name='identifier']", "text": addr}) == ""


def test_the_host_agent_drives_a_real_installed_browser_when_one_exists():
    agent = (REPO / "host-control-agent" / "host_control_main.py").read_text(encoding="utf-8")
    assert "def resolve_browser_channel(" in agent
    assert 'OPENFIST_BROWSER_CHANNEL", "auto"' in agent
    # 11y: _persistent_kwargs sets the channel from the resolved profile, and a real browser brings
    # its own UA -- only the bundled build gets a set one.
    kw = agent[agent.index("def _persistent_kwargs("):agent.index("def _persistent_kwargs(") + 1800]
    assert 'out["channel"] = channel' in kw and 'out["user_agent"] = _get_browser_user_agent()' in kw
    assert kw.index('out["channel"] = channel') < kw.index('out["user_agent"]')
    assert '"browser": {"engine"' in agent  # /health reports which browser


# --------------------------------------------------------------------------- "a list of my orders" is read, not photographed

def test_a_list_request_reads_the_page_into_the_body():
    goal = "Log into my Gmail and write a simple email to adoe99@mail.invalid with a list of my Amazon orders history"
    wf = mod.build_gmail_compose_workflow(goal, "", HOST_TOOLS | {"browser_upload"})
    tools = [s["tool"] for s in wf["steps"]]
    assert "browser_extract" in tools and "browser_upload" not in tools
    assert wf["inputs"]["listing_of"] == "my Amazon orders history" and wf["inputs"]["attachment_of"] == ""
    extract = next(s for s in wf["steps"] if s["tool"] == "browser_extract")
    assert extract["args"]["mode"] == "text" and extract["capture"]["fields"] == {"page_text": "value"}
    nav = next(s for s in wf["steps"] if s["tool"] == "browser_navigate" and "amazon" in s["args"]["url"])
    assert nav["args"]["url"] == "https://www.amazon.com/your-orders/orders"
    body = next(s for s in wf["steps"] if s["tool"] == "__llm_generate__")
    assert "{{page_text}}" in body["args"]["prompt"] and "list" in body["args"]["prompt"].lower()


def test_a_screenshot_request_still_attaches_a_picture():
    goal = "email adoe99@mail.invalid with a screenshot of my Amazon orders history"
    wf = mod.build_gmail_compose_workflow(goal, "", HOST_TOOLS | {"browser_upload"})
    tools = [s["tool"] for s in wf["steps"]]
    assert "browser_upload" in tools and "browser_extract" not in tools
    assert wf["inputs"]["attachment_of"] == "my Amazon orders history" and wf["inputs"]["listing_of"] == ""


def test_page_reference_distinguishes_list_from_screenshot():
    assert mod.page_reference_from_goal("... with a list of my amazon orders")[3] == "list"
    assert mod.page_reference_from_goal("... with a screenshot of my amazon orders")[3] == "screenshot"
    assert mod.page_reference_from_goal("just say hello to bob@example.net") == ("", "", "", "")


def test_the_relay_names_the_real_browser():
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "browser_label: str = \"\"" in src
    assert 'context["browser_label"] = str(payload.get("browser_label"))' in src
    # the terminal message uses the label the workflow captured, not a bare "OpenFist browser"
    stage = (REPO / "openfist-service" / "fast_path_stage.py").read_text(encoding="utf-8")
    assert "sign_in.get('browser_label')" in stage
