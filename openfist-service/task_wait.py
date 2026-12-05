"""task_wait.py -- W3.8 (wishlist E2, E3; REQUIREMENTS 11ew, PLAN 10am.7): sleeping until something happens, and defaults.

  * `wait_until {job | file | service | minutes | until}` puts a task to sleep: it uses no steps and no model calls,
    and the worker runs other tasks meanwhile. The tick loop's waker (every WAKE_CHECK_SECONDS) queues it again when
    the job ends, the file appears, the service is ready or the time comes -- with what happened as its next result.
    A code_build/code_test that outlasts one wait sleeps on its job the same way (code_worker.py), and the parsed
    result arrives as if it had waited.
  * A question can carry a default. Each project has a budget of questions a day; within it the question is asked
    with its default and the time the default will be taken; unanswered by then, or over the budget, the default is
    taken and written in the notes, the feed and the project's STATUS.md for the owner to overrule. This is the rule
    that kept long outside-agent projects moving: stay unblocked, take the stated default, record it.
"""
from __future__ import annotations

import calendar
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import code_worker
import projects
import task_engine
from task_engine import LOGGER, _STATE, _clip, owner_request_of

QUESTIONS_PER_DAY = int(os.getenv("OPENFIST_TASK_QUESTIONS_PER_DAY", "3") or 3)


def questions_left(db_path: Any, t: Dict[str, Any]) -> Optional[int]:
    """W3.8 (E2): how many questions this task's project may still ask today; None for a task that is not a project's."""
    try:
        p = projects.task_project(db_path, int(t["id"]))
    except Exception:  # pylint: disable=broad-except
        p = None
    if not p:
        return None
    day = time.strftime("%Y-%m-%d", time.localtime())
    with task_engine._conn(db_path) as conn:
        ids = [int(r[0]) for r in conn.execute("SELECT id FROM tasks WHERE project_id=?", (int(p["id"]),)).fetchall()]
        if not ids:
            return QUESTIONS_PER_DAY
        rows = conn.execute(f"SELECT at FROM task_events WHERE kind='ask' AND task_id IN ({','.join('?' * len(ids))})", ids).fetchall()
    asked = 0
    for (at,) in rows:
        try:
            local = time.localtime(calendar.timegm(time.strptime(str(at), "%Y-%m-%dT%H:%M:%SZ")))   # stored in UTC
        except ValueError:
            continue
        asked += time.strftime("%Y-%m-%d", local) == day
    return QUESTIONS_PER_DAY - asked


WAKE_CHECK_SECONDS = 15.0
MAX_SLEEP_HOURS = 24.0
_JOB_ID = re.compile(r"^\d{8}-\d{6}-\d+$")


def parse_until(text: str, now: float = 0.0) -> float:
    """"14:00" (today, or tomorrow once it has passed) or "2026-11-29T14:00" (local) -> epoch seconds; 0 if unreadable."""
    raw = str(text or "").strip()
    now = now or time.time()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", raw)
    if m and int(m[1]) < 24 and int(m[2]) < 60:
        lt = time.localtime(now)
        at = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, int(m[1]), int(m[2]), 0, 0, 0, -1))
        return at if at > now else at + 86400
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return time.mktime(time.strptime(raw, fmt))
        except ValueError:
            continue
    return 0.0


async def _wait_until(ports: Any, t: Dict[str, Any], args: Dict[str, Any], n: int) -> Tuple[bool, str]:
    cond: Dict[str, Any] = {}
    parts: List[str] = []
    job = str(args.get("job") or "").strip()
    if job:
        if not _JOB_ID.match(job):
            return False, f"wait_until: {job!r} is not a job id (they look like 20261129-014416-250)."
        cond["job"] = job
        parts.append(f"job {job} ends")
    for key, say in (("file", "{} appears"), ("service", "the service {} is ready")):
        v = str(args.get(key) or "").strip()[:400]
        if v:
            cond[key] = v
            parts.append(say.format(v))
    until = 0.0
    try:
        minutes = float(args.get("minutes") or 0)
    except (TypeError, ValueError):
        minutes = 0.0
    if minutes > 0:
        until = time.time() + min(minutes, MAX_SLEEP_HOURS * 60) * 60
    if args.get("until"):
        until = parse_until(str(args["until"]))
        if not until:
            return False, f"wait_until: could not read the time {args['until']!r} (use 14:00 or 2026-11-29T14:00)."
    if until:
        cond["until"] = until
        parts.append(time.strftime("%H:%M", time.localtime(until)) + " comes")
    if not cond:
        return False, "wait_until needs one of: job, file, service, minutes, until."
    cond["why"] = "Sleeping until " + " or ".join(parts)
    t["state"]["sleep_request"] = cond
    return True, cond["why"] + ". It uses no steps meanwhile; what happened will be my next result."


async def sleep_done(ports: Any, t: Dict[str, Any]) -> str:
    """'' while the thing a sleeping task waits for has not happened; else what happened."""
    s = t["state"].get("sleep") or {}
    now = time.time()
    if s.get("job"):
        r = await task_engine.host_call(ports, "job_result", {"id": s["job"]}, 30)
        job = r.get("job") if isinstance(r.get("job"), dict) else {}
        if r.get("ok") and job and not job.get("running"):
            return f"job {s['job']} ended (exit code {job.get('exit_code')})"
        if not r.get("ok") and "404" in str(r.get("error")):
            return f"job {s['job']} is not known to the PC any more"
    if s.get("file"):
        r = await task_engine.host_call(ports, "file_get", {"path": s["file"], "length": 1}, 30)
        if r.get("ok"):
            return f"{s['file']} exists"
    if s.get("service"):
        r = await task_engine.host_call(ports, "service_status", {"name": s["service"]}, 30)
        if r.get("ok") and r.get("ready"):
            return f"the service {s['service']} is ready"
        if r.get("ok") and r.get("running") is False:
            return f"the service {s['service']} ended"
    if s.get("until") and now >= float(s["until"]):
        return "the time came"
    if now - float(s.get("since") or now) > MAX_SLEEP_HOURS * 3600:
        return f"nothing happened in {MAX_SLEEP_HOURS:.0f} hours, so I stopped waiting"
    return ""


async def _decide(ports: Any, t: Dict[str, Any], question: str, default: str, why: str) -> str:
    """W3.8 (E2): the default is taken and written down -- the notes, the feed, and the project's STATUS.md -- for him to
    overrule. Returns the line the next step reads."""
    st, db = t["state"], ports.db_path
    line = f"Decided without you ({why}): {question} -> {default}. Say otherwise any time and I'll change it."
    st["notes"] = (str(st.get("notes") or "") + f"\n[{int(t.get('steps') or 0)}] " + line).strip()
    task_engine.event(db, t["id"], "decided", line)
    try:
        p = projects.task_project(db, int(t["id"]))
        if p:
            await projects.Files(projects.host_call(ports)).update(
                p["folder"], projects.STATUS,
                lambda old: projects.add_status(old or projects.new_status(p["name"]), "decided",
                                                f"{question}\n-> {default} ({why}); overrule any time", task_id=int(t["id"])))
    except Exception as exc:  # pylint: disable=broad-except -- the notes and the feed have it either way
        LOGGER.warning("task %s: the decided default was not written to STATUS.md: %s", t["id"], exc)
    try:
        await ports.notify(f"Task {t['id']} decided", f"{question} -> {default}"[:400])
    except Exception:  # pylint: disable=broad-except
        pass
    return line


def _note_result(t: Dict[str, Any], action: str, ok: bool, text: str) -> None:
    st = t["state"]
    n = int((st.get("sleep") or {}).get("step") or t.get("steps") or 0)
    st.setdefault("history", []).append({"step": n, "line": f"{action} -> {'ok' if ok else 'FAILED'}: {_clip(re.sub(chr(10), ' ', text), 110)}"})
    st.setdefault("recent", []).append({"step": n, "action": action, "args": {}, "ok": ok, "result": _clip(text, 9000)})
    st["recent"] = st["recent"][-task_engine.RECENT_RESULTS:]


async def _wake(ports: Any) -> int:
    """The tick loop's check, at most every WAKE_CHECK_SECONDS and without a model call: a sleeper whose thing happened,
    and a question whose answer time ran out with a default, go back in line."""
    now = time.time()
    if now - float(_STATE.get("last_wake_check") or 0) < WAKE_CHECK_SECONDS:
        return 0
    _STATE["last_wake_check"] = now
    db, woke = ports.db_path, 0
    for t in task_engine.parked(db):
        st = t["state"]
        if t["status"] == "sleeping":
            with ports.scope(run_id=f"task-{t['id']}", phase="task", owner_request=owner_request_of(t), untrusted=list(st.get("untrusted") or []),
                             owner_scope=projects.scope_text(projects.task_project(db, int(t["id"]))) or None):
                what = await sleep_done(ports, t)
                if not what:
                    continue
                pending = (st.get("code") or {}).get("pending")
                if pending:
                    p = projects.task_project(db, int(t["id"]))

                    async def call(tool: str, a: Dict[str, Any], timeout: int = 60) -> Dict[str, Any]:
                        return await task_engine.host_call(ports, tool, a, timeout)
                    ok, text = await code_worker.resume(call, t, dict(p, _db=db)) if p else (False, "The project is gone.")
                    action = "code_" + str(pending.get("kind") or "test")
                else:
                    ok, text, action = True, f"Woke up: {what}.", "wait_until"
                corpus = ports.context().get("untrusted")
            if isinstance(corpus, list):
                st["untrusted"] = corpus
            _note_result(t, action, ok, text)
            st.pop("sleep", None)
            task_engine.save(db, t, status="queued")
            task_engine.event(db, t["id"], "woke", f"Woke up: {what}.")
            woke += 1
        elif t["status"] == "waiting":
            ask = st.get("ask") or {}
            if ask.get("default") and float(ask.get("deadline") or 0) and now >= float(ask["deadline"]):
                line = await _decide(ports, t, str(ask.get("question") or ""), str(ask["default"]), "you had not answered by then")
                st.pop("ask", None)
                _note_result(t, "ask_owner", True, line)
                task_engine.save(db, t, status="queued", question="")
                try:
                    task_engine.ledger.tray_resolve(str(db), run_id=f"task-{t['id']}", answer="default taken")
                except Exception:  # pylint: disable=broad-except
                    pass
                woke += 1
    if woke:
        task_engine.wake()
    return woke
