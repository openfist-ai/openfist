"""11fr SI4 (PLAN 10au) -- the ship gate and undo for a self change: SI4 part 2.

The owner, 2026-12-06 (11fr.1): "I want Code change the loop makes to be on by default versus wait for 'ship it'." So a
green self-change branch ships on a green bench, with no "ship it", and every red step puts things back. What these hold:
  * only a Claude Code lane branch is ever merged, and only a diff where a self change may write (openfist-service/
    outside the protected paths, plus a NEW test); anything else is refused before any git write;
  * a dirty tree or a branch that does not merge cleanly changes nothing;
  * green bench + green pre-push suite = merged (--no-ff), pushed, a `code` entry in the ledger;
  * red bench, red suite, or the owner coming back = the recorded HEAD is back (reset --keep) and the image rebuilt;
  * the same night's baseline is reused only when it measured this very commit;
  * the dry run touches nothing: no git write, no rebuild, no restart, no bench, no ledger;
  * "undo the last self change" (and a rollback night) on a code entry is `git revert -m 1` of its merge, pushed and
    rebuilt; a refused revert leaves the change live;
  * the service arms the gate once a night after the cycle, under the night's hold and the repo's, and its result moves
    the change request (shipped / reverted / refused / waits).
Fakes only: nothing here reaches git, Docker, a host or a bench.
"""
import asyncio
import base64
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
sys.path.insert(0, str(REPO / "scripts" / "selfimprove"))
sys.path.insert(0, str(REPO / "scripts" / "bench"))

import ledger  # noqa: E402
import loop as L  # noqa: E402
import projects  # noqa: E402
import self_change as SC  # noqa: E402
import self_improve as si  # noqa: E402
import self_loop as S  # noqa: E402

BRANCH = "openfist/claude-test-0001"
BASE = "a" * 40
MERGE = "b" * 40
REVERT = "c" * 40
GOOD = (("M", "openfist-service/agent_fix.py"), ("A", "tests/test_agent_fix.py"))
WRITES = {"merge", "reset", "push", "revert", "commit", "checkout", "branch", "rebase", "cherry-pick"}
NIGHT = datetime(2026, 12, 9, 12, 30, tzinfo=timezone.utc)   # 04:30 in Los Angeles
DAY = datetime(2026, 12, 9, 20, 0, tzinfo=timezone.utc)      # 12:00 in Los Angeles


def rep(outcomes):
    return {"results": [{"task": t, "class": "c", "passed": ok, "rep": 0, "steps": 3, "wall_s": 2.0} for t, ok in outcomes.items()]}


class R:
    def __init__(self, code=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = code, out, err


class FakeGit:
    """A repo as far as the gate can see it: HEAD, one lane branch, a diff, a working folder, a remote."""

    def __init__(self, changes=GOOD, dirty=(), merge_ok=True, push_ok=True, revert_ok=True, branch=True):
        self.head, self.changes, self.dirty = BASE, list(changes), list(dirty)
        self.merge_ok, self.push_ok, self.revert_ok, self.branch = merge_ok, push_ok, revert_ok, branch
        self.calls, self.history = [], [BASE]

    def at(self, commit):
        self.head = commit
        self.history.append(commit)

    def writes(self):
        return [c for c in self.calls if c[0] in WRITES and c[:2] != ("merge", "--abort") and c[:2] != ("revert", "--abort")]

    def __call__(self, *args, timeout=120):
        self.calls.append(tuple(args))
        cmd = args[0]
        if args[:2] == ("rev-parse", "--verify"):
            return R(0 if self.branch else 1)
        if args == ("rev-parse", "HEAD"):
            return R(0, self.head + "\n")
        if args == ("rev-parse", "--abbrev-ref", "HEAD"):
            return R(0, "master\n")
        if cmd == "diff":
            return R(0, "".join(f"{s}\t{p}\n" for s, p in self.changes))
        if cmd == "status":
            return R(0, "".join(f" M {d}\n" for d in self.dirty))
        if cmd == "merge":
            if args[1] == "--abort":
                return R(0)
            if not self.merge_ok:
                return R(1, "", "CONFLICT (content): openfist-service/agent_fix.py")
            self.head = MERGE
            self.history.append(MERGE)
            return R(0)
        if cmd == "reset":
            target = args[2]
            self.head = self.history[-2] if target == "HEAD~1" else target
            return R(0)
        if cmd == "push":
            return R(0, "pushed") if self.push_ok else R(1, "", "1 failed, 2913 passed\nerror: failed to push some refs")
        if cmd == "revert":
            if args[1] == "--abort":
                return R(0)
            if not self.revert_ok:
                return R(1, "", "CONFLICT")
            self.head = REVERT
            self.history.append(REVERT)
            return R(0)
        raise AssertionError(f"unexpected git call {args}")


@pytest.fixture()
def gate(tmp_path, monkeypatch, capsys):
    state = {"benches": {}, "rebuilds": [], "restarts": [], "quiet": []}
    fake = FakeGit()
    monkeypatch.setattr(L, "ROOT", tmp_path)
    monkeypatch.setattr(L, "DEFAULT_ENV", tmp_path / ".env.selfimprove")
    monkeypatch.setattr(L, "STATE_DIR", tmp_path / "evaluation" / "self-improve")
    monkeypatch.setattr(L, "_health", lambda timeout_s=180.0: True)
    monkeypatch.setattr(L, "undeployed", lambda: False)
    monkeypatch.setattr(L, "git", lambda *a, timeout=120: state["git"](*a, timeout=timeout))
    monkeypatch.setattr(L, "rebuild", lambda log: state["rebuilds"].append(state["git"].head))
    monkeypatch.setattr(L, "restart", lambda candidate, log: state["restarts"].append(candidate))
    monkeypatch.setattr(L, "wait_for_quiet", lambda log, give_up_s=None, **k: state["quiet"].append(give_up_s))
    monkeypatch.setattr(L, "_host_call", lambda tool, args: {"ok": True, "jobs": [], "queue": []})
    monkeypatch.setattr(L, "_beat_state", lambda: {})   # 10bd GW3: never the live beat file
    monkeypatch.setattr(L, "heldout_file", lambda now=None: tmp_path / "heldout.json")
    state["git"] = fake

    def fake_bench(label, repeats, tasks, watch, log, poll_s=60.0):
        out = state["benches"][label]
        if isinstance(out, Exception):
            raise out
        return out
    monkeypatch.setattr(L, "run_bench", fake_bench)
    ledger_path = tmp_path / "ledger.json"

    def go(*argv, command="ship-change"):
        args = [command, "--ledger", str(ledger_path), *argv]
        if command == "ship-change" and "--branch" not in argv:
            args += ["--branch", BRANCH, "--request", "3"]
        code = L.main(args)
        line = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith(L.RESULT_MARK)][-1]
        return json.loads(line[len(L.RESULT_MARK):])

    class G:
        pass
    g = G()
    g.root, g.state, g.go, g.ledger_path = tmp_path, state, go, ledger_path
    return g


def benches(g, cand=None, cand_held=None):
    g.state["benches"].update({"si-ship-base": rep({"a": False, "b": True}), "si-ship-base-heldout": rep({"h": True}),
                               "si-ship": cand if cand is not None else rep({"a": True, "b": True}),
                               "si-ship-heldout": cand_held if cand_held is not None else rep({"h": True})})


# --------------------------------------------------------------------------- the gate on the host
def test_a_green_bench_and_a_green_suite_ship_the_change(gate):
    benches(gate)
    res = gate.go()
    git = gate.state["git"]
    assert res["state"] == "kept" and res["pushed"] and res["merge"] == MERGE and res["base"] == BASE
    merges = [c for c in git.calls if c[0] == "merge"]
    assert merges == [("merge", "--no-ff", "--no-edit", "-m", f"Self change 3: merge {BRANCH} (SI4 ship gate)", BRANCH)]
    assert ("push",) in git.calls and git.head == MERGE
    assert gate.state["rebuilds"] == [MERGE], "one rebuild, from the merged code"
    entry = si.Ledger.load(gate.ledger_path).entries[-1]
    assert entry["kind"] == "code" and entry["verdict"]["keep"] and entry["code"] == {
        "request": 3, "branch": BRANCH, "base": BASE, "merge": MERGE, "pushed": True}
    assert entry["settings_after"] == {} and L.kept_changes(si.Ledger.load(gate.ledger_path)) == {}, "a code entry never moves .env"


def test_a_red_bench_puts_the_recorded_head_back_and_rebuilds(gate):
    benches(gate, cand=rep({"a": True, "b": False}))
    res = gate.go()
    git = gate.state["git"]
    assert res["state"] == "reverted" and "used to pass now fail" in res["summary"]
    assert ("reset", "--keep", BASE) in git.calls and git.head == BASE and ("push",) not in git.calls
    assert gate.state["rebuilds"] == [MERGE, BASE]
    entry = si.Ledger.load(gate.ledger_path).entries[-1]
    assert entry["kind"] == "code" and not entry["verdict"]["keep"] and not entry["code"]["pushed"]


def test_a_held_out_loss_is_red_too(gate):
    benches(gate, cand_held=rep({"h": False}))
    assert gate.go()["state"] == "reverted" and gate.state["git"].head == BASE


def test_a_red_pre_push_suite_rolls_back(gate):
    benches(gate)
    gate.state["git"].push_ok = False
    res = gate.go()
    assert res["state"] == "reverted" and "pre-push suite was red" in res["summary"] and not res["pushed"]
    assert gate.state["git"].head == BASE and gate.state["rebuilds"] == [MERGE, BASE]
    assert (gate.root / "evaluation" / "self-improve" / "ship-push.log").is_file()


@pytest.mark.parametrize("changes", [
    (("M", "openfist-service/self_change.py"), ("A", "tests/test_x.py")),        # a protected path
    (("M", "openfist-service/agent_fix.py"), ("M", "tests/test_self_change.py")), # an existing test is the judge
    (("M", "host-control-agent/host_tools.py"), ("A", "tests/test_x.py")),        # outside openfist-service/
    (("M", "openfist-service/agent_fix.py"),),                                    # no new test
    (),                                                                           # nothing at all
])
def test_a_diff_a_self_change_may_not_ship_is_refused_before_any_git_write(gate, changes):
    benches(gate)
    gate.state["git"] = FakeGit(changes=changes)
    res = gate.go()
    assert res["state"] == "refused"
    assert gate.state["git"].writes() == [] and gate.state["rebuilds"] == [] and gate.state["restarts"] == []
    assert not gate.ledger_path.exists()


def test_only_a_lane_branch_is_ever_merged(gate):
    for branch in ("master", "openfist/claude-x;rm", "feature/x", "openfist/claude-"):
        res = gate.go("--branch", branch, "--request", "3")
        assert res["state"] == "refused"
    assert gate.state["git"].calls == [], "refused before git is asked anything"


def test_a_missing_branch_or_a_dirty_tree_changes_nothing(gate):
    benches(gate)
    gate.state["git"] = FakeGit(branch=False)
    assert gate.go()["state"] == "refused" and gate.state["git"].writes() == []
    gate.state["git"] = FakeGit(dirty=["openfist-service/brief.py"])
    res = gate.go()
    assert res["state"] == "waiting" and "uncommitted" in res["summary"] and gate.state["git"].writes() == []


def test_a_branch_that_does_not_merge_cleanly_is_aborted_and_refused(gate):
    benches(gate)
    gate.state["git"] = FakeGit(merge_ok=False)
    res = gate.go()
    git = gate.state["git"]
    assert res["state"] == "refused" and "does not merge cleanly" in res["summary"]
    assert ("merge", "--abort") in git.calls and git.head == BASE and gate.state["rebuilds"] == []


def test_he_comes_back_mid_bench_and_the_recorded_head_returns(gate):
    benches(gate, cand=L.Yielded("the owner started playing"))
    res = gate.go()
    assert res["state"] == "yielded" and "playing" in res["summary"]
    assert gate.state["git"].head == BASE and gate.state["rebuilds"] == [MERGE, BASE]
    assert not gate.ledger_path.exists(), "a yield is not a verdict"


def test_the_dry_run_touches_nothing(gate):
    benches(gate)
    res = gate.go("--dry-run")
    assert res["state"] == "dry_run" and res["dry_run"] and "would merge" in res["summary"]
    assert [c["check"] for c in res["checks"]] == ["lane branch", "on a branch", "where it writes", "clean tree", "quiet host", "his games", "baseline"]
    assert gate.state["git"].writes() == [] and gate.state["rebuilds"] == [] and gate.state["restarts"] == []
    assert gate.state["quiet"] == [] and not gate.ledger_path.exists()
    assert not (gate.root / "evaluation" / "self-improve" / "cycle.lock").exists()
    assert not (gate.root / "evaluation" / "self-improve" / "night.json").exists(), "the night's state file is never overwritten"


def test_tonights_baseline_is_reused_only_at_the_same_commit(gate):
    d = gate.root / "evaluation" / "self-improve"
    d.mkdir(parents=True)
    (gate.root / "base.json").write_text(json.dumps(rep({"a": False, "b": True})), encoding="utf-8")
    (gate.root / "held.json").write_text(json.dumps(rep({"h": True})), encoding="utf-8")
    night = {"state": "nothing_to_try", "head": BASE, "finished": L._now(),
             "baseline_files": {"fixed": str(gate.root / "base.json"), "heldout": str(gate.root / "held.json")}}
    (d / "night.json").write_text(json.dumps(night), encoding="utf-8")
    gate.state["benches"].update({"si-ship": rep({"a": True, "b": True}), "si-ship-heldout": rep({"h": True})})
    assert L.night_baseline(BASE) is not None
    assert gate.go()["state"] == "kept", "no si-ship-base bench was needed (none is faked)"
    assert L.night_baseline("d" * 40) is None, "another commit's baseline is not this change's"
    night["finished"] = (datetime.now(timezone.utc) - timedelta(hours=13)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (d / "night.json").write_text(json.dumps(night), encoding="utf-8")
    assert L.night_baseline(BASE) is None, "an old night is not tonight's"
    night.update(finished=L._now(), state="kept")
    (d / "night.json").write_text(json.dumps(night), encoding="utf-8")
    assert L.night_baseline(BASE) is None, "a night that kept a setting measured its baseline before what runs now"


def test_the_cycle_records_the_commit_and_the_files_its_baseline_came_from():
    src = (REPO / "scripts" / "selfimprove" / "loop.py").read_text(encoding="utf-8")
    body = src.split("def cmd_cycle", 1)[1].split("\ndef ", 1)[0]
    assert 'state["head"] = head()' in body and 'state["baseline_files"]' in body


# --------------------------------------------------------------------------- undo on a code entry
def kept_code(path):
    led = si.Ledger(path=path)
    entry = led.record([], {"keep": True, "reason": "kept: 1 task(s) newly passing"}, {}, {}, [], label="code 2026-12-09 request 3")
    entry["kind"] = "code"
    entry["code"] = {"request": 3, "branch": BRANCH, "base": BASE, "merge": MERGE, "pushed": True}
    led.save()


def test_undo_on_a_code_entry_reverts_its_merge_pushes_and_rebuilds(gate):
    kept_code(gate.ledger_path)
    gate.state["git"].at(MERGE)
    res = gate.go("--reason", "x", command="undo")
    git = gate.state["git"]
    assert res["state"] == "undone" and res["kind"] == "code" and res["request"] == 3 and res["revert"] == REVERT
    assert ("revert", "--no-edit", "-m", "1", MERGE) in git.calls and ("push",) in git.calls
    assert gate.state["rebuilds"] == [REVERT] and gate.state["restarts"] == []
    led = si.Ledger.load(gate.ledger_path)
    assert led.entries[0]["undone"] and led.last_kept() is None


def test_a_refused_revert_leaves_the_change_live(gate):
    kept_code(gate.ledger_path)
    gate.state["git"].at(MERGE)
    gate.state["git"].push_ok = False
    res = gate.go("--reason", "x", command="undo")
    assert res["state"] == "failed" and "nothing was undone" in res["summary"]
    assert ("reset", "--keep", "HEAD~1") in gate.state["git"].calls and gate.state["git"].head == MERGE
    assert si.Ledger.load(gate.ledger_path).last_kept() is not None and gate.state["rebuilds"] == []
    gate.state["git"] = FakeGit(revert_ok=False)
    res = gate.go("--reason", "x", command="undo")
    assert res["state"] == "failed" and ("revert", "--abort") in gate.state["git"].calls


def test_a_rollback_night_on_a_code_entry_reverts_the_code_not_the_env(gate):
    kept_code(gate.ledger_path)
    res = gate.go("--rollback-reason", "real runs got worse", command="cycle")
    assert res["state"] == "rolled_back" and res["kind"] == "code"
    assert ("revert", "--no-edit", "-m", "1", MERGE) in gate.state["git"].calls and gate.state["rebuilds"] == [REVERT]
    assert not (gate.root / ".env").exists(), "a code rollback never writes .env"


# --------------------------------------------------------------------------- the service side
class Ports:
    def __init__(self, db, presence="away"):
        self.db_path = str(db)
        self.calls = []
        self.presence = presence
        self.log_text = ""

    async def execute_tool(self, tool, args, timeout_seconds=None):
        self.calls.append((tool, dict(args)))
        if tool == "job_list":
            return {"ok": True, "result": {"ok": True, "jobs": [], "queue": []}}
        if tool == "job_start":
            return {"ok": True, "result": {"ok": True, "detached": True, "pid": 7, "log": "L"}}
        if tool == "file_fetch":
            return {"ok": True, "result": {"ok": True, "content_base64": base64.b64encode(self.log_text.encode()).decode()}}
        if tool == "owner_presence":
            return {"ok": True, "result": {"ok": True, "level": self.presence}}
        if tool == "gpu_users":   # 10bd GW3: a quiet card unless a test says otherwise
            return {"ok": True, "result": {"ok": True, "quick": True, "gpu": {"util": 3.0}, "running": []}}
        raise AssertionError(f"unexpected host tool {tool}")


def run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def db(tmp_path, monkeypatch):
    path = tmp_path / "of.db"
    monkeypatch.setenv("OPENFIST_TIMEZONE", "America/Los_Angeles")
    monkeypatch.delenv("OPENFIST_SELF_CHANGE", raising=False)
    monkeypatch.delenv("OPENFIST_SELF_IMPROVE", raising=False)
    p = projects.register(path, "openfist", "R:\\repo")
    projects.set_command(path, p["id"], "test", "python -m pytest tests/ -q")
    finding = {"task": "files.append_line", "class": "files", "category": "wrong_content", "determinism": "always",
               "evidence": ["expected 'x'"], "run_ids": ["1", "2"]}
    SC.record_night(path, si.unanswered([finding], []), NIGHT - timedelta(days=2))
    SC.record_night(path, si.unanswered([finding], []), NIGHT - timedelta(days=1))
    rid = SC._rows(path)[0]["id"]
    SC._update(path, rid, status="built", branch=BRANCH, cc_id="cc-test-0001")
    return path


def night_done(db, at):
    row = S.arm(db, mode="night", now=at - timedelta(hours=1))
    S._set(db, row["id"], status="nothing_to_try", started_at=S._iso(at - timedelta(hours=1)), finished_at=S._iso(at))


def test_the_gate_arms_once_a_night_after_the_cycle_and_never_in_the_day(db):
    assert not S.ship_due(db, NIGHT), "tonight's cycle has not finished"
    night_done(db, NIGHT - timedelta(minutes=30))
    assert S.ship_due(db, NIGHT) and not S.ship_due(db, DAY)
    row = S.arm(db, mode="ship", now=NIGHT)
    assert not S.ship_due(db, NIGHT), "one is armed"
    S._set(db, row["id"], status="waiting", finished_at=S._iso(NIGHT))
    assert not S.ship_due(db, NIGHT + timedelta(minutes=5)), "one attempt a night: a refusal can never loop"


def test_off_means_no_ship(db, monkeypatch):
    night_done(db, NIGHT - timedelta(minutes=30))
    monkeypatch.setenv("OPENFIST_SELF_CHANGE", "false")
    assert not S.ship_due(db, NIGHT)


def test_the_gate_starts_detached_under_the_nights_hold_and_the_repos(db):
    row = S.arm(db, mode="ship", now=NIGHT)
    ports = Ports(db)
    out = run(S.launch(db, ports, row, now=NIGHT))
    assert out["state"] == "running"
    (tool, args), = [c for c in ports.calls if c[0] == "job_start"]
    rid = SC._rows(db)[0]["id"]
    assert args["script"] == f"python -B scripts/pyruntime.py run scripts/selfimprove/loop.py ship-change --branch {BRANCH} --request {rid}"
    assert args["label"] == SC.SHIP_LABEL and args["holds"] == ["name:self-improve", "repo:R:\\repo"] and args["on_busy"] == "refuse"
    assert S.busy_guard.is_own({"label": SC.SHIP_LABEL, "holds": args["holds"]}), "its own restarts never wait on itself"


def test_the_gate_waits_while_he_is_at_the_pc(db, monkeypatch):
    monkeypatch.setattr(S.model_residency, "lent_to", lambda: "")
    monkeypatch.setattr(S.reliability, "running_run", lambda db: None)
    S._STATE["asked"] = 0.0
    why = run(S._not_ready(db, Ports(db, presence="present"), "ship", NIGHT))
    assert "at the PC" in why


def test_the_ship_command_takes_only_a_lane_branch():
    for bad in ("master", "openfist/claude-x'; rm -rf", "openfist/claude-x y", ""):
        with pytest.raises(ValueError):
            SC.ship_command({"id": 1, "branch": bad})


def _collect(db, mode, result, at=NIGHT):
    row = S.arm(db, mode=mode, now=at)
    S._set(db, row["id"], status="running", started_at=S._iso(at), log="L")
    ports = Ports(db)
    ports.log_text = S.RESULT_MARK + json.dumps(result) + "\n"
    return run(S.collect(db, ports, S.current(db), now=at + timedelta(minutes=40)))


@pytest.mark.parametrize("state,status", [("kept", "shipped"), ("reverted", "reverted"), ("refused", "refused"),
                                          ("failed", "failed"), ("yielded", "built"), ("waiting", "built")])
def test_the_gates_result_moves_the_request(db, state, status):
    rid = SC._rows(db)[0]["id"]
    out = _collect(db, "ship", {"state": state, "kind": "code", "request": rid, "summary": f"request {rid}: {state}"})
    assert out["state"] == state and SC._rows(db)[0]["status"] == status
    titles = [str(t.get("title") or "") for t in ledger.tray_items(db)]
    if state == "kept":
        assert any("shipped it" in t for t in titles)
    elif status != "built":
        assert any("did not ship" in t for t in titles)
    else:
        assert titles == [], "a yield or a busy repo waits quietly for the next night"


def test_a_dry_run_result_moves_nothing(db):
    rid = SC._rows(db)[0]["id"]
    _collect(db, "ship", {"state": "refused", "kind": "code", "request": rid, "dry_run": True, "summary": "dry run"})
    assert SC._rows(db)[0]["status"] == "built"


def test_undoing_a_shipped_change_marks_its_request_reverted(db):
    rid = SC._rows(db)[0]["id"]
    SC._update(db, rid, status="shipped")
    _collect(db, "undo", {"state": "undone", "kind": "code", "request": rid, "summary": "undid cycle 4"})
    assert SC._rows(db)[0]["status"] == "reverted"


def test_the_scheduler_ticks_when_a_ship_is_due():
    src = (REPO / "openfist-service" / "scheduler.py").read_text(encoding="utf-8")
    assert "self_loop.active(db_path) or self_loop.ship_due(db_path)" in src


def test_a_recheck_that_cannot_start_leaves_the_refusal_standing(monkeypatch):
    """10bg (found 2026-12-15): run alone, the red-push tests ended 'failed', not 'reverted': `_pyruntime()` imported
    from ROOT/scripts, a test's tmp folder, and the ModuleNotFoundError escaped the re-check (the full suite hid it: an
    earlier test had imported pyruntime). A re-check that cannot run blames nothing new."""
    def boom():
        raise ModuleNotFoundError("No module named 'pyruntime'")
    monkeypatch.setattr(L, "_pyruntime", boom)
    assert L.recheck_red_push("FAILED tests/test_x.py::test_y - AssertionError", lambda m: None) == []
    src = Path(L.__file__).read_text(encoding="utf-8")
    body = src[src.index("def _pyruntime("):src.index("def cmd_python(")]
    assert "ROOT" not in body.split('"""')[-1]                          # pyruntime comes from this checkout, never ROOT
