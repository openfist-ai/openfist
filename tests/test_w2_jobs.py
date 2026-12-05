"""Wishlist W2.1-W2.3 (REQUIREMENTS 11ee): typed tools, jobs as objects, holds that mean something, the owner's presence.

Unit level: the registry, the pure decisions and the job tools against a fake agent context and real files. The same
behaviour end to end, through a live agent process, is in tests/integration/test_host_agent_live.py.
"""
from __future__ import annotations

import io
import json
import sys
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("pydantic")
REPO = Path(__file__).resolve().parent.parent
AGENT_DIR = REPO / "host-control-agent"
sys.path.insert(0, str(AGENT_DIR))
import holds as H  # noqa: E402
import host_jobs as J  # noqa: E402
import job_tools as JT  # noqa: E402
import owner_presence as OP  # noqa: E402
import tool_specs as TS  # noqa: E402

HOST = io.open(AGENT_DIR / "host_control_main.py", encoding="utf-8").read()


class _Proc:
    def __init__(self, code=None):
        self.code = code

    def poll(self):
        return self.code


class Fake:
    """An agent context whose job starter writes a record and a log, and lets the test end the job."""

    def __init__(self, base: Path, presence=None):
        self.base, self.started, self.procs = base, [], {}
        self.presence_value = presence or {"level": "away", "reasons": []}

    def start(self, spec, stamp, below_normal):
        p = _Proc()
        self.procs[stamp] = p
        J.record_start(self.base, stamp, pid=0, label=spec.get("label") or "job", holds=spec.get("holds") or [], cwd="",
                       language="python", proc=p, boot="boot1", wrapped=True)
        (self.base / f"job-{stamp}.log").write_bytes(b"")
        self.started.append((stamp, below_normal, spec))
        return {"ok": True, "job": stamp, "pid": 0}

    def end(self, stamp, code=0, text=""):
        with open(self.base / f"job-{stamp}.log", "ab") as f:
            f.write(text.encode())
        (self.base / f"job-{stamp}.exit").write_text(json.dumps({"exit_code": code, "ended": time.time()}))
        self.procs[stamp].code = code


@pytest.fixture()
def fake(tmp_path):
    f = Fake(tmp_path)
    JT.bind(JT.Context(tmp_path, "boot1", start_job=f.start, presence=lambda: f.presence_value))
    yield f
    JT.CTX = None


# --------------------------------------------------------------------------- W2.1: the registry
def test_every_job_tool_is_registered_with_a_schema_and_bad_arguments_name_the_field():
    names = TS.names()
    for n in ("job_start", "job_wait", "job_tail", "job_kill", "job_list", "job_result", "job_pin", "holds_status", "owner_presence"):
        assert n in names and TS.schema(n)["type"] == "object"
    assert "until" in TS.schema("job_wait")["properties"] and TS.schema("job_wait")["properties"]["timeout"]["maximum"] == 110
    with pytest.raises(TS.ToolArgsError) as e:
        TS.validate("job_wait", {"id": "20261128-010101-001", "timeout": 500})
    assert e.value.errors[0]["field"] == "timeout"
    with pytest.raises(TS.ToolArgsError) as e:
        TS.validate("job_wait", {"id": "20261128-010101-001", "timout": 5})                   # a typo is refused, not ignored
    assert e.value.errors[0] == {"field": "timout", "problem": "not an argument of this tool"}
    with pytest.raises(TS.ToolArgsError):
        TS.validate("job_kill", {"id": "../../etc"})                                           # ids are shaped
    assert TS.validate("job_list", {"_owner_request": "show my jobs"}).limit == 20             # the agent's own args pass


def test_every_typed_tool_is_in_a_trust_profile_and_the_acting_ones_need_a_key():
    assert "W2_READ_TOOLS" in HOST and "W2_ACT_TOOLS" in HOST
    owner_only = {n for n, spec in TS.REGISTRY.items() if spec.owner_only}          # key tools: the master key's, a class apart
    read = set(TS.names(read_only=True)) - owner_only
    act = set(TS.names(read_only=False)) | owner_only
    def literal(name):
        return HOST.split(f"{name} = ", 1)[1].split("}", 1)[0]
    for t in read:                                    # 11fc: H1-H6 keep their own pair of sets, added to the same profiles
        assert f'"{t}"' in literal("W2_READ_TOOLS") + literal("EVERYDAY_READ_TOOLS") + literal("W6_READ_TOOLS"), t
    for t in act:
        assert f'"{t}"' in literal("W2_ACT_TOOLS") + literal("EVERYDAY_ACT_TOOLS") + literal("W6_ACT_TOOLS"), t
    blocked = HOST.split("UNAUTHENTICATED_BLOCKED_TOOLS = ", 1)[1].split("}", 1)[0]
    assert '"job_start"' in blocked and '"job_kill"' in blocked


def test_the_agent_routes_typed_tools_through_validation_first():
    d = HOST[HOST.index("def dispatch_tool("):]
    assert d.index("tool_specs.has(tool)") < d.index('if tool == "jobs_list"')
    c = HOST[HOST.index("def call_typed_tool("):HOST.index("def call_typed_tool(") + 900]
    assert "status_code=422" in c and "exc.errors" in c


# --------------------------------------------------------------------------- W2.2: jobs as objects
def test_job_wait_returns_within_a_second_of_the_exit(fake):
    r = JT.job_start(TS.validate("job_start", {"script": "x", "label": "build", "on_busy": "run"}))
    stamp = r["job"]
    threading.Timer(1.5, fake.end, args=(stamp, 0, "BUILD OK\n")).start()
    t0 = time.time()
    out = JT.job_wait(TS.validate("job_wait", {"id": stamp, "timeout": 30}))
    took = time.time() - t0
    assert out["reason"] == "exit" and out["exit_code"] == 0 and "BUILD OK" in out["text"]
    assert 1.4 <= took < 2.6, took


def test_job_wait_returns_on_a_pattern_and_the_next_call_reads_on_from_its_offset(fake):
    stamp = JT.job_start(TS.validate("job_start", {"script": "x", "on_busy": "run"}))["job"]
    log = fake.base / f"job-{stamp}.log"

    def write():
        time.sleep(0.5)
        with open(log, "ab") as f:
            f.write(b"starting\nserver READY on 8080\n")
    threading.Thread(target=write).start()
    first = JT.job_wait(TS.validate("job_wait", {"id": stamp, "until": r"READY on \d+", "timeout": 20}))
    assert first["reason"] == "match" and first["matched"] == "READY on 8080" and first["running"] is True
    fake.end(stamp, 3, "tests failed\n")
    second = JT.job_wait(TS.validate("job_wait", {"id": stamp, "since": first["next_offset"], "timeout": 20}))
    assert second["reason"] == "exit" and second["exit_code"] == 3 and second["text"] == "tests failed\n"


def test_job_wait_times_out_with_what_it_has_and_long_text_is_head_and_tail(fake):
    stamp = JT.job_start(TS.validate("job_start", {"script": "x", "on_busy": "run"}))["job"]
    (fake.base / f"job-{stamp}.log").write_bytes(("row\n" * 20000 + "LAST LINE\n").encode())
    out = JT.job_wait(TS.validate("job_wait", {"id": stamp, "timeout": 0.5, "max_chars": 1000}))
    assert out["reason"] == "timeout" and out["running"] and out["elided"] > 0 and out["text"].endswith("LAST LINE\n")
    assert out["next_offset"] == len("row\n" * 20000 + "LAST LINE\n")


def test_too_many_waits_at_once_is_a_429_not_a_starved_agent(fake, monkeypatch):
    monkeypatch.setattr(JT, "_WAITS", threading.BoundedSemaphore(1))
    JT._WAITS.acquire()
    stamp = JT.job_start(TS.validate("job_start", {"script": "x", "on_busy": "run"}))["job"]
    with pytest.raises(JT.ToolError) as e:
        JT.job_wait(TS.validate("job_wait", {"id": stamp, "timeout": 1}))
    assert e.value.status == 429


def test_an_unknown_job_is_a_404(fake):
    with pytest.raises(JT.ToolError) as e:
        JT.job_result(TS.validate("job_result", {"id": "20200101-000000-000"}))
    assert e.value.status == 404


def test_pin_tail_and_result(fake):
    stamp = JT.job_start(TS.validate("job_start", {"script": "x", "on_busy": "run", "label": "look"}))["job"]
    fake.end(stamp, 0, "".join(f"line {i}\n" for i in range(100)))
    assert JT.job_tail(TS.validate("job_tail", {"id": stamp, "lines": 3}))["lines"] == ["line 97", "line 98", "line 99"]
    assert JT.job_pin(TS.validate("job_pin", {"id": stamp}))["pinned"] is True
    res = JT.job_result(TS.validate("job_result", {"id": stamp}))
    assert res["job"]["pinned"] is True and res["exit"]["exit_code"] == 0 and res["log_tail"][-1] == "line 99"


# --------------------------------------------------------------------------- W2.3: holds, the queue, the owner
def test_counted_and_named_holds():
    used = {"gpu": ["a"], "repo:e:/source/x": ["b"], "network": ["c"]}
    cap = H.capacity("network=2")
    assert H.blockers(["gpu"], used, cap) == {"gpu": ["a"]}
    assert H.blockers(["network"], used, cap) == {}                                      # 1 of 2
    assert H.blockers(["repo:E:\\source\\X\\"], used, cap) == {"repo:e:/source/x": ["b"]}   # same repo, however it is spelled
    assert H.blockers(["repo:E:\\source\\Y"], used, cap) == {}
    assert J.holds_of(["GPU", "repo:E:\\a\\b", "name:trailer", "nonsense"]) == ["gpu", "repo:e:/a/b", "name:trailer"]


def test_two_gpu_jobs_never_overlap_the_second_waits_in_line(fake):
    first = JT.job_start(TS.validate("job_start", {"script": "a", "holds": ["gpu"], "label": "capture A"}))
    second = JT.job_start(TS.validate("job_start", {"script": "b", "holds": ["gpu"], "label": "capture B"}))
    assert first["queued"] is False and second["queued"] is True and second["position"] == 1
    assert second["waiting_for"] == {"holds": {"gpu": [first["job"]]}}
    assert JT.pump_once() == []                                                           # still held
    assert [q["id"] for q in JT.job_list(TS.validate("job_list", {}))["queue"]] == [second["job"]]
    fake.end(first["job"])
    assert JT.pump_once() == [second["job"]] and JT.job_list(TS.validate("job_list", {}))["queue"] == []
    with pytest.raises(JT.ToolError) as e:                                              # on_busy refuse: say no
        JT.job_start(TS.validate("job_start", {"script": "c", "holds": ["gpu"], "on_busy": "refuse"}))
    assert e.value.status == 409 and e.value.extra["waiting_for"]["holds"]["gpu"] == [second["job"]]


def test_a_new_job_does_not_jump_the_queue_and_priority_orders_it(fake):
    a = JT.job_start(TS.validate("job_start", {"script": "a", "holds": ["disk"], "label": "A"}))
    JT.job_start(TS.validate("job_start", {"script": "a2", "holds": ["disk"], "label": "A2"}))      # disk capacity 2: runs
    b = JT.job_start(TS.validate("job_start", {"script": "b", "holds": ["disk"], "priority": "night"}))
    c = JT.job_start(TS.validate("job_start", {"script": "c", "holds": ["disk"], "priority": "owner"}))
    assert b["queued"] and c["queued"]
    assert [q["id"] for q in H.queued(fake.base)] == [c["job"], b["job"]]                 # owner before night
    fake.end(a["job"])
    assert JT.pump_once() == [c["job"]]


def test_a_queued_job_can_be_cancelled_and_survives_a_restart_in_the_table(fake):
    JT.job_start(TS.validate("job_start", {"script": "a", "holds": ["stack"]}))
    q = JT.job_start(TS.validate("job_start", {"script": "b", "holds": ["stack"]}))
    assert H.entry(fake.base, q["job"])["status"] == "queued"                              # in jobs.sqlite, not in memory
    out = JT.job_kill(TS.validate("job_kill", {"id": q["job"]}))
    assert out["cancelled"] and H.entry(fake.base, q["job"])["status"] == "cancelled"


def test_the_gap_between_the_pump_marking_a_job_started_and_its_record_is_waited_out_not_a_404(fake):
    """2026-11-28, the live harness: job_wait on a queued job answered 404 in the few hundred ms between the pump's
    mark(started) and the job's record. Every job tool now treats that gap as "starting"."""
    JT.job_start(TS.validate("job_start", {"script": "a", "holds": ["name:gap"]}))
    q = JT.job_start(TS.validate("job_start", {"script": "b", "holds": ["name:gap"]}))
    assert H.mark(fake.base, q["job"], "started")                                         # the pump's first half only
    w = JT.job_wait(TS.validate("job_wait", {"id": q["job"], "timeout": 0.5}))
    assert w["reason"] == "timeout" and w["starting"] is True and w["queued"] is False
    assert JT.job_result(TS.validate("job_result", {"id": q["job"]}))["state"] == "starting"
    fake.start({"label": "b"}, q["job"], False)                                         # ...and its second half
    fake.end(q["job"], 0, "done\n")
    w = JT.job_wait(TS.validate("job_wait", {"id": q["job"], "timeout": 5}))
    assert w["reason"] == "exit" and w["exit_code"] == 0 and "done" in w["text"]
    assert JT.job_result(TS.validate("job_result", {"id": q["job"]}))["job"]["exit_code"] == 0


def test_a_job_that_will_never_run_is_said_so_by_wait_result_and_kill(fake, monkeypatch):
    JT.job_start(TS.validate("job_start", {"script": "a", "holds": ["name:never"]}))
    failed = JT.job_start(TS.validate("job_start", {"script": "b", "holds": ["name:never"]}))["job"]
    lost = JT.job_start(TS.validate("job_start", {"script": "c", "holds": ["name:never"]}))["job"]
    cancelled = JT.job_start(TS.validate("job_start", {"script": "d", "holds": ["name:never"]}))["job"]
    H.mark_failed(fake.base, failed, "OSError: no such interpreter")
    assert H.mark(fake.base, lost, "started")
    monkeypatch.setattr(JT, "START_GAP_SECONDS", -1.0)                                  # its minute is up
    JT.job_kill(TS.validate("job_kill", {"id": cancelled}))
    for stamp, state in ((failed, "failed"), (lost, "lost"), (cancelled, "cancelled")):
        w = JT.job_wait(TS.validate("job_wait", {"id": stamp, "timeout": 5}))
        assert w["reason"] == state and w["queued"] is False, w
        assert JT.job_result(TS.validate("job_result", {"id": stamp}))["state"] == state
        k = JT.job_kill(TS.validate("job_kill", {"id": stamp}))
        assert k["already_ended"] and k["state"] == state


def test_yield_to_owner_waits_while_he_plays_and_runs_below_normal_while_he_is_at_the_pc(fake):
    fake.presence_value = {"level": "playing", "reasons": ["running: Game.exe"]}
    q = JT.job_start(TS.validate("job_start", {"script": "build", "yield_to_owner": True, "label": "build"}))
    assert q["queued"] and "playing" in q["waiting_for"]["owner"]
    assert JT.pump_once() == []
    fake.presence_value = {"level": "present", "reasons": ["input 3 s ago"]}
    assert JT.pump_once() == [q["job"]] and fake.started[-1][1] is True                   # below normal
    fake.presence_value = {"level": "away", "reasons": []}
    r = JT.job_start(TS.validate("job_start", {"script": "x", "yield_to_owner": True}))
    assert r["queued"] is False and fake.started[-1][1] is False


def test_the_spec_is_prepared_in_the_callers_context_before_it_is_queued(tmp_path):
    seen = []
    f = Fake(tmp_path)

    def prepare(spec):
        seen.append(spec["script"])
        if "forbidden" in spec["script"]:
            raise JT.ToolError(403, "refused by the guard")
        return {**spec, "standard_user": True}
    JT.bind(JT.Context(tmp_path, "boot1", start_job=f.start, presence=lambda: {"level": "away"}, prepare=prepare))
    try:
        with pytest.raises(JT.ToolError) as e:
            JT.job_start(TS.validate("job_start", {"script": "forbidden thing"}))
        assert e.value.status == 403
        JT.job_start(TS.validate("job_start", {"script": "ok", "holds": ["gpu"]}))
        q = JT.job_start(TS.validate("job_start", {"script": "later", "holds": ["gpu"]}))
        assert H.entry(tmp_path, q["job"])["spec"]["standard_user"] is True                # the decision travels with it
    finally:
        JT.CTX = None
    assert "standard=spec.get(\"standard_user\")" in HOST


def test_owner_presence_levels_and_his_own_games_inside_jobs_do_not_count():
    procs = [{"pid": 10, "name": "LanternQuest.exe"}, {"pid": 11, "name": "explorer.exe"}]
    playing = OP.judge(idle_seconds=500, fullscreen=None, processes=procs, job_pids=set(), playing=["lanternquest*"])
    assert playing["level"] == "playing" and "LanternQuest.exe" in playing["reasons"][0]
    work = OP.judge(idle_seconds=500, fullscreen=None, processes=procs, job_pids={10}, playing=["lanternquest*"])
    assert work["level"] == "away" and work["ignored_job_processes"] == ["LanternQuest.exe"]
    assert OP.judge(idle_seconds=5, fullscreen=None, processes=procs, job_pids=set(), playing=[])["level"] == "present"
    assert OP.judge(idle_seconds=5, fullscreen="Some Game", processes=[], job_pids=set(), playing=[])["level"] == "playing"
    assert OP.judge(idle_seconds=None, fullscreen=None, processes=[], job_pids=set(), playing=[])["level"] == "away"


def test_the_playing_list_is_the_owners_never_built_in(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENFIST_OWNER_PLAYING_PROCESSES", raising=False)
    assert OP.playing_list(config_path=tmp_path / "missing.json") == []
    cfg = tmp_path / "owner-presence.json"
    cfg.write_text(json.dumps({"playing": ["Godot*.exe", "ArmaReforger*"]}))
    assert OP.playing_list(env_value="LanternQuest.exe; godot*.exe", config_path=cfg) == ["lanternquest.exe", "godot*.exe", "armareforger*"]
    import ast
    tree = ast.parse((AGENT_DIR / "owner_presence.py").read_text(encoding="utf-8"))
    docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef))
            and n.body and isinstance(n.body[0], ast.Expr) and isinstance(getattr(n.body[0], "value", None), ast.Constant)}
    literals = [n.value.lower() for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]
    for name in ("lanternquest", "godot", "arma"):
        assert not any(name in lit for lit in literals), name                              # no game of his is built in
