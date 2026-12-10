"""claude_offer.py -- 11fs D2 (PLAN 10at row D): OpenFist sees when Claude would help, and offers it.

The owner, 2026-12-06: "I'd like openfist to recognize opportunities to do this and reasons to ask the user if it's ok
or if the user permanently/always wants to allow openfist to turn on and use claude code."

When it offers (REQUIREMENTS 11fs item 2), each a plain reason in the ask:
  * the local model failed twice in a row on this request (the agent loop's dead-end streak reached 2);
  * the bench says this kind of request does poorly locally (the latest finished bench, its class below half);
  * the work is a code change (the code worker OpenFist lacks, PLAN 10at row F);
  * the material is longer than the local model's context.
His own words naming Claude are not an offer: they are his yes, and `cloud_lane.split_request` takes them (D1).

10au D3R (2026-12-09): "always" means "don't ask when it qualifies", not "route everything code-like" (11fy: Claude
Code is for "one off ideas in building things that open fist struggles with"). Before planning, only a change to
existing code or across a project qualifies (`needs_code_worker`); a new single script or file goes to the local road
first, and the offer after two failures is what sends it on. And OpenFist offers only to a person at the window: on
the bench, a schedule or a task (`run_marker`) it stays local, a task's offer goes to the tray, and only his own words
for a task can take that task to Claude.

What the ask says: the reason, what would be sent (and about how much), the estimated cost, and which Claude. It goes
through the permission door (`permissions.cloud_decision`, category `cloud`): "always" goes on its own within the
daily budget; past the budget the door asks again; "never" holds; an attended run asks (once / always / deny /
never); unattended work (a task's sub-run, the night loop) under anything but "always" puts the offer in the needs-you
tray -- and the brief, which lists the tray -- and keeps working locally (his rule 5: the default keeps OpenFist
working). One ask per reason per run. No Claude key connected: nothing to offer, nothing asked.

Every call that follows goes through the cloud lane's one chokepoint (`cloud_complete`: a ledger line, an egress line
that carries the offer's reason); every offer and its answer is a ledger line of its own (`cloud.offer`).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sqlite_conn
from typing import Any, Callable, Dict, List, Optional

import cloud_lane
import ledger
import permissions
import run_marker

PROVIDER = "anthropic"
FAILURES = 2                  # "a step failed twice"
WEAK_PASS_RATE = 0.5          # a bench class below half, over at least WEAK_MIN_TASKS tasks, does poorly locally
WEAK_MIN_TASKS = 2
STEPS_PRICED = 6              # the model calls an offer is priced for (the rest of a run, roughly)
REPLY_BYTES = 2000            # a guess at each answer's size, for the estimate
_OFFERED: Dict[str, set] = {}     # run id -> reasons already offered in it
_GRANTS: Dict[str, str] = {}      # run id -> "always" | "once": how the offer was allowed (the budget binds "always")
_WORDS: Dict[str, str] = {}       # run id -> the provider his own words named in it (a task made in that run carries it)
TASK_WORDS = run_marker.TASK_WORDS   # "his words for the task": the chokepoint lets these through on a task

_CODE_RE = re.compile(
    r"\b(?:implement|refactor|(?:fix|debug)\s+(?:the|this|a|my)\s+(?:bug|crash|error|test|code|function|script)|"
    r"write\s+(?:a|the|some)?\s*(?:python|powershell|bash|javascript|typescript|go|rust|c#|java|gdscript)?\s*"
    r"(?:code|script|function|class|module|unit\s+tests?)|"
    r"(?:add|build)\s+(?:a\s+)?(?:feature|endpoint|test)s?\s+(?:to|in|for)\s+(?:the|my|this)\s+(?:code|repo|repository|project|app)|"
    r"change\s+the\s+code|code\s+change|patch\s+(?:the|this|my)\s+(?:code|repo|file)|pull\s+request|"
    r"(?:in|to)\s+(?:the|my|this)\s+(?:repo|repository|codebase))\b", re.I)


_HOW_TO_RE = re.compile(r"\bhow\s+(?:to|do\s+i|do\s+you|would\s+(?:i|you)|could\s+(?:i|you)|can\s+(?:i|you)|should\s+i)\s+$", re.I)
# One new file of code: "write a python script that ...", "make me a small function ...". The local road writes these.
_ONE_ARTIFACT_RE = re.compile(
    r"\b(?:write|create|generate|make|give\s+me|show\s+me)\s+(?:me\s+)?(?:a|an|one|the|some)?\s*"
    r"(?:(?:new|short|small|simple|quick|basic|little|tiny)\s+)*"
    r"(?:(?:python|powershell|bash|shell|javascript|typescript|go|rust|c#|java|gdscript|ps1|py|batch|sql)\s+)?"
    r"(?:code|script|program|function|class|module|snippet|one-liner|file|template)\b", re.I)
# Work that spans a project: the local road has no code worker for these.
_PROJECT_RE = re.compile(r"\b(?:repo|repository|codebase|pull\s+request|branch|test\s+suite|tests?\s+(?:fail|fails|failing|pass)|"
                         r"(?:several|multiple|many|all\s+the)\s+files|across\s+(?:the\s+)?(?:files|project|code))\b", re.I)


def code_change(goal: Any) -> bool:
    """The request asks for a change to code (not a question about code, not a file of notes). "how to implement X"
    is a question (10au D3R: "chase out HOW to implement the respawn mod" is research)."""
    text = str(goal or "")
    return any(not _HOW_TO_RE.search(text[max(0, m.start() - 24):m.start()]) for m in _CODE_RE.finditer(text))


def single_file(goal: Any) -> bool:
    """One file the local road writes: a script or file at a path he named (file_requests' one exit), or one new
    script / function / snippet with no project in sight."""
    text = str(goal or "")
    try:
        import file_requests  # pylint: disable=import-outside-toplevel -- pure, and only needed here
        if file_requests.parse_host_file_crud_goal(text) is not None:
            return True
    except Exception:  # noqa: BLE001 - a parser problem must not send a request to the cloud
        pass
    return bool(_ONE_ARTIFACT_RE.search(text)) and not _PROJECT_RE.search(text)


def needs_code_worker(goal: Any) -> bool:
    """10au D3R: a code change OpenFist's local road cannot make -- a change to existing code or across a project. A new
    single script or file is the local road's first, even under "always"; two failures there are what offer Claude."""
    return code_change(goal) and not single_file(goal)


def local_context_tokens() -> int:
    try:
        return max(1024, int(os.getenv("OPENFIST_LLM_NUM_CTX", "8192") or 8192))
    except ValueError:
        return 8192


def too_long(text: Any, num_ctx: Optional[int] = None) -> bool:
    """Longer than the local context (about four characters a token; past 80% leaves no room to answer)."""
    return len(str(text or "")) / 4 > 0.8 * (num_ctx or local_context_tokens())


def weak_class(db_path: Any, goal_type: Any) -> str:
    """'' unless the latest finished bench says this class of request does poorly here; then the reason."""
    cls = str(goal_type or "").strip()
    if not cls:
        return ""
    try:
        con = sqlite_conn.connect(str(db_path))
        try:
            row = con.execute("SELECT per_class_json FROM bench_runs WHERE status='done' ORDER BY id DESC LIMIT 1").fetchone()
        finally:
            con.close()
        passed, total = (json.loads(row[0] or "{}").get(cls) or [0, 0]) if row else (0, 0)
    except (sqlite3.Error, ValueError, TypeError):
        return ""
    if int(total) >= WEAK_MIN_TASKS and int(passed) / int(total) < WEAK_PASS_RATE:
        return f"the bench says {cls.replace('_', ' ')} requests do poorly here ({passed} of {total} passed)"
    return ""


def failed_twice(trace: List[Any]) -> str:
    """The reason when the last FAILURES tool steps of the run all failed; '' otherwise."""
    steps = [t for t in trace or [] if isinstance(t, dict) and t.get("action") in ("run_tool", "run_command", "warning")]
    last = steps[-FAILURES:]
    if len(last) < FAILURES or any(t.get("action") != "warning" and bool((t.get("tool_result") or {}).get("ok", True)) for t in last):
        return ""
    tools = sorted({str(t.get("tool") or "a step") for t in last})
    return f"the local model failed twice in a row ({', '.join(tools)})"


def attended(ctx: Dict[str, Any], channel: bool = False) -> bool:
    """A person is at the window: not a task's sub-run, not the bench or the night, not a schedule, not the phone."""
    return not channel and not (ctx or {}).get("task_owner_request") and not run_marker.kind(ctx)


def make_offer(db_path: Any, reason: str, what: str, chars: int, steps: int = STEPS_PRICED) -> Optional[Dict[str, Any]]:
    """The offer, priced; None when no Claude key is connected (nothing to offer)."""
    if PROVIDER not in cloud_lane.connected(db_path):
        return None
    out = max(1, int(chars)) * max(1, steps)
    return {"provider": PROVIDER, "model": cloud_lane.model_for(db_path, PROVIDER), "reason": reason, "what": what,
            "bytes_out": out, "usd": max(0.01, cloud_lane.estimate_usd(out, REPLY_BYTES * max(1, steps)))}


def describe(offer: Dict[str, Any]) -> str:
    kb = max(1, round(int(offer["bytes_out"]) / 1024))
    return (f"send {offer['what']} (about {kb} KB) to Claude ({offer['model']}, about ${offer['usd']:.2f}) "
            f"because {offer['reason']}")


async def decide(db_path: Any, offer: Dict[str, Any], *, run_id: Any, attended_now: bool, owner_request: Any = "") -> str:
    """'go' or 'no', through the permission door; every outcome is a ledger line."""
    rid = str(run_id or "")
    if "cloud" in permissions._ONCE.get(rid, set()):
        how = "go"
    else:
        how = permissions.cloud_decision(db_path, attended=attended_now, spent_today_usd=cloud_lane.spent_today_usd(db_path),
                                          cost_usd=float(offer["usd"]))
    text = describe(offer)
    if how == "go":
        _GRANTS[rid] = "once" if "cloud" in permissions._ONCE.get(rid, set()) else "always"
        ledger.record(db_path, source="cloud", action="cloud.offer", target=offer["reason"][:200], ok=True, run_id=rid,
                      summary=f"allowed ({_GRANTS[rid]}): {text}"[:500])
        return "go"
    if how == "never":
        ledger.record(db_path, source="cloud", action="cloud.offer", target=offer["reason"][:200], ok=False, run_id=rid,
                      summary=f"not offered: using Claude is set to never ({text})"[:500])
        return "no"
    if how == "wait":
        ledger.tray_open(db_path, "permission", f"Claude could help: {str(owner_request or '').strip()[:120]}",
                         detail=f"OpenFist would {text}. It went on locally.", say="always allow using Claude",
                         run_id=rid, source="cloud_offer")
        ledger.record(db_path, source="cloud", action="cloud.offer", target=offer["reason"][:200], ok=False, run_id=rid,
                      summary=f"waiting in the tray (nobody at the window): {text}"[:500])
        return "no"
    answer = await permissions.ask(rid, "cloud", text, permissions.get(db_path, "cloud"), owner_request)
    allowed = permissions._apply(db_path, rid, "cloud", answer, owner_request)
    if allowed:
        _GRANTS[rid] = "always" if answer == "always" else "once"
    ledger.record(db_path, source="cloud", action="cloud.offer", target=offer["reason"][:200], ok=allowed, run_id=rid,
                  summary=f"{answer} at the door: {text}"[:500])
    return "go" if allowed else "no"


def lane(ctx: Dict[str, Any], db_path: Any) -> str:
    """The provider this model call goes to, '' for local. An offer allowed by "always" stops at the daily budget (the
    next offer asks again); his own words and a "once" are his yes for the run."""
    cloud = str((ctx or {}).get("cloud") or "")
    if not cloud:
        return ""
    why = str((ctx or {}).get("cloud_why") or "")
    rid = str((ctx or {}).get("run_id") or "")
    if why.startswith("offer") and _GRANTS.get(rid) == "always" and \
            cloud_lane.spent_today_usd(db_path) >= permissions.cloud_daily_budget_usd():
        return ""
    return cloud


async def _offer(db_path: Any, reason: str, what: str, chars: int, *, run_id: Any, ctx: Dict[str, Any], channel: bool,
                 set_lane: Callable[..., Any]) -> str:
    rid = str(run_id or "")
    seen = _OFFERED.setdefault(rid, set())
    if not reason or reason.split(" (")[0] in seen:
        return ""
    seen.add(reason.split(" (")[0])
    if len(_OFFERED) > 500:
        for old in list(_OFFERED)[:250]:
            _OFFERED.pop(old, None)
            _GRANTS.pop(old, None)
    if channel:
        return ""                                   # the cloud lane is not reachable from the phone (11cx)
    offer = make_offer(db_path, reason, what, chars)
    if offer is None:
        return ""
    owner = str((ctx or {}).get("owner_request") or (ctx or {}).get("task_owner_request") or "")
    if not run_marker.offer_allowed(ctx):           # 10au D3R: unattended work stays local, whatever the permission says
        _stay_local(db_path, offer, rid, run_marker.kind(ctx), owner)
        return ""
    if await decide(db_path, offer, run_id=rid, attended_now=attended(ctx, channel), owner_request=owner) != "go":
        return ""
    set_lane(cloud=PROVIDER, cloud_why=f"offer: {reason}"[:200])
    return PROVIDER


def _stay_local(db_path: Any, offer: Dict[str, Any], rid: str, kind: str, owner: str) -> None:
    """A ledger line every time; a task's offer also waits in the tray (the brief lists it), the bench's never does."""
    text = describe(offer)
    ledger.record(db_path, source="cloud", action="cloud.offer", target=offer["reason"][:200], ok=False, run_id=rid,
                  summary=f"not offered: unattended {kind} work stays local ({text})"[:500])
    if kind == "task":
        ledger.tray_open(db_path, "permission", f"Claude could help: {owner.strip()[:120]}",
                         detail=(f"OpenFist would {text}. Background work stays local unless your own words for the task "
                                 "name Claude, so it went on locally."),
                         say=f"using Claude, {owner.strip()[:100]}" if owner.strip() else "", run_id=rid, source="cloud_offer")


def words_for(run_id: Any) -> str:
    """The provider his own words named in this run ('' when none): a task created in it carries that yes (11fs)."""
    return _WORDS.get(str(run_id or ""), "")


def carried_ok(db_path: Any) -> bool:
    """A task's carried yes holds unless he said "never", and stops at the daily budget (then the offers ask again)."""
    return permissions.cloud_decision(db_path, attended=False, own_words=True) != "never" and \
        cloud_lane.spent_today_usd(db_path) < permissions.cloud_daily_budget_usd()


async def at_start(db_path: Any, *, run_id: Any, goal: str, ctx: Dict[str, Any], channel: bool = False,
                   set_lane: Callable[..., Any], current: str = "") -> str:
    """Before planning: a code change, or material past the local context. The provider when allowed, else ''.
    `current` is the lane his own words already chose (kept, and remembered for a task made in this run); a task's
    sub-run carries the task's yes (`task_cloud`)."""
    rid = str(run_id or "")
    if current:
        if not str((ctx or {}).get("cloud_why") or "").startswith("offer"):
            _WORDS[rid] = current
            while len(_WORDS) > 500:
                _WORDS.pop(next(iter(_WORDS)))
        return current
    carried = str((ctx or {}).get("task_cloud") or "")
    if carried and not channel and carried_ok(db_path):
        set_lane(cloud=carried, cloud_why=TASK_WORDS)
        return carried
    if needs_code_worker(goal):                    # 10au D3R: a new single script or file goes to the local road first
        return await _offer(db_path, "this is a code change, and the local model is not a code worker", "the request",
                            len(goal) + 4000, run_id=run_id, ctx=ctx, channel=channel, set_lane=set_lane)
    if too_long(goal):
        return await _offer(db_path, f"it is longer than the local model's context ({local_context_tokens()} tokens)",
                            "the request and its material", len(goal), run_id=run_id, ctx=ctx, channel=channel, set_lane=set_lane)
    return ""


async def on_failures(db_path: Any, *, run_id: Any, goal: str, trace: List[Any], streak: int, goal_type: Any,
                      ctx: Dict[str, Any], channel: bool = False, set_lane: Callable[..., Any]) -> str:
    """After a failed step (the agent loop's dead-end streak): two in a row, or a class the bench says does poorly."""
    twice = failed_twice(trace) or ("the local model failed twice in a row" if int(streak) >= FAILURES else "")
    reason = twice or (weak_class(db_path, goal_type) if int(streak) >= 1 else "")
    if not reason:
        return ""
    recent = json.dumps([t for t in (trace or [])[-8:] if isinstance(t, dict)], default=str)
    return await _offer(db_path, reason, "the request and its last steps", len(goal) + min(len(recent), 12000) + 4000,
                        run_id=run_id, ctx=ctx, channel=channel, set_lane=set_lane)


async def task_lane(db_path: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    """11fs: the cloud fields for one step of a task's own model calls ({} = local). His words that made the task are
    his yes for it; otherwise the offer fires when the task's steps failed twice in a row, and goes ahead only under
    "always" (a task is unattended: anything else files the offer in the tray and the step stays local)."""
    try:
        return await _task_lane(db_path, t)
    except Exception:  # noqa: BLE001 - a lane that cannot be worked out is local; the task's step must still run
        return {}


async def _task_lane(db_path: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    st = (t or {}).get("state") or {}
    rid = f"task-{(t or {}).get('id')}"
    carried = str((st.get("cloud") or {}).get("provider") or "")
    if carried:
        return {"cloud": carried, "cloud_why": TASK_WORDS} if carried_ok(db_path) else {}
    if _GRANTS.get(rid):
        return {"cloud": PROVIDER, "cloud_why": "offer: allowed earlier in this task"}    # lane() keeps "always" in budget
    if max(int(st.get("fails") or 0), int(st.get("bad_steps") or 0)) < FAILURES:
        return {}
    goal = str((t or {}).get("goal") or "")
    fields: Dict[str, Any] = {}
    got = await _offer(db_path, "the local model failed twice in a row on this task", "the task's request and its recent steps",
                       len(goal) + 12000, run_id=rid, ctx={"task_owner_request": goal, "unattended": "task"}, channel=False,
                       set_lane=lambda **kw: fields.update(kw))
    return fields if got else {}


def forget_run(run_id: Any) -> None:
    _OFFERED.pop(str(run_id or ""), None)
    _GRANTS.pop(str(run_id or ""), None)
