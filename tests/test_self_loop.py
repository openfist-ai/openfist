"""11fr (PLAN 10au SI0 + SI1) -- OpenFist shows whether it is improving, and tunes itself every night.

The owner, 2026-12-06: "the ability for openfist to recursively optimize and self improve." Phase 8b's cycle existed and
had never run. What these tests hold:
  * the scoreboard is read from the records (bench, held-out, real requests per class, no-model share, corrections);
  * the night runs from the scheduler, only when the card is free and he is away, and its result is read back;
  * the judge: a candidate that fixes one task and breaks another is reverted; a gain on tuned tasks with a loss on
    held-out tasks is not kept; real runs that got worse after a kept change roll it back;
  * a kept value reaches every later restart (a marked block in .env, one value per key), a reverted one leaves nothing;
  * "undo the last self change" restores the prior state; he comes back mid-night, the committed settings return;
  * every knob on the surface reaches the container, with the same default the container really has.
"""
import asyncio
import base64
import json
import re
import sqlite3
import sqlite_conn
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
import reliability  # noqa: E402
import self_improve as si  # noqa: E402
import self_loop as S  # noqa: E402

NOW = datetime(2026, 12, 9, 10, 30, tzinfo=timezone.utc)   # a Wednesday


def raw(path):
    """The file as it is on disk (line endings kept)."""
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


# --------------------------------------------------------------------------- the surface reaches the container
def test_every_knob_is_in_the_openfist_service_environment_with_the_default_the_container_has():
    defaults = L.compose_defaults((REPO / "docker-compose.yml").read_text(encoding="utf-8"))
    for knob in si.TUNING_SURFACE:
        assert knob.name in defaults, f"{knob.name}: a trial's --env-file .env.selfimprove would never reach the container"
        assert knob.coerce(defaults[knob.name]) == knob.default, f"{knob.name}: compose says {defaults[knob.name]}, the surface {knob.default}"


def test_the_night_driver_and_the_scoreboard_are_protected_from_the_loop():
    assert si.is_protected("scripts/selfimprove/loop.py")
    assert si.is_protected("openfist-service/self_loop.py")
    assert si.is_protected("scripts/bench/task_gen.py")


def test_the_nightly_bench_and_the_night_cycle_judge_the_same_hands_off_set():
    assert reliability.BENCH_HANDS_OFF is si.BENCH_HANDS_OFF
    assert reliability.BENCH_SKIP_HANDS_OFF is si.BENCH_SKIP_HANDS_OFF


# --------------------------------------------------------------------------- .env: one value per key, nothing else moves
ENV = "\ufeffOPENFIST_LOCAL_API_TOKEN=keep-me\r\nOPENFIST_AGENT_MAX_STEPS=14\r\n# a comment\r\nOTHER=1\r\n"


def test_a_kept_value_goes_in_a_marked_block_and_the_owners_line_is_disabled_not_lost():
    out = L.apply_env_block(ENV, {"OPENFIST_AGENT_MAX_STEPS": "18", "OPENFIST_AGENT_VERIFIER_SAMPLES": "5"})
    assert out.startswith("\ufeff") and "\r\n" in out and "\n" not in out.replace("\r\n", "")
    assert "OPENFIST_LOCAL_API_TOKEN=keep-me\r\n" in out and "# a comment\r\n" in out and "OTHER=1\r\n" in out
    assert L.DISABLED_PREFIX + "OPENFIST_AGENT_MAX_STEPS=14" in out
    live = [ln for ln in out.splitlines() if ln.startswith("OPENFIST_AGENT_MAX_STEPS=")]
    assert live == ["OPENFIST_AGENT_MAX_STEPS=18"], "exactly one live value per key, so no parser's precedence matters"
    own, block = L.split_env(out)
    assert own["OPENFIST_AGENT_MAX_STEPS"] == "14" and block == {"OPENFIST_AGENT_MAX_STEPS": "18", "OPENFIST_AGENT_VERIFIER_SAMPLES": "5"}
    assert L.apply_env_block(out, {"OPENFIST_AGENT_MAX_STEPS": "18", "OPENFIST_AGENT_VERIFIER_SAMPLES": "5"}) == out


def test_letting_go_of_a_value_restores_the_owners_own_line_byte_for_byte():
    kept = L.apply_env_block(ENV, {"OPENFIST_AGENT_MAX_STEPS": "18"})
    assert L.apply_env_block(kept, {}) == ENV


def test_the_block_holds_only_values_that_differ_from_the_owners():
    compose = (REPO / "docker-compose.yml").read_text(encoding="utf-8")
    base = L.owner_settings(ENV, compose)
    assert base["OPENFIST_AGENT_MAX_STEPS"] == 14 and base["OPENFIST_AGENT_VERIFIER_SAMPLES"] == 3
    eff = dict(base, OPENFIST_AGENT_VERIFIER_SAMPLES=5)
    assert L.block_values(eff, base) == {"OPENFIST_AGENT_VERIFIER_SAMPLES": "5"}
    assert L.live_settings(L.apply_env_block(ENV, {"OPENFIST_AGENT_VERIFIER_SAMPLES": "5"}), compose)["OPENFIST_AGENT_VERIFIER_SAMPLES"] == 5


def test_a_trial_restart_reads_both_env_files_the_way_nightly_did():
    assert L.restart_command(True)[:9] == ["docker", "compose", "-f", "docker-compose.yml", "--env-file", ".env", "--env-file", ".env.selfimprove", "up"]
    assert ".env.selfimprove" not in L.restart_command(False)
    assert L.restart_command(False)[-3:] == ["--no-deps", "--force-recreate", "openfist"]


# --------------------------------------------------------------------------- the judge
def rep(outcomes, repeats=1):
    return {"results": [{"task": t, "class": "c", "passed": ok, "rep": r, "steps": 3, "wall_s": 2.0}
                        for t, ok in outcomes.items() for r in range(repeats)]}


def test_a_candidate_that_fixes_one_task_and_breaks_another_is_reverted():
    v = si.gate_cycle(rep({"a": False, "b": True}), rep({"a": True, "b": False}), rep({"h": True}), rep({"h": True}))
    assert not v["keep"] and v["regressions"] == ["b"]


def test_a_gain_on_tuned_tasks_with_a_loss_on_held_out_tasks_is_not_kept():
    v = si.gate_cycle(rep({"a": False}), rep({"a": True}), rep({"h1": True, "h2": True}), rep({"h1": True, "h2": False}))
    assert not v["keep"] and "held-out" in v["reason"] and v["heldout"]["regressions"] == ["h2"]
    kept = si.gate_cycle(rep({"a": False}), rep({"a": True}), rep({"h1": True}), rep({"h1": True}))
    assert kept["keep"] and kept["heldout"]["ran"]


def test_real_runs_decide_whether_a_kept_change_stays():
    ok, bad = {"ok": 1}, {"ok": 0}
    assert si.real_runs_verdict([ok] * 3, [ok] * 20)["verdict"] == "wait"
    assert si.real_runs_verdict([ok] * 9 + [bad], [ok] * 5 + [bad] * 5)["verdict"] == "roll_back"
    assert si.real_runs_verdict([ok] * 8 + [bad] * 2, [ok] * 8 + [bad] * 2)["verdict"] == "hold"


def test_undo_the_last_self_change_restores_the_prior_state_and_keeps_the_record(tmp_path):
    led = si.Ledger.load(tmp_path / "l.json")
    led.record([], {"keep": True, "reason": "kept"}, {"OPENFIST_AGENT_MAX_STEPS": 12}, {"OPENFIST_AGENT_MAX_STEPS": 16})
    led.record([], {"keep": True, "reason": "kept"}, {"OPENFIST_AGENT_MAX_STEPS": 16}, {"OPENFIST_AGENT_MAX_STEPS": 20})
    assert led.effective_settings()["OPENFIST_AGENT_MAX_STEPS"] == 20
    line = led.undo_last("the owner asked")
    assert line["undoes"] == 2 and led.entries[1]["undone"] and len(led.entries) == 3
    assert led.effective_settings()["OPENFIST_AGENT_MAX_STEPS"] == 16
    led.undo_last("again")
    assert led.effective_settings()["OPENFIST_AGENT_MAX_STEPS"] == si.KNOBS_BY_NAME["OPENFIST_AGENT_MAX_STEPS"].default
    assert led.undo_last("nothing left") is None


def test_the_bench_is_read_per_task_so_two_repeats_still_read_14_of_14():
    s = L.bench_summary(rep({"a": True, "b": True, "c": False}, repeats=2))
    assert (s["passed"], s["total"], s["failed"]) == (2, 3, ["c"]) and s["per_class"] == {"c": [2, 3]}


def test_the_held_out_set_is_code_generated_hands_off_fixed_within_a_month_and_rotates(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "STATE_DIR", tmp_path)
    dec = L.heldout_file(datetime(2026, 12, 3, tzinfo=timezone.utc))
    assert L.heldout_file(datetime(2026, 12, 28, tzinfo=timezone.utc)) == dec
    jan = L.heldout_file(datetime(2027, 1, 3, tzinfo=timezone.utc))
    a, b = json.loads(dec.read_text())["tasks"], json.loads(jan.read_text())["tasks"]
    assert len(a) == si.HELDOUT_COUNT and {t["template"] for t in a} <= set(si.HELDOUT_TEMPLATES)
    assert [t["goal"] for t in a] != [t["goal"] for t in b]
    fixed = {t["id"] for t in json.loads((REPO / "scripts" / "bench" / "tasks.json").read_text(encoding="utf-8"))["tasks"]}
    assert not fixed & {t["id"] for t in a}


def test_he_is_back_when_playing_once_or_present_twice_and_unknown_is_not_back():
    answers = iter([{"level": "present"}, {"level": "away"}, {"level": "present"}, {"level": "present"}])
    w = L.PresenceWatch(lambda: next(answers))
    assert [w.back(), w.back(), w.back(), w.back()] == [False, False, False, True]
    assert L.PresenceWatch(lambda: {"level": "playing"}).back()
    assert not L.PresenceWatch(lambda: {}).back()


# --------------------------------------------------------------------------- one whole night, with the world faked
@pytest.fixture()
def night(tmp_path, monkeypatch, capsys):
    with open(tmp_path / ".env", "w", encoding="utf-8", newline="") as fh:   # the host runs 3.9: no write_text(newline=)
        fh.write(ENV)
    (tmp_path / "docker-compose.yml").write_text((REPO / "docker-compose.yml").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(L, "ROOT", tmp_path)
    monkeypatch.setattr(L, "DEFAULT_ENV", tmp_path / ".env.selfimprove")
    monkeypatch.setattr(L, "STATE_DIR", tmp_path / "evaluation" / "self-improve")
    monkeypatch.setattr(L, "_health", lambda timeout_s=180.0: True)
    monkeypatch.setattr(L, "undeployed", lambda: False)
    restarts = []
    monkeypatch.setattr(L, "restart", lambda candidate, log: restarts.append((candidate, (tmp_path / ".env.selfimprove").is_file())))
    fake_triage = types.ModuleType("triage")
    fake_triage.triage = lambda report: {"findings": [{"task": r["task"], "category": "verifier_miscall", "determinism": "always"}
                                                       for r in report["results"] if not r["passed"]]}
    monkeypatch.setitem(sys.modules, "triage", fake_triage)
    state = {"benches": {}}

    def fake_bench(label, repeats, tasks, watch, log, poll_s=60.0):
        out = state["benches"][label]
        if isinstance(out, Exception):
            raise out
        return out
    monkeypatch.setattr(L, "run_bench", fake_bench)

    def go(*argv):
        code = L.main(["cycle", "--ledger", str(tmp_path / "ledger.json"), *argv])
        line = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith(L.RESULT_MARK)][-1]
        return code, json.loads(line[len(L.RESULT_MARK):])
    return types.SimpleNamespace(root=tmp_path, restarts=restarts, benches=state["benches"], go=go)


def test_a_night_that_fixes_a_task_and_loses_nothing_keeps_the_change_in_env(night):
    night.benches.update({"si-base": rep({"a": False, "b": True}), "si-heldout": rep({"h": True}),
                          "si-cand": rep({"a": True, "b": True}), "si-cand-heldout": rep({"h": True})})
    code, res = night.go()
    assert code == 0 and res["state"] == "kept" and res["cycle"] == 1
    assert night.restarts == [(True, True), (False, False)], "trial with .env.selfimprove, then a plain restart on .env alone"
    own, block = L.split_env(raw(night.root / ".env"))
    assert block == {"OPENFIST_AGENT_VERIFIER_SAMPLES": "5"} and not (night.root / ".env.selfimprove").exists()
    led = si.Ledger.load(night.root / "ledger.json")
    assert led.entries[0]["evidence"]["candidate"]["fixed"]["passed"] == 2


def test_the_block_holds_only_knobs_the_loop_moved_never_a_snapshot_of_the_rest():
    led = si.Ledger(path=Path("unused"))
    led.record([{"knob": "OPENFIST_AGENT_VERIFIER_SAMPLES", "from": 3, "to": 5}], {"keep": True, "reason": "kept"},
               {"OPENFIST_AGENT_MAX_STEPS": 14, "OPENFIST_AGENT_VERIFIER_SAMPLES": 3}, {"OPENFIST_AGENT_MAX_STEPS": 14, "OPENFIST_AGENT_VERIFIER_SAMPLES": 5})
    led.record([{"knob": "OPENFIST_AGENT_MAX_STEPS", "from": 14, "to": 18}], {"keep": False, "reason": "reverted"}, {}, {})
    assert L.kept_changes(led) == {"OPENFIST_AGENT_VERIFIER_SAMPLES": 5}


def test_a_night_whose_candidate_breaks_a_held_out_task_leaves_nothing_behind(night):
    night.benches.update({"si-base": rep({"a": False}), "si-heldout": rep({"h": True}),
                          "si-cand": rep({"a": True}), "si-cand-heldout": rep({"h": False})})
    code, res = night.go()
    assert res["state"] == "reverted" and "held-out" in res["summary"]
    assert raw(night.root / ".env") == ENV and not (night.root / ".env.selfimprove").exists()
    assert night.restarts[-1] == (False, False)


def test_he_comes_back_mid_trial_and_the_committed_settings_return(night):
    night.benches.update({"si-base": rep({"a": False}), "si-heldout": rep({"h": True}), "si-cand": L.Yielded("the owner started playing")})
    code, res = night.go()
    assert res["state"] == "yielded" and "playing" in res["summary"]
    assert not (night.root / ".env.selfimprove").exists() and night.restarts[-1] == (False, False)
    assert raw(night.root / ".env") == ENV


def test_a_green_night_tries_nothing_and_a_dry_run_changes_nothing(night):
    night.benches.update({"si-base": rep({"a": True}), "si-heldout": rep({"h": True})})
    assert night.go()[1]["state"] == "nothing_to_try" and night.restarts == []
    night.benches.update({"si-base": rep({"a": False})})
    code, res = night.go("--dry-run")
    assert res["state"] == "measured" and "would try" in res["summary"] and night.restarts == []
    assert raw(night.root / ".env") == ENV


def test_a_rollback_night_undoes_the_newest_kept_change(night):
    night.benches.update({"si-base": rep({"a": False}), "si-heldout": rep({"h": True}),
                          "si-cand": rep({"a": True}), "si-cand-heldout": rep({"h": True})})
    assert night.go()[1]["state"] == "kept"
    code, res = night.go("--rollback-reason", "real runs got worse")
    assert res["state"] == "rolled_back"
    assert raw(night.root / ".env") == ENV


# --------------------------------------------------------------------------- the service side: SI0
def db_with_records(tmp_path):
    db = tmp_path / "of.db"
    with sqlite_conn.connect(db) as c:
        c.execute("CREATE TABLE perf_runs (run_id TEXT PRIMARY KEY, at TEXT, shape TEXT, route TEXT, status TEXT, ok INTEGER, wall_ms REAL, "
                  "llm_ms REAL, load_ms REAL, prefill_ms REAL, decode_ms REAL, tool_ms REAL, calls INTEGER, prompt_tokens INTEGER, tools INTEGER, steps INTEGER)")
        c.execute("CREATE TABLE agent_run_state (run_id INTEGER PRIMARY KEY, payload TEXT)")
        c.execute("CREATE TABLE corrections (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT)")
        this_week, last_week = NOW - timedelta(days=1), NOW - timedelta(days=8)
        rows = [(1, this_week, 0, 1, 4, "info"), (2, this_week, 3, 1, 20, "desktop_control"), (3, this_week, 0, 0, 6, "info"),
                (4, last_week, 2, 1, 10, "info")]
        for rid, at, calls, ok, steps, cls in rows:
            c.execute("INSERT INTO perf_runs(run_id, at, route, ok, wall_ms, calls, steps) VALUES(?,?,?,?,?,?,?)",
                      (str(rid), S._iso(at), "planner", ok, 2000.0 * steps, calls, steps))
            c.execute("INSERT INTO agent_run_state(run_id, payload) VALUES(?,?)", (rid, json.dumps({"task_class": cls, "trace": []})))
        c.execute("INSERT INTO corrections(at) VALUES(?)", (S._iso(this_week),))
    reliability._conn(db).close()
    S._store_bench(db, "nightly", {"passed": 13, "total": 14, "per_class": {}, "failed": ["x"]}, S._iso(NOW - timedelta(days=1)))
    S._store_bench(db, "heldout", {"passed": 8, "total": 8, "per_class": {}, "failed": []}, S._iso(NOW - timedelta(days=1)))
    return db


def test_the_scoreboard_reads_the_records_week_by_week(tmp_path):
    db = db_with_records(tmp_path)
    this, last = S.scoreboard(db, weeks=2, now=NOW)
    assert this["requests"] == 3 and this["answered_well"] == 2 and this["no_model_share"] == pytest.approx(2 / 3, abs=0.01)
    assert this["bench"]["passed"] == 13 and this["heldout"] == {"passed": 8, "total": 8, "at": this["heldout"]["at"]}
    assert this["by_class"]["info"]["n"] == 2 and this["by_class"]["desktop_control"]["calls"] == 3
    assert this["corrections"] == 1 and last["requests"] == 1 and last["bench"] is None
    text = S.render_scoreboard([this, last])
    assert "held-out 8/8" in text and "no model call" in text and "undo the last self change" in text
    line = S.brief_line(db, now=NOW)
    assert line.startswith("Improving: 67% of this week's 3 request(s) needed no model call (last week 0%)")


def test_held_out_rows_never_become_the_nightly_trend():
    src = (REPO / "openfist-service" / "reliability.py").read_text(encoding="utf-8")
    assert "label != 'heldout'" in src.split("def history", 1)[1].split("def ", 1)[0]


# --------------------------------------------------------------------------- the service side: SI1
class Ports:
    def __init__(self, db, presence=None, log_text=""):
        self.db_path = str(db)
        self.calls = []
        # the runner's real envelope, three deep (runner -> host -> presence): a one-deep fake hid that is_away never saw
        # "away" in production (2026-12-09)
        self.presence = presence if presence is not None else {"ok": True, "tool": "owner_presence", "duration_seconds": 0.1, "result": {
            "ok": True, "tool": "owner_presence", "result": {"ok": True, "level": "away", "idle_seconds": 7200, "playing": False}}}
        self.log_text = log_text

    async def execute_tool(self, tool, args, timeout_seconds=None):
        self.calls.append((tool, args))
        if tool == "owner_presence":
            return self.presence
        if tool == "job_list":   # 11fz NG1: nothing else is running unless a test says so
            return {"ok": True, "result": {"ok": True, "jobs": list(getattr(self, "jobs", [])), "queue": []}}
        if tool == "job_start":
            return {"ok": True, "result": {"ok": True, "detached": True, "pid": 42, "log": "D:\\x\\evaluation\\detached\\si.log"}}
        if tool == "file_fetch":
            return {"ok": True, "result": {"ok": True, "content_base64": base64.b64encode(self.log_text.encode()).decode()}}
        if tool == "notification_send":
            return {"ok": True}
        if tool == "gpu_users":   # 10bd GW3: a quiet card unless a test says otherwise
            return {"ok": True, "result": {"ok": True, "quick": True, "gpu": {"util": 3.0}, "running": []}}
        raise AssertionError(tool)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _quiet_host(monkeypatch):
    # 11fz NG1: the cycle asks the host for its jobs before each restart; here nothing else is running
    monkeypatch.setattr(L, "_host_call", lambda tool, args: {"ok": True, "jobs": [], "queue": []})
    monkeypatch.setattr(L, "_beat_state", lambda: {})   # 10bd GW3: never the live beat file


@pytest.fixture()
def fresh(monkeypatch):
    monkeypatch.setitem(S._STATE, "asked", 0.0)
    monkeypatch.setitem(S._STATE, "seeded", False)
    monkeypatch.setattr(S.model_residency, "lent_to", lambda: "")


def test_the_night_waits_while_the_card_is_lent_or_he_is_at_the_pc(tmp_path, fresh, monkeypatch):
    db = tmp_path / "of.db"
    S.arm(db, now=NOW)
    monkeypatch.setattr(S.model_residency, "lent_to", lambda: "a game")
    out = run(S.tick(db, Ports(db), now=NOW))
    assert out["state"] == "waiting" and "lent" in out["why"]
    monkeypatch.setattr(S.model_residency, "lent_to", lambda: "")
    out = run(S.tick(db, Ports(db, presence={"result": {"level": "present", "idle_seconds": 3}}), now=NOW))
    assert out["state"] == "waiting" and "at the PC" in out["why"]
    late = NOW + timedelta(hours=S.ARMED_HOURS + 0.1)
    assert run(S.tick(db, Ports(db), now=late))["state"] == "skipped"


def test_the_night_starts_the_cycle_detached_when_he_is_away_and_reads_its_result_back(tmp_path, fresh):
    db = tmp_path / "of.db"
    S.arm(db, now=NOW)
    ports = Ports(db)
    assert run(S.tick(db, ports, now=NOW))["state"] == "running"
    tool, args = [c for c in ports.calls if c[0] == "job_start"][0]
    assert args["holds"] == ["name:self-improve"] and args["script"] == "python -B scripts/pyruntime.py run scripts/selfimprove/loop.py cycle"
    assert run(S.tick(db, ports, now=NOW + timedelta(minutes=5)))["state"] == "running"
    result = {"state": "kept", "summary": "OPENFIST_AGENT_VERIFIER_SAMPLES 3->5: kept", "cycle": 1,
              "outcomes": [{"run_id": "77", "task": "files.x", "passed": True}, {"run_id": "78", "task": "files.y", "passed": False}],
              "baseline": {"fixed": {"passed": 13, "total": 14, "per_class": {}, "failed": ["a"]}, "heldout": {"passed": 8, "total": 8}}}
    ports.log_text = "[t] bench\n" + S.RESULT_MARK + json.dumps(result) + "\n"
    out = run(S.tick(db, ports, now=NOW + timedelta(minutes=30)))
    assert out["state"] == "kept" and S.current(db) is None
    assert reliability.history(db)[0]["passed"] == 13, "the baseline bench feeds the brief's reliability line"
    import distill
    assert distill.verified_runs(str(db)).get("77") == "bench", "a night bench run whose checks passed feeds the distillation gate"
    assert "78" not in distill.verified_runs(str(db)) and distill.outcomes(str(db))["78"] is False, "a failure labels verdicts only"
    import ledger
    assert any("tuned myself" in t["title"] for t in ledger.tray_items(str(db)))


def test_real_runs_that_got_worse_after_a_kept_change_roll_it_back_the_next_night(tmp_path, fresh):
    db = db_with_records(tmp_path)
    kept_at = NOW - timedelta(days=3)
    with S._conn(db) as c:
        c.execute("INSERT INTO self_improve_nights(armed_at, finished_at, status, mode, kept) VALUES(?,?, 'kept', 'night', 1)",
                  (S._iso(kept_at), S._iso(kept_at)))
        c.execute("DELETE FROM perf_runs")
        for i in range(10):
            c.execute("INSERT INTO perf_runs(run_id, at, ok, calls, steps, wall_ms) VALUES(?,?,?,?,?,?)", (f"b{i}", S._iso(kept_at - timedelta(days=1)), 1, 1, 1, 1.0))
            c.execute("INSERT INTO perf_runs(run_id, at, ok, calls, steps, wall_ms) VALUES(?,?,?,?,?,?)", (f"a{i}", S._iso(kept_at + timedelta(days=1)), int(i < 4), 1, 1, 1.0))
    S.arm(db, now=NOW)
    ports = Ports(db)
    run(S.tick(db, ports, now=NOW))
    script = [a for t, a in ports.calls if t == "job_start"][0]["script"]
    assert "--rollback-reason 'real runs got worse after the change: 40% answered well of 10, was 100% of 10'" in script


def test_the_nightly_row_is_seeded_once_and_a_removed_one_stays_removed(tmp_path, fresh):
    import scheduler
    db = tmp_path / "of.db"
    assert S.ensure_schedule(db)
    rows = [r for r in scheduler.list_schedules(db) if r["action"] == S.ACTION]
    assert len(rows) == 1 and (rows[0]["at_hour"], rows[0]["at_minute"]) == S.DEFAULT_AT
    scheduler.remove_schedule(db, S.ACTION)
    S._STATE["seeded"] = False
    assert not S.ensure_schedule(db)
    assert not [r for r in scheduler.list_schedules(db) if r["action"] == S.ACTION]


@pytest.mark.parametrize("goal,action", [
    ("how are you improving?", "report"), ("show me the self-improvement scoreboard", "report"),
    ("undo the last self change", "undo"), ("roll back your last self-change", "undo"),
    ("run a self-improvement cycle now", "run"), ("turn off self-improvement", "off"),
    ("how have you improved", None), ("how fast are you", None),
])
def test_his_phrases(goal, action):
    parsed = S.parse_request(goal)
    assert (parsed or {}).get("action") == action


def test_a_dry_run_is_asked_for_in_words_and_the_command_says_so():
    assert S.parse_request("run a self-improvement cycle as a dry run")["dry"]
    assert S.loop_command("dry", dry_run=True).endswith("--dry-run")
    assert "--no-yield" in S.loop_command("asked")
    assert "--no-yield" in S.loop_command("dry", dry_run=True) and "--no-yield" not in S.loop_command("night")
    fixed = {"label": "si-base", "results": [{"task": "c", "passed": True, "run_id": 9}, {"task": "d", "passed": False, "run_id": 10}]}
    held = {"label": "si-heldout", "results": [{"task": "gen.x.001", "passed": True, "run_id": 11}]}
    assert L.bench_outcomes(rep({"a": True}), fixed, held) == [{"run_id": "9", "task": "c", "passed": True},
                                                              {"run_id": "10", "task": "d", "passed": False}]
    assert S._safe_reason("it's \"bad\"; rm -rf / & x") == "its bad rm -rf   x"


def test_the_scheduler_knows_the_night_by_his_words_without_taking_the_benchs():
    import scheduler
    assert scheduler.parse_schedule_request("improve yourself every night at 3")["target"] == S.ACTION
    assert scheduler.parse_schedule_request("run the self-improvement every night")["hour"] == 2
    assert scheduler.parse_schedule_request("run the bench every night at 2")["target"] == "bench.nightly"


# --------------------------------------------------------------------------- 10bk NT1 (4), (5)
HARD_NIGHT = {"state": "nothing_to_try", "summary": "no setting answers", "proposals": [],
              "baseline": {"fixed": {"passed": 40, "total": 44, "failed": ["desktop.word_save", "desktop.excel", "browser.tab", "desktop.paint"],
                                     "per_class": {"files": [10, 10], "office": [2, 5], "browser": [2, 3]}, "hard": [4, 8]},
                           "heldout": {"passed": 18, "total": 20, "failed": ["held.editor_type", "held.open_close"],
                                       "per_class": {"info": [16, 16], "desktop_control": [2, 4]}, "hard": [2, 4]}}}


def test_the_hard_set_is_counted_by_task_id_never_by_class_name():
    """Live 12-21: a hands-off night's classes (artifact_generation, file_crud) read as 'hard 15/15' by class name."""
    import self_improve as si
    assert si.is_hard_task("desktop.notepad_type") and si.is_hard_task("browser.tab") and si.is_hard_task("gen.editor_type.004")
    assert not any(si.is_hard_task(t) for t in ("files.x", "artifact.chart", "gen.file_create.001", "skills.open_app_steps"))
    assert S._hard_rate({"fixed": {"per_class": {"artifact_generation": [15, 15]}}}) is None


def test_a_night_is_one_line_in_updates_saying_what_failed_tried_and_kept():
    line = S.night_line(HARD_NIGHT)
    assert "6 of 64 tests failed" in line and "desktop.word_save" in line and ", ..." in line
    assert "the hard set 6/12" in line and "nothing to try, kept nothing" in line
    tried = dict(HARD_NIGHT, state="reverted", proposals=[{"knob": "OPENFIST_X", "from": 3, "to": 5}])
    assert "tried OPENFIST_X 3->5, kept nothing" in S.night_line(tried)
    assert "kept it" in S.night_line(dict(tried, state="kept"))
    assert S.night_line({"state": "yielded", "summary": "the owner is playing"}).endswith("yielded (the owner is playing)")


def test_the_week_measures_nights_failures_tries_kept_and_the_hard_set(tmp_path, fresh):
    db = tmp_path / "of.db"
    S.arm(db, now=NOW)
    S.arm(db, mode="ship", now=NOW)
    import sqlite_conn
    with sqlite_conn.connect(db) as c:
        c.execute("UPDATE self_improve_nights SET status='nothing_to_try', result_json=? WHERE mode='night'", (json.dumps(HARD_NIGHT),))
    this = S.scoreboard(db, weeks=1, now=NOW)[0]
    assert this["nights"] == {"nights": 1, "with_failures": 1, "tried": 0, "kept": 0, "hard": {"passed": 6, "total": 12}}
    text = S.render_scoreboard([this])
    assert "Nights: 1 ran, 1 had failures to work on, 0 tried a change, 0 kept (nothing improved on its own this week); the hard set 6/12." in text


def test_a_night_that_kept_nothing_still_leaves_its_line_in_updates(tmp_path, fresh):
    db = tmp_path / "of.db"
    S.arm(db, now=NOW)
    ports = Ports(db)
    run(S.tick(db, ports, now=NOW))
    ports.log_text = S.RESULT_MARK + json.dumps(HARD_NIGHT) + "\n"
    assert run(S.tick(db, ports, now=NOW + timedelta(minutes=30)))["state"] == "nothing_to_try"
    import ledger
    items = [t for t in ledger.tray_items(str(db)) if t["title"].startswith("Last night's self-improvement")]
    assert len(items) == 1 and items[0]["kind"] == "note" and "the hard set 6/12" in items[0]["detail"]
