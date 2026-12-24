"""reminders.py -- 10bg CAP4 N3: which reminders are set, one called off by what it says, and timers. The rows are `scheduler`'s.

"Cancel the reminder about the chimney" was answered "Done. The reminder ... has been canceled." with nothing looked up and
nothing done (run 1914), "what reminders do I have" searched Windows' notification settings, and a timer tried to open the
clock app (runs 1913, 1915). `scheduler` already keeps reminders; this is the rest of what he says about them, by code.

Nothing here imports openfist_main; the database is the one the ports name."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import own_files
import scheduler as S

WORKFLOW, STEP = "reminders.manage", "__reminders__"
_KIND = r"(?P<kind>reminder|timer|alarm)s?"
_LIST_RE = re.compile(r"^(?:(?:what|which)\s+(?:other\s+)?" + _KIND + r"\s+(?:do\s+i\s+have|have\s+i\s+(?:got|set)|did\s+i\s+set|are\s+(?:set|there|on|running|coming\s+up|left|active))(?:\s+(?:set|coming\s+up|left|running))?|"
                      r"(?:show|list|read|tell)(?:\s+me)?\s+(?:all\s+)?(?:of\s+)?(?:my|the)\s+(?:active\s+|upcoming\s+)?" + _KIND.replace("kind", "kind2") + r"|"
                      r"(?:do\s+i\s+have|are\s+there)\s+any\s+" + _KIND.replace("kind", "kind3") + r"(?:\s+(?:set|coming\s+up|left|running))?|what(?:'s|\s+is|\s+are)\s+my\s+" + _KIND.replace("kind", "kind4") + ")$", re.I)
_LEFT_RE = re.compile(r"^how\s+(?:long|much\s+time)\s+(?:is\s+(?:left|there)|(?:do|have)\s+i\s+(?:have|got)(?:\s+left)?|left)\s+on\s+(?:the|my)\s+(?:(?P<which>.+?)\s+)?timer$", re.I)
_OFF = r"(?:cancel|remove|delete|stop|clear|turn\s+off|call\s+off|drop|forget|kill|get\s+rid\s+of)"
_ALL_OFF_RE = re.compile("^" + _OFF + r"\s+(?:all\s+(?:of\s+)?(?:my\s+|the\s+)?|every\s+)" + _KIND + "$", re.I)
_OFF_RE = re.compile("^" + _OFF + r"\s+(?:the|my|that|this)\s+(?:(?P<which>.+?)\s+)?" + _KIND + r"(?:\s+(?:about|for|to|on|at|of|that\s+says|saying|which\s+says|called)\s+(?P<about>.+))?$", re.I)
_DONT_RE = re.compile(r"^(?:don'?t|do\s+not|stop)\s+remind(?:ing)?\s+me\s+(?:about|to|of)\s+(?P<about>.+?)(?:\s+any\s*more)?$", re.I)

_NUM = r"(?:\d{1,3}(?:\.\d{1,2})?|an?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|forty[- ]five|fifty|sixty|ninety|half\s+an?)"
_UNIT = r"(?:hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)"
_SPAN = _NUM + r"[\s-]*" + _UNIT + r"\b(?:\s+and\s+a\s+(?:half|quarter))?(?:\s*(?:,|and)?\s*" + _NUM + r"[\s-]*" + _UNIT + r"\b){0,2}"
_FOR = r"(?:\s*,?\s*(?:for|to|called|named|about|saying|that\s+says)\s+(?P<{0}>.+))?"
_TIMER_RES = (re.compile(r"^(?:set|start|put\s+on|give\s+me|make|create|run)\s+(?:me\s+)?(?:a|another|the)\s+(?:(?P<which>[\w' -]+?)\s+)?timer\s+(?:for|of|to)\s+(?P<span>" + _SPAN + ")" + _FOR.format("what") + "$", re.I),
              re.compile(r"^(?:(?:set|start|put\s+on|give\s+me|make|create|run)\s+(?:me\s+)?)?(?:a|an|another|the)?\s*(?P<span>" + _SPAN + r")\s+timer" + _FOR.format("what") + "$", re.I),
              re.compile(r"^(?:start\s+a\s+)?timer\s*(?:for|:)?\s+(?P<span>" + _SPAN + ")" + _FOR.format("what") + "$", re.I))
_ALARM_RE = re.compile(r"^(?:(?:set|make|create)\s+(?:me\s+)?an?\s+alarm|wake\s+me(?:\s+up)?)\s+(?P<when>.+)$", re.I)
_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15,
          "twenty": 20, "thirty": 30, "forty": 40, "forty five": 45, "fifty": 50, "sixty": 60, "ninety": 90, "half a": .5, "half an": .5}
MAX_SECONDS = 24 * 3600


def seconds_of(span: str) -> int:
    """"an hour and a half", "1 hour 20 minutes", "90 min" in seconds; 0 = not a length of time."""
    total, last = 0.0, 0
    text = re.sub(r"\s+", " ", span.lower().replace("-", " "))
    for m in re.finditer(r"(?P<n>half an?|forty five|\d+(?:\.\d+)?|[a-z]+)\s*(?P<u>hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b(?P<more> and a (?:half|quarter))?", text):
        n = float(m.group("n")) if m.group("n")[0].isdigit() else _WORDS.get(m.group("n"), 0)
        last = 3600 if m.group("u")[0] == "h" else 60 if m.group("u")[0] == "m" else 1
        total += n * last + (last * (.5 if m.group("more").endswith("half") else .25) if m.group("more") else 0)
    return int(round(total))


def _said_span(seconds: int) -> str:
    out = [f"{n} {w}{'' if n == 1 else 's'}" for n, w in ((seconds // 3600, "hour"), (seconds % 3600 // 60, "minute"), (seconds % 60, "second")) if n]
    return " ".join(out) or "0 seconds"


def parse(goal: Any) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", str(goal or "")).strip()
    if not text or len(text) > 240:
        return None
    text = text[own_files._LEAD_RE.match(text).end():].rstrip(" .!?")
    m = _LIST_RE.match(text)
    if m:
        return {"op": "list", "kind": next(v for k, v in m.groupdict().items() if v).lower()}
    m = _LEFT_RE.match(text)
    if m:
        return {"op": "list", "kind": "timer", "about": m.group("which") or ""}
    m = _ALL_OFF_RE.match(text)
    if m:
        return {"op": "off_all", "kind": m.group("kind").lower()}
    m = _OFF_RE.match(text)
    if m:
        return {"op": "off", "kind": m.group("kind").lower(), "about": " ".join(x for x in (m.group("which"), m.group("about")) if x)}
    m = _DONT_RE.match(text)
    if m:
        return {"op": "off", "kind": "reminder", "about": m.group("about")}
    for rx in _TIMER_RES:
        m = rx.match(text)
        if m:
            what = re.sub(r"^(?:the|my|a|an)\s+", "", (m.group("what") or m.groupdict().get("which") or "").strip(), flags=re.I)
            return {"op": "timer", "seconds": seconds_of(m.group("span")), "what": what[:120]}
    m = _ALARM_RE.match(text)
    if m:
        when = re.sub(r"^(?:for|at)\s+(?=\d)", "at ", m.group("when"), flags=re.I)
        when = re.sub(r"^for\s+", "", when, flags=re.I)
        once = S.once_of(when)
        if once is None and S._TIME_RE.search(when) and not S._CADENCE_RE.search(when) and not S._TIME_RE.sub("", when).strip(" ,"):
            hour, minute = S.parse_time(when)
            now = S._now_utc().astimezone(S.configured_timezone()[0])
            day = now.date() + timedelta(days=0 if (hour, minute) > (now.hour, now.minute) else 1)
            once = {"on_date": day.strftime("%Y-%m-%d"), "hour": hour, "minute": minute}
        return {"op": "alarm", "on_date": once["on_date"], "hour": once["hour"], "minute": once["minute"]} if once else None
    return None


def compile_goal(goal: Any) -> Optional[Dict[str, Any]]:
    ask = parse(goal)
    return {"workflow": WORKFLOW, "evidence": "captured", "terminal": True, "inputs": ask, "steps": [{"tool": STEP, "args": ask}]} if ask else None


# ============================================================================================ the work
def _out(ok: bool, words: str, **public: Any) -> Dict[str, Any]:
    return {"key": "reminders", "ok": ok, "result": public, "public": public, "summary": words}


def kind_of(row: Dict[str, Any]) -> str:
    m = re.match(r"say your .*?\b(timer|alarm)\b", str(row.get("label") or ""), re.I)      # the label this module writes
    return m.group(1).lower() if m else "reminder"


def rows_of(db: str, kind: str = "reminder") -> List[Dict[str, Any]]:
    """The rows he set. "Reminders" are all of them; a timer or an alarm only its own kind."""
    rows = [r for r in S.list_schedules(db) if str(r["action"]).startswith("remind:")]
    return rows if kind == "reminder" else [r for r in rows if kind_of(r) == kind]


_SMALL = set("the a an my to about for of on at in and is it that this me i".split())


def about(rows: List[Dict[str, Any]], words: str) -> List[Dict[str, Any]]:
    """The rows that have every word he used, in what they say or when they are."""
    want = [w for w in re.findall(r"[a-z0-9:']+", words.lower()) if w not in _SMALL]
    out = []
    for r in rows:
        text = f"{r['goal']} {S.describe(r)}".lower()
        if want and all(re.search(r"\b" + re.escape(w if len(w) < 5 else re.sub(r"(?:ing|s)$", "", w)), text) for w in want):
            out.append(r)
    return out


def _line(r: Dict[str, Any], now: datetime) -> str:
    left = ""
    if kind_of(r) == "timer" and r.get("next_run"):
        n = int((datetime.strptime(r["next_run"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) - now).total_seconds())
        left = f", {_said_span(max(0, n if n < 120 else n // 60 * 60))} left"
    return f"- {S.describe(r)}{left} (\"unschedule {r['id']}\" stops it)"


def _list(rows: List[Dict[str, Any]]) -> str:
    now = S._now_utc()
    return "\n".join(_line(r, now) for r in rows)


def _quiet(db: str) -> str:
    if S.paused(db):
        return " Schedules are paused now, so nothing fires until you say \"resume schedules\"."
    return "" if S.ticker_alive(db) else " The scheduler is not running right now, so nothing fires until the service restarts."


async def run_step(raw_step: Dict[str, Any], workflow: Dict[str, Any], *, run_id: str, ports: Any) -> Dict[str, Any]:
    ask, db = dict(raw_step.get("args") or {}), str(getattr(ports, "db_path", "") or "")
    if not db:
        return _out(False, "No memory database is configured.")
    op, kind = ask["op"], ask.get("kind", "timer")
    if op in ("timer", "alarm"):
        tz, tz_name = S.configured_timezone()
        now = S._now_utc()
        if op == "timer":
            n = int(ask["seconds"])
            if not 5 <= n <= MAX_SECONDS:
                return _out(False, "A timer runs from 5 seconds to 24 hours. For later than that, say \"remind me tomorrow at 9 to ...\".")
            at = now + timedelta(seconds=n)
            name = f"{_said_span(n)} timer" + (f" for {ask['what']}" if ask.get("what") else "")
            words = f"your {name} is up"
        else:
            at = datetime.strptime(f"{ask['on_date']} {ask['hour']}:{ask['minute']}", "%Y-%m-%d %H:%M").replace(tzinfo=tz)
            name = words = "your alarm"
        local = at.astimezone(tz)
        # the row keeps a clock's hour and minute; the moment itself is set to the second below, so an hour's timer is an hour
        try:
            base = at if op == "alarm" else at + timedelta(minutes=1)
            b = base.astimezone(tz)
            row = S.add_schedule(db, S.goal_action(f"{name}|{at.isoformat()}", "remind"), "once", b.hour, b.minute, tz_name, label=f"say {words}"[:160], goal=words, on_date=b.strftime("%Y-%m-%d"))
        except ValueError as exc:
            return _out(False, f"I couldn't set that: {exc}.")
        if op == "timer":
            S.set_moment(db, row["id"], at, local)
        clock = local.strftime("%I:%M:%S %p" if op == "timer" and n < 600 else "%I:%M %p").lstrip("0")
        day = "" if local.date() == now.astimezone(tz).date() else local.strftime(" on %a %b ") + str(local.day)
        return _out(True, (f"Started your {name}: it ends at {clock}{day}." if op == "timer" else f"Alarm set for {clock}{day}.")
                    + f" I'll put a note on this PC's screen then. Say \"unschedule {row['id']}\" to cancel it." + _quiet(db), id=row["id"])
    rows = rows_of(db, kind)
    if op == "list":
        rows = about(rows, ask["about"]) if ask.get("about") else rows
        return _out(True, f"You have {len(rows)} {kind}{'' if len(rows) == 1 else 's'} set:\n{_list(rows)}" + _quiet(db) if rows else f"You have no {kind}s set.", count=len(rows))
    hit = rows if op == "off_all" else about(rows, ask["about"]) if ask.get("about") else rows
    if not hit:
        return _out(False, f"Nothing was cancelled: there is no {kind}{' about ' + ask['about'] if ask.get('about') else ' set'}." + (f" These are set:\n{_list(rows)}" if rows else ""))
    if len(hit) > 1 and op != "off_all":
        return _out(False, f"Nothing was cancelled yet: {len(hit)} fit. Say which, by its number:\n{_list(hit)}")
    said = [S.describe(r) for r in hit if S.remove_schedule_id(db, int(r["id"]))]
    return _out(len(said) == len(hit), "Cancelled: I won't " + "; I won't ".join(said) + ".", removed=len(said))
