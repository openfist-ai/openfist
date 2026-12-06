"""11fo -- what the owner asked to get BACK decides the road (deliverable.py).

Run 561, 2026-12-05: "write up an interesting announcement for the OpenFist announcement channel on OpenFist's public
release on GitHub: https://github.com/openfist-ai/openfist" ended "Not done: editor_new_document was refused by the host".
The road came from nouns ("github" made it a desktop job, "write" a /workspace file in run 560), the link was opened in
the owner's own browser before planning, GitHub's page read as its menu bar, the plan's "Announcement delivered." was sent
as the announcement, and the planner went looking for something to do. The owner: "I'd like to squash this type of bug."

These tests pin the class, not the sentence: the classification table, his own past requests (none may change road),
the net at the chokepoint, the writing lane end to end with fake ports, "post it", the page reader's main text and the
wiring.
"""
import asyncio
import io
import re
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "host-control-agent"))
import community_discord as CD  # noqa: E402
import deliverable as D  # noqa: E402
import openfist_main as mod  # noqa: E402
import reliability  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
DOCKERFILE = io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()
REGISTRY = io.open(REPO / "openfist-service" / "workflow_registry.py", encoding="utf-8").read()

RUN_561 = ("write up an interesting announcement for the OpenFist announcement channel on OpenFist's public release on "
           "GitHub: https://github.com/openfist-ai/openfist")
RUN_560 = "write up an interesting reply."


# ------------------------------------------------------------------------------------------ what he wants back
@pytest.mark.parametrize("goal,expected", [
    (RUN_561, D.TEXT),
    (RUN_560, D.TEXT),
    ("draft a short bio for my GitHub profile", D.TEXT),                 # GitHub is the subject, not the place
    ("Can you write me a haiku about rain?", D.TEXT),
    ("please come up with 5 names for my band", D.TEXT),
    ("write a cover letter for this job: https://boards.greenhouse.io/acme/jobs/123", D.TEXT),
    ("write an email to my landlord about the leak", D.TEXT),            # a draft: no mail app, nothing sent
    ("rewrite this to sound friendlier: hey we are closed tomorrow sorry about that folks", D.TEXT),
    ("translate this to spanish: we are closed tomorrow, see you monday", D.TEXT),
    ("fix the typos in this: please save teh date for our party on saturday", D.TEXT),   # "save" is in HIS text, not an order
    ("make an announcement for discord about the v1.0 release", D.TEXT),
    ("write a poem about cats and make it rhyme", D.TEXT),               # "make it" shapes the text
    ("write up a summary of my job search from my documents", D.TEXT),
    ("write an announcement on discord about the v1.0 release", D.POST),
    ("write an announcement about the release and post it in #announcements", D.POST),
    ("write a post on reddit about my mod", D.POST),
    ("write a story and save it as story.txt", D.FILE),
    ("write a poem to a file on my desktop", D.FILE),
    ("write a poem in notepad", D.ACT),
    ("write a poem and paste it into the chat box", D.ACT),
    ("write an email in gmail to bob", D.ACT),
    ("write a summary and then open notepad", D.ACT),
])
def test_a_request_to_write_is_judged_by_what_comes_back(goal, expected):
    assert D.kind(goal) == expected


@pytest.mark.parametrize("goal", [
    # not requests to write a text: every existing road keeps them
    "in openfist discord, create an announcements channel that is accessible for member role.",   # run 559
    "create an announcements channel",
    "create a folder named announcement drafts",
    "make an image of a cat",
    "write a python script that prints hello",
    "write down that my locker code is 1234",
    "make a note that I parked on level 3",
    "create a firewall rule to block port 25",
    "make a list of the files in my downloads",
    "write a file called notes.txt with hello",
    "open notepad and write a poem",
    "create a reminder to call mom",
    "make sure notepad is closed",
    "write a report on my disk health",
    "write a reply button handler",
    "improve my firewall settings",
    "create a document summarizing the meeting notes",
    # his own past requests (run history, 2026-03..12), addresses replaced: none of them may change road
    "Create a logo for Open Fist AI, built off of the sloth logo we already have.",
    "Generate an image of a scary clown",
    "generate a song with minor notes and a major resolve.",
    "Log into my Gmail and write a simple email to someone@example.com with a list of my Amazon orders history",
    "Open amazon, copy my order history and email it to someone@example.com",
    "Summarize what is wrong with this game per the reviews: https://store.steampowered.com/app/1/Example/",
    "Open a text editor and write the word banana. Actually, use Notepad specifically, not WordPad.",
    "Create a file named C:\\bench\\r1\\hello.txt containing the single line: hello from openfist",
    "Write a Python script to C:\\bench\\r1\\fib.py that prints the first 10 Fibonacci numbers on one line",
    "What is 17 multiplied by 23? Reply with just the number.",
    "write the confirm canary file",
    "make a gif from C:\\clips\\testsrc.mp4 from 0:02 to 0:04",
    "redo this recursively and give me a list of the top 10 oldest files.",
    "restart den-pc",
    "what's using my GPU",
])
def test_everything_else_keeps_its_road(goal):
    assert D.kind(goal) is None


def test_the_road_of_record_for_a_text_is_an_answer_not_a_desktop_job_or_a_file():
    assert mod.infer_task_class(RUN_561) == "general"          # was desktop_control ("github")
    assert mod.infer_task_class(RUN_560) == "general"          # was artifact_generation ("write")
    contract = mod.build_request_intake_contract(RUN_561, mod.infer_task_class(RUN_561))
    assert "desktop" not in contract["success_test"].lower() and "/workspace" not in contract["success_test"]
    # the roads the existing tests pin are unchanged
    assert mod.infer_task_class("open notepad and write a poem") == "desktop_control"
    assert mod.infer_task_class("compose an email in Gmail about the meeting") == "desktop_control"
    assert mod.infer_task_class("write a python script that prints hello") == "artifact_generation"


# ------------------------------------------------------------------------------------------ the net
def test_on_a_text_request_nothing_acts_and_every_read_runs():
    for tool in ("editor_new_document", "browser_open", "app_launch", "keyboard_type", "text_insert", "clipboard_write",
                 "file_create", "run_script", "browser_type", "file_delete", "mouse_click"):
        msg = D.unrequested_act(tool, {}, RUN_561)
        assert msg.startswith(f"Not done: {tool} would act on the PC") and "respond with the finished text" in msg
    for tool in ("browser_session_open", "browser_navigate", "browser_extract", "browser_close", "file_read", "file_search",
                 "observe_state", "screenshot", "clipboard_read", "notification_send"):
        assert D.unrequested_act(tool, {}, RUN_561) == ""
    # only a TEXT request is held: his acts, files and posts are his word
    for goal in ("write a poem in notepad", "write a story and save it as story.txt", "open notepad", "restart den-pc", ""):
        assert D.unrequested_act("editor_new_document", {}, goal) == ""


def test_the_net_is_a_direction_to_answer_not_a_refusal_that_ends_the_run():
    reply = {"ok": False, "tool": "editor_new_document", "args": {}, "error": D.unrequested_act("editor_new_document", {}, RUN_561),
             "not_requested": True}
    assert reliability.policy_refusal("editor_new_document", {}, reply) == ""
    assert not reliability._POLICY_RE.search(reply["error"])


def test_the_net_sits_at_the_one_chokepoint_before_anything_is_sent():
    body = MAIN[MAIN.index("async def runner_execute_tool("):MAIN.index("async def owner_lane_execute_tool(")]
    hook = body.index("deliverable.unrequested_act(safe_tool, args, get_observability_context().get(\"owner_request\"))")
    assert hook < body.index("_ib = injection_boundary.check(") < body.index("do_request")

    async def go():
        with mod.observability_scope(owner_request=RUN_561):
            return await mod.runner_execute_tool("editor_new_document", {}, 10)
    reply = asyncio.run(go())
    assert reply["ok"] is False and reply["not_requested"] is True and "asks for text back" in reply["error"]


# ------------------------------------------------------------------------------------------ the browser and the plan
def test_the_owners_browser_opens_on_his_word_only():
    inter = mod.BROWSER_INTERACTIVE_ACTION_REGEX
    assert D.page_should_open(RUN_561, inter) is False
    assert D.page_should_open("OK. Please generate an image for my mod. Here is the mod URL for inspiration. https://example.com/mod", inter) is False
    assert D.page_should_open("summarize https://example.com/post", inter) is False
    for goal in ("https://example.com", "open github.com", "open https://github.com/openfist-ai/openfist",
                 "add bananas to my cart on amazon.com", "Send a screenshot of Amazon.com", "Open Amazon.com and take a screenshot"):
        assert D.page_should_open(goal, inter) is True, goal
    assert "elif browser_url and deliverable.page_should_open(goal, BROWSER_INTERACTIVE_ACTION_REGEX):" in MAIN


def test_a_reply_the_plan_wrote_before_reading_is_not_the_answer():
    assert D.plan_reply_is_stale([]) is False
    assert D.plan_reply_is_stale([{"action": "semantic_plan"}, {"action": "speculative_plan_step"}]) is False
    assert D.plan_reply_is_stale([{"action": "run_tool", "tool": "browser_navigate"}]) is True
    loop = MAIN[MAIN.index("candidate_step = plan_steps_remaining.pop(0)"):][:900]
    assert 'speculative_decision.get("action") == "respond" and deliverable.plan_reply_is_stale(trace)' in loop


# ------------------------------------------------------------------------------------------ the writing lane
def test_the_writing_lane_compiles_for_a_text_and_reads_its_link():
    tools = {"browser_session_open", "browser_navigate", "browser_extract", "browser_close"}
    wf = D.compile_compose(RUN_561, tools, "", "")
    assert wf["workflow"] == "compose.text" and wf["evidence"] == "captured" and wf["steps"][0]["tool"] == "__compose__"
    args = wf["steps"][0]["args"]
    assert args["urls"] == ["https://github.com/openfist-ai/openfist"] and args["discord"] is True
    assert args["channel"] == "announcements" and args["kind"] == D.TEXT
    assert D.compile_compose(RUN_561, set(), "", "")["steps"][0]["args"]["unread"] == ["https://github.com/openfist-ai/openfist"]
    assert D.compile_compose("write up a summary of my job search from my documents", tools) is None   # his files: the readers' roads
    assert D.compile_compose("write a post on reddit about my mod", tools) is None                      # a post we can't make
    assert D.compile_compose("write a poem in notepad", tools) is None
    assert D.compile_compose("restart den-pc", tools) is None
    assert D.channel_named("post it in #general please") == "general"


def test_the_writing_lane_is_wired_right_after_the_owners_phrases():
    chain = MAIN[MAIN.index("def compile_host_fast_path_workflow("):]
    owner = chain.index("_owner_wf = compile_owner_workflow(goal, host_tools_set)")
    compose = chain.index("deliverable.compile_compose(goal, host_tools_set, _recent_context, _owner_block)")
    assert owner < compose < chain.index("content_find.compile_content_find(")
    assert '"__compose__": deliverable.run_step' in MAIN
    assert "COPY deliverable.py /app/deliverable.py" in DOCKERFILE
    assert '"compose.text": {' in REGISTRY


README = ("OpenFist\nA local AI agent that does real work on your own computer, on one graphics card, without sending your data "
          "anywhere. It opens programs, reads files, drives a browser and checks its own work. " * 3)


def _ports(db, chat_replies, pages=None, posted=None):
    pages = pages if pages is not None else {"https://github.com/openfist-ai/openfist": README}
    calls, prompts = [], []

    async def execute_tool(tool, args, timeout_seconds=30):
        calls.append(tool)
        assert D.unrequested_act(tool, args, RUN_561) == ""          # the lane only reads
        if tool == "browser_session_open":
            return {"ok": True, "result": {"ok": True, "result": {"ok": True, "session_id": "s1"}}}
        if tool == "browser_navigate":
            url = args["url"]
            return {"ok": True, "result": {"ok": True, "result": {"ok": True, "status_code": 200 if url in pages else 404, "title": "GitHub - openfist"}}}
        if tool == "browser_extract":
            assert args["mode"] == "readable"
            return {"ok": True, "result": {"ok": True, "result": {"ok": True, "value": next(iter(pages.values()), "")}}}
        return {"ok": True}

    async def chat(messages):
        prompts.append(messages[-1]["content"])
        return {"message": {"content": chat_replies.pop(0)}}

    async def execute_owner_tool(tool, args, timeout_seconds=30):
        if posted is not None:
            posted.append((tool, args))
        return {"ok": True, "result": {"ok": True, "channel": args.get("channel"), "server": "OpenFist", "bytes_out": len(args.get("text", ""))}}

    return SimpleNamespace(execute_tool=execute_tool, chat=chat, db_path=str(db), execute_owner_tool=execute_owner_tool,
                           record_egress=None), calls, prompts


def _compose(goal, ports):
    wf = D.compile_compose(goal, {"browser_session_open", "browser_navigate", "browser_extract", "browser_close"}, "", "")
    return asyncio.run(D.run_step(wf["steps"][0], wf, run_id="561", ports=ports))


def test_run_561_reads_the_readme_writes_the_announcement_and_keeps_it_for_post_it(tmp_path):
    db = tmp_path / "m.db"
    CD.put(db, "connected_at", "2026-12-05T17:00:00Z")
    text = "**OpenFist is public.** A local AI agent that does real work on your own computer: https://github.com/openfist-ai/openfist"
    ports, calls, prompts = _ports(db, ["Here is your announcement:\n\n" + text])
    out = _compose(RUN_561, ports)
    assert out["ok"] is True and out["public"]["pages_read"] == 1
    assert calls[:3] == ["browser_session_open", "browser_navigate", "browser_extract"] and "browser_close" in calls
    assert "does real work on your own computer" in prompts[0] and RUN_561 in prompts[0] and "under 1800 characters" in prompts[0]
    assert out["summary"].startswith("**OpenFist is public.**")                     # the preamble is gone
    assert out["summary"].endswith("Say **post it** and I'll post this in #announcements.")
    assert CD.get(db, "draft_text") == text and CD.get(db, "draft_channel") == "announcements"

    posted = []
    ports2, _, _ = _ports(db, [], posted=posted)
    res = asyncio.run(CD.run_step({"args": CD.parse_request("post it")}, {}, run_id="562", ports=ports2))
    assert res["ok"] is True and posted == [("discord_post", {"channel": "announcements", "text": text})]
    assert CD.get(db, "draft_text") == ""                                           # posted once, then gone
    again = asyncio.run(CD.run_step({"args": CD.parse_request("post it")}, {}, run_id="563", ports=ports2))
    assert again["ok"] is False and "no draft" in again["summary"]


def test_a_placeholder_is_written_again_and_an_unread_page_is_said(tmp_path):
    ports, _, prompts = _ports(tmp_path / "m.db", ["OpenFist v1.0 adds [Insert key feature]!", "OpenFist v1.0 is out."], pages={})
    out = _compose("write a tweet about this release: https://example.com/release-notes", ports)
    assert out["summary"].startswith("OpenFist v1.0 is out.") and len(prompts) == 2
    assert "couldn't read https://example.com/release-notes" in out["summary"]


def test_a_reply_to_nothing_asks_what_it_answers(tmp_path):
    ports, calls, prompts = _ports(tmp_path / "m.db", [])
    out = _compose(RUN_560, ports)
    assert out["ok"] is True and out["summary"].startswith("A reply to what?") and not calls and not prompts


def test_discord_not_connected_still_gives_the_text(tmp_path):
    ports, _, _ = _ports(tmp_path / "m.db", ["The announcement."])
    out = _compose(RUN_561, ports)
    assert out["summary"].startswith("The announcement.") and "isn't connected" in out["summary"]


def test_write_and_post_on_discord_posts_and_a_later_plain_text_clears_the_draft(tmp_path):
    db = tmp_path / "m.db"
    CD.put(db, "connected_at", "2026-12-05T17:00:00Z")
    CD.put(db, "announce_channel", "announcements")
    posted = []
    ports, _, _ = _ports(db, ["v1.0 is out."], posted=posted)
    out = _compose("write an announcement on discord about the v1.0 release", ports)
    assert out["ok"] is True and posted == [("discord_post", {"channel": "announcements", "text": "v1.0 is out."})]
    CD.put(db, "draft_text", "an old draft")
    ports, _, _ = _ports(db, ["A haiku."])
    _compose("write me a haiku about rain", ports)
    assert CD.get(db, "draft_text") == ""                                           # "post it" can't post the old one now


@pytest.mark.parametrize("phrase,channel", [("post it", ""), ("ok, post that in #general", "general"),
                                            ("looks good, send it to discord", ""), ("post it now.", "")])
def test_post_it_means_the_draft(phrase, channel):
    assert CD.parse_request(phrase) == {"action": "post", "channel": channel, "text": "", "draft": True}
    assert CD.parse_request("post it on reddit") is None


# ------------------------------------------------------------------------------------------ the page reader
PAGE = ("<html><head><title>GitHub - openfist-ai/openfist</title></head><body>"
        "<nav><a href='/login'>Sign in</a><a href='/features'>Products</a><a href='/copilot'>Copilot</a></nav>"
        "<header><img src='x.png'><span>Repository navigation</span></header>"
        "<main><div>Code Issues Pull requests</div><article class='markdown-body'><h1>OpenFist</h1>"
        "<p>" + "A local AI agent that does real work on your own computer. " * 12 + "</p></article></main>"
        "<footer>Terms Privacy</footer></body></html>")


def test_a_page_is_read_as_its_content_not_its_menus():
    import host_control_main as H
    doc = H.extract_browser_document(PAGE, "https://github.com/openfist-ai/openfist")
    assert doc["readable"].startswith("GitHub - openfist-ai/openfist\nOpenFist\nA local AI agent")
    assert "Sign in" not in doc["readable"] and "Copilot" not in doc["readable"] and "Terms" not in doc["readable"]
    plain = H.extract_browser_document("<html><body><p>" + "words " * 30 + "</p><nav>Home</nav></body></html>", "https://x.test")
    assert plain["main_text"] == "" and "Home" in plain["readable"]          # no article, no main: the whole page, as before
    short = H.extract_browser_document("<html><body><nav>Menu</nav><article>Byline</article><p>" + "body " * 120 + "</p></body></html>", "https://y.test")
    assert short["main_text"] == "" and "body" in short["readable"]           # a tiny <article> is not the content


def test_a_model_that_never_answers_gets_a_plain_reason(tmp_path, monkeypatch):
    """Run 562: the 26B model was cold, the write timed out and the reply was "That didn't work:" and nothing else."""
    monkeypatch.setattr(D, "WRITE_TIMEOUT", 0.01)

    async def slow(messages):
        await asyncio.sleep(1)
    ports, _, _ = _ports(tmp_path / "m.db", [])
    ports.chat = slow
    out = _compose("write a tweet about OpenFist going public", ports)
    assert out["ok"] is False and "still loading or busy" in out["summary"]

