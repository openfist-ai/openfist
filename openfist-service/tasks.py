"""tasks.py -- 11dh: long work, out of the chat's way (PLAN 10ai; 37th seam).

The owner, 2026-10-21: "I want this system to feel like a mini-Claude, where it has extreme ability and less like it's
a limited system ... It needs to be able to continuously work on stuff uninterrupted for long periods of time,
while showing little bits of the thinking process to show the user it's making progress."

What a chat run could not do, and why: a chat run is capped at 12 steps (20 at most), is cancelled by the next chat
message, keeps no notes, and shows its progress only while the page that asked is open. A real piece of work -- "find
good engineering manager jobs for me", "work out why the Arma server crashes after mod updates", "compare these three
laptops" -- is fifty steps of search, read, note, check, and then a report.

A TASK is that piece of work, owned by the stack instead of a page:

  * it lives in the memory db (tasks, task_events), so it survives a restart, a closed tab and a dropped phone;
  * one worker runs one task at a time, step by step, and YIELDS to the owner: while a chat run is active it waits,
    and a model call in flight when the owner starts typing is cancelled and retried afterwards -- the owner never
    waits for a background task;
  * every step is one structured model call (a JSON schema, so a small local model cannot wander off the format):
    a short THOUGHT the owner sees as progress, the TODO checklist, a NOTE worth keeping, and one ACTION;
  * notes are the memory: old tool results drop out of the prompt after a few steps, notes stay (and are condensed
    when they grow), so a 200-step task fits an 8k context;
  * the actions are the stack's own capabilities through the one chokepoint (ledger, confirm door, injection
    boundary): web search and reading pages through the host's logged fetch session, the owner's documents, files
    on his PC, a sandboxed Python, a PowerShell script on his PC, and run_openfist -- one concrete request handed to
    the everyday agent, so everything the chat can do a task can do;
  * the owner's words are the access level, as everywhere (11cg): every call in a task carries the TASK's words
    (and anything the owner told it since) as owner_request, never a goal the model wrote; what the task read is its
    untrusted corpus and travels into its sub-runs, so a page cannot name a target and have a sub-run hit it;
  * it ends with a REPORT (Markdown, sources kept), on the Tasks panel, in the task folder, as a notification on the
    PC and the phone, and as an item in Needs you;
  * budgets (200 steps / 240 working minutes by default, or "spend 2 hours on ...") and a stuck check (the same
    action again and again, or six failures in a row, asks the owner instead of burning the budget).

Phrases: "work on X", "keep working on X", "in the background, X", "start a task: X", "deep dive into X",
"research X in depth", "spend 2 hours on X", "work on it" (the last chat request), "what are you working on",
"show task 3", "pause/resume/stop task 3", "tell task 3: ...", "continue task 3" (a finished task gets more budget).
"""
import asyncio
import os
import re
import sqlite3
import sqlite_conn
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import Request
from fastapi.responses import JSONResponse

import channel
import claude_offer  # 11fs: a task made with his Claude words carries that yes
import ledger
import model_residency
import night_presence
import projects
import scheduler
import task_engine  # noqa: F401
import task_tools  # noqa: F401 -- importing it registers what a task can do into the engine (W3.8's task_wait too)
from task_engine import (  # noqa: F401 -- the engine's names, reachable as tasks.<name> (tests, the service)
    ACTIONS, LIVE, LOGGER, OPEN, STEP_SCHEMA, TASK_FOLDER, WORKFLOW, Yielded, _IN_TASK, _STATE, _conn, _now, _set, add_message,
    all_tasks, create, default_max_minutes, default_max_steps, ensure_tables, event, events, get, mark_seen, messages, next_task,
    parse_decision, recover, run_forever, save, step, tick, wake,
)


def public(t: Dict[str, Any], full: bool = False) -> Dict[str, Any]:
    st = t.get("state") or {}
    out = {k: t.get(k) for k in ("id", "created_at", "updated_at", "started_at", "finished_at", "goal", "title", "source", "status",
                                  "steps", "max_steps", "max_minutes", "last_thought", "question", "error")}
    out["minutes"] = round(float(t.get("active_seconds") or 0) / 60.0, 1)
    out["todo"] = list(st.get("todo") or [])
    out["has_report"] = bool(t.get("report"))
    if full:
        out["report"] = t.get("report") or ""
        out["notes"] = st.get("notes") or ""
        out["told"] = [m["text"] for m in t.get("_messages") or []]
        out["folder"] = f"{TASK_FOLDER}/task-{t.get('id')}"
    return out


async def start_scheduled(ports: Any, event: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """11dm: the scheduler's `task.start` -- start a task with the owner's words stored on the schedule row. One at a time per
    schedule: if last time's task is still open, this slot does not start a second one."""
    db = getattr(ports, "db_path", "") or ""
    goal = str((event or {}).get("goal") or "").strip()
    if not db or not goal:
        return {"ok": False, "summary": "the schedule carried no words to work on"}
    ensure_tables(db)
    for t in all_tasks(db, 50):
        if t["status"] in OPEN and t["goal"] == goal:
            return {"ok": True, "summary": f"task {t['id']} from the last time is still {t['status']}; not starting a second one"}
    parsed = parse_request(goal) or {}
    t = create(db, goal, title=str(parsed.get("title") or goal), source="schedule", max_minutes=float(parsed.get("minutes") or 0))
    return {"ok": True, "summary": f"started task {t['id']}: {t['title']}"}


# ============================================================================================ owner controls
def tell(db_path: Any, task_id: int, text: str) -> Tuple[bool, str]:
    """The owner's words into a task: steering while it runs, the answer when it asked. Owner words widen what the
    task may do (they join owner_request), exactly as if they had been in the first request."""
    t = get(db_path, task_id)
    text = re.sub(r"\s+", " ", str(text or "")).strip()[:1500]
    if not t:
        return False, f"There is no task {task_id}."
    if not text:
        return False, "Tell it what?"
    s = t["status"]
    add_message(db_path, task_id, text, answers=(t.get("question") or "") if s == "waiting" else "")
    event(db_path, task_id, "told", f"You said: {text}")
    if s == "waiting":
        _set(db_path, task_id, status="queued", question="")
        ledger.tray_resolve(str(db_path), run_id=f"task-{task_id}", answer="answered")
        msg = f"Task {task_id} has your answer and carries on."
    elif s in ("done", "stopped", "failed"):
        _reopen(db_path, t)
        msg = f"Task {task_id} picks up again with that."
    elif s == "paused":
        msg = f"Task {task_id} has it; it is paused -- say \"resume task {task_id}\" to carry on."
    elif s == "sleeping":                 # W3.8: his word beats whatever it was waiting for
        _set(db_path, task_id, status="queued")
        msg = f"Task {task_id} was waiting for something; it wakes up with that now."
    else:
        msg = f"Task {task_id} has it and will take it into account at its next step."
    wake()
    return True, msg


def _reopen(db_path: Any, t: Dict[str, Any]) -> None:
    """A finished task asked to keep going gets half its budget again on top of what it used."""
    steps = int(t.get("steps") or 0) + max(20, int(t.get("max_steps") or default_max_steps()) // 2)
    minutes = float(t.get("active_seconds") or 0) / 60.0 + max(15.0, float(t.get("max_minutes") or default_max_minutes()) / 2.0)
    _set(db_path, t["id"], status="queued", max_steps=steps, max_minutes=minutes, finished_at="", error="", question="")
    t.update(status="queued", max_steps=steps, max_minutes=minutes)


def control(db_path: Any, task_id: int, verb: str) -> Tuple[bool, str]:
    t = get(db_path, task_id)
    if not t:
        return False, f"There is no task {task_id}."
    s, verb = t["status"], str(verb or "").lower()
    if verb == "pause":
        if s not in ("queued", "running", "waiting", "sleeping"):
            return False, f"Task {task_id} is {s}; there is nothing to pause."
        _set(db_path, task_id, status="paused")
        _cancel_subrun(task_id)
        event(db_path, task_id, "paused", "Paused by you.")
        return True, f"Task {task_id} is paused. Say \"resume task {task_id}\" to carry on."
    if verb in ("resume", "continue", "unpause"):
        if s == "paused":
            _set(db_path, task_id, status="waiting" if t.get("question") else "queued")
            event(db_path, task_id, "resumed", "Resumed by you.")
            wake()
            return True, f"Task {task_id} carries on." + (" It is still waiting for your answer: " + t["question"] if t.get("question") else "")
        if s in ("done", "stopped", "failed"):
            add_message(db_path, task_id, "Keep going: improve and extend the result you reported.")
            _reopen(db_path, t)
            event(db_path, task_id, "resumed", "Asked to keep going.")
            wake()
            return True, f"Task {task_id} picks up where it left off, with up to {t['max_steps'] - int(t.get('steps') or 0)} more steps."
        return False, f"Task {task_id} is already {s}."
    if verb in ("stop", "cancel", "kill", "end"):
        if s not in OPEN:
            return False, f"Task {task_id} has already {('finished' if s == 'done' else s)}."
        if int(t.get("steps") or 0) == 0:
            _set(db_path, task_id, status="stopped", finished_at=_now(), report="Stopped by you before it began.", question="")
        else:
            _set(db_path, task_id, status="stopping", question="")
        ledger.tray_resolve(str(db_path), run_id=f"task-{task_id}", answer="stopped")
        _cancel_subrun(task_id)
        event(db_path, task_id, "stopping", "Stopped by you" + ("; writing up what it found so far." if int(t.get("steps") or 0) else "."))
        wake()
        return True, f"Stopping task {task_id}" + (". I'll write up what it found so far." if int(t.get("steps") or 0) else ".")
    return False, f"I can pause, resume or stop a task, not {verb!r} it."


def _cancel_subrun(task_id: int) -> None:
    """A pause or stop reaches into the everyday-agent run the task has in flight (11dk: a stop waited six minutes on it)."""
    hook = _STATE.get("cancel_subrun")
    if int(_STATE.get("subrun") or 0) == int(task_id) and callable(hook):
        try:
            hook()
        except Exception as exc:  # pylint: disable=broad-except
            LOGGER.warning("task %s: could not cancel its sub-run: %s", task_id, exc)


def status_text(db_path: Any) -> str:
    rows = all_tasks(db_path, 12)
    if not rows:
        return "No tasks yet. Say \"work on ...\" and I'll keep at it in the background, with my progress in Tasks."
    lines = []
    for t in rows:
        if t["status"] in OPEN or len(lines) < 6:
            lines.append(_line(t))
    return "\n".join(lines)


def _line(t: Dict[str, Any]) -> str:
    st = t.get("state") or {}
    todo = st.get("todo") or []
    done = sum(1 for i in todo if i.get("done"))
    bits = [f"**Task {t['id']}** ({t['status']}): {t['title']}", f"step {t['steps']}/{t['max_steps']}, {float(t.get('active_seconds') or 0) / 60.0:.0f} min"]
    if todo:
        bits.append(f"{done}/{len(todo)} done")
    tail = ""
    if t["status"] == "waiting" and t.get("question"):
        tail = f" -- waiting for you: {t['question']}"
    elif t["status"] in ("running", "queued") and t.get("last_thought"):
        tail = f" -- {t['last_thought']}"
    return "- " + ", ".join(bits) + tail


# ============================================================================================ phrases
_N = r"(?P<id>\d{1,6})"
_START_RE = re.compile(
    r"^(?:(?:please|ok|okay|hey)[, ]+)?(?:(?:can|could|would) you\s+)?(?:go ahead and\s+)?"
    r"(?P<verb>keep working on|work on|start (?:a |an )?(?:background |long )?task(?: to)?:?|in the background[,:]?|as a background task[,:]?|"
    r"background task:?|(?:do |run )?(?:a )?deep[- ]?dive (?:on|into)|take your time (?:and|to))\s+(?P<goal>.+?)[.!?]*$", re.I)
_DEEP_RE = re.compile(r"^(?:please\s+)?(?:research|investigate|look into|dig into|study)\s+(?P<goal>.{8,}?)\s+(?:in depth|in detail|thoroughly|deeply|exhaustively)[.!?]*$", re.I)
_SPEND_RE = re.compile(r"^(?:please\s+)?spend\s+(?P<n>\d+(?:\.\d+)?|an?|one|two|three|four|five|six|half an?)\s*(?P<unit>hours?|hrs?|h|minutes?|mins?)\s+"
                       r"(?:(?:on|working on|researching|doing|to)\s+)?(?P<goal>.+?)[.!?]*$", re.I)
_FOR_RE = re.compile(r"[,;]?\s+(?:for|over)\s+(?:up to\s+|about\s+|the next\s+)?(?P<n>\d+(?:\.\d+)?|an?|one|two|three|four|five|six|half an?)\s*"
                     r"(?P<unit>hours?|hrs?|h|minutes?|mins?)[.!?]*$", re.I)
_IT_RE = re.compile(r"^(?:(?:ok|okay|yes|please)[, ]+)?(?:keep (?:working on|going on|at) (?:it|that|this)|work on (?:it|that|this)(?: in the background)?|"
                    r"keep going on (?:it|that|this)|do (?:it|that) in the background|make (?:it|that) a (?:background )?task)(?: please)?[.!]*$", re.I)
_LIST_RE = re.compile(r"^(?:what(?:'s| is| are) (?:you|openfist) (?:working on|doing in the background)|what(?:'s| is) running(?: in the background)?|"
                      r"(?:list|show)(?: me)?(?: my| the| all)? (?:background )?tasks|(?:my )?tasks|task status|how are (?:my|the) tasks(?: going)?)\??$", re.I)
_SHOW_RE = re.compile(r"^(?:show(?: me)?|open|status of|how(?:'s| is)) task #?" + _N + r"(?: going| doing)?\??$", re.I)
_CTRL_RE = re.compile(r"^(?P<verb>pause|resume|unpause|continue|stop|cancel|kill|end) (?:the |my )?(?:background |current )?task(?: #?" + _N + r")?[.!]*$", re.I)
_TELL_RE = re.compile(r"^(?:(?:tell|ask|answer) task #?" + _N + r"|task #?(?P<id2>\d{1,6})\s*:)[:,]?\s+(?P<msg>.+)$", re.I)
_UNSCHED_RE = re.compile(r"^(?:unschedule|remove (?:the )?schedule|cancel (?:the )?schedule|stop (?:the )?scheduled task)\s*#?" + _N + r"[.!]*$", re.I)
_PART_OF_DAY_RE = re.compile(r"^\s*(?:morning|evening|night|afternoon)s?\b", re.I)
_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "half a": 0.5, "half an": 0.5}


def _minutes(n: str, unit: str) -> float:
    n = n.lower().strip()
    value = _WORDS.get(n)
    if value is None:
        try:
            value = float(n)
        except ValueError:
            return 0.0
    return float(value) * (60.0 if unit.lower().startswith("h") else 1.0)


def parse_request(goal: str) -> Optional[Dict[str, Any]]:
    """The owner's task words -- and, W3.6, his project words where no task words match ("continue Rider", "what's
    the state of Rider"). A task start whose words name an EXISTING project ("keep working on Rider") becomes that
    project's continuation at run time (run_step), so every phrase keeps the meaning it had."""
    return _parse_plain(goal) or projects.parse(goal)


def _parse_plain(goal: str) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 2000:
        return None
    if _LIST_RE.match(text):
        return {"action": "list"}
    m = _SHOW_RE.match(text)
    if m:
        return {"action": "show", "id": int(m.group("id"))}
    m = _CTRL_RE.match(text)
    if m:
        return {"action": "control", "verb": m.group("verb").lower(), "id": int(m.group("id")) if m.group("id") else 0}
    m = _TELL_RE.match(text)
    if m:
        return {"action": "tell", "id": int(m.group("id") or m.group("id2")), "text": m.group("msg").strip()}
    m = _UNSCHED_RE.match(text)
    if m:
        return {"action": "unschedule", "id": int(m.group("id"))}
    sched = _schedule_of(text) or _night_of(text)
    if sched:
        return sched
    if _IT_RE.match(text):
        return {"action": "start_last"}
    minutes = 0.0
    m = _SPEND_RE.match(text)
    if m:
        minutes = _minutes(m.group("n"), m.group("unit"))
        return _start(text, m.group("goal"), minutes)
    core = text
    fm = _FOR_RE.search(core)
    m = _START_RE.match(core)
    if m:
        body = m.group("goal")
        if fm:
            fm2 = _FOR_RE.search(body)
            if fm2:
                minutes = _minutes(fm2.group("n"), fm2.group("unit"))
                body = body[:fm2.start()]
        if body.strip().lower() in ("it", "that", "this"):
            return {"action": "start_last", "minutes": minutes}
        return _start(text, body, minutes)
    m = _DEEP_RE.match(core)
    if m:
        return _start(text, text, 0.0)
    return None


def _schedule_of(text: str) -> Optional[Dict[str, Any]]:
    """11dm: "every Monday at 8, work on new EM job matches" / "work on X every morning" -- a task phrase plus a cadence is
    a schedule that starts that task each time. The words kept are his, without the when."""
    cad = scheduler._CADENCE_RE.search(text)   # pylint: disable=protected-access
    if not cad:
        return _once_of(text)
    after = text[cad.end():]
    after = after[_PART_OF_DAY_RE.match(after).end():] if _PART_OF_DAY_RE.match(after) else after   # "every Monday morning"
    rest = scheduler._TIME_RE.sub(" ", text[:cad.start()] + " " + after)   # pylint: disable=protected-access
    rest = re.sub(r"^[\s,;:.\-]+|[\s,;:.\-]+$", "", re.sub(r"\s+", " ", rest))
    rest = re.sub(r"^(?:on|every|each)\b[\s,;:]*|[\s,;:]+(?:on|every|each)$", "", rest, flags=re.I).strip(" ,;:.-")   # "on fridays, ..."
    inner = parse_request(rest) if rest else None
    if not inner or inner.get("action") != "start":
        return None
    cadence, weekday, default_hour = scheduler.cadence_of(cad.group(0) + " " + text[cad.end():cad.end() + 12])
    hour, minute = scheduler.parse_time(text, default_hour)
    return {"action": "schedule", "goal": inner["goal"], "title": inner["title"], "minutes": inner["minutes"],
            "cadence": cadence, "weekday": weekday, "hour": hour, "minute": minute}


# E1 (11ff): a night shift -- "work on X overnight", "while I sleep", "while I'm away tonight", "as a night shift". The work
# waits for the owner's night (OPENFIST_NIGHT_START, his clock, default 23:00), runs as one task, and the morning brief
# says what it did. "tonight" alone keeps its evening meaning (11dw: 19:00).
_NIGHT_RE = re.compile(r"[\s,;:-]*\b(?:overnight|over\s+night|while\s+I(?:'m|\s+am)?\s+(?:sleep(?:ing)?|asleep|away|out|gone)(?:\s+tonight)?|"
                       r"(?:as\s+)?(?:a\s+)?night\s+shift|during\s+the\s+night|tonight\s+while\s+I\s+sleep)\b[\s,.;:!-]*", re.I)


NIGHT_HOURS = 8


def night_start(now: Any = None) -> Tuple[str, int, int]:
    """(on_date, hour, minute) of the next night start in the owner's clock."""
    raw = os.getenv("OPENFIST_NIGHT_START", "23:00").strip()
    m = re.match(r"^(\d{1,2}):(\d{2})$", raw)
    hour, minute = (int(m.group(1)) % 24, int(m.group(2)) % 60) if m else (23, 0)
    tz = scheduler.configured_timezone()[0]
    local = (now or scheduler._now_utc()).astimezone(tz)
    start = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if start - timedelta(days=1) + timedelta(hours=NIGHT_HOURS) > local:   # inside last night's shift (02:00): it starts now
        start -= timedelta(days=1)
    return start.strftime("%Y-%m-%d"), hour, minute


def _night_of(text: str) -> Optional[Dict[str, Any]]:
    m = _NIGHT_RE.search(text)
    if not m:
        return None
    rest = (text[:m.start()] + " " + text[m.end():]).strip(" ,;:.!-")
    inner = parse_request(rest) if rest else None
    if not inner or inner.get("action") != "start":
        return None
    on_date, hour, minute = night_start()
    begun = datetime.strptime(on_date, "%Y-%m-%d").replace(hour=hour, minute=minute, tzinfo=scheduler.configured_timezone()[0])
    if begun <= scheduler._now_utc():         # 11fj.15: asked at 01:00, inside his night -- it starts now, not "already passed"
        return {"action": "start", "goal": inner["goal"], "title": inner["title"], "minutes": inner["minutes"], "night_now": True}
    return {"action": "schedule", "goal": inner["goal"], "title": inner["title"], "minutes": inner["minutes"], "cadence": "once",
            "weekday": -1, "hour": hour, "minute": minute, "on_date": on_date, "night": True}


_TRAIL_TIME_RE = re.compile(r"^[\s,]*(?:at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?|\d{1,2}(?::\d{2})?\s*(?:am|pm))?[\s.!]*$", re.I)


def _once_of(text: str) -> Optional[Dict[str, Any]]:
    """11dw: "on Friday at 9, work on comparing the server logs" / "work on X in 3 days" -- one time, then retired. The when
    must open or close the sentence: "work on the report I wrote on Monday" is about Monday, not for it."""
    once = scheduler.once_of(text)
    if not once:
        return None
    a, b = once["span"]
    before, after = text[:a], text[b:]
    lead = not re.sub(r"^(?:please\s+)?", "", before.strip(" ,"), flags=re.I)
    if not lead and not _TRAIL_TIME_RE.match(after):
        return None
    if not lead and re.search(r"\b(?:\w+ed|wrote|did|sent|had|was|were|made|said|got|saw|ran|broke|went|came|began|left|told)\s*$", before, re.I):
        return None                              # "the report I wrote on Monday": a day that was
    rest = scheduler._TIME_RE.sub(" ", before + " " + after)   # pylint: disable=protected-access
    rest = re.sub(r"^[\s,;:.\-]+|[\s,;:.\-]+$", "", re.sub(r"\s+", " ", rest))
    inner = parse_request(rest) if rest else None
    if not inner or inner.get("action") != "start":
        return None
    return {"action": "schedule", "goal": inner["goal"], "title": inner["title"], "minutes": inner["minutes"],
            "cadence": "once", "weekday": -1, "hour": once["hour"], "minute": once["minute"], "on_date": once["on_date"]}


def _start(words: str, title: str, minutes: float) -> Optional[Dict[str, Any]]:
    title = re.sub(r"\s+", " ", str(title or "")).strip(" ,.:;")
    if len(title) < 3 or len(title.split()) < 2 and len(title) < 8:
        return None
    return {"action": "start", "goal": words, "title": title[:1].upper() + title[1:], "minutes": float(minutes or 0.0)}


def compile_tasks(goal: str, host_tools_set: set) -> Optional[Dict[str, Any]]:
    if _IN_TASK.get():
        return None   # a task's own sub-run never starts or steers tasks: only the owner does
    parsed = parse_request(goal)
    if not parsed:
        return None
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": parsed, "steps": [{"tool": "__tasks__", "args": parsed}]}


def last_chat_goal(db_path: Any) -> str:
    """The owner's last request that was not about tasks ("work on it" means that one)."""
    try:
        with sqlite_conn.connect(str(db_path)) as conn:
            rows = conn.execute("SELECT goal FROM agent_run_history ORDER BY run_id DESC LIMIT 12").fetchall()
    except sqlite3.Error:
        return ""
    for (g,) in rows:
        g = str(g or "").strip()
        if g and not parse_request(g):
            return g
    return ""


def _out(ok: bool, pub: Dict[str, Any], summary: str) -> Dict[str, Any]:
    return {"key": "tasks", "ok": ok, "result": pub, "public": pub, "summary": summary}


def _latest_open(db_path: Any) -> int:
    for t in all_tasks(db_path, 20):
        if t["status"] in OPEN:
            return int(t["id"])
    return 0


def started_reply(t: Dict[str, Any]) -> str:
    hours = float(t["max_minutes"]) / 60.0
    span = f"{hours:g} hour{'s' if hours != 1 else ''}" if hours >= 1 else f"{float(t['max_minutes']):g} minutes"
    return (f"On it. **Task {t['id']}** is working in the background: {t['title']}\n\n"
            f"I'll keep at it for up to {span} of work and show my thinking as I go under **Tasks** at the top of the page. "
            f"When it's done you'll get the report there and a notification. Say \"tell task {t['id']}: ...\" to steer it, "
            f"or \"pause task {t['id']}\" / \"stop task {t['id']}\" any time.")


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    args = dict(raw_step.get("args") or (workflow.get("inputs") or {}))
    db = getattr(ports, "db_path", "") or ""
    if not db:
        return _out(False, {}, "No memory database is configured.")
    ensure_tables(db)
    what = args.get("action")
    if what == "start":
        pj = projects.parse(str(args.get("goal") or ""))           # "keep working on Rider" when there IS a project Rider
        if pj and pj.get("action") == "project_continue" and projects.find(db, pj["name"]):
            args = pj
            what = "project_continue"
    if str(what or "").startswith("project_"):
        return await _project_step(args, run_id=run_id, ports=ports, db=db, raw_step=raw_step, workflow=workflow)
    if what in ("start", "start_last"):
        goal, title = str(args.get("goal") or ""), str(args.get("title") or "")
        if what == "start_last":
            goal = last_chat_goal(db)
            if not goal:
                return _out(False, {}, "Work on what? I don't have an earlier request to pick up -- say \"work on <what you want>\".")
            title = goal
        elif re.match(r"^(?:that|this|it|the same|those|these)\b", title, re.I):
            prior = last_chat_goal(db)   # "work on that bug": the bug is the one in his last request
            if prior:
                goal = f"{goal}\n(What \"{title.split()[0].lower()}\" refers to -- the owner's previous request: {prior})"
        minutes = float(args.get("minutes") or 0.0)
        try:
            t = create(db, goal, title=title, source="phone" if str(run_id or "").startswith("channel") else "chat", max_minutes=minutes, cloud=claude_offer.words_for(run_id))
        except ValueError as exc:
            return _out(False, {}, str(exc))
        queued = [x for x in all_tasks(db, 20) if x["status"] in LIVE and x["id"] != t["id"]]
        reply = ("It's already your night, so it starts now. " if args.get("night_now") else "") + started_reply(t) + (
            f"\n\nIt starts when task {queued[-1]['id']} is done (one at a time)." if queued else "")
        return _out(True, {"task": public(t)}, reply)
    if what == "schedule":
        _tz, tz_name = scheduler.configured_timezone()
        goal = str(args.get("goal") or "")
        try:
            added = scheduler.add_schedule(db, scheduler.goal_action(goal), str(args.get("cadence") or "daily"), int(args.get("hour") or 0),
                                           int(args.get("minute") or 0), tz_name,
                                           label=(f"{night_presence.LABEL}{args.get('title') or goal}" if args.get("night") else f"work on: {args.get('title') or goal}")[:160],
                                           goal=goal, weekday=int(args.get("weekday", -1)), on_date=str(args.get("on_date") or ""))
        except ValueError as exc:
            return _out(False, {}, f"I couldn't schedule that: {exc}.")
        row = next(r for r in scheduler.list_schedules(db) if int(r["id"]) == int(added["id"]))
        each = "Then" if row["cadence"] == "once" else "Each time,"
        msg = (f"Scheduled (schedule {added['id']}): {scheduler.describe(row)}. {each} I start a background task with your words "
               f"and tell you when it's done. Say \"unschedule {added['id']}\" to stop it, or \"what's scheduled\" to see them all.")
        if not scheduler.ticker_alive(db):
            msg += " Note: the scheduler is not running right now, so this will not fire until the service restarts."
        return _out(True, {"schedule": added}, msg)
    if what == "unschedule":
        row = scheduler.remove_schedule_id(db, int(args.get("id") or 0))
        if not row:
            return _out(False, {}, f"There is no schedule {args.get('id')}. Say \"what's scheduled\" to see them.")
        return _out(True, {"removed": int(row["id"])}, f"Done -- schedule {row['id']} ({row['label']}) will not run again.")
    if what == "list":
        import queue_notes   # noqa: PLC0415 -- 10bf QR2: what the queue built is part of "what are you working on"
        built = queue_notes.answer(db)
        return _out(True, {"tasks": [public(t) for t in all_tasks(db, 12)]}, status_text(db) + ("\n\n" + built if built else ""))
    if what == "show":
        t = get(db, int(args.get("id") or 0))
        if not t:
            return _out(False, {}, f"There is no task {args.get('id')}.")
        t["_messages"] = messages(db, t["id"])
        text = _line(t)
        if t.get("report"):
            text += "\n\n" + t["report"]
        elif (t.get("state") or {}).get("notes"):
            text += "\n\nWhat it has so far:\n" + t["state"]["notes"][-1500:]
        return _out(True, {"task": public(t, full=True)}, text)
    if what == "control":
        tid = int(args.get("id") or 0) or _latest_open(db) or (all_tasks(db, 1)[0]["id"] if all_tasks(db, 1) else 0)
        ok, msg = control(db, tid, str(args.get("verb") or ""))
        return _out(ok, {"id": tid}, msg)
    if what == "tell":
        ok, msg = tell(db, int(args.get("id") or 0), str(args.get("text") or ""))
        return _out(ok, {"id": int(args.get("id") or 0)}, msg)
    return _out(False, {}, "I didn't understand that task request.")


async def _project_step(args: Dict[str, Any], *, run_id: str, ports: Any, db: str, raw_step: Dict[str, Any],
                        workflow: Dict[str, Any]) -> Dict[str, Any]:
    """W3.6: project mode -- the files in the project's folder are its memory (projects.py; PLAN 10am.5)."""
    what = str(args.get("action"))
    files = projects.Files(projects.host_call(ports))
    source = "phone" if str(run_id or "").startswith("channel") else "chat"
    if what == "project_list":
        rows = projects.all_projects(db)
        if not rows:
            return _out(True, {"projects": []}, 'No projects yet. Say "start a project in <folder>: <what it is>".')
        return _out(True, {"projects": rows}, "Your projects:\n" + "\n".join(f"- **{r['name']}** -- {r['folder']} (last {r['updated']})" for r in rows))
    if what == "project_start":
        name, folder, goal = str(args["name"]), str(args["folder"]), str(args["goal"])
        try:
            p = projects.register(db, name, folder)
        except ValueError as exc:
            return _out(False, {}, f"I couldn't start that project: {exc}.")
        done = await files.create_missing(folder, name, goal)
        if any(v == "failed" for v in done.values()):
            bad = ", ".join(k for k, v in done.items() if v == "failed")
            return _out(False, {"files": done}, f"I couldn't write {bad} in {folder} (is the folder inside the places I may write?).")
        t = create(db, f"Project {name} (folder {folder}): {goal}", title=f"{name}: {goal}", source=source, cloud=claude_offer.words_for(run_id))
        projects.set_task_project(db, t["id"], p["id"])
        made = ", ".join(f"{k} {v}" for k, v in done.items())
        return _out(True, {"task": public(t), "project": p, "files": done},
                    started_reply(t) + f"\n\nProject **{name}** lives in {folder}: {made}. Its REQUIREMENTS.md, STATUS.md and "
                    "HANDOFF.md are yours to read and edit; I read them again at every step.")
    p = projects.find(db, str(args.get("name") or ""))
    if p is None:
        names = ", ".join(r["name"] for r in projects.all_projects(db)) or "none yet"
        return _out(False, {}, f"There is no project called {args.get('name')}. Your projects: {names}.")
    if what == "project_command":   # W3.7 (11ev): the only commands the code worker runs are the ones the owner set
        kind, cmd = str(args.get("kind") or ""), str(args.get("command") or "")
        try:
            cmds = projects.set_command(db, int(p["id"]), kind, cmd)
        except ValueError as exc:
            return _out(False, {}, f"I couldn't set that: {exc}.")
        mirrored = await files.update(p["folder"], projects.CONFIG, lambda old: projects.mirror_config(old, p["name"], cmds))
        return _out(True, {"project": p, "commands": cmds},
                    f"Set: {p['name']}'s {kind} command is `{cmd}`. The code worker runs only the commands you set"
                    + ("" if mirrored else f" (I couldn't mirror it into {projects.CONFIG}, which is fine: yours are kept here)") + ".")
    if what == "project_continue":
        extra = str(args.get("extra") or "").strip()
        if extra:
            await files.update(p["folder"], projects.REQ, lambda old: projects.add_requirement(old or projects.new_requirements(p["name"], extra), extra))
        goal = (f"Continue the project {p['name']} (folder {p['folder']}). Pick up from HANDOFF.md and the last STATUS entries; "
                "the requirements decide." + (f" The owner asks: {extra}" if extra else ""))   # 11ex.7: his words LAST, nothing after them
        t = create(db, goal, title=f"{p['name']}: continue" + (f" -- {extra}" if extra else ""), source=source, cloud=claude_offer.words_for(run_id))
        projects.set_task_project(db, t["id"], p["id"])
        return _out(True, {"task": public(t), "project": p}, started_reply(t))
    req = (await files.read(p["folder"], projects.REQ))[0] or ""
    status = (await files.read(p["folder"], projects.STATUS))[0] or ""
    if what == "project_state":
        handoff = (await files.read(p["folder"], projects.HANDOFF))[0] or "(no HANDOFF.md yet)"
        last = projects.status_entries(status)[-3:]
        text = f"**{p['name']}** ({p['folder']})\n\n{handoff.strip()}" + ("\n\nLatest in STATUS.md:\n\n" + "\n\n".join(last) if last else "")
        return _out(True, {"project": p}, text)
    if what == "project_decisions":
        topic = str(args.get("topic") or "")
        hits = projects.decisions(topic, req, status)
        if not hits:
            return _out(True, {"project": p}, f"Nothing in {p['name']}'s REQUIREMENTS.md or STATUS.md mentions {topic}.")
        return _out(True, {"project": p, "lines": hits}, f"What {p['name']}'s files say about {topic}:\n" + "\n".join(f"- {h}" for h in hits))
    return _out(False, {}, "I didn't understand that project request.")


class _Live:
    """The service's globals() read as attributes, at call time."""

    def __init__(self, ns: Dict[str, Any]) -> None:
        self.__dict__["_ns"] = ns

    def __getattr__(self, name: str) -> Any:
        try:
            return self.__dict__["_ns"][name]
        except KeyError as exc:
            raise AttributeError(name) from exc


def start(app: Any, main: Any) -> None:
    """At service start-up: the tables, the routes, the worker (one asyncio task in the service's loop). `main` is the
    service's globals() (or a module): its functions are looked up when called, never copied."""
    ports = MainPorts(_Live(main) if isinstance(main, dict) else main)
    _STATE["ports"] = ports
    _STATE["cancel_subrun"] = lambda: ports.m.stop_active_agent_run("the owner paused or stopped the task that started this run")
    try:
        ensure_tables(ports.db_path)
    except Exception as exc:  # pylint: disable=broad-except
        LOGGER.warning("tasks: tables: %s", exc)
    register_routes(app, lambda: ports.db_path, ports.chat_busy)
    if os.getenv("OPENFIST_TASKS_ENABLED", "true").strip().lower() in {"0", "false", "no", "off"}:
        return
    _STATE["stop"] = asyncio.Event()
    _STATE["wake"] = asyncio.Event()
    _STATE["task"] = asyncio.create_task(run_forever(ports, _STATE["stop"]))


class MainPorts:
    """The service's own functions, by name, read when called (so a test or a reload sees the current ones)."""

    def __init__(self, main: Any) -> None:
        self.m = main

    @property
    def db_path(self) -> str:
        return str(self.m.get_memory_db_path())

    def chat_busy(self) -> bool:
        return self.m.AGENT_ACTIVE_RUN_ID is not None

    def gpu_lent(self) -> str:
        return model_residency.lent_to()   # 11dv: the owner's program has the graphics card; tasks wait

    def budget_chars(self) -> int:
        try:
            ctx = int((self.m.get_effective_ollama_options() or {}).get("num_ctx") or 8192)
        except Exception:  # pylint: disable=broad-except
            ctx = 8192
        return max(12000, min(90000, int(ctx * 2.6) - 6000))

    async def chat(self, messages: List[Dict[str, str]], schema: Optional[Dict[str, Any]] = None, num_predict: int = 1200, temperature: float = 0.4) -> str:
        extra: Dict[str, Any] = {"num_predict": int(num_predict), "temperature": float(temperature), "repeat_penalty": 1.0}
        if schema:
            extra["_format"] = schema
        opts = self.m.llm_call_options("task_step" if schema else "task_text", **extra)
        if not schema:
            opts.pop("_format", None)
        res = await self.m.provider_chat(messages=messages, model=self.m.get_model(None), options_override=opts)
        return str(((res or {}).get("message") or {}).get("content") or "")

    async def tool(self, name: str, args: Dict[str, Any], timeout: int) -> Dict[str, Any]:
        return await self.m.runner_execute_tool(name, args, int(timeout))

    async def http_json(self, url: str, timeout: int) -> Any:
        """11dn: a GET on the stack's own network (the opt-in metasearch); the caller logs the egress it stands for."""
        client = await self.m.get_shared_http_client()
        r = await client.get(url, timeout=timeout, headers={"Accept": "application/json"})
        r.raise_for_status()
        return r.json()

    def unwrap(self, raw: Any) -> Any:
        return self.m.unwrap_runner_tool_payload(raw)

    async def workspace_write(self, rel: str, content: str) -> Dict[str, Any]:
        client = await self.m.get_shared_http_client()
        r = await client.post(f"{self.m.get_tool_runner_url()}/workspace/write", json={"path": rel, "content": content}, timeout=30)
        r.raise_for_status()
        return r.json()

    async def workspace_run(self, command: str, timeout: int, cwd: Optional[str]) -> Dict[str, Any]:
        return await self.m.runner_execute(command, int(timeout), cwd)

    async def run_openfist(self, goal: str, conversation_id: str) -> Dict[str, Any]:
        try:
            return await self.m.run_agent(self.m.AgentRequest(goal=goal, conversation_id=conversation_id))
        except self.m.HTTPException as exc:
            return {"final_response": "", "status": "failed", "error": str(exc.detail)}

    def search_docs(self, text: str) -> List[Dict[str, Any]]:
        return self.m.search_documents(self.m.get_memory_db_path(), text, top_k=8)

    def owner_facts(self, goal: str) -> str:
        return str(self.m._mm_build_knowledge_prompt_block(goal=goal, limit=8) or "")   # pylint: disable=protected-access

    def record_egress(self, **fields: Any) -> None:
        self.m.MCP_CLIENT.egress_log.record(**fields)

    def scope(self, **fields: Any) -> Any:
        return self.m.observability_scope(**fields)

    def context(self) -> Dict[str, Any]:
        return self.m.get_observability_context()

    async def notify(self, title: str, body: str) -> None:
        try:
            with self.m.observability_scope(owner_request=None, untrusted=None):
                await self.m.runner_execute_tool("notification_send", {"title": str(title)[:120], "body": str(body)[:400]}, 20)
        except Exception:  # pylint: disable=broad-except
            try:
                channel.enqueue(self.db_path, f"{title}: {body}")
            except Exception:  # pylint: disable=broad-except
                pass


# ============================================================================================ routes
_ROUTE = {}


async def api_list(request: Request) -> JSONResponse:
    db = _ROUTE["db"]()
    rows = all_tasks(db, 30)
    return JSONResponse({"tasks": [public(t) for t in rows], "current": _STATE.get("current") or 0,
                         "running": next((t["id"] for t in rows if t["status"] in ("running", "queued", "stopping")), 0),
                         "chat_busy": bool(_ROUTE["busy"]())})


async def api_get(request: Request) -> JSONResponse:
    db = _ROUTE["db"]()
    tid = _int(request.path_params.get("task_id"))
    t = get(db, tid)
    if not t:
        return JSONResponse({"detail": f"no task {tid}"}, status_code=404)
    after = _int(request.query_params.get("after"))
    t["_messages"] = messages(db, tid)
    return JSONResponse({"task": public(t, full=True), "events": events(db, tid, after=after, limit=300)})


async def api_create(request: Request) -> JSONResponse:
    body = await _json(request)
    try:
        t = create(_ROUTE["db"](), str(body.get("goal") or ""), title=str(body.get("title") or ""), source="api",
                   max_steps=_int(body.get("max_steps")), max_minutes=float(body.get("max_minutes") or 0))
    except (ValueError, TypeError) as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "task": public(t), "reply": started_reply(t)})


async def api_control(request: Request) -> JSONResponse:
    tid, verb = _int(request.path_params.get("task_id")), str(request.path_params.get("verb") or "")
    ok, msg = control(_ROUTE["db"](), tid, verb)
    return JSONResponse({"ok": ok, "detail": msg}, status_code=200 if ok else 409)


async def api_tell(request: Request) -> JSONResponse:
    body = await _json(request)
    ok, msg = tell(_ROUTE["db"](), _int(request.path_params.get("task_id")), str(body.get("text") or ""))
    return JSONResponse({"ok": ok, "detail": msg}, status_code=200 if ok else 409)


def register_routes(app: Any, db_fn: Callable[[], str], busy_fn: Callable[[], bool]) -> None:
    """GET /api/tasks; GET /api/tasks/{id}?after=<event id>; POST /api/tasks {goal, max_minutes?, max_steps?};
    POST /api/tasks/{id}/{pause|resume|stop}; POST /api/tasks/{id}/tell {text}. All behind the login."""
    _ROUTE.update({"db": db_fn, "busy": busy_fn})
    app.add_api_route("/api/tasks", api_list, methods=["GET"])
    app.add_api_route("/api/tasks", api_create, methods=["POST"])
    app.add_api_route("/api/tasks/{task_id}", api_get, methods=["GET"])
    app.add_api_route("/api/tasks/{task_id}/tell", api_tell, methods=["POST"])
    app.add_api_route("/api/tasks/{task_id}/{verb}", api_control, methods=["POST"])


def _int(v: Any) -> int:
    try:
        return int(str(v or "0").strip() or 0)
    except ValueError:
        return 0


async def _json(request: Any) -> Dict[str, Any]:
    try:
        body = await request.json()
    except Exception:  # pylint: disable=broad-except
        return {}
    return body if isinstance(body, dict) else {}
