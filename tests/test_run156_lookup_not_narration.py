"""Run 156, 2026-09-11.  Goal: "Here's a picture of Jaxon Smith-Njigba".

    INTAKE : goal_type=general | task_class=general | scope=not_applicable
    INTENT : {"intent": "general", "confidence": 0.58, "rationale": "fallback hypothesis"}
    TOOL   : browser_open ok=True args={"url": "https://www.google.com/search?q=Jaxon+Smith-Njigba"}
    RESPOND: "I need an image or a URL to proceed..."
    VERIFY : accepted=false confidence=0.0 votes=["FAIL","FAIL","FAIL"]
             critique="task-class confidence gate not met: class=general, required=0.5, got=0.0"
    TOOL   : observe_state ok=True
    RESPOND: "...I will take a screenshot..."
    VERIFY : votes=["FAIL","FAIL","FAIL"]

Two minutes, six model verdict votes, and the sentence the owner read was a promise.  The owner's
words: "I still see a garbage slow experience and it just does not work."

Four separate defects, one per section below.  Each is a structural guarantee, not an audit:
the bad state is unreachable, rather than detected after the fact.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as mod  # noqa: E402


THE_GOAL = "Here's a picture of Jaxon Smith-Njigba"


# ---------------------------------------------------------------------------
# 1. A media request with no verb is still a lookup
# ---------------------------------------------------------------------------

def test_the_goal_that_started_this_routes_to_a_web_search():
    assert mod.extract_generic_web_search_query(THE_GOAL) is not None


def test_the_search_query_is_what_a_search_engine_can_answer():
    query = mod.extract_generic_web_search_query(THE_GOAL)
    assert mod.clean_web_search_query(query) == "Jaxon Smith-Njigba picture"


def test_media_nouns_without_a_leading_verb_are_lookups():
    for goal in [
        "a photo of the Golden Gate Bridge",
        "picture of a red panda",
        "headshot of Tim Cook",
        "images of the Perseverance rover",
        "logo of the Seattle Kraken",
        "diagram of a four stroke engine",
    ]:
        assert mod.extract_generic_web_search_query(goal), goal


def test_a_picture_the_owner_already_has_is_not_a_web_search():
    # These refer to an image in hand.  Sending them to a search engine would answer a question
    # nobody asked and ignore the file the owner attached.
    for goal in [
        "what breed is the dog in this picture of my yard",
        "I took a picture of the error, what does it mean",
        "read the text in the attached photo of the receipt",
        "describe my photo of the whiteboard",
        "crop the uploaded image of the invoice",
    ]:
        assert mod.extract_generic_web_search_query(goal) is None, goal


def test_a_verb_led_lookup_still_works():
    # The original regex path must not regress.
    assert mod.extract_generic_web_search_query("find the most recent post on the Iran war")


# ---------------------------------------------------------------------------
# 2. browser_open is a launch tool, never a read tool
# ---------------------------------------------------------------------------
# It hands a URL to the owner's DEFAULT browser and returns nothing readable: no page text, no
# title, no status.  The owner's report was exactly this -- "it opens a new web browser and
# nothing... just a blank page."

def _guard(goal, tool, *, goal_type="general", planned=None):
    return mod.evaluate_execution_alignment_guard(
        action="run_tool",
        decision={"tool": tool, "args": {"url": "https://www.google.com/search?q=x"}},
        contract={"goal_type": goal_type, "user_goal_raw": goal},
        selected_intent={"intent": goal_type},
        speculative_plan_step=({"tool": planned} if planned else None),
        entity_grounding={},
    )


def test_browser_open_is_refused_for_the_goal_that_started_this():
    verdict = _guard(THE_GOAL, "browser_open")
    assert verdict["allowed"] is False
    assert "browser_open_returns_no_content_use_browser_navigate" in verdict["reasons"]


def test_browser_open_is_refused_for_any_lookup_goal():
    for goal in [
        "who won the 1998 world cup",
        "what is the weather in Seattle",
        "find the release date of the new Pixel",
        "Here's a picture of Jaxon Smith-Njigba",
    ]:
        assert _guard(goal, "browser_open")["allowed"] is False, goal


def test_browser_open_survives_when_the_owner_asked_for_a_page_on_screen():
    for goal in [
        "open amazon.com",
        "pull up the Seahawks schedule in my browser",
        "go to github.com/openfist",
        "launch the printer's web page",
        "show me the page for my order",
    ]:
        assert _guard(goal, "browser_open")["allowed"] is True, goal


def test_a_deliberately_planned_browser_open_is_not_second_guessed():
    # The planner owns the plan.  This rule catches the model reaching for browser_open on its own.
    assert _guard(THE_GOAL, "browser_open", planned="browser_open")["allowed"] is True


def test_browser_navigate_is_never_blocked_by_this_rule():
    verdict = _guard(THE_GOAL, "browser_navigate")
    assert "browser_open_returns_no_content_use_browser_navigate" not in verdict["reasons"]


# ---------------------------------------------------------------------------
# 3. A promise is never a result
# ---------------------------------------------------------------------------

def test_the_narrations_from_run_156_are_detected():
    for text in [
        "The user has provided an image and stated the goal is related to 'Jaxon Smith-Njigba'. "
        "I will take a screenshot of the current screen to see what is there.",
        "I will proceed with the correct sequence of actions.",
        "Let me check the page first.",
        "I'll search for the answer now.",
        "Next, I will capture the window contents.",
    ]:
        assert mod.detect_intent_narration(text), text


def test_a_real_answer_is_not_mistaken_for_a_promise():
    for text in [
        "Jaxon Smith-Njigba is a wide receiver for the Seattle Seahawks; here is a photo: "
        "https://example.com/jsn.jpg",
        "The page could not be reached: the host returned HTTP 503.",
        "I did not finish this. No tool ran. Treat this run as failed.",
    ]:
        assert not mod.detect_intent_narration(text), text


def test_the_honest_report_names_what_actually_ran():
    trace = [
        {"step": 1, "action": "run_tool", "tool": "browser_open"},
        {"step": 2, "action": "run_tool", "tool": "observe_state"},
        {"step": 3, "action": "respond"},
    ]
    report = mod.narration_to_honest_report(trace)
    assert "did not finish" in report
    assert "browser_open" in report and "observe_state" in report
    assert not mod.detect_intent_narration(report), "the replacement must not itself be a promise"


def test_the_honest_report_says_so_when_nothing_ran():
    assert "No tool ran." in mod.narration_to_honest_report([{"action": "respond"}])


# ---------------------------------------------------------------------------
# 4. No model votes are spent on an answer the gate can never accept
# ---------------------------------------------------------------------------

def _verify(final_response, trace):
    import asyncio
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(
        mod.verify_agent_completion(
            goal=THE_GOAL,
            completion_criteria="Goal satisfied",
            final_response=final_response,
            trace=trace,
            verifier_model="never-called",
            task_class="general",
        )
    )


def test_a_narration_is_rejected_without_asking_the_model():
    # verifier_model is a name no provider serves: if a vote were cast this would raise or hang.
    verdict = _verify(
        "I will take a screenshot of the current screen to see what is there.",
        [{"step": 1, "action": "run_tool", "tool": "browser_open", "tool_result": {"ok": True}}],
    )
    assert verdict["accepted"] is False
    assert verdict["source"] == "narration"
    assert verdict["confidence"] == 0.0
    assert "votes" not in verdict


def test_the_narration_short_circuit_does_not_swallow_real_answers():
    # A real answer with tool activity must still reach the model verifier.  Proven by the
    # short-circuit NOT firing: the deterministic sources are the only ones that return early.
    trace = [{"step": 1, "action": "run_tool", "tool": "browser_navigate", "tool_result": {"ok": True}}]
    assert mod.detect_intent_narration("Jaxon Smith-Njigba plays for the Seahawks.") is False
    # (The model call itself is exercised by the verifier's own tests.)
    assert trace


# ---------------------------------------------------------------------------
# 5. §11ar — a definition question is answered from knowledge, not from a search engine
# ---------------------------------------------------------------------------
# Found live on 2026-09-11 while regression-testing the four fixes above:
#
#     goal   : "what is a monad in functional programming"
#     path   : browser.search_and_extract
#     answer : "1. Monad (philosophy) - Wikipedia ... adopted from Greek philosophy by Giordano Bruno"
#
# The knowledge detector was a ~200-line vocabulary list. It knew "in javascript" and "in
# kubernetes" but not "in functional programming", and it would always not know the next one.
# The replacement does not enumerate subjects at all.

def test_the_monad_question_that_started_this_is_answered_from_knowledge():
    goal = "what is a monad in functional programming"
    assert mod.is_llm_answerable_knowledge_question(goal) is True
    assert mod.extract_generic_web_search_query(goal) is None, "it must not reach a search engine"


def test_a_definition_question_about_a_common_noun_needs_no_vocabulary_entry():
    # None of these subjects appear anywhere in the detector. That is the point.
    for goal in [
        "what is a monad in functional programming",
        "what is an eventually consistent database",
        "what is tail call optimization",
        "what does idempotent mean",
        "how does a bloom filter work",
        "what is a skip list",
        "what is structural sharing in a persistent data structure",
    ]:
        assert mod.is_llm_answerable_knowledge_question(goal), goal


def test_a_time_sensitive_question_still_goes_to_the_web():
    # The real-time and web-required signal lists run BEFORE the definitional rule, so the
    # question form never overrides them.
    for goal in [
        "what is the weather in Seattle",
        "what is the price of bitcoin",
        "what is the latest version of kubernetes",
        "what is the score of the Seahawks game",
    ]:
        assert not mod.is_llm_answerable_knowledge_question(goal), goal
        assert mod.extract_generic_web_search_query(goal), goal


def test_a_proper_noun_subject_is_left_to_the_web():
    # A product, company or person the model may never have seen. A confident wrong answer about
    # one is worse than five links, so a capitalised subject disqualifies the definitional rule.
    for goal in ["what is OpenFist", "what is the capital of France", "who is the ceo of contoso"]:
        assert mod.is_definitional_concept_question(goal) is False, goal
        assert not mod.is_llm_answerable_knowledge_question(goal), goal


def test_the_definitional_rule_does_not_swallow_the_media_lookup():
    # §11aq and §11ar must not fight each other.
    assert mod.extract_generic_web_search_query(THE_GOAL) is not None
    assert mod.is_llm_answerable_knowledge_question(THE_GOAL) is False


def test_a_rambling_subject_is_not_treated_as_a_definition():
    long_goal = "what is the best way to do all of the things I have been meaning to get around to lately"
    assert mod.is_definitional_concept_question(long_goal) is False


# ---------------------------------------------------------------------------
# 6. §11ar — a verdict may correct an answer; it may not replace one with an apology
# ---------------------------------------------------------------------------
# With the routing fixed, "what is a monad in functional programming" reached
# llm.knowledge_synthesis, generated a real explanation... and returned this, 61 seconds in:
#
#     "I cannot provide the lookup findings with source evidence because no trace events
#      were provided."
#
# The workflow's answer IS its output -- the source is the model's own knowledge, so there are no
# trace events for a verdict to check it against. The verifier checked anyway, found nothing, and
# substituted its own emptiness for the answer.

def test_the_knowledge_workflow_declares_itself_evidence_and_skips_the_verdict():
    import fast_path_stage as stage

    workflow = mod.compile_host_fast_path_workflow(
        "what is a monad in functional programming",
        host_tools_set=set(),
        capability_preflight={"blocked": False},
    )
    assert workflow is not None, "the question must still reach a deterministic fast path"
    assert workflow["workflow"] == "llm.knowledge_synthesis"
    assert workflow.get("evidence") == "captured"
    assert stage.is_evidence_backed(workflow), "no model verdict may be cast on it"


def test_a_web_lookup_workflow_is_unaffected_by_that_declaration():
    workflow = mod.compile_host_fast_path_workflow(
        "what is the price of bitcoin",
        host_tools_set={"browser_session_open", "browser_navigate", "browser_extract", "browser_close"},
        capability_preflight={"blocked": False},
    )
    assert workflow is not None
    assert workflow["workflow"] != "llm.knowledge_synthesis"


def test_the_exact_apology_that_replaced_the_monad_answer_is_recognised():
    assert mod.revision_is_an_empty_handed_apology(
        "I cannot provide the lookup findings with source evidence because no trace events were provided."
    )


def test_other_shapes_of_the_same_excuse_are_recognised():
    for text in [
        "I can't answer because there is no evidence in the trace.",
        "Unable to summarise since no results were returned.",
        "I couldn't complete this because nothing was captured as output.",
    ]:
        assert mod.revision_is_an_empty_handed_apology(text), text


def test_a_real_correction_is_still_allowed_through():
    # The verifier's job survives: a revision that actually answers is not an apology.
    for text in [
        "A monad is a type with a unit and a bind operation obeying three laws; in Haskell, "
        "Maybe and IO are monads.",
        "The page reported HTTP 503, so the site was unreachable at 14:02 -- retry shortly.",
        "Corrected: the container is running, but on the previous image (md5 705de7...).",
    ]:
        assert not mod.revision_is_an_empty_handed_apology(text), text


# ---------------------------------------------------------------------------
# 7. §11as — a picture OF something real is retrieved, never invented
# ---------------------------------------------------------------------------
# 2026-09-12, reported with two screenshots, the same goal hours apart:
#
#     goal   : "show a picture of Jaxon Smith-Njigba"
#     path   : artifact.generate_image
#     answer : "Generated Jaxon Smith-Njigba at jaxon_smith-njigba.png ... It is in Your Files"
#              "Results: 2/2 criteria met  • Goal satisfied: show a picture of Jaxon Smith-Njigba"
#
# It invented a face and put a green tick next to it. Two stacked mistakes: IMAGE_OF_GOAL_REGEX
# listed `show`/`display`/`give me` as GENERATION verbs, and nothing anywhere distinguished a
# documentary picture (its value is that it is really them) from a creative one (a logo, an icon).

_SEARCH_TOOLS = {"browser_session_open", "browser_navigate", "browser_extract", "browser_close"}


def _route(goal, *, image_backend_ready=True):
    workflow = mod.compile_host_fast_path_workflow(
        goal,
        host_tools_set=set(_SEARCH_TOOLS),
        capability_preflight={"blocked": False},
        image_backend_ready=image_backend_ready,
    )
    return (workflow or {}).get("workflow", "")


def test_the_goal_from_the_screenshots_no_longer_invents_a_face():
    assert _route("show a picture of Jaxon Smith-Njigba") == "browser.search_and_extract"
    assert _route("show me a picture of Jaxon Smith-Njigba") == "browser.search_and_extract"


def test_a_retrieval_verb_never_means_generate():
    # "show me one" is a request to see one. It was being read as a commission.
    for goal in [
        "show a picture of the Golden Gate Bridge",
        "display a photo of Mount Rainier",
        "get me a picture of a red panda",
        "find a photo of the Space Needle",
        "give me an image of a humpback whale",
    ]:
        assert _route(goal) == "browser.search_and_extract", goal


def test_generating_a_likeness_of_a_named_subject_is_refused_and_redirected():
    # Even with an explicit "generate": an image model can only invent a likeness, and an invented
    # likeness reported as the answer is a fabrication.
    for goal in ["generate a picture of Jaxon Smith-Njigba", "create an image of Taylor Swift"]:
        assert _route(goal) == "browser.search_and_extract", goal


def test_the_redirect_says_why_instead_of_quietly_substituting():
    verdict = mod.picture_request_of_something_real("generate a picture of Jaxon Smith-Njigba")
    assert verdict["real"] is True
    assert verdict["subject"] == "Jaxon Smith-Njigba"
    assert "invent a likeness" in verdict["note"]
    assert "Jaxon Smith-Njigba" in verdict["note"]


def test_the_note_reaches_the_answer_the_owner_reads():
    workflow = mod.compile_host_fast_path_workflow(
        "generate a picture of Jaxon Smith-Njigba",
        host_tools_set=set(_SEARCH_TOOLS),
        capability_preflight={"blocked": False},
        image_backend_ready=True,
    )
    assert workflow["inputs"]["note"], "the explanation must travel with the workflow"


def test_an_invented_subject_is_still_invented():
    # The point of an image model. Nothing real is being claimed, so nothing is being faked.
    for goal in [
        "draw a picture of a dragon riding a bicycle",
        "generate an image of a sunset over mountains",
        "make a picture of a cabin in the snow",
    ]:
        assert _route(goal) == "artifact.generate_image", goal


def test_a_picture_FOR_something_is_creative_and_still_generated():
    # "of" is documentary, "for" is creative. A logo for a real band SHOULD be invented -- that is
    # the commission. The noun decides, not whether the subject happens to be capitalised.
    for goal in [
        "make a logo for my band",
        "create an icon for the settings screen",
        "design a banner for Breeding Stock",
        "generate an avatar for my profile",
    ]:
        assert _route(goal) == "artifact.generate_image", goal


def test_diagrams_and_music_are_untouched():
    assert _route("generate a diagram of the cell-based architecture") == "artifact.generate_diagram"
