"""§11ah: routing by meaning. Regex triggers are the deterministic lane; when they all miss, a small
model picks among a SHORT candidate list chosen by vocabulary overlap, and its pick is accepted only
when it is a listed candidate, confident enough for what the skill does, and every slot value is
verbatim in the goal. It never outranks a regex hit and never costs a model call for a goal that
shares no vocabulary with any skill.

Live motivation (2026-09-10): 'copy hello from openfist to the clipboard' (no quotes) missed the
clipboard_write regex, went to the planner, took ~60 s and came back hedged by the verifier."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "openfist-service"))
import skill_packs as sp  # noqa: E402
import openfist_main as m  # noqa: E402

SKILLS, _ = sp.load_skill_packs(REPO / "skill-packs")


# ---------------------------------------------------------------- candidates (no model)
def test_candidates_come_from_vocabulary_overlap_and_are_capped():
    c = sp.semantic_candidates("put hello on the clipboard for me", SKILLS)
    assert c and c[0]["skill"].name == "clipboard_write"
    assert all(x["overlap"] for x in c)
    assert len(sp.semantic_candidates("open close focus window app process disk memory cpu gpu clipboard", SKILLS)) <= sp.SEMANTIC_MAX_CANDIDATES


def test_a_goal_with_no_skill_vocabulary_costs_nothing():
    assert sp.semantic_candidates("let's talk about dinner", SKILLS) == []
    assert sp.semantic_candidates("", SKILLS) == []
    assert sp.semantic_candidates("x" * (sp.SEMANTIC_MAX_GOAL_CHARS + 1) + " clipboard", SKILLS) == []


def test_keywords_outweigh_incidental_words():
    c = sp.semantic_candidates("launch the calculator app please", SKILLS)
    assert c[0]["skill"].name == "open_app"


# ---------------------------------------------------------------- the pick is verified, not trusted
def _cands(*names):
    return [{"skill": SKILLS[n], "score": 1, "overlap": []} for n in names]


def test_the_pick_must_be_a_listed_candidate_and_confident():
    cands = _cands("clipboard_write", "clipboard_read")
    goal = "put hello there on the clipboard"
    assert sp.verify_semantic_choice(goal, {"skill": "none"}, cands) is None
    assert sp.verify_semantic_choice(goal, {"skill": "disk_space", "confidence": 0.99}, cands) is None
    assert sp.verify_semantic_choice(goal, "garbage", cands) is None
    assert sp.verify_semantic_choice(goal, {"skill": "clipboard_write", "slots": {"text": "hello there"}, "confidence": 0.5}, cands) is None
    ok = sp.verify_semantic_choice(goal, {"skill": "clipboard_write", "slots": {"text": "hello there"}, "confidence": 0.9}, cands)
    assert ok and ok["skill"].name == "clipboard_write" and ok["slots"] == {"text": "hello there"}


def test_an_action_skill_needs_more_confidence_than_a_read_only_one():
    assert not SKILLS["clipboard_write"].read_only and SKILLS["clipboard_read"].read_only
    read = sp.verify_semantic_choice("show me the clipboard please", {"skill": "clipboard_read", "confidence": 0.78}, _cands("clipboard_read"))
    assert read is not None
    act = sp.verify_semantic_choice("put hi on the clipboard", {"skill": "clipboard_write", "slots": {"text": "hi"}, "confidence": 0.78}, _cands("clipboard_write"))
    assert act is None, "0.78 is enough to read, not enough to act"
    assert sp.SEMANTIC_MIN_CONFIDENCE_ACTION > sp.SEMANTIC_MIN_CONFIDENCE_READ_ONLY


def test_a_slot_value_the_model_invented_is_refused():
    cands = _cands("clipboard_write")
    goal = "put hello on the clipboard"
    assert sp.verify_semantic_choice(goal, {"skill": "clipboard_write", "slots": {"text": "hello world"}, "confidence": 0.95}, cands) is None
    assert sp.verify_semantic_choice(goal, {"skill": "clipboard_write", "slots": {}, "confidence": 0.95}, cands) is None
    quoted = sp.verify_semantic_choice(goal, {"skill": "clipboard_write", "slots": {"text": "\"hello\""}, "confidence": 0.95}, cands)
    assert quoted and quoted["slots"]["text"] == "hello"


def test_the_prompt_lists_only_the_candidates_and_demands_json():
    msgs = sp.build_semantic_route_messages("put hello on the clipboard", _cands("clipboard_write", "clipboard_read"))
    text = "\n".join(x["content"] for x in msgs)
    assert "clipboard_write" in text and "clipboard_read" in text and "disk_space" not in text
    assert "EXACTLY" in text and '"skill"' in text and '"confidence"' in text


# ---------------------------------------------------------------- the service lane
def test_the_semantic_lane_produces_the_same_workflow_shape_the_regex_lane_does(monkeypatch):
    async def fake_chat(messages, model, options_override=None):
        return {"message": {"content": '{"skill": "clipboard_write", "slots": {"text": "hello from openfist"}, "confidence": 0.93}'}}
    monkeypatch.setattr(m, "provider_chat", fake_chat)
    monkeypatch.setattr(m, "DEFAULT_SKILL_SEMANTIC_ROUTING_ENABLED", True)
    monkeypatch.setattr(m, "SKILL_PACKS", SKILLS)
    trace = []
    wf = asyncio.run(m.match_skill_pack_semantic(
        "copy hello from openfist to the clipboard", platform="windows",
        host_tools_set={"clipboard_write", "clipboard_read"}, trace=trace))
    assert wf and wf["workflow"] == "skill.clipboard_write" and wf["route_lane"] == "semantic"
    assert wf["steps"][0]["args"]["text"] == "hello from openfist"
    assert trace[-1]["action"] == "skill_semantic_route" and trace[-1]["outcome"] == "matched"


def test_the_semantic_lane_refuses_a_skill_this_host_cannot_run(monkeypatch):
    async def fake_chat(messages, model, options_override=None):
        return {"message": {"content": '{"skill": "clipboard_write", "slots": {"text": "hi"}, "confidence": 0.93}'}}
    monkeypatch.setattr(m, "provider_chat", fake_chat)
    monkeypatch.setattr(m, "DEFAULT_SKILL_SEMANTIC_ROUTING_ENABLED", True)
    monkeypatch.setattr(m, "SKILL_PACKS", SKILLS)
    trace = []
    wf = asyncio.run(m.match_skill_pack_semantic("put hi on the clipboard", platform="windows", host_tools_set={"run_script"}, trace=trace))
    assert wf is None and trace[-1]["outcome"] == "uncompilable"


def test_a_model_error_or_a_none_answer_falls_through_silently(monkeypatch):
    async def boom(messages, model, options_override=None):
        raise RuntimeError("model down")
    monkeypatch.setattr(m, "provider_chat", boom)
    monkeypatch.setattr(m, "DEFAULT_SKILL_SEMANTIC_ROUTING_ENABLED", True)
    monkeypatch.setattr(m, "SKILL_PACKS", SKILLS)
    trace = []
    assert asyncio.run(m.match_skill_pack_semantic("put hi on the clipboard", platform="windows", host_tools_set=None, trace=trace)) is None
    assert trace[-1]["outcome"] == "error"

    async def none_answer(messages, model, options_override=None):
        return {"message": {"content": '{"skill": "none", "confidence": 0.2}'}}
    monkeypatch.setattr(m, "provider_chat", none_answer)
    trace = []
    assert asyncio.run(m.match_skill_pack_semantic("put hi on the clipboard", platform="windows", host_tools_set=None, trace=trace)) is None
    assert trace[-1]["outcome"] == "rejected"


def test_no_vocabulary_overlap_means_no_model_call(monkeypatch):
    called = []
    async def spy(messages, model, options_override=None):
        called.append(1)
        return {"message": {"content": "{}"}}
    monkeypatch.setattr(m, "provider_chat", spy)
    monkeypatch.setattr(m, "DEFAULT_SKILL_SEMANTIC_ROUTING_ENABLED", True)
    monkeypatch.setattr(m, "SKILL_PACKS", SKILLS)
    assert asyncio.run(m.match_skill_pack_semantic("let's talk about dinner", platform="windows", host_tools_set=None)) is None
    assert not called


def test_the_semantic_lane_runs_after_regex_and_before_learned_skills_and_is_announced():
    """§11al: the order is the contract of fast_path_stage.route_workflow; run_agent supplies the lanes."""
    stage = (REPO / "openfist-service" / "fast_path_stage.py").read_text(encoding="utf-8")
    fn = stage[stage.index("async def route_workflow("):]
    regex_at = fn.index("ports.compile_regex()")
    semantic_at = fn.index("await ports.semantic()")
    learned_at = fn.index("ports.learned_exact()")
    assert regex_at < semantic_at < learned_at, "regex first, then meaning, then learned replays"
    src = (REPO / "openfist-service" / "openfist_main.py").read_text(encoding="utf-8")
    assert "semantic=(lambda: match_skill_pack_semantic(" in src
    assert "Skill matched by meaning" in src
    assert '"lane": "regex"' in src and '"lane": "semantic"' in src, "/api/skill-packs/match must say which lane fired"
