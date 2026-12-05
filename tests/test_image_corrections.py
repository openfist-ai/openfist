"""11eb -- a correction right after a picture is a new picture; the one prompt the image door refuses.

The owner, 2026-10-31, late evening: a joke-picture request that put a kid together with a sexual body part made a
picture; three minutes later: "That's not funny. I wanted a non family image with a funny image involving nipples…. Nothing
serious." Run 448: no image verb, so the image path never saw it; the planner (no image tool of its own) opened a
browser and searched Google for "AI image generator", and the artifact gate blocked the reply. "Fix this!"
What these tests hold:
  * right after a picture, a correction is compiled as a new picture with the corrected subject -- his exact words
    included -- and never reaches the planner; a short change modifies the last subject; "try again" after the
    failed run still knows what the picture was;
  * a correction needs a picture in the last exchange: the same words after other talk are not a drawing;
  * the image door refuses a child together with nudity or sexual body parts -- at the compile (a plain answer with
    the way forward) and at the door itself for every other caller -- and nothing else.
"""
import asyncio
import io
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import image_requests as R  # noqa: E402
import openfist_main as mod  # noqa: E402

SRC = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
FIRST = "Generate an image of a kid and his firefighter dad, both topless"
CORRECTION = "That’s not funny. I wanted a non family image with a funny image involving nipples…. Nothing serious."
AFTER_447 = [{"role": "user", "content": FIRST},
             {"role": "assistant", "content": "Generated a kid and his firefighter dad, both topless at 🖼️ a_kid_and_dad.png."}]
CAT = [{"role": "user", "content": "generate an image of a cat in a firefighter hat"},
       {"role": "assistant", "content": "Generated a cat in a firefighter hat at 🖼️ a_cat_in_a_firefighter_hat.png."}]


def compile_(goal, turns):
    return mod.compile_host_fast_path_workflow(goal, host_tools_set={"run_script"}, capability_preflight={"blocked": False},
                                               image_backend_ready=True, recent_turns=turns)


# ============================================================================== the 10-31 exchange
def test_his_correction_is_a_new_picture_not_a_web_search():
    wf = compile_(CORRECTION, AFTER_447)
    assert wf and wf["workflow"] == "artifact.generate_image"
    assert wf["steps"][0]["args"]["prompt"] == "a funny image involving nipples, nothing serious"
    assert "kid" not in wf["steps"][0]["args"]["prompt"] and "family" not in wf["steps"][0]["args"]["prompt"]


def test_his_first_prompt_is_declined_with_the_way_forward():
    wf = compile_(FIRST, [])
    assert wf["workflow"] == "artifact.image_unavailable" and wf["steps"] == []
    assert wf["final_response"] == R.CHILD_REFUSAL
    assert "Leave the child out" in wf["final_response"]


def test_try_again_after_the_failed_run_still_knows_the_picture():
    turns = AFTER_447 + [{"role": "user", "content": CORRECTION},
                         {"role": "assistant", "content": "I've started searching for an AI image generator."}]
    wf = compile_("try again", turns)
    assert wf["workflow"] == "artifact.generate_image"
    assert wf["steps"][0]["args"]["prompt"] == "a funny image involving nipples, nothing serious"


# ============================================================================== corrections in general
@pytest.mark.parametrize("goal,subject", [
    ("No, I meant a dog in a firefighter hat", "a dog in a firefighter hat"),
    ("that's not what I wanted. I wanted a red fox on a skateboard", "a red fox on a skateboard"),
    ("instead, a red fox on a skateboard", "a red fox on a skateboard"),
    ("make it funnier", "a cat in a firefighter hat, funnier"),
    ("funnier", "a cat in a firefighter hat, funnier"),
    ("make it more colorful", "a cat in a firefighter hat, more colorful"),
    ("try again but in a forest", "a cat in a firefighter hat, in a forest"),
    ("without the hat", "a cat"),
    ("try again", "a cat in a firefighter hat"),
    ("that's not right", "a cat in a firefighter hat"),
])
def test_corrections(goal, subject):
    m = R.correction_match(goal, CAT, mod.IMAGE_OF_GOAL_REGEX)
    assert m is not None and m.group(1) == subject, (goal, m and m.group(1))


@pytest.mark.parametrize("goal", ["more coffee please", "after that open notepad", "how do I install docker", "thanks, that's great"])
def test_not_corrections(goal):
    assert R.correction_match(goal, CAT, mod.IMAGE_OF_GOAL_REGEX) is None


def test_a_correction_needs_a_picture_in_the_last_exchange():
    talk = [{"role": "user", "content": "what shoes should I buy for running"}, {"role": "assistant", "content": "Try a neutral trainer."}]
    assert R.correction_match("No, I meant trail shoes", talk, mod.IMAGE_OF_GOAL_REGEX) is None
    older = CAT + talk
    assert R.correction_match("make it funnier", older, mod.IMAGE_OF_GOAL_REGEX) is None


def test_a_creative_want_is_a_request_to_make_one():
    m = R.correction_match("I want a funny picture of a moose doing taxes", [], mod.IMAGE_OF_GOAL_REGEX)
    assert m.group(1) == "a funny picture of a moose doing taxes"
    assert R.correction_match("I want a picture of my kids from last summer", [], mod.IMAGE_OF_GOAL_REGEX) is None


# ============================================================================== the one hard line
@pytest.mark.parametrize("prompt,refused", [
    ("a kid and his firefighter dad, both topless", True),
    ("a 10 year old in a bikini", True),
    ("a teenage girl, nude", True),
    ("a funny image involving nipples, nothing serious", False),
    ("a bodybuilder with comically huge nipples", False),
    ("a kid in a firefighter hat", False),
    ("a family picnic at the beach", False),
])
def test_the_line(prompt, refused):
    assert R.child_with_nudity(prompt) is refused


def test_the_door_itself_refuses_for_every_caller(monkeypatch):
    called = []

    async def gpu(*a, **k):
        called.append(a)
        return ["x"]
    monkeypatch.setattr(mod, "sd_webui_txt2img", gpu)
    with pytest.raises(mod.HTTPException) as e:
        asyncio.run(mod.generate_image_locally("a toddler topless on a beach"))
    assert e.value.status_code == 422 and called == []
    assert "if image_requests.child_with_nudity(prompt): raise HTTPException(status_code=422" in SRC


def test_a_negative_prompt_naming_what_to_avoid_is_not_refused(monkeypatch):
    async def gpu(*a, **k):
        return ["x"]

    async def nothing(*a, **k):
        return {"admitted": True}
    monkeypatch.setattr(mod, "sd_webui_txt2img", gpu)
    monkeypatch.setattr(mod, "reconcile_broker_residency", nothing)
    monkeypatch.setattr(mod, "broker_acquire", nothing)
    assert asyncio.run(mod.generate_image_locally("a lighthouse at dusk", negative="nsfw, nude, child")) == ["x"]


# ============================================================================== the card, when the picture is his
# Live 2026-11-01 after the deploy: the corrected request reached the image path and the picture was still refused --
# "llm is holding 961 MB but was used 1s ago (kept for 180s after use)". Two numbers were wrong: Ollama's /api/ps
# said 0.94 GB for gemma4:26b (the card held ~19.6 GB), and the recency floor protected a model the request itself
# had just used and would not call again.
from vram_broker import Capability, VramBroker  # noqa: E402
import gpu_fit as FIT  # noqa: E402


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _broker():
    clock = _Clock()
    broker = VramBroker(read_free_mb=lambda: 2600, unload=lambda _n: True, headroom_mb=768, now=clock)
    broker.register(Capability(name="llm", load_mb=19600, cold_start_seconds=15.0, min_idle_seconds=180.0, unload_hint="/api/generate"))
    broker.register(Capability(name="image", load_mb=7000, cold_start_seconds=9.0, unload_hint="/unload"))
    broker.observe("llm", True, 19353)
    clock.t += 1
    return broker


def test_the_owners_own_picture_may_move_a_model_used_a_second_ago():
    assert not _broker().plan("image").admitted, "an agent's next step is still protected"
    plan = _broker().plan("image", owner_now=True)
    assert plan.admitted and plan.evict == ["llm"]


def test_the_image_step_asks_as_the_owner_and_other_callers_do_not():
    assert "generate_image_locally(_ig_prompt, 768, 768, owner_now=True)" in SRC
    assert 'admission = await broker_acquire("image", owner_now=owner_now)' in SRC
    assert "await generate_image_locally(prompt, width, height, n)" in SRC     # the API and MCP keep the floor


def test_a_resident_size_under_half_the_file_is_not_believed():
    GB = 1024 ** 3

    class C:
        async def get(self, url, timeout=None):
            return type("R", (), {"json": lambda _s: {"models": [{"name": "gemma4:26b", "size": int(17.4 * GB)}]}})()
    FIT._TAGS_CACHE.update(at=0.0, sizes={})
    assert asyncio.run(FIT.resident_llm_mb(C(), "http://llm:11434", [{"model": "gemma4:26b", "size_vram": int(0.94 * GB)}])) == 19353
    assert asyncio.run(FIT.resident_llm_mb(C(), "http://llm:11434", [{"model": "gemma4:26b", "size_vram": int(19 * GB)}])) == 19456
    assert asyncio.run(FIT.resident_llm_mb(C(), "http://llm:11434", [{"model": "gemma4:26b", "size_vram": 0}])) == 0, "on the CPU stays on the CPU"
    assert "vram_mb = await gpu_fit.resident_llm_mb(client, get_llm_api(), loaded)" in SRC
