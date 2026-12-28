"""11fr SI5 (PLAN 10au) -- a newer open model gets a bench night before it replaces anything.

The owner, 2026-12-06: "a newer open model found by the catalog refresh gets a bench night before it replaces anything".
What these tests hold:
  * what counts as newer: the same family line one generation on, or a catalog entry that names the main model in
    `supersedes`; of a like size; never a disabled model or one a night already tried;
  * the night tries a newer model that is ON this PC as its one change (no setting beside it), with the old main out of
    the card first, and judges it by the ratchet plus time: nothing that passed fails, not slower than 1.25x, and
    something better (a task newly passing, or 15 % faster);
  * kept = OLLAMA_MODEL in the .env block (one value per key, his own line kept); "undo the last self change" puts his
    line back byte for byte; reverted = nothing changes;
  * the night never downloads: a newer model that is not here is named in the result and gets one tray note, once;
  * a night with nothing newer in the catalog never asks the model runtime; OPENFIST_MODEL_TRIALS=false turns it off.
"""
import asyncio
import base64
import json
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "scripts" / "selfimprove"))
sys.path.insert(0, str(REPO / "scripts" / "bench"))

import loop as L  # noqa: E402
import model_trial as M  # noqa: E402
import self_improve as si  # noqa: E402

GIB = 1 << 30
CATALOG = [
    {"name": "gemma4:26b", "family": "gemma4", "size": 17 * GIB, "roles": ["main"]},
    {"name": "gemma5:27b", "family": "gemma5", "size": 18 * GIB, "roles": ["main"]},
    {"name": "gemma5:4b", "family": "gemma5", "size": 3 * GIB, "roles": ["main", "fast"]},        # half the brain: not like for like
    {"name": "gemma3:27b", "family": "gemma3", "size": 17 * GIB, "roles": ["main"]},           # older
    {"name": "qwen3.6:27b", "family": "qwen3.6", "size": 16 * GIB, "roles": ["main"]},         # another line
    {"name": "gemma5:e4b", "family": "gemma5", "size": 17 * GIB, "roles": ["fast"]},           # not a main model
    {"name": "mistral-small:24b", "family": "mistral-small", "size": 14 * GIB, "roles": ["main"]},
]


def rep(outcomes, wall=2.0, repeats=1):
    return {"results": [{"task": t, "class": "c", "passed": ok, "rep": r, "steps": 3, "wall_s": wall}
                        for t, ok in outcomes.items() for r in range(repeats)]}


# --------------------------------------------------------------------------- what is newer
def test_a_family_line_is_its_name_without_the_version():
    assert M.line_of("gemma4") == ("gemma*", (4,)) and M.line_of("qwen3.6") == ("qwen*", (3, 6))
    assert M.line_of("qwen2.5-coder") == ("qwen*-coder", (2, 5)) and M.line_of("qwen3-coder") == ("qwen*-coder", (3,))
    assert M.line_of("qwen3.6")[1] > M.line_of("qwen3.5")[1] > M.line_of("qwen3")[1]
    assert M.line_of("mistral-small") is None and M.line_of("gpt-oss") is None, "no version number: nothing is newer by name"


def test_the_newer_model_is_the_same_line_one_generation_on_and_of_a_like_size():
    p = M.plan(CATALOG, "gemma4:26b", {"gemma4:26b": 17 * GIB, "gemma5:27b": 18 * GIB})
    assert [c["name"] for c in p["candidates"]] == ["gemma5:27b"]
    assert p["try"] == "gemma5:27b" and p["waiting"] == [] and "gemma5 is newer than gemma4" in p["why"]


def test_a_release_can_name_a_successor_across_lines():
    cat = CATALOG + [{"name": "newfam:30b", "family": "newfam", "size": 18 * GIB, "roles": ["main"], "supersedes": ["gemma4:26b"]}]
    p = M.plan(cat, "gemma4:26b", {"gemma4:26b": 17 * GIB})
    assert {c["name"] for c in p["candidates"]} == {"gemma5:27b", "newfam:30b"}
    assert any(c["why"] == "named as its successor" for c in p["candidates"])


def test_a_disabled_or_already_tried_model_is_never_a_candidate():
    inst = {"gemma4:26b": 17 * GIB, "gemma5:27b": 18 * GIB}
    assert M.plan(CATALOG, "gemma4:26b", inst, disabled=["gemma5:27b"])["candidates"] == []
    assert M.plan(CATALOG, "gemma4:26b", inst, tried_models=["gemma5:27b"])["candidates"] == []
    led = [{"proposals": [{"knob": "OLLAMA_MODEL", "from": "gemma4:26b", "to": "gemma5:27b"}], "verdict": {"keep": False}}]
    assert M.tried(led) == {"gemma5:27b"}


def test_a_newer_model_not_on_this_pc_waits_for_him_and_the_runtime_unasked_tries_nothing():
    p = M.plan(CATALOG, "gemma4:26b", {"gemma4:26b": 17 * GIB})
    assert p["try"] is None and [w["name"] for w in p["waiting"]] == ["gemma5:27b"] and "not on this PC" in p["why"]
    tag, title, detail = M.tray_text(p)
    assert tag == "gemma5:27b" and "Settings -> Models" in detail and "nothing changes until it wins" in detail
    blind = M.plan(CATALOG, "gemma4:26b", None)
    assert blind["try"] is None and blind["waiting"] == [] and "could not be asked" in blind["why"]


def test_the_newest_of_its_line_has_nothing_to_try_and_says_so():
    p = M.plan(CATALOG, "gemma5:27b", {"gemma5:27b": 18 * GIB})
    assert p["candidates"] == [] and "newest main model of its line" in p["why"]
    assert "not in the catalog" in M.plan(CATALOG, "custom:latest", {})["why"]


def test_the_shipped_catalog_reads_and_never_proposes_the_main_itself():
    cat = M.read_catalog((REPO / "model-catalog.json").read_text(encoding="utf-8"))
    assert cat, "the shipped catalog has models"
    for main in ("gemma4:26b", "qwen3.5:27b", "gemma3:27b"):
        p = M.plan(cat, main, {})
        assert all(c["name"] != main for c in p["candidates"])
        assert all(M.line_of(next(m for m in cat if M.norm(m["name"]) == c["name"])["family"]) for c in p["candidates"])


# --------------------------------------------------------------------------- the knob and the judge
def test_the_model_is_on_the_trial_surface_but_no_failure_ever_proposes_it():
    knob = si.KNOBS_BY_NAME["OLLAMA_MODEL"]
    assert knob is si.MODEL_KNOB and knob not in si.TUNING_SURFACE and knob in si.TRIAL_SURFACE
    assert not knob.fixes, "no triage category moves the main model"
    findings = [{"task": "t", "category": c, "determinism": "always"} for c in ("timeout", "verifier_miscall", "no_action_taken", "planner_loop")]
    assert all(p["knob"] != "OLLAMA_MODEL" for p in si.propose(findings, max_changes=9))
    assert knob.in_bounds("gemma5:27b") and knob.in_bounds("hf.co/org/model:q4_k_m")
    assert not knob.in_bounds("gemma5; del x") and not knob.in_bounds("") and not knob.in_bounds("a b")
    assert knob.nudge("gemma4:26b") == "gemma4:26b"
    assert "OLLAMA_MODEL=gemma5:27b" in si.render_env({"OLLAMA_MODEL": "gemma5:27b"})


def test_the_model_knob_reaches_the_container_with_the_default_it_has():
    defaults = L.compose_defaults((REPO / "docker-compose.yml").read_text(encoding="utf-8"))
    assert si.MODEL_KNOB.coerce(defaults["OLLAMA_MODEL"]) == si.MODEL_KNOB.default


@pytest.mark.parametrize("before,after,wall_after,keep,said", [
    ({"a": True, "b": True}, {"a": True, "b": False}, 1.0, False, "now fail"),
    ({"a": True}, {"a": True}, 2.6, False, "as long"),
    ({"a": True}, {"a": True}, 1.6, True, "same tasks pass"),
    ({"a": True}, {"a": True}, 1.9, False, "not better enough"),
    ({"a": False, "b": True}, {"a": True, "b": True}, 2.2, True, "newly passing"),
])
def test_a_model_wins_by_the_ratchet_and_by_time(before, after, wall_after, keep, said):
    v = si.gate_model(rep(before), rep(after, wall=wall_after), rep({"h": True}), rep({"h": True}, wall=wall_after))
    assert v["keep"] is keep and said in v["reason"], v["reason"]
    assert v["seconds"]["before"] > 0


def test_a_model_that_breaks_a_held_out_task_is_not_kept_however_fast():
    v = si.gate_model(rep({"a": True}), rep({"a": True}, wall=0.5), rep({"h1": True, "h2": True}), rep({"h1": True, "h2": False}, wall=0.5))
    assert not v["keep"] and "held-out" in v["reason"] and "h2" in v["reason"]


# --------------------------------------------------------------------------- one model night, with the world faked
ENV = "﻿OLLAMA_MODEL=gemma4:26b\r\nOPENFIST_LOCAL_API_TOKEN=keep-me\r\n# a comment\r\n"


def raw(path):
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


@pytest.fixture()
def night(tmp_path, monkeypatch, capsys):
    with open(tmp_path / ".env", "w", encoding="utf-8", newline="") as fh:   # the host runs 3.9: no write_text(newline=)
        fh.write(ENV)
    (tmp_path / "docker-compose.yml").write_text((REPO / "docker-compose.yml").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "model-catalog.json").write_text(json.dumps({"models": CATALOG}), encoding="utf-8")
    monkeypatch.setattr(L, "ROOT", tmp_path)
    monkeypatch.setattr(L, "DEFAULT_ENV", tmp_path / ".env.selfimprove")
    monkeypatch.setattr(L, "STATE_DIR", tmp_path / "evaluation" / "self-improve")
    monkeypatch.setattr(L, "_health", lambda timeout_s=180.0: True)
    monkeypatch.setattr(L, "undeployed", lambda: False)
    monkeypatch.setattr(L, "_host_call", lambda tool, args: {"ok": True, "jobs": [], "queue": []})
    monkeypatch.setattr(L, "_beat_state", lambda: {})   # 10bd GW3: never the live beat file
    world = types.SimpleNamespace(root=tmp_path, restarts=[], swaps=[], benches={}, asked=[],
                                  installed={"gemma4:26b": 17 * GIB, "gemma5:27b": 18 * GIB})

    def restart(candidate, log):
        trial = tmp_path / ".env.selfimprove"
        world.restarts.append((candidate, trial.read_text(encoding="utf-8") if trial.is_file() else ""))
    monkeypatch.setattr(L, "restart", restart)
    monkeypatch.setattr(L, "swap_loaded", lambda unload, load, log: world.swaps.append((unload, load)))

    def installed():
        world.asked.append(1)
        return dict(world.installed) if world.installed is not None else None
    monkeypatch.setattr(L, "installed_models", installed)
    fake_triage = types.ModuleType("triage")
    fake_triage.triage = lambda report: {"findings": [{"task": r["task"], "category": "verifier_miscall", "determinism": "always"}
                                                       for r in report["results"] if not r["passed"]]}
    monkeypatch.setitem(sys.modules, "triage", fake_triage)
    monkeypatch.setattr(L, "run_bench", lambda label, repeats, tasks, watch, log, poll_s=60.0: world.benches[label])

    def go(*argv):
        code = L.main(["cycle", "--ledger", str(tmp_path / "ledger.json"), *argv])
        line = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith(L.RESULT_MARK)][-1]
        return code, json.loads(line[len(L.RESULT_MARK):])
    world.go = go
    return world


def test_a_newer_model_on_this_pc_gets_the_night_to_itself_and_is_kept_when_it_wins(night):
    night.benches.update({"si-base": rep({"a": False, "b": True}, wall=4.0), "si-heldout": rep({"h": True}, wall=4.0),
                          "si-cand": rep({"a": False, "b": True}, wall=3.0), "si-cand-heldout": rep({"h": True}, wall=3.0)})
    code, res = night.go()
    assert res["state"] == "kept", res
    assert [p["knob"] for p in res["proposals"]] == ["OLLAMA_MODEL"], "the model alone: one variable a night"
    assert night.restarts[0][0] is True and "OLLAMA_MODEL=gemma5:27b" in night.restarts[0][1]
    assert "OPENFIST_AGENT_VERIFIER" not in night.restarts[0][1], "no setting beside the model"
    assert night.swaps == [("gemma4:26b", "gemma5:27b")], "the old main out of the card before the candidate's bench"
    assert res["unanswered"] == [], "the failure a setting would have answered is still the settings' (SI4 streaks unchanged)"
    own, block = L.split_env(raw(night.root / ".env"))
    assert block == {"OLLAMA_MODEL": "gemma5:27b"} and own["OLLAMA_MODEL"] == "gemma4:26b"
    live = [ln for ln in raw(night.root / ".env").splitlines() if ln.startswith("OLLAMA_MODEL=")]
    assert live == ["OLLAMA_MODEL=gemma5:27b"], "one live value: his line is disabled, not lost"
    led = si.Ledger.load(night.root / "ledger.json")
    assert led.entries[0]["model"]["to"] == "gemma5:27b" and led.entries[0]["kind"] == "settings"
    assert res["verdict"]["seconds"]["ratio"] == 0.75
    code, res = night.go("--rollback-reason", "real runs got worse")
    assert res["state"] == "rolled_back" and raw(night.root / ".env") == ENV, "undo puts his own line back byte for byte"


def test_a_failure_of_work_not_deployed_yet_moves_no_setting(night, monkeypatch):
    # 10bm, found 12-27: the night proposed a stricter verifier because the tests of undeployed work failed
    night.benches.update({"si-base": rep({"a": False}), "si-heldout": rep({"h": True})})
    monkeypatch.setattr(L, "model_plan", lambda ledger, settings: {"main": "gemma4:26b", "try": None, "waiting": [], "candidates": [], "why": ""})
    monkeypatch.setattr(L, "undeployed", lambda: True)
    code, res = night.go()
    assert res["state"] == "nothing_to_try" and res["proposals"] == [] and res["unanswered"] == [] and night.restarts == []
    assert "older code than the tests" in res["summary"]
    monkeypatch.setattr(L, "undeployed", lambda: False)
    code, res = night.go()
    assert res["proposals"], "the same failure on the deployed code is the settings' to answer"


def test_undeployed_compares_the_running_build_with_this_checkout(monkeypatch):
    import io as _io
    import json as _json
    import urllib.request
    spec = __import__("importlib.util").util.spec_from_file_location("wb", REPO / "scripts" / "which-build.py")
    which = __import__("importlib.util").util.module_from_spec(spec)
    spec.loader.exec_module(which)
    build = which.repo_fingerprint()
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _io.BytesIO(_json.dumps({"build": build}).encode()))
    assert L.undeployed() is False
    build["modules"]["sha256"] = "0" * 64
    assert L.undeployed() is True

    def down(*a, **k):
        raise OSError("down")
    monkeypatch.setattr(urllib.request, "urlopen", down)
    assert L.undeployed() is False, "could not tell: the night goes on"


def test_the_night_gives_the_training_supply_its_fixed_bench_runs_and_never_the_held_out_ones(night):
    # 11fr SI5 part 3: until 2026-12-09 the night's held-out passes were marked verified (20 runs on the owner's PC).
    def ran(label, outcomes):
        return {"label": label, "results": [{"task": t, "class": "c", "passed": ok, "rep": 0, "steps": 3, "wall_s": 2.0,
                                             "run_id": rid} for rid, (t, ok) in outcomes.items()]}
    night.benches.update({"si-base": ran("si-base", {1: ("a", False), 2: ("b", True)}),
                          "si-heldout": ran("si-heldout", {3: ("gen.x.001", True)}),
                          "si-cand": ran("si-cand", {4: ("a", True), 5: ("b", True)}),
                          "si-cand-heldout": ran("si-cand-heldout", {6: ("gen.x.001", True)})})
    code, res = night.go()
    assert res["state"] in ("kept", "reverted"), res
    assert [(o["run_id"], o["passed"]) for o in res["outcomes"]] == [("1", False), ("2", True), ("4", True), ("5", True)]
    assert "verified" not in res, "one list, one door (distill.record_outcomes)"


def test_a_newer_model_that_is_slower_is_reverted_and_leaves_nothing(night):
    night.benches.update({"si-base": rep({"a": True}, wall=2.0), "si-heldout": rep({"h": True}, wall=2.0),
                          "si-cand": rep({"a": True}, wall=3.0), "si-cand-heldout": rep({"h": True}, wall=3.0)})
    code, res = night.go()
    assert res["state"] == "reverted" and "as long" in res["summary"]
    assert raw(night.root / ".env") == ENV and not (night.root / ".env.selfimprove").exists()
    assert night.swaps[-1] == ("gemma5:27b", ""), "the loser leaves the card"
    night.benches.update({"si-base": rep({"a": False}), "si-cand": rep({"a": True}), "si-cand-heldout": rep({"h": True})})
    code, res = night.go()
    assert [p["knob"] for p in res["proposals"]] != ["OLLAMA_MODEL"], "a model is benched once; the next night is the settings'"


def test_the_night_never_downloads_a_newer_model_it_names_it(night):
    night.installed = {"gemma4:26b": 17 * GIB}
    night.benches.update({"si-base": rep({"a": True}), "si-heldout": rep({"h": True})})
    code, res = night.go()
    assert res["state"] == "nothing_to_try" and night.restarts == [] and night.swaps == []
    assert [w["name"] for w in res["model"]["waiting"]] == ["gemma5:27b"]


def test_nothing_newer_in_the_catalog_means_the_runtime_is_never_asked(night):
    (night.root / "model-catalog.json").write_text(json.dumps({"models": CATALOG[:1]}), encoding="utf-8")
    night.benches.update({"si-base": rep({"a": True}), "si-heldout": rep({"h": True})})
    code, res = night.go("--dry-run")
    assert night.asked == [] and "newest main model of its line" in res["summary"]


def test_model_trials_off_tries_no_model(night):
    with open(night.root / ".env", "a", encoding="utf-8", newline="") as fh:
        fh.write("OPENFIST_MODEL_TRIALS=false\r\n")
    night.benches.update({"si-base": rep({"a": True}), "si-heldout": rep({"h": True})})
    code, res = night.go()
    assert res["state"] == "nothing_to_try" and night.asked == [] and "off" in res["model"]["why"]


def test_a_planner_model_set_by_hand_keeps_the_main_model_out_of_the_night(night):
    with open(night.root / ".env", "a", encoding="utf-8", newline="") as fh:
        fh.write("OPENFIST_AGENT_PLANNING_MODEL=gemma4:26b\r\n")
    night.benches.update({"si-base": rep({"a": True}), "si-heldout": rep({"h": True})})
    code, res = night.go()
    assert res["model"]["try"] is None and "by hand" in res["model"]["why"] and night.asked == []


def test_a_dry_run_says_what_it_would_try_and_changes_nothing(night):
    night.benches.update({"si-base": rep({"a": True}), "si-heldout": rep({"h": True})})
    code, res = night.go("--dry-run")
    assert res["state"] == "measured" and "OLLAMA_MODEL gemma4:26b->gemma5:27b" in res["summary"]
    assert night.restarts == [] and night.swaps == [] and raw(night.root / ".env") == ENV


def test_the_models_command_reads_only(night, capsys):
    assert L.main(["models", "--ledger", str(night.root / "ledger.json")]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["try"] == "gemma5:27b" and night.restarts == [] and raw(night.root / ".env") == ENV


# --------------------------------------------------------------------------- the service side: one note, his words
def test_a_waiting_model_gets_one_tray_note_and_a_kept_one_says_it_switched(tmp_path, monkeypatch):
    import ledger
    import self_loop as S
    db = tmp_path / "of.db"
    plan = M.plan(CATALOG, "gemma4:26b", {"gemma4:26b": 17 * GIB})
    assert S.model_note(db, plan) is True
    assert S.model_note(db, plan) is False, "once per model"
    items = ledger.tray_items(str(db))
    assert len(items) == 1 and items[0]["title"] == "A newer model is in the catalog" and "gemma5:27b" in items[0]["detail"]
    assert S.model_note(db, {"waiting": []}) is False and S.model_note(db, None) is False

    class Ports:
        def __init__(self, text):
            self.text = text

        async def execute_tool(self, tool, args, timeout_seconds=None):
            if tool == "file_fetch":
                return {"ok": True, "result": {"ok": True, "content_base64": base64.b64encode(self.text.encode()).decode()}}
            return {"ok": True, "result": {"ok": True, "jobs": [], "queue": []}}

    now = datetime(2026, 12, 10, 11, 0, tzinfo=timezone.utc)
    result = {"state": "kept", "summary": "OLLAMA_MODEL gemma4:26b->gemma5:27b: kept: the same tasks pass", "cycle": 1,
              "model": {"main": "gemma4:26b", "try": "gemma5:27b", "waiting": []},
              "baseline": {"fixed": {"passed": 1, "total": 1, "per_class": {}, "failed": []}, "heldout": {"passed": 1, "total": 1}}}
    monkeypatch.setattr(S.skill_gate, "gate", lambda *a, **k: asyncio.sleep(0, result={"on": [], "off": []}))
    monkeypatch.setattr(S.self_change, "after_night", lambda *a, **k: asyncio.sleep(0, result={}))
    row = {"id": 0, "mode": "asked", "log": "x.log", "started_at": S._iso(now - timedelta(minutes=30))}
    out = asyncio.run(S.collect(db, Ports("[t]\n" + S.RESULT_MARK + json.dumps(result) + "\n"), row, now=now))
    assert out["state"] == "kept"
    assert any(t["title"] == "I switched my main model after a bench night" for t in ledger.tray_items(str(db)))


# --------------------------------------------------------------------------- 10bd GW4: two modes, automatic his choice
@pytest.mark.parametrize("value,mode", [(None, "auto"), ("", "auto"), ("auto", "auto"), ("automatic", "auto"),
                                        ("ask", "ask"), (" Approve ", "ask"), ("user approves", "ask"), ("bogus", "auto")])
def test_model_switches_are_automatic_unless_he_chose_to_approve_them(value, mode):
    assert M.switch_mode(value) == mode


def test_in_ask_mode_a_winning_model_is_recorded_and_waits_for_his_ok(night):
    with open(night.root / ".env", "a", encoding="utf-8", newline="") as fh:
        fh.write("OPENFIST_MODEL_SWITCH=ask\r\n")
    night.benches.update({"si-base": rep({"a": False, "b": True}, wall=4.0), "si-heldout": rep({"h": True}, wall=4.0),
                          "si-cand": rep({"a": False, "b": True}, wall=3.0), "si-cand-heldout": rep({"h": True}, wall=3.0)})
    code, res = night.go()
    assert res["state"] == "reverted" and res["verdict"]["awaiting_ok"] is True and "waiting for your OK" in res["summary"]
    assert raw(night.root / ".env") == ENV + "OPENFIST_MODEL_SWITCH=ask\r\n", "nothing kept: his file as it was"
    assert night.swaps[-1] == ("gemma5:27b", ""), "the winner leaves the card until he says"
    led = si.Ledger.load(night.root / "ledger.json")
    assert led.entries[0]["model"]["to"] == "gemma5:27b" and not led.entries[0]["verdict"]["keep"]
    title, detail = M.awaiting_text(res)
    assert "waits for your OK" in title and "gemma5:27b" in detail and "OPENFIST_MODEL_SWITCH=auto" in detail
    assert M.held_for_ok({"keep": False, "reason": "reverted: slower"}, "ask") == {"keep": False, "reason": "reverted: slower"}
    assert M.held_for_ok({"keep": True, "reason": "kept"}, "auto") == {"keep": True, "reason": "kept"}


def test_the_service_opens_one_note_for_a_winner_that_waits(tmp_path, monkeypatch):
    import ledger
    import self_loop as S
    db = tmp_path / "of.db"

    class Ports:
        def __init__(self, text):
            self.text = text

        async def execute_tool(self, tool, args, timeout_seconds=None):
            if tool == "file_fetch":
                return {"ok": True, "result": {"ok": True, "content_base64": base64.b64encode(self.text.encode()).decode()}}
            return {"ok": True, "result": {"ok": True, "jobs": [], "queue": []}}

    now = datetime(2026, 12, 10, 11, 0, tzinfo=timezone.utc)
    result = {"state": "reverted", "summary": "OLLAMA_MODEL gemma4:26b->gemma5:27b: won the bench (kept: ...); waiting for your OK",
              "cycle": 1, "model": {"main": "gemma4:26b", "try": "gemma5:27b", "waiting": []},
              "verdict": {"keep": False, "awaiting_ok": True, "reason": "won the bench"},
              "baseline": {"fixed": {"passed": 1, "total": 1, "per_class": {}, "failed": []}, "heldout": {"passed": 1, "total": 1}}}
    monkeypatch.setattr(S.skill_gate, "gate", lambda *a, **k: asyncio.sleep(0, result={"on": [], "off": []}))
    monkeypatch.setattr(S.self_change, "after_night", lambda *a, **k: asyncio.sleep(0, result={}))
    row = {"id": 0, "mode": "asked", "log": "x.log", "started_at": S._iso(now - timedelta(minutes=30))}
    out = asyncio.run(S.collect(db, Ports("[t]\n" + S.RESULT_MARK + json.dumps(result) + "\n"), row, now=now))
    assert out["state"] == "reverted"
    titles = [t["title"] for t in ledger.tray_items(str(db))]
    assert titles == ["A newer model won last night's bench and waits for your OK"]
    assert M.awaiting_text({**result, "verdict": {"keep": False}}) is None, "a plain loser opens no note"
