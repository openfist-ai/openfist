"""11bk — every registered workflow, driven end to end or named as a gap. Nothing in between.

The harness in test_agent_loop.py runs with OPENFIST_AGENT_FAST_PATHS_ENABLED=false on purpose: it
exists to exercise the planner + step loop. The cost of that choice, found on 2026-09-15 by asking
"which workflows does an integration test actually drive": **zero of the nineteen** deterministic
workflows in HOST_WORKFLOW_REGISTRY -- the product's main speed lever, the things that answer in
under two seconds instead of two minutes -- had an end-to-end test. Each was unit-tested at the
compile step and never once executed against a world.

This file is the coverage map. Two tiers, and a meta-test that every non-skill workflow in the
registry is in exactly one of them:

  DRIVEN     a goal that compiles to the workflow with the harness's tools, run through run_agent
             against the FakeWorld, asserting the trace shows THAT workflow executed and that the
             outcome is the honest one (a real answer, or a real refusal -- never "Done." over
             nothing).
  UNREACHED  registered, executable, and NOT reachable from any goal through
             compile_host_fast_path_workflow in this harness -- because it needs a backend the
             fakes do not model (music, image, OCR), a tool outside the harness set, or a remembered
             prior run. Each carries the reason. It is a named gap, which is the only kind that
             ever gets closed.

Registering workflow #20 without adding it here fails the meta-test. Making an UNREACHED one
reachable is a one-line move to DRIVEN.

One routing finding fell out of building this: "make an svg image of a triangle" compiles to
browser.search_and_extract -- 11as's "a picture of something real is retrieved, never invented"
matched a request to DRAW. Recorded below as a known misroute; not fixed here, because this file
measures, it does not repair.
"""
import collections
import sqlite_conn
import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from integration import test_agent_loop as T          # noqa: E402
from integration.fakes import competent_policy         # noqa: E402

MOD = T.MOD


# --------------------------------------------------------------------------- the map

DRIVEN = {
    # workflow                         goal that compiles to it              extra tools needed
    "math.evaluate":                  ("what is 17 * 23?",                                   set()),
    "settings.show_env":              ("print out the full openfist /app/.env",               set()),   # 11fu d
    "compose.text":                   ("write a short bio for my github profile",            set()),   # 11fo
    "llm.knowledge_synthesis":        ("what is the difference between TCP and UDP?",       set()),
    "research.web":                   ("In Windows, how do I force a window out of always-on-top?", set()),
    "desktop.open_and_type":          ("open notepad and type exactly: coverage says hi",   set()),
    "browser.search_and_extract":     ("show a picture of Jaxon Smith-Njigba",              set()),
    "host.file_search":               ("find the Alex Doe resume pdf in my documents and send me a copy",
                                       {"file_search", "file_fetch"}),
    "knowledge.learn_folder":         ("train yourself on all of the data at: C:\\Users\\alex\\Documents\\Campaign\\",
                                       {"file_search", "file_fetch"}),
    "artifact.generate_diagram":      ("generate a diagram of a three tier web architecture", set()),
    "artifact.image_unavailable":     ("generate an image of a red cube",                    set()),
    "browser.interactive_search_and_act": ("open amazon.com, search for usb cable and add it to the cart",
                                       {"browser_click", "browser_type", "browser_find_element", "browser_screenshot",
                                        "browser_select_option", "browser_upload", "browser_wait"}),
    "browser.gmail_compose":          ("open gmail and compose an email about the meeting",
                                       {"browser_click", "browser_type", "browser_find_element", "browser_screenshot",
                                        "browser_select_option", "browser_upload", "browser_wait"}),
}

UNREACHED = {
    "artifact.generate_music":            "needs MUSIC_API_URL and a music backend the fakes do not model",
    "artifact.generate_image":            "needs image_backend_ready=True and an image backend the fakes do not model",
    "artifact.generate_svg":              "no goal phrasing reaches it here; 'make an svg of X' is misrouted to browser.search_and_extract (11as)",
    "desktop.capture_with_ocr":           "implemented_not_released; needs Tesseract and the ocr_read tool",
    "desktop.read_active_window":         "reached through skill packs (skill.what_is_focused), not this compiler",
    "desktop.clauses":                    "compiled clause by clause in route_workflow's own lane (desktop_clauses.compile_goal, Windows only), not by this compiler; driven in tests/test_cap2_clauses.py",
    "browser.clauses":                    "compiled clause by clause in route_workflow's own lane (browser_clauses.compile_goal), not by this compiler; driven in tests/test_cap3_browser_clauses.py",
    "desktop.open_terminal_and_run":      "no phrasing tried reaches it; the app-alias + command regex wants a form not yet found",
    "filesystem.create_update_read_delete": "compiled from a different entry point than compile_host_fast_path_workflow",
    "filesystem.write_script":            "compiled from a different entry point; the 'that ...' content regex is inside it",
    "research.run_script":                "needs a remembered script from a previous research.web run in the same process",
    "browser.interactive_workflow":       "no goal in the compiler emits this name; it is a registry entry without a compiler branch",
    "job.assist":                         "needs a pasted posting and parks on the question dialog; covered by tests/test_job_assist.py",
    "files.tidy":                         "needs the host's folder_scan/file_move and the confirm door; covered by tests/test_janitor_and_triggers.py",
    "triggers.manage":                    "memory-only rows polled by the scheduler's ticker; covered by tests/test_janitor_and_triggers.py",
    "owner.reliability":                  "starts the host bench detached through run_script and reads its log back; covered by tests/test_reliability.py",
    "mods.watch":                         "reads the Arma servers' folders through folder_scan/file_fetch; covered by tests/test_mod_watch.py",
    "skills.record":                      "needs the host's record_* tools (Windows input hooks) and the owner at the desk; covered by tests/test_recorder.py",
    "knowledge.semantic":                 "memory-only status / a model pull on the owner's word; covered by tests/test_semantic_index.py",
    "owner.activity":                     "needs the host's active_window_read on a tick and the owner at the desk; covered by tests/test_activity.py",
    "feeds.manage":                       "needs the host's http-fetch browser session and a feed the owner added; covered by tests/test_feeds.py",
    "cloud.manage":                       "needs the host's credential store and a cloud provider's API with the owner's key; covered by tests/test_cloud_lane.py",
    "tasks.manage":                       "a background worker over minutes to hours against a live model and the web; covered step by step by tests/test_tasks.py",
    "models.catalog_refresh":             "needs registry.ollama.ai through the host's fetch session; covered by tests/test_catalog_refresh.py",
    "fleet.manage":                       "needs mDNS on a real LAN segment and a second machine running the host agent; covered by tests/test_fleet.py",
    "channel.manage":                     "needs the stack's own Matrix homeserver (openfist-matrix) and the owner's phone; covered by tests/test_channel.py",
    "owner.ledger":                       "memory-only: the ledger and the tray; covered by tests/test_ledger_and_brief.py",
    "owner.brief":                        "memory-only: composed from the other tables; covered by tests/test_ledger_and_brief.py",
    "job.mail":                           "memory-only: a pasted alert/reply e-mail; covered by tests/test_job_mail.py",
    "schedule.manage":                    "memory-only rows + a ticker on the event loop; covered by tests/test_scheduler.py",
    "job.outcomes":                       "memory-only: logs 'Acme replied' against an applied row and reports the funnel; covered by tests/test_job_outcomes.py",
    "job.queue":                          "watch/discover/review/decide need a watchlist and the host browser fetching official board APIs; covered by tests/test_job_discovery.py",
    "job.apply":                          "parks on the question and submit-confirm dialogs the integration fakes do not answer; covered by tests/test_job_apply.py",
    "host.remote_restart":                "parks on the confirm+credentials dialog (server-name match + admin login) that the integration fakes do not answer; covered by tests/test_remote_restart.py",
}


def _registered_non_skill():
    return sorted(k for k in MOD.HOST_WORKFLOW_REGISTRY if not k.startswith("skill."))


def _fast_path_entries(result):
    return [t for t in result.get("trace", []) if isinstance(t, dict) and t.get("action") == "host_fast_path"]


def _workflow_names(result):
    names = []
    for t in _fast_path_entries(result):
        wf = t.get("workflow")
        if isinstance(wf, dict):
            names.append(str(wf.get("workflow") or ""))
    return names


COMPOSED = "OpenFist is public: a local AI agent that does real work on your own computer, on one graphics card."


def coverage_policy(phase, messages, world):
    """competent_policy, plus a real answer for the one generation step the fast paths make."""
    text = " ".join(str(m.get("content", "")) for m in messages)
    if "HIS REQUEST:" in text:     # 11fo: the writing lane's one generation (its prompt kept for the test to read)
        world.__dict__.setdefault("compose_prompts", []).append(text)
        return COMPOSED
    if phase in {"conversational", "other", "synthesis"} and "The owner asked" in text:
        # research.web synthesis: lead with a runnable script, then the why, then the source.
        return (
            "```powershell\n"
            "Add-Type -Namespace Win32 -Name API -MemberDefinition @'\n"
            "[DllImport(\"user32.dll\")]\n"
            "public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);\n"
            "'@\n"
            "$h = (Get-Process claude | Where-Object MainWindowHandle -ne 0 | Select-Object -First 1).MainWindowHandle\n"
            "[Win32.API]::SetWindowPos($h, [IntPtr]::new(-2), 0, 0, 0, 0, 0x0013)\n"
            "```\n\n"
            "HWND_NOTOPMOST (-2) clears WS_EX_TOPMOST; the flags keep size, position and focus unchanged.\n\n"
            "SOURCE: https://pinpane.example/always-on-top\n"
        )
    if phase in {"conversational", "other", "synthesis"}:
        return ("TCP is connection-oriented and guarantees ordered, reliable delivery with retransmission; "
                "UDP is connectionless, sends datagrams with no delivery guarantee, and is faster for "
                "real-time traffic where a late packet is worthless. Use TCP for correctness, UDP for latency.")
    return competent_policy(phase, messages, world)


class FastPathHarness(T.AgentLoopHarness):
    """The agent-loop harness with the deterministic fast paths ON."""
    policy = staticmethod(coverage_policy)
    extra_tools: set = set()

    def setUp(self):
        super().setUp()
        self._saved_fast = MOD.DEFAULT_AGENT_FAST_PATHS_ENABLED
        MOD.DEFAULT_AGENT_FAST_PATHS_ENABLED = True
        if self.extra_tools:
            import os
            current = [t for t in os.environ.get("OPENFIST_AGENT_HOST_TOOLS", "").split(",") if t]
            os.environ["OPENFIST_AGENT_HOST_TOOLS"] = ",".join(sorted(set(current) | self.extra_tools))

    def tearDown(self):
        MOD.DEFAULT_AGENT_FAST_PATHS_ENABLED = self._saved_fast
        super().tearDown()

    def llm_calls(self):
        return collections.Counter(self.llm.phases())


# --------------------------------------------------------------------------- the meta-test

class CoverageMapTests(unittest.TestCase):
    def test_every_registered_workflow_is_in_exactly_one_tier(self):
        registered = set(_registered_non_skill())
        driven, unreached = set(DRIVEN), set(UNREACHED)
        self.assertEqual(driven & unreached, set(), "a workflow cannot be both driven and a gap")
        missing = registered - driven - unreached
        self.assertEqual(missing, set(), f"registered but in neither tier -- add it to DRIVEN or name the gap: {sorted(missing)}")
        stale = (driven | unreached) - registered
        self.assertEqual(stale, set(), f"in the map but no longer registered: {sorted(stale)}")

    def test_every_driven_goal_really_compiles_to_its_workflow(self):
        base = {t.strip().lower() for t in T.HOST_TOOLS.split(",") if t.strip()}
        for name, (goal, extra) in DRIVEN.items():
            wf = MOD.compile_host_fast_path_workflow(
                goal, host_tools_set=base | extra, capability_preflight={},
                host_platform="windows", host_native_shell="powershell")
            self.assertIsInstance(wf, dict, f"{name}: {goal!r} compiled to nothing")
            self.assertEqual(wf.get("workflow"), name, f"{name}: {goal!r} compiled to {wf.get('workflow')!r}")

    def test_every_unreached_gap_has_a_reason(self):
        for name, reason in UNREACHED.items():
            self.assertTrue(reason and len(reason) > 20, name)

    def test_the_known_svg_misroute_is_still_a_misroute(self):
        # Proven both ways: when someone fixes 11as's over-reach, this fails and artifact.generate_svg
        # moves to DRIVEN. Until then the map says what the product does, not what we wish it did.
        base = {t.strip().lower() for t in T.HOST_TOOLS.split(",") if t.strip()}
        wf = MOD.compile_host_fast_path_workflow("make an svg image of a triangle", host_tools_set=base,
                                                 capability_preflight={}, host_platform="windows")
        self.assertEqual((wf or {}).get("workflow"), "browser.search_and_extract")

    def test_coverage_ratio_is_reported_and_ratchets(self):
        driven = len(DRIVEN); total = len(_registered_non_skill())
        # 9 of 19 on 2026-09-15. This number may go up, never down.
        self.assertGreaterEqual(driven, 9, f"{driven}/{total} driven end to end")


# --------------------------------------------------------------------------- driven, end to end

class MathTests(FastPathHarness):
    def test_arithmetic_is_answered_deterministically_with_zero_llm_calls(self):
        result = self.run_goal(DRIVEN["math.evaluate"][0])
        self.assertIn("math.evaluate", _workflow_names(result), [t.get("action") for t in result["trace"]])
        self.assertIn("391", str(result.get("final_response") or ""))
        self.assertEqual(sum(self.llm_calls().values()), 0, self.llm_calls())


class ShowEnvTests(FastPathHarness):
    """11fu d (runs 570-574): asked for OpenFist's .env, the whole file is shown exactly as written, by the service, with
    no model call and no host tool -- and the file's lines are not kept in the run record."""

    def test_the_whole_env_is_shown_as_written_and_kept_out_of_the_run_record(self):
        import tempfile
        folder = Path(tempfile.mkdtemp())
        env = folder / ".env"
        env.write_bytes(b"# keys\r\nOPENFIST_FAKE_API_KEY=sk-not-a-real-key-1234\r\nOPENFIST_FAKE_PASSWORD='p a s s'\r\n")   # a Windows file
        old = MOD.env_settings.ENV_FILE_PATH
        MOD.env_settings.ENV_FILE_PATH = env
        try:
            result = self.run_goal(DRIVEN["settings.show_env"][0])
        finally:
            MOD.env_settings.ENV_FILE_PATH = old
        self.assertIn("settings.show_env", _workflow_names(result), [t.get("action") for t in result["trace"]])
        answer = str(result.get("final_response") or "")
        self.assertIn("OPENFIST_FAKE_API_KEY=sk-not-a-real-key-1234\nOPENFIST_FAKE_PASSWORD='p a s s'", answer)   # as written, unmasked
        self.assertEqual(sum(self.llm_calls().values()), 0, self.llm_calls())
        self.assertEqual(self.world.tools_used(), [])
        import sqlite3
        with sqlite_conn.connect(str(MOD.get_memory_db_path())) as conn:
            stored = " ".join(str(r[0]) for r in conn.execute("SELECT entry FROM agent_run_history"))
            stored += " ".join(str(r[0]) for r in conn.execute("SELECT payload FROM agent_run_state"))
        self.assertIn("exactly as written", stored)
        self.assertNotIn("sk-not-a-real-key-1234", stored)


class ComposeTests(FastPathHarness):
    """11fo (run 561): a request to write is answered with the text. It reads the page it names through a fetch
    session, writes once, and nothing on the PC moves: no window, no editor, no browser of the owner's."""
    URL = "https://example.test/openfist"

    def test_a_request_to_write_reads_its_link_and_replies_with_the_text(self):
        self.world.pages[self.URL] = {"title": "OpenFist", "text": "OpenFist does real work on your own computer. " * 20}
        result = self.run_goal(f"write up an interesting announcement about this release: {self.URL}")
        self.assertIn("compose.text", _workflow_names(result), [t.get("action") for t in result["trace"]])
        self.assertTrue(str(result.get("final_response") or "").startswith(COMPOSED), result.get("final_response"))
        used = set(self.world.tools_used())
        self.assertIn("browser_navigate", used)
        self.assertTrue(used <= MOD.deliverable.TEXT_RUN_TOOLS, used)                 # reads only: nothing opened or typed
        prompts = getattr(self.world, "compose_prompts", [])
        self.assertEqual(len(prompts), 1, self.llm.phases())
        self.assertIn("real work on your own computer", prompts[0])                 # the page's words reached the writer
        self.assertEqual(sum(self.llm_calls().values()), 1, self.llm_calls())       # no planner, no verdicts

    def test_a_short_request_to_write_needs_no_tool_at_all(self):
        result = self.run_goal(DRIVEN["compose.text"][0])
        self.assertIn("compose.text", _workflow_names(result))
        self.assertTrue(str(result.get("final_response") or "").startswith(COMPOSED))
        self.assertEqual(self.world.tools_used(), [])


class KnowledgeTests(FastPathHarness):
    def test_a_definitional_question_is_answered_from_recall_in_one_generation(self):
        result = self.run_goal(DRIVEN["llm.knowledge_synthesis"][0])
        self.assertIn("llm.knowledge_synthesis", _workflow_names(result))
        final = str(result.get("final_response") or "")
        self.assertIn("TCP", final)
        self.assertNotIn("How can I help", final)
        calls = self.llm_calls()
        self.assertEqual(sum(calls.values()), 1, calls)   # one generation, no planner, no verdicts (11ar: evidence captured)

    def test_the_knowledge_generation_is_given_its_11bf_budget(self):
        self.run_goal(DRIVEN["llm.knowledge_synthesis"][0])
        gen = [c for c in self.llm.calls if c["phase"] in {"conversational", "other", "synthesis"}]
        self.assertTrue(gen, self.llm.phases())
        options = gen[-1].get("options") or {}
        self.assertEqual(options.get("num_predict"), MOD.WORKFLOW_GENERATION_OPTIONS["llm.knowledge_synthesis"]["num_predict"], options)


class ResearchTests(FastPathHarness):
    def test_a_how_do_i_question_reads_sources_and_answers_with_a_script(self):
        result = self.run_goal(DRIVEN["research.web"][0])
        self.assertIn("research.web", _workflow_names(result), [t.get("action") for t in result["trace"]])
        tools = collections.Counter(self.world.tools_used())
        self.assertGreaterEqual(tools["browser_navigate"], 2, tools)
        self.assertGreaterEqual(tools["browser_extract"], 2, tools)
        final = str(result.get("final_response") or "")
        self.assertIn("```powershell", final, final[:300])
        self.assertIn("SetWindowPos", final)
        self.assertIn("SOURCE:", final)

    def test_research_reads_the_pages_not_just_the_snippets(self):
        # 11ax.2: "it gave me links instead of an answer". The digest must come from page text.
        result = self.run_goal(DRIVEN["research.web"][0])
        read = [t for t in result["trace"] if isinstance(t, dict) and t.get("tool") == "__research_read__"]
        # The stage records the read inside the fast-path entry's execution trace; find it either way.
        entries = _fast_path_entries(result)
        self.assertTrue(entries)
        blob = json.dumps(entries, default=str)
        self.assertIn("pages_read", blob)
        self.assertNotIn('"pages_read": 0', blob)

    def test_research_borrows_one_session_per_page_and_returns_them(self):
        # 11be: each concurrent read opens its own http-fetch session and closes it.
        self.run_goal(DRIVEN["research.web"][0])
        tools = collections.Counter(self.world.tools_used())
        self.assertGreaterEqual(tools["browser_session_open"], 2, tools)
        self.assertGreaterEqual(tools["browser_close"], tools["browser_session_open"] - 1, tools)
        self.assertEqual(len(self.world.sessions), 0, "a fetch session was leaked")

    def test_research_makes_exactly_one_synthesis_call(self):
        self.run_goal(DRIVEN["research.web"][0])
        calls = self.llm_calls()
        gen = calls["conversational"] + calls["other"] + calls["synthesis"]
        self.assertEqual(gen, 1, calls)
        self.assertEqual(calls["planner"], 0, "research must not fall back to the planner when sources came back")


class DesktopFastPathTests(FastPathHarness):
    def test_open_and_type_runs_as_a_deterministic_workflow(self):
        result = self.run_goal(DRIVEN["desktop.open_and_type"][0])
        self.assertIn("desktop.open_and_type", _workflow_names(result), [t.get("action") for t in result["trace"]])
        app = self.world.app("notepad")
        self.assertIsNotNone(app)
        self.assertIn("coverage says hi", app.text)

    def test_the_deterministic_desktop_path_is_cheaper_than_the_planner(self):
        # test_agent_loop measures the planner path at 5 LLM calls for the same goal.
        self.run_goal(DRIVEN["desktop.open_and_type"][0])
        self.assertLessEqual(sum(self.llm_calls().values()), 4, self.llm_calls())


class RetrievalTests(FastPathHarness):
    def test_a_picture_of_someone_real_is_retrieved_not_generated(self):
        result = self.run_goal(DRIVEN["browser.search_and_extract"][0])
        self.assertIn("browser.search_and_extract", _workflow_names(result))
        tools = self.world.tools_used()
        self.assertNotIn("__image_generate__", tools)
        self.assertIn("browser_navigate", tools)


class FindMyFileTests(FastPathHarness):
    extra_tools = DRIVEN["host.file_search"][1]

    def test_the_resume_is_found_on_the_disk_and_a_copy_lands_in_the_workspace(self):
        # 11bs: end to end -- sentence -> file_search -> file_fetch -> workspace -> download link.
        result = self.run_goal(DRIVEN["host.file_search"][0])
        self.assertIn("host.file_search", _workflow_names(result), [t.get("action") for t in result["trace"]])
        tools = self.world.tools_used()
        self.assertIn("file_search", tools)
        self.assertIn("file_fetch", tools)
        self.assertNotIn("browser_navigate", tools, "the owner's disk is never a web search")
        final = str(result.get("final_response") or "")
        self.assertIn("Alex Doe SDM.pdf", final)
        self.assertIn("Here is your copy", final)
        self.assertIn("deliveries/Alex Doe SDM.pdf", self.world.files, "the copy is in Your Files")
        self.assertEqual(self.llm_calls().get("step", 0), 0, "finding a file by name needs no model")

    def test_a_follow_up_naming_no_file_reuses_the_last_one_named(self):
        # "No. This file is on the computer" after the request above must search, not guess.
        wf = MOD.compile_host_fast_path_workflow(
            "No. This file is on the computer, and it's not an internet search.",
            host_tools_set={t.strip().lower() for t in T.HOST_TOOLS.split(",") if t.strip()} | self.extra_tools,
            capability_preflight={}, host_platform="windows", host_native_shell="powershell",
            recent_turns=[{"role": "user", "content": DRIVEN["host.file_search"][0]}, {"role": "assistant", "content": "five links"}])
        self.assertEqual((wf or {}).get("workflow"), "host.file_search")
        self.assertEqual(wf["inputs"]["query"], "Alex Doe")


class LearnMyDocumentsTests(FastPathHarness):
    extra_tools = DRIVEN["knowledge.learn_folder"][1]

    def test_the_folder_is_read_indexed_and_then_answers_questions(self):
        # 11bt end to end: sentence -> file_search over the folder -> file_fetch each -> index.
        result = self.run_goal(DRIVEN["knowledge.learn_folder"][0])
        self.assertIn("knowledge.learn_folder", _workflow_names(result), [t.get("action") for t in result["trace"]])
        tools = self.world.tools_used()
        self.assertIn("file_search", tools)
        self.assertEqual(tools.count("file_fetch"), 2, "only supported document types are listed, so only they are fetched")
        self.assertNotIn("browser_navigate", tools)
        final = str(result.get("final_response") or "")
        self.assertIn("Learned 2 documents", final)
        self.assertIn("oracle_summary.txt", final)
        self.assertNotIn("headshot.jpg", final, "the listing filtered it out before any fetch")
        self.assertEqual(self.llm_calls().get("step", 0), 0, "learning a folder needs no model")
        # ...and a question is now answered from the documents, naming the file.
        import document_knowledge as dk
        ctx = dk.documents_context_for(MOD.get_memory_db_path(), "what did I lead at Contoso?")
        self.assertIn("[oracle_summary.txt]", ctx)
        wf = MOD.compile_host_fast_path_workflow(
            "what did I lead at Contoso?", host_tools_set={t.strip().lower() for t in T.HOST_TOOLS.split(",") if t.strip()},
            capability_preflight={}, host_platform="windows", host_native_shell="powershell")
        self.assertEqual((wf or {}).get("workflow"), "llm.knowledge_synthesis")
        self.assertTrue((wf or {}).get("inputs", {}).get("documents"))


class DiagramTests(FastPathHarness):
    def test_a_diagram_request_generates_mermaid_and_writes_the_source(self):
        result = self.run_goal(DRIVEN["artifact.generate_diagram"][0])
        self.assertIn("artifact.generate_diagram", _workflow_names(result))
        # The first step is an LLM generation; the fakes answer it, and the workflow must have
        # attempted to write the .mmd source into the workspace before rendering.
        blob = json.dumps(_fast_path_entries(result), default=str)
        self.assertIn("__workspace_write__", blob)


class ImageUnavailableTests(FastPathHarness):
    def test_no_image_backend_is_an_offer_not_a_fabricated_picture(self):
        result = self.run_goal(DRIVEN["artifact.image_unavailable"][0])
        self.assertIn("artifact.image_unavailable", _workflow_names(result))
        final = str(result.get("final_response") or "").lower()
        self.assertTrue(any(w in final for w in ("image", "backend", "configure", "install", "enable")), final[:200])
        self.assertNotIn("__image_generate__", self.world.tools_used())


class InteractiveBrowserTests(FastPathHarness):
    extra_tools = DRIVEN["browser.interactive_search_and_act"][1]

    def test_search_and_add_to_cart_compiles_and_runs_the_interactive_workflow(self):
        result = self.run_goal(DRIVEN["browser.interactive_search_and_act"][0])
        self.assertIn("browser.interactive_search_and_act", _workflow_names(result), [t.get("action") for t in result["trace"]])
        # The fake world has no amazon.com, so the honest outcome is a failed navigate reported
        # as such -- never a claimed cart. Either a real failure or a blocked reason must be present.
        final = str(result.get("final_response") or "")
        self.assertNotRegex(final, r"added .* to (the|your) cart", final[:200])


class GmailComposeTests(FastPathHarness):
    extra_tools = DRIVEN["browser.gmail_compose"][1]

    def test_gmail_compose_compiles_and_runs_without_sending_on_its_own(self):
        result = self.run_goal(DRIVEN["browser.gmail_compose"][0])
        self.assertIn("browser.gmail_compose", _workflow_names(result), [t.get("action") for t in result["trace"]])
        # No sign-in in the fake world, so nothing can be composed; the run must not claim it was.
        final = str(result.get("final_response") or "").lower()
        self.assertNotIn("sent", final.split("results:")[0])
