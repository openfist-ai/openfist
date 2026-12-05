"""§11ax — when OpenFist does not know something, it reads. It does not guess twenty times.

2026-09-12. The owner asked:

    "In Windows, is there a way to force a window that is always-on-top back to normal? Maybe
     there is a powershell script that can force a window process to normal? The process I'm
     thinking of is claude.exe, which has around 10 processes running."

    INTAKE : goal_type=desktop_control (0.82)
    PLAN   : "Launch PowerShell to investigate the window state issue" -> app_launch powershell.exe
    ... 20 steps of Get-Process guesses, every one ok=true with empty output ...
    ANSWER : "I cannot force a window to normal using the available tools."   (5 minutes, 0/2)

Another assistant answered in eight seconds by reading 35 sources. Nothing was wrong with the
network: OpenFist searches the web in 1.9 s. Four things were wrong, one per section below.
"""
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as mod  # noqa: E402
import memory_manager as mm  # noqa: E402

THE_GOAL = ("In Windows, is there a way to force a window that is always-on-top back to normal? "
            "Maybe there is a powershell script that can force a window process to normal? "
            "The process I'm thinking of is claude.exe, which has around 10 processes running.")

SEARCH_TOOLS = {"browser_session_open", "browser_navigate", "browser_extract", "browser_close"}


def route(goal, tools=None):
    workflow = mod.compile_host_fast_path_workflow(
        goal,
        host_tools_set=set(SEARCH_TOOLS if tools is None else tools),
        capability_preflight={"blocked": False},
    )
    return (workflow or {}).get("workflow", "")


# ---------------------------------------------------------------------------
# 1. A question is not a command
# ---------------------------------------------------------------------------

def test_the_question_that_took_five_minutes_is_research():
    assert route(THE_GOAL) == "research.web"


def test_the_question_may_sit_in_the_middle_of_the_sentence():
    # It opened with a scene-setting clause -- "In Windows, is there a way to..." -- and an
    # anchored pattern walks straight past it. People do not start with the question.
    assert mod.goal_is_research_question(THE_GOAL)
    assert mod.goal_is_research_question("On my Mac, how do I remap caps lock?")
    assert mod.goal_is_research_question("Quick one: what's the best way to rotate these logs?")


def test_questions_about_this_machine_are_researched_not_recalled():
    # The words "window", "process" and "powershell" are what dragged this onto the
    # desktop_control rail. A question about the owner's own software wants a specific,
    # current answer, not the model's recollection.
    for goal in [
        "why does my NVMe drive show the wrong capacity",
        "how do I stop a Windows service from restarting itself",
        "is there a way to make Chrome forget a saved password",
        "how do I get rid of the registry key that reinstalls this driver",
    ]:
        assert route(goal) == "research.web", goal


def test_an_order_is_still_an_order():
    for goal in [
        "open notepad and type hello",
        "how much disk space is on my system",
        "what programs are running right now",
        "how do I open notepad -- just do it",
    ]:
        assert route(goal) != "research.web", goal


def test_research_does_not_swallow_the_other_lanes():
    assert route("what is a monad in functional programming") == "llm.knowledge_synthesis"
    assert route("how does a bloom filter work") == "llm.knowledge_synthesis"
    # H7.6 (11et.3): a today question is searched AND its top pages read, so the answer is the weather, not links to it
    assert route("look up the weather in Seattle") == "research.web"
    assert route("show a picture of Jaxon Smith-Njigba") == "browser.search_and_extract"


# ---------------------------------------------------------------------------
# 2. Research is one retrieval burst and one synthesis, not a loop
# ---------------------------------------------------------------------------
# Retrieval is cheap (~0.5s a query); a planner round-trip to the local model is ~12s. Agentic
# research pays a round-trip per source, which is the whole five minutes.

def test_several_phrasings_go_out_not_one():
    queries = mod.research_query_variants(THE_GOAL)
    assert len(queries) >= 3, "one query is one opinion"
    assert len(set(q.lower() for q in queries)) == len(queries)


def test_the_query_is_the_question_not_the_paragraph():
    # His message was three sentences: the question, a guess at the answer, and a note about how
    # many processes are running. Searching all of it matches nothing.
    core = mod.research_question_core(THE_GOAL)
    assert core == "force a window that is always-on-top back to normal"
    for q in mod.research_query_variants(THE_GOAL):
        assert len(q) < 110, q
        assert "claude.exe, which has around" not in q


def test_it_asks_where_the_answer_actually_lives():
    queries = " | ".join(mod.research_query_variants(THE_GOAL))
    assert "site:learn.microsoft.com" in queries
    assert "site:stackoverflow.com" in queries


def test_the_workflow_reads_then_thinks_once():
    workflow = mod.compile_host_fast_path_workflow(
        THE_GOAL, host_tools_set=set(SEARCH_TOOLS), capability_preflight={"blocked": False})
    tools = [s["tool"] for s in workflow["steps"]]
    assert tools.count("__llm_generate__") == 1, "one synthesis pass, not one per source"
    assert tools.count("browser_extract") >= 3, "several sources pooled before thinking"
    assert "__research_read__" in tools
    assert workflow["evidence"] == "captured", "a verdict would cost more than the research did"


def test_a_refused_engine_does_not_cost_the_whole_answer():
    workflow = mod.compile_host_fast_path_workflow(
        THE_GOAL, host_tools_set=set(SEARCH_TOOLS), capability_preflight={"blocked": False})
    fetches = [s for s in workflow["steps"] if s["tool"] in {"browser_navigate", "browser_extract"}]
    assert fetches and all(s.get("optional") for s in fetches)


def test_the_answer_is_the_script_not_a_list_of_links():
    workflow = mod.compile_host_fast_path_workflow(
        THE_GOAL, host_tools_set=set(SEARCH_TOOLS), capability_preflight={"blocked": False})
    prompt = [s for s in workflow["steps"] if s["tool"] == "__llm_generate__"][0]["args"]["prompt"]
    assert "complete and runnable" in prompt
    assert "source URLs you used" in prompt
    assert "{{research_digest}}" in prompt


# ---------------------------------------------------------------------------
# 3. Reading beats trying again — so it is the FIRST thing tried, not the fourth
# ---------------------------------------------------------------------------

def test_research_is_the_first_rung_when_stuck():
    for failure_class in ("dead_end", "unknown"):
        ladder = mod.FAILURE_POLICY_MATRIX[failure_class]
        assert ladder[0] == "web_research", (failure_class, ladder)


def test_the_escalation_runs_the_search_instead_of_advising_one():
    src = Path(REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    block = src[src.index('elif escalation == "web_research":'):]
    block = block[:block.index('elif escalation == "recycle_and_retry":')]
    assert "execute_host_fast_path_workflow(" in block, "run the fan-out, do not describe it"
    assert "research_answer" in block
    # It used to hand the stuck model browsing instructions and an empty session -- one planner
    # round-trip per source, by the same model that was already guessing. (Comments stripped: the
    # one above the code names the old approach on purpose.)
    code = "\n".join(line for line in block.splitlines() if not line.lstrip().startswith("#"))
    assert "browser_session_open" not in code


def test_a_stuck_imperative_is_turned_into_a_question_so_it_can_be_researched():
    assert mod.goal_is_research_question(mod._research_goal_text("force the claude window out of always-on-top"))
    assert mod._research_goal_text(THE_GOAL).startswith("In Windows")


# ---------------------------------------------------------------------------
# 4. "ok" is not "progress"
# ---------------------------------------------------------------------------
# Every Get-Process guess returned ok=true with EMPTY output, and every one reset the dead-end
# counter -- so the run never noticed it was learning nothing, and never escalated at all.

def test_a_tool_that_says_nothing_has_a_digest_of_nothing():
    assert mod.tool_output_digest({"ok": True, "result": {"stdout": ""}}) == ""
    assert mod.tool_output_digest({"ok": True}) == ""
    assert mod.tool_output_digest(None) == ""


def test_the_same_answer_dressed_differently_is_the_same_answer():
    a = mod.tool_output_digest({"ok": True, "result": {"stdout": "PID 4932  claude"}})
    b = mod.tool_output_digest({"ok": True, "result": {"stdout": "PID 4932\n\n  claude  "}})
    c = mod.tool_output_digest({"ok": True, "result": {"stdout": "PID 5100  claude"}})
    assert a and a == b, "whitespace is not information"
    assert a != c


def test_the_loop_counts_no_new_information_as_a_dead_end():
    # 11bg renamed the local from _no_new_information to _progress, because the question is now
    # "did this move us forward", which an effectful tool answers yes to whatever it printed.
    # Pin the behaviour, not the variable name.
    src = Path(REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    block = src[src.index("_OBSERVATIONAL_TOOLS = {"):]
    block = block[:block.index("elif last_action in {\"respond\", \"verify\"}")]
    assert "tool_result_is_progress(" in block
    assert "dead_end_streak += 1" in block, "a step that tells us nothing must count against us"
    assert "elif not _progress:" in block


# ---------------------------------------------------------------------------
# 5. A pasted answer is not a lesson
# ---------------------------------------------------------------------------
# He pasted another assistant's write-up. `\b(?:always|from now on)\s+(.*)` matched the word
# "Always" inside "...try its Always On Top feature (Win + Ctrl + T)" -- mid-article -- and created
# a process called "on-top-feature-win" triggered by "on top feature win". Pasting it again then
# failed with "Process 'on-top-feature-win' already exists".

PASTED = (
    "I asked another AI and it solved the need for me. Yes. You can force a window out of "
    "always-on-top (remove the WS_EX_TOPMOST style) with a short PowerShell snippet that calls "
    "SetWindowPos using HWND_NOTOPMOST. Add-Type -TypeDefinition $sig. "
    "If PowerToys is installed, you can also try its Always On Top feature (Win + Ctrl + T by "
    "default) on the Claude window - it can toggle the state both ways. Restarting Claude usually "
    "restores normal behavior until the next problematic relaunch."
)


def test_the_paste_that_became_a_bogus_skill_is_not_a_teach_command():
    assert mm.detect_teach_intent(PASTED) is None


def test_the_keyword_must_open_the_message():
    # "Always open notepad when I say standup" is a lesson. "...try its Always On Top feature"
    # is prose that happens to contain the word.
    assert mm.detect_teach_intent("always open notepad when I say standup") is not None
    assert mm.detect_teach_intent("I tried its Always On Top feature and it worked") is None


def test_real_teach_commands_still_work():
    for goal in [
        'when I say "deploy", run FINISH.cmd',
        "from now on use dark mode",
        "remember that my server is called desk-pc",
    ]:
        assert mm.detect_teach_intent(goal) is not None, goal


def test_the_three_shapes_of_a_paste_are_each_enough():
    assert mm._looks_like_pasted_document("x" * 500)                       # too long to be a command
    assert mm._looks_like_pasted_document("do this:\n```\ncode\n```")      # carries code
    assert mm._looks_like_pasted_document("I asked another AI and it said to always reboot")
    assert not mm._looks_like_pasted_document("always open notepad when I say standup")


# ---------------------------------------------------------------------------
# 6. §11ax.1 — read the sources; hand back something runnable
# ---------------------------------------------------------------------------
# First version live: it researched, and returned LINKS. "I'd still prefer an answer with a script
# I can execute or that it can execute on my behalf."
#
# The cause was in the digest: it pooled search-result SNIPPETS -- title, url, 300 characters. No
# model writes a working PowerShell script from four 300-character blurbs, so it did the only
# honest thing left and handed back the links. "Searching 35 sources" means FETCHING them.

ANSWER_WITH_SCRIPT = '''Here is the fix.

```powershell
$sig = @'
using System; using System.Runtime.InteropServices;
public class WT { [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr a, int x, int y, int cx, int cy, uint f); }
'@
Add-Type -TypeDefinition $sig
$h = (Get-Process claude -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 }).MainWindowHandle
if ($h) { [WT]::SetWindowPos($h, [IntPtr](-2), 0, 0, 0, 0, 0x0013) }
```

HWND_NOTOPMOST (-2) clears the topmost flag.
Source: https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-setwindowpos
'''


def _research_workflow():
    return mod.compile_host_fast_path_workflow(
        THE_GOAL, host_tools_set=set(SEARCH_TOOLS) | {"run_script"},
        capability_preflight={"blocked": False})


def test_the_pages_are_fetched_not_just_the_result_list():
    steps = [s["tool"] for s in _research_workflow()["steps"]]
    assert "__research_read__" in steps, "snippets are a bibliography, not an answer"
    assert "__research_digest__" not in steps, "the snippet-only digest is what returned links"
    # The read step runs while the session is still open, because it reuses it.
    assert steps.index("__research_read__") < steps.index("browser_close")


class _Reader:
    """The host, faked for research_read: sessions, navigates and extracts over a dict of url -> page text."""

    def __init__(self, pages):
        self.pages, self.at, self.calls = pages, {}, []

    async def __call__(self, tool, args, timeout_seconds=0):
        self.calls.append((tool, dict(args)))
        if tool == "browser_session_open":
            sid = f"s{len(self.calls)}"
            return {"ok": True, "session_id": sid}
        if tool == "browser_navigate":
            self.at[args["session_id"]] = args["url"]
            return {"ok": args["url"] in self.pages}
        if tool == "browser_extract":
            return {"ok": True, "value": self.pages.get(self.at.get(args["session_id"]), "")}
        return {"ok": True}


def _read(site, results, **args):
    import asyncio
    import logging
    import research_read
    reader = _Reader(site)
    context = {"research_1": {"value": results}}
    step = {"args": {"count": 1, "max_pages": 4, **args}}
    err, ok = asyncio.run(research_read.run(step, context, reader, lambda r: r, 25, logging.getLogger("t")))
    return err, ok, context, reader


def test_a_page_that_yields_nothing_is_not_counted_as_a_source():
    long_page = "How to do it.\n" + "A real paragraph about the fix. " * 30
    results = [{"url": "https://a.example/fix", "title": "The fix", "snippet": "fix"},
               {"url": "https://b.example/wall", "title": "Cookie wall", "snippet": "accept cookies"}]
    err, ok, ctx, reader = _read({"https://a.example/fix": long_page, "https://b.example/wall": "Accept cookies"}, results)
    assert not err and ok and ctx["research_pages_read"] == 1 and ctx["research_source_count"] == 2
    assert "The fix" in ctx["research_digest"] and "Cookie wall" not in ctx["research_digest"]   # a cookie wall is no source
    assert {a["mode"] for t, a in reader.calls if t == "browser_extract"} == {"readable"}          # the page's words, not a preview
    err, ok, ctx, _ = _read({}, results)
    assert ok and "SEARCH RESULT ONLY" in ctx["research_digest"]                                   # say so when only snippets were left


def test_a_visible_browser_is_asked_for_when_the_step_says_so():
    """11et.10: eBay's page in a hidden browser was "Something went wrong"; in a visible one, 119 prices."""
    import research_read
    page = "MacBook Pro M4 Max 64GB 1TB\n$3,100.00\n" + "listing words " * 60
    err, ok, ctx, reader = _read({"https://www.ebay.com/sch/i.html?_nkw=mbp": page}, [],
                                 pages=[{"url": "https://www.ebay.com/sch/i.html?_nkw=mbp", "title": "eBay"}], page_browser="chromium",
                                 page_headless=False, prices=True)
    opened = [a for t, a in reader.calls if t == "browser_session_open"]
    assert opened[0] == {"browser": "chromium", "headless": False} and ctx["research_pages_read"] == 1
    assert [a["timeout_ms"] for t, a in reader.calls if t == "browser_wait"] == [research_read.VISIBLE_SETTLE_MS]


def test_named_pages_are_read_first_in_a_real_browser_and_cut_to_their_prices():
    """11et.5 (H7 live check, runs 475-478): store search pages draw their listings with script."""
    store = "\n".join(["Skip to content", "Deals", "Sign in"] * 40 + ["MacBook Pro M4 Max 64GB 1TB, used", "$2,899.00", "Free shipping",
                                                                       "MacBook Pro M4 Max 64GB 1TB, new", "$3,499.00"])
    import research_read
    err, ok, ctx, reader = _read({"https://store.example/s?k=mbp": store}, [],
                                 pages=[{"url": "https://store.example/s?k=mbp", "title": "Store search"}], page_browser="chromium", prices=True)
    assert not err and ok and ctx["research_pages_read"] == 1
    opened = [a for t, a in reader.calls if t == "browser_session_open"]
    assert opened[0]["browser"] == "chromium" and opened[0]["headless"] is True                    # hidden unless asked
    assert [a["timeout_ms"] for t, a in reader.calls if t == "browser_wait"] == [research_read.SETTLE_MS]
    assert "$2,899.00" in ctx["research_digest"] and "MacBook Pro M4 Max 64GB 1TB, used" in ctx["research_digest"]
    assert ctx["research_digest"].count("Sign in") <= 3                                            # the listings, not 40 nav bars
    assert [t for t, _ in reader.calls].count("browser_close") == 1


def test_the_prompt_forbids_answering_with_links():
    prompt = [s for s in _research_workflow()["steps"]
              if s["tool"] == "__llm_generate__"][0]["args"]["prompt"]
    assert "Never reply with only links." in prompt
    assert "```powershell" in prompt, "name the fence so the script can be found again"
    assert "No placeholders" in prompt


# --- the script becomes a file, and then an offer --------------------------

def test_the_script_is_pulled_out_of_the_answer():
    found = mod.extract_runnable_script(ANSWER_WITH_SCRIPT)
    assert found and found["language"] == "powershell" and found["extension"] == ".ps1"
    assert "SetWindowPos" in found["script"]
    assert "```" not in found["script"]


def test_an_untagged_fence_is_not_treated_as_runnable():
    # An untagged block is usually sample output or a registry path. Guessing how to execute it
    # is how you run the wrong thing.
    assert mod.extract_runnable_script("```\nHKLM\\Software\\Foo\n```") is None
    assert mod.extract_runnable_script("Just use PowerToys instead.") is None
    assert mod.extract_runnable_script("```powershell\nls\n```") is None, "too short to be the answer"


def test_the_script_is_saved_only_when_there_is_one():
    save = [s for s in _research_workflow()["steps"] if s["tool"] == "__workspace_write__"][0]
    assert save["when"] == {"context_present": "research_script"}, "never write an empty file"
    assert save.get("optional") is True


def test_the_inverse_guard_exists_and_skips_when_empty():
    assert mod.context_path_is_empty({"research_script": ""}, "research_script") is True
    assert mod.context_path_is_empty({"research_script": "x"}, "research_script") is False


# --- "run it" -------------------------------------------------------------

def test_run_it_runs_the_script_that_was_just_handed_over():
    found = mod.extract_runnable_script(ANSWER_WITH_SCRIPT)
    mod.remember_research_script({"script": found["script"], "language": found["language"],
                                  "path": "force_a_window.ps1", "question": THE_GOAL})
    workflow = mod.compile_host_fast_path_workflow(
        "run it", host_tools_set={"run_script"}, capability_preflight={"blocked": False})
    assert workflow["workflow"] == "research.run_script"
    assert workflow["steps"][0]["tool"] == "run_script"
    assert "SetWindowPos" in workflow["steps"][0]["args"]["script"]


def test_running_researched_code_always_asks_first():
    # It came off the internet minutes ago and is about to run on his machine.
    found = mod.extract_runnable_script(ANSWER_WITH_SCRIPT)
    mod.remember_research_script({"script": found["script"], "language": "powershell",
                                  "path": "force_a_window.ps1", "question": THE_GOAL})
    workflow = mod.compile_host_fast_path_workflow(
        "run it", host_tools_set={"run_script"}, capability_preflight={"blocked": False})
    prompt = workflow["requires_confirmation"]
    assert prompt, "no silent execution of researched code"
    # The prompt names the task, not the first 90 characters of his own rambling question.
    assert "force a window that is always-on-top back to normal" in prompt
    assert "Maybe there is a powershell script" not in prompt


def test_run_it_means_only_that_script():
    found = mod.extract_runnable_script(ANSWER_WITH_SCRIPT)
    mod.remember_research_script({"script": found["script"], "language": "powershell",
                                  "path": "p.ps1", "question": THE_GOAL})
    for goal in ["run notepad", "run it and delete everything", "run the backup job"]:
        workflow = mod.compile_host_fast_path_workflow(
            goal, host_tools_set={"run_script"}, capability_preflight={"blocked": False})
        assert (workflow or {}).get("workflow") != "research.run_script", goal


def test_run_it_does_nothing_when_nothing_was_researched():
    mod.remember_research_script({})
    workflow = mod.compile_host_fast_path_workflow(
        "run it", host_tools_set={"run_script"}, capability_preflight={"blocked": False})
    assert (workflow or {}).get("workflow") != "research.run_script"


# ---------------------------------------------------------------------------
# 7. §11ax.2 / §11ay — retrieval that actually retrieves, and a script you can copy
# ---------------------------------------------------------------------------
# Second live run, 2026-09-12. It researched, it produced code — and the footer read
# "0 result(s), none of whose pages could be read", the answer said "No source URLs were used",
# it recommended SendKeys F11 (which does not clear WS_EX_TOPMOST), and underneath it all:
# "Results: 2/2 criteria met", "11/11 steps succeeded".

def test_the_searches_are_spread_across_engines():
    # Four rapid queries at ONE engine is a burst, and a burst gets a challenge page. All four
    # DuckDuckGo fetches returned ok=true with zero results.
    urls = [s["args"]["url"] for s in _research_workflow()["steps"]
            if s["tool"] == "browser_navigate" and "url" in s.get("args", {})]
    assert any("duckduckgo" in u for u in urls)
    assert any("bing" in u for u in urls), "one engine refusing must not empty the whole run"


def test_retrieving_nothing_is_a_failed_run_not_a_thin_one():
    err, ok, ctx, _ = _read({}, [])
    assert err.startswith("every search came back empty") and ok is False and ctx["research_source_count"] == 0
    main = Path(REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    block = main[main.index('if tool_name == "__research_read__":'):][:900]
    assert "if _rr_error:" in block and "break" in block, "zero results must stop the workflow"
    # Otherwise the model is handed an empty digest and a question -- and a model handed a
    # question answers it, from memory, with '11/11 steps succeeded' printed underneath.


def test_an_unsourced_answer_is_never_presented_as_research():
    answer = mod.summarize_fast_path_result({
        "workflow": {"workflow": "research.web",
                     "inputs": {"question": THE_GOAL, "queries": ["a", "b"]}},
        "ok": False,
        "context": {"research_answer": "Use SendKeys F11.",
                    "research_source_count": 0, "research_pages_read": 0},
    })
    assert "have not researched this" in answer
    assert "SendKeys" not in answer, "a recollection dressed as research is worse than no answer"


def test_a_real_research_answer_still_comes_through():
    answer = mod.summarize_fast_path_result({
        "workflow": {"workflow": "research.web",
                     "inputs": {"question": THE_GOAL, "queries": ["a"]}},
        "ok": True,
        "context": {"research_answer": "```powershell\nSetWindowPos ...\n```",
                    "research_source_count": 5, "research_pages_read": 3,
                    "research_script_path": "fix.ps1"},
    })
    assert "SetWindowPos" in answer
    assert "read 3 page(s) of 5 result(s)" in answer
    assert "run it" in answer, "the offer to execute has to reach him"


# --- the fence ------------------------------------------------------------

UNFENCED = '''Get-Process -Name "claude" | ForEach-Object {
    $process = $_
    $windowHandle = $process.MainWindowHandle
    if ($windowHandle -ne [System.IntPtr]::Zero) {
        Add-Type -AssemblyName System.Windows.Forms
    }
}

This script attempts to iterate through all processes named "claude".

The primary caveat is that "always-on-top" is controlled by the application.
'''


def test_an_unfenced_script_is_repaired():
    # The model wrote it with no fence at all, and three things broke at once: no Copy button,
    # the UI's inline-math rule ate every $variable, and nothing was saved to a file.
    fixed = mod.ensure_answer_script_is_fenced(UNFENCED)
    assert fixed.startswith("```powershell\n")
    found = mod.extract_runnable_script(fixed)
    assert found and "Get-Process" in found["script"]


def test_the_repair_never_swallows_the_explanation():
    found = mod.extract_runnable_script(mod.ensure_answer_script_is_fenced(UNFENCED))
    assert "This script attempts" not in found["script"]
    assert "primary caveat" not in found["script"]
    assert "The primary caveat" in mod.ensure_answer_script_is_fenced(UNFENCED)


def test_the_repair_leaves_good_answers_alone():
    good = "```powershell\nGet-Process a\nGet-Process b\nGet-Process c\n```\n\nprose here"
    assert mod.ensure_answer_script_is_fenced(good) == good
    prose = "Just use PowerToys, press Win+Ctrl+T."
    assert mod.ensure_answer_script_is_fenced(prose).strip() == prose


def test_an_unclosed_fence_is_closed():
    # An unclosed fence makes the renderer pair the wrong ends and wrap the explanation instead
    # of the script -- which is what put prose under the Copy button.
    assert mod.ensure_answer_script_is_fenced("```powershell\nGet-Process x").count("```") == 2


def test_two_lines_of_something_shell_ish_is_not_a_script():
    assert not mod.ensure_answer_script_is_fenced("Get-Process claude\nls\n").startswith("```")


# --- the renderer ---------------------------------------------------------

def test_single_dollar_math_is_gone_from_the_renderer():
    # `$process = $_` is a perfectly good inline-math match, and KaTeX duly typeset it:
    # the answer rendered as *process =_* in serif italics. Every shell variable in this app
    # is a $, and so is every price.
    js = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    assert "Inline math: $...$" not in js
    assert "mathSlots.push({ tex: tex.trim(), display: false })" not in js
    # Display math still works; that is what real LaTeX uses anyway.
    assert "mathSlots.push({ tex: tex.trim(), display: true })" in js


def test_fenced_code_is_still_extracted_before_anything_else_touches_it():
    js = (REPO / "openfist-service" / "static" / "main-ui.js").read_text(encoding="utf-8")
    body = js[js.index("function formatRichText(raw)"):]
    body = body[:body.index("let s = escapeHtml(raw);")]
    assert body.index("codeSlots.push") < body.index("mathSlots.push"), \
        "code fences come out first, or math eats the shell variables inside them"


# ---------------------------------------------------------------------------
# 8. §11ay.1 — the Copy button belongs on the script, not on the explanation
# ---------------------------------------------------------------------------
# Third live run, 2026-09-13. The research worked (a real source, pinpane.com) and the code was
# good — but the model wrote the script BARE and fenced the EXPLANATION, so the Copy button sat on
# three sentences of prose while the script, the only part worth copying, was loose text.
#
# The first repair only scanned from the first non-empty line, so one lead-in sentence
# ("Here is a script that will do it:") made it give up.

HIS_CASE = '''Here is a script that will do it:

Get-Process -Name "claude" | ForEach-Object {
    $windowHandle = $_.MainWindowHandle
    if ($windowHandle -ne [System.IntPtr]::Zero) {
        [Win32]::SetWindowPos($windowHandle, -2, 0, 0, 0, 0, 0x0013)
    } else {
        Write-Warning "Could not find a primary window handle."
    }
}

```
This PowerShell script attempts to locate the window.
The caveat that actually matters is that it reverts on relaunch.
SOURCE: https://pinpane.com/how-to-keep-window-on-top
```
'''


def test_the_script_gets_the_fence_even_behind_a_lead_in_sentence():
    fixed = mod.ensure_answer_script_is_fenced(HIS_CASE)
    found = mod.extract_runnable_script(fixed)
    assert found and found["language"] == "powershell"
    assert "SetWindowPos" in found["script"]
    assert "Here is a script" in fixed, "the lead-in is prose and stays prose"


def test_a_fence_around_prose_is_unwrapped():
    # A Copy button on an explanation is worse than none: it is the button you press when you
    # want the script.
    fixed = mod.ensure_answer_script_is_fenced(HIS_CASE)
    found = mod.extract_runnable_script(fixed)
    assert "This PowerShell script attempts" not in found["script"]
    assert "pinpane.com" not in found["script"]
    assert fixed.count("```") == 2, "exactly one fence, around the code"
    assert "pinpane.com" in fixed, "the source still has to reach him"


def test_an_untagged_fence_around_real_code_is_tagged_not_unwrapped():
    block = "```\nGet-Process claude\nSet-Location C:\\temp\nWrite-Host done\n```\nafter"
    fixed = mod.ensure_answer_script_is_fenced(block)
    assert "```powershell" in fixed
    assert mod.extract_runnable_script(fixed) is not None


def test_prose_is_judged_by_its_lines_not_its_position():
    # Three lines of English never become a code block, wherever they appear.
    assert mod._classify_block("This does a thing.\nIt is useful.\nSee the docs.\n") == ""
    assert mod._classify_block("Get-Process a\nGet-Process b\nGet-Process c\n") == "powershell"
    assert mod._classify_block("sudo apt install x\nsystemctl restart y\ndocker ps\n") == "bash"


def test_the_longest_run_wins_not_the_first():
    text = ("intro\n"
            "Get-Process a\nGet-Process b\nGet-Process c\n"
            "some prose in between\n"
            "$x = 1\n$y = 2\n$z = 3\nWrite-Host $x\nWrite-Host $y\n")
    fixed = mod.ensure_answer_script_is_fenced(text)
    found = mod.extract_runnable_script(fixed)
    assert found and "Write-Host $y" in found["script"], "the bigger block is the script"


def test_the_repair_is_idempotent():
    once = mod.ensure_answer_script_is_fenced(HIS_CASE)
    assert mod.ensure_answer_script_is_fenced(once) == once


# ---------------------------------------------------------------------------
# 11bb - a fence EXISTING is not the same as the script being in it
#
# 2026-09-13, fourth live run. The model opened ```powershell, wrote five lines, closed the
# fence in the MIDDLE of the script, and left the rest -- `$processes | ForEach-Object { ... }`
# -- as loose body text underneath. So the page showed a POWERSHELL block with a Copy button
# over the first third of the script and the remaining two thirds as prose. Copy that button
# and you get a fragment that will not run.
#
# 11ay.1 returned early the moment it found a tagged fence, on the reasoning that a fenced
# script needs no repair. It does, when the model fenced only part of it.
#
# Underneath that was a second miss: the orphaned half scored ZERO code votes, because the
# anchored PowerShell rule only recognises a line that STARTS with an assignment or a cmdlet.
# `$processes | ForEach-Object {` has no `=` and the cmdlet is not first; `$_.MainWindowHandle`
# is a property access. Both read as English, so even after the early return was removed there
# was nothing to find.
# ---------------------------------------------------------------------------

SPLIT_FENCE_ANSWER = '''Here is a PowerShell script that will do it:

```powershell
$processName = "claude.exe"
$processes = Get-Process -Name $processName -ErrorAction SilentlyContinue

if ($processes) {
    # Attempt to activate the main window
    # This relies on the process having a main window handle
    Add-Type -AssemblyName System.Windows.Forms
    $mainWindow = [System.Windows.Forms.Screen]::PrimaryScreen
```

$processes | ForEach-Object {
    # This is a highly speculative attempt. Real window manipulation often requires P/Invoke.
    # We will attempt to activate the main window handle if possible.
    # For a true fix, external tools or Win32 API calls are usually required.
    $_.MainWindowHandle
}

SOURCE: https://pinpane.com/
'''


def _blocks(text):
    import re as _re
    return _re.findall(r"```(\w*)\n(.*?)```", text, _re.DOTALL)


def test_a_split_script_ends_up_in_one_block():
    assert len(_blocks(mod.ensure_answer_script_is_fenced(SPLIT_FENCE_ANSWER))) == 1


def test_the_orphaned_half_is_pulled_into_the_fence():
    inside = "\n".join(b for _, b in _blocks(mod.ensure_answer_script_is_fenced(SPLIT_FENCE_ANSWER)))
    assert "ForEach-Object" in inside
    assert "$_.MainWindowHandle" in inside


def test_the_first_half_is_still_in_the_fence():
    inside = "\n".join(b for _, b in _blocks(mod.ensure_answer_script_is_fenced(SPLIT_FENCE_ANSWER)))
    assert "$processName" in inside
    assert "Add-Type" in inside


def test_the_block_keeps_its_language_tag():
    assert _blocks(mod.ensure_answer_script_is_fenced(SPLIT_FENCE_ANSWER))[0][0] == "powershell"


def test_the_lead_in_sentence_stays_out():
    inside = "\n".join(b for _, b in _blocks(mod.ensure_answer_script_is_fenced(SPLIT_FENCE_ANSWER)))
    assert "Here is a PowerShell script" not in inside


def test_the_source_line_stays_out():
    inside = "\n".join(b for _, b in _blocks(mod.ensure_answer_script_is_fenced(SPLIT_FENCE_ANSWER)))
    assert "SOURCE:" not in inside


def test_repairing_a_split_fence_is_idempotent():
    once = mod.ensure_answer_script_is_fenced(SPLIT_FENCE_ANSWER)
    assert mod.ensure_answer_script_is_fenced(once) == once


def test_an_already_correct_answer_is_left_alone():
    good = ("Run this:\n\n```powershell\n$a = 1\nGet-Process -Name claude\n"
            "Stop-Process -Id $a\n```\n\nThat is all.\n")
    assert mod.ensure_answer_script_is_fenced(good) == good


def test_a_piped_variable_reads_as_powershell():
    assert mod._code_line_language("$processes | ForEach-Object {") == "powershell"


def test_a_property_access_reads_as_powershell():
    assert mod._code_line_language("    $_.MainWindowHandle") == "powershell"
    assert mod._code_line_language("$w.MainWindowTitle") == "powershell"


def test_a_cmdlet_mid_line_reads_as_powershell():
    assert mod._code_line_language("$x = $y | Sort-Object Name") == "powershell"


def test_english_prose_does_not_read_as_powershell():
    for line in (
        "This happens because the window has the WS_EX_TOPMOST style set.",
        "You can remove it, but you need the window handle first.",
        "The usual approach is to call SetWindowPos through P/Invoke.",
        "It costs $5.00 and takes a moment.",
        "Set-up is quick, and the add-on is optional.",
        "Most tools that do this are small utilities rather than built-in commands.",
    ):
        assert mod._code_line_language(line) == "", line


def test_prose_is_still_classified_as_prose():
    prose = ("This happens because the window has the WS_EX_TOPMOST style set.\n"
             "You can remove it, but you need the window handle first.\n"
             "The usual approach is to call SetWindowPos through P/Invoke.\n"
             "Most tools that do this are small utilities rather than commands.")
    assert mod._classify_block(prose) == ""


def test_two_genuinely_separate_blocks_are_not_merged():
    text = ("First, check it:\n\n```powershell\n$p = Get-Process claude\n$p | Format-List\n"
            "Write-Host $p.Id\n```\n\nThen, if that worked, run the fix:\n\n"
            "$h = $p.MainWindowHandle\n[Win32]::SetWindowPos($h, -2, 0, 0, 0, 0, 0x0043)\n"
            "Write-Host \"done\"\n")
    out = mod.ensure_answer_script_is_fenced(text)
    # Prose between them means these are two blocks, not one script split in half.
    assert len(_blocks(out)) == 2


def test_the_fence_mask_tracks_delimiters():
    lines = ["a", "```powershell", "$x = 1", "```", "b"]
    assert mod._fence_line_mask(lines) == [False, True, True, True, False]


# ---------------------------------------------------------------------------
# 11bc - two code blocks, and the here-string that is not prose
#
# 2026-09-13: *"There were 2 code blocks on this last one. 1 of 2 code blocks received the
# formatting."* The second block was the one that mattered -- the Add-Type P/Invoke definition
# that actually clears WS_EX_TOPMOST -- and it rendered as prose.
#
# The body of an Add-Type here-string is C#. `[DllImport("user32.dll")]` and
# `public static extern IntPtr FindWindow(...)` are not PowerShell and never will be, so every
# line of it scored zero, the run broke on the FIRST line after `@'`, and a thirteen-line script
# came out worth one code vote.
#
# The fix is a language fact rather than another pattern: a here-string is ATOMIC. Everything
# between @' (or @") and '@ is literal text belonging to the script, whatever it is written in.
# ---------------------------------------------------------------------------

TWO_BLOCK_ANSWER = '''To force a window out of always-on-top you need its handle and then Win32 API calls (via Add-Type) to attempt restoration.

```powershell
$processName = "claude.exe"
$processes = Get-Process -Name $processName -ErrorAction SilentlyContinue
Write-Host "Found $($processes.Count) processes"
```

Then the actual fix needs P/Invoke:

Add-Type -Namespace Win32 -Name API -MemberDefinition @'
[DllImport("user32.dll")]
public static extern IntPtr FindWindow(string lpClassName, string lpWindowName);

[DllImport("user32.dll")]
public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);

[DllImport("user32.dll")]
public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
'@

$hwnd = [Win32.API]::FindWindow($null, "Claude")
[Win32.API]::SetWindowPos($hwnd, [IntPtr]::new(-2), 0, 0, 0, 0, 0x0043)

SOURCE: https://pinpane.com/
'''


def test_both_code_blocks_are_fenced():
    assert len(_blocks(mod.ensure_answer_script_is_fenced(TWO_BLOCK_ANSWER))) == 2


def test_both_blocks_carry_a_language_tag():
    assert [lang for lang, _ in _blocks(mod.ensure_answer_script_is_fenced(TWO_BLOCK_ANSWER))] == [
        "powershell", "powershell"]


def test_the_pinvoke_definition_is_inside_a_block():
    inside = "\n".join(b for _, b in _blocks(mod.ensure_answer_script_is_fenced(TWO_BLOCK_ANSWER)))
    for token in ("Add-Type", "DllImport", "public static extern", "SetWindowPos", "$hwnd"):
        assert token in inside, token


def test_the_here_string_delimiters_stay_with_their_script():
    inside = "\n".join(b for _, b in _blocks(mod.ensure_answer_script_is_fenced(TWO_BLOCK_ANSWER)))
    assert "@'" in inside and "'@" in inside


def test_the_prose_between_the_blocks_stays_prose():
    inside = "\n".join(b for _, b in _blocks(mod.ensure_answer_script_is_fenced(TWO_BLOCK_ANSWER)))
    assert "Then the actual fix needs P/Invoke" not in inside
    assert "To force a window out of always-on-top" not in inside
    assert "SOURCE:" not in inside


def test_two_blocks_survive_a_second_pass():
    # The check that caught it: _retag was a regex that could not tell an opening fence from a
    # closing one, so on a two-block answer it matched block one's CLOSER as an opener, took the
    # prose between the blocks as the body, called it prose and unwrapped it -- destroying block
    # one's closer and the backticks off block two's ```powershell, which then rendered as the
    # bare word "powershell" over an unfenced script.
    once = mod.ensure_answer_script_is_fenced(TWO_BLOCK_ANSWER)
    assert mod.ensure_answer_script_is_fenced(once) == once


def test_a_language_tag_is_never_left_as_a_bare_word():
    out = mod.ensure_answer_script_is_fenced(mod.ensure_answer_script_is_fenced(TWO_BLOCK_ANSWER))
    for line in out.splitlines():
        assert line.strip() not in {"powershell", "bash"}, line


def test_fences_stay_balanced_through_repeated_passes():
    text = TWO_BLOCK_ANSWER
    for _ in range(4):
        text = mod.ensure_answer_script_is_fenced(text)
        assert text.count("```") % 2 == 0


def test_a_here_string_body_does_not_end_a_code_run():
    script = [
        "Add-Type -Namespace Win32 -Name API -MemberDefinition @'",
        '[DllImport("user32.dll")]',
        "public static extern IntPtr FindWindow(string a, string b);",
        "",
        '[DllImport("user32.dll")]',
        "public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);",
        "'@",
        "",
        '$hwnd = [Win32.API]::FindWindow($null, "Claude")',
    ]
    start, end, lang = mod._longest_code_run(script)
    assert (start, end) == (0, len(script) - 1), (start, end)
    assert lang == "powershell"


def test_the_here_string_mask_covers_delimiters_and_body():
    lines = ["$x = 1", "Add-Type -MemberDefinition @'", "public static extern void F();", "'@", "done"]
    assert mod._here_string_mask(lines) == [False, True, True, True, False]


def test_a_double_quoted_here_string_counts_too():
    lines = ['$t = @"', "some literal text", '"@', "$y = 2"]
    assert mod._here_string_mask(lines) == [True, True, True, False]


def test_an_at_sign_mid_line_does_not_open_a_here_string():
    # PowerShell requires the opener to END the line; an e-mail address must not swallow the rest.
    lines = ["Mail him at bob@'example'.com for details", "This is ordinary prose.", "So is this."]
    assert mod._here_string_mask(lines) == [False, False, False]


def test_a_here_string_of_pure_prose_is_still_not_a_script():
    prose = ("This happens because the window has the WS_EX_TOPMOST style set.\n"
             "You can remove it, but you need the window handle first.\n"
             "Most tools that do this are small utilities.")
    assert mod._classify_block(prose) == ""


def test_pinvoke_lines_read_as_code():
    assert mod._code_line_language('[DllImport("user32.dll")]') == "powershell"
    assert mod._code_line_language("public static extern bool ShowWindow(IntPtr h, int n);") == "powershell"


# ---------------------------------------------------------------------------
# 11bg — "ok is not progress" was right about reads and wrong about everything else
#
# 2026-09-13, found by a blocked `git push`: the pre-push hook runs `pytest tests/`, which
# descends into tests/integration/ — and every group run in this session used `tests/*.py`, which
# does not. So `test_tool_failure_is_retried_not_fabricated` had been red since 11ax and nobody
# saw it. The suite was reported green nine times. That is the same failure as an alarm nobody
# reads: the test existed, fired, and was never in the set anyone looked at.
#
# The bug itself: 11ax counted any successful step whose output digest was empty as a dead end.
# `app_launch` returns ok with no output because there is nothing to say — the progress is that a
# window now exists. So the FIRST successful launch tripped the dead-end counter, the escalation
# ladder started, and the run diverted to research before it typed the text.
#
# An action that changes the world reports its result BY changing the world. Only a tool whose
# job is to return information can fail by returning none — and even then, not on its first try.
# ---------------------------------------------------------------------------

def test_a_successful_launch_is_progress():
    assert mod.tool_result_is_progress("app_launch", {"ok": True}, set()) is True


def test_every_world_changing_desktop_tool_is_progress():
    for tool in ("app_launch", "keyboard_type", "ui_set_value", "ui_click", "file_create",
                 "browser_navigate", "clipboard_write"):
        assert mod.tool_result_is_progress(tool, {"ok": True}, set()) is True, tool


def test_a_read_that_returns_something_new_is_progress():
    assert mod.tool_result_is_progress("run_script", {"stdout": "Handles  NPM(K)"}, set()) is True


def test_a_read_that_repeats_itself_is_not_progress():
    seen = set()
    result = {"stdout": "same output every time"}
    assert mod.tool_result_is_progress("run_script", result, seen) is True
    seen.add(mod.tool_output_digest(result))
    assert mod.tool_result_is_progress("run_script", result, seen) is False


def test_a_silent_read_is_not_progress():
    # The twenty-guesses run: every Get-Process variant returned ok with nothing in it.
    assert mod.tool_result_is_progress("run_script", {"ok": True}, set()) is False


def test_an_effectful_tool_beats_a_repeated_digest():
    seen = set()
    result = {"ok": True, "output": "launched"}
    seen.add(mod.tool_output_digest(result))
    # Launching the same app twice is still two real launches, not a loop going nowhere.
    assert mod.tool_result_is_progress("app_launch", result, seen) is True


def test_the_tool_name_is_matched_case_insensitively():
    assert mod.tool_result_is_progress("APP_LAUNCH", {"ok": True}, set()) is True


def test_an_unknown_tool_is_judged_on_its_output():
    assert mod.tool_result_is_progress("some_new_tool", {"ok": True}, set()) is False
    assert mod.tool_result_is_progress("some_new_tool", {"stdout": "hi there"}, set()) is True


def test_every_effectful_tool_is_a_real_runner_tool():
    # The structural net: a name that no longer exists, or a typo, would silently stop protecting
    # the tool it was meant to protect.
    runner = (REPO / "openfist-runner" / "runner_main.py").read_text(encoding="utf-8", errors="replace")
    for tool in mod.EFFECTFUL_TOOLS:
        assert f'"{tool}"' in runner, tool


def test_the_silence_grace_is_per_tool_and_used_once():
    body = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8", errors="replace")
    assert "__silent__:" in body, "the first quiet result gets a pass, the second does not"


def test_the_twenty_guesses_run_still_escalates():
    # Proven both ways: the rule 11ax added has to survive the fix to it. Twenty silent reads
    # from the same tool must stop counting as progress by the second one.
    seen: set = set()
    silent = {"ok": True}
    outcomes = []
    for _ in range(5):
        progress = mod.tool_result_is_progress("run_script", silent, seen)
        outcomes.append(progress)
    assert outcomes == [False] * 5, outcomes


def test_with_the_item_named_its_listings_come_first_in_the_excerpt():
    """11et.7 (run 484): Amazon's page held nine prices for cases and older models before the item's own listings."""
    import research_read
    page = "\n".join(["Case for MacBook", "$19.99", "MacBook Air M1 8GB", "$649.00"] * 40
                      + ["Apple MacBook Pro M4 Max 16-inch 64 GB 1TB", "$3,499.00"])
    cut = research_read.price_excerpt(page, 400, match=["m4", "64gb", "1tb"])
    assert "$3,499.00" in cut and cut.index("M4 Max") < cut.index("Case for MacBook")
    assert "$3,499.00" not in research_read.price_excerpt(page, 400)          # without it, page order: the item never fit


def test_a_listing_s_name_several_lines_above_its_price_stays_with_it():
    """Run 489: Amazon's titles sat four to six lines above their prices; a two-line window cut every title off."""
    import research_read
    page = "\n".join(["Apple 2024 MacBook Pro with M4 Max (16-inch, 64GB, 1TB SSD) - Space Black", "4.6 out of 5 stars", "(212)",
                      "200+ bought in past month", "Price, product page", "$3,499.00", "FREE delivery"])
    cut = research_read.price_excerpt(page, 4000, match=["m4", "64gb", "1tb"])
    assert cut.startswith("Apple 2024 MacBook Pro with M4 Max") and "$3,499.00" in cut
