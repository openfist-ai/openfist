"""job_tools.py -- jobs as first-class objects (wishlist W2.2: A1, F3; W2.3: A2, F4).

F3 (wishlist, 2026-11-12): "Every long job in this project was a loop: sleep <= 115 s, tail the log, decide, repeat.
A 6-minute look costs 4-6 model turns spent only on waiting." And there was no way to stop a job but a hand-written
Stop-Process. The job tools:

  job_start   run a script as a job -- with holds that queue, refuse or run (W2.3), a priority, yield_to_owner
  job_wait    long poll (<= 110 s): returns the moment the job exits or its log matches a pattern, with the new log
              text since a byte offset (head + tail when it is long) and the next offset
  job_tail    the last lines of a job's log
  job_kill    end a job's whole tree (the named Job Object; on POSIX the script's process group), or cancel it queued
  job_list    recent jobs, filtered; and the queue with positions
  job_result  everything known about one job: record, exit, accounting, start facts, log tail
  job_pin     keep a job's files through every sweep (F5)
  holds_status / owner_presence   what is held, by whom, what is waiting, and whether the owner is at the PC

`run_script {detached: true}` stays exactly what it was: job_start's on_busy defaults to "queue", run_script's stays
"run", so nothing a caller already does starts waiting on a lock by surprise.
"""
from __future__ import annotations

import gzip
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional

from pydantic import Field

try:
    import holds as H
    import host_jobs
    import proc_tree
    import tool_specs
except ImportError:  # pragma: no cover
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parent))
    import holds as H  # noqa: E402
    import host_jobs  # noqa: E402
    import proc_tree  # noqa: E402
    import tool_specs  # noqa: E402

WAIT_CAP_SECONDS = 110.0
WAIT_POLL_SECONDS = 0.25
MAX_CONCURRENT_WAITS = 16
READ_LIMIT = 1024 * 1024               # one wait returns at most 1 MB of new log; `more` says there is more
JOB_ID = r"^\d{8}-\d{6}-\d+$"
_WAITS = threading.BoundedSemaphore(MAX_CONCURRENT_WAITS)


class ToolError(Exception):
    """A refusal with an HTTP status the agent passes on (404 no such job, 409 held, 429 too many waits)."""

    def __init__(self, status: int, detail: str, **extra: Any) -> None:
        super().__init__(detail)
        self.status, self.detail, self.extra = status, detail, extra


class Context:
    """What the tools need from the agent, handed in so the module can be tested without it."""

    def __init__(self, jobs_dir: Path, boot_id: str, start_job: Callable[[Dict[str, Any], str, bool], Dict[str, Any]],
                 presence: Callable[[], Dict[str, Any]], caller: Callable[[], str] = lambda: "owner",
                 prepare: Callable[[Dict[str, Any]], Dict[str, Any]] = lambda spec: spec,
                 queue_run: Callable[[], bool] = lambda: False) -> None:
        self.jobs_dir, self.boot_id, self.start_job, self.presence, self.caller = Path(jobs_dir), boot_id, start_job, presence, caller
        # queue_run: this request comes from a queue run (QK1, 11gd.7): its job_kill ends only "OpenFist queue" jobs
        self.queue_run = queue_run
        # prepare: the agent's script guard and its standard-user decision, made NOW, in the caller's context -- a
        # queued job is started later by the pump, where nobody's words or headers are in context any more
        self.prepare = prepare


CTX: Optional[Context] = None


def ctx() -> Context:
    if CTX is None:
        raise RuntimeError("job tools are not bound to an agent")
    return CTX


# --------------------------------------------------------------------------- models
class JobStartArgs(tool_specs.ToolArgs):
    script: str = Field(..., min_length=1, description="The script to run, as you would type it")
    language: str = Field("auto", description="powershell | pwsh | cmd | python | bash | zsh | auto")
    cwd: str = Field("", description="Working directory; empty = the install root")
    label: str = Field("", max_length=200, description="What the job is, in a line (shown in every listing)")
    holds: List[str] = Field(default_factory=list, description="gpu, desktop, stack, network, disk, repo:<path>, name:<x>")
    on_busy: Literal["queue", "refuse", "run"] = Field("queue", description="when a hold is taken: wait in line, say no, or run anyway")
    priority: Literal["owner", "interactive", "background", "night"] = "interactive"
    yield_to_owner: bool = Field(False, description="wait while the owner is playing; below-normal priority while he is at the PC")


class JobIdArgs(tool_specs.ToolArgs):
    id: str = Field(..., pattern=JOB_ID, description="The job id job_start returned")


class JobWaitArgs(JobIdArgs):
    until: str = Field("exit", description='"exit", or a regular expression to wait for in the log')
    timeout: float = Field(60.0, ge=0, le=WAIT_CAP_SECONDS)
    since: int = Field(0, ge=0, description="Byte offset to read the log from (next_offset of the previous call)")
    max_chars: int = Field(10000, ge=500, le=200000, description="Head + tail bound on the text returned")


class JobTailArgs(JobIdArgs):
    lines: int = Field(40, ge=1, le=2000)


class JobListArgs(tool_specs.ToolArgs):
    running_only: bool = False
    limit: int = Field(20, ge=1, le=200)
    label: str = Field("", description="Only jobs whose label contains this text")


class JobPinArgs(JobIdArgs):
    pinned: bool = True


class NoArgs(tool_specs.ToolArgs):
    pass


# --------------------------------------------------------------------------- helpers
def _strip_spec(q: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in q.items() if k != "spec"}
    out["language"] = (q.get("spec") or {}).get("language")
    return out


def _queued_ahead(want: List[str], priority: str) -> List[str]:
    """Queued jobs at the same or higher priority that want any of the same holds: a new job does not jump them."""
    rank = H.PRIORITIES.get(priority, 1)
    want_set = set(host_jobs.holds_of(want))
    return [q["id"] for q in H.queued(ctx().jobs_dir)
            if H.PRIORITIES.get(q["priority"], 1) <= rank and want_set & set(host_jobs.holds_of(q["holds"]))]


def read_from(path: Path, offset: int, limit: int = READ_LIMIT) -> Dict[str, Any]:
    """The log's bytes from `offset` (a gzipped log of an old job is read the same way)."""
    try:
        if str(path).endswith(".gz"):
            with gzip.open(str(path), "rb") as g:
                data = g.read()
            size = len(data)
            chunk = data[offset:offset + limit]
        else:
            with open(path, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(min(offset, size))
                chunk = f.read(limit)
    except OSError:
        return {"text": "", "next_offset": offset, "size": 0, "more": False}
    nxt = offset + len(chunk)
    return {"text": chunk.decode("utf-8", "replace"), "next_offset": nxt, "size": size, "more": nxt < size}


def _bounded(text: str, max_chars: int) -> Dict[str, Any]:
    if len(text) <= max_chars:
        return {"text": text, "elided": 0}
    head = max_chars // 5
    tail = max_chars - head
    elided = len(text) - head - tail
    return {"text": f"{text[:head]}\n… {elided} characters elided …\n{text[-tail:]}", "elided": elided}


def _mine(rec: Dict[str, Any]) -> bool:
    """W2.5: the owner sees every job; a scoped key sees only the jobs it started."""
    who = ctx().caller()
    return who == "owner" or str(rec.get("key") or "") == who


START_GAP_SECONDS = 60.0


def _queue_state(q: Dict[str, Any]) -> str:
    """queued | starting | started | cancelled | failed | lost. The pump marks a row "started" and only then writes the
    job's record, so for a few hundred ms the job is in neither place (2026-11-28: a live job_wait answered 404 in that
    gap). A row marked started that still has no record after a minute was lost: the agent stopped in between."""
    status = str(q.get("status") or "")
    if status != "started":
        return status
    if host_jobs.get(ctx().jobs_dir, q["id"], boot=ctx().boot_id) is not None:
        return "started"
    return "lost" if time.time() - float(q.get("decided") or 0) > START_GAP_SECONDS else "starting"


def _job_or_404(stamp: str) -> Dict[str, Any]:
    rec = host_jobs.get(ctx().jobs_dir, stamp, boot=ctx().boot_id)
    if rec is None or not _mine(rec):
        raise ToolError(404, f"no job {stamp}")              # another key's job is not even acknowledged
    return rec


def _queue_mine(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    who = ctx().caller()
    return rows if who == "owner" else [q for q in rows if str((q.get("spec") or {}).get("key") or "") == who]


def _brief(rec: Dict[str, Any]) -> Dict[str, Any]:
    keep = ("id", "label", "running", "exit_code", "exit_source", "exit_note", "minutes", "holds", "cpu_s", "peak_mb",
            "across_restart", "killed", "pinned", "as")
    return {k: rec.get(k) for k in keep if rec.get(k) is not None}


# --------------------------------------------------------------------------- the tools
@tool_specs.register("job_start", JobStartArgs, "Run a script as a job that outlives the request: windowless, its own process tree, "
                     "its exit code kept; holds queue it behind other jobs (or refuse, or run anyway).", group="jobs")
def job_start(a: JobStartArgs) -> Dict[str, Any]:
    c = ctx()
    holds = host_jobs.holds_of(a.holds)
    spec = c.prepare({"script": a.script, "language": a.language, "cwd": a.cwd, "label": a.label, "holds": holds})
    stamp = host_jobs.new_stamp()
    if a.on_busy == "run":
        return {**c.start_job(spec, stamp, False), "queued": False}
    running = host_jobs.jobs(c.jobs_dir, limit=200, running_only=True, with_tail=False, boot=c.boot_id)
    presence = c.presence() if a.yield_to_owner else None
    verdict, why = H.decide(holds, H.in_use(running), H.capacity(), a.yield_to_owner, presence)
    ahead = _queued_ahead(holds, a.priority) if holds else []
    if verdict == "start" and not ahead:
        return {**c.start_job(spec, stamp, bool(why.get("below_normal"))), "queued": False}
    if ahead and verdict == "start":
        why = {"queued_ahead": ahead}
    if a.on_busy == "refuse":
        raise ToolError(409, "refused: " + json.dumps(why), waiting_for=why)
    q = H.enqueue(c.jobs_dir, stamp, spec=spec, holds=holds, priority=a.priority, yield_to_owner=a.yield_to_owner,
                  label=host_jobs.label_of(a.script, a.cwd, a.label), why=why)
    return {"ok": True, "queued": True, "job": stamp, "position": q.get("position"), "waiting_for": why,
            "typical_minutes": H.typical_minutes(c.jobs_dir, q.get("label", ""))}


@tool_specs.register("job_wait", JobWaitArgs, "Wait (up to 110 s) until a job exits or its log matches a pattern; returns the new "
                     "log text since a byte offset and the next offset. One call replaces a sleep-and-tail loop.",
                     group="jobs", read_only=True)
def job_wait(a: JobWaitArgs) -> Dict[str, Any]:
    if not _WAITS.acquire(blocking=False):
        raise ToolError(429, f"{MAX_CONCURRENT_WAITS} waits are already open on this agent; try again shortly")
    try:
        return _wait(a)
    finally:
        _WAITS.release()


def _wait(a: JobWaitArgs) -> Dict[str, Any]:
    c = ctx()
    deadline = time.time() + min(float(a.timeout), WAIT_CAP_SECONDS)
    pattern = None
    if a.until and a.until != "exit":
        try:
            pattern = re.compile(a.until, re.M)
        except re.error as exc:
            raise ToolError(400, f"until is not a valid regular expression: {exc}") from None
    while True:                                           # a queued job: wait for it to start first
        q = H.entry(c.jobs_dir, a.id)
        if q is None or not _queue_mine([q]):
            break
        state = _queue_state(q)
        if state == "started":
            break
        if state in {"cancelled", "failed", "lost"}:                  # it will never run: say so, do not 404
            return {"ok": True, "id": a.id, "queued": False, "reason": state, "queue": _strip_spec(q),
                    "next_offset": a.since, "agent_boot": c.boot_id}
        if time.time() >= deadline:
            return {"ok": True, "id": a.id, "queued": state == "queued", "starting": state == "starting",
                    "position": q.get("position"), "waiting_for": q.get("waiting_for"), "reason": "timeout", "next_offset": a.since}
        time.sleep(WAIT_POLL_SECONDS)
    offset, collected, matched = a.since, "", None
    while True:
        rec = _job_or_404(a.id)
        chunk = read_from(host_jobs.log_path(c.jobs_dir, a.id), offset)
        collected += chunk["text"]
        offset = chunk["next_offset"]
        if pattern is not None and matched is None:
            m = pattern.search(collected)
            if m:
                matched = m.group(0)[:500]
        done = not rec["running"]
        if done and not chunk["more"]:
            final = read_from(host_jobs.log_path(c.jobs_dir, a.id), offset)       # the last lines written as it ended
            collected += final["text"]
            offset = final["next_offset"]
        reason = "exit" if done else ("match" if matched is not None else ("timeout" if time.time() >= deadline else ""))
        if reason or chunk["more"]:
            out = {"ok": True, **_brief(rec), "reason": reason or "more", "matched": matched, "next_offset": offset,
                   "more": bool(chunk["more"]), "agent_boot": c.boot_id}
            out.update(_bounded(collected, a.max_chars))
            return out
        time.sleep(WAIT_POLL_SECONDS)


@tool_specs.register("job_tail", JobTailArgs, "The last lines of a job's log.", group="jobs", read_only=True)
def job_tail(a: JobTailArgs) -> Dict[str, Any]:
    rec = _job_or_404(a.id)
    path = host_jobs.log_path(ctx().jobs_dir, a.id)
    size_hint = read_from(path, 0, 0)["size"]
    chunk = read_from(path, max(0, size_hint - 256 * 1024), 256 * 1024)
    lines = chunk["text"].splitlines()[-a.lines:]
    return {"ok": True, **_brief(rec), "lines": lines, "size": size_hint}


QUEUE_LABEL_PREFIX = "OpenFist queue"


@tool_specs.register("job_kill", JobIdArgs, "End a job and every process it started (or take it out of the queue).", group="jobs")
def job_kill(a: JobIdArgs) -> Dict[str, Any]:
    """The tool's door. QK1 (11gd.7): a queue run may end only its own kind of job -- never another session's build.
    The agent's own callers (services, looks) use end_job and are not asked."""
    c = ctx()
    if c.queue_run():
        rec = H.entry(c.jobs_dir, a.id) or host_jobs.get(c.jobs_dir, a.id, boot=c.boot_id)
        label = str((rec or {}).get("label") or "")
        if rec is not None and not label.startswith(QUEUE_LABEL_PREFIX):
            raise ToolError(403, f"a queue run ends only jobs labelled \"{QUEUE_LABEL_PREFIX} ...\"; "
                                 f"job {a.id} is \"{label[:60]}\", another session's: left running")
    return end_job(a)


def end_job(a: JobIdArgs) -> Dict[str, Any]:
    c = ctx()
    q = H.entry(c.jobs_dir, a.id)
    if q is not None and _queue_mine([q]):
        if q["status"] == "queued" and H.mark(c.jobs_dir, a.id, "cancelled", {"by": c.caller()}):
            return {"ok": True, "id": a.id, "cancelled": True, "was_queued": True}
        deadline = time.time() + 10
        while _queue_state(q) == "starting" and time.time() < deadline:     # the pump is starting it: kill what starts
            time.sleep(0.1)
            q = H.entry(c.jobs_dir, a.id) or q
        state = _queue_state(q)
        if state in {"cancelled", "failed", "lost"}:
            return {"ok": True, "id": a.id, "already_ended": True, "state": state, "queue": _strip_spec(q)}
    rec = _job_or_404(a.id)
    if not rec["running"]:
        return {"ok": True, **_brief(rec), "already_ended": True}
    info = host_jobs.start_info(c.jobs_dir, a.id) or {}
    n = proc_tree.kill_named(str(info.get("job_name") or proc_tree.job_name(a.id)))
    how = "job object"
    if n < 0:
        n, how = 0, "process tree"
        if info.get("pgid"):
            n += proc_tree.kill_group(int(info["pgid"]))
        if info.get("child_pid"):
            n += proc_tree.kill_by_walk(int(info["child_pid"]), info.get("child_created"))
        if not rec.get("wrapped"):
            n += proc_tree.kill_by_walk(int(rec.get("pid") or 0), rec.get("created"))
    host_jobs.annotate(c.jobs_dir, a.id, killed={"at": time.time(), "by": c.caller(), "processes": n, "how": how})
    deadline = time.time() + 10
    rec = _job_or_404(a.id)
    while rec["running"] and time.time() < deadline:
        time.sleep(0.2)
        rec = _job_or_404(a.id)
    return {"ok": not rec["running"], **_brief(rec), "processes_ended": n, "how": how}


@tool_specs.register("job_list", JobListArgs, "Recent jobs (newest first) and the queue with positions.", group="jobs", read_only=True)
def job_list(a: JobListArgs) -> Dict[str, Any]:
    c = ctx()
    jobs = host_jobs.jobs(c.jobs_dir, limit=a.limit if not a.label else 200, running_only=a.running_only, with_tail=True, boot=c.boot_id)
    jobs = [j for j in jobs if _mine(j)]
    if a.label:
        jobs = [j for j in jobs if a.label.lower() in str(j.get("label", "")).lower()][: a.limit]
    return {"ok": True, "jobs": jobs, "queue": [_strip_spec(q) for q in _queue_mine(H.queued(c.jobs_dir))], "agent_boot": c.boot_id}


@tool_specs.register("job_result", JobIdArgs, "Everything known about one job: record, exit, CPU and memory, start facts, log tail.",
                     group="jobs", read_only=True)
def job_result(a: JobIdArgs) -> Dict[str, Any]:
    c = ctx()
    q = H.entry(c.jobs_dir, a.id)
    if q is not None and _queue_mine([q]):
        state = _queue_state(q)
        if state != "started":
            return {"ok": True, "id": a.id, "state": state, "queue": _strip_spec(q)}
    rec = _job_or_404(a.id)
    return {"ok": True, "job": rec, "exit": host_jobs.read_exit(c.jobs_dir, a.id), "start": host_jobs.start_info(c.jobs_dir, a.id),
            "log_tail": host_jobs._tail(c.jobs_dir / f"job-{a.id}.log", 40, width=400), "agent_boot": c.boot_id}


@tool_specs.register("job_pin", JobPinArgs, "Keep (or stop keeping) a job's files through every sweep of the jobs folder.", group="jobs")
def job_pin(a: JobPinArgs) -> Dict[str, Any]:
    _job_or_404(a.id)
    if not host_jobs.pin(ctx().jobs_dir, a.id, a.pinned):
        raise ToolError(404, f"no job {a.id}")
    return {"ok": True, "id": a.id, "pinned": a.pinned}


@tool_specs.register("holds_status", NoArgs, "What is held, by which running job, and what is waiting in the queue.",
                     group="jobs", read_only=True)
def holds_status(_a: NoArgs) -> Dict[str, Any]:
    c = ctx()
    running = host_jobs.jobs(c.jobs_dir, limit=200, running_only=True, with_tail=False, boot=c.boot_id)
    return {"ok": True, "capacity": H.capacity(), "in_use": H.in_use(running),
            "queue": [_strip_spec(q) for q in _queue_mine(H.queued(c.jobs_dir))]}


@tool_specs.register("owner_presence", NoArgs, "Is the owner at this PC: playing (fullscreen or a listed game), present (recent "
                     "input) or away -- and why.", group="jobs", read_only=True)
def owner_presence(_a: NoArgs) -> Dict[str, Any]:
    return {"ok": True, **ctx().presence()}


def bind(context: Context) -> None:
    global CTX
    CTX = context


def pump_once() -> List[str]:
    """The agent calls this about once a second: start what the queue can start now."""
    c = ctx()
    if not H.queued(c.jobs_dir):
        return []
    running = host_jobs.jobs(c.jobs_dir, limit=200, running_only=True, with_tail=False, boot=c.boot_id)
    needs_presence = any(q["yield_to_owner"] for q in H.queued(c.jobs_dir))
    return H.pump(c.jobs_dir, running=running, presence=c.presence() if needs_presence else None,
                  start=lambda q, below: c.start_job(q["spec"], q["id"], below))
